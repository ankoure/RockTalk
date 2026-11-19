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


def test_archive_docs_and_ranking():
    zip_ref = {"id": 7, "url": "https://data.nbmg.unr.edu/public/freedownloads/m/m188.zip",
               "storage_key": "k/m188.zip", "file_type": "zip", "anchor_text": "Publication"}
    docs = X.archive_docs(zip_ref, ["m188_plate.pdf", "m188_text.pdf", "readme.txt",
                                    "gis_unz/inner.pdf", "figs/"])
    assert [d["member"] for d in docs] == ["m188_plate.pdf", "m188_text.pdf"]
    ranked = X.rank_sibling_docs(docs + [
        {"id": 8, "url": "https://x/sheet.pdf", "storage_key": "k/sheet.pdf", "anchor_text": "Map"}])
    assert [d.get("member") or d["id"] for d in ranked] == ["m188_plate.pdf", "m188_text.pdf", 8]
    # The zip itself is not a document.
    assert X.rank_sibling_docs([zip_ref]) == []


def test_zip_name_falls_back_to_unique_file_name(tmp_path):
    import zipfile
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("top/m188_text.pdf", b"%PDF")
    with zipfile.ZipFile(path) as zf:
        assert X._zip_name(zf, "top/m188_text.pdf") == "top/m188_text.pdf"
        assert X._zip_name(zf, "m188_text.pdf") == "top/m188_text.pdf"
        with pytest.raises(KeyError):
            X._zip_name(zf, "other.pdf")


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
