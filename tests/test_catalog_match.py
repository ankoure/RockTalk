"""Catalog extractors and matcher (issue #9).

Fixtures are saved copies of the four catalog pages (scripts/styles
stripped) and the real NGMDB records that link them, pulled from the NGMDB
catalog API and fact pages on 2026-11-17.
"""

import json
from pathlib import Path

import pytest

from catalog_match import (
    EXTRACTORS,
    extractor_for,
    get_extractor,
    is_catalog_page,
)
from catalog_match.base import CatalogEntry, Record, file_type_for
from catalog_match.matcher import distinctive, match_records, summarize
from catalog_match.normalize import (
    county_from_title,
    norm_place,
    places_from_title,
    scale_class,
    series_key,
    split_places,
)

FIXTURES = Path(__file__).parent / "fixtures" / "catalog"
PAGES = {
    "ogs_ogq": "ogs_ogq.html",
    "indiana_dnr_aquifer": "indiana_aquifer.html",
    "maryland_quads": "maryland_quadrangle_geo.html",
    "cgs_preliminary": "cgs_preliminary.html",
}
RECORDS = json.loads((FIXTURES / "ngmdb_records.json").read_text())


def entries_for(name):
    ex = get_extractor(name)
    return ex.parse((FIXTURES / PAGES[name]).read_text(), ex.catalog_url)


def records_for(name):
    return [Record(r["ngmdb_id"], r["title"], r["series"], r["map_scale"]) for r in RECORDS[name]]


def by_key(name):
    return {e.key: e for e in entries_for(name)}


# --- normalisation ---------------------------------------------------------


@pytest.mark.parametrize(
    "title, places",
    [
        ("Geologic map of the Coweta 7.5' quadrangle, Wagoner County, Oklahoma", ["coweta"]),
        ("Geologic map of the Oklahoma City North 30x60-minute quadrangle, Canadian", ["oklahoma city north"]),
        ("Geologic Map of the Accident and McHenry Quadrangles, Garrett County, Maryland", ["accident", "mchenry"]),
        ("Geologic Map of the Maryland Portion of the Sang Run Quadrangle", ["sang run"]),
        ("Preliminary geologic map of the Black Mountain 7.5′ quadrangle", ["black mountain"]),
        ("Geologic map of the Mt. Vaca 7.5-minute quadrangle, Solano", ["mount vaca"]),
        ("Geologic map of California", []),
    ],
)
def test_places_from_title(title, places):
    assert places_from_title(title) == places


def test_place_helpers():
    assert split_places("Gorman and Mt. Storm (Maryland portions only)") == ["gorman", "mount storm"]
    assert norm_place("San Luis Obispo west half") == "san luis obispo"
    assert county_from_title("Unconsolidated aquifer systems of St. Joseph County, Indiana") == "saint joseph"
    assert series_key("OGQ-34") == series_key("ogq 34") == "OGQ34"


@pytest.mark.parametrize(
    "text, scale",
    [
        ("Geologic map of the Stella 7.5' quadrangle", "24k"),
        ("Geologic map of the Enid 30' X 60' quadrangle", "100k"),
        ("Geologic map of the Muskogee 30X60-minute quadrangle", "100k"),
        ("Geologic map of the Woodward 2-degree sheet", "250k"),
        ("Geologic map of the Leonard quadrangle", None),
    ],
)
def test_scale_class(text, scale):
    assert scale_class(text) == scale


def test_file_type_for_extensionless_query():
    assert file_type_for("https://filerequest.conservation.ca.gov/?q=Alturas_100k_v1.0_Map.pdf") == "pdf"
    assert file_type_for("https://filerequest.conservation.ca.gov/?q=Lodi_100K_prelim") is None
    assert file_type_for("https://www.in.gov/dA/f4/53_Adams_County_AQSYS_shapefiles.zip?language_id=1") == "zip"


def test_distinctive_drops_generic_words():
    assert distinctive("Geologic map of California") == ""
    assert distinctive("Geologic map of the Napa 7.5-minute quadrangle, Napa County, California") == "napa napa"


# --- extractors ------------------------------------------------------------


def test_ogs_entries():
    entries = by_key("ogs_ogq")
    assert len(entries) == 105
    ogq1 = entries["OGQ-1"]
    assert ogq1.series == "OGQ1" and ogq1.places == ("higgins",) and ogq1.scale == "24k"
    assert [(f.file_type, f.role) for f in ogq1.files] == [("zip", "gis"), ("pdf", "map"), ("pdf", "map_bw")]


def test_indiana_entries_split_bedrock_and_unconsolidated():
    entries = by_key("indiana_dnr_aquifer")
    assert len(entries) == 92 * 2
    adams = entries["adams/unconsolidated"]
    roles = {f.role: f for f in adams.files}
    assert roles["map"].url.endswith("53_Adams_County_UNC_AQSYS_map.pdf?language_id=1")
    assert roles["gis"].file_type == "zip"
    # LaPorte's headings are plain <p> text, not <strong>.
    assert "laporte/unconsolidated" in entries and "laporte/bedrock" in entries


def test_maryland_entries():
    entries = by_key("maryland_quads")
    e = entries["ACCID_McHEN2019.1.0"]
    assert e.places == ("accident", "mchenry")
    assert {f.role for f in e.files} == {"map", "gis"}
    # The quad cell's notes don't leak into the title (it drives topic checks).
    funks = entries["FUNKSGEO2009.1"]
    assert "karst" not in funks.title.lower()


def test_cgs_entries():
    entries = by_key("cgs_preliminary")
    merced = entries["100k/merced"]
    assert merced.series == "PGM2210"
    assert {f.role for f in merced.files} == {"map", "pamphlet"}
    meeker = entries["24k/camp meeker"]
    # Extensionless filerequest link; <li class="pdf"> says it's a PDF.
    assert meeker.files[0].file_type == "pdf"
    # Non-file links (3D framework page) are skipped.
    assert not any("3Dfw" in f.url for e in entries.values() for f in e.files)


# --- matching against the real records ---------------------------------------


@pytest.mark.parametrize(
    "name, matched, total",
    [
        ("ogs_ogq", 76, 76),
        ("indiana_dnr_aquifer", 90, 90),
        ("maryland_quads", 19, 20),
        ("cgs_preliminary", 104, 106),
    ],
)
def test_match_rates(name, matched, total):
    summary = summarize(match_records(get_extractor(name), records_for(name), entries_for(name)))
    assert (summary["matched"], summary["records"]) == (matched, total)


def _match(name, ngmdb_id):
    ms = match_records(get_extractor(name), records_for(name), entries_for(name))
    return next(m for m in ms if m.record.ngmdb_id == ngmdb_id)


def test_ogs_series_typo_falls_back_to_place():
    m = _match("ogs_ogq", 98822)  # series "OGC-87", Tulsa quadrangle
    assert (m.method, m.entry.key) == ("place", "OGQ-87")


def test_indiana_matches_county_and_kind():
    m = _match("indiana_dnr_aquifer", 84800)  # Wabash; its per-county page is a 404
    assert (m.method, m.entry.key) == ("place", "wabash/unconsolidated")


def test_maryland_karst_record_not_given_geologic_map():
    m = _match("maryland_quads", 100880)  # "Karst Features of the Funkstown Quadrangle"
    assert m.entry is None and m.method == "unmatched"


def test_cgs_statewide_map_not_fuzzy_matched_to_a_sheet():
    m = _match("cgs_preliminary", 96750)  # "Geologic map of California"
    assert m.entry is None


def test_cgs_scale_separates_24k_and_100k_san_luis_obispo():
    assert _match("cgs_preliminary", 94516).entry.key == "24k/san luis obispo"
    assert _match("cgs_preliminary", 111837).entry.key == "100k/san luis obispo"


def test_ambiguous_place_goes_to_manual_list():
    ex = get_extractor("ogs_ogq")
    entries = [
        CatalogEntry("A", "Geologic map of the Stella 7.5' quadrangle, by X", places=("stella",), scale="24k"),
        CatalogEntry("B", "Geologic map of the Stella 7.5' quadrangle, by Y", places=("stella",), scale="24k"),
    ]
    [m] = match_records(ex, [Record(1, "Geologic map of the Stella 7.5' quadrangle")], entries)
    assert m.method == "ambiguous" and m.entry is None


# --- routing ---------------------------------------------------------------


@pytest.mark.parametrize(
    "url, n_records, expected",
    [
        ("https://www.ou.edu/ogs", 54, True),
        ("https://www.ou.edu/ogs/maps/ogq", 21, True),
        (
            "https://www.in.gov/dnr/water/ground-water-wells/assessment-maps-and-publications/"
            "aquifer-systems-mapping-148000/wabash-county/",
            1,
            True,  # claimed by the Indiana extractor even though only 1 record links it
        ),
        ("https://www.wvgs.wvnet.edu/wvges2/publications/pubcat_faqs.aspx", 39, True),
        ("https://www.gsa.state.al.us/gsa/geologic/mapping", 2, True),  # hand-picked
        ("https://floridadep.gov/fgs", 1, True),  # hand-picked
        ("https://ou.edu/content/dam/ogs/documents/ogqs/OGQ-99_Oklahoma_City_North_100K.pdf", 1, False),
        ("https://sddenr.net/pubs/pdf/GQ24K-38_2024.pdf", 2, False),
    ],
)
def test_is_catalog_page(url, n_records, expected):
    assert is_catalog_page(url, n_records) is expected


def test_extractor_for():
    assert extractor_for("http://www.mgs.md.gov/publications/data_pages/quadrangle_geo.html").name == "maryland_quads"
    assert extractor_for("https://www.conservation.ca.gov/cgs/publications").name == "cgs_preliminary"
    assert extractor_for("https://www.conservation.ca.gov/cgs/publications/sr217") is None
    assert len({e.name for e in EXTRACTORS}) == len(EXTRACTORS)
