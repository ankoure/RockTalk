"""Tests for rocktalk/descriptions/extract_pdf_dmu.py (#6).

Synthetic PDFs reproduce the layouts seen on the test sheets: legend boxes
left of the entries (SDGS/NDGS map sheets), codes on the head's baseline
(USGS pamphlet), codes inline in the head, and the Michigan GS sheets (#39):
bold "Name." heads, boxes centred on their entries, plain age headings,
several boxes sharing one entry, and legends with no unit names.

Set DMU_TEST_PDF_DIR to a directory holding the issue's test files to run
the acceptance checks against the real PDFs as well.
"""

import csv
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest

from descriptions import extract_pdf_dmu as X

LOREM = (
    "Unconsolidated to loosely consolidated clay to boulder sized clasts, "
    "sub-angular to rounded, deposited along modern drainages"
)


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
        page.insert_text(
            (x + code_dx, y + code_dy), code, fontsize=size, fontname="helv"
        )


def _map_sheet(page):
    # Map face: unit labels scattered over the map, next to no prose.
    for i, (code, x, y) in enumerate(
        [
            ("Qal", 100, 100),
            ("Qt1", 300, 220),
            ("Kb", 150, 400),
            ("Qal", 420, 600),
            ("Kb", 500, 300),
            ("Qt1", 250, 700),
        ]
    ):
        page.insert_text((x, y), code, fontsize=8, fontname="helv")
    page.insert_text((300, 150), "Belle Fourche Creek", fontsize=9, fontname="helv")
    # Legend column.
    _entry(page, 900, 100, "Alluvium", LOREM, code="Qal")
    _entry(page, 900, 180, "Terrace deposit 1", LOREM, code="Qt1")
    _entry(page, 900, 260, "Belle Fourche Shale", LOREM, code="Kb")
    _entry(page, 900, 340, "Gypsum Spring Formation", LOREM)  # no box label


CODESET = X.CodeSet(
    {
        "Qal": "Alluvium",
        "Qt1": "Terrace Deposit",
        "Kb": "Belle Fourche",
        "Jgs": "Gypsum Spring",
        "TRPs": "Spearfish",
    }
)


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
        page.insert_text(
            (900, 100),
            "Spearfish Formation - ^Ps - " + LOREM[:50],
            fontsize=8,
            fontname="helv",
        )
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
    assert [(r.unit_code_raw, r.unit_code_norm, r.name) for r in rows] == [
        ("TRPs", "TRPs", "Spearfish Formation")
    ]
    assert rows[0].match_method == "inline/exact"


def _pamphlet(page):
    y = 80
    page.insert_text((200, y), "DESCRIPTION OF MAP UNITS", fontsize=12, fontname="hebo")
    y += 20
    page.insert_text(
        (200, y), "HOLOCENE AND LATE WISCONSIN", fontsize=10, fontname="hebo"
    )
    y += 16
    for code, head, extra in [
        ("al", "ALLUVIUM", None),
        (
            "jca",
            "LANDSLIDE DEPOSITS, CLAYEY DISINTEGRATION RESIDUUM,",
            "AND SHEETWASH ALLUVIUM",
        ),
        ("tlx", "Ground moraine", None),
        ("tlx", "End moraine", None),
    ]:
        page.insert_text((72, y), code, fontsize=10, fontname="helv")
        if extra:
            page.insert_text((99, y), head, fontsize=10, fontname="helv")
            y += 12
            page.insert_text(
                (117, y), extra + " - " + LOREM[:40], fontsize=10, fontname="helv"
            )
        else:
            page.insert_text(
                (99, y), head + " - " + LOREM[:40], fontsize=10, fontname="helv"
            )
        y += 12
        page.insert_text((117, y), LOREM[40:], fontsize=10, fontname="helv")
        y += 14


def test_pamphlet_baseline_codes_and_families(tmp_path):
    codes = X.CodeSet(
        {
            "al": "ALLUVIUM",
            "jca": "LANDSLIDE DEPOSITS",
            "tlx(g)": "LOAMY TILL--Ground moraine",
            "tlx(e)": "LOAMY TILL--End moraine",
        }
    )
    rows, rep = X.extract_file(_sheet(tmp_path, _pamphlet), codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"al", "jca", "tlx(g)", "tlx(e)"}
    assert got["jca"].name.endswith("AND SHEETWASH ALLUVIUM")  # multi-line head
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
    for code, head in [
        ("Qa", "Alluvium (Holocene)"),
        ("Qap1", "Platte River Alluvium, recent braided channel belt (late Holocene)"),
    ]:
        page.insert_text((700, y), f"{code} {head}", fontsize=10, fontname="helv")
        page.insert_text(
            (730, y + 16),
            "Silt and clay with local sandy deposits.",
            fontsize=10,
            fontname="helv",
        )
        page.insert_text((730, y + 34), LOREM[:60], fontsize=10, fontname="helv")
        page.insert_text((730, y + 46), LOREM[60:] + ".", fontsize=10, fontname="helv")
        y += 80
    # Prose that starts with a capitalised word must not become a code.
    page.insert_text(
        (700, y),
        "Late Holocene and largely historic sediments",
        fontsize=10,
        fontname="helv",
    )


def test_boxed_heads_without_separator(tmp_path):
    rows, rep = X.extract_file(_sheet(tmp_path, _boxed_heads), None, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qa", "Qap1"}
    assert got["Qa"].name == "Alluvium (Holocene)"
    assert got["Qa"].description.startswith(
        "Silt and clay with local sandy deposits. Unconsolidated"
    )
    assert got["Qap1"].name.startswith("Platte River Alluvium")


def _vgs_legend(page):
    """Vermont GS sheet (VG10-3 Craftsbury, VG2017-6 Joes Pond): a bold box
    label, larger than the text and a few points below the head line, ~40 pt
    left of 'Name. Description' paragraphs at an even line spacing."""
    y = 100
    for code, name, body in [
        (
            "Hal",
            "Alluvium",
            "Silt, sand, and gravel deposited by modern streams. " + LOREM,
        ),
        (
            "Hpm",
            "Wetland Deposits, Peat or Muck",
            "Thick accumulation of organic matter with minor clastic sediment. "
            + LOREM,
        ),
        (
            "Pt",
            "Till, Thin",
            "Descriptions as in preceding unit, bedrock outcrops common. "
            "Thickness: generally less than 6 meters.",
        ),
        ("Pl", "Lake Deposits, undifferentiated", ""),
    ]:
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


# --------------------------------------------------------------------------
# Michigan GS map sheets (#39)
# --------------------------------------------------------------------------

BOLD, REG = pymupdf.Font("hebo"), pymupdf.Font("helv")


def _wrap(text, width=70):
    lines, line = [], ""
    for wd in text.split():
        if line and len(line) + len(wd) > width:
            lines.append(line.rstrip())
            line = ""
        line += wd + " "
    return lines + [line.rstrip()]


def _mgs_entry(
    page, x, y, name, body, codes=(), size=10, step=12, label_dx=-70, label_size=None
):
    """A Michigan-style entry: "**Name.** body" wrapped at x, with box labels
    left of it, centred on the entry. Returns the y below the entry."""
    lines = _wrap(name + " " + body) if name else _wrap(body)
    for i, ln in enumerate(lines):
        tw = pymupdf.TextWriter(page.rect)
        if i == 0 and name:
            tw.append((x, y + i * step), name, font=BOLD, fontsize=size)
            tw.append(tw.last_point, ln[len(name) :], font=REG, fontsize=size)
        else:
            tw.append((x, y + i * step), ln, font=REG, fontsize=size)
        tw.write_text(page)
    mid = y + (len(lines) - 1) * step / 2
    for k, code in enumerate(codes):
        dy = (k - (len(codes) - 1) / 2) * 2.2 * size
        page.insert_text(
            (x + label_dx, mid + dy), code, fontsize=label_size or size, fontname="helv"
        )
    return y + len(lines) * step + 2


TILL = (
    "Brown to reddish brown sandy diamicton on rolling to hummocky upland surfaces. "
    "Generally less than 3 m thick. Yellow brown to tan, bedded sands to silt to clay "
    "may underlie the diamicton. The diamicton may be missing in places where sand and "
    "gravel or other materials are present at the surface. Saginaw lobe."
)


def _mgs_sheet(page):
    # Map face: labels with no prose next to them.
    for code, x, y in [
        ("Qds", 80, 120),
        ("Qp", 220, 300),
        ("T01S", 400, 380),
        ("Scarp", 300, 520),
        ("Qsgdf", 150, 640),
    ]:
        page.insert_text((x, y), code, fontsize=8, fontname="helv")
    page.insert_text(
        (700, 80), "Description of Map Units", fontsize=16, fontname="hebo"
    )
    page.insert_text((700, 110), "Holocene", fontsize=11, fontname="helv")
    y = 130
    y = _mgs_entry(
        page,
        780,
        y,
        "Peat and Muck.",
        "Isolated, poorly drained depressions "
        "or flood plains. Underlain by bedded sand and gravel, silt and clay.",
        ["Qp"],
    )
    y = _mgs_entry(
        page,
        780,
        y,
        "Alluvium.",
        "(sand and gravel) Alluvial deposits overlain "
        "by peat and muck of wetland origin.",
        ["Qal"],
    )
    page.insert_text((700, y + 12), "Pleistocene", fontsize=11, fontname="helv")
    y += 22
    y = _mgs_entry(page, 780, y, "Diamicton (till).", TILL, ["Qds"])
    y = _mgs_entry(
        page,
        780,
        y,
        "Sand and Gravel – Collapse and Debris Flow Deposits.",
        "Unit ranges from allochthonous blocks of bedded, well sorted sands and "
        "gravels (slumps) to completely re-mixed sediments.",
        ["Qsgdf"],
    )
    y = _mgs_entry(
        page,
        780,
        y,
        "Till - associated with the Saginaw Lobe.",
        "Sediment consists primarily of poorly sorted silt to fine sand matrix "
        "with lesser amounts of coarse sand to gravel.",
        ["Qts"],
    )
    y += 30
    _mgs_entry(
        page,
        780,
        y,
        "Terrace Deposit.",
        "Flat to gently sloping surface adjacent to "
        "modern streams. Underlain by bedded sand and gravel.",
        ["Qt1", "Qt2", "Qt3"],
    )


def test_michigan_bold_heads_centred_boxes(tmp_path):
    rows, rep = X.extract_file(_sheet(tmp_path, _mgs_sheet), None, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qp", "Qal", "Qds", "Qsgdf", "Qts", "Qt1", "Qt2", "Qt3"}
    assert rep["duplicates"] == [] and rep["legend_labels_without_entry"] == []
    assert got["Qp"].name == "Peat and Muck"
    assert got["Qp"].description.startswith("Isolated, poorly drained")
    assert got["Qp"].age_text == "Holocene" and got["Qds"].age_text == "Pleistocene"
    # A 5-line entry: the box sits at its middle, below the first lines.
    assert got["Qds"].name == "Diamicton (till)"
    assert got["Qds"].description == TILL
    # Separators inside a bold name are part of it; "Till" is not a code.
    assert got["Qsgdf"].name == "Sand and Gravel – Collapse and Debris Flow Deposits"
    assert got["Qts"].name == "Till - associated with the Saginaw Lobe"
    # Three boxes beside one description: one pairs, two share it for review.
    assert {got[c].description for c in ("Qt1", "Qt2", "Qt3")} == {
        got["Qt2"].description
    }
    shared = sorted(c for c in got if got[c].match_method == "shared")
    assert shared == ["Qt1", "Qt3"]
    assert all(got[c].extraction_confidence < X.REVIEW_THRESHOLD for c in shared)
    assert all(r.bbox[0] >= 779 for r in rows)


def _nameless_legend(page):
    """Orangeville quad: no unit names, each entry a block of its own, one
    box with no description."""
    y = 100
    for code, body in [
        (
            "Qdmlm",
            "Hummocky to rolling upland surface, moderate to high relief; "
            "mainly sandy diamicton with boulders. End moraine of the Lake "
            "Michigan Lobe.",
        ),
        (
            "Qf1",
            "Glaciofluvial fan. Bedded sand and gravel on depositional "
            "surface sloping away from moraine.",
        ),
        (
            "Ql1",
            "Low relief terrain at center of the Gun Plain. Sediment "
            "consists of thin bedded sand and silt.",
        ),
    ]:
        y = _mgs_entry(page, 780, y, None, body, [code], label_dx=-60) + 10
    page.insert_text((720, y + 10), "Ql", fontsize=10, fontname="helv")  # box only
    # A label beside prose elsewhere on the sheet is not a legend.
    page.insert_text((200, 600), "Qx", fontsize=10, fontname="helv")
    page.insert_text(
        (240, 600),
        "The quadrangle was mapped as part of the larger county project.",
        fontsize=10,
        fontname="helv",
    )


def test_nameless_legend_pairs_by_column(tmp_path):
    rows, rep = X.extract_file(
        _sheet(tmp_path, _nameless_legend), None, allow_ocr=False
    )
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qdmlm", "Qf1", "Ql1"}
    assert {r.match_method for r in rows} == {"left_unnamed"}
    assert got["Qdmlm"].name is None
    assert got["Qdmlm"].description.startswith("Hummocky to rolling")
    assert (got["Qf1"].name, got["Qf1"].description[:12]) == (
        "Glaciofluvial fan",
        "Bedded sand ",
    )


def test_label_fused_to_bold_head(tmp_path):
    """Edwardsburg quad: "Q al" and "**Alluvium.**" in one PDF line."""

    def draw(page):
        for i, (code, name) in enumerate(
            [("Q p", "Peat and muck."), ("Q al", "Alluvium."), ("Q sg1", "Outwash.")]
        ):
            tw = pymupdf.TextWriter(page.rect)
            y = 100 + i * 14
            tw.append((760, y), code, font=REG, fontsize=10)
            tw.append(tw.last_point, " " + name, font=BOLD, fontsize=10)
            tw.append(
                tw.last_point,
                " Bedded sand and gravel on relatively flat surfaces.",
                font=REG,
                fontsize=10,
            )
            tw.write_text(page)

    rows, rep = X.extract_file(_sheet(tmp_path, draw), None, allow_ocr=False)
    assert [(r.unit_code_norm, r.name) for r in rows] == [
        ("Qp", "Peat and muck"),
        ("Qal", "Alluvium"),
        ("Qsg1", "Outwash"),
    ]


def test_stray_bold_hyphen_is_not_a_label():
    spans = [
        {"text": "Pale", "font": "Arial", "flags": 0},
        {"text": "-", "font": "Arial,Bold", "flags": 16},
        {
            "text": "yellowish-brown, crossbedded sandstone.",
            "font": "Arial",
            "flags": 0,
        },
    ]
    assert X._split_label(spans, X.GEOAGE_GLYPHS) is None


@pytest.mark.parametrize(
    "bold,text,code,name",
    [
        (
            "Peat and Muck.",
            "Peat and Muck. Isolated, poorly drained",
            None,
            "Peat and Muck",
        ),
        ("Kame.", "Kame.Conical hill underlain by bedded sand", None, "Kame"),
        (
            "Glacial Lake Chicago:",
            "Glacial Lake Chicago: Low relief, poorly drained",
            None,
            "Glacial Lake Chicago",
        ),
        (
            "Diamicton (Till) - Lake Michigan Lobe Slope/Upland.",
            "Diamicton (Till) - Lake Michigan Lobe Slope/Upland. Generally massive",
            None,
            "Diamicton (Till) - Lake Michigan Lobe Slope/Upland",
        ),
        (
            "Till - associated with the Saginaw Lobe.",
            "Till - associated with the Saginaw Lobe. Sediment consists",
            None,
            "Till - associated with the Saginaw Lobe",
        ),
        # An open bold run is the name when no separator follows it.
        (
            "Diamicton-Saginaw Lobe Ridge, undifferentiated",
            "Diamicton-Saginaw Lobe Ridge, undifferentiated Mostly clay/silt rich till",
            None,
            "Diamicton-Saginaw Lobe Ridge, undifferentiated",
        ),
        ("Qal - Alluvium.", "Qal - Alluvium. Sand and gravel", "Qal", "Alluvium"),
    ],
)
def test_split_head_bold(bold, text, code, name):
    row = X.Row(0, 0, text, (0, 0, 100, 10), 10, True, False, bold)
    c, n, desc = X.Entry(0, [row]).split_head()
    assert (c, n) == (code, name)
    assert desc and not desc.startswith((".", ":"))


@pytest.mark.parametrize(
    "text,is_age",
    [
        ("Holocene", True),
        ("Holocene/Pleistocene", True),
        ("Pleistocene-Holocene", True),
        ("Quaternary Period - Pleistocene Epoch", True),
        ("HOLOCENE AND LATE WISCONSIN", True),
        ("Alluvium (Holocene)", False),
        ("Late Holocene and largely historic sediments", False),
        ("Holocene alluvium of the Kalamazoo River.", False),
    ],
)
def test_is_age_heading(text, is_age):
    assert (
        X._is_age_heading(X.Row(0, 0, text, (0, 0, 100, 10), 10, False, False))
        is is_age
    )


@pytest.mark.parametrize(
    "text,code",
    [
        ("Qsgdf", "Qsgdf"),
        ("Qdmlm", "Qdmlm"),
        ("Qsggv1", "Qsggv1"),
        ("Q dlm", "Qdlm"),
        ("Holocene", None),
        ("Linear", None),
        ("Glacial", None),
    ],
)
def test_code_like_archetype_c(text, code):
    # Vowel-poor words ("Esker", "Scarp") still pass; a legend column check
    # keeps such map-face labels out (test_michigan_bold_heads_centred_boxes).
    assert X._is_code_like(text, None) == code


def test_write_map_units_keeps_the_best_duplicate():
    class Conn:
        def __init__(self):
            self.params = []

        def execute(self, stmt, params=None):
            if params is None:
                return type("R", (), {"scalar": lambda self: "map_unit"})()
            self.params.append(params)

    def row(desc, conf):
        return X.UnitRow(
            "pC", "pC", "Granite", None, desc, 1, [0, 0, 1, 1], conf, "left", False
        )

    conn = Conn()
    n = X.write_map_units(conn, "d", "f", [row("good", 0.72), row("worse", 0.5)])
    inserts = [p for p in conn.params if "descr" in p]
    assert n == 1 and [p["descr"] for p in inserts] == ["good"]


@pytest.mark.parametrize(
    "raw,norm",
    [
        ("Qal", "Qal"),
        (" Qc r ", "Qcr"),
        ("pꞒ", "pC"),
        ("Q₁", "Q1"),
        ("b′", "b'"),
        ("Ʀc", "TRc"),
    ],
)
def test_normalize_code(raw, norm):
    assert X.normalize_code(raw) == norm


def test_geoage_span_mapping():
    span = {"text": "^Psg", "font": "FGDCGeoAge"}
    assert X._span_text(span, X.GEOAGE_GLYPHS) == "TRPsg"
    assert X._span_text({"text": "^", "font": "ArialMT"}, X.GEOAGE_GLYPHS) == "^"


def test_maryland_ages_font_maps_cambrian():
    # MGS geologic text (#40): '[\h]' and '_cm' in AAAGESLight are Ch and Ccm.
    assert X._span_text({"text": "\\h", "font": "AAAGESLight"}, X.GEOAGE_GLYPHS) == "Ch"
    assert (
        X._span_text({"text": "_cm", "font": "AAAGESLight"}, X.GEOAGE_GLYPHS) == "Ccm"
    )
    assert (
        X._span_text({"text": "\\h", "font": "TimesNewRoman"}, X.GEOAGE_GLYPHS) == "\\h"
    )
    pdf = Path(__file__).parent / "fixtures" / "mgs" / "middl_gtext.pdf"
    with X.pymupdf.open(pdf) as doc:
        rows = X.read_rows(doc, X.GEOAGE_GLYPHS)
    assert any(r.text == "[Ch]" for r in rows) and not any("\\" in r.text for r in rows)


@pytest.mark.parametrize(
    "text,code,name",
    [
        ("ALLUVIUM⎯Reddish brown clay", None, "ALLUVIUM"),
        ("edp  Parabolic dunes⎯U-shaped in plan view", "edp", "Parabolic dunes"),
        (
            "agp SANDY SILT (Unnamed deposits)⎯Comprises",
            "agp",
            "SANDY SILT (Unnamed deposits)",
        ),
        ("Spearfish Formation - TRPs -  Red to pink", "TRPs", "Spearfish Formation"),
        ("FILL DEPOSITS: Cut and fill materials", None, "FILL DEPOSITS"),
        ("SU BGLACIAL TILL: Gray to dark-gray", None, "SU BGLACIAL TILL"),
        (
            "RESIDUUM 1, AND SHEETWASH ALLUVIUM 2⎯Yellow",
            None,
            "RESIDUUM, AND SHEETWASH ALLUVIUM",
        ),
        # MBMG types the em dash as '--'; a later ' - ' in the text is not it.
        (
            "Travertine deposit (Pleistocene) -- Ages of 19.57 + - 0.12 ka",
            None,
            "Travertine deposit (Pleistocene)",
        ),
        ("Qal--Alluvium of modern channels", "Qal", None),  # inline code: rest is text
    ],
)
def test_split_head(text, code, name):
    row = X.Row(0, 0, text, (0, 0, 100, 10), 10, False, False)
    c, n, _ = X.Entry(0, [row]).split_head()
    assert (c, n) == (code, name)


@pytest.mark.parametrize(
    "text,is_head",
    [
        ("Terrace deposit 3 - Unconsolidated", True),
        ("Average formation thickness of 600 ft (182.9 m) is calculated", False),
        ("Nebraska)⎯Comprises paleochannel and high terrace alluvium", False),
        ("Compound and complex barchan dunes⎯Crescentic dunes", True),
        ("Alluvial gravel undivided (Holocene and Pleistocene?) -- Gravel, sand", True),
    ],
)
def test_is_head_row(text, is_head):
    assert (
        X._is_head_row(X.Row(0, 0, text, (0, 0, 100, 10), 10, False, False)) is is_head
    )


# MBMG report layout (OF-480 Paradise Valley, OF-450 Belt): 12 pt, double
# spaced, codes in a column at x=72 and text at x=108, '--' as the dash.
MBMG_PITCH = 27.6


def _mbmg_entry(page, y, head, body_lines, code=None, dash="-- ", text_x=108):
    """One DMU entry. ``code`` alone in the left column, or (code=None) the
    code typed at the start of the bold head, as MBMG does for most units.
    ``text_x``: the text column; a long label needs it further right to stay
    a line of its own, as it is in the reports."""
    x = text_x if code else 72
    if code:
        page.insert_text((72, y), code, fontsize=12, fontname="hebo")
    page.insert_text((x, y), head + " ", fontsize=12, fontname="hebo")
    w = pymupdf.get_text_length(head + " ", fontname="hebo", fontsize=12)
    # Base-14 fonts are Latin-1 only; the built-in CJK font has the em dash.
    font = "helv" if dash.isascii() else "china-s"
    page.insert_text((x + w, y), dash + body_lines[0], fontsize=12, fontname=font)
    for i, ln in enumerate(body_lines[1:], 1):
        page.insert_text((text_x, y + i * MBMG_PITCH), ln, fontsize=12, fontname="helv")
    return y + (len(body_lines) + 0.5) * MBMG_PITCH


def _mbmg_report(page):
    page.insert_text(
        (200, 60), "DESCRIPTION OF MAP UNITS", fontsize=12, fontname="hebo"
    )
    y = 100
    y = _mbmg_entry(
        page,
        y,
        "Qgoc Glacial outwash, Chico advance (Pleistocene)",
        [
            "Dominantly poorly sorted and",
            "stratified gravels of glaciofluvial deposits",
            "associated with the Pinedale advance of the glacier.",
        ],
    )
    y = _mbmg_entry(
        page,
        y,
        "Travertine deposit (Pleistocene)",
        [
            "Deposits of travertine on the east",
            "side of the Yellowstone Valley; quarried for",
            "stone. Two distinct U-Th ages have been reported",
            "for this deposit, 19.57 + - 0.12 ka and 22.64 +- 0.17 ka.",
        ],
        code="Qtr",
    )
    y = _mbmg_entry(
        page,
        y,
        "Qat2 Alluvial gravel, terrace level 2 (Pleistocene)",
        [
            "Gravel",
            "underlying terraces about 40 to 60 ft above streams;",
            "clasts are well rounded and moderately sorted.",
        ],
        dash="\u2014",
    )
    _mbmg_entry(
        page,
        y,
        "IPMa Amsden Formation (Lower Pennsylvanian)",
        [
            "Red to yellowish siltstone",
            "and mudstone with thin beds of cherty limestone",
            "near the top; about 150 ft thick.",
        ],
    )


def test_mbmg_report_layout(tmp_path):
    from units.unit_codes import MBMG_ARCINFO_GLYPHS

    doc = pymupdf.open()
    _mbmg_report(doc.new_page(width=612, height=792))
    path = tmp_path / "MBMG480.pdf"
    doc.save(path)
    # contacts.e00 MBMG_CODE values; '&' is MBMG's Pennsylvanian stand-in.
    codes = X.CodeSet(
        {"Qgoc": None, "Qtr": None, "Qat2": None, "&Ma": None}, MBMG_ARCINFO_GLYPHS
    )
    rows, rep = X.extract_file(path, codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert rep["missing"] == [] and rep["duplicates"] == []
    assert got["Qgoc"].name == "Glacial outwash, Chico advance (Pleistocene)"
    assert got["Qgoc"].description.endswith("Pinedale advance of the glacier.")
    assert got["Qtr"].name == "Travertine deposit (Pleistocene)"
    assert got["Qtr"].description.startswith("Deposits of travertine")
    assert "19.57 + - 0.12 ka" in got["Qtr"].description
    assert got["Qat2"].name == "Alluvial gravel, terrace level 2 (Pleistocene)"
    assert got["Qat2"].description.startswith("Gravel underlying terraces about 40")
    assert (got["&Ma"].unit_code_raw, got["&Ma"].match_method) == (
        "IPMa",
        "baseline/glyph",
    )
    assert got["&Ma"].description.endswith("about 150 ft thick.")


def _mbmg_rows(page, y, rows, pitch=12.7):
    """Rows of an MBMG text pamphlet (OF 271, OF 529): 11 pt, single spaced.
    A row is (code or None, text, bold); in a bold row the text after '|'
    is regular. None leaves a blank line."""
    for row in rows:
        if row is not None:
            code, text, bold = row
            if code:
                page.insert_text((72, y), code, fontsize=11, fontname="helv")
            head, _, rest = text.partition("|") if bold else ("", "", text)
            page.insert_text((108, y), head, fontsize=11, fontname="hebo")
            w = pymupdf.get_text_length(head, fontname="hebo", fontsize=11)
            page.insert_text((108 + w, y), rest, fontsize=11, fontname="helv")
        y += pitch
    return y


def test_mbmg_heads_stacked_over_one_paragraph(tmp_path):
    # MBMG 271: the deposits of one terrace level are headed one under the
    # other and described together. MBMG 586: a head over its members is not
    # one of them. MBMG 481: a pointer to another report describes nothing.
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text(
        (200, 60), "DESCRIPTION OF MAP UNITS", fontsize=11, fontname="hebo"
    )
    _mbmg_rows(
        page,
        100,
        [
            ("Qgo1", "Glacial outwash gravel", True),
            ("Qat4", "Alluvial terrace deposit", True),
            ("Qaf5", "Alluvial fan deposit, oldest", True),
            None,
            (None, "Lowest glacial deposits within valley. Outwash gravels are", False),
            (None, "poorly stratified, unconsolidated deposits, 10-15 m above", False),
            (None, "modern floodplain, of subrounded cobbles and pebbles.", False),
            None,
            ("Tca", "Climbing Arrow Formation (Eocene)", True),
            ("Tcau", "Upper Climbing Arrow Formation| -- Light gray, bentonitic", True),
            (
                None,
                "mudstone and local small lenses of siltstone and sandstone,",
                False,
            ),
            (None, "mostly devoid of modern vegetation other than lichens.", False),
            None,
            ("Pzs", "Paleozoic sedimentary rocks, undivided", True),
            ("Amt", "Archean metamorphic rocks, undivided", True),
            (None, "For more detailed mapping of these units, refer to Vuke", False),
            (None, "and others (2002).", False),
        ],
    )
    path = tmp_path / "MBMG271.pdf"
    doc.save(path)
    codes = X.CodeSet(
        dict.fromkeys(["Qgo1", "Qat4", "Qaf5", "Tca", "Tcau", "Pzs", "Amt"])
    )
    rows, rep = X.extract_file(path, codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows if r.description}
    assert sorted(got) == ["Qaf5", "Qat4", "Qgo1", "Tcau"]
    assert got["Qaf5"].name == "Alluvial fan deposit, oldest"
    assert got["Qaf5"].match_method == "baseline/exact"
    assert (got["Qat4"].name, got["Qat4"].match_method) == (
        "Alluvial terrace deposit",
        "stacked/exact",
    )
    assert got["Qgo1"].name == "Glacial outwash gravel"
    for code in ("Qgo1", "Qat4", "Qaf5"):
        assert got[code].description.startswith("Lowest glacial deposits within")
        assert got[code].description.endswith("cobbles and pebbles.")
    assert got["Tcau"].description.startswith("Light gray, bentonitic mudstone")


def test_mbmg_composite_member_paragraphs(tmp_path):
    # MBMG 529: a composite's head has no text; its members follow, each a
    # paragraph under its own name. The first is read with the head.
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text(
        (200, 60), "DESCRIPTION OF MAP UNITS", fontsize=11, fontname="hebo"
    )
    _mbmg_rows(
        page,
        100,
        [
            (
                "Kmdt",
                "Muddy Sandstone and Thermopolis Formation, undivided (Lower",
                True,
            ),
            (None, "Cretaceous) (Kmt of Kellogg and Williams, 2000)", True),
            None,
            (None, "Muddy Sandstone:| Thin-to medium-bedded, medium- to coarse-", True),
            (None, "grained, brown to brownish gray, clayey, ledge-forming", False),
            (None, "salt-and-pepper sandstone. About 15 m thick.", False),
            None,
            (
                None,
                "Thermopolis Formation:| Composed of an upper sequence that is",
                True,
            ),
            (None, "black to dark-gray, locally carbonaceous, fissile shale.", False),
            (None, "Thickness throughout quadrangle about 70-80 m.", False),
            None,
            ("Jme", "Morrison Formation and", True),
            (None, "Ellis Group, undivided| -- Variegated mudstone over brown,", True),
            (None, "glauconitic sandstone and oolitic limestone; 100 m thick.", False),
        ],
    )
    path = tmp_path / "ennis-text.pdf"
    doc.save(path)
    codes = X.CodeSet(
        {
            "Kmdt": "Muddy Sandstone and Thermopolis Formation",
            "Kmd": "Muddy Formation",
            "Kt": "Thermopolis Formation",
            "Jme": "Morrison Formation and Ellis Group",
            "Je": "Ellis Group",
        }
    )
    rows, rep = X.extract_file(path, codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows if r.description}
    assert sorted(got) == ["Jme", "Kmd", "Kmdt", "Kt"]
    assert got["Kmdt"].name.endswith("(Kmt of Kellogg and Williams, 2000)")
    assert got["Kmdt"].description.startswith("Muddy Sandstone: Thin-to medium-")
    assert (got["Kmd"].name, got["Kmd"].match_method) == (
        "Muddy Sandstone",
        "member_name",
    )
    assert got["Kmd"].description.startswith("Thin-to medium-bedded")
    assert got["Kmd"].description.endswith("About 15 m thick.")
    assert got["Kt"].description.startswith("Composed of an upper sequence")
    # A wrapped head is one name: "Ellis Group" is not a member of it.
    assert got["Jme"].name == "Morrison Formation and Ellis Group, undivided"
    assert got["Jme"].description.startswith("Variegated mudstone")


def test_bracketed_code_after_another_label_is_not_a_member():
    # MBMG 543: "Qls (Tfet)" is a landslide in Tfet; the sentence is about Qls.
    codes = X.CodeSet(dict.fromkeys(["Qls", "Tfet", "IPat"]))
    text = (
        "Ranges from chaotically oriented debris to slump blocks of bedrock. "
        "Landslide deposits labeled Qls (Tfet) between Wigwam and Moran Creeks "
        "are composed of pale-gray rhyolitic ash. "
        "The Atoka Formation (IPat) consists of gray shale and thin sandstone."
    )
    found = X._mentioned_members(
        [(text, 1, [0, 0, 1, 1], None, 0.9, "pdf_text")], codes, {"Qls"}
    )
    assert [r.unit_code_norm for r in found] == ["IPat"]


def test_mbmg_report_label_variants(tmp_path):
    # Labels MBMG reports print that differ from the GIS code (#26).
    from units.unit_codes import MBMG_ARCINFO_GLYPHS

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text(
        (200, 60), "DESCRIPTION OF MAP UNITS", fontsize=12, fontname="hebo"
    )
    y = 100
    # OF 537: a footnote mark on the label ("*Map unit with age information
    # from fossils").
    y = _mbmg_entry(
        page,
        y,
        "Madison Valley Formation (Late Miocene)",
        [
            "Pinkish-tan, tan,",
            "and very light gray, unconsolidated to indurated,",
            "tuffaceous silt or siltstone and marlstone.",
        ],
        code="Tmva*",
        text_x=144,
    )
    # OF 509: the subscript set off by a space in a head-row code.
    y = _mbmg_entry(
        page,
        y,
        "Qat 1 Alluvial terrace deposit, youngest",
        [
            "Deposits on irregularly shaped,",
            "unpaired terraces 3 to 6 ft above the",
            "modern floodplain.",
        ],
        dash="- ",
    )
    # OF 524, 543: a composite whose text lists its formations, under a
    # kerning-split label: 'JTR s' is J@s, 'P IP Ms' is P&Ms.
    y = _mbmg_entry(
        page,
        y,
        "Sedimentary rocks, undivided (Jurassic)",
        ["Includes Morrison", "Formation, Ellis Group, and Chugwater Formation."],
        code="JTR s",
        text_x=144,
    )
    y = _mbmg_entry(
        page,
        y,
        "Permian rocks, undivided",
        ["Includes Shedhorn,", "Quadrant, and Amsden Formations."],
        code="P IP Ms",
        text_x=144,
    )
    # A name with no text stays undescribed, and so does one whose next line
    # is a group heading, bold like the name (OF 543: "Cretaceous igneous rocks").
    y = _mbmg_entry(
        page, y, "Basalt (Oligocene?)", [""], code="Tba", dash="", text_x=144
    )
    _mbmg_entry(
        page,
        y,
        "Rhyolite and/or dacite (early Tertiary)",
        [""],
        code="TKrda",
        dash="",
        text_x=144,
    )
    page.insert_text(
        (144, y + MBMG_PITCH), "Cretaceous igneous rocks", fontsize=12, fontname="hebo"
    )
    path = tmp_path / "MBMG537.pdf"
    doc.save(path)
    codes = X.CodeSet(
        {c: None for c in ("Tmva", "Qat1", "J@s", "P&Ms", "Tba", "TKrda")},
        MBMG_ARCINFO_GLYPHS,
    )
    rows, rep = X.extract_file(path, codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows if r.description}
    assert set(got) == {"Tmva", "Qat1", "J@s", "P&Ms"}
    assert got["Tmva"].unit_code_raw == "Tmva"
    assert got["Tmva"].description.endswith("siltstone and marlstone.")
    assert got["Qat1"].name == "Alluvial terrace deposit, youngest"
    assert got["Qat1"].description.startswith("Deposits on irregularly shaped")
    assert (
        got["J@s"].description
        == "Includes Morrison Formation, Ellis Group, and Chugwater Formation."
    )
    assert got["P&Ms"].match_method == "baseline/glyph"
    assert (
        got["P&Ms"].description == "Includes Shedhorn, Quadrant, and Amsden Formations."
    )


def test_label_text():
    from units.unit_codes import GEOAGE_FONT_MAP

    assert X._label_text(" Tcar** ") == "Tcar"  # OF 537 footnote marks
    assert X._label_text("Q*") == "Q"
    # A plain-font caret is Cambrian only where that is the feature code:
    # OF 593's '^rl' is the gdb's GeoAge '_rl'; OF 490's '^td' is Triassic.
    of593 = X.CodeSet({"_rl": None, "_h": None}, GEOAGE_FONT_MAP)
    assert X._label_text("^rl ", of593) == "Crl"
    of490 = X.CodeSet({"^td": None, "_h": None}, GEOAGE_FONT_MAP)
    assert X._label_text("^td", of490) == "^td"
    assert X._label_text("^rl") == "^rl"  # no code list: as printed


def _labelled_entry(code, lines):
    a = X.Anchor(0, code, code, (72, 0, 90, 10), 10, False)
    rows = [
        X.Row(0, 0, t, (108, 12 * i, 560, 12 * i + 10), 10, False, False)
        for i, t in enumerate(lines)
    ]
    return X.Entry(0, rows, after_anchor=a)


def test_caps_name_wraps_to_its_age():
    # MBMG 483: a caps name not yet closed by its age goes on to the next
    # caps row; the description starts after it.
    e = _labelled_entry(
        "Csm",
        [
            "MARBLE AND QUARTZITE OF THE METAMORPHOSED RED LION, HASMARK, SILVER HILL AND",
            "FLATHEAD FORMATIONS (CAMBRIAN)",
            "Includes marble, quartzite, gneiss, schist, and phyllite.",
        ],
    )
    _, name, desc = e.split_head()
    assert name.endswith("SILVER HILL AND FLATHEAD FORMATIONS (CAMBRIAN)")
    assert desc == "Includes marble, quartzite, gneiss, schist, and phyllite."
    # A name closed by its age keeps a caps description out of it.
    e = _labelled_entry(
        "Qal",
        [
            "ALLUVIUM (HOLOCENE)",
            "SAND, GRAVEL, AND SILT, POORLY SORTED",
            "ALONG ACTIVE CHANNELS.",
        ],
    )
    _, name, desc = e.split_head()
    assert (name, desc) == (
        "ALLUVIUM (HOLOCENE)",
        "SAND, GRAVEL, AND SILT, POORLY SORTED ALONG ACTIVE CHANNELS.",
    )


@pytest.mark.parametrize(
    "text,bare",
    [
        (
            "Andesite and basalt (Oligocene and Eocene)",
            True,
        ),  # MBMG 543: a name, no text
        ("Basalt (Oligocene?)", True),
        ("Silt and clay deposited in glacial lakes (Pleistocene)", False),
        ("Includes Quadrant and Amsden Formations.", False),
        ("Gravel. Clasts as large as boulders (Holocene)", False),
    ],
)
def test_bare_name(text, bare):
    assert X._bare_name(text) is bare


def test_labelled_head_still_needs_prose():
    # The labelled-head allowance takes one lower-case word, not none: map-face
    # labels after a dash ("Spring Creek 620 Lone Mountain 937") are no text.
    assert X._prose_like("Includes Quadrant and Amsden Formations", min_lower=1)
    assert not X._prose_like("Spring Creek 620 Lone Mountain 937", min_lower=1)


@pytest.mark.parametrize(
    "printed,gis,family",
    [
        # MBMG reports type the Cambrian symbol as a look-alike: the Cyrillic
        # Ukrainian Ie (OF 579 'Єsh', the ArcInfo code '^sh') or the euro sign
        # (OF 483 '€s', the gdb's GeoAge '_s').
        ("Єsh", "^sh", "mbmg_arcinfo"),
        ("OЄs", "O^s", "mbmg_arcinfo"),
        ("€s", "_s", "mbmg"),
    ],
)
def test_cambrian_look_alikes_resolve(printed, gis, family):
    codes = X.CodeSet({gis: None}, X.code_glyphs(family))
    hit, method, _ = codes.resolve(X.normalize_code(printed), None)
    assert hit == X.normalize_code(gis) and method in ("exact", "glyph")


def test_table_of_contents_does_not_hide_the_dmu(tmp_path):
    # MBMG 664: page 3 lists "Description of Map Units....6" and
    # "References....12" before the real headings.
    doc = pymupdf.open()
    toc = doc.new_page(width=1200, height=900)
    toc.insert_text((72, 80), "CONTENTS", fontsize=12, fontname="hebo")
    toc.insert_text(
        (72, 110),
        "Description of Map Units" + "." * 40 + "2",
        fontsize=10,
        fontname="helv",
    )
    toc.insert_text(
        (72, 125), "References" + "." * 54 + "3", fontsize=10, fontname="helv"
    )
    _pamphlet(doc.new_page(width=1200, height=900))
    doc.new_page(width=1200, height=900).insert_text(
        (72, 80), "REFERENCES", fontsize=12, fontname="hebo"
    )
    path = tmp_path / "report.pdf"
    doc.save(path)
    codes = X.CodeSet({"al": "ALLUVIUM", "jca": "LANDSLIDE DEPOSITS"})
    rows, rep = X.extract_file(path, codes, allow_ocr=False)
    assert {r.unit_code_norm for r in rows} == {"al", "jca"}
    assert all(r.page == 2 for r in rows)


def test_code_glyph_alias_does_not_shadow_a_real_code():
    from units.unit_codes import MBMG_ARCINFO_GLYPHS

    # A map with both 'IPMa' and '&Ma' keeps 'IPMa' for itself.
    codes = X.CodeSet({"IPMa": None, "&Ma": None}, MBMG_ARCINFO_GLYPHS)
    assert codes.resolve("IPMa", None) == ("IPMa", "exact", 1.0)
    assert (
        X.CodeSet({"&Ma": None}).resolve("IPMa", None)[0] is None
    )  # no family: no alias


def test_rank_sibling_docs():
    refs = [
        {
            "id": 1,
            "url": "https://x/GQ.zip",
            "storage_key": "a/GQ.zip",
            "anchor_text": "GIS data",
        },
        {
            "id": 2,
            "url": "https://x/map.pdf",
            "storage_key": "a/map.pdf",
            "anchor_text": "Publication",
        },
        {
            "id": 3,
            "url": "https://x/I-1420_textonly.pdf",
            "storage_key": "a/t.pdf",
            "anchor_text": "x",
        },
        {
            "id": 4,
            "url": "https://x/Columbus_SW_Quad.jpg",
            "storage_key": "a/q.jpg",
            "anchor_text": "Map",
        },
    ]
    assert [r["id"] for r in X.rank_sibling_docs(refs)] == [3, 2, 4]


def test_rank_sibling_docs_reads_the_stored_name_and_puts_surficial_first():
    # UMN Conservancy (DSpace): every URL ends in /content, and the stored
    # file carries the plate's name. Chisago County atlas, C-22.
    def ref(i, name):
        return {
            "id": i,
            "url": f"https://conservancy.umn.edu/server/api/core/bitstreams/{i}/content",
            "storage_key": f"ngmdb/page/sha/{name}",
            "anchor_text": "Publication",
            "file_type": "pdf",
        }

    names = ["pl1_db.pdf", "pl2_bg.pdf", "pl4_qstrat.pdf", "pl3_sg.pdf", "plate_6.pdf"]
    refs = [ref(i, n) for i, n in enumerate(names)]
    assert [r["id"] for r in X.rank_sibling_docs(refs)] == [3, 4, 0, 1, 2]
    for name in ("dakota_plt3_surficial[1].pdf", "chis_srf.pdf", "fms_sgpg.pdf"):
        assert X.SURFICIAL_DOC_RE.search(name), name
    for name in ("pl2_bg.pdf", "msgs.pdf", "plate_3.pdf", "pl4_qstrat.pdf"):
        assert not X.SURFICIAL_DOC_RE.search(name), name


def _units_pdf(page):
    """Nebraska CSD *_Geologic_Units.pdf: bold code and name on one baseline,
    body flush with the code (not the name), bold "CODE sentence" sub-units,
    underscore codes, and a parent unit that is not in the GIS."""
    y = 80

    def para(text, x=90):
        nonlocal y
        page.insert_text((x, y), text, fontsize=12, fontname="helv")
        y += 14

    for code, name, body in [
        (
            "Qa",
            "Alluvium (Holocene)",
            [
                "Silt and clay with local sandy deposits.",
                "Predominantly late Holocene sedimentation from smaller",
                "streams. Contains abandoned oxbow lakes locally.",
            ],
        ),
        (
            "Qaf",
            "Alluvial Fan Deposits (late Pleistocene and Holocene)",
            [
                "Silt and clay with local sandy deposits.",
                "Silt and clay deposits that gently slope away from the uplands.",
            ],
        ),
    ]:
        page.insert_text((90, y), code, fontsize=12, fontname="hebo")
        page.insert_text((126, y), name, fontsize=12, fontname="hebo")
        y += 28
        for i, line in enumerate(body):
            para(line)
            if i == 0:
                y += 14  # paragraph gap
        y += 14
    page.insert_text(
        (90, y),
        "Qap1 Platte River Alluvium, recent braided channel belt",
        fontsize=12,
        fontname="hebo",
    )
    y += 28
    para("Fine to coarse sand with local areas of silt or clay, bar and swale.")
    y += 14
    page.insert_text(
        (126, y),
        "Qap1a Deposits have abundant bar and swale topography.",
        fontsize=12,
        fontname="hebo",
    )
    y += 28
    page.insert_text(
        (162, y),
        "Qap1_FC Flood channel.  Channels that are occupied during",
        fontsize=12,
        fontname="hebo",
    )
    y += 14
    para("flooding events on the Platte River.", x=198)


UNITS_CODES = X.CodeSet({c: None for c in ("Qa", "Qaf", "Qap1a", "Qap1_FC", "W")})


def test_units_pdf_flush_body_and_sub_units(tmp_path):
    rows, rep = X.extract_file(
        _sheet(tmp_path, _units_pdf), UNITS_CODES, allow_ocr=False
    )
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qa", "Qaf", "Qap1a", "Qap1_FC"}
    assert rep["missing"] == ["W"]
    assert got["Qa"].name == "Alluvium (Holocene)"
    assert got["Qa"].description.startswith("Silt and clay")
    assert got["Qa"].description.endswith("oxbow lakes locally.")
    # The next bold head (and the non-GIS parent Qap1) end the entry above.
    assert "Platte" not in got["Qaf"].description
    assert (
        got["Qap1a"].description == "Deposits have abundant bar and swale topography."
    )
    assert got["Qap1_FC"].description.endswith("flooding events on the Platte River.")


def _hanging_indent(page):
    """MBMG/UGS pamphlet: code in the margin, bold head indented, body
    indented further, and a second paragraph opening with proper nouns."""
    page.insert_text((90, 100), "Tdc", fontsize=10, fontname="helv")
    page.insert_text(
        (144, 100),
        "Dunbar Creek Formation (Tertiary, late Eocene) -",
        fontsize=10,
        fontname="hebo",
    )
    body = [
        "Yellowish-gray, grayish-orange pink, light brown and subordinate white",
        "or light gray ash, tuffaceous mudstone and sandstone with local gravel",
        "that is easily confused with colluvium or other transported deposits.",
    ]
    y = 112
    for line in body:
        page.insert_text((162, y), line, fontsize=10, fontname="helv")
        y += 12
    y += 14  # paragraph break
    for x, line in [
        (172, "Working in Petrified Forest National Park in Montana, Smith"),
        (162, "(1985) divided the formation into upper and lower members"),
        (162, "separated by a thin sandstone bed of regional extent."),
    ]:
        page.insert_text((x, y), line, fontsize=10, fontname="helv")
        y += 12


def test_hanging_indent_keeps_every_paragraph(tmp_path):
    rows, rep = X.extract_file(
        _sheet(tmp_path, _hanging_indent), X.CodeSet({"Tdc": None}), allow_ocr=False
    )
    (tdc,) = rows
    assert tdc.name == "Dunbar Creek Formation (Tertiary, late Eocene)"
    assert tdc.description.startswith("Yellowish-gray")
    assert tdc.description.endswith("thin sandstone bed of regional extent.")


def _ocr_legend(page):
    """OCR text of a scanned legend: no bold, code labels read only for some
    boxes, body indented past the code, and map-face labels on the same
    lines, written in between in the content stream."""
    y = 100
    page.insert_text((700, y), "Qa | Alluvium (Holocene)", fontsize=10, fontname="helv")
    page.insert_text((100, y), "17'30\"", fontsize=10, fontname="helv")  # map face
    y += 16
    page.insert_text(
        (740, y),
        "Silt and clay with local sandy deposits.",
        fontsize=10,
        fontname="helv",
    )
    y += 14
    # Body text is justified to the column's width; name lines are shorter.
    page.insert_text(
        (740, y),
        "Predominantly late Holocene sedimentation from smaller streams "
        "that are tributary to the",
        fontsize=10,
        fontname="helv",
    )
    page.insert_text((300, y), "Qa", fontsize=10, fontname="helv")  # map face
    y += 14
    page.insert_text(
        (740, y),
        "Platte or Loup Rivers. Contains abandoned oxbow lakes locally.",
        fontsize=10,
        fontname="helv",
    )
    y += 18
    # Label lost by OCR: the name sits where body text does.
    page.insert_text(
        (740, y),
        "Alluvial Fan Deposits (late Pleistocene and Holocene)",
        fontsize=10,
        fontname="helv",
    )
    y += 16
    page.insert_text(
        (740, y),
        "Silt and clay deposits that slope away from the uplands.",
        fontsize=10,
        fontname="helv",
    )
    y += 18
    page.insert_text((700, y), "DM Artificial Fill", fontsize=10, fontname="helv")
    y += 16
    page.insert_text(
        (740, y),
        "Largely silt and clay fills, including dams of small streams.",
        fontsize=10,
        fontname="helv",
    )


def test_ocr_legend_entries_stop_at_the_next_unit(tmp_path):
    codes = X.CodeSet({"Qa": None, "Qaf": None, "F": None})
    rows, rep = X.extract_file(_sheet(tmp_path, _ocr_legend), codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qa"}
    assert got["Qa"].description == (
        "Silt and clay with local sandy deposits. Predominantly late "
        "Holocene sedimentation from smaller streams that are "
        "tributary to the Platte or Loup Rivers. Contains "
        "abandoned oxbow lakes locally."
    )
    assert got["Qa"].bbox[0] >= 699


def _three_pages(tmp_path, words_per_page):
    doc = pymupdf.open()
    for n in words_per_page:
        page = doc.new_page()
        for i in range(0, n, 10):
            page.insert_text(
                (50, 50 + i), " ".join(["word"] * min(10, n - i)), fontsize=6
            )
    out = tmp_path / "doc.pdf"
    doc.save(out)
    return out


def test_needs_ocr_only_when_most_pages_are_textless(tmp_path):
    assert X.needs_ocr(_three_pages(tmp_path, [200, 0, 200])) is False  # a figure page
    assert X.needs_ocr(_three_pages(tmp_path, [0, 0, 200])) is True
    assert X.needs_ocr(tmp_path / "scan.jpg") is True


def test_llm_line_ids_are_the_dmu_pages(tmp_path):
    doc = pymupdf.open()
    for text in [
        "Introduction text",
        "DESCRIPTION OF MAP UNITS",
        "Qal Alluvium",
        "REFERENCES CITED",
    ]:
        doc.new_page().insert_text((72, 72), text, fontsize=10)
    rows = X.read_rows(doc, {})
    assert {rows[i].page for i in X._llm_line_ids(rows, doc.page_count)} == {1, 2, 3}
    assert X._llm_line_ids(rows[:1] + rows[2:3], 3) == [0, 1]  # no heading, short doc
    assert X._llm_line_ids(rows[:1], X.MAX_PAGES_WITHOUT_DMU_HEADING + 1) is None


def test_run_log_retries(tmp_path):
    log = tmp_path / "runs.jsonl"
    recs = [
        {"dataset_id": "a", "status": "done", "archetype": "B", "coverage": 0.95},
        {"dataset_id": "b", "status": "error"},
        {"dataset_id": "c", "status": "needs_ocr"},
        {"dataset_id": "d", "status": "done", "archetype": "B", "coverage": 0.2},
        {
            "dataset_id": "e",
            "status": "no_units",
            "archetype": "C",
            "units": 0,
            "llm_skipped": "LLM budget of $5.00 spent",
            "llm_pending": True,
        },
        {
            "dataset_id": "f",
            "status": "no_units",
            "archetype": "C",
            "units": 0,
            "llm_skipped": "60 pages and no DMU heading",
        },
        {
            "dataset_id": "g",
            "status": "done",
            "archetype": "B",
            "coverage": 0.3,
            "llm_requests": 1,
        },
        {
            "dataset_id": "b",
            "status": "done",
            "archetype": "C",
            "units": 9,
        },  # retried, now done
    ]
    log.write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    assert X._logged(log) == {"a", "b", "d", "e", "f", "g"}
    assert X._logged(log, llm=True) == {"a", "b", "f", "g"}


# --------------------------------------------------------------------------
# LLM-assisted extraction (pdf_dmu_llm), with fake backends
# --------------------------------------------------------------------------

from descriptions import pdf_dmu_llm as L  # noqa: E402


class FakeBackend:
    model = "claude-opus-5-5"

    def __init__(self, payload, usd_per_call=0.05):
        self.payload, self.usd_per_call = payload, usd_per_call
        self.calls = self.failures = 0
        self.usd = 0.0
        self.prompts = []

    def __call__(self, system, user, schema):
        self.calls += 1
        self.usd += self.usd_per_call
        self.prompts.append(user)
        return self.payload(user) if callable(self.payload) else self.payload


def _ids(user: str, *needles: str) -> list[int]:
    """Line ids of the prompt lines containing each needle."""
    out = []
    for n in needles:
        line = next(ln for ln in user.splitlines() if n in ln and ln.startswith("L"))
        out.append(int(line.split()[0][1:]))
    return out


def _ocr_payload(user):
    return {
        "units": [
            # Box label lost by OCR: the code is inferred from the list.
            {
                "code": "Qaf",
                "name": "Alluvial Fan Deposits",
                "age": "late Pleistocene and Holocene",
                "lines": _ids(user, "Alluvial Fan Deposits", "slope away"),
                "description_start": "Silt and clay deposits that",
                "confidence": 0.95,
            },
            {
                "code": "F",
                "name": "Artificial Fill",
                "age": "",
                "lines": _ids(user, "Artificial Fill", "Largely silt"),
                "description_start": "Largely silt and clay",
                "confidence": 0.9,
            },
            {
                "code": "Qxx",
                "name": "Made-up unit",
                "age": "",
                "lines": _ids(user, "Largely silt"),
                "description_start": "Largely",
                "confidence": 0.9,
            },
            {
                "code": "Qa",
                "name": "Alluvium",
                "age": "",
                "lines": [99999],
                "description_start": "Silt",
                "confidence": 0.9,
            },
        ]
    }


def test_llm_fills_units_the_rules_missed(tmp_path):
    codes = X.CodeSet(
        {"Qa": "Alluvium", "Qaf": "Alluvial Fan Deposits", "F": "Artificial Fill"}
    )
    backend = FakeBackend(_ocr_payload)
    llm = L.LlmExtractor(backend, mode="auto")
    rows, rep = X.extract_file(
        _sheet(tmp_path, _ocr_legend), codes, allow_ocr=False, llm=llm
    )
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qa", "Qaf", "F"}
    assert got["Qa"].description_source == "pdf_text"  # the rules' row is kept
    qaf = got["Qaf"]
    assert qaf.description_source == "llm_extracted" and qaf.verified
    # Verbatim PDF text from description_start on, not text the model wrote.
    assert qaf.description == "Silt and clay deposits that slope away from the uplands."
    assert qaf.bbox[0] >= 739 and qaf.page == 1
    assert qaf.match_method == "llm/exact/inferred"
    assert qaf.extraction_confidence < X.REVIEW_THRESHOLD
    assert "DM Artificial Fill" not in got["F"].description
    reasons = {r["code"]: r["reason"] for r in rep["llm_rejected"]}
    assert reasons == {
        "Qxx": "code not in the feature code set",
        "Qa": "no valid line ids",
    }
    assert rep["llm_added"] == 2 and rep["coverage"] == 1.0
    # The prompt carries the code list with GIS names and boxed lines.
    assert "Qaf (Alluvial Fan Deposits)" in backend.prompts[0]
    assert "[740 " in backend.prompts[0]


def test_llm_not_asked_when_rules_cover_the_codes(tmp_path):
    backend = FakeBackend({"units": []})
    X.extract_file(
        _sheet(tmp_path, _units_pdf),
        UNITS_CODES,
        allow_ocr=False,
        llm=L.LlmExtractor(backend, mode="auto", min_coverage=0.8),
    )
    assert backend.calls == 0


def test_llm_archetype_c_needs_a_printed_code(tmp_path):
    def payload(user):
        return {
            "units": [
                {
                    "code": "Qa",
                    "name": "Alluvium",
                    "age": "Holocene",
                    "lines": _ids(
                        user,
                        "Alluvium (Holocene)",
                        "sandy deposits",
                        "Predominantly",
                        "oxbow",
                    ),
                    "description_start": "Silt and clay",
                    "confidence": 0.8,
                },
                {
                    "code": "Qaf",
                    "name": "Alluvial Fan Deposits",
                    "age": "",
                    "lines": _ids(user, "Alluvial Fan Deposits", "slope away"),
                    "description_start": "Silt and clay deposits",
                    "confidence": 0.8,
                },
            ]
        }

    llm = L.LlmExtractor(FakeBackend(payload), mode="always")
    rows, rep = X.extract_file(
        _sheet(tmp_path, _ocr_legend), None, allow_ocr=False, llm=llm
    )
    # Without a code list the rules keep a lone "Qa | ..." head only if other
    # boxed heads line up with it, so Qa comes from the LLM, unverified.
    (qa,) = rows
    assert (qa.unit_code_norm, qa.description_source, qa.verified) == (
        "Qa",
        "llm_extracted",
        False,
    )
    assert qa.description.startswith("Silt and clay") and qa.age_text == "Holocene"
    assert qa.extraction_confidence == pytest.approx(0.8 * L.UNVERIFIED_FACTOR)
    # Qaf is printed nowhere on the page: an invented code is rejected.
    assert {r["code"]: r["reason"] for r in rep["llm_rejected"]} == {
        "Qaf": "code not printed on the page"
    }


def test_llm_budget_stops_further_calls(tmp_path):
    backend = FakeBackend({"units": []})
    backend.usd = 5.0
    llm = L.LlmExtractor(backend, mode="always", max_usd=5.0)
    rows, rep = X.extract_file(
        _sheet(tmp_path, _ocr_legend), None, allow_ocr=False, llm=llm
    )
    assert backend.calls == 0 and "budget" in rep["llm_skipped"]


def test_page_groups_split_long_documents():
    rows = [
        X.Row(p, 0, "x" * 100, (0, 0, 10, 10), 10, False, False)
        for p in range(4)
        for _ in range(10)
    ]
    groups = L.page_groups(rows, list(range(len(rows))), limit=2600)
    assert [sorted({rows[i].page for i in g}) for g in groups] == [[0, 1], [2, 3]]


def test_find_squashed_maps_back_to_the_original_text():
    text = "Alluvium  (Holocene) Silt and\nclay with sand."
    assert (
        text[L._find_squashed(text, "silt AND clay") :] == "Silt and\nclay with sand."
    )
    assert L._find_squashed(text, "gravel") == -1


def test_claude_code_backend_reads_structured_output():
    seen = {}

    def run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw["input"]
        out = {
            "subtype": "success",
            "is_error": False,
            "total_cost_usd": 0.09,
            "structured_output": {"units": []},
        }
        return type(
            "P", (), {"stdout": json.dumps(out), "stderr": "", "returncode": 0}
        )()

    be = L.ClaudeCodeBackend(run=run)
    assert be("sys", "doc lines", L.SCHEMA) == {"units": []}
    assert seen["input"] == "doc lines" and "--json-schema" in seen["cmd"]
    assert "ANTHROPIC_API_KEY" not in be.env and be.usd == 0.09


def test_api_backend_streams_and_prices_usage():
    class Stream:
        def __init__(self, msg):
            self.msg = msg

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return self.msg

    class Messages:
        def __init__(self):
            self.kw = None

        def stream(self, **kw):
            self.kw = kw
            usage = type(
                "U",
                (),
                {
                    "input_tokens": 10_000,
                    "output_tokens": 1_000,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                },
            )()
            block = type("B", (), {"type": "text", "text": '{"units": []}'})()
            return Stream(
                type(
                    "M",
                    (),
                    {"usage": usage, "stop_reason": "end_turn", "content": [block]},
                )()
            )

    client = type("C", (), {})()
    client.beta = type("Beta", (), {})()
    client.beta.messages = Messages()
    be = L.ApiBackend(client=client)
    assert be("sys", "doc", L.SCHEMA) == {"units": []}
    kw = client.beta.messages.kw
    assert (
        kw["output_config"]["format"]["schema"] is L.SCHEMA
        and kw["fallbacks"] == "default"
    )
    assert be.usd == pytest.approx((10_000 * 4 + 1_000 * 20) / 1e6)


# --------------------------------------------------------------------------
# Legend-box columns (#23: Illinois SGS layouts)
# --------------------------------------------------------------------------


def _box(page, x, y, code, w=36, h=20, fill=(1, 1, 0.6), size=8):
    """A legend box with its code centred inside (fill=None: outline only)."""
    page.draw_rect(
        pymupdf.Rect(x, y, x + w, y + h), color=(0, 0, 0), fill=fill, width=0.5
    )
    tw = pymupdf.get_text_length(code, fontname="helv", fontsize=size)
    page.insert_text(
        (x + (w - tw) / 2, y + h / 2 + size / 3), code, fontsize=size, fontname="helv"
    )


def _text(page, x, y, lines, size=8, bold=0):
    """Lines from (x, y) down; the first ``bold`` lines in bold."""
    for i, ln in enumerate(lines):
        page.insert_text(
            (x, y + i * size * 1.25),
            ln,
            fontsize=size,
            fontname="hebo" if i < bold else "helv",
        )


def _centred(page, cx, y, line, size=8, bold=True):
    font = "hebo" if bold else "helv"
    page.insert_text(
        (cx - pymupdf.get_text_length(line, fontname=font, fontsize=size) / 2, y),
        line,
        fontsize=size,
        fontname=font,
    )


def _map_face(page):
    # Map polygons with unit labels, plus a single labelled box: none of
    # them line up in a column, so none can anchor a legend unit.
    for code, x, y in [
        ("c", 60, 90),
        ("pr", 180, 300),
        ("g", 90, 520),
        ("pr", 240, 640),
    ]:
        page.insert_text((x, y), code, fontsize=8, fontname="helv")
    _box(page, 150, 420, "dg", fill=(0.8, 0.8, 0.8))


def _table_legend(page):
    """Collinsville-SG: material | name over [box] | interpretation, with
    episode headings across the table."""
    _map_face(page)
    _centred(page, 618, 80, "HUDSON EPISODE (0 to ~12,000 years before present)")
    units = [
        (
            "dg",
            ["disturbed ground"],
            [
                "Heterogeneous textures from silt",
                "to sand to rubble; up to 20 ft thick",
            ],
            ["Man-made materials in road", "interchanges, landfills, and pits"],
        ),
        (
            "c",
            ["Cahokia Formation"],
            [
                "Silt, silty clay loam, and silty",
                "clay; local sand and gravel;",
                "soft to moderately stiff; 5-25 ft thick",
            ],
            ["Modern stream sediment in creek", "floodplains and lower valley reaches"],
        ),
        None,  # WISCONSIN EPISODE heading
        (
            "pr",
            ["Peoria Silt and", "Roxana Silt"],
            ["Silt to silt loam; massive to", "faintly stratified; 5-80 ft thick"],
            ["Wind-blown sediment that blankets", "uplands and thins eastward"],
        ),
        (
            "e",
            ["Equality Formation", "cross sections only"],
            ["Silt to clayey silt; massive to", "laminated; gray to brown; calcareous"],
            [
                "Lake sediment in terraces that are",
                "blanketed by Peoria and Roxana Silt",
            ],
        ),
    ]
    y = 100
    for u in units:
        if u is None:
            _centred(
                page,
                618,
                y + 4,
                "WISCONSIN EPISODE (~12,000 to 75,000 years before present)",
            )
            y += 24
            continue
        code, name, left, right = u
        _text(page, 440, y, left)
        _text(page, 680, y, right, bold=1)
        for i, ln in enumerate(name):
            _centred(page, 618, y + i * 10, ln, bold=(i == 0))
        _box(page, 600, y + len(name) * 10 - 4, code)
        y += 80


def test_box_legend_table_layout(tmp_path):
    rows, rep = X.extract_file(_sheet(tmp_path, _table_legend), None, allow_ocr=False)
    assert rep["layout"] == "box_legend"
    got = {r.unit_code_norm: r for r in rows}
    assert list(got) == ["dg", "c", "pr", "e"]  # 'dg' on the map face is not a unit
    c = got["c"]
    assert c.name == "Cahokia Formation"
    assert c.description == (
        "Silt, silty clay loam, and silty clay; local sand and gravel; soft to "
        "moderately stiff; 5-25 ft thick; Modern stream sediment in creek "
        "floodplains and lower valley reaches"
    )
    assert c.age_text == "HUDSON EPISODE (0 to ~12,000 years before present)"
    assert got["pr"].name == "Peoria Silt and Roxana Silt"
    assert got["pr"].age_text.startswith("WISCONSIN EPISODE")
    assert got["e"].name == "Equality Formation (cross sections only)"
    assert all(
        r.bbox[0] >= 430 and not r.verified and r.match_method == "box" for r in rows
    )
    assert all(r.extraction_confidence >= X.REVIEW_THRESHOLD for r in rows)
    assert rep["legend_labels_without_entry"] == []


def test_box_legend_resolves_archetype_b_codes(tmp_path):
    codes = X.CodeSet({"dg": None, "c": "Cahokia", "pr": None, "E": None})
    rows, rep = X.extract_file(_sheet(tmp_path, _table_legend), codes, allow_ocr=False)
    got = {r.unit_code_norm: r.match_method for r in rows}
    assert got == {
        "dg": "box/exact",
        "c": "box/exact",
        "pr": "box/exact",
        "E": "box/casefold",
    }
    assert rep["coverage"] == 1.0


def _run_in_legend(page):
    """Grafton-SG: [box] then a bold run-in name and prose; one box drawn as
    an outline only, one as two halves with the label on the seam."""
    y = 100
    page.insert_text(
        (100, y - 16),
        "Hudson Episode (0 to about 10,000 years before present)",
        fontsize=9,
        fontname="hebo",
    )
    entries = [
        (
            "c/eb",
            "Cahokia Formation, overlying Equality Formation",
            [
                "Alluvium (river sediment) ranges from silt to coarse sand and",
                "gravel; silty deposits are derived from loess.",
            ],
        ),
        (
            "py",
            "Peyton Formation",
            [
                "Colluvium (sediment moved downslope by gravity) originated",
                "as a relatively unsorted mixture of loess and residuum.",
            ],
        ),
        (
            "o",
            "Oak formation",
            [
                "Deposits of residual clay, cherty clay, and silty clay are",
                "red to yellow-brown, with grey mottles at some sites.",
            ],
        ),
    ]
    for code, name, body in entries:
        if code == "py":
            page.draw_rect(
                pymupdf.Rect(100, y, 118, y + 20), color=(0, 0, 0), fill=(0.9, 0.7, 0.5)
            )
            page.draw_rect(
                pymupdf.Rect(118, y, 136, y + 20), color=(0, 0, 0), fill=(0.7, 0.5, 0.3)
            )
            page.insert_text((113, y + 13), code, fontsize=8, fontname="helv")
        else:
            _box(page, 100, y, code, fill=None if code == "o" else (1, 0.9, 0.4))
        page.insert_text((150, y + 8), name, fontsize=8, fontname="hebo")
        w = pymupdf.get_text_length(name + " ", fontname="hebo", fontsize=8)
        head, tail = " ".join(body[0].split()[:4]), " ".join(body[0].split()[4:])
        page.insert_text((150 + w, y + 8), head, fontsize=8, fontname="helv")
        _text(page, 150, y + 18, [tail] + body[1:])
        y += 70


def test_box_legend_run_in_names_outlined_and_split_boxes(tmp_path):
    rows, rep = X.extract_file(_sheet(tmp_path, _run_in_legend), None, allow_ocr=False)
    assert rep["layout"] == "box_legend"
    got = {r.unit_code_norm: r for r in rows}
    assert list(got) == ["c/eb", "py", "o"]
    assert got["c/eb"].name == "Cahokia Formation, overlying Equality Formation"
    assert got["c/eb"].description.startswith(
        "Alluvium (river sediment) ranges from silt"
    )
    assert got["py"].name == "Peyton Formation"  # one box drawn as two halves
    assert got["o"].description.endswith(
        "grey mottles at some sites."
    )  # outline-only box
    assert all(r.age_text.startswith("Hudson Episode") for r in rows)


def _name_only_legend(page):
    """County bedrock maps: an explanation of [box] Name, separated by
    'unconformity', with the descriptions in a stratigraphic column that
    names each unit rather than giving its code."""
    names = [
        ("Qal", "Alluvial deposits"),
        ("Mu", "Ullin Limestone"),
        ("Ms", "Springville Shale"),
        ("Dgk", "Grassy Knob Chert"),
    ]
    y = 100
    for code, name in names:
        _box(page, 600, y, code)
        page.insert_text((650, y + 13), name, fontsize=8, fontname="helv")
        _centred(page, 618, y + 34, "unconformity", bold=False)
        y += 45
    y = 120
    for text in [
        "Ullin Limestone is a light gray to white grainstone composed of crinoidal debris.",
        "Springville Shale is a mint green silty shale that weathers in platelets.",
        "Grassy Knob Chert is a white to yellowish orange chert with rare fossils.",
    ]:
        page.insert_text((100, y), text, fontsize=8, fontname="helv")
        y += 40


def test_box_legend_name_only_takes_descriptions_by_name(tmp_path):
    rows, rep = X.extract_file(
        _sheet(tmp_path, _name_only_legend), None, allow_ocr=False
    )
    assert rep["layout"] == "box_legend"
    got = {r.unit_code_norm: r for r in rows}
    assert {c: r.name for c, r in got.items()} == {
        "Qal": "Alluvial deposits",
        "Mu": "Ullin Limestone",
        "Ms": "Springville Shale",
        "Dgk": "Grassy Knob Chert",
    }
    assert got["Qal"].description == ""  # no paragraph names it
    assert got["Mu"].description.startswith("Ullin Limestone is a light gray")
    assert got["Mu"].match_method == "box+name_text"
    assert (
        got["Mu"].page == 1 and got["Mu"].bbox[0] < 200
    )  # locator points at the paragraph


def _keyed_column_legend(page):
    """Joppa-G / Massac-G: [box] Name explanation, and a stratigraphic column
    of letter-keyed paragraphs, one cut after its first line, beside a
    narrative paragraph that also names the unit."""
    for i, (code, name) in enumerate(
        [
            ("Qm", "Metropolis Formation"),
            ("Km", "McNairy Formation"),
            ("Qh", "Henry Formation"),
        ]
    ):
        _box(page, 600, 100 + 45 * i, code)
        page.insert_text((650, 113 + 45 * i), name, fontsize=8, fontname="helv")
    page.insert_text(
        (100, 120),
        "G   Metropolis Formation Silt, sand, clay, and gravel, with",
        fontsize=8,
        fontname="helv",
    )
    page.insert_text(
        (100, 130),
        "scattered chert pebbles and lenses of clean sand.",
        fontsize=8,
        fontname="helv",
    )
    page.insert_text(
        (100, 170),
        "The Metropolis is interpreted as fluvial sediments of an underfit valley.",
        fontsize=8,
        fontname="helv",
    )
    page.insert_text(
        (100, 210),
        "K   McNairy Formation Sand, silt, and clay; sand is light gray "
        "and fine grained.",
        fontsize=8,
        fontname="helv",
    )


def test_box_legend_reads_keyed_column_paragraphs(tmp_path):
    rows, rep = X.extract_file(
        _sheet(tmp_path, _keyed_column_legend), None, allow_ocr=False
    )
    assert rep["layout"] == "box_legend"
    got = {r.unit_code_norm: r.description for r in rows}
    # The key letter is dropped, the cut paragraph is read to its end, and
    # the narrative ("The Metropolis is ...") does not compete.
    assert got["Qm"] == (
        "Metropolis Formation Silt, sand, clay, and gravel, with scattered chert "
        "pebbles and lenses of clean sand."
    )
    assert got["Km"].startswith("McNairy Formation Sand, silt, and clay;")
    assert got["Qh"] == ""


def test_box_legend_ties_keep_the_text_layout(tmp_path):
    # The SDGS-style legend already reads fully through the text pass; boxes
    # drawn around its labels must not change the result.
    def draw(page):
        _map_sheet(page)
        for y in (100, 180, 260):
            page.draw_rect(pymupdf.Rect(866, y + 2, 896, y + 16), color=(0, 0, 0))

    rows, rep = X.extract_file(_sheet(tmp_path, draw), CODESET, allow_ocr=False)
    assert rep["layout"] == "text"
    assert {r.unit_code_norm for r in rows} == {"Qal", "Qt1", "Kb", "Jgs"}


# Oklahoma GS OGQ sheets (#24): box labels set as glyph outlines, all-caps
# run-in heads with the dash as a text block of its own, the Pennsylvanian
# glyph typed 'P' in the GIS, and numbered informal units inside an entry.

needs_tesseract = pytest.mark.skipif(
    not X.shutil.which("tesseract"), reason="tesseract not installed"
)


def _outlined_label(code, sub=None, size=12):
    """A one-label PDF whose text is glyph outlines (SVG text-as-path)."""
    src = pymupdf.open()
    page = src.new_page(width=60, height=24)
    page.insert_text((6, 17), code, fontsize=size, fontname="helv")
    if sub:
        w = pymupdf.get_text_length(code, fontname="helv", fontsize=size)
        page.insert_text((6 + w, 19), sub, fontsize=size * 0.55, fontname="helv")
    svg = page.get_svg_image(text_as_path=True)
    return pymupdf.open("pdf", pymupdf.open("svg", svg.encode()).convert_to_pdf())


def _ogq_legend(page):
    """OGQ-54 Edmond: [outlined box] NAME (Age)–Description, the dash drawn
    as a separate text block."""
    entries = [
        (
            "Qal",
            None,
            "ALLUVIUM",
            "Holocene",
            "Clay, silt, sand, and gravel in channels and on flood",
            "plains of modern streams and rivers",
        ),
        (
            "Qtg",
            "4",
            "TERRACE DEPOSITS",
            "Holocene",
            "Clay, silt, sand, and gravel on terraces",
            "immediately above and adjacent to modern flood plains",
        ),
        (
            "Qtg",
            "1",
            "REMNANTS OF TERRACE DEPOSITS",
            "Pleistocene",
            "Concentrations of distally",
            "derived sediment, mostly subrounded quartz and quartzite cobbles",
        ),
        (
            "Pgr",
            None,
            "GARBER FORMATION",
            "Permian",
            "Sandstone, fine-grained to medium-fine-",
            "grained, appears to be very fine grained near base",
        ),
    ]
    page.insert_text((180, 40), "DESCRIPTION OF UNITS", fontsize=10, fontname="hebo")
    for i, (code, sub, name, age, first, second) in enumerate(entries):
        y = 60 + 45 * i
        rect = pymupdf.Rect(100, y, 148, y + 24)
        page.draw_rect(rect, color=(0, 0, 0), fill=(1, 1, 0.7), width=0.5)
        page.show_pdf_page(rect, _outlined_label(code, sub))
        head = f"{name} ({age})"
        page.insert_text((156, y + 9), head, fontsize=9, fontname="helv")
        w = pymupdf.get_text_length(head, fontname="helv", fontsize=9)
        page.insert_text((156 + w + 6, y + 9), first, fontsize=9, fontname="helv")
        page.insert_text((156 + w + 1, y + 9), "–", fontsize=9, fontname="helv")
        page.insert_text((156, y + 20), second, fontsize=9, fontname="helv")


@needs_tesseract
def test_box_legend_reads_glyph_outline_labels(tmp_path):
    path = _sheet(tmp_path, _ogq_legend)
    with pymupdf.open(path) as doc:
        assert not [
            w for w in doc[0].get_text("words") if w[0] < 150
        ]  # labels are paths
    codes = X.CodeSet({c: None for c in ("Qal", "Qtg1", "Qtg4", "Pgr", "Water")})
    rows, rep = X.extract_file(path, codes)
    assert rep["layout"] == "box_legend"
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qal", "Qtg4", "Qtg1", "Pgr"}
    assert rep["missing"] == ["Water"]
    # The subscripts tell the two terrace units apart.
    assert got["Qtg4"].name == "TERRACE DEPOSITS"
    assert got["Qtg1"].name == "REMNANTS OF TERRACE DEPOSITS"
    assert got["Qtg1"].age_text == "Pleistocene"
    assert got["Qal"].description == (
        "Clay, silt, sand, and gravel in channels and on flood "
        "plains of modern streams and rivers"
    )
    assert all(r.match_method.startswith("box/ocr_") and r.verified for r in rows)
    assert all(r.extraction_confidence <= 0.95 * X.GLYPH_OCR_FACTOR for r in rows)
    # No code list: an OCR reading is never taken as a code of its own.
    rows, _ = X.extract_file(path, None)
    assert not [r for r in rows if r.match_method.startswith("box")]
    # Nor without OCR.
    rows, _ = X.extract_file(path, codes, allow_ocr=False)
    assert not [r for r in rows if r.match_method.startswith("box")]


def test_resolve_reading_takes_one_ocr_error_only_when_unique():
    codes = X.CodeSet({c: None for c in ("Pgr", "Qtg1", "Qtg4", "Pdc")})
    assert X.resolve_reading(codes, ("Por", "Pgr")) == ("Pgr", "ocr_exact", 1.0)
    assert X.resolve_reading(codes, ("Por",)) == ("Pgr", "ocr_edit1", 0.75)
    assert X.resolve_reading(codes, ("Pde",))[0] == "Pdc"
    assert X.resolve_reading(codes, ("Qtg",))[0] is None  # Qtg1 or Qtg4
    assert X.resolve_reading(codes, ("Xyz",))[0] is None


def test_edit1():
    assert (
        X._edit1("Por", "Pgr") and X._edit1("Qtg", "Qtg4") and X._edit1("Qtg4", "Qtg")
    )
    assert (
        not X._edit1("Qtg1", "Qtg1")
        and not X._edit1("Pcv", "Pcv12")
        and not X._edit1("ab", "ba")
    )


def test_pennsylvanian_glyph_typed_as_plain_p():
    codes = X.CodeSet({"Pnb": None, "Pgr": None, "Qal": None, "PMsg": None})
    assert codes.resolve("IPnb", None) == ("Pnb", "penn_p", 0.85)
    assert codes.resolve("Pgr", None) == ("Pgr", "exact", 1.0)
    assert codes.resolve("IPgx", None)[0] is None
    # Before another period's letter: the Springer Group, OGQ-86/88.
    assert codes.resolve("IPMsg", None) == ("PMsg", "penn_p", 0.85)


def test_triassic_glyph_typed_as_plain_t():
    # OGQ-36 prints the Trujillo Formation 'TRtr'; its GIS codes it 'Ttr'.
    codes = X.CodeSet({"Ttr": None, "Ttc": None, "Qal": None})
    assert codes.resolve("TRtr", None) == ("Ttr", "triassic_t", 0.8)
    # A GIS that types Triassic codes itself keeps 'T' for the Tertiary.
    codes = X.CodeSet({"Ttr": None, "TRc": None})
    assert codes.resolve("TRtr", None)[0] is None
    assert codes.resolve("TRc", None) == ("TRc", "exact", 1.0)


@pytest.mark.parametrize(
    "text,label",
    [
        ("af af", "af"),  # OGQ-56: a label and its shadow copy
        ("afaf", "af"),
        ("QlgpQlgbp", "QlgpQlgbp"),  # stacked labels, not a copy
        ("_ Cgc", "Cgc"),  # OGQ-63: the Cambrian bar, an underscore over the C
        ("C _gc", "Cgc"),  # the bar read after the C
        ("Qal", "Qal"),
        ("_", None),
        ("a_b", None),
    ],
)
def test_box_label_underbar_and_shadow(text, label):
    assert X._box_label(text) == label


@pytest.mark.parametrize(
    "text,head",
    [
        (
            "ALLUVIUM (Holocene)–Clay, silt, sand",
            ("ALLUVIUM", "Holocene", "Clay, silt, sand"),
        ),
        (
            "ALLUVIUM (Holocene) Clay, silt, sand",
            ("ALLUVIUM", "Holocene", "Clay, silt, sand"),
        ),
        ("ALLUVIUM Clay, silt", ("ALLUVIUM", None, "Clay, silt")),
        (
            "TERRACE GRAVEL—Unconsolidated gravel",
            ("TERRACE GRAVEL", None, "Unconsolidated gravel"),
        ),
        (
            "NELLIE BLY FORMATION (Pennsylvanian, Missourian) - In the Sperry Quad",
            ("NELLIE BLY FORMATION", "Pennsylvanian, Missourian", "In the Sperry Quad"),
        ),
        (
            "REMNANTS OF TERRACE DEPOSITS (Holocene and Pleistocene(?)) Concentrations of",
            (
                "REMNANTS OF TERRACE DEPOSITS",
                "Holocene and Pleistocene(?)",
                "Concentrations of",
            ),
        ),
        (
            "WHITEHORSE GROUP, Undifferentiated—Reddish-brown sandstone",
            ("WHITEHORSE GROUP, Undifferentiated", None, "Reddish-brown sandstone"),
        ),
        (
            "McKENZIE HILL FORMATION—Medium gray",
            ("McKENZIE HILL FORMATION", None, "Medium gray"),
        ),
        # OGQ-88, 63, 90: '&' joins units, a misspelt 'undifferentiated', a map
        # label before the dash, and a kerning gap in "Mc LISH".
        (
            "SYLVAN SHALE & VIOLA GROUP—The Sylvan Shale is",
            ("SYLVAN SHALE & VIOLA GROUP", None, "The Sylvan Shale is"),
        ),
        (
            "BROMIDE, TULIP CREEK, & MCLISH FORMATIONS—The Bromide",
            ("BROMIDE, TULIP CREEK, & MCLISH FORMATIONS", None, "The Bromide"),
        ),
        (
            "ARBUCKLE GROUP, undifferentated—Occurring as isolated blocks",
            ("ARBUCKLE GROUP, undifferentated", None, "Occurring as isolated blocks"),
        ),
        (
            "WEST SPRING CREEK & KINDBLADE FORMATIONS UNDIFFERENTIATED (IPaw)—The West Spring",
            (
                "WEST SPRING CREEK & KINDBLADE FORMATIONS UNDIFFERENTIATED",
                None,
                "The West Spring",
            ),
        ),
        (
            "Mc LISH FORMATION (Middle Ordovician, Llandeilian) - Similar to",
            ("Mc LISH FORMATION", "Middle Ordovician, Llandeilian", "Similar to"),
        ),
        ("Cahokia Formation Silt and clay", None),  # not all caps
        ("QAL (N5) gray sand", None),  # a Munsell colour, not an age
        ("USGS 1:24,000 topographic base", None),
    ],
)
def test_caps_head(text, head):
    assert X._caps_head(text) == head


@pytest.mark.parametrize(
    "name,heading",
    [
        ("PLEISTOCENE", True),
        ("HOLOCENE PLEISTOCENE", True),
        ("MIOCENE - PLIOCENE", True),
        ("GUADALUPIAN LEONARDIAN", True),
        ("U. PERMIAN", True),
        ("PLEISTOCENE?", True),
        ("CORRELATION OF MAP UNITS", True),
        # Stage names over correlation-chart boxes (OGQ-63, OGQ-88).
        ("Blackriverian", True),
        ("Llandeilo-Ashgillian", True),
        ("Dolgellian- Maentwrogian", True),
        ("Arenigian", True),
        ("ALLUVIUM", False),
        ("Pennsylvanian bedrock", False),
        ("Cahokia Formation", False),
        ("CANADIAN RIVER ALLUVIUM", False),
    ],
)
def test_heading_name(name, heading):
    assert X._heading_name(name) is heading


def _numbered_units_legend(page):
    """OGQ-76: a formation entry describing informal units 'Unit 2 (IPcv2):'
    in indented paragraphs; the GIS maps the units, not the formation."""
    _box(page, 100, 100, "Qal", w=48, h=24)
    _text(
        page,
        156,
        108,
        [
            "ALLUVIUM (Holocene)–Clay, silt, sand, and gravel in channels",
            "and on flood plains of modern streams.",
        ],
        size=9,
    )
    _box(page, 100, 150, "IPcv", w=48, h=24)
    _text(
        page,
        156,
        158,
        [
            "COFFEYVILLE FORMATION (Pennsylvanian)–Mapped as two informal",
            "units, described in descending order:",
        ],
        size=9,
    )
    _text(
        page,
        174,
        158 + 2 * 11.25,
        ["Unit 2 (IPcv2): A grayish orange, fine-grained"],
        size=9,
    )
    _text(
        page,
        156,
        158 + 3 * 11.25,
        ["sandstone; thin wavy-bedded and ripple-marked."],
        size=9,
    )
    _text(
        page,
        174,
        158 + 4 * 11.25,
        ["Unit 1 (IPcv1): Primarily a shale dominated unit,"],
        size=9,
    )
    _text(
        page,
        156,
        158 + 5 * 11.25,
        ["well-laminated and phosphatic near the base."],
        size=9,
    )
    _box(page, 100, 250, "IPsm", w=48, h=24)
    _text(
        page,
        156,
        258,
        [
            "SEMINOLE FORMATION (Pennsylvanian)–Grayish orange sandstones",
            "and clayshales, moderately indurated.",
        ],
        size=9,
    )


def test_box_legend_numbered_units(tmp_path):
    codes = X.CodeSet({c: None for c in ("Qal", "Pcv1", "Pcv2", "Psm")})
    rows, rep = X.extract_file(
        _sheet(tmp_path, _numbered_units_legend), codes, allow_ocr=False
    )
    assert rep["layout"] == "box_legend"
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qal", "Pcv1", "Pcv2", "Psm"}
    assert got["Pcv2"].name == "COFFEYVILLE FORMATION, Unit 2"
    # The indented first line of each unit's paragraph is kept.
    assert got["Pcv2"].description == (
        "A grayish orange, fine-grained sandstone; thin wavy-bedded and ripple-marked."
    )
    assert got["Pcv1"].description.startswith("Primarily a shale dominated unit")
    assert got["Pcv1"].match_method == "box/numbered_unit"
    assert got["Psm"].match_method == "box/penn_p"
    assert got["Psm"].name == "SEMINOLE FORMATION"
    assert got["Psm"].age_text == "Pennsylvanian"


def _unit(code, desc, verified=True):
    return X.UnitRow(
        code, code, None, None, desc, 1, [0, 0, 1, 1], 0.9, "box", verified
    )


def test_text_pass_contradicting_the_boxes():
    box = [
        _unit(
            "Qal",
            "Clay, silt and sand, with minor gravel, in channels of modern streams",
        ),
        _unit(
            "Qao",
            "Clay, silt, sand, and gravel situated adjacent, and just above, flood plains",
        ),
        _unit(
            "Pog",
            "The section exposed in the Sperry Quad is represented by the Altamont",
        ),
    ]
    agree = [
        _unit(
            "Qal",
            "Clay, silt and sand, with minor gravel, in channels of modern streams",
        )
    ]
    assert not X._contradicted(box, agree)
    # OGQ-62: the text pass gave IPog the description next to the Qao box.
    mispaired = agree + [
        _unit(
            "Pog",
            "Clay, silt, sand, and gravel situated adjacent, and just "
            "above, flood plains",
        )
    ]
    assert X._contradicted(box, mispaired)
    # Text-pass units the boxes lack are kept, unless their text is a box unit's.
    extra = [
        _unit("Pcb", "Medium dark gray (N4) at base, becoming pale yellowish brown"),
        _unit(
            "Pnw",
            "The section exposed in the Sperry Quad is represented by the Altamont",
        ),
        _unit("Psm", "Grayish orange sandstones", verified=False),
    ]
    merged = X._merge_passes(box, X._not_box_text(box, extra))
    assert [r.unit_code_norm for r in merged] == ["Qal", "Qao", "Pog", "Pcb"]


def _members(texts, codes, described=()):
    got = X._mentioned_members(
        [(t, 1, [0, 0, 1, 1], None, 0.9, "pdf_text") for t in texts],
        X.CodeSet({c: None for c in codes}),
        set(described),
    )
    return {r.unit_code_norm: r for r in got}


def test_member_run_in_head_takes_its_paragraph():
    # OGQ-64's Senora Formation: members in descending order, one with a code.
    text = (
        "Croweburg coal: Poorly exposed in map area. "
        "Chelsea Sandstone (IPsnc; c; c,t): Variable sandstone unit that can be loosely "
        "segregated into two zones. Average thickness of the Chelsea Sandstone is 110 ft. "
        "Tiawah Limestone (t; c,t): Similar to the Verdigris Limestone in texture. "
        "Tebo coal: Rarely observed."
    )
    got = _members([text], ("Psn", "Psnc", "Qal"))
    assert set(got) == {"Psnc"}
    assert got["Psnc"].name == "Chelsea Sandstone"
    assert got["Psnc"].description == (
        "Variable sandstone unit that can be loosely segregated "
        "into two zones. Average thickness of the Chelsea "
        "Sandstone is 110 ft."
    )
    assert got["Psnc"].match_method == "member_head"
    assert got["Psnc"].extraction_confidence == round(0.9 * X.MEMBER_HEAD_FACTOR, 2)
    # A code already described elsewhere keeps its own text.
    assert _members([text], ("Psn", "Psnc"), described={"Psnc"}) == {}


def test_members_described_in_turn():
    # OGQ-88's IPaw (Atoka and Wapanucka Formations, undifferentiated).
    text = (
        "The Atoka Formation (IPat) consists of sandstone and dark-colored, siderite-"
        "bearing shale. The Wapanucka Formation (IPw) consists of a partly oolitic "
        "limestone with interbedded shale and siliceous siltstone. The Atoka and Wapanucka "
        "Formations are mapped together with the Mill Creek Syncline."
    )
    got = _members([text], ("Paw", "Pat", "Pw"))
    assert got["Pat"].description == (
        "The Atoka Formation (IPat) consists of sandstone and "
        "dark-colored, siderite-bearing shale."
    )
    # Not the closing sentence about both.
    assert got["Pw"].description == (
        "The Wapanucka Formation (IPw) consists of a partly "
        "oolitic limestone with interbedded shale and siliceous "
        "siltstone."
    )
    assert got["Pw"].name == "Wapanucka Formation"
    assert got["Pw"].match_method == "member_mention"
    # OGQ-88's Owk: each takes the sentences up to the next, a later one
    # about itself included.
    text = (
        "The West Spring Creek Formation (Ow) is a medium gray carbonate mudstone. The "
        "base of the formation locally contains quartz sand. The Kindblade Formation (Ok) "
        "is similar to the overlying West Spring Creek Formation. However, the Kindblade "
        "Formation is usually more dolomitized than the West Spring Creek Formation."
    )
    got = _members([text], ("Owk", "Ow", "Ok"))
    assert got["Ow"].description.endswith("locally contains quartz sand.")
    assert got["Ok"].description.endswith("than the West Spring Creek Formation.")


def test_member_mentioned_once_takes_its_sentence():
    # OGQ-81's Hennessey Formation: the last sentence is the formation's.
    text = (
        "Overall, a reddish-brown, blocky shale. The Purcell Sandstone Member (Phyp) "
        "consists of tan to light brown-colored, fine-grained sandstone and siltstone. "
        "Total thickness of the Hennessey Formation varies from 55-98 meters."
    )
    got = _members([text], ("Phy", "Phyp"))
    assert got["Phyp"].description == (
        "The Purcell Sandstone Member (Phyp) consists of tan to "
        "light brown-colored, fine-grained sandstone and "
        "siltstone."
    )
    # Brackets that hold no feature code are not members.
    assert (
        _members(
            [
                "SENORA FORMATION (Pennsylvanian, Desmoinesian) - Complex sequence of "
                "shale. Thickness (ft) about 500."
            ],
            ("Psn", "Psnc"),
        )
        == {}
    )


def test_member_dashed_and_named_heads():
    # OGQ-77A's Marlow Formation: a lentil set as a head inside the text.
    got = _members(
        [
            "Orange-brown sandstone and siltstone with two gypsum beds in upper part. "
            "Contains VERDEN SANDSTONE lentil (mapped as Pv)—Coarse-grained, "
            "calcareous, fossiliferous sandstone"
        ],
        ("Pm", "Pv"),
    )
    assert got["Pv"].name == "VERDEN SANDSTONE lentil"
    assert (
        got["Pv"].description == "Coarse-grained, calcareous, fossiliferous sandstone"
    )
    # OGQ-60's Blaine Formation names its members; their caps heads describe them.
    blaine = (
        "Nine thick beds of white, massive gypsum. Formation divided into the lower Elm "
        "Fork Member (Pbe) and the upper Van Vacter Member (Pbv)"
    )
    got = _members(
        [
            blaine,
            "VAN VACTER MEMBER—Six beds of gypsum, each typically 1-5 m thick.",
            "ELM FORK MEMBER—Three beds of gypsum, each typically 1.5-10 m thick.",
            "FLOWERPOT SHALE—Reddish-brown, silty shale.",
        ],
        ("Pbe", "Pbv", "Pfp"),
    )
    assert set(got) == {"Pbe", "Pbv"}
    assert got["Pbv"].description == "Six beds of gypsum, each typically 1-5 m thick."
    assert got["Pbv"].name == "VAN VACTER MEMBER"
    assert got["Pbe"].match_method == "member_named"


def test_member_termed_mid_sentence_takes_its_later_text():
    # OGQ-75's Nowata Formation: the IP glyph of "(IPnwf)" is lost from the
    # text layer, and the flagstones' own text starts two sentences later.
    nowata = (
        "Formation can be segregated into three informal units, an upper and lower "
        "shale, and an intervening, interbedded limestone and shale interval termed "
        "the Nowata flagstones ( nwf). Upper and lower shale intervals consist of "
        "medium gray clayshales. The Nowata flagstone interval is 100 to 130 ft of "
        "interbedded shale and limestone; the top of which occurs 65 ft below the top "
        "of the formation. Limestones are light olive gray carbonate mudstones. The "
        "flagstone facies is capped by a very sandy limestone. Further to the south, "
        "the shales of the Nowata Formation grade into the Wewoka Formation."
    )
    codes = ("Pnw", "Pnwf", "Pwk", "Qal")
    got = _members([nowata], codes)
    assert set(got) == {"Pnwf"}
    assert got["Pnwf"].name == "Nowata flagstones"
    assert got["Pnwf"].description == (
        "The Nowata flagstone interval is 100 to 130 ft of interbedded shale and "
        "limestone; the top of which occurs 65 ft below the top of the formation. "
        "Limestones are light olive gray carbonate mudstones. The flagstone facies "
        "is capped by a very sandy limestone."
    )
    assert got["Pnwf"].match_method == "member_termed"
    assert got["Pnwf"].extraction_confidence == round(0.9 * X.MEMBER_TERMED_FACTOR, 2)
    # The glyph-less tail must name one feature code ...
    assert _members([nowata], ("Pnwf", "IPnwf", "Pnw")) == {}
    # ... and a later sentence must open with the unit's name.
    assert _members([nowata.replace("The Nowata flagstone", "This")], codes) == {}
    # A bare lower-case bracket with no lost glyph names no code.
    assert _members([nowata.replace("( nwf)", "(nwf)")], codes) == {}


def test_with_members_replaces_a_parents_text():
    # OGQ-44: the inset label 'Pbv' beside the Blaine head took the formation's text.
    codes = X.CodeSet({c: None for c in ("Pbe", "Pbv", "Qal")})
    blaine = _unit(
        "Pbv",
        "Nine thick beds of white, massive gypsum. Formation divided into the "
        "lower Elm Fork Member (Pbe) and the upper Van Vacter Member (Pbv)",
    )
    qal = _unit("Qal", "Clay, silt, sand, and gravel in channels of modern streams")

    class E:  # an entry: its text and where it is
        def __init__(self, text):
            self.text, self.page, self.bbox, self.age_text = text, 0, [0, 0, 1, 1], None
            self.head = X.Row(0, 0, text, (100, 0, 400, 10), 9.0, False, False)

    entries = [
        E("VAN VACTER MEMBER—Six beds of gypsum, each typically 1-5 m thick."),
        E("ELM FORK MEMBER—Three beds of gypsum, each typically 1.5-10 m thick."),
    ]
    got = {
        r.unit_code_norm: r
        for r in X._with_members([blaine, qal], entries, codes, "pdf_text", [])
    }
    assert got["Pbv"].description.startswith("Six beds of gypsum")
    assert got["Pbe"].description.startswith("Three beds of gypsum")
    assert got["Qal"] is qal


def test_text_pass_running_on_past_the_boxes():
    box = [
        _unit(
            "Kan",
            "White to light brownish yellow, medium-grained, poorly indurated "
            "sandstone. Thickness ranges from 60 to 215 meters.",
        )
    ]
    same = [_unit("Kan", box[0].description)]
    assert not X._runs_on(box, same)
    # OGQ-88: the text pass ran Kan into the next entry, whose box the GIS lacks.
    run_on = [
        _unit(
            "Kan",
            box[0].description + " STILLWATER FORMATION—Predominantly a "
            "reddish-brown concretionary mudstone.",
        )
    ]
    assert X._runs_on(box, run_on)
    assert X._runs_on(
        box,
        [
            _unit(
                "Kan",
                box[0].description + " SENORA FORMATION "
                "(Pennsylvanian, Desmoinesian) - Complex sequence.",
            )
        ],
    )
    # Capitals in prose are not a head.
    assert not X._runs_on(
        box, [_unit("Kan", box[0].description + " See USGS map I-1234.")]
    )


def _composite_legend(page):
    """OGQ-60: the Blaine Formation box 'Pbl' holds a patterned inset 'Pbe'
    and a small 'Pbv' label; the GIS maps the two members, which have run-in
    caps heads of their own below the formation's entry."""
    _box(page, 100, 100, "Qal", w=48, h=24)
    _text(
        page,
        156,
        108,
        [
            "ALLUVIUM (Holocene) - Clay, silt, sand, and gravel in channels",
            "and on flood plains of modern streams.",
        ],
        size=9,
    )
    page.draw_rect(
        pymupdf.Rect(100, 150, 148, 174),
        color=(0, 0, 0),
        fill=(0.6, 0.7, 0.8),
        width=0.5,
    )
    page.draw_rect(
        pymupdf.Rect(118, 162, 148, 174),
        color=(0, 0, 0),
        fill=(0.9, 0.9, 0.9),
        width=0.5,
    )
    page.insert_text((102, 166), "Pbl", fontsize=9, fontname="helv")
    page.insert_text((124, 160), "Pbv", fontsize=7, fontname="helv")
    page.insert_text((124, 171), "Pbe", fontsize=7, fontname="helv")
    _text(
        page,
        156,
        158,
        [
            "BLAINE FORMATION - Nine thick beds of white, massive gypsum, each",
            "typically underlain by dolomite. Formation divided into the lower",
            "Elm Fork Member (Pbe) and the upper Van Vacter Member (Pbv)",
        ],
        size=9,
    )
    # The members' paragraphs; their names are text blocks of their own,
    # drawn last (below), as on the sheet.
    members = (
        (
            "VAN VACTER MEMBER",
            206,
            [
                "- Six beds of gypsum, each typically 1-5 m",
                "thick. Dolomite and shale beds are 3 cm to 1.2 m thick.",
            ],
        ),
        (
            "ELM FORK MEMBER",
            243,
            [
                "- Three beds of gypsum, each typically 1.5-10 m",
                "thick. Total thickness is 25-30 meters.",
            ],
        ),
    )
    for name, y, lines in members:
        w = pymupdf.get_text_length(name + " ", fontname="helv", fontsize=9)
        _text(page, 156 + w, y, lines[:1], size=9)
        _text(page, 156, y + 11.25, lines[1:], size=9)
    _box(page, 100, 282, "Pfp", w=48, h=24)
    _text(
        page,
        156,
        290,
        [
            "FLOWERPOT SHALE - Reddish-brown, silty shale with thin interbeds",
            "of greenish-gray shale and gypsum.",
        ],
        size=9,
    )
    for name, y, _ in members:
        _text(page, 156, y, [name], size=9)


def test_composite_box_and_its_members(tmp_path):
    path = _sheet(tmp_path, _composite_legend)
    with pymupdf.open(path) as doc:
        rows = X.read_rows(doc, dict(X.GEOAGE_GLYPHS))
        cols = X.find_legend_columns(doc, rows)
    # The inset is part of the formation's box, labelled with its own code.
    assert [b.label for c in cols for b in c] == ["Qal", "Pbl", "Pfp"]
    codes = X.CodeSet({c: None for c in ("Qal", "Pbe", "Pbv", "Pfp")})
    rows, rep = X.extract_file(path, codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qal", "Pbe", "Pbv", "Pfp"}
    # Each member has its own head's text, not the formation's.
    assert got["Pbv"].description.startswith("Six beds of gypsum")
    assert got["Pbe"].description.startswith("Three beds of gypsum")
    assert got["Pbe"].name == "ELM FORK MEMBER"
    assert "Nine thick beds" not in " ".join(r.description for r in rows)


def _split_label_legend(page):
    """OGQ-70: 'IPog' set as two text blocks, 'og' a hair higher; OGQ-56:
    'af' printed twice, the copy 1.5 pt to the right."""
    _box(page, 100, 100, "Qal", w=48, h=24)
    _text(
        page,
        156,
        108,
        [
            "ALLUVIUM (Holocene) - Clay, silt, sand, and gravel in channels",
            "and on flood plains of modern streams.",
        ],
        size=9,
    )
    page.draw_rect(
        pymupdf.Rect(100, 150, 148, 174), color=(0, 0, 0), fill=(0.5, 0.8, 1), width=0.5
    )
    page.insert_text((113, 166), "IP", fontsize=9, fontname="helv")
    w = pymupdf.get_text_length("IP", fontname="helv", fontsize=9)
    page.insert_text((113 + w, 165.99), "og", fontsize=9, fontname="helv")
    _text(
        page,
        156,
        158,
        [
            "OOLOGAH FORMATION (Pennsylvanian) - Limestone characterized by",
            "a medium gray, medium dark gray to bluish gray color.",
        ],
        size=9,
    )
    page.draw_rect(
        pymupdf.Rect(100, 200, 148, 224), color=(0, 0, 0), fill=(1, 0.8, 0.8), width=0.5
    )
    page.insert_text((118, 216), "af", fontsize=9, fontname="helv")
    page.insert_text((119.5, 216), "af", fontsize=9, fontname="helv")
    _text(
        page,
        156,
        208,
        [
            "ARTIFICIAL FILL (Holocene) - Natural or artificial talus, slumps,",
            "and tailings around active and inactive mining operations.",
        ],
        size=9,
    )


def test_box_label_pieces_and_shadows(tmp_path):
    path = _sheet(tmp_path, _split_label_legend)
    with pymupdf.open(path) as doc:
        rows = X.read_rows(doc, dict(X.GEOAGE_GLYPHS))
        cols = X.find_legend_columns(doc, rows)
    assert [b.label for c in cols for b in c] == ["Qal", "IPog", "af"]
    codes = X.CodeSet({c: None for c in ("Qal", "Pog", "af")})
    rows, rep = X.extract_file(path, codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert got["Pog"].name == "OOLOGAH FORMATION"
    assert got["af"].description.startswith("Natural or artificial talus")


def _boxless_entries_legend(page):
    """OGQ-85: units found only in the subsurface have entries but no boxes,
    after the last box's; then the References."""
    _box(page, 100, 100, "Qal", w=48, h=24)
    _text(
        page,
        156,
        108,
        [
            "ALLUVIUM (Holocene) - Clay, silt, sand, and gravel in channels",
            "and on flood plains of modern streams.",
        ],
        size=9,
    )
    _box(page, 100, 150, "Qt", w=48, h=24)
    _text(
        page,
        156,
        158,
        [
            "TERRACE DEPOSITS (Pleistocene) - Unconsolidated sand, silt, clay,",
            "and gravel above modern flood plains.",
        ],
        size=9,
    )
    _box(page, 100, 200, "IPnw", w=48, h=24)
    _text(
        page,
        156,
        208,
        [
            "NOWATA FORMATION (Pennsylvanian) - Two informal units, a lower",
            "shale interval and an upper limestone and shale interval.",
            "OOLOGAH FORMATION (Pennsylvanian) - A thin- to medium-bedded",
            "carbonate mudstone; found only in the subsurface.",
            "LABETTE FORMATION (Pennsylvanian) - A laminated, very silty",
            "clayshale; found only in the subsurface.",
        ],
        size=9,
    )
    _text(page, 156, 290, ["REFERENCES CITED"], size=9)
    _text(
        page,
        156,
        302,
        ["Oakes, M.C., 1952, Geology and mineral resources of Tulsa County."],
        size=9,
    )


def test_box_text_stops_at_a_boxless_entry(tmp_path):
    codes = X.CodeSet({c: None for c in ("Qal", "Qt", "Pnw")})
    rows, rep = X.extract_file(
        _sheet(tmp_path, _boxless_entries_legend), codes, allow_ocr=False
    )
    got = {r.unit_code_norm: r for r in rows}
    assert got["Pnw"].description == (
        "Two informal units, a lower shale interval and an upper "
        "limestone and shale interval."
    )


def _member_heads_legend(page):
    """A formation's entry with its members' caps heads, no boxes of their own."""
    _box(page, 100, 100, "Qal", w=48, h=24)
    _text(
        page,
        156,
        108,
        [
            "ALLUVIUM (Holocene) - Clay, silt, sand, and gravel in channels",
            "and on flood plains of modern streams.",
        ],
        size=9,
    )
    _box(page, 100, 150, "Qt", w=48, h=24)
    _text(
        page,
        156,
        158,
        [
            "TERRACE DEPOSITS (Pleistocene) - Unconsolidated sand, silt, clay,",
            "and gravel above modern flood plains.",
        ],
        size=9,
    )
    _box(page, 100, 200, "Pbl", w=48, h=24)
    _text(
        page,
        156,
        208,
        [
            "BLAINE FORMATION (Permian) - Gypsum, dolomite and shale, in",
            "two members.",
            "UPPER MEMBER (Permian) - Six beds of white, massive gypsum.",
            "LOWER MEMBER (Permian) - Three beds of gypsum and dolomite.",
        ],
        size=9,
    )


def test_box_text_keeps_its_members_heads(tmp_path):
    codes = X.CodeSet({c: None for c in ("Qal", "Qt", "Pbl")})
    with pymupdf.open(_sheet(tmp_path, _member_heads_legend)) as doc:
        rows = X.read_rows(doc, dict(X.GEOAGE_GLYPHS))
        box_rows, _ = X.extract_box_legend(doc, rows, codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in box_rows}
    assert got["Pbl"].description.endswith(
        "LOWER MEMBER (Permian) - Three beds of gypsum and dolomite."
    )


def _two_line_entries_legend(page):
    """OGQ-78A: 'NAME', ' - ' and the text are three blocks on the first line,
    and most second lines are short."""
    for i, (code, name, first, second) in enumerate(
        [
            (
                "Qa",
                "ALLUVIUM",
                "Unconsolidated sand, silt, clay, and gravel in stream channels",
                "flood plains",
            ),
            (
                "Qt",
                "TERRACE DEPOSITS",
                "Unconsolidated sand, silt, clay, and volcanic ash above",
                "flood plains",
            ),
            (
                "Kd",
                "DAKOTA GROUP",
                "Outliers of gray to brown, coarse-grained sandstone and",
                "conglomerate",
            ),
            (
                "Kk",
                "KIOWA FORMATION",
                "Outliers of dark-gray shale with thin beds of",
                "limestone",
            ),
        ]
    ):
        y = 100 + 40 * i
        _box(page, 100, y, code, w=48, h=24)
        page.insert_text((156, y + 9), name, fontsize=9, fontname="helv")
        w = pymupdf.get_text_length(name, fontname="helv", fontsize=9)
        page.insert_text((156 + w, y + 9), " - ", fontsize=9, fontname="helv")
        dw = pymupdf.get_text_length(" - ", fontname="helv", fontsize=9)
        page.insert_text(
            (156 + w + dw - 0.5, y + 9), first, fontsize=9, fontname="helv"
        )
        page.insert_text((156, y + 20), second, fontsize=9, fontname="helv")


def test_box_text_keeps_a_first_line_wider_than_the_second_lines(tmp_path):
    codes = X.CodeSet({c: None for c in ("Qa", "Qt", "Kd", "Kk")})
    with pymupdf.open(_sheet(tmp_path, _two_line_entries_legend)) as doc:
        rows = X.read_rows(doc, dict(X.GEOAGE_GLYPHS))
        box_rows, _ = X.extract_box_legend(doc, rows, codes, allow_ocr=False)
    got = {r.unit_code_norm: r for r in box_rows}
    assert got["Qa"].name == "ALLUVIUM"
    assert got["Qa"].description == (
        "Unconsolidated sand, silt, clay, and gravel in stream channels flood plains"
    )


def test_box_rects_splits_a_path_of_several_rectangles(tmp_path):
    def draw(page):
        shape = page.new_shape()
        shape.draw_rect(pymupdf.Rect(100, 100, 148, 124))
        shape.draw_rect(pymupdf.Rect(100, 300, 148, 324))
        shape.draw_rect(pymupdf.Rect(100, 300, 148, 900))  # too tall to be a box
        shape.finish(color=(0, 0, 0), width=0.5)
        shape.commit()

    with pymupdf.open(_sheet(tmp_path, draw)) as doc:
        assert X._box_rects(doc[0]) == [
            (100.0, 100.0, 148.0, 124.0),
            (100.0, 300.0, 148.0, 324.0),
        ]


def test_stratagem_age_glyphs():
    assert (
        X._span_text({"text": "&cm", "font": "StratagemAge"}, X.GEOAGE_GLYPHS) == "IPcm"
    )
    assert X._span_text({"text": "|", "font": "StratagemAge"}, X.GEOAGE_GLYPHS) == "Pz"
    assert X._span_text({"text": "&", "font": "Helvetica"}, X.GEOAGE_GLYPHS) == "&"


@pytest.mark.parametrize(
    "raw,fixed",
    [
        ("Sand, silty ﬁ ne to medium", "Sand, silty fine to medium"),
        ("stratiﬁ ed; Landﬁ ll", "stratified; Landfill"),
        ("ﬁ  Fill", "fi  Fill"),
    ],
)
def test_fix_ligatures(raw, fixed):
    assert X._fix_ligatures(raw) == fixed


def _row(text, bold=False):
    return X.Row(0, 0, text, (0, 0, 100, 10), 10, bold, bold)


@pytest.mark.parametrize(
    "text,is_age",
    [
        ("WISCONSIN EPISODE (~12,000 to 75,000 years before present)", True),
        ("(10,000–0 years before present)", True),
        ("QUATERNARY DEPOSITS", True),
        ("CRETACEOU S", True),
        ("lite Climacograptus putillus indicates an upper Ordovician age. The", False),
        ("Wisconsin Episode in Illinois (fig. A; Hansel and Johnson 1996).", False),
        ("Cahokia Formation", False),
    ],
)
def test_legend_age_heading(text, is_age):
    assert X._legend_age_heading(_row(text)) is is_age


@pytest.mark.parametrize(
    "text,prose",
    [
        ("Silt to silt loam; massive to faintly stratified; 5-80 ft thick", True),
        ("McNairy Formation", False),
        ("Decorah Formation and Plattin Limestone (cross sections only)", False),
        (
            "Tertiary, undifferentiated; Porters Creek and Clayton Formations in Massac Creek Graben",
            False,
        ),
        (None, False),
    ],
)
def test_descriptive(text, prose):
    assert X._descriptive(text) is prose


def test_legend_name_joins_lines_and_notes():
    assert (
        X._legend_name([_row("Equality Formation", True), _row("cross sections only")])
        == "Equality Formation (cross sections only)"
    )
    assert (
        X._legend_name(
            [_row("Teneriffe Silt", True), _row("cross sections"), _row("only")]
        )
        == "Teneriffe Silt (cross sections only)"
    )
    assert (
        X._legend_name([_row("Near-surface"), _row("Pennsylvanian"), _row("bedrock")])
        == "Near-surface Pennsylvanian bedrock"
    )


class _RecordingConn:
    def __init__(self):
        self.calls = []

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))

        class _R:
            @staticmethod
            def scalar():
                return "map_unit"

        return _R()


def test_write_map_units_replaces_pdf_rows_and_keeps_best_per_code():
    def unit(code, desc, conf):
        return X.UnitRow(
            code, code, None, None, desc, 1, [0, 0, 1, 1], conf, "box", False
        )

    conn = _RecordingConn()
    n = X.write_map_units(
        conn,
        "ds-1",
        "fr-1",
        [
            unit("c", "weak copy", 0.5),
            unit("c", "Silt and clay", 0.85),
            unit("dg", "", 0.75),
        ],
    )
    assert n == 2
    deletes = [(sql, p) for sql, p in conn.calls if "DELETE FROM map_unit" in sql]
    assert [p for _, p in deletes] == [{"did": "ds-1", "srcs": ["pdf_text", "pdf_ocr"]}]
    # Rows another extractor tagged as its own (vgs_legend, csd_units) stay,
    # and an upsert doesn't overwrite them.
    assert "source_locator->>'extractor' IS NULL" in deletes[0][0]
    assert all(
        "WHERE map_unit.source_locator->>'extractor' IS NULL" in sql
        for sql, _ in conn.calls
        if "INSERT INTO map_unit" in sql
    )
    inserts = {p["norm"]: p for sql, p in conn.calls if "INSERT INTO map_unit" in sql}
    assert inserts["c"]["descr"] == "Silt and clay"
    assert inserts["dg"]["descr"] is None


def test_write_map_units_drops_nul_bytes():
    # A PDF text layer with NUL in it failed the insert (PostgreSQL text).
    conn = _RecordingConn()
    row = X.UnitRow(
        "Qa\x00l",
        "Qal",
        "Allu\x00vium",
        "Hol\x00ocene",
        "Sand\x00 and gravel.",
        1,
        [0, 0, 1, 1],
        0.9,
        "box",
        False,
    )
    assert X.write_map_units(conn, "ds-1", "fr-1", [row]) == 1
    ins = [p for sql, p in conn.calls if "INSERT INTO map_unit" in sql][0]
    assert (ins["raw"], ins["name"], ins["age"], ins["descr"]) == (
        "Qal",
        "Alluvium",
        "Holocene",
        "Sand and gravel.",
    )
    assert not any("\x00" in v for v in ins.values() if isinstance(v, str))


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
        p1.insert_text(
            (58, 80 + i * 12),
            "Regional setting of the quadrangle and earlier mapping.",
            fontsize=10,
            fontname="helv",
        )
    p1.insert_text(
        (58, 150),
        "Basalt lava flows (Tapf) cap the range.",
        fontsize=10,
        fontname="helv",
    )
    p1.insert_text((58, 585), "DESCRIPTION OF MAP UNITS", fontsize=12, fontname="hebo")
    _bold_head(
        p1,
        58,
        620,
        "Qy",
        "Youngest alluvium (upper Holocene)",
        [LOREM[:55], LOREM[55:]],
    )
    # Right column: above the heading on the page, but after it in reading order.
    # A bold head wrapping under its code (hanging indent).
    _bold_head(p1, 315, 60, "Qls", "Landslide and debris-flow", [])
    p1.insert_text((315, 71.5), "deposits (Holocene)", fontsize=10, fontname="hebo")
    p1.insert_text(
        (315, 83),
        "Coarse unconsolidated debris shed from steep slopes.",
        fontsize=10,
        fontname="helv",
    )
    # Bold head and regular description on one line.
    p1.insert_text((315, 120), "Qc", fontsize=10, fontname="hebo")
    p1.insert_text((347, 120), "Colluvium (Holocene)", fontsize=10, fontname="hebo")
    w = pymupdf.get_text_length("Colluvium (Holocene)", fontname="hebo", fontsize=10)
    p1.insert_text(
        (347 + w + 3, 120), "Poorly sorted silt, sand,", fontsize=10, fontname="helv"
    )
    p1.insert_text(
        (315, 131.5),
        "and gravel mantling the steep slopes below cliffs.",
        fontsize=10,
        fontname="helv",
    )
    # Prose that starts with a code-like word, in regular weight: not a head.
    p1.insert_text((315, 170), "Ely", fontsize=10, fontname="helv")
    p1.insert_text(
        (340, 170),
        "Limestone is commonly fractured and locally veined",
        fontsize=10,
        fontname="helv",
    )
    p1.insert_text(
        (315, 181.5),
        "by white calcite because it is close to the fault.",
        fontsize=10,
        fontname="helv",
    )
    # A word-like code ("Tapf" fails the prefix-code test) on one line with its
    # name: accepted because the text cites it in parentheses.
    p1.insert_text(
        (315, 220), "Tapf Lava flows (Miocene)", fontsize=10, fontname="hebo"
    )
    p1.insert_text(
        (315, 231.5),
        "Dark gray olivine basalt flows and flow breccia.",
        fontsize=10,
        fontname="helv",
    )
    _bold_head(
        p1,
        315,
        270,
        "Tb",
        "Basalt (Miocene)",
        ["Black vesicular basalt in thin flows on the mesa rims."],
    )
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
    # list its index and references must not become units. (A short units
    # sheet without the heading still counts.)
    doc = pymupdf.open()
    p1 = doc.new_page(width=612, height=792)
    for i, (code, name) in enumerate(
        [
            ("Qy", "Youngest alluvium (Holocene)"),
            ("Qc", "Colluvium (Holocene)"),
            ("Tb", "Basalt (Miocene)"),
        ]
    ):
        _bold_head(p1, 58, 100 + i * 60, code, name, [LOREM[:55], LOREM[55:]])
    for _ in range(X.MAX_PAGES_C_WITHOUT_DMU_HEADING):
        doc.new_page(width=612, height=792).insert_text(
            (58, 80), "Index of mines", fontsize=10
        )
    path = tmp_path / "report.pdf"
    doc.save(path)
    assert X.extract_file(path, None, allow_ocr=False)[0] == []
    codes = X.CodeSet({"Qy": None, "Qc": None, "Tb": None})
    assert {
        r.unit_code_norm for r in X.extract_file(path, codes, allow_ocr=False)[0]
    } == {"Qy", "Qc", "Tb"}


def test_geoage_private_use_and_control_codes():
    # PUA offset of the keyboard "_" (NBMG M184) and NBMG's subset codes.
    for text in ("mu", "mu", "\x1fmu"):
        assert (
            X._span_text({"text": text, "font": "FGDCGeoAge"}, X.GEOAGE_GLYPHS) == "Cmu"
        )
    assert (
        X._span_text({"text": "\x1ee", "font": "FGDCGeoAge"}, X.GEOAGE_GLYPHS) == "IPe"
    )
    assert X._span_text({"text": "", "font": "FGDCGeoAge"}, X.GEOAGE_GLYPHS) == "TR"


@pytest.mark.parametrize(
    "name,age",
    [
        ("Youngest alluvium (upper Holocene)", "upper Holocene"),
        ("Metaconglomerate and metaquartzite (Neoproterozoic?)", "Neoproterozoic?"),
        ("Kaibab Limestone (Permian)", "Permian"),
        ("Older conglomerate (unit 2)", None),
        ("Alluvium", None),
    ],
)
def test_age_from_name(name, age):
    assert X.age_from_name(name) == age


def test_cited_codes():
    rows = [
        X.Row(0, 0, t, (0, 0, 100, 10), 10, False, False)
        for t in (
            "basalt lava flows",
            "(Tapf) and the tuff (units Tac and Taci); Ely Limestone (IPe),",
            "see (fig. 3) and (Holocene) and (Smith, 1990) and (McCoy)",
        )
    ]
    assert X.cited_codes(rows) == {"Tapf", "Tac", "Taci", "IPe"}


@pytest.mark.parametrize(
    "text,code",
    [
        ("Qal", "Qal"),
        ("and", None),
        ("the", None),
        ("METHODS", None),
        ("McCoy", None),
        ("Qbl Lake", None),
        ("Qc r", "Qcr"),
    ],
)
def test_is_code_like_archetype_c(text, code):
    assert X._is_code_like(text, None) == code


def test_needs_ocr_majority_of_pages(tmp_path):
    def pdf(words_per_page):
        doc = pymupdf.open()
        for n in words_per_page:
            page = doc.new_page()
            for i in range(0, n, 10):
                page.insert_text(
                    (50, 50 + i), " ".join(["word"] * min(10, n - i)), fontsize=8
                )
        out = tmp_path / f"{'_'.join(map(str, words_per_page))}.pdf"
        doc.save(out)
        return out

    # A pamphlet with a figure page keeps its text layer.
    assert not X.needs_ocr(pdf([300, 20, 300]))
    assert X.needs_ocr(pdf([0, 0, 300]))
    assert X.needs_ocr(pdf([0]))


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
            p.insert_text(
                (380, 58), "TEST GRI Map Document", fontsize=10, fontname="hebo"
            )
            p.insert_text((526, 58), str(i + 1), fontsize=10, fontname="hebo")
            p.insert_text(
                (56, 750),
                "2024 NPS Geologic Resources Inventory Program",
                fontsize=8,
                fontname="heit",
            )
        # Every section hangs off a level-1 root, as in the real documents.
        self.page, self.y, self.toc = 0, 100.0, [[1, "Table of Contents", 1]]

    def _line(self, text, size=10, bold=False):
        self.doc[self.page].insert_text(
            (100, self.y), text, fontsize=size, fontname="hebo" if bold else "helv"
        )
        self.y += size * 1.12

    def heading(self, title, level, size=12, lines=None):
        self.y += 20
        self.toc.append(
            [
                level,
                title,
                self.page + 1,
                {
                    "kind": pymupdf.LINK_GOTO,
                    "page": self.page,
                    "to": pymupdf.Point(57, self.y - size - 1.5),
                },
            ]
        )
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
    g.heading("Qx - Listed but not described (Holocene)", 3)  # not in a DMU section
    g.heading("Map Unit Descriptions", 2, size=14)
    g.body("Descriptions of all geologic map units are presented below.")
    g.heading("Qfp - Floodplain deposits (Holocene)", 3)
    g.sub("Qfp - Flood-Plain Deposit (Holocene)")
    g.body(
        "Mostly pebble gravel and sand; locally cobbly and bouldery. Mostly",
        "overbank deposits but includes islands and river bars in low-",
        "water. Description from source map: Canyon of Lodore North Quadrangle.",
    )
    g.sub("fp - Floodplain and Channel Deposits of Yampa River (Holocene)")
    g.body(
        "Mostly gravel and sand. Description from source map: Haystack Rock",
        "Quadrangle.",
    )
    g.body("A second paragraph after a gap.", gap=11)
    g.heading("Qd - Dune sand (Holocene)", 3)
    g.sub("Qd - Dune Sand (Holocene)")
    g.body(
        "No additional description provided. Unit present on source map:",
        "Mellen Hill Quadrangle.",
    )
    g.heading("Hinsdale Formation", 3)
    g.body("Group text that belongs to no unit.")
    title = "Th - Hinsdale Formation, latite to basalt flows and associated breccias (Miocene)"
    g.heading(
        title,
        4,
        lines=[
            "Th - Hinsdale Formation, latite to basalt flows and associated",
            "breccias (Miocene)",
        ],
    )
    g.body("Dark-gray basalt flows. Thickness as much as 300 m.")
    g.next_page()
    g.body("Continues on the next page.")
    g.heading("Kc - Castlegate Sandstone (Upper Cretaceous)", 3)
    g.body("No unit description provided on source map.")
    g.heading("Geologic Cross Sections", 2, size=14)
    g.body("Cross section A-A' text that belongs to no unit.")
    return g.save(tmp_path / "gri.pdf")


GRI_CODES = X.CodeSet({c: None for c in ("Qfp", "Qd", "Th", "Kc", "Qx", "water")})
GRI_REFERENCE = {
    "Qfp": ("Floodplain deposits", "Holocene"),
    "Qd": ("Dune sand", "Holocene"),
    "Th": (
        "Hinsdale Formation, latite to basalt flows and associated breccias",
        "Miocene",
    ),
    "Kc": ("Castlegate Sandstone", "Upper Cretaceous"),
}


def test_outline_gri_document(tmp_path, monkeypatch):
    # The last page has no text: the layout path would OCR the file.
    monkeypatch.setattr(
        X, "ocr_to_pdf", lambda *a: pytest.fail("outline PDFs need no OCR")
    )
    rows, rep = X.extract_file(_gri_pdf(tmp_path), GRI_CODES, reference=GRI_REFERENCE)
    got = {r.unit_code_norm: r for r in rows}

    assert rep["method"] == "outline" and rep["description_source"] == "pdf_text"
    assert set(got) == {"Qfp", "Th"}
    # Placeholders are no description; Qx is bookmarked outside the DMU.
    assert rep["no_description"] == ["Kc", "Qd"]
    assert rep["missing"] == ["Kc", "Qd", "Qx", "water"]
    assert (rep["expected"], rep["matched"], rep["coverage"]) == (6, 2, 0.333)

    qfp = got["Qfp"]
    assert (qfp.unit_code_raw, qfp.name, qfp.age_text) == (
        "Qfp",
        "Floodplain deposits",
        "Holocene",
    )
    # Source sub-heads open blocks; the sub-head symbol "fp" is not a unit.
    assert qfp.description == (
        "Qfp - Flood-Plain Deposit (Holocene)\n"
        "Mostly pebble gravel and sand; locally cobbly and bouldery. Mostly overbank deposits "
        "but includes islands and river bars in low-water. Description from source map: "
        "Canyon of Lodore North Quadrangle.\n\n"
        "fp - Floodplain and Channel Deposits of Yampa River (Holocene)\n"
        "Mostly gravel and sand. Description from source map: Haystack Rock Quadrangle.\n\n"
        "A second paragraph after a gap."
    )
    assert (qfp.page, qfp.match_method, qfp.verified, qfp.extraction_confidence) == (
        1,
        "outline/exact",
        True,
        1.0,
    )
    assert qfp.bbox[0] == pytest.approx(100, abs=1)

    # Wrapped heading parsed from the bookmark; text runs onto the next page
    # past the running header and footer, and stops at the next bookmark.
    th = got["Th"]
    assert (th.name, th.age_text) == (
        "Hinsdale Formation, latite to basalt flows and associated breccias",
        "Miocene",
    )
    assert th.description == (
        "Dark-gray basalt flows. Thickness as much as 300 m. "
        "Continues on the next page."
    )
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


@pytest.mark.parametrize(
    "reference, want",
    [
        # The unit table's name and age pick the entry...
        (
            {"Qaf": ("Alluvial-fan deposits", "early Pleistocene? to late Holocene")},
            "Park map alluvial fan text.",
        ),
        (
            {"Qaf": ("Alluvial fan deposits", "Holocene")},
            "Preserve map alluvial fan text.",
        ),
        # ...else the map section holding more of the dataset's codes.
        (None, "Preserve map alluvial fan text."),
    ],
)
def test_outline_duplicate_code_across_maps(tmp_path, reference, want):
    codes = X.CodeSet({c: None for c in ("Qaf", "Qal", "Xgn")})
    rows, rep = X.extract_file(
        _two_maps_pdf(tmp_path), codes, allow_ocr=False, reference=reference
    )
    got = {r.unit_code_norm: r.description for r in rows}
    assert got == {
        "Qaf": want,
        "Qal": "Preserve map alluvium.",
        "Xgn": "Preserve map gneiss.",
    }
    assert rep["duplicates_resolved"] == ["Qaf"] and rep["duplicates"] == []
    assert rep["unresolved"] == ["Qes1"]


def test_no_outline_falls_back_to_layout(tmp_path):
    with pymupdf.open(_sheet(tmp_path, _map_sheet)) as doc:
        assert X.extract_outline_units(doc, CODESET) is None
    _, rep = X.extract_file(_sheet(tmp_path, _map_sheet), CODESET, allow_ocr=False)
    assert "method" not in rep and rep["matched"] == 4


@pytest.mark.parametrize(
    "title, parts",
    [
        (
            "Qfp - Floodplain deposits (Holocene)",
            ("Qfp", "Floodplain deposits", "Holocene"),
        ),
        (
            "Qt - Terrace deposits, undifferentiated (Kansan(?) or older) (Pleistocene)",
            (
                "Qt",
                "Terrace deposits, undifferentiated (Kansan(?) or older)",
                "Pleistocene",
            ),
        ),
        (
            "Kdbc - Dakota Sandstone  (Upper and Lower Cretaceous )",
            ("Kdbc", "Dakota Sandstone", "Upper and Lower Cretaceous"),
        ),
        (
            "Qse/Qt30 - Eolian sand over terrace alluvium (Holocene)",
            ("Qse/Qt30", "Eolian sand over terrace alluvium", "Holocene"),
        ),
        (
            "Tc - Conglomerate on Poverty Mesa",
            ("Tc", "Conglomerate on Poverty Mesa", None),
        ),
        ("Map Unit Descriptions", None),
        ("Hinsdale Formation", None),
        ("Figure 1 - Index map", None),
    ],
)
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
    codes = X.codes_from_gis(
        str(d / "sd" / "Jolly.gdb"),
        "Jolly_Geology",
        "Formation_Symbol",
        "Formation_Name",
    )
    rows, rep = X.extract_file(d / "GQ24K-38_2024.pdf", codes, allow_ocr=False)
    assert rep["coverage"] >= 0.9
    assert rep["duplicates"] == []
    # Legend column only: no map-face label accepted as a description.
    assert all(r.bbox[0] > 1500 and r.page == 1 and r.description for r in rows)


@needs_pdfs
def test_acceptance_usgs_i1420_nk14():
    d = Path(PDF_DIR)
    codes = X.codes_from_gis(
        str(d / "nk" / "geo_net_polygon.shp"), None, "GEOCODE", "MAPUNITS"
    )
    rows, rep = X.extract_file(d / "I-1420_nk-14_textonly.pdf", codes, allow_ocr=False)
    units = set(codes.by_norm) - {"Lake", "River"}  # water polygons
    found = {r.unit_code_norm for r in rows}
    assert len(units & found) / len(units) >= 0.9


@needs_pdfs
def test_acceptance_ndgs_hickson():
    rows, rep = X.extract_file(
        Path(PDF_DIR) / "Hickson_24K_sg.pdf", None, allow_ocr=False
    )
    # Hand-checked: every legend entry on the sheet, in order.
    assert [r.unit_code_norm for r in rows] == [
        "Af",
        "Hlsa",
        "Hls",
        "Hal",
        "Hfr",
        "Hs",
        "Qb",
        "Qcr",
        "Ql",
        "Qcs",
        "Ku",
        "pC",
        "pC",
    ]
    assert rep["legend_labels_without_entry"] == []


# Michigan GS sheets (#39), hand-checked against the rendered legends.
# Files: $DMU_TEST_PDF_DIR/mi/{Barry_SGM_25-04,Kent_SGM,OrangevilleQuad}.pdf
MI_SHEETS = {
    "Barry_SGM_25-04.pdf": [
        "Qaf",
        "Qal",
        "Qp",
        "Qt1",
        "Qt2",
        "Qt",
        "Ql1",
        "Ql2",
        "Qsg3",
        "Qsg2",
        "Qsg1",
        "Qf2",
        "Qflm",
        "Qfs",
        "Qiw",
        "Qsgdf",
        "Qe",
        "Qdmlm",
        "Qdlm",
        "Qdms",
        "Qds",
    ],
    "Kent_SGM.pdf": [
        "Qds",
        "Qdsr",
        "Qdlm",
        "Qdlmvr",
        "Qe",
        "Qfs",
        "Qflm",
        "Qsgk",
        "Qsge",
        "Qsgm",
        "Qsgcv",
        "Qsg",
        "Qlcs",
        "Qsgcc",
        "Qlr",
        "Qls",
        "Ql",
        "Qllc",
        "Qsggv2",
        "Qsggv1",
        "Qsd",
        "Qsgt",
        "Qt2",
        "Qt3",
        "Qt1",
        "Qalf",
        "Qal",
        "Qp",
        "Qaf",
    ],
    "OrangevilleQuad.pdf": ["Qdmlm", "Qp", "Qsg1", "Qsg2", "Qf2", "Qf1", "Ql1", "Ql2"],
}


@needs_pdfs
@pytest.mark.parametrize("name", sorted(MI_SHEETS))
def test_acceptance_michigan(name):
    path = Path(PDF_DIR) / "mi" / name
    if not path.exists():
        pytest.skip(f"{path} not present")
    rows, rep = X.extract_file(path, None, allow_ocr=False)
    assert [r.unit_code_norm for r in rows] == MI_SHEETS[name]
    assert rep["duplicates"] == []
    assert all(r.description and r.page == 1 for r in rows)


class _CaptureConn:
    def __init__(self, sink):
        self.sink = sink

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params):
        self.sink.append((str(sql), params))
        return []


class _CaptureEngine:
    def __init__(self):
        self.calls = []

    def connect(self):
        return _CaptureConn(self.calls)


def test_candidate_datasets_can_skip_datasets_with_extracted_rows():
    eng = _CaptureEngine()
    X.candidate_datasets(eng)
    X.candidate_datasets(eng, skip_pdf_described=True)
    (plain, _), (skipping, params) = eng.calls
    assert ":extracted" not in plain
    assert "description_source = ANY(:extracted)" in skipping
    # doc_text (csd_units) counts as extracted, like the PDF sources.
    assert set(params["extracted"]) == {
        "pdf_text",
        "pdf_ocr",
        "doc_text",
        "llm_extracted",
    }


def test_shards_partition_ids_and_keep_them():
    import uuid

    ids = [str(uuid.UUID(int=i * 7919 + 13)) for i in range(300)]
    shards = [{i for i in ids if X.in_shard(i, (k, 4))} for k in range(4)]
    assert sum(map(len, shards)) == len(ids) and set().union(*shards) == set(ids)
    assert all(shards)
    # Dropping datasets (described since the last run) moves none between shards.
    assert {i for i in ids[::2] if X.in_shard(i, (1, 4))} == shards[1] & set(ids[::2])
    assert X.in_shard(ids[0], None)


def test_needs_descriptions_takes_only_its_shard(monkeypatch, capsys):
    import uuid

    ids = [str(uuid.UUID(int=i * 7919 + 13)) for i in range(40)]
    monkeypatch.setattr(
        X,
        "datasets_needing_descriptions",
        lambda publisher, rate: [(i, n, 0.1) for n, i in enumerate(ids)],
    )
    monkeypatch.setattr(X.connect, "engine_s3_bucket", lambda: None)
    seen = []
    monkeypatch.setattr(
        X, "run_dataset", lambda did, **kw: seen.append(did) or {"status": "done"}
    )
    args = X.argparse.Namespace(
        publisher=None,
        min_rate=0.9,
        limit=None,
        shard=(2, 3),
        review_csv=None,
        no_ocr=True,
        max_docs=5,
        max_mb=200,
        dry_run=True,
    )
    assert X.run_needs_descriptions(args) == 0
    assert seen and seen == [i for i in ids if X.in_shard(i, (2, 3))]


@pytest.mark.parametrize(
    "value, ok",
    [("0/4", (0, 4)), ("3/4", (3, 4)), ("4/4", None), ("1/0", None), ("x", None)],
)
def test_parse_shard(value, ok):
    import argparse

    if ok is None:
        with pytest.raises(argparse.ArgumentTypeError):
            X._parse_shard(value)
    else:
        assert X._parse_shard(value) == ok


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


def test_appledouble_members_are_not_pdfs(tmp_path):
    """A zip made on a Mac holds __MACOSX/._<name>.pdf beside each PDF: a
    resource fork named like a PDF, which pymupdf can't open."""
    import zipfile
    from s3_cache import ZipEntry

    def entry(name):
        return ZipEntry(index=0, filename=name, file_size=4096, compress_size=4096)

    assert X.is_pdf_member(entry("OF-18-05/Plate 2.pdf"))
    assert not X.is_pdf_member(entry("__MACOSX/OF-18-05/._Plate 2.pdf"))
    assert not X.is_pdf_member(entry("OF-18-05/._Plate 2.pdf"))
    z = tmp_path / "OF-18-05.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("OF-18-05/Plate 2.pdf", b"%PDF-1.4 plate")
        zf.writestr("__MACOSX/OF-18-05/._Plate 2.pdf", b"\0\5\26\7 resource fork")
    out = tmp_path / "out"
    out.mkdir()
    assert [m for m, _ in X.pdf_members(z, out)] == ["OF-18-05/Plate 2.pdf"]


def test_unreadable_candidate_without_ocr_is_its_own_error(tmp_path, monkeypatch):
    """--no-ocr opens each candidate to see whether it needs OCR. A file
    pymupdf can't open is that candidate's error; the dataset's other PDFs
    are still read (it failed 50 of 52 Colorado GS datasets)."""
    from contextlib import nullcontext

    bad = tmp_path / "member_1.pdf"
    bad.write_bytes(b"\0\5\26\7\0\2\0\0Mac OS X        ")
    good = _three_pages(tmp_path, [200, 200, 200])
    zip_ref = {"id": "z1", "storage_key": "k/OF-18-05.zip", "url": "u/OF-18-05.zip"}
    monkeypatch.setattr(X, "_sibling_refs", lambda conn, did: [zip_ref])
    monkeypatch.setattr(X, "_dataset_publisher", lambda conn, did: None)
    monkeypatch.setattr(X, "_codes_from_dataset", lambda *a: None)
    monkeypatch.setattr(X, "_reference_units", lambda conn, did: {})
    monkeypatch.setattr(
        X,
        "zip_pdfs",
        lambda s3, bucket, ref, out: iter([("Readme.pdf", bad), ("Plate 1.pdf", good)]),
    )
    read = []
    monkeypatch.setattr(
        X,
        "extract_file",
        lambda path, codes, **kw: (
            read.append(path) or ([], {"description_source": None})
        ),
    )

    class Engine:
        def connect(self):
            return nullcontext()

    res = X.run_dataset(
        "d1",
        review_csv=tmp_path / "review.csv",
        allow_ocr=False,
        dry_run=True,
        conn_info=(Engine(), None, "bucket"),
    )
    assert read == [good]
    assert res["tried"][0]["member"] == "Readme.pdf" and "error" in res["tried"][0]
    assert res["status"] == "no_units"


def test_archive_refs_and_member_locator():
    refs = [
        {"storage_key": "k/a/Map.pdf", "url": "u/Map.pdf"},
        {"storage_key": "k/b/Wallingford_Town_Surficial.zip", "url": "u/W.zip"},
    ]
    assert X.archive_refs(refs) == [refs[1]]

    class Conn:
        def __init__(self):
            self.params = []

        def execute(self, stmt, params=None):
            self.params.append(params)
            return self

        def scalar(self):
            return "map_unit"

    row = X.UnitRow(
        "Hal",
        "Hal",
        "Alluvium",
        None,
        "Silt and sand.",
        1,
        [0, 0, 1, 1],
        0.9,
        "baseline/exact",
        True,
    )
    conn = Conn()
    assert (
        X.write_map_units(conn, "ds", "fr", [row], member="PDFs/VG2017-6_Map.pdf") == 1
    )
    loc = json.loads(conn.params[-1]["loc"])
    assert (loc["filereference_id"], loc["member"], loc["page"]) == (
        "fr",
        "PDFs/VG2017-6_Map.pdf",
        1,
    )


def test_codes_from_attrs_matches_the_unit_column_case_insensitively():
    # Londonderry: tagged 'LithCode', stored 'LITHCODE'. A miss here ran
    # the extractor without a code list and accepted unverified codes.
    attrs = [
        {"LITHCODE": "Qt", "DESCRIPTIO": "Till"},
        {"LITHCODE": " Qtt "},
        {"LITHCODE": ""},
        {"OTHER": "x"},
    ]
    codes = X.codes_from_attrs(attrs, "LithCode")
    assert sorted(codes.raw) == ["Qt", "Qtt"]
    assert X.codes_from_attrs([{"OTHER": "x"}], "LithCode") is None


def test_codes_from_attrs_reads_a_numeric_code_as_feature_unit_codes_does():
    codes = X.codes_from_attrs([{"PTYPE": 12.0, "NAME": "Till"}, {"PTYPE": 7}], "ptype")
    assert sorted(codes.raw) == ["12", "7"]


@needs_pdfs
def test_acceptance_nps_gri_flfo():
    # flfo_geology.pdf (IRMA DataStore), checked against FLFO's GLG_SYM codes.
    codes = X.CodeSet(
        {
            c: None
            for c in (
                "Qal",
                "Qc",
                "Qg",
                "Tf5",
                "Tf4",
                "Tf3",
                "Tf2",
                "Tf1",
                "Tb",
                "Twm",
                "PCg",
            )
        }
    )
    rows, rep = X.extract_file(Path(PDF_DIR) / "flfo_geology.pdf", codes)
    assert rep["method"] == "outline"
    # Qal: "No unit description provided on source map."
    assert rep["missing"] == rep["no_description"] == ["Qal"]
    twm = next(r for r in rows if r.unit_code_norm == "Twm")
    assert twm.description.startswith("Rhyolitic welded tuff")
    assert twm.description.endswith("(McIntosh and others, 1992).")


# NBMG pamphlets (#35), hand-checked against their bold DMU heads. Files:
# $DMU_TEST_PDF_DIR/nbmg/<name>, the text PDFs of data.nbmg.unr.edu's
# freedownloads/{m,of,b,fs}/<code>.zip.
NBMG_PAMPHLETS = {
    "m188_text.pdf": [
        "Qy",
        "Qls",
        "Qc",
        "Qya",
        "Qmb",
        "Qoa",
        "Qg",
        "Qp",
        "Tj",
        "Tls",
        "Pk",
        "Pp",
        "Plc",
        "IPe",
        "Dg",
        "DOd",
        "Oe",
        "OCm",
        "OCmi",
        "CZpmi",
        "Zmm",
        "Zmum",
        "Tmg",
        "Twg",
        "Thg",
        "Trqd",
        "TKlg",
    ],
    "of2013-06_text.pdf": [
        "Qdl",
        "Qa",
        "Qe",
        "Qoa1",
        "Qoag",
        "Qp",
        "Qoa2",
        "Tmcu",
        "Tmcl",
        "Tmcc",
        "Tb",
        "Ti",
        "Trs",
        "Trc",
        "Thl",
        "Thr",
        "Kbr",
        "Kbo",
        "Kbw",
        "Kwt",
        "Ja",
        "Jmk",
        "TRc",
        "TRm",
        "PMb",
        "Mm",
        "MDs",
        "Op",
        "Cn",
        "Cd",
        "Cbk",
    ],
    "of2025-05_text.pdf": [
        "Qac",
        "Qam",
        "Qfm",
        "Qc",
        "Qt",
        "Ql",
        "Qta",
        "QTt",
        "QTfc",
        "Tb",
        "Tn",
        "Tref",
        "Tret",
        "Tapf",
        "Tapt",
        "Tdr",
        "Tkc",
        "Tkgu",
        "Tkgl",
        "Tsc",
        "Trm",
        "Tdru",
        "Tcc",
        "Tnc",
        "Tbs",
        "Tpm",
        "Thi",
        "Thm",
        "Tra",
        "Tvb",
        "Ts",
        "Ch",
        "Chm",
        "Chc",
        "Chs",
        "Chb",
        "Cc",
        "Cl",
        "Cp",
        "Cz",
    ],
    # Reports with no DMU: in archetype C they give nothing.
    "b092_text.pdf": [],
    "fs020_text.pdf": [],
}


@needs_pdfs
@pytest.mark.parametrize("name", sorted(NBMG_PAMPHLETS))
def test_acceptance_nbmg(name):
    path = Path(PDF_DIR) / "nbmg" / name
    if not path.exists():
        pytest.skip(f"{path} not present")
    rows, rep = X.extract_file(path, None, allow_ocr=False)
    assert [r.unit_code_norm for r in rows] == NBMG_PAMPHLETS[name]
    assert all(r.description and r.page and len(r.bbox) == 4 for r in rows)
    if name == "m188_text.pdf":
        qy = rows[0]
        assert (qy.name, qy.age_text) == (
            "Youngest alluvium (upper Holocene)",
            "upper Holocene",
        )
        assert qy.description.startswith("Unconsolidated silt, sand, and gravel")


@pytest.mark.parametrize(
    "text",
    [
        "St. Peter Sandstone—Fine- to medium-grained quartz sandstone",
        "Mt. Simon Sandstone—Medium- to coarse-grained sandstone",
    ],
)
def test_split_head_keeps_an_abbreviated_place_name(text):
    """The stop of 'St.' or 'Mt.' is not the end of the unit's name (#19)."""
    row = X.Row(0, 0, text, (0, 0, 100, 10), 10, False, False)
    _, name, _ = X.Entry(0, [row]).split_head()
    assert name == text.split("—")[0]


def test_lead_name_keeps_an_abbreviated_place_name():
    name, desc = X._lead_name("St. Mary's terrace. Sand and gravel")
    assert name != "St"
    assert "St. Mary's" in (name or desc)


# --- line breaks at a hyphen (textlines.join_lines, keep_hyphen=True) -------


@pytest.mark.parametrize(
    "lines, want",
    [
        (["exposed at low-", "water stage"], "exposed at low-water stage"),
        # a broken word keeps its hyphen: this extractor's rule
        (["fossil-", "iferous limestone"], "fossil-iferous limestone"),
        (["Alluvium -", "stream deposits"], "Alluvium - stream deposits"),
        (["beds 3-", "m-thick"], "beds 3-m-thick"),
        (["Tertiary-", "Quaternary gravel"], "Tertiary- Quaternary gravel"),
        (["Qal   Alluvium ", " of  sand"], "Qal Alluvium of sand"),
    ],
)
def test_llm_join_at_a_line_end_hyphen(lines, want):
    assert L._join([SimpleNamespace(text=t) for t in lines]) == want


# --- unit ages: the head's own, else a heading that fits (#26) -------------


@pytest.mark.parametrize(
    "name, want",
    [
        ("Alluvium (Holocene)", "Holocene"),
        # MBMG 529: notes after the age close the head.
        (
            "Alluvial fan deposits (Holocene and upper Pleistocene) "
            "(Qf of Kellogg and Williams, 2000)*",
            "Holocene and upper Pleistocene",
        ),
        ("Flood plain deposit (Holocene) (from Hebgen Lake quadrangle)*", "Holocene"),
        ("Belle Fourche Formation", None),
        ("Conglomerate (from Hebgen Lake quadrangle)", None),
        # The age must close the head: text after it is not a note.
        ("Andesite (Eocene) and dacite", None),
        (None, None),
    ],
)
def test_own_age(name, want):
    assert X._own_age(name) == want


@pytest.mark.parametrize(
    "heading, name, raw, want",
    [
        # MBMG Melstone: the Cretaceous under "Fort Union Formation (Paleocene)".
        ("Fort Union Formation (Paleocene)", "Belle Fourche Formation", "Kbf", True),
        ("Fort Union Formation (Paleocene)", "Tongue River Member", "Tftr", False),
        # MBMG 537: bedrock read after a Cenozoic heading; the name says.
        (
            "Oligocene: Arikareean; North of Jefferson River--Late Eocene",
            "CAMBRIAN SEDIMENTARY ROCKS, UNDIVIDED",
            "Єs",
            True,
        ),
        ("Proterozoic", "Mississippian sedimentary rock", "Ms", True),
        ("TERTIARY", "Colluvium", "Qc", True),
        ("Ordovician", None, "Kgdp", True),
        ("Ordovician", "PIEGAN GROUP (MESOPROTEROZOIC) Includes", "Yc", True),
        # Agreeing, or not enough to say.
        ("CENOZOIC FAULTS", "Alluvial fan deposit", "Qaf", False),
        ("HOLOCENE", "Alluvium", "Qal", False),
        ("Section 3.2", "Alluvium", "Qal", False),  # not an age
        # A glyph-printed code gives no prior: MBMG's caret is Cambrian.
        ("CAMBRIAN", "Sedimentary rocks", "^s", False),
        # Single symbols reused by other conventions: M (Miocene), Y.
        ("MIOCENE", "Basalt", "Mb", False),
        ("(Cambrian)", None, "Ym1", False),
        # A name that disagrees with its own code keeps the heading.
        ("TERTIARY", "Conglomerate with Cretaceous clasts", "Tcg", False),
        # Symbols out of order or apart: NPS 'PN' is Pennsylvanian.
        ("Middle Pennsylvanian", "Minturn Formation", "PNm", False),
        # Symbols alone: Vermont's surficial 'T' (till), 'KT' (kame terrace).
        ("PLEISTOCENE", None, "T", False),
        ("Late Pleistocene", None, "KT", False),
        # "present" is not an interval name (ISGS Alton).
        (
            "Wisconsin Episode (about 10,000 - 75,000 Years B.P.)",
            "Peoria and Roxana Silts (mapped as a separate unit where no till "
            "is present)",
            "Qpr",
            False,
        ),
        # Adjacent periods youngest first are a reliable run.
        ("Jurassic", "Spearfish Formation", "TRPs", True),
        ("Pennsylvanian", "Englewood Limestone", "MDe", True),
    ],
)
def test_heading_age_contradicted(heading, name, raw, want):
    assert X._heading_age_contradicted(heading, name, raw) is want


def test_settle_ages():
    def row(raw, name, age):
        return X.UnitRow(raw, raw, name, age, "Text.", 1, [0, 0, 1, 1], 0.9, "x", True)

    rows = X._settle_ages(
        [
            row(
                "Qaf",
                "Alluvial fan deposits (Holocene) (Qf of Smith, 2000)*",
                "TERTIARY",
            ),
            row("Kbf", "Belle Fourche Formation", "Fort Union Formation (Paleocene)"),
            row("Tftr", "Tongue River Member", "Fort Union Formation (Paleocene)"),
            row("Qal", "Alluvium", None),
        ]
    )
    # Matched by name: no printed code, so the feature code is checked.
    by_name = X.UnitRow(
        None,
        "Jsw",
        "Swift Formation",
        "Precambrian",
        "Text.",
        1,
        [0, 0, 1, 1],
        0.7,
        "name",
        True,
    )
    rows += X._settle_ages([by_name])
    assert [r.age_text for r in rows] == [
        "Holocene",
        None,
        "Fort Union Formation (Paleocene)",
        None,
        None,
    ]


def _misplaced_heading(page):
    # MBMG Melstone: the Cretaceous follows the Fort Union members with no
    # heading of its own that the reader takes as one.
    y = 80
    page.insert_text((200, y), "DESCRIPTION OF MAP UNITS", fontsize=12, fontname="hebo")
    y += 20
    page.insert_text(
        (200, y), "Fort Union Formation (Paleocene)", fontsize=10, fontname="hebo"
    )
    y += 16
    for code, head in [
        ("Tftr", "Tongue River Member"),
        ("Kbf", "Belle Fourche Formation"),
        ("Qaf", "Alluvial fan deposits (Holocene) (Qf of Smith, 2000)*"),
    ]:
        page.insert_text((72, y), code, fontsize=10, fontname="helv")
        page.insert_text(
            (99, y), head + " - " + LOREM[:40], fontsize=10, fontname="helv"
        )
        y += 12
        page.insert_text((117, y), LOREM[40:], fontsize=10, fontname="helv")
        y += 14


def test_heading_age_kept_only_where_it_fits(tmp_path):
    codes = X.CodeSet(
        {"Tftr": "Tongue River", "Kbf": "Belle Fourche", "Qaf": "Alluvial fan"}
    )
    rows, _ = X.extract_file(
        _sheet(tmp_path, _misplaced_heading), codes, allow_ocr=False
    )
    got = {r.unit_code_norm: r.age_text for r in rows}
    assert got == {
        "Tftr": "Fort Union Formation (Paleocene)",
        "Kbf": None,
        "Qaf": "Holocene",
    }


def test_inner_caps_head_re_does_not_backtrack_exponentially():
    """The pattern CodeQL flagged (py/redos) took 2 s at 22 repeats and doubled
    with each one more; 200 repeats never finished."""
    import time

    hostile = ". A&" + "  A&" * 200
    start = time.perf_counter()
    assert X._INNER_CAPS_HEAD_RE.search(hostile) is None
    assert time.perf_counter() - start < 1
    assert X._INNER_CAPS_HEAD_RE.search(
        "215 meters. STILLWATER FORMATION—Predominantly"
    )
    assert X._INNER_CAPS_HEAD_RE.search(
        "x. SMITH & JONES BEDS, undifferentiated - Complex"
    )
