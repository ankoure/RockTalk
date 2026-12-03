"""The API's side of borrowed descriptions (#224): rocktalk/api/catalog.py's
lookup and merge, and how /report labels a borrowed description.

BORROWED_SQL runs against Postgres, which the suite doesn't have; it was
checked against postgis/postgis:16-3.4 with migration 030.
"""

from api import catalog
from api.bbox_report import build_report
from api.catalog import (
    NO_BORROWED,
    Borrowed,
    borrowed_descriptions,
    description_from,
    is_described,
    with_borrowed,
)
from api.search import UNIT_INFO_SQL, build_units_sql, text_snippet_html, UnitSearch
from api.models import FeatureUnit, ReportUnit, Unit


LENDER = {
    "dataset_id": "ds-a",
    "unit_code_norm": "Qel",
    "unit_code_raw": "Qel?",
    "evidence": "group",
    "unit_id": "u-lender",
    "lender_unit_code_norm": "Qel",
    "name": "Loess",
    "full_name": None,
    "age_text": "Holocene",
    "age_min_ma": 0.0,
    "age_max_ma": 0.0117,
    "geomaterial": "silt",
    "geomaterial_std": "Loess",
    "geomaterial_std_hkey": "01.04.01",
    "description": "Wind-blown silt and fine sand.",
    "description_source": "gems_dmu",
    "lender_dataset_id": "ds-b",
    "title": "OF-22-15D Digital Compilation",
    "authors": "X",
    "publisher": "Colorado Geological Survey",
    "series": "Open-File Report 22-15D",
    "publication_date": "2023",
    "map_scale": "1:100,000",
    "classification": "surficial",
    "source_url": "https://example.org/15d",
}


def test_description_from_names_the_lending_map():
    d = description_from(LENDER)
    assert d["unit_id"] == "u-lender" and d["via"] == "group"
    assert (
        d["dataset"]["id"] == "ds-b"
        and d["dataset"]["series"] == "Open-File Report 22-15D"
    )
    assert d["label"] == "Description from Open-File Report 22-15D, a neighboring map"


def test_with_borrowed_keeps_the_sheets_own_name_and_text():
    own = {
        "id": "u-own",
        "unit_code_norm": "Qel",
        "name": "Loess deposits",
        "full_name": None,
        "age_text": None,
        "geomaterial": None,
        "geomaterial_std": None,
        "description": None,
        "description_source": "attribute",
        "described": False,
    }
    u = with_borrowed(own, LENDER)
    assert (u["id"], u["name"], u["age_text"]) == (
        "u-own",
        "Loess deposits",
        "Holocene",
    )
    assert (u["description"], u["description_source"]) == (
        LENDER["description"],
        "gems_dmu",
    )
    assert u["description_from"]["label"].startswith(
        "Description from Open-File Report 22-15D"
    )
    # A described row never borrows; nothing to borrow leaves the row alone.
    described = {**own, "description": "Its own text.", "described": True}
    assert with_borrowed(described, LENDER) == {**described, "description_from": None}
    assert with_borrowed(own, None) == {**own, "description_from": None}
    assert with_borrowed(None, None) is None


def test_a_code_with_no_row_takes_everything_from_the_lender():
    u = with_borrowed(None, LENDER)
    assert u["id"] is None and u["unit_code_norm"] == "Qel" and u["name"] == "Loess"
    assert (
        FeatureUnit.model_validate(
            {
                "id": u["id"],
                "unit_code_norm": u["unit_code_norm"],
                "name": u["name"],
                "full_name": u["full_name"],
                "age": u["age_text"],
                "geomaterial": u["geomaterial"],
                "geomaterial_std": u["geomaterial_std"],
                "description": u["description"],
                "description_source": u["description_source"],
                "description_from": u["description_from"],
                "group": None,
            }
        ).description_from.via
        == "group"
    )


def test_is_described():
    assert is_described({"described": True})
    assert not is_described({"described": False}) and not is_described(None)
    assert not is_described({"description": "text, but no flag"})


class _Conn:
    """Answers BORROW_TABLE_SQL with ``has_table`` and BORROWED_SQL with ``rows``."""

    def __init__(self, has_table, rows=()):
        self.has_table, self.rows, self.sql = has_table, list(rows), []

    def execute(self, stmt, params=None):
        self.sql.append(str(stmt))
        return self

    def scalar(self):
        return self.has_table

    def mappings(self):
        return iter(self.rows)


def test_borrowed_descriptions_by_code_and_by_norm():
    other_raw = {**LENDER, "unit_code_raw": "Qel"}
    no_features = {**LENDER, "dataset_id": "ds-c", "unit_code_raw": None}
    b = borrowed_descriptions(
        _Conn(True, [LENDER, other_raw, no_features]), ["ds-a", "ds-c"]
    )
    assert (
        b.for_code("ds-a", "Qel?") is LENDER and b.for_code("ds-a", "Qel") is other_raw
    )
    assert b.for_code("ds-a", None) is None
    assert set(b.by_norm) == {("ds-a", "Qel"), ("ds-c", "Qel")}


def test_a_release_without_the_table_borrows_nothing():
    conn = _Conn(False, [LENDER])
    assert borrowed_descriptions(conn, ["ds-a"]) is NO_BORROWED
    assert len(conn.sql) == 1 and "current_schema()" in conn.sql[0]
    assert borrowed_descriptions(_Conn(True, [LENDER]), []) is NO_BORROWED


def test_borrowed_sql_reads_only_lenders_with_text_from_ingested_maps():
    sql = " ".join(catalog.BORROWED_SQL.split())
    assert "octet_length(mu.description), 0) > 0" in sql
    assert "d.status = 'ingested'" in sql


def test_unit_info_and_search_say_whether_a_unit_is_described():
    assert "AS described" in UNIT_INFO_SQL
    sql, _ = build_units_sql(UnitSearch(q="loess"), "'loess'")
    assert "AS described" in sql and "h.described" in sql


def test_text_snippet_html_cuts_at_a_word_and_escapes():
    assert text_snippet_html(None) is None and text_snippet_html("  ") is None
    assert (
        text_snippet_html("Silt <b>and</b>\nsand.")
        == "Silt &lt;b&gt;and&lt;/b&gt; sand."
    )
    long = "loess " * 100
    s = text_snippet_html(long, max_chars=40)
    assert s.endswith(" …") and len(s) <= 42 and "loes …" not in s


def test_report_labels_a_borrowed_description():
    catalog_rows = [
        {
            "id": "ds-a",
            "s3_feature_key": "a.parquet",
            "unit_column": "UNIT",
            "title": "Craig",
            "authors": None,
            "publisher": "CGS",
            "series": None,
            "publication_date": None,
            "map_scale": None,
            "classification": "surficial",
            "source_url": None,
            "bbox_minx": 0,
            "bbox_miny": 0,
            "bbox_maxx": 1,
            "bbox_maxy": 1,
            "feature_count": 3,
        }
    ]

    def query_files(files, build):
        return [("a.parquet", "Qal", 2), ("a.parquet", "Qel?", 1)]

    def units(ids):
        info = {("ds-a", "Qal"): {"id": "u-qal", "name": "Alluvium", "described": True}}
        code_map = {"ds-a": {"Qal": ["Qal"], "Qel?": []}}
        return (
            code_map,
            {"ds-a": {"Qal"}},
            info,
            Borrowed({("ds-a", "Qel?"): LENDER}, {("ds-a", "Qel"): LENDER}),
        )

    out = build_report(
        (0, 0, 1, 1),
        classification=None,
        geometry=False,
        catalog=lambda b, c: catalog_rows,
        query_files=query_files,
        feature_url=lambda k: k,
        units=units,
    )
    qal, qel = out["datasets"][0]["units"]
    assert "description_from" not in qal and qal["name"] == "Alluvium"
    assert (qel["unit_id"], qel["unit_code_norm"], qel["name"]) == (None, None, "Loess")
    assert qel["description_from"]["dataset"]["id"] == "ds-b"
    ReportUnit.model_validate(qel)


def test_report_still_takes_a_three_item_unit_lookup():
    rows = [
        {
            "id": "ds-a",
            "s3_feature_key": "a.parquet",
            "unit_column": "UNIT",
            "title": "t",
            "authors": None,
            "publisher": None,
            "series": None,
            "publication_date": None,
            "map_scale": None,
            "classification": "surficial",
            "source_url": None,
            "bbox_minx": 0,
            "bbox_miny": 0,
            "bbox_maxx": 1,
            "bbox_maxy": 1,
            "feature_count": 1,
        }
    ]
    out = build_report(
        (0, 0, 1, 1),
        classification=None,
        geometry=False,
        catalog=lambda b, c: rows,
        query_files=lambda files, build: [("a.parquet", "Qal", 1)],
        feature_url=lambda k: k,
        units=lambda ids: (
            {},
            {"ds-a": {"Qal"}},
            {("ds-a", "Qal"): {"id": "u", "name": "Alluvium"}},
        ),
    )
    assert out["datasets"][0]["units"][0] == {
        "unit_code": "Qal",
        "feature_count": 1,
        "unit_id": "u",
        "unit_code_norm": "Qal",
        "name": "Alluvium",
        "group_id": None,
    }


def test_search_hit_model_takes_description_from():
    hit = Unit.model_fields["description_from"]
    assert hit.default is None
