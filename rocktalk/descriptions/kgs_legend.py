"""Unit lists and descriptions from Kansas Geological Survey map legends (#32, #6).

KGS publishes its maps as one-sheet PDFs: the 2023 preliminary quadrangle
Open-File Reports, the M-series county and state maps, and the plates of the
1940s-60s county ground-water bulletins (scans). The generic extractor
(`extract_pdf_dmu.py`) reads none of these legends, so this module reads them
by layout. The legend region of each sheet is listed in `LEGENDS` (located by
hand; see docs/sources/kansas_gs.md); the OFR quadrangle template is found by
its "GEOLOGIC UNITS" heading. Inside a region, units are read in one of three
layouts:

- ``stack``:  a code box, the unit name under it, then the description
              (M-127, most bulletin plates);
- ``beside``: a code box with the name, or ``Name—description``, to its
              right (OFR quadrangles, M-126, M-118);
- ``table``:  a stratigraphic column: the code in one column and the
              formation / member names on the same row (M-102). Names only;
- ``names``:  a stratigraphic column whose code boxes OCR can't read: each
              feature unit's name is looked up in it (Franklin and Miami
              plates). Names only.

Words come from the PDF text layer, or for scans from Tesseract run on the
region alone. Spans in KGS's GeoAgeKGS font map ``¨`` to the Pennsylvanian
prefix ``IP``.

When the dataset has ingested features (the DASC historical county geology
shapefiles for the bulletins), their codes and names check the legend: a
code that OCR misread is resolved by the unit name. Otherwise codes are kept
unverified.

Rows go to ``map_unit`` with ``description_source`` ``pdf_text`` or
``pdf_ocr`` and a ``source_locator`` of file, page and bbox (PDF points).
Several KGS legends print only a code and a name (the OFR quadrangles,
stratigraphic columns); those rows have no description.

Usage::

    # Every KGS dataset (dry run: print what would be written)
    uv run python rocktalk/descriptions/kgs_legend.py --all --dry-run
    uv run python rocktalk/descriptions/kgs_legend.py --all
    uv run python rocktalk/descriptions/kgs_legend.py --dataset-id <uuid>

    # A local file: the region spec is looked up by file name
    uv run python rocktalk/descriptions/kgs_legend.py path/to/plate1.pdf --key Scott/gifs/plate1.pdf
"""

from __future__ import annotations

import argparse
import csv
import difflib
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

import pymupdf

if __package__ in (
    None,
    "",
):  # run as rocktalk/descriptions/kgs_legend.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import s3_cache
from descriptions.extract_pdf_dmu import (
    AGE_RE as _DMU_AGE_RE,
    DEFAULT_REVIEW_CSV,
    CodeSet,
    UnitRow,
    _codes_from_dataset,
    write_map_units,
    write_review_queue,
)
from units.unit_codes import normalize_unit_code

log = logging.getLogger("kgs_legend")

# Age-symbol glyphs in KGS's code fonts: GeoAgeKGS draws ``¨`` and
# ACannotation draws ``Ä`` as the Pennsylvanian symbol (M-126 ``¨ls`` and
# M-118 ``Äcg`` are IPls and IPcg).
FONT_GLYPHS = {"geoage": {"¨": "IP"}, "acannotation": {"Ä": "IP"}}
GEOAGE_FONT_RE = re.compile(r"geoage|acannotation", re.I)
# Map symbols and lithology patterns drawn with text fonts.
SYMBOL_FONT_RE = re.compile(r"lithology|esri|hwysign|marker|roadgeek|acfont", re.I)


def _glyphs(font: str) -> dict[str, str]:
    f = font.lower()
    return next((m for k, m in FONT_GLYPHS.items() if k in f), {})


# Ages, plus the eras and regional stages KGS legends use as headings.
AGE_RE = re.compile(
    _DMU_AGE_RE.pattern[:-3] + r"|CENOZOIC|MESOZOIC|PALEOZOIC|RECENT|KANSAN|NEBRASKAN|"
    r"LEONARDIAN|WOLFCAMPIAN|GUADALUPIAN|VIRGILIAN|MISSOURIAN|DESMOINESIAN|"
    r"GULFIAN|COMANCHEAN|CARBONIFEROUS)\b",
    re.I,
)

_TEXT_FLAGS = (
    pymupdf.TEXT_PRESERVE_LIGATURES
    | pymupdf.TEXT_PRESERVE_WHITESPACE
    | pymupdf.TEXT_MEDIABOX_CLIP
)


# --------------------------------------------------------------------------
# Legend regions
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Region:
    """One legend block on a sheet. ``clip`` is in page fractions."""

    layout: str  # stack | beside | table | names
    clip: tuple[float, float, float, float]
    page: int = 1  # 1-based
    ocr: bool = False
    threshold: int = 110  # OCR binarisation (0-255)
    # table layout: x ranges (page fractions) of the code column and of the
    # name columns, most specific first (member before formation).
    code_col: tuple[float, float] | None = None
    name_cols: tuple[tuple[float, float], ...] = ()
    confidence: float | None = None  # cap on extraction_confidence
    lead_code: bool = False  # "Ql Loess" on one line: split the code off


# Keyed by the end of the file's URL path. The bulletin entries are the
# geologic-map plate; the other plates are water-table maps and sections.
LEGENDS: dict[str, tuple[Region, ...]] = {
    # M-127 Lincoln County (2024): box, bold name, paragraph, top to bottom
    # in the right-hand column (the age brackets either side are left out).
    "County/klm/lc/KsGS_M-127_LincolnCo_150dpi.pdf": (
        Region("stack", (0.874, 0.03, 0.966, 0.577)),
    ),
    # M-126 Miami County (2022): two DMU text columns with the boxes on
    # their left, and the stratigraphic column (map symbol | ... | member |
    # formation) left of them.
    "County/klm/M-126-Miami_2022.pdf": (
        Region("beside", (0.745, 0.07, 0.865, 0.99)),
        Region("beside", (0.866, 0.07, 1.0, 0.99)),
        Region(
            "table",
            (0.62, 0.07, 0.71, 0.90),
            code_col=(0.625, 0.64),
            name_cols=((0.668, 0.686), (0.686, 0.703)),
        ),
    ),
    # M-102 Osborne County (2006): stratigraphic column only, codes in the
    # right-hand cells; member, then formation names.
    "County/nop/M102_OsborneGeology_2006.pdf": (
        Region(
            "table",
            (0.88, 0.045, 0.98, 0.358),
            code_col=(0.962, 0.978),
            name_cols=((0.912, 0.935), (0.89, 0.912)),
        ),
    ),
    # M-118 Surficial Geology of Kansas (2008): era columns of "code name"
    # rows, names only. Formation lists are split between codes at the
    # midpoint, which the Permian column doesn't follow: review queue.
    "gifs/M118_StatewideGeology_2008_300dpi.pdf": (
        Region("beside", (0.850, 0.07, 0.90, 0.52), lead_code=True, confidence=0.6),
        Region("beside", (0.850, 0.57, 0.90, 0.95), lead_code=True, confidence=0.6),
        Region("beside", (0.930, 0.07, 0.975, 0.52), lead_code=True, confidence=0.6),
    ),
    # Bulletin plates (scans, OCR). Geologic map legends: a code box, the
    # name under it, then a short description.
    "Scott/gifs/plate1.pdf": (Region("stack", (0.765, 0.11, 0.905, 0.63), ocr=True),),
    "Meade/gifs/plate1.pdf": (Region("stack", (0.815, 0.075, 0.945, 0.715), ocr=True),),
    "Seward/gifs/plate1.pdf": (Region("stack", (0.79, 0.13, 0.935, 0.60), ocr=True),),
    "Grant/gifs/plate1.pdf": (Region("stack", (0.62, 0.66, 0.76, 0.86), ocr=True),),
    "Lane/gifs/lane_plate1.pdf": (Region("stack", (0.82, 0.13, 0.95, 0.56), ocr=True),),
    "Sherman/gifs/sherman_plate1.pdf": (
        Region("stack", (0.86, 0.13, 0.958, 0.40), ocr=True),
    ),
    "Reno/gifs/plate1.pdf": (Region("stack", (0.86, 0.17, 0.952, 0.77), ocr=True),),
    "Sumner/gifs/plate1.pdf": (Region("stack", (0.872, 0.10, 0.95, 0.62), ocr=True),),
    "Thomas/gifs/plate1.pdf": (Region("stack", (0.845, 0.17, 0.93, 0.54), ocr=True),),
    # Barton and Stafford: name and description blocks left of the code
    # boxes (patterned, unreadable); units are matched by name.
    "Barton/gifs/plate1.pdf": (Region("stack", (0.054, 0.53, 0.199, 0.765), ocr=True),),
    # Franklin and Miami: stratigraphic columns whose code boxes OCR can't
    # read. Each feature unit's name is looked up in the formation and
    # member columns instead (names only).
    "Franklin/gifs/franklin_plate1.pdf": (
        Region("names", (0.835, 0.08, 0.94, 0.83), ocr=True, confidence=0.6),
    ),
    "Miami/gifs/plate1.pdf": (
        Region("names", (0.855, 0.15, 0.92, 0.83), ocr=True, confidence=0.6),
    ),
}

# OFR 2023 quadrangle sheets: units between the "GEOLOGIC UNITS" heading and
# the next heading in the right-hand column.
OFR_QUAD_RE = re.compile(r"/Publications/OFR/\d{4}/KsGS_OFR_\d{4}-\d+_\w+\.pdf$", re.I)
OFR_STOP_RE = re.compile(r"^(EXPLANATION|SOURCES|CORRELATION OF MAP UNITS)$")


def regions_for(url: str) -> tuple[Region, ...] | None:
    """The legend regions for a file URL (or a path ending like one)."""
    path = url.split("?", 1)[0]
    for key, regs in LEGENDS.items():
        if path.endswith(key):
            return regs
    if OFR_QUAD_RE.search(path):
        return (Region("beside", (0.80, 0.0, 1.0, 1.0)),)
    return None


# --------------------------------------------------------------------------
# Lines: text layer or OCR
# --------------------------------------------------------------------------


@dataclass
class Line:
    text: str
    bbox: tuple[float, float, float, float]  # PDF points
    bold: bool = False
    size: float = 0.0
    code_font: bool = False  # GeoAge font
    font: str = ""
    head: bool = False  # starts with a bold "Name—"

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


def _clip_rect(page: pymupdf.Page, clip) -> pymupdf.Rect:
    r = page.rect
    return pymupdf.Rect(
        r.x0 + clip[0] * r.width,
        r.y0 + clip[1] * r.height,
        r.x0 + clip[2] * r.width,
        r.y0 + clip[3] * r.height,
    )


def _is_bold(span) -> bool:
    return "Bold" in span["font"] or bool(span["flags"] & 16)


# A paragraph head: a bold run ending in a dash ("Loess—Deposits of ...").
_HEAD_DASH = ("—", "⎯", "―")


def text_lines(page: pymupdf.Page, rect: pymupdf.Rect) -> list[Line]:
    """Lines of the text layer inside ``rect``. Rotated lines are dropped."""
    raw = []
    for b in page.get_text("rawdict", clip=rect, flags=_TEXT_FLAGS)["blocks"]:
        for ln in b.get("lines", []):
            if abs(ln["dir"][1]) > 0.1:  # vertical age-bracket labels
                continue
            spans = [
                s
                for s in ln["spans"]
                if s["chars"] and not SYMBOL_FONT_RE.search(s["font"])
            ]
            if spans:
                raw.append((ln, spans))
    advances = _tight_advances(spans for _, spans in raw)
    # One line set without real spaces means the region is drawn glyph by
    # glyph (justified ArcGIS text); its space glyphs are unreliable too.
    respace = any(
        _needs_respace("".join(c["c"] for s in spans for c in s["chars"]))
        for _, spans in raw
    )
    out = []
    for ln, spans in raw:
        texts, code_font = [], False
        for s in spans:
            t = "".join(c["c"] for c in s["chars"])
            if GEOAGE_FONT_RE.search(s["font"]):
                g = _glyphs(s["font"])
                t = "".join(g.get(ch, ch) for ch in t)
                code_font = code_font or bool(t.strip())
            texts.append(t)
        text = re.sub(r"\s+", " ", "".join(texts)).strip()
        if not re.search(r"[A-Za-z0-9]", text):
            continue
        if respace:
            text = _respace(spans, advances)
        inked = [s for s, t in zip(spans, texts) if t.strip()]
        first = inked[0] if inked else spans[0]
        # leading bold run, then the next character
        lead, after = "", ""
        for s, t in zip(spans, texts):
            if not t.strip():
                continue
            if _is_bold(s) and not after:
                lead += t
            else:
                after = after or t.lstrip()[:1]
        lead = lead.strip()
        head = (
            bool(lead)
            and len(lead) > 2
            and (lead.endswith(_HEAD_DASH) or after in _HEAD_DASH)
        )
        out.append(
            Line(
                text,
                tuple(ln["bbox"]),
                bold=_is_bold(first),
                size=round(first["size"], 1),
                code_font=code_font,
                font=first["font"],
                head=head,
            )
        )
    return _merge_baselines(out)


def _needs_respace(text: str) -> bool:
    """Justified KGS text often has no space glyphs at all
    ("consistsofclay,silt"); long lines with almost no spaces are rebuilt."""
    return len(text) >= 40 and text.count(" ") < len(text) / 14


def _tight_advances(span_groups) -> dict:
    """Smallest step from each (font, size, char) to the next glyph, space
    glyphs skipped: the glyph's advance without a word space.

    Some KGS sheets carry a wrong width table (PyMuPDF then gives ``h`` the
    width of ``t`` and invents spaces), so neither glyph boxes nor space
    glyphs are used."""
    adv: dict = {}
    for spans in span_groups:
        chars = [
            (s["font"], round(s["size"], 1), c)
            for s in spans
            for c in s["chars"]
            if c["c"] != " "
        ]
        for (f, z, a), (_, _, b) in zip(chars, chars[1:]):
            d = b["origin"][0] - a["origin"][0]
            if d > 0:
                k = (f, z, a["c"])
                adv[k] = min(adv.get(k, d), d)
    return adv


def _fallback_advance(ch: str, size: float) -> float:
    """Typical Times advance for a glyph never seen mid-word."""
    if ch in ",.;:'’":
        return 0.25 * size
    if ch in ")]}!|":
        return 0.33 * size
    return 0.5 * size


def _respace(spans, advances) -> str:
    """Rebuild a line's spacing from glyph positions: a space where the step
    to the next glyph exceeds the glyph's tight advance by 0.18 em."""
    chars = [
        (s["font"], round(s["size"], 1), c)
        for s in spans
        for c in s["chars"]
        if c["c"] != " "
    ]
    out = []
    for i, (f, z, c) in enumerate(chars):
        ch = c["c"]
        if GEOAGE_FONT_RE.search(f):
            ch = _glyphs(f).get(ch, ch)
        out.append(ch)
        if i + 1 < len(chars):
            step = chars[i + 1][2]["origin"][0] - c["origin"][0]
            tight = advances.get((f, z, c["c"])) or _fallback_advance(c["c"], z)
            gap = step - tight
            if gap > 0.18 * z or (ch in ",;" and gap > 0.08 * z):
                out.append(" ")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _merge_baselines(lines: list[Line]) -> list[Line]:
    """Join pieces of one printed line (PyMuPDF splits at font changes, e.g.
    the subscript of ``Qal1``)."""
    lines = sorted(lines, key=lambda ln: (round(ln.cy), ln.x0))
    out: list[Line] = []
    for ln in lines:
        prev = out[-1] if out else None
        h = max(prev.h, ln.h) if prev else 0
        # Subscripts ("Qal" + "1") and small caps touch; a box label and the
        # name beside it are in different fonts and further apart.
        reach = (
            1.0 * h
            if prev and (prev.font, prev.size) == (ln.font, ln.size)
            else 0.3 * h
        )
        if (
            prev
            and abs(prev.cy - ln.cy) < 0.45 * h
            and -0.5 * h <= ln.x0 - prev.x1 < reach
        ):
            gap = "" if ln.x0 - prev.x1 < 0.15 * prev.h else " "
            out[-1] = Line(
                prev.text + gap + ln.text,
                (prev.x0, min(prev.y0, ln.y0), ln.x1, max(prev.y1, ln.y1)),
                bold=prev.bold,
                size=prev.size,
                code_font=prev.code_font or ln.code_font,
                font=prev.font,
                head=prev.head,
            )
        else:
            out.append(ln)
    return sorted(out, key=lambda ln: (ln.y0, ln.x0))


def ocr_lines(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    threshold: int = 110,
    dpi: float | None = None,
) -> list[Line]:
    """Tesseract lines for ``rect``, rendered at the scan's resolution and
    binarised so codes printed on grey or patterned boxes are read."""
    exe = shutil.which("tesseract")
    if exe is None:
        raise RuntimeError("tesseract is not installed (apt install tesseract-ocr)")
    if dpi is None:
        imgs = page.get_images(full=True)
        native = imgs[0][2] / page.rect.width * 72 if imgs else 300.0
        # Tesseract misreads the small legend type of 150-200 dpi scans;
        # upsampling twice helps.
        dpi = min(600.0, native * 2 if native < 280 else native)
    zoom = dpi / 72
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(zoom, zoom), clip=rect, colorspace=pymupdf.csGRAY
    )
    samples = bytes(0 if v < threshold else 255 for v in pix.samples)
    binary = pymupdf.Pixmap(pymupdf.csGRAY, pix.width, pix.height, samples, False)
    with tempfile.TemporaryDirectory(prefix="kgs_ocr_") as tmp:
        png = Path(tmp) / "region.png"
        binary.save(png)
        res = subprocess.run(
            [exe, str(png), "-", "--psm", "4", "tsv"],
            capture_output=True,
            text=True,
            check=True,
        )
    return parse_tsv(res.stdout, origin=(rect.x0, rect.y0), scale=zoom)


def parse_tsv(tsv: str, *, origin=(0.0, 0.0), scale: float = 1.0) -> list[Line]:
    """Group Tesseract TSV words into lines (PDF points)."""
    groups: dict[tuple, list[dict]] = {}
    for row in csv.DictReader(tsv.splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row.get("level") != "5" or not (row.get("text") or "").strip():
            continue
        if float(row.get("conf") or -1) < 10:
            continue
        key = (row["block_num"], row["par_num"], row["line_num"])
        groups.setdefault(key, []).append(row)
    out = []
    ox, oy = origin
    for words in groups.values():
        x0 = min(int(w["left"]) for w in words)
        y0 = min(int(w["top"]) for w in words)
        x1 = max(int(w["left"]) + int(w["width"]) for w in words)
        y1 = max(int(w["top"]) + int(w["height"]) for w in words)
        text = " ".join(w["text"] for w in sorted(words, key=lambda w: int(w["left"])))
        out.append(
            Line(
                text,
                (ox + x0 / scale, oy + y0 / scale, ox + x1 / scale, oy + y1 / scale),
            )
        )
    return sorted(out, key=lambda ln: (ln.y0, ln.x0))


# --------------------------------------------------------------------------
# Codes
# --------------------------------------------------------------------------

# First letters of Kansas age prefixes: Quaternary, Tertiary, Neogene,
# Cretaceous, Jurassic, Triassic, Permian, Pennsylvanian (IP), Mississippian...
_AGE_INITIALS = set("QTNKJPIMDSOC")
_CODE_TOKEN_RE = re.compile(r"^[A-Z][A-Za-z0-9]{0,8}$")
# OCR noise around a code printed in a box: "Qds-.", "|Qal|", "Ql)".
_OCR_TRIM_RE = re.compile(r"^[\W_]+|[\W_]+$")
_OCR_PREFIX = {"lP": "IP", "1P": "IP", "|P": "IP", "IIP": "IP", "]P": "IP"}


def _code_text(line: Line, ocr: bool) -> str:
    t = line.text.strip()
    if ocr:
        t = _OCR_TRIM_RE.sub("", t.replace(" ", ""))
        for bad, good in _OCR_PREFIX.items():
            if t.startswith(bad):
                t = good + t[len(bad) :]
    return t


def _code_shaped(t: str) -> bool:
    """Looks like a Kansas unit code: an age initial, no spaces, not an age
    or era word, not a long all-caps heading."""
    return (
        bool(_CODE_TOKEN_RE.match(t))
        and t[0] in _AGE_INITIALS
        and not AGE_RE.fullmatch(t)
        and not (t.isupper() and len(t) >= 5)
    )


def code_token(line: Line, codes: CodeSet | None, *, ocr: bool) -> str | None:
    """The unit code if ``line`` is a bare code label, else None."""
    t = _code_text(line, ocr)
    if not t or " " in t:
        return None
    if codes is not None:
        norm = normalize_unit_code(t)
        if norm and codes.resolve(norm, None)[0]:
            return t
        if ocr:
            fixed = _ocr_variant(t, codes)
            if fixed:
                return fixed
    if not _code_shaped(t):
        return None
    if line.code_font:
        return t
    # A code has an inner capital or digit (QptNal, Qal1) or a short
    # lower-case tail (Qal, Kgh); "Loess" and "Terrace" don't.
    tail = t[2:] if t.startswith("IP") else t[1:]
    if re.search(r"[A-Z0-9]", tail) or len(tail) <= 3:
        return t
    return None


def find_anchors(
    lines: list[Line], codes: CodeSet | None, *, ocr: bool
) -> list[tuple[int, str]]:
    """(index, code) of the bare code labels in ``lines``.

    Text layer: once some labels are found, any code-shaped line in the same
    font and size is a label too, so ``Pbsbec`` counts beside ``Pb``."""
    hits = {i: c for i, ln in enumerate(lines) if (c := code_token(ln, codes, ocr=ocr))}
    if not ocr and hits:
        styles = {(lines[i].font, lines[i].size) for i in hits}
        for i, ln in enumerate(lines):
            t = _code_text(ln, ocr)
            if i not in hits and (ln.font, ln.size) in styles and _code_shaped(t):
                hits[i] = t
    return sorted(hits.items())


# Characters Tesseract confuses in short codes.
_CONFUSIONS = [
    ("I", "l"),
    ("l", "I"),
    ("1", "l"),
    ("l", "1"),
    ("0", "o"),
    ("o", "0"),
    ("O", "o"),
    ("c", "e"),
    ("e", "c"),
    ("rn", "m"),
    ("S", "s"),
    ("s", "S"),
]


def _ocr_variant(t: str, codes: CodeSet) -> str | None:
    """A known code one OCR confusion away from ``t``, if exactly one."""
    hits = set()
    for a, b in _CONFUSIONS:
        start = 0
        while (i := t.find(a, start)) != -1:
            cand = t[:i] + b + t[i + len(a) :]
            norm = normalize_unit_code(cand)
            if norm and norm in codes.by_norm:
                hits.add(norm)
            start = i + 1
    folded = codes.by_fold.get(t.casefold(), [])
    hits.update(folded)
    return next(iter(hits)) if len(hits) == 1 else None


# --------------------------------------------------------------------------
# Layouts
# --------------------------------------------------------------------------


@dataclass
class Entry:
    code: str | None
    name: str | None
    description: str | None
    bbox: tuple[float, float, float, float]
    age: str | None = None
    lines: list[Line] = field(default_factory=list, repr=False)


_SEP_RE = re.compile(r"\s*(?:—|–|⎯|―|--)\s*|\s+-\s+|:\s+")


def _join(lines: list[Line]) -> str:
    """Paragraph text with end-of-line hyphenation undone."""
    text = ""
    for ln in lines:
        t = ln.text.strip()
        if text.endswith("-") and t[:1].islower():
            text = text[:-1] + t
        else:
            text = f"{text} {t}" if text else t
    return re.sub(r"\s+", " ", text).strip()


def _union(lines: list[Line]) -> tuple[float, float, float, float]:
    return (
        min(ln.x0 for ln in lines),
        min(ln.y0 for ln in lines),
        max(ln.x1 for ln in lines),
        max(ln.y1 for ln in lines),
    )


_GROUP_RE = re.compile(r"^[A-Z][\w ]*\b(Group|Subgroup)$")


def _is_heading_block(para: list[Line]) -> bool:
    """Age headings, possibly with a group line ("Permian System /
    Leonardian Series / Sumner Group")."""
    return any(_is_age_heading(ln) for ln in para) and all(
        _is_age_heading(ln) or _GROUP_RE.match(ln.text) for ln in para
    )


def _heading_age(para: list[Line]) -> str:
    return _join([ln for ln in para if _is_age_heading(ln)])


def _is_age_heading(line: Line) -> bool:
    t = re.sub(
        r"\b(systems?|series|subsystems?|era|period)\b", "", line.text, flags=re.I
    )
    t = re.sub(r"[^A-Za-z ]", " ", t).strip()
    return bool(t) and all(
        AGE_RE.fullmatch(w)
        or w.lower() in {"and", "to", "upper", "lower", "middle", "late", "early"}
        for w in t.split()
    )


def parse_stack(lines: list[Line], codes: CodeSet | None, *, ocr: bool) -> list[Entry]:
    """Code box, then the name line(s), then the description, top to bottom."""
    lines = sorted(lines, key=lambda ln: (ln.y0, ln.x0))
    if ocr:
        return _parse_stack_blocks(lines, codes)
    anchors = find_anchors(lines, codes, ocr=ocr)
    entries = []
    age = None
    anchor_rows = {i for i, _ in anchors}
    bounds = [i for i, _ in anchors] + [len(lines)]
    for (i, code), end in zip(anchors, bounds[1:]):
        body = [lines[j] for j in range(i + 1, end) if j not in anchor_rows]
        heads = [ln for ln in body if _is_age_heading(ln)]
        body = [ln for ln in body if ln not in heads]
        if not body:
            entries.append(Entry(code, None, None, lines[i].bbox, age, [lines[i]]))
            continue
        name_lines, desc_lines = _split_name(body, ocr=ocr)
        entries.append(
            Entry(
                code,
                _join(name_lines) or None,
                _join(desc_lines) or None,
                _union([lines[i]] + body),
                age,
                [lines[i]] + body,
            )
        )
        if heads:
            age = _join(heads[-1:])
    return entries


def _blocks(lines: list[Line]) -> list[list[Line]]:
    """Runs of lines separated by more than a line's height of white space."""
    if not lines:
        return []
    lh = statistics.median(ln.h for ln in lines)
    out = [[lines[0]]]
    for ln in lines[1:]:
        if ln.y0 - out[-1][-1].y1 > 1.1 * lh:
            out.append([ln])
        else:
            out[-1].append(ln)
    return out


def _ocr_noise(line: Line) -> bool:
    """Fragments of box patterns and linework read as text ("“ li", "4",
    "SSARRRSS", "Ka fs")."""
    t = line.text
    if len(re.findall(r"[A-Za-z]", t)) < 3:
        return True
    if t.isupper() and not _is_age_heading(line):
        return True
    return not re.search(r"[A-Za-z]{4,}", t)


_MEMBER_RE = re.compile(r"\bmember\b", re.I)
_LEAD_JUNK_RE = re.compile(r"^(?:\S*\d\S*|\S)\s+(?=[A-Z])")


def _parse_stack_blocks(lines: list[Line], codes: CodeSet | None) -> list[Entry]:
    """Scanned stack legends. Codes printed on dark or patterned boxes are
    often unreadable, so units are found by layout instead: every text block
    after a gap (the box) is one unit, and its code is the box label just
    above it when OCR read one (else it's resolved by name later)."""
    entries = []
    anchor = None
    age = None
    for blk in _blocks(lines):
        code = _ocr_label(blk[0], codes) if len(blk) == 1 else None
        if code:
            anchor = (blk[0], code)
            continue
        blk = [ln for ln in blk if not _ocr_noise(ln) or _ocr_label(ln, codes)]
        if not blk:
            continue
        if all(_is_age_heading(ln) for ln in blk):
            age = _join(blk)
            continue
        # Box labels OCR'd with the name ("Qds-. Dune sand" on one block).
        lead = _ocr_label(blk[0], codes)
        if lead and len(blk) > 1:
            anchor, blk = (blk[0], lead), blk[1:]
        # Pattern fragments above the name ("ANNA", "Ka fs") are dropped.
        while len(blk) > 1 and _ocr_noise(blk[0]):
            blk = blk[1:]
        name_lines, desc_lines = _split_name(blk, ocr=True)
        name = _LEAD_JUNK_RE.sub("", _join(name_lines))
        # "Niobrara formation" / "Smoky Hill chalk member": the member is the unit.
        if (
            desc_lines
            and _MEMBER_RE.search(desc_lines[0].text)
            and len(desc_lines[0].text) < 45
        ):
            name = f"{name}, {_LEAD_JUNK_RE.sub('', desc_lines[0].text.strip())}"
            desc_lines = desc_lines[1:]
        a_line, a_code = anchor if anchor else (None, None)
        bbox = _union(([a_line] if a_line else []) + blk)
        entries.append(
            Entry(
                a_code,
                name or None,
                _join(desc_lines) or None,
                bbox,
                age,
                ([a_line] if a_line else []) + blk,
            )
        )
        anchor = None
    return entries


def _ocr_label(line: Line, codes: CodeSet | None) -> str | None:
    """A box label read by OCR. With feature codes, only a short line with a
    token that is (or is one OCR slip from) a feature code counts: scans
    leave fragments like "Ny" or "NSS" that look like codes."""
    if codes is None:
        return code_token(line, codes, ocr=True)
    toks = line.text.split()
    if not toks or len(toks) > 3:
        return None
    for tok in toks:
        t = _code_text(Line(tok, line.bbox), True)
        if not t:
            continue
        norm = normalize_unit_code(t)
        if norm and codes.resolve(norm, None)[0]:
            return t
        fixed = _ocr_variant(t, codes)
        if fixed:
            return fixed
    return None


def _split_name(body: list[Line], *, ocr: bool) -> tuple[list[Line], list[Line]]:
    """Name lines (bold in the text layer; the first line after OCR, or the
    first two when the first ends mid-phrase) and description lines."""
    if not ocr and body[0].bold:
        n = 0
        while n < len(body) and body[n].bold:
            n += 1
        return body[:n], body[n:]
    n = 1
    last = body[0].text.rstrip().rsplit(" ", 1)[-1]
    if len(body) > 2 and (
        last in ("and", "of")
        or last.endswith(("-", ","))
        or (body[1].x1 - body[1].x0) < 0.6 * (body[2].x1 - body[2].x0)
        and body[1].text[:1].islower()
    ):
        n = 2
    return body[:n], body[n:]


def paragraphs(lines: list[Line]) -> list[list[Line]]:
    """Group lines into paragraphs: a new one starts after a vertical gap or
    at a bold ``Name—`` head."""
    lines = sorted(lines, key=lambda ln: (ln.y0, ln.x0))
    if not lines:
        return []
    lh = statistics.median(ln.h for ln in lines)
    out = [[lines[0]]]
    for ln in lines[1:]:
        prev = out[-1][-1]
        if prev.size and ln.size:
            # Text-layer boxes include the full ascent and descent and
            # overlap; compare the line pitch with the font size instead.
            gap = ln.y0 - prev.y0 > 1.5 * max(prev.size, ln.size)
        else:
            gap = ln.y0 - prev.y1 > 0.45 * lh
        if gap or ln.head or ln.x0 > prev.x1 or ln.x1 < prev.x0:
            out.append([ln])
        else:
            out[-1].append(ln)
    return out


def split_lead_codes(
    lines: list[Line], codes: CodeSet | None, *, ocr: bool
) -> list[Line]:
    """Split "Ql Loess" into a code line and a name line (M-118). Only lines
    starting in the code column (where the bare codes are) are split, so
    "Day Creek Dol" stays a name."""

    def probe(ln):
        first, _, rest = ln.text.partition(" ")
        return (
            first,
            rest,
            code_token(
                Line(
                    first, ln.bbox, size=ln.size, font=ln.font, code_font=ln.code_font
                ),
                codes,
                ocr=ocr,
            ),
        )

    lead_x = [ln.x0 for ln in lines if probe(ln)[2]]
    if not lead_x:
        return lines
    col = statistics.median(lead_x)
    out = []
    for ln in lines:
        first, rest, code = probe(ln)
        if rest and code and abs(ln.x0 - col) < 0.6 * max(ln.h, 1):
            w = (ln.x1 - ln.x0) * len(first) / max(len(ln.text), 1)
            out.append(
                Line(
                    first,
                    (ln.x0, ln.y0, ln.x0 + w, ln.y1),
                    size=ln.size,
                    font=ln.font,
                    code_font=ln.code_font,
                )
            )
            out.append(
                Line(
                    rest,
                    (ln.x0 + w + 1, ln.y0, ln.x1, ln.y1),
                    bold=ln.bold,
                    size=ln.size,
                    font=ln.font + "+name",
                )
            )
        else:
            out.append(ln)
    return out


def parse_beside(
    lines: list[Line], codes: CodeSet | None, *, ocr: bool, cells: bool = False
) -> list[Entry]:
    """Code box with the name (or Name—description) to its right.

    The text beside the boxes is split into paragraphs; each box takes the
    paragraph level with it. Paragraphs no box points at (group headings,
    notes) are skipped; age headings above a box give its age."""
    lines = sorted(lines, key=lambda ln: (ln.y0, ln.x0))
    anchors = [(lines[i], c) for i, c in find_anchors(lines, codes, ocr=ocr)]
    if not anchors:
        return []
    anchor_ids = {id(a) for a, _ in anchors}
    tol = 0.5 * statistics.median(a.h for a, _ in anchors)
    others = [ln for ln in lines if id(ln) not in anchor_ids]
    col_x1 = statistics.median(a.x1 for a, _ in anchors)
    text = [ln for ln in others if ln.x0 > col_x1 - tol]
    # Age headings are centred over the column and may start left of the text.
    heads = [p for p in paragraphs(others) if _is_heading_block(p)]
    head_ids = {id(ln) for p in heads for ln in p}
    body_paras = paragraphs([ln for ln in text if id(ln) not in head_ids])
    order = sorted(anchors, key=lambda x: x[0].y0)
    if cells:
        # Stratigraphic-column cells (M-118): the code sits mid-cell, so a
        # cell runs halfway to the codes above and below.
        mids = [
            (order[k][0].cy + order[k + 1][0].cy) / 2 for k in range(len(order) - 1)
        ]
        bounds = [-1e9] + mids + [1e9]
        cell_text = [ln for p in body_paras for ln in p]
        body_paras = [
            [ln for ln in cell_text if bounds[k] <= ln.cy < bounds[k + 1]]
            for k in range(len(order))
        ]
        body_paras = [p for p in body_paras if p]
    picked: list[list[Line] | None] = []
    for a, _ in order:
        lo, hi = a.y0 - 0.25 * a.h, a.y1 + 0.25 * a.h

        def overlap(p):
            return min(hi, p[-1].y1) - max(lo, p[0].y0)

        best = max(body_paras, key=overlap, default=None)
        if best is None or overlap(best) <= 0:
            near = [p for p in body_paras if abs(p[0].y0 - a.y0) < 2 * a.h]
            best = min(near, key=lambda p: abs(p[0].y0 - a.y0), default=None)
        picked.append(best)
    # One paragraph beside several boxes (a tight list of names): each box
    # takes the lines from its own row down to the next box's row.
    groups: dict[int, list[int]] = {}
    for k, para in enumerate(picked):
        if para is not None:
            groups.setdefault(id(para), []).append(k)
    for ks in groups.values():
        if len(ks) < 2:
            continue
        para = picked[ks[0]]
        tops = [order[j][0].y0 + 0.25 * order[j][0].h for j in ks]
        for i, k in enumerate(ks):
            lo = tops[i] if i else -1e9
            hi = tops[i + 1] if i + 1 < len(tops) else 1e9
            picked[k] = [ln for ln in para if lo <= ln.cy < hi]
    entries = []
    for (a, code), body in zip(order, picked):
        body = body or []
        top = body[0].y0 if body else a.y0
        above = [h for h in heads if h[-1].y1 <= top + 0.5 * a.h]
        age = _heading_age(above[-1]) if above else None
        name, desc = _name_desc(body)
        entries.append(Entry(code, name, desc, _union([a] + body), age, [a] + body))
    return entries


# Words that end a unit name in a list ("Greenhorn Ls" / "Graneros Sh").
_NAME_END_RE = re.compile(
    r"\b(Ls|Sh|Ss|Fm|Dol|Mbr|Clk|Gp|Formation|Limestone|Shale|Sandstone|Chalk|Member|"
    r"Group|deposits|alluvium|sand|loess|gravels?)\.?$",
    re.I,
)


def _join_name(lines: list[Line]) -> str:
    """Name lines: a list of formations ("Big Basin Fm" / "Day Creek Dol")
    is joined with commas, a wrapped name ("Smoky Hill" / "Chalk Mbr") with
    a space."""
    out = ""
    for ln in lines:
        t = ln.text.strip()
        if out and _NAME_END_RE.search(out) and t[:1].isupper():
            out += ", " + t
        else:
            out = _join([Line(out, ln.bbox), ln]) if out else t
    return out


def _name_desc(body: list[Line]) -> tuple[str | None, str | None]:
    if not body:
        return None, None
    bold = [ln for ln in body if ln.bold]
    if bold and len(bold) < len(body) and body[0].bold:
        n = next(i for i, ln in enumerate(body) if not ln.bold)
        head = _join(body[:n])
        rest = _join(body[n:])
        m = _SEP_RE.search(head)
        if m and m.end() < len(head):  # "Name—start of text" on a bold run
            return head[: m.start()].strip(), (head[m.end() :] + " " + rest).strip()
        return head, rest or None
    text = _join(body)
    m = _SEP_RE.search(text)
    if m and m.start() <= 120 and len(text) - m.end() > 20:
        return text[: m.start()].strip(" .") or None, text[m.end() :].strip() or None
    if len(text) > 100 and text.count(".") >= 1:
        return None, text  # prose without a "Name:" head
    return _join_name(body), None


def parse_table(
    lines: list[Line],
    codes: CodeSet | None,
    *,
    ocr: bool,
    code_col: tuple[float, float],
    name_cols,
) -> list[Entry]:
    """Stratigraphic column: code cell and name cells on one row."""
    lines = sorted(lines, key=lambda ln: (ln.y0, ln.x0))
    cx0, cx1 = code_col
    col = [ln for ln in lines if cx0 <= (ln.x0 + ln.x1) / 2 <= cx1]
    anchors = [(col[i], c) for i, c in find_anchors(col, codes, ocr=ocr)]
    anchors.sort(key=lambda a: a[0].cy)
    entries = []
    for k, (a, code) in enumerate(anchors):
        top = (anchors[k - 1][0].cy + a.cy) / 2 if k else a.cy - 3 * a.h
        bottom = (
            (a.cy + anchors[k + 1][0].cy) / 2
            if k + 1 < len(anchors)
            else a.cy + 3 * a.h
        )
        names = []
        for nx0, nx1 in name_cols:
            cell = [
                ln
                for ln in lines
                if nx0 <= (ln.x0 + ln.x1) / 2 <= nx1
                and top <= ln.cy < bottom
                and not _is_age_heading(ln)
            ]
            if cell:
                names.append(_join(cell))
        name = names[0] if names else None
        full = ", ".join(names) if len(names) > 1 else None
        e = Entry(code, name, None, a.bbox, None, [a])
        e.full_name = full  # type: ignore[attr-defined]
        entries.append(e)
    return entries


_NOT_UNITS = {"lake", "water", "reservoir"}


def _tok_hit(w: str, toks: list[str]) -> int | None:
    """Index of the token matching ``w`` (exactly or by OCR slip)."""
    for i, t in enumerate(toks):
        if t == w or (
            len(t) >= 4 and difflib.SequenceMatcher(None, w, t).ratio() >= 0.8
        ):
            return i
    return None


def parse_names(lines: list[Line], codes: CodeSet | None) -> list[Entry]:
    """Find each feature unit's name among the legend lines (a stratigraphic
    column whose codes can't be read). Needs feature codes; names only.

    A name may wrap over a few lines ("Bonner Springs Sh-Wyandotte Ls" sits
    on two rows); the smallest run of up to six lines holding every word of
    the feature's name wins, and only the matched words are kept."""
    if codes is None:
        return []
    lines = sorted(lines, key=lambda ln: (ln.y0, ln.x0))
    words = [
        [
            (m.group(0), _ABBREV.get(m.group(0).lower(), m.group(0).lower()))
            for m in re.finditer(r"[A-Za-z][A-Za-z0-9-]*", ln.text)
        ]
        for ln in lines
    ]
    entries = []
    for norm, raw in codes.by_norm.items():
        want = name_tokens(codes.raw.get(raw))
        if not want or want & _NOT_UNITS:
            continue
        best = None
        for i in range(len(lines)):
            for j in range(i, min(i + 6, len(lines))):
                run = [w for k in range(i, j + 1) for w in words[k]]
                toks = [t for _, t in run]
                idx = [_tok_hit(w, toks) for w in want]
                if None in idx:
                    continue
                lo, hi = min(idx), max(idx)
                # carry a trailing unit word ("Lane" -> "Lane Shale")
                if hi + 1 < len(run) and _NAME_END_RE.search(run[hi + 1][0]):
                    hi += 1
                span = (j - i, hi - lo)
                if best is None or span < best[0]:
                    best = (
                        span,
                        " ".join(w for w, _ in run[lo : hi + 1]),
                        lines[i : j + 1],
                    )
                break
        if best is not None:
            _, name, used_lines = best
            entries.append(Entry(raw, name, None, _union(used_lines), None, used_lines))
    return entries


# --------------------------------------------------------------------------
# One sheet
# --------------------------------------------------------------------------


def _ofr_region(page: pymupdf.Page) -> pymupdf.Rect | None:
    """The unit list of an OFR quadrangle sheet: below "GEOLOGIC UNITS",
    above the next all-caps heading, right of the map."""
    r = page.rect
    col = pymupdf.Rect(r.x0 + 0.80 * r.width, r.y0, r.x1, r.y1)
    lines = text_lines(page, col)
    head = next((ln for ln in lines if ln.text == "GEOLOGIC UNITS"), None)
    if head is None:
        return None
    stops = [ln.y0 for ln in lines if ln.y0 > head.y1 and OFR_STOP_RE.match(ln.text)]
    return pymupdf.Rect(col.x0, head.y1, col.x1, min(stops) if stops else r.y1)


def read_region(
    page: pymupdf.Page, reg: Region, codes: CodeSet | None, *, ofr: bool = False
) -> list[Entry]:
    rect = _ofr_region(page) if ofr else _clip_rect(page, reg.clip)
    if rect is None:
        return []
    lines = ocr_lines(page, rect, reg.threshold) if reg.ocr else text_lines(page, rect)
    if reg.lead_code:
        lines = split_lead_codes(lines, codes, ocr=reg.ocr)
    if reg.layout == "stack":
        return parse_stack(lines, codes, ocr=reg.ocr)
    if reg.layout == "beside":
        return parse_beside(lines, codes, ocr=reg.ocr, cells=reg.lead_code)
    if reg.layout == "names":
        return parse_names(lines, codes)
    if reg.layout == "table":
        r = page.rect
        cc = (r.x0 + reg.code_col[0] * r.width, r.x0 + reg.code_col[1] * r.width)
        nc = [(r.x0 + a * r.width, r.x0 + b * r.width) for a, b in reg.name_cols]
        return parse_table(lines, codes, ocr=reg.ocr, code_col=cc, name_cols=nc)
    raise ValueError(f"unknown layout {reg.layout!r}")


_ABBREV = {
    "ls": "limestone",
    "sh": "shale",
    "ss": "sandstone",
    "fm": "formation",
    "fms": "formation",
    "mbr": "member",
    "chk": "chalk",
    "clk": "chalk",
    "dol": "dolomite",
    "gp": "group",
    "grp": "group",
}
_NAME_STOP = {
    "and",
    "of",
    "the",
    "or",
    "with",
    "in",
    "formation",
    "member",
    "deposits",
    "undifferentiated",
    "undiff",
}


def name_tokens(name: str | None) -> set[str]:
    """Tokens of a unit name with KGS abbreviations spelled out and generic
    words dropped: "Ogallala Fm" and "Ogallala formation" -> {"ogallala"}."""
    if not name:
        return set()
    toks = re.findall(r"[a-z]+", re.sub(r"\([^)]*\)", " ", name.lower()))
    toks = [_ABBREV.get(t, t) for t in toks]
    toks = [t[:-1] if t.endswith("s") and len(t) > 4 else t for t in toks]  # dunes
    return {t for t in toks if t not in _NAME_STOP and len(t) > 1}


def match_by_name(name: str | None, codes: CodeSet, used: set[str]) -> str | None:
    """The feature code whose name best matches ``name``: most of the GIS
    name's tokens in the legend name, and a unique best."""
    want = name_tokens(name)
    if not want:
        return None
    scored = []
    for norm, raw in codes.by_norm.items():
        have = name_tokens(codes.raw.get(raw))
        if not have:
            continue
        # OCR misspells ("Ogalicla", "Senborn"): a token counts when it is
        # close to one of the legend's.
        common = sum(
            1
            for h in have
            if h in want
            or any(
                difflib.SequenceMatcher(None, h, w).ratio() >= 0.75
                for w in want
                if len(w) >= 4
            )
        )
        if common == 0:
            continue
        score = common / max(len(have), len(want))
        scored.append((score, common, norm))
    scored.sort(reverse=True)
    if not scored or scored[0][0] < 0.5:
        return None
    if len(scored) > 1 and scored[1][:2] == scored[0][:2]:
        return None
    best = scored[0][2]
    return None if best in used else best


def _resolve_code(
    e: Entry, codes: CodeSet | None, used: set[str]
) -> tuple[str | None, str, bool]:
    """(code_norm, match_method, verified)."""
    raw = e.code
    norm = normalize_unit_code(raw) if raw else None
    if codes is None:
        return norm, "legend_label", False
    if norm:
        hit, how, _ = codes.resolve(norm, e.name)
        if hit:
            return hit, how, True
        fixed = _ocr_variant(raw, codes)
        if fixed:
            return fixed, "ocr_variant", True
    by_name = match_by_name(e.name, codes, used)
    if by_name:
        return by_name, "by_name", True
    return norm, "unverified", False


def extract_sheet(
    path: Path, key: str, codes: CodeSet | None = None
) -> tuple[list[UnitRow], dict]:
    """Unit rows for one KGS file. ``key`` is its URL (or path) for the
    region lookup."""
    regs = regions_for(key)
    if not regs:
        return [], {"status": "no_region", "file": key}
    ofr = (
        regs is not None
        and not any(key.endswith(k) for k in LEGENDS)
        and bool(OFR_QUAD_RE.search(key))
    )
    rows: dict[str, UnitRow] = {}
    used: set[str] = set()
    source = "pdf_ocr" if any(r.ocr for r in regs) else "pdf_text"
    last_age = None  # a DMU column continues the previous one's age
    with pymupdf.open(path) as doc:
        for reg in regs:
            page = doc[reg.page - 1]
            for e in read_region(page, reg, codes, ofr=ofr):
                norm, how, verified = _resolve_code(e, codes, used)
                if not norm:
                    continue
                used.add(norm)
                conf = _confidence(e, verified, codes is not None, reg.ocr)
                if reg.confidence is not None:
                    conf = min(conf, reg.confidence)
                row = UnitRow(
                    unit_code_raw=e.code,
                    unit_code_norm=norm,
                    name=e.name,
                    age_text=e.age,
                    description=e.description,
                    page=reg.page,
                    bbox=[round(v, 1) for v in e.bbox],
                    extraction_confidence=conf,
                    match_method=how,
                    verified=verified,
                    description_source="pdf_ocr" if reg.ocr else "pdf_text",
                )
                row.layout = reg.layout  # type: ignore[attr-defined]
                row.full_name = getattr(e, "full_name", None)  # type: ignore[attr-defined]
                if row.age_text:
                    last_age = row.age_text
                else:
                    row.age_text = last_age
                rows[norm] = _merge(rows.get(norm), row)
    out = list(rows.values())
    report = {
        "file": key,
        "units": len(out),
        "with_description": sum(1 for r in out if r.description),
        "verified": sum(1 for r in out if r.verified),
        "description_source": source,
    }
    if codes is not None:
        found = {r.unit_code_norm for r in out}
        report["gis_codes_without_legend_entry"] = sorted(set(codes.by_norm) - found)
    return out, report


def _merge(old: UnitRow | None, new: UnitRow) -> UnitRow:
    """The same code read twice (strat column + DMU): keep the described
    row and fill its name."""
    if old is None:
        return new
    keep, other = (
        (old, new) if (old.description and not new.description) else (new, old)
    )
    if not keep.description and other.description:
        keep, other = other, keep
    keep.name = keep.name or other.name
    if getattr(keep, "full_name", None) is None:
        keep.full_name = getattr(other, "full_name", None)  # type: ignore[attr-defined]
    keep.age_text = keep.age_text or other.age_text
    return keep


def _confidence(e: Entry, verified: bool, have_codes: bool, ocr: bool) -> float:
    c = 0.9 if not ocr else 0.75
    if have_codes and not verified:
        c -= 0.3
    if not e.name:
        c -= 0.2
    return round(max(c, 0.1), 2)


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------


def kgs_datasets(conn) -> list[dict]:
    """Backfill dataset rows of records that link kgs.ku.edu, with their
    downloaded files."""
    from sqlalchemy import text

    return [
        dict(r)
        for r in conn.execute(
            text("""
        SELECT d.id AS dataset_id, fr.id AS filereference_id, fr.url, fr.storage_key
          FROM dataset d
          JOIN dataset_file df ON df.dataset_id = d.id
          JOIN filereference fr ON fr.id = df.filereference_id
         WHERE d.source_layer IS NULL
           AND fr.status = 'downloaded' AND fr.storage_key IS NOT NULL
           AND fr.url ILIKE '%kgs.ku.edu%'
           AND lower(fr.url) LIKE '%.pdf'
         ORDER BY d.id, fr.url
    """)
        ).mappings()
    ]


def run(
    dataset_ids: list[str] | None, *, dry_run: bool, review_csv: Path
) -> list[dict]:
    import boto3
    from dotenv import load_dotenv
    from sqlalchemy import create_engine

    load_dotenv()
    connection, bucket = os.getenv("CONNECTION_STRING"), os.getenv("BUCKET_NAME")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")
    profile = os.getenv("AWS_PROFILE")
    s3 = (boto3.Session(profile_name=profile) if profile else boto3.Session()).client(
        "s3"
    )
    engine = create_engine(connection)
    with engine.connect() as conn:
        files = kgs_datasets(conn)
    by_ds: dict[str, list[dict]] = {}
    for f in files:
        if regions_for(f["url"]) and (
            not dataset_ids or str(f["dataset_id"]) in dataset_ids
        ):
            by_ds.setdefault(str(f["dataset_id"]), []).append(f)

    reports = []
    for ds, refs in by_ds.items():
        with tempfile.TemporaryDirectory(prefix="kgs_legend_") as tmp:
            work = Path(tmp)
            with engine.connect() as conn:
                codes = _codes_from_dataset(conn, s3, bucket, ds, work)
            for ref in refs:
                local = s3_cache.download_file(
                    s3, bucket, ref["storage_key"], work / Path(ref["storage_key"]).name
                )
                rows, report = extract_sheet(local, ref["url"], codes)
                report.update(
                    dataset_id=ds,
                    filereference_id=str(ref["filereference_id"]),
                    gis_codes=codes is not None,
                )
                if not dry_run and rows:
                    with engine.begin() as conn:
                        report["written"] = write_map_units(
                            conn, ds, ref["filereference_id"], rows
                        )
                    report["queued_for_review"] = write_review_queue(
                        rows,
                        review_csv,
                        context={
                            "dataset_id": ds,
                            "filereference_id": str(ref["filereference_id"]),
                        },
                    )
                report["rows"] = [_row_json(r) for r in rows] if dry_run else None
                reports.append(report)
                log.info(
                    "%s %s: %d units, %d described",
                    ds,
                    ref["url"].rsplit("/", 1)[-1],
                    report["units"],
                    report["with_description"],
                )
    return reports


def _row_json(r: UnitRow) -> dict:
    d = asdict(r)
    d["layout"] = getattr(r, "layout", None)
    d["full_name"] = getattr(r, "full_name", None)
    return d


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", nargs="?", help="local PDF (needs --key)")
    ap.add_argument(
        "--key", help="URL or URL tail of the local file, for the region lookup"
    )
    ap.add_argument("--codes", help="comma-separated feature codes (checks the legend)")
    ap.add_argument("--gis", help="vector file whose codes and names check the legend")
    ap.add_argument("--code-col", help="code column of --gis")
    ap.add_argument("--name-col", help="name column of --gis")
    ap.add_argument(
        "--dataset-id", action="append", help="process this dataset (repeatable)"
    )
    ap.add_argument(
        "--all", action="store_true", help="every KGS dataset with a legend region"
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="print rows instead of writing"
    )
    ap.add_argument("--review-csv", type=Path, default=DEFAULT_REVIEW_CSV)
    ap.add_argument("--out", help="write the JSON report here")
    args = ap.parse_args(argv)

    if args.path:
        codes = None
        if args.gis:
            from descriptions.extract_pdf_dmu import codes_from_gis

            codes = codes_from_gis(args.gis, None, args.code_col, args.name_col)
        elif args.codes:
            codes = CodeSet({c.strip(): None for c in args.codes.split(",")})
        rows, report = extract_sheet(Path(args.path), args.key or args.path, codes)
        payload = {"report": report, "units": [_row_json(r) for r in rows]}
    elif args.all or args.dataset_id:
        payload = run(
            None if args.all else args.dataset_id,
            dry_run=args.dry_run,
            review_csv=args.review_csv,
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
