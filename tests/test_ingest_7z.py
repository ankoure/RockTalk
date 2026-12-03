"""7-zip archives in ingest_features.expand_archive (issue #28).

NMBGMR ships its GIS data as ArcGIS map packages (.mpk) and project packages
(.ppkx), which are 7-zip archives around a file geodatabase. Fixtures are
built on the fly with py7zr.
"""

import os
import zipfile
import zlib

import geopandas as gpd
import pandas as pd
import py7zr
import pyogrio
import pytest
from shapely.geometry import box

from ingest import ingest_features as ing
from ingest.ingest_features import expand_archive


def _7z(path, files):
    with py7zr.SevenZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(data, name)
    return path


def _work(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    return work


def test_mpk_layout_is_unpacked(tmp_path):
    # Shape of MagdalenaGap_GM44Plate2.mpk: the same gdb for two ArcGIS
    # versions, basemap shapefiles under commondata/, package metadata.
    mpk = _7z(
        tmp_path / "MagdalenaGap_GM44Plate2.mpk",
        {
            "v10/magdalenagap.gdb/a00000001.gdbtable": b"x",
            "v105/magdalenagap.gdb/a00000001.gdbtable": b"x",
            "commondata/basemap/nm_counties83.shp": b"shp",
            "esriinfo/iteminfo.xml": b"<ESRI_ItemInformation/>",
        },
    )
    root = expand_archive(mpk, _work(tmp_path) / "out")
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*.gdb")) == [
        "v10/magdalenagap.gdb",
        "v105/magdalenagap.gdb",
    ]
    assert (root / "commondata/basemap/nm_counties83.shp").read_bytes() == b"shp"


def test_7z_is_sniffed_not_suffixed(tmp_path):
    # S3 keys inherit URL names, which need not end in .mpk.
    blob = _7z(tmp_path / "download", {"x.gdb/a00000001.gdbtable": b"x"})
    root = expand_archive(blob, _work(tmp_path) / "out")
    assert [p.name for p in root.rglob("*.gdb")] == ["x.gdb"]


def test_package_nested_in_zip_is_unpacked(tmp_path):
    mpk = _7z(tmp_path / "inner.mpk", {"v10/inner.gdb/a00000001.gdbtable": b"x"})
    outer = tmp_path / "GM-44_complete.zip"
    with zipfile.ZipFile(outer, "w") as zf:
        zf.write(mpk, "GISdata/inner.mpk")
        zf.writestr("GM-44.pdf", b"%PDF")
    root = expand_archive(outer, _work(tmp_path) / "out")
    assert [p.relative_to(root).as_posix() for p in root.rglob("*.gdb")] == [
        "GISdata/inner_unz/v10/inner.gdb"
    ]


def _rename_member(path, old, new):
    """Rename a member in place. py7zr refuses to write a name like
    ``../x``, so write a same-length placeholder into a plain (unencoded)
    header, patch it, and fix the header CRCs."""
    blob = bytearray(path.read_bytes())
    old_b, new_b = old.encode("utf-16-le"), new.encode("utf-16-le")
    assert len(old_b) == len(new_b) and blob.count(old_b) == 1
    i = blob.index(old_b)
    blob[i : i + len(old_b)] = new_b
    # Start header: StartHeaderCRC(4) NextHeaderOffset(8) NextHeaderSize(8) NextHeaderCRC(4)
    off = int.from_bytes(blob[12:20], "little") + 32
    size = int.from_bytes(blob[20:28], "little")
    blob[28:32] = zlib.crc32(blob[off : off + size]).to_bytes(4, "little")
    blob[8:12] = zlib.crc32(blob[12:32]).to_bytes(4, "little")
    path.write_bytes(bytes(blob))


def test_unsafe_members_are_skipped(tmp_path):
    mpk = tmp_path / "evil.mpk"
    with py7zr.SevenZipFile(mpk, "w") as z:
        z.set_encoded_header_mode(False)
        z.writestr(b"x", "__/escape.txt")
        z.writestr(b"fine", "ok/data.txt")
    _rename_member(mpk, "__/escape.txt", "../escape.txt")
    with py7zr.SevenZipFile(mpk) as z:
        assert "../escape.txt" in z.getnames()
    work = _work(tmp_path)
    root = expand_archive(mpk, work / "out")
    assert (root / "ok/data.txt").read_bytes() == b"fine"
    assert not (work / "escape.txt").exists()
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_symlink_members_are_skipped(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "real.txt").write_bytes(b"data")
    os.symlink("/etc/passwd", src / "link")
    mpk = tmp_path / "links.mpk"
    with py7zr.SevenZipFile(mpk, "w") as z:
        z.write(src / "real.txt", "real.txt")
        z.write(src / "link", "link")
    root = expand_archive(mpk, _work(tmp_path) / "out")
    assert (root / "real.txt").read_bytes() == b"data"
    assert not (root / "link").exists() and not (root / "link").is_symlink()


def test_size_guard(tmp_path, monkeypatch):
    mpk = _7z(tmp_path / "big.mpk", {"a.bin": b"0" * 1000})
    monkeypatch.setattr(ing, "MAX_UNCOMPRESSED_BYTES", 100)
    with pytest.raises(ValueError, match="refusing"):
        expand_archive(mpk, _work(tmp_path) / "out")


@pytest.mark.parametrize("encrypted_header", [True, False])
def test_encrypted_package_is_refused(tmp_path, encrypted_header):
    mpk = tmp_path / "secret.mpk"
    with py7zr.SevenZipFile(mpk, "w", password="pw") as z:
        z.set_encrypted_header(encrypted_header)
        z.writestr(b"x", "a.txt")
    with pytest.raises(ValueError, match="encrypted"):
        expand_archive(mpk, _work(tmp_path) / "out")


def test_broken_nested_package_is_skipped(tmp_path):
    # A truncated .mpk inside a zip is logged and left as a plain file.
    good = _7z(tmp_path / "x.mpk", {"x.gdb/a00000001.gdbtable": b"x" * 100})
    outer = tmp_path / "outer.zip"
    with zipfile.ZipFile(outer, "w") as zf:
        zf.writestr("GISdata/broken.mpk", good.read_bytes()[:40])
        zf.writestr("readme.txt", b"hi")
    root = expand_archive(outer, _work(tmp_path) / "out")
    assert (root / "GISdata/broken.mpk").is_file()
    assert (root / "readme.txt").exists()


def test_ingest_local_reads_gdb_from_mpk(tmp_path):
    # End to end: a GeMS gdb inside a map package, next to a basemap
    # shapefile that must not be picked.
    pkg = tmp_path / "pkg"
    gdb = pkg / "v10" / "quad.gdb"
    gdb.parent.mkdir(parents=True)
    polys = gpd.GeoDataFrame(
        {"MapUnit": ["Qal", "Qc", "Qal"]},
        geometry=[
            box(500_000 + i * 10, 3_600_000, 500_009 + i * 10, 3_600_009)
            for i in range(3)
        ],
        crs=26913,
    )
    pyogrio.write_dataframe(polys, gdb, layer="MapUnitPolys", driver="OpenFileGDB")
    dmu = pd.DataFrame(
        [
            {
                "MapUnit": "Qal",
                "Name": "Alluvium",
                "Age": "Holocene",
                "Description": "Sand and gravel",
                "ParagraphStyle": "DMUUnit1",
            },
            {
                "MapUnit": "Qc",
                "Name": "Colluvium",
                "Age": "Pleistocene",
                "Description": "Diamicton",
                "ParagraphStyle": "DMUUnit1",
            },
        ]
    )
    pyogrio.write_dataframe(
        dmu, gdb, layer="DescriptionOfMapUnits", driver="OpenFileGDB"
    )
    basemap = pkg / "commondata" / "24k"
    basemap.mkdir(parents=True)
    pyogrio.write_dataframe(
        gpd.GeoDataFrame({"NAME": ["quad"]}, geometry=[box(0, 0, 1, 1)], crs=4326),
        basemap / "nm_outline.shp",
    )

    mpk = tmp_path / "quad.mpk"
    with py7zr.SevenZipFile(mpk, "w") as z:
        z.writeall(pkg, "")

    res = ing.ingest_local([mpk])
    assert res.selection.group.path.name == "quad.gdb"
    assert res.selection.polygon.name == "MapUnitPolys"
    assert {u["unit_code_raw"] for u in res.units if u.get("unit_code_raw")} == {
        "Qal",
        "Qc",
    }
    assert len(res.features) == 3
