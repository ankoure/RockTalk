"""Tests for rocktalk/descriptions/vgs_legend.py (Vermont GS map-sheet legends, #30 / #6).

The VGS sheets are 2-40 MB scans and vector PDFs, so a sheet is rebuilt
here: a page with map polygons on the left and a legend column of coloured
code boxes, with ``Name. Description`` text beside them. Labels, names and
codes come from the real sheets (Colchester VG09-2, Groton VG2020-2,
Woodsville VG2022-5, Plainfield VG11-4). Tests that OCR need the tesseract
binary and are skipped without it.
"""

import json
import shutil
from types import SimpleNamespace

import pymupdf
import pytest

from descriptions import vgs_legend as V
from descriptions.extract_pdf_dmu import CodeSet, UnitRow

needs_tesseract = pytest.mark.skipif(
    shutil.which("tesseract") is None, reason="tesseract is not installed"
)


# --- code matching ----------------------------------------------------------


@pytest.mark.parametrize(
    "label, code, ok",
    [
        ("vis", "vfs", True),  # f read as i
        ("ViS-S-C", "vfs-s-c", True),  # case slips
        ("fs-5-c", "fs-s-c", True),
        ("mos", "mcs", True),
        ("Pldhi", "Pldh", True),  # one extra letter on a 4-letter code
        ("swe", "swp", False),  # e/p is not a confusion
        ("I", "f", False),  # one-letter codes need the letter
        ("t", "t", True),
        ("F", "f", True),
    ],
)
def test_ocr_distance_within_allowance(label, code, ok):
    assert (V.ocr_distance(label, code) <= V._allowance(code)) is ok


def test_lost_hyphen_is_cheap():
    assert V.ocr_distance("sc", "s-c") == pytest.approx(0.3)


@pytest.mark.parametrize(
    "name, age, want",
    [
        ("Very fine sand, silt and clay", None, ["vfs-s-c"]),
        ("Medium sand, medium fine sand and very fine sand", None, ["ms-mfs-vfs"]),
        ("Alluvial Fan Deposits", "Holocene", ["afd", "Haf"]),
        ("Lacustrine Deposits, Coarse-grained", "Pleistocene", ["ld-cg", "Plc"]),
        ("Holocene Stream Terrace Deposits", None, ["hstd", "Hst"]),
        ("Swamp", None, []),  # one letter says too little
        (None, "Holocene", []),
    ],
)
def test_name_abbrevs(name, age, want):
    assert V.name_abbrevs(name, age) == want


def _entry(labels, name=None, age=None):
    return V.Entry(V.Box(0, (0, 0, 10, 10)), labels, name=name, age=age)


def test_assign_codes_one_to_one_best_first():
    codes = CodeSet(
        {c: None for c in ["af", "al", "f", "s", "swp", "s-vfs", "mfs", "mfs-s-c"]}
    )
    entries = [
        _entry(["I"], "Alluvium"),  # Colchester al: no reading close
        _entry(["swe"], "Swamp"),  # must not take s
        _entry(["af"], "Alluvial fan"),
        _entry(["mts", "mfs"], "Medium fine sand"),
        _entry(["mis-sc"], "Medium fine sand, silt and clay"),
        _entry(["fees"], "Silt and very fine sand"),  # unreadable: name gives s-vfs
        _entry(["3"], "Silt"),
    ]
    V.assign_codes(entries, codes)
    got = [(e.code, e.how) for e in entries]
    assert got == [
        (None, ""),
        (None, ""),
        ("af", "box_label+name"),
        ("mfs", "box_label+name"),
        ("mfs-s-c", "box_label+name"),
        ("s-vfs", "name_abbrev"),
        (None, ""),
    ]


def test_name_abbrev_does_not_override_a_clear_other_label():
    codes = CodeSet({"Plc": None, "Plb": None})
    # Plainfield prints Plb beside "Lake Deposits, Coarse-grained": the label
    # wins over the name's initials (Plc).
    entries = [
        _entry(["Plb"], "Pleistocene Lake Deposits, Coarse-grained"),
        _entry(["Ple", "Pie"], "Pleistocene Lake Bottom Deposits"),
    ]
    V.assign_codes(entries, codes)
    assert [e.code for e in entries] == ["Plb", "Plc"]


# --- entries ----------------------------------------------------------------


@pytest.mark.parametrize(
    "text, name, desc",
    [
        (
            "Alluvium: Stream deposited sediments consisting of gravel.",
            "Alluvium",
            "Stream deposited sediments consisting of gravel.",
        ),
        (
            "Artificial Fill. Artificially-emplaced material along road beds.",
            "Artificial Fill",
            "Artificially-emplaced material along road beds.",
        ),
        (
            "Champlain Sea “Clay”: Gray silt (s) and clay (c).",
            "Champlain Sea “Clay”",
            "Gray silt (s) and clay (c).",
        ),
        ("Very fine sand, silt and clay", "Very fine sand, silt and clay", None),
        (
            "Rock outcrop; includes areas of outcrop with patches of till or slump debris; "
            "slopes are generally steep and soils thin",
            None,
            "Rock outcrop; includes areas of outcrop with patches of till or slump debris; "
            "slopes are generally steep and soils thin",
        ),
    ],
)
def test_split_name(text, name, desc):
    assert V.split_name(text) == (name, desc)


def L(text, x0, y0, x1, y1):
    return V.Line(text, (x0, y0, x1, y1))


def test_build_entries_headings_groups_and_inheritance():
    # Colchester-style column: a heading, a described unit, a group paragraph
    # set across the box column, then name-only units.
    col = [
        V.Box(0, (100, 100, 150, 120)),
        V.Box(0, (100, 200, 150, 220)),
        V.Box(0, (100, 240, 150, 260)),
        V.Box(0, (100, 280, 150, 300)),
    ]
    lines = [
        L("Holocene Deposits", 160, 80, 260, 90),
        L("Alluvium: Stream deposited sediments consisting of", 160, 101, 400, 111),
        L("gravel, sand and silt.", 160, 113, 260, 123),
        L(
            "Fine sand (fs) and very fine sand (vfs): Fine and very fine sand",
            100,
            160,
            400,
            170,
        ),
        L("deposited in the Champlain Sea.", 100, 172, 250, 182),
        L("Very fine sand", 160, 202, 240, 212),
        L("Fine sand", 160, 242, 220, 252),
        L("Water bodies", 160, 282, 230, 292),
    ]
    entries = V.build_entries(col, [["Ha"], ["vfs"], ["fs"], ["w"]], lines)
    a, vfs, fs, w = entries
    assert (a.name, a.age, a.group) == ("Alluvium", "Holocene", False)
    assert (
        a.description
        == "Stream deposited sediments consisting of gravel, sand and silt."
    )
    assert vfs.group and vfs.description.startswith("Fine sand (fs) and very fine sand")
    assert fs.group and fs.name == "Fine sand"
    # "Water bodies" shares no word with the sand paragraph: no description.
    assert (w.name, w.description, w.group) == ("Water bodies", None, False)


def test_build_entries_stops_at_paragraph_gap():
    # The last box's text ends; a block lower down is not its description.
    col = [
        V.Box(0, (100, 100, 150, 120)),
        V.Box(0, (100, 140, 150, 160)),
        V.Box(0, (100, 180, 150, 200)),
    ]
    lines = [
        L("Till. Very dense, unsorted material.", 160, 101, 400, 111),
        L("Kame. Sand and gravel.", 160, 141, 300, 151),
        L("Esker. Ridge of sand.", 160, 181, 300, 191),
        L("Map Symbols", 160, 260, 260, 272),
    ]
    e = V.build_entries(col, [["Pt"], ["Pk"], ["Pe"]], lines)[-1]
    assert (e.name, e.description) == ("Esker", "Ridge of sand.")


@pytest.mark.parametrize(
    "text, split",
    [
        ("Silt, sa nd , a nd gra vel de posite d by mode rn stre a ms", True),
        ("Alluvia l T erra c e Deposits", True),
        ("Silt, sand, and gravel deposited by modern streams. Up to 3 m thick.", False),
        ("", False),
    ],
)
def test_kerning_split(text, split):
    assert V.kerning_split(text) is split


# --- the page ---------------------------------------------------------------

LEGEND = [  # (code, fill, name, description)
    (
        "af",
        (0.4, 0.4, 0.4),
        "Artificial Fill",
        "Artificially-emplaced material along road beds.",
    ),
    (
        "Ha",
        (1, 1, 0.5),
        "Alluvium",
        "Silt, sand, and gravel deposited by modern streams.",
    ),
    (
        "Hat",
        (0.6, 0.4, 0.0),
        "Alluvial Terrace Deposits",
        "Silt, sand, and gravel deposited on terraces above the floodplains.",
    ),
    (
        "Pie",
        (0.85, 0.0, 0.85),
        "Esker Deposits",
        "Elongate ridge of ice-contact stratified sand and gravel.",
    ),
    (
        "Pt",
        (1, 1, 0.9),
        "Till",
        "Very dense to loose, unsorted material deposited by ice.",
    ),
]


def _sheet(path, *, hatched_last=False):
    """A 1500 x 1100 pt sheet: map polygons left, legend column right."""
    doc = pymupdf.open()
    page = doc.new_page(width=1500, height=1100)
    # Map face: adjoining polygons, none in white space.
    for i, color in enumerate([(0.6, 0.8, 1), (0.9, 0.8, 0.6), (0.7, 0.9, 0.7)]):
        page.draw_rect(
            pymupdf.Rect(50 + i * 300, 50, 350 + i * 300, 1050), fill=color, color=None
        )
    page.draw_rect(pymupdf.Rect(200, 300, 260, 330), fill=(1, 1, 0.5), color=(0, 0, 0))
    page.insert_text((1120, 90), "Holocene Deposits", fontsize=11, fontname="hebo")
    y = 110
    for k, (code, fill, name, desc) in enumerate(LEGEND):
        if k == 3:
            page.insert_text(
                (1120, y + 10), "Pleistocene Deposits", fontsize=11, fontname="hebo"
            )
            y += 30
        r = pymupdf.Rect(1050, y, 1105, y + 28)
        if hatched_last and k == len(LEGEND) - 1:
            page.draw_rect(r, color=(1, 0, 0), width=0.8)
            for x in range(int(r.x0) + 4, int(r.x1), 8):
                page.draw_line((x, r.y1), (x + 6, r.y0), color=(1, 0.5, 0.5), width=0.5)
        else:
            page.draw_rect(r, fill=fill, color=(0, 0, 0), width=0.6)
        tw = pymupdf.get_text_length(code, fontname="helv", fontsize=14)
        page.insert_text(
            (r.x0 + (r.width - tw) / 2, r.y0 + 19), code, fontsize=14, fontname="helv"
        )
        page.insert_textbox(
            pymupdf.Rect(1120, y, 1460, y + 40),
            f"{name}. {desc}",
            fontsize=10,
            fontname="helv",
        )
        y += 60
    doc.save(path)


def test_find_boxes_ignores_the_map_face(tmp_path):
    p = tmp_path / "sheet.pdf"
    _sheet(p)
    with pymupdf.open(p) as doc:
        cols = V.box_columns(V.find_boxes(doc[0], 0))
    assert len(cols) == 1 and len(cols[0]) == len(LEGEND)
    # Detected boxes take in the outline: about a 50-dpi pixel each side.
    assert all(abs(b.x0 - 1050) < 4 and abs(b.w - 55) < 7 for b in cols[0])


def test_find_boxes_adds_outlined_box_in_the_column(tmp_path):
    p = tmp_path / "sheet.pdf"
    _sheet(p, hatched_last=True)
    with pymupdf.open(p) as doc:
        cols = V.box_columns(V.find_boxes(doc[0], 0))
    assert len(cols) == 1 and len(cols[0]) == len(LEGEND)


@needs_tesseract
def test_extract_sheet_end_to_end(tmp_path):
    p = tmp_path / "sheet.pdf"
    _sheet(p)
    codes = CodeSet({c: None for c in ["af", "Ha", "Hat", "Pie", "Pt", "rk"]})
    rows, report = V.extract_sheet(p, codes)
    got = {r.unit_code_norm: r for r in rows}
    assert report["missing"] == ["rk"]
    assert set(got) == {"af", "Ha", "Hat", "Pie", "Pt"}
    assert got["Hat"].name == "Alluvial Terrace Deposits"
    assert got["Hat"].description.startswith(
        "Silt, sand, and gravel deposited on terraces"
    )
    assert got["Ha"].age_text == "Holocene" and got["Pt"].age_text == "Pleistocene"
    assert all(r.description_source == "pdf_ocr" and r.verified for r in rows)


@needs_tesseract
def test_extract_sheet_skips_letter_size_pages(tmp_path):
    p = tmp_path / "report.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.draw_rect(pymupdf.Rect(100, 100, 150, 125), fill=(1, 1, 0), color=(0, 0, 0))
    doc.save(p)
    rows, report = V.extract_sheet(p, CodeSet({"Ha": None}))
    assert rows == [] and report["entries"] == 0


# --- 2018-2022 sheets: code repeated in the text, symbol column ------------


@pytest.mark.parametrize(
    "text, labels, codes, want",
    [
        (
            "af Artificial Fill: material",
            ["af"],
            None,
            ("Artificial Fill: material", "af"),
        ),
        (
            "Pld Glacial Lake Delta. Sand",
            ["Pid"],
            ["Pld", "Pid"],
            ("Glacial Lake Delta. Sand", "Pld"),
        ),
        ("Lake Sand. Well sorted", ["Qls"], ["Qls"], ("Lake Sand. Well sorted", None)),
        ("Till. Very dense", ["Pt"], ["Pt"], ("Till. Very dense", None)),
    ],
)
def test_strip_code(text, labels, codes, want):
    cs = CodeSet({c: None for c in codes}) if codes else None
    assert V._strip_code(text, labels, cs) == want


def test_code_printed_in_the_text_beats_the_box_label():
    # Mount Ellen: both delta boxes OCR as "Pid"; the text names them.
    codes = CodeSet({"Pld": None, "Pid": None})
    a, b = _entry(["Pid"], "Glacial Lake Delta"), _entry(["Pid"], "Ice-Contact Delta")
    a.text_code, b.text_code = "Pld", "Pid"
    V.assign_codes([a, b], codes)
    assert (a.code, b.code) == ("Pld", "Pid")


def test_two_boxes_beside_one_paragraph_share_it():
    # Barre East Plf and Plfv: the second box's text starts mid-sentence.
    col = [V.Box(0, (100, 100, 150, 120)), V.Box(0, (100, 124, 150, 144))]
    lines = [
        L(
            "Lacustrine Deposits, Fine-grained. Clay and silt; where",
            160,
            101,
            400,
            111,
        ),
        L("annual layers are present, mapped as Plfv.", 160, 113, 400, 123),
        L("clear indications of varves.", 160, 125, 400, 135),
    ]
    a, b = V.build_entries(col, [["Plf"], ["Plfv"]], lines)
    assert a.name == b.name == "Lacustrine Deposits, Fine-grained"
    assert a.description == b.description and a.description.endswith("varves.")


def test_region_right_stops_at_a_symbol_column(tmp_path):
    p = tmp_path / "sheet.pdf"
    _sheet(p)
    with pymupdf.open(p) as doc:
        page = doc[0]
        # A map-symbol list to the right of the unit text (Barre East).
        for k in range(12):
            page.insert_text(
                (1475, 120 + k * 25), "Field site", fontsize=9, fontname="helv"
            )
        cols = V.box_columns(V.find_boxes(page, 0))
        right = V._region_right(page, cols[0], cols)
    assert 1440 <= right <= 1475


# --- code-led legends (Stowe, Richmond) -------------------------------------


def test_read_code_led_entries(monkeypatch):
    """Lines as Tesseract gives them for Stowe's grey explanation panel."""
    doc = pymupdf.open()
    page = doc.new_page(width=2592, height=3024)
    calls = []

    def fake_ocr(page, rect, skip, dpi=V.TEXT_DPI):
        calls.append(dpi)
        if dpi == V.HEADING_DPI:
            return [
                L("EXPLANATION OF MAP UNITS", 1800, 300, 2200, 330),
                L("Map Symbols", 1700, 1400, 1850, 1420),
            ]
        return [
            L("Holocene Deposits", 1700, 400, 1850, 412),
            L(
                "af Artificial Fill: Artificially-emplaced material along road",
                1720,
                420,
                2400,
                432,
            ),
            L("beds and embankments.", 1720, 434, 1950, 446),
            L(
                "Hw Wetland Deposits: Accumulations of organic matter.",
                1720,
                460,
                2300,
                472,
            ),
            L("Pleistocene Deposits", 1700, 500, 1880, 512),
            L(
                "Pldm1 Glacial Lake Mansfield 1 Delta: Well-sorted sand.",
                1720,
                520,
                2300,
                532,
            ),
            L("Pt Glacial Till: Very dense to loose material.", 1720, 560, 2300, 572),
            L("Pt 12", 1500, 600, 1540, 612),  # a map label: no "Name:" head
        ]

    monkeypatch.setattr(V, "ocr_lines", fake_ocr)
    codes = CodeSet({c: None for c in ["af", "Hw", "Pldm1", "Pt", "Qg"]})
    entries = V.read_code_led(page, 0, codes)
    got = {e.code: (e.name, e.description, e.age) for e in entries}
    assert got["af"] == (
        "Artificial Fill",
        "Artificially-emplaced material along road beds and embankments.",
        "Holocene",
    )
    assert got["Pldm1"][0] == "Glacial Lake Mansfield 1 Delta"
    assert got["Pt"] == ("Glacial Till", "Very dense to loose material.", "Pleistocene")
    assert set(got) == {"af", "Hw", "Pldm1", "Pt"}
    assert calls == [V.HEADING_DPI, V.TEXT_DPI]


def test_read_code_led_without_heading_reads_nothing(monkeypatch):
    doc = pymupdf.open()
    page = doc.new_page(width=2592, height=3024)
    monkeypatch.setattr(
        V,
        "ocr_lines",
        lambda *a, **k: [L("Bedrock Geologic Map", 1800, 300, 2200, 330)],
    )
    assert V.read_code_led(page, 0, CodeSet({"Pt": None})) == []


@pytest.mark.parametrize(
    "raw, want", [("P|", "Pl"), ("|Qal|", "lQall"), ("[af]", "af"), ("Pldh.", "Pldh")]
)
def test_clean_label(raw, want):
    assert V._clean_label(raw) == want


@pytest.mark.parametrize(
    "name, group, ok",
    [
        (
            "Silt",
            "Champlain Sea “Clay”: Gray silt (s) and clay (c). Usually massive.",
            True,
        ),
        (
            "Medium coarse sand",
            "Fine sand occurring above the clay. These sands were derived.",
            True,
        ),
        # Brandon: water after a marble outcrop unit whose text mentions water.
        ("Water", "Rock Outcrop Marble. These include areas near water.", False),
        # A word only in a later sentence doesn't make a group member.
        ("Peat", "Till. Very dense diamict. Peat lenses occur.", False),
    ],
)
def test_inherits(name, group, ok):
    assert V._inherits(name, group) is ok


# --- writing ------------------------------------------------------------------


class _Conn:
    """Records statements; the SELECT of other sources' rows returns ``existing``."""

    def __init__(self, existing):
        self.existing = existing
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((" ".join(str(sql).split()), params))
        return SimpleNamespace(mappings=lambda: self.existing)


def _row(code, description):
    r = UnitRow(
        code, code, "Name", None, description, 1, [0, 0, 1, 1], 0.8, "box", True
    )
    r.filereference_id, r.member = "fr-1", None
    r.labels = [code]
    return r


def test_write_rows_replaces_kerning_split_text_and_keeps_other_sources():
    split = "Silt, sa nd , a nd gra vel de posite d by mode rn stre a ms"
    conn = _Conn(
        [
            {
                "id": "m1",
                "unit_code_norm": "Qa",
                "description_source": "pdf_text",
                "description": split,
            },
            {
                "id": "m2",
                "unit_code_norm": "Qt",
                "description_source": "gis",
                "description": "Sand.",
            },
        ]
    )
    rows = [
        _row("Qa", "Silt, sand and gravel."),
        _row("Qt", "Sand."),
        _row("Qm", "Mu\x00ck."),
    ]
    assert V.write_rows(conn, "ds-1", rows) == {
        "written": 2,
        "kept_other_source": 1,
        "replaced_kerning_split": 1,
    }
    sql, params = conn.calls[0]
    assert sql.startswith("DELETE FROM map_unit")
    assert params == {"id": "ds-1", "ex": "vgs_legend"}
    assert ("DELETE FROM map_unit WHERE id = :id", {"id": "m1"}) in conn.calls
    inserts = [p for sql, p in conn.calls if sql.startswith("INSERT INTO map_unit")]
    assert [(p["norm"], p["src"], p["descr"]) for p in inserts] == [
        ("Qa", "pdf_ocr", "Silt, sand and gravel."),
        ("Qm", "pdf_ocr", "Muck."),
    ]
    assert json.loads(inserts[0]["loc"])["extractor"] == "vgs_legend"


# --- MGS plates (#19): shade labels, touching boxes, GIS names --------------


def _fill(h, w, rgb):
    import numpy as np

    a = np.zeros((h, w, 3), dtype=np.uint8)
    a[:] = rgb
    return a


def test_shade_label_is_read_as_ink():
    # Stearns: the label is a darker shade of the box's fill, no black ink.
    a = _fill(40, 80, (200, 180, 120))
    a[12:28, 19:25] = (170, 150, 100)  # a stroke's soft edge
    a[12:28, 20:24] = (150, 130, 80)  # and its core
    assert V.shade_label(a)
    b = V.binarise(a)
    assert b[20, 22] == 0 and b[5, 5] == 255
    # Vermont: black ink on the fill takes the usual path.
    a[12:28, 20:24] = (20, 20, 20)
    assert not V.shade_label(a)


def _touching_sheet(path):
    """A legend column of five 55 x 28 boxes; the 3rd and 4th touch with no
    seam (blue on pink, Stearns ``m`` on ``p``)."""
    doc = pymupdf.open()
    page = doc.new_page(width=1500, height=1100)
    ys = [100, 160, 220, 248, 310]
    fills = [
        (1, 1, 0.5),
        (0.6, 0.4, 0),
        (0.3, 0.5, 0.9),
        (0.95, 0.7, 0.8),
        (0.4, 0.8, 0.4),
    ]
    for y, f in zip(ys, fills):
        page.draw_rect(pymupdf.Rect(1050, y, 1105, y + 28), fill=f, color=None)
    doc.save(path)


def test_find_boxes_splits_touching_boxes(tmp_path):
    p = tmp_path / "sheet.pdf"
    _touching_sheet(p)
    with pymupdf.open(p) as doc:
        cols = V.box_columns(V.find_boxes(doc[0], 0))
    assert len(cols) == 1 and len(cols[0]) == 5
    assert [round(b.y0 / 10) for b in cols[0]] == [10, 16, 22, 25, 31]


def test_box_columns_follow_a_skewed_scan():
    # Stearns's left edge drifts about a point per box.
    boxes = [
        V.Box(0, (1050 + k, 100 + 40 * k, 1105 + k, 120 + 40 * k)) for k in range(10)
    ]
    cols = V.box_columns(boxes)
    assert len(cols) == 1 and len(cols[0]) == 10


def test_split_name_em_dash():
    assert V.split_name("Outwash deposits—Sand, gravelly sand.") == (
        "Outwash deposits",
        "Sand, gravelly sand.",
    )


@pytest.mark.parametrize(
    "gis, word, hit",
    [
        ("sed.", "sediment", True),  # cut short, with a full stop
        ("cmplx", "complex", True),  # vowels dropped
        ("till", "tillite", True),
        ("moine", "moraine", False),  # a consonant dropped
        ("des", "description", False),  # three letters, no stop
        ("des", "des", True),
    ],
)
def test_word_hit(gis, word, hit):
    assert V._word_hit(gis, word) is hit


def test_name_similarity():
    # Ramsey: the name's extra words count against ts.
    tms = V.name_similarity(
        "Till w stream-mod. surface", "Till with stream-modified surface", None
    )
    ts = V.name_similarity(
        "Till - Superior Lobe", "Till with stream-modified surface", None
    )
    assert tms > 0.9 and ts < 0.3
    # The heading supplies the lobe.
    assert V.name_similarity(
        "Till - Superior Lobe", "Till", "Deposits Associated with the Superior Lobe"
    ) == pytest.approx(1.0)
    # Words the legend never prints count half (Rice: no "Des Moines").
    legend = {"outwash", "collapsed", "till"}
    assert V.name_similarity(
        "outwash; Des Moines", "OUTWASH", None, legend
    ) == pytest.approx(2 / 3)


def test_gis_name_settles_a_misread_label():
    # Rice: the stagnant-ice box reads "dic" and "dt"; it is dtc.
    codes = CodeSet({c: None for c in ["dt", "dtc", "dlc"]})
    names = {
        "dt": "Des Moines till",
        "dtc": "stagnant-ice deposits",
        "dlc": "glacial lake sediment",
    }
    entries = [
        _entry(["dic", "dt", "ae"], "STAGNANT-ICE DEPOSITS"),
        _entry(["ge", "a", "ae"], "GLACIAL LAKE SEDIMENT"),  # shade label unread
        _entry(["2", "t", "f"], "TILL AND MODIFIED TILL"),
    ]
    V.assign_codes(entries, codes, names)
    assert [(e.code, e.how) for e in entries] == [
        ("dtc", "gis_name"),
        ("dlc", "gis_name"),
        (None, ""),
    ]


def test_gis_names_match_round_by_round():
    # Stearns: two "Till" boxes; once st has its labelled box, the other
    # "Till" can only be wt.
    codes = CodeSet({"st": None, "wt": None})
    names = {"st": "till; Superior", "wt": "till; Winnipeg"}
    heading = "DEPOSITS ASSOCIATED WITH THE SUPERIOR LOBE"
    x, y = _entry(["st"], "Till"), _entry(["-", "a"], "Till")
    x.heading = y.heading = heading
    V.assign_codes([x, y], codes, names)
    assert (x.code, y.code, y.how) == ("st", "wt", "gis_name")


def test_label_of_another_code_beats_a_name():
    codes = CodeSet({"st": None, "tsg": None})
    names = {"st": "till; Superior", "tsg": "sandy lake sediment"}
    e = _entry(["tsg"], "Till")
    V.assign_codes([e], codes, names)
    assert (e.code, e.how) == ("tsg", "box_label")


@pytest.mark.parametrize(
    "line, head",
    [
        (
            "DEPOSITS OF WINNIPEG PROVENANCE (Fig. 1)—Northwest",
            "DEPOSITS OF WINNIPEG PROVENANCE",
        ),
        ("EARLY PROTEROZOIC AND ARCHEAN ROCKS", "EARLY PROTEROZOIC AND ARCHEAN ROCKS"),
        ("GLACIAL LAKE SEDIMENT—Silt and clay", None),  # a unit's name
        ("STAGNANT-ICE DEPOSITS—Loam", None),
        ("OUTWASH", None),  # one word
        ("Till over Rainy lobe deposits", None),
    ],
)
def test_caps_head(line, head):
    assert V._caps_head(line) == head


@pytest.mark.parametrize(
    "text, ok",
    [
        ("Deposits Associated with the Superior Lobe", True),
        ("LATE WISCONSINAN DEPOSITS", True),
        ("Stearns County at 1:200,000", False),  # the title block
        ("sediment in the vicinity", False),
    ],
)
def test_title_case(text, ok):
    assert V._title_case(text) is ok


def test_build_entries_hanging_indent_and_section_heading():
    # Stearns column 2: entries set "Name—text" with a hanging indent; an
    # outdented capitals heading ends one and heads the next; a box edge
    # read as "|" far right is not a heading.
    col = [V.Box(0, (100, 100, 150, 120)), V.Box(0, (100, 170, 150, 190))]
    lines = [
        L("Till over Rainy lobe deposits—Chiefly loam", 160, 102, 400, 112),
        L("textured till over dense sandy till.", 175, 114, 400, 124),
        L("|", 600, 116, 603, 126),
        L("Mapped along stream-cut slopes.", 175, 126, 400, 136),
        L("DEPOSITS ASSOCIATED WITH THE SUPERIOR LOBE", 150, 140, 400, 150),
        L("(Superior provenance; Fig. 1)—Northeast source", 160, 152, 400, 162),
        L("Lake sand—Silty, very fine sand", 160, 172, 400, 182),
        L("with interbeds of silt.", 175, 184, 400, 194),
    ]
    a, b = V.build_entries(
        col, [["drt"], ["sl"]], lines, heading="POSTGLACIAL DEPOSITS"
    )
    assert a.name == "Till over Rainy lobe deposits"
    assert a.description.endswith("stream-cut slopes.")
    assert a.heading == "POSTGLACIAL DEPOSITS"  # from the column before
    assert (b.name, b.heading) == (
        "Lake sand",
        "DEPOSITS ASSOCIATED WITH THE SUPERIOR LOBE",
    )


def test_pattern_variants_share_the_box():
    # RHA-2: the thd box is half patterned; the pattern marks thd-c.
    codes = CodeSet({c: None for c in ["thd", "thd-c", "tv"]})
    names = {
        "thd": "supraglacial till",
        "thd-c": "collapsed supraglacial till",
        "tv": "till",
    }
    e = _entry([], "Supraglacial till")
    e.code, e.description = (
        "thd",
        "Hummocky till. Pattern indicates areas where stagnant ice caused collapse.",
    )
    V.pattern_variants([e], codes, names)
    assert e.also == ["thd-c"]
    # Without a sentence about the pattern, no variant.
    e.also, e.description = [], "Hummocky till; collapsed in places."
    V.pattern_variants([e], codes, names)
    assert e.also == []


def test_legend_fit_tells_another_plates_legend():
    names = {"a": "alluvium", "sc": "till, sand & gravel; Superior"}
    ours = [
        _entry(["a"], "Alluvium"),
        _entry([], "Complex of till and sand and gravel"),
    ]
    ours[0].code, ours[1].code = "a", "sc"
    assert V.legend_fit(ours, names) > V.LEGEND_FIT
    # Stearns's buried-till plate: labels read "a" and "se", no unit names.
    other = [_entry(["a"]), _entry(["se"])]
    other[0].code, other[1].code = "a", "sc"
    assert V.legend_fit(other, names) == 0
    assert V.legend_fit([_entry(["x"])], names) is None


def test_build_entries_row_in_two_pieces_is_one_line():
    # Londonderry: Tesseract reads the bold "Alluvium -" apart from the rest
    # of its line; that is not a hanging indent.
    col = [V.Box(0, (100, 100, 150, 130)), V.Box(0, (100, 160, 150, 190))]
    lines = [
        L("Alluvium -", 170, 102, 230, 112),
        L("stream flood plains; fine sand, silt", 236, 102, 420, 114),
        L("of river channel, bar, and bank areas.", 170, 118, 420, 130),
        L("Outwash -", 170, 162, 225, 172),
        L("glacial melt water deposits", 231, 162, 420, 174),
        L("typically greater than 5 meters thick.", 170, 178, 420, 190),
    ]
    a, b = V.build_entries(col, [["Hal"], ["Qow"]], lines)
    assert [ln.text for ln in a.lines] == [ln.text for ln in lines[:3]]
    assert [ln.text for ln in b.lines] == [ln.text for ln in lines[3:]]


def test_build_entries_first_line_right_of_the_next_is_not_cut():
    # Brookfield: "Hld Modern Delta: ..." read without its code starts right
    # of its second line; the entry still starts there.
    col = [V.Box(0, (100, 100, 150, 130)), V.Box(0, (100, 160, 150, 190))]
    lines = [
        L(
            "Modern Delta: Well-sorted sand and gravel deposited at the mouth of a",
            180,
            101,
            500,
            111,
        ),
        L("tributary stream. Includes topset and foreset beds.", 161, 113, 480, 123),
        L("Pfb Glacial Flood Bars: Boulder and cobble gravel.", 161, 162, 480, 172),
    ]
    a, _ = V.build_entries(col, [["Hld"], ["Pfb"]], lines)
    assert a.name == "Modern Delta"
    assert a.description.startswith("Well-sorted sand")


def test_box_columns_keep_going_past_one_narrow_box():
    # Rutland: Qtt's box is 11% narrower than the rest of its column.
    widths = [53.3, 53.3, 53.3, 47.5, 53.3, 56.2]
    boxes = [
        V.Box(0, (1332, 300 + 60 * k, 1332 + w, 329 + 60 * k))
        for k, w in enumerate(widths)
    ]
    cols = V.box_columns(boxes)
    assert len(cols) == 1 and len(cols[0]) == 6


def _plate_row(code, description, conf, source="pdf_ocr"):
    return UnitRow(
        code, code, "Name", None, description, 1, [0, 0, 1, 1], conf, "x", True, source
    )


def test_merge_plates_main_plate_keeps_its_codes():
    # Ramsey: a two-box plate reads another "Stream sediment" labelled sh,
    # more confidently than the surficial plate's own sh.
    other = [
        _plate_row("sh", "Sand and gravel of Labradorean origin.", 0.75),
        _plate_row("x", "Only on this plate.", 0.7),
    ]
    main = [
        _plate_row("sh", "Sand and gravel with fine sediment.", 0.6),
        _plate_row("tg", "Till.", 0.7),
        _plate_row("cs", "Coarse sand and gravel.", 0.7),
        _plate_row("ss", "", 0.7),
    ]
    rows = {r.unit_code_norm: r for r in V.merge_plates([other, main])}
    assert rows["sh"].description == "Sand and gravel with fine sediment."
    assert rows["x"].description == "Only on this plate."  # filled from the other
    assert set(rows) == {"sh", "x", "tg", "cs", "ss"}


def test_merge_plates_described_row_fills_an_empty_one():
    main = [_plate_row("a", "A.", 0.7), _plate_row("b", "", 0.7)]
    other = [_plate_row("b", "B.", 0.5)]
    rows = {r.unit_code_norm: r for r in V.merge_plates([main, other])}
    assert rows["b"].description == "B."


def test_keep_llm_rows_only_missing_codes_and_confident():
    found = [
        _plate_row("tsg", "Till beneath stream sediment.", 0.45, "llm_extracted"),
        _plate_row("tlg", "Tall beneath jas;mpehiias:: 20 fl", 0.36, "llm_extracted"),
        _plate_row("tg", "Till; described by the legend already.", 0.5),
        _plate_row("b", "", 0.5, "llm_extracted"),
    ]
    keep, dropped = V.keep_llm_rows(found, {"tsg", "tlg", "b"})
    assert [r.unit_code_norm for r in keep] == ["tsg"]
    assert dropped == ["tlg"]


def test_write_rows_keeps_llm_source():
    conn = _Conn([])
    r = _row("tsg", "Till beneath stream sediment.")
    r.description_source = "llm_extracted"
    V.write_rows(conn, "ds-1", [r, _row("tg", "Till.")])
    inserts = [p for sql, p in conn.calls if sql.startswith("INSERT INTO map_unit")]
    assert [(p["norm"], p["src"]) for p in inserts] == [
        ("tsg", "llm_extracted"),
        ("tg", "pdf_ocr"),
    ]


def test_named_fills_gis_names_without_touching_the_codes():
    codes = CodeSet({"tsg": None, "tg": "Till"})
    named = V._named(codes, {"tsg": "Till under stream sediment", "tg": "other"})
    assert named.name("tsg") == "Till under stream sediment"
    assert named.name("tg") == "Till"
    assert codes.name("tsg") is None
