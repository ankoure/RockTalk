"""Canonical description per unit-group text variant, and the conflict report (#221).

Reads #220's unit groups (unit_group, unit_group_member), picks one copy per
text variant with rocktalk/units/canonical.py, and writes the picks to
unit_text_variant and the group labels to unit_group.canonical_map_unit_id
(migrations/027_unit_canonical.sql). map_unit rows are never changed;
map_unit_canonical serves the result.

Run after group_units.py, scoped the same way:
    uv run python rocktalk/units/canonical_units.py run --publisher "Utah Geological Survey"
    uv run python rocktalk/units/canonical_units.py run --dataset-id <uuid>   # its groups
    uv run python rocktalk/units/canonical_units.py run --all [--dry-run] [--picks-csv picks.csv]
    uv run python rocktalk/units/canonical_units.py report [--publisher P] [--conflicts-csv c.csv]
    uv run python rocktalk/units/canonical_units.py review --out review/canonical_review.csv
    uv run python rocktalk/units/canonical_units.py apply-review review/canonical_review.csv
    uv run python rocktalk/units/canonical_units.py sample --n 50 --out review/canonical_sample.csv
    uv run python rocktalk/units/canonical_units.py evaluate review/canonical_sample.csv

Review: ``review`` lists the copies of every variant whose copies differ,
with the pick and its reason. Put ``x`` in ``manual_canonical`` on the copy
that should stand for its variant (``-`` clears an earlier choice).
``apply-review`` stores the choice keyed on the occurrence, in
unit_canonical_choice, so it survives #220's rebuilds, and re-picks those
groups.

Hand check (acceptance): ``sample`` draws variants whose copies differ,
weighted toward PDF and OCR. Mark ``pick_ok`` y or n on each canonical row
(the cleanest, most complete copy?); ``evaluate`` reports the share.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import random
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/units/canonical_units.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from units import canonical as C

log = logging.getLogger("canonical_units")

REVIEW_DIR = Path(__file__).resolve().parents[2] / "review"

# A word is real when descriptions from this many publishers use it. A typo
# repeated across one publisher's sheets ("quadrange", "differntiated")
# stays out; proper nouns are skipped by capitalization (canonical.py).
LEXICON_MIN_PUBLISHERS = 2
STRUCTURED_SOURCES = ("gems_dmu", "lookup_table", "attribute", "fgdc_metadata")

LEXICON_SQL = """
    SELECT word
      FROM (SELECT DISTINCT d.publisher, w AS word
              FROM map_unit m
              JOIN dataset d ON d.id = m.dataset_id,
                   unnest(tsvector_to_array(to_tsvector('simple',
                       regexp_replace(m.description, '[^A-Za-z]+', ' ', 'g')))) AS w
             WHERE m.description_source = ANY(CAST(:sources AS text[]))
               AND m.description IS NOT NULL AND d.publisher IS NOT NULL) x
     GROUP BY word
    HAVING count(*) >= :n
"""

# Each member with its own best row (map_unit_best's order, looked up per
# member on the (dataset_id, unit_code_norm, description_source) index).
MEMBERS_SQL = """
    SELECT g.id AS group_id, g.publisher, g.kind AS group_kind,
           g.canonical_map_unit_id AS group_label_id,
           m.text_variant, m.dataset_id, m.unit_code_norm, m.joined_by,
           own.id AS map_unit_id, own.description_source,
           map_unit_source_rank(own.description_source) AS source_rank,
           own.description, own.name,
           d.title, d.publication_date,
           ch.updated_at AS manual_at
      FROM unit_group g
      JOIN unit_group_member m ON m.group_id = g.id
      JOIN dataset d ON d.id = m.dataset_id
      LEFT JOIN LATERAL (
            SELECT mu.id, mu.description_source, mu.description, mu.name
              FROM map_unit mu
             WHERE mu.dataset_id = m.dataset_id AND mu.unit_code_norm = m.unit_code_norm
             ORDER BY coalesce(octet_length(mu.description), 0) = 0,
                      map_unit_source_rank(mu.description_source)
             LIMIT 1) own ON TRUE
      LEFT JOIN unit_canonical_choice ch
             ON ch.dataset_id = m.dataset_id AND ch.unit_code_norm = m.unit_code_norm
     WHERE {scope}
     ORDER BY g.id, m.text_variant, m.dataset_id, m.unit_code_norm
"""

VARIANT_COLUMNS = (
    "group_id",
    "text_variant",
    "canonical_dataset_id",
    "canonical_unit_code_norm",
    "canonical_map_unit_id",
    "members",
    "reason",
    "reason_detail",
    "quality",
    "numbers_differ",
    "is_group_label",
    "label_reason",
    "method_version",
)

REVIEW_COLUMNS = (
    "group_id",
    "publisher",
    "text_variant",
    "members",
    "dataset_id",
    "unit_code_norm",
    "title",
    "publication_date",
    "description_source",
    "quality",
    "quality_summary",
    "is_canonical",
    "reason",
    "reason_detail",
    "description",
    "manual_canonical",
    "note",
)
SAMPLE_COLUMNS = ("stratum",) + REVIEW_COLUMNS[:-2] + ("pick_ok", "note")

# Hand-check strata and their share of the sample: weighted toward PDF and
# OCR copies (#221's acceptance).
SAMPLE_WEIGHTS = {"ocr": 0.3, "pdf": 0.5, "structured": 0.2}
PDF_SOURCES = {"pdf_text", "doc_text", "llm_extracted"}


def _engine():
    load_dotenv()
    conn = os.getenv("CONNECTION_STRING")
    if not conn:
        raise SystemExit("CONNECTION_STRING env var is required")
    return create_engine(conn)


def scope(args) -> tuple[str, dict]:
    """WHERE clause over unit_group g for --publisher / --dataset-id /
    --group-id / --all."""
    if getattr(args, "group_id", None):
        return "g.id = ANY(CAST(:gids AS int[]))", {"gids": list(args.group_id)}
    if getattr(args, "publisher", None):
        return "g.publisher = :publisher", {"publisher": args.publisher}
    if getattr(args, "dataset_id", None):
        return (
            "g.id IN (SELECT group_id FROM unit_group_member WHERE dataset_id = CAST(:did AS uuid))",
            {"did": args.dataset_id},
        )
    if getattr(args, "all", False):
        return "TRUE", {}
    raise SystemExit("give --publisher, --dataset-id, --group-id or --all")


def load_lexicon(conn) -> frozenset[str]:
    rows = conn.execute(
        text(LEXICON_SQL),
        {"sources": list(STRUCTURED_SOURCES), "n": LEXICON_MIN_PUBLISHERS},
    )
    return frozenset(r[0] for r in rows)


def load_members(conn, where: str, params: dict) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(text(MEMBERS_SQL.format(scope=where)), params).mappings()
    ]


# ---------------------------------------------------------------------------
# Picking
# ---------------------------------------------------------------------------


@dataclass
class GroupPicks:
    group_id: int
    publisher: str
    kind: str
    old_label_id: str | None
    variants: list[C.VariantPick]
    label_variant: int | None = None
    label_reason: str | None = None
    skipped: int = 0  # variants with no member row to pick from

    @property
    def label_map_unit_id(self) -> str | None:
        for v in self.variants:
            if v.text_variant == self.label_variant:
                return str(v.pick.canonical.map_unit_id)
        return None


def to_copy(r: dict) -> C.Copy:
    return C.Copy(
        dataset_id=str(r["dataset_id"]),
        unit_code_norm=r["unit_code_norm"],
        map_unit_id=str(r["map_unit_id"]),
        description_source=r["description_source"],
        source_rank=int(r["source_rank"]),
        description=r["description"],
        name=r.get("name"),
        publication_year=C.publication_year(r.get("publication_date")),
        manual_at=r.get("manual_at"),
        joined_by=r.get("joined_by"),
    )


def build_picks(rows: list[dict], lexicon: frozenset[str]) -> list[GroupPicks]:
    """Picks for every group in ``rows`` (MEMBERS_SQL order or any order)."""
    by_group: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by_group[r["group_id"]].append(r)
    out = []
    for gid in sorted(by_group):
        members = by_group[gid]
        g = GroupPicks(
            group_id=gid,
            publisher=members[0]["publisher"],
            kind=members[0]["group_kind"],
            old_label_id=str(members[0]["group_label_id"])
            if members[0]["group_label_id"]
            else None,
            variants=[],
        )
        by_variant: dict[int, list[dict]] = defaultdict(list)
        for r in members:
            by_variant[int(r["text_variant"])].append(r)
        for tv in sorted(by_variant):
            vrows = by_variant[tv]
            copies = [to_copy(r) for r in vrows if r["map_unit_id"] is not None]
            if not copies:
                g.skipped += 1
                continue
            g.variants.append(
                C.VariantPick(
                    text_variant=tv, members=len(vrows), pick=C.pick(copies, lexicon)
                )
            )
        if g.variants:
            g.label_variant, g.label_reason = C.pick_label(g.variants)
        out.append(g)
    return out


def variant_rows(groups: list[GroupPicks]) -> list[dict]:
    """unit_text_variant rows."""
    out = []
    for g in groups:
        for v in g.variants:
            p, c = v.pick, v.pick.canonical
            q = p.canonical_quality
            label = v.text_variant == g.label_variant
            out.append(
                {
                    "group_id": g.group_id,
                    "text_variant": v.text_variant,
                    "canonical_dataset_id": c.dataset_id,
                    "canonical_unit_code_norm": c.unit_code_norm,
                    "canonical_map_unit_id": c.map_unit_id,
                    "members": v.members,
                    "reason": p.reason,
                    "reason_detail": p.detail or None,
                    "quality": q.score if q else None,
                    "numbers_differ": p.numbers_differ,
                    "is_group_label": label,
                    "label_reason": g.label_reason if label else None,
                    "method_version": C.METHOD_VERSION,
                }
            )
    return out


def write_picks(conn, groups: list[GroupPicks]) -> int:
    """Replace the groups' unit_text_variant rows and set their labels.
    Returns how many labels changed."""
    gids = [g.group_id for g in groups]
    conn.execute(
        text(
            "DELETE FROM unit_text_variant WHERE group_id = ANY(CAST(:gids AS int[]))"
        ),
        {"gids": gids},
    )
    rows = variant_rows(groups)
    if rows:
        cols = ", ".join(VARIANT_COLUMNS)
        vals = ", ".join(f":{k}" for k in VARIANT_COLUMNS)
        conn.execute(
            text(f"INSERT INTO unit_text_variant ({cols}) VALUES ({vals})"), rows
        )
    changed = [
        {"gid": g.group_id, "mu": g.label_map_unit_id}
        for g in groups
        if g.label_map_unit_id != g.old_label_id
    ]
    if changed:
        conn.execute(
            text("""
            UPDATE unit_group SET canonical_map_unit_id = CAST(:mu AS uuid), updated_at = NOW()
             WHERE id = :gid
        """),
            changed,
        )
    return len(changed)


def pick_stats(groups: list[GroupPicks]) -> dict:
    reasons: Counter = Counter()
    labels: Counter = Counter()
    by_pub: dict[str, Counter] = defaultdict(Counter)
    for g in groups:
        labels[g.label_reason or "none"] += 1
        pub = by_pub[g.publisher]
        pub["groups"] += 1
        for v in g.variants:
            reasons[v.pick.reason] += 1
            pub["variants"] += 1
            if v.members >= 2:
                pub["multi_copy_variants"] += 1
            pub[f"reason_{v.pick.reason}"] += 1
            pub["numbers_differ"] += v.pick.numbers_differ
    return {
        "groups": len(groups),
        "variants": sum(len(g.variants) for g in groups),
        "multi_copy_variants": sum(
            1 for g in groups for v in g.variants if v.members >= 2
        ),
        "variants_skipped_no_row": sum(g.skipped for g in groups),
        "numbers_differ": sum(
            v.pick.numbers_differ for g in groups for v in g.variants
        ),
        "by_reason": dict(reasons.most_common()),
        "label_reason": dict(labels.most_common()),
        "by_publisher": {p: dict(c) for p, c in sorted(by_pub.items())},
    }


def write_picks_csv(path: Path, groups: list[GroupPicks], rows_by_key: dict) -> None:
    cols = ("publisher", "title") + VARIANT_COLUMNS
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        pubs = {g.group_id: g.publisher for g in groups}
        for r in variant_rows(groups):
            src = rows_by_key.get(
                (r["canonical_dataset_id"], r["canonical_unit_code_norm"]), {}
            )
            w.writerow(
                {**r, "publisher": pubs[r["group_id"]], "title": src.get("title")}
            )


def run_scope(
    engine,
    where: str,
    params: dict,
    dry_run: bool = False,
    picks_csv: Path | None = None,
) -> dict:
    with engine.connect() as conn:
        lexicon = load_lexicon(conn)
        rows = load_members(conn, where, params)
    log.info("%d members, lexicon of %d words", len(rows), len(lexicon))
    groups = build_picks(rows, lexicon)
    stats = pick_stats(groups)
    if picks_csv:
        write_picks_csv(
            picks_csv,
            groups,
            {(str(r["dataset_id"]), r["unit_code_norm"]): r for r in rows},
        )
        stats["picks_csv"] = str(picks_csv)
    if dry_run or not groups:
        stats["labels_changed"] = 0
        stats["dry_run"] = dry_run
        return stats
    with engine.begin() as conn:
        stats["labels_changed"] = write_picks(conn, groups)
    return stats


def cmd_run(args) -> dict:
    where, params = scope(args)
    return run_scope(
        _engine(), where, params, dry_run=args.dry_run, picks_csv=args.picks_csv
    )


# ---------------------------------------------------------------------------
# report: coverage, reasons and conflicts
# ---------------------------------------------------------------------------

COVERAGE_SQL = """
    WITH v AS (SELECT m.group_id, m.text_variant, count(*) AS members
                 FROM unit_group_member m JOIN unit_group g ON g.id = m.group_id
                WHERE {scope}
                GROUP BY 1, 2)
    SELECT count(*) AS variants,
           count(*) FILTER (WHERE v.members >= 2) AS multi_copy_variants,
           count(*) FILTER (WHERE v.members >= 2 AND t.group_id IS NULL) AS multi_copy_without_pick,
           count(*) FILTER (WHERE t.group_id IS NOT NULL AND t.canonical_map_unit_id IS NULL)
               AS picks_stale,
           count(*) FILTER (WHERE t.group_id IS NOT NULL AND t.method_version <> :mv)
               AS picks_old_method,
           count(DISTINCT v.group_id) AS groups,
           count(DISTINCT v.group_id) FILTER (WHERE g.canonical_map_unit_id IS NULL)
               AS groups_without_label
      FROM v
      JOIN unit_group g ON g.id = v.group_id
      LEFT JOIN unit_text_variant t ON t.group_id = v.group_id AND t.text_variant = v.text_variant
"""

REASONS_SQL = """
    SELECT g.publisher, t.reason, count(*) AS n
      FROM unit_text_variant t JOIN unit_group g ON g.id = t.group_id
     WHERE {scope} AND t.members >= 2
     GROUP BY 1, 2 ORDER BY 1, 2
"""

# Members' own harmonised values (what harmonize_units.py gave each copy)
# next to the values map_unit_canonical resolves for them.
CONFLICT_SQL = """
    SELECT c.group_id, c.publisher, c.group_kind, c.text_variant, c.dataset_id, c.unit_code_norm,
           own.geomaterial_std AS own_geomaterial, own.geomaterial_std_hkey AS own_hkey,
           own.age_max_ma AS own_age_max, own.age_min_ma AS own_age_min,
           own.age_max_name AS own_age_max_name, own.age_min_name AS own_age_min_name,
           c.geomaterial_std, c.geomaterial_std_hkey, c.age_max_ma, c.age_min_ma
      FROM map_unit_canonical c
      JOIN map_unit own ON own.id = c.map_unit_id
      JOIN unit_group g ON g.id = c.group_id
     WHERE {scope}
"""

# GeoMaterial classes compared at this many hierarchy levels ("01.01" is
# Sediment): Loess vs Silt agree, Sediment vs Igneous rock don't.
COARSE_LEVELS = 2


def coarse(hkey: str | None) -> str | None:
    return ".".join(hkey.split(".")[:COARSE_LEVELS]) if hkey else None


def lithology_conflict(values) -> bool:
    return len({v for v in values if v}) > 1


def age_conflict(intervals) -> bool:
    """True when the members' age intervals don't share any time: the
    youngest member's oldest bound is younger than the oldest member's
    youngest bound. (max_ma, min_ma) pairs; a member with no oldest bound is
    skipped, and a missing youngest bound constrains nothing."""
    iv = [(mx, mn) for mx, mn in intervals if mx is not None]
    if len(iv) < 2:
        return False
    youngest_bounds = [mn for _, mn in iv if mn is not None]
    return bool(youngest_bounds) and max(youngest_bounds) > min(mx for mx, _ in iv)


def group_conflicts(rows: list[dict]) -> list[dict]:
    """One entry per group: which conflicts its members have, by the
    members' own values and by the values map_unit_canonical resolves, and
    whether a conflict sits inside one text variant (copies of one text
    harmonised apart: a harmonize_units.py inconsistency) or only between
    variants (a same_unit group: may be real, or a grouping error)."""
    by_group: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by_group[r["group_id"]].append(r)
    out = []
    for gid, members in sorted(by_group.items()):
        variants: dict[int, list[dict]] = defaultdict(list)
        for r in members:
            variants[r["text_variant"]].append(r)

        def flags(prefix: str, geo: str, hkey: str, amax: str, amin: str) -> dict:
            f = {
                f"{prefix}lithology": lithology_conflict(r[geo] for r in members),
                f"{prefix}lithology_coarse": lithology_conflict(
                    coarse(r[hkey]) for r in members
                ),
                f"{prefix}age": age_conflict((r[amax], r[amin]) for r in members),
            }
            f[f"{prefix}lithology_in_variant"] = any(
                lithology_conflict(r[geo] for r in vr) for vr in variants.values()
            )
            f[f"{prefix}age_in_variant"] = any(
                age_conflict((r[amax], r[amin]) for r in vr) for vr in variants.values()
            )
            return f

        entry = {
            "group_id": gid,
            "publisher": members[0]["publisher"],
            "group_kind": members[0]["group_kind"],
            "members": len(members),
            "variants": len(variants),
        }
        entry.update(
            flags("own_", "own_geomaterial", "own_hkey", "own_age_max", "own_age_min")
        )
        entry.update(
            flags(
                "resolved_",
                "geomaterial_std",
                "geomaterial_std_hkey",
                "age_max_ma",
                "age_min_ma",
            )
        )
        entry["codes"] = sorted({r["unit_code_norm"] for r in members})
        entry["own_geomaterials"] = dict(
            Counter(r["own_geomaterial"] or "-" for r in members)
        )
        entry["own_ages"] = dict(
            Counter(
                f"{r['own_age_max_name'] or '?'}-{r['own_age_min_name'] or '?'}"
                for r in members
                if r["own_age_max"] is not None
            )
        )
        out.append(entry)
    return out


CONFLICT_KEYS = (
    "own_lithology",
    "own_lithology_coarse",
    "own_lithology_in_variant",
    "own_age",
    "own_age_in_variant",
    "resolved_lithology",
    "resolved_lithology_in_variant",
    "resolved_age",
    "resolved_age_in_variant",
)


def conflict_summary(entries: list[dict]) -> dict:
    by_pub: dict[str, Counter] = defaultdict(Counter)
    total: Counter = Counter()
    for e in entries:
        for c in (by_pub[e["publisher"]], total):
            c["groups"] += 1
            for k in CONFLICT_KEYS:
                c[k] += bool(e[k])
    return {
        "total": dict(total),
        "by_publisher": {
            p: dict(c)
            for p, c in sorted(by_pub.items(), key=lambda kv: -kv[1]["groups"])
        },
    }


def cmd_report(args) -> dict:
    where, params = scope(args) if (args.publisher or args.dataset_id) else ("TRUE", {})
    engine = _engine()
    with engine.connect() as conn:
        coverage = dict(
            conn.execute(
                text(COVERAGE_SQL.format(scope=where)),
                {**params, "mv": C.METHOD_VERSION},
            )
            .mappings()
            .one()
        )
        reasons: dict[str, dict] = defaultdict(dict)
        for r in conn.execute(text(REASONS_SQL.format(scope=where)), params).mappings():
            reasons[r["publisher"]][r["reason"]] = r["n"]
        rows = [
            dict(r)
            for r in conn.execute(
                text(CONFLICT_SQL.format(scope=where)), params
            ).mappings()
        ]
    entries = group_conflicts(rows)
    if args.conflicts_csv:
        cols = (
            ("group_id", "publisher", "group_kind", "members", "variants", "codes")
            + CONFLICT_KEYS
            + ("own_geomaterials", "own_ages")
        )
        with open(args.conflicts_csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for e in entries:
                if any(e[k] for k in CONFLICT_KEYS):
                    w.writerow(
                        {
                            **e,
                            "codes": " ".join(e["codes"]),
                            "own_geomaterials": json.dumps(e["own_geomaterials"]),
                            "own_ages": json.dumps(e["own_ages"]),
                        }
                    )
    coverage["acceptance_every_multi_copy_variant_picked"] = (
        coverage["multi_copy_without_pick"] == 0
    )
    return {
        "coverage": coverage,
        "reasons_by_publisher": dict(reasons),
        "conflicts": conflict_summary(entries),
        **({"conflicts_csv": str(args.conflicts_csv)} if args.conflicts_csv else {}),
    }


# ---------------------------------------------------------------------------
# review / apply-review
# ---------------------------------------------------------------------------


def copy_rows(
    groups: list[GroupPicks], members: list[dict], only_differing: bool = True
) -> dict[tuple[int, int], list[dict]]:
    """Review rows per (group, variant): one per copy, canonical first."""
    info = {(str(r["dataset_id"]), r["unit_code_norm"]): r for r in members}
    by_gv: dict[tuple[int, int], list[tuple[str, str]]] = defaultdict(list)
    for k, r in info.items():
        if r["map_unit_id"] is not None:
            by_gv[(r["group_id"], int(r["text_variant"]))].append(k)
    out: dict[tuple[int, int], list[dict]] = {}
    for g in groups:
        for v in g.variants:
            p = v.pick
            copies = by_gv[(g.group_id, v.text_variant)]
            if len(copies) < 2:
                continue
            if (
                only_differing
                and len({C.normalize(info[k]["description"]) for k in copies}) < 2
            ):
                continue
            rows = []
            for k in sorted(copies, key=lambda k: (k != p.canonical.key, k)):
                r = info[k]
                q = p.quality.get(k)
                rows.append(
                    {
                        "group_id": g.group_id,
                        "publisher": g.publisher,
                        "text_variant": v.text_variant,
                        "members": v.members,
                        "dataset_id": k[0],
                        "unit_code_norm": k[1],
                        "title": r["title"],
                        "publication_date": r["publication_date"],
                        "description_source": r["description_source"],
                        "quality": q.score if q else "",
                        "quality_summary": q.summary() if q else "",
                        "is_canonical": "yes" if k == p.canonical.key else "",
                        "reason": p.reason if k == p.canonical.key else "",
                        "reason_detail": p.detail if k == p.canonical.key else "",
                        "description": r["description"],
                        "manual_canonical": "x"
                        if r.get("manual_at") is not None
                        else "",
                    }
                )
            out[(g.group_id, v.text_variant)] = rows
    return out


def cmd_review(args) -> dict:
    where, params = scope(args) if (args.publisher or args.dataset_id) else ("TRUE", {})
    engine = _engine()
    with engine.connect() as conn:
        lexicon = load_lexicon(conn)
        members = load_members(conn, where, params)
    groups = build_picks(members, lexicon)
    by_variant = copy_rows(groups, members, only_differing=not args.all_variants)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=REVIEW_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for rows in by_variant.values():
            w.writerows(rows)
    return {
        "variants": len(by_variant),
        "rows": sum(len(r) for r in by_variant.values()),
        "out": str(args.out),
    }


def read_choices(path: Path) -> tuple[list[dict], list[dict]]:
    """(set, clear): review rows marked x (or any other mark) and rows marked -."""
    sets, clears = [], []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            mark = (r.get("manual_canonical") or "").strip()
            if mark == "-":
                clears.append(r)
            elif mark:
                sets.append(r)
    return sets, clears


def cmd_apply_review(args) -> dict:
    sets, clears = read_choices(args.path)
    engine = _engine()
    errors, touched = [], set()
    with engine.begin() as conn:
        for r in clears:
            conn.execute(
                text("""
                DELETE FROM unit_canonical_choice
                 WHERE dataset_id = CAST(:d AS uuid) AND unit_code_norm = :c
            """),
                {"d": r["dataset_id"], "c": r["unit_code_norm"]},
            )
            gid = conn.execute(
                text("""
                SELECT group_id FROM unit_group_member
                 WHERE dataset_id = CAST(:d AS uuid) AND unit_code_norm = :c
            """),
                {"d": r["dataset_id"], "c": r["unit_code_norm"]},
            ).scalar()
            if gid is not None:
                touched.add(gid)
        for r in sets:
            m = (
                conn.execute(
                    text("""
                SELECT group_id, text_variant FROM unit_group_member
                 WHERE dataset_id = CAST(:d AS uuid) AND unit_code_norm = :c
            """),
                    {"d": r["dataset_id"], "c": r["unit_code_norm"]},
                )
                .mappings()
                .first()
            )
            if m is None:
                errors.append(
                    {
                        "dataset_id": r["dataset_id"],
                        "unit_code_norm": r["unit_code_norm"],
                        "error": "not in any unit group (rerun group_units.py?)",
                    }
                )
                continue
            # One choice per variant: the new one replaces its siblings'.
            conn.execute(
                text("""
                DELETE FROM unit_canonical_choice ch
                 USING unit_group_member x
                 WHERE x.group_id = :g AND x.text_variant = :tv
                   AND ch.dataset_id = x.dataset_id AND ch.unit_code_norm = x.unit_code_norm
            """),
                {"g": m["group_id"], "tv": m["text_variant"]},
            )
            conn.execute(
                text("""
                INSERT INTO unit_canonical_choice (dataset_id, unit_code_norm, note)
                VALUES (CAST(:d AS uuid), :c, :note)
                ON CONFLICT (dataset_id, unit_code_norm)
                DO UPDATE SET note = EXCLUDED.note, updated_at = NOW()
            """),
                {
                    "d": r["dataset_id"],
                    "c": r["unit_code_norm"],
                    "note": (r.get("note") or "").strip() or None,
                },
            )
            touched.add(m["group_id"])
    out = {"set": len(sets) - len(errors), "cleared": len(clears), "errors": errors}
    if touched:
        out["repicked"] = run_scope(
            engine, "g.id = ANY(CAST(:gids AS int[]))", {"gids": sorted(touched)}
        )
    return out


# ---------------------------------------------------------------------------
# sample / evaluate (the hand check)
# ---------------------------------------------------------------------------


def stratum(rows: list[dict]) -> str:
    srcs = {r["description_source"] for r in rows}
    if "pdf_ocr" in srcs:
        return "ocr"
    if srcs & PDF_SOURCES:
        return "pdf"
    return "structured"


def draw_sample(by_variant: dict, n: int, seed: int) -> list[tuple[str, list[dict]]]:
    """``n`` variants, split by SAMPLE_WEIGHTS; a stratum short of its share
    gives the rest to the others."""
    strata: dict[str, list] = defaultdict(list)
    for key in sorted(by_variant):
        strata[stratum(by_variant[key])].append(key)
    rng = random.Random(seed)
    for keys in strata.values():
        rng.shuffle(keys)
    quota = {s: round(n * w) for s, w in SAMPLE_WEIGHTS.items()}
    picked: list[tuple[str, tuple]] = []
    for s, q in quota.items():
        picked += [(s, k) for k in strata[s][:q]]
    spare = [(s, k) for s in SAMPLE_WEIGHTS for k in strata[s][quota[s] :]]
    rng.shuffle(spare)
    picked += spare[: max(0, n - len(picked))]
    return [(s, by_variant[k]) for s, k in picked[:n]]


def cmd_sample(args) -> dict:
    where, params = scope(args) if (args.publisher or args.dataset_id) else ("TRUE", {})
    engine = _engine()
    with engine.connect() as conn:
        lexicon = load_lexicon(conn)
        members = load_members(conn, where, params)
    groups = build_picks(members, lexicon)
    by_variant = copy_rows(groups, members, only_differing=True)
    sample = draw_sample(by_variant, args.n, args.seed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=SAMPLE_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for s, rows in sample:
            w.writerows({**r, "stratum": s} for r in rows)
    return {
        "population": dict(Counter(stratum(r) for r in by_variant.values())),
        "sampled": dict(Counter(s for s, _ in sample)),
        "out": str(args.out),
    }


def evaluate_rows(rows: list[dict]) -> dict:
    """Share of canonical rows marked pick_ok y, overall and by stratum."""
    tally: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        if (r.get("is_canonical") or "").strip() != "yes":
            continue
        ok = (r.get("pick_ok") or "").strip().lower()[:1]
        s = r.get("stratum") or "all"
        if ok in ("y", "n"):
            tally[s][ok] += 1
        else:
            tally[s]["unlabelled"] += 1
    y = sum(c["y"] for c in tally.values())
    labelled = y + sum(c["n"] for c in tally.values())
    return {
        "labelled": labelled,
        "ok": y,
        "share_ok": round(y / labelled, 3) if labelled else None,
        "target>=0.90": (y / labelled >= 0.90) if labelled else None,
        "by_stratum": {
            s: {
                **dict(c),
                "share_ok": round(c["y"] / (c["y"] + c["n"]), 3)
                if c["y"] + c["n"]
                else None,
            }
            for s, c in sorted(tally.items())
        },
    }


def cmd_evaluate(args) -> dict:
    with open(args.path, newline="", encoding="utf-8-sig") as fh:
        return evaluate_rows(list(csv.DictReader(fh)))


# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def scope_flags(p, required: bool):
        g = p.add_mutually_exclusive_group(required=required)
        g.add_argument("--publisher", help="dataset.publisher, exactly")
        g.add_argument("--dataset-id", help="the groups this dataset's units are in")
        if required:
            g.add_argument("--group-id", type=int, nargs="+")
            g.add_argument("--all", action="store_true", help="every group")

    p = sub.add_parser("run", help="pick canonical rows and group labels")
    scope_flags(p, required=True)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--picks-csv", type=Path, help="write every pick here")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("report", help="coverage, reasons and the conflict report")
    scope_flags(p, required=False)
    p.add_argument(
        "--conflicts-csv", type=Path, help="write the conflicting groups here"
    )
    p.set_defaults(func=cmd_report)

    p = sub.add_parser(
        "review", help="CSV of the copies of every variant whose copies differ"
    )
    scope_flags(p, required=False)
    p.add_argument("--out", type=Path, default=REVIEW_DIR / "canonical_review.csv")
    p.add_argument(
        "--all-variants",
        action="store_true",
        help="also variants whose copies are the same text",
    )
    p.set_defaults(func=cmd_review)

    p = sub.add_parser(
        "apply-review", help="store manual_canonical choices and re-pick"
    )
    p.add_argument("path", type=Path)
    p.set_defaults(func=cmd_apply_review)

    p = sub.add_parser(
        "sample", help="variants to hand-check, weighted toward PDF and OCR"
    )
    scope_flags(p, required=False)
    p.add_argument("--n", type=int, default=50)
    p.add_argument("--seed", type=int, default=221)
    p.add_argument("--out", type=Path, default=REVIEW_DIR / "canonical_sample.csv")
    p.set_defaults(func=cmd_sample)

    p = sub.add_parser("evaluate", help="share of hand-checked picks marked pick_ok y")
    p.add_argument("path", type=Path)
    p.set_defaults(func=cmd_evaluate)

    args = ap.parse_args(argv)
    print(json.dumps(args.func(args), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
