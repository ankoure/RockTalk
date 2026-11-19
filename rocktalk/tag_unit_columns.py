"""Tag each ingested Dataset with its unit-label column (fallback only).

The ingester sets Dataset.unit_column itself when it detects a known schema
family (GeMS/NCGMP09 'MapUnit', GRI 'GLG_SYM', UGS 'UnitSymbol', ...; see
detect_schema.py). This script only handles the remaining datasets, whose
unit_column is still NULL. Candidate column names come from the
schema-family crosswalk in detect_schema.py plus publisher-specific names
(see COLUMN_TIERS). Tagging a dataset also writes its feature_unit_codes
rows, so it shows up in unit_join_coverage (#7).

The ingester stores per-feature attributes as a JSON blob string in the
`attrs` parquet column (to keep the schema stable across heterogeneous
layers). This script reads those JSON values via DuckDB and promotes the
likely unit column name onto Dataset.unit_column.

Choosing a column (#114), see choose_unit_column():
1. A candidate qualifies only if its values look like unit labels: filled
   for most features, more than one value, and for code columns, mostly
   short codes ('Qal', 'TRc') rather than numbers (fill-pattern ids) or
   names. LABEL and FORMATION must also repeat across features.
2. The qualifying column in the best tier wins: the map-unit column, then
   symbol / code columns, then 'Unit' / label columns, then unit names.
3. It is tagged only if no other qualifying column has more distinct codes;
   otherwise the dataset is left for --review.

Pass 1 (auto): tag every dataset with a clear winner.
Pass 2 (--review): for the rest that have candidates, print them with sample
values and prompt for a choice.

Run:
    uv run python rocktalk/tag_unit_columns.py              # auto pass only
    uv run python rocktalk/tag_unit_columns.py --dry-run    # counts only, writes nothing
    uv run python rocktalk/tag_unit_columns.py --dry-run --csv outcomes.csv
    uv run python rocktalk/tag_unit_columns.py --review     # interactive review
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import duckdb
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

import detect_schema
from duckdb_s3 import configure_s3
from unit_codes import parse_unit_code


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("tag_unit_columns")


# Unit columns named by the schema-family crosswalk (#3): GeMS 'MapUnit',
# NPS GRI 'GLG_SYM', UGS 'UnitSymbol', SDGS 'Formation_Symbol', DOGAMI
# 'UNIT', USGS ARC/INFO 'PTYPE', plus each family's DMU unit_code column.
# Every one of them has a tier in COLUMN_TIERS.
CROSSWALK_COLUMNS = frozenset(
    c.lower()
    for f in detect_schema.FAMILIES
    for c in (f.unit_column, f.columns.get("unit_code"))
    if isinstance(c, str)
)

MAP_UNIT_TIER, CODE_TIER, UNIT_TIER, NAME_TIER = range(4)

# Candidate unit columns (lower case), best tier first; within a tier the
# earlier name wins a tie.
COLUMN_TIERS: tuple[tuple[str, ...], ...] = (
    # GeMS / NCGMP09 / MBMG map-unit column.
    ("mapunit",),
    # Symbol, code and abbreviation columns.
    (
        "unitsymbol", "glg_sym", "formation_symbol", "unit_code", "map_unit",
        "unit_label", "symbol", "ptype",
        "lithcode",                     # Vermont GS town/quad surficial (*contact* polygons)
        "guabbrev",                     # ISGS (GULabel repeats it with an age prefix)
        "mbmg_code",                    # MBMG coverages (POLYCODE repeats it)
        "mgscode", "gcm_code",          # MGS
        "fmt", "fmtnew",                # Colorado GS
        "geocode",                      # USGS geo_net_polygon (MAPUNITS holds the names)
        "labl", "plabl",                # USGS
        "geo_unit",                     # DOGAMI
        "geoabb",                       # NJGS
        "g_sym",                        # WSGS
        "abbv", "muabbv", "unit_abbreviation", "fm_symbol",   # OGS
        "geologicunitcode",             # FGS state geologic map
        "areal_geol", "areal_geog",     # KGS/DASC historical county geology
        # Nebraska CSD quadrangle shapefiles
        "surfgeol", "surf_geol", "surf_geo", "surfunit", "geolunit", "map_units",
    ),
    # Generic columns that hold codes in most layers but not all.
    ("unit", "label", "formation"),
    # Unit names, for layers with no code column.
    (
        "unitname", "geology", "mapunits",
        "aq_system",                    # Indiana DNR aquifer systems (named, never coded)
    ),
)

COLUMN_RANK: dict[str, tuple[int, int]] = {
    name: (tier, i) for tier, names in enumerate(COLUMN_TIERS) for i, name in enumerate(names)
}

# LABEL is also a cartographic label and FORMATION a formation name, so they
# count only when their values are codes that repeat across features.
LOOSE_COLUMNS = frozenset({"label", "formation"})

CANDIDATES_CI = frozenset(COLUMN_RANK)

# A candidate must be filled for this share of the sampled features, and a
# code column must hold codes in this share of its filled features.
MIN_FILLED_SHARE = 0.5
MIN_CODE_SHARE = 0.5
# Longest value still read as a unit code ('Qap1nc3', 'Qal/Tb').
MAX_CODE_LEN = 12

# Features read per dataset to choose a column; tagging reads them all.
SAMPLE_ROWS = 20_000

# Keys left out of the "most common keys" report: geometry and id housekeeping.
_HOUSEKEEPING = re.compile(
    r"^(?:shape_?(?:area|len\w*|le_\d+)|area|perimeter|len(?:gth)?|acres|hectares"
    r"|object_?id|fid(?:_\w+)?|o?id_?|id|globalid|gid|\w+[#-]id|\w+#|arcids)$",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Column statistics and choice
# ---------------------------------------------------------------------------

def looks_like_code(value: str) -> bool:
    """A short label with a letter and no spaces: 'Qal', 'TRc', 'c(s)', 'Qap1nc3'.
    Not a number (a fill-pattern id like '462') and not a name ('Silty Alluvium')."""
    return (len(value) <= MAX_CODE_LEN and not any(c.isspace() for c in value)
            and any(c.isalpha() for c in value))


@dataclass
class ColumnStats:
    """One attrs key's values across a dataset's sampled features."""

    name: str
    rows: int                                       # features sampled
    counts: Counter = field(default_factory=Counter)  # value -> features; placeholders left out

    @property
    def filled(self) -> int:
        return sum(self.counts.values())

    @property
    def distinct(self) -> int:
        return len(self.counts)

    @property
    def codes(self) -> int:
        """Distinct values that look like unit codes."""
        return sum(1 for v in self.counts if looks_like_code(v))

    @property
    def code_share(self) -> float:
        filled = self.filled
        return sum(n for v, n in self.counts.items() if looks_like_code(v)) / filled if filled else 0.0

    def samples(self, n: int = 5) -> list[str]:
        return [v for v, _ in self.counts.most_common(n)]


def _value(v) -> str | None:
    """A feature's value as feature_unit_codes would store it; None if empty."""
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return s if s and parse_unit_code(s) is not None else None


def column_stats(attrs) -> dict[str, ColumnStats]:
    """Per-key stats over ``attrs`` (the parquet's JSON blobs, str or dict)."""
    stats: dict[str, ColumnStats] = {}
    rows = 0
    for a in attrs:
        if isinstance(a, str):
            try:
                a = json.loads(a)
            except ValueError:
                continue
        if not isinstance(a, dict):
            continue
        rows += 1
        for k, v in a.items():
            s = stats.get(k)
            if s is None:
                s = stats[k] = ColumnStats(k, 0)
            val = _value(v)
            if val is not None:
                s.counts[val] += 1
    for s in stats.values():
        s.rows = rows
    return stats


def rejection(s: ColumnStats) -> str | None:
    """Why candidate ``s`` can't be the unit column, or None if it qualifies."""
    name = s.name.lower()
    tier = COLUMN_RANK[name][0]
    if s.filled < MIN_FILLED_SHARE * s.rows or not s.filled:
        return f"filled for {s.filled}/{s.rows} features"
    if s.distinct < 2:
        return f"one value ({s.samples(1)[0]!r})"
    if tier in (CODE_TIER, UNIT_TIER) and s.code_share < MIN_CODE_SHARE:
        return f"values are not unit codes ({', '.join(map(repr, s.samples(3)))})"
    if name in LOOSE_COLUMNS and s.distinct > s.filled / 2:
        return f"values don't repeat ({s.distinct} distinct in {s.filled})"
    return None


@dataclass
class Choice:
    outcome: str                # 'auto', 'ambiguous', 'rejected' or 'none'
    column: str | None = None   # the column to tag ('auto' only)
    candidates: list[str] = field(default_factory=list)  # best first
    reason: str = ""


def _match_candidates(keys) -> list[str]:
    """Candidate unit columns among ``keys``, best first."""
    return sorted((k for k in keys if k.lower() in CANDIDATES_CI),
                  key=lambda k: COLUMN_RANK[k.lower()])


def choose_unit_column(stats: dict[str, ColumnStats]) -> Choice:
    """Pick the unit column from a dataset's column stats (see module doc)."""
    cands = _match_candidates(stats)
    if not cands:
        return Choice("none", reason="no candidate column")
    why = {k: rejection(stats[k]) for k in cands}
    ok = [k for k in cands if why[k] is None]
    if not ok:
        return Choice("rejected", candidates=cands,
                      reason="; ".join(f"{k}: {why[k]}" for k in cands))
    best = ok[0]
    rival = max(ok[1:], key=lambda k: stats[k].codes, default=None)
    if rival is not None and stats[rival].codes > stats[best].codes:
        return Choice("ambiguous", candidates=cands,
                      reason=f"{rival} has more distinct codes than {best} "
                             f"({stats[rival].codes} > {stats[best].codes})")
    others = [k for k in cands if k != best]
    return Choice("auto", best, cands,
                  f"{best} ({stats[best].codes} codes)"
                  + (f" over {', '.join(others)}" if others else ""))


# ---------------------------------------------------------------------------
# DB / S3
# ---------------------------------------------------------------------------

def _s3_url(bucket: str, key: str) -> str:
    return f"s3://{bucket}/{key}"


def _column_stats(con, url: str) -> dict[str, ColumnStats]:
    """Column stats over the first SAMPLE_ROWS features of a parquet."""
    rows = con.execute(
        f"SELECT attrs FROM read_parquet(?) WHERE attrs IS NOT NULL LIMIT {SAMPLE_ROWS}",
        [url],
    ).fetchall()
    return column_stats(b for (b,) in rows)


def _set_unit_column(engine, con, url, dataset_id, column):
    """Tag the dataset and write its feature_unit_codes (#7 coverage)."""
    from ingest_features import _write_feature_unit_codes, feature_unit_codes
    attrs = [b for (b,) in con.execute(
        "SELECT attrs FROM read_parquet(?) WHERE attrs IS NOT NULL", [url]).fetchall()]
    with engine.begin() as c:
        c.execute(text("UPDATE dataset SET unit_column = :u, updated_at = NOW() WHERE id = :id"),
                  {"u": column, "id": dataset_id})
        _write_feature_unit_codes(c, dataset_id, column, feature_unit_codes(attrs, column))


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

OUTCOMES = (
    ("auto", "tagged by the auto pass"),
    ("ambiguous", "several columns hold codes; --review"),
    ("rejected", "candidate columns hold no unit codes; --review"),
    ("none", "no candidate column"),
    ("failed", "parquet read failed"),
)


def format_summary(results: list[tuple[dict, Choice]], top: int = 25) -> str:
    """Outcome counts, auto picks, per-publisher split and the most common
    keys among datasets with no candidate column."""
    by = Counter(ch.outcome for _, ch in results)
    lines = [f"datasets: {len(results)}"]
    lines += [f"  {o:10} {by[o]:5}  {desc}" for o, desc in OUTCOMES]

    picks = Counter(ch.column for _, ch in results if ch.outcome == "auto")
    if picks:
        lines.append("\nauto-tag columns:")
        lines += [f"  {c:24} {n:5}" for c, n in picks.most_common()]

    pubs: dict[str, Counter] = {}
    for r, ch in results:
        pubs.setdefault(r.get("publisher") or "(none)", Counter())[ch.outcome] += 1
    lines.append(f"\n{'publisher':50} " + " ".join(f"{o[:5]:>5}" for o, _ in OUTCOMES))
    for p, c in sorted(pubs.items(), key=lambda kv: (-sum(kv[1].values()), kv[0])):
        lines.append(f"{p[:50]:50} " + " ".join(f"{c[o]:>5}" for o, _ in OUTCOMES))

    sets = Counter(" + ".join(ch.candidates) for _, ch in results
                   if ch.outcome in ("ambiguous", "rejected"))
    if sets:
        lines.append("\ncandidate sets left for --review:")
        lines += [f"  {s:40} {n:5}" for s, n in sets.most_common(top)]

    keys = Counter(k for r, ch in results if ch.outcome == "none"
                   for k in r.get("keys", ()) if not _HOUSEKEEPING.match(k))
    if keys:
        lines.append("\nmost common keys in datasets with no candidate column:")
        lines += [f"  {k:24} {n:5}" for k, n in keys.most_common(top)]
    return "\n".join(lines)


def write_csv(path: str, results: list[tuple[dict, Choice]]) -> None:
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["dataset_id", "publisher", "title", "outcome", "column",
                    "candidates", "reason"])
        for r, ch in results:
            w.writerow([r["id"], r.get("publisher") or "", r.get("title") or "", ch.outcome,
                        ch.column or "", " ".join(ch.candidates), ch.reason])


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _review(engine, con, items) -> None:
    for r, url, stats, choice in items:
        print("\n---")
        print(f"dataset={r['id']}  publisher={r.get('publisher')!r}  title={r['title']!r}")
        print(f"  {choice.outcome}: {choice.reason}")
        for i, k in enumerate(choice.candidates):
            s = stats[k]
            print(f"  [{i}] {k}  filled={s.filled}/{s.rows} distinct={s.distinct} "
                  f"codes={s.code_share:.0%}  samples={s.samples()}")
        print("  [s] skip  [n] none")
        pick = input("pick: ").strip().lower()
        if pick in ("s", ""):
            continue
        if pick == "n":
            with engine.begin() as c:
                c.execute(text("UPDATE dataset SET unit_column = '' WHERE id = :id"), {"id": r["id"]})
            continue
        try:
            column = choice.candidates[int(pick)]
        except (ValueError, IndexError):
            print("  invalid; skipped")
            continue
        _set_unit_column(engine, con, url, r["id"], column)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--review", action="store_true", help="interactively resolve the rest")
    mode.add_argument("--dry-run", action="store_true",
                      help="report what the auto pass would do; write nothing")
    ap.add_argument("--csv", metavar="PATH", help="write each dataset's outcome and reason")
    ap.add_argument("--dataset", action="append", metavar="UUID", help="limit to these datasets")
    ap.add_argument("--workers", type=int, default=8, help="parallel parquet reads (default 8)")
    args = ap.parse_args(argv)

    connection = os.getenv("CONNECTION_STRING")
    bucket = os.getenv("BUCKET_NAME")
    region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")

    engine = create_engine(connection)
    con = duckdb.connect()
    configure_s3(con, profile=os.getenv("AWS_PROFILE"), region=region)

    where = "AND CAST(id AS TEXT) IN :ids" if args.dataset else ""
    query = text(f"""
        SELECT id, s3_feature_key, title, publisher
          FROM dataset
         WHERE status = 'ingested'
           AND s3_feature_key IS NOT NULL
           AND unit_column IS NULL {where}
         ORDER BY publisher, title
    """)
    if args.dataset:
        from sqlalchemy import bindparam
        query = query.bindparams(bindparam("ids", expanding=True))
    with engine.connect() as c:
        rows = [dict(r) for r in c.execute(
            query, {"ids": args.dataset} if args.dataset else {}).mappings()]
    log.info("datasets with no unit column: %d", len(rows))

    def read(r):
        url = _s3_url(bucket, r["s3_feature_key"])
        try:
            return r, url, _column_stats(con.cursor(), url)
        except Exception as e:
            log.warning("read failed for %s: %s", r["id"], e)
            return r, url, None

    with ThreadPoolExecutor(max(1, args.workers)) as pool:
        read_rows = list(pool.map(read, rows))

    results: list[tuple[dict, Choice]] = []
    left: list[tuple] = []
    for r, url, stats in read_rows:
        if stats is None:
            results.append((r, Choice("failed", reason="parquet read failed")))
            continue
        r["keys"] = list(stats)
        choice = choose_unit_column(stats)
        results.append((r, choice))
        if choice.outcome == "auto" and not args.dry_run:
            _set_unit_column(engine, con, url, r["id"], choice.column)
        elif choice.outcome in ("ambiguous", "rejected"):
            left.append((r, url, stats, choice))

    failed = sum(1 for _, ch in results if ch.outcome == "failed")
    print(format_summary(results))
    if args.csv:
        write_csv(args.csv, results)
        log.info("wrote %s", args.csv)
    if rows and failed == len(rows):
        # Usually S3 credentials (HTTP 403), not "nothing to tag" (#91).
        raise SystemExit(f"every parquet read failed ({failed}/{len(rows)}); "
                         "check AWS_PROFILE / S3 credentials")

    if args.review and left:
        _review(engine, con, left)


if __name__ == "__main__":
    main()
