"""ArcGIS layer export paging (rocktalk/arcgis_export.py). Offline.

FGS_PUBLIC/MapServer/6 (#25) answers HTTP 500 for its 37 full-resolution
statewide polygons in one query but serves them a few at a time; the
export halves a page the server can't build.
"""

import json
import re
from types import SimpleNamespace

import pytest
import requests

from rocktalk import arcgis_export
from rocktalk.resolvers import http

LAYER = "https://example.test/arcgis/rest/services/OpenData/X/MapServer/6"
_RANGE = re.compile(r"OBJECTID >= (\d+) AND OBJECTID <= (\d+)")


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Server Error", response=self)


def fake_layer(n_features, max_per_query, *, overload=None):
    """A layer with OIDs 1..n that fails queries for more than max_per_query.

    ``overload(lo, hi)`` returns the failing response (default HTTP 500).
    """
    queries = []

    def get(url, params=None, timeout=None):
        params = params or {}
        if url == LAYER:
            return FakeResponse(
                200, {"maxRecordCount": 2000, "objectIdField": "OBJECTID"}
            )
        if params.get("returnIdsOnly") == "true":
            return FakeResponse(200, {"objectIds": list(range(n_features, 0, -1))})
        lo, hi = map(int, _RANGE.search(params["where"]).groups())
        queries.append((lo, hi))
        if hi - lo + 1 > max_per_query:
            return (overload or (lambda lo, hi: FakeResponse(500, {})))(lo, hi)
        feats = [
            {
                "type": "Feature",
                "id": i,
                "properties": {"OBJECTID": i},
                "geometry": None,
            }
            for i in range(lo, hi + 1)
        ]
        return FakeResponse(200, {"type": "FeatureCollection", "features": feats})

    return get, queries


def test_export_halves_pages_the_server_fails(monkeypatch, tmp_path):
    get, queries = fake_layer(37, max_per_query=5)
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    out = tmp_path / "layer.geojson"

    assert arcgis_export.export_layer_geojson(LAYER, str(out)) == 37
    ids = [f["id"] for f in json.loads(out.read_text())["features"]]
    assert ids == list(range(1, 38))
    assert queries[:2] == [(1, 37), (1, 18)]
    assert (19, 37) in queries
    served = [(lo, hi) for lo, hi in queries if hi - lo + 1 <= 5]
    assert sum(hi - lo + 1 for lo, hi in served) == 37  # each feature fetched once


def test_export_halves_on_arcgis_error_body_and_timeout(monkeypatch, tmp_path):
    def overload(lo, hi):
        if lo == 1:
            raise requests.ReadTimeout("read timed out")
        return FakeResponse(
            200, {"error": {"code": 500, "message": "Error performing query operation"}}
        )

    get, _ = fake_layer(8, max_per_query=2, overload=overload)
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    assert arcgis_export.export_layer_geojson(LAYER, str(tmp_path / "l.geojson")) == 8


def test_export_gives_up_on_a_single_feature(monkeypatch, tmp_path):
    get, _ = fake_layer(4, max_per_query=0)
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    with pytest.raises(requests.HTTPError):
        arcgis_export.export_layer_geojson(LAYER, str(tmp_path / "l.geojson"))


def test_export_does_not_split_on_client_errors(monkeypatch, tmp_path):
    get, queries = fake_layer(
        10,
        max_per_query=1,
        overload=lambda lo, hi: FakeResponse(
            200, {"error": {"code": 498, "message": "Invalid token"}}
        ),
    )
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    with pytest.raises(arcgis_export.Unresolvable):
        arcgis_export.export_layer_geojson(LAYER, str(tmp_path / "l.geojson"))
    assert queries == [(1, 10)]
