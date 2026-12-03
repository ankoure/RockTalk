"""rocktalk/ops/login.py: the browser login that prints an access token (#188).

The provider is faked: the "browser" is a thread that follows the login URL's
redirect_uri back to the script's localhost server, the way the provider's
login page would after a successful sign-in.
"""

import io
import socket
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from ops import login
from api.auth import discovery_url


ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_TestPool"
DOMAIN = "https://rocktalk.auth.us-east-1.amazoncognito.com"


def test_s256_matches_rfc_7636():
    # RFC 7636, Appendix B.
    assert (
        login.s256("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")
        == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )


def test_pkce_pair():
    verifier, challenge = login.pkce_pair()
    assert 43 <= len(verifier) <= 128
    assert challenge == login.s256(verifier)
    assert login.pkce_pair()[0] != verifier


def test_authorize_url():
    url = login.authorize_url(
        DOMAIN + "/oauth2/authorize",
        "cid",
        "http://localhost:8765/callback",
        "st",
        "ch",
    )
    parts = urlsplit(url)
    q = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert parts.path == "/oauth2/authorize"
    assert q == {
        "response_type": "code",
        "client_id": "cid",
        "redirect_uri": "http://localhost:8765/callback",
        "scope": "openid email",
        "state": "st",
        "code_challenge": "ch",
        "code_challenge_method": "S256",
    }


def _free_port():
    with socket.socket() as s:
        s.bind(("localhost", 0))
        return s.getsockname()[1]


class FakeProvider:
    """Discovery and the token endpoint; checks the PKCE verifier."""

    def __init__(self):
        self.challenge = None
        self.posted = None

    def __call__(self, url, data=None, bearer=None):
        if url == discovery_url(ISSUER):
            return {
                "issuer": ISSUER,
                "authorization_endpoint": DOMAIN + "/oauth2/authorize",
                "token_endpoint": DOMAIN + "/oauth2/token",
            }
        if url == DOMAIN + "/oauth2/token":
            self.posted = {k: v[0] for k, v in parse_qs(data.decode()).items()}
            if login.s256(self.posted["code_verifier"]) != self.challenge:
                raise urllib.error.HTTPError(
                    url,
                    400,
                    "Bad Request",
                    {},
                    io.BytesIO(b'{"error":"invalid_grant"}'),
                )
            return {
                "access_token": "at",
                "id_token": "it",
                "refresh_token": "rt",
                "token_type": "Bearer",
                "expires_in": 3600,
            }
        raise AssertionError(url)


def browser(provider, answer=None, first_path=None):
    """Opens the login URL: 'logs in' and follows the redirect back."""

    def open_url(url):
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        provider.challenge = q["code_challenge"]
        back = q["redirect_uri"]
        if first_path:  # e.g. the browser asking for a favicon first
            try:
                urllib.request.urlopen(back.replace("/callback", first_path), timeout=5)
            except urllib.error.HTTPError:
                pass
        params = answer(q) if answer else {"code": "the-code", "state": q["state"]}
        try:
            urllib.request.urlopen(back + "?" + urlencode(params), timeout=5).read()
        except urllib.error.HTTPError:
            pass

    return open_url


def test_full_flow_gets_tokens():
    provider = FakeProvider()
    port = _free_port()
    tokens = login.login(
        ISSUER,
        "cid",
        port,
        open_browser=browser(provider, first_path="/favicon.ico"),
        fetch=provider,
        timeout=10,
    )
    assert tokens["access_token"] == "at"
    assert provider.posted["grant_type"] == "authorization_code"
    assert provider.posted["code"] == "the-code"
    assert provider.posted["client_id"] == "cid"
    assert provider.posted["redirect_uri"] == f"http://localhost:{port}/callback"


def test_wrong_state_is_refused():
    provider = FakeProvider()
    with pytest.raises(RuntimeError, match="state"):
        login.login(
            ISSUER,
            "cid",
            _free_port(),
            open_browser=browser(provider, lambda q: {"code": "c", "state": "forged"}),
            fetch=provider,
            timeout=10,
        )


def test_login_error_is_reported():
    provider = FakeProvider()

    def answer(q):
        return {
            "error": "access_denied",
            "error_description": "user cancelled",
            "state": q["state"],
        }

    with pytest.raises(RuntimeError, match="user cancelled"):
        login.login(
            ISSUER,
            "cid",
            _free_port(),
            open_browser=browser(provider, answer),
            fetch=provider,
            timeout=10,
        )


def test_refused_code_shows_the_providers_reason():
    provider = FakeProvider()

    def wrong_verifier(url, data=None, bearer=None):
        if data is not None:
            data = data.replace(b"code_verifier=", b"code_verifier=x")
        return provider(url, data=data, bearer=bearer)

    with pytest.raises(RuntimeError, match="invalid_grant"):
        login.login(
            ISSUER,
            "cid",
            _free_port(),
            open_browser=browser(provider),
            fetch=wrong_verifier,
            timeout=10,
        )


def test_no_login_times_out():
    with pytest.raises(TimeoutError):
        login.login(
            ISSUER,
            "cid",
            _free_port(),
            open_browser=lambda url: None,
            fetch=FakeProvider(),
            timeout=0.5,
        )
