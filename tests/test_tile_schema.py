"""The map's unit schema: polygons, units files, datasets.json, vocab.json
(rocktalk/publish/tile_schema.py, docs/tile_schema.md)."""

import json

import pytest

from publish import geo_keywords
from publish import tile_schema as T


def test_polygon_fields():
    assert T.POLYGON_KEYWORD_FIELDS == tuple(
        f for f in geo_keywords.KEYWORDS if f not in ("lithology", "rock_descriptor")
    )
    assert T.POLYGON_FIELDS[:2] == ("age", "unit_kind")
    assert set(T.FIELD_LABELS) >= set(T.POLYGON_FIELDS) | geo_keywords.MENTION_ONLY


@pytest.mark.parametrize(
    "hkey, classification, want",
    [
        ("01.01.01.04", "bedrock", "surficial"),  # glacial till
        ("06.03", None, "surficial"),  # made land
        ("01.02.01", None, "bedrock"),
        ("03.01.02", None, "bedrock"),
        ("05", None, "bedrock"),
        ("02", None, "mixed"),
        ("06.01", None, "mixed"),
        ("06.04", "surficial", "surficial"),  # water: the map's classification
        (None, "bedrock", "bedrock"),
        (None, "mixed", None),
        (None, None, None),
    ],
)
def test_unit_kind(hkey, classification, want):
    assert T.unit_kind(hkey, classification) == want


def test_age_label():
    assert T.age_label("Illinoian", "Holocene") == "Illinoian to Holocene"
    assert T.age_label("Pleistocene", "Pleistocene") == "Pleistocene"
    assert T.age_label(None, "Holocene") == "Holocene"
    assert T.age_label(None, None) is None


UNIT = {
    "name": "Glacial till",
    "age_text": "Wisconsinan",
    "geomaterial_std": "Glacial till",
    "description": "Dense, poorly sorted clayey silt: 10 to 30 ft thick. Overlies outwash.",
    "description_source": "gems_dmu",
}


def test_polygon_properties():
    f = T.unit_fields(UNIT)
    got = T.polygon_properties(f, "Late Wisconsinan", "surficial")
    assert got == {
        "age": "Late Wisconsinan",
        "unit_kind": "surficial",
        "genesis": "Till",
        "material": "Clayey Silt",
        "gradation": "Well Graded",
        "thickness_min_ft": 10.0,
        "thickness_max_ft": 30.0,
        "fields_source": "rules-v2",
    }
    assert list(got) == [k for k in T.POLYGON_FIELDS if k in got]  # schema order
    assert T.polygon_properties(None, None, "bedrock") == {"unit_kind": "bedrock"}


def test_unit_entry():
    f = T.unit_fields(UNIT)
    e = T.unit_entry(UNIT, f, text_public=True, group={"id": 7, "datasets": ["a", "b"]})
    assert e["name"] == "Glacial till" and e["age_text"] == "Wisconsinan"
    assert (
        e["description"]
        == "Dense, poorly sorted clayey silt - 10 to 30 ft thick. Overlies outwash."
    )
    assert e["mentions"]["genesis"] == ["Till", "Glaciofluvial"]
    assert e["thickness"] == [{"text": "10 to 30 ft", "min_ft": 10.0, "max_ft": 30.0}]
    assert e["group"] == {"id": 7, "datasets": ["a", "b"]}
    assert e["geomaterial"] == "Glacial till" and e["description_source"] == "gems_dmu"
    assert "description_from" not in e


def test_text_stays_out_where_the_terms_dont_allow_it():
    e = T.unit_entry(UNIT, T.unit_fields(UNIT), text_public=False)
    assert "description" not in e
    assert e["thickness"] == [{"min_ft": 10.0, "max_ft": 30.0}]  # no quote
    assert e["mentions"]["genesis"] == ["Till", "Glaciofluvial"]  # values stay


def test_a_borrowed_description_says_where_from():
    u = {
        **UNIT,
        "description_from": {
            "dataset": {"id": "d2"},
            "unit_code_norm": "Qt",
            "label": "Description from MF-1, a neighboring map",
        },
    }
    e = T.unit_entry(u, T.unit_fields(u), text_public=True)
    assert e["description_from"] == {
        "dataset_id": "d2",
        "unit_code_norm": "Qt",
        "label": "Description from MF-1, a neighboring map",
    }


def test_prime_parses_once():
    u = {"name": "Loess"}
    T._parsed.pop(T.unit_key(u), None)
    assert T.prime([u, dict(u), {}], jobs=1) == 1
    assert T.prime([u], jobs=1) == 0
    assert T.unit_fields(u).primary["genesis"] == "Eolian"


def test_vocab():
    v = T.vocab()
    assert v["schema_version"] == 2 and v["fields_source"] == "rules-v2"
    assert set(v["fields"]) == set(T.POLYGON_FIELDS) | geo_keywords.MENTION_ONLY
    g = v["fields"]["genesis"]
    assert g["where"] == "polygon" and "Outwash" in g["values"]["Glaciofluvial"]
    assert v["fields"]["lithology"]["where"] == "units"
    assert v["fields"]["density"]["applies_to"] == "sand and gravel"
    assert v["geomaterial"]["01.01.01.04"] == "Glacial till"
    json.dumps(v)


# ---------------------------------------------------------------- datasets


@pytest.mark.parametrize(
    "n, want",
    [
        (24000, "1:24K"),
        (62500, "1:62.5K"),
        (100000, "1:100K"),
        (1000000, "1:1M"),
        (2500000, "1:2.5M"),
        (None, None),
    ],
)
def test_scale_label(n, want):
    assert T.scale_label(n) == want


@pytest.mark.parametrize(
    "title, want",
    [
        (
            "Surficial Geology of the Kearney 7.5 Minute Quadrangle, Nebraska",
            "Kearney, Nebraska",
        ),
        (
            "Geologic map of the Fort Peck Lake West 30' x 60' quadrangle, eastern Montana",
            "Fort Peck Lake West, Montana",
        ),
        (
            "Quaternary Geology of the Bloomington 30- x 60-minute Quadrangle, Indiana",
            "Bloomington, Indiana",
        ),
        (
            "Orchard City Quadrangle Geologic Map, Delta County, Colorado",
            "Orchard City, Colorado",
        ),
        (
            "Geologic map of the Caribou Creek area, Big Delta C-4 and D-4 quadrangles, Alaska",
            "Big Delta C-4 and D-4, Alaska",
        ),
        (
            "The Surficial Geology of the Montpelier 1:100,000 Quadrangle, Vermont",
            "Montpelier, Vermont",
        ),
        (
            "Quaternary geologic map of the Mobile 4 degrees x 6 degrees quadrangle, United States",
            "Mobile",
        ),
        (
            "Surficial geologic map of the southeast Memphis quadrangle, Shelby County, Tennessee",
            "southeast Memphis, Tennessee",
        ),
        (
            "Geologic map of the Yellowjacket Canyon quadrangle, Kane County, Utah, and Mohave "
            "County, Arizona",
            "Yellowjacket Canyon, Utah",
        ),
        (
            "Geologic map of the West Virginia portion of the Paw Paw quadrangle, West Virginia",
            "Paw Paw, West Virginia",
        ),
        ("Surficial Geologic Map of Charlotte, Vermont", None),
        (None, None),
    ],
)
def test_quad_name(title, want):
    assert T.quad_name(title) == want


def test_citation():
    d = {
        "authors": "Mason, J.A., and Joeckel, R.M.",
        "publication_date": "2000",
        "title": "Surficial Geology of the Arlington Quadrangle, Nebraska",
        "publisher": "University of Nebraska Conservation and Survey Division",
        "series": "Geologic Maps and Charts",
        "map_scale": "1:24,000",
    }
    assert T.citation(d) == (
        "Mason, J.A., and Joeckel, R.M., 2000, Surficial Geology of the Arlington Quadrangle, "
        "Nebraska: University of Nebraska Conservation and Survey Division, Geologic Maps and "
        "Charts, scale 1:24,000."
    )
    assert T.citation({"title": "T"}) == "T."
    assert T.citation({"authors": "A"}) is None


def test_citation_is_the_reports_without_the_url():
    # The popup and a report cite one map the same way: a year from the
    # date, and the scale with its "1:". The popup links the source itself.
    from api import outputs

    d = {
        "authors": "Roe,  R.",
        "publication_date": "2019-05-01",
        "title": "Geology of\nX.",
        "publisher": "State Survey",
        "map_scale": "24000",
        "source_url": "https://example.org/x",
    }
    want = "Roe, R., 2019, Geology of X: State Survey, scale 1:24,000"
    assert T.citation(d) == want + "."
    assert outputs.citation(d) == want + ", https://example.org/x."
    m = outputs.SourceMap(url="u", id="i", **d)
    assert outputs.citation(m) == outputs.citation(d)


def test_dataset_entry():
    d = {
        "title": "Surficial Geology of the Arlington Quadrangle, Nebraska",
        "authors": "Mason, J.A.",
        "map_scale": "1:24,000",
        "classification": "surficial",
        "minzoom": 10,
        "source_url": "https://ngmdb.usgs.gov/Prodesc/proddesc_82783.htm",
        "bbox": (0, 0, 1, 1),
    }
    assert T.dataset_entry(d, 24000, text_public=False) == {
        "title": d["title"],
        "authors": "Mason, J.A.",
        "classification": "surficial",
        "minzoom": 10,
        "source_map_scale": "1:24,000",
        "scale_denominator": 24000,
        "map_scale": "1:24K",
        "quadname": "Arlington, Nebraska",
        "website_url": d["source_url"],
        "citation": "Mason, J.A., Surficial Geology of the Arlington Quadrangle, Nebraska: "
        "scale 1:24,000.",
        "extent": [0.0, 0.0, 1.0, 1.0],
        "text_public": False,
    }
    assert T.dataset_entry({"title": "Untitled sheet"}, None, True) == {
        "title": "Untitled sheet",
        "citation": "Untitled sheet.",
        "text_public": True,
    }
