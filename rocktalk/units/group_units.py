"""Group one publisher's occurrences of a map unit across neighboring sheets (#220).

Fills ``unit_group`` and ``unit_group_member`` (migrations/026_unit_group.sql)
from ``map_unit_best``; ``map_unit`` itself never changes. The rules are in
unit_grouping.py. Postgres only: no parquet or S3 reads.

Run:
    uv run python rocktalk/units/group_units.py run --publisher 'Colorado Geological Survey'
    uv run python rocktalk/units/group_units.py run --dataset-id <uuid>   # that dataset's publisher
    uv run python rocktalk/units/group_units.py run --all [--dry-run] [--pairs-csv review/unit_pairs.csv]
    uv run python rocktalk/units/group_units.py report [--publisher P]
    uv run python rocktalk/units/group_units.py sample --per-cell 6 --out review/unit_group_sample.csv
    uv run python rocktalk/units/group_units.py evaluate rocktalk/units/unit_group_labels.csv
    uv run python rocktalk/units/group_units.py apply-review review/unit_pair_verdicts.csv

A run rebuilds every group of the publishers it covers, in one transaction
per publisher. A rebuilt group keeps its id when its anchor occurrence is
the same, and keeps ``canonical_map_unit_id`` (#221) when that row is still
one of its members. Rerun after a re-ingest, new PDF rows or a harmonize
pass, scoped to the publisher.

Verdicts (``unit_pair_verdict``) are keyed on the pair of occurrences, so
they survive reruns and re-ingests. ``apply-review`` loads them from a CSV
with dataset_id_a, unit_code_norm_a, dataset_id_b, unit_code_norm_b and
``verdict`` (or ``label``): same_text, same_unit, different_unit, or
``clear`` to delete one.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

if __package__ in (
    None,
    "",
):  # run as rocktalk/units/group_units.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from units import unit_grouping as U

log = logging.getLogger("group_units")

REVIEW_DIR = Path(__file__).resolve().parents[2] / "review"
LABELS = Path(__file__).resolve().parent / "unit_group_labels.csv"

ROWS_SQL = """
    SELECT m.id AS map_unit_id, m.dataset_id, m.unit_code_norm, m.unit_code_raw, m.name,
           m.full_name, m.description, m.description_source,
           d.publisher, d.title, d.map_scale, d.bbox_minx, d.bbox_miny, d.bbox_maxx, d.bbox_maxy
      FROM map_unit_best m JOIN dataset d ON d.id = m.dataset_id
     WHERE d.status = 'ingested' AND d.bbox_minx IS NOT NULL AND d.publisher IS NOT NULL
       AND {where}
"""


def _engine():
    load_dotenv()
    conn = os.getenv("CONNECTION_STRING")
    if not conn:
        raise SystemExit("CONNECTION_STRING env var is required")
    return create_engine(conn)


def load_rows(conn, publishers: list[str] | None) -> list[dict]:
    """map_unit_best rows of ingested datasets with a bbox, for ``publishers``
    (None: every publisher)."""
    if publishers is None:
        sql, params = ROWS_SQL.format(where="TRUE"), {}
    else:
        sql, params = (
            ROWS_SQL.format(where="d.publisher = ANY(:pubs)"),
            {"pubs": publishers},
        )
    return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def load_verdicts(conn, publishers: list[str] | None) -> dict[tuple, str]:
    sql = """
        SELECT v.dataset_id_a, v.unit_code_norm_a, v.dataset_id_b, v.unit_code_norm_b, v.verdict
          FROM unit_pair_verdict v JOIN dataset d ON d.id = v.dataset_id_a
    """
    params = {}
    if publishers is not None:
        sql += " WHERE d.publisher = ANY(:pubs)"
        params["pubs"] = publishers
    return {
        ((str(r[0]), r[1]), (str(r[2]), r[3])): r[4]
        for r in conn.execute(text(sql), params)
    }


def resolve_publishers(conn, args) -> list[str] | None:
    if getattr(args, "all", False):
        return None
    pubs = list(args.publisher or [])
    for did in args.dataset_id or []:
        p = conn.execute(
            text("SELECT publisher FROM dataset WHERE id = CAST(:id AS uuid)"),
            {"id": did},
        ).scalar()
        if p is None:
            raise SystemExit(f"dataset {did}: not found, or no publisher")
        log.info("dataset %s -> publisher %r (its groups are rebuilt)", did, p)
        pubs.append(p)
    if not pubs:
        raise SystemExit("give --publisher, --dataset-id or --all")
    return sorted(set(pubs))


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def outcome(pair: U.Pair, where: dict[tuple, tuple[int, int]]) -> str:
    """'same_variant', 'same_group' or 'apart' after grouping."""
    a, b = where.get(pair.a.key), where.get(pair.b.key)
    if a is None or b is None or a[0] != b[0]:
        return "apart"
    return "same_variant" if a[1] == b[1] else "same_group"


def placement(groups: list[U.Group]) -> dict[tuple, tuple[int, int]]:
    """occurrence key -> (index of its group, text variant)."""
    return {
        m.occ.key: (i, m.text_variant) for i, g in enumerate(groups) for m in g.members
    }


def summarize(groups: list[U.Group], pairs: list[U.Pair]) -> dict[str, dict]:
    """Per publisher: candidate pairs by link kind, groups, occurrences
    grouped, members by how they joined."""
    out: dict[str, dict] = defaultdict(
        lambda: {
            "candidate_pairs": 0,
            "links": Counter(),
            "groups": 0,
            "groups_same_text": 0,
            "groups_same_unit": 0,
            "occurrences_grouped": 0,
            "joined_by": Counter(),
            "relation": Counter(),
            "largest_group": 0,
        }
    )
    for p in pairs:
        s = out[p.a.publisher]
        s["candidate_pairs"] += 1
        s["links"][p.kind or "none"] += 1
    for g in groups:
        s = out[g.publisher]
        s["groups"] += 1
        s[f"groups_{g.kind}"] += 1
        s["occurrences_grouped"] += len(g.members)
        s["largest_group"] = max(s["largest_group"], len(g.members))
        for m in g.members:
            s["joined_by"][m.joined_by or "anchor"] += 1
            if m.relation:
                s["relation"][m.relation] += 1
    return {
        k: {kk: dict(vv) if isinstance(vv, Counter) else vv for kk, vv in v.items()}
        for k, v in sorted(out.items())
    }


PAIR_COLUMNS = (
    "publisher",
    "unit_code_norm",
    "dataset_id_a",
    "dataset_id_b",
    "title_a",
    "title_b",
    "scale_a",
    "scale_b",
    "relation",
    "same_scale",
    "source_a",
    "source_b",
    "name_a",
    "name_b",
    "names_agree",
    "words_a",
    "words_b",
    "sim",
    "band",
    "verdict",
    "link",
    "outcome",
)


def pair_row(p: U.Pair, titles: dict, where: dict | None = None) -> dict:
    return {
        "publisher": p.a.publisher,
        "unit_code_norm": p.a.unit_code_norm,
        "dataset_id_a": p.a.dataset_id,
        "dataset_id_b": p.b.dataset_id,
        "unit_code_norm_a": p.a.unit_code_norm,
        "unit_code_norm_b": p.b.unit_code_norm,
        "title_a": titles.get(p.a.dataset_id),
        "title_b": titles.get(p.b.dataset_id),
        "scale_a": p.a.scale,
        "scale_b": p.b.scale,
        "relation": p.relation,
        "same_scale": p.same_scale,
        "source_a": p.a.description_source,
        "source_b": p.b.description_source,
        "name_a": p.a.name,
        "name_b": p.b.name,
        "names_agree": p.names,
        "words_a": p.a.n_words,
        "words_b": p.b.n_words,
        "sim": p.sim,
        "band": U.sim_band(p),
        "verdict": p.verdict,
        "link": p.kind,
        "outcome": outcome(p, where) if where is not None else None,
    }


def write_pairs_csv(path: Path, pairs: list[U.Pair], titles: dict, where: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=PAIR_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for p in sorted(pairs, key=lambda p: (p.a.publisher, p.key)):
            w.writerow(pair_row(p, titles, where))


def write_groups(conn, publisher: str, groups: list[U.Group]) -> dict:
    """Replace ``publisher``'s groups with ``groups``. A group whose anchor
    occurrence anchored an old group takes that group's id and created_at,
    and its canonical_map_unit_id when that row is still a member."""
    old = {
        (str(r.dataset_id), r.unit_code_norm): (
            r.id,
            r.canonical_map_unit_id,
            r.created_at,
        )
        for r in conn.execute(
            text("""
               SELECT g.id, g.canonical_map_unit_id, g.created_at, m.dataset_id, m.unit_code_norm
                 FROM unit_group g
                 JOIN unit_group_member m ON m.group_id = g.id AND m.joined_by IS NULL
                WHERE g.publisher = :p"""),
            {"p": publisher},
        )
    }
    canon_ids = [str(c) for _, c, _ in old.values() if c is not None]
    canon_occ = {}
    if canon_ids:
        canon_occ = {
            str(r.id): (str(r.dataset_id), r.unit_code_norm)
            for r in conn.execute(
                text(
                    "SELECT id, dataset_id, unit_code_norm FROM map_unit WHERE id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"ids": canon_ids},
            )
        }
    conn.execute(text("DELETE FROM unit_group WHERE publisher = :p"), {"p": publisher})
    if not groups:
        return {"groups": 0, "ids_kept": 0, "canonical_kept": 0}

    n_new = sum(1 for g in groups if g.anchor.key not in old)
    new_ids = (
        [
            r[0]
            for r in conn.execute(
                text(
                    "SELECT nextval(pg_get_serial_sequence('unit_group', 'id')) FROM generate_series(1, :n)"
                ),
                {"n": n_new},
            )
        ]
        if n_new
        else []
    )
    group_rows, member_rows = [], []
    kept = canon_kept = 0
    for g in groups:
        if g.anchor.key in old:
            gid, canon, created = old[g.anchor.key]
            kept += 1
            if canon is not None and canon_occ.get(str(canon)) not in g.member_keys:
                canon = None
            canon_kept += canon is not None
        else:
            gid, canon, created = new_ids.pop(), None, None
        group_rows.append(
            {
                "id": gid,
                "publisher": publisher,
                "kind": g.kind,
                "canon": canon,
                "n": len(g.members),
                "v": U.METHOD_VERSION,
                "created": created,
            }
        )
        for m in g.members:
            member_rows.append(
                {
                    "gid": gid,
                    "did": m.occ.dataset_id,
                    "code": m.occ.unit_code_norm,
                    "tv": m.text_variant,
                    "jb": m.joined_by,
                    "score": m.score,
                    "rel": m.relation,
                    "ss": m.same_scale,
                    "vdid": m.via.dataset_id if m.via else None,
                    "vcode": m.via.unit_code_norm if m.via else None,
                }
            )
    conn.execute(
        text("""
        INSERT INTO unit_group (id, publisher, kind, canonical_map_unit_id, member_count, method_version,
                                created_at)
        VALUES (:id, :publisher, :kind, CAST(:canon AS uuid), :n, :v,
                coalesce(CAST(:created AS timestamp), NOW()))"""),
        group_rows,
    )
    conn.execute(
        text("""
        INSERT INTO unit_group_member (group_id, dataset_id, unit_code_norm, text_variant, joined_by,
                                       score, relation, same_scale, via_dataset_id, via_unit_code_norm)
        VALUES (:gid, CAST(:did AS uuid), :code, :tv, :jb, :score, :rel, :ss,
                CAST(:vdid AS uuid), :vcode)"""),
        member_rows,
    )
    return {"groups": len(groups), "ids_kept": kept, "canonical_kept": canon_kept}


def cmd_run(args) -> dict:
    t0 = time.time()
    engine = _engine()
    with engine.connect() as conn:
        pubs = resolve_publishers(conn, args)
        rows = load_rows(conn, pubs)
        verdicts = {} if args.no_verdicts else load_verdicts(conn, pubs)
    log.info("%d occurrences, %d verdicts", len(rows), len(verdicts))
    occs = [U.Occurrence.from_row(r) for r in rows]
    pairs = U.candidate_pairs(occs)
    groups = U.build_groups(occs, pairs, verdicts)
    t_built = time.time() - t0
    log.info("%d candidate pairs, %d groups (%.1f s)", len(pairs), len(groups), t_built)
    titles = {str(r["dataset_id"]): r["title"] for r in rows}
    if args.pairs_csv:
        write_pairs_csv(args.pairs_csv, pairs, titles, placement(groups))
    by_pub: dict[str, list[U.Group]] = defaultdict(list)
    for g in groups:
        by_pub[g.publisher].append(g)
    written = {}
    if not args.dry_run:
        for pub in pubs if pubs is not None else sorted({o.publisher for o in occs}):
            with engine.begin() as conn:
                written[pub] = write_groups(conn, pub, by_pub.get(pub, []))
    return {
        "dry_run": args.dry_run,
        "method_version": U.METHOD_VERSION,
        "occurrences": len(occs),
        "candidate_pairs": len(pairs),
        "groups": len(groups),
        "occurrences_grouped": sum(len(g.members) for g in groups),
        "seconds_build": round(t_built, 1),
        "seconds_total": round(time.time() - t0, 1),
        "pairs_csv": str(args.pairs_csv) if args.pairs_csv else None,
        "written": written or None,
        "by_publisher": summarize(groups, pairs),
    }


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


def cmd_report(args) -> dict:
    where, params = "", {}
    if args.publisher:
        where, params = "WHERE g.publisher = ANY(:pubs)", {"pubs": args.publisher}
    with _engine().connect() as conn:
        rows = conn.execute(
            text(f"""
            SELECT g.publisher,
                   count(DISTINCT g.id) AS groups,
                   count(DISTINCT g.id) FILTER (WHERE g.kind = 'same_text') AS groups_same_text,
                   count(DISTINCT g.id) FILTER (WHERE g.kind = 'same_unit') AS groups_same_unit,
                   count(*) AS occurrences_grouped,
                   count(*) FILTER (WHERE m.joined_by = 'identical') AS joined_identical,
                   count(*) FILTER (WHERE m.joined_by = 'near_duplicate') AS joined_near_duplicate,
                   count(*) FILTER (WHERE m.joined_by = 'same_unit') AS joined_same_unit,
                   count(*) FILTER (WHERE m.joined_by = 'manual') AS joined_manual,
                   count(*) FILTER (WHERE m.relation = 'overlaps') AS joined_overlapping,
                   count(DISTINCT g.id) FILTER (WHERE g.canonical_map_unit_id IS NOT NULL) AS with_canonical,
                   max(g.member_count) AS largest_group,
                   min(g.method_version) AS method_version,
                   max(g.updated_at) AS built_at
              FROM unit_group g JOIN unit_group_member m ON m.group_id = g.id
              {where}
             GROUP BY g.publisher ORDER BY g.publisher"""),
            params,
        ).mappings()
        by_pub = {
            r["publisher"]: {k: v for k, v in r.items() if k != "publisher"}
            for r in rows
        }
        n_verdicts = conn.execute(
            text("SELECT verdict, count(*) FROM unit_pair_verdict GROUP BY 1")
        ).all()
    return {
        "by_publisher": by_pub,
        "verdicts": dict(n_verdicts),
        "total_groups": sum(v["groups"] for v in by_pub.values()),
        "total_occurrences_grouped": sum(
            v["occurrences_grouped"] for v in by_pub.values()
        ),
    }


# ---------------------------------------------------------------------------
# sample / evaluate
# ---------------------------------------------------------------------------

SAMPLE_PUBLISHERS = {
    "Arizona Geological Survey": "AZGS",
    "Utah Geological Survey": "UGS",
    "Oklahoma Geological Survey": "OGS",
    "Colorado Geological Survey": "CGS-CO",
    "South Dakota Geological Survey": "SDGS",
    "Vermont Geological Survey": "VGS",
    "U.S. Geological Survey": "USGS",
}
LABEL_VALUES = ("same_text", "same_unit", "different_unit")
SAMPLE_COLUMNS = (
    "pair_id",
    "publisher",
    "unit_code_norm",
    "dataset_id_a",
    "unit_code_norm_a",
    "dataset_id_b",
    "unit_code_norm_b",
    "title_a",
    "title_b",
    "scale_a",
    "scale_b",
    "relation",
    "source_a",
    "source_b",
    "name_a",
    "name_b",
    "full_name_a",
    "full_name_b",
    "description_a",
    "description_b",
    "label",
    "label_notes",
)


def sample_stratum(p: U.Pair) -> str:
    """similarity band x publisher (the seven of #219's checks, else 'other')."""
    return f"{U.sim_band(p)}/{SAMPLE_PUBLISHERS.get(p.a.publisher, 'other')}"


def stratified_pairs(
    pairs: list[U.Pair], per_cell: int, seed: int
) -> tuple[list[U.Pair], dict]:
    """Up to ``per_cell`` pairs from every band x publisher cell (equal, not
    proportional, so small bands are measured too); the population per cell
    goes with it for weighted rates."""
    cells: dict[str, list[U.Pair]] = defaultdict(list)
    for p in pairs:
        cells[sample_stratum(p)].append(p)
    rng = random.Random(seed)
    picked = []
    for k in sorted(cells):
        members = sorted(cells[k], key=lambda p: p.key)
        picked.extend(rng.sample(members, min(per_cell, len(members))))
    return picked, {k: len(v) for k, v in sorted(cells.items())}


def pair_id(p: U.Pair) -> str:
    return f"{p.a.dataset_id[:8]}:{p.a.unit_code_norm}~{p.b.dataset_id[:8]}:{p.b.unit_code_norm}"


def cmd_sample(args) -> dict:
    with _engine().connect() as conn:
        rows = load_rows(conn, args.publisher or None)
    by_id = {str(r["map_unit_id"]): r for r in rows}
    occs = [U.Occurrence.from_row(r) for r in rows]
    pairs = U.candidate_pairs(occs)
    picked, population = stratified_pairs(pairs, args.per_cell, args.seed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=SAMPLE_COLUMNS)
        w.writeheader()
        rng = random.Random(args.seed + 1)
        for p in rng.sample(
            picked, len(picked)
        ):  # shuffled: the order doesn't give the band away
            ra, rb = by_id[p.a.map_unit_id], by_id[p.b.map_unit_id]
            w.writerow(
                {
                    "pair_id": pair_id(p),
                    "publisher": p.a.publisher,
                    "unit_code_norm": p.a.unit_code_norm,
                    "dataset_id_a": p.a.dataset_id,
                    "unit_code_norm_a": p.a.unit_code_norm,
                    "dataset_id_b": p.b.dataset_id,
                    "unit_code_norm_b": p.b.unit_code_norm,
                    "title_a": ra["title"],
                    "title_b": rb["title"],
                    "scale_a": p.a.scale,
                    "scale_b": p.b.scale,
                    "relation": p.relation,
                    "source_a": p.a.description_source,
                    "source_b": p.b.description_source,
                    "name_a": p.a.name,
                    "name_b": p.b.name,
                    "full_name_a": p.a.full_name,
                    "full_name_b": p.b.full_name,
                    "description_a": (ra["description"] or "")[: args.max_chars],
                    "description_b": (rb["description"] or "")[: args.max_chars],
                }
            )
    sidecar = strata_path(args.out)
    sidecar.write_text(
        json.dumps(
            {
                "population": population,
                "pairs": {pair_id(p): sample_stratum(p) for p in picked},
            },
            indent=1,
        )
    )
    return {
        "population": len(pairs),
        "sampled": len(picked),
        "out": str(args.out),
        "strata_file": str(sidecar),
        "cells": population,
    }


def strata_path(path: Path) -> Path:
    return path.with_name(path.stem + ".strata.json")


def read_labels(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = [r for r in csv.DictReader(fh) if (r.get("label") or "").strip()]
    for r in rows:
        r["label"] = r["label"].strip()
        if r["label"] not in LABEL_VALUES:
            raise SystemExit(
                f"{r.get('pair_id')}: label {r['label']!r} is not one of {LABEL_VALUES}"
            )
    return rows


def score_labels(
    labels: list[dict], pairs: dict[tuple, U.Pair], where: dict
) -> list[dict]:
    """Each labelled pair with its link kind and its outcome after grouping."""
    out = []
    for r in labels:
        ka = (r["dataset_id_a"], r.get("unit_code_norm_a") or r["unit_code_norm"])
        kb = (r["dataset_id_b"], r.get("unit_code_norm_b") or r["unit_code_norm"])
        key = (ka, kb) if ka < kb else (kb, ka)
        p = pairs.get(key)
        res = {
            "pair_id": r.get("pair_id"),
            "label": r["label"],
            "found": p is not None,
            "stratum": None,
            "link": None,
            "outcome": "apart",
            "publisher": r.get("publisher"),
        }
        if p is not None:
            res.update(
                stratum=sample_stratum(p), link=p.kind, outcome=outcome(p, where)
            )
        out.append(res)
    return out


def _ratio(num: float, den: float):
    return round(num / den, 3) if den else None


def _weighted(rows: list[dict], population: dict | None, hit, sel) -> float | None:
    """Population-weighted share of ``hit`` among rows passing ``sel``: each
    sampled pair stands for population/sampled pairs of its cell."""
    if not population:
        return None
    sampled = Counter(r["stratum"] for r in rows)
    num = den = 0.0
    for r in rows:
        if r["stratum"] is None or not sel(r):
            continue
        w = population.get(r["stratum"], 0) / sampled[r["stratum"]]
        den += w
        num += w * bool(hit(r))
    return _ratio(num, den)


def metrics(scored: list[dict], population: dict | None = None) -> dict:
    """Precision and recall of links and of the final grouping."""
    text_link = lambda r: r["link"] in U.TEXT_KINDS  # noqa: E731
    same_text = lambda r: r["label"] == "same_text"  # noqa: E731
    one_unit = lambda r: r["label"] != "different_unit"  # noqa: E731
    grouped = lambda r: r["outcome"] != "apart"  # noqa: E731

    def block(sel, hit):
        rows = [r for r in scored if sel(r)]
        return {
            "n": len(rows),
            "correct": sum(1 for r in rows if hit(r)),
            "rate": _ratio(sum(1 for r in rows if hit(r)), len(rows)),
            "weighted": _weighted(scored, population, hit, sel),
        }

    out = {
        "labelled": len(scored),
        "not_candidates": sum(1 for r in scored if not r["found"]),
        "labels": dict(Counter(r["label"] for r in scored)),
        "precision": {
            "identical": block(lambda r: r["link"] == "identical", same_text),
            "near_duplicate": block(lambda r: r["link"] == "near_duplicate", same_text),
            "text_links": block(text_link, same_text),
            "text_links_one_unit": block(text_link, one_unit),
            "same_unit": block(lambda r: r["link"] == "same_unit", one_unit),
            "manual": block(lambda r: r["link"] == "manual", one_unit),
            "same_variant": block(lambda r: r["outcome"] == "same_variant", same_text),
            "same_group_other_variant": block(
                lambda r: r["outcome"] == "same_group", one_unit
            ),
            "grouped": block(grouped, one_unit),
        },
        "recall": {
            "text_links": block(same_text, text_link),
            "same_variant": block(same_text, lambda r: r["outcome"] == "same_variant"),
            "grouped": block(one_unit, grouped),
            "same_unit_label_grouped": block(
                lambda r: r["label"] == "same_unit", grouped
            ),
        },
    }
    p = out["precision"]
    out["targets"] = {
        "text_links_precision>=0.98": (p["text_links"]["rate"] or 0) >= 0.98,
        "same_unit_precision>=0.95": (p["same_unit"]["rate"] or 0) >= 0.95,
    }
    by_pub: dict[str, list] = defaultdict(list)
    for r in scored:
        by_pub[(r["stratum"] or "?").split("/")[-1]].append(r)
    out["by_publisher"] = {
        k: {
            "n": len(v),
            "text_link_errors": sum(1 for r in v if text_link(r) and not same_text(r)),
            "same_unit_errors": sum(
                1 for r in v if r["link"] == "same_unit" and not one_unit(r)
            ),
            "grouped_errors": sum(1 for r in v if grouped(r) and not one_unit(r)),
            "missed_one_unit": sum(1 for r in v if one_unit(r) and not grouped(r)),
        }
        for k, v in sorted(by_pub.items())
    }
    out["errors"] = [
        r
        for r in scored
        if (r["outcome"] != "apart" or r["link"])
        and (
            (r["outcome"] == "same_variant" or text_link(r))
            and not same_text(r)
            or (grouped(r) or r["link"] == "same_unit")
            and not one_unit(r)
        )
    ]
    return out


def cmd_evaluate(args) -> dict:
    labels = read_labels(args.path)
    with _engine().connect() as conn:
        pubs = sorted({r["publisher"] for r in labels if r.get("publisher")}) or None
        rows = load_rows(conn, pubs)
        verdicts = load_verdicts(conn, pubs) if args.with_verdicts else {}
    occs = [U.Occurrence.from_row(r) for r in rows]
    pairs = U.candidate_pairs(occs)
    groups = U.build_groups(occs, pairs, verdicts)
    by_key = {p.key: p for p in pairs}
    scored = score_labels(labels, by_key, placement(groups))
    sidecar = strata_path(args.path)
    population = None
    if sidecar.exists():
        population = json.loads(sidecar.read_text())["population"]
    if args.scored_out:
        with open(args.scored_out, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(scored[0]))
            w.writeheader()
            w.writerows(scored)
    return metrics(scored, population)


# ---------------------------------------------------------------------------
# apply-review
# ---------------------------------------------------------------------------


def read_verdicts(path: Path) -> list[dict]:
    """Verdict rows from a CSV: the pair's keys and ``verdict`` (or ``label``)."""
    out = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            v = (r.get("verdict") or r.get("label") or "").strip()
            if not v:
                continue
            if v not in (*U.VERDICTS, "clear"):
                raise SystemExit(f"verdict {v!r}: use one of {U.VERDICTS} or 'clear'")
            ka = (
                r["dataset_id_a"].strip(),
                (r.get("unit_code_norm_a") or r["unit_code_norm"]).strip(),
            )
            kb = (
                r["dataset_id_b"].strip(),
                (r.get("unit_code_norm_b") or r["unit_code_norm"]).strip(),
            )
            if ka == kb:
                raise SystemExit(f"{ka}: a pair needs two occurrences")
            a, b = sorted((ka, kb))
            out.append(
                {
                    "da": a[0],
                    "ca": a[1],
                    "db": b[0],
                    "cb": b[1],
                    "verdict": v,
                    "note": (r.get("note") or r.get("label_notes") or "").strip()
                    or None,
                }
            )
    return out


def cmd_apply_review(args) -> dict:
    rows = read_verdicts(args.path)
    upsert = [r for r in rows if r["verdict"] != "clear"]
    clear = [r for r in rows if r["verdict"] == "clear"]
    with _engine().begin() as conn:
        if upsert:
            conn.execute(
                text("""
                INSERT INTO unit_pair_verdict (dataset_id_a, unit_code_norm_a, dataset_id_b,
                                               unit_code_norm_b, verdict, note)
                VALUES (CAST(:da AS uuid), :ca, CAST(:db AS uuid), :cb, :verdict, :note)
                ON CONFLICT (dataset_id_a, unit_code_norm_a, dataset_id_b, unit_code_norm_b)
                DO UPDATE SET verdict = EXCLUDED.verdict, note = EXCLUDED.note, updated_at = NOW()
            """),
                upsert,
            )
        if clear:
            conn.execute(
                text("""
                DELETE FROM unit_pair_verdict
                 WHERE dataset_id_a = CAST(:da AS uuid) AND unit_code_norm_a = :ca
                   AND dataset_id_b = CAST(:db AS uuid) AND unit_code_norm_b = :cb
            """),
                clear,
            )
        pubs = [
            r[0]
            for r in conn.execute(
                text(
                    "SELECT DISTINCT publisher FROM dataset WHERE id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"ids": sorted({r["da"] for r in rows})},
            )
        ]
    return {
        "upserted": len(upsert),
        "cleared": len(clear),
        "publishers": pubs,
        "next": "rerun group_units.py run --publisher for these publishers",
    }


# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="rebuild the groups of some publishers")
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument(
        "--publisher", action="append", help="dataset.publisher, exactly (repeatable)"
    )
    scope.add_argument(
        "--dataset-id", action="append", help="rebuild this dataset's publisher"
    )
    scope.add_argument("--all", action="store_true", help="every publisher")
    p.add_argument(
        "--dry-run", action="store_true", help="build and report, write nothing"
    )
    p.add_argument(
        "--pairs-csv",
        type=Path,
        help="write every candidate pair, its link and outcome",
    )
    p.add_argument(
        "--no-verdicts", action="store_true", help="ignore unit_pair_verdict"
    )
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("report", help="groups per publisher, from the tables")
    p.add_argument("--publisher", action="append")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser(
        "sample", help="neighbor pairs to hand-label, by similarity band x publisher"
    )
    p.add_argument("--per-cell", type=int, default=6)
    p.add_argument("--seed", type=int, default=220)
    p.add_argument(
        "--max-chars", type=int, default=1500, help="description characters per side"
    )
    p.add_argument("--publisher", action="append")
    p.add_argument("--out", type=Path, default=REVIEW_DIR / "unit_group_sample.csv")
    p.set_defaults(func=cmd_sample)

    p = sub.add_parser("evaluate", help="precision and recall against labelled pairs")
    p.add_argument("path", type=Path, nargs="?", default=LABELS)
    p.add_argument(
        "--with-verdicts",
        action="store_true",
        help="apply unit_pair_verdict first (off: labels applied as verdicts would "
        "score themselves)",
    )
    p.add_argument("--scored-out", type=Path)
    p.set_defaults(func=cmd_evaluate)

    p = sub.add_parser(
        "apply-review", help="load pair verdicts (manual merge or split)"
    )
    p.add_argument("path", type=Path)
    p.set_defaults(func=cmd_apply_review)

    args = ap.parse_args(argv)
    print(json.dumps(args.func(args), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
