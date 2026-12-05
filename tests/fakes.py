"""Stand-ins for HTTP in the resolver tests.

Resolvers send their requests through ``resolvers.http.session()``. A test
replaces that session with something that answers from fixtures:

- ``FakeResponse`` is the answer: as much of a ``requests.Response`` as the
  resolvers read.
- ``FakeSession`` serves a dict of them by URL, for a test that needs no
  more than that. A test whose routes mean something of their own (a fixture
  name, a redirect, a status) keeps its own ``get`` and builds
  ``FakeResponse``s in it.
- ``use_session`` installs a ``FakeSession``.
"""

from __future__ import annotations

import copy
import io
import json

import requests
from requests.structures import CaseInsensitiveDict

from rocktalk.resolvers import http

_REDIRECTS = (301, 302, 303, 307, 308)


class FakeResponse:
    """One response. Give the body as ``text``, as ``body`` (bytes), or as
    ``payload`` (what ``json()`` returns); the other forms follow from it."""

    def __init__(
        self,
        url: str = "",
        text: str = "",
        status_code: int = 200,
        *,
        payload=None,
        body: bytes | None = None,
        headers=None,
        content_type: str | None = None,
        history=None,
    ):
        self.url = url
        self.status_code = status_code
        self.ok = status_code < 400
        self.encoding = "utf-8"
        self.headers = CaseInsensitiveDict(headers or {})
        if content_type is not None:
            self.headers["Content-Type"] = content_type
        self.history = history or []
        self.closed = False
        self._payload = payload
        if body is None:
            body = (json.dumps(payload) if payload is not None else text).encode()
        if not text:
            text = body.decode("utf-8", "replace")
        self.text = text
        self.content = body
        self.raw = _Raw(body)

    @property
    def is_redirect(self) -> bool:
        return "Location" in self.headers and self.status_code in _REDIRECTS

    def json(self):
        """The payload (a copy, so a test's fixture isn't changed), or the
        text parsed; None for an empty body."""
        if self._payload is not None or not self.text:
            return copy.deepcopy(self._payload)
        return json.loads(self.text)

    def raise_for_status(self) -> None:
        """As requests does: an HTTPError that carries the response."""
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def close(self) -> None:
        self.closed = True


class _Raw(io.BytesIO):
    """``response.raw`` of a streamed request."""

    def read(self, n=-1, decode_content=False):
        return super().read(n)


class FakeSession:
    """Serves ``routes``: {url: FakeResponse, or a str (a 200 page at that
    URL), or a dict or list (a 200 JSON body)}. Any other URL is a 404.
    ``calls`` records each request as (method, url, keyword arguments)."""

    def __init__(self, routes=None):
        self.routes = dict(routes or {})
        self.calls: list[tuple[str, str, dict]] = []

    def _answer(self, method, url, kwargs):
        self.calls.append((method, url, kwargs))
        entry = self.routes.get(url)
        if entry is None:
            return FakeResponse(url, status_code=404)
        if isinstance(entry, str):
            return FakeResponse(url, entry)
        if isinstance(entry, (dict, list)):
            return FakeResponse(url, payload=entry)
        return entry

    def get(self, url, **kwargs):
        return self._answer("GET", url, kwargs)

    def head(self, url, **kwargs):
        return self._answer("HEAD", url, kwargs)

    @property
    def requested(self) -> list[str]:
        """The URLs asked for, in order."""
        return [url for _method, url, _kwargs in self.calls]


def use_session(monkeypatch, routes=None, module=None) -> FakeSession:
    """Make ``routes`` what the resolvers' session serves. With ``module``,
    replace that module's own ``session`` instead (one that holds a session
    function of its own)."""
    fake = FakeSession(routes)
    if module is None:
        monkeypatch.setattr(http, "_session", fake)
    else:
        monkeypatch.setattr(module, "session", lambda: fake)
    return fake
