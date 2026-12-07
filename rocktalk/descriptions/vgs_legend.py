"""Unit descriptions from Vermont and Minnesota GS map-sheet legends (#30, #6, #19).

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

Minnesota Geological Survey county atlases and regional maps (#19) are
read the same way. Their scanned plates print each label as a darker
shade of its box's fill, not in black (``shade_label``), stack boxes that
touch (``_split_stack``, ``_split_multiple``), and set entries with a
hanging indent ("Name—description"). The GIS layer names each code
("outwash; Des Moines", from ``DESCRIPTIO`` or the MGSCODE lookup), and
that name is a further signal (``assign_codes``): it settles labels
Tesseract misreads or can't read at all, matched over the page's whole
legend, under the section headings ("DEPOSITS ASSOCIATED WITH THE
SUPERIOR LOBE") that tell one lobe's till from another's.

Rows go to ``map_unit`` as ``pdf_ocr`` with ``source_locator.extractor =
'vgs_legend'``. A run replaces only this extractor's rows, and only for
codes the generic extractor left without a description, so rows it read
from the text layer are kept.

With ``--llm auto``, codes still without a description from any source go
to the LLM pass of ``extract_pdf_dmu`` (``pdf_dmu_llm``) over a full-page OCR
of the plate that read the most units. Its rows are ``llm_extracted``: the
OCR text of the lines the model picked. Their codes are mostly inferred
(the box label is what the rules could not read), which puts them in the
review queue; rows under ``LLM_MIN_CONFIDENCE`` are dropped. They are this
extractor's rows too, so a re-run without ``--llm`` removes them.

Usage::

    uv run python rocktalk/descriptions/vgs_legend.py sheet.pdf --codes Ha,Haf,Pt,...
    uv run python rocktalk/descriptions/vgs_legend.py sheet.pdf --codes ... --names names.csv
    uv run python rocktalk/descriptions/vgs_legend.py --dataset-id <uuid> --dry-run
    uv run python rocktalk/descriptions/vgs_legend.py --all            # every VGS dataset
    uv run python rocktalk/descriptions/vgs_legend.py --all --publisher mgs
    uv run python rocktalk/descriptions/vgs_legend.py --dataset-id <uuid> \\
        --publisher mgs --llm auto --llm-backend claude-code
"""

from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import re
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

import connect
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
    upsert_map_unit,
    write_review_queue,
    zip_pdfs,
)
from descriptions.ocr import (
    REGION_TIMEOUT,
    OcrWord,
    require_tesseract,
    tesseract,
    tsv_words,
)

log = logging.getLogger("vgs_legend")

EXTRACTOR = "vgs_legend"
# --publisher key -> (dataset.publisher, match codes by GIS unit names too)
PUBLISHERS = {
    "vgs": ("Vermont Geological Survey", False),
    "mgs": ("Minnesota Geological Survey", True),
}
# Feature attributes holding a unit's name where NAME_COLUMNS has none:
# MGS county atlases (DESCRIPTIO "outwash; Des Moines"), S-1 (TEXT).
GIS_NAME_COLUMNS = ("DESCRIPTIO", "TEXT")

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


DARK_INK = 100  # a box whose darkest 1% is lighter than this has no black ink
SHADE_CONTRAST = 15  # least luminance step from the fill to a shade label


def _otsu(values: np.ndarray) -> int:
    """Otsu's threshold of 0-255 values: the cut that best splits them in two."""
    hist = np.bincount(values.ravel(), minlength=256).astype(float)
    p = hist / hist.sum()
    w = np.cumsum(p)
    m = np.cumsum(p * np.arange(256))
    between = (m[-1] * w - m) ** 2 / np.maximum(w * (1 - w), 1e-12)
    return int(np.argmax(between))


def _shade_ink(a: np.ndarray) -> np.ndarray:
    """Ink mask for a label printed as a darker shade of its box's own
    colour, not in black (MGS county-atlas scans: ``tg`` in dark olive on
    olive, ``lsg`` in grey on white): pixels darker than the Otsu split of
    the fill and what is darker than it (the paper showing at a scan's box
    edge would pull the split above the fill: ``hh``). A box with no such
    step holds no label."""
    a = a.astype(np.int32)
    lum = (a[..., 0] * 299 + a[..., 1] * 587 + a[..., 2] * 114) // 1000
    lum = lum.clip(0, 255).astype(np.uint8)
    fill = float(np.median(lum))
    cut = _otsu(lum[lum <= fill + 4])
    if fill - cut < SHADE_CONTRAST:
        return np.zeros(lum.shape, bool)
    # The cut's own level stays fill: as ink it thickens the faint labels
    # past reading (Stearns reads 12 codes, not 20).
    return lum < cut


def shade_label(rgb: np.ndarray) -> bool:
    """The box's label is a shade of its fill, not black ink (``binarise``)."""
    return bool(np.percentile(rgb.max(2), 1) >= DARK_INK)


def binarise(rgb: np.ndarray, threshold: int = 110) -> np.ndarray:
    """Grey image with ink black and everything else (any fill colour)
    white, so a code printed on a purple or navy box reads like one on
    white. Ink is dark and unsaturated, and well below the fill's
    brightness: on a dark grey box (Woodsville ``af``) only the text is
    darker still. A box with no dark pixel at all (its darkest 1% above
    DARK_INK) has its label in a shade of the fill instead
    (``_shade_ink``)."""
    a = rgb.astype(np.int16)
    mx, mn = a.max(2), a.min(2)
    if shade_label(a):
        return np.where(_shade_ink(a), 0, 255).astype(np.uint8)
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
    candidate is checked at CHECK_DPI (``_solid_rows``).

    Boxes may touch, one on top of the next (MGS county atlases: ``sh``
    on ``oh``, ``tsg``/``tpg``/``tlg``). A stack read as one tall run is
    split at its light seams (``_split_stack``), and a box with a
    neighbour touching it above or below needs white only on its other
    sides (``_stack_sides``)."""
    rect = rect or page.rect
    rgb = render(page, rect, dpi)
    px = rgb.astype(np.int16)
    mx, mn = px.max(2), px.min(2)
    paper = paper_level(mn)
    solid = mn <= paper - 12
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
    found = [p for f in found for p in _split_stack(mn, f, hmin, paper)]
    clear = round(LEFT_CLEAR / scale)
    found = [
        f
        for f in found
        if 0.8 <= (f[2] - f[0]) / (f[3] - f[1]) <= 6
        and _white_margin(solid, f, skip=_stack_sides(f, found))
        and f[0] - clear >= 0
        and solid[f[1] : f[3], f[0] - clear : f[0] - 2].mean() <= 0.1
    ]
    found = [p for f in found for p in _split_multiple(px, f, found)]
    if found:
        fine = render(page, rect, CHECK_DPI).astype(np.int16).min(2)
        fine_solid = fine <= paper_level(fine) - 12
        k = CHECK_DPI / dpi
        found = [f for f in found if _solid_rows(fine_solid, [round(v * k) for v in f])]
    found += [
        f
        for f in _outlined(solid, found, hmin, hmax)
        if _white_margin(solid, f, skip=_stack_sides(f, found))
    ]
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


def _split_stack(
    mn: np.ndarray, f: tuple[int, int, int, int], hmin: float, paper: int
) -> list[tuple[int, int, int, int]]:
    """Touching boxes read as one run, split at their seams. Only a run too
    tall to be one box (narrower than 0.8 of its height) is split, so no
    box found before is cut up: a seam is a band of rows lighter than the
    fill by over half its depth below the paper (the one-pixel paper line
    between MGS's ``sh`` and ``oh``), and every piece must be a box's
    height."""
    x0, y0, x1, y1 = f
    if (x1 - x0) / max(y1 - y0, 1) >= 0.8:
        return [f]
    inner = mn[y0:y1, x0 + 1 : x1 - 1]
    if inner.size == 0:
        return [f]
    rows = inner.mean(1)
    level = float(np.median(rows))
    if paper - level < 25:  # a pale fill: a seam would not show
        return [f]
    seam = rows > level + 0.5 * (paper - level)
    cuts, y = [], 1  # the run's own first and last rows are its edges
    while y < len(rows) - 1:
        if seam[y]:
            end = y
            while end + 1 < len(rows) - 1 and seam[end + 1]:
                end += 1
            cuts.append((y, end + 1))
            y = end + 1
        else:
            y += 1
    if not cuts:
        return [f]
    bounds = [0] + [v for c in cuts for v in c] + [len(rows)]
    pieces = [(y0 + a, y0 + b) for a, b in zip(bounds[::2], bounds[1::2])]
    if any(b - a < hmin for a, b in pieces):
        return [f]
    return [(x0, a, x1, b) for a, b in pieces]


COLOUR_STEP = 24  # channel difference between two touching boxes' fills


def _split_multiple(
    px: np.ndarray,
    f: tuple[int, int, int, int],
    found: list[tuple[int, int, int, int]],
) -> list[tuple[int, int, int, int]]:
    """Touching boxes with no seam between them (Stearns ``m`` on ``p``,
    blue on pink): a run ``n`` >= 2 times the height of the other boxes of
    its width, whose fill changes colour at each of its ``n`` - 1 even cuts,
    is ``n`` boxes."""
    x0, y0, x1, y1 = f
    w, h = x1 - x0, y1 - y0
    peers = [g[3] - g[1] for g in found if g != f and abs((g[2] - g[0]) - w) <= 2]
    if len(peers) < 2:
        return [f]
    unit = float(np.median(peers))
    n = round(h / unit)
    if n < 2 or abs(h - n * unit) > 0.2 * unit:
        return [f]
    cuts = [y0 + round(k * h / n) for k in range(1, n)]
    inner = px[:, x0 + 2 : x1 - 2]
    for c in cuts:
        above = np.median(inner[c - 4 : c - 2].reshape(-1, 3), axis=0)
        below = np.median(inner[c + 2 : c + 4].reshape(-1, 3), axis=0)
        if np.abs(above - below).max() < COLOUR_STEP:
            return [f]
    edges = [y0] + cuts + [y1]
    return [(x0, a, x1, b) for a, b in zip(edges, edges[1:])]


def _stack_sides(
    f: tuple[int, int, int, int],
    others: list[tuple[int, int, int, int]],
    slack: int = 3,
) -> set[str]:
    """'top' / 'bottom' where another box of the same left and right edge
    touches ``f`` (within ``slack`` pixels): that side is a stack, not the
    white a lone box stands in."""
    x0, y0, x1, y1 = f
    out = set()
    for g in others:
        if g == f or abs(g[0] - x0) > 2 or abs(g[2] - x1) > 2:
            continue
        if 0 <= y0 - g[3] <= slack:
            out.add("top")
        if 0 <= g[1] - y1 <= slack:
            out.add("bottom")
    return out


def _white_margin(
    solid: np.ndarray,
    f: tuple[int, int, int, int],
    gap: int = 2,
    width: int = 2,
    skip: set[str] = frozenset(),
) -> bool:
    """A legend box stands in white space; a block of map polygons doesn't.
    The ring ``gap``..``gap+width`` pixels outside the box is mostly white
    (text may come close on the right, so that side is only checked by the
    other three; ``skip`` leaves out 'top' / 'bottom' too, where another
    box touches it)."""
    x0, y0, x1, y1 = f
    H, W = solid.shape
    if x0 - gap - width < 0 or y0 - gap - width < 0 or y1 + gap + width > H:
        return False
    top = solid[y0 - gap - width : y0 - gap, x0:x1]
    bot = solid[y1 + gap : y1 + gap + width, x0:x1]
    left = solid[y0:y1, x0 - gap - width : x0 - gap]
    sides = [left]
    sides += [] if "top" in skip else [top]
    sides += [] if "bottom" in skip else [bot]
    ring = np.concatenate([s.ravel() for s in sides])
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
    they rarely make a column. A box's left edge is matched to the box
    above it, so a column on a skewed scan still holds together (Stearns's
    left edge drifts 10 points over its ten boxes), and its size to the
    column's median box, so one narrow box (Rutland ``Qtt``) doesn't end
    the column. Columns come left to right."""
    cols: list[list[Box]] = []
    for b in sorted(boxes, key=lambda b: (b.y0, b.x0)):
        for col in cols:
            w = statistics.median(c.w for c in col)
            h = statistics.median(c.h for c in col)
            if (
                abs(col[-1].x0 - b.x0) <= 0.15 * w
                and abs(w - b.w) <= 0.12 * w
                and abs(h - b.h) <= 0.3 * h
            ):
                col.append(b)
                break
        else:
            cols.append([b])
    out = []
    for col in cols:
        col.sort(key=lambda b: b.y0)
        # One box per row: drop stacked duplicates (a box and its shadow),
        # boxes overlapping the one above by half their height. Touching
        # boxes overlap by their outlines (a few points) and both stay.
        keep = [col[0]]
        for b in col[1:]:
            if b.y0 >= keep[-1].y1 - 0.5 * min(b.h, keep[-1].h):
                keep.append(b)
        if len(keep) >= MIN_BOXES:
            out.append(keep)
    return sorted(out, key=lambda c: min(b.x0 for b in c))


# --------------------------------------------------------------------------
# OCR
# --------------------------------------------------------------------------


def _ocr_image(gray: np.ndarray, psm: int, extra: list[str] | None = None) -> str:
    """Tesseract TSV for a grey image."""
    png = pymupdf.Pixmap(
        pymupdf.csGRAY,
        gray.shape[1],
        gray.shape[0],
        np.ascontiguousarray(gray).tobytes(),
        False,
    ).tobytes("png")
    return tesseract(
        png,
        psm=psm,
        config=extra or (),
        tsv=True,
        timeout=REGION_TIMEOUT,
        required=True,
    )


_LABEL_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-/"


LABEL_READS = ((24, False), (24, True), (28, False), (28, True))  # (text px, dilate)
# A shade label (MGS) is smaller in its box and fainter; Tesseract reads
# each one at some of these sizes and not others (``b`` from 44 px up,
# ``hh`` at 24, 36 and 44, not 28).
SHADE_LABEL_READS = ((24, False), (28, False), (36, False), (44, False), (56, False))


def read_labels(page: pymupdf.Page, box: Box) -> list[str]:
    """OCR readings of the code printed in ``box``, distinct, best guess
    first. The box is binarised (fill to white), the outline trimmed, and
    read as one line at two text heights, with and without thickening the
    strokes: on a scan no one setting reads every label (Colchester ``al``
    reads ``I`` at one size and ``al`` at another), so code matching takes
    the closest reading. A label in a shade of its fill is read at five
    heights instead (SHADE_LABEL_READS)."""
    inset = min(box.w, box.h) * 0.12
    r = pymupdf.Rect(box.x0 + inset, box.y0 + inset, box.x1 - inset, box.y1 - inset)
    reads = (
        SHADE_LABEL_READS
        if shade_label(render(page, r, 24 / (0.5 * r.height) * 72))
        else LABEL_READS
    )
    out: list[str] = []
    for px, dilate in reads:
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
        try:
            tsv = _ocr_image(pad, 7, ["-c", f"tessedit_char_whitelist={_LABEL_CHARS}"])
        except subprocess.CalledProcessError as e:
            # Tesseract 5.3 dies (SIGFPE) on some speckled crops (an RHA-2
            # box at 56 px); the other readings still count.
            log.debug("label OCR failed on page %d: %s", box.page + 1, e)
            continue
        text = "".join(w.text for w in tsv_words(tsv, min_conf=None))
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
    groups: dict[tuple, list[OcrWord]] = {}
    for w in tsv_words(tsv, origin=(rect.x0, rect.y0), scale=dpi / 72):
        cx, cy = (w.bbox[0] + w.bbox[2]) / 2, (w.bbox[1] + w.bbox[3]) / 2
        if any(b.x0 <= cx <= b.x1 and b.y0 <= cy <= b.y1 for b in skip):
            continue
        groups.setdefault(w.line, []).append(w)
    out = []
    for words in groups.values():
        words.sort(key=lambda w: w.bbox[0])
        # A line Tesseract ran across a wide gap (box column to text) is
        # split there: the gap is wider than three median word gaps.
        pieces = [[words[0]]]
        for w in words[1:]:
            prev = pieces[-1][-1]
            gap = w.bbox[0] - prev.bbox[2]
            hgt = prev.bbox[3] - prev.bbox[1]
            if gap > 2.5 * hgt:
                pieces.append([w])
            else:
                pieces[-1].append(w)
        for p in pieces:
            bb = (
                min(w.bbox[0] for w in p),
                min(w.bbox[1] for w in p),
                max(w.bbox[2] for w in p),
                max(w.bbox[3] for w in p),
            )
            out.append(Line(" ".join(w.text for w in p), bb))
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


_SIM_STOP = {"and", "of", "the", "or", "with", "in", "on", "at", "to", "by", "for"}


def _sim_words(text: str | None, marks: bool = False) -> set[str]:
    """Words of a unit name for matching, plurals cut ('seds' -> 'sed').
    With ``marks`` (a GIS name), a word cut short keeps its full stop
    ('sed.'): ``_word_hit`` lets it stand for a longer word."""
    out = set()
    for w, stop in re.findall(r"([a-z]{2,})(\.?)", (text or "").lower()):
        if w in _SIM_STOP:
            continue
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.add(w + stop if marks else w)
    return out


def _word_hit(gis: str, word: str) -> bool:
    """A GIS name's word is the legend's word or an abbreviation of it:
    MGS's 30-character names cut words, with a full stop ('sed.' sediment,
    'mod.' modified, 'Paleoz.' Paleozoic), or drop vowels ('cmplx'
    complex). Without the stop, a word of four letters or more may still
    be cut ('till' tillite), but not one of three ('des' of Des Moines is
    not 'description'), and dropping a consonant is not an abbreviation
    ('moine' is not 'moraine')."""
    cut = gis.endswith(".")
    gis = gis.rstrip(".")
    if gis == word:
        return True
    if len(gis) < 3 or len(gis) > len(word) or gis[0] != word[0]:
        return False
    if (cut or len(gis) >= 4) and word.startswith(gis):
        return True
    i = 0
    for c in word:
        if i < len(gis) and c == gis[i]:
            i += 1
        elif not (cut or c in "aeiou"):
            return False
    return i == len(gis)


def legend_words(entries: list[Entry]) -> set[str]:
    """Words of every name and heading of a legend (``name_similarity``)."""
    out: set[str] = set()
    for e in entries:
        out |= _sim_words(e.name) | _sim_words(e.heading)
    return out


def name_similarity(
    gis_name: str | None,
    name: str | None,
    heading: str | None,
    legend: set[str] | None = None,
) -> float | None:
    """How well a code's GIS name fits a legend entry, 0..1 (None: either
    has no words): the share of the GIS name's words found in the entry's
    name or the heading above it (Ramsey ``ts`` "Till - Superior Lobe" for
    "Till" under "Deposits Associated with the Superior Lobe"), times the
    share of the entry name's words the GIS name accounts for ("Till with
    stream-modified surface" is ``tms``, not ``ts``).

    GIS words found nowhere in the ``legend``'s names and headings
    (``legend_words``) count half: the score is the mean of the scores
    with and without them. Rice's "outwash; Des Moines" is "OUTWASH" on a
    legend that never names the lobe (0.67, not 0.33), while RHA-2's
    "Supraglacial till" still fits ``thd`` "supraglacial till" better than
    ``thd-c`` "collapsed supraglacial till"."""
    g, n = _sim_words(gis_name, marks=True), _sim_words(name)
    if not g or not n:
        return None
    seen = n | _sim_words(heading)

    def score(words: set[str]) -> float:
        coverage = sum(any(_word_hit(x, w) for w in seen) for x in words) / len(words)
        precision = sum(any(_word_hit(x, w) for x in words) for w in n) / len(n)
        return coverage * precision

    whole = score(g)
    if legend is None:
        return whole
    shown = {x for x in g if any(_word_hit(x, w) for w in legend)}
    return (whole + (score(shown) if shown else whole)) / 2


NAME_SHIFT = 0.5  # a perfect GIS name lowers a label's score this much; none raises it
NAME_ONLY_BASE = 0.4  # score of a name-only match with a perfect GIS name
NAME_CLEAR = 0.1  # a name-only match's lead over the next code's name
# Least mean name fit of a page's matches for its legend to be the map's
# (MGS plates read 0.5-0.8; another plate's legend near 0).
LEGEND_FIT = 0.25


def _candidates(
    entries: list[Entry],
    codes: CodeSet,
    gis_names: dict[str, str] | None,
    todo: list[int],
    free: list[str],
) -> list[tuple[float, int, str, str]]:
    """(score, entry index, code, how) for entries ``todo`` and codes
    ``free``, scores of 1 or less (``assign_codes``)."""
    cands = []
    legend = legend_words(entries) if gis_names else None
    for i in todo:
        e = entries[i]
        labels = [lab for lab in (_clean_label(x) for x in e.labels) if lab]
        abbrevs = name_abbrevs(e.name, e.age)
        sims: dict[str, float] = {}
        if gis_names:
            for norm in free:
                s = name_similarity(gis_names.get(norm), e.name, e.heading, legend)
                if s is not None:
                    sims[norm] = s
        # Labels that read as some code; a label that reads as nothing (a
        # shade label Tesseract can't make out) says nothing, nor does a
        # lone letter (its noise is often a one-letter code: Stearns has a,
        # e, m, p, r and t).
        coded = [
            lab
            for lab in labels
            if len(lab) >= 2
            and any(ocr_distance(lab, c) <= _allowance(c) for c in codes.by_norm)
        ]
        ranked = sorted(sims.values(), reverse=True)
        clear = bool(ranked) and (
            len(ranked) == 1 or ranked[0] - ranked[1] >= NAME_CLEAR - 1e-9
        )
        for norm in free:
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
            r_gis = 9.0
            if norm in sims:
                r_ocr += 2 * NAME_SHIFT * (1 - sims[norm]) - NAME_SHIFT
                if clear and sims[norm] == ranked[0]:
                    r_gis = NAME_ONLY_BASE + 1.5 * (1 - sims[norm])
            if r_ocr <= 1 and r_abbr <= 1:
                opts = [(min(r_ocr, r_abbr) - 0.2, "box_label+name")]
            else:
                opts = [(r_ocr, "box_label")]
                # A name signal yields where the label says otherwise: for
                # an abbreviation, every reading far from the code; for a
                # GIS name, a reading of another code that is not one slip
                # from this one (Rice's dtc box reads "dt" and "dic").
                if not (
                    labels
                    and min(ocr_distance(lab, norm) for lab in labels) > 2.5 * allow
                ):
                    opts.append((r_abbr, "name_abbrev"))
                if not any(ocr_distance(lab, norm) > 1.5 * allow for lab in coded):
                    opts.append((r_gis, "gis_name"))
            score, how = min(opts)
            if score <= 1:
                cands.append((score, i, norm, how))
    return cands


def assign_codes(
    entries: list[Entry], codes: CodeSet, gis_names: dict[str, str] | None = None
) -> None:
    """Match entries to feature codes one to one, best pairs first. A pair
    scores by the box label's OCR distance to the code, or by the name's
    abbreviation (a weaker signal), relative to the code's allowance;
    scores above 1 never match. A code printed again in the text (read at
    300 dpi) counts for more than the box label: Mount Ellen's ``Pld`` and
    ``Pid`` boxes both OCR as ``Pid``, the text says which is which.

    ``gis_names`` (code -> the GIS layer's unit name; MGS) adds a third
    signal (``name_similarity``). It moves a label's score by up to
    NAME_SHIFT either way (Ramsey's ``tms`` box also reads ``ts`` at one
    size; Rice's "STAGNANT-ICE DEPOSITS" box reads ``dt`` and is ``dtc``).
    Alone it matches an entry whose best GIS name is clear of the next by
    NAME_CLEAR (a ``ts`` box read as ``s``, a shade label read as noise),
    unless a label reads as another code and is more than a slip from
    this one. Then the entries left are matched again among the codes
    left, where a name may now be clear: Rice's "COLLAPSED OUTWASH" once
    "COLLAPSED TILL-MANTLED OUTWASH" has its code."""
    used_e: set[int] = set()
    used_c: set[str] = set()
    while True:
        todo = [i for i in range(len(entries)) if i not in used_e]
        free = [c for c in codes.by_norm if c not in used_c]
        cands = _candidates(entries, codes, gis_names, todo, free)
        found = False
        for score, i, norm, how in sorted(cands):
            if i in used_e or norm in used_c:
                continue
            used_e.add(i)
            used_c.add(norm)
            found = True
            e = entries[i]
            e.code, e.how, e.score = norm, how, round(max(score, 0.0), 2)
        # Without GIS names a second round finds nothing the first didn't.
        if not (found and gis_names):
            break


def _same_stem(a: str, b: str) -> bool:
    """'collapsed' and 'collapse': one word, give or take an ending."""
    if a == b:
        return True
    n = len(os.path.commonprefix([a, b]))
    return n >= max(5, min(len(a), len(b)) - 2)


def pattern_variants(
    entries: list[Entry], codes: CodeSet, gis_names: dict[str, str]
) -> None:
    """Codes no entry matched that a matched entry's box also stands for:
    a box half covered by a pattern is the unit with and without it, and
    its text says what the pattern means (RHA-2's ``thd`` box, "Pattern
    indicates areas where stagnant ice ... causing collapse", is ``thd``
    "supraglacial till" and ``thd-c`` "collapsed supraglacial till"). A
    code whose GIS name is the matched code's plus or minus words found
    in a sentence about the pattern joins the entry's ``also``; of several
    such entries, the one sharing most words, if just one does."""
    taken = {e.code for e in entries if e.code} | {c for e in entries for c in e.also}
    for code in codes.by_norm:
        if code in taken:
            continue
        gx = _sim_words(gis_names.get(code))
        if not gx:
            continue
        fits: list[tuple[int, Entry]] = []
        for e in entries:
            if not e.code or not e.description:
                continue
            gy = _sim_words(gis_names.get(e.code))
            if not gy or not (gx < gy or gy < gx):
                continue
            about = [
                s
                for s in re.split(r"(?<=[.;])\s+", e.description)
                if "pattern" in s.lower()
            ]
            said = {w for s in about for w in _sim_words(s)}
            if all(any(_same_stem(x, w) for w in said) for x in gx ^ gy):
                fits.append((len(gx & gy), e))
        if not fits:
            continue
        top = max(n for n, _ in fits)
        best = [e for n, e in fits if n == top]
        if len(best) == 1:
            best[0].also.append(code)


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
    heading: str | None = None  # the last short heading above the entry
    also: list[str] = field(default_factory=list)  # pattern_variants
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


# "Name: text", "Name. Text", and MGS's "Name—Text" (OCR: "—", "–", "--").
_HEAD_SPLIT_RE = re.compile(
    r"^(?P<name>[A-Z\"“].{1,90}?)(?::\s+|\.\s+(?=[A-Z(])|\s*(?:[—–]|--)\s*)(?P<rest>.+)$"
)
_HEADING_RE = re.compile(
    r"^(?:(?:\w+\s+){0,2})(Deposits|Units)$|^(Holocene|Pleistocene|Quaternary)\b", re.I
)


def split_name(text: str) -> tuple[str | None, str | None]:
    """``Name: description`` / ``Name. Description`` / ``Name—description``;
    a short line is a name, a long one without a head is all description."""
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
    heading: str | None = None,
) -> list[Entry]:
    """One entry per box: the text-column lines from the box's top down to
    the next box (stopping at a paragraph gap). Other lines between boxes
    are headings (an age for the boxes below) or group paragraphs (a
    description for the name-only boxes below). Two boxes beside one
    paragraph (Barre East ``Plf`` and ``Plfv``) both take all of it.
    ``heading`` is the one in force at the top (the column before's)."""
    if not lines:
        return [Entry(b, lab) for b, lab in zip(col, labels)]
    lh = statistics.median(ln.h for ln in lines)
    text_x = min(b.x1 for b in col) + 1  # a skewed scan's column drifts
    entries = [Entry(b, lab) for b, lab in zip(col, labels)]
    tops = [b.y0 - 0.6 * lh for b in col] + [1e9]
    # With a hanging indent (MGS: Ramsey's heads at x 541, the rest at
    # 561), an entry starts at the head line level with its box, and its
    # last lines may run on past the next box's top (Ramsey ts's
    # "urbanized areas" is level with the top of tps). A head line is
    # followed by a line indented further (not preceded by one: Brookfield's
    # "Hld Modern Delta:" read without its code starts right of the line
    # below). Flush-left text has no head lines and keeps the box's top. Anything above the first box's
    # head line (a "Deposits Associated with ..." heading) is not the
    # entry's either. Tesseract may cut a row in pieces (Londonderry's bold
    # "Alluvium -" and the rest of its line): a row starts at its leftmost
    # piece.
    rows: list[list[Line]] = []
    for ln in sorted((ln for ln in lines if ln.x0 >= text_x - 2), key=lambda ln: ln.cy):
        if rows and abs(ln.cy - rows[-1][0].cy) <= 0.5 * lh:
            rows[-1].append(ln)
        else:
            rows.append([ln])
    starts = [min(r, key=lambda ln: ln.x0) for r in rows]
    heads = [
        ln
        for ln, nxt in zip(starts, starts[1:])
        if nxt.y0 - ln.y0 <= 2 * lh and nxt.x0 - ln.x0 >= 0.5 * lh
    ]
    head_of: dict[int, Line] = {}
    for k, b in enumerate(col):
        level = [ln for ln in heads if tops[k] <= ln.cy <= b.y1]
        if level:
            # The one level with the box's upper third: a section heading
            # just above the box is a head line too (Rice "LATE WISCONSINAN
            # DEPOSITS" over dlc's "GLACIAL LAKE SEDIMENT").
            head_of[k] = min(level, key=lambda ln: abs(ln.cy - (b.y0 + 0.35 * b.h)))
            tops[k] = head_of[k].y0 - 0.1
    owned: set[int] = set()
    for k, e in enumerate(entries):
        prev = None
        head = head_of.get(k)
        for i, ln in enumerate(lines):
            if not (tops[k] <= ln.cy < tops[k + 1]) or ln.x0 < text_x - 2:
                continue
            if prev is not None and ln.y0 - prev.y1 > 1.0 * lh:
                break
            if (
                head is not None
                and prev is not None
                and (ln.x0 < head.x0 - 0.5 * lh or ln.x0 > head.x0 + 4 * lh)
            ):
                if not re.search(r"[A-Za-z]{2}", ln.text):
                    continue  # a box edge read as "|"
                if abs(ln.cy - prev.cy) > 0.5 * lh:
                    break  # an outdented or centred heading, not the entry's text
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
            and not _caps_head(ln.text)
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
            if len(text) < 60 and _title_case(text):
                heading = text
            else:
                # Stearns "DEPOSITS ASSOCIATED WITH THE SUPERIOR LOBE" over
                # "(Superior provenance; Fig. 1)—Northeast source ...".
                heading = _caps_head(obj[0].text) or heading
            continue
        e = obj
        e.age = age
        e.heading = heading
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


def _title_case(text: str) -> bool:
    """Heading-like: its words (but 'and', 'of', 'the' ...) capitalised, no
    figures ("Deposits Associated with the Superior Lobe", not a stray
    "Stearns County at 1:200,000" from the sheet's title block)."""
    words = [w for w in re.findall(r"[A-Za-z]{3,}", text) if w.lower() not in _SIM_STOP]
    return (
        bool(words)
        and not re.search(r"\d", text)
        and sum(w[0].isupper() for w in words) >= 0.75 * len(words)
    )


def _caps_head(text: str) -> str | None:
    """The section heading a line opens with: two or more words in
    capitals ("DEPOSITS OF WINNIPEG PROVENANCE (Fig. 1)—Northwest"), not
    a unit's name before its description ("GLACIAL LAKE SEDIMENT—Silt")."""
    words: list[str] = []
    toks = text.split()
    rest = ""
    for i, tok in enumerate(toks):
        if re.fullmatch(r"[A-Z][A-Z'’-]*[,;:.]?", tok):
            words.append(tok)
            continue
        rest = " ".join(toks[i:])
        break
    if len(words) < 2 or sum(c.isalpha() for w in words for c in w) < 8:
        return None
    if re.match(r"[A-Z'’-]*\s*(?:[—–]|--)", rest):
        return None
    return " ".join(words).rstrip(",;:.")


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


def read_page(
    page: pymupdf.Page,
    pno: int,
    codes: CodeSet | None,
    gis_names: dict[str, str] | None = None,
) -> list[Entry]:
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
    out: list[Entry] = []
    heading = None
    for col, labels in accepted:
        h = statistics.median(b.h for b in col)
        rect = pymupdf.Rect(
            col[0].x0 - 2,
            max(col[0].y0 - 6 * h, page.rect.y0),
            _region_right(page, col, cols),
            min(col[-1].y1 + 12 * h, page.rect.y1),
        )
        lines = ocr_lines(page, rect, col)
        entries = build_entries(col, labels, lines, codes, heading)
        if entries:
            heading = entries[-1].heading
        if codes is not None and not gis_names:
            assign_codes(entries, codes)
        out += entries
    # Names are matched over the page's whole legend: a column may continue
    # the one before it (Stearns's Superior lobe units run on from column 2
    # to 3, under the heading in column 2), and a code taken in one column
    # isn't free in the next.
    if codes is not None and gis_names:
        assign_codes(out, codes, gis_names)
        pattern_variants(out, codes, gis_names)
        # Another plate's legend may have labels that read as the codes
        # (Stearns's buried-till plate: "a", "se", "wt" beside "Three or
        # more overlying tills"); its entries don't fit the codes' names.
        fit = legend_fit(out, gis_names)
        if fit is not None and fit < LEGEND_FIT:
            log.info(
                "page %d: matches fit the GIS names %.2f; not this map's legend",
                pno + 1,
                fit,
            )
            for e in out:
                e.code, e.also = None, []
    return out


def legend_fit(entries: list[Entry], gis_names: dict[str, str]) -> float | None:
    """Mean ``name_similarity`` of the matched entries to their codes'
    GIS names (an entry with no name fits 0); None if nothing matched."""
    matched = [e for e in entries if e.code]
    if not matched:
        return None
    legend = legend_words(entries)
    return statistics.mean(
        name_similarity(gis_names.get(e.code), e.name, e.heading, legend) or 0.0
        for e in matched
    )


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


def extract_sheet(
    path: Path, codes: CodeSet | None, gis_names: dict[str, str] | None = None
) -> tuple[list[UnitRow], dict]:
    """Unit rows from the legend boxes of a PDF's map-sheet pages;
    ``gis_names`` (code -> unit name) is a code-matching signal
    (``assign_codes``)."""
    rows: list[UnitRow] = []
    entries_seen = 0
    with pymupdf.open(path) as doc:
        for pno, page in enumerate(doc):
            if max(page.rect.width, page.rect.height) < SHEET_MIN_PT:
                continue
            for e in read_page(page, pno, codes, gis_names):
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
                matches = [(e.code, e.how or "box_label", conf)]
                matches += [(c, "pattern_variant", conf - 0.1) for c in e.also]
                for code, how, c_conf in matches:
                    row = UnitRow(
                        unit_code_raw=code or e.label,
                        unit_code_norm=code or normalize_code(e.label),
                        name=e.name,
                        age_text=e.age,
                        description=e.description or "",
                        page=pno + 1,
                        bbox=[round(v, 1) for v in e.bbox],
                        extraction_confidence=round(c_conf, 2),
                        match_method=how,
                        verified=code is not None,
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


def legend_datasets(conn, publisher: str, ids: list[str] | None = None) -> list[str]:
    """Ingested datasets of ``publisher`` with feature unit codes."""
    from sqlalchemy import text

    rows = conn.execute(
        text("""
        SELECT d.id::text FROM dataset d
         WHERE d.publisher = :pub AND d.status = 'ingested'
           AND EXISTS (SELECT 1 FROM feature_unit_codes f WHERE f.dataset_id = d.id)
           AND (CAST(:ids AS TEXT[]) IS NULL OR d.id::text = ANY(CAST(:ids AS TEXT[])))
         ORDER BY d.title
    """),
        {"pub": publisher, "ids": ids},
    )
    return [r[0] for r in rows]


def gis_unit_names(
    conn, s3, bucket, dataset_id: str, codes: CodeSet, work: Path
) -> dict[str, str]:
    """Normalised code -> the GIS layer's name for it: the CodeSet's name
    (NAME_COLUMNS), else a GIS_NAME_COLUMNS attribute of its features, else
    the dataset's own unit table (MGS's regional maps carry only MGSCODE,
    named through the lookup table)."""
    from sqlalchemy import text

    from descriptions.extract_pdf_dmu import _reference_units
    from ingest.feature_parquet import feature_attrs
    from units.unit_codes import unit_value

    out = {n: codes.name(n) for n in codes.by_norm if codes.name(n)}
    row = (
        conn.execute(
            text("SELECT s3_feature_key, unit_column FROM dataset WHERE id = :id"),
            {"id": dataset_id},
        )
        .mappings()
        .first()
    )
    if row and row["s3_feature_key"] and row["unit_column"]:
        want = row["unit_column"].lower()
        for a in feature_attrs(s3, bucket, row["s3_feature_key"], work):
            c = unit_value(a, want)
            norm = normalize_code(c) if c is not None else None
            if norm is None or norm in out:
                continue
            col = next((k for k in GIS_NAME_COLUMNS if a.get(k)), None)
            if col:
                out[norm] = str(a[col]).strip()
    for norm, (name, _age) in _reference_units(conn, dataset_id).items():
        if norm in codes.by_norm and name:
            out.setdefault(norm, name)
    return out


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
        upsert_map_unit(
            conn,
            dataset_id,
            raw=r.unit_code_raw,
            norm=r.unit_code_norm,
            name=r.name,
            age=r.age_text,
            description=r.description,
            # The legend's own rows are OCR of the rendered page; the LLM
            # fallback's are marked as such.
            source=(
                "llm_extracted"
                if r.description_source == "llm_extracted"
                else "pdf_ocr"
            ),
            filereference_id=str(r.filereference_id),
            locator=loc,
            confidence=r.extraction_confidence,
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


def _plate_strength(rows: list[UnitRow]) -> tuple[int, float]:
    described = [r for r in rows if r.description]
    return len(described), sum(r.extraction_confidence for r in described)


def merge_plates(plates: list[list[UnitRow]]) -> list[UnitRow]:
    """One row per code over a dataset's PDFs. The PDF that reads the most
    units gives all of its codes; the others only fill codes it lacks. A
    short legend on another plate must not replace the surficial legend's
    entry: Ramsey's two-box plate has another "Stream sediment" whose label
    reads ``sh``."""

    best: dict[str, UnitRow] = {}
    for rows in sorted(plates, key=_plate_strength, reverse=True):
        for r in rows:
            o = best.get(r.unit_code_norm)
            if o is None or (r.description and not o.description):
                best[r.unit_code_norm] = r
    return list(best.values())


# LLM rows here mostly have an inferred code (the box labels are what the
# rules could not read): 0.9 x 0.7 (inferred) x 0.85 (OCR) = 0.54 at most.
# Under 0.4 the model itself was unsure: Ramsey tlg, whose OCR text is
# garbled, and a sentence fragment it gave to Dakota's b.
LLM_MIN_CONFIDENCE = 0.4


def keep_llm_rows(
    found: list[UnitRow], missing: set[str]
) -> tuple[list[UnitRow], list[str]]:
    """The LLM's rows for codes still undescribed, and the codes dropped
    for low confidence."""
    keep, dropped = [], []
    for r in found:
        if r.unit_code_norm not in missing or not r.description:
            continue
        if r.extraction_confidence < LLM_MIN_CONFIDENCE:
            dropped.append(r.unit_code_norm)
        else:
            keep.append(r)
    return keep, dropped


def llm_rows(
    llm, path: Path, codes: CodeSet, missing: set[str], work: Path
) -> tuple[list[UnitRow], dict]:
    """Ask the LLM (``extract_pdf_dmu``'s ``--llm`` pass, ``pdf_dmu_llm``)
    for the entries of ``missing`` codes, from a full-page OCR of the plate
    ``path``. The description is the OCR text of the lines the model
    names, never its own words; rows are ``llm_extracted``."""
    from descriptions.extract_pdf_dmu import ocr_to_pdf, read_rows
    from descriptions.pdf_dmu_llm import BudgetExceeded

    ocr = work / (path.stem + ".ocr.pdf")
    if not ocr.exists():
        ocr = ocr_to_pdf(path, work)
    with pymupdf.open(ocr) as doc:
        lines = read_rows(doc, {})
        sizes = {i: (p.rect.width, p.rect.height) for i, p in enumerate(doc)}
    try:
        found, info = llm.extract(lines, codes, page_sizes=sizes, source="pdf_ocr")
    except BudgetExceeded as e:
        return [], {"llm_skipped": str(e)}
    keep, dropped = keep_llm_rows(found, missing)
    info.pop("llm_rejected", None)
    info.update(llm_added=sorted(r.unit_code_norm for r in keep), llm_dropped=dropped)
    return keep, info


def _named(codes: CodeSet, gis_names: dict[str, str] | None) -> CodeSet:
    """``codes`` with the GIS unit names filled in, for the LLM's code list."""
    if not gis_names:
        return codes
    out = copy.copy(codes)
    out.raw = dict(codes.raw)
    for norm, raw in codes.by_norm.items():
        if not out.raw.get(raw) and gis_names.get(norm):
            out.raw[raw] = gis_names[norm]
    return out


def run_dataset(
    engine,
    s3,
    bucket,
    dataset_id: str,
    *,
    dry_run: bool,
    review_csv: Path,
    use_names: bool = False,
    llm=None,
) -> dict:
    """Read the legends of a dataset's PDFs and (unless ``dry_run``) write
    the rows. ``use_names``: match codes by the GIS unit names too. ``llm``
    (a ``pdf_dmu_llm.LlmExtractor``): ask it for the codes still without a
    description from any source, on the plate that read the most units."""
    llm_info = None
    with tempfile.TemporaryDirectory(prefix="vgs_legend_") as tmp:
        work = Path(tmp)
        with engine.connect() as conn:
            codes = _codes_from_dataset(conn, s3, bucket, dataset_id, work)
            pdfs = (
                list(_sheet_pdfs(conn, s3, bucket, dataset_id, work)) if codes else []
            )
            gis_names = (
                gis_unit_names(conn, s3, bucket, dataset_id, codes, work)
                if codes and use_names
                else None
            )
        if codes is None:
            return {"dataset_id": dataset_id, "status": "no_codes"}
        plates: list[tuple[list[UnitRow], str, str | None, Path]] = []
        tried = []
        for frid, member, path in pdfs:
            try:
                rows, report = extract_sheet(path, codes, gis_names)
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
            plates.append((rows, frid, member, path))
        rows = merge_plates([p[0] for p in plates])
        described = {r.unit_code_norm for r in rows if r.description}
        if llm is not None and rows:
            with engine.connect() as conn:
                missing = (
                    set(codes.by_norm) - described - set(_existing(conn, dataset_id))
                )
            if missing:
                _, frid, member, path = max(plates, key=lambda p: _plate_strength(p[0]))
                extra, llm_info = llm_rows(
                    llm, path, _named(codes, gis_names), missing, work
                )
                for r in extra:
                    r.filereference_id, r.member = frid, member  # type: ignore[attr-defined]
                rows += extra
                described |= {r.unit_code_norm for r in extra}
    report = {
        "dataset_id": dataset_id,
        "status": "done" if rows else "no_legend",
        "units": len(rows),
        "with_description": len(described),
        "expected": len(codes.by_norm),
        "missing": sorted(set(codes.by_norm) - described),
        "tried": tried,
        **({"llm": llm_info} if llm_info else {}),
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
    publisher: str = "vgs",
    llm=None,
) -> list[dict]:
    engine, s3, bucket = connect.engine_s3_bucket()
    require_tesseract()
    pub, use_names = PUBLISHERS[publisher]
    with engine.connect() as conn:
        ids = legend_datasets(conn, pub, dataset_ids)
    log.info("%d %s datasets", len(ids), pub)
    reports = []
    for ds in ids:
        rep = run_dataset(
            engine,
            s3,
            bucket,
            ds,
            dry_run=dry_run,
            review_csv=review_csv,
            use_names=use_names,
            llm=llm,
        )
        log.info(
            "%s: %s units, %s described of %s codes%s%s",
            ds,
            rep.get("units"),
            rep.get("with_description"),
            rep.get("expected"),
            f"; LLM added {rep['llm'].get('llm_added')}" if rep.get("llm") else "",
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


def _names_csv(path: Path) -> dict[str, str]:
    """code -> name from a two-column CSV (a header row is read as data
    and matches no code)."""
    import csv

    with path.open(newline="") as fh:
        return {
            normalize_code(r[0]): r[1]
            for r in csv.reader(fh)
            if len(r) >= 2 and r[0].strip() and r[1].strip()
        }


def _make_llm(args):
    if args.llm == "off":
        return None
    from descriptions.pdf_dmu_llm import (
        DEFAULT_EFFORT,
        DEFAULT_MODEL,
        ApiBackend,
        ClaudeCodeBackend,
        LlmExtractor,
    )

    cls = ClaudeCodeBackend if args.llm_backend == "claude-code" else ApiBackend
    return LlmExtractor(
        cls(model=DEFAULT_MODEL, effort=DEFAULT_EFFORT),
        mode="always",
        max_usd=args.llm_max_usd,
    )


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", nargs="?", help="local PDF")
    ap.add_argument("--codes", help="comma-separated feature codes (with a local PDF)")
    ap.add_argument(
        "--names",
        type=Path,
        help="CSV of code,name: the GIS unit names (with a local PDF)",
    )
    ap.add_argument(
        "--dataset-id",
        action="extend",
        nargs="+",
        metavar="UUID",
        help="process these datasets (repeatable)",
    )
    ap.add_argument(
        "--all", action="store_true", help="every ingested dataset of the publisher"
    )
    ap.add_argument(
        "--publisher",
        choices=sorted(PUBLISHERS),
        default="vgs",
        help="whose datasets (default vgs); mgs also matches codes by GIS unit names",
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="report rows instead of writing"
    )
    ap.add_argument("--review-csv", type=Path, default=DEFAULT_REVIEW_CSV)
    ap.add_argument(
        "--run-log", type=Path, help="append one JSON line per dataset here"
    )
    ap.add_argument("--out", help="write the JSON report here")
    g = ap.add_argument_group("LLM fallback (with --dataset-id / --all)")
    g.add_argument(
        "--llm",
        choices=["off", "auto"],
        default="off",
        help="auto: ask the LLM for the codes the legend boxes leave without a "
        "description from any source, on the plate that read the most units",
    )
    g.add_argument(
        "--llm-backend",
        choices=["api", "claude-code"],
        default="api",
        help="api: Messages API, billed per token; claude-code: `claude -p` "
        "with Claude Code's login",
    )
    g.add_argument(
        "--llm-max-usd",
        type=float,
        default=5.0,
        help="stop asking the LLM once this much is spent in the run (default 5)",
    )
    args = ap.parse_args(argv)
    if args.path:
        codes = (
            CodeSet({c.strip(): None for c in args.codes.split(",")})
            if args.codes
            else None
        )
        rows, report = extract_sheet(
            Path(args.path), codes, _names_csv(args.names) if args.names else None
        )
        payload = {"report": report, "units": [_row_json(r) for r in rows]}
    elif args.all or args.dataset_id:
        payload = run(
            None if args.all else args.dataset_id,
            dry_run=args.dry_run,
            review_csv=args.review_csv,
            run_log=args.run_log,
            publisher=args.publisher,
            llm=_make_llm(args),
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
