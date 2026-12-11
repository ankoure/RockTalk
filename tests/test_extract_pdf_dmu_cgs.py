"""Colorado GS layouts in extract_pdf_dmu.py (#20).

The 2001-2019 open-file zips carry codes in the GIS and the descriptions in
PDFs: a booklet (2001-03), "Authors Notes" or "Unit Descriptions", and the
Plate 1 sheet. Synthetic pages reproduce what the real ones do: age glyphs
typed in the aaaGeology and FGDCGeoAge fonts, a bold head whose age wraps,
labels in two margin columns, and words split by PyMuPDF's gap-based spaces.
"""

import json

import pymupdf

from descriptions import extract_pdf_dmu as X
from units.unit_codes import (
    AAA_GEOLOGY_FONT_MAP,
    CGS_CODE_GLYPHS,
    CGS_GEOAGE_GLYPHS,
    font_glyph_map,
)

BODY = (
    "Includes hyperconcentrated-flow, debris-flow, alluvial, and sheetwash "
    "deposits in fans and on the floors of tributary valleys; clasts are "
    "mostly angular to subround sandstone."
)
CGS = "Colorado Geological Survey"


def _row(code, text="Gray sandstone and shale.", conf=0.9, verified=True, name="Unit"):
    return X.UnitRow(
        code, code, name, None, text, 1, [0, 0, 1, 1], conf, "left/exact", verified
    )


# --- glyphs ---------------------------------------------------------------


def test_publisher_glyphs():
    code, pdf = X.publisher_glyphs(CGS)
    assert code == CGS_CODE_GLYPHS and pdf == CGS_GEOAGE_GLYPHS
    code["$"] = "x"  # a copy: the tables are not the caller's to change
    assert CGS_CODE_GLYPHS["$"] == "Pe"
    assert X.publisher_glyphs("U.S. Geological Survey") == ({}, {})
    assert X.publisher_glyphs(None) == ({}, {})


def test_aaageology_font_map():
    assert font_glyph_map("aaaGeology") is AAA_GEOLOGY_FONT_MAP
    assert font_glyph_map("ABCDEF+aaaGeology") is AAA_GEOLOGY_FONT_MAP
    span = {"text": "P&mm", "font": "aaaGeology"}
    assert X._span_text(span, X.GEOAGE_GLYPHS) == "PIPmm"
    assert X._span_text({"text": "$g", "font": "aaaGeology"}, {}) == "Peg"
    # The same keys in a text font are punctuation.
    assert X._span_text({"text": "$g", "font": "ArialMT"}, X.GEOAGE_GLYPHS) == "$g"


def test_geoage_colon_is_paleogene_only_with_the_cgs_override():
    span = {"text": ":wm", "font": "FGDCGeoAge"}
    assert X._span_text(span, X.GEOAGE_GLYPHS) == "Phwm"
    assert X._span_text(span, {**X.GEOAGE_GLYPHS, **CGS_GEOAGE_GLYPHS}) == "Pewm"


def test_codeset_resolves_cgs_glyph_codes():
    """The GIS types the key of whichever font labelled the map; the plate
    prints the symbol, read as its age prefix."""
    codes = X.CodeSet(
        {c: None for c in ("$g", ":w", "&me", "P&m", "P*mm", "PeKoc", "Qal")},
        CGS_CODE_GLYPHS,
    )
    assert codes.resolve("Peg", None)[:2] == ("$g", "glyph")
    assert codes.resolve("Pew", None)[:2] == (":w", "glyph")
    assert codes.resolve("IPme", None)[:2] == ("&me", "glyph")
    assert codes.resolve("PIPm", None)[:2] == ("P&m", "glyph")
    assert codes.resolve("PIPmm", None)[:2] == ("P*mm", "glyph")
    assert codes.resolve("PeKoc", None)[:2] == ("PeKoc", "exact")
    assert X._is_code_like("Peg", codes) == "Peg"
    # Without the publisher's glyphs the printed code names no feature code.
    assert X.CodeSet({"$g": None}).resolve("Peg", None)[0] is None


def test_run_dataset_passes_the_publisher_glyphs(tmp_path, monkeypatch):
    from contextlib import nullcontext

    plate = tmp_path / "plate.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.save(plate)
    ref = {"id": "f1", "storage_key": "k/Plate 1.pdf", "url": "u/Plate 1.pdf"}
    seen = {}

    def codes_from(conn, s3, bucket, did, work, glyphs=None):
        seen["code_glyphs"] = glyphs
        return X.CodeSet({"$g": None}, glyphs)

    def extract(path, codes, **kw):
        seen["glyph_map"] = kw.get("glyph_map")
        return [], {"description_source": "pdf_text"}

    monkeypatch.setattr(X, "_sibling_refs", lambda conn, did: [ref])
    monkeypatch.setattr(X, "_dataset_publisher", lambda conn, did: CGS)
    monkeypatch.setattr(X, "_codes_from_dataset", codes_from)
    monkeypatch.setattr(X, "_reference_units", lambda conn, did: {})
    monkeypatch.setattr(X.s3_cache, "download_file", lambda s3, b, key, dest: plate)
    monkeypatch.setattr(X, "extract_file", extract)
    monkeypatch.setattr(X, "needs_ocr", lambda path: False)

    class Engine:
        def connect(self):
            return nullcontext()

    X.run_dataset(
        "d1",
        review_csv=tmp_path / "review.csv",
        allow_ocr=False,
        dry_run=True,
        conn_info=(Engine(), None, "bucket"),
    )
    assert seen == {"code_glyphs": CGS_CODE_GLYPHS, "glyph_map": CGS_GEOAGE_GLYPHS}


# --- layouts --------------------------------------------------------------


def _booklet(tmp_path, draw):
    doc = pymupdf.open()
    draw(doc.new_page(width=612, height=792))
    out = tmp_path / "booklet.pdf"
    doc.save(out)
    return out


def _wrapped_entry(page, x, y, line1, line2, body, labels=()):
    """A booklet entry: a bold name, wrapped onto a second bold line when
    ``line2`` is given, a dash, the text after it, and labels in the margin.
    ``y`` is the baseline of the name's first line."""
    last = line2 or line1
    if line2:
        page.insert_text((x, y), line1, fontsize=10, fontname="hebo")
        y += 12
    page.insert_text((x, y), last + " - ", fontsize=10, fontname="hebo")
    w = pymupdf.get_text_length(last + " - ", fontname="hebo", fontsize=10)
    words = body.split()
    page.insert_text((x + w, y), " ".join(words[:2]), fontsize=10, fontname="helv")
    line, k = "", 1
    for wd in words[2:]:
        if len(line) + len(wd) > 44:
            page.insert_text((x, y + 12 * k), line, fontsize=10, fontname="helv")
            line, k = "", k + 1
        line += wd + " "
    page.insert_text((x, y + 12 * k), line, fontsize=10, fontname="helv")
    for text, lx, ly in labels:
        page.insert_text((lx, ly), text, fontsize=9, fontname="helv")


def test_bold_head_whose_age_wraps(tmp_path):
    """OF-02-01 Hermosa booklet: "**Younger fan deposits (Holocene and
    latest**" / "**Pleistocene)—**Includes ...", its label between the two
    lines. The head used to start at the second line, and the label found
    no entry."""

    def draw(page):
        _wrapped_entry(
            page,
            93,
            172,
            "Younger fan deposits (Holocene and latest",
            "Pleistocene)",
            BODY,
            labels=[("Qfy", 58, 177)],
        )
        _wrapped_entry(
            page,
            93,
            320,
            "Morainal deposits (late and late middle?",
            "Pleistocene)",
            BODY.replace("Includes", "Heterogeneous"),
            labels=[("Qm", 60, 325)],
        )

    codes = X.CodeSet({"Qfy": None, "Qm": None, "Qal": None})
    rows, report = X.extract_file(_booklet(tmp_path, draw), codes, allow_ocr=False)
    by = {r.unit_code_norm: r for r in rows}
    assert set(by) == {"Qfy", "Qm"}
    assert by["Qfy"].name == "Younger fan deposits (Holocene and latest Pleistocene)"
    assert by["Qfy"].description.startswith("Includes hyperconcentrated-flow")
    assert by["Qm"].description.startswith("Heterogeneous")
    assert report["missing"] == ["Qal"]


def test_second_label_column_shares_the_entry(tmp_path):
    """OF-03-15 Taylor Ranch booklet: "Qa2r" over "Qa2" in one column and
    "Qa2b" over "Qa2a" in the next, all beside "Alluvial unit two"."""

    def draw(page):
        _wrapped_entry(
            page,
            93,
            333,
            "Alluvial unit two (late Pleistocene)",
            "",
            BODY,
            labels=[
                ("Qa2r", 39, 337),
                ("Qa2", 40, 360),
                ("Qa2b", 65, 339),
                ("Qa2a", 65, 362),
            ],
        )

    codes = X.CodeSet({c: None for c in ("Qa2", "Qa2r", "Qa2a", "Qa2b")})
    rows, _ = X.extract_file(_booklet(tmp_path, draw), codes, allow_ocr=False)
    assert {r.unit_code_norm for r in rows} == {"Qa2", "Qa2r", "Qa2a", "Qa2b"}


# --- words split by gap-based spaces ---------------------------------------


def test_split_word_share():
    plain = "Light gray sandstone and conglomerate of the Maroon Formation".split()
    gapped = (
        "L ight gray sandsto ne and conglom erate of the Ma ro o n Formation".split()
    )
    # Words of four letters or more: Light, gray, sandstone, conglomerate,
    # Maroon, Formation; four of them are in pieces.
    assert X._split_word_share(gapped, plain) == 4 / 6
    assert X._split_word_share(plain, plain) == 0
    # Not the same words in the same order: no verdict.
    assert X._split_word_share("gray Light sandstone".split(), plain) is None
    assert X._split_word_share(["Qal"], ["Qal"]) is None  # nothing to judge by


def test_page_text_flags_by_split_words(monkeypatch):
    """A map sheet's DMU is a small part of its words: the gaps add under
    1.3 times as many, but split one word in six."""
    plain = ("Maroon Formation sandstone " * 40 + "7 12 34 Qal Kd " * 60).split()
    gapped = ("Ma ro o n Formation sandstone " * 40 + "7 12 34 Qal Kd " * 60).split()

    class Page:
        def __init__(self, with_gaps):
            self.with_gaps = with_gaps

        def get_text(self, kind, flags):
            inhibit = flags & pymupdf.TEXT_INHIBIT_SPACES
            return " ".join(plain if inhibit else self.with_gaps)

    assert len(gapped) < 1.3 * len(plain)
    inhibit = pymupdf.TEXTFLAGS_DICT | pymupdf.TEXT_INHIBIT_SPACES
    assert X.page_text_flags(Page(gapped)) == inhibit
    assert X.page_text_flags(Page(plain)) == pymupdf.TEXTFLAGS_DICT
    # Positioned words that dropping the gaps would join: under the share.
    joined = ("BELTRAMICOUNTY " * 10 + "glacial outwash sand gravel " * 40).split()
    apart = ("BELTRAMI COUNTY " * 10 + "glacial outwash sand gravel " * 40).split()
    monkeypatch.setattr(
        Page,
        "get_text",
        lambda self, kind, flags: " ".join(
            joined if flags & pymupdf.TEXT_INHIBIT_SPACES else apart
        ),
    )
    assert X.page_text_flags(Page(None)) == pymupdf.TEXTFLAGS_DICT


# --- one DMU in several documents -------------------------------------------


def test_fill_from_documents():
    plate = [
        _row("Qal"),
        _row("Qg2"),
        _row("Kmp", text="", name="Prairie Canyon Member"),
    ]
    report = {
        "units": 3,
        "with_description": 2,
        "expected": 6,
        "matched": 3,
        "coverage": 0.5,
        "missing": ["Kir", "Kw", "af"],
    }
    booklet = [
        _row("Kmp", "Light- to medium-gray silty to sandy shale."),
        _row("Kir", "Tan to pale orange sandstone."),
        _row("Kw", "Interbedded sandstone, siltstone, and coal."),
        _row("Qal", "The booklet's own text for a unit the plate describes."),
        _row("af", "Fill.", conf=0.68),  # a mention in another entry: not taken
        _row("Zz", "Not checked against the features.", verified=False),
    ]
    b_ref, r_ref = {"id": "zip1"}, {"id": "zip1"}
    readme = [_row("af", "Contains geodatabase and font files.")]
    rows, extras = X.fill_from_documents(
        plate,
        report,
        [(b_ref, "Unit Descriptions.pdf", booklet), (r_ref, "Read_Me.pdf", readme)],
    )
    # The plate's name-only Kmp gives way to the booklet's described one.
    assert [r.unit_code_norm for r in rows] == ["Qal", "Qg2"]
    assert len(extras) == 1 and extras[0][:2] == (b_ref, "Unit Descriptions.pdf")
    assert sorted(r.unit_code_norm for r in extras[0][2]) == ["Kir", "Kmp", "Kw"]
    assert report["also_from"] == [
        {
            "filereference_id": "zip1",
            "member": "Unit Descriptions.pdf",
            "codes": ["Kir", "Kmp", "Kw"],
        }
    ]
    assert (report["matched"], report["missing"], report["coverage"]) == (
        5,
        ["af"],
        0.833,
    )
    assert (report["units"], report["with_description"]) == (6, 5)


def test_fill_from_documents_leaves_a_complete_document_alone():
    plate = [_row("Qal"), _row("Kd")]
    report = {"expected": 2, "matched": 2, "missing": [], "coverage": 1.0}
    rows, extras = X.fill_from_documents(
        plate, dict(report), [({"id": "f"}, None, [_row("Qal")])]
    )
    assert rows == plate and extras == []


def _llm_doc(codes, expected=20):
    rows = [_row(c) for c in codes]
    return rows, {"expected": expected, "matched": len(codes)}


def test_llm_runner_up_takes_the_better_reading():
    """OF-14-10 (#20): the rules rank the plate's name list (7) over OF-96-02
    (6); read by the LLM, OF-96-02 describes more."""
    plate_ref, report_ref = {"id": "zip1"}, {"id": "pdf1"}
    plate_llm = _llm_doc([f"P{i}" for i in range(14)])
    found = [
        ((6, 6), report_ref, None, [_row(f"R{i}") for i in range(6)], "of9602.pdf"),
        ((7, 7), plate_ref, "Plate 1.pdf", [_row(f"P{i}") for i in range(7)], "p1.pdf"),
        ((0, 0), plate_ref, "Read_Me.pdf", [], "readme.pdf"),
    ]
    reads = []

    def read(path):
        reads.append(path)
        return _llm_doc([f"R{i}" for i in range(18)])

    best, found = X.llm_runner_up(
        (plate_ref, "Plate 1.pdf", "p1.pdf", *plate_llm), found, read
    )
    assert reads == ["of9602.pdf"]
    ref, member, local, rows, report = best
    assert (ref, member, local, len(rows)) == (report_ref, None, "of9602.pdf", 18)
    assert report["llm_runner_up"] == {
        "filereference_id": "zip1",
        "member": "Plate 1.pdf",
        "score": [14, 14],
    }
    # Both documents' LLM rows are there for fill_from_documents.
    by_member = {f[2]: f for f in found}
    assert len(by_member[None][3]) == 18 and len(by_member["Plate 1.pdf"][3]) == 14
    assert by_member["Read_Me.pdf"][3] == []


def test_llm_runner_up_keeps_the_best_when_it_reads_more():
    best_ref, other_ref = {"id": "a"}, {"id": "b"}
    found = [
        ((9, 9), best_ref, None, [], "a.pdf"),
        ((5, 5), other_ref, None, [], "b.pdf"),
    ]
    best = (best_ref, None, "a.pdf", *_llm_doc([f"A{i}" for i in range(12)]))
    new, _ = X.llm_runner_up(best, found, lambda p: _llm_doc(["B1", "B2"]))
    assert new[0] is best_ref and new[4]["llm_runner_up"]["filereference_id"] == "b"


def test_llm_runner_up_only_when_needed():
    def read(path):
        raise AssertionError("no second request")

    ref, other = {"id": "a"}, {"id": "b"}
    # The best reaches 90%: one request.
    best = (ref, None, "a.pdf", *_llm_doc([f"A{i}" for i in range(18)]))
    found = [((9, 9), ref, None, [], "a.pdf"), ((5, 5), other, None, [], "b.pdf")]
    assert X.llm_runner_up(best, found, read) == (best, found)
    # No other document is a DMU (a readme matching one or two codes).
    best = (ref, None, "a.pdf", *_llm_doc(["A1"]))
    found = [((9, 9), ref, None, [], "a.pdf"), ((2, 2), other, None, [], "b.pdf")]
    assert X.llm_runner_up(best, found, read) == (best, found)
    # Archetype C: no code list, nothing to measure against.
    best = (ref, None, "a.pdf", [_row("A1")], {"units": 1})
    assert X.llm_runner_up(best, found, read) == (best, found)


def test_write_map_units_adds_without_replacing():
    class Conn:
        def __init__(self):
            self.sql, self.params = [], []

        def execute(self, stmt, params=None):
            self.sql.append(str(stmt))
            self.params.append(params)
            return self

        def scalar(self):
            return "map_unit"

    conn = Conn()
    assert (
        X.write_map_units(conn, "ds", "zip1", [_row("Qal")], member="Plate 1.pdf") == 1
    )
    assert any("DELETE FROM map_unit" in s for s in conn.sql)
    conn = Conn()
    n = X.write_map_units(
        conn, "ds", "zip1", [_row("Kir")], member="Unit Descriptions.pdf", replace=False
    )
    assert n == 1 and not any("DELETE FROM map_unit" in s for s in conn.sql)
    loc = json.loads(conn.params[-1]["loc"])
    assert (loc["member"], conn.params[-1]["norm"]) == ("Unit Descriptions.pdf", "Kir")


# --- the end of an extractor's main: the JSON result and the run log --------


def test_emit_json_to_stdout_or_a_file(tmp_path, capsys):
    import uuid
    from pathlib import Path

    did = uuid.uuid4()
    payload = {"report": {"dataset_id": did, "file": Path("a/b.pdf")}, "units": []}
    want = {"report": {"dataset_id": str(did), "file": "a/b.pdf"}, "units": []}

    X.emit_json(payload)
    printed = capsys.readouterr().out
    assert json.loads(printed) == want
    assert printed.startswith('{\n  "report"')  # indent 2

    out = tmp_path / "result.json"
    X.emit_json(payload, str(out))
    assert json.loads(out.read_text()) == want
    assert out.read_text() + "\n" == printed
    assert capsys.readouterr().out == ""  # the file, not stdout

    X.emit_json({"a": [1]}, indent=1)
    assert capsys.readouterr().out == '{\n "a": [\n  1\n ]\n}\n'


def test_append_run_log_adds_a_line_and_makes_the_folder(tmp_path):
    from pathlib import Path

    log = tmp_path / "logs" / "2026" / "run.jsonl"
    X.append_run_log(log, {"dataset_id": "a", "units": 2, "rows": [{"code": "Qal"}]})
    X.append_run_log(log, {"dataset_id": "b", "file": Path("x.pdf"), "rows": []})
    assert [json.loads(line) for line in log.read_text().splitlines()] == [
        {"dataset_id": "a", "units": 2},  # a dry run's rows stay out of the log
        {"dataset_id": "b", "file": "x.pdf"},
    ]
    assert log.read_text().endswith("\n")


def test_append_run_log_drop_and_no_log(tmp_path):
    log = tmp_path / "run.jsonl"
    X.append_run_log(log, {"rows": [1], "at": "now"}, drop=())
    X.append_run_log(log, {"rows": [1], "at": "now"}, drop=("rows", "at"))
    assert log.read_text() == '{"rows": [1], "at": "now"}\n{}\n'
    X.append_run_log(None, {"units": 1})  # no --run-log: nothing happens
    assert list(tmp_path.iterdir()) == [log]
