"""borrow_descriptions.py (#224): which undescribed codes borrow a
neighboring sheet's description, and from which row.

The SQL (migration 030's views, the loaders) runs against Postgres, which
the suite doesn't have; it was checked against postgis/postgis:16-3.4.
"""

import pytest

from units import borrow_descriptions as bd
from units.borrow_descriptions import Borrow, Corpus, Row, Seam, Sheet


PUB = "Colorado Geological Survey"
A, B, C, D = "aaaa", "bbbb", "cccc", "dddd"


def sheet(ds, x0, scale="1:100,000", series=None):
    return Sheet(
        ds,
        PUB,
        title=f"sheet {ds}",
        series=series,
        map_scale=scale,
        bbox=(x0, 40.0, x0 + 1.0, 41.0),
    )


def row(ds, code, *, name=None, described=False, rank=1, rid=None):
    return Row(
        rid or f"{ds}:{code}",
        ds,
        code,
        name=name,
        described=described,
        source_rank=rank,
    )


def corpus(rows, codes, sheets=None, **kw):
    by: dict = {}
    for r in rows:
        by.setdefault(r.dataset_id, {})[r.unit_code_norm] = r
    sheets = sheets or {
        A: sheet(A, -108),
        B: sheet(B, -107),
        C: sheet(C, -106),
        D: sheet(D, -109, scale="1:24,000"),
    }
    c = Corpus(
        sheets,
        by,
        {ds: [(n, tuple(comp)) for n, *comp in cs] for ds, cs in codes.items()},
    )
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def grouped(c, groups, canonical=None):
    c.has_groups = True
    for gid, members in groups.items():
        for ds, code in members:
            c.member_of[(ds, code)] = gid
            c.members.setdefault(gid, []).append((ds, code))
        c.canonical[gid] = (canonical or {}).get(gid)
    return c


def seamed(c, seams):
    c.has_seams = True
    for s in seams:
        c.seams.setdefault((s.dataset_id, s.unit_code_norm), []).append(s)
    return c


# ------------------------------------------------------------------- gaps


def test_gaps_follow_feature_unit_match():
    c = corpus(
        [
            row(A, "Qal", described=True),
            row(A, "Qel", name="Loess"),
            row(A, "Qlgb", described=True),
            row(A, "Qlgb/Qafo", name="composite"),
        ],
        {A: [("Qal",), ("QAL",), ("Qel",), ("Qx",), ("Qlgb/Qafo", "Qlgb", "Qafo")]},
    )
    gaps = {g.unit_code_norm: g for g in bd.find_gaps(c, [A])}
    # QAL folds onto the described Qal; the composite takes its described part.
    assert set(gaps) == {"Qel", "Qx"}
    assert gaps["Qel"].own.name == "Loess" and gaps["Qel"].named
    assert gaps["Qx"].own is None and not gaps["Qx"].named


def test_a_row_with_neither_name_nor_full_name_is_unnamed():
    assert not row(A, "Qa", name="  ").named
    assert Row("x", A, "Qa", full_name="Alluvium").named


def test_a_name_that_is_only_the_code_is_no_name():
    # As #220 reads names (unit_grouping.name_keys): 'Zi' names nothing.
    assert not row(A, "Zi", name="Zi").named and not row(A, "Zi", name=" zi ").named
    assert row(A, "water", name="Water").named is False
    assert row(A, "water", name="Great Salt Lake").named


# ------------------------------------------------------------ group evidence


def test_group_borrows_the_canonical_row():
    c = grouped(
        corpus(
            [
                row(A, "Qel", name="Loess"),
                row(B, "Qel", described=True),
                row(C, "Qel", described=True),
            ],
            {A: [("Qel",)]},
        ),
        {7: [(A, "Qel"), (B, "Qel"), (C, "Qel")]},
        canonical={7: f"{C}:Qel"},
    )
    [g] = bd.find_gaps(c, [A])
    b = bd.choose(c, g)
    assert b == Borrow(A, "Qel", f"{C}:Qel", C, "Qel", C, "Qel", "group", None, 7)


def test_group_without_canonical_takes_nearest_same_scale_member():
    # D is closer to A than C is, but 1:24,000 against A's 1:100,000.
    c = grouped(
        corpus(
            [
                row(A, "Qel", name="Loess"),
                row(C, "Qel", described=True),
                row(D, "Qel", described=True),
                row(B, "Qel", name="Loess"),
            ],
            {A: [("Qel",)]},
        ),
        {7: [(A, "Qel"), (B, "Qel"), (C, "Qel"), (D, "Qel")]},
    )
    b = bd.choose(c, bd.find_gaps(c, [A])[0])
    assert (b.map_unit_id, b.evidence) == (f"{C}:Qel", "group")


def test_group_without_canonical_takes_the_member_it_joined_through():
    c = grouped(
        corpus(
            [
                row(A, "Qel", name="Loess"),
                row(C, "Qel", described=True),
                row(D, "Qel", described=True),
                row(B, "Qel", described=True),
            ],
            {A: [("Qel",)]},
        ),
        {7: [(A, "Qel"), (B, "Qel"), (C, "Qel"), (D, "Qel")]},
    )
    c.via[(A, "Qel")] = (D, "Qel")
    assert bd.choose(c, bd.find_gaps(c, [A])[0]).map_unit_id == f"{D}:Qel"
    c.via[(A, "Qel")] = (A, "nope")  # a via that isn't lendable falls through
    assert bd.choose(c, bd.find_gaps(c, [A])[0]).map_unit_id == f"{B}:Qel"


def test_group_canonical_without_text_is_skipped():
    c = grouped(
        corpus(
            [
                row(A, "Qel", name="Loess"),
                row(B, "Qel", name="Loess"),
                row(C, "Qel", described=True),
            ],
            {A: [("Qel",)]},
        ),
        {7: [(A, "Qel"), (B, "Qel"), (C, "Qel")]},
        canonical={7: f"{B}:Qel"},
    )
    assert bd.choose(c, bd.find_gaps(c, [A])[0]).map_unit_id == f"{C}:Qel"


def test_group_with_no_described_member_borrows_nothing():
    c = grouped(
        corpus(
            [row(A, "Qel", name="Loess"), row(B, "Qel", name="Loess")], {A: [("Qel",)]}
        ),
        {7: [(A, "Qel"), (B, "Qel")]},
    )
    assert bd.choose(c, bd.find_gaps(c, [A])[0]) is None


def test_named_code_outside_any_group_borrows_nothing_even_across_a_seam():
    # UGS Kc: Castlegate Sandstone here, Cedar Mountain Formation next door.
    # #220 kept them apart, so a seam can't join them either.
    c = seamed(
        grouped(
            corpus(
                [
                    row(A, "Kc", name="Castlegate Sandstone"),
                    row(B, "Kc", name="Cedar Mountain Formation", described=True),
                ],
                {A: [("Kc",)]},
            ),
            {},
        ),
        [Seam(A, "Kc", B, 5000, 0.9, 0.9)],
    )
    assert bd.choose(c, bd.find_gaps(c, [A])[0]) is None


def test_no_group_tables_means_no_group_evidence():
    c = corpus(
        [row(A, "Qel", name="Loess"), row(B, "Qel", described=True)], {A: [("Qel",)]}
    )
    c.member_of[(A, "Qel")] = 7
    c.members[7] = [(A, "Qel"), (B, "Qel")]
    assert bd.choose(c, bd.find_gaps(c, [A])[0]) is None


def test_wrong_verdict_moves_to_the_next_lender():
    c = grouped(
        corpus(
            [
                row(A, "Qel", name="Loess"),
                row(B, "Qel", described=True),
                row(C, "Qel", described=True),
            ],
            {A: [("Qel",)]},
        ),
        {7: [(A, "Qel"), (B, "Qel"), (C, "Qel")]},
        canonical={7: f"{B}:Qel"},
    )
    c.wrong = {(A, "Qel", B, "Qel")}
    assert bd.choose(c, bd.find_gaps(c, [A])[0]).map_unit_id == f"{C}:Qel"


# ------------------------------------------------------------- seam evidence


def test_unnamed_code_borrows_across_the_seam():
    c = seamed(
        corpus([row(B, "Qel", described=True)], {A: [("Qel",)]}),
        [Seam(A, "Qel", B, 2400.0, 0.8, 0.7)],
    )
    b = bd.choose(c, bd.find_gaps(c, [A])[0])
    assert b == Borrow(A, "Qel", f"{B}:Qel", B, "Qel", B, "Qel", "seam", 0.7, None)


def test_seam_needs_both_shares_and_some_length():
    for s in (
        Seam(A, "Qel", B, 2400.0, 0.8, 0.3),
        Seam(A, "Qel", B, 2400.0, 0.3, 0.8),
        Seam(A, "Qel", B, 40.0, 0.9, 0.9),
    ):
        c = seamed(corpus([row(B, "Qel", described=True)], {A: [("Qel",)]}), [s])
        assert bd.choose(c, bd.find_gaps(c, [A])[0]) is None
    c = seamed(
        corpus([row(B, "Qel", described=True)], {A: [("Qel",)]}),
        [Seam(A, "Qel", B, 2400.0, 0.8, 0.3)],
    )
    assert bd.choose(c, bd.find_gaps(c, [A])[0], min_share=0.25) is not None


def test_seam_to_an_undescribed_neighbor_borrows_nothing():
    c = seamed(
        corpus([row(B, "Qel")], {A: [("Qel",)]}), [Seam(A, "Qel", B, 2400.0, 0.9, 0.9)]
    )
    assert bd.choose(c, bd.find_gaps(c, [A])[0]) is None


def test_seam_picks_the_largest_shares_and_serves_the_neighbors_group_canonical():
    c = seamed(
        grouped(
            corpus(
                [
                    row(B, "Qel", described=True),
                    row(C, "Qel", described=True),
                    row(D, "Qel", described=True),
                ],
                {A: [("Qel",)]},
            ),
            {9: [(C, "Qel"), (D, "Qel")]},
            canonical={9: f"{D}:Qel"},
        ),
        [Seam(A, "Qel", B, 9000.0, 0.6, 0.6), Seam(A, "Qel", C, 1000.0, 0.9, 0.8)],
    )
    b = bd.choose(c, bd.find_gaps(c, [A])[0])
    assert (b.map_unit_id, b.donor_dataset_id, b.evidence, b.score, b.group_id) == (
        f"{D}:Qel",
        C,
        "seam",
        0.8,
        9,
    )


def test_unnamed_row_can_use_the_seam():
    c = seamed(
        corpus([row(A, "Qel"), row(B, "Qel", described=True)], {A: [("Qel",)]}),
        [Seam(A, "Qel", B, 2400.0, 0.9, 0.9)],
    )
    assert bd.choose(c, bd.find_gaps(c, [A])[0]).evidence == "seam"


def test_group_evidence_goes_before_the_seam():
    c = seamed(
        grouped(
            corpus(
                [
                    row(A, "Qel"),
                    row(B, "Qel", described=True),
                    row(C, "Qel", described=True),
                ],
                {A: [("Qel",)]},
            ),
            {7: [(A, "Qel"), (C, "Qel")]},
        ),
        [Seam(A, "Qel", B, 2400.0, 0.9, 0.9)],
    )
    assert bd.choose(c, bd.find_gaps(c, [A])[0]).evidence == "group"


# ----------------------------------------------------------------- report


def test_summarize_counts_native_and_borrowed_apart():
    c = seamed(
        corpus(
            [row(A, "Qal", described=True), row(B, "Qel", described=True)],
            {A: [("Qal",), ("Qel",), ("Qx",)], B: [("Qel",)]},
        ),
        [Seam(A, "Qel", B, 2400.0, 0.9, 0.9)],
    )
    gaps, borrows = bd.decide(c, [A, B])
    line = bd.summarize(PUB, c, gaps, borrows)
    assert line["codes_in_features"] == 4 and line["codes_with_description"] == 2
    assert line["gaps"] == 2 and line["gaps_with_neighbor_text"] == 1
    assert line["codes_described_via_group"] == 1 and line["via_seam"] == 1
    assert (
        line["description_rate"] == 0.5 and line["description_rate_with_groups"] == 0.75
    )
    assert bd.summarize(PUB, c, gaps, borrows, scope=[B])["codes_in_features"] == 1
    t = bd.total([line, line])
    assert t["codes_in_features"] == 8 and t["description_rate_with_groups"] == 0.75


def test_neighbors_uses_219s_tolerance():
    assert bd.neighbors(sheet(A, -108), sheet(B, -106.995))
    assert not bd.neighbors(sheet(A, -108), sheet(B, -106.98))


@pytest.mark.parametrize(
    "series, title, label",
    [
        (
            "Open-File Report 22-15D",
            "OF-22-15D Digital Compilation",
            "Open-File Report 22-15D",
        ),
        ("Open-File Report 669DM [43 p., 2 pl]", "Tooele", "Open-File Report 669DM"),
        (None, "Geologic map of X", "Geologic map of X"),
        (None, None, "an untitled map"),
    ],
)
def test_sheet_label(series, title, label):
    assert bd.sheet_label(series, title) == label


# ------------------------------------------------------- sample, evaluate


def test_stratified_sample_sees_every_stratum_and_is_deterministic():
    def gaps(evidence, publisher, n):
        return [
            {
                "evidence": evidence,
                "publisher": publisher,
                "dataset_id": f"{publisher}-{evidence}-{i // 4}",
                "unit_code_norm": f"Q{i % 4}",
            }
            for i in range(n)
        ]

    rows = (
        gaps("seam", "AZGS", 80) + gaps("group", "AZGS", 15) + gaps("group", "CGS", 5)
    )
    s = bd.stratified_sample(rows, 20)
    assert len(s) == 20 and s == bd.stratified_sample(rows, 20)
    # The same rows whatever order they come in (the database or a CSV).
    assert sorted(map(str, s)) == sorted(
        map(str, bd.stratified_sample(list(reversed(rows)), 20))
    )
    strata = {(r["evidence"], r["publisher"]) for r in s}
    assert strata == {("seam", "AZGS"), ("group", "AZGS"), ("group", "CGS")}
    assert sum(r["evidence"] == "seam" for r in s) > 10
    assert len(bd.stratified_sample(rows[:3], 20)) == 3
    # Fewer places than strata: one each from the largest.
    s = bd.stratified_sample(rows, 2)
    assert [(r["evidence"], r["publisher"]) for r in s] == [
        ("group", "AZGS"),
        ("seam", "AZGS"),
    ]


def test_evaluate_reports_precision_by_evidence_and_publisher():
    rows = [{"evidence": "group", "publisher": "CGS", "verdict": "right"}] * 19 + [
        {"evidence": "seam", "publisher": "AZGS", "verdict": "wrong"},
        {"evidence": "seam", "publisher": "AZGS", "verdict": " Right "},
        {"evidence": "seam", "publisher": "AZGS", "verdict": ""},
    ]
    out = {(r["by"], r["value"]): r for r in bd.evaluate(rows)}
    assert out[("all", "all")]["reviewed"] == 21
    assert out[("all", "all")]["precision"] == round(20 / 21, 4)
    assert out[("evidence", "seam")]["precision"] == 0.5
    assert out[("publisher", "CGS")]["precision"] == 1.0


def test_apply_review_reads_a_file_saved_with_a_byte_order_mark(tmp_path, monkeypatch):
    # Excel saves "CSV UTF-8" with one. Read as plain text it became part of
    # the first column's name, and r["dataset_id"] was a KeyError.
    import argparse
    import contextlib

    path = tmp_path / "reviewed.csv"
    row = dict.fromkeys(bd.REVIEW_COLUMNS, "")
    row.update(
        dataset_id="d1",
        unit_code_norm="Qal",
        lender_dataset_id="d2",
        lender_unit_code_norm="Qa",
        verdict="Right",
    )
    bd.write_rows(path, [row, {**row, "verdict": ""}], bd.REVIEW_COLUMNS)
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    assert bd.REVIEW_COLUMNS[0] == "dataset_id"

    calls = []

    class Engine:
        @contextlib.contextmanager
        def begin(self):
            yield self

        def execute(self, sql, params):
            calls.append(params)

    monkeypatch.setattr(bd.connect, "engine", Engine)
    bd.cmd_apply_review(argparse.Namespace(csv=str(path)))
    assert len(calls) == 1
    assert (calls[0]["dataset_id"], calls[0]["verdict"]) == ("d1", "right")
