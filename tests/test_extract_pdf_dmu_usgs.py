"""USGS pamphlets and sheets (#14): age symbols set in Universal-PiVariant,
and margin codes set at one tab stop."""

from pathlib import Path

import pymupdf
import pytest

from descriptions import extract_pdf_dmu as X

BODY = (
    "Light- to dark-gray, thin- to thick-bedded limestone and dolomite, "
    "locally cherty; conformably overlies the unit below"
)


def _pdf(tmp_path, draw) -> Path:
    doc = pymupdf.open()
    draw(doc.new_page(width=612, height=792))
    out = tmp_path / "pamphlet.pdf"
    doc.save(out)
    return out


def _unit(page, y, label, head, glyph=None, head_x=144, size=9):
    """A pamphlet entry: the code at x=72, the head at ``head_x`` on the same
    baseline, the text below at a hanging indent. ``glyph`` is set in
    Courier, which the tests treat as the pi font."""
    x = 72
    if glyph:
        page.insert_text((x, y), glyph, fontsize=size, fontname="cour")
        x += pymupdf.get_text_length(glyph, fontname="cour", fontsize=size)
    page.insert_text((x, y), label, fontsize=size, fontname="helv")
    page.insert_text(
        (head_x, y), f"{head} - {BODY[:40]}", fontsize=size, fontname="helv"
    )
    for i, part in enumerate((BODY[40:95], BODY[95:]), 1):
        page.insert_text(
            (head_x + 27, y + 10 * i), part, fontsize=size, fontname="helv"
        )


@pytest.fixture
def pi_font(monkeypatch):
    # Base-14 fonts aren't Universal-PiVariant: treat Courier as it.
    monkeypatch.setattr(X, "PI_FONT_RE", X.re.compile("cour", X.re.I))


def _cambrian(page):
    for i, (label, head) in enumerate(
        [
            ("n", "Nopah Formation (Upper Cambrian)"),
            ("b", "Bonanza King Formation (Upper and Middle Cambrian)"),
            ("c", "Carrara Formation (Middle and Lower Cambrian)"),
        ]
    ):
        _unit(page, 100 + 60 * i, label, head, glyph="e", head_x=110)
    _unit(page, 280, "g", "Granite of Frazier Mountain (Proterozoic)", "a", 110)


def test_pi_glyphs_are_learned_from_the_feature_codes(tmp_path, pi_font):
    codes = X.CodeSet(dict.fromkeys(["Cn", "Cb", "Cc", "Pg", "Qa"]))
    with pymupdf.open(_pdf(tmp_path, _cambrian)) as doc:
        # 'e' makes three codes as C; 'a' has one label, and only P fits it.
        assert X.learn_pi_glyphs(doc, codes) == {"pi:e": "C", "pi:a": "P"}
        assert X.learn_pi_glyphs(doc, None) == {}
        # No prefix makes a code of these labels: nothing is guessed.
        assert X.learn_pi_glyphs(doc, X.CodeSet({"Qa": None, "Tb": None})) == {}


def test_pi_glyph_codes_resolve(tmp_path, pi_font):
    codes = X.CodeSet(dict.fromkeys(["Cn", "Cb", "Cc", "Pg", "Qa"]))
    rows, _ = X.extract_file(_pdf(tmp_path, _cambrian), codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Cn", "Cb", "Cc", "Pg"}
    assert got["Cb"].name.startswith("Bonanza King Formation")
    assert got["Cb"].description.startswith("Light- to dark-gray")


def test_pi_glyph_with_two_readings_is_left_alone(tmp_path, pi_font):
    # 'b' is Cb and Pb alike: no prefix wins, so the glyph isn't mapped.
    codes = X.CodeSet(dict.fromkeys(["Cb", "Pb"]))

    def draw(page):
        _unit(page, 100, "b", "Bonanza King Formation (Cambrian)", "e", 110)

    with pymupdf.open(_pdf(tmp_path, draw)) as doc:
        assert X.learn_pi_glyphs(doc, codes) == {}


def test_margin_codes_at_one_tab_stop(tmp_path):
    # USGS I-2755: codes at 72 pt, heads at 144 pt. 'DSd' ends 54 pt (6
    # sizes) from its head, 'Ou' and 'Dc' farther. The first entry must not
    # take the units below it.
    units = [
        ("DSd", "Dolomite of the Spotted Range (Devonian and Silurian)"),
        ("Ou", "Sedimentary Rocks of Bare Mountain (Ordovician)"),
        ("Dc", "Carbonate Rocks of Calico Hills (Devonian)"),
        ("Mc", "Chainman Shale (Mississippian)"),
    ]

    def draw(page):
        for i, (code, head) in enumerate(units):
            _unit(page, 100 + 40 * i, code, head)

    codes = X.CodeSet(dict.fromkeys(c for c, _ in units))
    rows, _ = X.extract_file(_pdf(tmp_path, draw), codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"DSd", "Ou", "Dc", "Mc"}
    assert got["Ou"].name.startswith("Sedimentary Rocks of Bare Mountain")
    assert "Carbonate Rocks" not in got["Ou"].description
