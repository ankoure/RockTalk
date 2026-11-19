"""Extract map-unit descriptions from PDF map sheets, pamphlets, and scans (#6).

For archetype B (GIS without descriptions) and C (document or image only)
the Description of Map Units (DMU) exists only in a PDF: the legend column
of a single huge map sheet, or the prose DMU of a separate pamphlet.

Pipeline, per document:

1. Read the text layer with PyMuPDF (``get_text("dict")``). Spans in an FGDC
   GeoAge font are mapped through the glyph table first, so the Triassic
   glyph ``^`` becomes ``TR`` before any code matching. Documents where most
   pages have fewer than ``MIN_WORDS_PER_PAGE`` words are OCR'd first
   (``ocrmypdf``, or Tesseract directly when ocrmypdf is not installed).
2. Group lines into *rows* (one baseline) and rows into *entries*. An entry
   starts at a head row (``Name - text``, ``NAME⎯text``, ``NAME: text``,
   ``CODE - text``), after a standalone code line, or after a paragraph gap.
   Short all-caps/bold rows with no separator are headings (ages, groups).
3. Find *anchors*: short isolated labels that look like unit codes (B: in
   the feature code set; C: match ``CODE_RE``). An anchor is tied to an
   entry only by layout:

   - ``left``:     a legend box label just left of the entry's first lines
                   (SDGS, NDGS map sheets);
   - ``baseline``: a code on the head's baseline in the left margin (USGS
                   pamphlet), or a box label read at the start of a head row
                   with no separator (``Qa Alluvium (Holocene)``, Nebraska
                   CSD scans after OCR); the entry then takes the paragraphs
                   below it;
   - ``above``:    a code on its own line right above the head;
   - ``inline``:   the code inside the head (``Spearfish Formation - ^Ps -``,
                   ``edp  Parabolic dunes⎯``).

   Map-face labels are never next to a prose entry, so they are dropped.
4. Resolve codes against the feature code set (B), with a name-based
   fallback (``Gypsum Spring Formation`` -> ``Jgs``) and code families
   (``tlx`` + ``End moraine`` -> ``tlx(e)``). In C mode codes are kept but
   marked unverified.

Rows carry ``extraction_confidence``; rows under ``REVIEW_THRESHOLD`` go to
the review queue CSV.

Usage::

    # Local file, archetype B, codes from the GIS layer
    python rocktalk/extract_pdf_dmu.py sheet.pdf --gis Jolly.gdb \\
        --layer Jolly_Geology --code-col Formation_Symbol \\
        --name-col Formation_Name --out units.json

    # Local file, archetype C
    python rocktalk/extract_pdf_dmu.py Hickson_24K_sg.pdf --out units.json

    # From the database: sibling PDFs of a dataset via the dataset_file view,
    # including PDFs inside its zips (NBMG ships plate + text in one zip).
    # The sibling with the most units wins; source_locator names the zip
    # member it came from. Repeat --dataset-id for several datasets.
    python rocktalk/extract_pdf_dmu.py --dataset-id <uuid> [--dataset-id <uuid> ...]
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pymupdf

from unit_codes import GEOAGE_FONT_MAP, fold_unit_code, normalize_unit_code

log = logging.getLogger("extract_pdf_dmu")

MIN_WORDS_PER_PAGE = 50
REVIEW_THRESHOLD = 0.7
DEFAULT_REVIEW_CSV = Path(__file__).resolve().parent.parent / "review" / "pdf_dmu_queue.csv"

# --------------------------------------------------------------------------
# Glyphs and code normalisation
# --------------------------------------------------------------------------

GEOAGE_FONT_RE = re.compile(r"geoage|geoafa", re.I)

# FGDC GeoAge keyboard glyphs -> age prefix ("^Ps" is the GIS code "TRPs"
# on SDGS GQ24K-38). The table lives with the #7 normaliser; --glyph-map
# adds or overrides entries.
GEOAGE_GLYPHS: dict[str, str] = {
    **GEOAGE_FONT_MAP,
    # NBMG's 2024-25 Word exports subset FGDCGeoAge onto control codes
    # (OF 2024-01, OF 2025-02; checked by rendering the glyphs).
    "\x1e": "IP",   # Pennsylvanian: "\x1ee Ely Limestone"
    "\x1f": "C",    # Cambrian: "\x1fpc Pole Canyon Limestone"
}


def _geoage_char(ch: str) -> str:
    """Undo the Private Use Area offset symbol fonts are often extracted at
    (U+E05F / U+F05F for the keyboard "_"; NBMG M184, OF 2023-03)."""
    o = ord(ch)
    return chr(o & 0xFF) if 0xE000 <= o <= 0xE0FF or 0xF000 <= o <= 0xF0FF else ch


def normalize_code(raw: str) -> str:
    """Normalise a unit code for matching: the #7 ``normalize_unit_code``
    after dropping all whitespace (PDF text splits codes at kerning gaps,
    'Qc r'). ``Ꞓ``/``Ʀ``, sub/superscripts and primes are mapped; case is
    kept; ``Qal?`` -> ``Qal``. Empty string for nothing usable."""
    return normalize_unit_code(re.sub(r"\s+", "", raw)) or ""


# A unit code: a short token, letters first, optional digits, an optional
# parenthesised suffix (tlx(e)), and an optional query mark or prime.
CODE_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{0,6}(?:\([A-Za-z0-9]{1,3}\))?[?']?")

# Separators between a unit name and its description.
_SEP = r"(?:\s+[-–—]\s+|\s*[⎯—]\s*|:\s+)"
_HEAD_RE = re.compile(rf"^(?P<name>[A-Z(].{{0,400}}?)(?P<sep>{_SEP})(?P<rest>.*)$", re.S)
_INLINE_CODE_RE = re.compile(rf"^(?P<code>\S{{1,10}}){_SEP}(?P<rest>.*)$", re.S)
# "edp  Parabolic dunes⎯" (two spaces) or "agp SANDY SILT, ..." (caps name).
_CODE_THEN_NAME_RE = re.compile(
    r"^(?P<code>\S{1,10})(?:\s{2,}(?P<rest>[A-Z].*)|\s(?P<caps>[A-Z]{3,}\b.*))$", re.S)

_BOX_PREFIX_RE = re.compile(r"^[|\[(]?\s*(?P<code>[A-Za-z][A-Za-z0-9]{0,6})\s*[|\])]?\s+(?P<rest>[A-Z].*)$")
_STOP = {"of", "and", "in", "the", "to", "&", "or", "on", "with", "near", "at"}
_GENERIC = {"formation", "member", "group", "unit", "units", "deposit", "deposits",
            "beds", "bed", "of", "and", "in", "the", "to", "&"}

AGE_RE = re.compile(
    r"\b(HOLOCENE|PLEISTOCENE|PLIOCENE|MIOCENE|OLIGOCENE|EOCENE|PALEOCENE|"
    r"QUATERNARY|TERTIARY|NEOGENE|PALEOGENE|CRETACEOUS|JURASSIC|TRIASSIC|"
    r"PERMIAN|PENNSYLVANIAN|MISSISSIPPIAN|DEVONIAN|SILURIAN|ORDOVICIAN|"
    r"CAMBRIAN|PRECAMBRIAN|(?:NEO|MESO|PALEO)?PROTEROZOIC|(?:NEO|MESO|PALEO|EO)?ARCHEAN|"
    r"CENOZOIC|MESOZOIC|PALEOZOIC|ANTHROPOCENE|WISCONSIN\w*|"
    r"ILLINOIAN|SANGAMON\w*|YARMOUTH\w*)\b", re.I)
_AGE_COMPACT_RE = re.compile(AGE_RE.pattern.replace(r"\b", ""), re.I)
DMU_HEADING_RE = re.compile(
    r"^(DESCRIPTION OF (THE )?((MAP|ROCK|GEOLOGIC) )?UNITS|EXPLANATION|CORRELATION OF MAP UNITS)\b",
    re.I)
END_HEADING_RE = re.compile(r"^(REFERENCES( CITED)?|SELECTED REFERENCES)\b", re.I)


def _title_like(name: str) -> bool:
    """True for unit names ("Terrace deposit 3", "ALLUVIUM", "LAK Member").

    Rejects ordinary prose ("Average formation thickness of 600 ft").
    """
    if name.count("(") != name.count(")"):
        return False      # "Nebraska)⎯..." is the tail of a longer head
    words = re.sub(r"\([^)]*\)", " ", name).split()
    if not words or len(words) > 10:
        return False
    if name.isupper():
        return True
    lower_content = [w for w in words if w[0].islower() and w.lower() not in _STOP]
    # Allow one lowercase word: "Terrace deposit 3", "Landslide deposit".
    return len(lower_content) <= 1 and words[0][0].isupper()


def _name_like(text: str) -> bool:
    """Looser than _title_like, for separator-less heads next to a code box:
    "Platte River Alluvium, recent braided channel belt (late Holocene)"."""
    t = _clean(text)
    return (bool(t) and t[0].isupper() and len(t.split()) <= 14
            and not t.endswith(".") and ";" not in t)


def _name_tokens(name: str | None, *, drop_generic: bool = True) -> set[str]:
    if not name:
        return set()
    name = re.sub(r"\([^)]*\)", " ", name)
    toks = set(re.findall(r"[a-z0-9]+", name.lower()))
    return toks - _GENERIC if drop_generic else toks - _STOP


# --------------------------------------------------------------------------
# Layout model
# --------------------------------------------------------------------------

@dataclass
class Row:
    page: int
    block: int
    text: str
    bbox: tuple[float, float, float, float]
    size: float
    bold: bool          # first non-blank span is bold
    all_bold: bool
    # Characters of `text` set in the leading bold run: "Colluvium (Holocene)"
    # of "Colluvium (Holocene)  Poorly sorted silt, sand," (NBMG pamphlets).
    bold_len: int = 0

    @property
    def x0(self): return self.bbox[0]

    @property
    def y0(self): return self.bbox[1]

    @property
    def x1(self): return self.bbox[2]

    @property
    def y1(self): return self.bbox[3]

    @property
    def cy(self): return (self.bbox[1] + self.bbox[3]) / 2


@dataclass
class Anchor:
    page: int
    raw: str
    code: str
    bbox: tuple[float, float, float, float]
    size: float
    standalone: bool    # alone on its baseline (pamphlet style)


@dataclass
class Entry:
    page: int
    rows: list[Row] = field(default_factory=list)
    inline_code: str | None = None
    after_anchor: Anchor | None = None
    anchor_how: str = "above"
    age_text: str | None = None
    # Index of the first row in the column/page the entry continues in.
    col_start: int = 0

    @property
    def head(self) -> Row:
        return self.rows[0]

    @property
    def bbox(self) -> list[float]:
        rows = [r for r in self.rows if r.page == self.page]
        return [round(min(r.x0 for r in rows), 1), round(min(r.y0 for r in rows), 1),
                round(max(r.x1 for r in rows), 1), round(max(r.y1 for r in rows), 1)]

    @property
    def text(self) -> str:
        return _join_rows(r.text for r in self.rows)

    def bold_head(self) -> tuple[str, str] | None:
        """(name, description) for a head set as a bold run with no separator.

        NBMG pamphlets: "Qy  **Youngest alluvium (upper Holocene)**" and the
        description in regular weight, often starting on the same line
        ("**Colluvium (Holocene)**  Poorly sorted silt, sand,"). Word-per-line
        PDFs split the bold run over several rows.
        """
        rows = [(r.text, r.bold_len, r.all_bold, r.bold) for r in self.rows]
        # "Zc – Metaconglomerate ... – Mylonitic ...": a dash between the code
        # label and the name (NBMG M184).
        while rows:
            t, blen, all_bold, bold = rows[0]
            m = _LEAD_SEP_RE.match(t)
            if not m:
                break
            if not t[m.end():].strip():
                rows.pop(0)
                continue
            rows[0] = (t[m.end():], max(0, blen - m.end()), all_bold, bold and blen > m.end())
            break
        if not rows or not rows[0][3]:
            return None
        name: list[str] = []
        rest: list[str] = []
        for t, blen, all_bold, _ in rows:
            if rest:
                rest.append(t)
            elif all_bold:
                name.append(t)
            else:
                name.append(t[:blen])
                rest.append(t[blen:])
        head = _clean(_join_rows(name))
        desc = _LEAD_SEP_RE.sub("", _clean(_join_rows(rest)), count=1)
        # "(Miocene" + regular-weight ")": the bracket closes the name.
        if head.count("(") > head.count(")") and desc.startswith(")"):
            head, desc = head + ")", desc[1:].lstrip()
        # A dash inside the bold run is part of the name ("Muddy Creek
        # Formation—upper sandstone member"); one ending it ("ALLUVIUM—") is
        # a separator, left to _HEAD_RE. "The middle subunit, m3, is
        # medium-gray," is bold prose, not a name.
        if not desc or re.search(rf"{_SEP}$", head + " ") or not _name_like(head) \
                or head.endswith(","):
            return None
        return head, desc

    def split_head(self) -> tuple[str | None, str | None, str]:
        """Return (inline_code, name, description)."""
        text = self.text
        code = None
        m = _INLINE_CODE_RE.match(text) or _CODE_THEN_NAME_RE.match(text)
        if _inline_code(m):
            code, text = m["code"], m["rest"] if m["rest"] is not None else m["caps"]
        if self.after_anchor is not None and code is None:
            bold = self.bold_head()
            if bold:
                return None, bold[0], bold[1]
            text = _LEAD_SEP_RE.sub("", text, count=1)
        m = _HEAD_RE.match(text[:600])
        if self.after_anchor is not None and len(self.rows) > 1 and code is None:
            # Box-labelled head with no separator ("Alluvium (Holocene)"
            # followed by paragraphs): if no separator shows up within the
            # first four rows, the first row is the name.
            first4 = " ".join(r.text.strip() for r in self.rows[:4])
            if not _HEAD_RE.match(first4) and _name_like(self.rows[0].text):
                return None, _clean(self.rows[0].text), _clean(
                    " ".join(r.text.strip() for r in self.rows[1:]))
        if not m:
            return code, None, _clean(text)
        name, rest = m["name"].strip(), m["rest"] + text[600:]
        # Footnote markers in pamphlet heads: "RESIDUUM 1, AND ... ALLUVIUM 2"
        name = re.sub(r"(?<=[A-Z])\s?\d{1,2}(?=[,\s]|$)", "", name).strip()
        # "Spearfish Formation - ^Ps -  Red to pink ..."
        m2 = _INLINE_CODE_RE.match(rest)
        if code is None and _inline_code(m2):
            code, rest = m2["code"], m2["rest"]
        return code, _clean(name), _clean(rest)


def _clean(t: str) -> str:
    return re.sub(r"\s+", " ", t).strip()


def _join_rows(texts) -> str:
    out = ""
    for t in texts:
        t = t.strip()
        if not t:
            continue
        if not out:
            out = t
        elif out.endswith("-") and t[:1].islower():
            out += t          # keep the hyphen: compounds are far more common
        else:
            out += " " + t
    return out.strip()


_CAPTION_RE = re.compile(r"^(?:Fig(?:ure|\.)?|Table|Plate|Photo)\s*\d", re.I)

# A separator opening a code-labelled entry: "Zc – Metaconglomerate ...".
_LEAD_SEP_RE = re.compile(r"^\s*[-–—⎯:]+\s*")

# "(upper Holocene)", "(Devonian to Ordovician, undivided)" closing a head.
_AGE_PAREN_RE = re.compile(r"\(([^()]*)\)\s*$")


def age_from_name(name: str | None) -> str | None:
    """The age in a head's closing parenthetical, if it names one."""
    m = _AGE_PAREN_RE.search(name or "")
    return _clean(m[1]) if m and AGE_RE.search(m[1]) else None


def _inline_code(m: re.Match | None) -> str | None:
    """Code from an _INLINE_CODE_RE / _CODE_THEN_NAME_RE match, if plausible."""
    if not m or not CODE_RE.fullmatch(normalize_code(m["code"])) or _code_is_word(m["code"]):
        return None
    if "caps" in m.groupdict() and m["caps"] is not None and m["code"].isupper():
        return None       # kerning split of a caps word: "SU BGLACIAL TILL"
    return m["code"]


_SHORT_WORDS = {"the", "and", "for", "but", "map", "see", "new", "all", "its", "may", "one",
                "two", "age", "red", "top", "low", "old", "sw", "se", "ne", "nw", "co", "rd"}
# English words too common to be a unit code when there is no code list.
_FUNCTION_WORDS = _STOP | _SHORT_WORDS | {
    "a", "an", "as", "be", "by", "if", "is", "it", "no", "so", "up", "we", "us", "are",
    "was", "has", "had", "not", "can", "from", "into", "than", "that", "this", "were",
    "been", "also", "both", "each", "such", "over", "upper", "lower", "unit", "late", "early"}


def _plausible_prefix_code(code: str) -> bool:
    """A head-row prefix that is a unit code, not the first word of prose.

    Without a code list this has to be strict: "Qa", "Qap1", "TRPs", "Kl"
    pass; "Late", "Clay", "SE", "The" do not.
    """
    if not CODE_RE.fullmatch(code) or not 2 <= len(code) <= 6 or _code_is_word(code):
        return False
    if code.lower() in _SHORT_WORDS | _STOP or code.isupper() or _surname_like(code):
        return False
    caps_or_digits = sum(ch.isupper() or ch.isdigit() for ch in code)
    return len(code) <= 3 or caps_or_digits >= 2


_PAREN_RE = re.compile(r"\(([^()]{1,80})\)")
_CITE_SPLIT_RE = re.compile(r"\s*(?:[,;]|\band\b|\bor\b|\bunits?\b)\s*")


def cited_codes(rows: list[Row]) -> set[str]:
    """Codes the text cites in parentheses: "Ely Limestone (IPe)", "(Tapf)
    caught between ...", "(units Tac and Taci)". In archetype C this is the
    evidence that a word-like prefix ("Tapf", "Taci") is a code."""
    out: set[str] = set()
    text = " ".join(r.text for r in rows)       # citations wrap across lines
    for inner in _PAREN_RE.findall(text):
        for tok in _CITE_SPLIT_RE.split(inner):
            code = normalize_code(tok)
            if CODE_RE.fullmatch(code) and code.lower() not in _FUNCTION_WORDS \
                    and not _code_is_word(code) and not _surname_like(code) \
                    and any(ch.isupper() for ch in code):
                out.add(code)
    return out


def _surname_like(tok: str) -> bool:
    """"McCoy", "DeLong": a capital between lowercase runs. Unit codes keep
    their capitals together as the age prefix ("QTls", "TKlg", "CZpm")."""
    return bool(re.search(r"[a-z][A-Z][a-z]{2}", tok))


def _code_is_word(tok: str) -> bool:
    """Ordinary words that would otherwise pass CODE_RE ("Linear", "The", "SAND")."""
    if tok.isupper() and len(tok) > 2:
        return True
    if tok.isalpha() and tok.islower() and len(tok) > 4:
        return True       # "using GASP assemblages ...", "grade"
    if tok[0].isupper() and tok[1:].islower():
        return len(tok) > 4 or tok.lower() in _STOP | {"the", "a", "an"}
    return False


def _span_text(span, glyph_map: dict[str, str]) -> str:
    t = span["text"]
    if GEOAGE_FONT_RE.search(span["font"]):
        t = "".join(glyph_map.get(ch, ch) for ch in map(_geoage_char, t))
    return t


def read_rows(doc: pymupdf.Document, glyph_map: dict[str, str]) -> list[Row]:
    """Lines merged into baseline rows, per block, in block order.

    Line boxes are taken at font size around the baseline ("small glyph
    heights"). With the fonts' own ascender/descender, Cambria lines in NBMG
    OF 2025-02 come out 55 pt tall, the second line of a head "above" the
    first, and the rows out of order.
    """
    small = pymupdf.TOOLS.set_small_glyph_heights()
    pymupdf.TOOLS.set_small_glyph_heights(True)
    try:
        return _read_rows(doc, glyph_map)
    finally:
        pymupdf.TOOLS.set_small_glyph_heights(bool(small))


def _read_rows(doc: pymupdf.Document, glyph_map: dict[str, str]) -> list[Row]:
    rows: list[Row] = []
    for pno, page in enumerate(doc):
        for block in page.get_text("dict")["blocks"]:
            lines = []
            for line in block.get("lines", []):
                spans = [s for s in line["spans"] if s["text"].strip()]
                if not spans:
                    continue
                raw = "".join(_span_text(s, glyph_map) for s in line["spans"])
                text = raw.strip()
                # A GeoAge glyph is part of a code, whatever its weight.
                styled = [s for s in spans if not GEOAGE_FONT_RE.search(s["font"])] or spans
                bold = [_is_bold(s) for s in styled]
                lines.append((tuple(line["bbox"]), text, max(s["size"] for s in spans),
                              bold[0], all(bold), _bold_prefix_len(line["spans"], raw, text,
                                                                   glyph_map)))
            # Cluster lines into baselines (superscripts and word-per-line
            # PDFs split one visual line into several), then merge pieces
            # that touch horizontally.
            lines.sort(key=lambda l: (l[0][1] + l[0][3]) / 2)
            bands: list[list] = []
            for ln in lines:
                bb = ln[0]
                h = bb[3] - bb[1]
                for band in bands:
                    ref = band[0][0]
                    ov = min(bb[3], ref[3]) - max(bb[1], ref[1])
                    if ov > 0.6 * min(h, ref[3] - ref[1]):
                        band.append(ln)
                        break
                else:
                    bands.append([ln])
            merged: list[list] = []
            for band in sorted(bands, key=lambda b: min(l[0][1] for l in b)):
                band.sort(key=lambda l: l[0][0])
                cur = None
                for bbox, text, size, b0, ball, blen in band:
                    if cur is not None and -size < bbox[0] - cur[0][2] < 0.6 * size:
                        pb = cur[0]
                        cur[0] = (pb[0], min(pb[1], bbox[1]), max(pb[2], bbox[2]), max(pb[3], bbox[3]))
                        if cur[4]:      # still all bold: the bold run continues
                            cur[5] = len(cur[1]) + 1 + blen
                        cur[1] += " " + text
                        cur[2] = max(cur[2], size)
                        cur[4] = cur[4] and ball
                        continue
                    cur = [bbox, text, size, b0, ball, blen]
                    merged.append(cur)
            for bbox, text, size, b0, ball, blen in merged:
                rows.append(Row(pno, block["number"], text, bbox, size, b0, ball, blen))
    return rows


def _is_bold(span) -> bool:
    return "bold" in span["font"].lower() or bool(span["flags"] & 16)


def _bold_prefix_len(spans, raw: str, text: str, glyph_map: dict[str, str]) -> int:
    """Length of the leading bold run of `text` (the stripped `raw`)."""
    n = 0
    for s in spans:
        t = _span_text(s, glyph_map)
        if t.strip() and not _is_bold(s) and not GEOAGE_FONT_RE.search(s["font"]):
            break
        n += len(t)
    lead = len(raw) - len(raw.lstrip())
    return max(0, min(len(text), n - lead))


def page_word_counts(doc: pymupdf.Document) -> list[int]:
    return [len(p.get_text("words")) for p in doc]


# --------------------------------------------------------------------------
# Segmentation
# --------------------------------------------------------------------------

def _is_code_like(text: str, codes: "CodeSet | None") -> str | None:
    if len(text.split()) > 2 or len(text) > 12:
        return None
    code = normalize_code(text)
    if not CODE_RE.fullmatch(code):
        return None
    if codes is not None:
        return code if codes.resolve_any(code) else None
    # Archetype C: no vocabulary to check against. Reject plain words.
    parts = text.split()
    if len(parts) == 2 and len(parts[1]) > 2:
        return None       # "Qbl Lake" is a code and a word, not a kerning split ("Qc r")
    if code.isalpha() and code.islower() and len(code) > 3:
        return None
    if code[0].isupper() and code[1:].islower() and len(code) > 4:
        return None
    # Justified pamphlet text puts words on lines of their own ("and", "to",
    # "the"); headings ("METHODS") are not codes either.
    if code.lower() in _FUNCTION_WORDS or (code.isalpha() and code.isupper() and len(code) > 4) \
            or _surname_like(code):
        return None
    return code


def _below(a: Anchor, r: Row) -> bool:
    """Row starts right under a standalone code line (pamphlet layout)."""
    s = max(a.size, r.size)
    return (a.page == r.page and a.bbox[1] <= r.y0 and r.y0 - a.bbox[3] <= 1.0 * s
            and abs(a.bbox[0] - r.x0) <= 4 * s)


def _baseline_anchor(r: Row, anchors: list[Anchor]) -> Anchor | None:
    """Code label left of the row on the same baseline (pamphlet DMU)."""
    for a in anchors:
        s = max(a.size, r.size)
        if a.page == r.page and a.bbox[2] <= r.x0 + 1 and r.x0 - a.bbox[2] <= 6 * s \
                and abs(a.bbox[3] - r.y1) < 0.3 * s and abs(a.bbox[1] - r.y0) < 0.5 * s:
            return a
    return None


def _is_heading(row: Row, body_size: float | None = None) -> bool:
    """Short all-caps or bold line, or one set clearly larger than the text
    before it (`body_size`): NBMG's 14 pt "Silicified Rocks" in a regular-
    weight face over 10 pt descriptions."""
    t = row.text.strip()
    if len(t.split()) > 8 or re.search(_SEP, t) or t.endswith("."):
        return False
    letters = re.sub(r"[^A-Za-z]", "", t)
    larger = body_size is not None and row.size >= 1.2 * body_size
    return bool(letters) and (letters.isupper() or row.all_bold or larger)


def _is_head_row(row: Row) -> bool:
    t = row.text.strip()
    if _inline_code(_INLINE_CODE_RE.match(t) or _CODE_THEN_NAME_RE.match(t)):
        return True
    m = _HEAD_RE.match(t)
    if m and _title_like(m["name"].strip()):
        return True
    # "⎯" / "—" rarely occur in running prose, so sentence-case names
    # ("Compound and complex barchan dunes⎯") are accepted after them.
    if m and m["sep"].strip() in ("⎯", "—") and len(m["name"].split()) <= 12 \
            and m["name"].count("(") == m["name"].count(")"):
        return True
    return False


def segment(rows: list[Row], codes: "CodeSet | None") -> tuple[list[Entry], list[Anchor], list[Row]]:
    """Split rows into entries, anchors and headings."""
    anchors: list[Anchor] = []
    text_ids: set[int] = set()
    by_block: dict[tuple[int, int], list[Row]] = defaultdict(list)
    for r in rows:
        by_block[(r.page, r.block)].append(r)

    anchor_of: dict[int, Anchor] = {}
    for r in rows:
        code = _is_code_like(r.text, codes)
        if code is None:
            text_ids.add(id(r))
            continue
        # Part of a running line (word-per-line layouts)? Then it is text.
        beside = [o for o in rows if o is not r and o.page == r.page
                  and min(o.y1, r.y1) - max(o.y0, r.y0) > 0.5 * (r.y1 - r.y0)
                  and (abs(o.x0 - r.x1) < 0.8 * r.size or abs(r.x0 - o.x1) < 0.8 * r.size)]
        if beside and not all(_is_code_like(o.text, codes) for o in beside):
            text_ids.add(id(r))
            continue
        same_block = [o for o in by_block[(r.page, r.block)] if o is not r
                      and min(o.y1, r.y1) - max(o.y0, r.y0) > 0]
        a = Anchor(r.page, r.text.strip(), code, r.bbox, r.size, standalone=not same_block)
        anchors.append(a)
        anchor_of[id(r)] = a

    # "| Qa | Alluvium (Holocene)" / "Qap1 Platte River Alluvium, ...": OCR
    # (and some exports) put the legend box label at the start of the head
    # row. Split it off as an anchor on the row's baseline.
    prefixed: dict[int, Anchor] = {}
    cited = cited_codes(rows) if codes is None else set()
    for r in rows:
        if id(r) not in text_ids:
            continue
        m = _BOX_PREFIX_RE.match(r.text.strip())
        if not m or re.search(_SEP, m["rest"]) or not _name_like(m["rest"]):
            continue
        code = normalize_code(m["code"])
        if codes is not None:
            if not codes.resolve_any(code):
                continue
        elif not (_plausible_prefix_code(code) or code in cited):
            continue
        prefixed[id(r)] = (r, m["code"], code, m["rest"])
    if codes is None:
        # No code list: a lone prefixed row is weak evidence. Keep those that
        # line up with at least one other prefixed head (a legend column), or
        # whose bold run covers the code and the name after it (a pamphlet
        # head: "**TKlg Leucogranite (early Oligocene? to Cretaceous)**").
        cands = list(prefixed.values())
        prefixed = {k: v for k, v in prefixed.items()
                    if v[0].bold and v[0].bold_len > len(v[1]) + 1
                    or any(o[0] is not v[0] and o[0].page == v[0].page
                           and abs(o[0].x0 - v[0].x0) <= 2 * v[0].size for o in cands)}
    for key, (r, raw, code, rest) in list(prefixed.items()):
        w = r.size * 0.6 * (len(raw) + 1)
        a = Anchor(r.page, raw, code, (r.x0, r.y0, r.x0 + w, r.y1), r.size, standalone=False)
        anchors.append(a)
        prefixed[key] = a
        r.bold_len = max(0, r.bold_len - (len(r.text) - len(rest)))
        r.text = rest
        r.bbox = (r.x0 + w, r.y0, r.x1, r.y1)

    entries: list[Entry] = []
    headings: list[Row] = []
    current: Entry | None = None
    pending_anchor: Anchor | None = None
    last_heading_by_col: list[Row] = []
    prev: Row | None = None

    def age_for(row: Row) -> str | None:
        # Nearest age heading above in the same column (group headings such
        # as "OAHE FORMATION" are skipped); pamphlets carry it across pages.
        for h in reversed(last_heading_by_col):
            # Match on space-stripped text too: kerning splits "CRETACEOU S".
            if not (AGE_RE.search(h.text) or _AGE_COMPACT_RE.search(re.sub(r"\s", "", h.text))):
                continue
            same_col = h.page == row.page and h.x0 < row.x1 and row.x0 < h.x1 and h.y0 < row.y0
            if same_col or h.page < row.page:
                return _clean(h.text)
        return None

    for r in rows:
        if id(r) in anchor_of:
            a = anchor_of[id(r)]
            last = current.rows[-1] if current is not None else None
            if (last is not None and r.page == last.page
                    and min(r.y1, last.y1) - max(r.y0, last.y0) > 0.5 * min(r.y1 - r.y0, last.y1 - last.y0)
                    and 0 <= r.x0 - last.x1 < 3 * r.size):
                # A code-like word in the middle of the line being read
                # ("Laketown and Fish Haven dolomites", word-per-block PDFs):
                # text, not a label.
                anchors.remove(a)
                current.rows.append(r)
                prev = r
                continue
            if a.standalone:
                pending_anchor = a
            continue
        if id(r) not in text_ids:
            continue
        new_block = prev is None or (prev.page, prev.block) != (r.page, r.block)
        gap_break = (prev is not None and not new_block
                     and (r.y0 - prev.y0) > 1.6 * max(prev.size, r.size))
        # Left edge of the column the entry is in now (it may have moved on
        # to the next column or page).
        left = min(x.x0 for x in current.rows[current.col_start:]) if current is not None else 0
        if current is not None and current.after_anchor is not None and current.col_start == 0:
            # Hanging indent: the head wraps back under its code label.
            left = min(left, current.after_anchor.bbox[0])
        continuation = (current is not None and new_block and r.page == current.rows[-1].page
                        and left - 2 * r.size <= r.x0 <= left + 5 * r.size
                        and -0.5 * r.size <= r.y0 - current.rows[-1].y1 < 1.0 * r.size)
        # Across a page break: same body font only (footnotes are smaller).
        page_continuation = (current is not None and r.page == current.rows[-1].page + 1
                             and new_block and not _is_head_row(r) and not _is_heading(r)
                             and abs(r.size - current.rows[-1].size) <= 0.05 * r.size)
        # A code-opened entry whose name has not hit its separator yet
        # ("LANDSLIDE DEPOSITS, ... RESIDUUM" / "ALLUVIUM⎯...").
        name_open = (current is not None and current.after_anchor is not None
                     and len(current.rows) < 4 and r.page == current.rows[-1].page
                     and (min(r.y1, current.rows[-1].y1) > max(r.y0, current.rows[-1].y0)
                          or 0 <= r.y0 - current.rows[-1].y1 < 1.5 * r.size)
                     and not re.search(_SEP, " ".join(x.text for x in current.rows)))
        # Entries opened by a code label keep absorbing the paragraphs below
        # them in the same column (name line, italic summary, prose).
        anchored_open = (current is not None and current.after_anchor is not None
                         and r.page == current.rows[-1].page
                         and -0.5 * r.size <= r.y0 - current.rows[-1].y1 < 3 * r.size
                         and left - 2 * r.size <= r.x0 <= left + 5 * r.size)
        beside = prefixed.get(id(r)) or _baseline_anchor(r, anchors)
        # The next word of the same line (word-per-block PDFs: "Tmcc  Muddy
        # Creek  Formation—lower  coarse-" are separate blocks).
        last = current.rows[-1] if current is not None else None
        same_line = (last is not None and r.page == last.page
                     and min(r.y1, last.y1) - max(r.y0, last.y0) > 0.5 * min(r.y1 - r.y0, last.y1 - last.y0)
                     and 0 <= r.x0 - last.x1 < 4 * r.size)
        # A code-labelled description running on at the top of the next
        # column (two-column pamphlets): back up the page, to the right, in
        # the body font. Heads, headings and figure captions are not.
        column_jump = (last is not None and current.after_anchor is not None
                       and r.page == last.page and r.x0 > last.x1 - r.size
                       and r.y0 < last.y0 - 3 * r.size and not r.bold
                       and abs(r.size - last.size) <= 0.05 * r.size
                       and not _CAPTION_RE.match(r.text.strip()))

        # A page number between two parts of a description (NBMG OF 2013-06
        # puts the folio first on the page). Numbers inside a sentence are on
        # the line being read, or the next one.
        if re.fullmatch(r"\d{1,4}", r.text.strip()) and new_block and current is not None \
                and not (same_line or anchored_open or continuation):
            continue
        # ("Qoa Older" then "alluvium": the code to the left is this entry's own.)
        if same_line and (beside is None or beside is current.after_anchor):
            current.rows.append(r)
            prev = r
            continue
        if beside is not None:
            # "al  ALLUVIUM⎯..." / "jca  LANDSLIDE DEPOSITS, ...": the code
            # shares the head's baseline, so this row starts an entry even if
            # the name runs over several rows before its separator.
            current = Entry(r.page, [r], after_anchor=beside, anchor_how="baseline",
                            age_text=age_for(r))
            entries.append(current)
            pending_anchor = None
            prev = r
            continue
        if pending_anchor is not None and _below(pending_anchor, r):
            current = None
        elif pending_anchor is not None:
            pending_anchor = None   # a map-face label, not a pamphlet code line
        if pending_anchor is not None:
            current = Entry(r.page, [r], after_anchor=pending_anchor, age_text=age_for(r))
            entries.append(current)
            pending_anchor = None
        elif name_open and not gap_break:
            current.rows.append(r)
        elif anchored_open and last.all_bold and r.bold:
            # A bold head wrapping onto the next line ("coarse-" / "grained
            # member (Upper Miocene)"), not a heading.
            current.rows.append(r)
        elif column_jump and not _is_head_row(r) and not _is_heading(r):
            current.col_start = len(current.rows)
            current.rows.append(r)
        elif _is_heading(r, last.size if last is not None else None) and not _is_head_row(r):
            headings.append(r)
            last_heading_by_col.append(r)
            current = None
        elif _is_head_row(r):
            current = Entry(r.page, [r], age_text=age_for(r))
            entries.append(current)
        elif current is not None and current.after_anchor is not None and r.bold and not last.bold:
            # Bold after the regular-weight description: the next head, even
            # if its code reads as a word ("To  Ox Valley Tuff (Miocene)").
            current = Entry(r.page, [r], age_text=age_for(r))
            entries.append(current)
        elif anchored_open:
            current.rows.append(r)
        elif gap_break or (current is None) or \
                (new_block and not continuation and not page_continuation):
            current = Entry(r.page, [r], age_text=age_for(r))
            entries.append(current)
        else:
            if page_continuation and not continuation:
                current.col_start = len(current.rows)
            current.rows.append(r)
        prev = r
    return entries, anchors, headings


# --------------------------------------------------------------------------
# Code sets and matching
# --------------------------------------------------------------------------

class CodeSet:
    """Feature unit codes (archetype B), with optional unit names."""

    def __init__(self, names: dict[str, str | None]):
        self.raw = dict(names)
        self.by_norm: dict[str, str] = {normalize_code(c): c for c in names}
        self.by_fold: dict[str, list[str]] = defaultdict(list)
        self.family: dict[str, list[str]] = defaultdict(list)
        for c in names:
            n = normalize_code(c)
            self.by_fold[n.casefold()].append(n)
            m = re.match(r"^(.+?)\([A-Za-z0-9]{1,3}\)$", n)
            if m:
                self.family[m[1]].append(n)

    def name(self, norm: str) -> str | None:
        return self.raw.get(self.by_norm.get(norm, norm))

    def resolve_any(self, code: str) -> bool:
        return bool(self.resolve(code, None)[0] or self.family.get(code))

    def resolve(self, code: str, entry_name: str | None) -> tuple[str | None, str, float]:
        """Return (code_norm, method, confidence) or (None, ...)."""
        if code in self.by_norm:
            return code, "exact", 1.0
        folded = self.by_fold.get(code.casefold(), [])
        if len(folded) == 1:
            return folded[0], "casefold", 0.85
        fam = self.family.get(code, [])
        if fam:
            want = _name_tokens(entry_name, drop_generic=False)
            scored = sorted(((len(want & _name_tokens(self.name(c), drop_generic=False)), c)
                             for c in fam), reverse=True)
            if scored and scored[0][0] > 0 and (len(scored) == 1 or scored[0][0] > scored[1][0]):
                return scored[0][1], "family_by_name", 0.8
        return None, "unresolved", 0.0

    def by_name(self, entry_name: str | None, exclude: set[str]) -> str | None:
        """Unique code whose GIS name is contained in the entry name."""
        have = _name_tokens(entry_name)
        if not have:
            return None
        hits = []
        for norm, raw in self.by_norm.items():
            want = _name_tokens(self.raw.get(raw))
            if want and want <= have:
                hits.append(norm)
        # Several codes share the name (Qt1..Qt4 "Terrace Deposit"): ambiguous.
        names = {frozenset(_name_tokens(self.raw.get(self.by_norm[h]))) for h in hits}
        if len(hits) == 1 and hits[0] not in exclude and len(names) == 1:
            return hits[0]
        return None


@dataclass
class UnitRow:
    unit_code_raw: str | None
    unit_code_norm: str | None
    name: str | None
    age_text: str | None
    description: str
    page: int                       # 1-based
    bbox: list[float]
    extraction_confidence: float
    match_method: str
    verified: bool
    description_source: str = "pdf_text"


def _pair_score(a: Anchor, e: Entry) -> tuple[float, str] | None:
    h = e.head
    s = max(h.size, a.size)
    if a.page != e.page:
        return None
    # Legend box left of the entry's first lines.
    hgap = h.x0 - a.bbox[2]
    acy = (a.bbox[1] + a.bbox[3]) / 2
    if -2 <= hgap <= 8 * s and h.y0 - 0.5 * s <= acy <= h.y0 + 2.5 * s:
        return abs(acy - (h.y0 + s)) + 0.1 * hgap, "left"
    # Code on its own line right above the head.
    if a.standalone and a.bbox[3] <= h.y0 + 0.5 * s and h.y0 - a.bbox[1] <= 2.5 * s \
            and abs(a.bbox[0] - h.x0) <= 4 * s:
        return (h.y0 - a.bbox[1]), "above"
    return None


def extract_units(doc: pymupdf.Document, codes: CodeSet | None = None, *,
                  glyph_map: dict[str, str] | None = None, min_words: int = 6,
                  source: str = "pdf_text") -> tuple[list[UnitRow], dict]:
    """Extract DMU rows from an opened document. Returns (rows, report)."""
    gmap = {**GEOAGE_GLYPHS, **(glyph_map or {})}
    rows = drop_running_lines(read_rows(doc, gmap), [p.rect.height for p in doc])
    entries, anchors, _ = segment(rows, codes)
    entries = _gate_to_dmu(entries, rows, doc.page_count, required=codes is None)

    parsed = {}
    for e in entries:
        code, name, desc = e.split_head()
        parsed[id(e)] = (code, name, desc)
    def enough_words(e: Entry) -> bool:
        n = len(parsed[id(e)][2].split())
        # A code beside a bold head is strong evidence on its own: keep
        # short descriptions ("Conglomerate (fig. 11) and sandstone.").
        if e.after_anchor is not None and e.bold_head() is not None:
            return n >= 3
        return n >= min_words

    entries = [e for e in entries
               if enough_words(e)
               and (parsed[id(e)][1] or parsed[id(e)][0])
               and _prose_like(parsed[id(e)][2])]
    if codes is None:
        entries = _keep_house_style(entries)

    # Anchor -> entry, greedy by layout score, one anchor per entry.
    pairs = []
    for a in anchors:
        for e in entries:
            if e.after_anchor is not None and e.after_anchor is not a:
                continue
            if e.after_anchor is a:
                sc = (0.0, e.anchor_how)
            elif parsed[id(e)][1] or parsed[id(e)][0]:
                sc = _pair_score(a, e)
            else:
                sc = None
            if sc:
                pairs.append((sc[0], sc[1], id(a), a, e))
    pairs.sort(key=lambda p: p[0])
    entry_anchor: dict[int, tuple[Anchor, str]] = {}
    used: set[int] = set()
    for _, how, aid, a, e in pairs:
        if aid in used or id(e) in entry_anchor:
            continue
        entry_anchor[id(e)] = (a, how)
        used.add(aid)

    out: list[UnitRow] = []
    taken: dict[str, UnitRow] = {}
    leftovers: list[tuple[Entry, str | None, str]] = []
    for e in entries:
        inline, name, desc = parsed[id(e)]
        cands = []
        if inline:
            cands.append((inline, "inline", 0.95))
        if id(e) in entry_anchor:
            a, how = entry_anchor[id(e)]
            cands.append((a.raw, how, 0.9))
        row = None
        age = age_from_name(name) or e.age_text
        for raw, how, conf in cands:
            norm = normalize_code(raw)
            if codes is None:
                row = UnitRow(raw, norm, name, age, desc, e.page + 1, e.bbox,
                              round(conf * 0.8, 2), how, False, source)
                break
            resolved, method, mconf = codes.resolve(norm, name)
            if resolved:
                row = UnitRow(raw, resolved, name, age, desc, e.page + 1, e.bbox,
                              round(conf * mconf, 2), f"{how}/{method}", True, source)
                break
        if row is None:
            leftovers.append((e, name, desc))
            continue
        prior = taken.get(row.unit_code_norm)
        if prior is not None:
            # Same code twice: keep the better one, demote the other to review.
            loser = row if prior.extraction_confidence >= row.extraction_confidence else prior
            loser.extraction_confidence = min(loser.extraction_confidence, 0.5)
            loser.match_method += "/duplicate"
            if loser is prior:
                taken[row.unit_code_norm] = row
        else:
            taken[row.unit_code_norm] = row
        out.append(row)

    # Archetype B: name-only fallback for codes still missing.
    if codes is not None:
        for e, name, desc in leftovers:
            code = codes.by_name(name, set(taken))
            if code:
                r = UnitRow(None, code, name, age_from_name(name) or e.age_text, desc,
                            e.page + 1, e.bbox, 0.7, "name", True, source)
                taken[code] = r
                out.append(r)

    if source == "pdf_ocr":
        for r in out:
            r.extraction_confidence = round(r.extraction_confidence * 0.85, 2)

    report = _report(out, anchors, used, codes)
    return out, report


def drop_running_lines(rows: list[Row], heights: list[float]) -> list[Row]:
    """Drop running headers, footers and folios ("NEVADA BUREAU OF MINES AND
    GEOLOGY", "OPEN-FILE 2025-05", "15"): the same text, digits aside, at the
    same height in the top or bottom margin of at least a third of the pages
    (and 3+). Left in, they cut every description that runs over a page break.

    `heights` are the page heights. Short words ("the" starting the first
    line of many pages in word-per-line PDFs) never count.
    """
    if len(heights) < 3:
        return rows

    def key(r: Row):
        norm = re.sub(r"\d+", "#", _clean(r.text).lower())
        h = heights[r.page]
        in_margin = r.y0 < 0.1 * h or r.y0 > 0.88 * h
        if not in_margin or not ("#" in norm or len(norm) >= 4):
            return None
        return norm, round(r.y0 / 6)
    pages: dict = defaultdict(set)
    for r in rows:
        k = key(r)
        if k is not None:
            pages[k].add(r.page)
    need = max(3, len(heights) / 3)
    return [r for r in rows if len(pages.get(key(r), ())) < need]


def _keep_house_style(entries: list[Entry]) -> list[Entry]:
    """Archetype C: if the code-labelled heads are set in bold (NBMG, USGS
    pamphlets), drop entries whose head is regular weight. Those are lines
    of prose that happen to start with a code-like word ("Ely Limestone is
    commonly fractured ...")."""
    def head_bold(e: Entry) -> bool:
        # Skip a dash between the code and the name ("Zc – Metaconglomerate").
        lead = next((r for r in e.rows if not _LEAD_SEP_RE.fullmatch(r.text)), e.head)
        return lead.bold

    anchored = [e for e in entries if e.after_anchor is not None]
    if len(anchored) < 5 or sum(map(head_bold, anchored)) < 0.7 * len(anchored):
        return entries
    return [e for e in entries if head_bold(e)]


def _prose_like(text: str) -> bool:
    """Mostly words, not a run of numbers/labels ("80 5 87 9 10 84")."""
    toks = text.split()
    return bool(toks) and sum(t[:1].isalpha() for t in toks) >= 0.6 * len(toks)


def _gate_to_dmu(entries: list[Entry], rows: list[Row], npages: int,
                 required: bool = False) -> list[Entry]:
    """Pamphlets: keep entries between the DMU heading and the references.

    Compared in reading order (the order of `rows`), not by page and y: in
    a two-column pamphlet the right column of the heading's page is above
    the heading but after it.

    `required` (archetype C, no code list to check against): a multi-page
    document without a DMU heading is a report, not a DMU, and gives
    nothing. Otherwise its index, references and mine names come out as
    "units" (NBMG Bulletin 92: "Peg Leg Mine", "Kirk", "vada").
    """
    if npages <= 1:
        return entries
    order = {id(r): i for i, r in enumerate(rows)}
    start = next((i for i, r in enumerate(rows) if DMU_HEADING_RE.match(r.text.strip())
                  and r.text.strip().upper().startswith("DESCRIPTION")), None)
    if start is None:
        return [] if required else entries
    end = next((i for i, r in enumerate(rows)
                if i > start and END_HEADING_RE.match(r.text.strip())), len(rows))
    return [e for e in entries if start < order.get(id(e.head), -1) < end]


def _legend_orphans(anchors: list[Anchor], used: set[int], found: set[str]) -> list[str]:
    matched = [a for a in anchors if id(a) in used]
    out = set()
    for page in {a.page for a in matched}:
        col = [a for a in matched if a.page == page]
        s = max(a.size for a in col)
        x0, x1 = min(a.bbox[0] for a in col) - s, max(a.bbox[2] for a in col) + s
        y0, y1 = min(a.bbox[1] for a in col) - 6 * s, max(a.bbox[3] for a in col) + 6 * s
        for a in anchors:
            if (a.page == page and id(a) not in used and a.code not in found
                    and x0 <= a.bbox[0] and a.bbox[2] <= x1 and y0 <= a.bbox[1] <= y1):
                out.add(a.code)
    return sorted(out)


def _report(out: list[UnitRow], anchors: list[Anchor], used: set[int],
            codes: CodeSet | None) -> dict:
    found = [r.unit_code_norm for r in out if r.unit_code_norm]
    counts = defaultdict(int)
    for c in found:
        counts[c] += 1
    rep = {
        "units": len(out),
        "with_description": sum(1 for r in out if r.description),
        "duplicates": sorted(c for c, n in counts.items() if n > 1),
        # Legend boxes (labels in the same column as the matched ones) with
        # no description: the cross-check against the legend/CMU code list.
        "legend_labels_without_entry": _legend_orphans(anchors, used, set(found)),
        # Everything else is map-face labels, CMU chart, cross-section, ...
        "other_labels": sum(1 for a in anchors if id(a) not in used),
    }
    if codes is not None:
        expected = set(codes.by_norm)
        rep["expected"] = len(expected)
        rep["matched"] = len(expected & set(found))
        rep["coverage"] = round(rep["matched"] / len(expected), 3) if expected else None
        rep["missing"] = sorted(expected - set(found))
    return rep


# --------------------------------------------------------------------------
# OCR
# --------------------------------------------------------------------------

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def needs_ocr(path: Path) -> bool:
    """True for images, and for PDFs where most pages have no text layer.

    A pamphlet with a few figure-only pages (NBMG, 21-66 words) keeps its
    text layer: OCR would replace good text with worse.
    """
    if path.suffix.lower() in IMAGE_EXTS:
        return True
    with pymupdf.open(path) as doc:
        counts = page_word_counts(doc)
    return sum(c < MIN_WORDS_PER_PAGE for c in counts) * 2 > len(counts)


# Tesseract fallback: pages are rendered at OCR_DPI unless that would exceed
# OCR_MAX_PIXELS (a 58 x 42 in. NBMG plate drops to ~200 dpi).
OCR_DPI = 300
OCR_MAX_PIXELS = 100_000_000
# Map sheets (pages over SHEET_MIN_PT on both sides) are thresholded at
# SHEET_INK_LEVEL first: the map's colour fill turns white and only dark ink
# is left. Tesseract's own binarisation keeps the fill, and its layout
# analysis then garbles the legend (NBMG M76: "Qha3 Alluvium 3. Gravel and
# sand" read as "ies Mien S. Gieiel and bend nes").
SHEET_MIN_PT = 1000
SHEET_INK_LEVEL = 110


def ocr_to_pdf(path: Path, workdir: Path) -> Path:
    """Return a searchable copy of `path`: ocrmypdf if installed, else Tesseract."""
    exe = shutil.which("ocrmypdf")
    if exe is None:
        if shutil.which("tesseract") is None:
            raise RuntimeError("neither ocrmypdf nor tesseract is installed "
                               "(apt install ocrmypdf / tesseract-ocr)")
        return _tesseract_to_pdf(path, workdir)
    out = workdir / (path.stem + ".ocr.pdf")
    cmd = [exe, "--deskew", "--rotate-pages", "--force-ocr", "--output-type", "pdf",
           "--max-image-mpixels", "1000"]
    if path.suffix.lower() in IMAGE_EXTS:
        cmd += ["--image-dpi", "300"]
    cmd += [str(path), str(out)]
    log.info("OCR: %s", " ".join(cmd))
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return out


def _ocr_dpi(width_pt: float, height_pt: float) -> int:
    inches = (width_pt / 72) * (height_pt / 72)
    return max(72, min(OCR_DPI, int((OCR_MAX_PIXELS / inches) ** 0.5)))


def _ink_only(pix: "pymupdf.Pixmap") -> "pymupdf.Pixmap":
    """Grey pixmap -> black where darker than SHEET_INK_LEVEL, else white."""
    import numpy as np
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.stride)[:, :pix.w]
    ink = np.where(a > SHEET_INK_LEVEL, 255, 0).astype(np.uint8)
    return pymupdf.Pixmap(pymupdf.csGRAY, pix.w, pix.h, ink.tobytes(), False)


def _tesseract_to_pdf(path: Path, workdir: Path) -> Path:
    """Render each page and run `tesseract ... pdf` on it (no ocrmypdf or
    Ghostscript needed). Pages keep their size in points, so bboxes stay
    comparable to the source PDF's."""
    out = workdir / (path.stem + ".ocr.pdf")
    merged = pymupdf.open()
    with pymupdf.open(path) as src:
        for i, page in enumerate(src):
            dpi = _ocr_dpi(page.rect.width, page.rect.height)
            png = workdir / f"p{i}.png"
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
            if min(page.rect.width, page.rect.height) > SHEET_MIN_PT:
                pix = _ink_only(pix)
            pix.set_dpi(dpi, dpi)
            pix.save(png)
            del pix
            base = workdir / f"p{i}"
            cmd = ["tesseract", str(png), str(base), "--dpi", str(dpi), "-l", "eng", "pdf"]
            log.info("OCR page %d of %s at %d dpi", i + 1, path.name, dpi)
            subprocess.run(cmd, check=True, capture_output=True, text=True)
            png.unlink()
            with pymupdf.open(f"{base}.pdf") as ocr:
                merged.insert_pdf(ocr)
    merged.save(out)
    merged.close()
    return out


def extract_file(path: Path, codes: CodeSet | None = None, *,
                 glyph_map: dict[str, str] | None = None,
                 allow_ocr: bool = True) -> tuple[list[UnitRow], dict]:
    path = Path(path)
    source = "pdf_text"
    with tempfile.TemporaryDirectory(prefix="dmu_") as tmp:
        target = path
        if allow_ocr and needs_ocr(path):
            target = ocr_to_pdf(path, Path(tmp))
            source = "pdf_ocr"
        with pymupdf.open(target) as doc:
            rows, report = extract_units(doc, codes, glyph_map=glyph_map, source=source)
    report["description_source"] = source
    return rows, report


# --------------------------------------------------------------------------
# Inputs and outputs
# --------------------------------------------------------------------------

NAME_COLUMNS = ("Formation_Name", "MAPUNITS", "UnitName", "MapUnitNam", "Name",
                "GLG_NAME", "FORMATION_", "unitname", "name")


def codes_from_gis(src: str, layer: str | None, code_col: str,
                   name_col: str | None = None) -> CodeSet:
    import pyogrio
    df = pyogrio.read_dataframe(src, layer=layer, read_geometry=False)
    if name_col is None:
        name_col = next((c for c in NAME_COLUMNS if c in df.columns), None)
    names: dict[str, str | None] = {}
    for _, r in df.iterrows():
        c = r[code_col]
        if c is None or str(c).strip() == "":
            continue
        names.setdefault(str(c).strip(), str(r[name_col]) if name_col else None)
    return CodeSet(names)


PREFER_RE = re.compile(r"pamphlet|text|booklet|explanation|plate", re.I)
DOC_EXTS = {".pdf"} | IMAGE_EXTS
# A zip with no archive_member manifest is downloaded to list it, up to this size.
MAX_UNLISTED_ZIP_BYTES = 500 * 1024**2
# Archetype C: fewer unverified units than this from the best sibling is
# treated as no DMU, and nothing is written.
MIN_UNVERIFIED_UNITS = 3


def _doc_path(r: dict) -> str:
    return (r.get("member") or r.get("storage_key") or r.get("url") or "").split("?")[0]


def rank_sibling_docs(refs: list[dict]) -> list[dict]:
    """PDF/image siblings, preferred names first (pamphlet|text|...).

    A ref with a `member` key stands for that file inside the ref's zip
    (NBMG ships `m188_text.pdf` and `m188_plate.pdf` in one `m188.zip`).
    """
    def ext(r):
        return Path(_doc_path(r)).suffix.lower()
    docs = [r for r in refs if ext(r) in DOC_EXTS
            or (not r.get("member") and (r.get("file_type") or "").lower() == "pdf")]

    def key(r):
        hint = f"{r.get('anchor_text') or ''} {Path(r.get('member') or r.get('url') or '').name}"
        return (0 if PREFER_RE.search(hint) else 1, 0 if ext(r) == ".pdf" else 1)
    return sorted(docs, key=key)


def _is_zip(r: dict) -> bool:
    return (Path((r.get("storage_key") or "").split("?")[0]).suffix.lower() == ".zip"
            or (r.get("file_type") or "").lower() == "zip")


def _zip_name(zf: zipfile.ZipFile, member: str) -> str:
    """The zip entry for an archive_member path (relative to where ingest
    expanded the zip); by unique file name if the spelling differs."""
    names = zf.namelist()
    if member in names:
        return member
    same = [n for n in names if Path(n).name == Path(member).name]
    if len(same) == 1:
        return same[0]
    raise KeyError(f"{member} not in zip")


def archive_docs(ref: dict, paths: list[str]) -> list[dict]:
    """One doc per PDF/image member of a zip ref. Members of nested archives
    (`<name>_unz/...` in archive_member) are not in the outer zip; skip them."""
    return [{**ref, "member": p} for p in paths
            if "_unz/" not in p and not p.endswith("/") and Path(p).suffix.lower() in DOC_EXTS]


def write_review_queue(rows: list[UnitRow], path: Path, *, context: dict) -> int:
    pending = [r for r in rows if r.extraction_confidence < REVIEW_THRESHOLD]
    if not pending:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="") as fh:
        fields = list(context) + list(asdict(pending[0]))
        w = csv.DictWriter(fh, fieldnames=fields)
        if new:
            w.writeheader()
        for r in pending:
            d = asdict(r)
            d["bbox"] = json.dumps(d["bbox"])
            w.writerow({**context, **d})
    return len(pending)


def source_locator(filereference_id, r: UnitRow, member: str | None = None) -> dict:
    """Where a row came from: the file, the PDF inside it if it is a zip,
    the 1-based page and the bbox in PDF points."""
    loc = {"filereference_id": str(filereference_id)}
    if member:
        loc["member"] = member
    loc.update({"page": r.page, "bbox": r.bbox, "match_method": r.match_method,
                "verified": r.verified})
    return loc


def best_per_code(rows: list[UnitRow]) -> list[UnitRow]:
    """One row per code: the most confident, the first on a tie. map_unit
    holds one row per (dataset, code, source), so writing a demoted
    duplicate after its better twin would replace it (OF 2025-02 describes
    Op, Cn, Cd and Cpc twice, for the upper and the lower plate)."""
    best: dict[str, UnitRow] = {}
    for r in rows:
        if not r.unit_code_norm:
            continue
        cur = best.get(r.unit_code_norm)
        if cur is None or r.extraction_confidence > cur.extraction_confidence:
            best[r.unit_code_norm] = r
    keep = {id(r) for r in best.values()}
    return [r for r in rows if id(r) in keep]


def write_map_units(conn, dataset_id, filereference_id, rows: list[UnitRow],
                    member: str | None = None) -> int:
    """Upsert rows into map_unit (#3). Needs the #3 migration applied.

    `member` names the PDF inside a zip filereference.
    """
    from sqlalchemy import text
    if conn.execute(text("SELECT to_regclass('map_unit')")).scalar() is None:
        raise RuntimeError("map_unit table missing: apply the #3 migration first")
    n = 0
    for r in best_per_code(rows):
        conn.execute(text("""
            INSERT INTO map_unit (dataset_id, unit_code_raw, unit_code_norm, unit_code_fold,
                                  name, age_text,
                                  description, description_source, source_filereference_id,
                                  source_locator, extraction_confidence)
            VALUES (:dataset_id, :raw, :norm, :fold, :name, :age, :descr, :src, :frid,
                    CAST(:loc AS jsonb), :conf)
            ON CONFLICT (dataset_id, unit_code_norm, description_source) DO UPDATE
               SET unit_code_raw = EXCLUDED.unit_code_raw, name = EXCLUDED.name,
                   age_text = EXCLUDED.age_text, description = EXCLUDED.description,
                   source_filereference_id = EXCLUDED.source_filereference_id,
                   source_locator = EXCLUDED.source_locator,
                   extraction_confidence = EXCLUDED.extraction_confidence,
                   updated_at = NOW()
        """), {
            "dataset_id": dataset_id, "raw": r.unit_code_raw or r.unit_code_norm,
            "norm": r.unit_code_norm, "fold": fold_unit_code(r.unit_code_norm), "name": r.name, "age": r.age_text,
            "descr": r.description, "src": r.description_source, "frid": filereference_id,
            "loc": json.dumps(source_locator(filereference_id, r, member)),
            "conf": r.extraction_confidence,
        })
        n += 1
    return n


def _codes_from_dataset(conn, s3, bucket, dataset_id, workdir: Path) -> CodeSet | None:
    """Distinct unit codes (and names) from the dataset's feature parquet."""
    from sqlalchemy import text
    import pandas as pd
    row = conn.execute(text("SELECT s3_feature_key, unit_column FROM dataset WHERE id = :id"),
                       {"id": dataset_id}).mappings().first()
    if not row or not row["s3_feature_key"] or not row["unit_column"]:
        return None
    local = workdir / "features.parquet"
    s3.download_file(bucket, row["s3_feature_key"], str(local))
    attrs = pd.read_parquet(local, columns=["attrs"])["attrs"].map(json.loads)
    col = row["unit_column"]
    names: dict[str, str | None] = {}
    for a in attrs:
        c = a.get(col)
        if c in (None, ""):
            continue
        name_col = next((k for k in NAME_COLUMNS if k in a), None)
        names.setdefault(str(c).strip(), a.get(name_col) if name_col else None)
    return CodeSet(names) if names else None


def run_dataset(dataset_id: str, *, review_csv: Path, allow_ocr: bool = True) -> dict:
    import boto3
    from dotenv import load_dotenv
    from sqlalchemy import create_engine, text
    load_dotenv()
    connection, bucket = os.getenv("CONNECTION_STRING"), os.getenv("BUCKET_NAME")
    if not (connection and bucket):
        raise SystemExit("CONNECTION_STRING and BUCKET_NAME env vars are required")
    profile = os.getenv("AWS_PROFILE")
    s3 = (boto3.Session(profile_name=profile) if profile else boto3.Session()).client("s3")
    engine = create_engine(connection)

    with engine.connect() as conn:
        refs = [dict(r) for r in conn.execute(text("""
            SELECT DISTINCT fr.id, fr.url, fr.storage_key, fr.file_type, fr.file_size,
                   df.anchor_text
              FROM dataset_file df JOIN filereference fr ON fr.id = df.filereference_id
             WHERE df.dataset_id = :did AND fr.status = 'downloaded'
               AND fr.storage_key IS NOT NULL
        """), {"did": dataset_id}).mappings()]
        zip_ids = [r["id"] for r in refs if _is_zip(r)]
        manifest: dict = defaultdict(list)
        if zip_ids:
            for fid, path in conn.execute(text("""
                SELECT filereference_id, path FROM archive_member
                 WHERE filereference_id = ANY(:ids)
            """), {"ids": zip_ids}):
                manifest[fid].append(path)

    with tempfile.TemporaryDirectory(prefix="dmu_ds_") as tmp:
        work = Path(tmp)
        zips: dict = {}

        def local_zip(ref) -> Path:
            if ref["id"] not in zips:
                zips[ref["id"]] = work / f"{ref['id']}.zip"
                s3.download_file(bucket, ref["storage_key"], str(zips[ref["id"]]))
            return zips[ref["id"]]

        candidates = []
        for ref in refs:
            if not _is_zip(ref):
                candidates.append(ref)
            elif ref["id"] in manifest:
                candidates += archive_docs(ref, manifest[ref["id"]])
            elif (ref.get("file_size") or 0) <= MAX_UNLISTED_ZIP_BYTES:
                with zipfile.ZipFile(local_zip(ref)) as zf:
                    candidates += archive_docs(ref, zf.namelist())
        docs = rank_sibling_docs(candidates)
        if not docs:
            return {"dataset_id": dataset_id, "status": "skipped", "reason": "no PDF/image sibling"}

        with engine.connect() as conn:
            codes = _codes_from_dataset(conn, s3, bucket, dataset_id, work)
        best = None
        for i, ref in enumerate(docs):
            local = work / f"{i}_{Path(_doc_path(ref)).name}"
            try:
                if ref.get("member"):
                    with zipfile.ZipFile(local_zip(ref)) as zf, \
                            zf.open(_zip_name(zf, ref["member"])) as src, local.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                else:
                    s3.download_file(bucket, ref["storage_key"], str(local))
                rows, report = extract_file(local, codes, allow_ocr=allow_ocr)
            except Exception as e:  # one bad sibling must not stop the others
                log.warning("ref %s %s failed: %s", ref["id"], ref.get("member") or "", e)
                continue
            finally:
                local.unlink(missing_ok=True)
            score = report.get("matched", len(rows))
            log.info("dataset %s: %s gave %d units", dataset_id, Path(_doc_path(ref)).name, score)
            if best is None or score > best[0]:
                best = (score, ref, rows, report)
        if best is None:
            return {"dataset_id": dataset_id, "status": "failed", "reason": "no readable sibling"}
        _, ref, rows, report = best
        member = ref.get("member")
        coded = sum(1 for r in rows if r.unit_code_norm)
        if codes is None and coded < MIN_UNVERIFIED_UNITS:
            # Archetype C: a label or two off a map sheet ("Dike", "B'") is
            # not a DMU. Leave earlier rows alone too.
            return {"dataset_id": dataset_id, "status": "skipped",
                    "reason": f"best sibling gave {coded} unverified unit(s); no DMU found",
                    "filereference_id": str(ref["id"]), "member": member}
        with engine.begin() as conn:
            pruned = prune_pdf_units(conn, dataset_id, rows)
            written = write_map_units(conn, dataset_id, ref["id"], rows, member)
        queued = write_review_queue(rows, review_csv, context={
            "dataset_id": dataset_id, "filereference_id": str(ref["id"]), "member": member or ""})
    return {"dataset_id": dataset_id, "filereference_id": str(ref["id"]), "member": member,
            "written": written, "pruned": pruned, "queued_for_review": queued, **report}


def prune_pdf_units(conn, dataset_id, rows: list[UnitRow]) -> int:
    """Drop this dataset's PDF-derived rows that the new extraction no longer
    produces (a re-run after an extractor fix). Other sources are untouched."""
    from sqlalchemy import text
    keep = sorted({r.unit_code_norm for r in rows if r.unit_code_norm})
    return conn.execute(text("""
        DELETE FROM map_unit
         WHERE dataset_id = :did AND description_source IN ('pdf_text', 'pdf_ocr')
           AND NOT (unit_code_norm = ANY(:keep))
    """), {"did": dataset_id, "keep": keep}).rowcount


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", nargs="?", help="local PDF or image")
    ap.add_argument("--dataset-id", action="append",
                    help="process a dataset's sibling PDFs from the DB (repeatable)")
    ap.add_argument("--gis", help="vector source with the feature unit codes (archetype B)")
    ap.add_argument("--layer")
    ap.add_argument("--code-col")
    ap.add_argument("--name-col")
    ap.add_argument("--codes", help="comma-separated code list instead of --gis")
    ap.add_argument("--glyph-map", help='JSON object of extra GeoAge glyphs, e.g. {"_": "PC"}')
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument("--out", help="write rows + report as JSON here (default: stdout)")
    ap.add_argument("--review-csv", type=Path, default=DEFAULT_REVIEW_CSV)
    args = ap.parse_args(argv)

    if args.dataset_id:
        for did in args.dataset_id:
            result = run_dataset(did, review_csv=args.review_csv, allow_ocr=not args.no_ocr)
            print(json.dumps(result, indent=2, default=str), flush=True)
        return 0
    if not args.path:
        ap.error("path or --dataset-id is required")

    codes = None
    if args.gis:
        if not args.code_col:
            ap.error("--gis needs --code-col")
        codes = codes_from_gis(args.gis, args.layer, args.code_col, args.name_col)
    elif args.codes:
        codes = CodeSet({c.strip(): None for c in args.codes.split(",") if c.strip()})
    glyphs = json.loads(args.glyph_map) if args.glyph_map else None

    rows, report = extract_file(Path(args.path), codes, glyph_map=glyphs,
                                allow_ocr=not args.no_ocr)
    queued = write_review_queue(rows, args.review_csv, context={"file": args.path})
    report["queued_for_review"] = queued
    payload = json.dumps({"report": report, "units": [asdict(r) for r in rows]}, indent=2)
    if args.out:
        Path(args.out).write_text(payload)
        print(json.dumps(report, indent=2))
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
