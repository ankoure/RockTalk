# Fake HTTP in the resolver tests (cluster 15)

**What we found:** a `FakeResponse` class in 22 test files, and about ten route-serving fake sessions. **Effort:** M. **Payoff:** about 300 lines; a new resolver test starts from one import.

## Why

Since cluster 1, every resolver sends its requests through `resolvers/http.session()`. The tests replace it, and each file wrote its own stand-in for a `requests.Response` and for the session.

## Where it is

`class FakeResponse` in: `test_arcgis_export`, `test_arcgis_item`, `test_azgs_resolvers`, `test_colorado_gs`, `test_dggs`, `test_dogami`, `test_dspace7`, `test_isgs`, `test_kgs`, `test_lgs_index`, `test_long_tail_a`, `test_mbmg`, `test_mdeq_resolver`, `test_nbmg`, `test_nmbgmr`, `test_nps_datastore`, `test_resolvers`, `test_sdgs`, `test_ugs`, `test_usgs_pubs`, `test_va_energy_store`, `test_vermont`, `test_wgnhs` (and `FakeHead` in `test_nebraska_csd`).

Route servers: `FakeSession` (`test_azgs_resolvers`, `test_long_tail_a`, `test_mbmg`, `test_mdeq_resolver`, `test_resolvers`), `fake_http` (`test_dogami`, `test_isgs`, `test_nbmg`, `test_resolvers`), `fake_get` (`test_dggs`, `test_lgs_index`), `fake_session` (`test_colorado_gs`), `fake_web` (`test_usgs_pubs`), `fake_api` (`test_nps_datastore`).

A one-line fixture reader (`fixture`, `page`, `load`, `_read`) in about 15 files.

## What's the same, what varies

```
same:   a response with some of url / text / status_code / headers / json(), and raise_for_status();
        a session whose get (and sometimes head) looks the URL up in a dict and records the call;
        installed with monkeypatch.setattr(http, "_session", …)
varies: which fields each response carries
        raise_for_status raises RuntimeError (most) or requests.HTTPError (arcgis_item, …)
        json() returns the body, or a deep copy
        an unknown URL → 404 response, or AssertionError
        how params are folded into the route key
```

## Design

`tests/fakes.py` (imported as a module; `conftest.py` stays for fixtures):

```python
class FakeResponse:
    def __init__(self, url="", text="", status_code=200, payload=None, headers=None, content=None): ...
    def json(self): ...               # a copy of payload
    def raise_for_status(self): ...   # requests.HTTPError with .response set

class FakeSession:
    """routes: {url: FakeResponse | str | dict | callable}. A str is a 200 page,
    a dict a 200 JSON body. An unknown URL is a 404. ``calls`` records each request."""
    def get(self, url, params=None, **kw): ...
    def head(self, url, **kw): ...

def use_session(monkeypatch, routes) -> FakeSession: ...   # patches http._session
def fixture_text(*parts, encoding="utf-8") -> str: ...
def fixture_json(*parts): ...
```

## Decisions to make first

- **`requests.HTTPError`, with `.response`.** `beg_store.resolve_catalog` reads `e.response.status_code`, and resolvers catch `requests.HTTPError` or `requests.RequestException`. Tests that today raise `RuntimeError` and assert on it need the new type.
- **Fakes with state stay local** and reuse `FakeResponse`: `test_mbmg`'s redirects and heads, `test_va_energy_store`'s `FakeStore`, `test_usgs_pubs`'s `FakeRaw` stream.
- **Do it file by file.** Each conversion is independent, and a file can be left as it is.

## Steps

- [x] `tests/fakes.py`, with its own short test (`tests/test_fakes.py`).
- [x] `FakeResponse` in all 23 files (22 `FakeResponse` classes, and `FakeHead` in `test_nebraska_csd`).
- [x] `FakeSession` and `use_session` where a dict of pages was all the test had: `test_long_tail_a` (its own pair, moved), `test_nmbgmr`, `test_vermont`.
- [ ] The other route servers. Left, see below.

### What changed from the design

- **The response is shared everywhere; most route servers stay.** The 23 response classes were the same idea with the fields in a different order. The route servers are not: each one's `routes` means something of its own. In `test_dggs` a route is `(final url, fixture id)`; in `test_kgs` a fixture name or a status; in `test_dogami` an unlisted URL is S3's 403 page; in `test_wgnhs` the key is a package id from the query; in `test_resolvers` it is `(method, url prefix)`. One `FakeSession` covering them would need a flag for each, or every test's routes rewritten into responses, which hides what the test says. So each keeps its `get` and builds `FakeResponse`s in it.
- **`FakeResponse` takes its body three ways:** `text`, `body` (bytes) or `payload` (what `json()` returns). The other forms follow, so one class serves the tests that read `.text`, `.content`, `.raw` or `.json()`. Arguments after `status_code` are keyword-only: the 23 classes had five different positional orders.
- **`use_session(monkeypatch, routes, module=None)`.** Without `module` it replaces `http._session`. `test_long_tail_a` replaces a module's own `session`, so it passes `module=`.
- **No `fixture_text` or `fixture_json`.** The readers are one line each and differ in folder, file-name pattern and encoding (`test_dggs` reads latin-1). A shared one would be the same line with more arguments.
- **The decision above, as taken:** `raise_for_status` raises `requests.HTTPError` with `.response` set. Three tests asserted `RuntimeError` from the fake and now assert `requests.HTTPError`: `test_dggs.test_resolve_http_error`, `test_colorado_gs` (`:459`) and `test_nbmg.test_head_errors_other_than_missing_propagate`. No other test changed its outcome.

### What the fakes do differently now

| | Before (in some files) | Now |
|---|---|---|
| `raise_for_status` | `RuntimeError`; or `HTTPError` with `response=None` | `requests.HTTPError` carrying the response |
| `headers` | a plain dict, or none | case-insensitive, as requests' |
| `json()` | the test's own object | a copy of it |
| `test_long_tail_a`: a URL with no route | `AssertionError` | a 404 response (the resolver then raises) |
| `usgs_pubs`: `raw.read(n)` | the first `n` bytes every time | consumes the stream |

All of these are closer to `requests`. A resolver that caught `requests.RequestException` was never exercised by a fake that raised `RuntimeError`; it is now.

### Left as they are

- The route servers named above, and `test_mbmg`'s `FakeSession`, `test_mdeq_resolver`'s (it has a default page for any URL), `test_va_energy_store`'s `FakeStore` and `test_resolvers`' prefix router. All build the shared `FakeResponse`.
- The fixture readers.

344 lines out of the 23 test files; `fakes.py` is 131 and its test 58, so 155 fewer in all. The estimate of 300 assumed the route servers went too.

## Tests

The tests are the code here. The suite passes with the same tests as before plus the five in `tests/test_fakes.py` (3647 passed, 58 skipped).

## Done when

`grep -c 'class FakeResponse' tests/*.py` counts only `fakes.py`. ✓
