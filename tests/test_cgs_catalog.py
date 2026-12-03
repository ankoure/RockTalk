"""CGS catalogs: parse the shared map pages and match NGMDB records (issue #18).

Fixtures (saved 2026-11-17):
- rgm_preliminary.html: https://www.conservation.ca.gov/cgs/maps-data/rgm/preliminary
  (same content as /cgs/rgm/preliminary)
- rgm_maps.html: https://www.conservation.ca.gov/cgs/rgm/maps
- publications_gmc.html: https://www.conservation.ca.gov/cgs/publications/gmc
- ngmdb_records.json: all 121 CGS records from the NGMDB catalog search
  (geologictheme=geolgensur, format=gis), with the CGS links on their fact pages.
"""

import json
from pathlib import Path

import pytest
from rocktalk.parsers.cgs import (
    file_name,
    is_email_gated,
    name_from_file,
    parse_preliminary,
    parse_series_documents,
)
from rocktalk.resolvers.catalog import SeedRecord
from rocktalk.resolvers.cgs import (
    GMC_URL,
    PRELIMINARY_URL,
    RGM_MAPS_URL,
    CGSCatalogResolver,
    CGSDocumentResolver,
    CgsFileUnavailable,
    file_request_entries,
    match_seed,
    quad_from_title,
    seed_series,
)
from rocktalk.triage import FileEvidence, LinkEvidence, rollup_record

FIXTURES = Path(__file__).parent / "fixtures" / "cgs"


def _read(name):
    return (FIXTURES / name).read_text(encoding="utf-8", errors="replace")


@pytest.fixture(scope="module")
def preliminary():
    return parse_preliminary(_read("rgm_preliminary.html"), PRELIMINARY_URL)


@pytest.fixture(scope="module")
def entries(preliminary):
    return (
        preliminary
        + parse_series_documents(_read("rgm_maps.html"), RGM_MAPS_URL)
        + parse_series_documents(_read("publications_gmc.html"), GMC_URL)
        + file_request_entries()
    )


@pytest.fixture(scope="module")
def records():
    return json.loads((FIXTURES / "ngmdb_records.json").read_text(encoding="utf-8"))


def seed(r):
    return SeedRecord(
        seed_page_id=str(r["ngmdb_id"]),
        title=r["title"],
        series=r["series"],
        year=r["year"],
    )


def catalog_linked(records):
    resolver = CGSCatalogResolver(loader=lambda: ())
    return [r for r in records if any(resolver.matches(u) for u in r["urls"])]


# ---------------------------------------------------------------- parsing


def test_preliminary_page_sections_and_counts(preliminary):
    assert len(preliminary) == 132
    assert sum(e.scale == 100000 for e in preliminary) == 15
    assert sum(e.scale == 24000 for e in preliminary) == 117
    assert len({e.key for e in preliminary}) == len(preliminary)


def test_100k_sheet_groups_its_roles(preliminary):
    merced = next(e for e in preliminary if e.name == "Merced")
    assert (merced.key, merced.scale, merced.year) == ("PGM-22-10", 100000, 2022)
    base = "https://www.conservation.ca.gov/cgs/documents/publications/preliminary-geologic-maps/"
    assert merced.files == [
        ("map", base + "PGM_22-10-Merced-100k-Map-a11y.pdf"),
        ("pamphlet", base + "PGM_22-10-Merced-100k-Pamphlet-a11y.pdf"),
    ]
    napa = next(e for e in preliminary if e.name == "Napa-Bodega Bay")
    assert [r for r, _ in napa.files] == ["map", "pamphlet", "cmu"]


def test_file_request_links_are_decoded_and_flagged(preliminary):
    dana = next(e for e in preliminary if e.name == "Dana Point")
    assert dana.key == "24k:dana point"
    [(_, url)] = dana.files
    # The page writes the scheme as "https&#58;//".
    assert url == "https://filerequest.conservation.ca.gov/?q=dana_point.pdf"
    assert is_email_gated(url)
    assert file_name(url) == "dana_point.pdf"


@pytest.mark.parametrize(
    "url, alias",
    [
        (
            "https://filerequest.conservation.ca.gov/?q=Arroyo_Grande_NE_24k_v1-0.pdf",
            "arroyo grande ne",
        ),
        (
            "https://filerequest.conservation.ca.gov/?q=ValleySprings_SW_24k_v1.0.pdf",
            "valley springs sw",
        ),
        (
            "https://filerequest.conservation.ca.gov/?q=Healdsburg24k_preliminary.pdf",
            "healdsburg",
        ),
        (
            "https://filerequest.conservation.ca.gov/?q=Preliminary-RGM-Cotati-24k.pdf",
            "cotati",
        ),
        (
            (
                "https://www.conservation.ca.gov/cgs/documents/publications/preliminary-geologic-maps/"
                "PGM_22-05-ElledgePeak-24k-a11y.pdf"
            ),
            "elledge peak",
        ),
    ],
)
def test_name_from_file(url, alias):
    assert name_from_file(url) == alias


def test_rgm_page_groups_files_by_series(entries):
    by_key = {e.key: e for e in entries}
    rgm1 = by_key["RGM-1"]
    assert rgm1.year == 2002
    gis_url = (
        "https://www.conservation.ca.gov/cgs/Documents/Publications/Regional-Geologic-Maps/"
        "RGM_001/RGM_001-Monterey-2002-100k-GIS.zip"
    )
    assert ("gis", gis_url) in rgm1.files
    # Stockton's GIS is "coming soon": map and pamphlet only.
    assert [r for r, _ in by_key["RGM-5"].files] == ["map", "pamphlet"]
    assert {"RGM-1A", "RGM-7A", "GAM-1", "GAM-27"} <= set(by_key)
    assert [r for r, _ in by_key["GDM-2"].files] == ["map", "pamphlet"]


# --------------------------------------------------------------- matching


@pytest.mark.parametrize(
    "series, key",
    [
        ("Preliminary Geologic Map PGM-05-02", "PGM-05-02"),
        ("Preliminary Geologic Map PGM-06-04.2007", "PGM-06-04"),
        ("Preliminary Geologic Map 22-05", "PGM-22-05"),
        ("Regional Geologic Map 22-04", "PGM-22-04"),
        ("Regional Geologic Map RGM-3", "RGM-3"),
        ("Regional Geologic Map No. 5", "RGM-5"),
        ("Geologic Data Map GDM-2.2010", "GDM-2"),
        ("Geologic Data Map 9", "GDM-9"),
        ("Map Sheet 70", "MS-70"),
        ("Special Report 217", None),
        (None, None),
    ],
)
def test_seed_series(series, key):
    assert seed_series(series) == key


@pytest.mark.parametrize(
    "title, quad",
    [
        (
            "Geologic map of the Dana Point 7.5-minute quadrangle, Orange County, California: A digital database.",
            ("dana point", 24000),
        ),
        (
            "Preliminary geologic map of the Boucher Hill 7.5' quadrangle, San Diego County, California",
            ("boucher hill", 24000),
        ),
        (
            "Preliminary geologic map of the Redwood Valley 7.5′ quadrangle, Mendocino County, California",
            ("redwood valley", 24000),
        ),
        (
            "Preliminary geologic map of the west half of the San Luis Obispo 30’ x 60’ quadrangle",
            ("san luis obispo west half", 100000),
        ),
        ("Geologic map of the Mt. Vaca 7.5-minute quadrangle", ("mt vaca", 24000)),
        ("Geologic map of the Lake Tahoe basin, California and Nevada", None),
    ],
)
def test_quad_from_title(title, quad):
    assert quad_from_title(title) == quad


# Records whose matched entry has a direct download, by catalog key.
EXPECTED_DIRECT = {
    63084: "RGM-1",
    71051: "RGM-4",
    82679: "RGM-2",
    84173: "RGM-3",
    115248: "RGM-5",
    96750: "GDM-2",
    111836: "PGM-21-02",
    114203: "PGM-22-05",
    114204: "PGM-22-06",
    114205: "PGM-22-07",
    114206: "PGM-22-08",
    114207: "PGM-22-10",
    114208: "PGM-22-09",
    117091: "PGM-23-01",
    117092: "PGM-23-02",
    118653: "PGM-24-03",
    118654: "PGM-24-01",
    118668: "PGM-24-02",
    119297: "PGM-22-02",
    119298: "PGM-22-03",
    119299: "PGM-22-04",
}
# On no catalog page, only in the file-request index (FILE_REQUEST_ONLY).
EXPECTED_FILE_REQUEST_ONLY = {111838: "PGM-21-04", 119868: "MS-70"}


@pytest.fixture(scope="module")
def catalog_result(entries, records):
    linked = catalog_linked(records)
    assert len(linked) == 112
    return CGSCatalogResolver(loader=lambda: entries).match_entries(
        entries, [seed(r) for r in linked]
    )


def test_every_catalog_linked_record_is_matched(catalog_result):
    by_id = {int(m.seed_page_id): m for m in catalog_result.matches}
    assert len(by_id) == 112
    assert {m.status for m in by_id.values()} == {"matched"}

    downloadable = {
        c.catalog_key for c in catalog_result.candidates if c.status == "pending"
    }
    direct = {
        i: m.catalog_key for i, m in by_id.items() if m.catalog_key in downloadable
    }
    assert direct == EXPECTED_DIRECT
    # The rest have only files CGS emails on request.
    assert len(by_id) - len(direct) == 91
    assert {
        i: by_id[i].catalog_key for i in EXPECTED_FILE_REQUEST_ONLY
    } == EXPECTED_FILE_REQUEST_ONLY
    assert "superseded by PGM-22-09" in by_id[111838].reason


def test_candidates_are_every_file_of_matched_entries(catalog_result):
    candidates = catalog_result.candidates
    assert {c.catalog_key for c in candidates} == {
        m.catalog_key for m in catalog_result.matches
    }
    assert len({c.url for c in candidates}) == len(candidates)
    assert all(c.resolver == "cgs_catalog" for c in candidates)
    for c in candidates:
        if is_email_gated(c.url):
            assert c.status == "skipped"
            assert c.reason.startswith("login_required: ")
        else:
            assert (c.status, c.reason) == ("pending", None)
    gis = {c.catalog_key for c in candidates if c.url.endswith("GIS.zip")}
    assert gis == {"RGM-1", "RGM-2", "RGM-3", "RGM-4"}


def test_file_request_candidate(entries):
    dana = next(e for e in entries if e.key == "24k:dana point")
    [c] = CGSCatalogResolver(loader=lambda: ()).candidates_for_entry(dana)
    assert (c.url, c.file_type, c.catalog_key, c.status) == (
        "https://filerequest.conservation.ca.gov/?q=dana_point.pdf",
        "pdf",
        "24k:dana point",
        "skipped",
    )
    assert "'dana_point.pdf'" in c.reason


def test_email_only_record_rolls_up_to_login_required(entries):
    ms70 = next(e for e in entries if e.key == "MS-70")
    files = [
        FileEvidence(status=c.status, file_type=c.file_type, last_error=c.reason)
        for c in CGSCatalogResolver(loader=lambda: ()).candidates_for_entry(ms70)
    ]
    link = LinkEvidence(
        url="https://www.conservation.ca.gov/cgs",
        page_status="resolved",
        files=files,
        catalog_status="matched",
        catalog_resolver="cgs_catalog",
    )
    outcome = rollup_record([link])
    assert outcome.status == "login_required"
    assert "MS_70_Daggett-Minneola_24k_v1_Map.pdf" in outcome.reason


@pytest.mark.parametrize(
    "ngmdb_id, key",
    [
        (78447, "24k:dana point"),
        (94516, "24k:san luis obispo"),  # not the 1:100,000 west half
        (111837, "100k:san luis obispo west half"),
        (109536, "24k:valley springs"),  # not Valley Springs SW
        (107615, "24k:valley springs sw"),
        (78381, "24k:santa paula"),  # not Santa Paula Peak
        (98618, "24k:arroyo grande"),  # "Arroyo Grande NE" via the file name
        (78370, "24k:petaluma river"),  # not Petaluma
    ],
)
def test_quad_name_matches(entries, records, ngmdb_id, key):
    r = next(r for r in records if r["ngmdb_id"] == ngmdb_id)
    entry, method, reason = match_seed(seed(r), entries)
    assert (entry.key, method, reason) == (key, "quad_name", None)


def test_half_sheet_reason_points_at_the_full_sheet(entries):
    s = SeedRecord(
        "x",
        "Preliminary geologic map of the east half of the Oakdale 30' x 60' quadrangle",
        None,
        2021,
    )
    entry, _, reason = match_seed(s, entries)
    assert entry is None
    assert "only the full 'oakdale' sheet" in reason


def test_superseded_half_sheet_matches_by_series(entries, records):
    r = next(r for r in records if r["ngmdb_id"] == 111838)
    entry, method, _ = match_seed(seed(r), entries)
    assert (entry.key, method) == ("PGM-21-04", "series_number")
    assert all(is_email_gated(u) for _, u in entry.files)


def test_series_conflict_is_not_matched_by_name(entries):
    s = SeedRecord(
        "x",
        "Preliminary geologic map of the Merced 30' x 60' quadrangle",
        "Preliminary Geologic Map PGM-99-99",
        2022,
    )
    entry, _, reason = match_seed(s, entries)
    assert entry is None
    assert "PGM-22-10" in reason


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://www.conservation.ca.gov/cgs/publications", True),
        ("https://www.conservation.ca.gov/cgs/maps-data/rgm/preliminary", True),
        ("https://www.conservation.ca.gov/cgs/rgm/preliminary/", True),
        ("https://www.conservation.ca.gov/cgs/rgm/maps", True),
        ("https://www.conservation.ca.gov/cgs/rgm", True),
        ("https://www.conservation.ca.gov/cgs", True),
        ("https://www.conservation.ca.gov/cgs/about/history", True),
        ("https://www.conservation.ca.gov/cgs/publications/sr217", False),
        ("https://www.conservation.ca.gov/cgs/sierra-nevada-atlas", False),
        ("https://maps.conservation.ca.gov/cgs/informationwarehouse/mlc/", False),
        ("https://example.com/cgs/publications", False),
    ],
)
def test_catalog_resolver_matches_generic_pages_only(url, ok):
    assert CGSCatalogResolver(loader=lambda: ()).matches(url) is ok


# ------------------------------------------------- dead direct PGM links

DEAD_HEDGES = (
    "https://www.conservation.ca.gov/cgs/documents/publications/regional-geologic-maps/"
    "preliminary-rgm/PGM_24-04-Hedges-24k-v1-a11y.pdf"
)
LIVE_CASTLE = (
    "https://www.conservation.ca.gov/cgs/documents/publications/preliminary-geologic-maps/"
    "PGM_22-01-CastlePeaks-24k-v1-1-a11y.pdf"
)


def test_document_resolver_matches_pgm_files_only():
    r = CGSDocumentResolver(loader=lambda: ())
    assert r.matches(DEAD_HEDGES)
    assert r.matches(LIVE_CASTLE)
    assert not r.matches(
        "https://www.conservation.ca.gov/cgs/documents/publications/map-sheets/"
        "MS_068-WesternCadyMountains-24k-a11y.pdf"
    )


def test_live_pgm_link_passes_through(monkeypatch):
    r = CGSDocumentResolver(loader=lambda: pytest.fail("catalog should not be loaded"))
    monkeypatch.setattr(r, "_status", lambda url: 200)
    [c] = list(r.resolve(LIVE_CASTLE))
    assert (c.url, c.file_type, c.resolver) == (LIVE_CASTLE, "pdf", "cgs_document")


def test_dead_pgm_link_is_relocated_through_the_catalog(monkeypatch, entries):
    r = CGSDocumentResolver(loader=lambda: entries)
    monkeypatch.setattr(r, "_status", lambda url: 404)
    [c] = list(r.resolve(DEAD_HEDGES))
    assert c.url == (
        "https://www.conservation.ca.gov/cgs/documents/publications/"
        "preliminary-geologic-maps/PGM_24-04-Hedges-24k-a11y.pdf"
    )


def test_dead_pgm_link_without_replacement_raises(monkeypatch, entries):
    r = CGSDocumentResolver(loader=lambda: entries)
    monkeypatch.setattr(r, "_status", lambda url: 404)
    missing = DEAD_HEDGES.replace("PGM_24-04-Hedges", "PGM_99-01-Nowhere")
    with pytest.raises(CgsFileUnavailable, match="PGM-99-01 is not in the catalog"):
        list(r.resolve(missing))
