"""Utah Geological Survey layouts for the PDF DMU extractor (#16, #6).

UGS map sheets and booklets label units in ways the extractor read as one
unknown code, or not at all:

- age symbols drawn from two Helvetica/Arial characters: the Cambrian bar as
  a hyphen ('C-dh', 'O-Cn', 'OC-n' for Cdh, OCn), the Pennsylvanian IP as a
  P with an l over it ('PlMowc', 'lPMu' for IPMowc, IPMu);
- one label for several units: ranges ("Qat2-7", "Qat2-Qat5"), lists ("Qae,
  Qaeo"; "Qlay," stacked over "Qlao" in one box) and stacked box labels
  read as one word ("QlgpQlgbp");
- a booklet's margin label whose subscripts reach into the head row below;
- a sheet whose box column and text layout each read units the other misses.
"""

import pymupdf
import pytest

from descriptions import extract_pdf_dmu as X

BODY = (
    "Moderately to well-sorted sand, silt, and pebble to boulder gravel that "
    "forms level to gently sloping surfaces above the present floodplains"
)

UGS = X.CodeSet(
    {
        "Cdh": "Dome Limestone",
        "OCn": "Notch Peak Formation",
        "pCb": None,
        "IPMowc": "Oquirrh Group, West Canyon Limestone",
        "IPMu": None,
        "PIPw": "Weber Sandstone",
        "Qat2": "Stream-terrace deposits",
        "Qat3": "Stream-terrace deposits",
        "Qat4": "Stream-terrace deposits",
        "Qat5": "Stream-terrace deposits",
        "Qae": "Mixed alluvial and eolian deposits",
        "Qaeo": "Older mixed alluvial and eolian",
        "Qlgp": "Lacustrine gravel",
        "Qlgbp": "Lacustrine gravel",
        "Qlay": None,
        "Qlao": None,
        "Qal1": "Stream alluvium",
    }
)


def _sheet(tmp_path, draw, width=1200, height=900):
    doc = pymupdf.open()
    page = doc.new_page(width=width, height=height)
    draw(page)
    out = tmp_path / "sheet.pdf"
    doc.save(out)
    return out


@pytest.mark.parametrize(
    "printed,code",
    [
        ("C-dh", "Cdh"),
        ("O-Cn", "OCn"),
        ("OC-n", "OCn"),
        ("pC-b", "pCb"),
        ("PlMowc", "IPMowc"),
        ("lPMu", "IPMu"),
        ("PlPw", "PIPw"),
    ],
)
def test_text_font_age_glyphs_resolve(printed, code):
    assert UGS.resolve(printed, None) == (code, "text_glyph", 0.95)


def test_text_font_age_glyphs_need_a_feature_code():
    # Only a fallback: a hyphenated label that is no feature code stays unresolved.
    assert UGS.resolve("C-xx", None)[0] is None
    assert UGS.resolve("Plq", None)[0] is None


@pytest.mark.parametrize(
    "label,codes,method",
    [
        ("Qat2-5", ["Qat2", "Qat3", "Qat4", "Qat5"], "range"),
        ("Qat2-Qat5", ["Qat2", "Qat3", "Qat4", "Qat5"], "range"),
        ("Qat2-7", ["Qat2", "Qat3", "Qat4", "Qat5"], "range"),  # Qat6, Qat7 not mapped
        ("Qae, Qaeo", ["Qae", "Qaeo"], "list"),
        ("Qlay,Qlao", ["Qlay", "Qlao"], "list"),
        ("QlgpQlgbp", ["Qlgp", "Qlgbp"], "stacked"),
        ("O-Cn2O-Cn", None, None),  # OCn2 isn't a feature code: no partial split
    ],
)
def test_expand_multi_unit_labels(label, codes, method):
    got = UGS.expand(label)
    if codes is None:
        assert got == []
    else:
        assert [c for c, _, _ in got] == codes
        assert {m for _, m, _ in got} == {method}


@pytest.mark.parametrize(
    "label", ["Qal1", "sand, silt", "Qat9-12", "Qae, Qxx", "Qal1Qzz"]
)
def test_expand_rejects_single_and_unknown(label):
    assert UGS.expand(label) == []


def test_box_label_keeps_stacked_lists():
    assert X._box_label("Qlay, Qlao") == "Qlay,Qlao"
    assert X._box_label("Qat2-7") == "Qat2-7"
    assert X._box_label("sand and gravel of the lake") is None


def _booklet(page):
    """M-251-style booklet: codes in the left margin, subscripted (so the
    label's line box overlaps the bold head below), lists and ranges."""
    y = 80
    page.insert_text((91, y), "DESCRIPTION OF MAP UNITS", fontsize=12, fontname="hebo")
    y += 30
    for label, name, sub in [
        ("Qal", "Stream alluvium (upper Holocene)", "1"),
        ("Qat", "Alluvial-terrace deposits (Holocene to lower Pleistocene)", "2-Qat5"),
        (
            "Qae, Qaeo",
            "Mixed alluvial and eolian deposits (Holocene to middle Pleistocene)",
            None,
        ),
    ]:
        page.insert_text((55, y), label, fontsize=10, fontname="helv")
        if sub:
            # Subscripts set 3 pt low, 6.3 pt: the label line reaches into the head.
            w = pymupdf.get_text_length(label, fontname="helv", fontsize=10)
            if sub == "2-Qat5":
                page.insert_text((55 + w, y + 3), "2", fontsize=6.3, fontname="helv")
                w2 = pymupdf.get_text_length("2", fontname="helv", fontsize=6.3)
                page.insert_text((55 + w + w2, y), "-Qat", fontsize=10, fontname="helv")
                w3 = pymupdf.get_text_length("-Qat", fontname="helv", fontsize=10)
                page.insert_text(
                    (55 + w + w2 + w3, y + 3), "5", fontsize=6.3, fontname="helv"
                )
            else:
                page.insert_text((55 + w, y + 3), sub, fontsize=6.3, fontname="helv")
        page.insert_text(
            (91, y + 12),
            name.split(" (")[0] + " (" + name.split(" (")[1] + " - ",
            fontsize=10,
            fontname="hebo",
        )
        for i, ln in enumerate([BODY[:70], BODY[70:]], 1):
            page.insert_text((91, y + 12 + 12 * i), ln, fontsize=10, fontname="helv")
        y += 70


def test_booklet_margin_ranges_and_lists(tmp_path):
    rows, rep = X.extract_file(
        _sheet(tmp_path, _booklet, 612, 792), UGS, allow_ocr=False
    )
    got = {r.unit_code_norm: r for r in rows}
    assert {"Qal1", "Qat2", "Qat3", "Qat4", "Qat5", "Qae", "Qaeo"} <= set(got)
    assert got["Qat3"].name.startswith("Alluvial-terrace deposits")
    assert got["Qat3"].match_method.endswith("/range")
    assert got["Qat3"].description == got["Qat5"].description
    assert got["Qaeo"].match_method.endswith("/list")
    assert got["Qae"].description.startswith("Moderately")


def _box(page, x, y, lines, w=36, h=24, size=7):
    page.draw_rect(
        pymupdf.Rect(x, y, x + w, y + h), color=(0, 0, 0), fill=(1, 1, 0.6), width=0.5
    )
    for i, t in enumerate(lines):
        tw = pymupdf.get_text_length(t, fontname="helv", fontsize=size)
        page.insert_text(
            (x + (w - tw) / 2, y + 9 + i * 8), t, fontsize=size, fontname="helv"
        )


def _explanation(page):
    """M-208-style explanation: a box column beside "Name − text" entries,
    with Cambrian labels, a range, a stacked list and stacked labels."""
    y = 100
    for lines, name in [
        (["C-dh"], "Dome Limestone (Middle Cambrian)"),
        (["O-Cn"], "Notch Peak Formation (Lower Ordovician and Upper Cambrian)"),
        (["Qat2-5"], "Stream-terrace deposits (Holocene to Pleistocene)"),
        (["Qlay,", "Qlao"], "Lacustrine and alluvial deposits (Holocene)"),
        (["Qlgp", "Qlgbp"], "Lacustrine gravel and sand (Upper Pleistocene)"),
    ]:
        _box(page, 900, y, lines)
        page.insert_text((950, y + 9), name + " - ", fontsize=8, fontname="helv")
        page.insert_text((960, y + 19), BODY[:60], fontsize=8, fontname="helv")
        page.insert_text((960, y + 29), BODY[60:], fontsize=8, fontname="helv")
        y += 60


def test_box_legend_glyphs_ranges_and_stacked_labels(tmp_path):
    rows, rep = X.extract_file(_sheet(tmp_path, _explanation), UGS, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert {
        "Cdh",
        "OCn",
        "Qat2",
        "Qat3",
        "Qat4",
        "Qat5",
        "Qlay",
        "Qlao",
        "Qlgp",
        "Qlgbp",
    } <= set(got)
    assert got["Cdh"].description.startswith("Dome Limestone")
    assert got["Qlao"].description == got["Qlay"].description
    assert got["Qat4"].match_method == "box/range"
    assert got["Qlgbp"].match_method == "box/stacked"
    assert all("Moderately to well-sorted" in r.description for r in got.values())
    assert rep["legend_labels_without_entry"] == []


def test_merge_passes_adds_what_the_winner_lacks():
    def row(code, desc, conf=0.9, verified=True):
        return X.UnitRow(
            code, code, None, None, desc, 1, [0, 0, 1, 1], conf, "x", verified
        )

    win = [row("Pp", "Park City Formation."), row("Qlf", "")]
    other = [
        row("Pp", "Other text."),
        row("Qlf", "Fine-grained lacustrine deposits."),
        row("Cdh", "Dome Limestone.", 0.8),
        row("Cdh", "Dome, better.", 0.9),
        row("Tsr", "Unverified.", verified=False),
    ]
    merged = {r.unit_code_norm: r.description for r in X._merge_passes(win, other)}
    assert merged == {
        "Pp": "Park City Formation.",
        "Qlf": "Fine-grained lacustrine deposits.",
        "Cdh": "Dome, better.",
    }


MEMBERS = X.CodeSet(
    {
        "Qms": "Landslide deposits",
        "Qms(Jn)": "Landslide deposits (Navajo)",
        "Qms(Jn,TRcu)": None,
        "Tm(Ta)": None,
        "Tm(Tbh)": None,
        "Qal": None,
    }
)


def test_members_expand_from_a_parent_the_gis_does_not_map():
    got = MEMBERS.expand("Tm")
    assert [(c, m) for c, m, _ in got] == [("Tm(Ta)", "family"), ("Tm(Tbh)", "family")]
    assert MEMBERS.expand("Qms") == []  # Qms is a feature code itself


def test_members_inherit_their_parents_description():
    def row(code, desc):
        return X.UnitRow(
            code,
            code,
            "Landslide deposits",
            None,
            desc,
            3,
            [0, 0, 1, 1],
            0.9,
            "baseline/exact",
            True,
        )

    rows = X._inherit_members(
        [row("Qms", "Unsorted debris."), row("Qal", "Sand.")], MEMBERS
    )
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qms", "Qal", "Qms(Jn)", "Qms(Jn,TRcu)"}
    assert got["Qms(Jn)"].description == "Unsorted debris."
    assert got["Qms(Jn)"].match_method == "baseline/exact/member"
    assert got["Qms(Jn)"].extraction_confidence == round(0.9 * 0.85, 2)
    # A member described on its own keeps its own text.
    rows = X._inherit_members(
        [row("Qms", "Unsorted debris."), row("Qms(Jn)", "Navajo blocks.")], MEMBERS
    )
    assert {r.unit_code_norm: r.description for r in rows}[
        "Qms(Jn)"
    ] == "Navajo blocks."


SHARED = X.CodeSet({"Qa": None, "Qa1": None, "Qa2": None, "Kmjl": None, "Qal": None})


@pytest.mark.parametrize(
    "label,codes",
    [
        ("Qa, Qa1, Qa2, Qa3", ["Qa", "Qa1", "Qa2"]),  # Qa3 is on another quadrangle
        ("Kmj, Kmju, Kmjl", ["Kmjl"]),
        ("Qal, Sand", None),  # not a sibling: no list
        ("Qal, Tg", None),
    ],
)
def test_expand_lists_shared_by_several_quadrangles(label, codes):
    got = [c for c, _, _ in SHARED.expand(label)]
    assert got == (codes or [])


GLEN = X.CodeSet(
    {
        "Jn": "Navajo Sandstone",
        "Jnl": None,
        "Qat2": None,
        "Qat3": None,
        "Qat4": None,
        "Qae": None,
        "Jk": None,
    }
)


def _bold_head(page, x, y, head, rest, size=10):
    page.insert_text((x, y), head, fontsize=size, fontname="hebo")
    w = pymupdf.get_text_length(head, fontname="hebo", fontsize=size)
    page.insert_text((x + w, y), rest, fontsize=size, fontname="helv")


def _ofr443(page):
    """OFR-443-style booklet: bold heads that open with the code(s), a table
    in the DMU whose column header reads "References", and a line of prose
    that starts with "references cited"."""
    page.insert_text(
        (241, 60), "Description of Map Units", fontsize=12, fontname="hebo"
    )
    y = 90
    heads = [
        (
            "Qat2 to Qat4   Alluvial river terrace deposits (age discussed below) - ",
            True,
        ),
        ("Qae   Alluvial and eolian deposits (Holocene) - ", True),
    ]
    for head, _ in heads:
        _bold_head(page, 72, y, head, BODY[:30])
        page.insert_text((72, y + 12), BODY[30:], fontsize=10, fontname="helv")
        y += 40
    # Table header row inside the DMU.
    for x, cell in [
        (72, "Incision rate"),
        (176, "Time interval"),
        (271, "Location"),
        (404, "References"),
    ]:
        page.insert_text((x, y), cell, fontsize=10, fontname="hebo")
    page.insert_text(
        (72, y + 14),
        "0.79 feet    3 million years    Glenwood Springs",
        fontsize=10,
        fontname="helv",
    )
    y += 40
    page.insert_text(
        (72, y),
        "references cited therein; see also the discussion above.",
        fontsize=10,
        fontname="helv",
    )
    y += 30
    for head in [
        "Jn, Jnl  Navajo Sandstone; limestone beds in Navajo Sandstone (Lower Jurassic) - ",
        "Jk   Kayenta Formation (Lower Jurassic) - ",
    ]:
        _bold_head(page, 72, y, head, BODY[:30])
        page.insert_text((72, y + 12), BODY[30:], fontsize=10, fontname="helv")
        y += 40
    page.insert_text((250, y + 20), "References", fontsize=12, fontname="hebo")
    page.insert_text(
        (72, y + 40),
        "Jn Smith, 1999, Navajo Sandstone of the region: Bulletin 12.",
        fontsize=10,
        fontname="helv",
    )


def _two_pages(tmp_path, draw):
    doc = pymupdf.open()
    doc.new_page(width=612, height=792).insert_text((72, 72), "Cover", fontsize=12)
    draw(doc.new_page(width=612, height=792))
    out = tmp_path / "booklet.pdf"
    doc.save(out)
    return out


def test_booklet_heads_naming_several_units(tmp_path):
    rows, rep = X.extract_file(_two_pages(tmp_path, _ofr443), GLEN, allow_ocr=False)
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == {"Qat2", "Qat3", "Qat4", "Qae", "Jn", "Jnl", "Jk"}
    assert got["Qat3"].match_method == "baseline/range"
    assert got["Jnl"].match_method == "baseline/list"
    assert got["Jnl"].name.startswith("Navajo Sandstone; limestone beds")
    # The table header and "references cited therein" don't end the DMU;
    # the References heading does.
    assert got["Jk"].description.startswith("Moderately")


@pytest.mark.parametrize(
    "text,ends",
    [
        ("References", True),
        ("REFERENCES CITED", True),
        ("Selected References", True),
        ("references cited therein; see also", False),
        ("References cited in the text of this report and its appendices", False),
    ],
)
def test_end_heading(text, ends):
    r = X.Row(0, 0, text, (72, 100, 300, 112), 12, True, True)
    assert X._end_heading(r, [r]) is ends


def test_table_header_is_no_end_heading():
    def cell(x, t):
        return X.Row(0, 0, t, (x, 382, x + 70, 394), 12, True, True)

    cells = [
        cell(72, "Incision rate"),
        cell(176, "Time interval"),
        cell(271, "Location"),
        cell(404, "References"),
    ]
    assert X._end_heading(cells[-1], cells) is False


def test_fill_names_from_the_unit_table():
    codes = X.CodeSet({"Qa": None, "Jk": "Kayenta", "Qes": None})
    codes.fill_names(
        {
            "Qa": ("Alluvium", "Holocene"),
            "Jk": ("Kayenta Formation", None),
            "Qes": (None, "Holocene"),
        }
    )
    assert codes.name("Qa") == "Alluvium"
    assert codes.name("Jk") == "Kayenta"  # the GIS name stands
    assert codes.name("Qes") is None
    assert codes.by_name("Alluvium", set()) == "Qa"


TWO_COLS = X.CodeSet(
    {"Qaf3": None, "Qafo": None, "Qal1": None, "IPobp": None, "Mmc": None, "Mgb": None}
)


def _fill(text, x0, x1, size=8):
    """The longest word-prefix of ``text`` that fits between x0 and x1."""
    words, out = text.split(), ""
    for w in words:
        t = f"{out} {w}".strip()
        if x0 + pymupdf.get_text_length(t, fontname="helv", fontsize=size) > x1:
            break
        out = t
    return out


def _two_box_columns(page):
    """M-208-style explanation: surficial boxes at the left margin with text
    running up to the bedrock boxes, whose text is set right of them."""
    for i, (code, text) in enumerate(
        [
            ("Qal1", "Stream deposits (Holocene)"),
            ("Qaf3", "Level 3 alluvial-fan deposits (Upper Pleistocene)"),
            ("Qafo", "Older alluvial-fan deposits (Upper Pleistocene)"),
        ]
    ):
        y = 100 + 70 * i
        _box(page, 20, y, [code], w=28, h=14)
        page.insert_text(
            (55, y + 9),
            _fill(text + " - " + BODY, 55, 455),
            fontsize=8,
            fontname="helv",
        )
        for k in range(1, 4):
            page.insert_text(
                (65, y + 9 + 10 * k),
                _fill(BODY + " " + BODY, 65, 455),
                fontsize=8,
                fontname="helv",
            )
    for i, (code, text) in enumerate(
        [
            ("PlObp", "Butterfield Peaks Formation (Middle Pennsylvanian)"),
            ("Mmc", "Manning Canyon Shale (Upper Mississippian)"),
            ("Mgb", "Great Blue Limestone (Upper Mississippian)"),
        ]
    ):
        y = 100 + 70 * i
        _box(page, 477, y, [code.replace("PlObp", "Plobp")], w=28, h=14)
        page.insert_text(
            (513, y + 9),
            text + " - Interbedded limestone and sandstone,",
            fontsize=8,
            fontname="helv",
        )
        for k in range(1, 4):
            page.insert_text(
                (523, y + 9 + 10 * k),
                "thin to thick bedded, cliff forming, fossiliferous",
                fontsize=8,
                fontname="helv",
            )


def test_box_column_leaves_the_left_columns_text_alone(tmp_path):
    doc = pymupdf.open(_sheet(tmp_path, _two_box_columns))
    rows = X.read_rows(doc, X.GEOAGE_GLYPHS)
    box_rows, boxes = X.extract_box_legend(doc, rows, TWO_COLS, allow_ocr=False)
    got = {
        r.unit_code_norm: f"{r.name or ''} {r.description}".strip() for r in box_rows
    }
    assert got["IPobp"].startswith("Butterfield Peaks Formation")
    assert got["Mmc"].startswith("Manning Canyon Shale")
    assert got["Qaf3"].startswith("Level 3 alluvial-fan")
    # The bedrock boxes don't take the surficial units' text on their left.
    assert all("Moderately" not in got[c] for c in ("IPobp", "Mmc", "Mgb"))


def _hanging_indent(page):
    """M-180-style column: a box, then "NAME (AGE) - text" at the box's
    right edge with the entry's other lines indented 36 pt."""
    for i, (code, head) in enumerate(
        [
            ("Tu", "UINTA FORMATION (EOCENE) - Light-gray mudstone and"),
            ("Tg", "GREEN RIVER FORMATION (EOCENE) - Soft to moderately"),
            ("Kf", "FRONTIER SANDSTONE (UPPER CRETACEOUS) - Upper part"),
        ]
    ):
        y = 100 + 60 * i
        _box(page, 862, y, [code], w=36, h=24)
        page.insert_text((902, y + 8), head, fontsize=8, fontname="helv")
        for k, line in enumerate(
            [
                "resistant, light-brown sandstone with interbeds of gray",
                "shale; forms ledges and slopes; 40-120 m thick.",
            ],
            1,
        ):
            page.insert_text((938, y + 8 + 12 * k), line, fontsize=8, fontname="helv")


def test_box_column_hanging_indent(tmp_path):
    doc = pymupdf.open(_sheet(tmp_path, _hanging_indent))
    rows = X.read_rows(doc, X.GEOAGE_GLYPHS)
    box_rows, _ = X.extract_box_legend(
        doc, rows, X.CodeSet({"Tu": None, "Tg": None, "Kf": None}), allow_ocr=False
    )
    got = {r.unit_code_norm: r.description for r in box_rows}
    assert set(got) == {"Tu", "Tg", "Kf"}
    assert all(d.endswith("40-120 m thick.") for d in got.values()), got


def test_score_prefers_the_document_that_describes_more():
    def row(code, desc):
        return X.UnitRow(
            code, code, None, None, desc, 1, [0, 0, 1, 1], 0.95, "box/exact", True
        )

    sheet = [row(c, "Sandstone.") for c in "ABCDE"] + [
        row("F", "")
    ]  # 6 rows, 5 described
    booklet = [row(c, "Sandstone.") for c in "ABCDEF"]  # 6 rows, 6 described
    assert X._score({"matched": 6}, booklet) > X._score({"matched": 6}, sheet)
    # Archetype C (no "matched" in the report): units with a description.
    assert X._score(
        {},
        [
            X.UnitRow(
                "Qa", "Qa", None, None, "Sand.", 1, [0, 0, 1, 1], 0.8, "box", False
            )
        ],
    ) == (1, 0)


def test_contents_line_does_not_open_the_dmu(tmp_path):
    """M-242-style booklet: the contents lists "DESCRIPTION OF MAP UNITS"
    with dot leaders before the report's long prose; the real DMU heading
    comes after the References and runs to the end."""
    doc = pymupdf.open()
    toc = doc.new_page(width=612, height=792)
    toc.insert_text((72, 80), "CONTENTS", fontsize=12, fontname="hebo")
    toc.insert_text((72, 110), "DESCRIPTION OF MAP UNITS" + "." * 40 + "4", fontsize=10)
    toc.insert_text((72, 125), "STRATIGRAPHY" + "." * 50 + "2", fontsize=10)
    report = doc.new_page(width=612, height=792)
    for i in range(14):  # prose paragraphs that segment into many "entries"
        y = 80 + 48 * i
        report.insert_text(
            (72, y),
            f"Basin {i} history - The basin subsided during the Miocene as",
            fontsize=10,
            fontname="helv",
        )
        report.insert_text(
            (72, y + 12),
            "faults on its margins grew and coarse fans prograded into it.",
            fontsize=10,
            fontname="helv",
        )
    report.insert_text((72, 760), "REFERENCES", fontsize=12, fontname="hebo")
    dmu = doc.new_page(width=612, height=792)
    dmu.insert_text((72, 60), "DESCRIPTION OF MAP UNITS", fontsize=12, fontname="hebo")
    for i, (code, name) in enumerate(
        [
            ("Qafy", "Younger fan alluvium (Holocene)"),
            ("Jk", "Kayenta Formation (Lower Jurassic)"),
        ]
    ):
        y = 100 + 50 * i
        dmu.insert_text((36, y), code, fontsize=10, fontname="helv")
        _bold_head(dmu, 72, y, name + " - ", BODY[:30])
        dmu.insert_text((72, y + 12), BODY[30:], fontsize=10, fontname="helv")
    out = tmp_path / "booklet.pdf"
    doc.save(out)
    rows, rep = X.extract_file(
        out, X.CodeSet({"Qafy": None, "Jk": None}), allow_ocr=False
    )
    assert {r.unit_code_norm for r in rows if r.description} == {"Qafy", "Jk"}


# --- Members named under their formation's head (Kanab 30'x60', MP-08-2DM) ---

KANAB = X.CodeSet(
    {
        "Tcw": "Claron Formation, white member",
        "Tcp": "Claron Formation, pink member",
        "Ksu": "Straight Cliffs Formation, upper part (Drip Tank and John Henry Mbrs)",
        "Ksl": "Straight Cliffs Formation, lower part (Smokey Hollow Mbr)",
        "Jpt": "Page Sandstone, Thousand Pockets Tongue",
        "JTRmo": "Moenave Formation",
        "TRcu": "Chinle Formation, upper part (Owl Rock, Petrified Rock Mbrs)",
        "TRcl": "Lower member (Shinarump Member and locally part of Monitor Butte)",
        "TRm": "Moenkopi Formation, undivided",
        "TRmu": "Moenkopi Formation, upper red member",
        "Kdcm": "Dakota and Cedar Mountain Formations, undivided",
        "Jn": "Navajo Sandstone",
    }
)


@pytest.mark.parametrize(
    "name,parent,code",
    [
        ("White member", "Claron Formation (Eocene to Paleocene)", "Tcw"),
        ("Lower unit", "Straight Cliffs Formation", "Ksl"),
        ("Upper unit", "Straight Cliffs Formation", "Ksu"),
        ("Thousand Pockets Tongue", "Page Sandstone", "Jpt"),
        ("Upper members (Church Rock, Owl Rock Members)", "Chinle Formation", "TRcu"),
        # "Lower member" alone is the Chinle's, under the Chinle or not.
        ("Lower member (Shinarump Conglomerate Member)", "Chinle Formation", "TRcl"),
        ("Upper red member", "Moenkopi Formation", "TRmu"),
        # No such member in the GIS, and the parent alone is not the member.
        ("Middle red member", "Moenkopi Formation", None),
        ("Lamb Point Tongue", "Navajo Sandstone", None),
    ],
)
def test_by_name_under_a_parent_head(name, parent, code):
    assert KANAB.by_name(name, set(), parent) == code


def test_by_name_alone_does_not_cross_formations():
    # Without the parent, "Lower unit" reads as the Chinle's "Lower member".
    assert KANAB.by_name("Lower unit", set()) == "TRcl"
    assert KANAB.by_name("Lower unit", set(), "Straight Cliffs Formation") == "Ksl"
    assert KANAB.by_name("Lower unit", {"Ksl"}, "Straight Cliffs Formation") is None


def _unit_descriptions(page):
    """UnitDescriptions.pdf: no codes, bold names, members indented under a
    formation head that has no text, heads whose bracket closes a row down."""
    y = 60
    page.insert_text((219, y), "DESCRIPTION OF MAP UNITS", fontsize=12, fontname="hebo")

    def head(x, text, rest=None):
        nonlocal y
        y += 18
        if rest is None:
            page.insert_text((x, y), text, fontsize=10, fontname="hebo")
        else:
            _bold_head(page, x, y, text + " - ", rest)

    def body(x=83, n=2):
        nonlocal y
        for i in range(n):
            y += 12
            page.insert_text((x, y), BODY[i * 60 : i * 60 + 60], fontsize=10)

    head(72, "CRETACEOUS ROCKS")
    head(72, "Claron Formation (Eocene to Paleocene)")
    head(81, "White member", "White to light-gray limestone and")
    body()
    head(81, "Pink member", "Pink, orange, and pale gray limestone")
    body()
    head(72, "Straight Cliffs Formation (Upper Cretaceous)")
    head(81, "Upper unit", "Interbedded yellow-gray sandstone and")
    body()
    head(81, "Lower unit", "Yellow-gray and orange-gray sandstone")
    body()
    # The bold name stops at its comma.
    y += 18
    _bold_head(
        page,
        72,
        y,
        "Dakota and Cedar Mountain Formations",
        ", undivided (Upper Cretaceous) - Yellowish-brown sandstone",
    )
    body()
    head(72, "JURASSIC ROCKS")
    head(72, "Page Sandstone (Middle Jurassic)")
    head(72, "Thousand Pockets Tongue", "Yellow, white, or brown sandstone")
    body()
    head(
        72,
        "Moenave Formation and Springdale Sandstone Member of Kayenta Formation (Lower",
    )
    y += 12
    page.insert_text(
        (83, y),
        "Jurassic to Upper Triassic) - Generally red-orange to brown sandstone,",
        fontsize=10,
    )
    body()
    head(72, "TRIASSIC ROCKS")
    head(72, "Chinle Formation (Upper Triassic) (cross section only)")
    head(
        81, "Upper members (Church Rock, Owl Rock, Petrified Forest, and Monitor Butte"
    )
    y += 12
    _bold_head(
        page, 90, y, "Members) - ", "Picturesque, varicolored and banded mudstone,"
    )
    body(90)
    head(
        81,
        "Lower member (Shinarump Conglomerate Member and locally part of Monitor Butte",
    )
    y += 12
    _bold_head(
        page, 90, y, "Member) - ", "Gray, yellow-gray, and gray-orange sandstone,"
    )
    body(90)
    head(
        72,
        "Moenkopi Formation (Lower Triassic)",
        "Entire formation on cross section and",
    )
    body()
    head(81, "Upper red member", "Dark-brown to dark-red sandstone in thin")
    body()


def test_members_pair_under_their_formation_head(tmp_path):
    rows, rep = X.extract_file(
        _sheet(tmp_path, _unit_descriptions, 612, 792), KANAB, allow_ocr=False
    )
    got = {r.unit_code_norm: r for r in rows}
    assert set(got) == set(KANAB.by_norm) - {"Jn"}
    assert got["Tcw"].description.startswith("White to light-gray")
    assert got["Tcw"].name == "Claron Formation, White member"
    assert got["Tcw"].match_method == "name/parent"
    assert got["Ksl"].description.startswith("Yellow-gray and orange-gray")
    assert got["Ksu"].description.startswith("Interbedded")
    assert got["Jpt"].description.startswith("Yellow, white, or brown")
    # Brackets that close on the next row keep the head and its text together.
    assert got["TRcu"].description.startswith("Picturesque")
    assert got["TRcl"].description.startswith("Gray, yellow-gray")
    assert "Generally red-orange" in got["JTRmo"].description
    # The head over its members is the formation undivided.
    assert "Entire formation" in got["TRm"].description
    assert got["TRmu"].description.startswith("Dark-brown")
    assert got["Kdcm"].name == "Dakota and Cedar Mountain Formations, undivided"
    assert "Yellowish-brown" in got["Kdcm"].description


def test_by_name_under_a_parent_needs_most_of_the_name():
    # A citation under a head: most of its words aren't the GIS name's.
    cited = "Doelling, H.H., 1972, Navajo Sandstone of central Utah coal fields"
    assert KANAB.by_name(cited, set(), "Selected references") is None
    # A head naming two members still pairs the one the GIS maps.
    two = "Upper red member and Timpoweap Member"
    assert KANAB.by_name(two, set(), "Moenkopi Formation") == "TRmu"


PRICE = X.CodeSet({"Tw": "Wasatch Formation", "Tc": "Colton Formation"})


def _price_sheet(page):
    """A Wasatch entry, then a citation indented under a references head that
    names the Wasatch Plateau (UGS Price 30'x60', M-198DM)."""
    y = 60
    page.insert_text((72, y), "TERTIARY ROCKS", fontsize=10, fontname="hebo")
    y += 18
    _bold_head(
        page,
        72,
        y,
        "Wasatch Formation (Eocene to Paleocene?)",
        " - Variegated mudstone",
    )
    for i in range(2):
        y += 12
        page.insert_text((83, y), BODY[i * 60 : i * 60 + 60], fontsize=10)
    y += 18
    _bold_head(
        page, 72, y, "Colton Formation (Eocene)", " - Dark-reddish-brown mudstone"
    )
    y += 12
    page.insert_text((83, y), BODY[:60], fontsize=10)
    y += 18
    page.insert_text((72, y), "Selected references", fontsize=10, fontname="hebo")
    y += 18
    _bold_head(
        page,
        81,
        y,
        "Doelling, H.H., 1972, Central Utah coal fields, Wasatch Plateau",
        " - Utah Geological and Mineral Survey Monograph 3",
    )
    y += 12
    page.insert_text((90, y), BODY[:60], fontsize=10)


def test_a_citation_under_a_head_does_not_take_a_formation(tmp_path):
    rows, _ = X.extract_file(
        _sheet(tmp_path, _price_sheet, 612, 792), PRICE, allow_ocr=False
    )
    got = {r.unit_code_norm: r for r in rows}
    assert got["Tw"].description.startswith("Variegated mudstone")
    assert got["Tw"].match_method == "name"
    assert got["Tc"].description.startswith("Dark-reddish-brown")


COPPERTON = X.CodeSet(
    {
        "Qldb": "Deltaic deposits related to the Bonneville (transgressive) phase",
        "Qlgbp": "Lacustrine gravel and sand of the Bonneville lake cycle, undivided",
        "Qlgb": "Lacustrine gravel and sand",
    }
)


def _label(raw):
    return X.Anchor(1, raw, X.normalize_code(raw), (40, 100, 60, 110), 9, True)


def test_a_shared_box_takes_the_entry_run_on_under_its_name():
    """Two entries read as one paragraph beside two boxes (UGS Copperton
    M-219DM): the second box's unit is named at a sentence start."""
    desc = (
        "(upper Pleistocene) – Pebble and cobble gravel; commonly associated"
        " with gravel barrier beaches (Qlgb); about 40 feet (12 m) thick."
        " Lacustrine gravel and sand of the Bonneville lake cycle, undivided"
        " (upper Pleistocene) – Pebble to cobble gravel and pebbly sand."
    )
    box = _label("Qlgbp")
    rest, runin = X._runin_entries(desc, [box], COPPERTON)
    assert rest.endswith("about 40 feet (12 m) thick.")
    code, name, text = runin[id(box)]
    assert code == "Qlgbp"
    assert name.startswith("Lacustrine gravel and sand of the Bonneville")
    assert text == "(upper Pleistocene) – Pebble to cobble gravel and pebbly sand."


def test_a_shared_box_named_mid_sentence_still_shares():
    # Only a name opening a sentence heads an entry of its own.
    desc = (
        "Gravel interbedded with lacustrine gravel and sand of the Bonneville"
        " lake cycle, undivided (Qlgbp), at the range front."
    )
    box = _label("Qlgbp")
    assert X._runin_entries(desc, [box], COPPERTON) == (desc, {})


COPPERTON_MINE = X.CodeSet(
    {
        "Qal": "Undifferentiated alluvial deposits",
        "Tvb": "Latite breccia with interbedded tuff, sand, and gravel",
        "Tvlb": "Latite breccia",
        "Tvlp": "Latite",
        "Tvhl": "Hornblende latite porphyryl",
        "Tva": "Andesite",
        "Tc": "Conglomerate",
        "Pfp": "Freeman Peak Formation",
        "Pcp": "Curry Peak Formation",
        "IPbmc": "Clipper member of Bingham Mine Formation",
    }
)


def test_a_names_only_list_is_no_description():
    """A names-only legend with its codes taken off as labels, read as
    Qal's text (UGS Copperton M-219DM)."""
    listed = (
        "Undifferentiated sills and dikes Latite breccia with interbedded"
        " tuff, sand, and gravel Latite breccia Latite Hornblende latite"
        " porphyry Andesite Conglomerate Freeman Peak Formation Curry Peak"
        " Formation Bingham Mine Formation, Clipper member"
    )
    assert X._names_list(listed, COPPERTON_MINE)


@pytest.mark.parametrize(
    "text",
    [
        # A sentence that names units is text.
        "Latite breccia, andesite, and conglomerate; overlies the Freeman"
        " Peak and Curry Peak Formations.",
        # Unpunctuated prose with a few names in it.
        "Gray latite breccia and andesite flows with lenses of conglomerate"
        " deposited on an eroded surface of the Curry Peak Formation",
    ],
)
def test_text_naming_units_is_still_a_description(text):
    assert not X._names_list(text, COPPERTON_MINE)


SLC = X.CodeSet(
    {
        "Tw": "Wasatch Formation",
        "Qtg": "Terrace gravels",
        "Qtg1": "Terrace gravels 1",
        "Qtg2": "Terrace gravels 2",
        "Qtg4": "Terrace gravels 4",
        "Yb": "Big Cottonwood Formation",
        "Ybq": "Quartzite of Big Cottonwood Formation",
        "Ybs": "Shale and siltstone of Big Cottonwood Formation",
        "Ybx": "Unmentioned of Big Cottonwood Formation",
    }
)


@pytest.mark.parametrize(
    "name",
    [
        "Park City East quadrangle, Summit and Wasatch Counties, Utah",
        "Geologic map of the Wasatch Front",
        "Stratigraphy of the Wasatch hinterland, northeastern Utah",
    ],
)
def test_a_reference_title_names_no_unit(name):
    """A reference split at its colon reads as a head (UGS M-190DM)."""
    assert SLC.by_name(name, set()) is None


def test_a_name_with_a_quadrangle_in_brackets_still_pairs():
    assert SLC.by_name("Wasatch Formation (from Park City quadrangle)", set()) == "Tw"


def test_a_citation_is_no_description():
    assert X._CITATION_RE.match(
        "U.S. Geological Survey Geologic Quadrangle Map GQ-852, scale 1:24,000."
    )
    assert X._CITATION_RE.match(
        "North Dakota Geological Survey Miscellaneous Series 52"
    )
    assert not X._CITATION_RE.match(
        "Gray sandstone; mapped by the U.S. Geological Survey in 1970."
    )


def _row(code, desc, conf=0.9):
    return X.UnitRow(code, code, None, None, desc, 1, [0, 0, 1, 1], conf, "name", True)


def test_children_named_in_their_parents_text_take_it():
    """UGS M-190DM: numbered terrace levels and lettered lithologies."""
    terraces = (
        "Pebble and cobble gravel. In valleys that have more than one terrace"
        " level, terraces are numbered Qtg1, Qtg2, Qtg3, and Otg4 from lowest"
        " to highest"
    )
    cottonwood = (
        "White, green, and gray quartzite (q) interbedded with shale and"
        " siltstone (s) that are grayish red"
    )
    report = {}
    rows = X._with_named_children(
        [_row("Qtg", terraces), _row("Yb", cottonwood), _row("Qtg2", "Own text.")],
        report,
        SLC,
    )
    got = {r.unit_code_norm: r for r in rows}
    assert got["Qtg1"].description == terraces
    assert got["Qtg1"].extraction_confidence < 0.7
    assert got["Qtg2"].description == "Own text."  # its own entry stands
    assert "Qtg4" not in got  # OCR read it as "Otg4": not named
    assert got["Ybq"].description == cottonwood
    assert got["Ybs"].description == cottonwood
    assert "Ybx" not in got
    assert report["named_children"] == ["Qtg1", "Ybq", "Ybs"]


def test_a_named_child_gives_way_to_its_own_entry_elsewhere():
    """A child with only its parent's text doesn't block the child's own
    entry in another document."""
    child = _row("Qtg1", "Gravel; terraces are numbered Qtg1, Qtg2.", conf=0.47)
    child.match_method = "name/named_child"
    plate = [_row("Qtg", "Gravel; terraces are numbered Qtg1, Qtg2."), child]
    report = {"expected": 3, "matched": 2, "missing": ["Qtg2"], "coverage": 0.667}
    booklet = [
        _row("Qtg1", "Lowest terrace: sandy pebble gravel."),
        _row("Qtg2", "Second terrace: cobble gravel."),
        _row("Qtg", "Terrace gravels, undivided."),
    ]
    rows, extras = X.fill_from_documents(plate, report, [({"id": "b"}, None, booklet)])
    assert [r.unit_code_norm for r in rows] == ["Qtg"]
    got = {r.unit_code_norm: r.description for r in extras[0][2]}
    assert got == {
        "Qtg1": "Lowest terrace: sandy pebble gravel.",
        "Qtg2": "Second terrace: cobble gravel.",
    }


def test_members_inherit_a_parent_the_llm_described():
    """M-190DM's Tkb is described only by the LLM pass, which runs after
    the rules' member inheritance: its blocks inherit afterwards."""
    codes = X.CodeSet({"Tkb": "Lahar", "Tkb(n)": "Nugget blocks", "Tkb(ag)": "Gartra"})
    lahar = _row(
        "Tkb",
        "Light-gray lahar. Large exotic blocks mapped separately: (n) - Nugget"
        " Sandstone, (ag) - Gartra Member",
    )
    lahar.description_source = "llm_extracted"
    report = {"expected": 3, "matched": 1, "missing": ["Tkb(ag)", "Tkb(n)"]}
    rows = X._with_named_children([lahar], report, codes)
    got = {r.unit_code_norm: r for r in rows}
    assert got["Tkb(n)"].description == lahar.description
    assert got["Tkb(ag)"].description_source == "llm_extracted"
    assert (report["matched"], report["missing"]) == (3, [])
    assert "named_children" not in report
