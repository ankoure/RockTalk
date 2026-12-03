"""Harmonise map-unit lithology and age across datasets (issue #12).

* :mod:`harmonize.geomaterial`: GeMS GeoMaterial term (source pass-through,
  crosswalk + keyword rules, optional LLM).
* :mod:`harmonize.age`: free-text age -> ICS interval in Ma.
* :mod:`harmonize.llm`: Claude classifier for prose-only units.

A fourth method, ``model``, is written by nlp/extract.py from a model's
record where the rules score under REVIEW_THRESHOLD (#236).

:func:`harmonize_unit` maps one ``map_unit`` row to the columns added by
migrations/014_harmonize_map_unit.sql.
"""

from __future__ import annotations

from harmonize.age import AgeResult, harmonize_age, is_code_prior, lookup
from harmonize.geomaterial import GeoResult, LLMClassifier, harmonize_geomaterial

REVIEW_THRESHOLD = 0.7  # same cut as extract_pdf_dmu.REVIEW_THRESHOLD (#6)


def above_cut(score: float | None) -> bool:
    """A score at or above REVIEW_THRESHOLD. Scores are REAL in Postgres,
    and 0.7 can come back as 0.699999988: it counts as 0.7."""
    return score is not None and round(float(score), 6) >= REVIEW_THRESHOLD


MADE_LAND = '"Made" or human-engineered land'
# Not geologic units: no age to find, so a missing age doesn't need review.
NO_AGE_GEOMATERIALS = frozenset({"Water or ice", "Unmapped area"})
# Made land with no age in its text is Historical: 301 of the 306 made-land
# units with a parsed age field overlap it (Nov 2026).
CONF_MADE_LAND = 0.5

HARMONIZED_COLUMNS = (
    "geomaterial_std",
    "geomaterial_std_hkey",
    "geomaterial_method",
    "geomaterial_score",
    "geomaterial_evidence",
    "age_max_ma",
    "age_min_ma",
    "age_max_name",
    "age_min_name",
    "age_method",
    "age_score",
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


def made_land_age(age: AgeResult | None, geo: dict) -> AgeResult | None:
    """Historical for human-made land whose text gives no age (a unit-code
    prior doesn't count); the GeoMaterial's confidence caps the age's."""
    if geo["geomaterial_std"] != MADE_LAND or (
        age is not None and not is_code_prior(age)
    ):
        return age
    h = lookup("Historical")
    conf = min(CONF_MADE_LAND, geo["geomaterial_score"] or 0)
    return AgeResult(
        h.max_ma,
        h.min_ma,
        h.name,
        h.name,
        round(conf, 3),
        evidence="human-made land (GeoMaterial)",
    )


def harmonize_unit(
    unit: dict, llm: LLMClassifier | None = None, keep_geo: bool = False
) -> dict:
    """Harmonised columns for one map_unit row (a dict of its columns).

    With ``keep_geo`` the row's stored GeoMaterial columns are kept (manual
    or LLM values) and the age rules read them instead of a fresh result.
    """
    if keep_geo:
        geo = {
            k: unit.get(k) for k in HARMONIZED_COLUMNS if k.startswith("geomaterial")
        }
    else:
        geo = geomaterial_columns(harmonize_geomaterial(unit, llm=llm))
    age = harmonize_age(
        unit.get("age_text"),
        unit.get("name"),
        unit.get("unit_code_raw") or unit.get("unit_code_norm"),
        unit.get("description"),
    )
    return {**geo, **age_columns(made_land_age(age, geo))}


def needs_review(cols: dict) -> bool:
    """Low-confidence or missing rule/LLM results go to the review queue.

    Source pass-through is never queued: it is the map author's own call.
    Neither is a missing age for water or an unmapped area.
    """
    geo_low = cols["geomaterial_method"] != "source" and (
        cols["geomaterial_std"] is None
        or (cols["geomaterial_score"] or 0) < REVIEW_THRESHOLD
    )
    age_low = cols["geomaterial_std"] not in NO_AGE_GEOMATERIALS and (
        cols["age_max_ma"] is None or (cols["age_score"] or 0) < REVIEW_THRESHOLD / 2
    )
    return geo_low or age_low
