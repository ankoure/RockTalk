"""Tests for rocktalk/descriptions/indiana_aqsys.py (#21): Indiana DNR
"Additional Text" PDFs.

The PDFs are built here in the layout DNR uses: a bold title, bold centred
headings (one per aquifer system, sometimes wrapped or naming two
systems), and body paragraphs under each.
"""

import json

import pymupdf
import pytest

from descriptions import indiana_aqsys as A
from ingest import detect_schema as ds
from ingest import ingest_features as ing

TILL = (
    "The Till Veneer Aquifer System has the most limited ground-water resources "
    "of the unconsolidated aquifer systems in the county. Sand and gravel units "
    "are generally less than 5 feet thick."
)
SUSCEPT = (
    "This system is not very susceptible to contamination because of the low "
    "permeability of the near-surface materials."
)
COMPLEX = (
    "The Bluffton Complex Aquifer System is characterized by deposits that are "
    "quite variable in materials and thickness."
)
SUB = "Areas with little aquifer potential are mapped as the Bluffton Till Aquifer Subsystem."
OUTWASH = "These systems occupy the valleys of the Wabash and White rivers."


def _wrap(text, width=85):
    lines, line = [], ""
    for w in text.split():
        if len(line) + len(w) + 1 > width:
            lines.append(line)
            line = w
        else:
            line = f"{line} {w}".strip()
    return [*lines, line]


def make_pdf(path, blocks, page_break_after=None):
    """``blocks``: ("h", heading line) or ("p", paragraph). A paragraph
    listed in ``page_break_after`` is followed by a new page."""
    doc = pymupdf.open()
    page = doc.new_page()
    y = 72.0
    for kind, text in blocks:
        if kind == "h":
            page.insert_text((200, y), text, fontname="hebo", fontsize=12)
            y += 14
        else:
            for line in _wrap(text):
                page.insert_text((72, y), line, fontname="helv", fontsize=12)
                y += 14
            y += 14  # blank line between paragraphs
            if page_break_after and text in page_break_after:
                page = doc.new_page()
                y = 72.0
    doc.save(path)
    doc.close()
    return path


@pytest.fixture
def text_pdf(tmp_path):
    return make_pdf(
        tmp_path / "x_unconsolidated_text.pdf",
        [
            ("h", "Unconsolidated Aquifer Systems of Adams County, Indiana"),
            ("p", "by Some Author, Division of Water, January 2009"),
            ("p", "Three unconsolidated aquifer systems have been mapped."),
            ("h", "Till Veneer Aquifer System"),
            ("p", TILL),
            ("p", SUSCEPT),
            ("h", "Bluffton Till Aquifer Subsystem"),
            ("p", SUB),
            ("h", "Bluffton Complex Aquifer System"),
            ("p", COMPLEX),
            ("h", "Wabash River and Tributaries Outwash Aquifer System /"),
            ("h", "White River and Tributaries Outwash System"),
            ("p", OUTWASH),
            ("h", "Coal Mine Spoil Aquifer System"),
            ("p", "Spoil left by surface mining holds some water."),
            ("h", "Map Use and Disclaimer Statement"),
            ("p", "We request that the following agency be acknowledged."),
        ],
        page_break_after={TILL},
    )


def test_read_sections(text_pdf):
    secs = A.read_sections(text_pdf)
    assert [s.heading for s in secs] == [
        "Unconsolidated Aquifer Systems of Adams County, Indiana",
        "Till Veneer Aquifer System",
        "Bluffton Till Aquifer Subsystem",
        "Bluffton Complex Aquifer System",
        # a heading wrapped over two bold lines is one heading
        "Wabash River and Tributaries Outwash Aquifer System / "
        "White River and Tributaries Outwash System",
        "Coal Mine Spoil Aquifer System",
        "Map Use and Disclaimer Statement",
    ]
    till = secs[1]
    # lines are joined ("near-" + "surface" keeps its hyphen), paragraphs
    # kept apart, and the section runs over the page break
    assert till.paragraphs == [TILL, SUSCEPT]
    assert till.page == 1 and len(till.bbox) == 4
    assert secs[2].page == 2


@pytest.mark.parametrize(
    "unit, heading, method, conf",
    [
        ("Till Veneer", "Till Veneer Aquifer System", "heading", 0.95),
        ("Bluffton Till Subsystem", "Bluffton Till Aquifer Subsystem", "heading", 0.95),
        ("Kendallville Aquifer System", "Kendallville Aquifer System", "heading", 0.95),
        (
            "Bluffton Complex (over buried valley with some potential)",
            "Bluffton Complex Aquifer System (over buried valley with some potential)",
            "heading",
            0.95,
        ),
        (  # same words, another order
            "Crawford Upland / Wabash Lowland Till Subsystem",
            "Wabash Lowland / Crawford Upland Till Aquifer Subsystem",
            "heading",
            0.9,
        ),
        (
            "Norman Upland / Mitchell PlateauTill Subsystem",
            "Norman Upland / Mitchell Plateau Till Aquifer Subsystem",
            "heading",
            0.9,
        ),
        (
            "Bluffton Complex (over buried valley with some potential)",
            "Bluffton Complex Aquifer System",
            "base",
            0.8,
        ),
        (
            "White River and Tributaries Outwash",
            "Wabash River and Tributaries Outwash Aquifer System / "
            "White River and Tributaries Outwash System",
            "combined",
            0.85,
        ),
        (
            "Dissected Till and Residuum",
            "Dissected Till and Residuum / Unglaciated Southern Hills and Lowlands "
            "Aquifer System",
            "combined",
            0.85,
        ),
        ("Till Veener", "Till Veneer Aquifer System", "fuzzy", 0.6),
        (
            "Alluvial, Lacustrine, and Backwater Depo",
            "Alluvial, Lacustrine, and Backwater Deposits Aquifer System",
            "fuzzy",
            0.6,
        ),
        (
            "Whitewater River Outwash",
            "Whitewater River Valley Outwash Aquifer System",
            "fuzzy",
            0.6,
        ),
    ],
)
def test_match_name(unit, heading, method, conf):
    sec = A.Section(heading, 1, [0, 0, 1, 1], ["text"])
    hit = A.match_name(A.parse_name(unit), [(sec, A.parse_name(heading))])
    assert hit is not None and hit[1:] == (method, conf)


@pytest.mark.parametrize(
    "unit, heading",
    [
        # a system is not its subsystem
        ("Bluffton Till", "Bluffton Till Aquifer Subsystem"),
        ("Ohio River Outwash Subsystem", "Ohio River Outwash Aquifer System"),
        # two rivers
        (
            "White River and Tributaries Outwash",
            "Wabash River and Tributaries Outwash Aquifer System",
        ),
        (
            "Kankakee/Warsaw Till Subsystem",
            "Kankakee / Iroquois Till Aquifer Subsystem",
        ),
        ("Maxinkuckee Moraine", "Map Use and Disclaimer Statement"),
    ],
)
def test_match_name_refuses(unit, heading):
    sec = A.Section(heading, 1, [0, 0, 1, 1], ["text"])
    assert A.match_name(A.parse_name(unit), [(sec, A.parse_name(heading))]) is None


def test_exact_heading_beats_a_looser_one():
    names = [
        "Bluffton Complex Aquifer System",
        "Bluffton Complex Aquifer System (over buried valley with some potential)",
    ]
    secs = [(A.Section(h, 1, [0, 0, 1, 1], ["text"]), A.parse_name(h)) for h in names]
    hit = A.match_name(
        A.parse_name("Bluffton Complex (over buried valley with some potential)"), secs
    )
    assert hit[0].heading == names[1] and hit[1] == "heading"


def test_units_from_attrs_num_layer():
    # NUM is the unit column; the polygons' AQ_SYSTEM names each number, and
    # the FGDC name comes after it
    attrs = [
        {"NUM": 0.0, "AQ_SYSTEM": "Unglaciated Southern Hills and Lowlands"},
        {"NUM": 0, "AQ_SYSTEM": "Unglaciated Southern Hills and Lowlands"},
        {"NUM": 6, "AQ_SYSTEM": "Ohio River and Outwash"},
        {"NUM": None, "AQ_SYSTEM": "nothing"},
    ]
    units = A.units_from_attrs(attrs, "NUM", {"0": "Dissected Till and Residuum"})
    assert [(u.code_raw, u.code_norm, u.names) for u in units] == [
        (
            "0",
            "0",
            ("Unglaciated Southern Hills and Lowlands", "Dissected Till and Residuum"),
        ),
        ("6", "6", ("Ohio River and Outwash",)),
    ]


def test_units_from_attrs_name_layer():
    units = A.units_from_attrs(
        [{"AQ_SYTEMS": "Till Veneer"}, {"AQ_SYTEMS": "Bluffton Complex"}], "AQ_SYTEMS"
    )
    assert [(u.code_raw, u.names) for u in units] == [
        ("Bluffton Complex", ("Bluffton Complex",)),
        ("Till Veneer", ("Till Veneer",)),
    ]
    assert all(u.code_norm for u in units)


def test_extract(text_pdf):
    units = [
        A.Unit("0", "0", ("Till Veneer",)),
        A.Unit("11", "11", ("Bluffton Till Subsystem",)),
        A.Unit("12", "12", ("Bluffton Complex",)),
        A.Unit(
            "21", "21", ("Bluffton Complex (over buried valley with some potential)",)
        ),
        A.Unit("3", "3", ("White River and Tributaries Outwash",)),
        # the polygons' name has no heading; the FGDC one does
        A.Unit(
            "8", "8", ("Wabash River Outwash", "Wabash River and Tributaries Outwash")
        ),
        A.Unit("10", "10", ("Bluffton Till",)),  # only its subsystem is described
        A.Unit("99", "99", ()),
    ]
    rows, report = A.extract(text_pdf, units)
    by = {r.unit_code_norm: r for r in rows}
    assert set(by) == {"0", "11", "12", "21", "3", "8"}
    assert by["0"].description == f"{TILL}\n\n{SUSCEPT}"
    assert by["0"].name == "Till Veneer"
    assert (by["0"].page, by["0"].match_method) == (1, "heading")
    assert by["0"].description_source == "pdf_text"
    assert by["11"].description == SUB and by["11"].page == 2
    # the qualified unit has no heading of its own: it takes its system's text
    assert by["21"].description == by["12"].description == COMPLEX
    assert (by["21"].match_method, by["21"].extraction_confidence) == ("base", 0.8)
    assert by["3"].description == by["8"].description == OUTWASH
    assert by["8"].match_method == "combined" and by["8"].name == "Wabash River Outwash"
    assert report["with_description"] == 6 and report["units"] == 8
    assert [(u["code"], u["reason"]) for u in report["unmatched"]] == [
        ("10", "no heading for this name"),
        ("99", "no name for this code"),
    ]
    assert "Coal Mine Spoil Aquifer System" in report["unused_headings"]


def test_cli_local(text_pdf, capsys):
    assert A.main([str(text_pdf), "--names", "Till Veneer; Bluffton Complex"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["unit_code_raw"] for r in out["rows"]] == [
        "Till Veneer",
        "Bluffton Complex",
    ]
    assert out["rows"][0]["heading"] == "Till Veneer Aquifer System"


class _Result:
    rowcount = 3


class _Conn:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((str(sql), params or {}))
        return _Result()


def test_write_rows(text_pdf):
    rows, _ = A.extract(text_pdf, [A.Unit("0", "0", ("Till Veneer",))])
    rows[0].filereference_id = "fr-1"
    conn = _Conn()
    out = A.write_rows(conn, "ds-1", rows)

    sqls = [sql for sql, _ in conn.calls]
    assert (
        "DELETE FROM map_unit" in sqls[0] and conn.calls[0][1]["x"] == "indiana_aqsys"
    )
    insert = next(p for sql, p in conn.calls if "INSERT INTO map_unit" in sql)
    assert (insert["raw"], insert["norm"], insert["src"]) == ("0", "0", "pdf_text")
    assert insert["name"] == "Till Veneer" and insert["frid"] == "fr-1"
    loc = json.loads(insert["loc"])
    assert loc["extractor"] == "indiana_aqsys" and loc["page"] == 1
    assert loc["heading"] == "Till Veneer Aquifer System" and loc["match"] == "heading"
    assert len(loc["bbox"]) == 4 and loc["filereference_id"] == "fr-1"
    # the FGDC rows' name moves out of description, and every row is tagged
    move = next(sql for sql in sqls if "SET name = description" in sql)
    assert "'fgdc_metadata'" in move and "name IS NULL" in move
    tag = next(p for sql, p in conn.calls if "SET unit_kind" in sql)
    assert tag["kind"] == "hydrostratigraphic"
    assert out == {"written": 1, "fgdc_names_moved": 3, "tagged": 3}


# ---------------------------------------------------------------------------
# unit_kind at ingest
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "layers, kind",
    [
        (["UNC_AQSYS_Adams_CO_IN"], "hydrostratigraphic"),
        (["BED_AQSYS_Adams_CO_IN"], "hydrostratigraphic"),
        (["Aquifer Systems"], "hydrostratigraphic"),
        (["MapUnitPolys"], "geologic"),
        (["UNC_AQSYS_Adams_CO_IN", "surficial_geology"], "geologic"),
        ([], "geologic"),
        (None, "geologic"),
    ],
)
def test_unit_kind(layers, kind):
    assert ds.unit_kind(layers) == kind


def test_write_map_units_stores_unit_kind():
    unit = {
        "unit_code_raw": "0",
        "unit_code_norm": "0",
        "unit_code_fold": "0",
        "description": "Till Veneer",
        "source_locator": {"path": "metadata_UNC_AQSYS_Adams_CO_IN.txt", "row": 0},
    }
    for kwargs, kind in (
        ({}, "geologic"),
        ({"unit_kind": "hydrostratigraphic"}, "hydrostratigraphic"),
    ):
        conn = _Conn()
        ing._write_map_units(
            conn,
            "ds-1",
            "fr-1",
            None,
            [unit],
            description_source="fgdc_metadata",
            **kwargs,
        )
        insert = next(p for sql, p in conn.calls if "INSERT INTO map_unit" in sql)
        assert insert["unit_kind"] == kind


def test_main_writes_the_result_to_out(text_pdf, tmp_path, capsys):
    out = tmp_path / "result.json"
    args = [
        str(text_pdf),
        "--names",
        "Till Veneer; Bluffton Complex",
        "--out",
        str(out),
    ]
    assert A.main(args) == 0
    assert capsys.readouterr().out == ""
    assert set(json.loads(out.read_text())) == {"report", "rows"}


@pytest.mark.filterwarnings("ignore:.*found in sys.modules:RuntimeWarning")
def test_run_as_a_script_stops_at_the_egress_cap(monkeypatch, capsys):
    # __main__ runs main() inside s3_cache.exit_on_cap(): the cap's message
    # ends the run, not a traceback.
    import runpy

    import s3_cache

    def over(*a, **kw):
        raise s3_cache.EgressCapExceeded("egress cap reached")

    monkeypatch.setattr(A.connect, "engine_s3_bucket", over)
    monkeypatch.setattr("sys.argv", ["indiana_aqsys.py", "--all", "--dry-run"])
    with pytest.raises(SystemExit) as e:
        runpy.run_module("descriptions.indiana_aqsys", run_name="__main__")
    assert e.value.code == "egress cap reached"
