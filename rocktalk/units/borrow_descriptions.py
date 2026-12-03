"""Describe undescribed codes from the same unit on a neighboring sheet (#224).

About 14,000 feature codes have no description on their own sheet. For
about 2,000, a neighboring sheet from the same publisher describes a unit
with the same code. The code alone doesn't make it the same unit (#219):
AZGS reuses ``Qo`` and ``Qy2`` for different units on neighboring maps, and
UGS ``Kc`` is the Castlegate Sandstone on one 1:100k sheet and the Cedar
Mountain Formation on the next. So a code borrows only on evidence:

``group``
    The sheet has a row for the code, with a name but no text, and that
    row is in a unit group (#220, ``unit_group_member``). Groups take an
    undescribed row only when its name agrees with a member's, so the group
    is the name evidence. The code borrows the group's canonical row (#221,
    ``unit_group.canonical_map_unit_id``) when it has text, else the member
    its row joined the group through (``via_dataset_id``), else the group's
    described member nearest the sheet: the same scale first, then the
    closest sheet, then the most trusted source.
``seam``
    The code has no name on its sheet: no row at all, or a row whose name
    and full name are blank or only the code (``Zi``), as #220 reads names. Its polygons continue across the shared edge into
    the same code on a touching sheet (#223, ``seam_match_directed``), and
    that occurrence has text. Both sides' shares of the seam edge must be at
    least ``--min-share``. The code borrows that occurrence's group's
    canonical row when it has text, else the occurrence's own row.

A named code that isn't in a group borrows nothing: the names disagreed, or
#220 hasn't run for the publisher. Group evidence goes first, then the
seam with the largest shares.

Nothing is copied. ``unit_description_borrow`` (migration 030) points each
borrowing code at the map_unit row whose text is served, and the
``feature_unit_match`` view serves it only while the code has no text of its
own. ``unit_join_coverage`` keeps ``description_rate`` native and counts
borrowed codes in ``codes_described_via_group`` and
``description_rate_with_groups``.

A gap is decided by ``feature_unit_match``'s rules (``unit_coverage.match_code``):
a code whose best match, exact, folded or through a composite's part, has no
description. ``unit_description_borrow`` is keyed like ``feature_unit_codes``,
on the feature code's ``unit_code_norm``.

Rerun, scoped to the publisher, after ``group_units.py`` (#220), the seam
match (#223), a re-ingest, new PDF rows or a harmonize pass. A run replaces
the scope's rows. Without #220's or #223's tables, that evidence is off and
the run says so.

Run:
    uv run python rocktalk/units/borrow_descriptions.py run --publisher "Colorado Geological Survey" --dry-run --csv /tmp/borrow.csv
    uv run python rocktalk/units/borrow_descriptions.py run --publisher "Colorado Geological Survey"
    uv run python rocktalk/units/borrow_descriptions.py run --dataset-id <uuid>
    uv run python rocktalk/units/borrow_descriptions.py run --all
    uv run python rocktalk/units/borrow_descriptions.py report [--publisher ...]
    uv run python rocktalk/units/borrow_descriptions.py sample --n 100 --out review/borrow_sample.csv [--from /tmp/borrow.csv]
    uv run python rocktalk/units/borrow_descriptions.py evaluate review/borrow_sample.csv
    uv run python rocktalk/units/borrow_descriptions.py apply-review review/borrow_sample.csv

``sample`` draws borrowed descriptions for a hand check, stratified by
evidence and publisher; a reviewer fills ``verdict`` with ``right`` (it
describes the sheet's unit) or ``wrong``. ``evaluate`` reports precision
(#224 asks for at least 95% right over 100). ``apply-review`` stores the
verdicts in ``unit_description_borrow_verdict``; a run never borrows a pair
called wrong. A wrong group borrow usually means a wrong group: split it in
#220's review too.
"""

from __future__ import annotations

import argparse
import csv
import logging
import math
import os
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

if __package__ in (
    None,
    "",
):  # run as rocktalk/units/borrow_descriptions.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.catalog import scale_denominator, sheet_label
from units.unit_coverage import match_code
from units.unit_codes import fold_unit_code

log = logging.getLogger("borrow_descriptions")

METHOD_VERSION = 1
# #219's neighbor test: bboxes within this many degrees of each other.
NEIGHBOR_TOLERANCE_DEG = 0.01
# Seam evidence: the smallest share of each side's seam edge that must face
# the same code across the seam (#223's share and other_share), and the
# least shared length. Starting points, to set from the hand-checked sample.
MIN_SHARE = 0.5
MIN_SHARED_LENGTH_M = 100.0
DESCRIPTION_PREVIEW = 800

REVIEW_COLUMNS = (
    "dataset_id",
    "unit_code_norm",
    "sheet",
    "sheet_scale",
    "own_name",
    "own_age",
    "evidence",
    "score",
    "lender_dataset_id",
    "lender_unit_code_norm",
    "lender_sheet",
    "lender_scale",
    "lender_name",
    "lender_age",
    "lender_description",
    "donor_dataset_id",
    "donor_unit_code_norm",
    "group_id",
    "publisher",
    "verdict",
    "note",
)


# ------------------------------------------------------------ the inputs


@dataclass(frozen=True)
class Sheet:
    """An ingested dataset."""

    id: str
    publisher: str
    title: str | None = None
    series: str | None = None
    map_scale: str | None = None
    bbox: tuple[float, float, float, float] | None = None

    @property
    def scale(self) -> int | None:
        return scale_denominator(self.map_scale, self.title)

    @property
    def label(self) -> str:
        return sheet_label(self.series, self.title)


@dataclass(frozen=True)
class Row:
    """A map_unit_best row: the best row of one (dataset, unit)."""

    id: str
    dataset_id: str
    unit_code_norm: str
    name: str | None = None
    full_name: str | None = None
    described: bool = False
    source_rank: int = 99

    @property
    def named(self) -> bool:
        """Whether the row names its unit. A name that is only the code
        (``Zi``, ``Tb``) is no name, as in #220's unit_grouping.name_keys."""
        code = "".join(self.unit_code_norm.split()).lower()
        return any(
            (v := "".join((n or "").split()).lower()) and v != code
            for n in (self.name, self.full_name)
        )


@dataclass(frozen=True)
class Seam:
    """A seam_match_directed row (#223) whose two codes are the same."""

    dataset_id: str
    unit_code_norm: str
    other_dataset_id: str
    shared_length_m: float
    share: float
    other_share: float


@dataclass(frozen=True)
class Gap:
    """A feature code whose best match has no description."""

    dataset_id: str
    unit_code_norm: str  # feature_unit_codes.unit_code_norm
    own: Row | None = None  # its best (undescribed) match, if any

    @property
    def named(self) -> bool:
        return self.own is not None and self.own.named


@dataclass(frozen=True)
class Borrow:
    """One unit_description_borrow row."""

    dataset_id: str
    unit_code_norm: str
    map_unit_id: str  # the lender: the row whose text is served
    lender_dataset_id: str
    lender_unit_code_norm: str
    donor_dataset_id: str  # the occurrence that links them
    donor_unit_code_norm: str
    evidence: str  # 'group' | 'seam'
    score: float | None = None
    group_id: int | None = None


@dataclass
class Corpus:
    """What a run reads for one publisher."""

    sheets: dict[str, Sheet]
    rows: dict[str, dict[str, Row]]  # dataset -> unit_code_norm -> row
    feature_codes: dict[
        str, list[tuple[str, tuple[str, ...]]]
    ]  # dataset -> (norm, components)
    member_of: dict[tuple[str, str], int] = field(
        default_factory=dict
    )  # (dataset, norm) -> group
    members: dict[int, list[tuple[str, str]]] = field(default_factory=dict)
    canonical: dict[int, str | None] = field(
        default_factory=dict
    )  # group -> map_unit id
    via: dict[tuple[str, str], tuple[str, str]] = field(
        default_factory=dict
    )  # member -> joined via
    seams: dict[tuple[str, str], list[Seam]] = field(default_factory=dict)
    wrong: set[tuple[str, str, str, str]] = field(default_factory=set)
    has_groups: bool = False
    has_seams: bool = False

    def __post_init__(self):
        self.rows_by_id = {r.id: r for by in self.rows.values() for r in by.values()}
        self._fold: dict[str, dict[str, list[dict]]] = {}

    def native_match(
        self, dataset_id: str, norm: str, components: Sequence[str] = ()
    ) -> Row | None:
        """The code's best row on its own sheet, by feature_unit_match's
        rules (unit_coverage.match_code), or None if nothing matches."""
        best = self._best(dataset_id)
        _, u = match_code(norm, components, best, self._by_fold(dataset_id))
        return u["row"] if u else None

    def _best(self, dataset_id: str) -> dict[str, dict]:
        # match_code reads description and paragraph_style; `described` is
        # already the view's test, done in SQL.
        return {
            n: {"row": r, "description": "x" if r.described else ""}
            for n, r in self.rows.get(dataset_id, {}).items()
        }

    def _by_fold(self, dataset_id: str) -> dict[str, list[dict]]:
        if dataset_id not in self._fold:
            by: dict[str, list[dict]] = defaultdict(list)
            for n, u in self._best(dataset_id).items():
                by[fold_unit_code(n)].append(u)
            self._fold[dataset_id] = by
        return self._fold[dataset_id]


# ------------------------------------------------------------ the decision


def find_gaps(corpus: Corpus, dataset_ids: Iterable[str]) -> list[Gap]:
    """Each distinct feature code of these datasets whose best match has no
    description, with that match (a name-only row) when there is one."""
    gaps = []
    for ds in dataset_ids:
        seen = set()
        for norm, components in corpus.feature_codes.get(ds, []):
            if norm in seen:
                continue
            seen.add(norm)
            own = corpus.native_match(ds, norm, components)
            if own is None or not own.described:
                gaps.append(Gap(ds, norm, own))
    return gaps


def _center(s: Sheet | None) -> tuple[float, float] | None:
    if s is None or s.bbox is None:
        return None
    return ((s.bbox[0] + s.bbox[2]) / 2, (s.bbox[1] + s.bbox[3]) / 2)


def _distance(a: Sheet | None, b: Sheet | None) -> float:
    ca, cb = _center(a), _center(b)
    if ca is None or cb is None:
        return math.inf
    return math.hypot(ca[0] - cb[0], ca[1] - cb[1])


def neighbors(a: Sheet, b: Sheet, tol: float = NEIGHBOR_TOLERANCE_DEG) -> bool:
    """#219's test: bboxes within ``tol`` degrees of each other."""
    if a.bbox is None or b.bbox is None:
        return False
    return (
        b.bbox[0] <= a.bbox[2] + tol
        and b.bbox[2] >= a.bbox[0] - tol
        and b.bbox[1] <= a.bbox[3] + tol
        and b.bbox[3] >= a.bbox[1] - tol
    )


def _lendable(corpus: Corpus, gap: Gap, row: Row | None) -> bool:
    return (
        row is not None
        and row.described
        and row.dataset_id != gap.dataset_id
        and (gap.dataset_id, gap.unit_code_norm, row.dataset_id, row.unit_code_norm)
        not in corpus.wrong
    )


def _group_lenders(corpus: Corpus, gap: Gap, group_id: int) -> list[Row]:
    """A group's rows a gap may borrow, best first: the canonical row, the
    member the gap joined through, then the described members by scale,
    distance and source."""
    out = []
    canonical = corpus.rows_by_id.get(corpus.canonical.get(group_id) or "")
    if _lendable(corpus, gap, canonical):
        out.append(canonical)
    if gap.own is not None:  # the member the gap's row joined the group through
        ds, norm = corpus.via.get(
            (gap.dataset_id, gap.own.unit_code_norm), (None, None)
        )
        via = corpus.rows.get(ds or "", {}).get(norm or "")
        if via is not None and via not in out and _lendable(corpus, gap, via):
            out.append(via)
    sheet = corpus.sheets.get(gap.dataset_id)
    members = [
        corpus.rows.get(ds, {}).get(norm)
        for ds, norm in corpus.members.get(group_id, [])
    ]
    members = [r for r in members if _lendable(corpus, gap, r) and r not in out]

    def scale(ds: str) -> int | None:
        other = corpus.sheets.get(ds)
        return other.scale if other else None

    members.sort(
        key=lambda r: (
            sheet is None or scale(r.dataset_id) != sheet.scale,
            _distance(sheet, corpus.sheets.get(r.dataset_id)),
            r.source_rank,
            r.dataset_id,
        )
    )
    return out + members


def choose(
    corpus: Corpus,
    gap: Gap,
    *,
    min_share: float = MIN_SHARE,
    min_length_m: float = MIN_SHARED_LENGTH_M,
) -> Borrow | None:
    """The description a gap borrows, or None (see the module docstring)."""
    if gap.own is not None and corpus.has_groups:
        group_id = corpus.member_of.get((gap.dataset_id, gap.own.unit_code_norm))
        if group_id is not None:
            for r in _group_lenders(corpus, gap, group_id):
                return Borrow(
                    gap.dataset_id,
                    gap.unit_code_norm,
                    r.id,
                    r.dataset_id,
                    r.unit_code_norm,
                    r.dataset_id,
                    r.unit_code_norm,
                    "group",
                    None,
                    group_id,
                )
    if gap.named or not corpus.has_seams:
        return None
    seams = [
        s
        for s in corpus.seams.get((gap.dataset_id, gap.unit_code_norm), [])
        if s.share >= min_share
        and s.other_share >= min_share
        and s.shared_length_m >= min_length_m
    ]
    seams.sort(
        key=lambda s: (
            -min(s.share, s.other_share),
            -s.shared_length_m,
            s.other_dataset_id,
        )
    )
    for s in seams:
        donor = corpus.native_match(s.other_dataset_id, gap.unit_code_norm)
        if donor is None or not donor.described:
            continue
        group_id = corpus.member_of.get((donor.dataset_id, donor.unit_code_norm))
        lender = None
        if group_id is not None:
            canonical = corpus.rows_by_id.get(corpus.canonical.get(group_id) or "")
            if _lendable(corpus, gap, canonical):
                lender = canonical
        if lender is None:
            if not _lendable(corpus, gap, donor):
                continue
            lender = donor
        return Borrow(
            gap.dataset_id,
            gap.unit_code_norm,
            lender.id,
            lender.dataset_id,
            lender.unit_code_norm,
            donor.dataset_id,
            donor.unit_code_norm,
            "seam",
            round(min(s.share, s.other_share), 4),
            group_id,
        )
    return None


def decide(
    corpus: Corpus, dataset_ids: Iterable[str], **kw
) -> tuple[list[Gap], list[Borrow]]:
    gaps = find_gaps(corpus, dataset_ids)
    borrows = [b for b in (choose(corpus, g, **kw) for g in gaps) if b is not None]
    return gaps, borrows


def has_neighbor_text(
    corpus: Corpus, gap: Gap, described_at: Mapping[str, list[str]]
) -> bool:
    """Whether a neighboring sheet describes a unit with the gap's code: the
    candidates #219 counted (1,939 on 2026-11-23)."""
    sheet = corpus.sheets.get(gap.dataset_id)
    if sheet is None:
        return False
    return any(
        ds != gap.dataset_id and neighbors(sheet, corpus.sheets[ds])
        for ds in described_at.get(gap.unit_code_norm, [])
    )


# --------------------------------------------------------------- the report

REPORT_COLUMNS = (
    "publisher",
    "datasets",
    "codes_in_features",
    "codes_with_description",
    "gaps",
    "gaps_with_neighbor_text",
    "unnamed_gaps",
    "codes_described_via_group",
    "via_group",
    "via_seam",
    "description_rate",
    "description_rate_with_groups",
)


def summarize(
    publisher: str,
    corpus: Corpus,
    gaps: Sequence[Gap],
    borrows: Sequence[Borrow],
    scope: Iterable[str] | None = None,
) -> dict:
    """One publisher's line of the report: native coverage, as
    unit_join_coverage counts it, and what borrowing adds. ``scope``, the
    datasets counted, defaults to all of the publisher's."""
    scope = list(corpus.sheets if scope is None else scope)
    codes = sum(len({n for n, _ in corpus.feature_codes.get(ds, [])}) for ds in scope)
    described_at: dict[str, list[str]] = defaultdict(list)
    for ds, by in corpus.rows.items():
        for norm, r in by.items():
            if r.described:
                described_at[norm].append(ds)
    gap_keys = {(g.dataset_id, g.unit_code_norm) for g in gaps}
    borrowed = [b for b in borrows if (b.dataset_id, b.unit_code_norm) in gap_keys]
    by_evidence = Counter(b.evidence for b in borrowed)
    native = codes - len(gaps)
    return {
        "publisher": publisher,
        "datasets": sum(1 for ds in scope if corpus.feature_codes.get(ds)),
        "codes_in_features": codes,
        "codes_with_description": native,
        "gaps": len(gaps),
        "gaps_with_neighbor_text": sum(
            has_neighbor_text(corpus, g, described_at) for g in gaps
        ),
        "unnamed_gaps": sum(not g.named for g in gaps),
        "codes_described_via_group": len(borrowed),
        "via_group": by_evidence.get("group", 0),
        "via_seam": by_evidence.get("seam", 0),
        "description_rate": round(native / codes, 4) if codes else None,
        "description_rate_with_groups": round((native + len(borrowed)) / codes, 4)
        if codes
        else None,
    }


def total(lines: Sequence[Mapping]) -> dict:
    out: dict = {"publisher": "TOTAL"}
    for k in REPORT_COLUMNS[1:-2]:
        out[k] = sum(line[k] for line in lines)
    codes = out["codes_in_features"]
    out["description_rate"] = (
        round(out["codes_with_description"] / codes, 4) if codes else None
    )
    out["description_rate_with_groups"] = (
        round(
            (out["codes_with_description"] + out["codes_described_via_group"]) / codes,
            4,
        )
        if codes
        else None
    )
    return out


def print_table(lines: Sequence[Mapping], out=sys.stdout) -> None:
    w = csv.DictWriter(
        out, fieldnames=REPORT_COLUMNS, delimiter="\t", extrasaction="ignore"
    )
    w.writeheader()
    for line in lines:
        w.writerow(line)


# ---------------------------------------------------------- sample, evaluate


def stratified_sample(
    rows: Sequence[Mapping], n: int, seed: int = 224
) -> list[Mapping]:
    """``n`` rows, spread over (evidence, publisher) strata: one from each
    stratum first, so small publishers are seen, then the rest in
    proportion to stratum size. Deterministic for a seed."""
    rng = random.Random(seed)
    strata: dict[tuple, list[Mapping]] = defaultdict(list)
    for r in rows:
        strata[(r["evidence"], r["publisher"])].append(r)
    for rs in strata.values():
        rng.shuffle(rs)
    keys = sorted(strata)
    take = {k: 0 for k in keys}
    left = min(n, len(rows))
    for k in sorted(keys, key=lambda k: -len(strata[k])):
        if left == 0:
            break
        take[k] += 1
        left -= 1
    while left > 0:
        k = max(keys, key=lambda k: (len(strata[k]) - take[k]) / len(strata[k]))
        if take[k] >= len(strata[k]):
            break
        take[k] += 1
        left -= 1
    return [r for k in keys for r in strata[k][: take[k]]]


def evaluate(rows: Iterable[Mapping]) -> list[dict]:
    """Precision of reviewed rows (verdict right / wrong), overall and by
    evidence and by publisher. Rows with no verdict are left out."""
    tallies: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for r in rows:
        v = (r.get("verdict") or "").strip().lower()
        if v not in ("right", "wrong"):
            continue
        for key in (
            ("all", "all"),
            ("evidence", r["evidence"]),
            ("publisher", r["publisher"]),
        ):
            tallies[key][v] += 1
    out = []
    for (kind, value), c in sorted(
        tallies.items(), key=lambda kv: (kv[0][0] != "all", kv[0])
    ):
        n = c["right"] + c["wrong"]
        out.append(
            {
                "by": kind,
                "value": value,
                "reviewed": n,
                "right": c["right"],
                "wrong": c["wrong"],
                "precision": round(c["right"] / n, 4) if n else None,
            }
        )
    return out


# ---------------------------------------------------------------- database

SHEETS_SQL = """
SELECT id::text AS id, publisher, title, series, map_scale,
       bbox_minx, bbox_miny, bbox_maxx, bbox_maxy
  FROM dataset
 WHERE status = 'ingested' AND publisher = :publisher
"""
# map_unit_best's described test is feature_unit_match's has_description,
# with octet_length() for btrim() (the writers strip text; migration 018).
ROWS_SQL = """
SELECT id::text AS id, dataset_id::text AS dataset_id, unit_code_norm, name, full_name,
       (coalesce(octet_length(description), 0) > 0
        AND coalesce(paragraph_style, '') NOT ILIKE 'heading%') AS described,
       map_unit_source_rank(description_source) AS source_rank
  FROM map_unit_best
 WHERE dataset_id = ANY(CAST(:ids AS uuid[]))
"""
FEATURE_CODES_SQL = """
SELECT dataset_id::text AS dataset_id, unit_code_norm, components
  FROM feature_unit_codes
 WHERE dataset_id = ANY(CAST(:ids AS uuid[]))
 ORDER BY dataset_id, unit_code_raw
"""
GROUPS_SQL = """
SELECT m.group_id, m.dataset_id::text AS dataset_id, m.unit_code_norm,
       m.via_dataset_id::text AS via_dataset_id, m.via_unit_code_norm,
       g.canonical_map_unit_id::text AS canonical
  FROM unit_group_member m
  JOIN unit_group g ON g.id = m.group_id
 WHERE m.dataset_id = ANY(CAST(:ids AS uuid[]))
"""
SEAMS_SQL = """
SELECT dataset_id::text AS dataset_id, unit_code_norm, other_dataset_id::text AS other_dataset_id,
       shared_length_m, share, other_share
  FROM seam_match_directed
 WHERE dataset_id = ANY(CAST(:ids AS uuid[]))
   AND unit_code_norm = other_unit_code_norm
"""
WRONG_SQL = """
SELECT dataset_id::text, unit_code_norm, lender_dataset_id::text, lender_unit_code_norm
  FROM unit_description_borrow_verdict
 WHERE verdict = 'wrong' AND dataset_id = ANY(CAST(:ids AS uuid[]))
"""
STORED_SQL = """
SELECT dataset_id::text AS dataset_id, unit_code_norm, map_unit_id::text AS map_unit_id,
       donor_dataset_id::text AS donor_dataset_id, donor_unit_code_norm, evidence, score, group_id
  FROM unit_description_borrow
 WHERE dataset_id = ANY(CAST(:ids AS uuid[]))
"""
LENDER_SQL = """
SELECT id::text AS id, dataset_id::text AS dataset_id, unit_code_norm, name, full_name, age_text,
       left(description, :preview) AS description
  FROM map_unit
 WHERE id = ANY(CAST(:ids AS uuid[]))
"""
OWN_SQL = """
SELECT id::text AS id, age_text FROM map_unit WHERE id = ANY(CAST(:ids AS uuid[]))
"""


def _engine():
    from dotenv import load_dotenv
    from sqlalchemy import create_engine

    load_dotenv()
    conn = os.getenv("CONNECTION_STRING")
    if not conn:
        raise SystemExit("CONNECTION_STRING env var is required")
    return create_engine(conn)


def _exists(conn, name: str) -> bool:
    from sqlalchemy import text

    return conn.execute(
        text("SELECT to_regclass(:n) IS NOT NULL"), {"n": name}
    ).scalar()


def load_corpus(conn, publisher: str) -> Corpus:
    """Everything a run reads for one publisher. Lenders are always the
    same publisher's: groups (#220) and seams (#223) never cross one."""
    from sqlalchemy import text

    sheets = {}
    for r in conn.execute(text(SHEETS_SQL), {"publisher": publisher}).mappings():
        bbox = (r["bbox_minx"], r["bbox_miny"], r["bbox_maxx"], r["bbox_maxy"])
        sheets[r["id"]] = Sheet(
            r["id"],
            publisher,
            r["title"],
            r["series"],
            r["map_scale"],
            None if None in bbox else bbox,
        )
    p = {"ids": sorted(sheets)}
    rows: dict[str, dict[str, Row]] = defaultdict(dict)
    for r in conn.execute(text(ROWS_SQL), p).mappings():
        rows[r["dataset_id"]][r["unit_code_norm"]] = Row(
            r["id"],
            r["dataset_id"],
            r["unit_code_norm"],
            r["name"],
            r["full_name"],
            bool(r["described"]),
            r["source_rank"] if r["source_rank"] is not None else 99,
        )
    codes: dict[str, list] = defaultdict(list)
    for r in conn.execute(text(FEATURE_CODES_SQL), p).mappings():
        codes[r["dataset_id"]].append(
            (r["unit_code_norm"], tuple(r["components"] or ()))
        )
    corpus = Corpus(sheets, dict(rows), dict(codes))

    corpus.has_groups = _exists(conn, "unit_group_member") and _exists(
        conn, "unit_group"
    )
    if corpus.has_groups:
        for r in conn.execute(text(GROUPS_SQL), p).mappings():
            corpus.member_of[(r["dataset_id"], r["unit_code_norm"])] = r["group_id"]
            corpus.members.setdefault(r["group_id"], []).append(
                (r["dataset_id"], r["unit_code_norm"])
            )
            corpus.canonical[r["group_id"]] = r["canonical"]
            if r["via_dataset_id"]:
                corpus.via[(r["dataset_id"], r["unit_code_norm"])] = (
                    r["via_dataset_id"],
                    r["via_unit_code_norm"],
                )
    corpus.has_seams = _exists(conn, "seam_match_directed")
    if corpus.has_seams:
        for r in conn.execute(text(SEAMS_SQL), p).mappings():
            corpus.seams.setdefault((r["dataset_id"], r["unit_code_norm"]), []).append(
                Seam(
                    r["dataset_id"],
                    r["unit_code_norm"],
                    r["other_dataset_id"],
                    float(r["shared_length_m"] or 0),
                    float(r["share"] or 0),
                    float(r["other_share"] or 0),
                )
            )
    if _exists(conn, "unit_description_borrow_verdict"):
        corpus.wrong = {tuple(r) for r in conn.execute(text(WRONG_SQL), p)}
    return corpus


def publishers_for(conn, args) -> list[str]:
    from sqlalchemy import text

    if args.publisher:
        return [args.publisher]
    if args.dataset_id:
        rows = conn.execute(
            text(
                "SELECT DISTINCT publisher FROM dataset WHERE id = ANY(CAST(:ids AS uuid[])) "
                "AND status = 'ingested' AND publisher IS NOT NULL"
            ),
            {"ids": args.dataset_id},
        )
        return sorted(r[0] for r in rows)
    return sorted(
        r[0]
        for r in conn.execute(
            text(
                "SELECT DISTINCT publisher FROM dataset WHERE status = 'ingested' "
                "AND publisher IS NOT NULL AND EXISTS (SELECT 1 FROM feature_unit_codes f "
                "WHERE f.dataset_id = dataset.id)"
            )
        )
    )


def write_borrows(conn, dataset_ids: Sequence[str], borrows: Sequence[Borrow]) -> None:
    """Replace these datasets' rows with ``borrows``."""
    from sqlalchemy import text

    conn.execute(text("SET LOCAL lock_timeout = '10s'"))
    conn.execute(
        text(
            "DELETE FROM unit_description_borrow "
            "WHERE dataset_id = ANY(CAST(:ids AS uuid[]))"
        ),
        {"ids": list(dataset_ids)},
    )
    if borrows:
        conn.execute(
            text("""
            INSERT INTO unit_description_borrow (
                dataset_id, unit_code_norm, map_unit_id, donor_dataset_id,
                donor_unit_code_norm, evidence, score, group_id, method_version)
            VALUES (CAST(:dataset_id AS uuid), :unit_code_norm, CAST(:map_unit_id AS uuid),
                    CAST(:donor_dataset_id AS uuid), :donor_unit_code_norm, :evidence,
                    :score, :group_id, :method_version)
        """),
            [{**asdict(b), "method_version": METHOD_VERSION} for b in borrows],
        )


def review_rows(
    conn, corpus: Corpus, gaps: Sequence[Gap], borrows: Sequence[Borrow]
) -> list[dict]:
    """``REVIEW_COLUMNS`` rows for these borrows: the sheet's own name, if
    it has one, beside the lender's name and text."""
    from sqlalchemy import text

    own = {(g.dataset_id, g.unit_code_norm): g.own for g in gaps}
    lenders = {
        r["id"]: r
        for r in conn.execute(
            text(LENDER_SQL),
            {
                "ids": sorted({b.map_unit_id for b in borrows}),
                "preview": DESCRIPTION_PREVIEW,
            },
        ).mappings()
    }
    own_ids = sorted({o.id for o in own.values() if o is not None})
    own_age = {
        r["id"]: r["age_text"]
        for r in conn.execute(text(OWN_SQL), {"ids": own_ids}).mappings()
    }
    out = []
    for b in borrows:
        o = own.get((b.dataset_id, b.unit_code_norm))
        lr = lenders.get(b.map_unit_id, {})
        s, ls = corpus.sheets.get(b.dataset_id), corpus.sheets.get(b.lender_dataset_id)
        out.append(
            {
                "dataset_id": b.dataset_id,
                "unit_code_norm": b.unit_code_norm,
                "sheet": s.label if s else "",
                "sheet_scale": s.map_scale if s else "",
                "own_name": (o.name or o.full_name or "") if o else "",
                "own_age": (own_age.get(o.id) or "") if o else "",
                "evidence": b.evidence,
                "score": "" if b.score is None else b.score,
                "lender_dataset_id": b.lender_dataset_id,
                "lender_unit_code_norm": b.lender_unit_code_norm,
                "lender_sheet": ls.label if ls else "",
                "lender_scale": ls.map_scale if ls else "",
                "lender_name": lr.get("name") or lr.get("full_name") or "",
                "lender_age": lr.get("age_text") or "",
                "lender_description": " ".join((lr.get("description") or "").split()),
                "donor_dataset_id": b.donor_dataset_id,
                "donor_unit_code_norm": b.donor_unit_code_norm,
                "group_id": "" if b.group_id is None else b.group_id,
                "publisher": s.publisher if s else "",
                "verdict": "",
                "note": "",
            }
        )
    return out


def stored_borrows(conn, corpus: Corpus) -> list[Borrow]:
    from sqlalchemy import text

    if not _exists(conn, "unit_description_borrow"):
        return []
    out = []
    for r in conn.execute(text(STORED_SQL), {"ids": sorted(corpus.sheets)}).mappings():
        lender = corpus.rows_by_id.get(r["map_unit_id"])
        out.append(
            Borrow(
                r["dataset_id"],
                r["unit_code_norm"],
                r["map_unit_id"],
                lender.dataset_id if lender else r["donor_dataset_id"],
                lender.unit_code_norm if lender else r["donor_unit_code_norm"],
                r["donor_dataset_id"],
                r["donor_unit_code_norm"],
                r["evidence"],
                r["score"],
                r["group_id"],
            )
        )
    return out


# --------------------------------------------------------------------- CLI


def _write_csv(path: Path, rows: Sequence[Mapping], columns: Sequence[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _read_csv(path: Path) -> list[dict]:
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def cmd_run(args) -> int:
    engine = _engine()
    lines, review = [], []
    with engine.connect() as conn:
        pubs = publishers_for(conn, args)
    for pub in pubs:
        with engine.begin() as conn:
            corpus = load_corpus(conn, pub)
            scope = [
                d for d in corpus.sheets if not args.dataset_id or d in args.dataset_id
            ]
            gaps, borrows = decide(
                corpus, scope, min_share=args.min_share, min_length_m=args.min_length_m
            )
            if not corpus.has_groups:
                log.warning(
                    "%s: no unit_group tables (#220), so no group evidence", pub
                )
            if not corpus.has_seams:
                log.warning(
                    "%s: no seam_match_directed (#223), so no seam evidence", pub
                )
            if args.csv:
                review += review_rows(conn, corpus, gaps, borrows)
            if not args.dry_run:
                write_borrows(conn, scope, borrows)
            lines.append(summarize(pub, corpus, gaps, borrows, scope))
            log.info(
                "%s: %d gaps, %d borrow%s",
                pub,
                len(gaps),
                len(borrows),
                " (dry run)" if args.dry_run else "",
            )
    print_table(lines + [total(lines)])
    if args.csv:
        _write_csv(Path(args.csv), review, REVIEW_COLUMNS)
        log.info("wrote %d rows to %s", len(review), args.csv)
    return 0


def cmd_report(args) -> int:
    engine = _engine()
    lines = []
    with engine.connect() as conn:
        for pub in publishers_for(conn, args):
            corpus = load_corpus(conn, pub)
            gaps = find_gaps(corpus, corpus.sheets)
            lines.append(summarize(pub, corpus, gaps, stored_borrows(conn, corpus)))
    print_table(lines + [total(lines)])
    return 0


def cmd_sample(args) -> int:
    if getattr(args, "from_csv", None):
        rows = _read_csv(Path(args.from_csv))
    else:
        engine = _engine()
        rows = []
        with engine.connect() as conn:
            for pub in publishers_for(conn, args):
                corpus = load_corpus(conn, pub)
                gaps = find_gaps(corpus, corpus.sheets)
                rows += review_rows(conn, corpus, gaps, stored_borrows(conn, corpus))
    picked = stratified_sample(rows, args.n, seed=args.seed)
    _write_csv(Path(args.out), picked, REVIEW_COLUMNS)
    print(f"wrote {len(picked)} of {len(rows)} borrowed descriptions to {args.out}")
    return 0


def cmd_evaluate(args) -> int:
    out = evaluate(_read_csv(Path(args.csv)))
    w = csv.DictWriter(
        sys.stdout,
        fieldnames=("by", "value", "reviewed", "right", "wrong", "precision"),
        delimiter="\t",
    )
    w.writeheader()
    w.writerows(out)
    return 0


def cmd_apply_review(args) -> int:
    from sqlalchemy import text

    rows = [
        r
        for r in _read_csv(Path(args.csv))
        if (r.get("verdict") or "").strip().lower() in ("right", "wrong")
    ]
    engine = _engine()
    with engine.begin() as conn:
        for r in rows:
            conn.execute(
                text("""
                INSERT INTO unit_description_borrow_verdict (
                    dataset_id, unit_code_norm, lender_dataset_id, lender_unit_code_norm,
                    verdict, note)
                VALUES (CAST(:dataset_id AS uuid), :unit_code_norm,
                        CAST(:lender_dataset_id AS uuid), :lender_unit_code_norm, :verdict, :note)
                ON CONFLICT (dataset_id, unit_code_norm, lender_dataset_id, lender_unit_code_norm)
                DO UPDATE SET verdict = EXCLUDED.verdict, note = EXCLUDED.note,
                              reviewed_at = NOW()
            """),
                {
                    **{
                        k: r[k]
                        for k in (
                            "dataset_id",
                            "unit_code_norm",
                            "lender_dataset_id",
                            "lender_unit_code_norm",
                        )
                    },
                    "verdict": r["verdict"].strip().lower(),
                    "note": r.get("note") or None,
                },
            )
    wrong = sum(r["verdict"].strip().lower() == "wrong" for r in rows)
    print(
        f"stored {len(rows)} verdicts ({wrong} wrong). Rerun `run` for their publishers "
        "to drop the wrong ones."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def scope(p, required: bool):
        g = p.add_mutually_exclusive_group(required=required)
        g.add_argument("--publisher", help="dataset.publisher, exactly")
        g.add_argument("--dataset-id", action="append", help="repeat for several")
        g.add_argument("--all", action="store_true", help="every publisher")

    p = sub.add_parser("run", help="decide and write unit_description_borrow")
    scope(p, required=True)
    p.add_argument("--dry-run", action="store_true", help="decide, but write nothing")
    p.add_argument("--csv", help="also write each borrow with its context, for review")
    p.add_argument("--min-share", type=float, default=MIN_SHARE)
    p.add_argument("--min-length-m", type=float, default=MIN_SHARED_LENGTH_M)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("report", help="native and borrowed coverage per publisher")
    scope(p, required=False)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("sample", help="borrowed descriptions for a hand check")
    scope(p, required=False)
    p.add_argument("--n", type=int, default=100)
    p.add_argument("--seed", type=int, default=224)
    p.add_argument("--out", required=True)
    p.add_argument(
        "--from", dest="from_csv", help="a `run --csv` file instead of the database"
    )
    p.set_defaults(func=cmd_sample)

    p = sub.add_parser("evaluate", help="precision of a reviewed sample")
    p.add_argument("csv")
    p.set_defaults(func=cmd_evaluate)

    p = sub.add_parser("apply-review", help="store a reviewed sample's verdicts")
    p.add_argument("csv")
    p.set_defaults(func=cmd_apply_review)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
