"""Tesseract for the legend extractors: running it on a PNG, and reading its
TSV output.

extract_pdf_dmu and csd_units re-read single box labels and do without
Tesseract (the label stays unread). kgs_legend and vgs_legend read whole
legend regions and can't, so they pass ``required=True``.
"""

from __future__ import annotations

import csv
import logging
import shutil
import subprocess
from dataclasses import dataclass
from typing import Sequence

log = logging.getLogger(__name__)

# For a whole legend region (kgs_legend, vgs_legend). The slowest measured,
# a 63 Mpx panel at 300 dpi, took 11 s; this only stops a run that hangs.
REGION_TIMEOUT = 300


def require_tesseract() -> str:
    """The tesseract binary; RuntimeError when it isn't installed."""
    exe = shutil.which("tesseract")
    if exe is None:
        raise RuntimeError("tesseract is not installed (apt install tesseract-ocr)")
    return exe


def tesseract(
    png: bytes,
    *,
    psm: int,
    config: Sequence[str] = (),
    tsv: bool = False,
    timeout: float = 60,
    required: bool = False,
) -> str:
    """Tesseract's output for a PNG passed on stdin: plain text, or its TSV
    with ``tsv``. ``config`` is extra arguments, such as
    ``["-c", "tessedit_char_whitelist=..."]``.

    With ``required``, a missing binary, a failed run or a timeout raise.
    Otherwise they give '', and a failed run or timeout is logged.
    """
    exe = require_tesseract() if required else shutil.which("tesseract")
    if exe is None:
        return ""
    cmd = [exe, "stdin", "stdout", "--psm", str(psm), *config]
    if tsv:
        cmd.append("tsv")
    try:
        res = subprocess.run(
            cmd, input=png, capture_output=True, timeout=timeout, check=required
        )
    except (OSError, subprocess.SubprocessError) as e:
        if required:
            raise
        log.warning("tesseract failed: %s", e)
        return ""
    return res.stdout.decode("utf-8", "replace")


@dataclass(frozen=True)
class OcrWord:
    text: str
    bbox: tuple[float, float, float, float]  # PDF points
    line: tuple[str, str, str]  # Tesseract's (block_num, par_num, line_num)


def tsv_words(
    tsv: str,
    *,
    origin: tuple[float, float] = (0.0, 0.0),
    scale: float = 1.0,
    min_conf: float | None = 10,
) -> list[OcrWord]:
    """The words in Tesseract's TSV output that aren't blank and have a
    confidence of at least ``min_conf`` (None: any), in reading order.

    Pixel boxes become ``origin + pixels / scale``: PDF points when ``scale``
    is the render's pixels per point (dpi / 72) and ``origin`` the rendered
    rect's top left.
    """
    ox, oy = origin
    out = []
    for w in csv.DictReader(tsv.splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE):
        if w.get("level") != "5" or not (w.get("text") or "").strip():
            continue
        if min_conf is not None and float(w.get("conf") or -1) < min_conf:
            continue
        x0, y0 = int(w["left"]), int(w["top"])
        x1, y1 = x0 + int(w["width"]), y0 + int(w["height"])
        out.append(
            OcrWord(
                w["text"],
                (ox + x0 / scale, oy + y0 / scale, ox + x1 / scale, oy + y1 / scale),
                (w["block_num"], w["par_num"], w["line_num"]),
            )
        )
    return out
