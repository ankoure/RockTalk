"""Tesseract runner and TSV words (rocktalk/descriptions/ocr.py). The TSV
tests need no tesseract; the one that runs it skips without the binary."""

import logging
import shutil
import subprocess
from types import SimpleNamespace

import pymupdf
import pytest

from descriptions import ocr

needs_tesseract = pytest.mark.skipif(
    shutil.which("tesseract") is None, reason="tesseract is not installed"
)

HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
TSV = "\n".join(
    [
        HEADER,
        "4\t1\t1\t1\t1\t0\t100\t40\t120\t20\t-1\t",  # a line row: not a word
        "5\t1\t1\t1\t1\t1\t100\t40\t60\t20\t95.5\tDune",
        "5\t1\t1\t1\t1\t2\t170\t40\t50\t20\t9.9\t~",  # under min_conf
        "5\t1\t1\t1\t1\t3\t230\t40\t10\t20\t90\t ",  # blank
        "5\t1\t2\t1\t1\t1\t20\t120\t70\t20\t10\tFine",  # exactly min_conf
    ]
)


def test_tsv_words_filters_and_scales_to_points():
    words = ocr.tsv_words(TSV, origin=(1000.0, 500.0), scale=2.0)
    assert words == [
        ocr.OcrWord("Dune", (1050.0, 520.0, 1080.0, 530.0), ("1", "1", "1")),
        ocr.OcrWord("Fine", (1010.0, 560.0, 1045.0, 570.0), ("2", "1", "1")),
    ]


def test_tsv_words_without_a_confidence_floor():
    assert [w.text for w in ocr.tsv_words(TSV, min_conf=None)] == ["Dune", "~", "Fine"]
    assert ocr.tsv_words(HEADER) == [] and ocr.tsv_words("") == []


@pytest.fixture
def runs(monkeypatch):
    """Fake subprocess.run in ocr; records (cmd, kwargs)."""
    calls = []
    monkeypatch.setattr(ocr.shutil, "which", lambda name: f"/usr/bin/{name}")

    def run(cmd, **kw):
        calls.append((cmd, kw))
        return SimpleNamespace(stdout="Qal\n".encode())

    monkeypatch.setattr(ocr.subprocess, "run", run)
    return calls


def test_command_and_stdin(runs):
    png = b"\x89PNG"
    assert ocr.tesseract(png, psm=7, config=["-c", "x=1"], tsv=True) == "Qal\n"
    ((cmd, kw),) = runs
    assert cmd == [
        "/usr/bin/tesseract",
        "stdin",
        "stdout",
        "--psm",
        "7",
        "-c",
        "x=1",
        "tsv",
    ]
    assert kw["input"] == png and kw["timeout"] == 60 and kw["check"] is False


def test_required_checks_the_exit_status(runs):
    ocr.tesseract(b"", psm=4, timeout=ocr.REGION_TIMEOUT, required=True)
    assert runs[0][1]["check"] is True and runs[0][1]["timeout"] == 300


def test_missing_binary(monkeypatch):
    monkeypatch.setattr(ocr.shutil, "which", lambda name: None)
    assert ocr.tesseract(b"", psm=7) == ""
    with pytest.raises(RuntimeError, match="tesseract is not installed"):
        ocr.tesseract(b"", psm=7, required=True)
    with pytest.raises(RuntimeError, match="tesseract is not installed"):
        ocr.require_tesseract()


@pytest.mark.parametrize(
    "error",
    [
        subprocess.TimeoutExpired(["tesseract"], 60),
        subprocess.CalledProcessError(1, ["tesseract"]),
        OSError("exec format error"),
    ],
)
def test_a_failed_run(monkeypatch, caplog, error):
    monkeypatch.setattr(ocr.shutil, "which", lambda name: "/usr/bin/tesseract")

    def run(cmd, **kw):
        raise error

    monkeypatch.setattr(ocr.subprocess, "run", run)
    with caplog.at_level(logging.WARNING, logger="descriptions.ocr"):
        assert ocr.tesseract(b"", psm=7) == ""
    assert caplog.records[0].getMessage().startswith("tesseract failed: ")
    with pytest.raises(type(error)):
        ocr.tesseract(b"", psm=7, required=True)


@needs_tesseract
def test_reads_a_rendered_label():
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=60)
    page.insert_text((20, 40), "Qal Alluvium", fontname="helv", fontsize=24)
    png = page.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY).tobytes("png")
    assert ocr.tesseract(png, psm=7, required=True).strip() == "Qal Alluvium"
    words = ocr.tsv_words(
        ocr.tesseract(png, psm=7, tsv=True, required=True), scale=300 / 72
    )
    assert [w.text for w in words] == ["Qal", "Alluvium"]
    assert 15 < words[0].bbox[0] < 25 and 20 < words[0].bbox[3] < 45  # points
