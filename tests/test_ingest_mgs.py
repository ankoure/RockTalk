"""Minnesota Geological Survey packages in the ingester (#19).

* a shapefile cut from a coverage repeats a column name;
* a shapefile with no CRS stated anywhere takes the one in manual_crs.csv;
* a self-extracting zip (.exe) inside the archive is opened;
* a layer with only MGSCODE gets the map label from MGS's code list.
"""

from __future__ import annotations

import hashlib
import zipfile

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import box

from ingest import ingest_features as ing
from ingest import mgs_codes
from ingest.detect_schema import Layer


def _shapefile(path, crs=None, **columns):
    n = len(next(iter(columns.values())))
    gdf = gpd.GeoDataFrame(
        columns,
        geometry=[box(480000 + i, 4950000, 480001 + i, 4950001) for i in range(n)],
        crs=crs,
    )
    gdf.to_file(path)
    return path


# ---------------------------------------------------------------------------
# Repeated column names
# ---------------------------------------------------------------------------


def test_repeated_column_names_are_numbered():
    df = pd.DataFrame(
        [[1, 2, "Qa", 3]],
        columns=["SGPG83_DNR", "SGPG83_DNR", "MAP_LABEL", "SGPG83_DNR"],
    )
    out = ing._unique_columns(df)
    assert list(out.columns) == [
        "SGPG83_DNR",
        "SGPG83_DNR_2",
        "MAP_LABEL",
        "SGPG83_DNR_3",
    ]
    assert out.iloc[0].tolist() == [1, 2, "Qa", 3]


def test_numbered_name_steps_over_one_already_there():
    df = pd.DataFrame([[1, 2, 3]], columns=["A", "A_2", "A"])
    assert list(ing._unique_columns(df).columns) == ["A", "A_2", "A_3"]


def test_unique_column_names_are_left_alone():
    df = pd.DataFrame({"A": [1], "B": [2]})
    assert ing._unique_columns(df) is df


# ---------------------------------------------------------------------------
# manual_crs.csv
# ---------------------------------------------------------------------------


def test_manual_crs_is_keyed_on_the_file_content(tmp_path):
    shp = _shapefile(tmp_path / "sgpg.shp", MAP_LABEL=["st", "fd"])
    sha = hashlib.sha256(shp.read_bytes()).hexdigest()
    table = tmp_path / "manual_crs.csv"
    table.write_text(f"sha256,file,crs,evidence\n{sha},sgpg.shp,EPSG:26915,checked\n")
    crs, where = ing.manual_crs(shp, table)
    assert crs.to_epsg() == 26915 and "manual_crs.csv" in where

    other = _shapefile(tmp_path / "other.shp", MAP_LABEL=["st"])
    assert ing.manual_crs(other, table) == (None, None)


def test_read_layer_asks_manual_crs_last(tmp_path, monkeypatch):
    shp = _shapefile(tmp_path / "sgpg.shp", MAP_LABEL=["st", "fd"])
    layer = Layer(path=shp, layer=None, name="sgpg", geom_type="Polygon")
    with pytest.raises(ing.MissingCRS):
        ing.read_layer(layer, tmp_path)

    sha = hashlib.sha256(shp.read_bytes()).hexdigest()
    table = tmp_path / "manual_crs.csv"
    table.write_text(f"sha256,file,crs,evidence\n{sha},sgpg.shp,EPSG:26915,checked\n")
    monkeypatch.setattr(ing, "MANUAL_CRS_CSV", table)
    gdf, crs = ing.read_layer(layer, tmp_path)
    assert crs.to_epsg() == 26915 and len(gdf) == 2


def test_every_manual_crs_row_parses_and_says_why():
    import csv

    from pyproj import CRS

    with ing.MANUAL_CRS_CSV.open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows
    for r in rows:
        assert len(r["sha256"]) == 64
        assert CRS.from_user_input(r["crs"]).is_projected
        assert len(r["evidence"]) > 40


# ---------------------------------------------------------------------------
# Self-extracting zips
# ---------------------------------------------------------------------------


def test_self_extracting_zip_inside_an_archive_is_opened(tmp_path):
    inner = tmp_path / "rrv.exe"
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("RRPGSG.E00", "EXP  0\n")
    outer = tmp_path / "extras.zip"
    with zipfile.ZipFile(outer, "w") as zf:
        zf.write(inner, "dos/rrv.exe")
        zf.writestr("dos/setup.exe", b"MZ\x90\x00 not an archive")
    root = ing.expand_archive(outer, tmp_path / "out")
    assert (root / "dos" / "rrv_unz" / "RRPGSG.E00").is_file()
    assert not (root / "dos" / "setup_unz").exists()


# ---------------------------------------------------------------------------
# MGSCODE -> map label
# ---------------------------------------------------------------------------


def _coverage(codes, **extra):
    return pd.DataFrame({"MGSCODE": codes, "UNIT_CODE": "", "MAPLABEL": "", **extra})


def test_labels_come_from_the_code_list():
    # RHA-2: Bemis till, supraglacial till, ice-walled lake; peat and lakes
    # have no label in the list.
    df = _coverage([443501, 443500, 443526, 443001, 421, 443500])
    out = mgs_codes.add_labels(df)
    assert out[mgs_codes.LABEL_COLUMN].tolist() == [
        "tbd",
        "thd",
        "gl",
        None,
        None,
        "thd",
    ]
    assert out["MGSCODE"].tolist() == df["MGSCODE"].tolist()
    assert mgs_codes.LABEL_COLUMN not in df.columns


def test_a_layer_with_its_own_labels_is_left_alone():
    df = _coverage([443501, 443500, 443526], MAP_LABEL=["tbd", "thd", "gl"])
    assert mgs_codes.add_labels(df) is df


def test_codes_mostly_outside_the_list_get_no_column():
    # Anoka 30x60 (M-97): Des Moines lobe codes the 1995 list doesn't have.
    df = _coverage([443113, 443119, 443120, 443131, 443001, 443002, 421])
    assert mgs_codes.add_labels(df) is df


def test_a_layer_without_mgscode_is_left_alone():
    df = pd.DataFrame({"MAP_LABEL": ["Qa"]})
    assert mgs_codes.add_labels(df) is df


def test_name_units_are_name_only_lookup_rows():
    out = mgs_codes.add_labels(_coverage([443402, 443421, 443417, 421]))
    side = mgs_codes.name_units(out)
    assert side.description_source == "lookup_table"
    assert side.unit_column == mgs_codes.LABEL_COLUMN
    units = {u["unit_code_raw"]: u for u in side.units}
    assert set(units) == {"Qls", "Qro"}  # 443402 and 443421 are both Qls
    assert units["Qro"]["name"] == "river sediment, overbank - Pleistocene"
    assert units["Qro"]["description"] is None
    assert units["Qro"]["source_locator"] == {
        "table": "mgs_codes.csv",
        "mgscode": "443417",
    }


def test_code_list_has_one_label_per_code():
    listed = mgs_codes.code_list()
    assert listed["443500"] == ("thd", "supraglacial till")
    assert all(
        c.startswith(("4434", "4435")) and label for c, (label, _) in listed.items()
    )
