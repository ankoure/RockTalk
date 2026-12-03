"""Unit descriptions from Vermont Geological Survey map-sheet legends (#30, #6).

Every VGS surficial map sheet (2007-2022) sets its Description of Map Units
in a column right of the map: a coloured box with the unit code, and the
unit's ``Name: description`` (or ``Name. Description``) beside it. The
generic extractor (``extract_pdf_dmu.py``) reads these legends when the box
labels and the text are in the text layer (Craftsbury, Joes Pond, Roxbury,
Barnet). It reads nothing from two kinds of sheet:

- scans with no text layer (Burlington, Colchester, Charlotte, Williston,
  Plainfield, Richmond, Rutland, ...). Full-page OCR reads the text but not
  the small codes printed on coloured boxes;
- sheets whose box labels are drawn as outlines and whose text layer splits
  words at every kerning pair (Groton, Woodsville, East Corinth, Barre East,
  and the VG2022-1..3 sheets).

This module reads the legend from the rendered page instead:

1. **Boxes.** A low-resolution render is scanned row by row for runs of
   coloured (or grey) fill of legend-box size; runs stacked into a
   rectangle are boxes, and boxes sharing a left edge are a legend column.
2. **Labels.** Each box is rendered at high resolution and binarised so
   that only dark, unsaturated pixels (the label) stay black, whatever the
   fill colour, then read by Tesseract as one line.
3. **Text.** The column beside the boxes is OCR'd at 300 dpi. Lines level
   with a box, down to the next box, are that unit's entry. Lines that
   start left of the text column (in the box column, where no box is) are
   group paragraphs ("Fine sand (fs) and very fine sand (vfs): ...").
4. **Codes.** Box labels are matched one-to-one to the dataset's feature
   codes by an OCR-aware edit distance (``vis`` -> ``vfs``, ``Mos`` ->
   ``mcs``). The unit name's initials are a second signal: Wright's codes
   abbreviate the name ("Very fine sand, silt and clay" -> ``vfs-s-c``), and
   the 2020s codes are an age letter plus the name's initials ("Alluvial Fan
   Deposits" under "Holocene Deposits" -> ``Haf``).

A unit listed by name only under a group paragraph ("vfs  Very fine sand")
takes the group's text as its description; ``source_locator.group`` says
so. The same holds for name-only units under a described unit at the head
of a group (Colchester ``s`` and ``s-vfs`` under ``s-c``, "Champlain Sea
Clay: Gray silt (s) and clay (c) ...").

Rows go to ``map_unit`` as ``pdf_ocr`` with ``source_locator.extractor =
'vgs_legend'``. A run replaces only this extractor's rows, and only for
codes the generic extractor left without a description, so rows it read
from the text layer are kept.

Usage::

    uv run python rocktalk/descriptions/vgs_legend.py sheet.pdf --codes Ha,Haf,Pt,...
    uv run python rocktalk/descriptions/vgs_legend.py --dataset-id <uuid> --dry-run
    uv run python rocktalk/descriptions/vgs_legend.py --all            # every VGS dataset
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pymupdf

if __package__ in (
    None,
    "",
):  # run as rocktalk/descriptions/vgs_legend.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import s3_cache
from descriptions.extract_pdf_dmu import (
    AGE_RE,
    DEFAULT_REVIEW_CSV,
    CodeSet,
    UnitRow,
    _codes_from_dataset,
    _sibling_refs,
    archive_refs,
    normalize_code,
    rank_sibling_docs,
    write_review_queue,
    zip_pdfs,
)
from units.unit_codes import fold_unit_code

log = logging.getLogger("vgs_legend")

EXTRACTOR = "vgs_legend"
PUBLISHER = "Vermont Geological Survey"

# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

BOX_DPI = 50  # box search resolution
CHECK_DPI = 100  # box check: the letters of a word stay apart
TEXT_DPI = 300  # legend text OCR resolution
BOX_W = (14.0, 160.0)  # legend box width, points
BOX_H = (7.0, 80.0)  # legend box height, points
MIN_BOXES = 3
LEFT_CLEAR = 8.0  # white left of a legend box, points (words in a
# paragraph have a neighbour closer than that)


def render(page: pymupdf.Page, rect: pymupdf.Rect, dpi: float) -> np.ndarray:
    """RGB pixels of ``rect`` at ``dpi`` (height x width x 3)."""
    zoom = dpi / 72
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(zoom, zoom),
        clip=rect,
        alpha=False,
        colorspace=pymupdf.csRGB,
    )
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)


def binarise(rgb: np.ndarray, threshold: int = 110) -> np.ndarray:
    """Grey image with ink black and everything else (any fill colour)
    white, so a code printed on a purple or navy box reads like one on
    white. Ink is dark and unsaturated, and well below the fill's
    brightness: on a dark grey box (Woodsville ``af``) only the text is
    darker still."""
    a = rgb.astype(np.int16)
    mx, mn = a.max(2), a.min(2)
    fill, sat = int(np.median(mx)), int(np.median(mx - mn))
    cut = threshold if (fill > threshold + 40 or sat > 60) else max(fill - 45, 25)
    ink = (mx < cut) & (mx - mn < 60)
    return np.where(ink, 0, 255).astype(np.uint8)


# --------------------------------------------------------------------------
# Boxes
# --------------------------------------------------------------------------


@dataclass
class Box:
    page: int  # 0-based
    rect: tuple[float, float, float, float]  # PDF points
    label: str = ""  # as OCR'd

    @property
    def x0(self):
        return self.rect[0]

    @property
    def y0(self):
        return self.rect[1]

    @property
    def x1(self):
        return self.rect[2]

    @property
    def y1(self):
        return self.rect[3]

    @property
    def h(self):
        return self.rect[3] - self.rect[1]

    @property
    def w(self):
        return self.rect[2] - self.rect[0]


def _runs(row: np.ndarray) -> list[tuple[int, int]]:
    """[x0, x1) runs of True in a 1-D bool array."""
    d = np.diff(np.concatenate(([0], row.view(np.int8), [0])))
    starts, ends = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
    return list(zip(starts.tolist(), ends.tolist()))


def find_boxes(
    page: pymupdf.Page, pno: int, rect: pymupdf.Rect | None = None, dpi: float = BOX_DPI
) -> list[Box]:
    """Filled rectangles of legend-box size in ``rect`` (default: the page),
    plus outlined ones (hatched "rk", white till boxes) in the columns the
    filled ones define.

    A filled box is a stack of rows whose non-white run has the same left
    and right edge (two pixels of slack) for the box's height and is mostly
    fill, not black: a dark grey box counts, a line of text doesn't. At
    BOX_DPI a word of a scan's blurred text can pass for one, so each
    candidate is checked at CHECK_DPI (``_solid_rows``)."""
    rect = rect or page.rect
    rgb = render(page, rect, dpi)
    px = rgb.astype(np.int16)
    mx, mn = px.max(2), px.min(2)
    solid = mn <= paper_level(mn) - 12
    black = (mx < 70) & (mx - mn < 60)
    fill = solid & ~black
    scale = 72 / dpi
    wmin, wmax = BOX_W[0] / scale, BOX_W[1] / scale
    hmin, hmax = BOX_H[0] / scale, BOX_H[1] / scale
    open_: dict[tuple[int, int], tuple[int, int]] = {}  # (x0,x1) -> (y0, rows)
    found = []

    def close(key, y_end):
        y0, n = open_.pop(key)
        if hmin <= n <= hmax:
            found.append((key[0], y0, key[1], y_end))

    for y in range(solid.shape[0]):
        segs = [
            (a, b)
            for a, b in _runs(solid[y])
            if wmin <= b - a <= wmax and fill[y, a:b].mean() >= 0.5
        ]
        nxt = {}
        for a, b in segs:
            key = next(
                (k for k in open_ if abs(k[0] - a) <= 2 and abs(k[1] - b) <= 2), None
            )
            if key is not None:
                y0, n = open_.pop(key)
                nxt[key] = (y0, n + 1)
            else:
                nxt[(a, b)] = (y, 1)
        for key in list(open_):
            close(key, y)
        open_ = nxt
    for key in list(open_):
        close(key, solid.shape[0])
    clear = round(LEFT_CLEAR / scale)
    found = [
        f
        for f in found
        if 0.8 <= (f[2] - f[0]) / (f[3] - f[1]) <= 6
        and _white_margin(solid, f)
        and f[0] - clear >= 0
        and solid[f[1] : f[3], f[0] - clear : f[0] - 2].mean() <= 0.1
    ]
    if found:
        fine = render(page, rect, CHECK_DPI).astype(np.int16).min(2)
        fine_solid = fine <= paper_level(fine) - 12
        k = CHECK_DPI / dpi
        found = [f for f in found if _solid_rows(fine_solid, [round(v * k) for v in f])]
    found += [f for f in _outlined(solid, found, hmin, hmax) if _white_margin(solid, f)]
    # The outline around a box is part of it.
    return [
        Box(
            pno,
            (
                rect.x0 + (x0 - 1) * scale,
                rect.y0 + (y0 - 1) * scale,
                rect.x0 + (x1 + 1) * scale,
                rect.y0 + (y1 + 1) * scale,
            ),
        )
        for x0, y0, x1, y1 in found
    ]


def _solid_rows(solid: np.ndarray, f: list[int]) -> bool:
    """Most rows of a filled box are solid edge to edge (the label is ink
    on the fill, still solid); a word's rows break between letters."""
    x0, y0, x1, y1 = f
    inner = solid[y0 + 1 : y1 - 1, x0 + 1 : x1 - 1]
    if inner.size == 0:
        return False
    return float((inner.mean(1) >= 0.9).mean()) >= 0.6


def paper_level(mn: np.ndarray) -> int:
    """The paper's brightness: 255 on a rendered vector sheet, 230-250 on a
    scan. The commonest bright value of the min-channel image."""
    hist = np.bincount(mn.ravel(), minlength=256)
    return int(np.argmax(hist[160:]) + 160)


def _white_margin(
    solid: np.ndarray, f: tuple[int, int, int, int], gap: int = 2, width: int = 2
) -> bool:
    """A legend box stands in white space; a block of map polygons doesn't.
    The ring ``gap``..``gap+width`` pixels outside the box is mostly white
    (text may come close on the right, so that side is only checked by the
    other three)."""
    x0, y0, x1, y1 = f
    H, W = solid.shape
    if x0 - gap - width < 0 or y0 - gap - width < 0 or y1 + gap + width > H:
        return False
    top = solid[y0 - gap - width : y0 - gap, x0:x1]
    bot = solid[y1 + gap : y1 + gap + width, x0:x1]
    left = solid[y0:y1, x0 - gap - width : x0 - gap]
    ring = np.concatenate([top.ravel(), bot.ravel(), left.ravel()])
    return ring.size > 0 and ring.mean() <= 0.25


def _outlined(
    solid: np.ndarray, found: list[tuple[int, int, int, int]], hmin: float, hmax: float
) -> list[tuple[int, int, int, int]]:
    """Outlined boxes (white, hatched or patterned inside) at the left edge
    and width of filled boxes found already: a horizontal edge, the same
    edge some rows below, and both vertical edges between them."""
    out = []
    shapes = {(x0, x1 - x0) for x0, _, x1, _ in found}
    taken = [(x0, y0, x1, y1) for x0, y0, x1, y1 in found]
    for x0, w in shapes:
        if (
            sum(1 for f in found if abs(f[0] - x0) <= 2 and abs((f[2] - f[0]) - w) <= 2)
            < 2
        ):
            continue
        x1 = x0 + w
        lo, hi = max(x0 - 2, 0), min(x1 + 2, solid.shape[1])
        band = solid[:, lo:hi]
        # Rows where a run spans the box width: candidate top / bottom edges.
        edges = [
            y
            for y in range(band.shape[0])
            if band[y, x0 - lo + 1 : x1 - lo - 1].mean() >= 0.9
        ]
        y = 0
        es = set(edges)
        for top in edges:
            if top < y:
                continue
            for bot in range(
                int(top + hmin), int(min(top + hmax, solid.shape[0] - 1)) + 1
            ):
                if bot not in es:
                    continue
                left = solid[top:bot, max(x0 - 1, 0) : x0 + 2].any(1).mean()
                right = solid[top:bot, x1 - 2 : x1 + 1].any(1).mean()
                if left >= 0.9 and right >= 0.9:
                    cand = (x0, top, x1, bot + 1)
                    if not any(
                        t[1] < cand[3] and cand[1] < t[3] and t[0] < x1 and x0 < t[2]
                        for t in taken
                    ):
                        out.append(cand)
                        taken.append(cand)
                        y = bot + 1
                    break
    return out


def box_columns(boxes: list[Box]) -> list[list[Box]]:
    """Boxes of one size (width within 12%, height within 30%) sharing a
    left edge, top to bottom; columns of fewer than MIN_BOXES are dropped.
    Words of blurred text that pass for boxes on a scan vary in width, so
    they rarely make a column."""
    cols: list[list[Box]] = []
    for b in sorted(boxes, key=lambda b: (b.x0, b.y0)):
        for col in cols:
            ref = col[0]
            if (
                abs(ref.x0 - b.x0) <= 0.15 * ref.w
                and abs(ref.w - b.w) <= 0.12 * ref.w
                and abs(ref.h - b.h) <= 0.3 * ref.h
            ):
                col.append(b)
                break
        else:
            cols.append([b])
    out = []
    for col in cols:
        col.sort(key=lambda b: b.y0)
        # One box per row: drop stacked duplicates (a box and its shadow).
        keep = [col[0]]
        for b in col[1:]:
            if b.y0 >= keep[-1].y1 - 1:
                keep.append(b)
        if len(keep) >= MIN_BOXES:
            out.append(keep)
    return out


# --------------------------------------------------------------------------
# OCR
# --------------------------------------------------------------------------


def _tesseract() -> str:
    exe = shutil.which("tesseract")
    if exe is None:
        raise RuntimeError("tesseract is not installed (apt install tesseract-ocr)")
    return exe


def _ocr_image(gray: np.ndarray, psm: int, extra: list[str] | None = None) -> str:
    """Tesseract TSV for a grey image."""
    with tempfile.TemporaryDirectory(prefix="vgs_ocr_") as tmp:
        png = Path(tmp) / "img.png"
        pymupdf.Pixmap(
            pymupdf.csGRAY,
            gray.shape[1],
            gray.shape[0],
            np.ascontiguousarray(gray).tobytes(),
            False,
        ).save(png)
        res = subprocess.run(
            [_tesseract(), str(png), "-", "--psm", str(psm), *(extra or []), "tsv"],
            capture_output=True,
            text=True,
            check=True,
        )
    return res.stdout


_LABEL_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-/"


LABEL_READS = ((24, False), (24, True), (28, False), (28, True))  # (text px, dilate)


def read_labels(page: pymupdf.Page, box: Box) -> list[str]:
    """OCR readings of the code printed in ``box``, distinct, best guess
    first. The box is binarised (fill to white), the outline trimmed, and
    read as one line at two text heights, with and without thickening the
    strokes: on a scan no one setting reads every label (Colchester ``al``
    reads ``I`` at one size and ``al`` at another), so code matching takes
    the closest reading."""
    inset = min(box.w, box.h) * 0.12
    r = pymupdf.Rect(box.x0 + inset, box.y0 + inset, box.x1 - inset, box.y1 - inset)
    out: list[str] = []
    for px, dilate in LABEL_READS:
        gray = binarise(render(page, r, px / (0.5 * r.height) * 72))
        # Clear rows and columns that are almost all ink: what's left of
        # the outline, and the rule lines of a hatched box.
        ink = gray == 0
        ink[ink.mean(1) > 0.8, :] = False
        ink[:, ink.mean(0) > 0.8] = False
        if not ink.any():
            continue
        if dilate:
            thick = ink.copy()
            thick[1:] |= ink[:-1]
            thick[:, 1:] |= ink[:, :-1]
            ink = thick
        pad = np.full((ink.shape[0] + 40, ink.shape[1] + 40), 255, np.uint8)
        pad[20:-20, 20:-20] = np.where(ink, 0, 255)
        tsv = _ocr_image(pad, 7, ["-c", f"tessedit_char_whitelist={_LABEL_CHARS}"])
        text = "".join(
            w["text"]
            for w in csv.DictReader(
                tsv.splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE
            )
            if w.get("level") == "5" and (w.get("text") or "").strip()
        )
        if text and text not in out:
            out.append(text)
    return out


@dataclass
class Line:
    text: str
    bbox: tuple[float, float, float, float]

    @property
    def x0(self):
        return self.bbox[0]

    @property
    def y0(self):
        return self.bbox[1]

    @property
    def x1(self):
        return self.bbox[2]

    @property
    def y1(self):
        return self.bbox[3]

    @property
    def cy(self):
        return (self.bbox[1] + self.bbox[3]) / 2

    @property
    def h(self):
        return self.bbox[3] - self.bbox[1]


def ocr_lines(
    page: pymupdf.Page, rect: pymupdf.Rect, skip: list[Box], dpi: float = TEXT_DPI
) -> list[Line]:
    """Tesseract lines of ``rect`` (PDF points); words inside a box in
    ``skip`` (the box labels) are left out."""
    rgb = render(page, rect, dpi)
    gray = rgb.mean(2).astype(np.uint8)
    tsv = _ocr_image(gray, 4)
    scale = 72 / dpi
    groups: dict[tuple, list[dict]] = {}
    for w in csv.DictReader(tsv.splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE):
        if w.get("level") != "5" or not (w.get("text") or "").strip():
            continue
        if float(w.get("conf") or -1) < 10:
            continue
        x0 = rect.x0 + int(w["left"]) * scale
        y0 = rect.y0 + int(w["top"]) * scale
        x1 = x0 + int(w["width"]) * scale
        y1 = y0 + int(w["height"]) * scale
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if any(b.x0 <= cx <= b.x1 and b.y0 <= cy <= b.y1 for b in skip):
            continue
        w["bbox"] = (x0, y0, x1, y1)
        groups.setdefault((w["block_num"], w["par_num"], w["line_num"]), []).append(w)
    out = []
    for words in groups.values():
        words.sort(key=lambda w: w["bbox"][0])
        # A line Tesseract ran across a wide gap (box column to text) is
        # split there: the gap is wider than three median word gaps.
        pieces = [[words[0]]]
        for w in words[1:]:
            prev = pieces[-1][-1]
            gap = w["bbox"][0] - prev["bbox"][2]
            hgt = prev["bbox"][3] - prev["bbox"][1]
            if gap > 2.5 * hgt:
                pieces.append([w])
            else:
                pieces[-1].append(w)
        for p in pieces:
            bb = (
                min(w["bbox"][0] for w in p),
                min(w["bbox"][1] for w in p),
                max(w["bbox"][2] for w in p),
                max(w["bbox"][3] for w in p),
            )
            out.append(Line(" ".join(w["text"] for w in p), bb))
    return sorted(out, key=lambda ln: (ln.y0, ln.x0))


# --------------------------------------------------------------------------
# Codes
# --------------------------------------------------------------------------

# Characters Tesseract confuses in VGS box labels (lower-cased).
_CONFUSED = {
    frozenset(p)
    for p in [
        ("i", "f"),
        ("i", "l"),
        ("l", "1"),
        ("t", "f"),
        ("e", "c"),
        ("o", "c"),
        ("a", "e"),
        ("s", "5"),
        ("o", "q"),
        ("g", "q"),
        ("o", "0"),
        ("i", "j"),
        ("h", "b"),
        ("u", "v"),
        ("l", "t"),
        ("c", "g"),
    ]
}
_LABEL_JUNK_RE = re.compile(r"[^A-Za-z0-9/-]")


def _clean_label(text: str) -> str:
    """A code as OCR'd, without the box's edge marks; ``|`` is an ``l``
    (Brookfield's text prints ``Pl`` and Tesseract reads ``P|``)."""
    return _LABEL_JUNK_RE.sub("", text.replace("|", "l"))


def _sub_cost(a: str, b: str) -> float:
    if a == b:
        return 0.0
    la, lb = a.lower(), b.lower()
    if la == lb:
        return 0.15
    if frozenset((la, lb)) in _CONFUSED:
        return 0.4
    return 1.0


def _indel(c: str) -> float:
    return 0.3 if c in "-/" else 1.0


def ocr_distance(s: str, t: str) -> float:
    """Edit distance from an OCR'd label ``s`` to code ``t``: case slips
    and the usual Tesseract confusions are cheap, and so is a lost or
    invented hyphen."""
    prev = [0.0]
    for c in t:
        prev.append(prev[-1] + _indel(c))
    for a in s:
        cur = [prev[0] + _indel(a)]
        for j, b in enumerate(t, 1):
            cur.append(
                min(
                    prev[j] + _indel(a),
                    cur[j - 1] + _indel(b),
                    prev[j - 1] + _sub_cost(a, b),
                )
            )
        prev = cur
    return prev[-1]


def _allowance(code: str) -> float:
    """Distance at which a label no longer counts as ``code``: a case slip
    for a one-letter code (an ``I`` is not an ``f``), then about one error
    per four letters."""
    return 0.3 if len(code) == 1 else 0.2 + 0.25 * len(code)


_NAME_STOP = {
    "and",
    "of",
    "the",
    "or",
    "with",
    "in",
    "deposits",
    "deposit",
    "undifferentiated",
    "grained",
    "material",
    "materials",
    "areas",
    "area",
    "map",
    "unit",
}
_AGE_LETTER = {"holocene": "H", "pleistocene": "P", "quaternary": "Q", "recent": "H"}


def name_abbrevs(name: str | None, age: str | None) -> list[str]:
    """Codes VGS builds from a unit name. Wright's 2009 sheets join the
    initials of each comma/and part with hyphens ("Very fine sand, silt and
    clay" -> ``vfs-s-c``); later sheets put the age letter before the
    initials of the name ("Alluvial Fan Deposits", Holocene -> ``Haf``)."""
    if not name:
        return []
    clean = re.sub(r"[^A-Za-z ,-]", " ", name)
    parts = [p for p in re.split(r",|\band\b", clean) if p.strip()]
    hyph = "-".join(
        "".join(w[0].lower() for w in re.split(r"[\s-]+", p.strip()) if w)
        for p in parts
    )
    words = [
        w for w in re.split(r"[\s,-]+", clean.lower()) if w and w not in _NAME_STOP
    ]
    # A one-letter abbreviation ("Swamp" -> s) says too little.
    out = [hyph] if len(hyph) >= 2 else []
    if words:
        lead = _AGE_LETTER.get(words[0])
        if lead:
            words = words[1:]
        lead = lead or _AGE_LETTER.get((age or "").split(" ")[0].lower(), "")
        if lead and words:
            out.append(lead + "".join(w[0] for w in words))
    return [a for a in out if len(a) >= 2]


def assign_codes(entries: list[Entry], codes: CodeSet) -> None:
    """Match entries to feature codes one to one, best pairs first. A pair
    scores by the box label's OCR distance to the code, or by the name's
    abbreviation (a weaker signal), relative to the code's allowance;
    scores above 1 never match. A code printed again in the text (read at
    300 dpi) counts for more than the box label: Mount Ellen's ``Pld`` and
    ``Pid`` boxes both OCR as ``Pid``, the text says which is which."""
    cands = []
    for i, e in enumerate(entries):
        labels = [lab for lab in (_clean_label(x) for x in e.labels) if lab]
        abbrevs = name_abbrevs(e.name, e.age)
        for norm in codes.by_norm:
            allow = _allowance(norm)
            r_ocr = min(
                (ocr_distance(lab, norm) / allow for lab in labels), default=9.0
            )
            if e.text_code:
                r_ocr = min(r_ocr, ocr_distance(e.text_code, norm) / allow - 0.15)
            r_abbr = (
                min(
                    (ocr_distance(a, norm.lower()) / allow for a in abbrevs),
                    default=9.0,
                )
                + 0.3
            )
            score, how = (
                (r_ocr, "box_label") if r_ocr <= r_abbr else (r_abbr, "name_abbrev")
            )
            if r_ocr <= 1 and r_abbr <= 1:
                score, how = score - 0.2, "box_label+name"
            elif (
                how == "name_abbrev"
                and labels
                and min(ocr_distance(lab, norm) for lab in labels) > 2.5 * allow
            ):
                continue  # the label says otherwise
            if score <= 1:
                cands.append((score, i, norm, how))
    used_e, used_c = set(), set()
    for score, i, norm, how in sorted(cands):
        if i in used_e or norm in used_c:
            continue
        used_e.add(i)
        used_c.add(norm)
        e = entries[i]
        e.code, e.how, e.score = norm, how, round(max(score, 0.0), 2)


# --------------------------------------------------------------------------
# Entries
# --------------------------------------------------------------------------


@dataclass
class Entry:
    box: Box
    labels: list[str]  # OCR readings of the box label

    @property
    def label(self) -> str:
        return self.labels[0] if self.labels else ""

    lines: list[Line] = field(default_factory=list, repr=False)
    name: str | None = None
    description: str | None = None
    age: str | None = None
    group: bool = False  # description is the group paragraph's
    text_code: str | None = None  # the code printed again before the name
    code: str | None = None
    how: str = ""
    score: float = 9.0

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        rs = [self.box.rect] + [ln.bbox for ln in self.lines]
        return (
            min(r[0] for r in rs),
            min(r[1] for r in rs),
            max(r[2] for r in rs),
            max(r[3] for r in rs),
        )


def _join(lines: list[Line]) -> str:
    """Paragraph text with end-of-line hyphenation undone (and Tesseract's
    usual ``lce`` for ``Ice``)."""
    text = ""
    for ln in lines:
        t = ln.text.strip()
        if text.endswith("-") and t[:1].islower():
            text = text[:-1] + t
        else:
            text = f"{text} {t}" if text else t
    text = re.sub(r"\blce\b", "Ice", text)
    return re.sub(r"\s+", " ", text).strip()


_HEAD_SPLIT_RE = re.compile(
    r"^(?P<name>[A-Z\"“].{1,90}?)(?::\s+|\.\s+(?=[A-Z(]))(?P<rest>.+)$"
)
_HEADING_RE = re.compile(
    r"^(?:(?:\w+\s+){0,2})(Deposits|Units)$|^(Holocene|Pleistocene|Quaternary)\b", re.I
)


def split_name(text: str) -> tuple[str | None, str | None]:
    """``Name: description`` / ``Name. Description``; a short line is a
    name, a long one without a head is all description."""
    m = _HEAD_SPLIT_RE.match(text)
    if m:
        return m["name"].strip(" .:"), m["rest"].strip()
    if len(text) <= 90:
        return text.strip(" .:"), None
    return None, text


def _age_of(text: str) -> str | None:
    m = AGE_RE.search(text)
    return m.group(0).capitalize() if m else None


def _content_words(text: str | None) -> set[str]:
    words = re.findall(r"[a-z]{3,}", (text or "").lower())
    return {w.rstrip("s") for w in words if w not in _NAME_STOP}


def _strip_code(
    text: str, labels: list[str], codes: CodeSet | None
) -> tuple[str, str | None]:
    """Split off the unit code the 2018-2022 sheets repeat before the name
    ("af Artificial Fill: ...", "Hat Alluvial Terrace Deposits. ..."): a
    first word that reads as the box label or as a feature code, before a
    capitalised word. Returns (text, code as printed or None)."""
    m = re.match(r"^(\S{1,8})\s+(?=[A-Z])", text)
    if not m:
        return text, None
    tok = _clean_label(m.group(1))
    if not tok:
        return text, None
    reads = [lab for lab in (_clean_label(x) for x in labels) if lab]
    known = list(codes.by_norm) if codes is not None else []
    if any(ocr_distance(tok, c) <= _allowance(c) for c in reads + known):
        return text[m.end() :], tok
    return text, None


def build_entries(
    col: list[Box],
    labels: list[list[str]],
    lines: list[Line],
    codes: CodeSet | None = None,
) -> list[Entry]:
    """One entry per box: the text-column lines from the box's top down to
    the next box (stopping at a paragraph gap). Other lines between boxes
    are headings (an age for the boxes below) or group paragraphs (a
    description for the name-only boxes below). Two boxes beside one
    paragraph (Barre East ``Plf`` and ``Plfv``) both take all of it."""
    if not lines:
        return [Entry(b, lab) for b, lab in zip(col, labels)]
    lh = statistics.median(ln.h for ln in lines)
    text_x = col[0].x1 + 1
    entries = [Entry(b, lab) for b, lab in zip(col, labels)]
    tops = [b.y0 - 0.6 * lh for b in col] + [1e9]
    owned: set[int] = set()
    for k, e in enumerate(entries):
        prev = None
        for i, ln in enumerate(lines):
            if not (tops[k] <= ln.cy < tops[k + 1]) or ln.x0 < text_x - 2:
                continue
            if prev is not None and ln.y0 - prev.y1 > 1.0 * lh:
                break
            if prev is None and ln.y0 > e.box.y1 + 0.5 * lh:
                break  # nothing level with the box
            e.lines.append(ln)
            owned.add(i)
            prev = ln
    # A box whose text starts mid-sentence continues the paragraph of the
    # box above: both get the whole paragraph.
    for k in range(1, len(entries)):
        e, above = entries[k], entries[k - 1]
        if (
            e.lines
            and above.lines
            and e.lines[0].text[:1].islower()
            and e.lines[0].y0 - above.lines[-1].y1 <= 1.0 * lh
        ):
            whole = above.lines + e.lines
            above.lines, e.lines = whole, list(whole)
    # Paragraphs no box owns, in reading order.
    free = [ln for i, ln in enumerate(lines) if i not in owned]
    paras: list[list[Line]] = []
    for ln in free:
        if (
            paras
            and ln.y0 - paras[-1][-1].y1 <= 1.0 * lh
            and abs(ln.x0 - paras[-1][-1].x0) < 40
        ):
            paras[-1].append(ln)
        else:
            paras.append([ln])
    events = sorted(
        [(p[0].y0, "para", p) for p in paras]
        + [(e.box.y0, "entry", e) for e in entries],
        key=lambda t: t[0],
    )
    age, group = None, None
    for _, kind, obj in events:
        if kind == "para":
            text = _join(obj)
            if len(text) < 40 and _HEADING_RE.search(text):
                age, group = _age_of(text) or age, None
            elif len(text) >= 60:
                group = text
            continue
        e = obj
        e.age = age
        if not e.lines:
            continue
        text, e.text_code = _strip_code(_join(e.lines), e.labels, codes)
        e.name, e.description = split_name(text)
        if e.name and not e.age:
            e.age = _age_of(e.name)
        if e.description:
            # A described unit heads the name-only units after it
            # (Colchester s-c, then s and s-vfs).
            group = f"{e.name}: {e.description}" if e.name else e.description
        elif group and _inherits(e.name, group):
            e.description, e.group = group, True
    return entries


_NOT_A_GROUP_MEMBER_RE = re.compile(
    r"^(water|water bodies|lakes?|lakes and streams|streams?|ponds?|quarry)$", re.I
)


def _inherits(name: str | None, group: str) -> bool:
    """A name-only unit takes the group text when its name shares a word
    with the group's head (its name and first sentence): "Silt" under
    "Champlain Sea Clay: Gray silt and clay ...", "Medium coarse sand"
    under "Fine sand ...". Water and quarries never do: a lake below a
    rock unit (Brandon w after rmb) isn't one of it."""
    if not name or _NOT_A_GROUP_MEMBER_RE.match(name.strip()):
        return False
    head = re.split(r"(?<=[a-z)])\.\s", group, maxsplit=1)[0]
    return bool(_content_words(name) & _content_words(head))


# --------------------------------------------------------------------------
# One sheet
# --------------------------------------------------------------------------

SHEET_MIN_PT = 1000  # map sheets; letter-size report pages are skipped
PROBE_LABELS = 6  # labels read before giving up on a column


GUTTER_PT = 14  # blank strip that ends a text column, points


def _region_right(page: pymupdf.Page, col: list[Box], cols: list[list[Box]]) -> float:
    """Right edge of a column's text: the first blank strip GUTTER_PT wide
    over the column's whole height (a map-symbol column often stands to
    the right, and Tesseract would run its lines into the units'), else
    the next box column, else the page edge."""
    right = [c[0].x0 for c in cols if c[0].x0 > col[0].x1 + 20]
    edge = min(right) - 2 if right else page.rect.x1
    dpi = 36
    band = pymupdf.Rect(col[0].x1 + 2, col[0].y0, edge, col[-1].y1)
    if band.width <= 0 or band.height <= 0:
        return edge
    mn = render(page, band, dpi).astype(np.int16).min(2)
    used = (mn <= paper_level(mn) - 40).any(0)
    gutter = max(1, round(GUTTER_PT * dpi / 72))
    seen = np.flatnonzero(used)
    if not seen.size:
        return edge
    # Skip the gap between the boxes and their text, then look for the
    # first blank strip after some text.
    start = int(seen[0]) + round(60 * dpi / 72)
    run = 0
    for x in range(start, used.size):
        run = 0 if used[x] else run + 1
        if run >= gutter:
            return band.x0 + (x - run + 1) * 72 / dpi + 2
    return edge


def read_page(page: pymupdf.Page, pno: int, codes: CodeSet | None) -> list[Entry]:
    """Entries of every legend column on a page whose labels resolve."""
    accepted: list[tuple[list[Box], list[list[str]]]] = []
    for col in box_columns(find_boxes(page, pno)):
        labels: list[list[str]] = []
        for k, b in enumerate(col):
            labels.append(read_labels(page, b))
            if (
                k + 1 == PROBE_LABELS
                and codes is not None
                and not _any_resolves(labels, codes)
            ):
                break
        if len(labels) < len(col) or (
            codes is not None and not _any_resolves(labels, codes)
        ):
            log.info(
                "page %d: column at x=%.0f (%d boxes) has no code labels; skipped",
                pno + 1,
                col[0].x0,
                len(col),
            )
            continue
        accepted.append((col, labels))
    if not accepted and codes is not None:
        return read_code_led(page, pno, codes)
    cols = [c for c, _ in accepted]
    out = []
    for col, labels in accepted:
        h = statistics.median(b.h for b in col)
        rect = pymupdf.Rect(
            col[0].x0 - 2,
            max(col[0].y0 - 6 * h, page.rect.y0),
            _region_right(page, col, cols),
            min(col[-1].y1 + 12 * h, page.rect.y1),
        )
        lines = ocr_lines(page, rect, col)
        entries = build_entries(col, labels, lines, codes)
        if codes is not None:
            assign_codes(entries, codes)
        out += entries
    return out


# --------------------------------------------------------------------------
# Code-led legends (Stowe VG2020-1, Richmond VG2019-1)
# --------------------------------------------------------------------------
#
# Wright's 2019-2020 sheets set the units on a grey panel with unlabelled
# colour patches; each entry starts with its code: "Hw Wetland Deposits:
# Accumulations of ...". The panel defeats the box search (no white around
# the patches), so these legends are read from the text alone: the panel
# below the "Explanation of Map Units" heading is OCR'd, and an entry
# starts at each line that opens with a feature code and a capitalised name.

UNITS_HEADING_RE = re.compile(
    r"(EXPLANATION|DESCRIPTION)\s+OF\s+(THE\s+)?(MAP\s+)?UNITS", re.I
)
SYMBOLS_HEADING_RE = re.compile(
    r"^(MAP\s+SYMBOLS|(EXPLANATION|DESCRIPTION)\s+OF\s+(MAP\s+)?SYMBOLS)\b", re.I
)
_CODE_LED_RE = re.compile(r"^(?P<code>\S{1,8})\s+(?P<rest>[A-Z].{3,})$")
HEADING_DPI = 100


def _units_panel(page: pymupdf.Page) -> pymupdf.Rect | None:
    """The region under an "Explanation of Map Units" heading in the right
    half of the page, down to the map-symbols heading."""
    r = page.rect
    half = pymupdf.Rect(r.x0 + 0.45 * r.width, r.y0, r.x1, r.y1)
    lines = ocr_lines(page, half, [], dpi=HEADING_DPI)
    head = next((ln for ln in lines if UNITS_HEADING_RE.search(ln.text)), None)
    if head is None:
        return None
    w = head.x1 - head.x0
    x0 = max(r.x0, head.x0 - 0.6 * w)
    stops = [
        ln.y0
        for ln in lines
        if ln.y0 > head.y1
        and SYMBOLS_HEADING_RE.search(ln.text)
        and ln.x0 < head.x1
        and ln.x1 > x0
    ]
    y1 = min(stops) if stops else min(r.y1, head.y1 + 0.6 * r.height)
    return pymupdf.Rect(x0, head.y1, r.x1, y1)


def read_code_led(page: pymupdf.Page, pno: int, codes: CodeSet) -> list[Entry]:
    """Entries of a code-led legend (see above); [] if the page has none."""
    rect = _units_panel(page)
    if rect is None:
        return []
    lines = ocr_lines(page, rect, [])
    if not lines:
        return []
    lh = statistics.median(ln.h for ln in lines)
    entries: list[Entry] = []
    cur: Entry | None = None
    age = None
    for ln in lines:
        text = ln.text.strip()
        m = _CODE_LED_RE.match(text)
        tok = _clean_label(m["code"]) if m else ""
        starts = bool(tok) and any(
            ocr_distance(tok, c) <= _allowance(c) for c in codes.by_norm
        )
        if starts:
            cur = Entry(Box(pno, ln.bbox), [], lines=[ln], age=age, text_code=tok)
            entries.append(cur)
            continue
        if len(text) < 40 and _HEADING_RE.search(text):
            age, cur = _age_of(text) or age, None
            continue
        if (
            cur is not None
            and abs(ln.x0 - cur.lines[0].x0) < 3 * lh
            and 0 <= ln.y0 - cur.lines[-1].y1 <= 1.0 * lh
        ):
            cur.lines.append(ln)
        else:
            cur = None
    for e in entries:
        text = _join(e.lines)
        text = text[len(text.split(" ", 1)[0]) :].strip()  # the code
        e.name, e.description = split_name(text)
        e.age = e.age or (_age_of(e.name) if e.name else None)
    # A name with no "Name: text" head isn't an entry ("Pt 12" on the map).
    entries = [e for e in entries if e.description]
    assign_codes(entries, codes)
    log.info("page %d: code-led legend, %d entries", pno + 1, len(entries))
    return entries


def _any_resolves(labels: list[list[str]], codes: CodeSet) -> bool:
    """At least two boxes' labels read as feature codes."""
    hits = 0
    for reads in labels:
        reads = [lab for lab in (_clean_label(x) for x in reads) if lab]
        if any(
            ocr_distance(lab, c) <= _allowance(c)
            for lab in reads
            for c in codes.by_norm
        ):
            hits += 1
    return hits >= min(2, len(labels))


def extract_sheet(path: Path, codes: CodeSet | None) -> tuple[list[UnitRow], dict]:
    """Unit rows from the legend boxes of a PDF's map-sheet pages."""
    rows: list[UnitRow] = []
    entries_seen = 0
    with pymupdf.open(path) as doc:
        for pno, page in enumerate(doc):
            if max(page.rect.width, page.rect.height) < SHEET_MIN_PT:
                continue
            for e in read_page(page, pno, codes):
                entries_seen += 1
                if codes is not None and not e.code:
                    continue
                if not (e.name or e.description):
                    continue
                conf = 0.75 - 0.15 * min(e.score, 1.0) if e.code else 0.5
                if e.how == "name_abbrev":
                    conf = min(conf, 0.55)
                if e.group:
                    conf -= 0.1
                row = UnitRow(
                    unit_code_raw=e.code or e.label,
                    unit_code_norm=e.code or normalize_code(e.label),
                    name=e.name,
                    age_text=e.age,
                    description=e.description or "",
                    page=pno + 1,
                    bbox=[round(v, 1) for v in e.bbox],
                    extraction_confidence=round(conf, 2),
                    match_method=e.how or "box_label",
                    verified=e.code is not None,
                    description_source="pdf_ocr",
                )
                row.group = e.group  # type: ignore[attr-defined]
                row.labels = e.labels  # type: ignore[attr-defined]
                rows.append(row)
    best: dict[str, UnitRow] = {}
    for r in rows:
        o = best.get(r.unit_code_norm)
        if o is None or (bool(r.description), r.extraction_confidence) > (
            bool(o.description),
            o.extraction_confidence,
        ):
            best[r.unit_code_norm] = r
    out = list(best.values())
    report = {
        "entries": entries_seen,
        "units": len(out),
        "with_description": sum(1 for r in out if r.description),
    }
    if codes is not None:
        report["expected"] = len(codes.by_norm)
        report["missing"] = sorted(
            set(codes.by_norm) - {r.unit_code_norm for r in out if r.description}
        )
    return out, report


def _row_json(r: UnitRow) -> dict:
    d = asdict(r)
    d["group"] = getattr(r, "group", False)
    d["labels"] = getattr(r, "labels", [])
    return d


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

_SHORT_WORDS = {
    "a",
    "an",
    "of",
    "to",
    "in",
    "or",
    "by",
    "as",
    "at",
    "is",
    "on",
    "up",
    "be",
    "it",
    "no",
    "if",
    "so",
    "we",
    "mm",
    "cm",
    "m",
    "ft",
    "km",
    "vt",
    "nh",
}


def kerning_split(text: str | None) -> bool:
    """Text whose words are broken at kerning pairs (Groton's text layer:
    ``Silt, sa nd , a nd gra vel``): many one- and two-letter pieces that
    aren't words."""
    toks = re.findall(r"[A-Za-z]+", text or "")
    if len(toks) < 4:
        return False
    bad = sum(1 for t in toks if len(t) <= 2 and t.lower() not in _SHORT_WORDS)
    return bad / len(toks) > 0.2


def vgs_datasets(conn, ids: list[str] | None = None) -> list[str]:
    from sqlalchemy import text

    rows = conn.execute(
        text("""
        SELECT d.id::text FROM dataset d
         WHERE d.publisher = :pub AND d.status = 'ingested'
           AND EXISTS (SELECT 1 FROM feature_unit_codes f WHERE f.dataset_id = d.id)
           AND (CAST(:ids AS TEXT[]) IS NULL OR d.id::text = ANY(CAST(:ids AS TEXT[])))
         ORDER BY d.title
    """),
        {"pub": PUBLISHER, "ids": ids},
    )
    return [r[0] for r in rows]


def _existing(conn, dataset_id: str) -> dict[str, list[dict]]:
    """Described rows of other sources and extractors, by code."""
    from sqlalchemy import text

    out: dict[str, list[dict]] = {}
    for r in conn.execute(
        text("""
        SELECT id, unit_code_norm, description_source, description
          FROM map_unit
         WHERE dataset_id = :id AND unit_code_norm IS NOT NULL
           AND length(btrim(coalesce(description, ''))) > 0
           AND coalesce(source_locator->>'extractor', '') <> :ex
    """),
        {"id": dataset_id, "ex": EXTRACTOR},
    ).mappings():
        out.setdefault(r["unit_code_norm"], []).append(dict(r))
    return out


def write_rows(conn, dataset_id: str, rows: list[UnitRow]) -> dict:
    """Replace this extractor's rows for the dataset with ``rows``, for
    codes no other source describes. A ``pdf_text`` / ``pdf_ocr`` row
    whose description is kerning-split text is replaced (deleted), since
    ``pdf_text`` outranks ``pdf_ocr`` in ``map_unit_best``."""
    from sqlalchemy import text

    conn.execute(
        text("""
        DELETE FROM map_unit WHERE dataset_id = :id AND source_locator->>'extractor' = :ex
    """),
        {"id": dataset_id, "ex": EXTRACTOR},
    )
    existing = _existing(conn, dataset_id)
    written = skipped = replaced = 0
    for r in rows:
        if not r.description:
            continue
        others = existing.get(r.unit_code_norm, [])
        damaged = [
            o
            for o in others
            if o["description_source"] in ("pdf_text", "pdf_ocr")
            and kerning_split(o["description"])
        ]
        if len(damaged) < len(others):
            skipped += 1
            continue
        for o in damaged:
            conn.execute(text("DELETE FROM map_unit WHERE id = :id"), {"id": o["id"]})
            replaced += 1
        loc = {
            "extractor": EXTRACTOR,
            "filereference_id": str(r.filereference_id),
            **({"member": r.member} if getattr(r, "member", None) else {}),
            "page": r.page,
            "bbox": r.bbox,
            "match_method": r.match_method,
            "verified": r.verified,
            "labels": getattr(r, "labels", []),
            **({"group": True} if getattr(r, "group", False) else {}),
        }
        conn.execute(
            text("""
            INSERT INTO map_unit (dataset_id, unit_code_raw, unit_code_norm, unit_code_fold,
                                  name, age_text, description, description_source,
                                  source_filereference_id, source_locator, extraction_confidence)
            VALUES (:id, :raw, :norm, :fold, :name, :age, :descr, 'pdf_ocr', :frid,
                    CAST(:loc AS jsonb), :conf)
            ON CONFLICT (dataset_id, unit_code_norm, description_source) DO UPDATE
               SET unit_code_raw = EXCLUDED.unit_code_raw, name = EXCLUDED.name,
                   age_text = EXCLUDED.age_text, description = EXCLUDED.description,
                   source_filereference_id = EXCLUDED.source_filereference_id,
                   source_locator = EXCLUDED.source_locator,
                   extraction_confidence = EXCLUDED.extraction_confidence,
                   updated_at = NOW()
        """),
            {
                "id": dataset_id,
                "raw": r.unit_code_raw,
                "norm": r.unit_code_norm,
                "fold": fold_unit_code(r.unit_code_norm),
                "name": r.name,
                "age": r.age_text,
                "descr": r.description,
                "frid": str(r.filereference_id),
                "loc": json.dumps(loc),
                "conf": r.extraction_confidence,
            },
        )
        written += 1
    return {
        "written": written,
        "kept_other_source": skipped,
        "replaced_kerning_split": replaced,
    }


def _sheet_pdfs(conn, s3, bucket, dataset_id: str, work: Path):
    """(filereference id, archive member or None, local path) of the
    dataset's PDFs, siblings first, then the PDFs inside its zips; a file
    seen already (the zip's copy of a sibling) is skipped."""
    import hashlib

    refs = _sibling_refs(conn, dataset_id)
    seen: set[str] = set()

    def fresh(path: Path) -> bool:
        h = hashlib.sha1(path.read_bytes()).hexdigest()
        if h in seen:
            return False
        seen.add(h)
        return True

    docs = [
        r
        for r in rank_sibling_docs(refs)
        if (r.get("storage_key") or "").lower().endswith(".pdf")
    ]
    for i, ref in enumerate(docs):
        local = s3_cache.download_file(
            s3, bucket, ref["storage_key"], work / f"doc_{i}.pdf"
        )
        if fresh(local):
            yield ref["id"], None, local
    for i, ref in enumerate(archive_refs(refs)):
        out = work / f"archive_{i}"
        out.mkdir()
        for member, path in zip_pdfs(
            s3, bucket, ref, out
        ):  # a bad zip doesn't stop the rest
            if fresh(path):
                yield ref["id"], member, path


def run_dataset(
    engine, s3, bucket, dataset_id: str, *, dry_run: bool, review_csv: Path
) -> dict:
    with tempfile.TemporaryDirectory(prefix="vgs_legend_") as tmp:
        work = Path(tmp)
        with engine.connect() as conn:
            codes = _codes_from_dataset(conn, s3, bucket, dataset_id, work)
            pdfs = (
                list(_sheet_pdfs(conn, s3, bucket, dataset_id, work)) if codes else []
            )
        if codes is None:
            return {"dataset_id": dataset_id, "status": "no_codes"}
        best: dict[str, UnitRow] = {}
        tried = []
        for frid, member, path in pdfs:
            try:
                rows, report = extract_sheet(path, codes)
            except Exception as e:  # one bad PDF must not stop the rest
                log.warning(
                    "dataset %s %s%s failed: %s",
                    dataset_id,
                    frid,
                    f" ({member})" if member else "",
                    e,
                )
                tried.append(
                    {
                        "filereference_id": str(frid),
                        "member": member,
                        "error": str(e)[:200],
                    }
                )
                continue
            tried.append(
                {
                    "filereference_id": str(frid),
                    "member": member,
                    "units": report["units"],
                    "with_description": report["with_description"],
                }
            )
            for r in rows:
                r.filereference_id, r.member = frid, member  # type: ignore[attr-defined]
                o = best.get(r.unit_code_norm)
                if o is None or (bool(r.description), r.extraction_confidence) > (
                    bool(o.description),
                    o.extraction_confidence,
                ):
                    best[r.unit_code_norm] = r
    rows = list(best.values())
    described = {r.unit_code_norm for r in rows if r.description}
    report = {
        "dataset_id": dataset_id,
        "status": "done" if rows else "no_legend",
        "units": len(rows),
        "with_description": len(described),
        "expected": len(codes.by_norm),
        "missing": sorted(set(codes.by_norm) - described),
        "tried": tried,
    }
    if not dry_run and rows:
        with engine.begin() as conn:
            report.update(write_rows(conn, dataset_id, rows))
        # Same columns as extract_pdf_dmu's queue: one context per file.
        by_file: dict[tuple, list[UnitRow]] = {}
        for r in rows:
            if r.description:
                by_file.setdefault(
                    (str(r.filereference_id), r.member or ""), []
                ).append(r)
        report["queued_for_review"] = sum(
            write_review_queue(
                rs,
                review_csv,
                context={
                    "dataset_id": dataset_id,
                    "filereference_id": frid,
                    "member": member,
                },
            )
            for (frid, member), rs in by_file.items()
        )
    if dry_run:
        report["rows"] = [_row_json(r) for r in rows]
    return report


def run(
    dataset_ids: list[str] | None,
    *,
    dry_run: bool,
    review_csv: Path,
    run_log: Path | None,
) -> list[dict]:
    import boto3
    from dotenv import load_dotenv
    from sqlalchemy import create_engine

    load_dotenv()
    connection, bucket = os.getenv("CONNECTION_STRING"), os.getenv("BUCKET_NAME")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")
    _tesseract()
    profile = os.getenv("AWS_PROFILE")
    s3 = (boto3.Session(profile_name=profile) if profile else boto3.Session()).client(
        "s3"
    )
    engine = create_engine(connection)
    with engine.connect() as conn:
        ids = vgs_datasets(conn, dataset_ids)
    log.info("%d Vermont GS datasets", len(ids))
    reports = []
    for ds in ids:
        rep = run_dataset(
            engine, s3, bucket, ds, dry_run=dry_run, review_csv=review_csv
        )
        log.info(
            "%s: %s units, %s described of %s codes%s",
            ds,
            rep.get("units"),
            rep.get("with_description"),
            rep.get("expected"),
            ""
            if dry_run
            else f"; written {rep.get('written', 0)}, "
            f"replaced {rep.get('replaced_kerning_split', 0)}",
        )
        if run_log is not None:
            run_log.parent.mkdir(parents=True, exist_ok=True)
            with run_log.open("a") as fh:
                fh.write(
                    json.dumps(
                        {k: v for k, v in rep.items() if k != "rows"}, default=str
                    )
                    + "\n"
                )
        reports.append(rep)
    return reports


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", nargs="?", help="local PDF")
    ap.add_argument("--codes", help="comma-separated feature codes (with a local PDF)")
    ap.add_argument(
        "--dataset-id",
        action="extend",
        nargs="+",
        metavar="UUID",
        help="process these datasets (repeatable)",
    )
    ap.add_argument(
        "--all", action="store_true", help="every ingested Vermont GS dataset"
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="report rows instead of writing"
    )
    ap.add_argument("--review-csv", type=Path, default=DEFAULT_REVIEW_CSV)
    ap.add_argument(
        "--run-log", type=Path, help="append one JSON line per dataset here"
    )
    ap.add_argument("--out", help="write the JSON report here")
    args = ap.parse_args(argv)
    if args.path:
        codes = (
            CodeSet({c.strip(): None for c in args.codes.split(",")})
            if args.codes
            else None
        )
        rows, report = extract_sheet(Path(args.path), codes)
        payload = {"report": report, "units": [_row_json(r) for r in rows]}
    elif args.all or args.dataset_id:
        payload = run(
            None if args.all else args.dataset_id,
            dry_run=args.dry_run,
            review_csv=args.review_csv,
            run_log=args.run_log,
        )
    else:
        ap.error("give a path, --dataset-id or --all")
    text = json.dumps(payload, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        sys.exit(main())
