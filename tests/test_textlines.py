"""Joining wrapped lines across a hyphen (rocktalk/textlines.py). The
extractors' own tests cover their paragraphs."""

import pytest

from textlines import join_lines


@pytest.mark.parametrize(
    "lines, kept, dropped",
    [
        (
            ["very fossil-", "iferous limestone"],
            "very fossil-iferous limestone",
            "very fossiliferous limestone",
        ),
        (["at low-", "water stage"], "at low-water stage", "at lowwater stage"),
        # a digit before the hyphen is no broken word: kept under either rule
        (["beds in 5-", "foot sets"], "beds in 5-foot sets", "beds in 5-foot sets"),
        # a dash, not a hyphen
        (
            ["Alluvium -", "stream flood plains"],
            "Alluvium - stream flood plains",
            "Alluvium - stream flood plains",
        ),
        # an upper-case continuation is not joined
        (
            ["the Georgia-", "Florida line"],
            "the Georgia- Florida line",
            "the Georgia- Florida line",
        ),
        (["-", "sand"], "- sand", "- sand"),
        (["silt-", "", "  ", "stone"], "silt-stone", "siltstone"),
        (
            ["quartz-microcline-", "plagioclase-", "biotite gneiss"],
            "quartz-microcline-plagioclase-biotite gneiss",
            "quartz-microclineplagioclasebiotite gneiss",
        ),
        (
            ["  sand,\tsilt  ", "and  clay "],
            "sand, silt and clay",
            "sand, silt and clay",
        ),
        ([], "", ""),
        (["one"], "one", "one"),
    ],
)
def test_join_lines_under_each_rule(lines, kept, dropped):
    assert join_lines(lines, keep_hyphen=True) == kept
    assert join_lines(lines, keep_hyphen=False) == dropped


def test_join_lines_takes_any_iterable():
    assert (
        join_lines((t for t in ["fine-", "grained"]), keep_hyphen=True)
        == "fine-grained"
    )


def test_collapse_false_keeps_spacing_inside_a_line():
    lines = ["edp  Parabolic dunes ", " of fine-", "grained sand"]
    assert (
        join_lines(lines, keep_hyphen=True, collapse=False)
        == "edp  Parabolic dunes of fine-grained sand"
    )
    assert (
        join_lines(lines, keep_hyphen=True)
        == "edp Parabolic dunes of fine-grained sand"
    )
