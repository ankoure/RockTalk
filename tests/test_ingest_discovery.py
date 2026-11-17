"""Vector-source discovery in ingest_features (issue #20)."""

import pytest

pytest.importorskip("pyogrio")
from ingest_features import _discover_vector_source  # noqa: E402


def make(root, *rel_dirs, files=()):
    for d in rel_dirs:
        (root / d).mkdir(parents=True, exist_ok=True)
    for f in files:
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_bytes(b"")


def test_cgs_open_file_zip_skips_topo_basemap(tmp_path):
    # Layout of OF-22-08.zip (Windsor): GeMS gdb, a USGS topo basemap gdb,
    # and the GeMS "open" shapefile/CSV export.
    make(
        tmp_path,
        "OF-22-08_Windsor_Basemap/VECTOR_Windsor_CO_7_5_Min_GDB.gdb",
        "OF-22-08_Windsor.gdb",
        files=["OF-22-08_Windsor_open/MapUnitPolys.shp",
               "OF-22-08_Windsor_open/DescriptionOfMapUnits.csv"],
    )
    assert _discover_vector_source(tmp_path) == tmp_path / "OF-22-08_Windsor.gdb"


def test_basemap_only_gdb_falls_through_to_shapefile(tmp_path):
    make(
        tmp_path,
        "Basemap/VECTOR_Foo_CO_7_5_Min_GDB.gdb",
        files=["data/geology.shp"],
    )
    assert _discover_vector_source(tmp_path) == tmp_path / "data/geology.shp"


def test_gdb_choice_is_deterministic_shallowest_first(tmp_path):
    make(tmp_path, "a/b/deep.gdb", "z_top.gdb")
    assert _discover_vector_source(tmp_path) == tmp_path / "z_top.gdb"
