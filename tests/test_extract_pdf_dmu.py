"""Tests for rocktalk/extract_pdf_dmu.py (#6).

Synthetic PDFs reproduce the three layouts seen on the test sheets:
legend boxes left of the entries (SDGS/NDGS map sheets), codes on the
head's baseline (USGS pamphlet), and codes inline in the head.

Set DMU_TEST_PDF_DIR to a directory holding the issue's test files to run
the acceptance checks against the real PDFs as well.
"""

import csv
import json
import os
from pathlib import Path

import pymupdf
import pytest

import extract_pdf_dmu as X

LOREM = ("Unconsolidated to loosely consolidated clay to boulder sized clasts, "
         "sub-angular to rounded, deposited along modern drainages")


def _sheet(tmp_path, draw) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=1200, height=900)
    draw(page)
    out = tmp_path / "sheet.pdf"
    doc.save(out)
    return out


def _entry(page, x, y, name, body, code=None, code_dx=-30, code_dy=12, size=8):
    """A legend entry: bold "Name - " head, regular body, optional box label."""
    page.insert_text((x, y), name + " - ", fontsize=size, fontname="hebo")
    w = pymupdf.get_text_length(name + " - ", fontname="hebo", fontsize=size)
    words, line, lines = body.split(), "", []
    for wd in words:
        if len(line) + len(wd) > 60:
            lines.append(line)
            line = ""
        line += wd + " "
    lines.append(line)
    page.insert_text((x + w, y), lines[0], fontsize=size, fontname="helv")
    for i, ln in enumerate(lines[1:], 1):
        page.insert_text((x, y + i * size * 1.2), ln, fontsize=size, fontname="helv")
    if code:
        page.insert_text((x + code_dx, y + code_dy), code, fontsize=size, fontname="helv")


def _map_sheet(page):
    # Map face: unit labels scattered over the map, next to no prose.
    for i, (code, x, y) in enumerate([("Qal", 100, 100), ("Qt1", 300, 220), ("Kb", 150, 400),
                                      ("Qal", 420, 600), ("Kb", 500, 300), ("Qt1", 250, 700)]):
        page.insert_text((x, y), code, fontsize=8, fontname="helv")
    page.insert_text((300, 150), "Belle Fourche Creek", fontsize=9, fontname="helv")
    # Legend column.
    _entry(page, 900, 100, "Alluvium", LOREM, code="Qal")
    _entry(page, 900, 180, "Terrace deposit 1", LOREM, code="Qt1")
    _entry(page, 900, 260, "Belle Fourche Shale", LOREM, code="Kb")
    _entry(page, 900, 340, "Gypsum Spring Formation", LOREM)            # no box label


CODESET = X.CodeSet({"Qal": "Alluvium", "Qt1": "Terrace Deposit", "Kb": "Belle Fourche",
                     "Jgs": "Gypsum Spring", "TRPs": "Spearfish"})


def test_map_sheet_legend_boxes_archetype_b(tmp_path):
    rows, rep = X.extract_file(_sheet(tmp_path, _map_sheet), CODESET, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qal", "Qt1", "Kb", "Jgs"}
    assert rep["missing"] == ["TRPs"]
    assert rep["duplicates"] == []
    # Every accepted row is a legend entry, not a map-face label.
    for r in rows:
        assert r.bbox[0] >= 899, r
        assert len(r.description.split()) >= 6
        assert r.page == 1
    assert got["Qal"].match_method == "left/exact"
    assert got["Qal"].name == "Alluvium"
    assert got["Qal"].description.startswith("Unconsolidated")
    # Jgs has no box label: matched on its GIS name, at review threshold.
    assert got["Jgs"].match_method == "name"
    assert got["Jgs"].extraction_confidence == X.REVIEW_THRESHOLD


def test_inline_geoage_code(tmp_path):
    def draw(page):
        page.insert_text((900, 100), "Spearfish Formation - ^Ps - " + LOREM[:50],
                         fontsize=8, fontname="helv")
        page.insert_text((900, 110), LOREM[50:], fontsize=8, fontname="helv")
    path = _sheet(tmp_path, draw)
    # Base-14 fonts are not GeoAge, so map the glyph explicitly as a GeoAge
    # font would: patch the font test to treat Helvetica as GeoAge.
    orig = X.GEOAGE_FONT_RE
    X.GEOAGE_FONT_RE = X.re.compile("helv", X.re.I)
    try:
        rows, rep = X.extract_file(path, CODESET, allow_ocr=False)
    finally:
        X.GEOAGE_FONT_RE = orig
    assert [(r.unit_code_raw, r.unit_code_norm, r.name) for r in rows] == \
        [("TRPs", "TRPs", "Spearfish Formation")]
    assert rows[0].match_method == "inline/exact"


def _pamphlet(page):
    y = 80
    page.insert_text((200, y), "DESCRIPTION OF MAP UNITS", fontsize=12, fontname="hebo")
    y += 20
    page.insert_text((200, y), "HOLOCENE AND LATE WISCONSIN", fontsize=10, fontname="hebo")
    y += 16
    for code, head, extra in [("al", "ALLUVIUM", None),
                              ("jca", "LANDSLIDE DEPOSITS, CLAYEY DISINTEGRATION RESIDUUM,",
                               "AND SHEETWASH ALLUVIUM"),
                              ("tlx", "Ground moraine", None),
                              ("tlx", "End moraine", None)]:
        page.insert_text((72, y), code, fontsize=10, fontname="helv")
        if extra:
            page.insert_text((99, y), head, fontsize=10, fontname="helv")
            y += 12
            page.insert_text((117, y), extra + " - " + LOREM[:40], fontsize=10, fontname="helv")
        else:
            page.insert_text((99, y), head + " - " + LOREM[:40], fontsize=10, fontname="helv")
        y += 12
        page.insert_text((117, y), LOREM[40:], fontsize=10, fontname="helv")
        y += 14


def test_pamphlet_baseline_codes_and_families(tmp_path):
    codes = X.CodeSet({"al": "ALLUVIUM", "jca": "LANDSLIDE DEPOSITS",
                       "tlx(g)": "LOAMY TILL--Ground moraine", "tlx(e)": "LOAMY TILL--End moraine"})
    rows, rep = X.extract_file(_sheet(tmp_path, _pamphlet), codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"al", "jca", "tlx(g)", "tlx(e)"}
    assert got["jca"].name.endswith("AND SHEETWASH ALLUVIUM")    # multi-line head
    assert got["jca"].description.startswith("Unconsolidated")
    assert got["tlx(e)"].match_method == "baseline/family_by_name"
    assert got["al"].age_text == "HOLOCENE AND LATE WISCONSIN"


def test_archetype_c_without_code_set(tmp_path):
    rows, rep = X.extract_file(_sheet(tmp_path, _map_sheet), None, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert {"Qal", "Qt1", "Kb"} <= set(got)
    assert all(not r.verified for r in rows)
    assert "Gypsum Spring Formation" not in {r.name for r in rows if r.unit_code_norm}
    assert "missing" not in rep


def _boxed_heads(page):
    """Nebraska CSD style (as OCR reads it): "Qa Alluvium (Holocene)" with
    no separator, then an italic summary and a paragraph below."""
    y = 100
    for code, head in [("Qa", "Alluvium (Holocene)"),
                       ("Qap1", "Platte River Alluvium, recent braided channel belt (late Holocene)")]:
        page.insert_text((700, y), f"{code} {head}", fontsize=10, fontname="helv")
        page.insert_text((730, y + 16), "Silt and clay with local sandy deposits.",
                         fontsize=10, fontname="helv")
        page.insert_text((730, y + 34), LOREM[:60], fontsize=10, fontname="helv")
        page.insert_text((730, y + 46), LOREM[60:] + ".", fontsize=10, fontname="helv")
        y += 80
    # Prose that starts with a capitalised word must not become a code.
    page.insert_text((700, y), "Late Holocene and largely historic sediments", fontsize=10,
                     fontname="helv")


def test_boxed_heads_without_separator(tmp_path):
    rows, rep = X.extract_file(_sheet(tmp_path, _boxed_heads), None, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qa", "Qap1"}
    assert got["Qa"].name == "Alluvium (Holocene)"
    assert got["Qa"].description.startswith("Silt and clay with local sandy deposits. Unconsolidated")
    assert got["Qap1"].name.startswith("Platte River Alluvium")


def _vgs_legend(page):
    """Vermont GS sheet (VG10-3 Craftsbury, VG2017-6 Joes Pond): a bold box
    label, larger than the text and a few points below the head line, ~40 pt
    left of 'Name. Description' paragraphs at an even line spacing."""
    y = 100
    for code, name, body in [
            ("Hal", "Alluvium", "Silt, sand, and gravel deposited by modern streams. " + LOREM),
            ("Hpm", "Wetland Deposits, Peat or Muck",
             "Thick accumulation of organic matter with minor clastic sediment. " + LOREM),
            ("Pt", "Till, Thin", "Descriptions as in preceding unit, bedrock outcrops common. "
             "Thickness: generally less than 6 meters."),
            ("Pl", "Lake Deposits, undifferentiated", "")]:
        page.insert_text((700, y + 9), code, fontsize=14, fontname="hebo")
        text = f"{name}. {body}".strip()
        lines, line = [], ""
        for wd in text.split():
            if len(line) + len(wd) > 55:
                lines.append(line)
                line = ""
            line += wd + " "
        lines.append(line)
        for i, ln in enumerate(lines):
            page.insert_text((745, y + i * 12), ln, fontsize=10, fontname="helv")
        y += 12 * len(lines) + 14
    # A map-face label next to a place name is not a legend entry.
    page.insert_text((100, 100), "Hal", fontsize=14, fontname="hebo")
    page.insert_text((130, 95), "Black River", fontsize=10, fontname="helv")


def test_vgs_box_labels_below_dot_heads(tmp_path):
    codes = X.CodeSet({"Hal": None, "Hpm": None, "Pt": None, "Pl": None})
    rows, rep = X.extract_file(_sheet(tmp_path, _vgs_legend), codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    # Pl's entry is a name with no description, so it gives no row.
    assert set(got) == {"Hal", "Hpm", "Pt"}
    assert rep["missing"] == ["Pl"]
    assert got["Hal"].name == "Alluvium"
    assert got["Hal"].description.startswith("Silt, sand, and gravel deposited")
    assert got["Hpm"].name == "Wetland Deposits, Peat or Muck"
    # The full stop ends the name even with a colon later in the text.
    assert got["Pt"].name == "Till, Thin"
    assert got["Pt"].description.startswith("Descriptions as in preceding unit")
    assert all(r.match_method == "baseline/exact" and r.bbox[0] >= 744 for r in rows)


def test_duplicate_code_goes_to_review(tmp_path):
    def draw(page):
        _entry(page, 900, 100, "Weathered Granite", LOREM, code="pC")
        _entry(page, 900, 180, "Granitic Rocks", LOREM, code="pC")
    rows, rep = X.extract_file(_sheet(tmp_path, draw), None, allow_ocr=False)
    assert rep["duplicates"] == ["pC"]
    low = [r for r in rows if r.extraction_confidence < X.REVIEW_THRESHOLD]
    assert len(low) == 1 and low[0].match_method.endswith("/duplicate")

    queue = tmp_path / "review" / "q.csv"
    assert X.write_review_queue(rows, queue, context={"file": "sheet.pdf"}) == 1
    with queue.open() as fh:
        (rec,) = list(csv.DictReader(fh))
    assert rec["file"] == "sheet.pdf" and json.loads(rec["bbox"])


@pytest.mark.parametrize("raw,norm", [
    ("Qal", "Qal"), (" Qc r ", "Qcr"), ("pꞒ", "pC"), ("Q₁", "Q1"), ("b′", "b'"), ("Ʀc", "TRc"),
])
def test_normalize_code(raw, norm):
    assert X.normalize_code(raw) == norm


def test_geoage_span_mapping():
    span = {"text": "^Psg", "font": "FGDCGeoAge"}
    assert X._span_text(span, X.GEOAGE_GLYPHS) == "TRPsg"
    assert X._span_text({"text": "^", "font": "ArialMT"}, X.GEOAGE_GLYPHS) == "^"


def test_maryland_ages_font_maps_cambrian():
    # MGS geologic text (#40): '[\h]' and '_cm' in AAAGESLight are Ch and Ccm.
    assert X._span_text({"text": "\\h", "font": "AAAGESLight"}, X.GEOAGE_GLYPHS) == "Ch"
    assert X._span_text({"text": "_cm", "font": "AAAGESLight"}, X.GEOAGE_GLYPHS) == "Ccm"
    assert X._span_text({"text": "\\h", "font": "TimesNewRoman"}, X.GEOAGE_GLYPHS) == "\\h"
    pdf = Path(__file__).parent / "fixtures" / "mgs" / "middl_gtext.pdf"
    with X.pymupdf.open(pdf) as doc:
        rows = X.read_rows(doc, X.GEOAGE_GLYPHS)
    assert any(r.text == "[Ch]" for r in rows) and not any("\\" in r.text for r in rows)


@pytest.mark.parametrize("text,code,name", [
    ("ALLUVIUM⎯Reddish brown clay", None, "ALLUVIUM"),
    ("edp  Parabolic dunes⎯U-shaped in plan view", "edp", "Parabolic dunes"),
    ("agp SANDY SILT (Unnamed deposits)⎯Comprises", "agp", "SANDY SILT (Unnamed deposits)"),
    ("Spearfish Formation - TRPs -  Red to pink", "TRPs", "Spearfish Formation"),
    ("FILL DEPOSITS: Cut and fill materials", None, "FILL DEPOSITS"),
    ("SU BGLACIAL TILL: Gray to dark-gray", None, "SU BGLACIAL TILL"),
    ("RESIDUUM 1, AND SHEETWASH ALLUVIUM 2⎯Yellow", None, "RESIDUUM, AND SHEETWASH ALLUVIUM"),
])
def test_split_head(text, code, name):
    row = X.Row(0, 0, text, (0, 0, 100, 10), 10, False, False)
    c, n, _ = X.Entry(0, [row]).split_head()
    assert (c, n) == (code, name)


@pytest.mark.parametrize("text,is_head", [
    ("Terrace deposit 3 - Unconsolidated", True),
    ("Average formation thickness of 600 ft (182.9 m) is calculated", False),
    ("Nebraska)⎯Comprises paleochannel and high terrace alluvium", False),
    ("Compound and complex barchan dunes⎯Crescentic dunes", True),
])
def test_is_head_row(text, is_head):
    assert X._is_head_row(X.Row(0, 0, text, (0, 0, 100, 10), 10, False, False)) is is_head


def test_rank_sibling_docs():
    refs = [
        {"id": 1, "url": "https://x/GQ.zip", "storage_key": "a/GQ.zip", "anchor_text": "GIS data"},
        {"id": 2, "url": "https://x/map.pdf", "storage_key": "a/map.pdf", "anchor_text": "Publication"},
        {"id": 3, "url": "https://x/I-1420_textonly.pdf", "storage_key": "a/t.pdf", "anchor_text": "x"},
        {"id": 4, "url": "https://x/Columbus_SW_Quad.jpg", "storage_key": "a/q.jpg", "anchor_text": "Map"},
    ]
    assert [r["id"] for r in X.rank_sibling_docs(refs)] == [3, 2, 4]


# --------------------------------------------------------------------------
# NBMG pamphlets (#35): two columns, bold "code name (age)" heads
# --------------------------------------------------------------------------

def _bold_head(page, x, y, code, name, body, size=10):
    """`code` and `name` in bold on one baseline, then regular body lines."""
    page.insert_text((x, y), code, fontsize=size, fontname="hebo")
    page.insert_text((x + 32, y), name, fontsize=size, fontname="hebo")
    for i, ln in enumerate(body, 1):
        page.insert_text((x, y + i * size * 1.15), ln, fontsize=size, fontname="helv")


def _nbmg_pamphlet(tmp_path) -> Path:
    doc = pymupdf.open()
    p1 = doc.new_page(width=612, height=792)
    # Left column: introduction (citing Tapf), then the DMU heading near the foot.
    for i in range(5):
        p1.insert_text((58, 80 + i * 12), "Regional setting of the quadrangle and earlier mapping.",
                       fontsize=10, fontname="helv")
    p1.insert_text((58, 150), "Basalt lava flows (Tapf) cap the range.", fontsize=10, fontname="helv")
    p1.insert_text((58, 585), "DESCRIPTION OF MAP UNITS", fontsize=12, fontname="hebo")
    _bold_head(p1, 58, 620, "Qy", "Youngest alluvium (upper Holocene)",
               [LOREM[:55], LOREM[55:]])
    # Right column: above the heading on the page, but after it in reading order.
    # A bold head wrapping under its code (hanging indent).
    _bold_head(p1, 315, 60, "Qls", "Landslide and debris-flow", [])
    p1.insert_text((315, 71.5), "deposits (Holocene)", fontsize=10, fontname="hebo")
    p1.insert_text((315, 83), "Coarse unconsolidated debris shed from steep slopes.",
                   fontsize=10, fontname="helv")
    # Bold head and regular description on one line.
    p1.insert_text((315, 120), "Qc", fontsize=10, fontname="hebo")
    p1.insert_text((347, 120), "Colluvium (Holocene)", fontsize=10, fontname="hebo")
    w = pymupdf.get_text_length("Colluvium (Holocene)", fontname="hebo", fontsize=10)
    p1.insert_text((347 + w + 3, 120), "Poorly sorted silt, sand,", fontsize=10, fontname="helv")
    p1.insert_text((315, 131.5), "and gravel mantling the steep slopes below cliffs.",
                   fontsize=10, fontname="helv")
    # Prose that starts with a code-like word, in regular weight: not a head.
    p1.insert_text((315, 170), "Ely", fontsize=10, fontname="helv")
    p1.insert_text((340, 170), "Limestone is commonly fractured and locally veined",
                   fontsize=10, fontname="helv")
    p1.insert_text((315, 181.5), "by white calcite because it is close to the fault.",
                   fontsize=10, fontname="helv")
    # A word-like code ("Tapf" fails the prefix-code test) on one line with its
    # name: accepted because the text cites it in parentheses.
    p1.insert_text((315, 220), "Tapf Lava flows (Miocene)", fontsize=10, fontname="hebo")
    p1.insert_text((315, 231.5), "Dark gray olivine basalt flows and flow breccia.",
                   fontsize=10, fontname="helv")
    _bold_head(p1, 315, 270, "Tb", "Basalt (Miocene)",
               ["Black vesicular basalt in thin flows on the mesa rims."])
    p2 = doc.new_page(width=612, height=792)
    p2.insert_text((58, 80), "REFERENCES", fontsize=12, fontname="hebo")
    _bold_head(p2, 58, 120, "Qz", "Not a unit (Holocene)", [LOREM[:55]])
    out = tmp_path / "pamphlet.pdf"
    doc.save(out)
    return out


def test_nbmg_pamphlet_bold_heads(tmp_path):
    rows, _ = X.extract_file(_nbmg_pamphlet(tmp_path), None, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    # Qls/Qc/Tapf/Tb sit above the heading on its page but follow it in
    # reading order; Ely is prose; Qz is after REFERENCES.
    assert [r.unit_code_norm for r in rows] == ["Qy", "Qls", "Qc", "Tapf", "Tb"]
    assert got["Qy"].name == "Youngest alluvium (upper Holocene)"
    assert got["Qy"].age_text == "upper Holocene"
    assert got["Qy"].description.startswith("Unconsolidated to loosely")
    assert got["Qls"].name == "Landslide and debris-flow deposits (Holocene)"
    assert got["Qls"].description.startswith("Coarse unconsolidated")
    assert got["Qc"].name == "Colluvium (Holocene)"
    assert got["Qc"].description.startswith("Poorly sorted silt, sand, and gravel")
    assert got["Tapf"].name == "Lava flows (Miocene)"
    assert all(r.page == 1 and len(r.bbox) == 4 for r in rows)


def test_report_without_dmu_heading_gives_nothing_in_archetype_c(tmp_path):
    # NBMG Bulletin 92: a 145-page report with no DMU section. Without a code
    # list its index and references must not become units.
    doc = pymupdf.open()
    p1 = doc.new_page(width=612, height=792)
    for i, (code, name) in enumerate([("Qy", "Youngest alluvium (Holocene)"),
                                      ("Qc", "Colluvium (Holocene)"),
                                      ("Tb", "Basalt (Miocene)")]):
        _bold_head(p1, 58, 100 + i * 60, code, name, [LOREM[:55], LOREM[55:]])
    doc.new_page(width=612, height=792).insert_text((58, 80), "Index of mines", fontsize=10)
    path = tmp_path / "report.pdf"
    doc.save(path)
    assert X.extract_file(path, None, allow_ocr=False)[0] == []
    codes = X.CodeSet({"Qy": None, "Qc": None, "Tb": None})
    assert {r.unit_code_norm for r in X.extract_file(path, codes, allow_ocr=False)[0]} == \
        {"Qy", "Qc", "Tb"}


def test_geoage_private_use_and_control_codes():
    # PUA offset of the keyboard "_" (NBMG M184) and NBMG's subset codes.
    for text in ("mu", "mu", "\x1fmu"):
        assert X._span_text({"text": text, "font": "FGDCGeoAge"}, X.GEOAGE_GLYPHS) == "Cmu"
    assert X._span_text({"text": "\x1ee", "font": "FGDCGeoAge"}, X.GEOAGE_GLYPHS) == "IPe"
    assert X._span_text({"text": "", "font": "FGDCGeoAge"}, X.GEOAGE_GLYPHS) == "TR"


@pytest.mark.parametrize("name,age", [
    ("Youngest alluvium (upper Holocene)", "upper Holocene"),
    ("Metaconglomerate and metaquartzite (Neoproterozoic?)", "Neoproterozoic?"),
    ("Kaibab Limestone (Permian)", "Permian"),
    ("Older conglomerate (unit 2)", None),
    ("Alluvium", None),
])
def test_age_from_name(name, age):
    assert X.age_from_name(name) == age


def test_cited_codes():
    rows = [X.Row(0, 0, t, (0, 0, 100, 10), 10, False, False) for t in (
        "basalt lava flows", "(Tapf) and the tuff (units Tac and Taci); Ely Limestone (IPe),",
        "see (fig. 3) and (Holocene) and (Smith, 1990) and (McCoy)")]
    assert X.cited_codes(rows) == {"Tapf", "Tac", "Taci", "IPe"}


@pytest.mark.parametrize("text,code", [
    ("Qal", "Qal"), ("and", None), ("the", None), ("METHODS", None), ("McCoy", None),
    ("Qbl Lake", None), ("Qc r", "Qcr"),
])
def test_is_code_like_archetype_c(text, code):
    assert X._is_code_like(text, None) == code


def test_needs_ocr_majority_of_pages(tmp_path):
    def pdf(words_per_page):
        doc = pymupdf.open()
        for n in words_per_page:
            page = doc.new_page()
            for i in range(0, n, 10):
                page.insert_text((50, 50 + i), " ".join(["word"] * min(10, n - i)), fontsize=8)
        out = tmp_path / f"{'_'.join(map(str, words_per_page))}.pdf"
        doc.save(out)
        return out
    # A pamphlet with a figure page keeps its text layer.
    assert not X.needs_ocr(pdf([300, 20, 300]))
    assert X.needs_ocr(pdf([0, 0, 300]))
    assert X.needs_ocr(pdf([0]))


def test_ocr_dpi_caps_pixels():
    assert X._ocr_dpi(612, 792) == X.OCR_DPI
    dpi = X._ocr_dpi(4176, 3010)            # NBMG M77 plate, 58 x 42 in.
    assert dpi < X.OCR_DPI and (4176 / 72 * dpi) * (3010 / 72 * dpi) <= X.OCR_MAX_PIXELS


@pytest.mark.skipif(not __import__("shutil").which("tesseract"), reason="tesseract not installed")
def test_tesseract_fallback_without_ocrmypdf(tmp_path, monkeypatch):
    src = pymupdf.open()
    page = src.new_page(width=612, height=200)
    page.insert_text((40, 100), "Qal Alluvium and gravel", fontsize=28)
    scan = pymupdf.open()
    scan.new_page(width=612, height=200).insert_image(
        pymupdf.Rect(0, 0, 612, 200), pixmap=page.get_pixmap(dpi=200))
    path = tmp_path / "scan.pdf"
    scan.save(path)
    assert X.needs_ocr(path)
    real_which = X.shutil.which
    monkeypatch.setattr(X.shutil, "which", lambda n: None if n == "ocrmypdf" else real_which(n))
    out = X.ocr_to_pdf(path, tmp_path)
    with pymupdf.open(out) as doc:
        # Points, not pixels (Tesseract rounds to whole pixels).
        assert doc[0].rect.width == pytest.approx(612, abs=1)
        assert doc[0].rect.height == pytest.approx(200, abs=1)
        words = [w[4] for w in doc[0].get_text("words")]
    assert "Alluvium" in words






def test_best_per_code_keeps_the_better_twin():
    def row(code, conf, name):
        return X.UnitRow(code, code, name, None, "Limestone.", 1, [0, 0, 1, 1], conf, "baseline", False)
    upper, lower = row("Cn", 0.72, "upper plate"), row("Cn", 0.5, "lower plate")
    other, nocode = row("Op", 0.72, "Pogonip"), row(None, 0.72, "no code")
    assert X.best_per_code([upper, other, lower, nocode]) == [upper, other]
    assert X.best_per_code([lower, upper]) == [upper]


def test_source_locator_names_zip_member():
    r = X.UnitRow("Qy", "Qy", "Youngest alluvium", "Holocene", "Silt.", 9, [1, 2, 3, 4],
                  0.72, "baseline", False)
    assert X.source_locator("abc", r, "m188_text.pdf") == {
        "filereference_id": "abc", "member": "m188_text.pdf", "page": 9, "bbox": [1, 2, 3, 4],
        "match_method": "baseline", "verified": False}
    assert "member" not in X.source_locator("abc", r)


# --------------------------------------------------------------------------
# Acceptance checks against the issue's test PDFs (opt-in)
# --------------------------------------------------------------------------

# ------------------------------------------------- outline extraction (#41)

class _GriDoc:
    """A GRI-style map document: running header and footer, a bookmarked
    12 pt bold heading per unit, 10 pt bold source-map sub-heads, 10 pt body.
    Bookmarks point 1.5 pt above the heading, as in the real documents."""

    def __init__(self, pages=3):
        self.doc = pymupdf.open()
        for i in range(pages):
            p = self.doc.new_page(width=612, height=792)
            p.insert_text((380, 58), "TEST GRI Map Document", fontsize=10, fontname="hebo")
            p.insert_text((526, 58), str(i + 1), fontsize=10, fontname="hebo")
            p.insert_text((56, 750), "2024 NPS Geologic Resources Inventory Program",
                          fontsize=8, fontname="heit")
        # Every section hangs off a level-1 root, as in the real documents.
        self.page, self.y, self.toc = 0, 100.0, [[1, "Table of Contents", 1]]

    def _line(self, text, size=10, bold=False):
        self.doc[self.page].insert_text((100, self.y), text, fontsize=size,
                                        fontname="hebo" if bold else "helv")
        self.y += size * 1.12

    def heading(self, title, level, size=12, lines=None):
        self.y += 20
        self.toc.append([level, title, self.page + 1, {
            "kind": pymupdf.LINK_GOTO, "page": self.page,
            "to": pymupdf.Point(57, self.y - size - 1.5)}])
        for ln in lines or [title]:
            self._line(ln, size=size, bold=True)

    def sub(self, text):
        self.y += 8
        self._line(text, bold=True)

    def body(self, *lines, gap=0.0):
        self.y += gap
        for ln in lines:
            self._line(ln)

    def next_page(self):
        self.page, self.y = self.page + 1, 100.0

    def save(self, path):
        self.doc.set_toc(self.toc)
        self.doc.save(path)
        return path


def _gri_pdf(tmp_path) -> Path:
    g = _GriDoc()
    g.heading("Map Unit List", 2, size=14)
    g.body("Qfp - Floodplain deposits")
    g.heading("Qx - Listed but not described (Holocene)", 3)    # not in a DMU section
    g.heading("Map Unit Descriptions", 2, size=14)
    g.body("Descriptions of all geologic map units are presented below.")
    g.heading("Qfp - Floodplain deposits (Holocene)", 3)
    g.sub("Qfp - Flood-Plain Deposit (Holocene)")
    g.body("Mostly pebble gravel and sand; locally cobbly and bouldery. Mostly",
           "overbank deposits but includes islands and river bars in low-",
           "water. Description from source map: Canyon of Lodore North Quadrangle.")
    g.sub("fp - Floodplain and Channel Deposits of Yampa River (Holocene)")
    g.body("Mostly gravel and sand. Description from source map: Haystack Rock",
           "Quadrangle.")
    g.body("A second paragraph after a gap.", gap=11)
    g.heading("Qd - Dune sand (Holocene)", 3)
    g.sub("Qd - Dune Sand (Holocene)")
    g.body("No additional description provided. Unit present on source map:",
           "Mellen Hill Quadrangle.")
    g.heading("Hinsdale Formation", 3)
    g.body("Group text that belongs to no unit.")
    title = "Th - Hinsdale Formation, latite to basalt flows and associated breccias (Miocene)"
    g.heading(title, 4, lines=["Th - Hinsdale Formation, latite to basalt flows and associated",
                               "breccias (Miocene)"])
    g.body("Dark-gray basalt flows. Thickness as much as 300 m.")
    g.next_page()
    g.body("Continues on the next page.")
    g.heading("Kc - Castlegate Sandstone (Upper Cretaceous)", 3)
    g.body("No unit description provided on source map.")
    g.heading("Geologic Cross Sections", 2, size=14)
    g.body("Cross section A-A' text that belongs to no unit.")
    return g.save(tmp_path / "gri.pdf")


GRI_CODES = X.CodeSet({c: None for c in ("Qfp", "Qd", "Th", "Kc", "Qx", "water")})
GRI_REFERENCE = {"Qfp": ("Floodplain deposits", "Holocene"), "Qd": ("Dune sand", "Holocene"),
                 "Th": ("Hinsdale Formation, latite to basalt flows and associated breccias",
                        "Miocene"),
                 "Kc": ("Castlegate Sandstone", "Upper Cretaceous")}


def test_outline_gri_document(tmp_path, monkeypatch):
    # The last page has no text: the layout path would OCR the file.
    monkeypatch.setattr(X, "ocr_to_pdf", lambda *a: pytest.fail("outline PDFs need no OCR"))
    rows, rep = X.extract_file(_gri_pdf(tmp_path), GRI_CODES, reference=GRI_REFERENCE)
    got = {r.unit_code_norm: r for r in rows}

    assert rep["method"] == "outline" and rep["description_source"] == "pdf_text"
    assert set(got) == {"Qfp", "Th"}
    # Placeholders are no description; Qx is bookmarked outside the DMU.
    assert rep["no_description"] == ["Kc", "Qd"]
    assert rep["missing"] == ["Kc", "Qd", "Qx", "water"]
    assert (rep["expected"], rep["matched"], rep["coverage"]) == (6, 2, 0.333)

    qfp = got["Qfp"]
    assert (qfp.unit_code_raw, qfp.name, qfp.age_text) == ("Qfp", "Floodplain deposits", "Holocene")
    # Source sub-heads open blocks; the sub-head symbol "fp" is not a unit.
    assert qfp.description == (
        "Qfp - Flood-Plain Deposit (Holocene)\n"
        "Mostly pebble gravel and sand; locally cobbly and bouldery. Mostly overbank deposits "
        "but includes islands and river bars in low-water. Description from source map: "
        "Canyon of Lodore North Quadrangle.\n\n"
        "fp - Floodplain and Channel Deposits of Yampa River (Holocene)\n"
        "Mostly gravel and sand. Description from source map: Haystack Rock Quadrangle.\n\n"
        "A second paragraph after a gap.")
    assert (qfp.page, qfp.match_method, qfp.verified, qfp.extraction_confidence) == (
        1, "outline/exact", True, 1.0)
    assert qfp.bbox[0] == pytest.approx(100, abs=1)

    # Wrapped heading parsed from the bookmark; text runs onto the next page
    # past the running header and footer, and stops at the next bookmark.
    th = got["Th"]
    assert (th.name, th.age_text) == (
        "Hinsdale Formation, latite to basalt flows and associated breccias", "Miocene")
    assert th.description == ("Dark-gray basalt flows. Thickness as much as 300 m. "
                              "Continues on the next page.")
    for r in rows:
        assert "GRI Map Document" not in r.description
        assert "Inventory Program" not in r.description
        assert "belongs to no unit" not in r.description


def test_outline_without_codes_is_unverified(tmp_path):
    rows, rep = X.extract_file(_gri_pdf(tmp_path), None, allow_ocr=False)
    assert {r.unit_code_norm for r in rows} == {"Qfp", "Th"}
    assert all(not r.verified and r.match_method == "outline/unverified" for r in rows)
    assert all(0.7 <= r.extraction_confidence < 1 for r in rows)
    assert "coverage" not in rep


def test_outline_name_disagreement_goes_to_review(tmp_path):
    ref = {**GRI_REFERENCE, "Th": ("Trachyte porphyry dikes", "Cambrian")}
    rows, _ = X.extract_file(_gri_pdf(tmp_path), GRI_CODES, reference=ref)
    got = {r.unit_code_norm: r.extraction_confidence for r in rows}
    assert got["Qfp"] == 1.0 and got["Th"] < X.REVIEW_THRESHOLD


def _two_maps_pdf(tmp_path) -> Path:
    # Two GRI maps in one document reuse Qaf for different units (GRSA).
    g = _GriDoc()
    g.heading("Digital Geologic-GIS Map of the Park", 2, size=14)
    g.heading("Map Unit Descriptions", 3)
    g.heading("Qaf - Alluvial-fan deposits (early Pleistocene? to late Holocene)", 4)
    g.body("Park map alluvial fan text.")
    g.heading("Qes1 - Eolian sand unit one (latest Holocene)", 4)
    g.body("Park map eolian sand.")
    g.heading("Digital Geologic-GIS Map of the Preserve", 2, size=14)
    g.heading("Map Unit Descriptions", 3)
    g.heading("Qaf - Alluvial fan deposits (Holocene)", 4)
    g.body("Preserve map alluvial fan text.")
    g.heading("Qal - Alluvium (Holocene)", 4)
    g.body("Preserve map alluvium.")
    g.heading("Xgn - Gneiss (Early Proterozoic)", 4)
    g.body("Preserve map gneiss.")
    return g.save(tmp_path / "two_maps.pdf")


@pytest.mark.parametrize("reference, want", [
    # The unit table's name and age pick the entry...
    ({"Qaf": ("Alluvial-fan deposits", "early Pleistocene? to late Holocene")},
     "Park map alluvial fan text."),
    ({"Qaf": ("Alluvial fan deposits", "Holocene")}, "Preserve map alluvial fan text."),
    # ...else the map section holding more of the dataset's codes.
    (None, "Preserve map alluvial fan text."),
])
def test_outline_duplicate_code_across_maps(tmp_path, reference, want):
    codes = X.CodeSet({c: None for c in ("Qaf", "Qal", "Xgn")})
    rows, rep = X.extract_file(_two_maps_pdf(tmp_path), codes, allow_ocr=False,
                               reference=reference)
    got = {r.unit_code_norm: r.description for r in rows}
    assert got == {"Qaf": want, "Qal": "Preserve map alluvium.", "Xgn": "Preserve map gneiss."}
    assert rep["duplicates_resolved"] == ["Qaf"] and rep["duplicates"] == []
    assert rep["unresolved"] == ["Qes1"]


def test_no_outline_falls_back_to_layout(tmp_path):
    with pymupdf.open(_sheet(tmp_path, _map_sheet)) as doc:
        assert X.extract_outline_units(doc, CODESET) is None
    _, rep = X.extract_file(_sheet(tmp_path, _map_sheet), CODESET, allow_ocr=False)
    assert "method" not in rep and rep["matched"] == 4


@pytest.mark.parametrize("title, parts", [
    ("Qfp - Floodplain deposits (Holocene)", ("Qfp", "Floodplain deposits", "Holocene")),
    ("Qt - Terrace deposits, undifferentiated (Kansan(?) or older) (Pleistocene)",
     ("Qt", "Terrace deposits, undifferentiated (Kansan(?) or older)", "Pleistocene")),
    ("Kdbc - Dakota Sandstone  (Upper and Lower Cretaceous )",
     ("Kdbc", "Dakota Sandstone", "Upper and Lower Cretaceous")),
    ("Qse/Qt30 - Eolian sand over terrace alluvium (Holocene)",
     ("Qse/Qt30", "Eolian sand over terrace alluvium", "Holocene")),
    ("Tc - Conglomerate on Poverty Mesa", ("Tc", "Conglomerate on Poverty Mesa", None)),
    ("Map Unit Descriptions", None),
    ("Hinsdale Formation", None),
    ("Figure 1 - Index map", None),
])
def test_split_outline_title(title, parts):
    assert X.split_outline_title(title) == parts


def test_reference_from_gis_reads_gri_unit_table():
    csv_path = Path(__file__).parent / "fixtures" / "crosswalk" / "nps_gri_dinounit.csv"
    ref = X.reference_from_gis(str(csv_path), None, "GLG_SYM")
    assert ref["Qal"] == ("Alluvium", "Holocene")
    assert ref["Jm"] == ("Morrison Formation", "Upper Jurassic")


PDF_DIR = os.getenv("DMU_TEST_PDF_DIR")
needs_pdfs = pytest.mark.skipif(not PDF_DIR, reason="DMU_TEST_PDF_DIR not set")


@needs_pdfs
def test_acceptance_sdgs_jolly():
    d = Path(PDF_DIR)
    codes = X.codes_from_gis(str(d / "sd" / "Jolly.gdb"), "Jolly_Geology",
                             "Formation_Symbol", "Formation_Name")
    rows, rep = X.extract_file(d / "GQ24K-38_2024.pdf", codes, allow_ocr=False)
    assert rep["coverage"] >= 0.9
    assert rep["duplicates"] == []
    # Legend column only: no map-face label accepted as a description.
    assert all(r.bbox[0] > 1500 and r.page == 1 and r.description for r in rows)


@needs_pdfs
def test_acceptance_usgs_i1420_nk14():
    d = Path(PDF_DIR)
    codes = X.codes_from_gis(str(d / "nk" / "geo_net_polygon.shp"), None, "GEOCODE", "MAPUNITS")
    rows, rep = X.extract_file(d / "I-1420_nk-14_textonly.pdf", codes, allow_ocr=False)
    units = set(codes.by_norm) - {"Lake", "River"}         # water polygons
    found = {r.unit_code_norm for r in rows}
    assert len(units & found) / len(units) >= 0.9


@needs_pdfs
def test_acceptance_ndgs_hickson():
    rows, rep = X.extract_file(Path(PDF_DIR) / "Hickson_24K_sg.pdf", None, allow_ocr=False)
    # Hand-checked: every legend entry on the sheet, in order.
    assert [r.unit_code_norm for r in rows] == [
        "Af", "Hlsa", "Hls", "Hal", "Hfr", "Hs", "Qb", "Qcr", "Ql", "Qcs", "Ku", "pC", "pC"]
    assert rep["legend_labels_without_entry"] == []


def test_pdf_members_extracts_pdfs_under_generated_names(tmp_path):
    import zipfile
    z = tmp_path / "Joes_Pond.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("JoesPond/PDFs/VG2017-6_Map.pdf", b"%PDF-1.4 map")
        zf.writestr("JoesPond/Contacts_Polygons.shp", b"shp")
        zf.writestr("../../evil.PDF", b"%PDF-1.4 x")
        zf.writestr("JoesPond/PDFs/", b"")
    out = tmp_path / "out"
    out.mkdir()
    got = X.pdf_members(z, out)
    assert [m for m, _ in got] == ["JoesPond/PDFs/VG2017-6_Map.pdf", "../../evil.PDF"]
    assert all(p.parent == out and p.name.startswith("member_") for _, p in got)
    assert got[0][1].read_bytes() == b"%PDF-1.4 map"
    assert not (tmp_path.parent / "evil.PDF").exists()


def test_archive_refs_and_member_locator():
    refs = [{"storage_key": "k/a/Map.pdf", "url": "u/Map.pdf"},
            {"storage_key": "k/b/Wallingford_Town_Surficial.zip", "url": "u/W.zip"}]
    assert X.archive_refs(refs) == [refs[1]]

    class Conn:
        def __init__(self):
            self.params = []

        def execute(self, stmt, params=None):
            self.params.append(params)
            return self

        def scalar(self):
            return "map_unit"

    row = X.UnitRow("Hal", "Hal", "Alluvium", None, "Silt and sand.", 1, [0, 0, 1, 1], 0.9,
                    "baseline/exact", True)
    conn = Conn()
    assert X.write_map_units(conn, "ds", "fr", [row], member="PDFs/VG2017-6_Map.pdf") == 1
    loc = json.loads(conn.params[-1]["loc"])
    assert (loc["filereference_id"], loc["member"], loc["page"]) == ("fr", "PDFs/VG2017-6_Map.pdf", 1)


def test_codes_from_attrs_matches_the_unit_column_case_insensitively():
    # Londonderry: tagged 'LithCode', stored 'LITHCODE'. A miss here ran
    # the extractor without a code list and accepted unverified codes.
    attrs = [{"LITHCODE": "Qt", "DESCRIPTIO": "Till"}, {"LITHCODE": " Qtt "},
             {"LITHCODE": ""}, {"OTHER": "x"}]
    codes = X.codes_from_attrs(attrs, "LithCode")
    assert sorted(codes.raw) == ["Qt", "Qtt"]
    assert X.codes_from_attrs([{"OTHER": "x"}], "LithCode") is None


@needs_pdfs
def test_acceptance_nps_gri_flfo():
    # flfo_geology.pdf (IRMA DataStore), checked against FLFO's GLG_SYM codes.
    codes = X.CodeSet({c: None for c in (
        "Qal", "Qc", "Qg", "Tf5", "Tf4", "Tf3", "Tf2", "Tf1", "Tb", "Twm", "PCg")})
    rows, rep = X.extract_file(Path(PDF_DIR) / "flfo_geology.pdf", codes)
    assert rep["method"] == "outline"
    # Qal: "No unit description provided on source map."
    assert rep["missing"] == rep["no_description"] == ["Qal"]
    twm = next(r for r in rows if r.unit_code_norm == "Twm")
    assert twm.description.startswith("Rhyolitic welded tuff")
    assert twm.description.endswith("(McIntosh and others, 1992).")
