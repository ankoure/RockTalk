"""Evaluation against a hand-labelled sample of map units (issue #12).

Workflow (see harmonize_units.py):

1. ``harmonize_units.py sample --n 100 --out sample.csv`` draws a sample
   stratified by schema family and archetype (A: database DMU / lookup
   table; B: GIS + PDF description; C: document only, as in #6) and writes
   the unit inputs plus empty ``gold_*`` columns.
2. A geologist fills ``gold_geomaterial`` (a GeoMaterialDict term) and
   ``gold_age_text`` (any age expression the parser reads, e.g. "late
   Pleistocene to Holocene") or ``gold_age_max_ma`` / ``gold_age_min_ma``.
3. ``harmonize_units.py evaluate sample.csv [--llm]`` re-runs the
   harmoniser on the sample inputs and reports:

   * GeoMaterial exact accuracy (target >= 0.85);
   * GeoMaterial parent-level accuracy: the prediction lies within the gold
     term's parent subtree (gold "Alluvial sediment, mostly coarse-grained",
     predicted "Alluvial sediment" counts);
   * age-interval overlap rate (target >= 0.90): predicted and gold intervals
     overlap;
   * the same per stratum and per method.

Units with no prediction count as wrong (coverage is reported separately).
"""

from __future__ import annotations

import csv
import random
from collections import defaultdict
from pathlib import Path

from harmonize import harmonize_unit
from harmonize.age import intervals_overlap, parse_age
from harmonize.geomaterial import Term, find_term, parent

TARGET_EXACT = 0.85
TARGET_AGE_OVERLAP = 0.90

INPUT_COLUMNS = (
    "map_unit_id", "dataset_id", "schema_family", "archetype", "description_source",
    "unit_code_raw", "unit_code_norm", "name", "full_name", "age_text",
    "geomaterial", "geomaterial_confidence", "description",
)
GOLD_COLUMNS = ("gold_geomaterial", "gold_age_text", "gold_age_max_ma", "gold_age_min_ma",
                "label_notes")


# ---------------------------------------------------------------------------
# Sampling
# ---------------------------------------------------------------------------

def stratum(row: dict) -> str:
    return f"{row.get('schema_family') or 'none'}/{row.get('archetype') or '?'}"


def allocate(sizes: dict[str, int], n: int) -> dict[str, int]:
    """At least one per stratum, the rest proportional (largest remainder)."""
    n = min(n, sum(sizes.values()))
    out = {k: min(1, s) for k, s in sizes.items()}
    left = n - sum(out.values())
    if left <= 0:
        return out
    room = {k: sizes[k] - out[k] for k in sizes}
    total = sum(room.values())
    quotas = {k: left * r / total for k, r in room.items()} if total else {}
    for k, q in quotas.items():
        out[k] += min(int(q), room[k])
    left = n - sum(out.values())
    for k in sorted(quotas, key=lambda k: quotas[k] - int(quotas[k]), reverse=True):
        if left <= 0:
            break
        if out[k] < sizes[k]:
            out[k] += 1
            left -= 1
    return out


def stratified_sample(rows: list[dict], n: int = 100, seed: int = 12) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[stratum(r)].append(r)
    quota = allocate({k: len(v) for k, v in groups.items()}, n)
    rng = random.Random(seed)
    out = []
    for k in sorted(groups):
        out.extend(rng.sample(groups[k], quota[k]))
    return out


def write_sample(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=[*INPUT_COLUMNS, *GOLD_COLUMNS], extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in INPUT_COLUMNS})


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def parent_match(pred: Term, gold: Term) -> bool:
    if pred == gold:
        return True
    gp = parent(gold) or gold
    return pred == gp or pred.is_under(gp)


def gold_interval(row: dict) -> tuple[float, float] | None:
    mx, mn = (row.get("gold_age_max_ma") or "").strip(), (row.get("gold_age_min_ma") or "").strip()
    if mx and mn:
        a, b = float(mx), float(mn)
        return max(a, b), min(a, b)
    res = parse_age(row.get("gold_age_text"))
    return (res.max_ma, res.min_ma) if res else None


def _blank(row: dict) -> dict:
    return {k: (v if v not in ("",) else None) for k, v in row.items()}


def score_rows(rows: list[dict], llm=None) -> list[dict]:
    """Harmonise each labelled row and attach per-row correctness."""
    out = []
    for raw in rows:
        row = _blank(raw)
        pred = harmonize_unit(row, llm=llm)
        r = {**row, **{f"pred_{k}": v for k, v in pred.items()}}

        gold_t = find_term(row.get("gold_geomaterial"))
        if row.get("gold_geomaterial") and gold_t is None:
            raise ValueError(f"row {row.get('map_unit_id')}: gold_geomaterial "
                             f"{row['gold_geomaterial']!r} is not a GeoMaterialDict term")
        if gold_t is not None:
            pred_t = find_term(pred["geomaterial_std"])
            r["geo_labelled"] = True
            r["geo_exact"] = pred_t == gold_t
            r["geo_parent"] = pred_t is not None and parent_match(pred_t, gold_t)

        gi = gold_interval(row)
        if gi is not None:
            r["age_labelled"] = True
            r["age_overlap"] = (pred["age_max_ma"] is not None
                                and intervals_overlap(pred["age_max_ma"], pred["age_min_ma"], *gi))
        out.append(r)
    return out


def _rate(rows, flag):
    return round(sum(1 for r in rows if r.get(flag)) / len(rows), 3) if rows else None


def _summary(rows: list[dict]) -> dict:
    geo = [r for r in rows if r.get("geo_labelled")]
    age = [r for r in rows if r.get("age_labelled")]
    return {
        "n": len(rows),
        "geomaterial_labelled": len(geo),
        "geomaterial_exact": _rate(geo, "geo_exact"),
        "geomaterial_parent": _rate(geo, "geo_parent"),
        "geomaterial_coverage": round(sum(1 for r in geo if r.get("pred_geomaterial_std")) / len(geo), 3)
        if geo else None,
        "age_labelled": len(age),
        "age_overlap": _rate(age, "age_overlap"),
        "age_coverage": round(sum(1 for r in age if r.get("pred_age_max_ma") is not None) / len(age), 3)
        if age else None,
    }


def metrics(scored: list[dict]) -> dict:
    by_stratum: dict[str, list] = defaultdict(list)
    by_method: dict[str, list] = defaultdict(list)
    for r in scored:
        by_stratum[stratum(r)].append(r)
        by_method[r.get("pred_geomaterial_method") or "none"].append(r)
    overall = _summary(scored)
    return {
        "overall": overall,
        "targets": {
            "geomaterial_exact>=0.85": (overall["geomaterial_exact"] or 0) >= TARGET_EXACT,
            "age_overlap>=0.90": (overall["age_overlap"] or 0) >= TARGET_AGE_OVERLAP,
        },
        "by_stratum": {k: _summary(v) for k, v in sorted(by_stratum.items())},
        "by_geomaterial_method": {k: _summary(v) for k, v in sorted(by_method.items())},
    }


def read_labels(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))
