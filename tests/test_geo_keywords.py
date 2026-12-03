"""The unit schema's keyword vocabulary and parser (rocktalk/publish/geo_keywords.py)."""

import pytest

from publish.geo_keywords import (
    KEYWORDS,
    ascii_fold,
    clean_description,
    cross_field_terms,
    first_sentence,
    formation_name,
    match_attribute,
    merge_fields,
    normalize,
    parse_depths,
    parse_description,
    parse_unit,
    validate,
)


def p(text):
    return parse_description(text)


# ------------------------------------------------------------ vocabularies


def test_no_term_in_two_groups_of_a_field():
    assert validate() == []


def test_no_term_in_two_fields():
    """Each term belongs to one field: "Landslide" is a genesis, never a landform."""
    assert cross_field_terms() == []


def test_every_group_has_a_canonical_value():
    for attr, groups in KEYWORDS.items():
        for g in groups:
            assert g and all(isinstance(t, str) and t.strip() == t and t for t in g), (
                attr,
                g,
            )


def test_synonym_resolves_to_canonical():
    assert p("windblown silt")["genesis"] == ["Eolian"]
    assert p("outwash sand")["genesis"] == ["Glaciofluvial"]  # not Till (schema v1)
    assert p("glaciolacustrine clay")["genesis"] == ["Glaciolacustrine"]


def test_longest_match_wins():
    r = p("very dense silty sand")
    assert r["density"] == ["Very Dense"]
    assert r["material"] == ["Silty Sand"]


def test_hyphens_removed_before_matching():
    assert normalize("Semi-consolidated") == "semi consolidated"
    assert p("semi-consolidated sand")["consolidation"] == ["Semi-consolidated"]
    assert p("semi consolidated sand")["consolidation"] == ["Semi-consolidated"]
    assert p("cross-bedded sand")["structure"] == ["Cross-bedded"]


def test_word_boundaries():
    r = p("sandstone and claystone")
    assert "material" not in r
    assert set(r["lithology"]) == {"Sandstone", "Claystone"}


def test_not_is_read_before_the_word():
    assert p("massive non-calcareous silt")["chemistry"] == ["Noncalcareous"]
    assert p("noncalcareous till")["chemistry"] == ["Noncalcareous"]
    assert p("not compact sand")["consolidation"] == ["Not Compact"]


# ------------------------------------------------------------------- USCS


def test_uscs_codes_need_the_text_to_name_the_classification():
    """Without it, SW is a direction, R. a range and SC a sample number."""
    assert "uscs" not in p("SP-SM")
    assert "uscs" not in p("Exposed in the SW corner; sample SC-33B")
    assert p("SP-SM (USCS)")["uscs"] == ["SP-SM"]
    assert p("Includes GW-GM, GP/GM, and GM of the Unified Soil Classification")[
        "uscs"
    ] == ["GW-GM", "GP-GM", "GM"]
    assert "uscs" not in p("sm ml gp, Unified Soil Classification")  # capitals only


def test_uscs_engineering_names_count_anywhere():
    assert p("stiff lean clay")["uscs"] == ["CL"]
    assert p("poorly graded sand with silt")["uscs"] == ["SP-SM"]
    assert "uscs" not in p("silty clay")  # a geologic texture, not USCS


# ------------------------------------------------------------ applicability


def test_clay_only_fields():
    assert "consistency" not in p("stiff sand")
    assert p("stiff lean clay")["consistency"] == ["Stiff"]
    assert p("high plasticity clay")["plasticity"] == ["High Plasticity"]
    assert "plasticity" not in p("fat sand")


def test_density_only_for_sand_and_gravel():
    assert p("medium dense sand")["density"] == ["Medium Dense"]
    assert p("dense gravel")["density"] == ["Dense"]
    assert "density" not in p("dense black basalt")


def test_compact_only_for_sand():
    assert "consolidation" not in p("compact silt")
    assert p("compact sand")["consolidation"] == ["Compact"]
    assert p("unconsolidated silt")["consolidation"] == ["Unconsolidated"]


# ---------------------------------------------------- primary and mentions


def test_primary_is_what_the_unit_is_mentions_are_everything():
    u = parse_unit(
        name="Peoria Loess",
        description="Massive calcareous clayey silt. Overlies till. 2-10 m thick.",
    )
    assert u.primary["genesis"] == "Eolian"
    assert u.primary["material"] == "Clayey Silt"
    assert u.mentions["genesis"] == ["Eolian", "Till"]
    assert u.formation == "Peoria Loess"


def test_primary_comes_from_the_name_first():
    u = parse_unit(name="Glacial till", description="Sandy, poorly sorted diamicton.")
    assert u.primary["genesis"] == "Till"
    assert u.primary["material"] == "Sand"
    assert u.primary["gradation"] == "Well Graded"


def test_a_later_sentence_is_a_mention_only():
    """Omaha's Qal: its description goes on to bedrock and fill."""
    u = parse_unit(
        name="Flood-plain and stream-channel alluvium",
        description="Sand, silt and clay. Locally overlies bedrock. Includes artificial fill.",
    )
    assert u.primary["genesis"] == "Alluvium"
    assert u.primary["landform"] == "Floodplain"
    assert "Bedrock" in u.mentions["genesis"] and "Artificial" in u.mentions["genesis"]


def test_rock_names_are_mentions_only():
    u = parse_unit(description="Gray limestone and shale.")
    assert "lithology" not in u.primary
    assert u.mentions["lithology"] == ["Limestone", "Shale"]


@pytest.mark.parametrize(
    "text, want",
    [
        ("Alluvium of J.D. Smith. Overlies till.", "Alluvium of J.D. Smith."),
        ("Sand, 2 ft. thick in places. Overlies till.", "Sand, 2 ft. thick in places."),
        ("One sentence only", "One sentence only"),
    ],
)
def test_first_sentence(text, want):
    assert first_sentence(text) == want


@pytest.mark.parametrize(
    "name, want",
    [
        ("Peoria Loess (late Pleistocene, late Wisconsin)", "Peoria Loess"),
        ("Kaibab Formation, upper member", "Kaibab Formation"),
        ("Navajo Sandstone", "Navajo Sandstone"),
        ("Upper Kaibab Formation", "Kaibab Formation"),
        ("Flood-plain and stream-channel alluvium (Holocene to Illinoian?)", None),
        ("Glacial till, sandy", None),
        ("Alluvium", None),
        (None, None),
    ],
)
def test_formation_name(name, want):
    assert formation_name(name) == want


# --------------------------------------------------- thickness and clasts


def _s(text, kinds=("thickness",)):
    return [d.as_string() for d in parse_depths(text, kinds)]


@pytest.mark.parametrize(
    "text, want",
    [
        ("10-30 ft thick", ["10-30,20"]),
        ("50 to 100 feet thick", ["50-100,75"]),
        ("3 m to 10 m thick", ["9.8-32.8,21.3"]),
        ("less than 5 ft thick", ["0-5,2.5"]),
        ("more than 50 ft thick", [">50"]),
        ("from 20 to more than 100 feet thick", ["20-100,60"]),
        ("about 1 m to more than 35 m thick", ["3.3-114.8,59.1"]),
        ("up to 10 or 20 ft thick", ["10-20,15"]),
        ("thins to 15 ft", ["0-15,7.5"]),
        ("Thickness about 75 ft", ["75"]),
        ("a thickness of 171 feet near Peoa", ["171"]),
        ("6 inches thick", ["0.5"]),
        ("1,200 feet thick", ["1200"]),
    ],
)
def test_thickness(text, want):
    assert _s(text) == want


def test_a_conversion_in_parentheses_is_the_same_measurement():
    assert _s("3 to 10 feet (1 to 3 meters) thick") == ["3-10,6.5"]
    assert _s("more than 368 m (1,200 ft) thick") == [">1207.3"]


@pytest.mark.parametrize(
    "text",
    [
        "Terrace deposits 10 to 20 ft above the modern floodplain",
        "rises to an altitude of 3 m",
        "Basalt dated at 1.2 m.y.",
        "Sand and gravel; 2 in places",
        "Flows 30 m long",
    ],
)
def test_not_a_thickness(text):
    assert _s(text) == []


def test_clast_sizes():
    assert _s("Gravel with boulders as much as 3 ft in diameter", ("clast",)) == ["3"]
    u = parse_unit(
        description="Gravel with boulders as much as 3 ft in diameter. Unit 5-10 m thick."
    )
    assert u.clast_max_ft() == 3.0
    assert u.thickness_range() == (16.4, 32.8)


# ------------------------------------------------------------- text rules


def test_description_cleaning():
    assert clean_description("Unit: Qal | sand") == "Unit - Qal - sand"
    assert merge_fields({"Name": "Qt", "Desc": "till"}) == "Name - Desc - Qt - till"


def test_accents_and_curly_quotes():
    assert p("Roche moutonnée")["landform"] == ["Roche Moutonnee"]
    assert normalize("‘fill’") == "'fill'"


def test_matches_point_into_the_original_text():
    """Folding spells out "ﬁ" and "½", but a match's text and positions are
    the original's."""
    text = "½ mile … ﬁne sand, dense sand: 2 m thick"
    assert ascii_fold(text) == "1⁄2 mile ... fine sand, dense sand: 2 m thick"
    m = match_attribute("material", text)
    assert [x.matched_text for x in m] == ["ﬁne sand", "sand"]
    assert [text[x.start : x.end] for x in m] == ["ﬁne sand", "sand"]
    assert [d.source_text for d in parse_depths(text)] == ["2 m"]
