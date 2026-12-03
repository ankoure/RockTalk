"""Evaluation against a hand-labelled sample of map units (issue #12).

Workflow (see harmonize_units.py):

1. ``harmonize_units.py sample --n 100 --out sample.csv`` draws a sample
   and writes the unit inputs plus empty ``gold_*`` columns, but not the
   harmoniser's answers, so labelling is blind. Two stratifications:

   * ``--by family`` (default): schema family and archetype (A: database
     DMU / lookup table; B: GIS + PDF description; C: document only, as in
     #6), proportional to size;
   * ``--by method``: how the stored GeoMaterial was decided and whether it
     cleared review (``METHOD_QUOTAS``: LLM and rule answers above and below
     the review cut, source pass-through), to judge each method and the cut.

   Each unit's stratum and each stratum's population go to a sidecar,
   ``sample.strata.json``, for population-weighted metrics.
2. A geologist fills ``gold_geomaterial`` (a GeoMaterialDict term) and
   ``gold_age_text`` (any age expression the parser reads, e.g. "late
   Pleistocene to Holocene") or ``gold_age_max_ma`` / ``gold_age_min_ma``.
3. ``harmonize_units.py evaluate sample.csv [--llm | --stored]`` re-runs
   the harmoniser on the sample inputs, or with ``--stored`` scores the
   values stored in ``map_unit`` (what a ``--by method`` sample was drawn
   on), and reports:

   * GeoMaterial exact accuracy (target >= 0.85);
   * GeoMaterial parent-level accuracy: the prediction lies within the gold
     term's parent subtree (gold "Alluvial sediment, mostly coarse-grained",
     predicted "Alluvial sediment" counts);
   * age-interval overlap rate (target >= 0.90): predicted and gold intervals
     overlap;
   * the same per stratum and per method, and with a sidecar, per sample
     stratum plus population-weighted rates over all answered units and over
     the accepted ones (source pass-through and answers at or above the cut).

Units with no prediction count as wrong (coverage is reported separately).
"""

from __future__ import annotations

import csv
import json
import random
from collections import defaultdict
from pathlib import Path

from harmonize import HARMONIZED_COLUMNS, REVIEW_THRESHOLD, harmonize_unit
from harmonize.age import intervals_overlap, parse_age
from harmonize.geomaterial import Term, find_term, parent

TARGET_EXACT = 0.85
TARGET_AGE_OVERLAP = 0.90

INPUT_COLUMNS = (
    "map_unit_id",
    "dataset_id",
    "schema_family",
    "archetype",
    "description_source",
    "unit_code_raw",
    "unit_code_norm",
    "name",
    "full_name",
    "age_text",
    "geomaterial",
    "geomaterial_confidence",
    "description",
)
GOLD_COLUMNS = (
    "gold_geomaterial",
    "gold_age_text",
    "gold_age_max_ma",
    "gold_age_min_ma",
    "label_notes",
)

# --by method: share of the sample per stratum. "accepted" answers scored at
# or above the review cut; "review" ones are in the review queue. Units with
# no GeoMaterial or a manual one are not sampled: there is nothing to judge.
METHOD_QUOTAS = {
    "llm/accepted": 0.25,
    "llm/review": 0.25,
    "rule/accepted": 0.25,
    "rule/review": 0.15,
    "source": 0.10,
}


# ---------------------------------------------------------------------------
# Sampling
# ---------------------------------------------------------------------------


def stratum(row: dict) -> str:
    return f"{row.get('schema_family') or 'none'}/{row.get('archetype') or '?'}"


def method_stratum(row: dict) -> str | None:
    """'llm/accepted', 'rule/review', 'source', ...; None if there is no
    LLM, rule or source GeoMaterial to judge."""
    method = row.get("geomaterial_method")
    if method == "source":
        return "source"
    if method not in ("llm", "rule"):
        return None
    score = row.get("geomaterial_score")
    accepted = score is not None and round(float(score), 3) >= REVIEW_THRESHOLD
    return f"{method}/{'accepted' if accepted else 'review'}"


STRATIFY = {"family": stratum, "method": method_stratum}


def strata_sizes(rows: list[dict], by: str = "family") -> dict[str, int]:
    sizes: dict[str, int] = defaultdict(int)
    for r in rows:
        k = STRATIFY[by](r)
        if k is not None:
            sizes[k] += 1
    return dict(sizes)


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


def allocate_shares(
    sizes: dict[str, int], n: int, shares: dict[str, float]
) -> dict[str, int]:
    """``shares`` of n per stratum (largest remainder). A stratum too small
    for its share gives the rest to the others, in proportion to theirs."""
    keys = [k for k in shares if sizes.get(k)]
    out = {k: 0 for k in keys}
    left = min(n, sum(sizes[k] for k in keys))
    while left > 0:
        room = [k for k in keys if out[k] < sizes[k]]
        total = sum(shares[k] for k in room)
        quotas = {k: left * shares[k] / total for k in room}
        add = {k: min(int(q), sizes[k] - out[k]) for k, q in quotas.items()}
        if not any(add.values()):
            for k in sorted(
                room, key=lambda k: quotas[k] - int(quotas[k]), reverse=True
            )[:left]:
                out[k] += 1
            break
        for k, a in add.items():
            out[k] += a
        left -= sum(add.values())
    return out


def stratified_sample(
    rows: list[dict], n: int = 100, seed: int = 12, by: str = "family"
) -> list[dict]:
    key = STRATIFY[by]
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        k = key(r)
        if k is not None:
            groups[k].append(r)
    sizes = {k: len(v) for k, v in groups.items()}
    quota = (
        allocate(sizes, n)
        if by == "family"
        else allocate_shares(sizes, n, METHOD_QUOTAS)
    )
    rng = random.Random(seed)
    out = []
    for k in sorted(groups):
        # Sorted first, so the same seed draws the same units whatever the row order.
        members = sorted(groups[k], key=lambda r: str(r.get("map_unit_id")))
        out.extend(rng.sample(members, quota.get(k, 0)))
    return out


def write_sample(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(
            fh, fieldnames=[*INPUT_COLUMNS, *GOLD_COLUMNS], extrasaction="ignore"
        )
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in INPUT_COLUMNS})


def strata_path(sample_path: Path) -> Path:
    return sample_path.with_name(sample_path.stem + ".strata.json")


def write_strata(
    sample_path: Path, picked: list[dict], population: dict[str, int], by: str
) -> Path:
    """Sidecar with each sampled unit's stratum, kept out of the CSV so the
    labeller doesn't see how a unit was classified."""
    path = strata_path(sample_path)
    path.write_text(
        json.dumps(
            {
                "by": by,
                "population": population,
                "units": {str(r["map_unit_id"]): STRATIFY[by](r) for r in picked},
            },
            indent=1,
        )
    )
    return path


def read_strata(sample_path: Path) -> dict | None:
    path = strata_path(sample_path)
    return json.loads(path.read_text()) if path.exists() else None


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def parent_match(pred: Term, gold: Term) -> bool:
    if pred == gold:
        return True
    gp = parent(gold) or gold
    return pred == gp or pred.is_under(gp)


def gold_interval(row: dict) -> tuple[float, float] | None:
    mx, mn = (
        (row.get("gold_age_max_ma") or "").strip(),
        (row.get("gold_age_min_ma") or "").strip(),
    )
    if mx and mn:
        a, b = float(mx), float(mn)
        return max(a, b), min(a, b)
    res = parse_age(row.get("gold_age_text"))
    return (res.max_ma, res.min_ma) if res else None


def _blank(row: dict) -> dict:
    return {k: (v if v not in ("",) else None) for k, v in row.items()}


def score_rows(
    rows: list[dict], llm=None, stored: dict[str, dict] | None = None
) -> list[dict]:
    """Harmonise each labelled row and attach per-row correctness. With
    ``stored`` ({map_unit_id: harmonised columns}) those values are scored
    instead of a fresh run."""
    out = []
    for raw in rows:
        row = _blank(raw)
        if stored is not None:
            got = stored.get(str(row.get("map_unit_id"))) or {}
            pred = {k: got.get(k) for k in HARMONIZED_COLUMNS}
        else:
            pred = harmonize_unit(row, llm=llm)
        r = {**row, **{f"pred_{k}": v for k, v in pred.items()}}

        gold_t = find_term(row.get("gold_geomaterial"))
        if row.get("gold_geomaterial") and gold_t is None:
            raise ValueError(
                f"row {row.get('map_unit_id')}: gold_geomaterial "
                f"{row['gold_geomaterial']!r} is not a GeoMaterialDict term"
            )
        if gold_t is not None:
            pred_t = find_term(pred["geomaterial_std"])
            r["geo_labelled"] = True
            r["geo_exact"] = pred_t == gold_t
            r["geo_parent"] = pred_t is not None and parent_match(pred_t, gold_t)

        gi = gold_interval(row)
        if gi is not None:
            r["age_labelled"] = True
            r["age_overlap"] = pred["age_max_ma"] is not None and intervals_overlap(
                pred["age_max_ma"], pred["age_min_ma"], *gi
            )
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
        "geomaterial_coverage": round(
            sum(1 for r in geo if r.get("pred_geomaterial_std")) / len(geo), 3
        )
        if geo
        else None,
        "age_labelled": len(age),
        "age_overlap": _rate(age, "age_overlap"),
        "age_coverage": round(
            sum(1 for r in age if r.get("pred_age_max_ma") is not None) / len(age), 3
        )
        if age
        else None,
    }


_WEIGHTED = ("geomaterial_exact", "geomaterial_parent", "age_overlap")


def _weighted(summaries: dict[str, dict], population: dict[str, int]) -> dict:
    """Population-weighted rates: each sample stratum counts by its size."""
    out: dict = {"population": sum(population.get(k, 0) for k in summaries)}
    for key in _WEIGHTED:
        parts = [
            (population.get(k, 0), s[key])
            for k, s in summaries.items()
            if s[key] is not None
        ]
        total = sum(p for p, _ in parts)
        out[key] = round(sum(p * v for p, v in parts) / total, 3) if total else None
    return out


def metrics(scored: list[dict], strata: dict | None = None) -> dict:
    """Rates overall and per stratum. With ``strata`` (the sample's sidecar)
    also per sample stratum and population-weighted; the targets then use
    the weighted rates, since a ``--by method`` sample over-draws small
    strata on purpose."""
    by_stratum: dict[str, list] = defaultdict(list)
    by_method: dict[str, list] = defaultdict(list)
    for r in scored:
        by_stratum[stratum(r)].append(r)
        by_method[r.get("pred_geomaterial_method") or "none"].append(r)
    out: dict = {"overall": _summary(scored)}
    rates = out["overall"]
    sample_strata = None
    if strata:
        groups: dict[str, list] = defaultdict(list)
        for r in scored:
            k = strata["units"].get(str(r.get("map_unit_id")))
            if k:
                groups[k].append(r)
        summaries = {k: _summary(v) for k, v in sorted(groups.items())}
        pop = strata["population"]
        out["weighted"] = {"answered": _weighted(summaries, pop)}
        if (
            strata.get("by") == "method"
        ):  # accepted: source pass-through and answers above the cut
            accepted = {k: s for k, s in summaries.items() if not k.endswith("/review")}
            out["weighted"]["accepted"] = _weighted(accepted, pop)
        rates = out["weighted"]["answered"]
        sample_strata = {
            k: {**s, "population": pop.get(k)} for k, s in summaries.items()
        }
    out["targets"] = {
        "geomaterial_exact>=0.85": (rates["geomaterial_exact"] or 0) >= TARGET_EXACT,
        "age_overlap>=0.90": (rates["age_overlap"] or 0) >= TARGET_AGE_OVERLAP,
    }
    if sample_strata is not None:
        out["by_sample_stratum"] = sample_strata
    out["by_stratum"] = {k: _summary(v) for k, v in sorted(by_stratum.items())}
    out["by_geomaterial_method"] = {
        k: _summary(v) for k, v in sorted(by_method.items())
    }
    return out


def read_labels(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))
