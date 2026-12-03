"""SDGS map-sheet layouts for the PDF DMU extractor (#34, #6).

Each synthetic sheet reproduces a legend layout seen on the South Dakota GS
GQ24K / GQ250K sheets that the Jolly test bed (GQ24K-38) doesn't have:

- the legend box label on the head's second line (2005-2013 sheets);
- sub-units described inside their parent's entry, with their boxes
  stacked beside the parent's text (Precambrian units);
- a sub-unit named in parentheses ("Gypsum beds (TRPsg) ...");
- group heads whose members follow, indented (1:250,000 sheets).
"""

import pymupdf
import pytest
from sqlalchemy import create_engine, text

from descriptions import extract_pdf_dmu as X

BODY = (
    "Unconsolidated to loosely consolidated clay to boulder sized clasts, "
    "sub-angular to rounded, deposited along modern drainages"
)


def _sheet(tmp_path, draw):
    doc = pymupdf.open()
    page = doc.new_page(width=1200, height=900)
    draw(page)
    out = tmp_path / "sheet.pdf"
    doc.save(out)
    return out


def _head(page, x, y, name, rest, size=10):
    """A bold "Name - " then regular text on one line."""
    page.insert_text((x, y), name + " - ", fontsize=size, fontname="hebo")
    w = pymupdf.get_text_length(name + " - ", fontname="hebo", fontsize=size)
    page.insert_text((x + w, y), rest, fontsize=size, fontname="helv")


def _lines(page, x, y, lines, size=10, pitch=12):
    for i, ln in enumerate(lines):
        page.insert_text((x, y + i * pitch), ln, fontsize=size, fontname="helv")


def _units(rows):
    return {r.unit_code_norm: r for r in rows}


def test_label_on_the_heads_second_line(tmp_path):
    # Rapid City West (GQ24K-01): the box is centred on the head's two lines,
    # so its label shares the second line's baseline. The second line may
    # start in upper case ("Sandstone, brown ...").
    def draw(page):
        _head(page, 500, 100, "Alluvium", "Unconsolidated to loosely consolidated,")
        _lines(
            page,
            500,
            112,
            [
                "clasts to boulder-size; deposited in present-day",
                "drainages. Estimated maximum thickness 40 ft (12 m)",
            ],
        )
        page.insert_text((460, 112), "Qal", fontsize=10, fontname="helv")
        _head(page, 500, 170, "Lakota Formation", "Sandstone and shale.")
        _lines(
            page,
            500,
            182,
            [
                "Sandstone, brown to white, very fine- to coarse-grained,",
                "argillaceous, carbonaceous. Thickness 125-280 ft (38-85 m)",
            ],
        )
        page.insert_text((462, 182), "Kl", fontsize=10, fontname="helv")

    codes = X.CodeSet({"Qal": "Alluvium", "Kl": "Lakota Formation"})
    rows, rep = X.extract_file(_sheet(tmp_path, draw), codes, allow_ocr=False)
    got = _units(rows)
    assert rep["coverage"] == 1.0
    assert got["Qal"].name == "Alluvium"
    assert got["Qal"].match_method == "left/exact"
    assert got["Qal"].description.startswith(
        "Unconsolidated to loosely consolidated, clasts"
    )
    assert got["Kl"].name == "Lakota Formation"
    assert got["Kl"].description.startswith("Sandstone and shale. Sandstone, brown")


def test_symbol_column_name_set_larger_than_its_text(tmp_path):
    # Hermosa (GQ24K-17): "Artificial fill" (12 pt, not bold) over
    # "Compacted earth, ..." (8 pt), the af label on the second line.
    def draw(page):
        page.insert_text((500, 100), "Artificial fill", fontsize=12, fontname="helv")
        page.insert_text(
            (500, 114),
            "Compacted earth, indicated only where extensive",
            fontsize=8,
            fontname="helv",
        )
        page.insert_text((470, 114), "af", fontsize=8, fontname="helv")

    codes = X.CodeSet({"af": "Artificial Fill"})
    rows, rep = X.extract_file(_sheet(tmp_path, draw), codes, allow_ocr=False)
    assert [(r.unit_code_norm, r.name, r.description) for r in rows] == [
        ("af", "Artificial fill", "Compacted earth, indicated only where extensive")
    ]


def test_duplicate_tie_goes_to_the_entry_named_like_the_gis_unit(tmp_path):
    # Rockerville (GQ24K-03): an Mp label in the cross-section sits beside
    # "Lead Draw - ...", read before the legend's own Mp entry.
    def draw(page):
        _head(
            page,
            100,
            100,
            "Lead Draw",
            "Elevation in feet above mean sea level along the line",
        )
        page.insert_text((60, 100), "Mp", fontsize=10, fontname="helv")
        _head(
            page,
            500,
            300,
            "Pahasapa Limestone",
            "Limestone and dolomite, beige to gray, with chert",
        )
        page.insert_text((460, 300), "Mp", fontsize=10, fontname="helv")

    codes = X.CodeSet({"Mp": "Pahasapa Limestone"})
    rows, rep = X.extract_file(_sheet(tmp_path, draw), codes, allow_ocr=False)
    best = [r for r in rows if not r.match_method.endswith("/duplicate")]
    assert [r.name for r in best] == ["Pahasapa Limestone"]
    assert rep["duplicates"] == ["Mp"]


def test_subunit_boxes_beside_the_parent(tmp_path):
    # Jewel Cave (GQ24K-09): Xgwda's box sits beside the third line of the
    # Mayo Formation's text, and Xgwda is described inside it.
    def draw(page):
        _head(
            page,
            500,
            100,
            "Mayo Formation",
            "Xgwd - Quartz-biotite-muscovite schist. Light- to dark-",
        )
        page.insert_text((455, 100), "Xgwd", fontsize=10, fontname="helv")
        _lines(
            page,
            500,
            112,
            [
                "gray, medium- to coarse-grained. Thin- to medium bedded, with thick-",
                "bedded quartzose units. Some beds have fine laminations. Garnets occur",
                "locally. Protolith is distal graywacke. Xgwda - Dark greenish-gray to black",
                "sills of amphibolite composed of hornblende and plagioclase",
            ],
        )
        page.insert_text((453, 124), "Xgwda", fontsize=10, fontname="helv")

    codes = X.CodeSet(
        {"Xgwd": "Metagraywacke distal", "Xgwda": "Metagraywacke distal-Amphibolite"}
    )
    rows, rep = X.extract_file(_sheet(tmp_path, draw), codes, allow_ocr=False)
    got = _units(rows)
    assert set(got) == {"Xgwd", "Xgwda"}
    assert got["Xgwd"].description.endswith("Protolith is distal graywacke.")
    assert got["Xgwda"].description.startswith("Dark greenish-gray to black sills")
    assert got["Xgwda"].match_method.endswith("/subunit")
    assert got["Xgwda"].name == "Metagraywacke distal-Amphibolite"  # from the GIS


def test_parent_coded_by_its_first_subunit(tmp_path):
    # Nemo (GQ24K-31): the Estes Formation has no code of its own. Its first
    # sub-unit's box sits on the head line; the sub-units are defined inline
    # in bold, one running into the next, at the paragraph's line spacing.
    def draw(page):
        _head(
            page,
            500,
            100,
            "Estes Formation",
            "Subdivided from the Estes System of Runner.",
        )
        page.insert_text((460, 100), "Xea", fontsize=10, fontname="helv")
        _lines(
            page, 500, 112, ["Protolith is marine fan sediments. Includes Xea and Xei."]
        )
        page.insert_text((500, 124), "Xea", fontsize=10, fontname="hebo")
        page.insert_text(
            (522, 124),
            " - Arkosic quartzite and metagrit with local phyllite.",
            fontsize=10,
            fontname="helv",
        )
        page.insert_text((460, 124), "Xei", fontsize=10, fontname="helv")
        page.insert_text((500, 136), "Xei", fontsize=10, fontname="hebo")
        page.insert_text(
            (518, 136),
            " - Interbedded quartzite, phyllite, and arkose.",
            fontsize=10,
            fontname="helv",
        )

    codes = X.CodeSet(
        {"Xea": "Estes Formation-Arkose", "Xei": "Estes Formation-Interbedded"}
    )
    rows, rep = X.extract_file(_sheet(tmp_path, draw), codes, allow_ocr=False)
    got = _units(rows)
    assert got["Xea"].name == "Estes Formation"
    assert (
        got["Xea"].description == "Arkosic quartzite and metagrit with local phyllite."
    )
    assert got["Xei"].description == "Interbedded quartzite, phyllite, and arkose."


def test_codes_set_in_bold_with_the_name(tmp_path):
    # Deadwood South (GQ24K-13): "**Metachert - Xc -** Light- and ..." with
    # the next unit's box (Xbo) beside its second line; Minnesota Ridge
    # (GQ24K-35): "**Xpsc**- Metachert, ..." with no space before the dash;
    # Mt Coolidge (GQ24K-37): Xqss defined inside Xqsq, a code the GIS lacks.
    def bold_head(page, y, bold, rest):
        page.insert_text((500, y), bold, fontsize=10, fontname="hebo")
        w = pymupdf.get_text_length(bold, fontname="hebo", fontsize=10)
        page.insert_text((500 + w, y), rest, fontsize=10, fontname="helv")

    def draw(page):
        bold_head(
            page, 100, "Metachert - Xc - ", "Light- and dark-banded, finely to medium"
        )
        _lines(
            page,
            500,
            112,
            [
                "crystalline, with minor grunerite and carbonaceous schist.",
                "Protolith is likely submarine thermal spring deposits",
            ],
        )
        page.insert_text((465, 112), "Xbo", fontsize=10, fontname="helv")
        bold_head(
            page,
            160,
            "Hay Creek Greenstone - Xbo - ",
            "Tholeiitic metabasalt and amphibolite.",
        )
        _lines(
            page,
            500,
            172,
            ["Grayish-green to black, finely to coarsely crystalline, pillowed"],
        )
        bold_head(
            page, 220, "Xpsc", "- Metachert, with light-dark layering, ferruginous"
        )
        bold_head(
            page,
            280,
            "Xqsq - ",
            "Quartzite bed outcrop. Typically follows strike of bedding.",
        )
        _lines(
            page,
            500,
            292,
            [
                "Gray to bluish-gray. Xqss - Muscovite-quartz schist and",
                "quartz-muscovite schist with varying amounts of biotite",
            ],
        )

    codes = X.CodeSet({c: None for c in ("Xc", "Xbo", "Xpsc", "Xqss")})
    rows, rep = X.extract_file(_sheet(tmp_path, draw), codes, allow_ocr=False)
    got = {
        r.unit_code_norm: r for r in rows if not r.match_method.endswith("/duplicate")
    }
    assert got["Xc"].name == "Metachert"
    assert got["Xc"].description.startswith("Light- and dark-banded")
    assert got["Xbo"].name == "Hay Creek Greenstone"
    assert got["Xpsc"].description == "Metachert, with light-dark layering, ferruginous"
    assert got["Xqss"].description.startswith("Muscovite-quartz schist")
    assert got["Xqss"].match_method == "inline/subunit"


def test_subunit_in_parentheses_and_the_parents_own_box(tmp_path):
    # Blackhawk (GQ24K-05): the gypsum's box (TRPsg) is on the Spearfish
    # head line and the Spearfish's own box (TRPs) two lines down. The text
    # names TRPsg, so the entry is TRPs. The GIS spells them TrPs / TrPsg.
    def draw(page):
        _head(
            page,
            500,
            100,
            "Spearfish Formation",
            "Rose to red mudstone and siltstone. Gypsum",
        )
        _lines(
            page,
            500,
            112,
            [
                "beds (TRPsg) up to 20 ft (6 m) thick occur near the middle and the top;",
                "veins of gypsum occur throughout. Forms low, grass-covered slopes",
            ],
        )
        page.insert_text((455, 100), "TRPsg", fontsize=10, fontname="helv")
        page.insert_text((458, 124), "TRPs", fontsize=10, fontname="helv")

    codes = X.CodeSet(
        {"TrPs": "Spearfish Formation", "TrPsg": "Spearfish Formation (Gypsum)"}
    )
    rows, rep = X.extract_file(_sheet(tmp_path, draw), codes, allow_ocr=False)
    got = _units(rows)
    assert got["TrPs"].name == "Spearfish Formation"
    assert got["TrPs"].description.startswith("Rose to red mudstone")
    assert got["TrPsg"].description.startswith("Gypsum beds (TRPsg) up to 20 ft")
    assert got["TrPsg"].match_method.endswith("/subunit_mention")
    assert got["TrPsg"].extraction_confidence < X.REVIEW_THRESHOLD


def test_group_head_takes_its_members_text(tmp_path):
    # Rapid City 1:250,000 (GQ250K-4): "Fall River Formation and Lakota
    # Formation (Lower Cretaceous), undifferentiated" (Kfl) has no text of
    # its own; its members follow, indented under it. The box label is
    # centred on the title's two lines, on neither baseline. A title in
    # bold only ("Mowry Shale, ..." for Kms) reads as a heading.
    def group(page, y, title, code, members, all_bold):
        page.insert_text((500, y), title, fontsize=10, fontname="hebo")
        if not all_bold:
            w = pymupdf.get_text_length(title, fontname="hebo", fontsize=10)
            page.insert_text(
                (500 + w, y), " (Lower Cretaceous),", fontsize=8, fontname="helv"
            )
        page.insert_text(
            (500, y + 12),
            ("(Lower Cretaceous), " if all_bold else "") + "undifferentiated",
            fontsize=8,
            fontname="helv",
        )
        page.insert_text((465, y + 8), code, fontsize=8, fontname="helv")
        for i, (mcode, name) in enumerate(members):
            my = y + 34 + i * 40
            _head(
                page,
                512,
                my,
                name,
                "Sandstone interbedded with siltstone and shale.",
                size=8,
            )
            _lines(
                page,
                512,
                my + 10,
                [
                    "Variegated brown, red, and gray to purple, weathering",
                    "red to brown. Thickness approximately 120-200 ft",
                ],
                size=8,
                pitch=10,
            )
            page.insert_text((480, my + 10), mcode, fontsize=8, fontname="helv")

    def draw(page):
        group(
            page,
            100,
            "Fall River Formation and Lakota Formation",
            "Kfl",
            [("Kf", "Fall River Formation"), ("Kl", "Lakota Formation")],
            all_bold=False,
        )
        group(
            page,
            300,
            "Mowry Shale and Skull Creek Shale",
            "Kms",
            [("Km", "Mowry Shale"), ("Ksc", "Skull Creek Shale")],
            all_bold=True,
        )

    codes = X.CodeSet({c: None for c in ("Kfl", "Kf", "Kl", "Kms", "Km", "Ksc")})
    rows, rep = X.extract_file(_sheet(tmp_path, draw), codes, allow_ocr=False)
    got = _units(rows)
    assert rep["coverage"] == 1.0
    kfl, kms = got["Kfl"], got["Kms"]
    assert kfl.match_method.endswith("/group") and kms.match_method.endswith("/group")
    assert (
        kfl.name
        == "Fall River Formation and Lakota Formation (Lower Cretaceous), undifferentiated"
    )
    assert kfl.description.startswith("Fall River Formation: Sandstone interbedded")
    assert "Lakota Formation: Sandstone interbedded" in kfl.description
    assert (
        kms.name
        == "Mowry Shale and Skull Creek Shale (Lower Cretaceous), undifferentiated"
    )
    assert kms.description.startswith("Mowry Shale: Sandstone")
    assert got["Kl"].description.startswith("Sandstone interbedded")


@pytest.mark.parametrize(
    "text, ok",
    [
        ("OCd 620 OCd 937 Spring Creek", False),  # map-face labels next to a code
        ("Ã Ã ÃÃÃ Ã ÃÃ Ã", False),  # symbol-font run
        ("S PIK EN R IDGE FAULT OCd 826", False),
        ("Shale and siltstone, red to maroon.", True),
        ("Ã Ã > Ã Ã Ã ÃÃ Ã ÃÃ Ã Ã Ã Ã Ã Ã ÃÃÃÃ Ã ÃÃ ÃÃ Ã", False),
        (
            "SAND, GRAVEL, AND SILT; POORLY SORTED, LOCALLY CROSSBEDDED, AS MUCH AS 30 FEET THICK",
            True,
        ),
    ],
)
def test_prose_like(text, ok):
    assert X._prose_like(text) is ok


def test_age_alias_and_tail_matches():
    codes = X.CodeSet({"PPm1": None, "PPm": None, "Pm": None, "QTg": None, "Qal": None})
    # GeoAge '*' / GeologicAge 'R' read 'IP'; SDGS types the Minnelusa 'PP'.
    assert codes.resolve("IPm1", None) == ("PPm1", "age_alias", 0.85)
    assert codes.resolve("PIPm", None)[:2] == ("PPm", "age_alias")
    assert codes.resolve("Pm", None)[:2] == ("Pm", "exact")  # Minnekahta stays itself
    # The sheet prints 'Tg' for the GIS's 'QTg'.
    assert codes.resolve("Tg", None) == ("QTg", "tail", 0.7)
    # Ambiguous or prefix-less tails never match.
    assert X.CodeSet({"QTg": None, "KTg": None}).resolve("Tg", None)[0] is None
    assert X.CodeSet({"Qal": None}).resolve("al", None)[0] is None


@pytest.mark.parametrize(
    "raw, mapped", [("O@d", "OCd"), ("PRm", "PIPm"), ("TPsg", "TRPsg")]
)
def test_geologic_age_font(raw, mapped):
    assert X._span_text({"text": raw, "font": "GeologicAge"}, X.GEOAGE_GLYPHS) == mapped
    assert X._span_text({"text": raw, "font": "ArialMT"}, X.GEOAGE_GLYPHS) == raw


def _row(text, x0, x1, y0=100, block=1):
    return X.Row(0, block, text, (x0, y0, x1, y0 + 19), 10, False, False)


def test_overprinted_age_glyph_is_spliced_in():
    # 'P   m5' in Arial with the GeologicAge Pennsylvanian glyph drawn over the gap.
    rows = X._merge_overprints(
        [_row("P   m5", 1727.7, 1754.5, block=1), _row("IP", 1734.7, 1742.4, block=2)]
    )
    assert [r.text for r in rows] == ["PIPm5"]
    # Two labels printed over each other ('Tr2' on 'Trp') are left alone.
    rows = X._merge_overprints(
        [_row("Trp", 1580.4, 1592.3), _row("Tr2", 1581.8, 1592.1)]
    )
    assert [r.text for r in rows] == ["Trp", "Tr2"]


def test_split_subunits_with_spaced_out_codes():
    # Rockerville (GQ24K-03) spaces letters out: "X cq- S chist, ...".
    codes = X.CodeSet({"Xcqq": "Quartzite", "Xcq": "Metaconglomerate", "Xbo": None})
    parent = X.UnitRow(
        "Xcqq",
        "Xcqq",
        "Metaconglomerate",
        None,
        "X cq- S chist, quartzite, and metaconglomerate. Xbo -Tholeiitic metabasalt "
        "and amphibolite",
        1,
        [0, 0, 1, 1],
        0.9,
        "left/exact",
        True,
    )
    taken = {"Xcqq": parent}
    new = X._split_subunits([parent], codes, taken)
    assert [(r.unit_code_raw, r.description) for r in new] == [
        ("Xcq", "S chist, quartzite, and metaconglomerate."),
        ("Xbo", "Tholeiitic metabasalt and amphibolite"),
    ]
    assert parent.description == ""


class _FakeConn:
    def __init__(self):
        self.rows = []

    def execute(self, stmt, params=None):
        if params:
            self.rows.append(params)
        return self

    def scalar(self):
        return "map_unit"


def test_write_map_units_skips_demoted_duplicates():
    keep = X.UnitRow(
        "Pm",
        "Pm",
        "Minnekahta Limestone",
        None,
        "Limestone, pink.",
        1,
        [0, 0, 1, 1],
        0.9,
        "left/exact",
        True,
    )
    dup = X.UnitRow(
        "Pm",
        "Pm",
        "Minnelusa Formation",
        None,
        "Sandstone.",
        1,
        [0, 0, 1, 1],
        0.5,
        "left/exact/duplicate",
        True,
    )
    conn = _FakeConn()
    assert X.write_map_units(conn, "d", "f", [keep, dup]) == 1
    inserted = [r for r in conn.rows if "norm" in r]  # not the clear-out DELETE
    assert [r["name"] for r in inserted] == ["Minnekahta Limestone"]


def test_sibling_refs_borrow_documents_through_a_shared_file():
    # 107417 (superseded Deadwood South) links only the zip; 114409 links
    # the same zip and the map sheet.
    engine = create_engine("sqlite://")
    with engine.begin() as c:
        c.execute(
            text(
                "CREATE TABLE filereference (id TEXT, url TEXT, storage_key TEXT, "
                "file_type TEXT, file_size INTEGER, status TEXT)"
            )
        )
        c.execute(
            text(
                "CREATE TABLE dataset_file (dataset_id TEXT, filereference_id TEXT, "
                "anchor_text TEXT)"
            )
        )
        c.execute(
            text(
                "INSERT INTO filereference VALUES "
                "('zip', 'https://x/GQ24K-13_2021.zip', 'k/zip', 'zip', 2418013, 'downloaded'), "
                "('pdf', 'https://x/GQ24K-13_2021.pdf', 'k/pdf', 'pdf', 47165747, 'downloaded')"
            )
        )
        c.execute(
            text(
                "INSERT INTO dataset_file VALUES ('old', 'zip', 'GIS'), "
                "('new', 'zip', 'GIS Data'), ('new', 'pdf', 'Publication')"
            )
        )
        old = X._sibling_refs(c, "old")
        new = X._sibling_refs(c, "new")
    assert [r["id"] for r in X.rank_sibling_docs(old)] == ["pdf"]
    assert {r["id"] for r in new} == {"zip", "pdf"}
