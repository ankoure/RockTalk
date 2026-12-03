"""Tests for the Utah Geological Survey resolver (issue #16).

Fixtures in tests/fixtures/ugs are saved responses from
geology.utah.gov/apps/pubs_landing/data.php (2026-11-17).
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocktalk.resolvers import http, ugs
from rocktalk.resolvers.ugs import UgsPubsResolver, UgsPubUnavailable, pub_id

FIXTURES = Path(__file__).parent / "fixtures" / "ugs"


class FakeResponse:
    def __init__(self, body):
        self._body = body
        self.status_code = 200

    def json(self):
        return json.loads(self._body)

    def raise_for_status(self):
        pass


def resolve(monkeypatch, url, body):
    calls = []

    def get(u, params=None, timeout=None):
        calls.append((u, params))
        return FakeResponse(body)

    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    return list(UgsPubsResolver().resolve(url)), calls


def fixture(pub):
    return (FIXTURES / f"data_{pub}.json").read_text()


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://geology.utah.gov/publication-details/?pub=M-127dr", "M-127dr"),
        ("http://geology.utah.gov/publication-details?pub=OFR-586dm&x=1", "OFR-586dm"),
        ("https://doi.org/10.34191/M-255dm", "M-255dm"),
        ("https://dx.doi.org/10.34191/MP-06-3dm", "MP-06-3dm"),
        ("https://doi.org/10.34191%2FOFR-711dr", "OFR-711dr"),
        ("https://doi.org/10.3133/ofr20051234", None),
        ("https://geology.utah.gov/publication-details/", None),
        ("https://geology.utah.gov/map-pub/maps/", None),
        ("https://ugspub.nr.utah.gov/publications/maps/m-127.pdf", None),
    ],
)
def test_pub_id_and_matches(url, expected):
    assert pub_id(url) == expected
    assert UgsPubsResolver().matches(url) is (expected is not None)


def test_gis_publication(monkeypatch):
    out, calls = resolve(
        monkeypatch, "https://doi.org/10.34191/M-127dr", fixture("M-127dr")
    )
    assert calls == [(ugs.DATA_URL, {"pub": "M-127dr"})]
    by_url = {c.url: c for c in out}
    base = "https://ugspub.nr.utah.gov/publications/"

    gis = by_url[base + "GIS_maps/AntelopeIsland_M-127.zip"]
    assert (gis.file_type, gis.reason, gis.resolver) == ("zip", None, "ugs")
    assert by_url[base + "maps/m-127.pdf"].reason is None

    # GeoTIFF zip has a space in the filename; it must be encoded.
    tif = by_url[base + "geotifs/24k/UGMS_M-127_AntelopeIsland_%20plate1.zip"]
    assert tif.reason == "raster_only: GeoTiff - Zip"
    assert (
        by_url[base + "xsections/UGS_M-127.jpg"].reason == "raster_only: Cross Section"
    )
    assert (
        by_url[base + "lithcolumns/UGS_M-127.jpg"].reason
        == "raster_only: Lithologic Column"
    )
    assert len(out) == 5


def test_trailing_space_urls_are_stripped(monkeypatch):
    out, _ = resolve(
        monkeypatch,
        "https://geology.utah.gov/publication-details/?pub=M-179dm",
        fixture("M-179dm"),
    )
    urls = [c.url for c in out]
    assert (
        "https://ugspub.nr.utah.gov/publications/xsections/M-179DM_UtahState_500k.jpg"
        in urls
    )
    assert all(" " not in u and "%20" not in u for u in urls)


def test_report_only_publication(monkeypatch):
    # M-255DM: citation says "[contains gis data]" but only the PDF is online.
    out, _ = resolve(
        monkeypatch, "https://doi.org/10.34191/M-255dm", fixture("M-255dm")
    )
    assert [(c.url, c.file_type, c.reason) for c in out] == [
        ("https://ugspub.nr.utah.gov/publications/maps/m-255.pdf", "pdf", None)
    ]


def test_unknown_pub_raises(monkeypatch):
    with pytest.raises(UgsPubUnavailable, match="no record"):
        resolve(monkeypatch, "https://doi.org/10.34191/BOGUS-1", "null")


def test_empty_downloads_raises(monkeypatch):
    body = json.dumps({"0": {"series_id": "X"}, "downloads": {}})
    with pytest.raises(UgsPubUnavailable, match="no downloads"):
        resolve(monkeypatch, "https://doi.org/10.34191/X", body)


def test_duplicate_urls_deduped():
    data = {"downloads": {"Report": "https://h/a.pdf", "Booklet": "https://h/a.pdf "}}
    assert [c.url for c in ugs.candidates_from_data(data)] == ["https://h/a.pdf"]
