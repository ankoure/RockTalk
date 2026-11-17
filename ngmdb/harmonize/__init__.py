"""Harmonise map-unit lithology and age across datasets (issue #12).

* :mod:`harmonize.geomaterial`: GeMS GeoMaterial term (source pass-through,
  crosswalk + keyword rules, optional LLM).
* :mod:`harmonize.age`: free-text age -> ICS interval in Ma.
* :mod:`harmonize.llm`: Claude classifier for prose-only units.

:func:`harmonize_unit` maps one ``map_unit`` row to the columns added by
migrations/011_harmonize_map_unit.sql.
"""

from __future__ import annotations

from harmonize.age import AgeResult, harmonize_age
from harmonize.geomaterial import GeoResult, LLMClassifier, harmonize_geomaterial

REVIEW_THRESHOLD = 0.7   # same cut as extract_pdf_dmu.REVIEW_THRESHOLD (#6)

HARMONIZED_COLUMNS = (
    "geomaterial_std", "geomaterial_std_hkey", "geomaterial_method", "geomaterial_score",
    "geomaterial_evidence",
    "age_max_ma", "age_min_ma", "age_max_name", "age_min_name", "age_method", "age_score",
    "age_evidence",
)


def geomaterial_columns(res: GeoResult | None) -> dict:
    if res is None:
        return {k: None for k in HARMONIZED_COLUMNS if k.startswith("geomaterial")}
    return {
        "geomaterial_std": res.term.name,
        "geomaterial_std_hkey": res.term.hkey,
        "geomaterial_method": res.method,
        "geomaterial_score": res.confidence,
        "geomaterial_evidence": res.evidence,
    }


def age_columns(res: AgeResult | None) -> dict:
    if res is None:
        return {k: None for k in HARMONIZED_COLUMNS if k.startswith("age")}
    return {
        "age_max_ma": res.max_ma,
        "age_min_ma": res.min_ma,
        "age_max_name": res.max_name or None,
        "age_min_name": res.min_name or None,
        "age_method": res.method,
        "age_score": res.confidence,
        "age_evidence": res.evidence,
    }


def harmonize_unit(unit: dict, llm: LLMClassifier | None = None) -> dict:
    """Harmonised columns for one map_unit row (a dict of its columns)."""
    geo = harmonize_geomaterial(unit, llm=llm)
    age = harmonize_age(unit.get("age_text"), unit.get("name"),
                        unit.get("unit_code_raw") or unit.get("unit_code_norm"))
    return {**geomaterial_columns(geo), **age_columns(age)}


def needs_review(cols: dict) -> bool:
    """Low-confidence or missing rule/LLM results go to the review queue.

    Source pass-through is never queued: it is the map author's own call.
    """
    geo_low = cols["geomaterial_method"] != "source" and (
        cols["geomaterial_std"] is None or (cols["geomaterial_score"] or 0) < REVIEW_THRESHOLD)
    age_low = cols["age_max_ma"] is None or (cols["age_score"] or 0) < REVIEW_THRESHOLD / 2
    return geo_low or age_low
