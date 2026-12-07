"""Unit descriptions from the Florida Geological Survey county geologic maps (#289).

FGS Open-File Map Series 3-68 (early 1990s) are 67 county geologic maps.
NGMDB has no GIS for them, so they are document-only records; their units
can only come from the sheet. Every sheet describes its units, in one of
two ways:

- an **EXPLANATION** legend (OFMS 13-68): age headings (QUATERNARY,
  TERTIARY) and one entry per unit, ``Qd— Dune sands. This unit is mapped
  only where dunes are very well developed.``;
- a **text column** (OFMS 3-12, the radon-potential maps): an essay with
  a paragraph per unit, ``The Oligocene Suwannee Limestone (Ts) is found
  within the Brooksville Ridge, ...``.

The generic extractor (``extract_pdf_dmu.py``, OCR through ocrmypdf) read
17 of the sheets, partly: the sheets are vector drawings whose text is
drawn as plotter-pen strokes (no text layer), many are drawn sideways on
the page or stored with ``/Rotate 90`` (13 of them gave OCR no text at
all), and it has no reading for the text column. This module reads them
in five steps:

1. **Blocks.** Glyphs are short strokes, a few points across, all in one
   pen width (the commonest width among them). Their centres are binned
   on a 6 pt grid; grown cells joined into regions are the sheet's text
   blocks: the legend or text column, the title, the "interim map" note,
   and the FGS seal.
2. **Orientation.** Each block is OCR'd at 150 dpi in the four
   rotations; the reading with the most confident, wider-than-tall words
   wins (Tesseract's vertical-text detection is off, so a sideways reading
   scores nothing). A block with no reading (the seal) is dropped.
3. **Lines.** The winner is read at 300 dpi into lines with their boxes
   in the reading frame: top to bottom in a one-column block, in
   Tesseract's order (column by column) where text runs side by side.
4. **Labels.** In a legend block, a code label OCR garbled ('o-—' for
   'To—') is read again on its own, at several resolutions and stroke
   weights that vote; a label read apart from its text is joined to it;
   and the empty strip left of an entry's first line is read for a label
   OCR missed.
5. **Units.** A legend gives a unit per ``CODE— text`` entry, under the
   age heading above it, until the next entry, heading or a wide gap;
   map marks beside it (township ticks) are skipped. A text column is
   split at each sentence that opens with a unit (``[The] [age] Name
   (Code) ...``); a paragraph without one goes to the unit it mentions
   most, by code or by a proper name the text gave that code; a unit's
   paragraphs are joined.

OFMS 66 (Monroe County, two sheets, two NGMDB records) is a scan with a
text layer; its legend is read from the text layer, page 1 for 66/01 and
page 2 for 66/02.

Rows are ``pdf_ocr`` (``pdf_text`` for a text layer), tagged
``source_locator.extractor = 'fgs_county'``, with the page box of the
entry and the rotation it was read at. A run replaces the dataset's rows
from this extractor and from the generic one (untagged ``pdf_text`` /
``pdf_ocr``), which read the same sheet worse. The codes are not checked
against features (there are none), but every one is in an entry head or
in parentheses, never a map-face label.

Usage::

    uv run python rocktalk/descriptions/fgs_county.py OFMS28.pdf
    uv run python rocktalk/descriptions/fgs_county.py OFMS66.pdf --page 2
    uv run python rocktalk/descriptions/fgs_county.py --dataset-id <uuid> --dry-run
    uv run python rocktalk/descriptions/fgs_county.py --all [--dry-run] [--pdf-dir DIR]
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import sys
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pymupdf

if __package__ in (
    None,
    "",
):  # run as rocktalk/descriptions/fgs_county.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect
import s3_cache
from descriptions.extract_pdf_dmu import (
    DEFAULT_REVIEW_CSV,
    MIN_WORDS_PER_PAGE,
    PDF_SOURCES,
    UnitRow,
    normalize_code,
    upsert_map_unit,
    write_review_queue,
)
from descriptions.ocr import require_tesseract, tesseract

log = logging.getLogger("fgs_county")

EXTRACTOR = "fgs_county"
PUBLISHER = "Florida Geological Survey"
SERIES_PREFIX = "Open-File Map Series"

# FGS unit codes: an age letter or two (Q, T, QT, TQ) and a few lower-case
# letters (Qh, Qbd, QTci, Tsmk, Thpr).
CODE_SHAPE = r"(?:QT|TQ|Q|T)[a-z]{1,4}"
_CODE_RE = re.compile(rf"^{CODE_SHAPE}$")
_DASH = r"[-—–=~_]"
# 'Qd— Dune sands.', 'Qh/Qph-', 'QTci - Citronelle', 'Qsu—Shell beds'
_HEAD_RE = re.compile(
    rf"^(?P<codes>{CODE_SHAPE}(?:\s*/\s*{CODE_SHAPE})*)\s*{_DASH}+\s*(?P<rest>.*)$"
)

# --------------------------------------------------------------------------
# Blocks
# --------------------------------------------------------------------------

GLYPH_MAX_PT = 12.0  # a glyph stroke's longest side
CELL_PT = 6.0  # grid the glyph centres are binned on
GROW_CELLS = 2  # cells added round each glyph cell: joins words and lines
MIN_BLOCK_GLYPHS = 300  # the smallest legend (OFMS 33, three units) has ~700


@dataclass
class Block:
    rect: pymupdf.Rect  # unrotated page space, points
    glyphs: int


def _grow(mask: np.ndarray, r: int) -> np.ndarray:
    """``mask`` dilated by a (2r+1)-square, without wrapping at the edges."""
    h, w = mask.shape
    pad = np.pad(mask, r)
    out = np.zeros_like(mask)
    for dy in range(2 * r + 1):
        for dx in range(2 * r + 1):
            out |= pad[dy : dy + h, dx : dx + w]
    return out


def _components(mask: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """(rows, cols) of each 8-connected region of ``mask``."""
    seen = np.zeros(mask.shape, bool)
    h, w = mask.shape
    out = []
    for y0, x0 in zip(*np.nonzero(mask)):
        if seen[y0, x0]:
            continue
        seen[y0, x0] = True
        stack, ys, xs = [(y0, x0)], [], []
        while stack:
            y, x = stack.pop()
            ys.append(y)
            xs.append(x)
            for ny in (y - 1, y, y + 1):
                for nx in (x - 1, x, x + 1):
                    if (
                        0 <= ny < h
                        and 0 <= nx < w
                        and mask[ny, nx]
                        and not seen[ny, nx]
                    ):
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        out.append((np.array(ys), np.array(xs)))
    return out


def text_blocks(page: pymupdf.Page, min_glyphs: int = MIN_BLOCK_GLYPHS) -> list[Block]:
    """Regions of the page dense with glyph strokes, largest first, in
    unrotated page space (call with the page's rotation set to 0)."""
    strokes = [
        d
        for d in page.get_drawings()
        if d["type"] == "s" and max(d["rect"].width, d["rect"].height) <= GLYPH_MAX_PT
    ]
    if not strokes:
        return []
    pen = Counter(round(d.get("width") or 0, 2) for d in strokes).most_common(1)[0][0]
    w, h = page.rect.width, page.rect.height
    grid = np.zeros((int(h / CELL_PT) + 1, int(w / CELL_PT) + 1), np.int32)
    for d in strokes:
        if round(d.get("width") or 0, 2) != pen:
            continue
        r = d["rect"]
        cy, cx = (r.y0 + r.y1) / 2, (r.x0 + r.x1) / 2
        if 0 <= cx < w and 0 <= cy < h:
            grid[int(cy / CELL_PT), int(cx / CELL_PT)] += 1
    out = []
    for ys, xs in _components(_grow(grid > 0, GROW_CELLS)):
        n = int(grid[ys, xs].sum())
        if n < min_glyphs:
            continue
        rect = (
            pymupdf.Rect(
                xs.min() * CELL_PT,
                ys.min() * CELL_PT,
                (xs.max() + 1) * CELL_PT,
                (ys.max() + 1) * CELL_PT,
            )
            & page.rect
        )
        out.append(Block(rect, n))
    return sorted(out, key=lambda b: -b.glyphs)


# --------------------------------------------------------------------------
# Orientation and lines
# --------------------------------------------------------------------------

PROBE_DPI = 150
TEXT_DPI = 300
ROTATIONS = (0, 90, 180, 270)
MIN_READING = 10  # probe words a block needs to be read at all
# Off, Tesseract reads a block of short lines turned 90 degrees as
# vertical text, nearly as well as the right way up.
TESS_CONFIG = ["-c", "textord_tabfind_vertical_text=0"]
_WORD_RE = re.compile(r"^[A-Za-z]{3,}[.,;:]?$")


@dataclass
class Line:
    text: str
    bbox: tuple[float, float, float, float]  # reading frame, points
    page_bbox: tuple[float, float, float, float]  # unrotated page space
    page: int  # 1-based
    rotation: int  # degrees the block was turned to read it
    par: tuple = ()  # Tesseract's (block, paragraph), or the text block's
    first: tuple | None = None  # the first word's box, reading frame

    @property
    def x0(self):
        return self.bbox[0]

    @property
    def y0(self):
        return self.bbox[1]

    @property
    def y1(self):
        return self.bbox[3]

    @property
    def h(self):
        return self.bbox[3] - self.bbox[1]


def _tsv_words(page: pymupdf.Page, rect: pymupdf.Rect, rot: int, dpi: int):
    """Tesseract's words (TSV rows) for ``rect`` turned by ``rot`` degrees,
    and the matrix taking pixels back to unrotated page space."""
    m = pymupdf.Matrix(dpi / 72, dpi / 72).prerotate(rot)
    pix = page.get_pixmap(matrix=m, clip=rect, colorspace=pymupdf.csGRAY, alpha=False)
    tl = (rect * m).tl
    to_page = pymupdf.Matrix(1, 0, 0, 1, tl.x, tl.y) * ~m
    tsv = tesseract(
        pix.tobytes("png"), psm=3, config=TESS_CONFIG, tsv=True, timeout=300
    )
    words = [
        w
        for w in csv.DictReader(
            tsv.splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE
        )
        if w.get("level") == "5" and (w.get("text") or "").strip()
    ]
    return words, to_page


def reading_score(words) -> int:
    """Confident words of three letters or more set the right way up."""
    return sum(
        1
        for w in words
        if float(w.get("conf") or -1) >= 70
        and _WORD_RE.match(w["text"])
        and int(w["width"]) > int(w["height"])
    )


def orientation(page: pymupdf.Page, rect: pymupdf.Rect) -> tuple[int, int]:
    """(rotation, score) of the best probe reading of ``rect``."""
    scores = {
        rot: reading_score(_tsv_words(page, rect, rot, PROBE_DPI)[0])
        for rot in ROTATIONS
    }
    rot = max(ROTATIONS, key=lambda r: scores[r])
    return rot, scores[rot]


def ocr_block(
    page: pymupdf.Page, pno: int, rect: pymupdf.Rect, rot: int
) -> tuple[list[Line], pymupdf.Matrix]:
    """Tesseract's lines of ``rect`` read turned by ``rot``, in reading
    order (see reading_order), and the matrix taking reading-frame points
    to page space."""
    words, to_page = _tsv_words(page, rect, rot, TEXT_DPI)
    scale = TEXT_DPI / 72
    groups: dict[tuple, list[dict]] = {}
    for w in words:
        key = (int(w["block_num"]), int(w["par_num"]), int(w["line_num"]))
        groups.setdefault(key, []).append(w)

    def box(ws) -> tuple[float, float, float, float]:
        return (
            min(int(w["left"]) for w in ws) / scale,
            min(int(w["top"]) for w in ws) / scale,
            max(int(w["left"]) + int(w["width"]) for w in ws) / scale,
            max(int(w["top"]) + int(w["height"]) for w in ws) / scale,
        )

    rf_to_page = pymupdf.Matrix(scale, scale) * to_page
    out = []
    for key in sorted(groups):
        ws = sorted(groups[key], key=lambda w: int(w["left"]))
        bb = box(ws)
        out.append(
            Line(
                " ".join(w["text"] for w in ws),
                bb,
                tuple(round(v, 1) for v in pymupdf.Rect(bb) * rf_to_page),
                pno,
                rot,
                (pno, rect.x0, rect.y0, key[0], key[1]),
                box(ws[:1]),
            )
        )
    return reading_order(out), rf_to_page


MIN_COLUMN_PT = 120.0  # a line this wide is running text, not a label


def reading_order(lines: list[Line]) -> list[Line]:
    """A one-column block's lines top to bottom. Tesseract now and then
    puts a paragraph after the ones below it (OFMS 53's 'Qh/Qph— Holocene
    sediments ...' last), which hands its text to the wrong entry. Blocks
    with two columns of text side by side keep Tesseract's order, which
    reads them column by column."""
    for a in lines:
        for b in lines:
            if (
                a.bbox[2] < b.bbox[0]
                and a.bbox[2] - a.bbox[0] > MIN_COLUMN_PT
                and b.bbox[2] - b.bbox[0] > MIN_COLUMN_PT
                and min(a.y1, b.y1) - max(a.y0, b.y0) > 2
            ):
                return lines
    return sorted(lines, key=lambda ln: (ln.y0, ln.x0))


# --------------------------------------------------------------------------
# Legend labels
# --------------------------------------------------------------------------

# The statewide map's codes (MS 146, FGS_PUBLIC/MapServer/6). The county
# maps use most of them, and some of their own (QTci, Qph, Thpr, Tks).
STATEWIDE_CODES = frozenset(
    "Qa Qal Qbd Qh Qk Qm Qtr Qu TQd TQsu TQu TQuc Tab Tap Tc Tch Tci Th Tha "
    "That Thc Thcc Thp Thpb Ths Tht Tic Tjb Tmc To Tre Trm Tro Ts Tsm Tsmk Tt".split()
)
# Letters the pen font is misread as, at any size: 'Tmc' as 'Tme', the
# subscript t of 'Tht' as 'y', the d of 'Qbd' as 'oa' (OFMS 68).
_MISREAD = {"e": "c", "y": "t", "l": "i", "i": "l", "o": "c", "oa": "d", "cl": "d"}
LABEL_DPI = 600
# (dpi, pixels the strokes are grown by) for each reading of a label
LABEL_VARIANTS = ((300, 0), (300, 1), (450, 0), (450, 1), (600, 0), (600, 3))
LABEL_CONFIG = ["-c", "tessedit_char_whitelist=QTabcdefghijklmnopqrstuvwxyz/-"]
LABEL_ROOM = 15.0  # points left of a line that can hold a code label
_LABEL_RE = re.compile(rf"^\s*(?P<code>{CODE_SHAPE}(?:/{CODE_SHAPE})*)")
# A head whose code OCR may have garbled: 'Ichat—', '[jb—', 'Tme—'.
_NEAR_HEAD_RE = re.compile(r"^(?P<tok>[\[|Il1]?[A-Za-z]{1,5})\s*[-—–=~_]+(?:\s|$)")
# A label read apart from its text: 'Qr-', 'QTuk—', 'NW —', 'NS'.
_LONE_LABEL_RE = re.compile(
    r"^[\[|]?[A-Za-z]{1,6}(?:/[A-Za-z]{1,6})*(?:\s*[-—–=~_]+)?$"
)


def correct_code(raw: str) -> str:
    """A code outside the statewide list that one misread letter away is
    in it: 'Tme' -> 'Tmc', 'Thy' -> 'Tht', 'Qboa' -> 'Qbd'. Others are
    kept."""
    if raw in STATEWIDE_CODES:
        return raw
    for seen, fix in _MISREAD.items():
        i = raw.find(seen)
        while i >= 0:
            if (cand := raw[:i] + fix + raw[i + len(seen) :]) in STATEWIDE_CODES:
                return cand
            i = raw.find(seen, i + 1)
    return raw


def _thicken(gray: np.ndarray, r: int) -> np.ndarray:
    """Dark strokes grown by ``r`` pixels (a minimum filter)."""
    h, w = gray.shape
    pad = np.pad(gray, r, constant_values=255)
    out = gray.copy()
    for dy in range(2 * r + 1):
        for dx in range(2 * r + 1):
            out = np.minimum(out, pad[dy : dy + h, dx : dx + w])
    return out


def _label_votes(codes: list[str]) -> str | None:
    """The reading most variants agree on, a statewide code counting
    twice; ties go to the earlier reading."""
    score: dict[str, int] = {}
    for code in codes:
        score[code] = score.get(code, 0) + (2 if _code_ok(code) else 1)
    return max(score, key=score.get) if score else None


def read_label(page: pymupdf.Page, rect: pymupdf.Rect, rot: int) -> str | None:
    """A code label in ``rect`` (page space) read as one line of code
    letters, or None (blank, or not code-shaped).

    The pen strokes are a few pixels wide and no one rendering reads every
    label: thin at 600 dpi 'Tc' reads 'To', grown it reads right, while
    grown 'Qbd' reads 'Qbhd'. Each LABEL_VARIANTS rendering (cropped to the
    ink) votes, after correct_code."""
    reads = []
    for dpi, grow in LABEL_VARIANTS:
        m = pymupdf.Matrix(dpi / 72, dpi / 72).prerotate(rot)
        pix = page.get_pixmap(
            matrix=m, clip=rect, colorspace=pymupdf.csGRAY, alpha=False
        )
        gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
        ys, xs = np.nonzero(gray < 128)
        if len(ys) < 20 * dpi // LABEL_DPI:
            return None
        pad = 20
        gray = gray[
            max(ys.min() - pad, 0) : ys.max() + pad,
            max(xs.min() - pad, 0) : xs.max() + pad,
        ].copy()
        if grow:
            gray = _thicken(gray, grow)
        h, w = gray.shape
        png = pymupdf.Pixmap(pymupdf.csGRAY, w, h, gray.tobytes(), False).tobytes("png")
        hit = _LABEL_RE.match(tesseract(png, psm=7, config=LABEL_CONFIG))
        if hit:
            reads.append("/".join(correct_code(c) for c in hit["code"].split("/")))
    return _label_votes(reads)


def _code_shaped(tok: str) -> bool:
    """Every code of a label ('Qh/Qph') is shaped like one."""
    return all(_CODE_RE.match(c) for c in tok.split("/"))


def _code_ok(tok: str) -> bool:
    """Every code of a label ('Qh/Qph') is a statewide one."""
    return all(c in STATEWIDE_CODES for c in tok.split("/"))


def fix_labels(
    page: pymupdf.Page, lines: list[Line], rf_to_page: pymupdf.Matrix
) -> list[Line]:
    """Legend heads with their code labels: garbled codes re-read sharper
    ('Ichat—' -> 'Tchat—'), labels read apart from their text joined to it
    ('Qr-' + 'Holocene fluvial sands ...'), and labels Tesseract missed
    read from the strip left of an entry ('Tc—')."""
    # Only a legend's block: a title block's stray marks ('a—') aren't labels.
    if not any(
        _EXPLANATION_RE.match(ln.text.strip())
        or _age_heading(ln.text)
        or _HEAD_RE.match(ln.text.strip())
        for ln in lines
    ):
        return lines

    def reread(ln: Line, box) -> str | None:
        r = pymupdf.Rect(box) + (-2, -2, 2, 2)
        return read_label(page, r * rf_to_page, ln.rotation)

    hs = sorted(ln.h for ln in lines if ln.h > 0)
    lh = hs[len(hs) // 2] if hs else 10.0

    def label_box(ln: Line, x0: float, x1: float) -> tuple:
        # A line height round the label's centre: OCR boxes a lone 'Thw' by
        # its x-height, and cut off, its 'h' reads 'n'. From a little left of
        # it: OCR drops a leading 'T' ('o-— Ocala Limestone').
        cy = (ln.y0 + ln.y1) / 2
        return (max(x0 - 1.5 * lh, 0.0), cy - 0.75 * lh, x1, cy + 0.75 * lh)

    recoded: set[int] = set()

    def recode(ln: Line) -> Line:
        m = _NEAR_HEAD_RE.match(ln.text)
        if not m or _code_ok(m["tok"]) or ln.first is None:
            return ln
        new = reread(ln, label_box(ln, ln.first[0], ln.first[2]))
        recoded.add(id(ln))
        old_ok = bool(_CODE_RE.match(m["tok"]))
        if new and (not old_ok or _code_ok(new)):
            ln.text = new + ln.text[m.end("tok") :]
        return ln

    lines = [recode(ln) for ln in lines]
    xs = sorted(ln.x0 for ln in lines)
    margin = xs[len(xs) // 2]
    # Labels read on their own: left of the text column, or a head with
    # no text ('Qh/Qph—', whose entry is indented past the margin).
    lone = [
        ln
        for ln in lines
        if _LONE_LABEL_RE.match(ln.text.strip())
        and not _age_heading(ln.text)
        and (ln.bbox[2] <= margin or _bare_head(ln.text))
    ]
    out = [ln for ln in lines if ln not in lone]  # joined or dropped
    for lab in lone:
        cy = (lab.y0 + lab.y1) / 2
        beside = [
            ln
            for ln in out
            if ln.x0 > lab.bbox[2]
            and abs((ln.y0 + ln.y1) / 2 - cy) <= 0.6 * lh
            and not _HEAD_RE.match(ln.text)
        ]
        if not beside:
            continue
        ln = min(beside, key=lambda ln: ln.x0)
        tok = re.sub(r"[-—–=~_\s]+$", "", lab.text.strip())
        if not _code_shaped(tok) and id(lab) not in recoded:
            tok = reread(lab, label_box(lab, lab.x0, lab.bbox[2])) or tok
        if _code_shaped(tok):
            ln.text = f"{tok}— {ln.text}"
            ln.bbox = (lab.x0, min(ln.y0, lab.y0), ln.bbox[2], max(ln.y1, lab.y1))
    # Entries whose label nothing read: the strip left of a paragraph's
    # first line, when the block has room there.
    prev = None
    for ln in out:
        starts = prev is None or ln.par != prev.par or ln.y0 - prev.y1 > 0.8 * lh
        prev = ln
        if (
            not starts
            or ln.x0 < LABEL_ROOM
            or _stray(ln.text)
            or _HEAD_RE.match(ln.text)
            or _age_heading(ln.text)
            or _EXPLANATION_RE.match(ln.text)
            # text left of it: the rest of a row OCR split ('Twh— ... highly
            # leached' + 'sands'), or a township tick right of the legend
            or any(
                o is not ln
                and o.x0 < ln.x0
                and min(o.y1, ln.y1) - max(o.y0, ln.y0) > 0.3 * lh
                for o in out
            )
        ):
            continue
        code = reread(ln, (0.0, ln.y0, ln.x0 - 2, ln.y1))
        if code:
            ln.text = f"{code}— {ln.text}"
    return out


def text_layer_lines(page: pymupdf.Page, pno: int) -> list[Line]:
    """The page's text-layer lines (OFMS 66, a scan with a text layer), in
    reading order: by block, top to bottom."""
    out = []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            t = "".join(s["text"] for s in ln["spans"]).strip()
            if not t:
                continue
            bb = tuple(round(v, 1) for v in ln["bbox"])
            out.append(Line(t, bb, bb, pno, 0, (pno, b["number"])))
    return out


def read_page(page: pymupdf.Page, pno: int) -> tuple[list[list[Line]], str, list[dict]]:
    """The page's text blocks as lines, the description source, and what
    was tried per block."""
    if len(page.get_text("words")) >= MIN_WORDS_PER_PAGE:
        return [text_layer_lines(page, pno)], "pdf_text", [{"text_layer": True}]
    page.set_rotation(0)  # blocks and clips in one (unrotated) space
    blocks, tried = [], []
    for b in text_blocks(page):
        rot, score = orientation(page, b.rect)
        info = {
            "rect": [round(v) for v in b.rect],
            "glyphs": b.glyphs,
            "rotation": rot,
            "score": score,
        }
        tried.append(info)
        if score < MIN_READING:
            continue
        lines, rf_to_page = ocr_block(page, pno, b.rect, rot)
        lines = fix_labels(page, lines, rf_to_page)
        info["lines"] = len(lines)
        blocks.append(lines)
    return blocks, "pdf_ocr", tried


# --------------------------------------------------------------------------
# Units
# --------------------------------------------------------------------------

# QUATERNARY, TERTIARY, QUATERNARY/TERTIARY, TERTIARY - QUATERNARY
_AGE_HEADING_RE = re.compile(
    r"^(?:(?:QUATERNARY|TERTIARY|PLEISTOCENE|PLIOCENE|MIOCENE|OLIGOCENE|EOCENE|HOLOCENE)"
    r"(?:\s*[/&-]\s*|\s+AND\s+|\s+)?)+$"
)
_EXPLANATION_RE = re.compile(r"^EXPLANATION\b")
_STOP_RE = re.compile(r"^(?:REFERENCES?|SELECTED REFERENCES|SYMBOLS)$", re.I)
NAME_MAX_WORDS = 6  # a first sentence this short is the unit's name
GAP_LINES = 2.5  # a gap this many line heights ends a legend entry
LEGEND_CONFIDENCE = 0.85
PROSE_CONFIDENCE = 0.75


@dataclass
class Entry:
    codes: list[str]
    text: str
    lines: list[Line] = field(default_factory=list)
    age: str | None = None
    name: str | None = None
    kind: str = "legend"  # or 'prose'


def _join(texts: list[str]) -> str:
    """Lines joined into running text; 'fossil-' + 'iferous' -> 'fossiliferous'."""
    out = ""
    for t in texts:
        t = t.strip()
        if not t:
            continue
        if re.search(r"[a-z]-$", out) and re.match(r"^[a-z]", t):
            out = out[:-1] + t
        else:
            out = f"{out} {t}" if out else t
    return re.sub(r"\s+", " ", out).strip()


# A formation's name cut short and run into its text: 'Cypresshead Fm.
# quartz sands with minor clay.'
_ABBREV_NAME_RE = re.compile(
    r"^(?P<name>(?:[A-Z][\w'-]*\s+){1,4}(?:Fm|Ls|Gp|Mbr)\.)\s+(?P<rest>[a-z].*)$", re.S
)


def split_name(text: str) -> tuple[str | None, str | None]:
    """(name, description) of a legend entry's text: a first sentence of
    at most NAME_MAX_WORDS words is the name ('Citronelle Formation. Fine
    to coarse ...'); a longer one starts the description. An entry that is
    only a name has no description."""
    parts = sentences(text)
    first = parts[0] if parts else ""
    name = first[:-1].rstrip(" .")
    # or a longer formal name: 'Tampa Member of the Arcadia Formation,
    # Hawthorn Group.'
    if first.endswith(".") and (
        len(first.split()) <= NAME_MAX_WORDS or _PROPER_NAME_RE.fullmatch(name)
    ):
        rest = " ".join(parts[1:]).strip()
        return name, rest or None
    m = _ABBREV_NAME_RE.match(text)
    if m:
        return m["name"], m["rest"]
    return None, text or None


def _age_heading(text: str) -> str | None:
    t = re.sub(r"\s+", " ", text.strip().rstrip(".:"))
    if len(t) >= 6 and t.isupper() and _AGE_HEADING_RE.match(t):
        return re.sub(r"\s*([/&-])\s*", r"\1", t).title()
    return None


def _head(text: str) -> tuple[list[str], str] | None:
    m = _HEAD_RE.match(text.strip())
    if not m:
        return None
    return [c.strip() for c in m["codes"].split("/")], m["rest"].strip()


_WORDISH_RE = re.compile(r"[A-Za-z]{3,}")


def _stray(text: str) -> bool:
    """A mark, not text: no word of three letters ('N', 'T 3', '|',
    '30°30’', a township tick or graticule label beside the legend)."""
    return not _WORDISH_RE.search(text)


def _bare_head(text: str) -> bool:
    """A head with no text after its code ('Qh/Qph—')."""
    head = _head(text)
    return head is not None and not head[1]


def parse_legend(lines: list[Line]) -> list[Entry]:
    """Entries of an EXPLANATION legend (see the module docstring)."""
    start = next(
        (i + 1 for i, ln in enumerate(lines) if _EXPLANATION_RE.match(ln.text.strip())),
        0,
    )
    hs = sorted(ln.h for ln in lines[start:] if ln.h > 0)
    lh = hs[len(hs) // 2] if hs else 0
    entries: list[Entry] = []
    current: Entry | None = None
    age = None
    prev: Line | None = None
    for ln in lines[start:]:
        t = ln.text.strip()
        if _STOP_RE.match(t):
            break
        if _stray(t) and not _head(t):
            continue
        gap = (
            ln.y0 - prev.y1 if prev is not None and ln.par[:-1] == prev.par[:-1] else 0
        )
        prev = ln
        heading = _age_heading(t)
        if heading:
            age, current = heading, None
            continue
        head = _head(t)
        if head:
            codes, rest = head
            current = Entry(codes, rest, [ln], age)
            entries.append(current)
            continue
        if current is None:
            continue
        if lh and gap > GAP_LINES * lh:
            current = None
            continue
        current.text = _join([current.text, t])
        current.lines.append(ln)
    for e in entries:
        e.text = _join([e.text])
        e.name, _ = split_name(e.text)
    return [e for e in entries if e.text or e.codes]


# Prose: 'Avon Park Formation (Tap)', 'weathered Hawthorn sediments (Thw)'.
_CITED_RE = re.compile(rf"\((?P<code>{CODE_SHAPE})\)")
_AGE_WORDS = {
    "early",
    "middle",
    "late",
    "lower",
    "upper",
    "quaternary",
    "tertiary",
    "holocene",
    "pleistocene",
    "pliocene",
    "miocene",
    "oligocene",
    "eocene",
    "paleocene",
    "recent",
    "plio-pleistocene",
}
# Words that end a name read backwards from its '(Code)'.
_NAME_STOP = {
    "the",
    "a",
    "an",
    "by",
    "of",
    "or",
    "and",
    "is",
    "are",
    "as",
    "in",
    "on",
    "to",
    "with",
    "from",
    "into",
    "include",
    "includes",
    "including",
    "unnamed",
    "overlain",
    "underlain",
    "called",
    "termed",
    "named",
}
# Words a short name leaves out: 'Ocala Limestone' is also 'the Ocala'.
_GENERIC_NAME_WORDS = {
    "formation",
    "limestone",
    "group",
    "member",
    "sand",
    "sands",
    "sediment",
    "sediments",
    "deposit",
    "deposits",
    "dune",
    "dunes",
    "beds",
    "undifferentiated",
    "quartz",
    "coastal",
    "shell",
    "shelly",
    "clayey",
}


def _paragraphs(lines: list[Line]) -> list[list[Line]]:
    """Lines split into paragraphs at an indented first line or a gap."""
    if not lines:
        return []
    x0s = sorted(round(ln.x0) for ln in lines)
    margin = Counter(x0s).most_common(1)[0][0]
    hs = sorted(ln.h for ln in lines if ln.h > 0)
    lh = hs[len(hs) // 2] if hs else 0
    paras: list[list[Line]] = []
    prev = None
    for ln in lines:
        indent = ln.x0 - margin > 1.2 * lh
        gap = prev is not None and ln.y0 - prev.y1 > 1.0 * lh
        jump = prev is not None and ln.par[:-1] != prev.par[:-1]
        if not paras or indent or gap or jump:
            paras.append([ln])
        else:
            paras[-1].append(ln)
        prev = ln
    return paras


# A proper name before a '(Code)', read whole: 'Charlton Member of the
# Coosawhatchie Formation, Hawthorn Group', 'Late Pliocene Cypresshead
# Formation'.
_CAP = r"[A-Z][A-Za-z'-]*"
_PROPER_NAME_RE = re.compile(
    rf"(?P<name>{_CAP}(?:\s+{_CAP})*\s+(?:Member|Formation|Limestone|Group|Dolostone|Sand|Sands)"
    rf"(?:\s+of\s+the\s+{_CAP}(?:\s+{_CAP})*)?(?:,\s+{_CAP}(?:\s+{_CAP})*\s+Group)?)\s*$"
)
_NAME_MAX = 7  # words


def _strip_age(words: list[str]) -> tuple[list[str], list[str]]:
    """Leading age words off a name: (name, age)."""
    age: list[str] = []
    while words and words[0].lower().strip(",") in _AGE_WORDS:
        age.append(words.pop(0).strip(","))
    return words, age


def _cited_name(before: str) -> tuple[str | None, str | None, int]:
    """(name, age, words used) read backwards from a '(Code)': 'the Upper
    Eocene Ocala Limestone' -> ('Ocala Limestone', 'Upper Eocene', 4). A
    name may join two nouns with 'and' ('beach ridges and dunes')."""
    m = _PROPER_NAME_RE.search(before)
    if m:
        words = m["name"].split()
        while words and words[0] in ("The", "A", "An"):  # a sentence's first word
            words.pop(0)
        used = len(words)
        name, age = _strip_age(words)
        if name:
            return " ".join(name), (" ".join(age) or None), used
    words = re.findall(r"[A-Za-z][A-Za-z'/-]*,?", before)
    name: list[str] = []
    for i in range(len(words) - 1, -1, -1):
        w = words[i]
        bare = w.rstrip(",").lower()
        if w.endswith(",") or len(name) >= _NAME_MAX:
            break
        if (
            bare == "and"
            and name
            and i > 0
            and words[i - 1].rstrip(",").lower() not in _NAME_STOP
        ):
            name.insert(0, w)
            continue
        if bare in _NAME_STOP:
            break
        name.insert(0, w)
    if name and name[0].lower() == "and":
        name.pop(0)
    used = len(name)
    name, age = _strip_age(name)
    if not age:
        age = [w for w in name if w.lower() in _AGE_WORDS] if len(name) > 2 else []
    return (" ".join(name) or None), (" ".join(age) or None), used


def _short_name(name: str | None) -> str | None:
    """The distinctive part of a name: 'Avon Park Formation' -> 'Avon Park';
    None when nothing is left ('dune sands')."""
    words = [w for w in (name or "").split() if w.lower() not in _GENERIC_NAME_WORDS]
    short = " ".join(words)
    return short if short and short != name and len(short) >= 4 else None


def _proper(form: str) -> bool:
    """A name with a proper noun in it ('Ocala', 'Trail Ridge'), not only
    common words ('undifferentiated sediments')."""
    return any(
        w[:1].isupper()
        and w.lower() not in _AGE_WORDS
        and w.lower() not in _GENERIC_NAME_WORDS
        for w in form.split()
    )


def mentions(
    text: str, names: dict[str, tuple[str | None, str | None]]
) -> list[tuple[int, str, bool]]:
    """(offset, code, strong) of each unit mention in ``text``: a '(Code)'
    (strong), the unit's name or its short name (strong when it has a proper
    noun). Longer names are matched first, so 'weathered Hawthorn sediments'
    is Thw's and not also Hawthorn Group's. A name two codes share goes to
    the one ``text`` cites."""
    hits = [(m.start(), m["code"], True) for m in _CITED_RE.finditer(text)]
    cited = {code for _, code, _ in hits}
    forms: dict[str, str] = {}
    for code, (name, _) in names.items():
        for form in (name, _short_name(name)):
            if form and len(form) >= 4 and (form not in forms or code in cited):
                forms[form] = code
    taken = [False] * len(text)
    for form, code in sorted(forms.items(), key=lambda f: -len(f[0])):
        for m in re.finditer(rf"\b{re.escape(form)}\b", text, re.I):
            if any(taken[m.start() : m.end()]):
                continue
            taken[m.start() : m.end()] = [True] * (m.end() - m.start())
            hits.append((m.start(), code, _proper(form)))
    return sorted(hits)


# Abbreviations a sentence doesn't end at: 'St. Johns', 'U. S.', 'T. Scott'.
_ABBREV_RE = re.compile(r"(?:\b(?:St|Mt|Ft|Co|al|ca|approx|e\.g|i\.e|P\.G)|\b[A-Z])\.$")


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z(\"“])", text)
    out: list[str] = []
    for p in parts:
        if out and _ABBREV_RE.search(out[-1]):
            out[-1] = f"{out[-1]} {p}"
        else:
            out.append(p)
    return out


def definition(sentence: str) -> str | None:
    """The code a sentence opens with, as its subject: 'Quaternary dune
    sands (Qd) are present ...', 'The Oligocene Suwannee Limestone (Ts) is
    ...'; not '... is overlain by the Ocala Limestone (To).'"""
    m = _CITED_RE.search(sentence)
    if not m or m.start() > 160:
        return None
    before = sentence[: m.start()]
    name, _, used = _cited_name(before)
    words = re.findall(r"[A-Za-z][A-Za-z'/-]*", before)
    lead = [w.lower() for w in words[: len(words) - used]]
    return m["code"] if name and all(w in ("the", "a", "an") for w in lead) else None


def parse_prose(lines: list[Line]) -> list[Entry]:
    """Unit paragraphs of a text column (see the module docstring)."""
    lines = [ln for ln in lines if not _stray(ln.text)]
    paras = []
    for p in _paragraphs(lines):
        text = _join([ln.text for ln in p])
        if _STOP_RE.match(text):
            break
        paras.append((p, text))
    # Names the text gives its codes: 'Ocala Limestone (To)'. A definition
    # sentence's name wins over a passing mention's.
    names: dict[str, tuple[str | None, str | None]] = {}
    defined: set[str] = set()
    for _, text in paras:
        for s in sentences(text):
            d = definition(s)
            for m in _CITED_RE.finditer(s):
                name, age, _ = _cited_name(s[: m.start()])
                code = m["code"]
                if code == d and code not in defined:
                    names[code], _ = (name, age), defined.add(code)
                elif code not in names or names[code][0] is None:
                    names[code] = (name, age)

    def subject(text: str) -> str | None:
        """The unit mentioned most; on a tie, the one mentioned first. None
        unless something is mentioned by code or proper name (the opening
        paragraph's 'undifferentiated sediments' is not a unit's)."""
        hits = mentions(text, names)
        if not any(strong for _, _, strong in hits):
            return None
        count = Counter(code for _, code, _ in hits)
        first: dict[str, int] = {}
        for i, code, _ in hits:
            first.setdefault(code, i)
        return min(count, key=lambda c: (-count[c], first[c]))

    by_code: dict[str, Entry] = {}

    def add(code: str, text: str, p: list[Line]) -> None:
        e = by_code.get(code)
        if e is None:
            name, age = names.get(code, (None, None))
            by_code[code] = Entry([code], text, list(p), age, name, "prose")
        else:
            e.text = f"{e.text}\n\n{text}"
            e.lines.extend(ln for ln in p if ln not in e.lines)

    for p, text in paras:
        if len(text.split()) < 8:
            continue
        # A paragraph splits at each sentence that opens with a unit's
        # '(Code)'; what comes before the first goes to its subject.
        segs: list[list] = []
        for s in sentences(text):
            d = definition(s)
            if d is not None and (not segs or segs[-1][0] != d):
                segs.append([d, [s]])
            elif segs:
                segs[-1][1].append(s)
            else:
                segs.append([None, [s]])
        for code, ss in segs:
            seg = " ".join(ss)
            code = code or subject(seg)
            if code is not None:
                add(code, seg, p)
    return list(by_code.values())


def _union(lines: list[Line]) -> list[float]:
    bbs = [ln.page_bbox for ln in lines]
    return [
        round(min(b[0] for b in bbs), 1),
        round(min(b[1] for b in bbs), 1),
        round(max(b[2] for b in bbs), 1),
        round(max(b[3] for b in bbs), 1),
    ]


# The age a code's letters stand for, by FGS convention.
_CODE_AGE = {
    "Q": ("quaternary", "pleistocene", "holocene"),
    "T": ("tertiary", "paleocene", "eocene", "oligocene", "miocene", "pliocene"),
}


def _age_for(code: str, age: str | None) -> str | None:
    """A legend heading's age, unless it contradicts the code: a heading
    OCR missed leaves Tertiary units under QUATERNARY (OFMS 29)."""
    if not age or code[:2] in ("QT", "TQ"):
        return age
    want = _CODE_AGE.get(code[:1])
    return age if want is None or any(w in age.lower() for w in want) else None


def entries_to_rows(entries: list[Entry], source: str) -> list[UnitRow]:
    rows = []
    for e in entries:
        if e.kind == "legend":
            name, descr = split_name(e.text)
            conf = LEGEND_CONFIDENCE
        else:
            name, descr = e.name, e.text
            conf = PROSE_CONFIDENCE
        for raw in e.codes:
            if not _CODE_RE.match(raw):
                continue
            raw = correct_code(raw)
            r = UnitRow(
                unit_code_raw=raw,
                unit_code_norm=normalize_code(raw),
                name=name,
                age_text=_age_for(raw, e.age),
                description=descr,
                page=e.lines[0].page if e.lines else 1,
                bbox=_union(e.lines) if e.lines else [],
                extraction_confidence=conf,
                match_method=f"fgs_{e.kind}",
                verified=False,
                description_source=source,
            )
            r.rotation = e.lines[0].rotation if e.lines else 0  # type: ignore[attr-defined]
            rows.append(r)
    return rows


def extract_sheet(
    path: Path, pages: list[int] | None = None
) -> tuple[list[UnitRow], dict]:
    """Rows and a report for the county map at ``path`` (1-based ``pages``,
    default all). Each block is read as a legend, and as a text column when
    it gives no legend entry."""
    blocks: list[list[Line]] = []
    tried = []
    source = "pdf_ocr"
    with pymupdf.open(path) as doc:
        for pno in pages or range(1, len(doc) + 1):
            b, source, t = read_page(doc[pno - 1], pno)
            blocks.extend(b)
            tried.extend(t)
    rows = units_from_blocks(blocks, source)
    report = {
        "units": len(rows),
        "with_description": sum(1 for r in rows if r.description),
        "codes": sorted(r.unit_code_raw for r in rows),
        "layout": sorted({r.match_method for r in rows}),
        "description_source": source,
        "blocks": tried,
    }
    return rows, report


def units_from_blocks(blocks: list[list[Line]], source: str) -> list[UnitRow]:
    """One row per code from a sheet's text blocks: each block read as a
    legend, or as a text column when it gives no legend entry; a code met
    twice keeps its longest description."""
    rows: list[UnitRow] = []
    for lines in blocks:
        entries = parse_legend(lines)
        if not any(_CODE_RE.match(c) for e in entries for c in e.codes):
            entries = parse_prose(lines)
        rows.extend(entries_to_rows(entries, source))
    best: dict[str, UnitRow] = {}
    for r in rows:
        o = best.get(r.unit_code_norm)
        if o is None or (bool(r.description), len(r.description or "")) > (
            bool(o.description),
            len(o.description or ""),
        ):
            best[r.unit_code_norm] = r
    return list(best.values())


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

DATASETS_SQL = """
    SELECT d.id::text AS dataset_id, d.series, fr.id::text AS filereference_id,
           fr.url, fr.storage_key
      FROM dataset d
      JOIN dataset_file df ON df.dataset_id = d.id
      JOIN filereference fr ON fr.id = df.filereference_id
     WHERE d.publisher = :pub AND d.series LIKE :series
       AND fr.status = 'downloaded' AND fr.storage_key IS NOT NULL
       AND fr.url ~* '/OFMS[0-9]+\\.pdf$'
       AND (CAST(:ids AS TEXT[]) IS NULL OR d.id::text = ANY(CAST(:ids AS TEXT[])))
     ORDER BY d.series
"""

_SHEET_RE = re.compile(r"/(?P<sheet>\d+)\s*$")


def sheet_pages(series: str | None) -> list[int] | None:
    """The page of a record's sheet: 'Open-File Map Series 66/02' -> [2];
    None (every page) for a one-sheet record."""
    m = _SHEET_RE.search(series or "")
    return [int(m["sheet"])] if m else None


def write_rows(
    conn, dataset_id: str, filereference_id: str, rows: list[UnitRow]
) -> dict:
    """Replace the dataset's rows from this extractor and the generic one
    (untagged PDF rows) with ``rows``."""
    from sqlalchemy import text

    res = conn.execute(
        text("""
        DELETE FROM map_unit
         WHERE dataset_id = :id AND description_source = ANY(:srcs)
           AND coalesce(source_locator->>'extractor', :ex) = :ex
    """),
        {"id": dataset_id, "srcs": list(PDF_SOURCES), "ex": EXTRACTOR},
    )
    for r in rows:
        upsert_map_unit(
            conn,
            dataset_id,
            raw=r.unit_code_raw,
            norm=r.unit_code_norm,
            name=r.name,
            age=r.age_text,
            description=r.description,
            source=r.description_source,
            filereference_id=filereference_id,
            locator={
                "extractor": EXTRACTOR,
                "filereference_id": filereference_id,
                "page": r.page,
                "bbox": r.bbox,
                "rotation": getattr(r, "rotation", 0),
                "match_method": r.match_method,
                "verified": r.verified,
            },
            confidence=r.extraction_confidence,
        )
    return {"deleted": res.rowcount, "written": len(rows)}


def _row_json(r: UnitRow) -> dict:
    d = asdict(r)
    d["rotation"] = getattr(r, "rotation", 0)
    return d


def run(
    dataset_ids: list[str] | None,
    *,
    dry_run: bool,
    review_csv: Path,
    run_log: Path | None,
    pdf_dir: Path | None = None,
) -> list[dict]:
    from sqlalchemy import text

    engine, s3, bucket = connect.engine_s3_bucket()

    def fetch(ref: dict, tmp: str) -> Path:
        # A local copy of the public file (its URL's name) saves S3 egress.
        if pdf_dir is not None:
            local = pdf_dir / ref["url"].rsplit("/", 1)[-1]
            if local.is_file():
                return local
        return s3_cache.download_file(
            s3, bucket, ref["storage_key"], Path(tmp) / "sheet.pdf"
        )

    require_tesseract()
    with engine.connect() as conn:
        refs = [
            dict(r)
            for r in conn.execute(
                text(DATASETS_SQL),
                {"pub": PUBLISHER, "series": f"{SERIES_PREFIX} %", "ids": dataset_ids},
            ).mappings()
        ]
    log.info("%d FGS county map datasets", len(refs))
    reports = []
    for ref in refs:
        did = ref["dataset_id"]
        rep = {"dataset_id": did, "series": ref["series"], "url": ref["url"]}
        with tempfile.TemporaryDirectory(prefix="fgs_county_") as tmp:
            try:
                rows, report = extract_sheet(
                    fetch(ref, tmp), sheet_pages(ref["series"])
                )
            except Exception as e:  # one bad sheet must not stop the rest
                log.warning("%s (%s): %s", did, ref["series"], e)
                rep.update(status="error", error=str(e)[:300])
                rows, report = [], {}
        rep.update(report)
        rep.setdefault("status", "done" if rows else "no_units")
        if not dry_run and rows:
            with engine.begin() as conn:
                rep.update(write_rows(conn, did, ref["filereference_id"], rows))
            rep["queued_for_review"] = write_review_queue(
                rows,
                review_csv,
                context={
                    "dataset_id": did,
                    "filereference_id": ref["filereference_id"],
                    "member": "",
                },
            )
        if dry_run:
            rep["rows"] = [_row_json(r) for r in rows]
        log.info(
            "%s: %s units, %s described (%s)",
            ref["series"],
            rep.get("units"),
            rep.get("with_description"),
            ", ".join(rep.get("codes", [])),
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
    ap.add_argument("path", nargs="?", help="local county map PDF")
    ap.add_argument(
        "--page", type=int, action="append", help="1-based page (repeatable)"
    )
    ap.add_argument(
        "--dump", action="store_true", help="local: print the OCR lines per block"
    )
    ap.add_argument(
        "--dataset-id",
        action="extend",
        nargs="+",
        metavar="UUID",
        help="process these datasets (repeatable)",
    )
    ap.add_argument(
        "--all", action="store_true", help="every FGS Open-File Map Series dataset"
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="report rows instead of writing"
    )
    ap.add_argument("--review-csv", type=Path, default=DEFAULT_REVIEW_CSV)
    ap.add_argument(
        "--run-log", type=Path, help="append one JSON line per dataset here"
    )
    ap.add_argument("--out", help="write the JSON report here")
    ap.add_argument(
        "--pdf-dir",
        type=Path,
        help="read a sheet from here (by its URL's file name) when present, not S3",
    )
    args = ap.parse_args(argv)
    if args.path and args.dump:
        with pymupdf.open(args.path) as doc:
            for pno in args.page or range(1, len(doc) + 1):
                blocks, source, tried = read_page(doc[pno - 1], pno)
                print(json.dumps({"page": pno, "source": source, "blocks": tried}))
                for lines in blocks:
                    print("----")
                    for ln in lines:
                        print(
                            f"{ln.x0:7.1f} {ln.y0:7.1f} {ln.h:5.1f} {ln.par} {ln.text}"
                        )
        return 0
    if args.path:
        rows, report = extract_sheet(Path(args.path), args.page)
        payload = {"report": report, "units": [_row_json(r) for r in rows]}
    elif args.all or args.dataset_id:
        payload = run(
            None if args.all else args.dataset_id,
            dry_run=args.dry_run,
            review_csv=args.review_csv,
            run_log=args.run_log,
            pdf_dir=args.pdf_dir,
        )
    else:
        ap.error("give a path, --dataset-id or --all")
    text_ = json.dumps(payload, indent=2, default=str)
    if args.out:
        Path(args.out).write_text(text_)
    else:
        print(text_)
    return 0


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        sys.exit(main())
