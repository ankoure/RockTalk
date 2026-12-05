"""tests/fakes.py: the fake HTTP the resolver tests share."""

import pytest
import requests

from fakes import FakeResponse, FakeSession, use_session
from rocktalk.resolvers import http


def test_a_response_has_its_body_in_every_form():
    r = FakeResponse("https://x/a", payload={"a": [1]})
    assert r.json() == {"a": [1]} and r.text == '{"a": [1]}'
    assert r.content == b'{"a": [1]}' and r.raw.read(4, decode_content=True) == b'{"a"'
    r.json()["a"].append(2)  # a copy: the payload is the test's fixture
    assert r.json() == {"a": [1]}
    assert FakeResponse(text='{"b": 1}').json() == {"b": 1}
    assert FakeResponse(body=b"caf\xc3\xa9").text == "café"
    assert FakeResponse(status_code=404).json() is None


def test_a_response_raises_as_requests_does():
    FakeResponse(status_code=302, headers={"location": "/b"}).raise_for_status()
    r = FakeResponse("https://x/a", status_code=404)
    with pytest.raises(requests.HTTPError, match="404") as e:
        r.raise_for_status()
    assert e.value.response is r and not r.ok


def test_headers_ignore_case_and_say_whether_it_redirects():
    r = FakeResponse(status_code=302, headers={"location": "/b"}, content_type="a/b")
    assert r.headers["Location"] == "/b" and r.headers.get("content-type") == "a/b"
    assert r.is_redirect and not FakeResponse(headers={"Location": "/b"}).is_redirect


def test_a_session_serves_its_routes_and_records_the_calls(monkeypatch):
    page = FakeResponse("https://x/final", "<p>moved</p>")
    s = use_session(
        monkeypatch,
        {"https://x/a": "<p>a</p>", "https://x/j": [1], "https://x/m": page},
    )
    assert http.session() is s
    assert (s.get("https://x/a", timeout=5).text, s.get("https://x/j").json()) == (
        "<p>a</p>",
        [1],
    )
    assert s.get("https://x/m") is page
    assert s.head("https://x/none").status_code == 404
    assert s.calls[0] == ("GET", "https://x/a", {"timeout": 5})
    assert s.requested[-1] == "https://x/none" and len(s.calls) == 4


def test_a_session_for_a_module_with_its_own(monkeypatch):
    import types

    mod = types.SimpleNamespace(session=None)
    s = use_session(monkeypatch, {}, mod)
    assert mod.session() is s and isinstance(s, FakeSession)
    assert http._session is not s
