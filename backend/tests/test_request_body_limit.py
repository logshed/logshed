"""
No request can fill the memory: a body over the limit is refused (413) before it is read, by its
Content-Length, or while it is read when it has none. Imports get a larger limit; log ingest and
MCP check their own (test_ingest_api.py, test_mcp_server.py).
"""

import json
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.deps import SESSION_COOKIE_NAME
from app.core.migrations import run_migrations
from app.core.security import create_session_token, reset_crypto_cache
from app.main import IMPORT_MAX_BODY_BYTES, MAX_BODY_BYTES, create_app

CHUNK = 64 * 1024
IMPORT_PATHS = [
    "/api/config/import",
    "/api/config/import/preview",
    "/api/alerts/import",
    "/api/alerts/rules/import",
    "/api/drop-rules/import",
    "/api/severity-rules/import",
]


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "logs.db"))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    reset_crypto_cache()
    run_migrations(tmp_path / "logs.db")


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="http://testserver",
        headers={"X-Requested-With": "XMLHttpRequest", "Content-Type": "application/json"},
    ) as ac:
        yield ac


@pytest.fixture
def session_headers() -> dict:
    return {"Cookie": f"{SESSION_COOKIE_NAME}={create_session_token(user_id=1)}"}


class Body:
    """A chunked body (no Content-Length) that counts what the server took of it."""

    def __init__(self, size: int):
        self.size = size
        self.sent = 0

    async def __aiter__(self):
        while self.sent < self.size:
            chunk = min(CHUNK, self.size - self.sent)
            self.sent += chunk
            yield b" " * chunk


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/auth/login", "/api/auth/setup", "/api/settings", "/api/logs/delete"])
async def test_oversized_body_is_refused_without_reading_it(client: AsyncClient, path: str):
    body = Body(50 * MAX_BODY_BYTES)
    res = await client.post(path, content=body, headers={"Content-Length": str(body.size)})
    assert res.status_code == 413
    assert "1 MiB" in res.json()["detail"]
    assert body.sent == 0
    # The refusal carries the same headers as every other answer
    assert res.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.asyncio
async def test_oversized_chunked_body_is_refused_while_it_is_read(client: AsyncClient):
    body = Body(50 * MAX_BODY_BYTES)
    res = await client.post("/api/auth/login", content=body)
    assert "content-length" not in res.request.headers
    assert res.status_code == 413
    assert "1 MiB" in res.json()["detail"]
    assert body.sent <= MAX_BODY_BYTES + CHUNK


@pytest.mark.asyncio
@pytest.mark.parametrize("chunked", [False, True])
async def test_body_of_exactly_the_limit_is_read(client: AsyncClient, chunked: bool):
    body = b'{"password": "wrong-password"}'.ljust(MAX_BODY_BYTES)

    async def one_chunk():
        yield body

    res = await client.post("/api/auth/login", content=one_chunk() if chunked else body)
    # Read and answered by the route, as no admin account exists yet
    assert res.status_code not in (413, 422), res.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path", IMPORT_PATHS)
async def test_imports_take_a_larger_body_up_to_their_own_limit(
    client: AsyncClient, session_headers: dict, path: str
):
    res = await client.post(path, content=b"[]".ljust(IMPORT_MAX_BODY_BYTES), headers=session_headers)
    # The route read it (an empty list is not a valid file for every import)
    assert res.status_code in (200, 400, 422), res.text
    body = Body(IMPORT_MAX_BODY_BYTES + 1)
    res = await client.post(path, content=body, headers={**session_headers, "Content-Length": str(body.size)})
    assert res.status_code == 413
    assert "10 MiB" in res.json()["detail"]
    assert body.sent == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("path", IMPORT_PATHS)
async def test_imports_check_the_session_before_reading_the_file(client: AsyncClient, path: str):
    """Parsing a large file costs far more memory than its size, so only a signed-in user can send one."""
    for headers in ({}, {"Cookie": f"{SESSION_COOKIE_NAME}=not-a-session"}):
        body = Body(IMPORT_MAX_BODY_BYTES)
        res = await client.post(path, content=body, headers=headers)
        assert res.status_code == 401
        assert body.sent == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["alerts/rules", "drop-rules", "severity-rules"])
async def test_a_rule_import_over_the_general_limit_is_applied(client: AsyncClient, session_headers: dict, kind: str):
    field = "match_pattern" if kind == "alerts/rules" else "app_pattern"
    rules = [{"name": f"rule {i}", field: f"text-{i}", "new_severity": 6, "ignored": "x" * 20_000} for i in range(80)]
    content = json.dumps(rules)
    assert len(content) > MAX_BODY_BYTES
    res = await client.post(f"/api/{kind}/import", content=content, headers=session_headers)
    assert res.status_code == 200, res.text
    exported = await client.get(f"/api/{kind}/export", headers=session_headers)
    assert "rule 79" in exported.text


@pytest.mark.asyncio
@pytest.mark.parametrize("chunked", [False, True])
async def test_a_refusal_can_be_read_by_an_allowed_origin(monkeypatch, chunked: bool):
    monkeypatch.setenv("CORS_ORIGINS", "https://logs.example")
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://testserver") as client:
        body = Body(2 * MAX_BODY_BYTES)
        headers = {"Origin": "https://logs.example", "X-Requested-With": "x", "Content-Type": "application/json"}
        if not chunked:
            headers["Content-Length"] = str(body.size)
        res = await client.post("/api/auth/login", content=body, headers=headers)
    assert res.status_code == 413
    assert res.headers["Access-Control-Allow-Origin"] == "https://logs.example"


@pytest.mark.asyncio
async def test_a_large_configuration_export_can_be_imported(client: AsyncClient, session_headers: dict):
    """An exported configuration file over the general limit is read back."""
    exported = await client.post("/api/config/export", json={}, headers=session_headers)
    assert exported.status_code == 200, exported.text
    file = exported.json()
    file["padding"] = "x" * (2 * MAX_BODY_BYTES)
    res = await client.post(
        "/api/config/import/preview", content=json.dumps({"file": file}), headers=session_headers
    )
    assert res.status_code == 200, res.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/v1/ingest", "/mcp", "/api/v1/mcp", "/api/v1/mcp/messages"])
async def test_ingest_and_mcp_check_the_token_and_not_the_general_limit(client: AsyncClient, path: str):
    body = Body(2 * MAX_BODY_BYTES)
    res = await client.post(path, content=body, headers={"Content-Length": str(body.size)})
    assert res.status_code != 413
    assert body.sent == 0
