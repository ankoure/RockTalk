"""Auth: API keys and login tokens (rocktalk/api/auth.py, #16 and #188).

main.py can't be imported here (it needs a DB and S3 at import, and `rocktalk`
resolves to the Scrapy package on the test path), so these tests wire
require_principal into a small app the same way main.py does: data routes on
a router that depends on it; the key store, token verifier and user store in
app.state.

Tokens are signed here with throwaway RSA keys, and the provider's discovery
document, JWKS and userinfo are served by a fake fetch, so nothing touches
the network.
"""

import base64
import hashlib
import hmac
import json
import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import APIRouter, Depends, FastAPI, Request, Security
from fastapi.testclient import TestClient

from api.auth import (
    API_KEY_HEADER,
    KEY_PREFIX,
    SHOWN_PREFIX_LEN,
    ApiKeys,
    Principal,
    TokenError,
    TokenServiceUnavailable,
    TokenVerifier,
    Users,
    discovery_url,
    hash_key,
    new_key,
    require_principal,
    unprotected_routes,
)


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeTable:
    """Stands in for the api_key table: hash -> Principal, counting lookups."""

    def __init__(self, keys: dict[str, Principal]):
        self.rows = {hash_key(k): p for k, p in keys.items()}
        self.lookups = 0

    def __call__(self, key_hash):
        self.lookups += 1
        return self.rows.get(key_hash)


GOOD = new_key()
LAPTOP = Principal(api_key_id=str(uuid.uuid4()), api_key_name="laptop")


# ------------------------------------------------------------ keys and hashes


def test_new_key_shape():
    k = new_key()
    assert k.startswith(KEY_PREFIX)
    assert len(k) == len(KEY_PREFIX) + 43  # 32 bytes, base64url without padding
    assert new_key() != k
    assert len(k[:SHOWN_PREFIX_LEN]) <= 16  # fits api_key.key_prefix


def test_hash_key_is_sha256_hex():
    assert (
        hash_key("abc")
        == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


# -------------------------------------------------------------------- ApiKeys


def test_known_key_is_cached():
    table, clock = FakeTable({GOOD: LAPTOP}), FakeClock()
    keys = ApiKeys(table, ttl=60, clock=clock)
    assert keys.principal_for(GOOD) == LAPTOP
    assert keys.principal_for(GOOD) == LAPTOP
    assert table.lookups == 1


def test_unknown_key_is_cached_too():
    table = FakeTable({})
    keys = ApiKeys(table, clock=FakeClock())
    assert keys.principal_for("rt_nope") is None
    assert keys.principal_for("rt_nope") is None
    assert table.lookups == 1


def test_revocation_takes_effect_after_ttl():
    table, clock = FakeTable({GOOD: LAPTOP}), FakeClock()
    keys = ApiKeys(table, ttl=60, clock=clock)
    assert keys.principal_for(GOOD) == LAPTOP
    table.rows.clear()  # revoked
    clock.t += 59
    assert keys.principal_for(GOOD) == LAPTOP  # still cached
    clock.t += 2
    assert keys.principal_for(GOOD) is None
    assert table.lookups == 2


def test_cache_is_bounded():
    table = FakeTable({})
    keys = ApiKeys(table, max_entries=3, clock=FakeClock())
    for i in range(10):
        keys.principal_for(f"rt_bad{i}")
    assert len(keys._cache) <= 3


# ----------------------------------------------------- the identity provider

ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_TestPool"
CLIENT = "client-abc"
USERINFO = "https://rocktalk.auth.us-east-1.amazoncognito.com/oauth2/userInfo"


def _rsa():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


KEY1, KEY2 = _rsa(), _rsa()


def _jwk(private, kid):
    d = jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    return {**d, "kid": kid, "use": "sig", "alg": "RS256"}


class FakeProvider:
    """The provider's discovery document, JWKS and userinfo, counting
    fetches. ``down`` makes every fetch fail as a dead network would."""

    def __init__(self, keys=None, email="ada@example.org"):
        self.keys = keys if keys is not None else {"k1": KEY1}
        self.email = email
        self.fetches: list[str] = []
        self.down = False
        self.issuer = ISSUER

    def __call__(self, url, bearer=None):
        self.fetches.append(url)
        if self.down:
            raise OSError("network unreachable")
        if url == discovery_url(ISSUER):
            return {
                "issuer": self.issuer,
                "jwks_uri": ISSUER + "/.well-known/jwks.json",
                "userinfo_endpoint": USERINFO,
            }
        if url == ISSUER + "/.well-known/jwks.json":
            return {"keys": [_jwk(k, kid) for kid, k in self.keys.items()]}
        if url == USERINFO:
            assert bearer
            if self.email is None:
                raise OSError("userinfo unreachable")
            return {"sub": "x", "email": self.email}
        raise AssertionError(f"unexpected fetch {url}")

    def jwks_fetches(self):
        return sum(u.endswith("jwks.json") for u in self.fetches)


def token(key=KEY1, kid="k1", alg="RS256", **overrides):
    """A Cognito-style access token: the app client in client_id, no aud."""
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "sub": "user-1",
        "client_id": CLIENT,
        "token_use": "access",
        "scope": "openid email",
        "iat": now,
        "exp": now + 3600,
        "username": "user-1",
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": kid} if kid else None)


def verifier(provider=None, clock=None, **kw):
    return TokenVerifier(
        ISSUER,
        [CLIENT],
        fetch=provider or FakeProvider(),
        clock=clock or FakeClock(),
        **kw,
    )


# --------------------------------------------------------------- TokenVerifier


def test_good_token_gives_its_claims():
    claims = verifier().verify(token())
    assert claims["sub"] == "user-1" and claims["iss"] == ISSUER


def test_aud_claim_names_the_client_too():
    v = verifier()
    assert v.verify(token(aud=CLIENT, client_id=None))["sub"] == "user-1"
    assert v.verify(token(aud=["other-api", CLIENT], client_id=None))["sub"] == "user-1"


@pytest.mark.parametrize(
    "bad, why",
    [
        (dict(client_id="someone-else"), "not issued for this API"),
        (dict(client_id=None), "not issued for this API"),
        (
            dict(aud="someone-else", client_id=CLIENT),
            "not issued for this API",
        ),  # aud wins
        (dict(token_use="id", aud=CLIENT, client_id=None), "not the ID token"),
        (
            dict(iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_Other"),
            "issuer",
        ),
        (dict(exp=int(time.time()) - 120), "expired"),
        (dict(exp=None), "exp"),
        (dict(sub=None), "sub"),
        (dict(iat=int(time.time()) + 3600), "iat"),
        (dict(nbf=int(time.time()) + 3600), "not yet valid"),
    ],
)
def test_bad_claims_are_refused(bad, why):
    with pytest.raises(TokenError, match=why):
        verifier().verify(token(**bad))


def test_leeway_allows_a_little_clock_skew():
    assert verifier().verify(token(exp=int(time.time()) - 5))


def test_wrong_signature_is_refused():
    # Right key id, signed by another key.
    with pytest.raises(TokenError, match="[Ss]ignature"):
        verifier().verify(token(key=KEY2))


def test_tampered_token_is_refused():
    head, body, sig = token().split(".")
    other_body = token(sub="admin").split(".")[1]
    with pytest.raises(TokenError, match="[Ss]ignature"):
        verifier().verify(f"{head}.{other_body}.{sig}")


@pytest.mark.parametrize("raw", ["", "garbage", "a.b.c", "Bearer x"])
def test_malformed_tokens_are_refused(raw):
    with pytest.raises(TokenError):
        verifier().verify(raw)


def test_alg_none_is_refused():
    now = int(time.time())
    unsigned = jwt.encode(
        {
            "iss": ISSUER,
            "sub": "user-1",
            "client_id": CLIENT,
            "iat": now,
            "exp": now + 60,
        },
        None,
        algorithm="none",
        headers={"kid": "k1"},
    )
    with pytest.raises(TokenError, match="algorithm"):
        verifier().verify(unsigned)


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def test_hs256_with_the_public_key_as_secret_is_refused():
    """The classic key-confusion attack: HMAC-sign with the RSA public key,
    which anyone can read from the JWKS. Built by hand: PyJWT won't sign it."""
    pem = KEY1.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    now = int(time.time())
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": "k1"}).encode())
    body = _b64(
        json.dumps(
            {
                "iss": ISSUER,
                "sub": "user-1",
                "client_id": CLIENT,
                "token_use": "access",
                "iat": now,
                "exp": now + 60,
            }
        ).encode()
    )
    sig = _b64(hmac.new(pem, f"{head}.{body}".encode(), hashlib.sha256).digest())
    with pytest.raises(TokenError, match="algorithm"):
        verifier().verify(f"{head}.{body}.{sig}")


def test_token_without_kid_is_refused():
    with pytest.raises(TokenError, match="key id"):
        verifier().verify(token(kid=None))


def test_keys_are_fetched_once_and_cached():
    provider, clock = FakeProvider(), FakeClock()
    v = verifier(provider, clock)
    for _ in range(5):
        v.verify(token())
    assert provider.jwks_fetches() == 1
    assert provider.fetches.count(discovery_url(ISSUER)) == 1


def test_keys_are_refetched_after_ttl():
    provider, clock = FakeProvider(), FakeClock()
    v = verifier(provider, clock, jwks_ttl=3600)
    v.verify(token())
    clock.t += 3601
    v.verify(token())
    assert provider.jwks_fetches() == 2


def test_rotated_key_is_picked_up():
    provider, clock = FakeProvider(), FakeClock()
    v = verifier(provider, clock, min_refresh=60)
    v.verify(token())
    provider.keys = {"k1": KEY1, "k2": KEY2}  # the provider publishes a new key
    clock.t += 61
    assert v.verify(token(key=KEY2, kid="k2"))
    assert provider.jwks_fetches() == 2


def test_unknown_key_ids_cant_hammer_the_provider():
    provider, clock = FakeProvider(), FakeClock()
    v = verifier(provider, clock, min_refresh=60)
    v.verify(token())
    for i in range(20):
        with pytest.raises(TokenError, match="unknown key"):
            v.verify(token(kid=f"made-up-{i}"))
    assert provider.jwks_fetches() == 1  # within min_refresh: no refetch
    clock.t += 61
    with pytest.raises(TokenError, match="unknown key"):
        v.verify(token(kid="made-up-again"))
    assert provider.jwks_fetches() == 2  # one refetch, then refused


def test_provider_down_before_any_keys_is_unavailable():
    provider = FakeProvider()
    provider.down = True
    with pytest.raises(TokenServiceUnavailable):
        verifier(provider).verify(token())


def test_provider_down_later_keeps_the_cached_keys():
    provider, clock = FakeProvider(), FakeClock()
    v = verifier(provider, clock, jwks_ttl=3600, min_refresh=60)
    v.verify(token())
    provider.down = True
    clock.t += 4000  # keys are stale, refetch fails
    assert v.verify(token())
    assert v.verify(token())  # and it doesn't retry on every request
    assert provider.jwks_fetches() == 2
    provider.down = False
    clock.t += 61
    v.verify(token())
    assert provider.jwks_fetches() == 3


def test_discovery_must_name_the_configured_issuer():
    provider = FakeProvider()
    provider.issuer = "https://evil.example"
    with pytest.raises(TokenServiceUnavailable):
        verifier(provider).verify(token())


def test_verifier_settings_are_checked():
    with pytest.raises(ValueError, match="https"):
        TokenVerifier("http://cognito.example", [CLIENT])
    with pytest.raises(ValueError, match="AUTH_AUDIENCE"):
        TokenVerifier(ISSUER, ["", ""])


def test_userinfo_asks_the_provider_with_the_token():
    v = verifier()
    tok = token()
    v.verify(tok)
    assert v.userinfo(tok)["email"] == "ada@example.org"


# -------------------------------------------------------------------- Users


class FakeUsers:
    """Stands in for the app_user table."""

    def __init__(self):
        self.rows: dict[tuple[str, str], Principal] = {}
        self.lookups = self.creates = 0

    def lookup(self, issuer, subject):
        self.lookups += 1
        return self.rows.get((issuer, subject))

    def create(self, issuer, subject, email):
        self.creates += 1
        return self.rows.setdefault(
            (issuer, subject), Principal(user_id=str(uuid.uuid4()), email=email)
        )


def test_first_request_creates_the_user_then_it_is_cached():
    table, calls = FakeUsers(), []
    users = Users(table.lookup, table.create, clock=FakeClock())
    claims = {"iss": ISSUER, "sub": "user-1"}

    def userinfo():
        calls.append(1)
        return {"email": "ada@example.org"}

    first = users.principal_for(claims, userinfo)
    assert first.email == "ada@example.org" and first.user_id
    assert users.principal_for(claims, userinfo) == first
    assert (table.lookups, table.creates, len(calls)) == (1, 1, 1)


def test_known_user_is_not_created_again():
    table = FakeUsers()
    known = table.create(ISSUER, "user-1", "ada@example.org")
    users = Users(table.lookup, table.create, clock=FakeClock())
    assert (
        users.principal_for(
            {"iss": ISSUER, "sub": "user-1"},
            lambda: pytest.fail("userinfo only for new users"),
        )
        == known
    )
    assert table.creates == 1


def test_email_claim_saves_the_userinfo_call():
    table = FakeUsers()
    users = Users(table.lookup, table.create, clock=FakeClock())
    p = users.principal_for(
        {"iss": ISSUER, "sub": "u", "email": "bo@example.org"},
        lambda: pytest.fail("not needed"),
    )
    assert p.email == "bo@example.org"


def test_userinfo_failure_still_creates_the_user():
    table = FakeUsers()
    users = Users(table.lookup, table.create, clock=FakeClock())

    def broken():
        raise OSError("timed out")

    p = users.principal_for({"iss": ISSUER, "sub": "u"}, broken)
    assert p.user_id and p.email is None


def test_same_subject_from_another_issuer_is_another_user():
    table = FakeUsers()
    users = Users(table.lookup, table.create, clock=FakeClock())
    a = users.principal_for({"iss": ISSUER, "sub": "u", "email": "a@x.org"}, dict)
    b = users.principal_for(
        {"iss": "https://other.example", "sub": "u", "email": "a@x.org"}, dict
    )
    assert a.user_id != b.user_id


# ------------------------------------------------ require_principal, over HTTP

OWNER = str(uuid.uuid4())
OWNED = new_key()


def _app(keys=None, provider=None, tokens=True, users=None):
    app = FastAPI()
    app.state.api_keys = ApiKeys(
        FakeTable(
            keys
            if keys is not None
            else {
                GOOD: LAPTOP,
                OWNED: Principal(
                    user_id=OWNER,
                    email="ada@example.org",
                    api_key_id=str(uuid.uuid4()),
                    api_key_name="script",
                ),
            }
        )
    )
    app.state.tokens = verifier(provider) if tokens else None
    app.state.users_table = users = users or FakeUsers()
    app.state.users = Users(users.lookup, users.create)
    api = APIRouter(dependencies=[Security(require_principal)])

    @api.get("/data")
    def data(request: Request):
        return vars(request.state.principal)

    @api.get("/me")
    def me(principal: Principal = Depends(require_principal)):
        return vars(principal)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    app.include_router(api)
    return app


@pytest.fixture
def client():
    return TestClient(_app())


def bearer(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_missing_credentials_is_401(client):
    r = client.get("/data")
    assert r.status_code == 401
    assert API_KEY_HEADER in r.json()["detail"] and "Bearer" in r.json()["detail"]
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_wrong_key_is_401(client):
    r = client.get("/data", headers={API_KEY_HEADER: "rt_wrong"})
    assert r.status_code == 401
    assert r.json()["detail"] == "invalid or revoked API key"


def test_good_key_passes_and_names_itself(client):
    r = client.get("/data", headers={API_KEY_HEADER: GOOD})
    assert r.status_code == 200
    assert r.json() == {
        "user_id": None,
        "email": None,
        "api_key_id": LAPTOP.api_key_id,
        "api_key_name": "laptop",
    }


def test_owned_key_carries_its_owner(client):
    r = client.get("/me", headers={API_KEY_HEADER: OWNED})
    assert r.status_code == 200
    assert r.json()["user_id"] == OWNER and r.json()["api_key_name"] == "script"


def test_key_in_query_string_is_not_accepted(client):
    # Keys in URLs end up in access logs and browser history.
    assert client.get("/data", params={"api_key": GOOD}).status_code == 401


def test_public_route_needs_no_credentials(client):
    assert client.get("/healthz").status_code == 200


def test_good_token_passes_and_creates_the_user_once():
    app = _app()
    client = TestClient(app)
    r = client.get("/me", headers=bearer(token()))
    assert r.status_code == 200
    body = r.json()
    assert body["email"] == "ada@example.org" and body["api_key_id"] is None
    uuid.UUID(body["user_id"])
    assert client.get("/data", headers=bearer(token())).json() == body
    assert app.state.users_table.creates == 1


@pytest.mark.parametrize(
    "tok, why",
    [
        (lambda: token(exp=int(time.time()) - 120), "expired token"),
        (lambda: token(key=KEY2), "invalid token"),
        (lambda: token(client_id="someone-else"), "not issued for this API"),
        (lambda: token(token_use="id", aud=CLIENT, client_id=None), "ID token"),
        (lambda: "not-a-jwt", "not a JWT"),
    ],
)
def test_bad_tokens_are_401(client, tok, why):
    r = client.get("/data", headers=bearer(tok()))
    assert r.status_code == 401
    assert why in r.json()["detail"]
    assert r.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def test_bad_token_doesnt_fall_back_to_a_good_key(client):
    r = client.get("/data", headers={**bearer(token(key=KEY2)), API_KEY_HEADER: GOOD})
    assert r.status_code == 401


def test_other_authorization_schemes_fall_through_to_the_key(client):
    headers = {"Authorization": "Basic dXNlcjpwdw==", API_KEY_HEADER: GOOD}
    assert client.get("/data", headers=headers).status_code == 200
    assert (
        client.get("/data", headers={"Authorization": "Basic dXNlcjpwdw=="}).status_code
        == 401
    )


def test_tokens_refused_when_not_configured():
    client = TestClient(_app(tokens=False))
    r = client.get("/data", headers=bearer(token()))
    assert r.status_code == 401
    assert "doesn't accept login tokens" in r.json()["detail"]
    assert client.get("/data", headers={API_KEY_HEADER: GOOD}).status_code == 200


def test_provider_outage_is_503_and_keys_still_work():
    provider = FakeProvider()
    provider.down = True
    client = TestClient(_app(provider=provider))
    assert client.get("/data", headers=bearer(token())).status_code == 503
    assert client.get("/data", headers={API_KEY_HEADER: GOOD}).status_code == 200


def test_openapi_offers_both_credentials(client):
    spec = client.get("/openapi.json").json()
    schemes = spec["components"]["securitySchemes"]
    assert schemes["APIKeyHeader"] == {
        "type": "apiKey",
        "in": "header",
        "name": API_KEY_HEADER,
        "description": schemes["APIKeyHeader"]["description"],
    }
    assert schemes["HTTPBearer"]["scheme"] == "bearer"
    assert schemes["HTTPBearer"]["bearerFormat"] == "JWT"
    # A list of alternatives: either one will do.
    assert spec["paths"]["/data"]["get"]["security"] == [
        {"HTTPBearer": []},
        {"APIKeyHeader": []},
    ]
    assert "security" not in spec["paths"]["/healthz"]["get"]


# --------------------------------------------------------- unprotected_routes


def test_unprotected_routes_finds_open_data_routes():
    app = _app()

    @app.get("/leak")
    def leak():
        return {}

    @app.get("/also-guarded", dependencies=[Security(require_principal)])
    def also_guarded():
        return {}

    def needs_principal(p: Principal = Depends(require_principal)):
        return p

    @app.get("/nested")
    def nested(_: Principal = Depends(needs_principal)):
        return {}

    assert unprotected_routes(app.routes, {"/healthz"}) == ["/leak"]
    assert unprotected_routes(app.routes, {"/healthz", "/leak"}) == []


def test_unprotected_routes_looks_inside_included_routers():
    # FastAPI 0.16x keeps an included router as one wrapper entry in
    # app.routes; a check of top-level routes alone would see none of these.
    app = FastAPI()
    guarded = APIRouter(dependencies=[Security(require_principal)])
    inner = APIRouter()
    exposed = APIRouter(prefix="/v2")

    @guarded.get("/data")
    def data():
        return {}

    @inner.get("/deep")
    def deep():
        return {}

    @exposed.get("/leak")
    def leak():
        return {}

    guarded.include_router(inner, prefix="/in")  # inherits guarded's dependency
    app.include_router(guarded)
    app.include_router(exposed)

    assert unprotected_routes(app.routes, set()) == ["/v2/leak"]


def test_unprotected_routes_ignores_docs_pages():
    app = _app()
    paths = {getattr(r, "path", None) for r in app.routes}
    assert {"/openapi.json", "/docs"} <= paths
    assert unprotected_routes(app.routes, {"/healthz"}) == []


def test_a_route_guarded_only_by_its_own_check_counts_as_open():
    """Only require_principal counts: a hand-rolled header check would slip
    past the token and key logic, so the startup check flags it."""
    app = FastAPI()

    def my_check(request: Request):
        return request.headers.get(API_KEY_HEADER)

    @app.get("/sneaky", dependencies=[Depends(my_check)])
    def sneaky():
        return {}

    assert unprotected_routes(app.routes, set()) == ["/sneaky"]


def test_unprotected_routes_checks_every_copy_of_a_router_included_twice():
    # main.py includes its routers under /api and again at their old paths
    # (#191); a leak shows up at both, and the hidden copy is checked too.
    app = FastAPI()
    guarded = APIRouter(dependencies=[Security(require_principal)])
    open_ = APIRouter()

    @guarded.get("/data")
    def data():
        return {}

    @open_.get("/leak")
    def leak():
        return {}

    for router in (guarded, open_):
        app.include_router(router, prefix="/api")
        app.include_router(router, include_in_schema=False)

    assert unprotected_routes(app.routes, set()) == ["/api/leak", "/leak"]
    assert unprotected_routes(app.routes, {"/api/leak"}) == ["/leak"]
