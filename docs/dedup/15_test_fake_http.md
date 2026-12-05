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

- [ ] `tests/fakes.py`, with its own short test.
- [ ] The simple ones first (a dict of pages, GET only): dggs, kgs, ugs, sdgs, nmbgmr, igs, wgnhs, nps_datastore, lgs_index.
- [ ] GET and HEAD: isgs, nbmg, dogami, nebraska_csd.
- [ ] JSON APIs: arcgis_item, arcgis_export, azgs, dspace7, long_tail_a.
- [ ] The rest, keeping local sessions where they hold state.

## Tests

The tests are the code here: the suite passing unchanged is the check.

## Done when

`grep -c 'class FakeResponse' tests/*.py` counts only `fakes.py` and the files deliberately left.
