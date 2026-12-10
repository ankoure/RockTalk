"""Tests for rocktalk/descriptions/kgs_legend.py (KGS legends, #32 / #6).

The KGS sheets are 10-240 MB, so the layouts are rebuilt here: synthetic
PDFs for the text-layer paths, and lists of lines (as the text layer or
Tesseract would give them) for the parsers. Values come from the real
sheets: OFR 2023-31 Cambridge, M-126 Miami, M-127 Lincoln, M-102 Osborne,
Bulletin 66 (Scott) and Bulletin 163 (Franklin) plate 1.
"""

import pymupdf
import pytest

from descriptions import kgs_legend as K
from descriptions.extract_pdf_dmu import CodeSet
from units.unit_codes import normalize_unit_code

OFR = "https://www.kgs.ku.edu/Publications/OFR/2023/KsGS_OFR_2023-31_Cambridge.pdf"


def L(text, x0, y0, x1, y1, **kw):
    return K.Line(text, (x0, y0, x1, y1), **kw)


# --- regions --------------------------------------------------------------


def test_regions_for_listed_sheet_ofr_template_and_unknown():
    assert K.regions_for(
        "https://www.kgs.ku.edu/General/Geology/Scott/gifs/plate1.pdf"
    )[0].ocr
    assert K.regions_for(OFR)[0].layout == "beside"
    assert (
        K.regions_for("https://www.kgs.ku.edu/General/Geology/Scott/Bull66.pdf") is None
    )


# --- codes ----------------------------------------------------------------


@pytest.mark.parametrize(
    "text, ok",
    [
        ("Qal1", True),
        ("Qt", True),
        ("Kgh", True),
        ("QptNal", True),
        ("IPkcz", True),
        ("Loess", False),
        ("Terrace", False),
        ("CENOZOIC", False),
        ("Holocene", False),
        ("Dune sand", False),
        ("Alluvium", False),
    ],
)
def test_code_token_shapes(text, ok):
    assert bool(K.code_token(L(text, 0, 0, 10, 10), None, ocr=False)) is ok


def test_anchor_style_admits_long_lowercase_codes():
    # OFR 2023-31: "Pbsbec" fails the shape test alone but shares the box
    # labels' font and size.
    lines = [
        L("Pb", 0, 0, 10, 14, font="ArialMT", size=14.0),
        L("Pbsbec", 0, 100, 40, 114, font="ArialMT", size=14.0),
        L("Barneston", 60, 0, 120, 12, font="Times-Bold", size=12.0),
    ]
    assert [c for _, c in K.find_anchors(lines, None, ocr=False)] == ["Pb", "Pbsbec"]


def test_ocr_label_needs_a_feature_code():
    codes = CodeSet({"Qal": "Alluvium", "Qsm": "Sanborn and Meade Fms"})
    assert K._ocr_label(L("Qal", 0, 0, 1, 1), codes) == "Qal"
    assert K._ocr_label(L("a Qsm", 0, 0, 1, 1), codes) == "Qsm"
    assert K._ocr_label(L("QaI", 0, 0, 1, 1), codes) == "Qal"  # I/l slip
    assert K._ocr_label(L("Ny", 0, 0, 1, 1), codes) is None  # scan debris
    assert K._ocr_label(L("NSS", 0, 0, 1, 1), codes) is None


def test_dasc_pennsylvanian_byte_normalises_to_ip():
    # DASC Franklin.zip: '\x99dl' is IPdl on Bulletin 163 plate 1.
    assert normalize_unit_code("\x99dl") == "IPdl"
    assert normalize_unit_code("™kcw") == "IPkcw"


def test_statewide_service_pennsylvanian_glyph_normalises_to_ip():
    # KGS statewide_geology FeatureServer (M-118): '¨kc' (U+00A8) is the
    # Kansas City Group, IPkc in the M-118 sheet's legend.
    assert normalize_unit_code("¨kc") == "IPkc"
    assert normalize_unit_code("¨a") == normalize_unit_code("IPa") == "IPa"
    # A letter with a precomposed or combining umlaut is not the glyph.
    assert normalize_unit_code("Qü") == "Qü"


# --- names ----------------------------------------------------------------


def test_name_tokens_expand_kgs_abbreviations():
    assert (
        K.name_tokens("Ogallala Fm")
        == K.name_tokens("Ogallala formation")
        == {"ogallala"}
    )
    assert K.name_tokens("Blue Hill Sh") == {"blue", "hill", "shale"}


def test_match_by_name_survives_ocr_misspelling_and_refuses_ties():
    codes = CodeSet({"To": "Ogallala Fm", "Qss": "Sanborn Fm", "Kp": "Pierre Sh"})
    assert K.match_by_name("Ogalicla formation", codes, set()) == "To"
    assert K.match_by_name("rant Senborn formation", codes, set()) == "Qss"
    assert K.match_by_name("Pierre shale", codes, {"Kp"}) is None  # already used
    tie = CodeSet({"Qt1": "Terrace deposits", "Qt2": "Terrace deposits"})
    assert K.match_by_name("Terrace deposits", tie, set()) is None


# --- layouts --------------------------------------------------------------


def test_beside_names_age_headings_and_group_lines():
    # OFR 2023-31 Cambridge, PDF points.
    t = dict(font="Times-Bold", size=12.0, bold=True)
    c = dict(font="ArialMT", size=14.0)
    lines = [
        L("Quaternary System", 1555, 330, 1655, 343, **t),
        L("Holocene", 1580, 344, 1630, 357, **t),
        L("Qal1", 1541, 405, 1567, 421, **c),
        L("Undifferentiated", 1598, 398, 1683, 411, **t),
        L("floodplain alluvium", 1598, 412, 1699, 425, **t),
        L("PALEOZOIC", 1580, 575, 1640, 588, **t),
        L("Permian System", 1560, 600, 1650, 613, **t),
        L("Leonardian Series", 1556, 614, 1656, 627, **t),
        L("Sumner Group", 1570, 628, 1640, 641, **t),
        L("Pbfs", 1542, 985, 1568, 1001, **c),
        L("Blue Rapids Shale,", 1598, 972, 1700, 985, **t),
        L("Funston Limestone, and", 1598, 986, 1720, 999, **t),
        L("Speiser Shale", 1598, 1000, 1680, 1013, **t),
    ]
    got = {
        e.code: (e.name, e.age, e.description)
        for e in K.parse_beside(lines, None, ocr=False)
    }
    assert got["Qal1"] == (
        "Undifferentiated floodplain alluvium",
        "Quaternary System Holocene",
        None,
    )
    assert got["Pbfs"] == (
        "Blue Rapids Shale, Funston Limestone, and Speiser Shale",
        "Permian System Leonardian Series",
        None,
    )


@pytest.mark.parametrize(
    "font, flags, bold",
    [
        ("Times-Bold", 0, True),
        ("ARIALBOLD", 0, True),  # the name, in any case (extract_pdf_dmu's check)
        ("MyriadPro-Semibold", 0, True),
        ("ArialMT", 16, True),  # or the bold flag
        ("ArialMT", 0, False),
    ],
)
def test_is_bold(font, flags, bold):
    assert K._is_bold({"font": font, "flags": flags}) is bold


def test_beside_splits_bold_name_dash_paragraphs():
    # M-126 Miami: "Loess—Deposits of ..." with the box level with the paragraph.
    body = dict(font="Times", size=10.0)
    lines = [
        L("Ql", 3690, 457, 3703, 480, font="GeoAgeKGS", size=12.0, code_font=True),
        L(
            "Loess—Deposits of grayish-brown and reddish-brown loess cover",
            3764,
            440,
            4195,
            452,
            bold=True,
            head=True,
            **body,
        ),
        L(
            "hilltops and high alluvial terraces in portions of Miami County.",
            3764,
            451,
            4195,
            463,
            **body,
        ),
        L("Neogene and Quaternary Systems", 3906, 480, 4056, 492, bold=True, **body),
        L("QptNal", 3678, 520, 3716, 540, font="GeoAgeKGS", size=12.0, code_font=True),
        L(
            "Neogene alluvium and Pleistocene terraces—Clayey alluvium often",
            3764,
            505,
            4195,
            517,
            bold=True,
            head=True,
            **body,
        ),
        L(
            "interbedded with cherty gravel is common beneath high terraces.",
            3764,
            516,
            4195,
            528,
            **body,
        ),
    ]
    got = {e.code: e for e in K.parse_beside(lines, None, ocr=False)}
    assert got["Ql"].name == "Loess"
    assert got["Ql"].description.startswith("Deposits of grayish-brown")
    assert got["Ql"].description.endswith("Miami County.")
    assert got["QptNal"].name == "Neogene alluvium and Pleistocene terraces"
    assert got["QptNal"].age == "Neogene and Quaternary Systems"


def test_beside_lead_code_cells_split_formation_lists():
    # M-118: "Kgg Graneros Sh" with "Greenhorn Ls" on the row above.
    a = dict(font="ArialMT", size=12.0)
    n = dict(font="ArialMT", size=8.9)
    lines = [
        L("Kc Carlile Sh", 4185, 1265, 4270, 1288, **a),
        L("Greenhorn Ls", 4230, 1314, 4285, 1331, **n),
        L("Kgg Graneros Sh", 4180, 1320, 4290, 1349, **a),
        L("Kd Dakota Fm", 4185, 1370, 4275, 1393, **a),
    ]
    lines = K.split_lead_codes(lines, None, ocr=False)
    got = {e.code: e.name for e in K.parse_beside(lines, None, ocr=False, cells=True)}
    assert got == {
        "Kc": "Carlile Sh",
        "Kgg": "Greenhorn Ls, Graneros Sh",
        "Kd": "Dakota Fm",
    }


def test_stack_text_layer_box_bold_name_paragraph():
    # M-127 Lincoln.
    lines = [
        L("Qal", 3934, 121, 3946, 130, font="GeoAgeKGS", size=8.0, code_font=True),
        L(
            "Floodplain and low terrace deposits",
            3860,
            141,
            4020,
            153,
            bold=True,
            size=9.0,
        ),
        L(
            "Alluvium beneath floodplain and low terrace surfaces is",
            3776,
            164,
            4110,
            176,
            size=9.0,
        ),
        L("found along major river valleys.", 3776, 175, 3950, 187, size=9.0),
        L("Qt1", 3936, 284, 3947, 293, font="GeoAgeKGS", size=8.0, code_font=True),
        L("Terrace deposits", 3905, 304, 3980, 316, bold=True, size=9.0),
        L(
            "Qt1 terrace deposits comprise valley fills.",
            3776,
            327,
            4110,
            339,
            size=9.0,
        ),
    ]
    got = {
        e.code: (e.name, e.description) for e in K.parse_stack(lines, None, ocr=False)
    }
    assert got["Qal"] == (
        "Floodplain and low terrace deposits",
        "Alluvium beneath floodplain and low terrace surfaces is found "
        "along major river valleys.",
    )
    assert got["Qt1"] == (
        "Terrace deposits",
        "Qt1 terrace deposits comprise valley fills.",
    )


def test_stack_ocr_units_by_gap_with_unreadable_dark_boxes():
    # Bulletin 66 plate 1: Qal is read off its white box; the Ogallala box
    # is dark, so that unit is found by name.
    codes = CodeSet({"Qal": "Alluvium", "To": "Ogallala Fm", "Kn": "Niobrara Fm"})
    lines = [
        L("Qal", 1000, 200, 1020, 208),
        L("Alluvium", 990, 225, 1030, 233),
        L("Gravel, sand, silt, and clay comprising stream de-", 960, 236, 1100, 244),
        L("posits in Ladder (Beaver) creek valley.", 960, 246, 1080, 254),
        L("“ li", 970, 300, 980, 306),
        L("Ogallala formation", 980, 330, 1040, 338),
        L("Gravel, sand, silt, caliche and some silty clay.", 960, 341, 1100, 349),
    ]
    entries = K.parse_stack(lines, codes, ocr=True)
    assert [(e.code, e.name) for e in entries] == [
        ("Qal", "Alluvium"),
        (None, "Ogallala formation"),
    ]
    assert entries[0].description == (
        "Gravel, sand, silt, and clay comprising stream deposits "
        "in Ladder (Beaver) creek valley."
    )
    assert K._resolve_code(entries[1], codes, set()) == ("To", "by_name", True)


def test_stack_ocr_member_line_joins_the_name():
    # Bulletin 93 plate 1: the GIS unit is the member.
    codes = CodeSet({"Kns": "Smoky Hill Chk", "Knf": "Fort Hays Ls"})
    lines = [
        L("Niobrara formation", 980, 100, 1040, 108),
        L("Smoky Hill chalk member", 975, 110, 1045, 118),
        L("Chalk and chalky shale.", 960, 121, 1100, 129),
    ]
    (e,) = K.parse_stack(lines, codes, ocr=True)
    assert e.name == "Niobrara formation, Smoky Hill chalk member"
    assert e.description == "Chalk and chalky shale."
    assert K._resolve_code(e, codes, set())[0] == "Kns"


def test_table_member_then_formation():
    # M-102 Osborne: code cells at the right, names on the same row.
    lines = [
        L("Qal", 3395, 196, 3405, 204),
        L("Alluvium", 3148, 195, 3180, 205),
        L("Kns", 3395, 446, 3406, 454),
        L("Smoky Hill", 3215, 439, 3253, 449),
        L("Chalk Mbr", 3218, 447, 3253, 457),
        L("Niobrara Chalk", 3137, 465, 3190, 475),
        L("Knf", 3395, 540, 3405, 548),
        L("Fort Hays", 3218, 534, 3253, 544),
        L("Ls Mbr", 3221, 541, 3248, 551),
    ]
    got = {
        e.code: (e.name, e.full_name)
        for e in K.parse_table(
            lines,
            None,
            ocr=False,
            code_col=(3380, 3420),
            name_cols=((3197, 3275), (3120, 3197)),
        )
    }
    assert got["Qal"] == ("Alluvium", None)
    assert got["Kns"] == (
        "Smoky Hill Chalk Mbr",
        "Smoky Hill Chalk Mbr, Niobrara Chalk",
    )
    assert got["Knf"] == ("Fort Hays Ls Mbr", None)


def test_names_layout_finds_wrapped_and_misread_names():
    # Bulletin 163 plate 1: strat column whose code boxes can't be read.
    codes = CodeSet(
        {"\x99kcbs": "Bonner Springs Sh", "\x99dl": "Lawrence Sh", "Lake": "Lake"}
    )
    lines = [
        L("[P kcbs Bonner Springs", 1900, 1300, 2100, 1310),
        L("Shale", 2000, 1311, 2040, 1320),
        L("Lawrence Sha1e", 2000, 900, 2080, 910),
        L("Rock Lake Shale", 2000, 700, 2080, 710),
    ]
    got = {normalize_unit_code(e.code): e.name for e in K.parse_names(lines, codes)}
    assert got == {"IPkcbs": "Bonner Springs Shale", "IPdl": "Lawrence Sha1e"}


# --- text layer -----------------------------------------------------------


def _chars(text, x0, steps, font="Times", size=10.0):
    """rawdict-like span: one char per step (no space glyphs)."""
    out, x = [], x0
    for ch, step in zip(text, steps):
        out.append({"c": ch, "origin": (x, 0.0), "bbox": (x, -8, x + 5, 2)})
        x += step
    return {"font": font, "size": size, "chars": out, "flags": 0}


def test_respace_rebuilds_word_gaps_from_glyph_steps():
    # M-126: justified text drawn glyph by glyph, no space glyphs. Word gaps
    # are ~3 pt wider than the letters' own advances.
    adv = {
        "t": 2.8,
        "h": 5.0,
        "e": 4.4,
        "s": 3.9,
        "a": 4.4,
        "n": 5.0,
        "d": 5.0,
        ",": 2.5,
        "c": 4.4,
        "l": 2.8,
        "y": 5.0,
    }
    text = "thesand,clay"
    gaps = {2: 3.0, 7: 2.0}  # after "the" and after the comma
    steps = [adv[ch] + gaps.get(i, 0.0) for i, ch in enumerate(text)]
    span = _chars(text, 0.0, steps)
    learned = K._tight_advances(
        [[span], [_chars("thesand,cl", 0.0, [adv[c] for c in "thesand,cl"])]]
    )
    assert K._respace([span], learned) == "the sand, clay"


def _ofr_pdf(path):
    """OFR 2023-31-like sheet: map left, unit list right."""
    doc = pymupdf.open()
    page = doc.new_page(width=1800, height=2304)
    page.insert_text((1553, 290), "GEOLOGIC UNITS", fontname="tibo", fontsize=12)
    page.insert_text((1556, 340), "Quaternary System", fontname="tibo", fontsize=12)
    page.insert_text((1582, 354), "Holocene", fontname="tibo", fontsize=12)
    page.draw_rect(pymupdf.Rect(1505, 395, 1580, 445))
    page.insert_text((1541, 425), "Qal1", fontname="helv", fontsize=14)
    page.insert_text((1598, 410), "Undifferentiated", fontname="tibo", fontsize=12)
    page.insert_text((1598, 424), "floodplain alluvium", fontname="tibo", fontsize=12)
    page.insert_text((1547, 515), "Qt", fontname="helv", fontsize=14)
    page.insert_text((1598, 508), "Alluvial terrace", fontname="tibo", fontsize=12)
    page.insert_text((1598, 522), "deposits", fontname="tibo", fontsize=12)
    page.insert_text(
        (1100, 1210), "EXPLANATION", fontname="tibo", fontsize=12
    )  # map side
    page.insert_text((1560, 1210), "EXPLANATION", fontname="tibo", fontsize=12)
    page.insert_text((1547, 1300), "Qx", fontname="helv", fontsize=14)  # below the list
    page.insert_text((400, 800), "Qt", fontname="helv", fontsize=6)  # map label
    doc.save(path)


def test_extract_sheet_ofr_template_end_to_end(tmp_path):
    pdf = tmp_path / "ofr.pdf"
    _ofr_pdf(pdf)
    rows, report = K.extract_sheet(pdf, OFR)
    got = [
        (r.unit_code_norm, r.name, r.age_text, r.description, r.description_source)
        for r in rows
    ]
    assert got == [
        (
            "Qal1",
            "Undifferentiated floodplain alluvium",
            "Quaternary System Holocene",
            None,
            "pdf_text",
        ),
        (
            "Qt",
            "Alluvial terrace deposits",
            "Quaternary System Holocene",
            None,
            "pdf_text",
        ),
    ]
    assert report["units"] == 2 and report["with_description"] == 0
    assert all(r.page == 1 and len(r.bbox) == 4 for r in rows)


def test_extract_sheet_without_region_does_nothing(tmp_path):
    pdf = tmp_path / "x.pdf"
    _ofr_pdf(pdf)
    assert (
        K.extract_sheet(pdf, "https://www.kgs.ku.edu/General/Geology/Scott/Bull66.pdf")[
            0
        ]
        == []
    )


# --- OCR plumbing ---------------------------------------------------------


def test_parse_tsv_groups_words_into_lines_in_pdf_points():
    tsv = "\n".join(
        [
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
            "5\t1\t1\t1\t1\t1\t100\t40\t60\t20\t95\tDune",
            "5\t1\t1\t1\t1\t2\t170\t40\t50\t20\t93\tsand",
            "5\t1\t1\t1\t2\t1\t20\t80\t40\t20\t5\t~",  # low confidence: dropped
            "5\t1\t1\t2\t1\t1\t20\t120\t70\t20\t90\tFine",
        ]
    )
    lines = K.parse_tsv(tsv, origin=(1000.0, 500.0), scale=2.0)
    assert [ln.text for ln in lines] == ["Dune sand", "Fine"]
    assert lines[0].bbox == (1050.0, 520.0, 1110.0, 530.0)


# --- curated DASC links ---------------------------------------------------


def test_dasc_curated_links_load_and_resolve_as_direct_files():
    from links import add_curated_links
    from rocktalk.resolvers.direct_file import DirectFileResolver

    rows = [
        r
        for r in add_curated_links.load_rows()
        if r["source"] == "kansas_gs.csv" and "dasc.blob" in r["url"]
    ]
    # 12 bulletins (Bulletin 61 has three counties) and Bulletin 37.
    assert len(rows) == 15
    assert len({r["ngmdb_id"] for r in rows}) == 13
    for r in rows:
        assert r["url"].startswith(
            "https://dasc.blob.core.windows.net/public/webdata/catalog/"
            "landcover_geology_soils/historical_geology_county/shp/"
        )
        assert DirectFileResolver().matches(r["url"])


def test_m118_curated_links_are_the_statewide_service_layers():
    from links import add_curated_links
    from rocktalk import arcgis_export
    from rocktalk.resolvers.arcgis_rest import ArcGISRestResolver

    rows = [
        r
        for r in add_curated_links.load_rows()
        if r["source"] == "kansas_gs.csv" and "dasc.blob" not in r["url"]
    ]
    # M-118: the unit polygons and the DMU table, one layer URL each.
    assert {r["ngmdb_id"] for r in rows} == {86375}
    layers = {arcgis_export.split_service_url(r["url"]) for r in rows}
    assert {(service.rsplit("/", 2)[1], n) for service, _, n in layers} == {
        ("statewide_geology", 0),
        ("statewide_geology", 4),
    }
    for r in rows:
        assert ArcGISRestResolver().matches(r["url"])
        assert arcgis_export.is_layer_url(r["url"])


# --- line breaks at a hyphen (textlines.join_lines, keep_hyphen=False) ------


@pytest.mark.parametrize(
    "lines, want",
    [
        # a broken word, the usual case in a narrow legend column
        (["Gray, fossil-", "iferous limestone"], "Gray, fossiliferous limestone"),
        # a compound loses its hyphen too: this legend's rule, on purpose
        (["Thin, fine-", "grained sandstone"], "Thin, finegrained sandstone"),
        # a dash between name and text is not a hyphen
        (["Alluvium -", "stream flood plains"], "Alluvium - stream flood plains"),
        # a number and a hyphen is never a broken word
        (["Beds in 5-", "foot sets"], "Beds in 5-foot sets"),
        (["Shale of (?)-", "aged strata"], "Shale of (?)- aged strata"),
        (["Kiowa-", "Dakota contact"], "Kiowa- Dakota contact"),
        (["  silt  and ", "", " clay "], "silt and clay"),
    ],
)
def test_join_at_a_line_end_hyphen(lines, want):
    assert (
        K._join([L(t, 0, 10 * i, 100, 10 * i + 8) for i, t in enumerate(lines)]) == want
    )
