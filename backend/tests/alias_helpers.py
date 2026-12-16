"""Set or delete the alias of one address through the web UI routes, as the tests did before hosts had several."""

from typing import Any, Optional


async def _host_of(client, ip: str, headers: Optional[dict]) -> Optional[dict[str, Any]]:
    resp = await client.get("/api/aliases", headers=headers)
    assert resp.status_code == 200, resp.text
    for host in resp.json():
        if any(a["ip"] == ip for a in host["addresses"]):
            return host
    return None


async def set_alias(client, ip: str, alias: str, notes: Optional[str] = None, headers: Optional[dict] = None):
    """Name the address: its own host is renamed when it is the only address, otherwise a new or named host gets it."""
    from app.models import normalize_alias_address

    try:
        key = normalize_alias_address(ip)
    except ValueError:
        key = ip
    host = await _host_of(client, key, headers)
    body: dict[str, Any] = {"alias": alias, "notes": notes, "ips": [ip]}
    if host is not None and len(host["addresses"]) == 1:
        body["id"] = host["id"]
    elif host is not None:
        # Take it out of its host first, as saving the old one-address alias did
        rest = [a["ip"] for a in host["addresses"] if a["ip"] != key]
        await client.post("/api/aliases", json={"id": host["id"], "alias": host["alias"], "notes": host["notes"], "ips": rest}, headers=headers)
    return await client.post("/api/aliases", json=body, headers=headers)


async def delete_alias(client, ip: str, headers: Optional[dict] = None):
    """Delete the host alias that names the address (404 when none does)."""
    from app.models import normalize_alias_address

    try:
        key = normalize_alias_address(ip)
    except ValueError:
        key = ip
    host = await _host_of(client, key, headers)
    return await client.delete(f"/api/aliases/{host['id'] if host else 0}", headers=headers)


def flat_aliases(hosts: list[dict]) -> list[dict]:
    """The list response as one row per address (ip, alias, notes, last_seen), as it was before hosts."""
    return [
        {"ip": a["ip"], "alias": h["alias"], "notes": h["notes"], "last_seen": a["last_seen"], "id": h["id"]}
        for h in hosts for a in h["addresses"]
    ]
