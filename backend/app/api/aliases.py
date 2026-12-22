"""
Host aliases API endpoints for IP to Hostname mapping management.
"""

import asyncio
import datetime
import json
import logging
import sqlite3
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status

from app.api.deps import get_current_user, run_db_query
from app.collectors.syslog import reload_active_alias_caches
from app.core.day_files import KIND_DOCKER
from app.core.utils import load_docker_source_aliases, load_former_docker_aliases, load_taken_host_names
from app.models import (
    HOST_ALIAS_MAX_ADDRESSES,
    HostAliasAddress,
    HostAliasCertificate,
    HostAliasCreate,
    HostAliasResponse,
    MessageResponse,
    SelfReportedHost,
    SelfReportedHostsResponse,
)
from app.services.alias_rename import (
    AliasRenameResult,
    alias_in_use,
    follow_alias_rename,
    follow_reported_names,
    reload_after_alias_rename,
    schedule_stored_rename,
)
from app.services import log_store
from app.services.source_activity import certificate_key, get_source_activity, us_to_iso

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/aliases", tags=["Host Aliases"])

_ALIAS_CLASH_HINT = "Choose a different name so syslog and container logs from the same machine stay separate."


def raise_if_alias_used_by_docker(conn, alias: str) -> None:
    """409 when a syslog host alias would match a Docker host alias (letter case ignored)."""
    folded = alias.strip().lower()
    if any(a.lower() == folded for a in load_former_docker_aliases(conn)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"The alias '{alias.strip()}' belonged to a Docker host that was deleted or renamed, "
                f"and its old container logs still carry it. {_ALIAS_CLASH_HINT}"
            ),
        )
    if any(a.lower() == folded for a in load_docker_source_aliases(conn)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"The alias '{alias.strip()}' is already used by a Docker host. {_ALIAS_CLASH_HINT}",
        )


def raise_if_alias_used_by_syslog(conn, alias: str) -> None:
    """409 when a Docker host alias would match a syslog host alias (letter case ignored)."""
    # A host named only by the local Docker host's alias ('docker') is that Docker host's own name
    row = conn.execute(
        """
        SELECT 1 FROM syslog_hosts h WHERE lower(trim(h.alias)) = lower(?)
          AND (EXISTS (SELECT 1 FROM syslog_host_addresses a WHERE a.host_id = h.id AND a.ip != 'docker')
               OR EXISTS (SELECT 1 FROM syslog_host_certificates c WHERE c.host_id = h.id))
        LIMIT 1
        """,
        (alias.strip(),),
    ).fetchone()
    if row:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"The alias '{alias.strip()}' is already used by a syslog host alias. {_ALIAS_CLASH_HINT}",
        )


def _host_responses(conn, host_ids: Optional[list[int]] = None, seen=None, docker_seen=None) -> list[HostAliasResponse]:
    """The syslog host aliases (all, or those in host_ids) with their addresses and certificate names, by name."""
    marks = ",".join("?" * len(host_ids)) if host_ids is not None else None
    where = f"WHERE h.id IN ({marks})" if marks is not None else ""
    # A host named only by certificate names has no address rows
    rows = conn.execute(
        f"""
        SELECT h.id, h.alias, h.notes, h.created_at, a.ip, a.created_at AS ip_created_at
        FROM syslog_hosts h LEFT JOIN syslog_host_addresses a ON a.host_id = h.id
        {where}
        ORDER BY lower(h.alias), h.id, a.created_at, a.ip
        """,
        tuple(host_ids or ()),
    ).fetchall()
    certificates: dict[int, list[str]] = {}
    for host_id, name in conn.execute(
        f"""
        SELECT c.host_id, c.name FROM syslog_host_certificates c
        {f"WHERE c.host_id IN ({marks})" if marks is not None else ""}
        ORDER BY c.created_at, c.name
        """,
        tuple(host_ids or ()),
    ):
        certificates.setdefault(host_id, []).append(name)
    hosts: dict[int, HostAliasResponse] = {}
    newest: dict[int, int] = {}
    for r in rows:
        host = hosts.get(r["id"])
        if host is None:
            names = certificates.get(r["id"], [])
            entries = []
            for name in names:
                at = seen.get(certificate_key(name)) if seen is not None else None
                if at is not None and at > newest.get(r["id"], 0):
                    newest[r["id"]] = at
                entries.append(HostAliasCertificate(name=name, last_seen=us_to_iso(at)))
            host = hosts[r["id"]] = HostAliasResponse(
                id=r["id"], alias=r["alias"], notes=r["notes"], created_at=str(r["created_at"]), addresses=[],
                certificate_names=names, certificates=entries,
            )
        if r["ip"] is None:
            continue
        at = None
        if seen is not None:
            at = docker_seen if r["ip"] == "docker" else seen.get(r["ip"])
            if at is not None and at > newest.get(r["id"], 0):
                newest[r["id"]] = at
        host.addresses.append(HostAliasAddress(ip=r["ip"], created_at=str(r["ip_created_at"]), last_seen=us_to_iso(at)))
    for host_id, at in newest.items():
        hosts[host_id].last_seen = us_to_iso(at)
    return list(hosts.values())


@router.get("", response_model=list[HostAliasResponse])
async def list_aliases(user: dict = Depends(get_current_user)) -> list[HostAliasResponse]:
    """List the syslog host aliases, each with its addresses and certificate names and when each last sent a log."""
    # Docker containers' logs are the Docker host's (its own row), not the syslog alias's, except for
    # the alias of the local Docker host ('docker'), whose logs are all Docker ones
    activity = get_source_activity()
    seen = activity.by_address(exclude_kinds={KIND_DOCKER})
    docker_seen = activity.last_seen("docker", KIND_DOCKER)
    return await run_db_query(lambda conn: _host_responses(conn, seen=seen, docker_seen=docker_seen))


# At most this many self-reported addresses are listed: syslog senders can make up names and addresses
SELF_REPORTED_LIMIT = 200
# And at most this many names per address (a sender whose lines misparse can report a new one each time)
SELF_REPORTED_NAMES = 10


@router.get("/self-reported", response_model=SelfReportedHostsResponse)
async def list_self_reported_hosts(user: dict = Depends(get_current_user)) -> SelfReportedHostsResponse:
    """
    Addresses with no alias whose logs are shown by the host name they reported, with their names
    and when each last sent a log, for Settings -> Sources to offer as aliases. A name a configured
    host uses is not listed (the Console shows that address by its IP), as in the host lists, nor
    a client certificate name a host alias names (its logs from then on are named by that alias).
    """
    seen = get_source_activity().by_address(exclude_kinds={KIND_DOCKER})

    def _query(conn) -> SelfReportedHostsResponse:
        hidden = set(load_taken_host_names(conn))
        try:
            hidden.update(str(r[0]).lower() for r in conn.execute("SELECT name FROM syslog_host_certificates"))
        except sqlite3.OperationalError:
            pass  # before schema 6
        taken = sorted(hidden)
        try:
            rows = conn.execute(
                """
                SELECT source_ip, last_seen_us, name FROM (
                    SELECT source_ip, last_seen_us, name, ROW_NUMBER() OVER (
                        PARTITION BY source_ip ORDER BY last_seen_us DESC, lower(name), name
                    ) AS rank
                    FROM reported_hosts
                    WHERE source_ip NOT IN (SELECT ip FROM host_aliases)
                      AND lower(name) NOT IN (SELECT value FROM json_each(?))
                ) WHERE rank <= ? ORDER BY source_ip, rank
                """,
                (json.dumps(taken), SELF_REPORTED_NAMES),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []  # before schema 4
        names: dict[str, list[str]] = {}
        newest: dict[str, int] = {}
        for ip, name_seen, name in rows:
            names.setdefault(ip, []).append(name)
            # The address's own newest log when it is known: reported_hosts is written at most once an
            # hour per name, and an alias deleted writes its names back as seen at that moment
            newest[ip] = seen[ip] if ip in seen else max(newest.get(ip, 0), name_seen)
        order = sorted(names, key=lambda ip: (-newest[ip], ip))
        return SelfReportedHostsResponse(
            hosts=[
                SelfReportedHost(ip=ip, names=names[ip], last_seen=us_to_iso(newest[ip]))
                for ip in order[:SELF_REPORTED_LIMIT]
            ],
            truncated=len(order) > SELF_REPORTED_LIMIT,
            limit=SELF_REPORTED_LIMIT,
        )

    return await run_db_query(_query)


def _certificate_host_names(conn, *, keep: Iterable[str] = ()) -> list[str]:
    """
    The names of hosts with a client certificate name, but those in keep. Their logs may come from
    an address another host names (NAT, a relay), so relabelling that address leaves their rows.
    """
    kept = set(keep)
    return [r[0] for r in conn.execute(
        "SELECT alias FROM syslog_hosts WHERE id IN (SELECT host_id FROM syslog_host_certificates) ORDER BY alias"
    ) if r[0] not in kept]


def _batch_update_log_aliases(
    conn, source_ip: str, target_alias: str, batch_size: int = 1000, *, skip_names: Sequence[str] = ()
) -> None:
    """
    Retroactively update or revert source_alias for existing logs in chunked batches.
    Prevents long table locks on large datasets while interleaving concurrent writes.
    Protects Docker logs from being clobbered by Syslog host IP alias updates. Syslog rows named
    one of skip_names (hosts named by their certificate) keep their name.
    """
    if source_ip == "docker":
        log_store.relabel_host(conn, "docker", target_alias, batch_size=batch_size)
    else:
        log_store.relabel_host(
            conn, source_ip, target_alias, docker_rows=False, skip_names=skip_names, batch_size=batch_size
        )


@dataclass
class _HostChange:
    """What a save changed, for the work done after it commits."""
    name: str
    docker: bool = False  # the local Docker host's alias: its logs carry no reported names
    previous: Optional[str] = None  # the host's name before, when it had one and it changed
    added: list[str] = field(default_factory=list)
    relabel: list[str] = field(default_factory=list)  # addresses whose past logs take the name
    removed: list[str] = field(default_factory=list)  # addresses whose past logs go back to the address
    freed: list[str] = field(default_factory=list)  # names no host uses any more
    moved_from: list[str] = field(default_factory=list)  # hosts an address moved here from
    followed: list[Optional[AliasRenameResult]] = field(default_factory=list)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _addresses_of(conn, host_id: int) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT ip FROM syslog_host_addresses WHERE host_id = ? ORDER BY created_at, ip", (host_id,)
    )]


def _certificates_of(conn, host_id: int) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT name FROM syslog_host_certificates WHERE host_id = ? ORDER BY created_at, name", (host_id,)
    )]


async def save_host_alias(
    req: HostAliasCreate,
    background_tasks: BackgroundTasks,
    *,
    move_addresses: bool = False,
    replace_notes: bool = False,
    cap_addresses: bool = True,
) -> HostAliasResponse:
    """
    Save a syslog host alias (the route below, and configuration import) and rename the past logs
    of each address it gained, lost or renamed. Without req.id, a host already called req.alias
    (letter case and surrounding spaces ignored) gets the addresses and certificate names added,
    keeping its name, and its notes when req.notes is blank unless replace_notes. An address or
    certificate name another host names is refused, or with move_addresses taken from it (a host
    left with neither is deleted). Logs are stored without their certificate, so logs already
    received over mutual TLS keep their name when certificate names change. Without
    cap_addresses (configuration import), a host may gain addresses past HOST_ALIAS_MAX_ADDRESSES,
    as the v6 migration lets it, so a file restores every address it holds.
    """
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    change = _HostChange(name=req.alias)

    def _save(conn) -> int:
        if req.id is not None:
            host = conn.execute("SELECT id, alias, notes FROM syslog_hosts WHERE id = ?", (req.id,)).fetchone()
            if host is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="That host alias no longer exists.")
            other = conn.execute(
                "SELECT alias FROM syslog_hosts WHERE lower(trim(alias)) = lower(?) AND id != ?", (req.alias, req.id)
            ).fetchone()
            if other:
                raise _conflict(
                    f"Another host alias is already called '{other[0]}'. Add these addresses to it, or choose a different name."
                )
        else:
            host = conn.execute(
                "SELECT id, alias, notes FROM syslog_hosts WHERE lower(trim(alias)) = lower(?)", (req.alias,)
            ).fetchone()
        before = _addresses_of(conn, host["id"]) if host else []
        target = list(req.ips) if req.id is not None else before + [ip for ip in req.ips if ip not in before]
        # Checked here rather than on the payload, so a host joined over the cap by the v6 migration
        # can still be renamed or lose addresses; checked before the query below, which binds each one
        if cap_addresses and len(target) > HOST_ALIAS_MAX_ADDRESSES and not set(target) <= set(before):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"A host alias can have at most {HOST_ALIAS_MAX_ADDRESSES} addresses, and this would give "
                f"'{req.alias}' {len(target)}. Remove addresses first.",
            )
        held = conn.execute(
            f"""
            SELECT a.ip, a.host_id, h.alias FROM syslog_host_addresses a JOIN syslog_hosts h ON h.id = a.host_id
            WHERE a.ip IN ({','.join('?' * len(target))}) AND a.host_id IS NOT ?
            ORDER BY a.ip
            """,
            (*target, host["id"] if host else None),
        ).fetchall()
        if held and not move_addresses:
            ip, _, owner = held[0]
            raise _conflict(f"{ip} already belongs to the host alias '{owner}'. Remove it there first.")
        change.moved_from = sorted({r[2] for r in held})
        # Certificate names, letter case ignored (the column compares without case)
        before_certs = _certificates_of(conn, host["id"]) if host else []
        before_folded = {n.lower() for n in before_certs}
        if req.id is not None:
            target_certs = list(req.certificate_names)
        else:
            target_certs = before_certs + [n for n in req.certificate_names if n.lower() not in before_folded]
        held_certs = conn.execute(
            f"""
            SELECT c.name, c.host_id, h.alias FROM syslog_host_certificates c JOIN syslog_hosts h ON h.id = c.host_id
            WHERE c.name IN ({','.join('?' * len(target_certs))}) AND c.host_id IS NOT ?
            ORDER BY c.name
            """,
            (*target_certs, host["id"] if host else None),
        ).fetchall()
        if held_certs and not move_addresses:
            cert, _, owner = held_certs[0]
            raise _conflict(
                f"The certificate name '{cert}' already belongs to the host alias '{owner}'. Remove it there first."
            )

        # A host found by its name keeps its spelling: the other addresses' logs already carry it
        name = req.alias if req.id is not None or host is None else host["alias"]
        change.name = name
        # The local Docker host's alias ('docker') may share a host with syslog addresses, as in v5,
        # when the same machine's container logs and syslog carry one name
        change.docker = target == ["docker"] and not target_certs
        renamed = host is not None and host["alias"] != name
        if not change.docker and (host is None or renamed):
            raise_if_alias_used_by_docker(conn, name)

        if host is None:
            host_id = conn.execute(
                "INSERT INTO syslog_hosts (alias, notes, created_at) VALUES (?, ?, ?)", (name, req.notes, now)
            ).lastrowid
        else:
            host_id = host["id"]
            keep_notes = req.id is None and not replace_notes and not (req.notes or "").strip()
            conn.execute(
                "UPDATE syslog_hosts SET alias = ?, notes = ? WHERE id = ?",
                (name, host["notes"] if keep_notes else req.notes, host_id),
            )
        emptied: list[str] = []
        for owner_id in sorted({r[1] for r in held} | {r[1] for r in held_certs}):
            conn.execute(
                f"DELETE FROM syslog_host_addresses WHERE host_id = ? AND ip IN ({','.join('?' * len(held))})",
                (owner_id, *[r[0] for r in held]),
            )
            conn.execute(
                f"DELETE FROM syslog_host_certificates WHERE host_id = ? AND name IN ({','.join('?' * len(held_certs))})",
                (owner_id, *[r[0] for r in held_certs]),
            )
            if not _addresses_of(conn, owner_id) and not _certificates_of(conn, owner_id):
                emptied.append(conn.execute("SELECT alias FROM syslog_hosts WHERE id = ?", (owner_id,)).fetchone()[0])
                conn.execute("DELETE FROM syslog_hosts WHERE id = ?", (owner_id,))
        change.removed = [ip for ip in before if ip not in target]
        if change.removed:
            conn.execute(
                f"DELETE FROM syslog_host_addresses WHERE ip IN ({','.join('?' * len(change.removed))})",
                tuple(change.removed),
            )
        change.added = [ip for ip in target if ip not in before]
        conn.executemany(
            "INSERT INTO syslog_host_addresses (ip, host_id, created_at) VALUES (?, ?, ?)",
            [(ip, host_id, now) for ip in change.added],
        )
        change.relabel = target if renamed else change.added
        target_folded = {n.lower() for n in target_certs}
        for cert in before_certs:
            if cert.lower() not in target_folded:
                conn.execute("DELETE FROM syslog_host_certificates WHERE name = ?", (cert,))
        for cert in target_certs:
            if cert.lower() in before_folded:
                # A kept name takes the spelling sent
                conn.execute("UPDATE syslog_host_certificates SET name = ? WHERE name = ?", (cert, cert))
            else:
                conn.execute(
                    "INSERT INTO syslog_host_certificates (name, host_id, created_at) VALUES (?, ?, ?)",
                    (cert, host_id, now),
                )

        # Rules and views naming the host by its previous alias follow the rename, as do those naming
        # a host whose last address moved here. A first alias rewrites nothing: rules written against
        # the host's HOSTNAME or IP are left as they are.
        old_names = ([host["alias"]] if renamed else []) + emptied
        for old in old_names:
            if not alias_in_use(conn, old, except_host_id=host_id):
                change.followed.append(follow_alias_rename(conn, old, name))
                change.freed.append(old)
        if renamed:
            change.previous = host["alias"]
        conn.commit()
        return host_id

    host_id = await run_db_query(_save)
    await asyncio.to_thread(reload_active_alias_caches)
    for followed in change.followed:
        await reload_after_alias_rename(followed)

    def _run_batch(conn):
        try:
            # A host the address moved from had its logs named by that address too, so they follow it
            skip = _certificate_host_names(conn, keep=[change.name, *change.moved_from])
            for ip in change.relabel:
                _batch_update_log_aliases(conn, ip, change.name, batch_size=1000, skip_names=skip)
            for ip in change.removed:
                _batch_update_log_aliases(conn, ip, ip, batch_size=1000, skip_names=skip)
            if not change.docker:
                follow_reported_names(
                    conn,
                    taken=change.name,
                    freed=change.previous,
                    aliased_ips=[ip for ip in change.added if ip != "docker"],
                    unaliased_ips=[ip for ip in change.removed if ip != "docker"],
                    skip_names=skip,
                )
            for name in change.freed:
                if name != change.previous:
                    follow_reported_names(conn, freed=name)
        except Exception as exc:
            logger.error(f"Background retroactive alias update failed for {change.name}: {exc}")

    schedule_stored_rename(background_tasks, _run_batch)
    return (await run_db_query(lambda conn: _host_responses(conn, [host_id])))[0]


@router.post("", response_model=HostAliasResponse)
async def create_or_update_alias(
    req: HostAliasCreate,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
) -> HostAliasResponse:
    """
    Save a syslog host alias, its addresses and its client certificate names. With id, the host is
    changed and keeps exactly those sent; without, a host of that name gets them added, or a new
    host is made. An address or certificate name another host names is refused. Past logs from
    each address gained, lost or renamed are renamed (logs do not keep their certificate).
    """
    return await save_host_alias(req, background_tasks)


@router.delete("/{host_id}", response_model=MessageResponse)
async def delete_alias(
    host_id: int,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
) -> MessageResponse:
    """Delete a syslog host alias, reverting the past logs of each of its addresses to the address."""
    gone: dict = {}

    def _delete(conn) -> bool:
        host = conn.execute("SELECT alias FROM syslog_hosts WHERE id = ?", (host_id,)).fetchone()
        if host is None:
            return False
        addresses = _addresses_of(conn, host_id)
        conn.execute("DELETE FROM syslog_host_addresses WHERE host_id = ?", (host_id,))
        conn.execute("DELETE FROM syslog_host_certificates WHERE host_id = ?", (host_id,))
        conn.execute("DELETE FROM syslog_hosts WHERE id = ?", (host_id,))
        gone.update(name=host[0], addresses=addresses, followed=None)
        # The host's logs go back to its addresses, so rules and views naming the alias follow to
        # one of them (the first added): a rule names one host
        if addresses and not alias_in_use(conn, host[0]):
            gone["followed"] = follow_alias_rename(conn, host[0], addresses[0])
        conn.commit()
        return True

    if not await run_db_query(_delete):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="That host alias no longer exists.")

    await asyncio.to_thread(reload_active_alias_caches)
    await reload_after_alias_rename(gone["followed"])

    def _run_batch_delete(conn):
        try:
            skip = _certificate_host_names(conn)
            for ip in gone["addresses"]:
                _batch_update_log_aliases(conn, ip, ip, batch_size=1000, skip_names=skip)
            follow_reported_names(
                conn, freed=gone["name"], unaliased_ips=[ip for ip in gone["addresses"] if ip != "docker"],
                skip_names=skip,
            )
        except Exception as exc:
            logger.error(f"Background retroactive alias reversion failed for {gone['name']}: {exc}")

    schedule_stored_rename(background_tasks, _run_batch_delete)
    return MessageResponse(status="ok")
