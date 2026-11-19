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
