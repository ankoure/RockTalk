"""Florida Geological Survey county maps, OFMS 3-68 (#289).

Offline: tests/fixtures/fgs/county_lines.json holds the OCR lines of a few
sheets' text blocks (as read_page gave them), so the parsing is tested
without the PDFs or Tesseract.
"""

import json
from pathlib import Path

import numpy as np
import pymupdf
import pytest

from descriptions import extract_pdf_dmu as dmu
from descriptions import fgs_county as fc

FIXTURES = Path(__file__).parent / "fixtures" / "fgs"


def _blocks(sheet: str) -> tuple[list[list[fc.Line]], str]:
    data = json.loads((FIXTURES / "county_lines.json").read_text())[sheet]
    blocks = [
        [
            fc.Line(
                ln["text"],
                tuple(ln["bbox"]),
                tuple(ln["page_bbox"]),
                ln["page"],
                ln["rotation"],
                tuple(ln["par"]),
            )
            for ln in block
        ]
        for block in data["blocks"]
    ]
    return blocks, data["source"]


def _units(sheet: str) -> dict[str, dmu.UnitRow]:
    blocks, source = _blocks(sheet)
    return {r.unit_code_raw: r for r in fc.units_from_blocks(blocks, source)}


# --- helpers --------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, code",
    [
        ("Tme", "Tmc"),  # pen 'c' read as 'e'
        ("Thy", "Tht"),  # subscript t read as 'y'
        ("Qboa", "Qbd"),  # pen 'd' read as 'oa' (OFMS 68)
        ("To", "To"),  # a statewide code is kept, not 'corrected' to Tc
        ("Thw", "Thw"),  # a county code nothing is one letter from
        ("QTuk", "QTuk"),
    ],
)
def test_correct_code(raw, code):
    assert fc.correct_code(raw) == code


def test_label_votes_count_a_statewide_code_twice():
    # OFMS 68's 'Qbd' label over six renderings
    assert fc._label_votes(["Qbd", "Qbhd", "Qbad", "Qbd", "Qkd", "Qbkd"]) == "Qbd"
    # A county code read the same way by most renderings stands
    assert fc._label_votes(["Thw", "Thw", "Thaw", "Thw"]) == "Thw"
    assert fc._label_votes([]) is None


@pytest.mark.parametrize(
    "text, name, descr",
    [
        (
            "Citronelle Formation. Fine to coarse quartz sand.",
            "Citronelle Formation",
            "Fine to coarse quartz sand.",
        ),
        # 'St.' and 'Fm.' don't end the name
        (
            "Miccosukee Fm. of St. Johns County. Clayey sand.",
            "Miccosukee Fm. of St. Johns County",
            "Clayey sand.",
        ),
        ("Dune sands.", "Dune sands", None),
        (
            "Tampa Member of the Arcadia Formation, Hawthorn Group. Consists of limestone.",
            "Tampa Member of the Arcadia Formation, Hawthorn Group",
            "Consists of limestone.",
        ),
        (
            "Cypresshead Fm. quartz sands with minor clay.",
            "Cypresshead Fm.",
            "quartz sands with minor clay.",
        ),
        (
            "Fine to medium quartz sand with scattered shell beds and clay lenses.",
            None,
            "Fine to medium quartz sand with scattered shell beds and clay lenses.",
        ),
    ],
)
def test_split_name(text, name, descr):
    assert fc.split_name(text) == (name, descr)


def test_sentences_skip_abbreviations():
    text = "Sand near St. Augustine. Dolostone (T. Scott, 1988). Clay."
    assert fc.sentences(text) == [
        "Sand near St. Augustine.",
        "Dolostone (T. Scott, 1988).",
        "Clay.",
    ]


@pytest.mark.parametrize(
    "before, name, age",
    [
        (
            "is overlain by the Upper Eocene Ocala Limestone ",
            "Ocala Limestone",
            "Upper Eocene",
        ),
        (
            "the Charlton Member of the Coosawhatchie Formation, Hawthorn Group ",
            "Charlton Member of the Coosawhatchie Formation, Hawthorn Group",
            None,
        ),
        (
            "are mapped as weathered Hawthorn sediments ",
            "weathered Hawthorn sediments",
            None,
        ),
        ("the beach ridges and dunes ", "beach ridges and dunes", None),
    ],
)
def test_cited_name(before, name, age):
    got_name, got_age, _ = fc._cited_name(before)
    assert (got_name, got_age) == (name, age)


@pytest.mark.parametrize(
    "sentence, code",
    [
        ("Quaternary dune sands (Qd) are present along the coast.", "Qd"),
        ("The Oligocene Suwannee Limestone (Ts) is a packstone.", "Ts"),
        ("This unit is overlain by the Ocala Limestone (To).", None),
        ("No code here.", None),
    ],
)
def test_definition(sentence, code):
    assert fc.definition(sentence) == code


@pytest.mark.parametrize(
    "code, age, want",
    [
        ("Qd", "Quaternary", "Quaternary"),
        ("To", "Quaternary", None),  # a missed TERTIARY heading (OFMS 29)
        ("TQd", "Quaternary", "Quaternary"),  # spans both
        ("Tc", "Tertiary/Quaternary", "Tertiary/Quaternary"),
        ("Qa", None, None),
    ],
)
def test_age_for(code, age, want):
    assert fc._age_for(code, age) == want


@pytest.mark.parametrize(
    "series, pages",
    [
        ("Open-File Map Series 66/02", [2]),
        ("Open-File Map Series 66/01", [1]),
        ("Open-File Map Series 28", None),
        (None, None),
    ],
)
def test_sheet_pages(series, pages):
    assert fc.sheet_pages(series) == pages


def test_head_takes_shared_codes():
    assert fc._head("Qh/Qph— Holocene sediments.") == (
        ["Qh", "Qph"],
        "Holocene sediments.",
    )
    assert fc._head("Holocene sediments.") is None


def test_age_heading():
    assert fc._age_heading("QUATERNARY") == "Quaternary"
    assert fc._age_heading("TERTIARY/QUATERNARY") == "Tertiary/Quaternary"
    assert fc._age_heading("Qd— Dune sands.") is None


def test_stray_marks():
    for mark in ("N", "T 3", "|", "30°30’", "S$ T 27"):
        assert fc._stray(mark)
    assert not fc._stray("sands")
    assert not fc._stray("Qd— Dune sands.")


def _line(text, x0, y0, x1, y1, par=(1, 0, 0, 1, 1)):
    return fc.Line(text, (x0, y0, x1, y1), (x0, y0, x1, y1), 1, 0, par)


def test_reading_order_one_column():
    """OFMS 53: Tesseract read 'Qh/Qph— Holocene ...' after the entries
    below it; a one-column block is put top to bottom."""
    lines = [
        _line(
            "Qbd— Quartz sands with surface expression of beach ridges and",
            13,
            70,
            362,
            80,
        ),
        _line(
            "dunes. A geomorphic unit on undifferentiated, often clean,",
            47,
            81,
            360,
            91,
        ),
        _line(
            "Qr— Holocene fluvial and lacustrine sands, clays, marls and",
            13,
            180,
            342,
            190,
        ),
        _line(
            "Qh/Qph— Holocene sediments consisting of quartz sand", 82, 125, 390, 135
        ),
    ]
    got = [ln.text[:3] for ln in fc.reading_order(lines)]
    assert got == ["Qbd", "dun", "Qh/", "Qr—"]


def test_reading_order_keeps_columns():
    """Two columns of text side by side: Tesseract's order, column by column."""
    lines = [
        _line(
            "Qh— Holocene sediments consisting of quartz sand with minor",
            12,
            58,
            399,
            68,
        ),
        _line(
            "Qu— Undifferentiated quartz sands. May consist in part", 12, 201, 384, 211
        ),
        _line(
            "QTci— Citronelle Formation. Fine to coarse grained sands", 426, 58, 765, 68
        ),
    ]
    assert fc.reading_order(lines) == lines


def test_legend_skips_stray_marks():
    lines = [
        _line("TERTIARY", 12, 319, 56, 327),
        _line("N", 428, 355, 435, 360),
        _line(
            "Ts— Suwannee Limestone. Marine limestone, fossiliferous, varies",
            12,
            363,
            359,
            372,
        ),
        _line("T 3", 428, 369, 435, 387),
        _line("from poorly recrystallized to well recrystallized.", 53, 374, 303, 384),
    ]
    (entry,) = fc.parse_legend(lines)
    assert entry.codes == ["Ts"]
    assert entry.text.endswith(
        "varies from poorly recrystallized to well recrystallized."
    )
    assert entry.age == "Tertiary"


# --- blocks -----------------------------------------------------------------


def test_text_blocks_finds_a_cluster_of_pen_strokes():
    """Two clusters of small strokes in one pen width: the big one is a
    block, the small one (a few map labels) is not; a long line is not a
    glyph."""
    doc = pymupdf.open()
    page = doc.new_page(width=800, height=600)
    shape = page.new_shape()

    def stroke(p, q):  # a path of its own, as a plotter font draws each glyph
        shape.draw_line(p, q)
        shape.finish(width=0.36, color=(0, 0, 0))

    rng = np.random.default_rng(0)
    for x, y in rng.uniform((50, 50), (250, 250), (400, 2)):
        stroke((x, y), (x + 3, y + 5))
    for x, y in rng.uniform((600, 400), (640, 440), (20, 2)):
        stroke((x, y), (x + 3, y + 5))
    stroke((0, 300), (800, 300))
    shape.commit()
    blocks = fc.text_blocks(page)
    assert len(blocks) == 1
    r = blocks[0].rect
    assert 30 <= r.x0 <= 60 and 240 <= r.x1 <= 280
    assert blocks[0].glyphs == 400


# --- sheets ---------------------------------------------------------------


def test_legend_sheet_ofms13():
    """OFMS 13: labels read apart from their text and from the strip left
    of an entry, all joined back."""
    units = _units("OFMS13")
    assert set(units) >= {"Qr", "Qd", "QTu", "QTuk", "Tc", "Th", "Thw", "Ths", "To"}
    tc = units["Tc"]
    assert tc.name == "Cypresshead Fm."  # 'Cypresshead Fm. quartz sands ...'
    assert tc.description and "quartz" in tc.description
    assert tc.description_source == "pdf_ocr"
    assert tc.match_method == "fgs_legend"
    assert units["Thw"].name == "Weathered Hawthorn Group sediments"
    assert units["Tko"].description.endswith("this unit becomes QTuk.")
    assert units["Qd"].age_text is None  # this legend has no age headings


def test_prose_sheet():
    """A radon map's text column (OFMS 3-12, here 10): one paragraph per
    unit, named by its '(Code)'."""
    units = _units("OFMS10")
    assert set(units) == {"Tap", "To", "Ts", "Th", "Thw", "Qd", "Qu"}
    assert all(r.match_method == "fgs_prose" for r in units.values())
    assert all(r.description for r in units.values())
    assert units["To"].name == "Ocala Limestone"
    # 'The Oligocene Suwannee Limestone (Ts) is ...'
    assert (units["Ts"].name, units["Ts"].age_text) == (
        "Suwannee Limestone",
        "Oligocene",
    )
    assert units["Thw"].name == "Weathered Hawthorn sediments"
    assert units["Thw"].description.startswith(
        "Weathered Hawthorn sediments (Thw) form"
    )


def test_text_layer_sheet_ofms66():
    """OFMS 66 is a scan with a text layer; page 2 is record 66/02."""
    units = _units("OFMS66_p2")
    assert set(units) == {"Qk", "Qm"}
    assert units["Qk"].name == "Key Largo Limestone"
    assert {r.description_source for r in units.values()} == {"pdf_text"}
    assert all(r.page == 2 for r in units.values())


# --- the generic extractor (RI 123) ---------------------------------------


def test_drop_code_echo():
    assert dmu._drop_code_echo(
        "Qh", "Holocene sediments (Qh)", "(Qh) - Sand and shell."
    ) == (
        "Holocene sediments",
        "Sand and shell.",
    )
    # Nothing to drop
    assert dmu._drop_code_echo("Qh", "Holocene sediments", "Sand.") == (
        "Holocene sediments",
        "Sand.",
    )


def test_note_word_is_not_a_code():
    # RI 123 plate 1: 'Use: As a professional courtesy ...'
    assert dmu._code_is_word("Use")
    assert not dmu._code_is_word("Qh")


# --- line breaks at a hyphen (textlines.join_lines, keep_hyphen=False) ------


@pytest.mark.parametrize(
    "lines, want",
    [
        (["sandy, fossil-", "iferous limestone"], "sandy, fossiliferous limestone"),
        (["poorly-", "indurated sands"], "poorlyindurated sands"),  # this legend's rule
        (
            ["Undifferentiated -", "sands and clays"],
            "Undifferentiated - sands and clays",
        ),
        (["within 5-", "foot beds"], "within 5-foot beds"),
        # a capital before the hyphen joins like any letter
        (["SAND-", "stone"], "SANDstone"),
        (["Plio-", "Pleistocene shell beds"], "Plio- Pleistocene shell beds"),
        (["", "  quartz   sand ", " "], "quartz sand"),
    ],
)
def test_join_at_a_line_end_hyphen(lines, want):
    assert fc._join(lines) == want


def test_join_carries_on_from_text_already_joined():
    # parse adds a line at a time to the entry's text
    text = fc._join(["Cypresshead Fm.", "quartz sands, fossil-"])
    assert fc._join([text, "iferous in part"]) == (
        "Cypresshead Fm. quartz sands, fossiliferous in part"
    )
