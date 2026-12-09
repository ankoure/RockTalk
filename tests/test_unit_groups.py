"""Serving unit groups (#222): rocktalk/api/unit_groups.py, and the release
checks for the group tables.

The SQL runs against Postgres, which these tests don't have; it was checked
against postgis/postgis:16-3.4 (see the PR for #222). These pin the Python
around it: the cache, how a group becomes the API's dict, which group
tables a release may have.
"""

from api.search import FeatureCode
from api.unit_groups import (
    NO_GROUPS,
    Group,
    GroupTables,
    GroupTablesCache,
    Member,
    UnitGroups,
    group_dict,
)
from publish.publish_release import group_table_problems


class FakeConn:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    def execute(self, *_):
        self.calls += 1
        answer = self.answers.pop(0)

        class Result:
            def first(self_inner):
                return answer

        return Result()


def test_group_tables_cache_keeps_a_releases_answer():
    clock = [0.0]
    cache = GroupTablesCache(ttl=30, clock=lambda: clock[0])
    conn = FakeConn(
        [
            (True, False, False, False, False, False),
            (False, False, False, False, False, False),
        ]
    )
    assert cache.get("20261124-120000", conn) == GroupTables(True, False)
    clock[0] = 1e6  # a release never changes
    assert cache.get("20261124-120000", conn) == GroupTables(True, False)
    assert conn.calls == 1


def test_group_tables_cache_asks_again_for_the_pipelines_tables():
    """The pipeline's tables gain the groups with a migration."""
    clock = [0.0]
    cache = GroupTablesCache(ttl=30, clock=lambda: clock[0])
    conn = FakeConn(
        [
            (False, False, False, False, False, False),
            (True, True, False, False, False, False),
        ]
    )
    assert cache.get(None, conn) == NO_GROUPS
    clock[0] = 10
    assert cache.get(None, conn) == NO_GROUPS
    clock[0] = 31
    assert cache.get(None, conn) == GroupTables(True, True, False)
    assert conn.calls == 2


def test_canonical_without_groups_is_no_canonical():
    from api.unit_groups import group_tables

    assert (
        group_tables(FakeConn([(False, True, True, False, False, False)])) == NO_GROUPS
    )
    assert group_tables(
        FakeConn([(True, False, True, False, False, False)])
    ) == GroupTables(True, False, False)
    assert group_tables(
        FakeConn([(True, True, True, False, False, False)])
    ) == GroupTables(True, True, True)
    assert group_tables(FakeConn([None])) == NO_GROUPS  # no map_unit at all


def test_group_tables_says_whether_map_unit_has_no_description():
    """Migration 031's column (#201), which the search reads where it exists."""
    from api.unit_groups import group_tables

    assert group_tables(
        FakeConn([(False, False, False, True, False, False)])
    ) == GroupTables(no_description=True)
    assert group_tables(
        FakeConn([(True, True, True, True, False, False)])
    ) == GroupTables(True, True, True, True)
    assert not group_tables(
        FakeConn([(True, True, True, False, False, False)])
    ).no_description


def test_group_tables_says_whether_the_data_has_records():
    """map_unit_extraction and model_run beside map_unit (#236, migration 033)."""
    from api.unit_groups import group_tables

    assert group_tables(FakeConn([(False, False, False, True, True, False)])).records
    assert not group_tables(FakeConn([(True, True, True, True, False, False)])).records


def test_group_tables_says_whether_the_data_has_the_search_table():
    """unit_search beside map_unit: a release published since #201."""
    from api.unit_groups import group_tables

    assert group_tables(FakeConn([(True, True, True, True, False, True)])).search_table
    assert not group_tables(
        FakeConn([(True, True, True, True, False, False)])
    ).search_table
    assert not NO_GROUPS.search_table


def _ds(i):
    return {
        "id": f"d{i}",
        "title": f"Sheet {i}",
        "authors": None,
        "publisher": "CGS",
        "series": "OF-22",
        "publication_date": "2022",
        "map_scale": "1:100,000",
        "classification": "surficial",
        "source_url": None,
    }


QEL = Group(
    4,
    "same_unit",
    tuple(
        Member(
            f"d{i}",
            "Qel",
            _ds(i),
            has_parquet=True,
            unit_column="MapUnit",
            text_variant=1 if i < 3 else 2,
        )
        for i in (1, 2, 3)
    ),
    label_unit_id="u1",
    label_code_norm="Qel",
    label_name="Loess",
)


def test_group_dict_lists_the_unit_on_every_map_with_its_codes():
    codes = {
        "d1": {
            "Qel": [
                FeatureCode("Qel", "Qel", n_features=5, unit_column="MapUnit"),
                FeatureCode("Qel?", "Qel", n_features=1, unit_column="MapUnit"),
            ]
        },
        "d2": {},
    }  # d2: codes indexed, none is Qel's
    info = {
        ("d1", "Qel"): {"id": "u1", "unit_code_raw": "Qel", "name": "Loess"},
        ("d3", "Qel"): {"id": "u3", "unit_code_raw": "Qel ", "name": "Loess"},
    }
    g = group_dict(QEL, codes, info, first=("d3", "Qel"))
    assert (g["id"], g["kind"], g["member_count"], g["text_variants"]) == (
        4,
        "same_unit",
        3,
        2,
    )
    assert g["label"] == {"unit_id": "u1", "unit_code_norm": "Qel", "name": "Loess"}
    d3, d1, d2 = g["members"]  # the asked-for one first, then by title
    assert (d3["unit_id"], d3["feature_count"], d3["feature_codes"]) == (
        "u3",
        None,
        ["Qel"],
    )
    assert d3["has_features"] is True  # d3's codes aren't indexed: looked up by code
    assert (d1["feature_codes"], d1["feature_count"], d1["has_features"]) == (
        ["Qel", "Qel?"],
        6,
        True,
    )
    assert (d2["unit_id"], d2["feature_codes"], d2["has_features"]) == (None, [], False)
    assert d1["dataset"] == _ds(1)
    assert [m["text_variant"] for m in g["members"]] == [2, 1, 1]


def test_unit_groups_get():
    ug = UnitGroups({("d1", "Qel"): 4}, {4: QEL})
    assert ug.get(("d1", "Qel")) is QEL and ug.get(("d1", "Qa")) is None
    assert QEL.keys == [("d1", "Qel"), ("d2", "Qel"), ("d3", "Qel")]


def test_a_release_has_no_group_tables_or_both():
    assert group_table_problems("release_x", []) == []
    assert group_table_problems("release_x", ["unit_group", "unit_group_member"]) == []
    assert (
        group_table_problems(
            "release_x", ["unit_group", "unit_group_member", "map_unit_canonical"]
        )
        == []
    )
    assert group_table_problems(
        "release_x", ["unit_group_member", "map_unit_canonical"]
    ) == ["release_x has map_unit_canonical, unit_group_member but no unit_group"]


class RowsConn:
    """Answers every query with ``rows``; records the SQL and its parameters."""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((str(sql), params))
        rows = self.rows

        class Result:
            def mappings(self_inner):
                return rows

        return Result()


def test_lookups_by_occurrence_keep_only_the_pairs_asked_for():
    from api import unit_groups as G

    def row(dataset, code, **values):
        return {"dataset_id": dataset, "unit_code_norm": code, **values}

    values = {"group_id": 7, "canonical_unit_id": "u1", "description": "sand"}
    rows = [
        row("d1", "Qal", **values),
        # The SQL matches any dataset and any code: d1's Qt wasn't asked for.
        row("d1", "Qt", **values),
        row("d2", "Qt", group_id=8, canonical_unit_id=None, description=None),
    ]
    keys = [("d2", "Qt"), ("d1", "Qal"), ("d1", "Qal")]

    conn = RowsConn(rows)
    assert G.groups_of(conn, keys) == {("d1", "Qal"): 7, ("d2", "Qt"): 8}
    assert conn.calls[0][1] == {"ids": ["d1", "d2"], "norms": ["Qal", "Qt"]}
    # A canonical row that is null is no answer; a null text is one.
    assert G.canonical_units(conn, keys) == {("d1", "Qal"): "u1"}
    assert G.canonical_descriptions(conn, keys) == {
        ("d1", "Qal"): "sand",
        ("d2", "Qt"): None,
    }
    assert G.NOT_DIFFERING not in conn.calls[2][0]
    G.canonical_descriptions(conn, keys, numbers_differ=True)
    assert G.NOT_DIFFERING in conn.calls[3][0]

    empty = RowsConn(rows)
    assert G.groups_of(empty, []) == G.canonical_units(empty, []) == {}
    assert G.canonical_descriptions(empty, iter(())) == {} and empty.calls == []
