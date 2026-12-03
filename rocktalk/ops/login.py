"""Log in to RockTalk in the browser and print an access token (#188).

    uv run python rocktalk/ops/login.py
    TOKEN=$(uv run python rocktalk/ops/login.py)
    curl -H "Authorization: Bearer $TOKEN" https://rocktalk.gtfscast.com/api/me

It opens the identity provider's login page (Amazon Cognito managed login,
terraform/auth.tf), where you can sign up, log in, reset a password, or sign
in with Google once that's set up. The browser then comes back to a one-shot
server on http://localhost:8765/callback, and the script swaps the code it
brings for tokens (OAuth authorization code flow with PKCE, so the app client
needs no secret). It prints the access token, which lasts an hour; --json
prints the whole token response, refresh token included.

Your first API request with the token creates your RockTalk account.

The issuer and app client id come from AUTH_ISSUER and AUTH_CLIENT_ID (or
the flags). `terraform -chdir=terraform output` shows them as auth_issuer
and auth_client_id. The callback URL must be one of the app client's
(auth_callback_urls in Terraform).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

if __package__ in (None, ""):  # run as rocktalk/ops/login.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.auth import discovery_url, fetch_json


DEFAULT_PORT = 8765
CALLBACK_PATH = "/callback"
SCOPES = "openid email"
TIMEOUT_S = 300


def pkce_pair() -> tuple[str, str]:
    """(code_verifier, code_challenge) for PKCE's S256 method (RFC 7636)."""
    verifier = secrets.token_urlsafe(64)  # 86 characters, within the 43-128 allowed
    return verifier, s256(verifier)


def s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorize_url(
    endpoint: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    challenge: str,
    scope: str = SCOPES,
) -> str:
    return (
        endpoint
        + "?"
        + urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scope": scope,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    )


PAGE = """<!doctype html><meta charset="utf-8"><title>RockTalk</title>
<body style="font: 16px system-ui; margin: 3em">
<p>{message}</p><p>You can close this tab.</p></body>"""


def wait_for_callback(
    port: int, timeout: float = TIMEOUT_S, ready: Callable[[], None] | None = None
) -> dict[str, str]:
    """Serve one request to http://localhost:<port>/callback and return its
    query parameters. ``ready`` is called once the server is listening."""
    got: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (http.server's name)
            url = urlsplit(self.path)
            if url.path != CALLBACK_PATH:
                self.send_error(404)
                return
            got.update({k: v[0] for k, v in parse_qs(url.query).items()})
            ok = "code" in got
            body = PAGE.format(
                message="Logged in to RockTalk."
                if ok
                else "Login didn't finish: " + got.get("error", "no code")
            )
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):  # keep stderr for the script's own messages
            pass

    deadline = time.monotonic() + timeout
    with HTTPServer(("localhost", port), Handler) as server:
        if ready:
            ready()
        while not got:  # other requests (a favicon) don't end it
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"no login within {timeout:.0f} s")
            server.timeout = remaining
            server.handle_request()  # returns after `timeout` with no request
    return got


def exchange_code(
    token_endpoint: str,
    client_id: str,
    code: str,
    redirect_uri: str,
    verifier: str,
    post: Callable[..., Any] = fetch_json,
) -> dict[str, Any]:
    form = urlencode(
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
    ).encode()
    try:
        tokens = post(token_endpoint, data=form)
    except (
        urllib.error.HTTPError
    ) as e:  # the reason is in the body: {"error": "invalid_grant"}
        raise RuntimeError(
            f"the token endpoint refused the code ({e.code}): "
            f"{e.read(500).decode(errors='replace')}"
        ) from None
    if not isinstance(tokens, dict) or "access_token" not in tokens:
        raise RuntimeError(f"token endpoint gave no access token: {tokens!r}")
    return tokens


def login(
    issuer: str,
    client_id: str,
    port: int = DEFAULT_PORT,
    open_browser: Callable[[str], Any] = webbrowser.open,
    fetch: Callable[..., Any] = fetch_json,
    timeout: float = TIMEOUT_S,
) -> dict[str, Any]:
    """Run the whole flow; returns the token endpoint's response."""
    config = fetch(discovery_url(issuer))
    redirect_uri = f"http://localhost:{port}{CALLBACK_PATH}"
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    url = authorize_url(
        config["authorization_endpoint"], client_id, redirect_uri, state, challenge
    )

    def ready():
        print(
            f"Opening the RockTalk login page. If no browser opens, visit:\n  {url}",
            file=sys.stderr,
        )
        # Opened from another thread so a browser that blocks can't stall the server.
        threading.Thread(target=open_browser, args=(url,), daemon=True).start()

    params = wait_for_callback(port, timeout, ready)
    if params.get("state") != state:
        raise RuntimeError("the login page answered with the wrong state; try again")
    if "code" not in params:
        raise RuntimeError(
            f"login failed: {params.get('error_description') or params.get('error')}"
        )
    return exchange_code(
        config["token_endpoint"],
        client_id,
        params["code"],
        redirect_uri,
        verifier,
        post=fetch,
    )


def main(argv=None):
    from dotenv import load_dotenv

    load_dotenv()

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--issuer",
        default=os.getenv("AUTH_ISSUER"),
        help="the user pool's issuer URL (default: $AUTH_ISSUER)",
    )
    ap.add_argument(
        "--client-id",
        default=os.getenv("AUTH_CLIENT_ID"),
        help="the app client id (default: $AUTH_CLIENT_ID)",
    )
    ap.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"port of the localhost callback (default {DEFAULT_PORT})",
    )
    ap.add_argument(
        "--json",
        action="store_true",
        help="print the whole token response, not just the access token",
    )
    ap.add_argument(
        "--no-browser", action="store_true", help="only print the login URL"
    )
    args = ap.parse_args(argv)
    if not (args.issuer and args.client_id):
        ap.error("give --issuer and --client-id, or set AUTH_ISSUER and AUTH_CLIENT_ID")

    try:
        tokens = login(
            args.issuer,
            args.client_id,
            args.port,
            open_browser=(lambda url: None) if args.no_browser else webbrowser.open,
        )
    except (RuntimeError, TimeoutError, OSError) as e:
        raise SystemExit(str(e)) from None
    print(json.dumps(tokens, indent=2) if args.json else tokens["access_token"])


if __name__ == "__main__":
    main()
