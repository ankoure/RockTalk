"""Seam matching (#223): rocktalk/units/seam_match.py."""

import json
import math
from datetime import datetime

import geopandas as gpd
import pytest
import shapely

from ingest import feature_parquet
from units import seam_match as sm

LAT = 40.0
M_LON = sm.M_PER_DEG * math.cos(
    math.radians(LAT)
)  # metres per degree of longitude here


def box(x0, y0, x1, y1):
    return shapely.box(x0, y0, x1, y1)


def sheet(id_, bbox, publisher="P", scale=24_000, ingested_at=None):
    return sm.Sheet(
        id=id_,
        publisher=publisher,
        title=id_,
        s3_key=f"k/{id_}",
        unit_column="MapUnit",
        scale=scale,
        bbox=bbox,
        ingested_at=ingested_at,
    )


# Two 1:24k-ish sheets meeting at x = -107.9: A to the west, B to the east,
# each 0.1° wide and tall. The seam is 0.1° of latitude, about 11.1 km.
A_BOX = (-108.0, LAT, -107.9, LAT + 0.1)
B_BOX = (-107.9, LAT, -107.8, LAT + 0.1)
SEAM_M = 0.1 * sm.M_PER_DEG
MID = LAT + 0.05


def halves(x0, x1, south, north, shift=0.0):
    """Two polygons filling [x0, x1] x the sheets' height, split at MID."""
    return (
        [south, north],
        [
            box(x0 + shift, LAT, x1 + shift, MID),
            box(x0 + shift, MID, x1 + shift, LAT + 0.1),
        ],
    )


def run(a, b, tol=24.0):
    rect = sm.band(A_BOX, B_BOX, sm.BAND_TOLERANCES * tol)
    return sm.match_sheets(a[0], a[1], b[0], b[1], rect, tol)


def by_codes(res):
    return {(m.code_a, m.code_b): m for m in res.matches}


# ------------------------------------------------------------------ the pairs


@pytest.mark.parametrize(
    "a, b, want",
    [
        ((0, 0, 1, 1), (1, 0, 2, 1), "touches"),  # share an edge
        ((0, 0, 1, 1), (1.005, 0, 2, 1), "touches"),  # a small gap
        ((0, 0, 1, 1), (0.97, 0, 2, 1), "touches"),  # a small overlap on one axis
        ((0, 0, 1, 1), (1, 1, 2, 2), "touches"),  # corners only
        ((0, 0, 1, 1), (0.5, 0.5, 1.5, 1.5), "overlaps"),
        ((0, 0, 1, 1), (0.2, 0.2, 0.8, 0.8), "overlaps"),  # one inside the other
        ((0, 0, 1, 1), (1.02, 0, 2, 1), None),  # too far apart
    ],
)
def test_relation_follows_219(a, b, want):
    assert sm.relation(a, b) == want
    assert sm.relation(b, a) == want


def test_touching_pairs_one_publisher_ordered_by_id():
    sheets = [
        sheet("b", (1, 0, 2, 1)),
        sheet("a", (0, 0, 1, 1)),
        sheet("c", (0.5, 0.5, 1.5, 1.5)),
        sheet("d", (2, 0, 3, 1), publisher="Q"),
    ]
    pairs = [(a.id, b.id) for a, b in sm.touching_pairs(sheets)]
    # a-c and b-c overlap; b-d touch but have different publishers.
    assert pairs == [("a", "b")]


def test_tolerance_is_a_map_millimetre_at_the_coarser_scale():
    assert sm.tolerance_m(24_000, 24_000) == 24.0
    assert sm.tolerance_m(24_000, 100_000) == 100.0
    assert sm.tolerance_m(None, 62_500) == 62.5
    assert sm.tolerance_m(None, None) == sm.tolerance_m(sm.DEFAULT_SCALE, None)
    assert sm.tolerance_m(5_000, None) == sm.MIN_TOLERANCE_M
    assert sm.tolerance_m(2_000_000, None) == sm.MAX_TOLERANCE_M


def test_band_covers_where_the_bboxes_meet():
    x0, y0, x1, y1 = sm.band(A_BOX, B_BOX, 100)
    assert x0 == pytest.approx(-107.9 - 100 / M_LON) and x1 == pytest.approx(
        -107.9 + 100 / M_LON
    )
    assert y0 == pytest.approx(LAT - 100 / sm.M_PER_DEG)
    assert y1 == pytest.approx(LAT + 0.1 + 100 / sm.M_PER_DEG)
    # A gap between the bboxes is inside the band too.
    gx0, _, gx1, _ = sm.band((0, 0, 1, 1), (1.005, 0, 2, 1), 0)
    assert (gx0, gx1) == (1, 1.005)
    assert sm.edge_length_m(A_BOX, B_BOX) == pytest.approx(SEAM_M)


def test_is_stale():
    t = datetime(2026, 11, 24, 12)
    a, b = sheet("a", A_BOX, ingested_at=datetime(2026, 11, 1)), sheet("b", B_BOX)
    assert sm.is_stale(a, b, None)
    assert not sm.is_stale(a, b, (t, sm.METHOD_VERSION))
    assert sm.is_stale(a, b, (t, sm.METHOD_VERSION - 1))
    newer = sheet("b", B_BOX, ingested_at=datetime(2026, 11, 25))
    assert sm.is_stale(a, newer, (t, sm.METHOD_VERSION))


def test_select_pairs_scopes():
    sheets = [
        sheet("a", (0, 0, 1, 1)),
        sheet("b", (1, 0, 2, 1)),
        sheet("c", (2, 0, 3, 1)),
    ]
    ids = lambda ps: [(a.id, b.id) for a, b in ps]  # noqa: E731
    assert ids(sm.select_pairs(sheets, None, False, None, False)) == [
        ("a", "b"),
        ("b", "c"),
    ]
    assert ids(sm.select_pairs(sheets, ["a"], False, None, False)) == [("a", "b")]
    assert ids(sm.select_pairs(sheets, ["a", "c"], True, None, False)) == []
    done = {("a", "b"): (datetime(2026, 11, 24), sm.METHOD_VERSION)}
    assert ids(sm.select_pairs(sheets, None, False, done, False)) == [("b", "c")]
    assert ids(sm.select_pairs(sheets, None, False, done, True)) == [
        ("a", "b"),
        ("b", "c"),
    ]


# ------------------------------------------------------------- the geometry


def test_units_that_continue_match_along_their_half_of_the_seam():
    res = run(halves(-108.0, -107.9, "Qa", "Qb"), halves(-107.9, -107.8, "Qa", "Qc"))
    tol = 24.0
    # Each sheet's seam edge is the shared edge: not its internal contact
    # (Qa/Qb at MID), not the band's cut. At most a tolerance at each end.
    assert res.seam_length_a_m == pytest.approx(SEAM_M, abs=2 * tol)
    assert res.seam_length_b_m == pytest.approx(SEAM_M, abs=2 * tol)
    m = by_codes(res)
    assert set(m) == {("Qa", "Qa"), ("Qb", "Qc")}  # junction crossovers are dropped
    for k in m:
        assert m[k].shared_length_m == pytest.approx(SEAM_M / 2, abs=2 * tol)
        assert m[k].share_a > 0.99 and m[k].share_b > 0.99
    assert m[("Qa", "Qa")].edge_a_m == pytest.approx(SEAM_M / 2, abs=2 * tol)


def test_shares_are_fractions_of_each_codes_own_edge():
    # B splits the north half into two units: Qb on A faces Qc and Qd.
    b_codes = ["Qa", "Qc", "Qd"]
    b_polys = [
        box(-107.9, LAT, -107.8, MID),
        box(-107.9, MID, -107.8, MID + 0.025),
        box(-107.9, MID + 0.025, -107.8, LAT + 0.1),
    ]
    m = by_codes(run(halves(-108.0, -107.9, "Qa", "Qb"), (b_codes, b_polys)))
    assert m[("Qb", "Qc")].share_a == pytest.approx(0.5, abs=0.01)
    assert m[("Qb", "Qd")].share_a == pytest.approx(0.5, abs=0.01)
    assert m[("Qb", "Qc")].share_b == pytest.approx(1.0, abs=0.01)
    assert m[("Qb", "Qc")].edge_a_m == pytest.approx(SEAM_M / 2, abs=48)


def test_a_gap_within_the_tolerance_still_matches_a_wider_one_does_not():
    a = halves(-108.0, -107.9, "Qa", "Qb")
    near = run(a, halves(-107.9, -107.8, "Qa", "Qb", shift=10 / M_LON))
    assert by_codes(near)[("Qa", "Qa")].share_a > 0.99
    far = run(a, halves(-107.9, -107.8, "Qa", "Qb", shift=60 / M_LON))
    assert far.matches == [] and far.seam_length_a_m == 0 == far.seam_length_b_m


def test_a_steady_offset_is_added_to_the_tolerance():
    # B drawn 48 m east of where it belongs (Cheyenne Mountain / Fountain).
    a, b = (
        halves(-108.0, -107.9, "Qa", "Qb"),
        halves(-107.9, -107.8, "Qa", "Qc", shift=48 / M_LON),
    )
    tol = 24.0
    rect = sm.band(A_BOX, B_BOX, sm.BAND_TOLERANCES * tol + sm.MAX_OFFSET_M)
    strict = sm.match_sheets(a[0], a[1], b[0], b[1], rect, tol)
    assert strict.matches == [] and strict.tolerance_m == tol
    res = sm.match_sheets(a[0], a[1], b[0], b[1], rect, tol, sm.MAX_OFFSET_M)
    assert res.tolerance_m == pytest.approx(tol + 48, abs=1)
    assert res.offset_m == pytest.approx(48, abs=1)
    m = by_codes(res)
    assert set(m) == {("Qa", "Qa"), ("Qb", "Qc")} and m[("Qa", "Qa")].share_a > 0.98
    # Too far apart, even so.
    far = halves(-107.9, -107.8, "Qa", "Qc", shift=300 / M_LON)
    assert (
        sm.match_sheets(a[0], a[1], far[0], far[1], rect, tol, sm.MAX_OFFSET_M).matches
        == []
    )


def test_aligned_sheets_have_no_offset():
    assert (
        run(
            halves(-108.0, -107.9, "Qa", "Qb"), halves(-107.9, -107.8, "Qa", "Qb")
        ).offset_m
        == 0
    )


def test_overlapping_edges_match_the_polygon_underneath():
    # B starts 15 m inside A: A's edge lies on B's polygons.
    res = run(
        halves(-108.0, -107.9, "Qa", "Qb"),
        halves(-107.9, -107.8, "Qa", "Qb", shift=-15 / M_LON),
    )
    m = by_codes(res)
    assert m[("Qa", "Qa")].share_a > 0.99 and m[("Qb", "Qb")].share_b > 0.99


def test_a_reused_code_that_breaks_at_the_seam():
    # AZGS Qo: the code is on both sheets, but Qo on A faces Qy on B and
    # the other way round.
    res = run(halves(-108.0, -107.9, "Qo", "Qy"), halves(-107.9, -107.8, "Qy", "Qo"))
    m = by_codes(res)
    assert ("Qo", "Qo") not in m
    assert m[("Qo", "Qy")].share_a > 0.99 and m[("Qy", "Qo")].share_b > 0.99


def test_polygons_without_a_code_count_toward_the_edge_only():
    res = run(halves(-108.0, -107.9, "Qa", "Qa"), halves(-107.9, -107.8, "Qa", None))
    m = by_codes(res)
    assert set(m) == {("Qa", "Qa")}
    assert m[("Qa", "Qa")].share_a == pytest.approx(
        0.5, abs=0.01
    )  # half of A's Qa faces nothing coded
    assert m[("Qa", "Qa")].share_b > 0.99


def test_the_band_clips_long_polygons_and_its_cut_is_not_a_seam():
    # One polygon per sheet reaching far beyond the band: only the shared
    # edge counts, not the cut along the band.
    res = run(
        (["Qa"], [box(-109, LAT, -107.9, LAT + 0.1)]),
        (["Qa"], [box(-107.9, LAT, -106, LAT + 0.1)]),
    )
    assert res.seam_length_a_m == pytest.approx(SEAM_M, abs=48)
    assert by_codes(res)[("Qa", "Qa")].share_a > 0.99


def test_sheets_that_meet_at_a_corner_only():
    tol = 24.0
    a_box, b_box = (
        (-108.0, LAT, -107.9, LAT + 0.1),
        (-107.9, LAT + 0.1, -107.8, LAT + 0.2),
    )
    rect = sm.band(a_box, b_box, sm.BAND_TOLERANCES * tol)
    res = sm.match_sheets(["Qa"], [box(*a_box)], ["Qa"], [box(*b_box)], rect, tol)
    assert 0 < res.seam_length_a_m < 3 * tol and res.matches == []
    assert not sm.meets(res.seam_length_a_m, res.seam_length_b_m, tol)


def test_no_polygons_in_the_band():
    res = run(([], []), halves(-107.9, -107.8, "Qa", "Qb"))
    assert res.polygons_a == 0 and res.matches == [] and res.seam_length_b_m == 0


def test_multipolygons_and_holes():
    # A's Qa is two parts with a hole holding Qi; the hole doesn't reach the seam.
    qa = shapely.MultiPolygon(
        [
            shapely.Polygon(
                [(-108.0, LAT), (-107.9, LAT), (-107.9, MID), (-108.0, MID)],
                holes=[
                    [
                        (-107.99, LAT + 0.01),
                        (-107.98, LAT + 0.01),
                        (-107.98, LAT + 0.02),
                        (-107.99, LAT + 0.02),
                    ]
                ],
            ),
            box(-108.0, MID, -107.9, LAT + 0.1),
        ]
    )
    qi = box(-107.99, LAT + 0.01, -107.98, LAT + 0.02)
    res = run((["Qa", "Qi"], [qa, qi]), (["Qa"], [box(*B_BOX)]))
    m = by_codes(res)
    assert set(m) == {("Qa", "Qa")} and m[("Qa", "Qa")].share_a > 0.99


# ------------------------------------------------------------- the parquets


def _parquet(tmp_path, rows, covering=True):
    pytest.importorskip("duckdb")
    gdf = gpd.GeoDataFrame(
        {
            "source_layer": "x",
            "attrs": [json.dumps(a) for a, _ in rows],
            "geom": [g for _, g in rows],
        },
        geometry="geom",
        crs="EPSG:4326",
    )
    path = tmp_path / ("part.parquet" if covering else "old.parquet")
    if covering:
        feature_parquet.write_feature_parquet(gdf, path)
    else:
        gdf.to_parquet(path, index=False)
    return path


@pytest.mark.parametrize("covering", [True, False])
def test_reader_reads_codes_and_polygons_in_the_band(tmp_path, covering):
    path = _parquet(
        tmp_path,
        [
            ({"MapUnit": " Qal? "}, box(-107.91, LAT, -107.9, MID)),
            (
                {"MAPUNIT": "Qt"},
                box(-107.91, MID, -107.9, LAT + 0.1),
            ),  # another spelling
            ({"MapUnit": None}, box(-107.92, LAT, -107.91, LAT + 0.1)),
            (
                {"MapUnit": "Qx"},
                box(-108.0, LAT, -107.99, LAT + 0.1),
            ),  # outside the band
            (
                {"MapUnit": "Qal"},
                shapely.LineString([(-107.9, LAT), (-107.9, MID)]),
            ),  # not a polygon
        ],
        covering=covering,
    )
    s = sheet("a", A_BOX)
    reader = sm.Reader({"a": path}, {"a": {"Qt": "Qt-from-feature-unit-codes"}})
    codes, geoms = reader.polygons(s, (-107.925, LAT - 0.001, -107.875, LAT + 0.101))
    assert sorted(codes, key=lambda c: (c is None, c)) == [
        "Qal",
        "Qt-from-feature-unit-codes",
        None,
    ]  # 'Qal?' normalised
    assert all(g.geom_type == "Polygon" for g in geoms)


def test_process_pair_end_to_end(tmp_path):
    a_dir, b_dir = tmp_path / "a", tmp_path / "b"
    a_dir.mkdir()
    b_dir.mkdir()
    pa = _parquet(
        a_dir,
        [({"MapUnit": c}, g) for c, g in zip(*halves(-108.0, -107.9, "Qa", "Qb"))],
    )
    pb = _parquet(
        b_dir,
        [({"MapUnit": c}, g) for c, g in zip(*halves(-107.9, -107.8, "Qa", "Qe"))],
    )
    a, b = sheet("a", A_BOX), sheet("b", B_BOX)
    r = sm.process_pair(a, b, sm.Reader({"a": pa, "b": pb}, {}))
    assert r.error is None
    assert set(by_codes(r.result)) == {("Qa", "Qa"), ("Qb", "Qe")}
    assert r.same_scale is True

    out = sm.CsvOut(tmp_path / "seam.csv")
    out.write(r)
    out.close()
    idx = sm.SeamIndex.from_csv(tmp_path / "seam.csv")
    assert idx.classify("a", "Qa", "b", "Qa").kind == "continues"
    assert idx.classify("b", "Qa", "a", "Qa").kind == "continues"  # either direction
    assert (
        idx.classify("a", "Qb", "b", "Qb").kind == "one_side"
    )  # B has no Qb on the seam


# ---------------------------------------------------------------- evidence


def _index(seam=(1000.0, 1000.0), matches=()):
    idx = sm.SeamIndex()
    idx.add_pair(
        "a",
        "b",
        {"tolerance_m": 24.0, "seam_length_a_m": seam[0], "seam_length_b_m": seam[1]},
    )
    for ca, cb, shared, sa, sb, ea, eb in matches:
        idx.add_match(
            {
                "dataset_a": "a",
                "code_a": ca,
                "dataset_b": "b",
                "code_b": cb,
                "shared_length_m": shared,
                "share_a": sa,
                "share_b": sb,
                "edge_a_m": ea,
                "edge_b_m": eb,
            }
        )
    return idx


def test_classify():
    idx = _index(
        matches=[
            ("Qa", "Qa", 500, 0.95, 0.9, 520, 555),
            ("Qo", "Qy", 300, 1.0, 1.0, 300, 300),  # Qo on A meets Qy on B ...
            ("Qy", "Qo", 200, 0.97, 0.5, 205, 400),  # ... and Qy on A meets Qo on B
            ("Qt", "Qt", 30, 0.3, 0.3, 100, 100),
            (
                "Qf",
                "Qg",
                20,
                1.0,
                1.0,
                20,
                20,
            ),  # Qf reaches the seam for less than 2 tolerances
        ]
    )
    assert idx.classify("a", "Qa", "b", "Qa").kind == "continues"
    assert idx.classify("b", "Qa", "a", "Qa").kind == "continues"
    assert idx.classify("a", "Qo", "b", "Qo").kind == "breaks"
    assert idx.classify("a", "Qt", "b", "Qt").kind == "weak"
    assert idx.classify("a", "Qa", "b", "Qz").kind == "one_side"
    assert idx.classify("a", "Qf", "b", "Qf").kind == "off_seam"
    assert idx.classify("a", "Qa", "c", "Qa").kind == "not_computed"
    assert _index(seam=(0.0, 0.0)).classify("a", "Qa", "b", "Qa").kind == "no_seam"
    ev = idx.classify("b", "Qo", "a", "Qy")
    assert (ev.share, ev.other_share, ev.edge_m) == (0.5, 0.97, 400)


def test_breaks_needs_long_edges_on_both_sides():
    # Mp on two ISGS quads: reaches the seam for 215 and 775 m, facing the
    # neighbouring formation each time: a mismatch between quads, not a new unit.
    idx = _index(
        matches=[
            ("Mp", "Mmv", 208, 1.0, 0.33, 215, 606),
            ("Mc", "Mp", 765, 0.66, 1.0, 1139, 775),
        ]
    )
    assert idx.classify("a", "Mp", "b", "Mp").kind == "weak"


def test_evaluate_labels():
    idx = _index(
        matches=[
            ("Qa", "Qa", 500, 0.95, 0.9, 520, 555),
            ("Qo", "Qy", 300, 1.0, 1.0, 300, 300),
            ("Qy", "Qo", 200, 0.97, 0.5, 205, 400),
        ]
    )
    labels = [
        {
            "d1": "a",
            "c1": "Qa",
            "d2": "b",
            "c2": "Qa",
            "label": "same_unit",
            "predicted": None,
        },
        {
            "d1": "a",
            "c1": "Qo",
            "d2": "b",
            "c2": "Qo",
            "label": "different_unit",
            "predicted": "same_unit",
        },
        {
            "d1": "a",
            "c1": "Qz",
            "d2": "b",
            "c2": "Qz",
            "label": "same_text",
            "predicted": "identical",
        },
    ]
    out = sm.evaluate_labels(idx, labels)
    assert out["crosstab"]["different_unit"] == {"breaks": 1}
    assert out["different_unit_confirmed_by_breaks"] == 1
    assert out["rules"] == {"tp": 1, "fp": 1, "fn": 1, "precision": 0.5, "recall": 0.5}
    assert out["rules_or_continues"]["recall"] == 1.0
    assert out["rules_and_not_breaks"]["precision"] == 1.0
    assert out["same_unit_links"]["rules_and_not_breaks"]["fp"] == 0


def test_read_labels_accepts_unit_pair_verdict_columns(tmp_path):
    p = tmp_path / "labels.csv"
    p.write_text(
        "dataset_id_a,unit_code_norm_a,dataset_id_b,unit_code_norm_b,verdict\n"
        "a,Qo,b,Qo,different_unit\na,Qa,b,Qa,\n"
    )
    assert sm.read_labels(p) == [
        {
            "d1": "a",
            "c1": "Qo",
            "d2": "b",
            "c2": "Qo",
            "label": "different_unit",
            "predicted": None,
            "publisher": None,
        }
    ]


def test_similarity_band():
    assert [sm.similarity_band(s) for s in (1.0, 0.85, 0.6, 0.4, 0.1)] == [
        "identical",
        ">=0.8",
        "0.5-0.8",
        "0.3-0.5",
        "<0.3",
    ]


def test_report_and_review_rows():
    idx = sm.SeamIndex()
    idx.add_pair(
        "a",
        "b",
        {
            "publisher": "P",
            "title_a": "A",
            "title_b": "B",
            "scale_a": 24000,
            "scale_b": 24000,
            "tolerance_m": 24.0,
            "offset_m": 30.0,
            "seam_length_a_m": 5000.0,
            "seam_length_b_m": 5000.0,
        },
    )
    idx.add_pair(
        "a",
        "c",
        {
            "publisher": "P",
            "tolerance_m": 24.0,
            "offset_m": 48.0,
            "seam_length_a_m": 40.0,
            "seam_length_b_m": 40.0,
        },
    )  # a corner: its offset isn't counted
    for ca, cb, shared, sa, sb in [
        ("Qa", "Qa", 2000, 0.98, 0.97),
        ("Qe", "Qel", 1500, 0.9, 0.85),  # a candidate mapping
        ("Qa", "Qt", 30, 0.02, 0.6),  # junction noise
        ("Kmp", "no data", 900, 0.8, 0.8),
    ]:  # a placeholder
        idx.add_match(
            {
                "dataset_a": "a",
                "code_a": ca,
                "dataset_b": "b",
                "code_b": cb,
                "shared_length_m": shared,
                "share_a": sa,
                "share_b": sb,
                "edge_a_m": 2000,
                "edge_b_m": 2000,
            }
        )
    rep = sm.report(idx)
    assert rep["total"] == {
        "pairs": 2,
        "meeting": 1,
        "offset_over_20m": 1,
        "same_code_rows": 1,
        "same_code_continues": 1,
        "different_code_candidates": 1,
    }
    rows = sm.review_rows(idx)
    assert [(r["code_a"], r["code_b"]) for r in rows] == [("Qe", "Qel")]
    assert rows[0]["publisher"] == "P" and rows[0]["same_fold"] is False


def test_load_index_from_csv_filters_publisher(tmp_path):
    rows = [
        sm.PairResult(
            sheet("a", A_BOX, publisher="Colorado Geological Survey"),
            sheet("b", B_BOX, publisher="Colorado Geological Survey"),
            sm.SeamResult(
                24.0,
                0.0,
                5000,
                5000,
                2,
                2,
                [sm.SeamMatch("Qa", "Qa", 5000, 1, 1, 5000, 5000)],
            ),
        ),
        sm.PairResult(
            sheet("c", A_BOX, publisher="Utah Geological Survey"),
            sheet("d", B_BOX, publisher="Utah Geological Survey"),
            sm.SeamResult(
                24.0,
                0.0,
                5000,
                5000,
                2,
                2,
                [sm.SeamMatch("Qb", "Qb", 5000, 1, 1, 5000, 5000)],
            ),
        ),
    ]
    out = sm.CsvOut(tmp_path / "s.csv")
    for r in rows:
        out.write(r)
    out.close()

    class Args:
        matches_csv = tmp_path / "s.csv"
        publisher = "%colorado%"

    idx = sm.load_index(Args, conn=None)
    assert set(idx.pairs) == {("a", "b"), ("b", "a")}
    assert [m["code_a"] for m in idx.matches] == ["Qa"]


def test_read_labels_takes_predictions_from_group_units_scored_out(tmp_path):
    labels, scored = tmp_path / "labels.csv", tmp_path / "scored.csv"
    labels.write_text(
        "pair_id,dataset_id_a,unit_code_norm_a,dataset_id_b,unit_code_norm_b,label\n"
        "p1,a,Qa,b,Qa,same_text\np2,a,Qo,b,Qo,different_unit\np3,a,Qt,b,Qt,same_unit\n"
    )
    scored.write_text(
        "pair_id,label,found,stratum,link,outcome,publisher\n"
        "p1,same_text,True,x,identical,same_variant,P\n"
        "p2,different_unit,True,x,,apart,P\n"
        "p3,same_unit,True,x,,same_group,P\n"
    )
    got = {r["c1"]: r["predicted"] for r in sm.read_labels(labels, scored)}
    assert got == {"Qa": "identical", "Qo": None, "Qt": "grouped"}
