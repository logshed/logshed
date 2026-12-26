"""
Tests for OpenID Connect login: configuration, discovery, the outbound address checks, the token
exchange, ID token and group checks, the sign-in routes and the password-login switch. The
identity provider is a fake answering on an httpx MockTransport.
"""

import base64
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from httpx import ASGITransport, AsyncClient

from app.core import lifecycle, oidc
from app.core.config import invalidate_settings_cache
from app.core.migrations import run_migrations
from app.core.rate_limiter import (
    WarningThrottle,
    login_rate_limiter,
    oidc_callback_limiter,
    oidc_callback_warnings,
    oidc_start_limiter,
)
from app.core.security import (
    OIDC_STATE_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    get_or_create_master_key,
    hash_password,
    open_oidc_state,
    reset_crypto_cache,
    seal_oidc_state,
)
from app.core.tls_policy import HYBRID_ONLY_HINT
from app.main import create_app
from tests.db_helpers import open_db

BACKEND_DIR = Path(__file__).resolve().parents[1]
HYBRID_CONF = BACKEND_DIR.parent / "openssl-hybrid-only.cnf"

APP_URL = "https://logshed.example.com"
ISSUER = "https://idp.example.com"
CLIENT_ID = "logshed"
CLIENT_SECRET = "not-a-real-" + "secret-value"
PASSWORD = "correct horse battery staple"


class FakeProvider:
    """A minimal OpenID provider: discovery, JWKS, token and UserInfo endpoints, with knobs for each fault."""

    def __init__(self, issuer: str = ISSUER, alg: str = "RS256") -> None:
        self.issuer = issuer
        self.doc_issuer = issuer
        self.alg = alg
        self.keys: dict[str, tuple[object, dict]] = {}
        self.kid = self.add_key(alg)
        self.auth_methods: list[str] | None = ["client_secret_basic", "client_secret_post"]
        self.requests: list[httpx.Request] = []
        self.pending: dict[str, dict] = {}  # code -> authorization request
        self.claims_override: dict = {}
        self.userinfo: dict = {}
        self.sign_alg: str | None = None
        self.sign_key: object = None
        self.discovery_status = 200
        self.extra_discovery: dict = {}

    def add_key(self, alg: str) -> str:
        kid = f"{alg.lower()}-{len(self.keys) + 1}"
        if alg.startswith(("RS", "PS")):
            private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            public_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
        elif alg == "ES256":
            private = ec.generate_private_key(ec.SECP256R1())
            public_jwk = jwt.algorithms.ECAlgorithm.to_jwk(private.public_key(), as_dict=True)
        else:
            private = ed25519.Ed25519PrivateKey.generate()
            public_jwk = jwt.algorithms.OKPAlgorithm.to_jwk(private.public_key(), as_dict=True)
        public_jwk.update({"kid": kid, "use": "sig", "alg": alg})
        self.keys[kid] = (private, public_jwk)
        return kid

    @property
    def base(self) -> str:
        return self.issuer.rstrip("/")

    def discovery(self) -> dict:
        doc = {
            "issuer": self.doc_issuer,
            "authorization_endpoint": f"{self.base}/authorize",
            "token_endpoint": f"{self.base}/token",
            "jwks_uri": f"{self.base}/jwks",
            "userinfo_endpoint": f"{self.base}/userinfo",
            "code_challenge_methods_supported": ["S256"],
        }
        if self.auth_methods is not None:
            doc["token_endpoint_auth_methods_supported"] = self.auth_methods
        doc.update(self.extra_discovery)
        return doc

    def authorize(self, location: str) -> tuple[str, str]:
        """Play the user signing in: returns (code, state) for the callback."""
        params = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
        code = f"code-{len(self.pending) + 1}"
        self.pending[code] = params
        return code, params["state"]

    def id_token(self, auth: dict) -> str:
        now = int(time.time())
        claims = {
            "iss": self.doc_issuer,
            "sub": "user-1",
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 300,
            "nonce": auth["nonce"],
            "preferred_username": "ben",
        }
        claims.update(self.claims_override)
        claims = {k: v for k, v in claims.items() if v is not None}
        if self.sign_alg is not None:
            return jwt.encode(claims, self.sign_key, algorithm=self.sign_alg, headers={"kid": self.kid})
        private, public_jwk = self.keys[self.kid]
        return jwt.encode(claims, private, algorithm=public_jwk["alg"], headers={"kid": self.kid})

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(self.discovery_status, json=self.discovery())
        if path.endswith("/jwks"):
            return httpx.Response(200, json={"keys": [jwk for _, jwk in self.keys.values()]})
        if path.endswith("/token"):
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            auth = self.pending.get(form.get("code", ""))
            if auth is None or form.get("redirect_uri") != auth["redirect_uri"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=")
            if challenge.decode() != auth["code_challenge"]:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "PKCE"})
            return httpx.Response(200, json={"id_token": self.id_token(auth), "access_token": "at-1", "token_type": "Bearer"})
        if path.endswith("/userinfo"):
            if request.headers.get("authorization") != "Bearer at-1":
                return httpx.Response(401)
            return httpx.Response(200, json={"sub": "user-1", **self.userinfo})
        return httpx.Response(404)

    def token_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith("/token")]


@pytest.fixture(autouse=True)
def oidc_env(tmp_path: Path, monkeypatch):
    login_rate_limiter.reset()
    for limiter in (oidc_start_limiter, oidc_callback_limiter, oidc_callback_warnings):
        limiter.reset()
    reset_crypto_cache()
    oidc.clear_caches()
    monkeypatch.setattr(oidc, "_last_reason", None)
    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    for name in list(os.environ):
        if name.startswith("OIDC_") or name in ("APP_URL", "app_url"):
            monkeypatch.delenv(name)
    run_migrations(db_file)
    get_or_create_master_key(key_file)
    with open_db(db_file) as conn:
        conn.execute(
            "INSERT INTO admin_auth (id, password_hash, created_at, updated_at) VALUES (1, ?, 'now', 'now')",
            (hash_password(PASSWORD),),
        )
        conn.commit()
    invalidate_settings_cache()
    yield db_file
    invalidate_settings_cache()
    oidc.clear_caches()
    login_rate_limiter.reset()
    for limiter in (oidc_start_limiter, oidc_callback_limiter, oidc_callback_warnings):
        limiter.reset()
    reset_crypto_cache()


def configure(monkeypatch, secret: str | None = CLIENT_SECRET, app_url: str | None = APP_URL, **extra: str) -> None:
    monkeypatch.setenv("OIDC_ISSUER_URL", extra.pop("issuer", ISSUER))
    monkeypatch.setenv("OIDC_CLIENT_ID", CLIENT_ID)
    if secret:
        monkeypatch.setenv("OIDC_CLIENT_SECRET", secret)
    if app_url:
        monkeypatch.setenv("APP_URL", app_url)
    for name, value in extra.items():
        monkeypatch.setenv(f"OIDC_{name.upper()}", value)
    invalidate_settings_cache()


@pytest.fixture
def provider(monkeypatch) -> FakeProvider:
    fake = FakeProvider()
    monkeypatch.setattr(
        oidc, "_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake.handle), follow_redirects=False),
    )
    return fake


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url=APP_URL,
        headers={"X-Requested-With": "XMLHttpRequest"},
    ) as ac:
        yield ac


async def sign_in(client: AsyncClient, provider: FakeProvider, state: str | None = None) -> httpx.Response:
    start = await client.get("/api/auth/oidc/login")
    assert start.status_code == 302, start.text
    code, real_state = provider.authorize(start.headers["location"])
    return await client.get("/api/auth/oidc/callback", params={"code": code, "state": state or real_state})


def error_code(response: httpx.Response) -> str | None:
    assert response.status_code == 302
    params = parse_qs(urlsplit(response.headers["location"]).query)
    return params.get("oidc_error", [None])[0]


async def assert_signed_in(client: AsyncClient, response: httpx.Response) -> None:
    assert response.status_code == 302 and response.headers["location"] == "/", response.headers.get("location")
    assert SESSION_COOKIE_NAME in response.cookies
    status = (await client.get("/api/auth/status")).json()
    assert status["authenticated"] is True


# --- Configuration ----------------------------------------------------------------------------

class TestConfiguration:
    def test_off_without_variables(self):
        assert oidc.get_oidc_config() is None
        assert oidc.oidc_config_problem() is None

    def test_off_with_a_reason_when_incomplete(self, monkeypatch, caplog):
        monkeypatch.setenv("OIDC_ISSUER_URL", ISSUER)
        assert oidc.get_oidc_config() is None
        assert "OIDC_CLIENT_ID" in caplog.text and "Password login stays on" in caplog.text

    def test_off_without_app_url(self, monkeypatch):
        configure(monkeypatch, app_url=None)
        assert oidc.get_oidc_config() is None
        assert "APP_URL" in oidc.oidc_config_problem()

    def test_off_with_a_non_http_issuer(self, monkeypatch):
        configure(monkeypatch, issuer="ftp://idp.example.com")
        assert oidc.get_oidc_config() is None

    def test_defaults_and_parsing(self, monkeypatch):
        configure(monkeypatch, app_url=APP_URL + "/", scopes="profile,groups", allowed_groups=" admins, ops ,,")
        config = oidc.get_oidc_config()
        assert config.redirect_uri == APP_URL + "/api/auth/oidc/callback"
        assert config.scopes == "openid profile groups"
        assert config.allowed_groups == ("admins", "ops")
        assert config.groups_claim == "groups"
        assert config.provider_name == "Single Sign-On"
        assert not config.disable_password_login and not config.auto_redirect

    def test_claim_at_dotted_path(self):
        claims = {"realm_access": {"roles": ["admin"]}, "a.b": "flat"}
        assert oidc.claim_at_path(claims, "realm_access.roles") == ["admin"]
        assert oidc.claim_at_path(claims, "a.b") == "flat"
        assert oidc.claim_at_path(claims, "realm_access.missing") is None


class TestStateCookie:
    def test_round_trip_and_tampering(self):
        values = oidc.new_login_state()
        sealed = seal_oidc_state(values)
        assert open_oidc_state(sealed) == values
        assert open_oidc_state(sealed[:-2] + ("AA" if not sealed.endswith("AA") else "BB")) is None
        assert open_oidc_state(None) is None

    def test_expired(self):
        assert open_oidc_state(seal_oidc_state(oidc.new_login_state(), duration_seconds=-1)) is None


# --- Discovery and outbound checks -------------------------------------------------------------

class TestDiscovery:
    @pytest.mark.asyncio
    async def test_trailing_slash_issuer_tolerated_and_iss_checked_strictly(self, monkeypatch, provider, client):
        # Authentik: the document's issuer ends in a slash; the variable may not
        provider.issuer = provider.doc_issuer = ISSUER + "/application/o/logshed/"
        configure(monkeypatch, issuer=ISSUER + "/application/o/logshed")
        await assert_signed_in(client, await sign_in(client, provider))
        # A token naming the issuer without the slash is refused
        oidc.clear_caches()
        provider.claims_override = {"iss": ISSUER + "/application/o/logshed"}
        assert error_code(await sign_in(client, provider)) == "token_invalid"

    @pytest.mark.asyncio
    async def test_issuer_mismatch_refused(self, monkeypatch, provider):
        configure(monkeypatch)
        provider.doc_issuer = "https://other.example.com"
        with pytest.raises(oidc.OIDCError) as err:
            await oidc.get_discovery(oidc.get_oidc_config())
        assert err.value.code == "provider_config"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("issuer", ["http://169.254.169.254", "http://[fe80::1]:9000", "http://169.254.10.2"])
    async def test_metadata_and_link_local_refused_without_a_request(self, monkeypatch, provider, issuer):
        configure(monkeypatch, issuer=issuer)
        with pytest.raises(oidc.OIDCError) as err:
            await oidc.get_discovery(oidc.get_oidc_config())
        assert err.value.code == "provider_config"
        assert provider.requests == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("issuer", ["http://192.168.1.10:9091", "http://127.0.0.1:9091", "http://10.0.0.5"])
    async def test_private_and_loopback_allowed(self, monkeypatch, provider, issuer):
        provider.issuer = provider.doc_issuer = issuer
        configure(monkeypatch, issuer=issuer)
        doc = await oidc.get_discovery(oidc.get_oidc_config())
        assert doc["issuer"] == issuer

    @pytest.mark.asyncio
    async def test_endpoint_must_be_http(self, monkeypatch, provider):
        configure(monkeypatch)
        provider.extra_discovery = {"jwks_uri": "file:///etc/passwd"}
        with pytest.raises(oidc.OIDCError, match="jwks_uri"):
            await oidc.get_discovery(oidc.get_oidc_config())

    @pytest.mark.asyncio
    async def test_redirects_followed_within_origin_only(self, monkeypatch):
        configure(monkeypatch)
        hops = {"/.well-known/openid-configuration": f"{ISSUER}/moved"}
        fake = FakeProvider()

        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.path in hops:
                return httpx.Response(302, headers={"location": hops[request.url.path]})
            if request.url.path == "/moved":
                return httpx.Response(200, json=fake.discovery())
            return httpx.Response(404)

        monkeypatch.setattr(oidc, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        assert (await oidc.get_discovery(oidc.get_oidc_config()))["issuer"] == ISSUER
        oidc.clear_caches()
        hops["/.well-known/openid-configuration"] = "https://evil.example.net/doc"
        with pytest.raises(oidc.OIDCError, match="another site"):
            await oidc.get_discovery(oidc.get_oidc_config())

    @pytest.mark.asyncio
    async def test_failure_is_remembered_briefly(self, monkeypatch, provider):
        configure(monkeypatch)
        provider.discovery_status = 502
        for _ in range(3):
            with pytest.raises(oidc.OIDCError) as err:
                await oidc.get_discovery(oidc.get_oidc_config())
            # The proxy in front of a provider that is down
            assert err.value.code == "unreachable"
        assert len(provider.requests) == 1
        oidc.clear_caches()
        provider.discovery_status = 404
        with pytest.raises(oidc.OIDCError) as err:
            await oidc.get_discovery(oidc.get_oidc_config())
        assert err.value.code == "provider_error"

    @pytest.mark.asyncio
    async def test_failure_after_a_timeout_is_remembered(self, monkeypatch):
        # Stamped when the request failed: a timeout lasts as long as the memory
        configure(monkeypatch)
        clock = [1000.0]
        monkeypatch.setattr(oidc.time, "monotonic", lambda: clock[0])
        calls = []

        def slow(request):
            calls.append(request)
            clock[0] += oidc.REQUEST_TIMEOUT_SECONDS
            raise httpx.ConnectTimeout("timed out", request=request)

        monkeypatch.setattr(oidc, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(slow)))
        for _ in range(2):
            with pytest.raises(oidc.OIDCError):
                await oidc.get_discovery(oidc.get_oidc_config())
        assert len(calls) == 1

    @pytest.mark.asyncio
    async def test_unreachable_provider(self, monkeypatch):
        configure(monkeypatch)

        def refuse(request):
            raise httpx.ConnectError("connection refused", request=request)

        monkeypatch.setattr(oidc, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
        with pytest.raises(oidc.OIDCError) as err:
            await oidc.get_discovery(oidc.get_oidc_config())
        assert err.value.code == "unreachable"


# --- The sign-in flow -------------------------------------------------------------------------

class TestSignIn:
    @pytest.mark.asyncio
    async def test_confidential_client_secret_basic(self, monkeypatch, provider, client, caplog):
        configure(monkeypatch)
        caplog.set_level("INFO", logger="app.api.auth")
        await assert_signed_in(client, await sign_in(client, provider))
        token_request = provider.token_requests()[0]
        expected = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        assert token_request.headers["authorization"] == f"Basic {expected}"
        assert b"client_secret" not in token_request.content
        assert "OIDC sign-in: 'ben' (sub 'user-1')" in caplog.text

    @pytest.mark.asyncio
    async def test_authorization_request(self, monkeypatch, provider, client):
        configure(monkeypatch, scopes="openid profile email groups")
        start = await client.get("/api/auth/oidc/login")
        params = {k: v[0] for k, v in parse_qs(urlsplit(start.headers["location"]).query).items()}
        assert start.headers["location"].startswith(f"{ISSUER}/authorize?")
        assert params["response_type"] == "code" and params["response_mode"] == "query"
        assert params["code_challenge_method"] == "S256"
        assert params["redirect_uri"] == APP_URL + "/api/auth/oidc/callback"
        assert params["scope"] == "openid profile email groups"
        cookie = start.headers["set-cookie"]
        assert OIDC_STATE_COOKIE_NAME in cookie and "HttpOnly" in cookie and "Path=/api/auth/oidc" in cookie
        assert "samesite=lax" in cookie.lower() and "Secure" in cookie

    @pytest.mark.asyncio
    async def test_secret_with_reserved_characters_is_form_encoded(self, monkeypatch, provider, client):
        configure(monkeypatch, secret="a b:c+d")
        await assert_signed_in(client, await sign_in(client, provider))
        header = provider.token_requests()[0].headers["authorization"]
        assert base64.b64decode(header.split()[1]).decode() == f"{CLIENT_ID}:a+b%3Ac%2Bd"

    @pytest.mark.asyncio
    async def test_confidential_client_secret_post(self, monkeypatch, provider, client):
        provider.auth_methods = ["client_secret_post"]
        configure(monkeypatch)
        await assert_signed_in(client, await sign_in(client, provider))
        token_request = provider.token_requests()[0]
        assert "authorization" not in token_request.headers
        form = parse_qs(token_request.content.decode())
        assert form["client_id"] == [CLIENT_ID] and form["client_secret"] == [CLIENT_SECRET]

    @pytest.mark.asyncio
    async def test_public_client_uses_pkce_without_a_secret(self, monkeypatch, provider, client):
        configure(monkeypatch, secret=None)
        await assert_signed_in(client, await sign_in(client, provider))
        token_request = provider.token_requests()[0]
        form = parse_qs(token_request.content.decode())
        assert "authorization" not in token_request.headers
        assert form["client_id"] == [CLIENT_ID] and "client_secret" not in form and form["code_verifier"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("alg", ["ES256", "PS256", "EdDSA"])
    async def test_other_asymmetric_algorithms_accepted(self, monkeypatch, provider, client, alg):
        provider.kid = provider.add_key(alg)
        configure(monkeypatch)
        await assert_signed_in(client, await sign_in(client, provider))

    @pytest.mark.asyncio
    async def test_unsigned_token_refused(self, monkeypatch, provider, client):
        configure(monkeypatch)
        provider.sign_alg, provider.sign_key = "none", None
        assert error_code(await sign_in(client, provider)) == "token_invalid"

    @pytest.mark.asyncio
    async def test_hmac_token_signed_with_the_client_secret_refused(self, monkeypatch, provider, client):
        configure(monkeypatch)
        provider.sign_alg, provider.sign_key = "HS256", CLIENT_SECRET.ljust(32, "x")
        assert error_code(await sign_in(client, provider)) == "token_invalid"

    @pytest.mark.asyncio
    async def test_bad_signature_refused(self, monkeypatch, provider, client):
        configure(monkeypatch)
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        provider.sign_alg, provider.sign_key = "RS256", other
        assert error_code(await sign_in(client, provider)) == "token_invalid"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("override", [
        {"aud": "another-client"},
        {"iss": "https://evil.example.com"},
        {"exp": int(time.time()) - 600},
        {"nonce": "not-this-login"},
        {"nonce": None},
        {"aud": [CLIENT_ID, "other"], "azp": "other"},
    ])
    async def test_wrong_claims_refused(self, monkeypatch, provider, client, override):
        configure(monkeypatch)
        provider.claims_override = override
        response = await sign_in(client, provider)
        assert error_code(response) == "token_invalid"
        assert SESSION_COOKIE_NAME not in response.cookies

    @pytest.mark.asyncio
    async def test_wrong_state_refused(self, monkeypatch, provider, client):
        configure(monkeypatch)
        assert error_code(await sign_in(client, provider, state="forged")) == "state"
        assert provider.token_requests() == []

    @pytest.mark.asyncio
    async def test_missing_state_cookie_refused(self, monkeypatch, provider, client):
        configure(monkeypatch)
        start = await client.get("/api/auth/oidc/login")
        code, state = provider.authorize(start.headers["location"])
        client.cookies.clear()
        response = await client.get("/api/auth/oidc/callback", params={"code": code, "state": state})
        assert error_code(response) == "state"

    @pytest.mark.asyncio
    async def test_provider_error_shown(self, monkeypatch, provider, client, caplog):
        configure(monkeypatch)
        start = await client.get("/api/auth/oidc/login")
        _, state = provider.authorize(start.headers["location"])
        response = await client.get(
            "/api/auth/oidc/callback",
            params={"error": "access_denied", "error_description": "no\nforged line", "state": state},
        )
        assert error_code(response) == "provider_denied"
        assert "no\\nforged line" in caplog.text

    @pytest.mark.asyncio
    async def test_error_without_this_browsers_state_is_not_logged(self, monkeypatch, provider, client, caplog):
        # Anyone can call the callback: only the provider this browser was sent to may write to the log
        configure(monkeypatch)
        response = await client.get("/api/auth/oidc/callback", params={"error": "x", "error_description": "attacker text"})
        assert error_code(response) == "state"
        assert "attacker text" not in caplog.text

    @pytest.mark.asyncio
    async def test_non_ascii_state_is_refused_not_an_error(self, monkeypatch, provider, client):
        configure(monkeypatch)
        await client.get("/api/auth/oidc/login")
        response = await client.get("/api/auth/oidc/callback", params={"code": "c", "state": "\u00e9"})
        assert error_code(response) == "state"

    @pytest.mark.asyncio
    async def test_routes_are_rate_limited_per_address(self, monkeypatch, provider, client):
        configure(monkeypatch)
        for _ in range(20):
            await client.get("/api/auth/oidc/login")
        assert error_code(await client.get("/api/auth/oidc/login")) == "rate_limited"
        assert len(provider.requests) == 1  # the discovery document, once

    @pytest.mark.asyncio
    async def test_callbacks_without_this_browsers_sign_in_do_not_use_up_the_limit(self, monkeypatch, provider, client):
        # Behind a proxy not in TRUSTED_PROXIES every visitor shares one address: a scanner calling
        # the callback must not lock the admin out of single sign-on.
        configure(monkeypatch)
        for _ in range(25):
            assert error_code(await client.get("/api/auth/oidc/callback", params={"code": "c", "state": "s"})) == "state"
        await assert_signed_in(client, await sign_in(client, provider))

    @pytest.mark.asyncio
    async def test_a_sign_in_under_way_completes_after_other_visitors_starts(self, monkeypatch, provider, client):
        configure(monkeypatch)
        start = await client.get("/api/auth/oidc/login")
        code, state = provider.authorize(start.headers["location"])
        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url=APP_URL) as other:
            for _ in range(20):
                last = await other.get("/api/auth/oidc/login")
            assert error_code(last) == "rate_limited"
        await assert_signed_in(client, await client.get("/api/auth/oidc/callback", params={"code": code, "state": state}))

    @pytest.mark.asyncio
    async def test_the_callback_has_a_limit_of_its_own(self, monkeypatch, provider, client):
        configure(monkeypatch)
        start = await client.get("/api/auth/oidc/login")
        _, state = provider.authorize(start.headers["location"])
        cookie = start.cookies[OIDC_STATE_COOKIE_NAME]
        codes = []
        for _ in range(21):
            client.cookies.set(OIDC_STATE_COOKIE_NAME, cookie, domain=urlsplit(APP_URL).hostname, path="/api/auth/oidc")
            codes.append(error_code(await client.get("/api/auth/oidc/callback", params={"code": "bad", "state": state})))
        assert "rate_limited" not in codes[:20] and codes[20] == "rate_limited"

    @pytest.mark.asyncio
    async def test_anonymous_callbacks_store_one_warning_a_minute_with_a_count(self, monkeypatch, provider, client, caplog):
        now = [1000.0]
        monkeypatch.setattr("app.api.auth.oidc_callback_warnings", WarningThrottle(clock=lambda: now[0]))
        configure(monkeypatch)

        def refusals() -> list[str]:
            return [r.getMessage() for r in caplog.records if "OIDC sign-in refused" in r.getMessage()]

        for _ in range(500):
            await client.get("/api/auth/oidc/callback", params={"state": "x"})
        assert len(refusals()) == 1 and "more like this" not in refusals()[0]
        # Another reason is not hidden by the flood
        await sign_in(client, provider, state="forged")
        assert len(refusals()) == 2 and "does not match" in refusals()[1]
        client.cookies.clear()
        now[0] += 60
        await client.get("/api/auth/oidc/callback", params={"state": "x"})
        assert len(refusals()) == 3 and refusals()[2].endswith("(499 more like this since the last such warning)")

    @pytest.mark.asyncio
    async def test_every_refusal_with_a_cause_of_its_own_is_logged(self, monkeypatch, provider, client, caplog):
        configure(monkeypatch, allowed_groups="admins")
        for group in ("guests", "visitors"):
            provider.claims_override = {"groups": [group]}
            assert error_code(await sign_in(client, provider)) == "group_denied"
            assert group in caplog.text

    @pytest.mark.asyncio
    async def test_provider_text_in_names_stays_on_one_log_line(self, monkeypatch, provider, client, caplog):
        configure(monkeypatch)
        caplog.set_level("INFO", logger="app.api.auth")
        provider.claims_override = {"preferred_username": "eve\nFAKE LINE"}
        await assert_signed_in(client, await sign_in(client, provider))
        assert "FAKE LINE" in caplog.text
        assert all("FAKE LINE" not in line or "OIDC sign-in" in line for line in caplog.text.splitlines())

    @pytest.mark.asyncio
    async def test_key_rotation_refetches_the_key_set(self, monkeypatch, provider, client):
        configure(monkeypatch)
        await assert_signed_in(client, await sign_in(client, provider))
        provider.kid = provider.add_key("RS256")
        monkeypatch.setattr(oidc, "JWKS_REFRESH_MIN_SECONDS", 0)
        client.cookies.clear()
        await assert_signed_in(client, await sign_in(client, provider))

    @pytest.mark.asyncio
    async def test_login_from_another_address_goes_to_the_app_url_first(self, monkeypatch, provider):
        configure(monkeypatch)
        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://192.168.1.20:8080") as lan:
            first = await lan.get("/api/auth/oidc/login")
            assert first.headers["location"] == APP_URL + "/api/auth/oidc/login?hop=1"
            assert OIDC_STATE_COOKIE_NAME not in first.headers.get("set-cookie", "")
            # A proxy that rewrites Host does not loop
            second = await lan.get("/api/auth/oidc/login?hop=1")
            assert second.headers["location"].startswith(f"{ISSUER}/authorize?")

    @pytest.mark.asyncio
    async def test_routes_when_off(self, client):
        response = await client.get("/api/auth/oidc/login")
        assert error_code(response) == "disabled"

    @pytest.mark.asyncio
    async def test_no_sign_in_before_setup(self, monkeypatch, provider, client, oidc_env):
        configure(monkeypatch)
        with open_db(oidc_env) as conn:
            conn.execute("DELETE FROM admin_auth")
            conn.commit()
        response = await client.get("/api/auth/oidc/login")
        assert response.headers["location"] == "/"
        assert provider.requests == []

    @pytest.mark.asyncio
    async def test_unreachable_provider_shown(self, monkeypatch, client):
        configure(monkeypatch)

        def refuse(request):
            raise httpx.ConnectError("connection refused", request=request)

        monkeypatch.setattr(oidc, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
        assert error_code(await client.get("/api/auth/oidc/login")) == "unreachable"


class TestUserName:
    @pytest.mark.asyncio
    async def test_name_from_userinfo_when_the_id_token_has_none(self, monkeypatch, provider, client, caplog):
        # Authelia's ID tokens carry only sub
        configure(monkeypatch)
        caplog.set_level("INFO", logger="app.api.auth")
        provider.claims_override = {"preferred_username": None}
        provider.userinfo = {"preferred_username": "alice"}
        await assert_signed_in(client, await sign_in(client, provider))
        assert "OIDC sign-in: 'alice' (sub 'user-1')" in caplog.text

    @pytest.mark.asyncio
    async def test_a_failed_name_lookup_does_not_stop_the_sign_in(self, monkeypatch, provider, client, caplog):
        configure(monkeypatch)
        caplog.set_level("INFO", logger="app.api.auth")
        provider.claims_override = {"preferred_username": None}
        provider.userinfo = {"sub": "someone-else"}
        await assert_signed_in(client, await sign_in(client, provider))
        assert "OIDC sign-in: 'user-1' (sub 'user-1')" in caplog.text

    @pytest.mark.asyncio
    async def test_refused_user_named_from_userinfo(self, monkeypatch, provider, client, caplog):
        configure(monkeypatch, allowed_groups="admins")
        provider.claims_override = {"preferred_username": None}
        provider.userinfo = {"preferred_username": "guest", "groups": ["users"]}
        assert error_code(await sign_in(client, provider)) == "group_denied"
        assert "User 'guest' is in none of the allowed groups ['admins']: the 'groups' claim holds ['users']." in caplog.text
        # One UserInfo request serves both the groups and the name
        assert len([r for r in provider.requests if r.url.path.endswith("/userinfo")]) == 1


class TestGroups:
    @pytest.mark.asyncio
    async def test_groups_in_the_id_token(self, monkeypatch, provider, client):
        configure(monkeypatch, allowed_groups="admins")
        provider.claims_override = {"groups": ["users", "admins"]}
        await assert_signed_in(client, await sign_in(client, provider))
        assert not [r for r in provider.requests if r.url.path.endswith("/userinfo")]

    @pytest.mark.asyncio
    async def test_groups_only_from_userinfo(self, monkeypatch, provider, client):
        # Authelia's default: groups come from UserInfo, not the ID token
        configure(monkeypatch, allowed_groups="admins")
        provider.userinfo = {"groups": ["admins"]}
        await assert_signed_in(client, await sign_in(client, provider))

    @pytest.mark.asyncio
    async def test_dotted_groups_claim(self, monkeypatch, provider, client):
        configure(monkeypatch, allowed_groups="logshed-admin", groups_claim="realm_access.roles")
        provider.claims_override = {"realm_access": {"roles": ["logshed-admin"]}}
        await assert_signed_in(client, await sign_in(client, provider))

    @pytest.mark.asyncio
    async def test_user_outside_the_groups_refused(self, monkeypatch, provider, client):
        configure(monkeypatch, allowed_groups="admins")
        provider.claims_override = {"groups": "users"}
        assert error_code(await sign_in(client, provider)) == "group_denied"

    @pytest.mark.asyncio
    async def test_groups_claim_missing_everywhere_refused(self, monkeypatch, provider, client):
        configure(monkeypatch, allowed_groups="admins")
        assert error_code(await sign_in(client, provider)) == "group_missing"

    @pytest.mark.asyncio
    async def test_userinfo_for_another_subject_refused(self, monkeypatch, provider, client):
        configure(monkeypatch, allowed_groups="admins")
        provider.userinfo = {"sub": "someone-else", "groups": ["admins"]}
        assert error_code(await sign_in(client, provider)) == "token_invalid"


# --- Password login and the status route -------------------------------------------------------

class TestPasswordLogin:
    @pytest.mark.asyncio
    async def test_status_reports_capabilities_without_contacting_the_provider(self, monkeypatch, provider, client):
        configure(monkeypatch, provider_name="Authelia", auto_redirect="true")
        status = (await client.get("/api/auth/status")).json()
        assert status["oidc"] == {"enabled": True, "provider_name": "Authelia", "auto_redirect": True}
        assert status["password_login_enabled"] is True
        assert provider.requests == []

    @pytest.mark.asyncio
    async def test_status_when_off(self, client):
        status = (await client.get("/api/auth/status")).json()
        assert status["oidc"] == {"enabled": False, "provider_name": "", "auto_redirect": False}
        assert status["password_login_enabled"] is True

    @pytest.mark.asyncio
    async def test_disabled_password_login_stays_off_while_the_provider_is_down(self, monkeypatch, client):
        configure(monkeypatch, disable_password_login="true")

        def refuse(request):
            raise httpx.ConnectError("connection refused", request=request)

        monkeypatch.setattr(oidc, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
        assert error_code(await client.get("/api/auth/oidc/login")) == "unreachable"
        response = await client.post("/api/auth/login", json={"password": PASSWORD})
        assert response.status_code == 403
        assert (await client.get("/api/auth/status")).json()["password_login_enabled"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("broken", [{"app_url": None}, {"issuer": "not a url"}])
    async def test_incomplete_configuration_keeps_password_login(self, monkeypatch, client, broken):
        configure(monkeypatch, disable_password_login="true", **broken)
        response = await client.post("/api/auth/login", json={"password": PASSWORD})
        assert response.status_code == 200
        status = (await client.get("/api/auth/status")).json()
        assert status["password_login_enabled"] is True and status["oidc"]["enabled"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("enter", ["recovery", "legacy_logs"])
    async def test_recovery_screens_keep_password_login(self, monkeypatch, client, enter):
        configure(monkeypatch, disable_password_login="true")
        monkeypatch.setenv("OIDC_AUTO_REDIRECT", "true")
        if enter == "recovery":
            lifecycle.set_recovery({"stage": "migration", "from_schema": 5, "target_schema": 6})
        else:
            lifecycle.set_legacy_logs()
        status = (await client.get("/api/auth/status")).json()
        assert status["password_login_enabled"] is True
        assert status["oidc"] == {"enabled": False, "provider_name": "Single Sign-On", "auto_redirect": False}
        response = await client.post("/api/auth/login", json={"password": PASSWORD})
        assert response.status_code == 200
        # The sign-in routes are not open on these screens
        assert (await client.get("/api/auth/oidc/login")).status_code == 503


# --- TLS_HYBRID_ONLY -------------------------------------------------------------------------

def test_discovery_failure_under_hybrid_only_names_the_setting():
    """A provider without X25519MLKEM768 fails the handshake, and the error says TLS_HYBRID_ONLY is why."""
    code = r'''
import asyncio, os, socket, ssl, tempfile, threading
from app.core import oidc, tls_policy

directory = tempfile.mkdtemp()
cert, key = tls_policy._self_signed_pair(directory)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(cert, key)
ctx.set_ecdh_curve("prime256v1")
listener = socket.socket()
listener.bind(("127.0.0.1", 0))
listener.listen(1)
port = listener.getsockname()[1]

def serve():
    conn, _ = listener.accept()
    try:
        ctx.wrap_socket(conn, server_side=True)
    except (ssl.SSLError, OSError):
        pass
    conn.close()

threading.Thread(target=serve, daemon=True).start()
config = oidc.OIDCConfig(
    issuer_url=f"https://127.0.0.1:{port}", client_id="c", client_secret=None, scopes="openid",
    provider_name="IdP", allowed_groups=(), groups_claim="groups", disable_password_login=False,
    auto_redirect=False, redirect_uri="https://logshed.example.com/api/auth/oidc/callback",
)
try:
    asyncio.run(oidc.get_discovery(config))
    print("NO ERROR")
except oidc.OIDCError as exc:
    print("CODE", exc.code)
    print("MESSAGE", exc)
'''
    env = {k: v for k, v in os.environ.items() if k not in ("OPENSSL_CONF", "TLS_HYBRID_ONLY")}
    env.update({"TLS_HYBRID_ONLY": "true", "OPENSSL_CONF": str(HYBRID_CONF)})
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert "CODE tls_hybrid_only" in result.stdout, result.stdout
    assert HYBRID_ONLY_HINT in result.stdout


def test_hybrid_error_code_needs_the_setting(monkeypatch):
    monkeypatch.delenv("TLS_HYBRID_ONLY", raising=False)
    err = oidc.OIDCError("unreachable", "x", cause=Exception("sslv3 alert handshake failure"))
    assert err.code == "unreachable" and HYBRID_ONLY_HINT not in str(err)
    assert json.dumps(err.code)


# --- Review of batch O2: reverse proxies, TLS and stricter checks ----------------------------

def set_cookie_headers(response: httpx.Response, name: str) -> list[str]:
    return [h for h in response.headers.get_list("set-cookie") if h.startswith(f"{name}=")]


@pytest_asyncio.fixture
async def http_client():
    """A browser that reached LogShed over plain http (or through a proxy that terminated TLS)."""
    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="http://logshed.example.com",
        headers={"X-Requested-With": "XMLHttpRequest"},
    ) as ac:
        yield ac


class TestReviewConfiguration:
    @pytest.mark.parametrize("value", ["enabled", "on", "YES", "1"])
    def test_on_off_variables_take_every_true_word(self, monkeypatch, value):
        configure(monkeypatch, disable_password_login=value, auto_redirect=value)
        config = oidc.get_oidc_config()
        assert config.disable_password_login and config.auto_redirect

    @pytest.mark.parametrize("extra, fragment", [
        ({"issuer": "https://idp.example.com?x=1"}, "query"),
        ({"issuer": "https://idp.example.com#top"}, "query"),
        ({"issuer": "https://idp.example.com:99999"}, "http or https URL"),
        ({"issuer": "https://idp.example.com/a b"}, "http or https URL"),
        ({"allowed_groups": " , "}, "name no group"),
        ({"ca_cert_file": "/nonexistent/ca.pem"}, "not a file"),
    ])
    def test_unusable_values_turn_oidc_off(self, monkeypatch, extra, fragment):
        configure(monkeypatch, **extra)
        problem = oidc.oidc_config_problem()
        assert problem is not None and fragment in problem
        assert oidc.get_oidc_config() is None

    @pytest.mark.parametrize("app_url", ["https://logshed.example.com/rules", "https://home.example.com/logshed", "https://logshed.example.com?x=1"])
    def test_app_url_with_a_path_turns_oidc_off(self, monkeypatch, app_url):
        configure(monkeypatch, app_url=app_url)
        assert "sub-path" in oidc.oidc_config_problem()

    def test_groups_claim_keeps_only_strings(self):
        assert oidc._as_groups(["admins", None, True, {"a": 1}, 3]) == ["admins"]

    def test_startup_warns_when_https_cookies_cannot_be_marked_secure(self, monkeypatch, caplog):
        configure(monkeypatch)
        caplog.set_level("WARNING", logger="app.core.oidc")
        oidc.log_oidc_status()
        assert "TRUSTED_PROXIES" in caplog.text
        caplog.clear()
        monkeypatch.setenv("TRUSTED_PROXIES", "172.18.0.5")
        invalidate_settings_cache()
        oidc.log_oidc_status()
        assert "TRUSTED_PROXIES" not in caplog.text


class TestReviewProvider:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("field", ["token_endpoint", "jwks_uri", "authorization_endpoint", "userinfo_endpoint"])
    async def test_https_issuer_refuses_http_endpoints(self, monkeypatch, provider, field):
        configure(monkeypatch)
        provider.extra_discovery = {field: "http://idp.example.com/x"}
        with pytest.raises(oidc.OIDCError) as exc:
            await oidc.get_discovery(oidc.get_oidc_config())
        assert exc.value.code == "provider_config" and "X-Forwarded-Proto" in str(exc.value)

    @pytest.mark.asyncio
    async def test_http_issuer_may_use_http_endpoints(self, monkeypatch, provider):
        provider.issuer = provider.doc_issuer = "http://idp.lan:9091"
        configure(monkeypatch, issuer="http://idp.lan:9091")
        assert (await oidc.get_discovery(oidc.get_oidc_config()))["token_endpoint"] == "http://idp.lan:9091/token"

    def test_default_ports_are_the_same_origin(self):
        assert oidc._origin("https://idp.example.com/a") == oidc._origin("https://idp.example.com:443/b")
        assert oidc._origin("http://idp.example.com") != oidc._origin("https://idp.example.com")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("location", ["https://idp.example.com:99999/x", "https://[::1/x", "https://idp.example.com:443/ok"])
    async def test_odd_redirects_are_refused_or_followed_not_a_crash(self, monkeypatch, location):
        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/ok":
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(302, headers={"location": location})
        monkeypatch.setattr(oidc, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        if location.endswith("/ok"):
            assert (await oidc._request("GET", "https://idp.example.com/start", "test")).json() == {"ok": True}
        else:
            # httpx refuses some Location headers itself (an "unreachable" answer); LogShed the rest
            with pytest.raises(oidc.OIDCError) as exc:
                await oidc._request("GET", "https://idp.example.com/start", "test")
            assert exc.value.code in ("provider_config", "unreachable")

    @pytest.mark.asyncio
    async def test_oversized_answers_are_refused(self, monkeypatch):
        big = b"x" * (oidc.MAX_RESPONSE_BYTES + 1)
        monkeypatch.setattr(
            oidc, "_client",
            lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=big))),
        )
        with pytest.raises(oidc.OIDCError) as exc:
            await oidc._request("GET", "https://idp.example.com/jwks", "key set")
        assert exc.value.code == "provider_error"

    @pytest.mark.asyncio
    async def test_concurrent_logins_share_one_discovery_request(self, monkeypatch, provider):
        import asyncio

        async def slow(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0)  # let the other logins run while this request is out
            return provider.handle(request)

        monkeypatch.setattr(oidc, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(slow)))
        configure(monkeypatch)
        config = oidc.get_oidc_config()
        await asyncio.gather(*(oidc.get_discovery(config) for _ in range(5)))
        assert len(provider.requests) == 1

    def test_ca_file_is_added_to_the_default_trust_store(self, monkeypatch, tmp_path):
        import certifi
        import ssl
        monkeypatch.setenv("OIDC_CA_CERT_FILE", certifi.where())
        ctx = oidc._verify()
        assert isinstance(ctx, ssl.SSLContext) and ctx.cert_store_stats()["x509_ca"] > 0
        bad = tmp_path / "bad.pem"
        bad.write_text("not a certificate")
        monkeypatch.setenv("OIDC_CA_CERT_FILE", str(bad))
        with pytest.raises(oidc.OIDCError) as exc:
            oidc._verify()
        assert exc.value.code == "provider_config"


class TestReviewTokens:
    @pytest.mark.asyncio
    async def test_azp_of_another_client_is_refused_with_one_audience(self, monkeypatch, provider, client):
        configure(monkeypatch)
        provider.claims_override = {"azp": "someone-else"}
        assert error_code(await sign_in(client, provider)) == "token_invalid"

    @pytest.mark.asyncio
    async def test_several_audiences_need_azp(self, monkeypatch, provider, client):
        configure(monkeypatch)
        provider.claims_override = {"aud": [CLIENT_ID, "other"]}
        assert error_code(await sign_in(client, provider)) == "token_invalid"

    @pytest.mark.asyncio
    async def test_matching_azp_is_accepted(self, monkeypatch, provider, client):
        configure(monkeypatch)
        provider.claims_override = {"aud": [CLIENT_ID, "other"], "azp": CLIENT_ID}
        await assert_signed_in(client, await sign_in(client, provider))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sub", ["", "   "])
    async def test_empty_sub_is_refused(self, monkeypatch, provider, client, sub):
        configure(monkeypatch)
        provider.claims_override = {"sub": sub}
        assert error_code(await sign_in(client, provider)) == "token_invalid"

    def test_keys_not_for_verifying_are_skipped(self):
        key = {"kty": "RSA", "kid": "k1", "n": "x", "e": "AQAB"}
        assert oidc._find_jwk({"keys": [{**key, "key_ops": ["encrypt"]}]}, "k1", "RS256") is None
        assert oidc._find_jwk({"keys": [{**key, "key_ops": ["verify"]}]}, "k1", "RS256") is not None

    def test_ec_keys_are_chosen_by_curve(self):
        p256 = {"kty": "EC", "crv": "P-256", "x": "a", "y": "b"}
        p384 = {"kty": "EC", "crv": "P-384", "x": "a", "y": "b"}
        assert oidc._find_jwk({"keys": [p256, p384]}, None, "ES384") is p384

    @pytest.mark.asyncio
    async def test_a_kid_that_is_not_a_string_is_refused(self, monkeypatch, provider):
        configure(monkeypatch)
        header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "kid": 7}).encode()).rstrip(b"=").decode()
        token = f"{header}.e30.c2ln"
        with pytest.raises(oidc.OIDCError) as exc:
            await oidc.validate_id_token(oidc.get_oidc_config(), provider.discovery(), token, "n")
        assert exc.value.code == "token_invalid"


class TestReviewReverseProxy:
    @pytest.mark.asyncio
    async def test_explicit_default_port_in_app_url_does_not_hop(self, monkeypatch, provider, client):
        configure(monkeypatch, app_url="https://logshed.example.com:443")
        response = await client.get("/api/auth/oidc/login")
        assert response.headers["location"].startswith(f"{ISSUER}/authorize")

    @pytest.mark.asyncio
    async def test_forwarded_host_from_a_trusted_proxy_is_the_address(self, monkeypatch, provider):
        configure(monkeypatch)
        monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1")
        invalidate_settings_cache()
        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://logshed:8080") as ac:
            headers = {"X-Forwarded-Host": "logshed.example.com", "X-Forwarded-Proto": "https"}
            response = await ac.get("/api/auth/oidc/login", headers=headers)
            assert response.headers["location"].startswith(f"{ISSUER}/authorize")
            # The same header from a peer that is not trusted is ignored
            monkeypatch.setenv("TRUSTED_PROXIES", "10.9.9.9")
            invalidate_settings_cache()
            response = await ac.get("/api/auth/oidc/login", headers=headers)
            assert response.headers["location"] == f"{APP_URL}/api/auth/oidc/login?hop=1"

    @pytest.mark.asyncio
    async def test_chained_proxies_still_get_secure_cookies(self, monkeypatch, provider, http_client):
        configure(monkeypatch)
        monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1")
        invalidate_settings_cache()
        response = await http_client.get("/api/auth/oidc/login", headers={"X-Forwarded-Proto": "https, http"})
        assert response.headers["location"].startswith(f"{ISSUER}/authorize")
        assert "secure" in set_cookie_headers(response, OIDC_STATE_COOKIE_NAME)[0].lower()

    @pytest.mark.asyncio
    async def test_http_visit_hops_to_https_when_the_state_cookie_is_secure(self, monkeypatch, provider, http_client):
        configure(monkeypatch)
        monkeypatch.setenv("COOKIE_SECURE", "true")
        invalidate_settings_cache()
        response = await http_client.get("/api/auth/oidc/login")
        assert response.headers["location"] == f"{APP_URL}/api/auth/oidc/login?hop=1"
        response = await http_client.get("/api/auth/oidc/login", params={"hop": "1"})
        assert response.headers["location"].startswith(f"{ISSUER}/authorize")

    @pytest.mark.asyncio
    async def test_session_cookie_from_an_https_callback_is_secure(self, monkeypatch, provider, http_client):
        # Behind a TLS proxy LogShed was not told about, the connection looks like http, but the
        # provider sent the browser to the https redirect URI.
        configure(monkeypatch)
        response = await sign_in(http_client, provider)
        assert response.headers["location"] == "/"
        assert "secure" in set_cookie_headers(response, SESSION_COOKIE_NAME)[0].lower()


# --- Settings > Security ----------------------------------------------------------------------

CARD = {
    "oidc_issuer_url": ISSUER,
    "oidc_client_id": CLIENT_ID,
    "oidc_client_secret": CLIENT_SECRET,
}


async def password_session(client: AsyncClient) -> None:
    response = await client.post("/api/auth/login", json={"password": PASSWORD})
    assert response.status_code == 200, response.text


async def save(client: AsyncClient, **fields) -> httpx.Response:
    return await client.post("/api/settings", json=fields)


async def card(client: AsyncClient) -> dict:
    return (await client.get("/api/settings")).json()["oidc"]


async def password_allowed(client: AsyncClient) -> bool:
    return (await client.get("/api/auth/status")).json()["password_login_enabled"]


class TestSettingsCard:
    @pytest_asyncio.fixture
    async def admin(self, monkeypatch, client):
        monkeypatch.setenv("APP_URL", APP_URL)
        invalidate_settings_cache()
        await password_session(client)
        return client

    @pytest.mark.asyncio
    async def test_the_card_alone_turns_sign_in_on(self, admin, provider):
        assert (await save(admin, **CARD, oidc_provider_name="Authelia")).status_code == 200
        status = (await admin.get("/api/auth/status")).json()
        assert status["oidc"]["enabled"] is True and status["oidc"]["provider_name"] == "Authelia"
        await assert_signed_in(admin, await sign_in(admin, provider))

    @pytest.mark.asyncio
    async def test_the_stored_secret_is_encrypted_masked_and_sent(self, admin, provider, oidc_env):
        await save(admin, **CARD)
        with open_db(oidc_env) as conn:
            value, encrypted = conn.execute(
                "SELECT value, is_encrypted FROM system_settings WHERE key = 'oidc_client_secret'"
            ).fetchone()
        assert encrypted == 1 and CLIENT_SECRET not in value
        assert (await card(admin))["client_secret"] == "********"
        await assert_signed_in(admin, await sign_in(admin, provider))
        sent = base64.b64decode(provider.token_requests()[0].headers["authorization"].split()[1]).decode()
        assert sent == f"{CLIENT_ID}:{CLIENT_SECRET}"

    @pytest.mark.asyncio
    async def test_masked_secret_keeps_it_and_empty_clears_it(self, admin, oidc_env):
        await save(admin, **CARD)
        await save(admin, oidc_client_secret="********")
        assert (await card(admin))["client_secret"] == "********"
        await save(admin, oidc_client_secret="")
        assert (await card(admin))["client_secret"] == ""
        assert oidc.get_oidc_config().has_client_secret is False

    @pytest.mark.asyncio
    async def test_a_changed_issuer_clears_the_stored_secret(self, admin):
        await save(admin, **CARD)
        # The same issuer, a final slash apart, keeps it
        for issuer in (ISSUER, f"{ISSUER}/"):
            assert (await save(admin, oidc_issuer_url=issuer)).json()["oidc_client_secret_cleared"] is False
            assert (await card(admin))["client_secret"] == "********"
        # The mask is the old secret too, not one entered for the new issuer
        response = await save(admin, oidc_issuer_url="https://other.example.com", oidc_client_secret="********")
        assert response.json()["oidc_client_secret_cleared"] is True
        assert (await card(admin))["client_secret"] == ""
        config = await oidc.with_client_secret(oidc.get_oidc_config())
        assert config.issuer_url == "https://other.example.com" and not config.client_secret

    @pytest.mark.asyncio
    async def test_a_changed_issuer_sent_with_a_secret_keeps_that_one(self, admin):
        await save(admin, **CARD)
        response = await save(admin, oidc_issuer_url="https://other.example.com", oidc_client_secret="another")
        assert response.json()["oidc_client_secret_cleared"] is False
        assert (await oidc.with_client_secret(oidc.get_oidc_config())).client_secret == "another"

    @pytest.mark.asyncio
    async def test_a_blank_issuer_in_between_does_not_carry_the_secret_over(self, admin):
        await save(admin, **CARD)
        await save(admin, oidc_issuer_url="")
        assert (await save(admin, oidc_issuer_url="https://other.example.com")).json()["oidc_client_secret_cleared"] is True

    @pytest.mark.asyncio
    async def test_saving_the_issuer_the_environment_set_keeps_the_secret(self, admin, monkeypatch):
        # The secret was in use with the variable's issuer: moving that issuer into Settings changes nothing
        await save(admin, oidc_client_id=CLIENT_ID, oidc_client_secret=CLIENT_SECRET)
        monkeypatch.setenv("OIDC_ISSUER_URL", ISSUER)
        invalidate_settings_cache()
        from app.models import SettingsUpdateRequest
        from app.services.system_settings import save_settings

        kept = await save_settings(SettingsUpdateRequest(oidc_issuer_url=ISSUER), enforce_env_locks=False)
        assert kept.oidc_secret_cleared is False
        changed = await save_settings(
            SettingsUpdateRequest(oidc_issuer_url="https://other.example.com"), enforce_env_locks=False
        )
        assert changed.oidc_secret_cleared is True

    @pytest.mark.asyncio
    async def test_the_environment_wins_locks_and_keeps_the_stored_value(self, admin, monkeypatch, oidc_env):
        await save(admin, oidc_issuer_url="https://stored.example.com", oidc_client_id="stored-client")
        monkeypatch.setenv("OIDC_ISSUER_URL", ISSUER)
        invalidate_settings_cache()
        config = oidc.get_oidc_config()
        assert config.issuer_url == ISSUER and config.client_id == "stored-client"
        body = (await admin.get("/api/settings")).json()
        assert body["oidc"]["issuer_url"] == ISSUER and body["oidc"]["client_id"] == "stored-client"
        assert body["env_overrides"] == {"app_url": "APP_URL", "oidc_issuer_url": "OIDC_ISSUER_URL"}
        assert "env" not in body["oidc"] and "password_switch_overridden" not in body["oidc"]
        assert body["oidc"]["redirect_uri"] == f"{APP_URL}/api/auth/oidc/callback"
        # A change is refused, the variable's own value is accepted and not stored
        refused = await save(admin, oidc_issuer_url="https://another.example.com")
        assert refused.status_code == 409 and "oidc_issuer_url (OIDC_ISSUER_URL)" in refused.json()["detail"]
        assert (await save(admin, oidc_issuer_url=ISSUER, oidc_client_id="edited")).status_code == 200
        with open_db(oidc_env) as conn:
            stored = dict(conn.execute("SELECT key, value FROM system_settings WHERE key LIKE 'oidc_%'").fetchall())
        assert stored["oidc_issuer_url"] == "https://stored.example.com" and stored["oidc_client_id"] == "edited"
        # Removing the variable brings the stored value back
        monkeypatch.delenv("OIDC_ISSUER_URL")
        invalidate_settings_cache()
        assert oidc.get_oidc_config() is None or oidc.get_oidc_config().issuer_url == "https://stored.example.com"
        assert (await card(admin))["issuer_url"] == "https://stored.example.com"

    @pytest.mark.asyncio
    async def test_the_environment_secret_wins_and_is_never_shown(self, admin, provider, monkeypatch):
        await save(admin, **{**CARD, "oidc_client_secret": "stored-" + "secret-value"})
        monkeypatch.setenv("OIDC_CLIENT_SECRET", CLIENT_SECRET)
        invalidate_settings_cache()
        body = (await admin.get("/api/settings")).json()
        assert body["oidc"]["client_secret"] == "" and body["env_overrides"]["oidc_client_secret"] == "OIDC_CLIENT_SECRET"
        assert CLIENT_SECRET not in str(body) and "stored-secret-value" not in str(body)
        # The masked value keeps the stored secret and is not a change
        assert (await save(admin, oidc_client_secret="********")).status_code == 200
        assert (await save(admin, oidc_client_secret="another")).status_code == 409
        await assert_signed_in(admin, await sign_in(admin, provider))
        sent = base64.b64decode(provider.token_requests()[0].headers["authorization"].split()[1]).decode()
        assert sent == f"{CLIENT_ID}:{CLIENT_SECRET}"

    @pytest.mark.asyncio
    async def test_the_stored_password_switch_waits_for_a_sign_in_that_works(self, admin, provider, client):
        await save(admin, **CARD, oidc_disable_password_login=True)
        assert (await card(admin))["password_login"] == "pending"
        assert await password_allowed(admin) is True
        await assert_signed_in(admin, await sign_in(admin, provider))
        assert (await card(admin))["password_login"] == "off"
        assert await password_allowed(admin) is False
        assert (await admin.post("/api/auth/login", json={"password": PASSWORD})).status_code == 403

    @pytest.mark.asyncio
    @pytest.mark.parametrize("edit", [
        {"oidc_scopes": "openid profile email groups"},
        {"oidc_client_id": "another-client"},
        {"oidc_client_secret": "another-" + "secret-value"},
        {"oidc_allowed_groups": "admins"},
    ])
    async def test_editing_the_provider_turns_password_sign_in_back_on(self, admin, provider, edit):
        await save(admin, **CARD, oidc_disable_password_login=True)
        await sign_in(admin, provider)
        assert await password_allowed(admin) is False
        await save(admin, **edit)
        assert await password_allowed(admin) is True
        assert (await card(admin))["password_login"] == "pending"

    @pytest.mark.asyncio
    async def test_a_failed_sign_in_keeps_password_sign_in(self, admin, provider):
        await save(admin, **CARD, oidc_disable_password_login=True)
        provider.claims_override = {"aud": "someone-else"}
        assert error_code(await sign_in(admin, provider)) == "token_invalid"
        assert await password_allowed(admin) is True

    @pytest.mark.asyncio
    async def test_the_environment_false_beats_stored_switches(self, admin, provider, monkeypatch):
        await save(admin, **CARD, oidc_disable_password_login=True, oidc_auto_redirect=True)
        await sign_in(admin, provider)
        assert await password_allowed(admin) is False
        monkeypatch.setenv("OIDC_DISABLE_PASSWORD_LOGIN", "false")
        monkeypatch.setenv("OIDC_AUTO_REDIRECT", "false")
        invalidate_settings_cache()
        status = (await admin.get("/api/auth/status")).json()
        assert status["password_login_enabled"] is True and status["oidc"]["auto_redirect"] is False
        body = (await admin.get("/api/settings")).json()
        assert body["oidc"]["disable_password_login"] is False and body["oidc"]["auto_redirect"] is False
        assert {"oidc_disable_password_login", "oidc_auto_redirect"} <= set(body["env_overrides"])
        assert body["oidc"]["password_login"] == "on"

    @pytest.mark.asyncio
    async def test_the_environment_true_beats_a_stored_false(self, admin, monkeypatch):
        await save(admin, **CARD, oidc_disable_password_login=False, oidc_auto_redirect=False)
        monkeypatch.setenv("OIDC_DISABLE_PASSWORD_LOGIN", "true")
        monkeypatch.setenv("OIDC_AUTO_REDIRECT", "true")
        invalidate_settings_cache()
        assert await password_allowed(admin) is False
        assert (await admin.get("/api/auth/status")).json()["oidc"]["auto_redirect"] is True
        shown = await card(admin)
        assert shown["disable_password_login"] is True and shown["password_login"] == "off"
        assert (await save(admin, oidc_disable_password_login=False)).status_code == 409
        assert (await save(admin, oidc_disable_password_login=True)).status_code == 200

    @pytest.mark.asyncio
    async def test_the_environment_true_applies_at_once_as_before(self, admin, monkeypatch):
        monkeypatch.setenv("OIDC_DISABLE_PASSWORD_LOGIN", "true")
        await save(admin, **CARD, oidc_disable_password_login=True)
        assert await password_allowed(admin) is False

    @pytest.mark.asyncio
    async def test_incomplete_card_settings_keep_password_sign_in(self, admin):
        await save(admin, oidc_issuer_url=ISSUER, oidc_disable_password_login=True)
        assert await password_allowed(admin) is True
        shown = await card(admin)
        assert shown["enabled"] is False and "client ID" in shown["problem"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("enter", ["recovery", "legacy_logs"])
    async def test_recovery_screens_keep_password_sign_in(self, admin, provider, enter):
        await save(admin, **CARD, oidc_disable_password_login=True)
        await sign_in(admin, provider)
        assert await password_allowed(admin) is False
        if enter == "recovery":
            lifecycle.set_recovery({"stage": "migration", "from_schema": 5, "target_schema": 6})
        else:
            lifecycle.set_legacy_logs()
        assert await password_allowed(admin) is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("issuer, status", [
        ("ftp://idp.example.com", 422),
        ("https://idp.example.com?x=1", 422),
        ("http://169.254.169.254/", 422),
    ])
    async def test_unusable_issuers_are_refused(self, admin, issuer, status):
        assert (await save(admin, oidc_issuer_url=issuer)).status_code == status

    @pytest.mark.asyncio
    async def test_a_group_list_naming_no_group_is_refused(self, admin):
        assert (await save(admin, oidc_allowed_groups=" , ")).status_code == 422

    @pytest.mark.asyncio
    async def test_saving_the_provider_forgets_the_cached_documents(self, admin, provider):
        await save(admin, **CARD)
        await admin.get("/api/auth/oidc/login")
        assert oidc._discovery_cache
        await save(admin, oidc_issuer_url="https://idp2.example.com")
        assert not oidc._discovery_cache

    @pytest.mark.asyncio
    async def test_settings_need_a_session(self, client):
        assert (await client.post("/api/settings/oidc/test", json={"issuer_url": ISSUER})).status_code == 401

    @pytest.mark.asyncio
    async def test_oidc_enabled_false_disables_sso_keeps_fields_and_forces_password_on(self, admin, provider, monkeypatch):
        await save(admin, **CARD, oidc_disable_password_login=True)
        await sign_in(admin, provider)
        assert await password_allowed(admin) is False
        assert (await card(admin))["enabled"] is True

        # Explicitly disabling keeps saved fields intact, clears any problem, and forces password login on
        assert (await save(admin, oidc_enabled=False)).status_code == 200
        shown = await card(admin)
        assert shown["oidc_enabled"] is False
        assert shown["enabled"] is False
        assert shown["problem"] is None
        assert shown["password_login"] == "on"
        assert shown["issuer_url"] == ISSUER and shown["client_id"] == CLIENT_ID and shown["client_secret"] == "********"
        status = (await admin.get("/api/auth/status")).json()
        assert status["oidc"]["enabled"] is False
        assert status["password_login_enabled"] is True
        assert (await admin.post("/api/auth/login", json={"password": PASSWORD})).status_code == 200
        assert error_code(await admin.get("/api/auth/oidc/login")) == "disabled"

        # Test still works while SSO is toggled off
        test_res = (await admin.post("/api/settings/oidc/test", json={})).json()
        assert test_res["ok"] is True

        # Even if env vars are set too, stored oidc_enabled=False still disables SSO
        monkeypatch.setenv("OIDC_ISSUER_URL", ISSUER)
        monkeypatch.setenv("OIDC_CLIENT_ID", CLIENT_ID)
        monkeypatch.setenv("OIDC_DISABLE_PASSWORD_LOGIN", "true")
        invalidate_settings_cache()
        assert oidc.get_oidc_config() is None
        assert await password_allowed(admin) is True

        # Re-enabling with unchanged provider settings keeps the verified fingerprint
        monkeypatch.delenv("OIDC_DISABLE_PASSWORD_LOGIN")
        assert (await save(admin, oidc_enabled=True)).status_code == 200
        shown = await card(admin)
        assert shown["oidc_enabled"] is True
        assert shown["enabled"] is True
        assert shown["password_login"] == "off"
        assert await password_allowed(admin) is False

    @pytest.mark.asyncio
    async def test_oidc_enabled_true_without_provider_fields_reports_problem(self, admin):
        assert (await save(admin, oidc_enabled=True)).status_code == 200
        shown = await card(admin)
        assert shown["oidc_enabled"] is True
        assert shown["enabled"] is False
        assert shown["problem"] is not None and "issuer URL" in shown["problem"]

    @pytest.mark.asyncio
    async def test_missing_app_url_problem_points_to_application_tab(self, admin, monkeypatch):
        monkeypatch.delenv("APP_URL", raising=False)
        await save(admin, **CARD)
        shown = await card(admin)
        assert shown["enabled"] is False
        assert "Settings > Application > Public Instance URL" in (shown["problem"] or "")

    @pytest.mark.asyncio
    async def test_subpath_app_url_has_no_redirect_uri(self, admin, monkeypatch):
        monkeypatch.setenv("APP_URL", "https://logs.example.com/logshed")
        invalidate_settings_cache()
        await save(admin, **CARD)
        shown = await card(admin)
        assert shown["enabled"] is False
        assert shown["redirect_uri"] == ""
        assert "sub-path" in (shown["problem"] or "")

    @pytest.mark.asyncio
    async def test_whitespace_only_client_secret_is_treated_as_empty(self, admin):
        await save(admin, **CARD)
        await save(admin, oidc_client_secret="   ")
        shown = await card(admin)
        assert shown["client_secret"] == ""
        assert oidc.get_oidc_config().has_client_secret is False


class TestTestButton:
    @pytest_asyncio.fixture
    async def admin(self, client):
        await password_session(client)
        return client

    @pytest.mark.asyncio
    async def test_success_with_unsaved_values(self, admin, provider):
        response = (await admin.post("/api/settings/oidc/test", json={"issuer_url": ISSUER, "client_secret": "x"})).json()
        assert response["ok"] is True, response
        assert "1 signing key" in response["message"] and "client_secret_basic" in response["message"]
        assert [r.url.path for r in provider.requests] == ["/.well-known/openid-configuration", "/jwks"]
        # Uncached: a second test asks again
        await admin.post("/api/settings/oidc/test", json={"issuer_url": ISSUER})
        assert len(provider.requests) == 4

    @pytest.mark.asyncio
    async def test_a_changed_issuer_is_tested_without_the_secret_the_save_would_clear(self, admin, provider):
        await save(admin, **{**CARD, "oidc_issuer_url": "https://old.example.com"})
        response = (await admin.post("/api/settings/oidc/test", json={"issuer_url": ISSUER, "client_secret": "********"})).json()
        assert response["ok"] is True and "public client" in response["message"]
        await save(admin, **CARD)
        response = (await admin.post("/api/settings/oidc/test", json={"issuer_url": f"{ISSUER}/", "client_secret": None})).json()
        assert "client_secret_basic" in response["message"]

    @pytest.mark.asyncio
    async def test_failure_says_why(self, admin, provider):
        provider.discovery_status = 500
        response = (await admin.post("/api/settings/oidc/test", json={"issuer_url": ISSUER})).json()
        assert response["ok"] is False and "HTTP 500" in response["message"]

    @pytest.mark.asyncio
    async def test_blocked_address_is_not_contacted(self, admin, provider):
        response = (await admin.post("/api/settings/oidc/test", json={"issuer_url": "http://169.254.169.254"})).json()
        assert response["ok"] is False and "metadata" in response["message"]
        assert provider.requests == []

    @pytest.mark.asyncio
    async def test_falls_back_to_the_environment(self, admin, provider, monkeypatch):
        configure(monkeypatch, secret=None)
        response = (await admin.post("/api/settings/oidc/test", json={})).json()
        assert response["ok"] is True and "public client" in response["message"]

    @pytest.mark.asyncio
    async def test_needs_an_issuer(self, admin):
        response = (await admin.post("/api/settings/oidc/test", json={})).json()
        assert response == {"ok": False, "message": "Enter the issuer URL first."}


class TestConfigurationFile:
    def _export(self, db_file, include_secrets: bool) -> tuple[dict, dict]:
        from app.services.config_transfer import build_export

        with open_db(db_file) as conn:
            return build_export(conn, include_secrets, "test")

    @pytest.mark.asyncio
    async def test_export_carries_the_card_and_the_secret_only_with_secrets(self, monkeypatch, client, oidc_env, provider):
        monkeypatch.setenv("APP_URL", APP_URL)
        await password_session(client)
        await save(client, **CARD, oidc_enabled=False, oidc_groups_claim="roles", oidc_disable_password_login=True)
        document, secrets = self._export(oidc_env, include_secrets=False)
        settings = document["sections"]["settings"]
        assert settings["oidc_enabled"] is False
        assert settings["oidc_issuer_url"] == ISSUER and settings["oidc_groups_claim"] == "roles"
        assert settings["oidc_disable_password_login"] is True
        assert "oidc_verified_fingerprint" not in settings and secrets == {}
        assert CLIENT_SECRET not in json.dumps(document)
        _, secrets = self._export(oidc_env, include_secrets=True)
        assert secrets["oidc_client_secret"] == CLIENT_SECRET

    @pytest.mark.asyncio
    async def test_import_stores_the_card_and_the_secret(self, monkeypatch, client, oidc_env):
        from app.api.config_transfer import SectionResult, _settings_request
        from app.services.config_transfer import ConfigFile
        from app.services.system_settings import save_settings

        monkeypatch.setenv("APP_URL", APP_URL)
        cfg = ConfigFile(
            sections={"settings": {"oidc_enabled": True, "oidc_issuer_url": ISSUER, "oidc_client_id": CLIENT_ID, "oidc_disable_password_login": True}},
            has_secrets=True,
            secrets={"oidc_client_secret": CLIENT_SECRET},
        )
        req = _settings_request(cfg, {}, SectionResult(name="settings"))
        assert req.oidc_enabled is True
        assert req.oidc_client_secret == CLIENT_SECRET
        await save_settings(req)
        config = oidc.get_oidc_config()
        assert config.issuer_url == ISSUER and config.secret_source == "stored"
        # The imported switch waits for a sign-in on this server
        assert config.disable_password_login is False and config.password_login_pending is True
        assert (await oidc.with_client_secret(config)).client_secret == CLIENT_SECRET

    @pytest.mark.asyncio
    async def test_an_imported_issuer_clears_the_secret_and_the_preview_says_so(self, monkeypatch, client, provider):
        monkeypatch.setenv("APP_URL", APP_URL)
        await password_session(client)
        await save(client, **CARD)
        document = (await client.post("/api/config/export", json={})).json()

        async def preview_notes() -> str:
            sections = (await client.post("/api/config/import/preview", json={"file": document})).json()["sections"]
            return " ".join(next(s["notes"] for s in sections if s["name"] == "settings"))

        assert "client secret" not in await preview_notes()
        document["sections"]["settings"]["oidc_issuer_url"] = "https://other.example.com"
        assert "clears the client secret saved on this server" in await preview_notes()
        assert "stops working" not in await preview_notes()
        # The secret is in use with the variable's issuer, which the import does not change
        with monkeypatch.context() as env:
            env.setenv("OIDC_ISSUER_URL", ISSUER)
            assert "stops working until you enter the secret again" in await preview_notes()
        # A secret from the environment stays in use, so there is none to enter again
        with monkeypatch.context() as env:
            env.setenv("OIDC_CLIENT_SECRET", "x")
            assert "clears the client secret" not in await preview_notes()

        result = await client.post("/api/config/import", json={"file": document, "sections": ["settings"]})
        assert result.status_code == 200 and result.text.count("clears the client secret") == 1
        assert oidc.get_oidc_config().issuer_url == "https://other.example.com"
        assert not (await oidc.with_client_secret(oidc.get_oidc_config())).client_secret

    @pytest.mark.asyncio
    @pytest.mark.parametrize("opened", [True, False])
    async def test_an_imported_issuer_brings_its_own_secret_only_when_the_block_is_opened(
        self, monkeypatch, client, provider, opened
    ):
        monkeypatch.setenv("APP_URL", APP_URL)
        await password_session(client)
        await save(client, **{**CARD, "oidc_client_secret": "file-secret"})
        password = "a long file password"
        document = (await client.post(
            "/api/config/export", json={"include_secrets": True, "password": password, "admin_password": PASSWORD}
        )).json()
        document["sections"]["settings"]["oidc_issuer_url"] = "https://other.example.com"
        await save(client, oidc_client_secret=CLIENT_SECRET)
        body = {"file": document, "sections": ["settings"], **({"password": password} if opened else {})}
        result = await client.post("/api/config/import", json=body)
        assert result.status_code == 200, result.text
        assert ("clears the client secret" in result.text) is not opened
        secret = (await oidc.with_client_secret(oidc.get_oidc_config())).client_secret
        assert (secret or "") == ("file-secret" if opened else "")

    @pytest.mark.asyncio
    async def test_the_preview_warns_that_the_environment_secret_goes_to_an_imported_issuer(self, monkeypatch, client):
        monkeypatch.setenv("APP_URL", APP_URL)
        await password_session(client)
        await save(client, oidc_issuer_url=ISSUER, oidc_client_id=CLIENT_ID)
        monkeypatch.setenv("OIDC_CLIENT_SECRET", CLIENT_SECRET)
        invalidate_settings_cache()
        document = (await client.post("/api/config/export", json={})).json()
        document["sections"]["settings"]["oidc_issuer_url"] = "https://other.example.com"
        preview = await client.post("/api/config/import/preview", json={"file": document})
        assert "sends the secret from OIDC_CLIENT_SECRET to the new address" in preview.text
        monkeypatch.setenv("OIDC_ISSUER_URL", ISSUER)
        invalidate_settings_cache()
        preview = await client.post("/api/config/import/preview", json={"file": document})
        assert "sends the secret from" not in preview.text
