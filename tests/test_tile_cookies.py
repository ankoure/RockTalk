"""Signed cookies for the map tiles (rocktalk/api/tile_cookies.py, #184).

main.py can't be imported here (see tests/test_api_auth.py), so the endpoint
is wired into a small app the way main.py wires it.
"""

import base64
import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.signers import CloudFrontSigner
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from api.tile_cookies import (
    COOKIE_PATH,
    DEFAULT_TTL_S,
    TileCookieSigner,
    cloudfront_b64,
    custom_policy,
    set_cookies,
    signer_from_env,
)


RESOURCE = "https://rocktalk.example.com/tiles/*"
KEY_ID = "K2JCJMDEHXQW5F"
NOW = 1_800_000_000

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = _KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.TraditionalOpenSSL,
    serialization.NoEncryption(),
)


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.translate(str.maketrans("-_~", "+=/")))


def _signer(**kw) -> TileCookieSigner:
    return TileCookieSigner(KEY_ID, PEM, RESOURCE, clock=lambda: NOW + 0.7, **kw)


# --------------------------------------------------------------- signing


def test_cloudfront_b64_replaces_the_three_characters():
    data = bytes(
        [0xFB, 0xFF, 0xFE, 0x3E]
    )  # base64 "+//+Pg==": every replaced character
    assert base64.b64encode(data) == b"+//+Pg=="
    assert cloudfront_b64(data) == "-~~-Pg__"


def test_policy_is_compact_json():
    p = custom_policy(RESOURCE, NOW)
    assert p == (
        '{"Statement":[{"Resource":"https://rocktalk.example.com/tiles/*",'
        '"Condition":{"DateLessThan":{"AWS:EpochTime":1800000000}}}]}'
    )


def test_cookies_carry_a_policy_its_signature_and_the_key_id():
    c = _signer().sign()
    assert set(c.values) == {
        "CloudFront-Policy",
        "CloudFront-Signature",
        "CloudFront-Key-Pair-Id",
    }
    assert c.values["CloudFront-Key-Pair-Id"] == KEY_ID
    assert c.expires == NOW + DEFAULT_TTL_S
    assert c.max_age == DEFAULT_TTL_S
    policy = _unb64(c.values["CloudFront-Policy"])
    assert json.loads(policy) == {
        "Statement": [
            {
                "Resource": RESOURCE,
                "Condition": {"DateLessThan": {"AWS:EpochTime": c.expires}},
            }
        ]
    }
    # Raises InvalidSignature if it doesn't verify.
    _KEY.public_key().verify(
        _unb64(c.values["CloudFront-Signature"]),
        policy,
        padding.PKCS1v15(),
        hashes.SHA1(),
    )
    for v in c.values.values():
        assert not set(v) & set("+=/")


def test_matches_botocore_signed_url():
    """botocore's CloudFrontSigner makes signed URLs with the same policy,
    signature and encoding as signed cookies. RSA PKCS#1 v1.5 signatures are
    deterministic, so the two must agree byte for byte."""
    c = _signer(ttl_s=3600).sign()
    signer = CloudFrontSigner(
        KEY_ID, lambda msg: _KEY.sign(msg, padding.PKCS1v15(), hashes.SHA1())
    )
    url = signer.generate_presigned_url(
        "https://rocktalk.example.com/tiles/features.pmtiles",
        policy=signer.build_policy(RESOURCE, datetime.fromtimestamp(c.expires, UTC)),
    )
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert q == {
        "Policy": c.values["CloudFront-Policy"],
        "Signature": c.values["CloudFront-Signature"],
        "Key-Pair-Id": KEY_ID,
    }


def test_ttl_sets_the_expiry():
    assert _signer(ttl_s=600).sign().expires == NOW + 600


def test_rejects_a_non_rsa_key():
    ec_pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with pytest.raises(ValueError, match="RSA"):
        TileCookieSigner(KEY_ID, ec_pem, RESOURCE)


# ------------------------------------------------------------ settings

ENV = {
    "TILES_KEY_PAIR_ID": KEY_ID,
    "TILES_SIGNING_KEY": base64.b64encode(PEM).decode(),
    "TILES_COOKIE_RESOURCE": RESOURCE,
}


def test_off_without_settings():
    assert signer_from_env({}) is None
    assert signer_from_env({"TILES_KEY_PAIR_ID": ""}) is None


def test_from_env():
    s = signer_from_env(ENV)
    assert (s.key_pair_id, s.resource, s.ttl_s) == (KEY_ID, RESOURCE, DEFAULT_TTL_S)
    assert signer_from_env({**ENV, "TILES_COOKIE_TTL_S": "3600"}).ttl_s == 3600


def test_pkcs8_key_works_too():
    pkcs8 = _KEY.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    assert signer_from_env(
        {**ENV, "TILES_SIGNING_KEY": base64.b64encode(pkcs8).decode()}
    )


@pytest.mark.parametrize("name", sorted(ENV))
def test_half_configured_fails(name):
    with pytest.raises(RuntimeError, match="need all of"):
        signer_from_env({**ENV, name: ""})


@pytest.mark.parametrize(
    "bad, match",
    [
        (
            {"TILES_SIGNING_KEY": PEM.decode()},
            "base64",
        ),  # the PEM itself, not its base64
        (
            {"TILES_SIGNING_KEY": base64.b64encode(b"nope").decode()},
            "bad tile cookie settings",
        ),
        ({"TILES_COOKIE_TTL_S": "0"}, "positive"),
        ({"TILES_COOKIE_TTL_S": "12h"}, "bad tile cookie settings"),
    ],
)
def test_bad_settings_fail(bad, match):
    with pytest.raises(RuntimeError, match=match):
        signer_from_env({**ENV, **bad})


# ------------------------------------------------------------- the endpoint


def _client(signer) -> TestClient:
    """POST /session/tiles as main.py has it, minus the API-key check."""
    app = FastAPI()

    @app.post("/session/tiles")
    def tile_session(response: Response):
        c = signer.sign()
        set_cookies(response, c)
        return {"expires": c.expires}

    return TestClient(app, base_url="https://testserver")


def test_set_cookie_headers():
    r = _client(_signer()).post("/session/tiles")
    headers = r.headers.get_list("set-cookie")
    assert len(headers) == 3
    for h in headers:
        name, _, rest = h.partition("=")
        value, *attrs = rest.split("; ")
        assert (
            value == _signer().sign().values[name]
        )  # same clock, so the same cookie; unquoted
        attrs = {a.split("=")[0].lower(): a.partition("=")[2] for a in attrs}
        assert attrs["path"] == COOKIE_PATH
        assert attrs["max-age"] == str(DEFAULT_TTL_S)
        assert attrs["samesite"].lower() == "strict"
        assert {"secure", "httponly"} <= set(attrs)
        assert "domain" not in attrs  # host-only: just the API's domain


def test_client_sends_the_cookies_to_tiles_only():
    client = _client(_signer())
    client.post("/session/tiles")
    jar = client.cookies.jar
    assert {c.name for c in jar} == {
        "CloudFront-Policy",
        "CloudFront-Signature",
        "CloudFront-Key-Pair-Id",
    }
    assert {c.path for c in jar} == {COOKIE_PATH}
