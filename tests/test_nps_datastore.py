"""Tests for the NPS IRMA DataStore resolver (issue #41).

Fixtures in tests/fixtures/nps are saved responses from
irmaservices.nps.gov/datastore/v7/rest (2026-11-17).
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import FakeResponse
from rocktalk.resolvers import http, nps_datastore
from rocktalk.resolvers.nps_datastore import (
    NpsDataStoreResolver,
    NpsReferenceUnavailable,
    reference_id,
    select_files,
)

FIXTURES = Path(__file__).parent / "fixtures" / "nps"


def fake_api(routes):
    """routes: {path: body} where body is a fixture filename, inline
    JSON-able data (list/dict), or a (status, body) tuple."""
    calls = []

    def get(url, timeout=None):
        path = url.removeprefix(nps_datastore._API + "/")
        calls.append(path)
        entry = routes.get(path, (404, None))
        status, body = entry if isinstance(entry, tuple) else (200, entry)
        if body is None:
            body = '{"message":"not found"}'
        elif isinstance(body, str):
            body = (FIXTURES / body).read_text()
        else:
            body = json.dumps(body)
        return FakeResponse(text=body, status_code=status)

    return get, calls


def resolve(monkeypatch, url, routes):
    get, calls = fake_api(routes)
    monkeypatch.setattr(http, "_session", SimpleNamespace(get=get))
    return list(NpsDataStoreResolver().resolve(url)), calls


def names(files):
    return [f["fileName"] for f in files]


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://irma.nps.gov/DataStore/Reference/Profile/1038936", True),
        ("http://irma.nps.gov/DataStore/Reference/Profile/1038936/", True),
        ("https://irma.nps.gov/DataStore/DownloadFile/700406", False),
        ("https://www.nps.gov/subjects/geology/gri.htm", False),
        ("https://example.com/DataStore/Reference/Profile/1038936", False),
    ],
)
def test_matches(url, ok):
    assert NpsDataStoreResolver().matches(url) is ok


def test_reference_id():
    assert (
        reference_id("https://irma.nps.gov/DataStore/Reference/Profile/2164840")
        == 2164840
    )


def test_follows_most_recent_version(monkeypatch):
    # NGMDB 103819 (DINO) links the 2013 reference; 2024's 2302704 supersedes it.
    cands, calls = resolve(
        monkeypatch,
        "https://irma.nps.gov/DataStore/Reference/Profile/1038936",
        {
            "ReferenceCodeSearch?q=1038936": "search_1038936.json",
            "Reference/2302704/DigitalFiles": "files_2302704.json",
        },
    )
    assert calls == ["ReferenceCodeSearch?q=1038936", "Reference/2302704/DigitalFiles"]
    assert [(c.url, c.file_type) for c in cands] == [
        (
            "https://irma.nps.gov/DataStore/DownloadFile/700406",
            "zip",
        ),  # dino_geology_gdb_pro.zip
        (
            "https://irma.nps.gov/DataStore/DownloadFile/700410",
            "pdf",
        ),  # dino_geology.pdf
        (
            "https://irma.nps.gov/DataStore/DownloadFile/700409",
            "pdf",
        ),  # dino_geology_gis_readme.pdf
    ]
    assert {c.resolver for c in cands} == {"nps_datastore"}


def test_no_newer_version_uses_linked_reference(monkeypatch):
    cands, calls = resolve(
        monkeypatch,
        "https://irma.nps.gov/DataStore/Reference/Profile/1038954",
        {
            "ReferenceCodeSearch?q=1038954": "search_1038954.json",
            "Reference/1038954/DigitalFiles": "files_1038954.json",
        },
    )
    assert calls[-1] == "Reference/1038954/DigitalFiles"
    assert len(cands) == 3


def test_falls_back_when_newest_version_is_restricted(monkeypatch):
    cands, calls = resolve(
        monkeypatch,
        "https://irma.nps.gov/DataStore/Reference/Profile/1038954",
        {
            "ReferenceCodeSearch?q=1038954": "search_1038936.json",  # wrong id -> ignored
            "Reference/1038954/DigitalFiles": "files_1038954.json",
        },
    )
    assert calls == ["ReferenceCodeSearch?q=1038954", "Reference/1038954/DigitalFiles"]
    assert len(cands) == 3

    # Search points at 2302704 but its files are 403: retry the linked id.
    search = json.loads((FIXTURES / "search_1038936.json").read_text())
    search[0]["referenceId"] = 1038954
    cands, calls = resolve(
        monkeypatch,
        "https://irma.nps.gov/DataStore/Reference/Profile/1038954",
        {
            "ReferenceCodeSearch?q=1038954": search,
            "Reference/2302704/DigitalFiles": (403, "files_1045906_403.json"),
            "Reference/1038954/DigitalFiles": "files_1038954.json",
        },
    )
    assert calls[1:] == [
        "Reference/2302704/DigitalFiles",
        "Reference/1038954/DigitalFiles",
    ]
    assert len(cands) == 3


def test_withdrawn_reference_raises_with_reason(monkeypatch):
    # NGMDB 103828 links 1045906: profile 404s, search is empty, files 403.
    with pytest.raises(NpsReferenceUnavailable, match=r"not found.*HTTP 403"):
        resolve(
            monkeypatch,
            "https://irma.nps.gov/DataStore/Reference/Profile/1045906",
            {
                "ReferenceCodeSearch?q=1045906": "search_1045906.json",
                "Reference/1045906/DigitalFiles": (403, "files_1045906_403.json"),
            },
        )


def test_select_files_pdf_prefix_differs_from_park_code():
    # GSAM's reference ships GRSA's ancillary PDF and readme.
    files = json.loads((FIXTURES / "files_2308433.json").read_text())
    assert names(select_files(files)) == [
        "gsam_geology_gdb_pro.zip",
        "grsa_geology.pdf",
        "grsa_geology_gis_readme.pdf",
    ]


def test_select_files_prefers_gdb_pro_over_gdb_and_gpkg():
    files = json.loads((FIXTURES / "files_1038954.json").read_text())
    assert names(select_files(files))[0] == "flfo_geology_gdb_pro.zip"
    no_pro = [f for f in files if not f["fileName"].endswith("_gdb_pro.zip")]
    assert names(select_files(no_pro))[0] == "flfo_geology_gdb.zip"


def test_select_files_unrecognized_names_returns_everything():
    files = [
        {"fileName": "map.tif", "downloadLink": "https://x/1"},
        {"fileName": "notes.txt", "downloadLink": "https://x/2"},
        {"fileName": "nolink.zip"},
    ]
    assert names(select_files(files)) == ["map.tif", "notes.txt"]


def test_curated_replacement_for_deleted_reference(monkeypatch):
    # NGMDB 103828 (CRMO) links reference 1045906, which NPS has deleted.
    # curated_links/nps_gri.csv attaches the public 1:24,000 replacement.
    from links import add_curated_links

    rows = [r for r in add_curated_links.load_rows() if r["source"] == "nps_gri.csv"]
    assert [(r["ngmdb_id"], r["url"]) for r in rows] == [
        (103828, "https://irma.nps.gov/DataStore/Reference/Profile/2313650")
    ]
    assert NpsDataStoreResolver().matches(rows[0]["url"])

    cands, _ = resolve(
        monkeypatch,
        rows[0]["url"],
        {
            "ReferenceCodeSearch?q=2313650": "search_2313650.json",
            "Reference/2313650/DigitalFiles": "files_2313650.json",
        },
    )
    # The map document keeps the park's prefix (crmo_) beside the cotm_ GIS.
    assert [(c.url.rsplit("/", 1)[1], c.file_type) for c in cands] == [
        ("730826", "zip"),  # cotm_geology_gdb_pro.zip
        ("730830", "pdf"),  # crmo_geology.pdf
        ("730829", "pdf"),  # crmo_geology_gis_readme.pdf
    ]
