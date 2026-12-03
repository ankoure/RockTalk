"""Tarball unpacking in ingest_features.expand_archive (issue #14: .tar.Z)."""

import io
import shutil
import subprocess
import tarfile

import pytest

from ingest.ingest_features import expand_archive


def _make_tar(path, members):
    with tarfile.open(path, "w") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


@pytest.mark.skipif(shutil.which("compress") is None, reason="needs compress(1)")
def test_tar_z_is_unpacked(tmp_path):
    # OFR 97-97 ships its database as al_q1.tar.Z (Unix compress / LZW).
    tar = tmp_path / "al_q1.tar"
    _make_tar(tar, {"al_q1/arc.adf": b"cov", "al_q1_readme.txt": b"hi"})
    subprocess.run(["compress", "-f", str(tar)], check=True)
    work = tmp_path / "work"
    work.mkdir()
    out = expand_archive(tmp_path / "al_q1.tar.Z", work / "out")
    assert (out / "al_q1" / "arc.adf").read_bytes() == b"cov"
    assert (out / "al_q1_readme.txt").exists()


def test_tar_gz_rejects_path_traversal(tmp_path):
    tgz = tmp_path / "evil.tar.gz"
    with tarfile.open(tgz, "w:gz") as tf:
        info = tarfile.TarInfo("../escape.txt")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(tarfile.FilterError):
        expand_archive(tgz, work / "out")
    assert not (tmp_path / "escape.txt").exists()


def test_other_files_pass_through(tmp_path):
    pdf = tmp_path / "map.pdf"
    pdf.write_bytes(b"%PDF")
    assert expand_archive(pdf, tmp_path / "out") == pdf
