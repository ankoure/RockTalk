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
2. If the dataset already has unit descriptions found outside its GIS data
   (DOC_SOURCES: a PDF or Word description of map units, #6), the column
   whose codes they document wins, whatever its name: it must hold at least
   MIN_DOC_MATCHES documented codes, and they must be at least MIN_DOC_SHARE
   of its codes. This is how the ingester already picks a column for sidecar
   descriptions.
3. Otherwise the qualifying column in the best tier wins: the map-unit
   column, then symbol / code columns, then 'Unit' / label columns, then
   unit names.
4. It is tagged only if no other qualifying column has more distinct codes;
   otherwise the dataset is left for --review.

Pass 1 (auto): tag every dataset with a clear winner.
Pass 2 (--review): for the rest that have candidates, print them with sample
values and prompt for a choice.

Run:
    uv run python rocktalk/ingest/tag_unit_columns.py              # auto pass only
    uv run python rocktalk/ingest/tag_unit_columns.py --dry-run    # counts only, writes nothing
    uv run python rocktalk/ingest/tag_unit_columns.py --dry-run --csv outcomes.csv
    uv run python rocktalk/ingest/tag_unit_columns.py --review     # interactive review
"""

from __future__ import annotations

import argparse
import atexit
import csv
import json
import logging
import re
import shutil
import sys
import tempfile
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/ingest/tag_unit_columns.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect
from ingest import detect_schema
import s3_cache
from units.unit_codes import code_text, parse_unit_code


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
    if isinstance(c, str) and not set(c) & set("*?[")  # a glob names no column
)

MAP_UNIT_TIER, CODE_TIER, UNIT_TIER, NAME_TIER = range(4)

# Candidate unit columns (lower case), best tier first; within a tier the
# earlier name wins a tie.
COLUMN_TIERS: tuple[tuple[str, ...], ...] = (
    # GeMS / NCGMP09 / MBMG map-unit column.
    ("mapunit",),
    # Symbol, code and abbreviation columns.
    (
        "unitsymbol",
        "glg_sym",
        "formation_symbol",
        "unit_code",
        "map_unit",
        "unit_label",
        "symbol",
        "ptype",
        "lithcode",  # Vermont GS town/quad surficial (*contact* polygons)
        "guabbrev",  # ISGS (GULabel repeats it with an age prefix)
        "mbmg_code",  # MBMG coverages (POLYCODE repeats it)
        "mgscode",
        "gcm_code",  # MGS
        "fmt",
        "fmtnew",  # Colorado GS
        "geocode",  # USGS geo_net_polygon (MAPUNITS holds the names)
        "labl",
        "plabl",  # USGS
        "geo_unit",  # DOGAMI
        "geoabb",  # NJGS
        "g_sym",  # WSGS
        "abbv",
        "muabbv",
        "unit_abbreviation",
        "fm_symbol",  # OGS
        "geologicunitcode",  # FGS state geologic map
        "areal_geol",
        "areal_geog",  # KGS/DASC historical county geology
        # Nebraska CSD quadrangle shapefiles
        "surfgeol",
        "surf_geol",
        "surf_geo",
        "surfunit",
        "geolunit",
        "map_units",
        "form_symbo",  # SDGS shapefiles (Formation_Symbol cut to 10)
        "ugs_sym",  # UGS geologic-hazard maps
        "map_unit_24k",
        "map_unit_100k",
        "map_unit_int",  # Washington DNR surface geology
        "ptype24k",  # USGS Arizona/New Mexico 24k quads
        "unit_abbrev",  # USGS Alaska quadrangles
        "mapunitlabel",  # USGS GeMS-like park geodatabases
        "geounit",  # USGS surficial deposits of the eastern US
        "ulabel",  # GSA Mojave e00 coverages, which also spell it ...
        "ulabels",
        "unitlabel",
        "unitlabels",
        "qgeocode",  # MGS statewide Quaternary map (MGSCODE is a number)
        # The 2026-12 leftover run (notebooks/unit_columns.ipynb): these names
        # flip 19 more of the 113 untagged datasets into auto there.
        "orig_label",  # USGS State Geologic Map Compilation ('Om', 'Agd')
        "sgmc_label",  # ... the same label joined to a suffix ('Om;0')
        "unit_link",  # ... with a state prefix on it ('MNOm;0')
        "label_alph",  # the SGMC alphabetic labels ('PZs', 'Ys', 'Nbf')
        "geo_unit_1",  # USGS GeMS-like layers ('Kkbn', 'Kkd')
        "unit_id",  # Idaho statewide geodatabase ('Qal', 'Qls')
        "map_symbol",  # Pennsylvania GS quads ('Dv', 'Dchl')
        "geol_1",  # Minnesota GS county atlases ('JDM', 'MJS')
        "type",  # USGS/GSA 'TYPE' ('Ql', 'Qd', 'Km')
        # Gold names: chosen at tag time by the documented-codes path (the
        # samples are checked in notebooks/unit_columns.ipynb), so naming them
        # makes a re-derivation agree with the DB instead of diverging.
        "mapunitabbrev",  # Maryland GS ('Oss', 'Osu', 'Ccu')
        "mgs_label",  # Minnesota GS glacial-unit abbreviations ('gl', 'tfd')
        "showlabel",  # GSA ('Nba', 'Qa2')
        "unitcode",  # the no-underscore spelling of unit_code
    ),
    # Generic columns that hold codes in most layers but not all. Michigan
    # GS quad map packages store the code as UNIT, Units or Lithology.
    (
        "unit",
        "units",
        "label",
        "label_1",  # GSA DMCH019 (northern Lava Mountains) GeologicUnits
        "maplabel",
        "map_label",  # MGS county atlases (their 'Formation' holds names)
        "cadtext",  # Colorado GS (CAD annotation text)
        "formation",
        "lithology",  # Michigan GS quads (elsewhere a rock name)
        "descriptio",
        "descripton",  # Colorado GS / USGS: codes under a cut-off 'description'
        "lith",  # USGS bedrock quads; prose elsewhere, so it repeats-checks (loose)
    ),
    # Unit names, for layers with no code column.
    (
        "unitname",
        "geology",
        "mapunits",
        "aq_system",  # Indiana DNR aquifer systems (named, never coded)
        "aq_systems",
        "aq_sytems",
        "aquifer_sy",  # ... as some counties spell it
    ),
)

COLUMN_RANK: dict[str, tuple[int, int]] = {
    name: (tier, i)
    for tier, names in enumerate(COLUMN_TIERS)
    for i, name in enumerate(names)
}

# LABEL is also a cartographic label, FORMATION a formation name and
# LITHOLOGY a rock name, so they count only when their values are codes that
# repeat across features. The same goes for the other generic names in the
# 'Unit' tier.
LOOSE_COLUMNS = frozenset(COLUMN_TIERS[UNIT_TIER]) - {"unit", "units"}

CANDIDATES_CI = frozenset(COLUMN_RANK)

# A candidate must be filled for this share of the sampled features, and a
# code column must hold codes in this share of its filled features.
MIN_FILLED_SHARE = 0.5
MIN_CODE_SHARE = 0.5
# Longest value still read as a unit code ('Qap1nc3', 'Qal/Tb').
MAX_CODE_LEN = 12

# map_unit sources that count as documented codes. The ingester's own rows
# (attribute, gems_dmu, lookup_table, fgdc_metadata) are left out: it has
# already chosen a column from them, and an MGS texture lookup table
# describes Textural_m, not the map units.
DOC_SOURCES = ("pdf_text", "pdf_ocr", "doc_text", "llm_extracted", "manual")

# A column chosen by the dataset's unit descriptions must hold at least this
# many documented codes, and they must be at least this share of its codes.
MIN_DOC_MATCHES = 3
MIN_DOC_SHARE = 0.5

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
    return (
        len(value) <= MAX_CODE_LEN
        and not any(c.isspace() for c in value)
        and any(c.isalpha() for c in value)
    )


@dataclass
class ColumnStats:
    """One attrs key's values across a dataset's sampled features."""

    name: str
    rows: int  # features sampled
    counts: Counter = field(
        default_factory=Counter
    )  # value -> features; placeholders left out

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
        return (
            sum(n for v, n in self.counts.items() if looks_like_code(v)) / filled
            if filled
            else 0.0
        )

    def samples(self, n: int = 5) -> list[str]:
        return [v for v, _ in self.counts.most_common(n)]

    def documented(self, doc: "DocCodes | None") -> int:
        """Distinct code values that ``doc`` describes, matched the way
        unit_join_coverage matches them: exact normalised code, then folded.
        Numbers don't count: '1'..'6' match too many columns by chance."""
        if not doc:
            return 0
        n = 0
        for v in self.counts:
            if not looks_like_code(v):
                continue
            u = parse_unit_code(v)
            if u is not None and (u.norm in doc.norms or u.fold in doc.folds):
                n += 1
        return n


@dataclass(frozen=True)
class DocCodes:
    """The unit codes a dataset's map_unit rows describe."""

    norms: frozenset[str]
    folds: frozenset[str]

    def __bool__(self) -> bool:
        return bool(self.norms)


def _value(v) -> str | None:
    """A feature's value as feature_unit_codes would store it; None if empty."""
    s = code_text(v)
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
    outcome: str  # 'auto', 'ambiguous', 'rejected' or 'none'
    column: str | None = None  # the column to tag ('auto' only)
    candidates: list[str] = field(default_factory=list)  # best first
    reason: str = ""


def _match_candidates(keys) -> list[str]:
    """Candidate unit columns among ``keys``, best first."""
    return sorted(
        (k for k in keys if k.lower() in CANDIDATES_CI),
        key=lambda k: COLUMN_RANK[k.lower()],
    )


def _documented_choice(
    stats: dict[str, ColumnStats], doc: DocCodes | None
) -> Choice | None:
    """The column the dataset's unit descriptions document, if one stands
    out (module doc, step 2); None to fall back to the candidate tiers."""
    if not doc:
        return None
    counts, supported = {}, set()
    for k, s in stats.items():
        if _HOUSEKEEPING.match(k) or s.filled < MIN_FILLED_SHARE * s.rows:
            continue
        n = s.documented(doc)
        if n >= MIN_DOC_MATCHES:
            counts[k] = n
            if n >= MIN_DOC_SHARE * s.codes:
                supported.add(k)
    if not supported:
        return None
    # Once one key passes MIN_DOC_SHARE, a qualifying candidate column competes
    # without it: MGS Redwood's MAPLABEL (9 of 19 documented) holds the same
    # codes as MapLabel_1 (9 of 18) plus one undocumented code.
    hits = {
        k: n
        for k, n in counts.items()
        if k in supported
        or (k.lower() in CANDIDATES_CI and rejection(stats[k]) is None)
    }
    top = max(hits.values())
    # Equal matches: a candidate column beats a key that isn't one (PTYPE24K
    # over the font-encoded GEOFNT24K), then the tier order.
    tied = sorted(
        (k for k, n in hits.items() if n == top),
        key=lambda k: COLUMN_RANK.get(k.lower(), (len(COLUMN_TIERS), 0)),
    )
    ranked = sorted(hits, key=lambda k: -hits[k])
    if len(tied) > 1 and tied[0].lower() not in CANDIDATES_CI:
        return Choice(
            "ambiguous",
            candidates=ranked,
            reason=f"{' and '.join(tied)} hold the same {top} documented codes",
        )
    best = tied[0]
    return Choice(
        "auto",
        best,
        ranked,
        f"{best}: {top} of its {stats[best].codes} codes have map_unit rows"
        + (
            f" ({', '.join(f'{k} {hits[k]}' for k in ranked if k != best)})"
            if len(ranked) > 1
            else ""
        ),
    )


def choose_unit_column(
    stats: dict[str, ColumnStats], doc: DocCodes | None = None
) -> Choice:
    """Pick the unit column from a dataset's column stats and the codes its
    map_unit rows describe (see module doc)."""
    documented = _documented_choice(stats, doc)
    if documented is not None:
        return documented
    cands = _match_candidates(stats)
    if not cands:
        return Choice("none", reason="no candidate column")
    why = {k: rejection(stats[k]) for k in cands}
    ok = [k for k in cands if why[k] is None]
    if not ok:
        return Choice(
            "rejected",
            candidates=cands,
            reason="; ".join(f"{k}: {why[k]}" for k in cands),
        )
    best = ok[0]
    rival = max(ok[1:], key=lambda k: stats[k].codes, default=None)
    if rival is not None and stats[rival].codes > stats[best].codes:
        return Choice(
            "ambiguous",
            candidates=cands,
            reason=f"{rival} has more distinct codes than {best} "
            f"({stats[rival].codes} > {stats[best].codes})",
        )
    others = [k for k in cands if k != best]
    return Choice(
        "auto",
        best,
        cands,
        f"{best} ({stats[best].codes} codes)"
        + (f" over {', '.join(others)}" if others else ""),
    )


# ---------------------------------------------------------------------------
# DB / S3
# ---------------------------------------------------------------------------

_s3 = None
_s3_lock = threading.Lock()


def _local_parquet(bucket: str, key: str, workdir: Path) -> str:
    """The parquet as a local file, through the shared S3 cache: a repeat run
    revalidates it with a 304 instead of reading it from S3 again."""
    global _s3
    with _s3_lock:
        if _s3 is None:
            _s3 = connect.s3_client()
    dest = workdir / (key.replace("/", "_").replace("=", "-"))
    return str(s3_cache.download_file(_s3, bucket, key, dest))


def _column_stats(con, url: str) -> dict[str, ColumnStats]:
    """Column stats over the first SAMPLE_ROWS features of a parquet."""
    rows = con.execute(
        f"SELECT attrs FROM read_parquet(?) WHERE attrs IS NOT NULL LIMIT {SAMPLE_ROWS}",
        [url],
    ).fetchall()
    return column_stats(b for (b,) in rows)


def _documented_codes(engine, dataset_ids) -> dict[str, DocCodes]:
    """Each dataset's described unit codes (map_unit rows from DOC_SOURCES)."""
    if not dataset_ids:
        return {}
    from sqlalchemy import bindparam

    q = text("""
        SELECT CAST(dataset_id AS TEXT), unit_code_norm, unit_code_fold
          FROM map_unit
         WHERE CAST(dataset_id AS TEXT) IN :ids AND unit_code_norm IS NOT NULL
           AND description_source IN :sources
    """).bindparams(
        bindparam("ids", expanding=True), bindparam("sources", expanding=True)
    )
    norms: dict[str, set] = {}
    folds: dict[str, set] = {}
    with engine.connect() as c:
        for did, norm, fold in c.execute(
            q, {"ids": [str(i) for i in dataset_ids], "sources": list(DOC_SOURCES)}
        ):
            norms.setdefault(did, set()).add(norm)
            folds.setdefault(did, set()).add(fold or norm.lower())
    return {d: DocCodes(frozenset(n), frozenset(folds[d])) for d, n in norms.items()}


def _set_unit_column(engine, con, url, dataset_id, column):
    """Tag the dataset and write its feature_unit_codes (#7 coverage)."""
    from ingest.ingest_features import _write_feature_unit_codes, feature_unit_codes

    attrs = [
        b
        for (b,) in con.execute(
            "SELECT attrs FROM read_parquet(?) WHERE attrs IS NOT NULL", [url]
        ).fetchall()
    ]
    with engine.begin() as c:
        c.execute(
            text(
                "UPDATE dataset SET unit_column = :u, updated_at = NOW() WHERE id = :id"
            ),
            {"u": column, "id": dataset_id},
        )
        _write_feature_unit_codes(
            c, dataset_id, column, feature_unit_codes(attrs, column)
        )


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

    sets = Counter(
        " + ".join(ch.candidates)
        for _, ch in results
        if ch.outcome in ("ambiguous", "rejected")
    )
    if sets:
        lines.append("\ncandidate sets left for --review:")
        lines += [f"  {s:40} {n:5}" for s, n in sets.most_common(top)]

    keys = Counter(
        k
        for r, ch in results
        if ch.outcome == "none"
        for k in r.get("keys", ())
        if not _HOUSEKEEPING.match(k)
    )
    if keys:
        lines.append("\nmost common keys in datasets with no candidate column:")
        lines += [f"  {k:24} {n:5}" for k, n in keys.most_common(top)]
    return "\n".join(lines)


def write_csv(path: str, results: list[tuple[dict, Choice]]) -> None:
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "dataset_id",
                "publisher",
                "title",
                "outcome",
                "column",
                "candidates",
                "reason",
            ]
        )
        for r, ch in results:
            w.writerow(
                [
                    r["id"],
                    r.get("publisher") or "",
                    r.get("title") or "",
                    ch.outcome,
                    ch.column or "",
                    " ".join(ch.candidates),
                    ch.reason,
                ]
            )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _review(engine, con, items) -> None:
    for r, url, stats, choice, doc in items:
        print("\n---")
        print(
            f"dataset={r['id']}  publisher={r.get('publisher')!r}  title={r['title']!r}"
        )
        print(f"  {choice.outcome}: {choice.reason}")
        for i, k in enumerate(choice.candidates):
            s = stats[k]
            print(
                f"  [{i}] {k}  filled={s.filled}/{s.rows} distinct={s.distinct} "
                f"codes={s.code_share:.0%}"
                + (f" documented={s.documented(doc)}/{len(doc.norms)}" if doc else "")
                + f"  samples={s.samples()}"
            )
        print("  [s] skip  [n] none")
        pick = input("pick: ").strip().lower()
        if pick in ("s", ""):
            continue
        if pick == "n":
            with engine.begin() as c:
                c.execute(
                    text("UPDATE dataset SET unit_column = '' WHERE id = :id"),
                    {"id": r["id"]},
                )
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
    mode.add_argument(
        "--review", action="store_true", help="interactively resolve the rest"
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="report what the auto pass would do; write nothing",
    )
    ap.add_argument(
        "--csv", metavar="PATH", help="write each dataset's outcome and reason"
    )
    ap.add_argument(
        "--dataset", action="append", metavar="UUID", help="limit to these datasets"
    )
    ap.add_argument(
        "--workers", type=int, default=8, help="parallel parquet reads (default 8)"
    )
    args = ap.parse_args(argv)

    connection, bucket = connect.require_env("CONNECTION_STRING", "BUCKET_NAME")
    engine = create_engine(connection)
    con = duckdb.connect()  # reads local copies only (_local_parquet)
    workdir = Path(tempfile.mkdtemp(prefix="tag_unit_columns_"))
    atexit.register(shutil.rmtree, workdir, ignore_errors=True)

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
        rows = [
            dict(r)
            for r in c.execute(
                query, {"ids": args.dataset} if args.dataset else {}
            ).mappings()
        ]
    log.info("datasets with no unit column: %d", len(rows))
    docs = _documented_codes(engine, [r["id"] for r in rows])

    def read(r):
        url = r["s3_feature_key"]
        try:
            url = _local_parquet(bucket, r["s3_feature_key"], workdir)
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
        doc = docs.get(str(r["id"]))
        choice = choose_unit_column(stats, doc)
        results.append((r, choice))
        if choice.outcome == "auto" and not args.dry_run:
            _set_unit_column(engine, con, url, r["id"], choice.column)
        elif choice.outcome in ("ambiguous", "rejected"):
            left.append((r, url, stats, choice, doc))

    failed = sum(1 for _, ch in results if ch.outcome == "failed")
    print(format_summary(results))
    if args.csv:
        write_csv(args.csv, results)
        log.info("wrote %s", args.csv)
    if rows and failed == len(rows):
        # Usually S3 credentials (HTTP 403), not "nothing to tag" (#91).
        raise SystemExit(
            f"every parquet read failed ({failed}/{len(rows)}); "
            "check AWS_PROFILE / S3 credentials"
        )

    if args.review and left:
        _review(engine, con, left)


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        main()
