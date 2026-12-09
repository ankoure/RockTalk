"""Schema-family crosswalk onto canonical map_unit columns (issue #3).

One fixture per family in tests/fixtures/crosswalk/ (see its README for
provenance). Unit-table families go through ``read_dmu.map_rows``;
polygon-attribute families through ``read_dmu.units_from_attributes``.
"""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import pytest
from shapely.geometry import box

from ingest import detect_schema as ds
from ingest import ingest_features as ing
from ingest import read_dmu


FIX = Path(__file__).parent / "fixtures" / "crosswalk"


def _csv(name: str) -> pd.DataFrame:
    return pd.read_csv(FIX / name, dtype=str, keep_default_na=False)


def test_every_family_has_a_crosswalk_and_fixture():
    assert {f.name for f in ds.FAMILIES} >= {
        "gems",
        "ncgmp09",
        "usgs_arcinfo",
        "nps_gri",
        "ugs",
        "mbmg",
        "lgs",
        "sdgs",
        "dogami_legacy",
        "fgs",
        "scgs_general",
        "cgs_geo_poly",
        "ak_gems",
        "wa_surface",
    }
    for fam in ds.FAMILIES:
        cols = fam.columns or fam.attribute_columns
        assert "unit_code" in cols, fam.name
        assert set(cols) <= set(ds.CANONICAL_COLUMNS), fam.name
        if fam.name != "gems_partial":  # shares the gems DMU crosswalk
            assert list(FIX.glob(f"{fam.name}_*.csv")), f"no fixture for {fam.name}"


def test_crosswalk_rows_registry_shape():
    rows = ds.crosswalk_rows()
    by = {(r["schema_family"], r["source_column"]): r for r in rows}
    assert by[("gems", "Description")]["canonical_column"] == "description"
    assert by[("gems", "Description")]["description_source"] == "gems_dmu"
    assert by[("ugs", "Genesis")]["canonical_column"] == "geomaterial"
    # UGS maps its lookup table (found as a sidecar) and its polygons.
    ugs = {
        (r["source_kind"], r["source_column"]): r
        for r in rows
        if r["schema_family"] == "ugs"
    }
    assert ugs[("unit_table", "Description")]["description_source"] == "lookup_table"
    assert ugs[("polygon", "Descriptio")]["description_source"] == "attribute"
    assert by[("dogami_legacy", "UNIT_DESCR")]["description_source"] == "attribute"
    assert by[("dogami_legacy", "UNIT_DESCR")]["source_kind"] == "polygon"
    assert {r["schema_family"] for r in rows} == {f.name for f in ds.FAMILIES}


# ---------------------------------------------------------------------------
# Unit-table families
# ---------------------------------------------------------------------------


def test_gems_akdggs_dmu_fixture():
    rows = read_dmu.map_rows(
        _csv("gems_DescriptionOfMapUnits.csv"), ds.FAMILY_BY_NAME["gems"]
    )
    assert len(rows) == 5
    assert [r["unit_code_norm"] for r in rows] == [None, None, "Qa", "Qaf", "Qat3"]
    assert rows[0]["name"] == "UNCONSOLIDATED DEPOSITS"
    assert rows[0]["paragraph_style"] == "dmu, heading"
    qa = rows[2]
    assert qa["name"] == "ALLUVIUM OF MODERN STREAM CHANNELS"
    assert qa["hierarchy_key"] == "01-01-01"
    assert qa["description"] and qa["age_text"] and qa["geomaterial"]


def test_ak_gems_rooftop_ridge_dmu_fixture():
    rows = read_dmu.map_rows(
        _csv("ak_gems_description_of_map_units.csv"), ds.FAMILY_BY_NAME["ak_gems"]
    )
    assert [r["unit_code_norm"] for r in rows] == [None, "Qal", "Qg", None, "Ksbls"]
    assert rows[0]["name"] == "Surficial deposits"
    assert rows[0]["paragraph_style"] == "dmu, header"
    ks = rows[4]
    assert ks["name"] == "Sentinel Hill Member"
    assert ks["age_text"] == "Santonian-Campanian"  # age_label, not age_oldest
    assert ks["hierarchy_key"] == "02-01"
    assert ks["geomaterial"] == "Clastic sedimentary rock"
    assert ks["geomaterial_confidence"] == "high"
    assert len(ks["description"]) > 1000


def test_wa_surface_24k_dmu_fixture():
    """Washington GS statewide 1:24,000 unit table: every column carries the
    scale, and a row's map is its publication number and quad."""
    fam = ds.FAMILY_BY_NAME["wa_surface"]
    rows = read_dmu.map_rows(_csv("wa_surface_24k_dmu.csv"), fam, scope=fam.map_scope)
    assert [(r["map_id"], r["unit_code_norm"]) for r in rows] == [
        ("GM 61 | MCMURRAY", "Qa"),
        ("GM 61 | MCMURRAY", "Qp"),
        ("MS 2017 03 | RIMROCK LAKE", "Qa"),
        ("MS 2017 03 | TIETON BASIN", "Qa"),
        ("MS 2017 03 | WEDDLE CANYON", "Qa"),
    ]
    qa = rows[0]
    assert (qa["name"], qa["age_text"]) == ("Alluvium of Pilchuck Creek", "Quaternary")
    assert len(qa["description"]) > 254


def test_ncgmp09_azgs_dgm21_fixture():
    rows = read_dmu.map_rows(
        _csv("ncgmp09_DescriptionOfMapUnits.csv"), ds.FAMILY_BY_NAME["ncgmp09"]
    )
    assert [r["unit_code_norm"] for r in rows] == [None, "Qy", "Qyd", "Qiy", "Qi3"]
    assert rows[0]["name"] == "Piedmont Alluvium"
    assert rows[0]["paragraph_style"] == "Heading"
    qyd = rows[2]
    assert qyd["age_text"] == "Holocene to latest Pleistocene"
    assert qyd["hierarchy_key"] == "0001.0002"
    assert qyd["description"]
    # DGM-21 leaves GeneralLithology blank; the GeneralLithology -> geomaterial
    # mapping is covered in test_ingest_schema.test_ncgmp09_detected_and_lithology_mapped.
    assert qyd["geomaterial"] is None


def test_nps_gri_fixture():
    rows = read_dmu.map_rows(_csv("nps_gri_dinounit.csv"), ds.FAMILY_BY_NAME["nps_gri"])
    assert len(rows) == 5
    jm = next(r for r in rows if r["unit_code_norm"] == "Jm")
    assert (jm["name"], jm["age_text"], jm["geomaterial"]) == (
        "Morrison Formation",
        "Upper Jurassic",
        "Mudstone",
    )
    assert jm["description"] is None  # GRI descriptions are in the PDF


def test_ugs_fixture_keeps_full_description():
    df = _csv("ugs_GeoUnitsAttributes.csv")
    rows = read_dmu.map_rows(df, ds.FAMILY_BY_NAME["ugs"])
    assert len(rows) == 5
    assert len(rows[0]["description"]) > 254
    assert rows[0]["description"] == df.loc[0, "Description"]
    assert rows[-1]["geomaterial"] == "sandstone; shale"  # empty Genesis dropped


def test_isgs_gmdm_elgin_legend_fixture():
    df = _csv("isgs_gmdm_Geo_Unit_Legend_Tb.csv")
    rows = read_dmu.map_rows(df, ds.FAMILY_BY_NAME["isgs_gmdm"])
    assert [r["unit_code_norm"] for r in rows] == ["c", "h", "h(w)", "water", "dg/h"]
    h = rows[1]
    assert h["name"] == "Henry Formation"
    assert h["age_text"].startswith("WISCONSIN EPISODE")
    # Lithology (GUMatDesc) then interpretation (GUInterp), both kept whole.
    assert (
        h["description"]
        == f"{df.loc[1, 'GUMatDesc'].strip()}; {df.loc[1, 'GUInterp'].strip()}"
    )
    water = rows[3]
    assert (water["name"], water["description"], water["age_text"]) == (
        "Water",
        None,
        None,
    )


# ---------------------------------------------------------------------------
# Polygon-attribute families
# ---------------------------------------------------------------------------


def test_mbmg_fixture_collapses_polygons_per_unit():
    units = read_dmu.units_from_attributes(
        _csv("mbmg_MapUnitPolys.csv"), ds.FAMILY_BY_NAME["mbmg"], "MapUnitPolys"
    )
    assert [u["unit_code_norm"] for u in units] == ["Qal", "Qgt", "Tcs", "Kmr"]
    qal = units[0]
    assert qal["name"] == "Alluvium"
    assert qal["age_text"] == "Holocene"  # via the MapUnitA_* glob
    assert qal["description"].startswith("Gravel, sand and silt")
    assert qal["description_source"] == "attribute"
    assert qal["source_locator"] == {
        "layer": "MapUnitPolys",
        "column": "MapUnit",
        "polygons": 2,
    }


def test_ugs_magna_polygon_fixture():
    units = read_dmu.units_from_attributes(
        _csv("ugs_Magna_GeologicUnits.csv"),
        ds.FAMILY_BY_NAME["ugs"],
        "M216DM_Magna_GeologicUnits",
    )
    assert [u["unit_code_norm"] for u in units] == ["Qft", "Qf", "Qly", "Qlay"]
    qf = units[1]
    assert (qf["name"], qf["age_text"], qf["geomaterial"]) == (
        "Artificial fill",
        "Quaternary",
        "Engineered fill",
    )  # Compositio; Genesis blank
    assert qf["description"].startswith("Engineered fill used in the road construction")
    assert len(qf["description"]) == 254  # the shapefile's cut
    assert qf["description_source"] == "attribute"
    assert qf["source_locator"]["polygons"] == 2


def test_lgs_ball_fixture():
    units = read_dmu.units_from_attributes(
        _csv("lgs_Ball_Surface_Geology.csv"),
        ds.FAMILY_BY_NAME["lgs"],
        "Ball_Surface_Geology",
    )
    assert [u["unit_code_norm"] for u in units] == [
        "Ha",
        "Hb",
        "Mfcb",
        "Pd",
        "Open Water",
    ]
    ha = units[0]
    assert ha["name"] == "alluvium"
    assert ha["full_name"] == "alluvium, undifferentiated"
    assert ha["age_text"] == "Holocene"
    assert ha["description"].startswith(
        "undifferentiated deposits of small upland streams"
    )
    assert ha["source_locator"] == {
        "layer": "Ball_Surface_Geology",
        "column": "MapUnit",
        "polygons": 2,
    }
    water = units[-1]
    assert water["name"] == "Open Water" and water["description"] is None


@pytest.mark.parametrize(
    "name,hit",
    [
        ("Ball_Surface_Geology", True),
        ("Ashland Surface Geology", True),  # spaces, not underscores
        ("Hickory_Surface_Geology_z16", True),
        ("Covington_Surface_geology", True),
        ("Surface_Geology", True),
        ("Ball_Loess", False),
        ("Ashland Surface Faults", False),
        ("Bush_Quad_Bndry_z16", False),
        ("Baton_Rouge_West_Surface_Geology_Anno", False),
    ],
)
def test_lgs_layer_name_pattern(name, hit):
    fam = ds.FAMILY_BY_NAME["lgs"]
    assert bool(fam.polygon.match(ds.normalize_name(name))) is hit


def test_mbmg_gdb_names_and_age_range():
    # The gdb spells out what the shapefile cuts to 10 characters.
    units = read_dmu.units_from_attributes(
        _csv("mbmg_belt_legacy_MapUnitPolys.csv"),
        ds.FAMILY_BY_NAME["mbmg"],
        "MapUnitPolys",
    )
    by = {u["unit_code_raw"]: u for u in units}
    assert list(by) == ["Qal", "Qaf", "Kmk", "*Mab", "p_gg"]
    assert by["Qal"]["name"] == "Alluvium"
    assert by["Qal"]["age_text"] == "Holocene; Pleistocene"
    # Min = Max is not repeated; MapUnitAgeDisplay ('2', '56') is not read.
    assert by["Kmk"]["age_text"] == "Late Cretaceous"
    assert by["p_gg"]["age_text"] == "Precambrian"
    assert all(u["description"] is None for u in units)  # MapUnitDesc is empty


def test_mbmg_arcinfo_codes_from_mbmg_code():
    units = read_dmu.units_from_attributes(
        _csv("mbmg_arcinfo_paradise_valley_PAL.csv"),
        ds.FAMILY_BY_NAME["mbmg_arcinfo"],
        "PAL",
    )
    # MBMG_CODE, not the compiler's POLYCODE ('Qyh' is 'Thr' in the report).
    assert [u["unit_code_raw"] for u in units] == ["Qal", "Thr", "&Ma", "J@s", "^s"]
    assert all(u["name"] is None and u["description"] is None for u in units)


def test_mbmg_code_glyph_conventions():
    # The gdbs use the GeoAge keyboard map, the ArcInfo coverages MBMG's own:
    # '^' is Triassic in one and Cambrian in the other.
    from units.unit_codes import expand_glyphs

    gdb, e00 = ds.FAMILY_BY_NAME["mbmg"], ds.FAMILY_BY_NAME["mbmg_arcinfo"]
    assert [expand_glyphs(c, gdb.code_glyphs) for c in ("*Mab", "p_gg", "J^ed")] == [
        "IPMab",
        "pCgg",
        "JTRed",
    ]
    assert [expand_glyphs(c, e00.code_glyphs) for c in ("&Ma", "J@s", "^s")] == [
        "IPMa",
        "JTRs",
        "Cs",
    ]


def _pal_group(path: str, fields: tuple[str, ...], count: int) -> ds.Group:
    p = Path(path)
    return ds.Group(
        "e00",
        p,
        [
            ds.Layer(p, "ARC", "ARC", "Line String"),
            ds.Layer(p, "LAB", "LAB", "Point"),
            ds.Layer(p, "PAL", "PAL", "Polygon", fields=fields, feature_count=count),
        ],
    )


def test_mbmg_arcinfo_family_picks_contacts_over_overlay_regions():
    pat = (
        "ArcIds",
        "AREA",
        "PERIMETER",
        "CONTACTS#",
        "CONTACTS-ID",
        "POLYCODE",
        "MBMG_CODE",
    )
    contacts = _pal_group("contacts.e00", pat, 695)
    # geol_regions: mines, clinker and alteration overlays, also coded MBMG_CODE
    regions = _pal_group(
        "geol_regions.e00",
        (
            "ArcIds",
            "AREA",
            "PERIMETER",
            "GEOL_REGIONS#",
            "GEOL_REGIONS-ID",
            "MBMG_CODE",
        ),
        4,
    )
    assert ds.detect_family(contacts).name == "mbmg_arcinfo"
    assert ds.detect_family(regions) is None
    sel = ds.select([regions, contacts])
    assert sel.group is contacts and sel.family.name == "mbmg_arcinfo"
    # USGS coverages (PTYPE) keep their own family.
    usgs = _pal_group(
        "cudd.e00", ("ArcIds", "AREA", "PERIMETER", "CUDD#", "CUDD-ID", "PTYPE"), 9
    )
    assert ds.detect_family(usgs).name == "usgs_arcinfo"


def test_mbmg_silver_bow_reads_the_contacts_coverage():
    # MBMG 585 (Silver Bow geohazards): binary coverages (contacts, the
    # geol_regions overlays, landslides) plus loose shapefiles: gen_geol, an
    # 8-class generalisation, and landslides.shp, the landslides coverage's
    # export, whose items (POLYCODE, MBMG_CODE) match the contacts PAT too.
    # The CNT count (2251 - 1) tells landslides.shp (244) is no copy of it.
    def cov(name, items, count):
        p = Path(name)
        return ds.Group(
            "coverage",
            p,
            [
                ds.Layer(p, "CNT", "CNT", "Point", feature_count=count + 1),
                ds.Layer(
                    p,
                    "PAL",
                    "PAL",
                    "Polygon",
                    feature_count=count,
                    fields=(
                        "ArcIds",
                        "AREA",
                        "PERIMETER",
                        f"{name.upper()}#",
                        f"{name.upper()}-ID",
                        *items,
                    ),
                ),
            ],
        )

    contacts = cov("contacts", ("POLYCODE", "MBMG_CODE", "BEDROCK_CODE"), 2250)
    regions = cov("geol_regions", ("POLYCODE", "MBMG_CODE"), 4)
    slides = cov("landslides", ("POLYCODE", "MBMG_CODE", "BEDROCK_CODE", "TYPE"), 244)
    loose = ds.Group(
        "loose",
        Path("."),
        [
            ds.Layer(
                Path("gen_geol.shp"),
                None,
                "gen_geol",
                "Polygon",
                fields=("AREA", "PERIMETER", "CONTACTS_D", "CONTACTS_1", "BEDROCK_CO"),
                feature_count=965,
            ),
            ds.Layer(
                Path("landslides.shp"),
                None,
                "landslides",
                "Polygon",
                fields=(
                    "AREA",
                    "PERIMETER",
                    "LANDSLIDES",
                    "LANDSLID_1",
                    "POLYCODE",
                    "MBMG_CODE",
                    "BEDROCK_CO",
                    "TYPE",
                ),
                feature_count=244,
            ),
        ],
    )
    assert [ds.detect_family(g) for g in (regions, slides, loose)] == [None, None, None]
    sel = ds.select([regions, slides, contacts, loose])
    assert sel.group is contacts and sel.family.name == "mbmg_arcinfo"


def test_arcinfo_pal_count_comes_from_cnt():
    layers = [
        ds.Layer(Path("c"), "CNT", "CNT", "Point", feature_count=2251),
        ds.Layer(Path("c"), "PAL", "PAL", "Polygon"),
    ]
    ds._count_arcinfo_polygons(layers)
    assert layers[1].feature_count == 2250  # less the universe polygon


def test_sdgs_jolly_fixture():
    units = read_dmu.units_from_attributes(
        _csv("sdgs_Jolly_Geology.csv"), ds.FAMILY_BY_NAME["sdgs"], "Jolly_Geology"
    )
    assert len(units) == 5
    assert units[0]["unit_code_raw"] == "Jgs"
    assert units[0]["name"] == "Gypsum Spring"
    assert all(u["description"] is None for u in units)


def test_dogami_gms112_fixture():
    units = read_dmu.units_from_attributes(
        _csv("dogami_legacy_map_polygons.csv"),
        ds.FAMILY_BY_NAME["dogami_legacy"],
        "map_polygons",
    )
    assert [u["unit_code_norm"] for u in units] == ["Tba", "Qs", "Tms", "Qap", "Tvc"]
    tba = units[0]
    assert tba["name"] == "Tertiary basaltic andesite"  # INFORMAL_N; formation blank
    assert tba["age_text"] == "Pliocene"
    assert tba["description"].startswith("Gray- or reddish-brown-weathering")


def test_usgs_arcinfo_fixture_codes_only():
    units = read_dmu.units_from_attributes(
        _csv("usgs_arcinfo_cudd_polygons.csv"),
        ds.FAMILY_BY_NAME["usgs_arcinfo"],
        "cudd_polygons",
    )
    assert [u["unit_code_norm"] for u in units] == ["Qal", "Qls", "Tv", "Kg"]
    assert units[0]["source_locator"]["polygons"] == 2
    assert all(u["name"] is None for u in units)


def test_cgs_geo_poly_sr217_fixture():
    units = read_dmu.units_from_attributes(
        _csv("cgs_geo_poly_sr217_geo_poly.csv"),
        ds.FAMILY_BY_NAME["cgs_geo_poly"],
        "geo_poly",
    )
    assert [u["unit_code_norm"] for u in units] == ["Tsh", "Qa", "Qoa", "Tss"]
    assert units[0]["source_locator"]["polygons"] == 2
    assert units[1]["name"] == "Alluvial Valley Deposits"
    # The source map's own unit (source_ptype / source_name) stays in attrs.
    assert (
        units[3]["name"]
        == "Coarse-grained Tertiary age formations of sedimentary origin"
    )


def test_vt_surficial_lithcode_fixture():
    units = read_dmu.units_from_attributes(
        _csv("vt_surficial_PicoPeak_contact.csv"),
        ds.FAMILY_BY_NAME["vt_surficial"],
        "contact",
    )
    assert [u["unit_code_norm"] for u in units] == ["Qt", "Haf", "Qk", "Hal"]
    qt = units[0]
    assert qt["age_text"] == "Quatqernary"  # as in the source
    assert qt["description"].startswith("Unsortqed, dense, heterogeneous mixture")
    assert qt["description"].endswith("in some areas. Includes")  # cut at the DBF limit
    assert qt["name"] is None
    assert qt["source_locator"] == {
        "layer": "contact",
        "column": "Lithcode",
        "polygons": 2,
    }


def test_vt_surficial_short_descriptions_are_names():
    # Craftsbury's Descriptio holds 'till', 'thin till': unit names, which
    # must not stand in for the descriptions in the report.
    units = read_dmu.units_from_attributes(
        _csv("vt_surficial_Craftsbury_Contacts.csv"),
        ds.FAMILY_BY_NAME["vt_surficial"],
        "Contacts",
    )
    assert [(u["unit_code_norm"], u["name"], u["description"]) for u in units] == [
        ("Pt", "till", None),
        ("Ptt", "thin till", None),
        ("Pic", "ice-contact deposit", None),
        ("Hwp", "wetland", None),
    ]
    assert units[0]["source_locator"]["column"] == "LithCode"


def test_vt_surficial_mixed_names_and_descriptions():
    # Woodstock's Descriptio mixes names ('alluvium', 'rock') with short
    # descriptions ('kame: gravel, sand & boulders'); Calais has a 45-letter
    # name and no descriptions at all. Only 'name: text' values describe.
    df = pd.DataFrame(
        {
            "Lithcode": ["AL", "K", "R", "Plwd", "Pm", "Qls", "Qldcv"],
            "Descriptio": [
                "alluvium",
                "kame: gravel, sand & boulders",
                "rock",
                "lake deposits, delta of glacial Lake Winooski",
                "Moraine. Ridge composed of glacial till.",
                "LAKE SAND - WELL SORTED LAMINATED FINE TO MEDIUM SAND",
                "LAKE COVEVILLE FAN DELTA @ 470 FT",
            ],
        }
    )
    units = read_dmu.units_from_attributes(
        df, ds.FAMILY_BY_NAME["vt_surficial"], "Contacts"
    )
    got = {u["unit_code_norm"]: (u["name"], u["description"]) for u in units}
    assert got["AL"] == ("alluvium", None)
    assert got["R"] == ("rock", None)
    assert got["Plwd"] == ("lake deposits, delta of glacial Lake Winooski", None)
    assert got["Qldcv"] == ("LAKE COVEVILLE FAN DELTA @ 470 FT", None)
    assert got["K"] == (None, "kame: gravel, sand & boulders")
    assert got["Pm"] == (None, "Moraine. Ridge composed of glacial till.")
    assert got["Qls"][1].startswith("LAKE SAND - WELL SORTED")


def test_vt_surficial_unitcode_fixture():
    units = read_dmu.units_from_attributes(
        _csv("vt_surficial_Weathersfield_Contacts_Polygon.csv"),
        ds.FAMILY_BY_NAME["vt_surficial"],
        "Contacts_Polygon",
    )
    qal = units[0]
    assert (qal["unit_code_norm"], qal["name"]) == ("Qal", "Alluvium")
    assert qal["description"].startswith("Modern stream sediments")
    assert qal["source_locator"]["column"] == "UnitCode"


@pytest.mark.parametrize(
    "fields, expected",
    [
        (("OPEN_FILE_", "LITHCODE", "DESCRIPTIO"), "LITHCODE"),
        (("SURFICIAL_", "SURFICIAL1", "UNIT", "MAJOR_UNIT"), "UNIT"),  # Wallingford
        (("MapUnit", "Label", "Notes"), "MapUnit"),  # Groton, Stowe
        (("Id", "Material", "Label"), "Label"),  # Rutland
        (("SURFICIAL_", "SURFICIA_1", "VALUE_"), "VALUE_"),  # Colchester
        (("Id", "Thickness"), None),
    ],
)
def test_vt_surficial_unit_column_choice(fields, expected):
    assert ds.FAMILY_BY_NAME["vt_surficial"].unit_column_in(fields) == expected


@pytest.mark.parametrize(
    "name, hit",
    [
        ("contacts", True),
        ("Contacts", True),
        ("contact", True),
        ("MonktonContacts", True),
        ("Contacts_Polygons", True),
        ("Contacts_Polygon", True),
        ("CalaisContactPolygons", True),
        ("CabotContactPolys", True),
        ("SurficialUnits", True),
        ("SurficialGeologicMapUnits", True),
        ("Cabot100kBedrockContactPolys", False),
        ("Bedrock_Contacts", False),
        ("ContactsAndFaults", False),
        ("hydrogeologic_unit", False),
    ],
)
def test_vt_surficial_polygon_names(name, hit):
    fam = ds.FAMILY_BY_NAME["vt_surficial"]
    assert bool(fam.polygon.match(ds.normalize_name(name))) is hit


def test_vt_surficial_prefers_the_archives_own_layer_over_a_nested_release():
    # CalaisTownHydroGeo.zip packs Proctor_Quad_Surficial.zip, which the
    # ingester expands to Proctor_Quad_Surficial_unz/. Its plain-named
    # SurficialGeologicMapUnits must not beat the town's own polygons.
    def lay(path):
        p = Path(path)
        return ds.Layer(
            path=p,
            layer=None,
            name=p.stem,
            geom_type="Polygon",
            fields=("Lithcode", "Descriptio"),
            feature_count=500,
        )

    group = ds.Group(
        kind="loose",
        path=Path("calais"),
        layers=[
            lay("calais/CalaisTownHydroGeo/CalaisContactPolygons.shp"),
            lay(
                "calais/Proctor_Quad_Surficial_unz/Proctor_Quad_Surficial/"
                "SurficialGeologicMap/SurficialGeologicMapUnits.shp"
            ),
        ],
    )
    sel = ds.select([group])
    assert sel.family.name == "vt_surficial"
    assert sel.polygon.name == "CalaisContactPolygons"
    # Without the town's layer, the nested release is still read.
    group.layers = group.layers[1:]
    assert ds.select([group]).polygon.name == "SurficialGeologicMapUnits"


def test_usgs_qga_fixture_names_from_legend_labels():
    units = read_dmu.units_from_attributes(
        _csv("usgs_qga_geopoly.csv"), ds.FAMILY_BY_NAME["usgs_qga"], "geopoly"
    )
    by = {u["unit_code_norm"]: u for u in units}
    assert list(by) == ["tl", "f", "lc", "ls", "lsa"]
    assert by["tl"]["name"] == "Loamy till" and by["tl"]["age_text"] == "LATE WISCONSIN"
    assert by["tl"]["source_locator"]["polygons"] == 2
    assert by["f"]["name"] is None
    # The legend label is a name, not a description (that's in the text-only PDF).
    assert all(u["description"] is None for u in units)


@pytest.mark.parametrize("label", ["MAPUNITS", "MAPUNIT", "MAP_UNIT"])
def test_usgs_qga_legend_label_column_spellings(label):
    # Louisville and Hatteras spell it MAPUNIT, Lake of the Woods MAP_UNIT.
    df = _csv("usgs_qga_geopoly.csv").rename(columns={"MAP_UNITS": label})
    units = read_dmu.units_from_attributes(
        df, ds.FAMILY_BY_NAME["usgs_qga"], "geo_net_polygon"
    )
    assert {u["unit_code_norm"]: u["name"] for u in units}["tl"] == "Loamy till"


def test_usgs_qga_regina_label_in_unit_and_na_is_empty():
    # I-1420 NM-13: REG_P1.PAL has GEOCODE, SUBUNIT, NAME, UNIT, AGE, with
    # 'n/a' for no value (water polygons are 'int water' / 'n/a').
    df = pd.DataFrame(
        {
            "GEOCODE": ["tlx", "tlx", "int water"],
            "UNIT": ["LOAMY TILL", "LOAMY TILL", "n/a"],
            "AGE": ["LATE WISCONSIN", "LATE WISCONSIN", "n/a"],
        }
    )
    units = read_dmu.units_from_attributes(df, ds.FAMILY_BY_NAME["usgs_qga"], "PAL")
    by = {u["unit_code_raw"]: u for u in units}
    assert by["tlx"]["name"] == "LOAMY TILL"
    assert by["tlx"]["age_text"] == "LATE WISCONSIN"
    assert by["int water"]["name"] is None and by["int water"]["age_text"] is None


@pytest.mark.parametrize(
    "layer, family",
    [
        ("geopoly", "usgs_qga"),
        ("geo_netpoly", "usgs_qga"),
        ("geo_net_poly", "usgs_qga"),
        ("geopolys", "usgs_qga"),
        ("geonetpoly", "usgs_qga"),
        ("geo_netp", "usgs_qga"),
        ("geo_net_polygon", "usgs_qga"),  # NJ-16, NI-18, NM-15, ...
    ],
)
def test_usgs_qga_layer_names(tmp_path, layer, family):
    d = tmp_path / "pub"
    d.mkdir()
    _layer_from_fixture("usgs_qga_geopoly.csv", d / f"{layer}.shp", None)
    assert ing.ingest_local([d]).selection.family.name == family


def test_usgs_gmna_symbols_with_lithology_and_age_range(tmp_path):
    # USGS DS 424, Geologic Map of North America (#14): the shapefile cuts
    # UNIT_ABBREV to UNIT_ABBRE. The legend is a raster, so no description.
    d = tmp_path / "GMNA_SHAPES"
    d.mkdir()
    _layer_from_fixture("usgs_gmna_Geologic_units.csv", d / "Geologic_units.shp", None)
    res = ing.ingest_local([d])
    assert res.selection.family.name == "usgs_gmna"
    assert res.unit_column == "UNIT_ABBRE"
    by = {u["unit_code_raw"]: u for u in res.units}
    assert set(by) == {"uKvm*", "Q", "Wg", "VWn", "lK"}
    assert by["uKvm*"]["source_locator"]["polygons"] == 2
    assert by["uKvm*"]["name"] == "mafic rocks"
    assert by["uKvm*"]["geomaterial"] == "Volcanic; mafic rocks"
    assert by["VWn"]["age_text"] == "Late Archean; Middle Archean"
    assert by["Q"]["name"] is None
    assert all(u["description"] is None for u in res.units)


def test_usgs_gmna_needs_its_unit_column(tmp_path):
    # Another publisher's Geologic_units layer is not GMNA.
    assert not ds._has_polygon_columns(
        ds.FAMILY_BY_NAME["usgs_gmna"],
        ds.Layer(
            path=tmp_path / "x.shp",
            layer=None,
            name="Geologic_units",
            geom_type="Polygon",
            fields=("MapUnit",),
        ),
    )


def test_fgs_statewide_fixture_has_no_description():
    units = read_dmu.units_from_attributes(
        _csv("fgs_Stratigraphic_Geology.csv"), ds.FAMILY_BY_NAME["fgs"], "arcgis_layer"
    )
    assert [u["unit_code_norm"] for u in units] == ["Qa", "Qal", "Tap", "Thcc", "TQsu"]
    qa = units[0]
    assert qa["name"] == "Anastasia Formation"
    assert qa["age_text"] == "PLEISTOCENE"
    assert qa["geomaterial"] == "Limestone, coquina, sand"
    # LITHOLOGY is a rock list; the descriptions come from OFR 80 (pdf_text).
    assert all(u["description"] is None for u in units)


def test_attribute_collapse_prefers_longest_description_and_common_name():
    fam = ds.FAMILY_BY_NAME["dogami_legacy"]
    df = pd.DataFrame(
        {
            "UNIT": ["Qal", "Qal", "Qal", None],
            "INFORMAL_N": ["Alluvium", "Alluvium", "alluvium (typo)", "orphan"],
            "UNIT_DESCR": ["Sand", "Sand and gravel, cut at 250", None, "x"],
        }
    )
    (u,) = read_dmu.units_from_attributes(df, fam, "map_polygons")
    assert u["name"] == "Alluvium"
    assert u["description"] == "Sand and gravel, cut at 250"
    assert u["source_locator"]["polygons"] == 3


def test_family_without_attribute_crosswalk_yields_nothing():
    assert (
        read_dmu.units_from_attributes(
            pd.DataFrame({"MapUnit": ["Qal"]}),
            ds.FAMILY_BY_NAME["gems"],
            "MapUnitPolys",
        )
        == []
    )


# ---------------------------------------------------------------------------
# End to end through the ingester (no DB)
# ---------------------------------------------------------------------------


def _layer_from_fixture(csv_name: str, dest: Path, layer: str | None) -> Path:
    df = _csv(csv_name)
    geoms = [
        box(500_000 + i * 10, 4_500_000, 500_009 + i * 10, 4_500_009)
        for i in range(len(df))
    ]
    gdf = gpd.GeoDataFrame(df, geometry=geoms, crs=26910)
    if layer:  # File GDB: no 10-character field-name limit
        pyogrio.write_dataframe(gdf, dest, layer=layer, driver="OpenFileGDB")
    else:
        pyogrio.write_dataframe(gdf, dest)
    return dest


@pytest.mark.parametrize(
    "csv_name,container,layer,family,n_units",
    [
        (
            "dogami_legacy_map_polygons.csv",
            "map_polygons.shp",
            None,
            "dogami_legacy",
            5,
        ),
        # SDGS ships File GDBs; a shapefile would cut Formation_Symbol to 10 chars.
        ("sdgs_Jolly_Geology.csv", "Jolly.gdb", "Jolly_Geology", "sdgs", 5),
        ("mbmg_MapUnitPolys.csv", "MapUnitPolys.shp", None, "mbmg", 4),
        ("lgs_Ball_Surface_Geology.csv", "Ball Surface Geology.shp", None, "lgs", 5),
        (
            "usgs_arcinfo_cudd_polygons.csv",
            "cudd_polygons.shp",
            None,
            "usgs_arcinfo",
            4,
        ),
        (
            "cgs_geo_poly_sr217_geo_poly.csv",
            "socal_Q_surficial_deposits.gdb",
            "geo_poly",
            "cgs_geo_poly",
            4,
        ),
        ("vt_surficial_PicoPeak_contact.csv", "contact.shp", None, "vt_surficial", 4),
        ("usgs_qga_geopoly.csv", "geopoly.shp", None, "usgs_qga", 5),
    ],
)
def test_ingest_attribute_family_produces_attribute_units(
    tmp_path, csv_name, container, layer, family, n_units
):
    d = tmp_path / "pub"
    d.mkdir()
    _layer_from_fixture(csv_name, d / container, layer)
    res = ing.ingest_local([d])
    assert res.selection.family.name == family
    assert len(res.units) == n_units
    assert {u["description_source"] for u in res.units} == {"attribute"}
    assert res.units[0]["source_locator"]["container"] == container


def test_cgs_geo_poly_long_ptype_still_finds_the_dmu_sidecar(tmp_path):
    """RGM-2 Oceanside: PTYPE holds offshore feature labels over 32 characters.
    The family names PTYPE as the unit column, so the DMU sidecar still matches."""
    codes = ["Qya", "Qoa", "Kgd", "Tsa", "area of acoustic anomaly, offshore", "Qya"]
    d = tmp_path / "pub"
    (d / "Shapefiles").mkdir(parents=True)
    geoms = [
        box(500_000 + i * 10, 4_500_000, 500_009 + i * 10, 4_500_009)
        for i in range(len(codes))
    ]
    gpd.GeoDataFrame({"PTYPE": codes}, geometry=geoms, crs=26911).to_file(
        d / "Shapefiles" / "Oceanside_geo_poly.shp"
    )
    pd.DataFrame(
        {
            "PTYPE": ["Qya", "Qoa", "Kgd", "Tsa"],
            "NAME": [
                "Young alluvial flood-plain deposits",
                "Old alluvial flood-plain deposits",
                "Granodiorite, undivided",
                "Santiago Formation",
            ],
            "AGE": ["Holocene", "late Pleistocene", "Cretaceous", "middle Eocene"],
            "DESCRIPTION": [
                "Sand and gravel.",
                "Reddish-brown sand.",
                "Biotite granodiorite.",
                "Sandstone and conglomerate.",
            ],
        }
    ).to_csv(d / "Shapefiles" / "Oceanside_DMU_Table.csv", index=False)

    res = ing.ingest_local([d])
    assert res.selection.family.name == "cgs_geo_poly"
    assert res.unit_column == "PTYPE"
    [sc] = [s for s in res.sidecars if s.description_source == "lookup_table"]
    assert sc.path == "Shapefiles/Oceanside_DMU_Table.csv"
    assert sc.coverage == pytest.approx(4 / 5)
    assert (
        next(u for u in sc.units if u["unit_code_norm"] == "Tsa")["age_text"]
        == "middle Eocene"
    )


def test_ingest_fgs_arcgis_export_with_mixed_polygon_types(tmp_path):
    # An ArcGIS f=geojson export writes Polygon for single-part features and
    # MultiPolygon for the rest; GDAL then calls the layer 'Unknown'. The
    # file is named after download_worker's storage key, not the layer.
    df = _csv("fgs_Stratigraphic_Geology.csv")
    feats = []
    for i, row in enumerate(df.to_dict("records")):
        ring = [[-82 + i, 28], [-81.5 + i, 28], [-81.5 + i, 28.5], [-82 + i, 28]]
        geom = (
            {"type": "Polygon", "coordinates": [ring]}
            if i % 2
            else {"type": "MultiPolygon", "coordinates": [[ring]]}
        )
        feats.append({"type": "Feature", "geometry": geom, "properties": row})
    path = tmp_path / "arcgis_layer.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": feats}))
    assert pyogrio.read_info(path)["geometry_type"] == "Unknown"

    res = ing.ingest_local([path])
    assert res.selection.family.name == "fgs"
    assert res.unit_column == "GEOLOGICUNITCODE"
    assert len(res.features) == 5
    assert {u["description_source"] for u in res.units} == {"attribute"}
    assert ing.local_coverage(res)["match_rate"] == 1.0


def test_scgs_general_reads_code_name_and_description():
    # SCGS's columns are named the other way round: Name is the abbreviation.
    units = read_dmu.units_from_attributes(
        _csv("scgs_general_SC_Geologic_Map.csv"),
        ds.FAMILY_BY_NAME["scgs_general"],
        "arcgis_layer",
    )
    by_code = {u["unit_code_norm"]: u for u in units}
    assert set(by_code) == {"ho", "ple", "bz", "gra", "ghsh"}
    assert by_code["ghsh"]["name"] == "Gold Hill/Silver Hill"
    assert by_code["ple"]["description"] == (
        "Contains recent fluvial sands, backbarrier muds (i.e. marsh), and "
        "barrier beach sands that are less than 3 million years."
    )
    assert by_code["ho"]["description"].startswith("Active deposition along the shore")
    assert all(u["description_source"] == "attribute" for u in units)
    assert by_code["bz"]["source_locator"]["column"] == "Name"


def test_ingest_scgs_general_arcgis_export(tmp_path):
    df = _csv("scgs_general_SC_Geologic_Map.csv")
    feats = []
    for i, row in enumerate(df.to_dict("records")):
        ring = [[-82 + i, 33], [-81.5 + i, 33], [-81.5 + i, 33.5], [-82 + i, 33]]
        geom = {"type": "MultiPolygon", "coordinates": [[ring]]}
        feats.append({"type": "Feature", "geometry": geom, "properties": row})
    path = tmp_path / "arcgis_layer.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": feats}))

    res = ing.ingest_local([path])
    assert res.selection.family.name == "scgs_general"
    assert res.unit_column == "Name"
    assert len(res.features) == 5
    assert all(u["description"] for u in res.units)
    assert ing.local_coverage(res)["match_rate"] == 1.0


def test_scgs_general_needs_the_description_column(tmp_path):
    # A layer with Name and Map_Unit but no units_desc is not this family.
    assert not ds._has_polygon_columns(
        ds.FAMILY_BY_NAME["scgs_general"],
        ds.Layer(
            path=tmp_path / "arcgis_layer.geojson",
            layer=None,
            name="arcgis_layer",
            geom_type="Polygon",
            fields=("Name", "Map_Unit"),
        ),
    )


def test_mixed_geometry_with_points_stays_unknown(tmp_path):
    ring = [[0, 0], [1, 0], [1, 1], [0, 0]]
    path = tmp_path / "mixed.geojson"
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {"type": "Polygon", "coordinates": [ring]},
                    },
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {"type": "Point", "coordinates": [0, 0]},
                    },
                ],
            }
        )
    )
    (layer,) = ds.inventory(path)[0].layers
    assert not layer.is_polygon


def _layer_export(root: Path, feats: list) -> Path:
    """One layer or table of a feature service as download_worker stores it."""
    root.mkdir()
    path = root / "arcgis_layer.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": feats}))
    return path


def _service_exports(tmp_path) -> tuple[Path, Path]:
    """KGS statewide_geology (#32): MapUnitPolys and DescriptionOfMapUnits
    exported apart, each as arcgis_layer.geojson."""
    ring = [[-98, 38], [-97, 38], [-97, 39], [-98, 38]]
    polys = _layer_export(
        tmp_path / "polys",
        [
            {
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [ring]},
                "properties": {"MapUnit": code, "Name": name},
            }
            for code, name in (("Qal3", "Alluvium"), ("Ql", "Loess"))
        ],
    )
    dmu = _layer_export(
        tmp_path / "dmu",
        [
            {
                "type": "Feature",
                "geometry": None,
                "properties": {
                    "MapUnit": code,
                    "Name": name,
                    "Age": "Pleistocene-Holocene",
                    "Description": text,
                },
            }
            for code, name, text in (
                ("Qal3", "Alluvium", "Clay, silt, sand and gravel."),
                ("Ql", "Loess", "Widespread, nonstratified, calcareous silt."),
            )
        ],
    )
    return polys, dmu


def test_service_dmu_table_export_describes_the_polygon_export(tmp_path):
    polys, dmu = _service_exports(tmp_path)
    # Another table of the service, with no unit column.
    glossary = _layer_export(
        tmp_path / "glossary",
        [{"type": "Feature", "geometry": None, "properties": {"Term": "loess"}}],
    )

    res = ing.ingest_local([polys, dmu, glossary])
    assert res.selection.family.name == "gems_partial"
    assert res.selection.unit_table.path == dmu
    assert res.unit_column == "MapUnit"
    assert {u["unit_code_raw"]: u["description"] for u in res.units} == {
        "Qal3": "Clay, silt, sand and gravel.",
        "Ql": "Widespread, nonstratified, calcareous silt.",
    }
    assert res.selection.family.description_source == "gems_dmu"
    assert ing.local_coverage(res)["description_rate"] == 1.0


def test_service_polygon_export_alone_keeps_no_family(tmp_path):
    polys, _ = _service_exports(tmp_path)
    res = ing.ingest_local([polys])
    assert res.selection.family is None
    assert res.units == []


# None: in this process. 120: in the child process the worker uses, which
# sees stand-ins for the FileReference rows and must still get their URLs
# (#299: the first live run wrote the rows with no URL).
@pytest.mark.parametrize("timeout", [None, 120])
def test_dmu_table_of_another_service_is_not_borrowed(tmp_path, timeout):
    polys, dmu = _service_exports(tmp_path)
    base = "https://services2.arcgis.com/x/arcgis/rest/services"
    polys_ref = {"id": "fr-0", "url": f"{base}/statewide_geology/FeatureServer/0"}

    def ingest(table_url):
        return ing.ingest_sources_budgeted(
            [(polys_ref, polys.parent), ({"id": "fr-4", "url": table_url}, dmu.parent)],
            tmp_path,
            timeout=timeout,
        )

    other = ingest(f"{base}/Shawnee_County/FeatureServer/4")
    assert other.selection.family is None
    assert other.units == []

    same = ingest(f"{base}/statewide_geology/FeatureServer/4")
    assert same.origin == polys_ref
    assert len(same.units) == 2
    # The rows say which layer of the service they were read from.
    assert {u["source_locator"]["url"] for u in same.units} == {
        f"{base}/statewide_geology/FeatureServer/4"
    }


def test_downloaded_arcgis_layer_export_is_not_a_document():
    ref = {
        "file_type": "arcgis_service",
        "url": "https://ca.dep.state.fl.us/arcgis/rest/services/OpenData/FGS_PUBLIC/MapServer/6",
    }
    assert not ing._is_document(ref)
    assert ing._is_document({"file_type": "pdf", "url": "https://x/OFR80.pdf"})


def test_mbmg_bundle_reads_the_gdb_not_the_shapefile_export(tmp_path):
    # MBMG GIS Data Bundle: <quad>_legacy.gdb next to a Shapefile/ export.
    d = tmp_path / "MBMG450_Belt"
    (d / "Shapefile").mkdir(parents=True)
    _layer_from_fixture(
        "mbmg_belt_legacy_MapUnitPolys.csv", d / "belt_legacy.gdb", "MapUnitPolys"
    )
    _layer_from_fixture(
        "mbmg_MapUnitPolys.csv", d / "Shapefile" / "MapUnitPolys.shp", None
    )
    res = ing.ingest_local([d])
    assert res.selection.group.kind == "gdb"
    assert res.selection.family.name == "mbmg"
    assert res.unit_column == "MapUnit"
    qal = next(u for u in res.units if u["unit_code_norm"] == "Qal")
    assert qal["source_locator"]["container"] == "belt_legacy.gdb"
    assert qal["age_text"] == "Holocene; Pleistocene"


def test_ingest_isgs_gmdm_reads_legend_table(tmp_path):
    """A GMDM .mdb as ogr2ogr converts it: Geo_Unit_Py + Geo_Unit_Legend_Tb
    (+ annotation polygons that must not be picked)."""
    legend = _csv("isgs_gmdm_Geo_Unit_Legend_Tb.csv")
    gpkg = tmp_path / "IGQElginSG_pgeo.gpkg"
    codes = ["h", "h", "c", "dg/h", "water"]
    polys = gpd.GeoDataFrame(
        {"GUAbbrev": codes, "GULabel": codes},
        geometry=[
            box(-88.3 + i * 0.001, 42.0, -88.299 + i * 0.001, 42.001)
            for i in range(len(codes))
        ],
        crs=4269,
    )
    pyogrio.write_dataframe(polys, gpkg, layer="Geo_Unit_Py")
    anno = polys.iloc[:1].assign(TextString="h")
    pyogrio.write_dataframe(anno, gpkg, layer="Geo_Unit_PyAnno")
    pyogrio.write_dataframe(legend, gpkg, layer="Geo_Unit_Legend_Tb")

    res = ing.ingest_local([gpkg])
    assert res.selection.family.name == "isgs_gmdm"
    assert res.selection.polygon.name == "Geo_Unit_Py"
    assert res.unit_column == "GUAbbrev"
    assert len(res.units) == 5
    assert {u["source_locator"]["table"] for u in res.units} == {"Geo_Unit_Legend_Tb"}
    cov = ing.local_coverage(res)
    assert (cov["codes_in_features"], cov["codes_matched"]) == (4, 4)
    assert cov["codes_with_description"] == 3  # water has none


class _RecordingConn:
    def __init__(self):
        self.calls = []

    def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))


def test_write_map_units_uses_attribute_source():
    fam = ds.FAMILY_BY_NAME["dogami_legacy"]
    units = read_dmu.units_from_attributes(
        _csv("dogami_legacy_map_polygons.csv"), fam, "map_polygons"
    )
    conn = _RecordingConn()
    ing._write_map_units(conn, "ds-1", "fr-1", fam, units)
    deletes = [p for sql, p in conn.calls if "DELETE FROM map_unit" in sql]
    inserts = [p for sql, p in conn.calls if "INSERT INTO map_unit" in sql]
    assert deletes == [{"did": "ds-1", "src": "attribute"}]
    assert len(inserts) == 5
    assert {p["description_source"] for p in inserts} == {"attribute"}
    assert {p["schema_family"] for p in inserts} == {"dogami_legacy"}
    assert json.loads(inserts[0]["source_locator"])["layer"] == "map_polygons"


def test_vt_surficial_unit_polygons_beat_the_bedrock_and_aquifer_layers(tmp_path):
    # A Vermont town zip: the contacts polygons sit next to aquifer and
    # bedrock polygon layers that also carry a LithCode.
    d = tmp_path / "pub"
    d.mkdir()
    _layer_from_fixture(
        "vt_surficial_Craftsbury_Contacts.csv", d / "Contacts.shp", None
    )
    _layer_from_fixture(
        "vt_surficial_Craftsbury_Contacts.csv", d / "hydrogeologic_unit.shp", None
    )
    _layer_from_fixture(
        "vt_surficial_Craftsbury_Contacts.csv",
        d / "Cabot100kBedrockContactPolys.shp",
        None,
    )
    res = ing.ingest_local([d])
    assert res.selection.family.name == "vt_surficial"
    assert res.selection.polygon.name == "Contacts"
    assert res.unit_column == "LithCode"
    assert [u["name"] for u in res.units] == [
        "till",
        "thin till",
        "ice-contact deposit",
        "wetland",
    ]
