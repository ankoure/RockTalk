"""Tests for rocktalk/descriptions/csd_units.py (#29): Nebraska CSD units documents and
map-sheet legends.

Synthetic PDFs reproduce the two CSD layouts: a letter-size units document
(code, then the name at a tab stop) and a map sheet whose legend column
has the code in a box left of each head. The .docx is built here; the
.doc is CSD's own Spoon Butte units file (Word 97, 23 KB).
"""

import csv
import json
import zipfile
from pathlib import Path

import pymupdf
import pytest

from descriptions import csd_units as C

FIXTURES = Path(__file__).parent / "fixtures" / "nebraska"

BODY = (
    "Predominantly late Holocene sedimentation from smaller streams that are "
    "tributary to the Platte or Loup rivers. Contains abandoned oxbow lakes locally."
)


def _wrap(text, width=80):
    lines, line = [], ""
    for w in text.split():
        if len(line) + len(w) > width:
            lines.append(line.rstrip())
            line = ""
        line += w + " "
    return lines + [line.rstrip()]


def _units_pdf(tmp_path) -> Path:
    """A Columbus SW-style units document over two letter pages."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    y = 72

    def put(x, text, *, dy=14, font="helv"):
        nonlocal y
        page.insert_text((x, y), text, fontsize=11, fontname=font)
        y += dy

    def head(code, name, x=72, name_x=108):
        nonlocal y
        page.insert_text((x, y), code, fontsize=11, fontname="helv")
        page.insert_text((name_x, y), name, fontsize=11, fontname="helv")
        y += 28

    put(
        72,
        "Surficial Geology of the Columbus SW 7.5 Minute Quadrangle, Nebraska",
        dy=28,
    )
    put(72, "P. R. Hanson and A. R. Young", dy=28)
    put(72, "Geologic Mapping Units", dy=28)
    head("Qa", "Alluvium (Holocene)")
    put(72, "Silt and clay with local sandy deposits.", dy=28)
    for ln in _wrap(BODY):
        put(72, ln)
    y += 14
    head("Qap1", "Platte River Alluvium, recent braided channel belt (late Holocene)")
    put(72, "Fine to coarse sand with local areas of silt or clay.", dy=28)
    put(108, "Qap1a Deposits have abundant bar and swale topography.", dy=28)
    put(144, "Qap1_FC Flood channel. Channels that are occupied during flooding", dy=14)
    put(160, "events on the Platte River, 2-4 m below the surrounding", dy=14)
    put(160, "Qap1 surface.", dy=28)
    head("Qap2", "Platte River Alluvium (Holocene)")
    put(72, "Fine to coarse sand with local areas of silt or clay.")
    put(72, "Qap1 deposits are more often flooded than these sediments, which lie")
    put(72, "higher on the floodplain.", dy=28)
    head("Ql", "Peoria Loess, late Pleistocene")
    put(72, "Silt to silty clay.", dy=28)
    head("W", "Water")
    head("Qsw", "Slopewash (Late Pleistocene and Holocene)")
    put(72, "Silt and silty clay, locally sandy.")
    # The Qsw entry runs on to the next page.
    page = doc.new_page(width=612, height=792)
    y = 72
    put(72, "Predominantly silt and clay deposits adjacent to the Peoria Loess.", dy=28)
    put(72, "References Cited", dy=28)
    put(72, "Qa  Smith, J., 2001, Not a unit.")
    out = tmp_path / "Columbus_SW_Geologic_Units.pdf"
    doc.save(out)
    return out


def _sheet_entry(page, x, y, code, head, litho, body):
    """Legend entry: box label left of a bold head, italic lithology, body."""
    page.draw_rect(pymupdf.Rect(x - 40, y - 11, x - 8, y + 3), color=(0, 0, 0))
    page.insert_text((x - 36, y), code, fontsize=9, fontname="hebo")
    page.insert_text((x, y), head, fontsize=11, fontname="hebo")
    page.insert_text((x, y + 20), litho, fontsize=11, fontname="heit")
    yy = y + 48
    for ln in _wrap(body, 60):
        page.insert_text((x, yy), ln, fontsize=11, fontname="helv")
        yy += 14
    return yy + 24


def _map_sheet(tmp_path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=2400, height=1400)
    # Map face: labels with no prose next to them.
    for code, x, y in [
        ("Qa", 200, 300),
        ("Ql", 700, 500),
        ("Qap1", 400, 900),
        ("Qsw", 900, 1200),
    ]:
        page.insert_text((x, y), code, fontsize=9, fontname="helv")
    page.insert_text((300, 700), "Platte River", fontsize=12, fontname="helv")
    page.insert_text(
        (1450, 100), "Description of Mapping Units:", fontsize=12, fontname="hebo"
    )
    y = 140
    y = _sheet_entry(
        page,
        1450,
        y,
        "Qa",
        "Alluvium (Holocene).",
        "Silt and clay with local sandy deposits",
        BODY,
    )
    y = _sheet_entry(
        page,
        1450,
        y,
        "Qap1",
        "Platte River Alluvium (late Holocene).",
        "Fine to coarse sand",
        "Largely historic sediments along the present "
        "Platte River. Qap1a deposits have abundant bar and swale topography.",
    )
    # Second legend column.
    y2 = _sheet_entry(
        page,
        1800,
        140,
        "Ql",
        "Peoria Loess, late Pleistocene.",
        "Silt to silty clay",
        "Wind-blown silt that ranges from 3-9 m thick.",
    )
    page.insert_text(
        (1800, y2), "Modern test hole location", fontsize=11, fontname="helv"
    )
    page.insert_text(
        (1800, y2 + 14),
        "Test holes drilled during the 2009 field season.",
        fontsize=11,
        fontname="helv",
    )
    out = tmp_path / "Columbus_Quad.pdf"
    doc.save(out)
    return out


def _docx(tmp_path, paragraphs) -> Path:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def run(text):
        parts = text.split("\t")
        xml = "".join(
            f'<w:t xml:space="preserve">{p}</w:t>'
            + ("<w:tab/>" if i < len(parts) - 1 else "")
            for i, p in enumerate(parts)
        )
        return f"<w:r>{xml}</w:r>"

    body = "".join(f"<w:p>{run(p)}</w:p>" for p in paragraphs)
    xml = f'<?xml version="1.0"?><w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>'
    out = tmp_path / "Emerald_Geologic_Units.docx"
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/document.xml", xml)
    return out


def _by_code(units):
    return {u.unit_code_norm: u for u in units}


# --------------------------------------------------------------------------
# Units documents
# --------------------------------------------------------------------------

COLUMBUS_SW = C.CodeIndex(["Qa", "Qap1a", "Qap1_FC", "Qap2", "Ql", "Qsw", "W", "P"])


def test_units_pdf_archetype_b(tmp_path):
    units, rep = C.extract_file(_units_pdf(tmp_path), COLUMBUS_SW)
    got = _by_code(units)
    assert rep["source"] == "pdf_text"
    assert set(got) == {"Qa", "Qap1", "Qap1a", "Qap1_FC", "Qap2", "Ql", "W", "Qsw"}
    qa = got["Qa"]
    assert (qa.name, qa.age_text) == ("Alluvium", "Holocene")
    assert qa.description.startswith(
        "Silt and clay with local sandy deposits.\nPredominantly late"
    )
    assert (
        qa.match_method == "exact"
        and qa.verified
        and qa.page == 1
        and len(qa.bbox) == 4
    )
    # Qap1 isn't a feature code but heads its sub-units.
    assert got["Qap1"].match_method == "parent" and not got["Qap1"].verified
    assert got["Qap1"].name == "Platte River Alluvium, recent braided channel belt"
    assert got["Qap1a"].name is None
    assert (
        got["Qap1a"].description == "Deposits have abundant bar and swale topography."
    )
    assert got["Qap1_FC"].name == "Flood channel"
    assert got["Qap1_FC"].description.endswith(
        "2-4 m below the surrounding Qap1 surface."
    )
    assert "P" not in got  # the authors' initials
    # "Qap1 deposits are ..." is prose inside Qap2, not a new entry.
    assert "Qap1 deposits are more often flooded" in got["Qap2"].description
    assert (got["Ql"].name, got["Ql"].age_text) == ("Peoria Loess", "late Pleistocene")
    assert got["W"].name == "Water" and got["W"].description is None
    # Runs on across the page break, and stops at References.
    assert got["Qsw"].description.endswith("adjacent to the Peoria Loess.")
    assert "Smith" not in got["Qsw"].description
    assert rep["feature_codes_described"] == 6
    assert rep["feature_codes_missing"] == ["P", "W"]


def test_units_pdf_archetype_c(tmp_path):
    units, rep = C.extract_file(_units_pdf(tmp_path))
    got = _by_code(units)
    assert {"Qa", "Qap1", "Ql", "W", "Qsw"} <= set(got)
    assert all(u.match_method == "unverified" and not u.verified for u in units)
    assert "feature_codes" not in rep


def test_map_sheet_legend(tmp_path):
    codes = C.CodeIndex(["Qa", "Qap1", "Qap1a", "Ql"])
    units, rep = C.extract_file(_map_sheet(tmp_path), codes)
    got = _by_code(units)
    assert set(got) == {"Qa", "Qap1", "Qap1a", "Ql"}
    assert (
        got["Qa"].name == "Alluvium" and got["Qa"].bbox[0] < 1450
    )  # box label included
    assert got["Qa"].description.startswith(
        "Silt and clay with local sandy deposits\nPredominantly"
    )
    # The second column is read after the first, and the test-hole note isn't Ql's.
    assert (
        got["Ql"].description
        == "Silt to silty clay\nWind-blown silt that ranges from 3-9 m thick."
    )
    # Qap1a is only named inside Qap1's text: it takes Qap1's description.
    assert got["Qap1a"].match_method == "child" and got["Qap1a"].parent == "Qap1"
    # Map-face labels never become entries.
    assert rep["units"] == 4


def test_docx(tmp_path):
    path = _docx(
        tmp_path,
        [
            "Qal\t Quaternary alluvium, latest Holocene to historic",
            "Clayey to Silty-Clay overlying sandy locally gravelly sediments",
            "Alluvial deposits of very late Holocene to historic sediments.",
            "Qp/Qall\tLoess Covered Alluvium, late Pleistocene",
            "Silt to silty clay (loess) over sand and silty sand (alluvium)",
            "Qes_d -Eolian dune sand (Late Pleistocene/Holocene)",
            "Fine sand",
            "Artificial Fill",
            "Built up areas, dams, pits and other man-made deposits.",
            "Water",
            "Test Hole Location",
            "References Cited",
            "Mandel, R.D., 2001. Late Quaternary landscape evolution.",
        ],
    )
    codes = C.CodeIndex(["Qal", "Qp/Qall", "Qes_d", "F", "W"])
    units, rep = C.extract_file(path, codes)
    got = _by_code(units)
    assert rep["source"] == "doc_text"
    assert set(got) == {"Qal", "Qp/Qall", "Qes_d", "F", "W"}
    assert (got["Qal"].name, got["Qal"].age_text) == (
        "Quaternary alluvium",
        "latest Holocene to historic",
    )
    assert got["Qal"].paragraphs == [0, 2] and got["Qal"].page is None
    assert got["Qes_d"].name == "Eolian dune sand"
    assert got["F"].match_method == "alias" and got["F"].name == "Artificial Fill"
    assert (
        got["F"].description
        == "Built up areas, dams, pits and other man-made deposits."
    )
    assert got["W"].description is None  # "Test Hole Location" ended it


def test_word97_doc():
    path = FIXTURES / "Spoon_Butte_Geologic_Units.doc"
    text = C.read_doc_text(path)
    assert text.startswith("Qd – Dune sands")
    units, rep = C.extract_file(path, C.CodeIndex(["Qd", "Qe", "Qt", "Tcr", "Tuh"]))
    got = _by_code(units)
    assert got["Qe"].name == "Eolian sand" and got["Qe"].age_text == "Holocene"
    assert got["Qe"].description.startswith("Very fine to medium sand; pale-brown")
    assert got["Qt"].name == "Terrace"
    assert got["Qt"].description.startswith("Consists of 0-15 m of brown")
    assert got["Tcr"].name == "Unknown Tertiary Unit" and got["Tcr"].description is None
    assert got["Tuh"].description.startswith(
        "Anderson Ranch Formation of early Miocene age"
    )
    assert rep["source"] == "doc_text"


def test_image_only_pdf_needs_ocr(tmp_path):
    doc = pymupdf.open()
    doc.new_page(width=2000, height=1400)
    path = tmp_path / "Mead_Quad.pdf"
    doc.save(path)
    units, rep = C.extract_file(path, allow_ocr=False)
    assert units == [] and rep["status"] == "needs_ocr"


# --------------------------------------------------------------------------
# Pieces
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Alluvium (Holocene)", ("Alluvium", "Holocene", "")),
        ("Peoria Loess, late Pleistocene", ("Peoria Loess", "late Pleistocene", "")),
        (
            "Eolian sand (Holocene)- Very fine to medium sand.",
            ("Eolian sand", "Holocene", "Very fine to medium sand."),
        ),
        (
            "Slopewash, small alluvial fans and colluvium, late Pleistocene and Holocene. Mainly silt.",
            (
                "Slopewash, small alluvial fans and colluvium",
                "late Pleistocene and Holocene",
                "Mainly silt.",
            ),
        ),
        (
            "Platte River alluvium, late Pleistocene and Holocene.  5-30 feet of overbank sediment.",
            (
                "Platte River alluvium",
                "late Pleistocene and Holocene",
                "5-30 feet of overbank sediment.",
            ),
        ),
        (
            "Quaternary alluvium --stabilized bars (islands) within the channel (Recent)",
            (
                "Quaternary alluvium --stabilized bars (islands) within the channel",
                "Recent",
                "",
            ),
        ),
        (
            "Wood River terrace alluvium (Late Pleistocene(?) and Holocene).",
            ("Wood River terrace alluvium", "Late Pleistocene(?) and Holocene", ""),
        ),
        ("(Early to Middle Pliestocene?)", (None, "Early to Middle Pliestocene?", "")),
        (
            "Flood channel. Channels that are occupied during floods.",
            ("Flood channel", None, "Channels that are occupied during floods."),
        ),
        (
            "Deposits have abundant bar and swale topography.",
            (None, None, "Deposits have abundant bar and swale topography."),
        ),
        ("Water", ("Water", None, "")),
    ],
)
def test_split_head(text, expected):
    assert C.split_head(text) == expected


@pytest.mark.parametrize(
    "text,codes,code",
    [
        ("Qa\tAlluvium (Holocene)", None, "Qa"),
        ("Qastc1 Younger proximal alluvium of Stevens Creek", ["Qastc1"], "Qastc1"),
        ("Qa-Recent alluvium (Latest Holocene)", ["Qa"], "Qa"),
        ("Qap2Quaternary alluvium--older, distal alluvium", ["Qap2"], "Qap2"),
        ("Qes.     Eolian sand, late Pleistocene.", None, "Qes"),
        ("Tcr - Unknown Tertiary Unit", None, "Tcr"),
        ("Qasc1 is underlain by Holocene alluvium.", ["Qasc1"], None),  # prose
        ("Qap1   Qae1", ["Qap1", "Qae1"], None),  # a figure
        ("The Dakota Formation shows lateral variation", None, None),  # C: no tab/gap
        ("Mid-Pleistocene loess", None, None),
        ("Program\tNational Cooperative Geologic Mapping", None, None),
        ("Platte River", ["Platte River", "Qa"], None),
    ],
)
def test_match_head(text, codes, code):
    h = C.match_head(C.Row(text=text), C.CodeIndex(codes) if codes else None)
    assert (h.code if h else None) == code


def test_code_index_resolve():
    codes = C.CodeIndex(
        ["Qal_p1a", "Qap1_FC", "Pit", "W", "QAL", "Qa/Qafb/Qasg (< 25 feet)"]
    )
    assert codes.resolve("Qap1_FC") == ("Qap1_FC", "exact")
    assert codes.resolve("qal") == ("QAL", "fold")
    assert codes.resolve("Qap1FC") == ("Qap1_FC", "confusable")
    assert codes.resolve("Qafb") == ("Qafb", "exact")  # a component
    assert codes.resolve("Kd") is None
    assert codes.resolve_alias("P") == "Pit"
    assert codes.resolve_alias(None, "Water.") == "W"
    assert codes.is_parent("Qal_pl")  # l for 1
    assert not codes.is_parent("Q")


def test_derived_units():
    codes = C.CodeIndex(
        ["Qap2", "Qap2 (flood channel)", "Qal_p1", "Qal_p1a", "Qal", "Qal1"]
    )
    units = [
        C.Unit(
            "Qap2",
            "Qap2",
            "Platte River alluvium",
            "Holocene",
            "Sand.",
            "exact",
            True,
            0.9,
            1,
            [0, 0, 1, 1],
        ),
        C.Unit(
            "Qal_p1",
            "Qal_p1",
            "Platte alluvium",
            None,
            "Bars. Qal_p1a deposits have abundant bar and swale topography.",
            "exact",
            True,
            0.9,
        ),
        C.Unit("Qal", "Qal", "Alluvium", None, "Silt.", "exact", True, 0.9),
    ]
    got = _by_code(C._derived_units(units, codes))
    assert set(got) == {"Qap2 (flood channel)", "Qal_p1a"}  # never Qal1 from Qal
    fam = got["Qap2 (flood channel)"]
    assert (fam.name, fam.description, fam.parent, fam.match_method) == (
        "Platte River alluvium (flood channel)",
        "Sand.",
        "Qap2",
        "family",
    )
    assert got["Qal_p1a"].match_method == "child" and got["Qal_p1a"].parent == "Qal_p1"


def test_covered_counts_composite_components():
    codes = C.CodeIndex(["Qa/Qafb/Qasg (< 25 feet)", "Qlp/Ql/Qt", "W", "QSW"])
    assert codes.covered({"Qa", "Qsw"}) == {"Qa/Qafb/Qasg (< 25 feet)", "QSW"}


def test_rank_files_and_shared_docs():
    base = (
        "https://snr.unl.edu/csd-esic/download/geologysoils/digitalgeologicmapscleaned/"
    )
    files = [
        {"url": base + "Wann/Wann_Shapefile.zip"},
        {"url": base + "Wann/Wann_Quad.jpg"},
        {"url": base + "Wann/Wann_Geologic_Units.pdf"},
        {"url": base + "Wann/Wann_Supplement.pdf"},
        {"url": base + "Wann/Wann_Geologic_Units.docx"},
    ]
    assert [f["url"].rsplit("/", 1)[1] for f in C.rank_files(files)] == [
        "Wann_Geologic_Units.docx",
        "Wann_Geologic_Units.pdf",
        "Wann_Quad.jpg",
    ]
    assert C.shared_docs_for(files) == [base + "Arlington/Arlington_Geologic_Units.pdf"]
    assert C.shared_docs_for([{"url": base + "Wann_Stk/Wann_Stk_Quad.jpg"}]) == [
        base + "Arlington/Arlington_Geologic_Units.pdf"
    ]
    assert (
        C.shared_docs_for([{"url": base + "Arlington/Arlington_Geologic_Units.pdf"}])
        == []
    )
    assert C.shared_docs_for([{"url": base + "Roca/Roca_Quad.jpg"}]) == []


class _Conn:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((" ".join(str(sql).split()), params))


def test_write_units_replaces_this_extractors_rows():
    conn = _Conn()
    units = [
        C.Unit(
            "Qa",
            "Qa",
            "Alluvium",
            "Holocene",
            "Silt.",
            "exact",
            True,
            0.9,
            2,
            [1, 2, 3, 4],
        ),
        C.Unit(
            "Qal",
            "Qal",
            "Alluvium",
            None,
            "Silt.",
            "exact",
            True,
            0.9,
            paragraphs=[3, 5],
        ),
    ]
    n = C.write_units(conn, "ds-1", "fr-1", units, source="pdf_text", file_format="pdf")
    assert n == 2
    assert conn.calls[0][0].startswith("DELETE FROM map_unit")
    assert conn.calls[0][1] == {"id": "ds-1", "ex": "csd_units"}
    loc = json.loads(conn.calls[1][1]["loc"])
    assert loc == {
        "extractor": "csd_units",
        "filereference_id": "fr-1",
        "format": "pdf",
        "match_method": "exact",
        "verified": True,
        "page": 2,
        "bbox": [1, 2, 3, 4],
    }
    assert json.loads(conn.calls[2][1]["loc"])["paragraphs"] == [3, 5]
    assert conn.calls[1][1]["src"] == "pdf_text" and conn.calls[1][1]["fold"] == "qa"


def test_write_units_drops_nul_bytes():
    # Binary Word .doc text can carry NUL, which PostgreSQL text rejects.
    conn = _Conn()
    unit = C.Unit("Qa", "Qa", "Allu\x00vium", None, "Silt\x00.", "exact", True, 0.9)
    C.write_units(conn, "ds-1", "fr-1", [unit], source="doc_text", file_format="doc")
    ins = conn.calls[1][1]
    assert (ins["name"], ins["descr"], ins["src"]) == ("Alluvium", "Silt.", "doc_text")


def test_review_queue_writes_bbox_and_paragraphs_as_json(tmp_path):
    units = [
        C.Unit("Qa", "Qa", "Alluvium", None, "Silt.", "exact", True, 0.9),
        C.Unit(
            "Qt", "Qt", "Terrace", None, "Sand.", "exact", True, 0.6, 2, [1, 2, 3, 4]
        ),
        C.Unit("Qs", "Qs", "Sand", None, "Sand.", "child", True, 0.65, paragraphs=[3]),
    ]
    queue = tmp_path / "review" / "q.csv"
    context = {"ngmdb_id": 7, "dataset_id": "ds-1", "filereference_id": "fr-1"}
    n = C.write_review_queue(
        units, queue, context=context, json_fields=("bbox", "paragraphs")
    )
    assert n == 2
    with queue.open() as fh:
        recs = list(csv.DictReader(fh))
    assert [(r["unit_code_norm"], r["bbox"], r["paragraphs"]) for r in recs] == [
        ("Qt", "[1, 2, 3, 4]", "null"),
        ("Qs", "null", "[3]"),
    ]
    assert list(recs[0])[:3] == ["ngmdb_id", "dataset_id", "filereference_id"]


def test_repair_ocr_codes():
    def unit(code):
        return C.Unit(code, code, None, None, "Sand.", "unverified", False, 0.6)

    units = [unit(c) for c in ("Qall", "Qapl", "Qap2", "Qapla", "Qal", "Qa1", "Qsl")]
    C._repair_ocr_codes(units)
    assert [u.unit_code_norm for u in units] == [
        "Qal1",
        "Qap1",
        "Qap2",
        "Qap1a",
        "Qal",
        "Qa1",
        "Qsl",
    ]
    assert units[0].unit_code_raw == "Qall"


def test_ocr_single_space_head_needs_name_and_age():
    assert (
        C.match_head(C.Row(text="Qal2 Loup River Alluvium (Holocene)"), None).code
        == "Qal2"
    )
    assert (
        C.match_head(
            C.Row(text="Qal2 surfaces lie 1 to 2 m above the river (Holocene)"), None
        )
        is None
    )


@pytest.mark.parametrize(
    "text,age,rest",
    [
        (
            "Middle Pleistocene(?) to modern Silty to gravely sand",
            "Middle Pleistocene(?) to modern",
            "Silty to gravely sand",
        ),
        (
            "pre-Illinoisan; Middle Pleistocene",
            "pre-Illinoisan; Middle Pleistocene",
            "",
        ),
        (
            "Late Pliocene?-Pleistocene [pre-Illinoian]",
            "Late Pliocene?-Pleistocene [pre-Illinoian]",
            "",
        ),
        ("late Pleistocene and Holocene.", "late Pleistocene and Holocene", ""),
    ],
)
def test_age_prefix(text, age, rest):
    assert C._age_prefix(text) == (age, rest)


def test_head_row_complete():
    assert C._head_row_complete(
        "Quaternary alluvium, Latest Holocene to modern", sheet=False
    )
    assert not C._head_row_complete(
        "Loup River Alluvium, abandoned channel belts (late", sheet=True
    )
    assert C._head_row_complete("Loess Covered Alluvial Terrace", sheet=True)
    assert not C._head_row_complete("Loess Covered Alluvial Terrace", sheet=False)
    assert not C._head_row_complete("Younger proximal alluvium of", sheet=True)


@pytest.mark.parametrize(
    "out,code",
    [
        ("Qapl\n", "Qapl"),
        ("Qp _ al ]", "Qp_al"),
        ("Op Todd |", "Qp_Todd"),
        ("| Qp al |", "Qp_al"),
        ("2 Opal’", None),
        ("", None),
        ("The", None),
    ],
)
def test_label_text(out, code):
    assert C._label_text(out) == code


# --- line breaks at a hyphen (textlines.join_lines, keep_hyphen=True) -------


def _paragraphs(*rows):
    head = C.Head(code="Qal", rest="", resolved=None, method="exact", strong_sep=False)
    return C.Entry(
        head, [C.Row(text=t, new_para=new) for t, new in rows]
    ).text_paragraphs()


def test_paragraphs_keep_a_line_end_hyphen():
    assert _paragraphs(
        ("Silt and fine sand on loess-", True),
        ("covered terraces,\t5-", False),
        ("  ", False),  # an empty row is no line
        ("m thick.", False),
        ("Alluvium -", True),
        ("sand  and gravel of the Platte-", False),
        ("Loup valley", False),
    ) == [
        "Silt and fine sand on loess-covered terraces, 5-m thick.",
        # a dash is not a hyphen; an upper-case continuation is not joined
        "Alluvium - sand and gravel of the Platte- Loup valley",
    ]


def test_a_hyphen_does_not_join_across_a_paragraph_break():
    assert _paragraphs(("coarse-", True), ("grained sand", True)) == [
        "coarse-",
        "grained sand",
    ]
