"""Sidecar unit descriptions inside archives (#5): manifest, scoring,
table / plain-text / FGDC parsers, ingester wiring, remote zip listing and
the FGDC edom report. Fixtures are built on the fly, except the
spreadsheet ones in fixtures/sidecars/ (see make_excel.py there); no network
or DB."""

from __future__ import annotations

import io
import json
import logging
import shutil
import sys
import zipfile
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import pytest
from shapely.geometry import box

from ingest import detect_schema as ds
from ingest import fgdc_edom_report
from ingest import ingest_features as ing
import remote_zip
from ingest import sidecars


UTM = 26910
CODES = ["Qal", "Qc", "Tb", "Tv", "Kgr", "Jm", "Qal?", "Tba"]
EXCEL_FIXTURES = Path(__file__).parent / "fixtures" / "sidecars"


def _shp(path: Path, col: str, codes, **extra) -> Path:
    geoms = [
        box(500_000 + i * 10, 4_500_000, 500_009 + i * 10, 4_500_009)
        for i in range(len(codes))
    ]
    gdf = gpd.GeoDataFrame({col: codes, **extra}, geometry=geoms, crs=UTM)
    pyogrio.write_dataframe(gdf, path)
    return path


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


def test_manifest_kinds(tmp_path):
    _shp(tmp_path / "geo.shp", "UNIT", ["Qal"])
    (tmp_path / "lookup.dbf").write_bytes(b"")  # DBF without a .shp
    (tmp_path / "units.csv").write_text("a,b\n")
    (tmp_path / "units.ods").write_bytes(b"")
    (tmp_path / "readme.txt").write_text("hello\n")
    (tmp_path / "meta.txt").write_text("Identification_Information:\n  Citation:\n")
    (tmp_path / "meta.xml").write_text("<metadata><idinfo/></metadata>")
    (tmp_path / "other.xml").write_text("<config/>")
    (tmp_path / "map.pdf").write_bytes(b"%PDF")
    (tmp_path / "dem.tif").write_bytes(b"")
    cov = tmp_path / "cov"
    cov.mkdir()
    (cov / "pal.adf").write_bytes(b"x" * 10)
    (cov / "arc.adf").write_bytes(b"x" * 5)

    kinds = {m.path: m.kind for m in sidecars.build_manifest(tmp_path)}
    assert kinds["geo.shp"] == "shp" and kinds["geo.dbf"] == "shp"
    assert kinds["lookup.dbf"] == "dbf_without_shp"
    assert kinds["units.csv"] == "csv" and kinds["units.ods"] == "ods"
    assert kinds["readme.txt"] == "txt"
    assert kinds["meta.txt"] == "xml-fgdc" and kinds["meta.xml"] == "xml-fgdc"
    assert kinds["other.xml"] == "xml"
    assert kinds["map.pdf"] == "pdf" and kinds["dem.tif"] == "raster"
    assert kinds["cov"] == "coverage-dir" and "cov/pal.adf" not in kinds
    assert (
        next(m for m in sidecars.build_manifest(tmp_path) if m.path == "cov").size == 15
    )


# ---------------------------------------------------------------------------
# Lookup tables
# ---------------------------------------------------------------------------


def test_lookup_csv_with_generic_headers_and_inferred_unit_column(tmp_path):
    d = tmp_path / "pub"
    d.mkdir()
    # No known family: polygon carries the code in 'SYMB', next to a name column.
    _shp(d / "map_polys.shp", "SYMB", CODES, AREA=[str(i) for i in range(len(CODES))])
    long = "Gravel, sand and silt deposited by modern streams. " * 10
    pd.DataFrame(
        {
            "Map Symbol": CODES[:-1],
            "Unit Name": [f"Unit {c}" for c in CODES[:-1]],
            "Age": ["Holocene"] * 7,
            "Description": [long] + ["short"] * 6,
        }
    ).to_csv(d / "units_lookup.csv", index=False)
    # A field dictionary mentions none of the codes and must not win.
    pd.DataFrame({"Field": ["SYMB", "AREA"], "Meaning": ["symbol", "area"]}).to_csv(
        d / "field_defs.csv", index=False
    )

    res = ing.ingest_local([d])
    assert res.selection.family is None
    assert res.unit_column == "SYMB"
    [sc] = [s for s in res.sidecars if s.description_source == "lookup_table"]
    assert sc.path == "units_lookup.csv" and sc.kind == "table"
    # "Qal?" normalises to "Qal" (queried, #7): 7 distinct codes, Tba undescribed.
    assert sc.coverage == pytest.approx(6 / 7)
    qal = next(u for u in sc.units if u["unit_code_norm"] == "Qal")
    assert qal["name"] == "Unit Qal" and qal["age_text"] == "Holocene"
    assert len(qal["description"]) > 254
    assert qal["source_locator"] == {
        "path": "units_lookup.csv",
        "table": "units_lookup",
        "row": 0,
    }


def test_dbf_lookup_table_uses_family_crosswalk(tmp_path):
    codes = ["Qal", "Tb", "Kgr"]
    d = tmp_path / "pub"
    d.mkdir()
    _shp(d / "polys.shp", "UnitSymbol", codes)
    pyogrio.write_dataframe(
        pd.DataFrame(
            {
                "UnitSymbol": codes,
                "UnitName": ["Alluvium", "Basalt", "Granite"],
                "Descriptio": ["d1", "d2", "d3"],
                "Composition": ["sand", "basalt", "granite"],
            }
        ),
        d / "units_tbl.dbf",
        driver="ESRI Shapefile",
    )
    res = ing.ingest_local([d])
    [sc] = [s for s in res.sidecars if s.description_source == "lookup_table"]
    tb = next(u for u in sc.units if u["unit_code_norm"] == "Tb")
    assert tb["name"] == "Basalt" and tb["geomaterial"] == "basalt"


def test_lookup_table_keeps_geomaterial_confidence_separate():
    df = pd.DataFrame(
        {
            "Symbol": ["Qal", "Tb"],
            "Name": ["Alluvium", "Basalt"],
            "GeoMaterial": ["Alluvial sediment", "Mafic-composition lava flows"],
            "GeoMaterialConfidence": ["High", "Medium"],
        }
    )
    [qal, tb] = sidecars._table_units(df, "Symbol", "units.csv", "units")
    assert (qal["geomaterial"], qal["geomaterial_confidence"]) == (
        "Alluvial sediment",
        "High",
    )
    assert (tb["geomaterial"], tb["geomaterial_confidence"]) == (
        "Mafic-composition lava flows",
        "Medium",
    )


def test_code_list_without_text_is_not_a_sidecar(tmp_path):
    d = tmp_path / "pub"
    d.mkdir()
    _shp(d / "polys.shp", "UNIT", CODES)
    pd.DataFrame({"UNIT": CODES, "COLOR": ["1"] * 8}).to_csv(
        d / "colors.csv", index=False
    )
    assert not ing.ingest_local([d]).sidecars


def test_family_lookup_table_is_not_searched_again(tmp_path):
    # NPS GRI: the family's own <park>unit table is a lookup_table.
    d = tmp_path / "gri"
    d.mkdir()
    _shp(d / "dinoglg.shp", "GLG_SYM", ["Qal", "Tb"])
    pd.DataFrame({"GLG_SYM": ["Qal", "Tb"], "GLG_NAME": ["a", "b"]}).to_csv(
        d / "dinounit.csv", index=False
    )
    pd.DataFrame({"GLG_SYM": ["Qal", "Tb"], "Description": ["other", "copy"]}).to_csv(
        d / "copy.csv", index=False
    )
    res = ing.ingest_local([d])
    assert res.selection.family.name == "nps_gri" and len(res.units) == 2
    assert not [s for s in res.sidecars if s.description_source == "lookup_table"]


def test_lookup_table_is_searched_when_family_units_come_from_polygons(tmp_path):
    # UGS: the family's units are 'attribute' rows, so its lookup table,
    # under any name, is still looked for.
    d = tmp_path / "ugs"
    d.mkdir()
    _shp(d / "A_GeologicUnits.shp", "UnitSymbol", ["Qal", "Tb"], UnitName=["a", "b"])
    pd.DataFrame(
        {"UnitSymbol": ["Qal", "Tb"], "UnitName": ["a", "b"], "Description": ["x", "y"]}
    ).to_csv(d / "A_GIS_attributes.csv", index=False)
    res = ing.ingest_local([d])
    assert res.selection.family.name == "ugs"
    assert {u["description_source"] for u in res.units} == {"attribute"}
    (sc,) = [s for s in res.sidecars if s.description_source == "lookup_table"]
    assert sc.path == "A_GIS_attributes.csv" and len(sc.units) == 2


@pytest.mark.parametrize(
    "raw",
    [
        # UGS M-298DM: '|'-delimited.
        b"OBJECTID|UnitSymbol|UnitName|Description\r\n"
        b"1|Qal|Alluvium|Sand, silt, and clay.\r\n2|Tb|Basalt|Dark lava.\r\n",
        # UGS Saltair NE / OFR-698DR: a title banner and bare-CR line endings;
        # a short row is padded, not dropped.
        b"Geologic map of X - GeologicUnits table,,,\r,,,\r"
        b'UnitRank,UnitSymbol,UnitName,Description\r1,Qal,Alluvium,"Sand, silt, and clay."\r'
        b"2,Tb,Basalt,Dark lava.\r3,Tv\r",
    ],
)
def test_csv_lookup_table_layouts(tmp_path, raw):
    p = tmp_path / "Map_GISattributes.csv"
    p.write_bytes(raw)
    ((name, df),) = sidecars._read_tables(p, "csv")
    assert name == "Map_GISattributes"
    assert {"UnitSymbol", "UnitName", "Description"} <= set(df.columns)
    rows = df.set_index("UnitSymbol")
    assert rows.loc["Qal", "Description"] == "Sand, silt, and clay."
    assert rows.loc["Tb", "UnitName"] == "Basalt"


@pytest.mark.parametrize("ext", ["xls", "xlsx", "ods"])
def test_excel_lookup_table(tmp_path, ext):
    # CGS RGM layout (#90): the gdb polygons carry PTYPE, the descriptions
    # only live in *_Description_of_Map_Units.xls next to it.
    codes = ["af", "Qal", "Qt", "Tv", "Kgr", "Jm"]
    d = tmp_path / "pub"
    (d / "shapefiles").mkdir(parents=True)
    _shp(d / "geo_poly.shp", "PTYPE", codes + ["Qal"])
    shutil.copy(
        EXCEL_FIXTURES / f"dmu.{ext}",
        d / "shapefiles" / f"Basin_Description_of_Map_Units.{ext}",
    )

    res = ing.ingest_local([d])
    assert res.selection.family.name == "cgs_geo_poly" and res.unit_column == "PTYPE"
    [sc] = [s for s in res.sidecars if s.description_source == "lookup_table"]
    assert sc.path == f"shapefiles/Basin_Description_of_Map_Units.{ext}"
    assert sc.kind == "table" and sc.coverage == 1.0 and len(sc.units) == 6
    tv = next(u for u in sc.units if u["unit_code_norm"] == "Tv")
    assert (tv["name"], tv["age_text"]) == ("Andesite flows", "Miocene")
    assert tv["description"].startswith("Dark grey porphyritic andesite")
    assert tv["source_locator"] == {"path": sc.path, "table": "geo_poly_sum", "row": 3}

    # The --local report counts the rows process_one writes: the sidecar's,
    # then the family's code-only attribute rows (geo_poly has no name column).
    units = ing.local_units(res)
    assert len(units) == 12
    assert all(u["description"] for u in units[:6]) and not any(
        u["name"] for u in units[6:]
    )
    cov = ing.local_coverage(res)
    assert (cov["codes_in_features"], cov["codes_with_description"]) == (6, 6)


def test_sheet_header_below_title_banner():
    # GeMS Geologic Names Check report: title, help line, blank row and
    # column-group labels above the real header.
    blank = [""] * 6
    grid = pd.DataFrame(
        [
            ["Geologic Names Check report: X.gdb\\DescriptionOfMapUnits"] + blank[1:],
            ["How do I fill out this report?"] + blank[1:],
            blank,
            ["DMU Contents", "", "", "Geolex Results", "", ""],
            ["HierarchyKey", "MapUnit", "Name", "Age", "Name", ""],
            ["01-01", "Qal", "Alluvium", "Holocene", "", ""],
        ]
    )
    t = sidecars._sheet_table(grid)
    assert list(t.columns) == [
        "HierarchyKey",
        "MapUnit",
        "Name",
        "Age",
        "Name.1",
        "Unnamed: 5",
    ]
    assert t.to_dict(orient="records")[0]["MapUnit"] == "Qal" and len(t) == 1
    # A header in row 0 stays there.
    t = sidecars._sheet_table(pd.DataFrame([["PTYPE", "Name"], ["Qal", "Alluvium"]]))
    assert list(t.columns) == ["PTYPE", "Name"] and len(t) == 1


def test_gems_keyed_lookup_table_keeps_hierarchy_key(tmp_path):
    # The GeMS crosswalk maps HierarchyKey too; _unit used to reject it with
    # a TypeError, which dropped every sidecar of the dataset.
    pd.DataFrame(
        {
            "HierarchyKey": ["1-1", "1-2"],
            "MapUnit": ["Qal", "Tb"],
            "Name": ["Alluvium", "Basalt"],
            "Age": ["Holocene", "Miocene"],
        }
    ).to_csv(tmp_path / "names.csv", index=False)
    [sc] = sidecars.find_sidecar_units(
        tmp_path, pd.DataFrame({"MapUnit": ["Qal", "Tb"]})
    )
    tb = next(u for u in sc.units if u["unit_code_norm"] == "Tb")
    assert (tb["name"], tb["age_text"], tb["hierarchy_key"]) == (
        "Basalt",
        "Miocene",
        "1-2",
    )


def test_missing_excel_reader_warns_once(tmp_path, monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "python_calamine", None)  # import fails
    monkeypatch.setattr(sidecars, "_excel_reader_warned", False)
    paths = [
        shutil.copy(EXCEL_FIXTURES / f"dmu.{ext}", tmp_path / f"dmu.{ext}")
        for ext in ("xls", "xlsx", "ods")
    ]
    with caplog.at_level(logging.INFO, logger="ingest.sidecars"):
        for p in paths:
            assert sidecars._read_tables(Path(p), Path(p).suffix[1:]) == []
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "python-calamine" in warnings[0].getMessage()


def test_local_units_follow_source_rank(tmp_path):
    # Attribute-family units rank below a lookup-table sidecar, as in
    # map_unit_best, so the sidecar row is the one coverage matches.
    fam = next(f for f in ds.FAMILIES if f.attribute_columns)
    res = ing.IngestResult(
        features=None,
        selection=ds.Selection(
            group=None, family=fam, polygon=None, contacts=None, unit_table=None
        ),
        units=[
            {
                "unit_code_norm": "Qal",
                "description": None,
                "description_source": "attribute",
            }
        ],
        source_crs=None,
        unit_column="UNIT",
        origin=None,
        root=tmp_path,
        sidecars=[
            sidecars.SidecarUnits(
                "lookup_table",
                "u.csv",
                "table",
                "UNIT",
                1.0,
                [{"unit_code_norm": "Qal", "description": "x"}],
            )
        ],
    )
    assert [u["description"] for u in ing.local_units(res)] == ["x", None]


def test_local_units_put_described_rows_first(tmp_path):
    # As map_unit_best since migration 018: an undescribed lookup_table row
    # (GRI <park>unit) gives way to a described row from a lower-ranked source.
    fam = ds.FAMILY_BY_NAME["nps_gri"]
    res = ing.IngestResult(
        features=None,
        selection=ds.Selection(
            group=None, family=fam, polygon=None, contacts=None, unit_table=None
        ),
        units=[
            {"unit_code_norm": "Qal", "description": None},
            {"unit_code_norm": "Tb", "description": ""},
        ],
        source_crs=None,
        unit_column="GLG_SYM",
        origin=None,
        root=tmp_path,
        sidecars=[
            sidecars.SidecarUnits(
                "fgdc_metadata",
                "m.xml",
                "edom",
                "GLG_SYM",
                1.0,
                [{"unit_code_norm": "Qal", "description": "x"}],
            )
        ],
    )
    assert [(u["unit_code_norm"], u["description"]) for u in ing.local_units(res)] == [
        ("Qal", "x"),
        ("Qal", None),
        ("Tb", ""),
    ]


# ---------------------------------------------------------------------------
# Plain text
# ---------------------------------------------------------------------------

BENED_TEXT = """\
GEOLOGIC MAP OF THE BENEDICT QUADRANGLE

DESCRIPTION OF MAP UNITS

Qal  Alluvium (Holocene)--Gravel, sand, silt and clay in stream valleys;
     generally less than 3 m thick.

Qc   Colluvium (Pleistocene)--Poorly sorted angular debris on slopes.
Tb   Basalt. Dark-gray, fine-grained flows.
     Columnar jointing common.
Tv:  Volcanic rocks, undivided
Kgr - Granite (Cretaceous)--Coarse pink granite.
Jm   Mudstone

REFERENCES

Smith, J., 1990, Tb and Qal in Maryland: some journal.
"""


def test_parse_text_units_splits_on_code_lines():
    paras = sidecars.parse_text_units(BENED_TEXT, set(CODES))
    assert set(paras) == {"Qal", "Qc", "Tb", "Tv", "Kgr", "Jm"}
    assert (
        paras["Tb"][1]
        == "Basalt. Dark-gray, fine-grained flows. Columnar jointing common."
    )
    assert paras["Qal"][1].endswith("generally less than 3 m thick.")
    assert "Smith" not in paras["Jm"][1]  # heading ends the last unit
    assert paras["Qal"][0] == 5


def test_plain_text_dmu_matches_at_least_90_percent(tmp_path):
    codes = ["Qal", "Qc", "Tb", "Tv", "Kgr", "Jm"]
    d = tmp_path / "bened"
    (d / "Geologic_text").mkdir(parents=True)
    _shp(d / "bened_geo83.shp", "PTYPE", codes)
    (d / "Geologic_text" / "bened_text.txt").write_text(BENED_TEXT)
    res = ing.ingest_local([d])
    [sc] = res.sidecars
    assert sc.kind == "text" and sc.path == "Geologic_text/bened_text.txt"
    assert sc.coverage >= 0.9
    qal = next(u for u in sc.units if u["unit_code_norm"] == "Qal")
    assert qal["name"] == "Alluvium" and qal["age_text"] == "Holocene"
    assert qal["source_locator"]["line"] == 5
    assert qal["extraction_confidence"] == 0.8


def test_text_without_codes_is_ignored(tmp_path):
    d = tmp_path / "pub"
    d.mkdir()
    _shp(d / "polys.shp", "UNIT", CODES)
    (d / "GISDescription.txt").write_text("This archive holds 13 e00 files.\nLayers:\n")
    assert not ing.ingest_local([d]).sidecars


# ---------------------------------------------------------------------------
# FGDC
# ---------------------------------------------------------------------------

FGDC_XML = """<?xml version="1.0"?>
<metadata><idinfo/><eainfo><detailed>
  <attr><attrlabl>AREA</attrlabl></attr>
  <attr><attrlabl>PTYPE</attrlabl>
    <attrdomv><edom><edomv>Qal</edomv><edomvd>Alluvium: sand and
       gravel</edomvd></edom></attrdomv>
    <attrdomv><edom><edomv>Tb</edomv><edomvd>Basalt</edomvd></edom></attrdomv>
    <attrdomv><edom><edomv>Kgr</edomv><edomvd>Granite</edomvd></edom></attrdomv>
  </attr>
</detailed></eainfo></metadata>
"""

FGDC_TXT = """Identification_Information:
Entity_and_Attribute_Information:
  Detailed_Description:
    Attribute:
      Attribute_Label: AREA
      Attribute_Definition: area
    Attribute:
      Attribute_Label: PTYPE
      Attribute_Domain_Values:
        Enumerated_Domain:
          Enumerated_Domain_Value: Qal
          Enumerated_Domain_Value_Definition: Alluvium: sand
            and gravel
          Enumerated_Domain_Value_Definition_Source: author
        Enumerated_Domain:
          Enumerated_Domain_Value: Tb
          Enumerated_Domain_Value_Definition: Basalt
"""


def test_parse_fgdc_domains_xml_and_text():
    x = sidecars.parse_fgdc_domains(FGDC_XML)
    assert x["AREA"] == []
    assert x["PTYPE"][0] == ("Qal", "Alluvium: sand and gravel")
    t = sidecars.parse_fgdc_domains(FGDC_TXT)
    assert t["AREA"] == []
    assert t["PTYPE"] == [("Qal", "Alluvium: sand and gravel"), ("Tb", "Basalt")]


def test_fgdc_edom_becomes_fgdc_metadata_units(tmp_path):
    d = tmp_path / "pub"
    d.mkdir()
    _shp(d / "geo_polygons.shp", "PTYPE", ["Qal", "Tb", "Kgr", "Jm"])
    (d / "geo.met").write_text(FGDC_XML)
    res = ing.ingest_local([d])
    [sc] = res.sidecars
    assert sc.description_source == "fgdc_metadata" and sc.coverage == 0.75
    assert sc.units[1]["description"] == "Basalt"
    assert sc.units[1]["source_locator"] == {
        "path": "geo.met",
        "attribute": "PTYPE",
        "row": 1,
    }


def test_edom_report_counts_unit_domains():
    s = fgdc_edom_report.scan_text(FGDC_TXT, "a.zip", "m.txt")
    assert (s.attributes, s.attributes_with_edom, s.unit_attribute) == (2, 1, "PTYPE")
    assert s.unit_edom_with_definitions == 2
    empty = fgdc_edom_report.scan_text(
        "Identification_Information:\n", "b.zip", "m.txt"
    )
    summary = fgdc_edom_report.summarize([s, empty])
    assert (
        summary["fgdc_files"] == 2 and summary["files_with_unit_edom_definitions"] == 1
    )


# ---------------------------------------------------------------------------
# DB writes
# ---------------------------------------------------------------------------


class _RecordingConn:
    def __init__(self):
        self.calls = []

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))


def test_write_sidecar_units_with_own_source():
    units = sidecars.parse_text_units(BENED_TEXT, {"Qal", "Tb"})
    rows = [
        sidecars._unit(c, description=p, locator={"path": "t.txt", "row": i})
        for i, (c, (_, p, _t)) in enumerate(units.items())
    ]
    conn = _RecordingConn()
    ing._write_map_units(
        conn,
        "ds",
        "fr",
        None,
        rows,
        description_source="lookup_table",
        schema_family=None,
    )
    assert conn.calls[0][1]["src"] == "lookup_table"
    inserts = [p for sql, p in conn.calls if "INSERT INTO map_unit" in sql]
    assert {p["unit_code_norm"] for p in inserts} == {"Qal", "Tb"}
    assert all(
        p["schema_family"] is None and p["extraction_confidence"] == 1.0
        for p in inserts
    )
    assert json.loads(inserts[0]["source_locator"])["path"] == "t.txt"


def test_write_archive_members():
    conn = _RecordingConn()
    ing._write_archive_members(conn, "fr", [sidecars.Member("a/b.csv", 10, "csv")])
    assert "DELETE FROM archive_member" in conn.calls[0][0]
    assert conn.calls[1][1] == {
        "id": "fr",
        "path": "a/b.csv",
        "size": 10,
        "kind": "csv",
    }


# ---------------------------------------------------------------------------
# Remote zip (HTTP Range)
# ---------------------------------------------------------------------------


class _Resp:
    def __init__(self, status, content=b"", headers=None, url="http://x/a.zip"):
        self.status_code, self.content, self.headers, self.url = (
            status,
            content,
            headers or {},
            url,
        )

    def raise_for_status(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class _RangeServer:
    """Serves ``blob`` honouring ``Range: bytes=a-b``; counts requests."""

    def __init__(self, blob: bytes, ranges=True):
        self.blob, self.ranges, self.requests = blob, ranges, 0

    def get(self, url, headers=None, **kw):
        self.requests += 1
        rng = (headers or {}).get("Range")
        if not (rng and self.ranges):
            return _Resp(200, self.blob)
        a, b = rng.split("=")[1].split("-")
        a, b = int(a), min(int(b), len(self.blob) - 1)
        return _Resp(
            206,
            self.blob[a : b + 1],
            {"Content-Range": f"bytes {a}-{b}/{len(self.blob)}"},
        )


def _big_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("db/basemap.tif", b"\0" * 3_000_000)
        zf.writestr("db/units.csv", "UnitSymbol,Description\nQal,Alluvium\n")
        zf.writestr("db/geo.shp", b"x")
        zf.writestr("db/geo.dbf", b"x")
        zf.writestr("db/lookup.dbf", b"x")
        zf.writestr("../evil.txt", b"x")
    return buf.getvalue()


def test_remote_zip_lists_central_directory_in_few_requests():
    srv = _RangeServer(_big_zip())
    members = remote_zip.list_members("http://x/a.zip", srv)
    kinds = {m.path: m.kind for m in members}
    assert kinds["db/basemap.tif"] == "raster" and kinds["db/units.csv"] == "csv"
    assert kinds["db/geo.dbf"] == "shp" and kinds["db/lookup.dbf"] == "dbf_without_shp"
    assert srv.requests <= 3
    side = {m.path for m in remote_zip.sidecar_members(members)}
    assert "db/units.csv" in side and "db/basemap.tif" not in side


def test_remote_zip_extracts_only_named_members(tmp_path):
    blob = _big_zip()
    srv = _RangeServer(blob)
    out = remote_zip.extract_members(
        "http://x/a.zip", ["db/units.csv", "../evil.txt"], tmp_path / "out", srv
    )
    assert [p.name for p in out] == ["units.csv"]
    assert "Qal,Alluvium" in out[0].read_text()
    assert not (tmp_path / "evil.txt").exists()
    assert srv.requests <= 4  # never pulled the 3 MB raster


def test_remote_zip_requires_range_support():
    with pytest.raises(remote_zip.RangeNotSupported):
        remote_zip.list_members(
            "http://x/a.zip", _RangeServer(_big_zip(), ranges=False)
        )


# ---------------------------------------------------------------------------
# Layouts seen in the real MD BENED 2002 archive
# ---------------------------------------------------------------------------

BRACKET_TEXT = """[Qal]\r
Alluvium\r
\r
Interbedded sand, gravel, and silt-clay.\r
\r
Alluvium underlies stream channels.\r
\r
\r
[Tcsm]\r
Choptank and St. Marys Formations (undifferentiated)\r
\r
Sand, sandy clay, and clay.\r
"""


def test_bracketed_code_with_title_line_and_water_excluded(tmp_path):
    d = tmp_path / "bened"
    d.mkdir()
    # 'Water' polygons are not a map unit: 2/2 units covered, not 2/3.
    _shp(d / "geo_polys.shp", "UNIT_LABEL", ["Qal", "Tcsm", "Water"])
    (d / "bened_text.txt").write_text(BRACKET_TEXT)
    [sc] = ing.ingest_local([d]).sidecars
    assert sc.coverage == 1.0
    qal, tcsm = sc.units
    assert qal["name"] == "Alluvium"
    assert qal["description"] == (
        "Interbedded sand, gravel, and silt-clay. Alluvium underlies stream channels."
    )
    assert tcsm["name"] == "Choptank and St. Marys Formations (undifferentiated)"


def test_integer_code_columns_are_candidates():
    # USGS DS 425 (#94): UNIT_CODE is int32 (11, 12, 321, ...).
    df = pd.DataFrame(
        {
            "UNIT_CODE": pd.array([11, 12, 321, 11, 12, 321], dtype="int32"),
            "OBJECTID": range(1, 7),  # one value per feature: an ID
            "Shape_Area": [1.5, 2.0, 3.0, 1.5, 2.0, 3.0],  # a measurement
            "MIN_AGE": ["Holocene", "late Pleistocene"] * 3,
        }
    )
    # MIN_AGE is an attribute of the units, never their key (DS 424, #14).
    assert sidecars.feature_code_sets(df) == {"UNIT_CODE": {"11", "12", "321"}}
    assert sidecars.feature_code_sets(df, "min_age") == {
        "MIN_AGE": {"Holocene", "late Pleistocene"}
    }
    # A unit column the family names is used even when its values don't repeat.
    assert sidecars.feature_code_sets(df, "objectid") == {
        "OBJECTID": {str(i) for i in range(1, 7)}
    }


DS425_FGDC = """<?xml version="1.0"?>
<metadata><idinfo/><eainfo><detailed>
  <attr><attrlabl>UNIT_CODE</attrlabl></attr>
  <attr><attrlabl>MIN_AGE</attrlabl>
    <attrdomv><edom><edomv>Holocene</edomv><edomvd>The last 11,700 years</edomvd></edom></attrdomv>
    <attrdomv><edom><edomv>late Pleistocene</edomv>
      <edomvd>About 129,000 to 11,700 years ago</edomvd></edom></attrdomv>
  </attr>
</detailed></eainfo></metadata>
"""


def test_integer_unit_codes_match_dmu_sheet_over_small_fgdc_domain(tmp_path):
    # USGS DS 425 (#94), shapefile release: the DMU sheet keys the integer
    # UNIT_CODE as text and leaves out 985. The FGDC metadata has only a
    # 2-value domain, for MIN_AGE, and covers it fully. 6 of 7 codes
    # described must beat 2 of 2.
    codes = [11, 12, 101, 211, 321, 322, 985]
    d = tmp_path / "USGS_DS_425_SHAPES"
    d.mkdir()
    _shp(
        d / "Surficial_materials.shp",
        "UNIT_CODE",
        codes * 2,
        MIN_AGE=["Holocene", "late Pleistocene"] * len(codes),
        Shape_Area=[1000.5 + i for i in range(2 * len(codes))],
    )
    (d / "Surficial_materials.shp.xml").write_text(DS425_FGDC)
    parent = "Eolian sediments -- silt- and sand-sized sediment deposited by wind. " * 3
    pd.DataFrame(
        {
            "UNIT_CODE": [str(c) for c in codes[:-1]] + ["999"],
            "MapUnitDescription": [f"Unit {c} sediments." for c in codes[:-1]]
            + ["Water"],
            # Longer than the units' own text, and blank for some units.
            "ParentMapUnitDescription": ["", "", "", parent, parent, parent, ""],
        }
    ).to_csv(d / "DS_425_MapUnitAndLineDescriptions.csv", index=False)

    res = ing.ingest_local([d])
    assert res.unit_column == "UNIT_CODE"
    [sc] = res.sidecars
    assert (sc.description_source, sc.unit_column) == ("lookup_table", "UNIT_CODE")
    assert sc.coverage == pytest.approx(6 / 7)
    u321 = next(u for u in sc.units if u["unit_code_norm"] == "321")
    assert u321["description"] == "Unit 321 sediments."
    cov = ing.local_coverage(res)
    assert (cov["codes_in_features"], cov["codes_with_description"]) == (7, 6)
    assert cov["unmatched_codes"] == ["985"]


GMNA_FGDC = """<?xml version="1.0"?>
<metadata><idinfo/><eainfo><detailed>
  <attr><attrlabl>UNIT_ABBREV</attrlabl></attr>
  <attr><attrlabl>ROCKTYPE</attrlabl>
    <attrdomv><edom><edomv>Sedimentary</edomv><edomvd>A rock resulting from the
      consolidation of loose sediment.</edomvd></edom></attrdomv>
    <attrdomv><edom><edomv>Volcanic</edomv><edomvd>An extrusive igneous rock.</edomvd></edom></attrdomv>
  </attr>
  <attr><attrlabl>MIN_AGE</attrlabl>
    <attrdomv><edom><edomv>Quaternary</edomv><edomvd>The last period.</edomvd></edom></attrdomv>
    <attrdomv><edom><edomv>Miocene</edomv><edomvd>An epoch of the Neogene.</edomvd></edom></attrdomv>
    <attrdomv><edom><edomv>Cretaceous</edomv><edomvd>A period.</edomvd></edom></attrdomv>
  </attr>
  <attr><attrlabl>MIN_MAX_RELATE</attrlabl>
    <attrdomv><edom><edomv>And</edomv><edomvd>Subunits of both ages.</edomvd></edom></attrdomv>
    <attrdomv><edom><edomv>Thru</edomv><edomvd>Ages range from MIN_AGE to MAX_AGE.</edomvd></edom></attrdomv>
  </attr>
</detailed></eainfo></metadata>
"""


def test_fgdc_domain_of_an_age_or_class_attribute_never_picks_the_unit_column(tmp_path):
    # USGS DS 424 (#14): the FGDC metadata enumerates ROCKTYPE, MIN_AGE and
    # MIN_MAX_RELATE, and not the unit symbol. Each of them covers its own
    # column fully, but none of them lists the map's units.
    d = tmp_path / "pub"
    d.mkdir()
    n = 6
    _shp(
        d / "geo_polys.shp",
        "SYMBOL",
        ["Q", "Tmv", "Ks", "Q", "Tmv", "Ks"],
        ROCKTYPE=["Sedimentary", "Volcanic", "Sedimentary"] * 2,
        MIN_AGE=["Quaternary", "Miocene", "Cretaceous"] * 2,
        AGE_RELATE=["And", "Thru"] * (n // 2),
    )
    (d / "geo_polys.shp.xml").write_text(GMNA_FGDC)
    res = ing.ingest_local([d])
    assert res.sidecars == []
    assert res.unit_column is None


@pytest.mark.parametrize(
    "name, hit",
    [
        ("MIN_AGE", True),
        ("max_age", True),
        ("AgeMin", True),
        ("Age_Max", True),
        ("YOUNGEST_AGE", True),
        ("PERIOD", True),
        ("AGE_UNCERT", True),
        ("UNIT_UNCER", True),
        ("AGE_RELATE", True),
        ("map_confidence", True),
        ("AGE", False),
        ("UNIT", False),
        ("relateid", False),
        ("PTYPE", False),
        ("LithCode", False),
    ],
)
def test_non_unit_column_names(name, hit):
    assert bool(sidecars.NON_UNIT_COLUMN_RE.match(name)) is hit


def test_list_valued_columns_are_skipped():
    import numpy as np

    df = pd.DataFrame(
        {"UNIT": ["Qal", "Tb"], "ARCS": [np.array([1, 2]), np.array([3])]}
    )
    assert set(sidecars.feature_code_sets(df)) == {"UNIT"}


# ---------------------------------------------------------------------------
# Maryland GS (#40): geologic-text PDFs, overlay labels
# ---------------------------------------------------------------------------

MGS_FIXTURES = Path(__file__).parent / "fixtures" / "mgs"
MIDDL_CODES = {
    "Jd",
    "Ch",
    "Cwo",
    "Cwm",
    "Cwb",
    "CZlc",
    "CZlp",
    "Zcm",
    "Zcr",
    "Zcrf",
    "Zcrp",
    "Ygt",
}


def test_parse_pdf_units_mgs_geologic_text():
    lines = sidecars.pdf_lines(MGS_FIXTURES / "middl_gtext.pdf")
    found = sidecars.parse_pdf_units(lines, MIDDL_CODES)
    assert set(found) == MIDDL_CODES  # 'Qal' etc. are in the text but not on the map
    ch = found["Ch"]  # '[\h]' in the AGES font
    assert (ch.name, ch.age) == ("Harpers Formation", "Cambrian")
    assert ch.description.startswith(
        "Brownish gray to dark greenish gray, silty phyllitic shale"
    )
    # The parent Weverton Formation (bold, no code) ends Ch.
    assert ch.description.endswith("(Brezinski, 1992).")
    assert "Weverton" not in ch.description
    assert (found["CZlc"].name, found["CZlc"].age) == (
        "Conglomerate",
        "Late Proterozoic? – Cambrian?",
    )
    # '[Zcr] [Zcrf] [Zcrp]' share one entry.
    assert {found[c].name for c in ("Zcr", "Zcrf", "Zcrp")} == {"Metarhyolite"}
    assert found["Zcr"].description == found["Zcrp"].description
    # A compound word broken after its hyphen keeps the hyphen.
    assert "quartz-microcline-plagioclase" in found["Ygt"].description
    assert ch.page == 1 and found["Ygt"].page > 1


def test_pdf_geologic_text_is_a_lookup_sidecar(tmp_path):
    d = tmp_path / "MIDDL_2005_1"
    (d / "Geologic_text").mkdir(parents=True)
    _shp(d / "middl_geo.shp", "UNIT_LABEL", sorted(MIDDL_CODES))
    shutil.copy(
        MGS_FIXTURES / "middl_gtext.pdf", d / "Geologic_text" / "middl_gtext.pdf"
    )
    [sc] = ing.ingest_local([d]).sidecars
    assert (sc.description_source, sc.kind, sc.path) == (
        "lookup_table",
        "pdf",
        "Geologic_text/middl_gtext.pdf",
    )
    assert sc.coverage == 1.0 and sc.unit_column == "UNIT_LABEL"
    jd = next(u for u in sc.units if u["unit_code_norm"] == "Jd")
    assert jd["name"] == "Diabase dike(s)" and jd["age_text"] == "Jurassic"
    assert jd["description"].startswith("Dark gray to black, fine-grained diabase")
    assert set(jd["source_locator"]) == {"path", "page", "line", "row"}
    assert jd["extraction_confidence"] == 0.8


def _text_pdf(path: Path, lines: list[str]) -> Path:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    for i, t in enumerate(lines):
        page.insert_text((72, 72 + 14 * i), t, fontsize=10)
    doc.save(path)
    return path


def test_pdf_without_bracketed_codes_is_not_a_sidecar(tmp_path):
    # Bare codes on their own lines are how map plates lay out legend boxes
    # and cross sections; reading them as a DMU gave garbage.
    d = tmp_path / "pub"
    d.mkdir()
    _shp(d / "polys.shp", "UNIT", ["Qal", "Tb"])
    _text_pdf(
        d / "plate2.pdf", ["Qal", "Alluvium", "6500 7000 9500", "Tb", "Basalt", "Feet"]
    )
    assert not ing.ingest_local([d]).sidecars


def test_big_pdf_is_not_read_as_a_sidecar(tmp_path, monkeypatch):
    d = tmp_path / "pub"
    d.mkdir()
    _shp(d / "polys.shp", "UNIT", ["Qal", "Tb"])
    _text_pdf(
        d / "dmu.pdf",
        ["[Qal]", "Alluvium", "Sand and gravel.", "[Tb]", "Basalt", "Dark flows."],
    )
    assert ing.ingest_local([d]).sidecars  # small: read
    monkeypatch.setattr(sidecars, "MAX_PDF_BYTES", 100)
    assert not ing.ingest_local([d]).sidecars  # a map sheet's size: left to #6


# ---------------------------------------------------------------------------
# Alaska DGGS (#17): codesets, unit tables typeset as PDF tables
# ---------------------------------------------------------------------------

DGGS_FIXTURES = Path(__file__).parent / "fixtures" / "dggs"
ENG_GEO_CODES = [
    "A1",
    "A2",
    "A3",
    "A4",
    "A5",
    "A6",
    "F",
    "C",
    "E1",
    "E2",
    "G1",
    "G2",
    "G3",
    "L1",
    "L2",
    "P",
    "B",
]


def test_pdf_tables_rotated_codeset_page():
    # PIR 2008-3B: one landscape page (/Rotate 90) under a '/* CODESET */'
    # banner row. Table.extract() interleaves its lines' characters.
    [(name, df)] = sidecars.pdf_tables(DGGS_FIXTURES / "PIR2008-3B_codeset.pdf")
    assert name == "page 1 table 1"
    assert list(df.columns)[:3] == [
        "Map Unit",
        "Component Geologic Units*",
        "Surface drainage",
    ]
    assert df["Map Unit"].tolist() == ENG_GEO_CODES
    a1 = df.iloc[0]
    assert a1["Component Geologic Units*"] == "Qa, Qaa"
    assert a1["Surface drainage"].startswith(
        "Well drained near steep stream banks and where water table is deep"
    )


def test_pdf_tables_join_a_table_continued_under_a_repeated_header():
    # PIR 2009-6B: five portrait pages, the header repeated on each.
    [(name, df)] = sidecars.pdf_tables(DGGS_FIXTURES / "PIR2009-6B_codeset.pdf")
    assert len(df) == 16 and df["Map Unit"].iloc[[0, -1]].tolist() == ["A1", "B"]
    # 'fine-' at a line end and 'grained' on the next line.
    assert "fine-grained" in " ".join(df["Seasonal frost susceptibility"])


def test_pdf_tables_page_limit(monkeypatch):
    monkeypatch.setattr(sidecars, "MAX_PDF_TABLE_PAGES", 4)
    assert sidecars.pdf_tables(DGGS_FIXTURES / "PIR2009-6B_codeset.pdf") == []


def test_pdf_codeset_is_a_lookup_sidecar(tmp_path):
    # PIR 2008-3B's EngGeol.shp: an integer id and the unit; the FGDC
    # metadata only names the codeset (Codeset_Domain).
    d = tmp_path / "pir2008_003b"
    (d / "metadata").mkdir(parents=True)
    _shp(d / "EngGeol.shp", "unit", ENG_GEO_CODES, code=list(range(1, 18)))
    shutil.copy(DGGS_FIXTURES / "PIR2008-3B_codeset.pdf", d / "metadata")
    res = ing.ingest_local([d])
    [sc] = res.sidecars
    assert (sc.description_source, sc.kind, sc.path, sc.unit_column, sc.coverage) == (
        "lookup_table",
        "table",
        "metadata/PIR2008-3B_codeset.pdf",
        "unit",
        1.0,
    )
    assert res.unit_column == "unit"
    a1 = next(u for u in sc.units if u["unit_code_norm"] == "A1")
    # A property table: every column, labelled; none dropped.
    assert a1["description"].startswith(
        "Component Geologic Units: Qa, Qaa; Surface drainage: Well drained near steep"
    )
    for label in (
        "Seasonal frost susceptibility:",
        "Permafrost and thaw stability:",
        "Slope stability:",
        "Suitability for construction:",
        "Potential engineering considerations:",
    ):
        assert label in a1["description"]
    assert a1["name"] is None
    assert a1["source_locator"] == {
        "path": "metadata/PIR2008-3B_codeset.pdf",
        "table": "page 1 table 1",
        "row": 0,
    }
    assert a1["extraction_confidence"] == 0.8


CHULITNA_SURFICIAL = [
    "Qa",
    "Qac",
    "Qaf",
    "Qao",
    "Qao?",
    "Qat",
    "Qc",
    "Qcf",
    "Qcl",
    "Qct",
    "Qd",
    "Qd1?",
    "Qfp",
    "Qh",
    "Qrg",
    "Qs",
    "Qt1",
    "Qt2",
    "glacier",
    "lake",
]


def _chulitna_fgdc(attrs: dict[str, list[tuple[str, str]]]) -> str:
    """RI2001-1C.txt's chu_allsrfgeo_polygon entity: each attribute's
    enumerated values, and a Codeset_Domain naming the codeset."""
    out = [
        "Entity_and_Attribute_Information:",
        "  Detailed_Description:",
        "    Entity_Type:",
        "      Entity_Type_Label: chu_allsrfgeo_polygon.shp",
    ]
    for label, pairs in attrs.items():
        out += ["    Attribute:", f"      Attribute_Label: {label}"]
        for v, d in pairs:
            out += [
                "      Attribute_Domain_Values:",
                "        Enumerated_Domain:",
                f"          Enumerated_Domain_Value: {v}",
                f"          Enumerated_Domain_Value_Definition: {d}",
            ]
        if label != "SURFBED":
            out += [
                "      Attribute_Domain_Values:",
                "        Codeset_Domain:",
                "          Codeset_Name: RI2001-1_codeset.pdf",
            ]
    return "\n".join(out) + "\n"


UNIT_DOMAIN = [
    ("b", "Undifferentiated bedrock"),
    ("bc", "Thinly covered bedrock"),
    ("lake", "Lake"),
    ("glacier", "Glacier"),
]


def test_parse_codeset_units_reads_dggs_codesets():
    lines = sidecars.pdf_lines(DGGS_FIXTURES / "RI2001-1_codeset.pdf")
    units = sidecars.parse_codeset_units(
        lines, {"Ts", "KJs", "Jac", "Qrg", "Qcf", "Qd", "Qh"}
    )
    assert set(units) == {"Ts", "KJs", "Jac", "Qrg", "Qcf", "Qd", "Qh"}
    ts = units["Ts"]
    assert (ts.name, ts.age) == ("Gravel and sand", "Miocene? to Paleocene?")
    assert ts.description.startswith(
        "Orange- to buff-colored, well-sorted, clast-supported, sandy"
    )
    # The name wraps, and its dash opens the next line.
    assert (
        units["KJs"].name
        == "Calcareous sandstone and argillite, with coquinoid limestone"
    )
    assert units["KJs"].age == "Upper Jurassic to Lower Cretaceous"
    assert units["Jac"].description.startswith("Mostly argillite exhibiting")
    # En dashes join words; only the em dash ends the name.
    assert units["Qrg"].name == "ROCK–GLACIER DEPOSITS"
    assert (
        units["Qcf"].name == "COLLUVIAL–ALLUVIAL VALLEY FILL, FAN, AND APRON DEPOSITS"
    )
    # A unit stops at the next bold group heading ('MANMADE DEPOSITS').
    assert units["Qd"].description.endswith("gradational with outwash.")
    assert units["Qh"].page == 6


def test_codeset_needs_the_em_dash():
    lines = [
        sidecars.PdfLine("Qal: alluvium in stream valleys", False, 1),
        sidecars.PdfLine("Tb: Basalt — Dark gray flows.", False, 1),
    ]
    assert set(sidecars.parse_codeset_units(lines, {"Qal", "Tb"})) == {"Tb"}


def test_dggs_codeset_and_unit_domain_pick_unit_not_a_flag_column(tmp_path):
    # RI 2001-1C: the polygons carry UNIT, SUNIT (the same), JUSTBED (UNIT
    # with b and bc merged into BX) and SURFBED (S/B). SURFBED's domain
    # covers its 2 codes; UNIT's lists only b, bc, lake and glacier, the rest
    # being in the codeset. The codeset decides the column; UNIT's own domain
    # (15% of its codes) still describes b and bc.
    d = tmp_path / "ri2001_1c"
    (d / "metadata").mkdir(parents=True)
    bed = {"b": "BX", "bc": "BX"}
    unit = CHULITNA_SURFICIAL + ["b", "bc"]
    _shp(
        d / "chu_allsrfgeo_polygon.shp",
        "UNIT",
        unit,
        SUNIT=unit,
        SURFBED=["B" if c in bed else "S" for c in unit],
        JUSTBED=[bed.get(c, c) for c in unit],
    )
    shutil.copy(DGGS_FIXTURES / "RI2001-1_codeset.pdf", d / "metadata")
    (d / "metadata" / "RI2001-1C.txt").write_text(
        _chulitna_fgdc(
            {
                "UNIT": UNIT_DOMAIN,
                "SUNIT": UNIT_DOMAIN,
                "SURFBED": [("S", "Surficial deposit"), ("B", "Bedrock deposit")],
                "JUSTBED": [
                    ("BX", "Undifferentiated bedrock and thinly covered bedrock"),
                    ("lake", "Lake"),
                    ("glacier", "Glacier"),
                ],
            }
        )
    )
    res = ing.ingest_local([d])
    assert res.unit_column == "UNIT"
    by_source = {sc.description_source: sc for sc in res.sidecars}
    codeset, fgdc = by_source["lookup_table"], by_source["fgdc_metadata"]
    assert (codeset.path, codeset.kind, len(codeset.units)) == (
        "metadata/RI2001-1_codeset.pdf",
        "pdf",
        16,
    )
    assert (fgdc.path, fgdc.unit_column) == ("metadata/RI2001-1C.txt", "UNIT")
    assert [u["unit_code_norm"] for u in fgdc.units] == ["b", "bc", "lake", "glacier"]
    cov = ing.local_coverage(res)
    assert (cov["codes_in_features"], cov["codes_with_description"]) == (21, 20)
    assert cov["unmatched_codes"] == ["Qd1"]


def test_partial_domain_of_a_given_unit_column_is_kept(tmp_path):
    d = tmp_path / "pub"
    d.mkdir()
    gdf = gpd.GeoDataFrame(
        {"UNIT": CHULITNA_SURFICIAL + ["b", "bc"]},
        geometry=[box(i, 0, i + 1, 1) for i in range(22)],
        crs=UTM,
    )
    (d / "meta.txt").write_text(_chulitna_fgdc({"UNIT": UNIT_DOMAIN}))
    # Too few of the codes to choose a column ...
    assert not sidecars.find_sidecar_units(d, gdf)
    # ... but the domain of the known one describes what it lists.
    [sc] = sidecars.find_sidecar_units(d, gdf, unit_column="unit")
    assert (sc.description_source, sc.unit_column) == ("fgdc_metadata", "UNIT")
    assert sc.coverage == pytest.approx(3 / 20)  # 'lake' isn't counted
    assert {u["unit_code_norm"]: u["description"] for u in sc.units}[
        "bc"
    ] == "Thinly covered bedrock"


def _table_pdf(path: Path, rows: list[list[str]]) -> Path:
    """One page with a ruled table of ``rows`` (the first is the header)."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    widths = [60, 120, 300]
    for i, row in enumerate(rows):
        x = 40
        for w, text in zip(widths, row):
            rect = pymupdf.Rect(x, 60 + 30 * i, x + w, 90 + 30 * i)
            page.draw_rect(rect, color=(0, 0, 0), width=0.8)
            page.insert_text((rect.x0 + 4, rect.y0 + 18), text, fontsize=9)
            x += w
    doc.save(path)
    return path


def test_pdf_table_with_a_description_column_reads_like_a_lookup_table(tmp_path):
    d = tmp_path / "pub"
    d.mkdir()
    _shp(d / "polys.shp", "UNIT", ["Qal", "Tb"])
    _table_pdf(
        d / "units.pdf",
        [
            ["Unit", "Name", "Description"],
            ["Qal", "Alluvium", "Sand and gravel in stream channels."],
            ["Tb", "Basalt", "Dark gray vesicular flows."],
        ],
    )
    [sc] = ing.ingest_local([d]).sidecars
    assert (sc.kind, sc.coverage) == ("table", 1.0)
    tb = next(u for u in sc.units if u["unit_code_norm"] == "Tb")
    assert (tb["name"], tb["description"]) == ("Basalt", "Dark gray vesicular flows.")


def test_overlay_labels_are_described_by_their_base_unit(tmp_path):
    # Keedysville UNIT_LABEL: 'Q on Ce' (Quaternary veneer on Ce), 'water Ca'.
    # On norms alone the lookup table covers 2 of 6 codes and is dropped.
    d = tmp_path / "kshc"
    d.mkdir()
    labels = ["Ce", "Ca", "Q on Ce", "Q on Ca", "water Ce", "water Ca"]
    _shp(d / "kshc_geo.shp", "UNIT_LABEL", labels)
    (d / "units.csv").write_text(
        "UNIT,NAME,DESCRIPTION\n"
        "Ce,Elbrook Formation,Limestone and dolomite with shale interbeds.\n"
        "Ca,Antietam Formation,Quartzite and sandstone with Skolithos burrows.\n"
    )
    res = ing.ingest_local([d])
    [sc] = res.sidecars
    assert sc.coverage == 1.0 and {u["unit_code_norm"] for u in sc.units} == {
        "Ce",
        "Ca",
    }
    cov = ing.local_coverage(res)
    assert cov["codes_in_features"] == 6 and cov["codes_with_description"] == 6


# --- line breaks at a hyphen (textlines.join_lines, keep_hyphen=True) -------


def test_parse_pdf_units_joins_a_line_end_hyphen():
    P = sidecars.PdfLine
    lines = [
        P("[Ch]", False, 1),
        P("Harpers Formation", True, 1),
        P("Gneiss of quartz-microcline-", False, 1),
        P("plagioclase, in 5-", False, 1),
        P("foot layers -", False, 1),
        P("locally  mylonitic. Loudoun-", False, 1),
        P("Weverton contact sharp.", False, 1),
    ]
    assert sidecars.parse_pdf_units(lines, {"Ch"})["Ch"].description == (
        "Gneiss of quartz-microcline-plagioclase, in 5-foot layers - "
        "locally  mylonitic. Loudoun- Weverton contact sharp."  # inner spacing kept
    )


@pytest.mark.parametrize(
    "words, want",
    [
        (["fine-", "grained", "sand"], "fine-grained sand"),
        (["sand", "-", "silt"], "sand - silt"),
        (["Qal", "1-", "m", "thick"], "Qal 1-m thick"),
        (["Tertiary-", "Quaternary"], "Tertiary- Quaternary"),
        ([], ""),
    ],
)
def test_cell_text_joins_a_line_end_hyphen(words, want):
    assert sidecars._cell_text([(None, w, i) for i, w in enumerate(words)]) == want
