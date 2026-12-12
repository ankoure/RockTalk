"""rocktalk/links/seed_ngmdb_items.py: the catalog listing of each geologic
theme, merged into one row per entry with its themes."""

from fakes import FakeResponse

from links import seed_ngmdb_items as seed


def _result(i, **kw):
    return {"id": str(i), "title": f"Map {i}", "year": "2001", "parent": "", **kw}


class Catalog:
    """The search API: ``listings`` is {theme code: [results]}, 100 a page."""

    def __init__(self, listings):
        self.listings, self.calls = listings, []

    def get(self, url, params, timeout):
        assert url == seed.SEARCH_URL and params["format"] == "gis"
        self.calls.append((params["geologictheme"], params["start"]))
        rows = self.listings[params["geologictheme"]]
        page = rows[params["start"] - 1 : params["start"] - 1 + seed.PAGE_SIZE]
        return FakeResponse(
            payload={
                "ngmdb_catalog_search": {
                    "results": page,
                    "filter": {"total_count": str(len(rows))},
                }
            }
        )


def test_collect_merges_the_themes_of_an_entry():
    catalog = Catalog(
        {
            "geolgensur": [_result(i) for i in range(1, 151)],
            "geolgenbed": [_result(150, scale="24000"), _result(900)],
            "geolstruc": [_result(900), _result(950)],
            "geoleng": [],
            "geolother": [_result(950)],
        }
    )
    rows = seed.collect(catalog, delay=0)
    assert len(rows) == 152
    assert rows[1]["themes"] == ["surficial"]
    assert rows[150]["themes"] == ["bedrock", "surficial"]
    assert rows[900]["themes"] == ["bedrock", "structure"]
    assert rows[950]["themes"] == ["other", "structure"]
    assert rows[1] == {
        "ngmdb_id": 1,
        "title": "Map 1",
        "authors": None,
        "publisher": None,
        "series": None,
        "publication_year": 2001,
        "map_scale": None,
        "parent_id": None,
        "themes": ["surficial"],
    }
    # Two pages of the surficial listing, one of each of the others.
    assert catalog.calls == [
        ("geolgensur", 1),
        ("geolgensur", 101),
        ("geolgenbed", 1),
        ("geolstruc", 1),
        ("geoleng", 1),
        ("geolother", 1),
    ]


def test_wanted_keeps_entries_tagged_with_any_asked_theme():
    rows = {
        4: {"ngmdb_id": 4, "themes": ["engineering"]},  # a tsunami map
        3: {"ngmdb_id": 3, "themes": ["bedrock"]},
        1: {"ngmdb_id": 1, "themes": ["surficial"]},
        2: {"ngmdb_id": 2, "themes": ["bedrock", "surficial"]},
    }
    assert [r["ngmdb_id"] for r in seed.wanted(rows, ["surficial"])] == [1, 2]
    assert [r["ngmdb_id"] for r in seed.wanted(rows, ["bedrock"])] == [2, 3]
    assert [r["ngmdb_id"] for r in seed.wanted(rows, ["bedrock", "surficial"])] == [
        1,
        2,
        3,
    ]
    # The default: the two themes that are geologic maps.
    assert [r["ngmdb_id"] for r in seed.wanted(rows, seed.MAP_THEMES)] == [1, 2, 3]
    assert [r["ngmdb_id"] for r in seed.wanted(rows, ["engineering"])] == [4]
    # Left out or not, an entry keeps its full set of tags.
    assert seed.wanted(rows, ["surficial"])[1]["themes"] == ["bedrock", "surficial"]


def test_upsert_writes_the_themes():
    sql = str(seed.UPSERT_SQL)
    assert ":themes" in sql and "themes = EXCLUDED.themes" in sql


def test_tag_summary_counts_the_map_themes_and_the_other_tags():
    rows = [
        {"themes": ["bedrock"]},
        {"themes": ["bedrock", "structure"]},
        {"themes": ["bedrock", "surficial"]},
        {"themes": ["other", "structure"]},
    ]
    assert seed.tag_summary(rows) == (
        "2 bedrock; 1 bedrock and surficial; 1 neither; "
        "also tagged: 1 other, 2 structure"
    )
