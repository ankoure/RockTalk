"""Nested-zip expansion in the feature ingester (issue #17)."""

import io
import zipfile

from ingest.ingest_features import MAX_ZIP_DEPTH, expand_archive


def _zip_bytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_nested_gdb_zip_is_found(tmp_path):
    # Shape of DGGS pir2002_001c_..._fed_gems.zip: inner db package + metadata.
    inner = _zip_bytes({"eagle_a1.gdb/a00000001.gdbtable": b"x"})
    deeper = _zip_bytes({"too_deep.gdb/a00000001.gdbtable": b"x"})
    outer = tmp_path / "pir2002_001c_fed_gems.zip"
    outer.write_bytes(
        _zip_bytes(
            {
                "eagle_a1_fed_gems_db_pkg.zip": inner,
                "metadata/PIR2002-1C.xml": b"<metadata/>",
                "README.txt": b"readme",
            }
        )
    )
    nested_twice = _zip_bytes({"level2.zip": deeper})
    with zipfile.ZipFile(outer, "a") as zf:
        zf.writestr("extras/level1.zip", nested_twice)

    workdir = tmp_path / "work"
    workdir.mkdir()
    root = expand_archive(outer, workdir / "out")

    assert [p.name for p in root.rglob("*.gdb")] == ["eagle_a1.gdb"]
    # Nesting is expanded up to MAX_ZIP_DEPTH archives deep.
    assert MAX_ZIP_DEPTH == 2
    assert not list(root.rglob("too_deep.gdb"))


def test_flat_zip_unchanged(tmp_path):
    outer = tmp_path / "map.zip"
    outer.write_bytes(_zip_bytes({"map.shp": b"x", "map.dbf": b"x"}))
    workdir = tmp_path / "work"
    workdir.mkdir()
    root = expand_archive(outer, workdir / "out")
    assert sorted(p.name for p in root.iterdir()) == ["map.dbf", "map.shp"]
