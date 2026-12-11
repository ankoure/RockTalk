"""Extract map-unit descriptions from PDF map sheets, pamphlets, and scans (#6).

For archetype B (GIS without descriptions) and C (document or image only)
the Description of Map Units (DMU) exists only in a PDF: the legend column
of a single huge map sheet, or the prose DMU of a separate pamphlet.

Pipeline, per document:

1. Read the text layer with PyMuPDF (``get_text("dict")``). Spans in an FGDC
   GeoAge font are mapped through the glyph table first, so the Triassic
   glyph ``^`` becomes ``TR`` before any code matching. A page whose own
   space characters are split further by PyMuPDF's gap-based spaces ("Hum m
   oc ky") is read with those inhibited. The text layer goes first; a
   document with a page under ``MIN_WORDS_PER_PAGE`` words goes through
   ``ocrmypdf`` when the text gives no units, or has no text layer at all.
2. Group lines into *rows* (one baseline) and rows into *entries*. An entry
   starts at a head row (``Name - text``, ``NAME⎯text``, ``NAME: text``,
   ``CODE - text``, or a bold name followed by plain text, ``**Peat and
   Muck.** Isolated, ...``), after a standalone code line, or after a
   paragraph gap. A row that carries on a sentence of the entry above is
   not a head. Short all-caps/bold rows with no separator, and title-case
   age rows ("Holocene/Pleistocene"), are headings (ages, groups).
3. Find *anchors*: short isolated labels that look like unit codes (B: in
   the feature code set; C: match ``CODE_RE``). An anchor is tied to an
   entry only by layout:

   - ``left``:     a legend box label just left of the entry's first lines
                   (SDGS, NDGS map sheets), or centred on a taller entry
                   (Michigan GS sheets); leftover labels in the same box
                   column next to an entry share it (``shared``, Qt1-Qt3
                   beside one terrace description), and an entry with no
                   name pairs only with a label in a legend column
                   (``left_unnamed``);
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
   marked unverified, and a label must line up with another paired label
   (a legend column), which keeps map-face labels out. B mode also reads
   age symbols drawn in a text font (``C-dh`` -> ``Cdh``, ``PlMowc`` ->
   ``IPMowc``) and labels naming several units, which share the entry's
   text: lists (``Qae, Qaeo``), ranges (``Qat2-7``, ``Qat2 to Qat12``) and
   stacked box labels read as one word (``QlgpQlgbp``) (UGS, #16).
5. B mode: a sub-unit described inside its parent's entry (``... graywacke.
   Xgwda - Dark greenish-gray ...``) is split out, and a group head with no
   text of its own (``... Formation, undifferentiated``) takes its indented
   members' descriptions (SDGS sheets, #34). Parenthesised members the
   document doesn't describe (``Qms(Jn)``) take their parent's text
   (``Qms``), and where the box column and the text layout each read units
   the other misses, the result has both (#16). A head set on rows of its
   own is split from the paragraph below it; a composite's first member
   paragraph goes to the unit the GIS names so, and heads stacked over one
   paragraph share it (MBMG, #26).
6. Legend-box columns (#23) win when they describe more units, or (B) as
   many when the text pass gave a unit another's text. Box labels drawn as
   glyph outlines (OGS, #24) are OCR'd in B mode only.

Documents that bookmark every unit skip all of that: in the NPS GRI map
document (#41) each ``CODE - Name (Age)`` outline entry gives the code, name
and age, and the unit's text runs to the next bookmark. ``extract_file``
tries the outline first; see ``extract_outline_units``.

5. Optionally (``--llm``), when the rules leave a document mostly unread,
   ask Claude for the legend entries as line ids (``pdf_dmu_llm.py``) and
   add the codes the rules missed as ``llm_extracted`` rows.

Rows carry ``extraction_confidence``; rows under ``REVIEW_THRESHOLD`` go to
the review queue CSV.

Usage (OCR needs ``uv run --group ocr`` and the tesseract binary)::

    # Local file, archetype B, codes from the GIS layer
    python rocktalk/descriptions/extract_pdf_dmu.py sheet.pdf --gis Jolly.gdb \\
        --layer Jolly_Geology --code-col Formation_Symbol \\
        --name-col Formation_Name --out units.json

    # NPS GRI map document, checked against the <park>unit table
    python rocktalk/descriptions/extract_pdf_dmu.py dino_geology.pdf --gis dino_geology.gdb \\
        --layer dinounit --code-col GLG_SYM --out units.json

    # Local file, archetype C
    python rocktalk/descriptions/extract_pdf_dmu.py Hickson_24K_sg.pdf --out units.json

    # From the database: sibling PDFs of a dataset via the dataset_file view,
    # and the PDFs inside its zips; the one matching the most codes is kept
    python rocktalk/descriptions/extract_pdf_dmu.py --dataset-id <uuid> [--dataset-id <uuid> ...] [--dry-run]

    # Every dataset with a PDF/image sibling and no description yet;
    # resumable through review/pdf_dmu_runs.jsonl
    python rocktalk/descriptions/extract_pdf_dmu.py --all [--limit N] [--dry-run]

    # Plus the LLM for documents the rules leave mostly unread
    python rocktalk/descriptions/extract_pdf_dmu.py --all --llm auto --llm-backend claude-code

    # Every ingested dataset whose unit codes are under 90% described and
    # that has no PDF rows yet, optionally for one publisher (#14); OCR takes
    # minutes a sheet, so run disjoint --shard K/N workers in parallel
    python rocktalk/descriptions/extract_pdf_dmu.py --needs-descriptions \\
        --publisher "U.S. Geological Survey" [--min-rate 0.9] [--limit N] [--shard K/N]

    # Every dataset with no GIS to ingest but a downloaded document (its units
    # can only come from the PDFs), for one publisher (#23)
    python rocktalk/descriptions/extract_pdf_dmu.py --pdf-only \\
        --publisher "Illinois State Geological Survey"
"""

from __future__ import annotations

import argparse
import csv
import functools
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pymupdf

if __package__ in (
    None,
    "",
):  # run as rocktalk/descriptions/extract_pdf_dmu.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connect
import s3_cache
from descriptions.ocr import tesseract
from units.unit_codes import (
    AAA_GEOLOGY_FONT_MAP,
    AAA_GEOLOGY_FONT_RE,
    AGES_FONT_MAP,
    AGES_FONT_RE,
    CGS_CODE_GLYPHS,
    CGS_GEOAGE_GLYPHS,
    GEOAGE_FONT_MAP,
    GEOLOGIC_AGE_FONT_MAP,
    GEOLOGIC_AGE_FONT_RE,
    STRATAGEM_AGE_FONT_MAP,
    STRATAGEM_FONT_RE,
    expand_glyphs,
    fold_unit_code,
    normalize_unit_code,
    unit_value,
)

log = logging.getLogger("extract_pdf_dmu")
# pdf_dmu_llm imports this module by name; run as a script, make that name
# resolve to this copy rather than a second one.
sys.modules.setdefault("descriptions.extract_pdf_dmu", sys.modules[__name__])

MIN_WORDS_PER_PAGE = 50
REVIEW_THRESHOLD = 0.7
# Widest gap between a legend box label and its entry, in font sizes.
LEFT_GAP = 10
DEFAULT_REVIEW_CSV = (
    Path(__file__).resolve().parents[2] / "review" / "pdf_dmu_queue.csv"
)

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
    "\x1e": "IP",  # Pennsylvanian: "\x1ee Ely Limestone"
    "\x1f": "C",  # Cambrian: "\x1fpc Pole Canyon Limestone"
}


# USGS sheets and pamphlets of the 1990s and 2000s set age symbols in
# Universal-PiVariant (Oasis Valley SIM 2957, Yucca Mountain I-2755, OF
# 99-130). The PDFs embed a subset, and each subset numbers its glyphs anew:
# the Cambrian symbol is '\x02' on the SIM 2957 sheet, 'e' in its pamphlet
# and '\x01' on I-2755, while 'a' is the Proterozoic symbol on OF 99-130.
# So there is no table. With feature codes to check against, a glyph is read
# as the age prefix that turns the letters after it into GIS codes
# (:func:`learn_pi_glyphs`), and kept under ``PI_KEY + glyph`` in the glyph
# map. A glyph that isn't learned is left as it is.
PI_FONT_RE = re.compile(r"universal-?pi|pivariant", re.I)
PI_KEY = "pi:"
# Age prefixes GIS codes are typed with where the sheet prints a symbol.
PI_PREFIXES = ("C", "TR", "Tr", "IP", "PP", "P", "pC", "PC", "Pz", "Mz", "Cz", "Z")
_PI_TAIL_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")


def _is_age_glyph_font(font: str) -> bool:
    return bool(GEOAGE_FONT_RE.search(font) or PI_FONT_RE.search(font))


def learn_pi_glyphs(doc: pymupdf.Document, codes: "CodeSet | None") -> dict[str, str]:
    """``{PI_KEY + glyph: prefix}`` for the Universal-Pi age glyphs of
    ``doc``, read off the feature codes.

    Each glyph is followed by the rest of a unit label ('\x02' + 'bbl').
    A prefix is taken when it makes GIS codes of at least two different
    labels, or of the only one the glyph has, and of more labels than any
    other prefix does. Without feature codes nothing is learned."""
    if codes is None:
        return {}
    tails: dict[str, set[str]] = defaultdict(set)
    for page in doc:
        if not any(PI_FONT_RE.search(f[3] or "") for f in page.get_fonts()):
            continue
        for block in page.get_text("dict").get("blocks", ()):
            for line in block.get("lines", ()):
                spans = line["spans"]
                for i, sp in enumerate(spans[:-1]):
                    g = sp["text"].strip()
                    if len(g) != 1 or not PI_FONT_RE.search(sp["font"]):
                        continue
                    m = _PI_TAIL_RE.match(spans[i + 1]["text"])
                    if m and not PI_FONT_RE.search(spans[i + 1]["font"]):
                        tails[g].add(m[0])
    out: dict[str, str] = {}
    for g, seen in tails.items():
        hits = sorted(
            (
                (sum(normalize_code(p + t) in codes.by_norm for t in seen), p)
                for p in PI_PREFIXES
            ),
            reverse=True,
        )
        (best, prefix), (second, _) = hits[0], hits[1]
        if best > second and (best >= 2 or (best == 1 and len(seen) == 1)):
            out[PI_KEY + g] = prefix
    return out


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
# underscore suffix (Qap1_FC) or parenthesised suffix (tlx(e)), and an
# optional query mark or prime.
_CODE_CORE = r"[A-Za-z][A-Za-z0-9]{0,6}(?:_[A-Za-z0-9]{1,4})?"
CODE_RE = re.compile(_CODE_CORE + r"(?:\([A-Za-z0-9]{1,3}\))?[?']?")

# Separators between a unit name and its description. '--' is the typed em
# dash of MBMG reports ("Travertine deposit (Pleistocene) -- Deposits of").
_SEP = r"(?:\s+[-–—]\s+|\s*[⎯—]\s*|\s*-{2,3}\s*|:\s+)"
# Separators that rarely occur in running prose: after one, a sentence-case
# name ("Compound and complex barchan dunes⎯") still makes a head row.
_DASH_SEPS = ("⎯", "—", "--", "---")
# A sentence end inside a would-be unit name ("matrix. Xed"), but not an
# abbreviation ("St. Peter", "Mt. Coolidge").
_SENTENCE_END_RE = re.compile(r"[a-z]{2,}[.;]\s+\S")
# "Metachert - Xc": a name, then a feature code (B mode checks the code).
_TRAILING_CODE_RE = re.compile(rf"^(?P<name>.+?){_SEP}(?P<code>\S{{1,10}})$")
_HEAD_RE = re.compile(
    rf"^(?P<name>[A-Z(].{{0,400}}?)(?P<sep>{_SEP})(?P<rest>.*)$", re.S
)
_INLINE_CODE_RE = re.compile(rf"^(?P<code>\S{{1,10}}){_SEP}(?P<rest>.*)$", re.S)
# "edp  Parabolic dunes⎯" (two spaces) or "agp SANDY SILT, ..." (caps name).
_CODE_THEN_NAME_RE = re.compile(
    r"^(?P<code>\S{1,10})(?:\s{2,}(?P<rest>[A-Z].*)|\s(?P<caps>[A-Z]{3,}\b.*))$", re.S
)

# A box-labelled head that ends its name with a full stop.
_DOT_HEAD_RE = re.compile(r"^(?P<name>[A-Z][^.;:]{1,80}?)\.\s+(?P<rest>\S.*)$", re.S)
# ... unless the stop closes an abbreviation: "St. Peter Sandstone—Massive
# ...", "St. Mary's terrace", "Mt. Simon Sandstone" (MGS sheets, #19).
_ABBREV_END_RE = re.compile(r"(?:^|\s)(?:St|Ste|Mt|Mts|Ft|Pt)$")
_BOX_PREFIX_RE = re.compile(
    rf"^[|\[(]?\s*(?P<code>{_CODE_CORE})\s*[|\])]?\s+(?P<rest>[A-Z].*)$"
)
_MULTI_PREFIX_RE = re.compile(
    rf"^(?P<code>{_CODE_CORE}(?:\s*(?:,|&|\band\b|\bto\b|[-–])\s*{_CODE_CORE}){{1,5}})\s+(?P<rest>[A-Z].*)$"
)
# A head-row code whose subscript is set off by a space: "Qat 1 Alluvial
# terrace deposit, youngest - Deposits ..." (MBMG 271, 506, 509). Only taken
# when the joined code is a feature code: "Unit 1 Sand" is prose.
_SPACED_DIGIT_PREFIX_RE = re.compile(
    r"^(?P<code>[A-Za-z][A-Za-z0-9]{0,6} \d{1,2})\s+(?P<rest>[A-Z].*)$"
)
_STOP = {"of", "and", "in", "the", "to", "&", "or", "on", "with", "near", "at"}
_GENERIC = {
    "formation",
    "member",
    "group",
    "unit",
    "units",
    "deposit",
    "deposits",
    "beds",
    "bed",
    "of",
    "and",
    "in",
    "the",
    "to",
    "&",
}

# Rank words a member's GIS name and its DMU head spell differently: "lower
# part" for "Lower unit", "upper part (... Mbrs)" for "Upper members".
_RANK_WORDS = {"part", "parts", "members", "formations", "mbr", "mbrs", "fm"}

AGE_RE = re.compile(
    r"\b(HOLOCENE|PLEISTOCENE|PLIOCENE|MIOCENE|OLIGOCENE|EOCENE|PALEOCENE|"
    r"QUATERNARY|TERTIARY|NEOGENE|PALEOGENE|CRETACEOUS|JURASSIC|TRIASSIC|"
    r"PERMIAN|PENNSYLVANIAN|MISSISSIPPIAN|DEVONIAN|SILURIAN|ORDOVICIAN|"
    r"CAMBRIAN|PRECAMBRIAN|(?:NEO|MESO|PALEO)?PROTEROZOIC|(?:NEO|MESO|PALEO|EO)?ARCHEAN|"
    r"ANTHROPOCENE|WISCONSIN\w*|PALEOZOIC|MESOZOIC|CENOZOIC|"
    r"ILLINOIAN|SANGAMON\w*|YARMOUTH\w*|HUDSON|EPISODE)\b",
    re.I,
)
_AGE_COMPACT_RE = re.compile(AGE_RE.pattern.replace(r"\b", ""), re.I)
DMU_HEADING_RE = re.compile(
    r"^(DESCRIPTION OF (THE )?((MAP|ROCK|GEOLOGIC) )?UNITS|EXPLANATION|CORRELATION OF MAP UNITS)\b",
    re.I,
)
END_HEADING_RE = re.compile(r"^(REFERENCES( CITED)?|SELECTED REFERENCES)\b", re.I)


def _title_like(name: str) -> bool:
    """True for unit names ("Terrace deposit 3", "ALLUVIUM", "LAK Member").

    Rejects ordinary prose ("Average formation thickness of 600 ft").
    """
    if name.count("(") != name.count(")"):
        return False  # "Nebraska)⎯..." is the tail of a longer head
    words = re.sub(r"\([^)]*\)", " ", name).split()
    if not words or len(words) > 10:
        return False
    if name.isupper():
        return True
    lower_content = [w for w in words if w[0].islower() and w.lower() not in _STOP]
    # Allow one lowercase word: "Terrace deposit 3", "Landslide deposit".
    return len(lower_content) <= 1 and words[0][0].isupper()


def _caps_row(text: str) -> bool:
    """A row set in capitals ("UNDIVIDED (CAMBRIAN)"), digits aside."""
    letters = re.sub(r"[^A-Za-z]", "", text)
    return len(letters) >= 3 and letters.isupper()


def _name_like(text: str) -> bool:
    """Looser than _title_like, for separator-less heads next to a code box:
    "Platte River Alluvium, recent braided channel belt (late Holocene)"."""
    t = _clean(text)
    return (
        bool(t)
        and t[0].isupper()
        and len(t.split()) <= 14
        and not t.endswith(".")
        and ";" not in t
        and not re.search(r"[a-z]{2}\.\s+[A-Z]", t)
    )  # "Flood channel. Channels ..."


def _name_tokens(name: str | None, *, drop_generic: bool = True) -> set[str]:
    if not name:
        return set()
    # Bracketed text is not the name, nor is a bracket the head leaves open
    # ("Moenave Formation ... of Kayenta Formation (Lower Jurassic").
    name = re.sub(r"\([^)]*(\)|$)", " ", name)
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
    bold: bool  # first non-blank span is bold
    all_bold: bool
    # Leading bold run of ``text`` ("Peat and Muck." in "**Peat and Muck.**
    # Isolated, ..."); empty when the row does not start bold.
    bold_prefix: str = ""
    label: bool = False  # a box label split off its line (_split_label)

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


@dataclass
class Anchor:
    page: int
    raw: str
    code: str
    bbox: tuple[float, float, float, float]
    size: float
    standalone: bool  # alone on its baseline (pamphlet style)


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
    sub_anchors: list[Anchor] = field(
        default_factory=list
    )  # other boxes beside the text

    @property
    def head(self) -> Row:
        return self.rows[0]

    @property
    def bbox(self) -> list[float]:
        rows = [r for r in self.rows if r.page == self.page]
        return [
            round(min(r.x0 for r in rows), 1),
            round(min(r.y0 for r in rows), 1),
            round(max(r.x1 for r in rows), 1),
            round(max(r.y1 for r in rows), 1),
        ]

    @property
    def text(self) -> str:
        return _join_lines(r.text for r in self.rows)

    def bold_head(self) -> tuple[str, str, bool] | None:
        """(name, rest, closed) when the name is set in bold and the
        description is not: "**Peat and Muck.** Isolated, ...". The bold run
        may wrap over all-bold rows ("**Sand and Gravel – Collapse and Debris
        Flow** / **Deposits.** Unit ranges ..."). ``closed``: the run ends in
        punctuation or a separator, so it is the whole name."""
        parts: list[str] = []
        for i, r in enumerate(self.rows):
            t, p = r.text.strip(), r.bold_prefix.strip()
            if not parts:
                # "Zc – Metaconglomerate ... – Mylonitic ...": a dash between
                # the code label and the name (NBMG M184).
                m = _LEAD_SEP_RE.match(t)
                if m and not t[m.end() :].strip():
                    continue
                if m and p[: m.end()] == t[: m.end()]:
                    t, p = t[m.end() :], p[m.end() :].lstrip()
            if r.all_bold:
                parts.append(t)
                # Word-per-block PDFs split one bold head over many rows; a
                # run longer than a name is not one.
                if _name_words(" ".join(parts)) > 16:
                    return None
                continue
            if (not p and not parts) or not t.startswith(p):
                return None
            raw = _join_lines(parts + [p]).strip()  # "coarse-" + "grained"
            rest = _join_lines([t[len(p) :]] + [x.text for x in self.rows[i + 1 :]])
            # "**Tuff of Kershaw Canyon (Miocene**" + ")": the bracket closes the name.
            if raw.count("(") > raw.count(")") and rest.startswith(")"):
                raw, rest = raw + ")", rest[1:].lstrip()
            rest = _LEAD_SEP_RE.sub("", rest, count=1)
            name = _BOLD_TAIL_RE.sub("", raw).strip()
            if not rest or not _bold_name_ok(name):
                return None
            return name, rest, name != raw
        return None

    def split_head(self) -> tuple[str | None, str | None, str]:
        """Return (inline_code, name, description)."""
        text = self.text
        code = None
        bold = self.bold_head()
        if bold is not None and bold[2]:
            # A bold name closed by punctuation is the whole name, separators
            # inside it included ("**Till - associated with the Saginaw
            # Lobe.**", "**Diamicton (Till) - Lake Michigan Lobe Slope.**").
            # A code set in bold with it must look like one ("Qal - ").
            name, rest, _ = bold
            m = _INLINE_CODE_RE.match(name) or _CODE_THEN_NAME_RE.match(name)
            if _inline_code(m) and _plausible_prefix_code(normalize_code(m["code"])):
                code, name = (
                    m["code"],
                    m["rest"] if m["rest"] is not None else m["caps"],
                )
            m2 = _INLINE_CODE_RE.match(rest)  # "Spearfish Formation - ^Ps - ..."
            if code is None and _inline_code(m2):
                code, rest = m2["code"], m2["rest"]
            return code, _clean(name), _clean(rest)
        m = _INLINE_CODE_RE.match(text) or _CODE_THEN_NAME_RE.match(text)
        if _inline_code(m):
            code, text = m["code"], m["rest"] if m["rest"] is not None else m["caps"]
        if self.after_anchor is not None and code is None:
            text = _LEAD_SEP_RE.sub("", text, count=1)  # "Zc – Metaconglomerate ..."
        m = _HEAD_RE.match(text[:600])
        if m and _SENTENCE_END_RE.search(m["name"]):
            m = None  # "... dolomite matrix. Xed - Dolomite": a sentence, not a name
        # An open bold run ("**Diamicton-Saginaw Lobe Ridge, undifferentiated**
        # Mostly clay ...") is the name unless a separator follows it.
        # A separator well into the description is prose ("**Chinle Formation
        # (Upper Triassic)** Siltstone, ... (not mapped separately): (1) ...").
        if (
            bold is not None
            and code is None
            and (
                m is None
                or m.start("sep") < len(bold[0])
                or m.start("sep") > len(bold[0]) + 3
            )
        ):
            return None, _clean(bold[0]), _clean(bold[1])
        if self.after_anchor is not None and code is None:
            # "Stream Terrace Deposit. Silt, sand, ..." (Vermont GS): a
            # title-case name closed by a full stop, before any separator.
            d = _DOT_HEAD_RE.match(text)
            if (
                d
                and _title_like(d["name"])
                and not _ABBREV_END_RE.search(d["name"])
                and (not m or len(m["name"]) > len(d["name"]))
            ):
                return None, _clean(d["name"]), _clean(d["rest"])
        if self.after_anchor is not None and len(self.rows) > 1 and code is None:
            # Box-labelled head with no separator ("Alluvium (Holocene)"
            # followed by paragraphs): if no separator shows up within the
            # first four rows, the first row is the name.
            first4 = " ".join(r.text.strip() for r in self.rows[:4])
            if not _HEAD_RE.match(first4) and _name_like(self.rows[0].text):
                # A caps name not yet closed by its age wraps onto caps rows:
                # "SEDIMENTARY ROCKS OF THE RED LION, ... FORMATIONS," /
                # "UNDIVIDED (CAMBRIAN)" (MBMG 483).
                k = 1
                while (
                    k < min(3, len(self.rows) - 1)
                    and _caps_row(self.rows[k - 1].text)
                    and _caps_row(self.rows[k].text)
                    and not self.rows[k - 1].text.rstrip().endswith(")")
                ):
                    k += 1
                return (
                    None,
                    _clean(" ".join(r.text.strip() for r in self.rows[:k])),
                    _clean(" ".join(r.text.strip() for r in self.rows[k:])),
                )
        if (
            not m
            and code is None
            and len(self.rows) > 1
            and _name_like(self.rows[0].text)
            and self.rows[0].size > 1.15 * max(r.size for r in self.rows[1:])
        ):
            # A name line set larger than its text, no separator: "Artificial
            # fill" over "Compacted earth, indicated only where extensive".
            return (
                None,
                _clean(self.rows[0].text),
                _clean(" ".join(r.text.strip() for r in self.rows[1:])),
            )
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


def _join_lines(lines) -> str:
    """Rows joined into one text. Spacing inside a row is kept: two spaces
    after a code ("edp  Parabolic dunes") are a cue for _CODE_THEN_NAME_RE.
    Not ``textlines.join_lines``, for the "/" rule below: no other caller
    has it."""
    out = ""
    for t in lines:
        t = t.strip()
        if not t:
            continue
        if not out:
            out = t
        elif (out.endswith("-") and t[:1].islower()) or out.endswith("/"):
            out += t  # "low-" + "water" keeps the hyphen; "and/" + "or"
        else:
            out += " " + t
    return out


_CAPTION_RE = re.compile(r"^(?:Fig(?:ure|\.)?|Table|Plate|Photo)\s*\d", re.I)

# A separator opening a code-labelled entry: "Zc – Metaconglomerate ...".
_LEAD_SEP_RE = re.compile(r"^\s*[-–—⎯:]+\s*")

# "(upper Holocene)", "(Devonian to Ordovician, undivided)" closing a head.
_AGE_PAREN_RE = re.compile(r"\(([^()]*)\)\s*$")


def age_from_name(name: str | None) -> str | None:
    """The age in a head's closing parenthetical, if it names one."""
    m = _AGE_PAREN_RE.search(name or "")
    return _clean(m[1]) if m and AGE_RE.search(m[1]) else None


# Punctuation or a separator closing a bold name: "Kame.", "Alluvium:",
# "ALLUVIUM⎯", "Terrace deposit 1 - ".
_BOLD_TAIL_RE = re.compile(r"(?:\s*(?:[.:;,⎯—–]|\s-|-$))+\s*$")


def _name_words(name: str) -> int:
    """Words outside parentheses: "Metamorphosed Prospect Mountain Quartzite
    (Cambrian to Neoproterozoic protolith age) and McCoy Creek Group (...),
    undivided" is a 10-word name (NBMG M184)."""
    return len(re.sub(r"\([^)]*\)", " ", name).split())


def _bold_name_ok(name: str) -> bool:
    """A bold run that can be a unit name: short, capitalised, one phrase."""
    return (
        bool(name)
        and (name[0].isupper() or name[0] == "(")
        and len(name) <= 160
        and _name_words(name) <= 16
        and not re.search(r"[.;]\s+[A-Z]", name)
        and name.count("(") == name.count(")")
    )


def _inline_code(m: re.Match | None) -> str | None:
    """Code from an _INLINE_CODE_RE / _CODE_THEN_NAME_RE match, if plausible."""
    if (
        not m
        or not CODE_RE.fullmatch(normalize_code(m["code"]))
        or _code_is_word(m["code"])
    ):
        return None
    if "caps" in m.groupdict() and m["caps"] is not None and m["code"].isupper():
        return None  # kerning split of a caps word: "SU BGLACIAL TILL"
    return m["code"]


_SHORT_WORDS = {
    "the",
    "and",
    "for",
    "but",
    "map",
    "see",
    "new",
    "all",
    "its",
    "may",
    "one",
    "two",
    "age",
    "red",
    "top",
    "low",
    "old",
    "sw",
    "se",
    "ne",
    "nw",
    "co",
    "rd",
}
# English words too common to be a unit code when there is no code list.
# Two-letter _SHORT_WORDS stay codes: "Co" (Cambrian Orr), "Sw".
_FUNCTION_WORDS = (
    _STOP
    | {w for w in _SHORT_WORDS if len(w) > 2}
    | {
        "a",
        "an",
        "as",
        "be",
        "by",
        "if",
        "is",
        "it",
        "no",
        "so",
        "up",
        "we",
        "us",
        "are",
        "was",
        "has",
        "had",
        "not",
        "can",
        "from",
        "into",
        "than",
        "that",
        "this",
        "were",
        "been",
        "also",
        "both",
        "each",
        "such",
        "over",
        "upper",
        "lower",
        "unit",
        "late",
        "early",
    }
)


def _surname_like(tok: str) -> bool:
    """ "McCoy", "DeLong": a capital between lowercase runs. Unit codes keep
    their capitals together as the age prefix ("QTls", "TKlg", "CZpm")."""
    return bool(re.search(r"[a-z][A-Z][a-z]{2}", tok))


_PAREN_RE = re.compile(r"\(([^()]{1,80})\)")
_CITE_SPLIT_RE = re.compile(r"\s*(?:[,;]|\band\b|\bor\b|\bunits?\b)\s*")


def cited_codes(rows: list["Row"]) -> set[str]:
    """Codes the text cites in parentheses: "Ely Limestone (IPe)", "(Tapf)
    caught between ...", "(units Tac and Taci)". In archetype C this is the
    evidence that a word-like prefix ("Tapf", "Taci") is a code."""
    out: set[str] = set()
    text = " ".join(r.text for r in rows)  # citations wrap across lines
    for inner in _PAREN_RE.findall(text):
        for tok in _CITE_SPLIT_RE.split(inner):
            code = normalize_code(tok)
            if (
                CODE_RE.fullmatch(code)
                and code.lower() not in _FUNCTION_WORDS
                and not _code_is_word(code)
                and not _surname_like(code)
                and any(ch.isupper() for ch in code)
            ):
                out.add(code)
    return out


def _plausible_prefix_code(code: str) -> bool:
    """A head-row prefix that is a unit code, not the first word of prose.

    Without a code list this has to be strict: "Qa", "Qap1", "TRPs", "Kl"
    pass; "Late", "Clay", "SE", "The" do not.
    """
    if (
        not CODE_RE.fullmatch(code)
        or not 2 <= len(code) <= 6
        or _code_is_word(code)
        or "_" in code
    ):
        return False
    if code.lower() in _SHORT_WORDS | _STOP or code.isupper() or _surname_like(code):
        return False
    caps_or_digits = sum(ch.isupper() or ch.isdigit() for ch in code)
    return len(code) <= 3 or caps_or_digits >= 2


# Short words that head a sheet's notes, not units: "Use: As a professional
# courtesy, the FGS asks ..." (FGS RI 123 Plate 1).
_NOTE_WORDS = {"use", "note", "data", "date", "key", "map", "base"}


def _code_is_word(tok: str) -> bool:
    """Ordinary words that would otherwise pass CODE_RE ("Linear", "The", "SAND")."""
    if tok.isupper() and len(tok) > 2:
        return True
    if tok.isalpha() and tok.islower() and len(tok) > 4:
        return True  # "using GASP assemblages ...", "grade"
    if tok[0].isupper() and tok[1:].islower():
        return len(tok) > 4 or tok.lower() in _STOP | _NOTE_WORDS | {"the", "a", "an"}
    return False


def _drop_code_echo(
    raw: str, name: str | None, desc: str | None
) -> tuple[str | None, str | None]:
    """A head that repeats its box label, "Holocene sediments (Qh) -
    Holocene sediments is ...", without the label: the name loses a closing
    "(Qh)", the description an opening "(Qh) -" (FGS RI 123 Plate 1)."""
    echo = re.escape(raw.strip())
    if name:
        name = re.sub(rf"\s*\({echo}\)\s*$", "", name).strip() or name
    if desc:
        desc = re.sub(rf"^\({echo}\)\s*(?:[-–—⎯:]+\s*)?", "", desc).strip() or desc
    return name, desc


def _span_text(span, glyph_map: dict[str, str]) -> str:
    t = span["text"]
    if GEOAGE_FONT_RE.search(span["font"]):
        t = "".join(glyph_map.get(ch, ch) for ch in map(_geoage_char, t))
    elif PI_FONT_RE.search(span["font"]):
        t = "".join(glyph_map.get(PI_KEY + ch, ch) for ch in t)
    elif AGES_FONT_RE.search(span["font"]):
        # Maryland GS's AGES font: GeoAge's map plus '\' for Cambrian.
        t = "".join(glyph_map.get(ch, AGES_FONT_MAP.get(ch, ch)) for ch in t)
    elif GEOLOGIC_AGE_FONT_RE.search(span["font"]):
        # SDGS's GeologicAge font has a keyboard map of its own.
        t = "".join(GEOLOGIC_AGE_FONT_MAP.get(ch, ch) for ch in t)
    elif STRATAGEM_FONT_RE.search(span["font"]):
        # Illinois SGS's StratagemAge: its own fixed table (#23).
        t = "".join(STRATAGEM_AGE_FONT_MAP.get(ch, ch) for ch in t)
    elif AAA_GEOLOGY_FONT_RE.search(span["font"]):
        # Colorado GS's aaaGeology: '$g' is Peg, 'P&m' is PIPm (#20).
        t = "".join(AAA_GEOLOGY_FONT_MAP.get(ch, ch) for ch in t)
    return _fix_ligatures(t)


_LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"}
# Some fonts set a space after a ligature glyph: "stratiﬁ ed", "Landﬁ ll".
_LIGATURE_GAP_RE = re.compile(r"([ﬁﬂﬀﬃﬄ]) (?=[a-z])")


def _fix_ligatures(t: str) -> str:
    t = _LIGATURE_GAP_RE.sub(r"\1", t)
    return "".join(_LIGATURES.get(ch, ch) for ch in t)


def _is_bold(span) -> bool:
    return "bold" in span["font"].lower() or bool(span["flags"] & 16)


def _styled(spans) -> list:
    """Spans that carry the line's weight: a GeoAge glyph is part of a code,
    whatever its weight ("\x1f" + "**pc Pole Canyon Limestone**", NBMG)."""
    return [s for s in spans if not _is_age_glyph_font(s["font"])] or spans


def _bold_prefix(spans, glyph_map: dict[str, str]) -> str:
    """Text of the leading bold spans of a line, aligned with the line text.
    GeoAge glyphs join the run when bold text follows them ("\x1f" +
    "**pc Pole Canyon Limestone**"), whatever their own weight."""
    out = pending = ""
    for s in spans:
        t = _span_text(s, glyph_map)
        if t.strip() and _is_age_glyph_font(s["font"]):
            pending += t
            continue
        if t.strip() and not _is_bold(s):
            break
        if t.strip():
            out, pending = out + pending + t, ""
        else:
            pending += t
    return out.lstrip() if out.strip() else ""


def _split_label(spans, glyph_map: dict[str, str]):
    """(label spans, rest spans) for a line that starts with a box label set
    in another weight than the name after it: a plain label and a closed
    bold name ("Q al" + "**Alluvium.** (sand and gravel) ...", "Q sg1" +
    "**Outwash.** ...", Edwardsburg quad), or a bold label and a plain name
    closed by a colon ("**Qoml**" + "MASTON LAKE OUTWASH DEPOSIT:", Kent
    County 2000). None otherwise."""
    inked = [k for k, sp in enumerate(spans) if sp["text"].strip()]
    if len(inked) < 2:
        return None
    lead = _is_bold(spans[inked[0]])
    i = next((k for k in inked if _is_bold(spans[k]) != lead), None)
    if i is None or not 1 <= sum(k < i for k in inked) <= 3:
        return None
    label = "".join(_span_text(sp, glyph_map) for sp in spans[:i]).strip()
    rest = "".join(_span_text(sp, glyph_map) for sp in spans[i:]).strip()
    if not _is_code_like(label, None) or label.lower() in _SHORT_WORDS | _STOP:
        return None
    if lead:
        closed = rest[:1].isupper() and rest.endswith(":") and len(rest.split()) <= 12
    else:
        # A real name, not a stray bold hyphen ("Pale" + "**-**" +
        # "yellowish-brown", NPS FOBO).
        name = _bold_prefix(spans[i:], glyph_map).strip()
        bare = _BOLD_TAIL_RE.sub("", name).strip()
        closed = bare != name and _bold_name_ok(bare)
    return (spans[:i], spans[i:]) if closed else None


def _column_groups(items: list, size: float) -> list[list]:
    """Rows of one block split at gutters wider than two sizes, left to
    right: two legend columns that share a block ("MORAINAL UPLANDS: ..."
    twice, side by side, on Kent County 2000) are read one after the other
    instead of line by line across both. Within a column, items whose
    centres are within 0.3 sizes are one line, read left to right: words of
    a line differ in height by a fraction of a point ("Holocene)" sat above
    "Qy" on NBMG M188)."""
    groups: list[list] = []
    right = None
    for it in sorted(items, key=lambda it: it[0][0]):
        if right is None or it[0][0] - right > 2 * size:
            groups.append([])
            right = it[0][2]
        groups[-1].append(it)
        right = max(right, it[0][2])

    def cy(it):
        return (it[0][1] + it[0][3]) / 2

    def reading_order(g):
        lines: list[list] = []
        for it in sorted(g, key=cy):
            if lines and cy(it) - cy(lines[-1][0]) < 0.3 * size:
                lines[-1].append(it)
            else:
                lines.append([it])
        return [it for line in lines for it in sorted(line, key=lambda it: it[0][0])]

    return [reading_order(g) for g in groups]


def _line_tuple(spans, glyph_map: dict[str, str], label: bool = False):
    """(bbox, text, size, bold, all_bold, bold_prefix, label) for read_rows."""
    inked = [s for s in spans if s["text"].strip()]
    bbox = (
        min(s["bbox"][0] for s in inked),
        min(s["bbox"][1] for s in inked),
        max(s["bbox"][2] for s in inked),
        max(s["bbox"][3] for s in inked),
    )
    bold = [_is_bold(s) for s in _styled(inked)]
    return (
        bbox,
        "".join(_span_text(s, glyph_map) for s in spans).strip(),
        max(s["size"] for s in inked),
        bold[0],
        all(bold),
        _bold_prefix(spans, glyph_map),
        label,
    )


# page_text_flags: gap-based spaces are dropped when they split this share
# of the page's words. Colorado GS plates (#20) are at 0.17-0.63; a sheet
# whose words are positioned one by one, where dropping the gaps joins
# "BELTRAMI COUNTY", stays under 0.11.
SPLIT_WORD_SHARE = 0.15


def _split_word_share(gapped: list[str], plain: list[str]) -> float | None:
    """Share of the words of ``plain`` (letters only, four or more) that
    ``gapped`` reads in pieces. Both are one page's words in reading order,
    with and without PyMuPDF's gap-based spaces; None when they do not line
    up word for word."""
    i = split = words = 0
    for w in plain:
        if i >= len(gapped):
            return None
        j, acc = i, ""
        while j < len(gapped) and len(acc) < len(w) and w.startswith(acc + gapped[j]):
            acc += gapped[j]
            j += 1
        if acc != w:
            return None
        if len(w) >= 4 and w.isalpha():
            words += 1
            split += j - i > 1
        i = j
    return split / words if words else None


def page_text_flags(page: pymupdf.Page) -> int:
    """Text flags for a page: inhibit PyMuPDF's gap-based spaces when the
    page carries its own space characters and the gaps split words
    ("Hum m oc ky to rolling up land" on Orangeville quad SGM). A page whose
    words are only positioned, with no space characters, keeps them.

    On a map sheet the DMU is a small part of the words, so the gaps add
    few of them in all (Colorado GS OF-18-05: 1.15 times, for "conglom
    erate", "W hite", "Fo rma tio n"). There the words themselves are
    compared: see ``SPLIT_WORD_SHARE``."""
    base = pymupdf.TEXTFLAGS_DICT
    inhibit = base | pymupdf.TEXT_INHIBIT_SPACES
    a = page.get_text("text", flags=base).split()
    b = page.get_text("text", flags=inhibit).split()
    if not b or sum(map(len, b)) / len(b) >= 9:
        return base
    if len(a) > 1.3 * len(b):
        return inhibit
    if len(a) > len(b):
        share = _split_word_share(a, b)
        if share is not None and share >= SPLIT_WORD_SHARE:
            return inhibit
    return base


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
        # Text comes back in unrotated page space. A landscape sheet stored
        # with /Rotate 90 (MBMG 483, 593) then reads as vertical lines, so
        # work in the page as displayed.
        rot = page.rotation_matrix if page.rotation else None
        for block in page.get_text("dict", flags=page_text_flags(page))["blocks"]:
            lines = []
            for line in block.get("lines", []):
                spans = [s for s in line["spans"] if s["text"].strip()]
                if not spans:
                    continue
                split = _split_label(line["spans"], glyph_map)
                if split:
                    lines.append(_line_tuple(split[0], glyph_map, label=True))
                    lines.append(_line_tuple(split[1], glyph_map))
                    continue
                text = "".join(_span_text(s, glyph_map) for s in line["spans"]).strip()
                bold = [_is_bold(s) for s in _styled(spans)]
                lines.append(
                    (
                        tuple(line["bbox"]),
                        text,
                        max(s["size"] for s in spans),
                        bold[0],
                        all(bold),
                        _bold_prefix(line["spans"], glyph_map),
                        False,
                    )
                )
            if rot:
                lines = [
                    (tuple(pymupdf.Rect(ln[0]) * rot),) + tuple(ln[1:]) for ln in lines
                ]
            # Cluster lines into baselines (superscripts and word-per-line
            # PDFs split one visual line into several), then merge pieces
            # that touch horizontally.
            lines.sort(key=lambda ln: (ln[0][1] + ln[0][3]) / 2)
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
            for band in sorted(bands, key=lambda b: min(ln[0][1] for ln in b)):
                band.sort(key=lambda ln: ln[0][0])
                cur = None
                for bbox, text, size, b0, ball, bpre, label in band:
                    # A box label set larger than the text it touches stays
                    # a row of its own ("Qdlmvr" 18 pt + "diamicton, ..." 14 pt).
                    big_label = (
                        cur is not None
                        and cur[2] > 1.2 * size
                        and len(text.split()) >= 3
                        and _is_code_like(cur[1], None)
                    )
                    if (
                        cur is not None
                        and not label
                        and not cur[6]
                        and not big_label
                        and -size < bbox[0] - cur[0][2] < 0.6 * size
                    ):
                        pb = cur[0]
                        cur[0] = (
                            pb[0],
                            min(pb[1], bbox[1]),
                            max(pb[2], bbox[2]),
                            max(pb[3], bbox[3]),
                        )
                        if cur[4] and bpre:  # the bold run goes on
                            cur[5] = cur[1] + " " + bpre
                        cur[1] += " " + text
                        cur[2] = max(cur[2], size)
                        cur[4] = cur[4] and ball
                        continue
                    cur = [bbox, text, size, b0, ball, bpre, label]
                    merged.append(cur)
            sizes = sorted(m[2] for m in merged)
            groups = _column_groups(merged, sizes[len(sizes) // 2]) if merged else []
            for k, group in enumerate(groups):
                bno = block["number"] + 1_000_000 * k  # one block id per column
                for bbox, text, size, b0, ball, bpre, label in group:
                    rows.append(Row(pno, bno, text, bbox, size, b0, ball, bpre, label))
    return rows


def page_word_counts(doc: pymupdf.Document) -> list[int]:
    return [len(p.get_text("words")) for p in doc]


# --------------------------------------------------------------------------
# Segmentation
# --------------------------------------------------------------------------

# A footnote mark on a legend label: "Tmva*", "Tcar**" (MBMG 529: a unit
# brought in from an adjacent map; 537: an age from fossils).
_FOOTNOTE_MARK_RE = re.compile(r"(?<=[A-Za-z0-9])\*{1,2}$")


def _label_text(text: str, codes: "CodeSet | None" = None) -> str:
    """A label's text without surrounding space or a footnote mark.

    A caret left in a plain font (GeoAge-font carets are mapped by
    read_rows) is read as Cambrian when only that reading is a feature
    code: MBMG OF 593 types its ArcInfo convention ('^rl' Red Lion) where
    its gdb has GeoAge '_rl', while OF 490 types '^td' for the Triassic.
    """
    t = _FOOTNOTE_MARK_RE.sub("", text.strip())
    if (
        codes is not None
        and t.startswith("^")
        and codes._exact(normalize_code(t)) is None
        and codes._exact(normalize_code("C" + t[1:])) is not None
    ):
        return "C" + t[1:]
    return t


def _is_code_like(text: str, codes: "CodeSet | None") -> str | None:
    text = _label_text(text, codes)
    if codes is not None and len(text.split()) <= 6 and codes.expand(text):
        return re.sub(r"\s+", "", text)  # "Qae, Qaeo", "Qat2-Qat5": several units
    # Kerning splits a code ("Qc r"; "P IP Ms" for PIPMs, MBMG 543). With a
    # code list the joined code has to resolve, so three parts are safe.
    if len(text.split()) > (3 if codes is not None else 2) or len(text) > 12:
        return None
    code = normalize_code(text)
    if not CODE_RE.fullmatch(code):
        if codes is not None and _text_glyph_variants(code) and codes.resolve_any(code):
            return code  # "C-dh": the Cambrian bar read as a hyphen
        return None
    if codes is not None:
        return code if codes.resolve_any(code) else None
    # Archetype C: no vocabulary to check against. Reject plain words
    # ("Linear", "Holocene"), but not vowel-poor codes ("Qsgdf", "Qdmlm"), and
    # underscore names (data-dictionary fields such as "Minimum_Ma").
    # "to", "Red"; but two-letter "Co" (Cambrian Orr) or "Sw" are real codes.
    low = code.lower()
    if "_" in code or low in _STOP or (len(code) > 2 and low in _SHORT_WORDS):
        return None
    if code.isalpha() and code.islower() and len(code) > 3:
        return None
    # ("Aztec", vowel share 0.25, is a word; vowel-poor codes have next to none.)
    if (
        code.isalpha()
        and code[0].isupper()
        and code[1:].islower()
        and len(code) > 4
        and _vowel_share(code[1:]) >= 0.2
    ):
        return None
    # "Qbl Lake" is a code and a word, not a kerning split ("Qc r", OCR's "Q dlm").
    parts = text.split()
    if (
        len(parts) == 2
        and len(parts[1]) > 2
        and parts[1][0].isupper()
        and parts[1][1:].islower()
    ):
        return None
    # Justified pamphlet text puts words on lines of their own ("and", "by",
    # "the"); headings ("METHODS") and surnames ("McCoy") are not codes.
    if (
        low in _FUNCTION_WORDS
        or (code.isalpha() and code.isupper() and len(code) > 4)
        or _surname_like(code)
    ):
        return None
    return code


def _vowel_share(word: str) -> float:
    return sum(ch in "aeiouy" for ch in word.lower()) / len(word)


def _below(a: Anchor, r: Row) -> bool:
    """Row starts right under a standalone code line (pamphlet layout)."""
    s = max(a.size, r.size)
    return (
        a.page == r.page
        and a.bbox[1] <= r.y0
        and r.y0 - a.bbox[3] <= 1.0 * s
        and abs(a.bbox[0] - r.x0) <= 4 * s
    )


def _baseline_anchor(
    r: Row,
    anchors: list[Anchor],
    taken: set[int] = frozenset(),
    max_gap: float = 6,
) -> Anchor | None:
    """Code label left of the row on the same baseline (pamphlet DMU), or a
    legend box label centred on the row: Vermont GS sheets set a bold box
    label a few points below the head line, beside 'Alluvium.' Labels in
    ``taken`` already opened an entry and are skipped. ``max_gap`` is the
    widest gap from the label to the row, in font sizes."""
    for a in anchors:
        if id(a) in taken:
            continue
        s = max(a.size, r.size)
        if a.page != r.page or not (
            a.bbox[2] <= r.x0 + 1 and r.x0 - a.bbox[2] <= max_gap * s
        ):
            continue
        if abs(a.bbox[3] - r.y1) < 0.3 * s and abs(a.bbox[1] - r.y0) < 0.5 * s:
            return a
        # A larger label centred on the row: a code, not a one-letter map
        # symbol ("X  Bedrock Outcrop" in the Duck Lake quad's symbol legend).
        acy = (a.bbox[1] + a.bbox[3]) / 2
        if a.size > r.size and len(a.code) >= 2 and r.y0 <= acy <= r.y1 + 0.5 * r.size:
            return a
    return None


def _bracket_open(text: str) -> bool:
    return text.count("(") > text.count(")")


def _continues_entry(cur: "Entry | None", r: Row, codes: "CodeSet | None") -> bool:
    """Row ``r`` is the next line of entry ``cur``'s text, so a legend box
    label on its baseline doesn't start an entry.

    ``r`` must be the next baseline in the same column, and not a bold head
    or a ``Name - text`` head. Then it continues ``cur`` when ``cur`` is a
    one-line head (bold, or set larger than ``r``) with no code yet (its box
    is centred on the head's two lines), when ``cur`` has a code and ``r`` is at the paragraph's
    line spacing (a parent's text with its sub-units' boxes stacked beside
    it; an inline sub-unit row ``Xecd - ...`` counts when there are feature
    codes to split it off by), or when the sentence runs on (``r`` starts in
    lower case, or the line above ends in a hyphen, comma or dash).
    """
    if cur is None or cur.head.page != r.page:
        return False
    last = cur.rows[-1]
    s = max(last.size, r.size)
    left = min(x.x0 for x in cur.rows)
    step = r.y0 - last.y0
    if not (abs(r.x0 - left) <= s and 0 < step < 2 * s):
        return False
    t = r.text.strip()
    subunit_row = (
        codes is not None
        and cur.after_anchor is not None
        and _inline_code(_INLINE_CODE_RE.match(t)) is not None
    )
    if (r.bold or _is_head_row(r)) and not subunit_row:
        return False
    if (
        cur.after_anchor is None
        and len(cur.rows) == 1
        and (cur.head.bold or cur.head.size > 1.15 * r.size)
    ):
        return True  # a one-line head, bold or set larger than its text
    if cur.after_anchor is not None:
        # Not outdented: a pamphlet's next entry starts at the hanging
        # indent's outer margin, with no gap above it.
        prev = cur.rows[-2] if len(cur.rows) > 1 else None
        pitch = last.y0 - prev.y0 if prev is not None and prev.page == last.page else 0
        return r.x0 >= last.x0 - 0.5 * s and step <= 1.35 * (
            pitch if 0 < pitch < 2 * s else 1.3 * s
        )
    return t[:1].islower() or last.text.rstrip()[-1:] in ("-", ",", "–", "—", "⎯")


def _is_heading(row: Row, body_size: float | None = None) -> bool:
    """Short all-caps or bold line, or one set clearly larger than the text
    before it (``body_size``): NBMG's 14 pt "Silicified Rocks" in a regular-
    weight face over 10 pt descriptions."""
    t = row.text.strip()
    if len(t.split()) > 8 or re.search(_SEP, t) or t.endswith("."):
        return False
    letters = re.sub(r"[^A-Za-z]", "", t)
    larger = body_size is not None and row.size >= 1.2 * body_size
    return bool(letters) and (letters.isupper() or row.all_bold or larger)


def _vertical(row: Row) -> bool:
    """Text set on its side: a correlation chart's age bracket ("LATE
    CAMBRIAN" up the side of OGQ-63's chart), never a DMU heading."""
    return len(row.text.strip()) >= 3 and (row.y1 - row.y0) > 2 * (row.x1 - row.x0)


def _is_age_heading(row: Row) -> bool:
    """Age headings set like ordinary text: "Holocene", "Holocene/Pleistocene",
    "Quaternary Period - Pleistocene Epoch". Not unit names: an age inside
    parentheses does not count ("Alluvium (Holocene)"), and every word is
    capitalised ("Late Holocene and largely historic sediments" is prose)."""
    t = row.text.strip()
    if len(t.split()) > 8 or t.endswith((".", ":", ",", ";")):
        return False
    # A unit's head is not one: "OCm – Marble of Verdi Peak (Ordovician to"
    # (NBMG M184) starts with a code and leaves its parenthesis open.
    if t.count("(") != t.count(")") or _inline_code(_INLINE_CODE_RE.match(t)):
        return False
    bare = re.sub(r"\([^)]*\)", " ", t)
    if not AGE_RE.search(bare):
        return False
    return all(
        w[0].isupper() or w.lower() in _STOP for w in re.findall(r"[A-Za-z]+", bare)
    )


def _is_head_row(row: Row) -> bool:
    t = row.text.strip()
    if _inline_code(_INLINE_CODE_RE.match(t) or _CODE_THEN_NAME_RE.match(t)):
        return True
    # "**Peat and Muck.** Isolated, ...": a bold name, then plain text.
    p = row.bold_prefix.strip()
    if p and not row.all_bold and len(p) < len(t):
        name = _BOLD_TAIL_RE.sub("", p).strip()
        if _bold_name_ok(name) and (name != p or _title_like(name)):
            return True
    m = _HEAD_RE.match(t)
    if m and _SENTENCE_END_RE.search(m["name"]):
        return False  # "Xeqp, and Xet. Xea - Arkosic ...": a sentence runs on
    if m and _title_like(m["name"].strip()):
        return True
    # A bold name before the separator: "**White River Group gilgai unit
    # (Twg)** - Brownish-gray, pebbly ..." (sentence case is fine).
    if (
        m
        and row.bold
        and len(m["name"].split()) <= 12
        and m["name"].count("(") == m["name"].count(")")
    ):
        return True
    # "⎯" / "—" / "--" rarely occur in running prose, so sentence-case names
    # ("Compound and complex barchan dunes⎯") are accepted after them.
    if (
        m
        and m["sep"].strip() in _DASH_SEPS
        and len(m["name"].split()) <= 12
        and m["name"].count("(") == m["name"].count(")")
    ):
        return True
    return False


# A bare page number ("5") between two rows of an entry.
_PAGE_NUMBER_RE = re.compile(r"\d{1,4}")


def _row_names_unit(r: Row, codes: "CodeSet") -> bool:
    """A head row that is a unit of its own: an inline code from the code
    list, or a name the GIS gives one unit ("Gypsum Spring Formation")."""
    t = r.text.strip()
    code = _inline_code(_INLINE_CODE_RE.match(t) or _CODE_THEN_NAME_RE.match(t))
    if code and codes.resolve_any(normalize_code(code)):
        return True
    m = _HEAD_RE.match(t)
    return bool(m) and codes.by_name(m["name"], set()) is not None


def _paragraph_break(entry: Entry, r: Row) -> bool:
    """r starts a new paragraph: its baseline step from the entry's last row
    is well over the entry's line pitch (Orangeville quad SGM sets each unit
    in a block of its own, one paragraph gap apart; line boxes there are
    taller than the pitch, so box gaps look like no gap)."""
    rows = [x for x in entry.rows if x.page == r.page]
    steps = [b.y0 - a.y0 for a, b in zip(rows, rows[1:]) if b.y0 > a.y0]
    return bool(steps) and r.y0 - rows[-1].y0 > 1.4 * min(steps)


def _head_break(e: Entry, name: str | None) -> int | None:
    """Index of the row that opens an entry's text, when its parsed name ran
    on past its head into the paragraph below; None when it didn't.

    MBMG reports set a head on rows of its own, with no separator, and the
    text in a paragraph below it:

        Kmdt  Muddy Sandstone and Thermopolis Formation, undivided (Lower
              Cretaceous) (Kmt of Kellogg and Williams, 2000)

              Muddy Sandstone: Thin-to medium-bedded, ...        (MBMG 529)

        Qaf2  Alluvial fan deposit, second youngest

              Lowest alluvial deposits above modern floodplain. Deposits
              on irregularly shaped, ...                         (MBMG 271)

    The name is then read up to the first separator, which is in the
    paragraph ("... 2000) Muddy Sandstone"). The head is at most three rows
    with no separator; the row after them is a paragraph gap below, on the
    same page. A wrapped head ("Morrison Formation and" / "Ellis Group,
    undivided--...") has no gap and is left whole. Where a page ends between
    the two, the row has to open like text, not like the rest of a name
    (_opens_text).
    """
    if not name:
        return None
    steps = [
        b.y0 - a.y0 if a.page == b.page else 0.0 for a, b in zip(e.rows, e.rows[1:])
    ]
    pitch = min((d for d in steps if d > 0), default=0)
    for k, r in enumerate(e.rows[:4]):
        if k and (
            steps[k - 1] > 1.4 * pitch > 0
            if r.page == e.rows[k - 1].page
            else _opens_text(r.text)
        ):
            head = _clean(_join_lines(x.text for x in e.rows[:k]))
            ok = _clean(name).startswith(head) and len(_clean(name)) > len(head)
            return k if ok and _unit_name_ok(head) else None
        if _HEAD_RE.match(r.text.strip()) or _DOT_HEAD_RE.match(r.text.strip()):
            return None
    return None


def _opens_text(text: str) -> bool:
    """A row that opens with a sentence ("Lowest glacial deposits within
    valley. Outwash gravels ...") rather than the rest of a wrapped name
    ("Limestone--Medium- to massive-bedded")."""
    t = text.strip()
    m = _HEAD_RE.match(t) or _DOT_HEAD_RE.match(t)
    lead = m["name"] if m else t
    return t[:1].isupper() and len(lead.split()) >= 4 and not _title_like(lead)


def _paragraph_name(text: str) -> str | None:
    """The name of a paragraph's run-in head ("Muddy Sandstone: Thin-to
    ...", "Quadrant Sandstone (Pennsylvanian)--Medium- ..."), or None."""
    m = _HEAD_RE.match(text)
    return _clean(m["name"]) if m and _title_like(_clean(m["name"])) else None


def _head_like(row: Row) -> bool:
    """A row that can open an entry on its own: a head ("NAME⎯", "**Name.**"),
    bold, or a caps first word ("LOESS (Peoria Loess in Nebraska; ...")."""
    return (
        _is_head_row(row)
        or row.bold
        or bool(re.match(r"[A-Z]{2,}\b", row.text.strip()))
    )


def _merge_overprints(rows: list[Row]) -> list[Row]:
    """Splice a glyph drawn over a short label back into it. The older SDGS
    sheets set the Minnelusa's 'P m' in Arial and draw the GeologicAge
    Pennsylvanian glyph over the gap, as a line of its own (sometimes in
    another text block), so the label reads 'P m' and 'IP' apart. The glyph
    goes in at its relative x. Two labels printed over each other ('Tr2'
    and 'Trp') are about as wide as each other and are left alone."""
    out: list[Row] = []
    labels: list[Row] = []  # short rows a glyph can sit in
    for r in rows:
        host = (
            None
            if len(r.text) > 3
            else next(
                (
                    h
                    for h in labels
                    if h.page == r.page
                    and h.x0 < r.x0
                    and r.x1 <= h.x1 + 1
                    and r.x1 - r.x0
                    <= 0.5 * (h.x1 - h.x0)  # a glyph, not a second label
                    and min(h.y1, r.y1) - max(h.y0, r.y0) > 0.6 * (r.y1 - r.y0)
                ),
                None,
            )
        )
        if host is None:
            out.append(r)
            if len(r.text) <= 10:
                labels.append(r)
            continue
        i = round((r.x0 - host.x0) / max(host.x1 - host.x0, 1) * len(host.text))
        # The label's spaces held the glyph's place: 'P   m5' + 'IP' -> 'PIPm5'.
        host.text = re.sub(r"\s+", "", host.text[:i] + r.text + host.text[i:])
    return out


def segment(
    rows: list[Row], codes: "CodeSet | None"
) -> tuple[list[Entry], list[Anchor], list[Row]]:
    """Split rows into entries, anchors and headings."""
    rows = _merge_overprints(rows)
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
        # Not a label in a block of its own (read_rows joins words within a
        # block only), one split off its line, or one set larger than the
        # text beside it.
        beside = [
            o
            for o in rows
            if o is not r
            and o.page == r.page
            and not r.label
            and o.block == r.block
            and abs(o.size - r.size) <= 0.2 * r.size
            and min(o.y1, r.y1) - max(o.y0, r.y0) > 0.5 * (r.y1 - r.y0)
            and (abs(o.x0 - r.x1) < 0.8 * r.size or abs(r.x0 - o.x1) < 0.8 * r.size)
        ]
        if beside and not all(_is_code_like(o.text, codes) for o in beside):
            text_ids.add(id(r))
            continue
        # Sharing its baseline, not just touching it: a subscripted label
        # ("Qat2-Qat5", UGS) reaches a point into the head row below.
        same_block = [
            o
            for o in by_block[(r.page, r.block)]
            if o is not r
            and min(o.y1, r.y1) - max(o.y0, r.y0) > 0.3 * min(o.y1 - o.y0, r.y1 - r.y0)
        ]
        a = Anchor(
            r.page,
            _label_text(r.text, codes),
            code,
            r.bbox,
            r.size,
            standalone=not same_block,
        )
        anchors.append(a)
        anchor_of[id(r)] = a

    # "| Qa | Alluvium (Holocene)" / "Qap1 Platte River Alluvium, ...": OCR
    # (and some exports) put the legend box label at the start of the head
    # row. Split it off as an anchor on the row's baseline. The head may
    # carry its separator too ("Qat2 Alluvial gravel (Pleistocene)—Gravel",
    # MBMG); then the part before it has to read as a name.
    prefixed: dict[int, Anchor] = {}
    cited = cited_codes(rows) if codes is None else set()
    for r in rows:
        if id(r) not in text_ids:
            continue
        m = _BOX_PREFIX_RE.match(r.text.strip())
        if codes is not None and (
            not m or not codes.resolve_any(normalize_code(m["code"]))
        ):
            # "Jn, Jnl  Navajo Sandstone ...", "Qat2 to Qat12   Alluvial
            # river terrace deposits ...": a head naming several units (UGS).
            multi = _MULTI_PREFIX_RE.match(r.text.strip())
            if multi and codes.expand(multi["code"]):
                m = multi
            spaced = _SPACED_DIGIT_PREFIX_RE.match(r.text.strip())
            if not m and spaced and codes._exact(normalize_code(spaced["code"])):
                m = spaced
        if not m:
            continue
        head = _HEAD_RE.match(m["rest"])
        name_part = head["name"] if head else m["rest"]
        code = normalize_code(m["code"])
        if codes is not None:
            if m.re is _MULTI_PREFIX_RE:
                # "Navajo Sandstone; limestone beds in Navajo Sandstone": one
                # name per unit.
                if not _name_like(name_part.replace(";", ",")):
                    continue
            elif not codes.resolve_any(code):
                continue
            # A bold head that is an exact feature code followed by a
            # sentence ("Qap1a Deposits have abundant bar and swale
            # topography.") is a sub-unit entry, not a name.
            elif not _name_like(name_part) and not (r.bold and code in codes.by_norm):
                continue
        elif not _name_like(name_part) or not (
            _plausible_prefix_code(code) or code in cited
        ):
            continue
        prefixed[id(r)] = (r, m["code"], code, m["rest"])
    if codes is None:
        # No code list: a lone prefixed row is weak evidence. Keep those that
        # line up with at least one other prefixed head (a legend column), or
        # whose bold run covers the code and the name after it (a pamphlet
        # head: "**TKlg Leucogranite (early Oligocene? to Cretaceous)**").
        cands = list(prefixed.values())
        prefixed = {
            k: v
            for k, v in prefixed.items()
            if v[0].bold
            and len(v[0].bold_prefix.strip()) > len(v[1]) + 1
            or any(
                o[0] is not v[0]
                and o[0].page == v[0].page
                and abs(o[0].x0 - v[0].x0) <= 2 * v[0].size
                for o in cands
            )
        }
    for key, (r, raw, code, rest) in list(prefixed.items()):
        w = r.size * 0.6 * (len(raw) + 1)
        a = Anchor(
            r.page, raw, code, (r.x0, r.y0, r.x0 + w, r.y1), r.size, standalone=False
        )
        anchors.append(a)
        prefixed[key] = a
        cut = len(r.text.strip()) - len(rest)
        r.bold_prefix = r.bold_prefix[cut:].lstrip() if len(r.bold_prefix) > cut else ""
        r.text = rest
        r.bbox = (r.x0 + w, r.y0, r.x1, r.y1)

    # Bold or caps rows that open an entry rather than head a section: a
    # name alone on its row, waiting for its description ("**Glaciolacustrine
    # undifferentiated:**", "RECENT FLOODPLAIN DEPOSITS:" on Kent County
    # 2000), or a bold name that wraps into a lowercase bold run
    # ("**Glaciolacustrine terrace**" / "**undifferentiated:** Bedded ...").
    bold_heads: set[int] = set()
    bracket_heads: set[int] = set()
    for i, r in enumerate(rows):
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        # A bold name whose bracket closes on the next row: "**Upper members
        # (Church Rock, ... and Monitor Butte**" / "**Members) –** Picturesque
        # ...", "**Moenave Formation ... of Kayenta Formation** (Lower" /
        # "Jurassic - Upper Triassic) – Generally ..." (UGS Kanab 30x60).
        t = r.text.strip()
        if (
            r.bold
            and nxt is not None
            and _bracket_open(t)
            and len(r.bold_prefix.strip()) >= t.rfind("(") - 1
            and nxt.page == r.page
            and ")" in nxt.text[:60]
            and re.search(_SEP, nxt.text) is not None
            and abs(nxt.x0 - r.x0) <= 2 * r.size
            and 0 < nxt.y0 - r.y0 <= 1.6 * r.size
        ):
            bracket_heads.add(id(r))
            bold_heads.add(id(r))
            continue
        if not (r.all_bold or _is_heading(r)):
            continue
        # ... or into the rest of an age left open: "**Younger fan deposits
        # (Holocene and latest**" / "**Pleistocene)—**Includes ..." (Colorado
        # GS booklets, #20).
        wraps = (
            r.all_bold
            and nxt is not None
            and (nxt.page, nxt.block) == (r.page, r.block)
            and (
                nxt.bold_prefix[:1].islower()
                or (_bracket_open(r.text) and ")" in nxt.bold_prefix)
            )
            and abs(nxt.x0 - r.x0) <= r.size
            and 0 < nxt.y0 - r.y0 <= 1.6 * r.size
        )
        if wraps or r.text.rstrip().endswith(":"):
            bold_heads.add(id(r))

    def opens_entry(r: Row) -> bool:
        return id(r) in bold_heads or _is_head_row(r)

    entries: list[Entry] = []
    headings: list[Row] = []
    current: Entry | None = None
    # The latest code-opened entry. OCR text and some exports interleave the
    # legend column with map-face labels at the same height, so the rows of
    # one entry need not be consecutive: they are matched by geometry.
    last_anchored: Entry | None = None
    pending_anchor: Anchor | None = None
    last_heading_by_col: list[Row] = []
    prev: Row | None = None
    opened: set[int] = set()  # anchors that already opened an entry

    def age_for(row: Row) -> str | None:
        # Nearest age heading above in the same column (group headings such
        # as "OAHE FORMATION" are skipped); pamphlets carry it across pages.
        for h in reversed(last_heading_by_col):
            # Match on space-stripped text too: kerning splits "CRETACEOU S".
            if not (
                AGE_RE.search(h.text)
                or _AGE_COMPACT_RE.search(re.sub(r"\s", "", h.text))
            ):
                continue
            if _vertical(h):
                continue
            same_col = (
                h.page == row.page and h.x0 < row.x1 and row.x0 < h.x1 and h.y0 < row.y0
            )
            if same_col or h.page < row.page:
                return _clean(h.text)
        return None

    def col_left(e: Entry) -> float:
        # A code in the left margin is part of the column: body text often
        # runs flush with the code rather than with the name. Once the entry
        # has run on into the next column or page, that column's edge.
        left = min(x.x0 for x in e.rows[e.col_start :])
        a = e.after_anchor
        if a is not None and a.page == e.page and e.col_start == 0:
            return min(left, a.bbox[0])
        return left

    def in_column(r: Row, e: Entry) -> bool:
        return (
            r.page == e.rows[-1].page
            and r.x0 < max(x.x1 for x in e.rows) + r.size
            and r.x1 > col_left(e) - 2 * r.size
        )

    def outdented(r: Row, e: Entry) -> bool:
        # Back at the code's x after body text indented past it: the next
        # unit's head, even without bold (OCR text has no font weights).
        a = e.after_anchor
        if a is None or a.page != r.page or len(e.rows) < 2:
            return False
        # Body lines only: in word-per-block PDFs the head's own words are
        # rows too, all right of the code ("Qy" "Youngest" "alluvium", NBMG).
        head = e.rows[0]
        body = [x for x in e.rows[1:] if x.y0 > head.y1 - 0.3 * head.size]
        return (
            bool(body)
            and r.x0 <= a.bbox[0] + r.size
            and all(x.x0 > a.bbox[0] + 1.5 * r.size for x in body)
        )

    def new_head(r: Row, e: Entry) -> bool:
        # A unit name after a finished paragraph ("... oxbow lakes locally." /
        # "Alluvial Fan Deposits (late Pleistocene and Holocene)"): the next
        # entry, whose legend-box label OCR lost. Only for entries without
        # bold rows (OCR text has no font weights; where heads are bold, the
        # bold rule decides), and only for a short line that does not run on
        # ("Working in Petrified Forest National Park in" is prose).
        t = r.text.strip()
        if (
            len(e.rows) < 2
            or any(x.bold for x in e.rows)
            or not e.rows[-1].text.rstrip().endswith(".")
        ):
            return False
        words = t.split()
        if (
            not words
            or words[-1].lower() in _STOP
            or t[-1] in ",-\u00ad"
            or r.x1 > max(x.x1 for x in e.rows) - 3 * r.size
        ):
            return False
        return _name_like(t) and (
            _title_like(t) or ("(" in t and AGE_RE.search(t) is not None)
        )

    def far_from(r: Row, e: Entry) -> bool:
        # Same text block but nowhere near the entry's column: a map-face
        # glyph that OCR put on the legend's line ("streams that are i").
        return r.page == e.rows[-1].page and (
            r.x1 < col_left(e) - 4 * r.size
            or r.x0 > max(x.x1 for x in e.rows) + 4 * r.size
        )

    def start(r: Row, **kw) -> Entry:
        nonlocal current, last_anchored
        e = Entry(r.page, [r], age_text=age_for(r), **kw)
        entries.append(e)
        current = e
        if e.after_anchor is not None:
            last_anchored = e
        elif last_anchored is not None and in_column(r, last_anchored):
            last_anchored = None  # a new entry in that column ends it
        return e

    def same_line_as(r: Row, x: Row | None) -> bool:
        # The next word of the line being read (word-per-block PDFs: "Tmcc
        # Muddy  Creek  Formation—lower  coarse-" are separate blocks).
        return (
            x is not None
            and r.page == x.page
            and min(r.y1, x.y1) - max(r.y0, x.y0) > 0.5 * min(r.y1 - r.y0, x.y1 - x.y0)
            and 0 <= r.x0 - x.x1 < 4 * r.size
        )

    for r in rows:
        cur_last = current.rows[-1] if current is not None else None
        if id(r) in anchor_of:
            a = anchor_of[id(r)]
            if same_line_as(r, cur_last) and r.x0 - cur_last.x1 < 3 * r.size:
                # A code-like word in the middle of the line being read
                # ("Laketown and Fish Haven dolomites"): text, not a label.
                anchors.remove(a)
                current.rows.append(r)
                prev = r
                continue
            if a.standalone:
                pending_anchor = a
            continue
        if id(r) not in text_ids:
            continue
        same_line = same_line_as(r, cur_last)
        if _PAGE_NUMBER_RE.fullmatch(r.text.strip()) and not same_line:
            continue  # page furniture; an entry runs on past it to the next page
        new_block = prev is None or (prev.page, prev.block) != (r.page, r.block)
        gap_break = (
            prev is not None
            and not new_block
            and (r.y0 - prev.y0) > 1.6 * max(prev.size, r.size)
        )
        left = (
            min(x.x0 for x in current.rows[current.col_start :])
            if current is not None
            else 0
        )
        continuation = (
            current is not None
            and new_block
            and r.page == current.rows[-1].page
            and left - 2 * r.size <= r.x0 <= left + 5 * r.size
            and (
                -0.5 * r.size <= r.y0 - current.rows[-1].y1 < 1.0 * r.size
                # line boxes taller than the line step overlap
                or 0 < r.y0 - current.rows[-1].y0 <= 1.6 * r.size
            )
            and not _paragraph_break(current, r)
        )
        # Across a page break: same body font only (footnotes are smaller).
        page_continuation = (
            current is not None
            and r.page == current.rows[-1].page + 1
            and new_block
            and not _is_head_row(r)
            and not _is_heading(r)
            and abs(r.size - current.rows[-1].size) <= 0.05 * r.size
        )
        target = (
            current
            if current is not None and current.after_anchor is not None
            else last_anchored
        )
        last = target.rows[-1] if target is not None else None
        # A code-opened entry whose name has not hit its separator yet
        # ("LANDSLIDE DEPOSITS, ... RESIDUUM" / "ALLUVIUM⎯...").
        name_open = (
            target is not None
            and len(target.rows) < 4
            and in_column(r, target)
            and (
                min(r.y1, last.y1) > max(r.y0, last.y0)
                or 0 <= r.y0 - last.y1 < 1.5 * r.size
            )
            and (r.y0 - last.y0) <= 1.6 * max(last.size, r.size)
            and not re.search(_SEP, " ".join(x.text for x in target.rows))
            and not (target.bold_head() or ("", "", False))[2]
            # a sentence has ended: that was the description
            and not last.text.rstrip().endswith(".")
        )
        # Entries opened by a code label keep absorbing the paragraphs below
        # them in the same column (name line, italic summary, prose), up to
        # the next bold head after body text.
        # From the code's x (body flush with the code) to just right of the
        # entry's own left edge (hanging indent: code 90, name 144, body 162).
        tleft = col_left(target) if target is not None else 0
        rows_left = (
            min(x.x0 for x in target.rows[target.col_start :])
            if target is not None
            else 0
        )
        anchored_open = (
            target is not None
            and r.page == last.page
            and -0.5 * r.size <= r.y0 - last.y1 < 3 * r.size
            and tleft - 2 * r.size <= r.x0 <= rows_left + 5 * r.size
            and not (r.bold and not last.bold and len(target.rows) > 1)
            and not outdented(r, target)
            and not new_head(r, target)
        )
        # Inside a code-opened entry, a row that reads like a head but brings
        # no code of its own continues the description: a sub-unit paragraph
        # under an undivided unit ("Kcf ... undivided (Upper Cretaceous) --"
        # then "Cody Shale:  Gray shale ..."), or a wrapped line ("... --
        # Three" / "Forks Formation (Devonian):  Mainly ..."). Only with a
        # code list, which tells a unit's own head from a sub-unit's.
        sub_unit = (
            anchored_open
            and codes is not None
            and _is_head_row(r)
            and not _row_names_unit(r, codes)
        )
        # A bold name that wraps: "**Sand and Gravel – Collapse and Debris
        # Flow**" / "**Deposits.** Unit ranges ...".
        bold_open = (
            current is not None
            and len(current.rows) < 3
            and all(x.all_bold for x in current.rows)
            and r.bold
            and r.page == current.rows[-1].page
            and -0.5 * r.size <= r.y0 - current.rows[-1].y1 < 1.0 * r.size
            and abs(r.x0 - current.rows[0].x0) <= 2 * r.size
            # "**Claron Formation (Eocene - Paleocene)**" / "**White member
            # –** White ...": a finished name, then its first member's head.
            and not (
                current.rows[-1].text.rstrip().endswith(")")
                and not _bracket_open(current.rows[-1].text)
                and r.x0 > current.rows[0].x0 + 0.3 * r.size
                and _is_head_row(r)
            )
        )
        # The row under a head that left its bracket open closes it.
        bracket_open = (
            current is not None
            and len(current.rows) == 1
            and prev is current.rows[0]
            and id(prev) in bracket_heads
        )
        # A box centred on a paragraph shares its baseline with a middle row
        # ("Mostly capped by several meters ..." on Orangeville quad): a row
        # right under a row of the same paragraph starts no entry unless it
        # looks like a head. Pamphlet heads hang left of the row above.
        mid_entry = (
            current is not None
            and prev is not None
            and not new_block
            and not gap_break
            and abs(r.x0 - prev.x0) <= 0.5 * r.size
            and 0 < r.y0 - prev.y0 <= 1.6 * r.size
            and not _head_like(r)
        )
        beside = prefixed.get(id(r)) or (
            None if mid_entry else _baseline_anchor(r, anchors, opened)
        )
        # A pamphlet sets its codes at one tab stop and indents members'
        # heads, so a short code, or a member's, is farther from its head
        # than 6 sizes ('DSd' 54 pt but 'Ou' 59 pt from heads at 144 pt,
        # USGS I-2755). A code alone on a head row's baseline is that
        # head's: without it the entry above, opened by its own code, would
        # take every unit below it on the page.
        if beside is None and not mid_entry and _is_head_row(r):
            beside = _baseline_anchor(
                r, [a for a in anchors if a.standalone], opened, max_gap=LEFT_GAP
            )
        if mid_entry and current.after_anchor is not None:
            # A second box beside a coded paragraph: a sub-unit's, or the
            # parent's own when the first names a sub-unit (_parent_anchor).
            box = _baseline_anchor(r, anchors, opened)
            if box is not None and box is not current.after_anchor:
                current.sub_anchors.append(box)
        # The row above, in this entry, stopped mid-sentence: this row goes
        # on with it even if it reads like a head ("... outer Lake Border
        # moraine (Lake" / "Michigan Lobe – Saugatuck till).").
        sentence_open = (
            current is not None
            and prev is current.rows[-1]
            and r.page == prev.page
            and not r.bold
            and abs(r.x0 - prev.x0) <= 0.5 * r.size
            and 0 < r.y0 - prev.y0 <= 1.6 * r.size
            and not re.search(r"[.:;!?][)\]'\"”]?$", prev.text.strip())
        )
        # A code-labelled description running on at the top of the next
        # column (two-column pamphlets, NBMG): back up the page, to the
        # right, in the body font. Heads, headings and captions are not.
        column_jump = (
            cur_last is not None
            and current.after_anchor is not None
            and r.page == cur_last.page
            and r.x0 > cur_last.x1 - r.size
            and r.y0 < cur_last.y0 - 3 * r.size
            and not r.bold
            and abs(r.size - cur_last.size) <= 0.05 * r.size
            and not _CAPTION_RE.match(r.text.strip())
            and not _is_head_row(r)
            and not _is_heading(r)
        )
        # A bold head wrapping onto its next line ("coarse-" / "grained
        # member (Upper Miocene)"), however many word blocks it takes.
        bold_wrap = anchored_open and target is current and last.all_bold and r.bold
        # Bold after a regular-weight description: the next head, even when
        # its code reads as a word ("To  Ox Valley Tuff (Miocene)").
        bold_after = (
            current is not None
            and current.after_anchor is not None
            and r.bold
            and not cur_last.bold
        )

        # ("Qoa Older" then "alluvium": the code on the left is this entry's own.)
        if same_line and (beside is None or beside is current.after_anchor):
            current.rows.append(r)
            prev = r
            continue

        if (
            beside is not None
            and id(r) not in prefixed
            and _continues_entry(current, r, codes)
        ):
            # The label shares the baseline of a row that carries on the
            # entry above, so it doesn't start one. With no code yet, it's
            # the entry's legend box, centred on a two-line head (SDGS
            # 2005-2013 sheets). Otherwise it's a sub-unit's box beside the
            # parent's text ("... graywacke. Xgwda - Dark greenish-gray
            # ..."), which _split_subunits picks up.
            current.rows.append(r)
            if current.after_anchor is None:
                current.after_anchor, current.anchor_how = beside, "left"
            else:
                current.sub_anchors.append(beside)
            pending_anchor = None
            prev = r
            continue
        if beside is not None:
            opened.add(id(beside))
            # "al  ALLUVIUM⎯..." / "jca  LANDSLIDE DEPOSITS, ...": the code
            # shares the head's baseline, so this row starts an entry even if
            # the name runs over several rows before its separator.
            start(r, after_anchor=beside, anchor_how="baseline")
            pending_anchor = None
            prev = r
            continue
        if pending_anchor is not None and _below(pending_anchor, r):
            current = None
        elif pending_anchor is not None:
            pending_anchor = None  # a map-face label, not a pamphlet code line
        if pending_anchor is not None:
            start(r, after_anchor=pending_anchor)
            pending_anchor = None
        elif name_open:
            target.rows.append(r)
            current = target
        elif bold_open or sentence_open or bold_wrap or bracket_open:
            current.rows.append(r)
        elif column_jump:
            current.col_start = len(current.rows)
            current.rows.append(r)
        elif _is_age_heading(r) or (
            _is_heading(r, cur_last.size if cur_last else None) and not opens_entry(r)
        ):
            headings.append(r)
            last_heading_by_col.append(r)
            current = None
            if last_anchored is not None and in_column(r, last_anchored):
                last_anchored = None
        elif sub_unit:
            target.rows.append(r)
            current = target
        elif (
            opens_entry(r)
            or (target is not None and in_column(r, target) and outdented(r, target))
            or bold_after
        ):
            start(r)
        elif anchored_open:
            target.rows.append(r)
            current = target
        elif (
            gap_break
            or (current is None)
            or (new_block and not continuation and not page_continuation)
            or far_from(r, current)
            or (current.after_anchor is not None and new_head(r, current))
        ):
            start(r)
        else:
            if page_continuation and not continuation:
                current.col_start = len(current.rows)
            current.rows.append(r)
        prev = r

    # Map-sheet legends put the age heading over the box column, left of the
    # text ("Holocene" over "Qp  Peat and Muck. ..."): take the nearest age
    # heading above that starts at most a box column to the left.
    age_heads = [
        h
        for h in headings
        if not _vertical(h)
        and (AGE_RE.search(h.text) or _AGE_COMPACT_RE.search(re.sub(r"\s", "", h.text)))
    ]
    for e in entries:
        if e.age_text is not None:
            continue
        h0, s = e.head, e.head.size
        above = [
            h
            for h in age_heads
            if h.page == h0.page
            and h.y1 <= h0.y0 + 0.5 * s
            and h.x0 <= h0.x0 + s
            and h.x1 >= h0.x0 - 12 * s
        ]
        if above:
            e.age_text = _clean(max(above, key=lambda h: h.y1).text)
    return entries, anchors, headings


# --------------------------------------------------------------------------
# Code sets and matching
# --------------------------------------------------------------------------

# Pennsylvanian spellings. The age glyph reads as 'IP' (GeoAge '*',
# GeologicAge 'R'), but GIS tables type it 'PP': SDGS codes the Minnelusa
# Formation 'PPm' whether its sheet prints '*m', 'P*m' or '*Pm'.
_PENN_PREFIX_RE = re.compile(r"^(?:P?IPP?|PP)(?=[a-z0-9])")
# 'IP' before another period's letter: 'IPMsg' (Pennsylvanian-Mississippian).
_PENN_BEFORE_AGE_RE = re.compile(r"^IP(?=[A-Z][a-z0-9])")
# The Triassic glyph read as 'TR' (a T with a small R over it, OGS sheets).
_TRIASSIC_PREFIX_RE = re.compile(r"^TR(?=[a-z0-9])")


def _age_alias(code: str) -> str:
    return _PENN_PREFIX_RE.sub("PP", code)


# Age symbols drawn from two characters of a plain text font (UGS sheets set
# in Helvetica/Arial). The Cambrian bar is a hyphen laid over the C, read
# before or after it ('C-dh', 'O-Cn', 'OC-n', 'pC-b' for Cdh, OCn, pCb). The
# Pennsylvanian IP is a P with an l over it ('PlMowc', 'lPMu', 'PlPw' for
# IPMowc, IPMu, PIPw).
_CAMBRIAN_BAR_RE = re.compile(r"-(?=C)|(?<=C)-")
_PENN_PL_RE = re.compile(r"^(P?)(?:Pl|lP)(?=[A-Za-z0-9])")


def _text_glyph_variants(code: str) -> list[str]:
    out = []
    v = _CAMBRIAN_BAR_RE.sub("", code)
    if v != code:
        out.append(v)
    w = _PENN_PL_RE.sub(r"\1IP", v)
    if w != v:
        out.append(w)
    return out


# A unit with its source rock or variant in parentheses: UGS 'Qms(Jn)'
# (landslide deposits of Navajo Sandstone), 'QTmb(IPobc)', 'Qms(Jn,TRcu)'.
_MEMBER_RE = re.compile(
    r"^(?P<parent>[A-Za-z][A-Za-z0-9]*)\((?P<suffix>[A-Za-z0-9,]{1,16})\)$"
)

# A label naming several units (#16): a list ("Qae, Qaeo"; "Qlay," over
# "Qlao" in one box), or a numbered range ("Qat2-7", "Qat2-Qat5").
_LIST_SEP_RE = re.compile(r"\s*(?:[,;&]|\band\b)\s*")
_RANGE_RE = re.compile(
    r"^(?P<stem>[A-Za-z][A-Za-z0-9]*?)(?P<a>\d{1,2})[-–](?:(?P=stem))?(?P<b>\d{1,2})$"
)
MULTI_LABEL_MAX = 40


_TAIL_RE = re.compile(r"^(?P<prefix>[A-Z]+)(?P<tail>[a-z][a-z0-9]*)$")


def _subsequence(a: str, b: str) -> bool:
    it = iter(b)
    return all(ch in it for ch in a)


# A reference's title, not a unit's name: a map's place, or a thesis.
_US_STATES = (
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|"
    "Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|"
    "Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|"
    "Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|"
    "New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|"
    "Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|"
    "Virginia|Washington|West Virginia|Wisconsin|Wyoming"
)
_PLACE_TITLE_RE = re.compile(
    r"\b(?:quadrangles?|count(?:y|ies)|thesis|dissertation|geologic map|map of)\b"
    rf"|,\s*(?:[a-z-]+\s+)?(?:{_US_STATES})\.?\s*$",
    re.I,
)


class CodeSet:
    """Feature unit codes (archetype B), with optional unit names.

    ``glyphs`` is the schema family's code-glyph map
    (``detect_schema.Family.code_glyphs``): GIS codes typed with ASCII
    stand-ins for age symbols ('&Ma', '*Ma') are printed expanded in the
    document ('IPMa'), so the expanded form resolves to the GIS code.
    """

    def __init__(
        self, names: dict[str, str | None], glyphs: dict[str, str] | None = None
    ):
        self.raw = dict(names)
        self.by_norm: dict[str, str] = {normalize_code(c): c for c in names}
        self.by_fold: dict[str, list[str]] = defaultdict(list)
        self.by_alias: dict[str, list[str]] = defaultdict(list)
        self.by_tail: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self.family: dict[str, list[str]] = defaultdict(list)
        # Wider than ``family``: any parenthesised suffix ('Qms(TRcu)',
        # 'Qms(Jn,TRcu)'), for members that take their parent's text.
        self.members: dict[str, list[str]] = defaultdict(list)
        self.alias: dict[str, str] = {}
        for c in names:
            n = normalize_code(c)
            self.by_fold[n.casefold()].append(n)
            self.by_alias[_age_alias(n)].append(n)
            t = _TAIL_RE.match(n)
            if t:
                self.by_tail[t["tail"]].append((t["prefix"], n))
            m = re.match(r"^(.+?)\([A-Za-z0-9]{1,3}\)$", n)
            if m:
                self.family[m[1]].append(n)
            m = _MEMBER_RE.match(n)
            if m:
                self.members[m["parent"]].append(n)
            if glyphs:
                e = normalize_code(expand_glyphs(c, glyphs))
                if e and e != n and e not in self.by_norm:
                    self.alias[e] = n
        for e, n in self.alias.items():
            self.by_fold[e.casefold()].append(n)
        self._types_triassic = any(re.match(r"T[Rr]", n) for n in self.by_norm)

    def name(self, norm: str) -> str | None:
        return self.raw.get(self.by_norm.get(norm, norm))

    def fill_names(self, reference: dict[str, tuple[str | None, str | None]]) -> None:
        """Unit names from the dataset's own unit table for codes the GIS
        layer gives no name (UGS Kanab 30x60: its UnitDescriptions.pdf heads
        are names only, "Alluvium - Mostly sand ..."), for the name fallback."""
        for norm, raw in self.by_norm.items():
            if not self.raw.get(raw) and (reference.get(norm) or (None,))[0]:
                self.raw[raw] = reference[norm][0]

    def resolve_any(self, code: str) -> bool:
        return bool(self.resolve(code, None)[0] or self.family.get(code))

    def resolve(
        self, code: str, entry_name: str | None
    ) -> tuple[str | None, str, float]:
        """Return (code_norm, method, confidence) or (None, ...)."""
        if code in self.by_norm:
            return code, "exact", 1.0
        if code in self.alias:
            return self.alias[code], "glyph", 1.0
        folded = self.by_fold.get(code.casefold(), [])
        if len(folded) == 1:
            return folded[0], "casefold", 0.85
        aliased = self.by_alias.get(_age_alias(code), [])
        if len(aliased) == 1:
            return aliased[0], "age_alias", 0.85
        # The Pennsylvanian glyph typed as a plain 'P': OGS sheets print
        # 'IPnb' (Nellie Bly Formation), their GIS tables code it 'Pnb'; and
        # 'IPMsg' (Springer Group, Pennsylvanian-Mississippian) 'PMsg'.
        for penn in (
            _PENN_PREFIX_RE.sub("P", code),
            _PENN_BEFORE_AGE_RE.sub("P", code),
        ):
            if penn != code and penn in self.by_norm:
                return penn, "penn_p", 0.85
        # The Triassic glyph typed as a plain 'T' (OGQ-36: 'TRtr' printed,
        # 'Ttr' in the GIS). Only for a GIS that types no Triassic code
        # itself; elsewhere a 'T' code is Tertiary.
        tri = _TRIASSIC_PREFIX_RE.sub("T", code)
        if tri != code and tri in self.by_norm and not self._types_triassic:
            return tri, "triassic_t", 0.8
        fam = self.family.get(code, [])
        if fam:
            want = _name_tokens(entry_name, drop_generic=False)
            scored = sorted(
                (
                    (len(want & _name_tokens(self.name(c), drop_generic=False)), c)
                    for c in fam
                ),
                reverse=True,
            )
            if (
                scored
                and scored[0][0] > 0
                and (len(scored) == 1 or scored[0][0] > scored[1][0])
            ):
                return scored[0][1], "family_by_name", 0.8
        tail = self._by_tail(code)
        if tail:
            return tail, "tail", 0.7
        for v in _text_glyph_variants(code):
            hit, method, conf = self.resolve(v, entry_name)
            if hit:
                return hit, "text_glyph", min(conf, 0.95)
        return None, "unresolved", 0.0

    def _exact(self, code: str) -> str | None:
        """Feature code for ``code`` as printed, or with its age glyphs read
        as text: no case folding, families or tails."""
        for c in (code, *_text_glyph_variants(code)):
            if c in self.by_norm:
                return c
            if c in self.alias:
                return self.alias[c]
        return None

    def _range(self, code: str) -> list[str]:
        m = _RANGE_RE.match(code)
        if not m or not (0 < int(m["b"]) - int(m["a"]) <= 15):
            return []
        hits = [
            h
            for i in range(int(m["a"]), int(m["b"]) + 1)
            if (h := self._exact(f"{m['stem']}{i}"))
        ]
        return hits if len(hits) >= 2 else []

    def _concat(self, code: str) -> list[str]:
        """Stacked box labels read as one word ('QlgpQlgbp', 'O-Cn2O-Cn'):
        the one split, at capitals, into 2-4 feature codes."""
        for v in (code, *_text_glyph_variants(code)):
            cuts = [i for i in range(1, len(v)) if v[i].isupper() and v[i - 1] != "/"]
            found: list[list[str]] = []

            def walk(start: int, acc: list[str]) -> None:
                if len(found) > 1 or len(acc) > 4:
                    return
                for end in [c for c in cuts if c > start] + [len(v)]:
                    hit = self._exact(v[start:end])
                    if hit is None:
                        continue
                    if end == len(v):
                        if len(acc) >= 1:
                            found.append(acc + [hit])
                    else:
                        walk(end, acc + [hit])

            walk(0, [])
            if len(found) == 1:
                return found[0]
        return []

    def expand(self, label: str) -> list[tuple[str, str, float]]:
        """(code, method, confidence) for each unit a multi-unit label names:
        a list ("Qae, Qaeo"), a numbered range ("Qat2-7", "Qat2-Qat5"),
        stacked box labels read as one word ("QlgpQlgbp"), or a parent whose
        GIS codes all carry a suffix ("Qms" for Qms(Jn), Qms(TRcu)). Every
        part must resolve, except list items that read as siblings of a
        resolved one; [] otherwise, and for a label naming a single code."""
        if len(label) > MULTI_LABEL_MAX:
            return []
        label = re.sub(r"\s+to\s+", "-", label.strip())  # "Qat2 to Qat12"
        parts = [p for p in _LIST_SEP_RE.split(label) if p]
        out: list[tuple[str, str, float]] = []
        unresolved: list[str] = []
        for part in parts:
            norm = normalize_code(part)
            if not norm:
                return []
            hit, method, conf = self.resolve(norm, None)
            if hit and method != "tail":
                out.append((hit, "list", conf))
            elif (sub := self.members.get(norm)) and norm not in self.by_norm:
                # "Qms" when the GIS maps only Qms(Jn), Qms(TRcu), ...
                out += [(c, "family", 0.8) for c in sub]
            elif sub := self._range(norm):
                out += [(c, "range", 0.9) for c in sub]
            elif sub := self._concat(norm):
                out += [(c, "stacked", 0.85) for c in sub]
            else:
                unresolved.append(norm)
        if unresolved:
            # A booklet shared by several quadrangles lists units this map
            # lacks ("Qa, Qa1, Qa2, Qa3" without Qa3; "Kmj, Kmju, Kmjl" with
            # only Kmjl, UGS M-258-260): skip those, if they read as siblings
            # (same age and first letter) of a listed unit.
            if (
                len(parts) < 2
                or not out
                or not all(
                    CODE_RE.fullmatch(u) and any(u[:2] == c[:2] for c, _, _ in out)
                    for u in unresolved
                )
            ):
                return []
        seen: set[str] = set()
        out = [o for o in out if not (o[0] in seen or seen.add(o[0]))]
        multi = len(out) >= 2 or (out and (len(parts) >= 2 or out[0][1] == "family"))
        return out if multi else []

    def _by_tail(self, code: str) -> str | None:
        """The one feature code with the same lower-case tail whose age
        prefix contains the label's: the sheet prints 'Pm6' or 'Tg', the
        GIS codes 'PPm6' or 'QTg'. Labels with no age prefix never match."""
        m = _TAIL_RE.match(code)
        if not m:
            return None
        hits = [
            n
            for prefix, n in self.by_tail.get(m["tail"], ())
            if n != code and _subsequence(m["prefix"], prefix)
        ]
        return hits[0] if len(hits) == 1 else None

    def by_name(
        self, entry_name: str | None, exclude: set[str], parent: str | None = None
    ) -> str | None:
        """Unique code whose GIS name is contained in the entry name.

        With ``parent``, the name of the head the entry sits under, the GIS
        name may be the two together: "Carmel Formation, Winsor Member" for
        "Winsor Member" under "Carmel Formation", "Straight Cliffs Formation,
        lower part" for "Lower unit" (UGS Kanab 30x60). Rank words don't
        count, and of several the fullest one wins when it holds the others
        ("Lower member" alone is the Chinle's). Most of the entry's own words
        must be in the GIS name or the parent's: a citation under a head
        ("Doelling, H.H., 1972, Central Utah coal fields, Wasatch Plateau")
        is not "Wasatch Formation" (UGS Price 30x60), while "Upper red member
        and Timpoweap Member" still has the Moenkopi's upper red member.
        A reference's title is no unit's name ("Park City East quadrangle,
        Summit and Wasatch Counties, Utah", UGS M-190DM)."""
        have = _name_tokens(entry_name)
        if not have or _PLACE_TITLE_RE.search(
            re.sub(r"\([^)]*(\)|$)", " ", entry_name)
        ):
            return None
        if parent is not None:
            return self._by_parent_name(have, _name_tokens(parent), exclude)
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

    def _by_parent_name(
        self, own: set[str], parent: set[str], exclude: set[str]
    ) -> str | None:
        own, parent = own - _RANK_WORDS, parent - _RANK_WORDS
        if not own or not parent:
            return None
        hits: dict[str, frozenset[str]] = {}
        for norm, raw in self.by_norm.items():
            want = _name_tokens(self.raw.get(raw)) - _RANK_WORDS
            if (
                want
                and want <= own | parent
                and want & own - parent
                and 2 * len(own - want - parent) <= len(own)
            ):
                hits[norm] = frozenset(want)
        if not hits:
            return None
        best = max(hits.values(), key=len)
        top = [n for n, want in hits.items() if want == best]
        if (
            len(top) == 1
            and top[0] not in exclude
            and all(want <= best for want in hits.values())
        ):
            return top[0]
        return None


@dataclass
class UnitRow:
    unit_code_raw: str | None
    unit_code_norm: str | None
    name: str | None
    age_text: str | None
    description: str
    page: int  # 1-based
    bbox: list[float]
    extraction_confidence: float
    match_method: str
    verified: bool
    description_source: str = "pdf_text"


def _left_gap_ok(hgap: float, s: float) -> bool:
    """Gap from a box label to its text: up to LEFT_GAP sizes; a label split
    off its line (or tightly kerned) may overlap the text a little."""
    return -0.3 * s <= hgap <= LEFT_GAP * s


def _pair_score(a: Anchor, e: Entry) -> tuple[float, str] | None:
    h = e.head
    s = max(h.size, a.size)
    if a.page != e.page:
        return None
    # Legend box left of the entry's first lines, or centred on a taller
    # entry (Michigan GS sheets centre the box on a 4-9 line description).
    hgap = h.x0 - a.bbox[2]
    acy = (a.bbox[1] + a.bbox[3]) / 2
    # A box label is set near the text size (Kent County: 18 pt beside
    # 14 pt); a 50 pt "DRAFT" watermark is not one.
    if _left_gap_ok(hgap, s) and a.size <= 1.8 * h.size:
        if h.y0 - 0.5 * s <= acy <= h.y0 + 2.5 * s:
            return abs(acy - (h.y0 + s)) + 0.1 * hgap, "left"
        _, ey0, _, ey1 = e.bbox
        off = abs(acy - (ey0 + ey1) / 2)
        if off <= max(2.5 * s, 0.25 * (ey1 - ey0)):
            return off + 0.1 * hgap, "left"
    # Code on its own line right above the head.
    if (
        a.standalone
        and a.bbox[3] <= h.y0 + 0.5 * s
        and h.y0 - a.bbox[1] <= 2.5 * s
        and abs(a.bbox[0] - h.x0) <= 4 * s
    ):
        return (h.y0 - a.bbox[1]), "above"
    return None


def extract_units(
    doc: pymupdf.Document,
    codes: CodeSet | None = None,
    *,
    glyph_map: dict[str, str] | None = None,
    min_words: int = 6,
    source: str = "pdf_text",
    llm=None,
    allow_ocr: bool = True,
) -> tuple[list[UnitRow], dict]:
    """Extract DMU rows from an opened document. Returns (rows, report).

    ``llm`` is an optional :class:`pdf_dmu_llm.LlmExtractor`; it is asked
    only when the rules leave the document mostly unread, and only adds
    codes the rules did not find. ``allow_ocr`` lets a legend-box column
    whose text is an image be OCR'd (region only; whole-page OCR is
    :func:`extract_file`'s job).
    """
    glyph_map = {**learn_pi_glyphs(doc, codes), **(glyph_map or {})}
    gmap = {**GEOAGE_GLYPHS, **glyph_map}
    rows = drop_running_lines(read_rows(doc, gmap), [p.rect.height for p in doc])
    segmented, anchors, headings = segment(rows, codes)
    entries = _gate_to_dmu(segmented, rows, doc.page_count, required=codes is None)

    parsed = {}
    for e in entries:
        code, name, desc = e.split_head()
        if codes is None and code and not _plausible_prefix_code(normalize_code(code)):
            # No code list to check against: "Note: left gamma ray kick ..."
            # and "Till - associated with ..." are prose, not codes.
            code, name, desc = None, None, e.text
        if name and not _unit_name_ok(name):
            name = None  # a sentence cut at "(A - A')", not a name
        if codes is not None and code is None and name:
            # "**Metachert - Xc -** Light- and dark-banded ...": the code is
            # set in bold with the name (SDGS).
            t = _TRAILING_CODE_RE.match(name)
            if t and normalize_code(t["code"]) in codes.by_norm:
                code, name = t["code"], t["name"]
            elif normalize_code(name) in codes.by_norm:
                # "**Xpsc**- Metachert, ...": the bold run is the code alone.
                code, name, desc = name, None, re.sub(r"^[-–—⎯]\s*", "", desc)
        parsed[id(e)] = (code, name, desc)
    gated = list(entries)  # for name lookups from a box legend
    groups = _group_heads(entries, parsed, min_words, headings)
    # A head on rows of its own, read together with the start of the
    # paragraph below it, is split from it again (B mode, see _head_break).
    # Under a composite's head that paragraph is its first member's ("Muddy
    # Sandstone: ..." under "Muddy Sandstone and Thermopolis Formation,
    # undivided"), which is a unit of its own when the GIS names one so.
    first_members: list[tuple[Entry, str, str]] = []
    if codes is not None:
        for e in entries:
            if id(e) in groups or e.after_anchor is None:
                continue
            code, name, text = parsed[id(e)]
            k = _head_break(e, name)
            if k is not None:
                name = _clean(_join_lines(r.text for r in e.rows[:k]))
                text = _join_lines(r.text for r in e.rows[k:])
                parsed[id(e)] = (code, name, text)
            member = _paragraph_name(text)
            if (
                member
                and _name_tokens(member) & _name_tokens(name)
                and codes.by_name(member, set())
            ):
                first_members.append((e, member, _clean(_HEAD_RE.match(text)["rest"])))

    def coded(
        e,
    ):  # an inline code that is a feature code: "Xnsc - Metachert, ferruginous"
        code = parsed[id(e)][0]
        return (
            codes is not None
            and code is not None
            and normalize_code(code) in codes.by_norm
        )

    def strong(e: Entry) -> bool:
        # A feature code inline, or a code beside a bold head (NBMG), is
        # evidence enough for a short description ("Conglomerate (fig. 11)
        # and sandstone.").
        return coded(e) or (e.after_anchor is not None and e.bold_head() is not None)

    def labelled(e: Entry) -> bool:
        # A feature code on the head's baseline, and a name parsed off the
        # text: "Js  Jurassic sedimentary rocks, undivided—Includes Morrison,
        # Swift, Rierdon, and Sawtooth Formations." (MBMG 524, 543), or a caps
        # name over "Quartz monzodiorite and granodiorite." (483). A
        # composite's text can be a list of formation names, with hardly a
        # lower-case word in it. The label has to resolve to one feature code
        # as printed, by glyph or by case ('JTr s' for J@s).
        a = e.after_anchor
        return (
            codes is not None
            and a is not None
            and e.anchor_how == "baseline"
            and parsed[id(e)][1] is not None
            and codes.resolve(a.code, None)[1] in ("exact", "glyph", "casefold")
        )

    def described(e: Entry) -> bool:
        desc = parsed[id(e)][2]
        if (
            _bare_name(desc)
            or _pointer_only(desc)
            or _CITATION_RE.match(desc)
            or _names_list(desc, codes)
        ):
            return False
        if strong(e):
            if len(desc.split()) >= 3 and _prose_like(desc, min_lower=2):
                return True
        elif len(desc.split()) >= min_words and _prose_like(desc):
            return True
        # A name-only head soaks up the group heading below it ("Rhyolite
        # and/or dacite (early Tertiary or Late Cretaceous)" + "Cretaceous
        # igneous rocks", MBMG 543): short text has to close like a sentence.
        return (
            labelled(e)
            and len(desc.split()) >= 3
            and _prose_like(desc, min_lower=1)
            and bool(_CLOSED_TEXT_RE.search(desc))
        )

    content = [e for e in entries if described(e)]
    stacked = (
        _stacked_heads(entries, parsed, {id(e) for e in content}, codes)
        if codes is not None
        else {}
    )

    def named(e: Entry) -> bool:
        return bool(
            parsed[id(e)][1] or parsed[id(e)][0] or _code_is_head(e, parsed[id(e)][2])
        )

    entries = [e for e in content if named(e)]
    if codes is None:
        entries = _keep_house_style(entries)
    # Entries with no name or code ("Hummocky to rolling upland surface, ..."
    # beside a Qdmlm box) pair later, with legend-column labels only.
    nameless = [e for e in content if not named(e)]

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

    if codes is None:
        # No code list: a legend's labels line up in a column, map-face
        # labels ("T01S", "Scarp") don't. Keep labels aligned with another,
        # and, in a pamphlet, heads (a code beside a bold name), which can be
        # alone on their page (NBMG M188's TKlg). A map sheet's "Legend" box
        # is not one.
        paired = [a for a, _ in entry_anchor.values()]
        by_id = {id(e): e for e in entries}
        for eid, (a, how) in list(entry_anchor.items()):
            if (
                doc.page_count > 1
                and how == "baseline"
                and by_id[eid].bold_head() is not None
            ):
                continue
            if not any(o is not a and _x_aligned(a, o) for o in paired):
                del entry_anchor[eid]
                used.discard(id(a))

    # Several boxes beside one description (Qt1, Qt2, Qt3 next to "Stream
    # Terrace Sediment"): the leftover labels share that entry.
    shared: dict[int, list[Anchor]] = defaultdict(list)
    for a in anchors:
        if id(a) not in used:
            e = _shared_entry(a, entries, entry_anchor, segmented)
            if e is not None:
                shared[id(e)].append(a)
                used.add(id(a))

    # Nameless entries beside a free label. Keep a pair whose label is in a
    # legend column, or lines up with the labels of two other such pairs (a
    # legend with no unit names: Orangeville quad SGM).
    in_column = {
        id(a)
        for a in _column_anchors(anchors, used, [a for a in anchors if id(a) in used])
    }
    npairs = sorted(
        (
            (sc[0], a, e)
            for a in anchors
            if id(a) not in used
            for e in nameless
            if (sc := _pair_score(a, e)) and sc[1] == "left"
        ),
        key=lambda p: p[0],
    )
    chosen: list[tuple[Anchor, Entry]] = []
    for _, a, e in npairs:
        if all(a is not b and e is not f for b, f in chosen):
            chosen.append((a, e))
    for a, e in chosen:
        if (
            id(a) in in_column
            or sum(_x_aligned(a, b) for b, _ in chosen if b is not a) >= 2
        ):
            entry_anchor[id(e)] = (a, "left_unnamed")
            used.add(id(a))
            parsed[id(e)] = (None, *_lead_name(parsed[id(e)][2]))
            entries.append(e)

    def unit_row(raw, how, conf, e, name, desc) -> UnitRow | None:
        norm = normalize_code(raw)
        age = age_from_name(name) or e.age_text
        if codes is None:
            return UnitRow(
                raw,
                norm,
                name,
                age,
                desc,
                e.page + 1,
                e.bbox,
                round(conf * 0.8, 2),
                how,
                False,
                source,
            )
        resolved, method, mconf = codes.resolve(norm, name)
        if not resolved:
            return None
        return UnitRow(
            raw,
            resolved,
            name,
            age,
            desc,
            e.page + 1,
            e.bbox,
            round(conf * mconf, 2),
            f"{how}/{method}",
            True,
            source,
        )

    def unit_rows(raw, how, conf, e, name, desc) -> list[UnitRow]:
        """unit_row, or one row per unit of a multi-unit label ("Qae, Qaeo",
        "Qat2-Qat5"): the units share the entry's text."""
        name, desc = _drop_code_echo(raw, name, desc)
        row = unit_row(raw, how, conf, e, name, desc)
        if row is not None or codes is None:
            return [row] if row is not None else []
        age = age_from_name(name) or e.age_text
        return [
            UnitRow(
                raw,
                c,
                name,
                age,
                desc,
                e.page + 1,
                e.bbox,
                round(conf * m, 2),
                f"{how}/{method}",
                True,
                source,
            )
            for c, method, m in codes.expand(raw)
        ]

    out: list[UnitRow] = []
    taken: dict[str, UnitRow] = {}

    def add(row: UnitRow) -> None:
        prior = taken.get(row.unit_code_norm)
        if prior is not None:
            # Same code twice: keep the better one, demote the other to review.
            # On a tie, the one named like the GIS unit wins (a cross-section
            # label beside "LEAD DRAW" loses to "Pahasapa Limestone").
            def rank(r):
                gis = (
                    _name_tokens(codes.name(r.unit_code_norm))
                    if codes is not None
                    else set()
                )
                return (r.extraction_confidence, bool(gis & _name_tokens(r.name)))

            loser = row if rank(prior) >= rank(row) else prior
            loser.extraction_confidence = min(loser.extraction_confidence, 0.5)
            loser.match_method += "/duplicate"
            if loser is prior:
                taken[row.unit_code_norm] = row
        else:
            taken[row.unit_code_norm] = row
        out.append(row)

    leftovers: list[tuple[Entry, str | None, str]] = []
    for e in entries:
        inline, name, desc = parsed[id(e)]
        cands = []
        if inline:
            cands.append((inline, "inline", 0.95))
        boxes = list(shared.get(id(e), ()))
        if id(e) in entry_anchor:
            a, how = entry_anchor[id(e)]
            own = _parent_anchor(e, a, desc, boxes)
            if own is not a:  # the head's box is a sub-unit's: it shares the text
                boxes = [b for b in boxes if b is not own] + [a]
            cands.append((own.raw, how, 0.9))
        desc, runin = _runin_entries(desc, boxes, codes)
        found: list[UnitRow] = []
        for raw, how, conf in cands:
            found = unit_rows(raw, how, conf, e, name, desc)
            if found:
                break
        if not found:
            leftovers.append((e, name, desc))
        for row in found:
            if id(e) in groups:
                row.match_method += "/group"
            add(row)
        for a, head in stacked.get(id(e), ()):
            for extra in unit_rows(a.raw, "stacked", 0.8, e, head, desc):
                add(extra)
        # A shared box is weaker evidence: below the review threshold in C.
        for a in boxes:
            if id(a) in runin:
                norm, head, text = runin[id(a)]
                for extra in unit_rows(a.raw, "runin", 0.85, e, head, text):
                    if extra.unit_code_norm == norm:
                        add(extra)
                continue
            for extra in unit_rows(a.raw, "shared", 0.8, e, name, desc):
                add(extra)

    # Archetype B: name-only fallback for codes still missing.
    if codes is not None:
        # A member's GIS name can carry its formation's ("Carmel Formation,
        # Winsor Member"), so those pair first; a bare "Lower unit" would
        # otherwise go to another formation's "Lower member".
        parents = _parent_heads(gated, parsed, headings, rows)
        heads = {id(p) for _, p in parents.values() if p is not None}
        by_parent, plain = [], []
        paired: set[int] = set()
        for e, name, desc in leftovers:
            if id(e) in parents:
                by_parent.append((e, name, desc, parents[id(e)][0]))
            plain.append((e, name, desc, None))
        for e, name, desc, parent in by_parent + plain:
            if id(e) in paired:
                continue  # under its parent's name
            code = codes.by_name(name, set(taken), parent)
            if not code and parent is None and name:
                # The head over its members is the formation undivided, and
                # a name can stop at its comma ("Dakota and Cedar Mountain
                # Formations" / ", undivided (Upper-Lower Cretaceous ...").
                m = _UNDIVIDED_RE.match(desc)
                if m or id(e) in heads:
                    code = codes.by_name(f"{name} undivided", set(taken))
                    if code and m:
                        name, desc = f"{name}, {m[1]}", desc[m.end() :]
            if parent is not None:
                parent = _clean(re.sub(r"\([^)]*\)", " ", parent))
            if code:
                r = UnitRow(
                    None,
                    code,
                    name if parent is None else f"{parent}, {name}",
                    age_from_name(name) or e.age_text,
                    desc,
                    e.page + 1,
                    e.bbox,
                    0.7,
                    "name" if parent is None else "name/parent",
                    True,
                    source,
                )
                taken[code] = r
                paired.add(id(e))
                out.append(r)
        for e, name, desc in first_members:
            code = codes.by_name(name, set(taken))
            if code:
                r = UnitRow(
                    None,
                    code,
                    name,
                    age_from_name(name) or e.age_text,
                    desc,
                    e.page + 1,
                    e.bbox,
                    0.7,
                    "member_name",
                    True,
                    source,
                )
                taken[code] = r
                out.append(r)
        # Entries whose own code isn't a feature code can still define
        # sub-units ("Xqsq - Quartzite bed ... Xqss - Muscovite-quartz ...").
        hosts = [
            UnitRow(
                None,
                None,
                name,
                e.age_text,
                desc,
                e.page + 1,
                e.bbox,
                0.9,
                "inline",
                True,
                source,
            )
            for e, name, desc in leftovers
        ]
        out += _split_subunits(out + hosts, codes, taken)

    if source == "pdf_ocr":
        for r in out:
            r.extraction_confidence = round(r.extraction_confidence * 0.85, 2)

    # Legend-box columns (#23). They win when they describe more of the
    # sheet's units than the text layout pass does, or (archetype B, where
    # the feature codes check the labels) as many when the text pass gives
    # some unit another unit's description (it paired a label with the
    # wrong entry: OGQ-62's IPog took Qao's text) or runs one entry into
    # the next (OGQ-88, see _runs_on); otherwise the
    # text result stands (and only then may the LLM add to it). Name-only
    # box units borrow descriptions from the text pass, and in archetype B
    # the text pass's units the boxes don't have are kept.
    box_rows, boxes = extract_box_legend(
        doc, rows, codes, source=source, allow_ocr=allow_ocr, glyph_map=glyph_map
    )
    if box_rows:
        rest = [e for e in gated if e not in entries]
        keyed = [e for e in rest if _KEY_PREFIX_RE.match(parsed[id(e)][2].strip())]
        _fill_from_text(
            box_rows,
            out,
            [
                [(e, parsed[id(e)][1], parsed[id(e)][2]) for e in tier]
                for tier in (entries, keyed, [e for e in rest if e not in keyed])
            ],
            order=gated,
        )
        labels = {normalize_code(p) for b in boxes for p in b.label.split(",")}
        box_score, text_score = (
            _legend_score(box_rows, labels, codes),
            _legend_score(out, labels, codes),
        )
        box_wins = box_score > text_score or (
            codes is not None
            and box_score
            and box_score == text_score
            and (_contradicted(box_rows, out) or _runs_on(box_rows, out))
        )
        if source == "pdf_ocr":
            for r in box_rows:
                r.extraction_confidence = round(r.extraction_confidence * 0.85, 2)
        if codes is not None:
            # Archetype B: both passes are checked against the feature codes,
            # so the winner also takes the other's described units it lacks
            # (UGS M-222 Tule Valley: the box column reads Pp, Qlf and Tsr,
            # the text pass the Cambrian units; OGQ-62's IPcb has a line
            # symbol, no box), unless a text-pass unit's text is a box unit's.
            if box_wins:
                box_rows = _merge_passes(box_rows, _not_box_text(box_rows, out))
            else:
                out = _merge_passes(out, box_rows)
        if box_wins:
            if codes is not None:
                box_rows = _with_members(
                    _inherit_members(box_rows, codes), gated, codes, source, rows
                )
            report = _report(box_rows, [], set(), codes)
            report["legend_labels_without_entry"] = _labels_without_entry(
                labels, box_rows, codes
            )
            report["layout"] = "box_legend"
            if codes is not None:
                box_rows = _with_named_children(box_rows, report, codes)
            return box_rows, report

    if codes is not None:
        out = _with_members(_inherit_members(out, codes), gated, codes, source, rows)
    report = _report(out, anchors, used, codes)
    report["layout"] = "text"
    if llm is not None:
        n_words = sum(len(r.text.split()) for r in rows)
        if llm.wanted(report, codes, len(out), n_words):
            out, report = _add_llm_units(
                doc, gmap, codes, llm, out, anchors, used, source
            )
    if codes is not None:
        # After the LLM pass: a child's own entry, if the LLM finds one,
        # beats its parent's text.
        out = _with_named_children(out, report, codes)
    return out, report


MAX_PAGES_WITHOUT_DMU_HEADING = 40


def _is_dmu_heading(text: str) -> bool:
    """A DMU or explanation heading, not a contents line naming it."""
    t = text.strip()
    return bool(DMU_HEADING_RE.match(t)) and not _TOC_LEADER_RE.search(t)


def dmu_heading(doc: pymupdf.Document) -> str | None:
    """The document's DMU heading line: the first "Description of map units"
    one, else the first explanation or correlation heading; None if none."""
    found = None
    for page in doc:
        for line in page.get_text().splitlines():
            if _is_dmu_heading(line):
                if _heading_rank(line) == 2:
                    return line.strip()
                found = found or line.strip()
    return found


def _heading_rank(heading: str | None) -> int:
    """2 for a "Description of map units" heading, 1 for an explanation or
    correlation heading (a GIS attribute explanation has one too), 0 for none."""
    if not heading:
        return 0
    return 2 if heading.strip().upper().startswith("DESCRIPTION") else 1


def _llm_line_ids(rows: list[Row], npages: int) -> list[int] | None:
    """Lines to send: the DMU pages of a pamphlet, or every page. None when a
    long document has no DMU heading (likely a report, not worth the tokens).
    A contents line ("DESCRIPTION OF MAP UNITS.....5") is not the heading:
    it and the "REFERENCES....." line under it would send the contents page
    alone (UGS M-275DM)."""
    if npages <= 1:
        return list(range(len(rows)))
    start = next((r for r in rows if _is_dmu_heading(r.text)), None)
    if start is None:
        return (
            list(range(len(rows))) if npages <= MAX_PAGES_WITHOUT_DMU_HEADING else None
        )
    end = next(
        (
            r
            for r in rows
            if END_HEADING_RE.match(r.text.strip())
            and (r.page, r.y0) > (start.page, start.y0)
        ),
        None,
    )
    last = end.page if end is not None else npages - 1
    return [i for i, r in enumerate(rows) if start.page <= r.page <= last]


def _add_llm_units(doc, gmap, codes, llm, out, anchors, used, source):
    from descriptions.pdf_dmu_llm import BudgetExceeded

    llm_rows = read_rows(doc, gmap)  # fresh: segment() strips code prefixes off rows
    ids = _llm_line_ids(llm_rows, doc.page_count)
    if ids is None:
        report = _report(out, anchors, used, codes)
        report["llm_skipped"] = f"{doc.page_count} pages and no DMU heading"
        return out, report
    page_sizes = {i: (p.rect.width, p.rect.height) for i, p in enumerate(doc)}
    try:
        extra, info = llm.extract(
            llm_rows, codes, page_sizes=page_sizes, ids=ids, source=source
        )
    except BudgetExceeded as e:
        extra, info = [], {"llm_skipped": str(e), "llm_pending": True}
    have = {r.unit_code_norm for r in out}
    added = [r for r in extra if r.unit_code_norm not in have]
    out = out + added
    report = _report(out, anchors, used, codes)
    report.update(info)
    report["llm_added"] = len(added)
    return out, report


_UNDIVIDED_RE = re.compile(r"^,\s*(undivided|undifferentiated)\b\s*", re.I)


def _parent_heads(
    entries: list[Entry],
    parsed: dict[int, tuple[str | None, str | None, str]],
    headings: list[Row],
    rows: list[Row],
) -> dict[int, tuple[str, Entry | None]]:
    """The named head each member entry sits under, by entry id: its name,
    and its entry when it is one.

    A member is indented under its formation's head ("Claron Formation
    (Eocene - Paleocene)" / "  White member – ...", UGS Kanab 30x60), with
    its fellow members between them, or comes right after a head that has
    no text of its own at the same indent ("Page Sandstone (Middle
    Jurassic)" / "Thousand Pockets Tongue – ..."). The head is an entry, or
    a bold line read as a heading. A section heading in capitals or an age
    heading ("JURASSIC ROCKS") ends the formation."""
    order = {id(r): i for i, r in enumerate(rows)}

    def bare(e: Entry) -> bool:
        desc = re.sub(r"\([^)]*\)", " ", parsed[id(e)][2])
        return len(re.findall(r"[A-Za-z]{2,}", desc)) <= 3

    def lone(e: Entry) -> str | None:
        # A bold line of its own whose only dash is inside its bracket:
        # "**Claron Formation (Eocene - Paleocene)**".
        if len(e.rows) == 1 and e.head.all_bold and e.inline_code is None:
            return _clean(e.head.text)
        return None

    def section(h: Row) -> bool:
        letters = re.sub(r"[^A-Za-z]", "", re.sub(r"\([^)]*\)", " ", h.text))
        return not letters or letters.isupper() or _is_age_heading(h)

    # (row index, head row, name, entry): entries and headings in reading order.
    heads: list[tuple[int, Row, str | None, Entry | None]] = [
        (order[id(e.head)], e.head, parsed[id(e)][1] or lone(e), e)
        for e in entries
        if id(e.head) in order
    ] + [
        (order[id(h)], h, None if section(h) else _clean(h.text), None)
        for h in headings
        if id(h) in order
    ]
    heads.sort(key=lambda t: t[0])
    out: dict[int, tuple[str, Entry | None]] = {}
    for i, (_, head, name, e) in enumerate(heads):
        if e is None or not parsed[id(e)][1]:
            continue
        s, x = head.size, head.x0
        for j in range(i - 1, max(-1, i - 13), -1):
            _, prow, pname, p = heads[j]
            if head.page - prow.page > 1 or (p is None and pname is None):
                break  # a section heading: the formation ended
            px = prow.x0
            under = x - 4 * s <= px < x - 0.3 * s
            after = abs(px - x) <= 0.3 * s and j == i - 1 and (p is None or bare(p))
            if under or after:
                if pname and not (
                    p is not None and (parsed[id(p)][0] or p.after_anchor is not None)
                ):
                    out[id(e)] = (pname, p)
                break
            if px < x - 0.3 * s or (
                px > x + 0.3 * s and p is not None and id(p) not in out
            ):
                break  # another column or layout
    return out


def _code_is_head(e: Entry, desc: str) -> bool:
    """A code-opened entry with no separate name ("Qap1a Deposits have
    abundant bar and swale topography.", an atlas legend's "Mtd  Ophitic
    diabase to ophitic augite troctolite."). Its text must start a sentence
    and be more than a name: a box label centred on an entry's second line
    opens "entries" mid-sentence ("modern streams. Includes ..."), and one
    beside a bare name line gets the name ("Residual gravel (Pliocene?)")."""
    return (
        e.after_anchor is not None
        and bool(desc)
        and (desc[0].isupper() or desc[0].isdigit())
        and not _name_like(desc)
    )


def _shared_entry(
    a: Anchor, entries: list[Entry], entry_anchor: dict, others: list[Entry]
) -> Entry | None:
    """The entry an unpaired box label shares with another label: one whose
    own label is in the same box column, and which the label sits beside or
    just above/below. None when the label sits beside other text (an entry
    the filters dropped, or prose), since it belongs to that."""
    acy = (a.bbox[1] + a.bbox[3]) / 2
    best = None
    for e in entries:
        own = entry_anchor.get(id(e))
        if own is None or own[1] != "left" or own[0].page != a.page:
            continue
        s = max(e.head.size, a.size)
        # In the entry's own label column, or in a second one just left of
        # it: "Qa2r" over "Qa2" beside "Qa2b" over "Qa2a" (Colorado GS
        # OF-03-15 booklet).
        beside = 0 <= own[0].bbox[0] - a.bbox[2] <= 2 * s
        if not (_x_aligned(own[0], a) or beside) or not _left_gap_ok(
            e.head.x0 - a.bbox[2], s
        ):
            continue
        _, ey0, _, ey1 = e.bbox
        dist = max(ey0 - acy, acy - ey1, 0.0)
        if dist <= 3 * s and (best is None or dist < best[0]):
            best = (dist, e)
    if best is None:
        return None
    for o in others:
        if o is best[1] or o.page != a.page:
            continue
        _, oy0, _, oy1 = o.bbox
        if oy0 <= acy <= oy1 and _left_gap_ok(
            o.head.x0 - a.bbox[2], max(o.head.size, a.size)
        ):
            return None
    return best[1]


# "For more detailed mapping of these units, refer to Vuke and others
# (2002)." (MBMG 481), "See Skipp (1984).": one sentence that sends the
# reader to another report, cited by its year.
_POINTER_RE = re.compile(
    r"^(?:See\b|For\b[^.;]{0,80}?,?\s+(?:refer to|see)\b)[^.;]{0,80}\b(?:1[89]|20)\d\d\b[^.;]{0,20}\.?$",
    re.I,
)


# A reference read as an entry, split at its colon: "Geologic map of the Park
# City East quadrangle, Summit and Wasatch Counties, Utah" / "U.S. Geological
# Survey Geologic Quadrangle Map GQ-852, scale 1:24,000." took Tw (Wasatch
# Formation) by name on UGS M-190DM, whose References head the OCR lost.
_CITATION_RE = re.compile(
    r"\s*(?:U\.\s?S\.\s+Geological\s+Survey"
    r"|(?:[A-Z][a-z]+\s+){1,3}Geological\s+(?:and\s+Mineral\s+)?Survey"
    r"|Geological\s+Society\s+of\s+America)\b[^.]{0,80}?"
    r"\b(?:Map|Bulletin|Report|Paper|Circular|Folio|Investigations?|Monograph"
    r"|Series|Journal|Guidebook)\b"
)


def _names_list(text: str, codes: CodeSet | None) -> bool:
    """A names-only legend read as one entry's text, its codes taken off as
    labels: "Undifferentiated sills and dikes Latite breccia with
    interbedded tuff, sand, and gravel Latite breccia Latite ... Freeman
    Peak Formation Curry Peak Formation" beside Qal (UGS Copperton
    M-219DM). Three or more of the sheet's unit names, few words besides
    them (a name the GIS spells or orders differently is left over:
    "Hornblende latite porphyryl", "Clipper member of Bingham Mine
    Formation"), and no sentence."""
    if codes is None or re.search(r"[.;]", text):
        return False
    names = sorted(
        {n for n in map(codes.name, codes.by_norm) if n and len(n) >= 4},
        key=len,
        reverse=True,
    )
    words = len(re.findall(r"[A-Za-z]{2,}", text))
    if words < 6:
        return False
    rest, hits = text, 0
    for n in names:
        if n.split()[0].lower() not in rest.lower():
            continue
        rest, k = _name_phrase_re(n).subn(" ", rest)
        hits += bool(k)
    return hits >= 3 and len(re.findall(r"[A-Za-z]{2,}", rest)) <= 0.4 * words


@functools.lru_cache(maxsize=4096)
def _name_phrase_re(name: str) -> re.Pattern:
    words = r"\s+".join(map(re.escape, name.split()))
    return re.compile(rf"(?<![A-Za-z]){words}(?![A-Za-z])", re.I)


def _pointer_only(text: str) -> bool:
    """Text that describes nothing itself: a pointer to another report."""
    return bool(_POINTER_RE.match(_clean(text)))


def _stacked_heads(
    entries: list[Entry], parsed: dict, described: set[int], codes: "CodeSet"
) -> dict[int, list[tuple[Anchor, str]]]:
    """Heads stacked over one paragraph share it: entry id -> the (label,
    name) of the heads above it.

    MBMG 271 describes the deposits of one terrace level together:

        Qgo1  Glacial outwash gravel
        Qat4  Alluvial terrace deposit
        Qaf5  Alluvial fan deposit, oldest

              Lowest glacial deposits within valley. Outwash gravels ...

    The paragraph belongs to the last head. The heads above it are entries
    of one row, a feature code on its baseline and a name with no text, each
    one line above the next head in the same column. The last head is a
    name alone on its row, too: one that carries its text ("Tcau  Upper
    Climbing Arrow Formation--Light gray, ..." under "Tca  Climbing Arrow
    Formation", MBMG 586) is a member of the head above, not its equal.
    """
    out: dict[int, list[tuple[Anchor, str]]] = defaultdict(list)
    run: list[Entry] = []
    for e in entries:
        a, h = e.after_anchor, e.head
        prev = run[-1].head if run else None
        follows = (
            prev is not None
            and a is not None
            and e.anchor_how == "baseline"
            and h.page == prev.page
            and 0 < h.y0 - prev.y0 <= 1.6 * max(h.size, prev.size)
            and abs(h.x0 - prev.x0) <= h.size
        )
        _, name, desc = parsed[id(e)]
        if (
            follows
            and id(e) in described
            and name == _clean(h.text)
            and not _HEAD_RE.match(h.text.strip())
            and not _pointer_only(desc)
        ):
            for b in run:
                out[id(e)].append((b.after_anchor, _clean(b.text)))
        if not follows:
            run = []
        if (
            id(e) not in described
            and a is not None
            and e.anchor_how == "baseline"
            and len(e.rows) == 1
            and _name_like(_clean(f"{name} {desc}" if name else desc))
            and codes.resolve(a.code, None)[1] in ("exact", "glyph")
        ):
            run.append(e)
        else:
            run = []
    return out


def _prose_like(text: str, min_lower: int = 3) -> bool:
    """Mostly words, not a run of numbers/labels ("80 5 87 9 10 84"), a
    fill pattern set as text ("XY XY XY ...") or a letter-spaced map label
    ("( A B A N D O N E D )" under a railroad name on SDGS GQ24K-38). It
    needs some lower-case words, too: map-face labels beside a box label
    ("OCd 620 OCd 937 Spring Creek") and symbol-font runs ("Ã Ã ÃÃÃ") have
    none. A long run of mostly ASCII words passes ("SAND, GRAVEL, AND SILT;
    POORLY SORTED ...")."""
    toks = text.split()
    if not (
        bool(toks)
        and sum(t[:1].isalpha() for t in toks) >= 0.6 * len(toks)
        and len({t.lower() for t in toks}) >= min(4, len(toks))
        and sum(len(t) == 1 for t in toks) <= 0.4 * len(toks)
    ):
        return False
    lower = sum(bool(re.fullmatch(r"[a-z]{3,}[.,;:)]?", t)) for t in toks)
    ascii_words = sum(bool(re.fullmatch(r"[A-Za-z]{3,}[.,;:)]?", t)) for t in toks)
    return lower >= min_lower or (len(toks) >= 12 and ascii_words >= 0.5 * len(toks))


# Short text that reads as a sentence: it closes, or lists a composite's
# formations ("Includes Quadrant and Amsden Formations", MBMG 543).
_CLOSED_TEXT_RE = re.compile(r"[.;)]\s*$|^Includes\b")


def _bare_name(text: str) -> bool:
    """A unit name and its age with no text: "Andesite and basalt (Oligocene
    and Eocene)" (MBMG 543), where a name-only head reads as a nameless
    entry. "Silt and clay deposited in glacial lakes (Pleistocene)" is text."""
    t = _clean(text)
    if not t.endswith(")") or age_from_name(t) is None or _SENTENCE_END_RE.search(t):
        return False
    return _title_like(t[: t.rfind("(")].strip(" ,"))


def _unit_name_ok(name: str) -> bool:
    """A unit name is a phrase: at most 16 words, parentheses balanced."""
    return _name_words(name) <= 16 and name.count("(") == name.count(")")


# A sub-unit described inside its parent's entry: "... distal graywacke.
# Xgwda - Dark greenish-gray to black sills ..." (SDGS, archetype B). The
# code starts the text or a sentence and is followed by a dash ("Xsic-
# Schist", "Xbo -Tholeiitic"). A stray space may split it ("X cq- S chist":
# some SDGS exports space out letters).
_SUBUNIT_RE = re.compile(
    r"(?:^|(?<=[.;]))\s*(?P<code>[A-Za-z](?: ?[A-Za-z0-9]){1,7})(?:\s?[-–—⎯]\s+|\s[-–—⎯])"
)
# ... or named in parentheses at the start of a sentence: "Gypsum bed
# (TRPsg) up to 20 ft (6 m) thick occurs near the top."
_SUBUNIT_PAREN_RE = re.compile(
    r"(?:^|(?<=[.;]))\s*(?P<sentence>[A-Z][a-z]+(?: [a-z]+){0,3} \((?P<code>[^()\s]{2,9})\)[^.;]*[.;]?)"
)


def _mentions(text: str, code: str) -> bool:
    """``text`` names ``code`` as a sub-unit: "(TRPsg)" or "TRPsg - "."""
    c = re.escape(code)
    return bool(re.search(rf"\({c}\)|(?:^|[.;]\s*){c}\s?[-–—⎯]\s", text))


def _parent_anchor(e: Entry, a: Anchor, desc: str, shared: list[Anchor] = ()) -> Anchor:
    """The box for the entry itself. When the box paired with it names a
    sub-unit the text describes ("Spearfish Formation - ... Gypsum beds
    (TRPsg) ...", with the TRPsg box on the head line and TRPs two lines
    down), the one other box beside the text (``e.sub_anchors``, or a
    ``shared`` box) whose code it doesn't name is the parent's."""
    if f"({a.code})" not in desc:
        return a
    others = [
        b
        for b in [*e.sub_anchors, *shared]
        if b is not a and not _mentions(desc, b.code)
    ]
    return others[0] if len({b.code for b in others}) == 1 else a


def _shared_row(r: UnitRow) -> bool:
    """A row that only shares the description of the entry its box sits
    beside: a sub-unit's own definition beats it."""
    return r.match_method.startswith("shared/")


def _runin_entries(
    desc: str, boxes: list[Anchor], codes: CodeSet | None
) -> tuple[str, dict[int, tuple[str, str, str]]]:
    """Entries run on into the one a box is shared with.

    When two legend boxes sit beside one paragraph because the layout read
    two entries as one, the second entry is still there, headed by its
    unit's name: "... about 40 feet (12 m) thick. Lacustrine gravel and
    sand of the Bonneville lake cycle, undivided (upper Pleistocene) –
    Moderately to well-sorted ..." beside the Qldb and Qlgbp boxes (UGS
    Copperton M-219DM). A box whose unit's GIS name opens a sentence of the
    text and runs into an age or a dash gets the text from there to the
    next such head; the entry keeps what comes before the first. Returns
    the entry's text and, by box, (code, name, text)."""
    if codes is None or not boxes:
        return desc, {}
    heads = []
    for a in boxes:
        own = codes.resolve(normalize_code(a.raw), None)[0]
        for norm in [own] if own else [c for c, _, _ in codes.expand(a.raw)]:
            gis = codes.name(norm)
            if not gis or len(gis.split()) < 2:
                continue
            pat = r"\s+".join(map(re.escape, gis.split())) + r"(?=\s*(?:\(|[-–—]))"
            for m in re.finditer(pat, desc, re.I):
                if re.search(r"[.;]\s*$", desc[: m.start()]):
                    heads.append((m.start(), m.end(), id(a), norm))
                    break
            else:
                continue
            break
    if not heads:
        return desc, {}
    heads.sort()
    out = {}
    for i, (start, end, aid, norm) in enumerate(heads):
        stop = heads[i + 1][0] if i + 1 < len(heads) else len(desc)
        text = _clean(desc[end:stop])
        if len(text.split()) >= 3:
            out[aid] = (norm, _clean(desc[start:end]), text)
    if not out:
        return desc, {}
    return _clean(desc[: heads[0][0]]), out


def _subunit_code(raw: str, codes: CodeSet) -> str | None:
    """The feature code ``raw`` names, matched exactly or by a unique
    case-fold ('TRPsg' printed, 'TrPsg' in the GIS); never by family or name."""
    norm, method, _ = codes.resolve(normalize_code(raw), None)
    return norm if method in ("exact", "casefold") else None


def _split_subunits(
    rows: list[UnitRow], codes: CodeSet, taken: dict[str, UnitRow]
) -> list[UnitRow]:
    """Split sub-unit descriptions out of their parents' text.

    Only feature codes split, matched exactly or by a unique case-fold:
    elsewhere a capitalised word and a dash is ordinary prose. Each sub-unit gets the
    text up to the next sub-unit or the end of the entry; the parent keeps
    what comes before the first. A code already described by an entry of
    its own keeps that entry (unless its box only shared another entry's
    text), but the parent's text is still cut. A
    sub-unit named in parentheses gets its sentence, and the parent keeps it.
    """
    new: list[UnitRow] = []

    def add(raw, norm, parent, desc, how, conf):
        row = UnitRow(
            raw,
            norm,
            codes.name(norm),
            parent.age_text,
            desc,
            parent.page,
            parent.bbox,
            round(parent.extraction_confidence * conf, 2),
            f"{parent.match_method.split('/')[0]}/{how}",
            True,
            parent.description_source,
        )
        prior = taken.get(norm)
        if prior is not None:  # a shared box's copy of the parent's text
            prior.extraction_confidence = min(prior.extraction_confidence, 0.5)
            prior.match_method += "/duplicate"
        taken[norm] = row
        new.append(row)

    for parent in rows:
        cuts = []
        for m in _SUBUNIT_RE.finditer(parent.description):
            norm = _subunit_code(m["code"], codes)
            if norm:
                cuts.append((m, norm))
        text = parent.description
        own = None
        for i, (m, norm) in enumerate(cuts):
            end = cuts[i + 1][0].start() if i + 1 < len(cuts) else len(text)
            desc = _clean(text[m.end() : end])
            if norm == parent.unit_code_norm:
                own = desc  # the parent's code is the first of its sub-units
            elif len(desc.split()) >= 3 and (
                norm not in taken or _shared_row(taken[norm])
            ):
                add(re.sub(r"\s", "", m["code"]), norm, parent, desc, "subunit", 0.9)
        if cuts:
            preamble = _clean(text[: cuts[0][0].start()])
            parent.description = own if own and len(own.split()) >= 3 else preamble
        for m in _SUBUNIT_PAREN_RE.finditer(parent.description):
            norm = _subunit_code(m["code"], codes)
            if (
                norm
                and norm != parent.unit_code_norm
                and (norm not in taken or _shared_row(taken[norm]))
            ):
                add(
                    m["code"],
                    norm,
                    parent,
                    _clean(m["sentence"]),
                    "subunit_mention",
                    0.75,
                )
    return new


def _group_heads(
    entries: list[Entry], parsed: dict, min_words: int, headings: list[Row] = ()
) -> set[int]:
    """Give a group head its members' descriptions; return the heads' ids.

    "**Fall River Formation and Lakota Formation** (Lower Cretaceous),
    undifferentiated" (box Kfl) has no text of its own. Its members follow,
    indented under it: "Fall River Formation - ...", "Lakota Formation -
    ...". The members are the named entries in the same column below the
    head, indented by more than half a line, down to the next entry that
    isn't (SDGS 1:250,000 sheets). A short all-bold title line was taken for
    a heading; it heads the stub right under it ("(Lower Cretaceous),
    undifferentiated").
    """
    heads = set()
    for e in entries:
        code, name, desc = parsed[id(e)]
        h = e.head
        text = _clean(f"{name} {desc}" if name else desc)
        title = (
            next(
                (
                    t
                    for t in headings
                    if t.page == h.page
                    and abs(t.x0 - h.x0) < h.size
                    and 0 < h.y0 - t.y0 < 2 * t.size
                ),
                None,
            )
            if not h.bold and re.match(r"\(|undifferentiated", text)
            else None
        )
        if title is not None:
            text = _clean(f"{title.text} {text}")
        # All title, or a title with a stub ("..., undifferentiated").
        elif (
            code is not None
            or not h.bold
            or (name is not None and len(desc.split()) >= min_words)
        ):
            continue
        if len(text.split()) > 16 or _SENTENCE_END_RE.search(text):
            continue
        s = h.size
        below = sorted(
            (
                o
                for o in entries
                if o is not e
                and o.page == e.page
                and o.head.y0 > e.rows[-1].y0
                and abs(o.head.x0 - h.x0) < 4 * s
                and o.head.x0 < h.x1
            ),
            key=lambda o: o.head.y0,
        )
        members = []
        for o in below:
            if o.head.x0 < h.x0 + 0.5 * s:
                break
            _, m_name, m_desc = parsed[id(o)]
            if m_name and len(m_desc.split()) >= min_words:
                members.append(f"{m_name}: {m_desc}")
        if len(members) >= 2:
            parsed[id(e)] = (None, _clean(text), " ".join(members))
            heads.add(id(e))
    return heads


# Archetype C: a document longer than this with no DMU heading is a report,
# not a DMU (NBMG Bulletin 92, 145 pages: its index and references came out
# as "units").
MAX_PAGES_C_WITHOUT_DMU_HEADING = 4


def _table_header(r: Row, rows: list[Row]) -> bool:
    """A column header of a table: two or more other short cells on its
    baseline ("Time interval", "Location", "References" over the incision
    rates in UGS OFR-443's DMU). A section heading shares its baseline with
    prose at most (the other column of a two-column pamphlet)."""
    h = r.y1 - r.y0
    cells = [
        o
        for o in rows
        if o is not r
        and o.page == r.page
        and min(o.y1, r.y1) - max(o.y0, r.y0) > 0.5 * h
        and len(o.text.split()) <= 4
    ]
    return len(cells) >= 2


# Dot leaders: a table-of-contents line ("DESCRIPTION OF MAP UNITS.......61"),
# not the heading. UGS M-242's contents line opens a "section" over the whole
# report, which holds more paragraphs than the DMU itself. A contents line
# still ends a section: a map sheet's DMU, then the pamphlet's contents
# ("References cited .....", USGS I-2627).
_TOC_LEADER_RE = re.compile(r"\.{4,}|(?:\.\s){4,}|…{2,}")


def _end_heading(r: Row, rows: list[Row]) -> bool:
    """A References heading: capitalised and short, not a line of prose that
    starts with the word ("references cited therein", UGS M-254), nor a
    table's column header."""
    t = r.text.strip()
    return (
        bool(END_HEADING_RE.match(t))
        and t[0].isupper()
        and len(t.split()) <= 4
        and not _table_header(r, rows)
    )


def _gate_to_dmu(
    entries: list[Entry], rows: list[Row], npages: int, required: bool = False
) -> list[Entry]:
    """Pamphlets: keep entries between the DMU heading and the references.

    Compared in reading order (the order of ``rows``), not by page and y: in
    a two-column pamphlet the right column of the heading's page is above
    the heading but after it (NBMG). A table of contents names both
    ("Description of Map Units......6", "References......12"), and so can a
    list of appendices, so of all DMU headings the one whose section holds
    the most entries wins (MBMG 664, 585).

    ``required`` (archetype C, no code list to check against): a document of
    more than MAX_PAGES_C_WITHOUT_DMU_HEADING pages with no DMU heading gives
    nothing.
    """
    if npages <= 1:
        return entries
    starts = [
        i
        for i, r in enumerate(rows)
        if DMU_HEADING_RE.match(r.text.strip())
        and r.text.strip().upper().startswith("DESCRIPTION")
        and not _TOC_LEADER_RE.search(r.text)
    ]
    if not starts:
        return [] if required and npages > MAX_PAGES_C_WITHOUT_DMU_HEADING else entries
    order = {id(r): i for i, r in enumerate(rows)}
    ends = [i for i, r in enumerate(rows) if _end_heading(r, rows)]

    def section(start: int) -> list[Entry]:
        end = next((i for i in ends if i > start), len(rows))
        return [e for e in entries if start < order.get(id(e.head), -1) < end]

    return max((section(i) for i in starts), key=len)  # ties: the first heading


def drop_running_lines(rows: list[Row], heights: list[float]) -> list[Row]:
    """Drop running headers, footers and folios ("NEVADA BUREAU OF MINES AND
    GEOLOGY", "OPEN-FILE 2025-05", "15"): the same text, digits aside, at the
    same height in the top or bottom margin of at least a third of the pages
    (and 3+). Left in, they cut every description that runs over a page break.

    ``heights`` are the page heights. Short words ("the" starting the first
    line of many pages in word-per-line PDFs) never count.
    """
    if len(heights) < 3:
        return rows

    def key(r: Row):
        norm = re.sub(r"\d+", "#", _clean(r.text).lower())
        h = heights[r.page]
        if not (r.y0 < 0.1 * h or r.y0 > 0.88 * h) or not (
            "#" in norm or len(norm) >= 4
        ):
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


def _x_aligned(a: Anchor, b: Anchor) -> bool:
    """Two labels in one column: left edges, centres or right edges line up."""
    if a.page != b.page:
        return False
    tol = 1.5 * max(a.size, b.size)
    return (
        abs(a.bbox[0] - b.bbox[0]) <= tol
        or abs(a.bbox[2] - b.bbox[2]) <= tol
        or abs((a.bbox[0] + a.bbox[2]) - (b.bbox[0] + b.bbox[2])) / 2 <= tol
    )


def _column_anchors(
    anchors: list[Anchor], used: set[int], matched: list[Anchor]
) -> list[Anchor]:
    """Unpaired labels in a legend column: aligned with a paired label and
    within the column's vertical extent (plus 6 sizes either way)."""
    out = []
    for a in anchors:
        if id(a) in used:
            continue
        col = [m for m in matched if _x_aligned(a, m)]
        if not col:
            continue
        s = max(m.size for m in col)
        if (
            min(m.bbox[1] for m in col) - 6 * s
            <= a.bbox[1]
            <= max(m.bbox[3] for m in col) + 6 * s
        ):
            out.append(a)
    return out


def _legend_orphans(
    anchors: list[Anchor], used: set[int], found: set[str]
) -> list[str]:
    matched = [a for a in anchors if id(a) in used]
    return sorted(
        {a.code for a in _column_anchors(anchors, used, matched) if a.code not in found}
    )


def _lead_name(desc: str) -> tuple[str | None, str]:
    """(name, description) for an entry with no separator: a short leading
    sentence is the name ("Glaciofluvial fan. Bedded sand and gravel ...")."""
    m = re.match(r"^([A-Z][^.;:]{2,80})\.\s+(?=[A-Z(])", desc)
    if (
        m
        and len(m[1].split()) <= 6
        and _bold_name_ok(m[1])
        and not _ABBREV_END_RE.search(m[1])
    ):
        return m[1].strip(), desc[m.end() :].strip()
    return None, desc


def _report(
    out: list[UnitRow], anchors: list[Anchor], used: set[int], codes: CodeSet | None
) -> dict:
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
# Outline extraction (bookmarked DMUs: the NPS GRI map document, #41)
# --------------------------------------------------------------------------
#
# The NPS Geologic Resources Inventory map document (older releases call it
# the "Ancillary Map Information Document") bookmarks every unit as
# "Qfp - Floodplain deposits (Holocene)", pointing at the unit's heading.
# The unit's text runs from that heading to the next bookmark of any level:
# the next unit, a group such as "Hinsdale Formation", or the next section.
# So the outline does the segmentation the layout heuristics above infer,
# and codes come from bookmarks, never from the page.
#
# A GRI unit compiled from several source maps repeats each map's
# description under a bold body-size sub-head carrying that map's own
# symbol ("af - Artificial fill (latest Holocene)" under GRI unit Qaf),
# ending "Description from source map: <quadrangle>." Sub-heads stay in the
# description, each on its own line; their symbols are not unit codes.
#
# One document can cover several GRI maps that reuse a code for different
# units (GRSA: the park map and the preserve map both have Qaf). The entry
# whose name and age agree with the dataset's own unit table then wins.

OUTLINE_UNIT_RE = re.compile(r"^(?P<code>[A-Za-z]\S{0,15})\s+[-–—]\s+(?P<rest>\S.*)$")
OUTLINE_DMU_RE = re.compile(
    r"\b(map unit descriptions?|descriptions? of (the )?map units)\b", re.I
)
MIN_OUTLINE_UNITS = 3
# Stands in for a missing description: "No unit description provided on source
# map.", "No additional description provided. Unit present on source map: X."
PLACEHOLDER_RE = re.compile(
    r"^no (additional |further |unit )*descriptions? (was |were |is )?(provided|available)\b",
    re.I,
)
# Bookmark destinations sit a point or two above the heading's text.
_OUTLINE_TOL = 2.5


@dataclass
class OutlineUnit:
    code: str
    name: str | None
    age_text: str | None
    title: str
    page: int  # 0-based
    y: float  # top of the heading
    end: tuple[int, float]  # (page, y) of the next bookmark
    section: int  # which DMU section of the outline


def split_outline_title(title: str) -> tuple[str, str, str | None] | None:
    """``'Qt - Terrace deposits (Kansan(?) or older) (Pleistocene)'`` ->
    ``('Qt', 'Terrace deposits (Kansan(?) or older)', 'Pleistocene')``.
    None when the bookmark doesn't name a unit."""
    m = OUTLINE_UNIT_RE.match(_clean(title))
    if not m or not normalize_code(m["code"]):
        return None
    rest = m["rest"]
    if rest.endswith(")"):
        depth = 0
        for i in range(len(rest) - 1, -1, -1):
            depth += {")": 1, "(": -1}.get(rest[i], 0)
            if depth == 0:
                if rest[:i].strip():
                    return m["code"], rest[:i].strip(), _clean(rest[i + 1 : -1]) or None
                break
    return m["code"], rest, None


def _squash(text: str) -> str:
    return re.sub(r"\W+", "", text).casefold()


def _outline_marks(doc: pymupdf.Document) -> list[tuple[int, str, int, float]]:
    """(level, title, page, y) per bookmark, in outline order; page 0-based."""
    out = []
    for item in doc.get_toc(simple=False):
        level, title, page = item[0], item[1], item[2] - 1
        if not 0 <= page < doc.page_count:
            continue
        dest = item[3] if len(item) > 3 and isinstance(item[3], dict) else {}
        to = dest.get("to")
        y = float(to.y) if to is not None else 0.0
        out.append((level, title, page, y if 0 <= y <= doc[page].rect.height else 0.0))
    return out


def _snap(title: str, page: int, y: float, by_page: dict[int, list[Row]]) -> float:
    """Top of the heading a bookmark points at, so a destination at the
    baseline instead of the top still starts the region at the heading."""
    want = _squash(title)
    best = None
    for r in by_page.get(page, ()):
        if not -3 * r.size <= r.y0 - y <= 3 * r.size:
            continue
        got = _squash(r.text)
        n = min(len(got), len(want))
        if (
            n >= 4
            and got[:n] == want[:n]
            and (best is None or abs(r.y0 - y) < abs(best - y))
        ):
            best = r.y0
    return best if best is not None else y


def outline_units(doc: pymupdf.Document, rows: list[Row]) -> list[OutlineUnit]:
    """Unit bookmarks with the region each one's text occupies.

    When the outline has "Map Unit Descriptions" sections, only bookmarks
    inside them count, so a bookmarked unit list or figure never does.
    """
    marks = _outline_marks(doc)
    by_page: dict[int, list[Row]] = defaultdict(list)
    for r in rows:
        by_page[r.page].append(r)
    starts = [(p, _snap(t, p, y, by_page)) for _, t, p, y in marks]
    order = sorted(set(starts))
    has_dmu = any(
        OUTLINE_DMU_RE.search(t) and not split_outline_title(t) for _, t, _, _ in marks
    )

    units, section, sec_level = [], -1, None
    for (level, title, _, _), start in zip(marks, starts):
        parts = split_outline_title(title)
        if parts is None and OUTLINE_DMU_RE.search(title):
            section, sec_level = section + 1, level
            continue
        if sec_level is not None and level <= sec_level:
            sec_level = None
        if parts is None or (has_dmu and sec_level is None):
            continue
        i = bisect_left(order, (start[0], start[1] + 1))
        end = order[i] if i < len(order) else (doc.page_count, 0.0)
        units.append(
            OutlineUnit(
                *parts,
                title=_clean(title),
                page=start[0],
                y=start[1],
                end=end,
                section=max(section, 0),
            )
        )
    return units


def _running_rows(doc: pymupdf.Document, rows: list[Row]) -> set[int]:
    """ids of running headers and footers: page-margin rows whose text,
    digits aside, repeats across the document."""

    def margin(r):
        h = doc[r.page].rect.height
        return r.y1 < 0.12 * h or r.y0 > 0.88 * h

    def key(r):
        return re.sub(r"\d+", "#", _clean(r.text))

    counts = Counter(key(r) for r in rows if margin(r))
    need = max(3, 0.3 * doc.page_count)
    return {id(r) for r in rows if margin(r) and counts[key(r)] >= need}


def outline_description(rows: list[Row], title: str) -> str:
    """The text of one unit's region (rows in reading order), without its
    heading. Source-map sub-heads start their own block; paragraphs and
    blocks are separated by blank lines; placeholders are dropped."""
    plain = Counter(round(r.size * 2) / 2 for r in rows if not r.all_bold).most_common(
        1
    )
    body = plain[0][0] if plain else None

    def bigger(r):
        return body is not None and r.size > body + 0.5

    # The heading: leading rows spelling out the bookmark title, or bold and
    # larger than the body text. A wrapped heading is several rows.
    want, acc, i = _squash(title), "", 0
    while i < len(rows):
        cand = acc + _squash(rows[i].text)
        if (rows[i].all_bold and bigger(rows[i])) or (cand and want.startswith(cand)):
            acc, i = cand, i + 1
        else:
            break

    blocks: list[list] = []  # [sub-head or None, [paragraph, ...]]
    para: list[str] = []
    prev, prev_sub = None, False

    def flush():
        if para:
            if not blocks:
                blocks.append([None, []])
            blocks[-1][1].append(_clean(_join_lines(para)))
            para.clear()

    for r in rows[i:]:
        if r.all_bold and bigger(r):
            break  # another unit's heading with no bookmark: its text isn't ours
        sub = r.all_bold and not bigger(r)
        if sub:
            flush()
            if prev_sub and blocks and not blocks[-1][1]:
                blocks[-1][0] = _clean(blocks[-1][0] + " " + r.text)  # wrapped sub-head
            else:
                blocks.append([_clean(r.text), []])
        else:
            if (
                prev is not None
                and not prev_sub
                and prev.page == r.page
                and r.y0 - prev.y1 > 0.4 * prev.size
            ):
                flush()  # paragraph gap
            para.append(r.text)
        prev, prev_sub = r, sub
    flush()

    out = []
    for head, paras in blocks:
        paras = [p for p in paras if not PLACEHOLDER_RE.match(p)]
        if paras:
            out.append(("" if head is None else head + "\n") + "\n\n".join(paras))
    return "\n\n".join(out)


def _name_similarity(a: str, b: str) -> float:
    ta, tb = (
        set(re.findall(r"[a-z0-9]+", a.casefold())),
        set(re.findall(r"[a-z0-9]+", b.casefold())),
    )
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def extract_outline_units(
    doc: pymupdf.Document,
    codes: CodeSet | None = None,
    *,
    glyph_map: dict[str, str] | None = None,
    reference: dict[str, tuple[str | None, str | None]] | None = None,
) -> tuple[list[UnitRow], dict] | None:
    """DMU rows from the document outline, or None when the outline names
    fewer than ``MIN_OUTLINE_UNITS`` units (the layout extractor's job).

    ``reference`` maps a unit code to the (name, age) the dataset's own
    unit table gives it: entries that disagree are marked down to the
    review queue, and decide between entries that share a code.
    """
    gmap = {**GEOAGE_GLYPHS, **learn_pi_glyphs(doc, codes), **(glyph_map or {})}
    rows = read_rows(doc, gmap)
    units = outline_units(doc, rows)
    if len(units) < MIN_OUTLINE_UNITS:
        return None
    skip = _running_rows(doc, rows)
    body = sorted(
        (r for r in rows if id(r) not in skip), key=lambda r: (r.page, r.y0, r.x0)
    )
    keys = [(r.page, r.y0) for r in body]
    ref = {normalize_code(k): v for k, v in (reference or {}).items()}

    cands, unresolved = [], []
    for u in units:
        region = body[
            bisect_left(keys, (u.page, u.y - _OUTLINE_TOL)) : bisect_left(
                keys, (u.end[0], u.end[1] - _OUTLINE_TOL)
            )
        ]
        norm = normalize_code(u.code)
        if codes is not None:
            resolved, method, conf = codes.resolve(norm, u.name)
            if resolved is None:
                unresolved.append(u.code)
                continue
        else:
            resolved, method, conf = norm, "unverified", 0.9
        sim = None
        if resolved in ref and any(ref[resolved]):
            sim = _name_similarity(
                " ".join(filter(None, ref[resolved])),
                " ".join(filter(None, (u.name, u.age_text))),
            )
            conf *= 1.0 if sim >= 0.5 else 0.8 if sim >= 0.25 else 0.6
        else:
            conf *= 0.95
        cands.append((u, resolved, method, conf, sim, region))

    # A code bookmarked more than once (several GRI maps in one document):
    # keep the entry that agrees with the unit table, else the one from the
    # section with more of the dataset's codes, else the first.
    per_section = Counter(c[0].section for c in cands)
    by_code: dict[str, list] = defaultdict(list)
    for c in cands:
        by_code[c[1]].append(c)
    dups = sorted(code for code, cs in by_code.items() if len(cs) > 1)

    out, empty = [], []
    for code, cs in by_code.items():
        u, resolved, method, conf, sim, region = max(
            cs,
            key=lambda c: (c[4] or 0.0, per_section[c[0].section], -c[0].page, -c[0].y),
        )
        desc = outline_description(region, u.title)
        if not desc:
            empty.append(u.code)
            continue
        on_page = [r for r in region if r.page == u.page] or region
        bbox = [
            round(min(r.x0 for r in on_page), 1),
            round(min(r.y0 for r in on_page), 1),
            round(max(r.x1 for r in on_page), 1),
            round(max(r.y1 for r in on_page), 1),
        ]
        out.append(
            UnitRow(
                u.code,
                resolved,
                u.name,
                u.age_text,
                desc,
                u.page + 1,
                bbox,
                round(conf, 2),
                f"outline/{method}",
                codes is not None,
            )
        )

    found = {r.unit_code_norm for r in out}
    report = {
        "method": "outline",
        "units": len(out),
        "with_description": len(out),
        "outline_units": len(units),
        "duplicates": [],
        "duplicates_resolved": dups,
        "no_description": sorted(empty),
        "unresolved": sorted(set(unresolved)),
    }
    if codes is not None:
        expected = set(codes.by_norm)
        report["expected"] = len(expected)
        report["matched"] = len(expected & found)
        report["coverage"] = (
            round(report["matched"] / len(expected), 3) if expected else None
        )
        report["missing"] = sorted(expected - found)
    return out, report


# Box legends
# --------------------------------------------------------------------------
#
# Many sheets draw the legend as a column of coloured boxes with the unit
# code printed inside, and set the unit's text in columns beside the boxes.
# Illinois SGS sheets (#23) alone use four arrangements:
#
#   material properties | name above [box] | occurrence and interpretation
#   materials           |       [box]      | Name (code) + interpretation
#                       |       [box]      | **Bold run-in name** prose ...
#                       |       [box]      | Name only (the descriptions are
#                                            in a stratigraphic column)
#
# The box is the anchor: a filled rectangle of legend-box size with a code
# label inside, lined up with at least two others. Map-face labels sit on
# map polygons, never in such a column, so they can't anchor a unit.
#
# Oklahoma GS OGQ sheets (#24) set [box] ALL-CAPS NAME (Age)–text, and on
# many of them the label is glyph outlines, not text: in archetype B those
# labels are rendered alone and OCR'd, subscripts separately (Qtg4 vs Qtg1),
# and resolved against the feature codes. A formation's entry may describe
# numbered informal units the GIS maps ("Unit 4 (IPcv4): ..." -> Pcv4).

BOX_W = (14.0, 110.0)  # legend box width range, points
BOX_H = (8.0, 70.0)
MIN_BOXES = 3  # boxes in one legend column
# A box label: letter first, then letters/digits with facies suffixes and
# composite parts (h(w), c(c)-1, pl-h(s), c/eb, Qpr/Qg), optional ? or '.
BOX_CODE_RE = re.compile(r"[A-Za-z][A-Za-z0-9()/\-.]{0,13}[?']?")


@dataclass
class LegendBox:
    page: int
    rect: tuple[float, float, float, float]
    label: str  # as printed, age glyphs mapped
    label_rows: list[Row]
    # A label drawn as glyph outlines, not text: the OCR readings of it,
    # most trusted first (see _read_glyph_label). Empty for a text label.
    readings: tuple[str, ...] = ()
    # A box with labelled insets: its label is the one outside them.
    composite: bool = False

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
    def width(self):
        return self.rect[2] - self.rect[0]

    @property
    def cx(self):
        return (self.rect[0] + self.rect[2]) / 2


def _box_rects(page: pymupdf.Page) -> list[tuple[float, float, float, float]]:
    """Rectangular paths of legend-box size on the page: filled boxes, and
    outlined ones (a patterned box is often an outline over a separately
    drawn pattern: Elsah-SG 'csd', 'c/h')."""
    out = set()
    for g in page.get_cdrawings():
        if g.get("fill") is None and "s" not in (g.get("type") or ""):
            continue
        kinds = [it[0] for it in g["items"]]
        if len(kinds) > 1 and set(kinds) == {"re"}:
            # Several rectangles in one path: each is a box (OGQ-62 strokes
            # the outline of its 'IPcb' line-symbol box with another one).
            rects = [it[1] for it in g["items"]]
        # A rectangle, a quad, or a closed path of 3-5 straight segments.
        # Map polygons have many more vertices.
        elif kinds in (["re"], ["qu"]) or (
            3 <= len(kinds) <= 5 and set(kinds) == {"l"}
        ):
            rects = [g["rect"]]
        else:
            continue
        for x0, y0, x1, y1 in rects:
            w, h = x1 - x0, y1 - y0
            if (
                BOX_W[0] <= w <= BOX_W[1]
                and BOX_H[0] <= h <= BOX_H[1]
                and 0.7 <= w / h <= 5
            ):
                out.add((round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)))
    return sorted(out)


# Box labels set as glyph outlines (OGS OGQ sheets: "Qal" is three filled
# paths, no text). Each glyph is its own path in the label's ink; the box
# fill and its pattern (dots of a dune-sand box) are larger, lighter or
# much smaller.
GLYPH_MIN_H = 2.0  # points; pattern dots are under a point
GLYPH_MAX_LUMINANCE = 0.4  # label ink is dark
GLYPH_OCR_SCALE = 12  # render zoom: a 9 pt cap height is ~110 px
GLYPH_SUB_SCALE = 30  # subscripts: at 20x, word mode reads '1' as '4'
GLYPH_OCR_FACTOR = 0.9  # an OCR'd label vs a text one; one OCR error: review
_CODE_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def _label_paths(rect, drawings: list[dict]) -> list[dict]:
    """Filled glyph outlines inside a legend box (``page.get_cdrawings()``)."""
    x0, y0, x1, y1 = rect
    out = []
    for g in drawings:
        fill = g.get("fill")
        if fill is None or len(fill) != 3:
            continue
        gx0, gy0, gx1, gy1 = g["rect"]
        if gx0 < x0 - 0.5 or gy0 < y0 - 0.5 or gx1 > x1 + 0.5 or gy1 > y1 + 0.5:
            continue
        h, w = gy1 - gy0, gx1 - gx0
        if h < GLYPH_MIN_H or h > 0.8 * (y1 - y0) or w > 0.8 * (x1 - x0):
            continue
        if 0.299 * fill[0] + 0.587 * fill[1] + 0.114 * fill[2] > GLYPH_MAX_LUMINANCE:
            continue
        out.append(g)
    return out


def _render_paths(paths: list[dict], scale: float, pad: float = 4.0) -> bytes:
    """The glyph outlines alone, black on white, as a PNG: the box colour and
    pattern never reach Tesseract."""
    x0 = min(g["rect"][0] for g in paths) - pad
    y0 = min(g["rect"][1] for g in paths) - pad
    x1 = max(g["rect"][2] for g in paths) + pad
    y1 = max(g["rect"][3] for g in paths) + pad
    doc = pymupdf.open()
    page = doc.new_page(width=x1 - x0, height=y1 - y0)
    sh = page.new_shape()

    def pt(p):
        return pymupdf.Point(p[0] - x0, p[1] - y0)

    for g in paths:
        for it in g["items"]:
            kind = it[0]
            if kind == "l":
                sh.draw_line(pt(it[1]), pt(it[2]))
            elif kind == "c":
                sh.draw_bezier(pt(it[1]), pt(it[2]), pt(it[3]), pt(it[4]))
            elif kind == "re":
                r = it[1]
                sh.draw_rect(pymupdf.Rect(r[0] - x0, r[1] - y0, r[2] - x0, r[3] - y0))
            elif kind == "qu":
                sh.draw_quad(pymupdf.Quad(*[pt(p) for p in it[1]]))
        sh.finish(
            fill=(0, 0, 0),
            color=None,
            even_odd=bool(g.get("even_odd")),
            closePath=bool(g.get("closePath")),
        )
    sh.commit()
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY
    )
    return pix.tobytes("png")


def _tesseract(png: bytes, psm: int, whitelist: str | None = None) -> str:
    """One line of text from a PNG, without whitespace; '' when Tesseract
    isn't installed or fails."""
    config = ["-c", f"tessedit_char_whitelist={whitelist}"] if whitelist else []
    return re.sub(r"\s+", "", tesseract(png, psm=psm, config=config))


def _read_glyph_label(paths: list[dict]) -> tuple[str, ...]:
    """OCR readings of a label drawn as glyph outlines, most trusted first.

    Tesseract drops subscripts ('Qtg₄' reads 'Qtg'), so glyphs well under
    the label's height in its lower half are read on their own, as digits,
    and appended. The line is read twice (as a line with a code-character
    whitelist, and as a word): each misreads letters the other gets right
    ('Por' / 'Pgr', 'Pde' / 'Pdc'), and the code list decides.
    """
    heights = [g["rect"][3] - g["rect"][1] for g in paths]
    tall = max(heights)
    band = [g for g, h in zip(paths, heights) if h > 0.6 * tall]
    mid = (min(g["rect"][1] for g in band) + max(g["rect"][3] for g in band)) / 2
    sub = sorted(
        (g for g, h in zip(paths, heights) if h < 0.55 * tall and g["rect"][1] > mid),
        key=lambda g: g["rect"][0],
    )
    main = [g for g in paths if g not in sub]
    if not main:
        return ()
    png = _render_paths(main, GLYPH_OCR_SCALE)
    lines = [_tesseract(png, 7, _CODE_CHARS), _tesseract(png, 8)]
    digits = ""
    if sub:
        # Word mode reads every subscript the OGQ sheets have (1-4); line
        # mode often returns nothing for a '4', but never a wrong digit.
        sub_png = _render_paths(sub, GLYPH_SUB_SCALE, pad=6.0)
        digits = _tesseract(sub_png, 8, "0123456789")
        check = _tesseract(sub_png, 7, "0123456789")
        if not digits or (check and check != digits):
            return ()  # an unreadable subscript: Qtg1 or Qtg4?
    out = []
    for t in lines:
        t = re.sub(r"[^A-Za-z0-9]", "", t)
        if t and t + digits not in out:
            out.append(t + digits)
    return tuple(out)


def _edit1(a: str, b: str) -> bool:
    """One substitution, insertion or deletion apart."""
    if abs(len(a) - len(b)) > 1 or a == b:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1 :] == short for i in range(len(long_)))


def resolve_reading(
    codes: "CodeSet", readings: tuple[str, ...]
) -> tuple[str | None, str, float]:
    """Feature code for an OCR'd box label: the first reading that resolves,
    else the one feature code a single OCR error away from a reading."""
    for r in readings:
        resolved, method, conf = codes.resolve(normalize_code(r), None)
        if resolved:
            return resolved, f"ocr_{method}", conf
    for r in readings:
        n = normalize_code(r)
        hits = {c for c in codes.by_norm if _edit1(n, c)}
        if len(hits) == 1:
            return hits.pop(), "ocr_edit1", 0.75
    return None, "unresolved", 0.0


def _glyph_box(
    pno: int,
    rect,
    paths: list[dict],
    readings: tuple[str, ...],
    composite: bool = False,
) -> LegendBox:
    """A legend box whose label is glyph outlines. A stand-in label row (the
    glyphs' bbox, font size from their height) keeps the column logic's
    size and label bookkeeping working."""
    gx0 = min(g["rect"][0] for g in paths)
    gy0 = min(g["rect"][1] for g in paths)
    gx1 = max(g["rect"][2] for g in paths)
    gy1 = max(g["rect"][3] for g in paths)
    tall = max(g["rect"][3] - g["rect"][1] for g in paths)
    label = readings[0] if readings else ""
    row = Row(
        pno,
        -1,
        label,
        (gx0, gy0, gx1, gy1),
        round(tall / 0.72, 1),
        False,
        False,
        "",
        True,
    )
    return LegendBox(pno, rect, label, [row], readings, composite)


def _contains(outer, inner, tol: float = 1.0) -> bool:
    return (
        outer[0] - tol <= inner[0]
        and outer[1] - tol <= inner[1]
        and inner[2] <= outer[2] + tol
        and inner[3] <= outer[3] + tol
    )


def _area(rect) -> float:
    return (rect[2] - rect[0]) * (rect[3] - rect[1])


def _centred_in(rect, r: Row) -> bool:
    """Row ``r`` is centred inside ``rect`` (a box label)."""
    return (
        rect[0] - 1 <= (r.x0 + r.x1) / 2 <= rect[2] + 1
        and rect[1] - 1 <= r.cy <= rect[3] + 1
    )


# The Cambrian bar typed as an underscore laid over the C, a text piece of
# its own (OGQ-63: '_' over 'Cgc'). A GeoAge-font '_' is the whole glyph and
# was mapped to 'C' when the rows were read, so a '_' left here is a bar.
_CAMBRIAN_UNDERBAR_RE = re.compile(r"_(?=C)|(?<=C)_")


def _box_label(text: str) -> str | None:
    compact = _CAMBRIAN_UNDERBAR_RE.sub("", re.sub(r"\s+", "", text))
    # A label printed twice, the copy offset a point or two (OGQ-56's 'af'
    # and its shadow read 'afaf'), is one label.
    half = len(compact) // 2
    if half >= 2 and compact == compact[:half] * 2:
        compact = compact[:half]
    if compact.count("(") != compact.count(")"):
        return None
    if len(text.split()) <= 3 and BOX_CODE_RE.fullmatch(compact):
        return compact
    # Several codes stacked in one box, comma-separated ("Qlay," over
    # "Qlao", UGS sheets): kept as a list, split when the box is read.
    parts = compact.rstrip(",").split(",")
    if 2 <= len(parts) <= 4 and all(BOX_CODE_RE.fullmatch(p) for p in parts):
        return ",".join(parts)
    return None


def find_legend_columns(
    doc: pymupdf.Document, rows: list[Row], glyph_labels: bool = False
) -> list[list[LegendBox]]:
    """Columns of code-labelled legend boxes, each sorted top to bottom.

    With ``glyph_labels``, a box with no text inside whose label is drawn
    as glyph outlines is read by OCR (:func:`_read_glyph_label`)."""
    by_page: dict[int, list[Row]] = defaultdict(list)
    for r in rows:
        by_page[r.page].append(r)
    columns: list[list[LegendBox]] = []
    for pno, page in enumerate(doc):
        if not by_page[pno]:
            continue
        boxes = []
        drawings = None
        read: dict[
            tuple, tuple[str, ...]
        ] = {}  # a box drawn as fill + outline: OCR once
        rects = _box_rects(page)
        for rect in rects:
            x0, y0, x1, y1 = rect
            # Pieces of one baseline left to right: OGQ-70 sets 'IPog' as
            # 'IP' and 'og', the second a hair higher ('ogIP' by y0 alone).
            inside = _reading_order([r for r in by_page[pno] if _centred_in(rect, r)])
            # A smaller box inside this one (OGQ-60's Blaine Formation box
            # 'Pbl' holds a 'Pbe' inset, OGQ-77A's Marlow 'Pm' a 'Pv'): a unit
            # mapped within the formation. The box's own label is the one
            # outside its insets, in the largest type ('Pbv' is set small
            # beside the inset).
            insets = [
                o
                for o in rects
                if o != rect and _contains(rect, o) and _area(o) < 0.8 * _area(rect)
            ]
            own = [r for r in inside if not any(_centred_in(o, r) for o in insets)]
            composite = bool(own) and len(own) < len(inside)
            if composite:
                big = max(r.size for r in own)
                own = [r for r in own if r.size >= big - 0.5]
            label = _box_label(" ".join(r.text for r in own)) if own else None
            if label:
                boxes.append(LegendBox(pno, rect, label, own, composite=composite))
            elif not inside and glyph_labels:
                if drawings is None:
                    drawings = page.get_cdrawings()
                paths = _label_paths(rect, drawings)
                mine = [
                    g
                    for g in paths
                    if not any(_contains(o, g["rect"], 0.5) for o in insets)
                ]
                composite, paths = 0 < len(mine) < len(paths), mine
                if not paths:
                    continue
                key = tuple(sorted(g.get("seqno", id(g)) for g in paths))
                if key not in read:
                    read[key] = _read_glyph_label(paths)
                if any(_box_label(t) for t in read[key]):
                    boxes.append(_glyph_box(pno, rect, paths, read[key], composite))
        # An inset is part of its composite box, not an entry of its own.
        boxes = [
            b
            for b in boxes
            if not any(
                c.composite
                and c is not b
                and _contains(c.rect, b.rect)
                and _area(b.rect) < 0.8 * _area(c.rect)
                for c in boxes
            )
        ]
        # A frame around other boxes (Elburn-SG draws one behind 'gp' and
        # 'c'), or a doubled outline around one label: keep the innermost.
        boxes.sort(key=lambda b: _area(b.rect))
        boxes = [
            b
            for i, b in enumerate(boxes)
            if not any(_contains(b.rect, o.rect) for o in boxes[:i])
        ]
        # One box drawn as two fills (Bethalto-SG 'c': two halves with the
        # label on the seam) is one box.
        by_label: dict[tuple, LegendBox] = {}
        for b in boxes:
            key = tuple(id(r) for r in b.label_rows)
            o = by_label.get(key)
            by_label[key] = (
                b
                if o is None
                else LegendBox(
                    pno,
                    (
                        min(o.x0, b.x0),
                        min(o.y0, b.y0),
                        max(o.x1, b.x1),
                        max(o.y1, b.y1),
                    ),
                    o.label,
                    o.label_rows,
                )
            )
        boxes = list(by_label.values())
        cols: list[list[LegendBox]] = []
        for b in sorted(boxes, key=lambda b: (b.x0, b.y0)):
            for col in cols:
                ref = col[0]
                overlap = min(ref.x1, b.x1) - max(ref.x0, b.x0)
                if overlap >= 0.6 * min(ref.width, b.width):
                    col.append(b)
                    break
            else:
                cols.append([b])
        columns += [
            sorted(c, key=lambda b: b.y0)
            for c in cols
            if len(c) >= MIN_BOXES and not _is_key_column(c)
        ]
    return columns


def _is_key_column(col: list[LegendBox]) -> bool:
    """Boxes lettered A, B, C ... (Joppa-G's stratigraphic column) key a
    description list; the letters are not unit codes."""
    letters = [b.label for b in col if re.fullmatch(r"[A-Z]{1,2}", b.label)]
    return len(letters) >= 0.7 * len(col) and len(set(letters)) >= MIN_BOXES


def _run_in_name(rows: list[Row]) -> tuple[str, list[str]] | None:
    """A run-in bold lead ("**Cahokia Formation, overlying ...** Alluvium ...").

    Returns (bold text, remaining lines) when the rows open in bold and
    regular text follows, else None (all bold: a heading, not a name).
    """
    bold: list[str] = []
    for i, r in enumerate(rows):
        t = r.text.strip()
        if r.all_bold:
            bold.append(t)
            continue
        p = (r.bold_prefix or "").strip()
        if (not p and not bold) or (p and not t.startswith(p)):
            return None
        if p:
            bold.append(p)
        rest = [t[len(p) :]] + [x.text for x in rows[i + 1 :]]
        return _join_lines(bold).rstrip(" .:;,-–—"), rest
    return None


_YEARS_RE = re.compile(r"\b(years|yrs)\b|\bB\.\s?P\.|\bBP\b|\bka\b|\bMa\b", re.I)
_NOTE_RE = re.compile(
    r"^(cross[- ]sections?|in cross|shown|where|informal|only|mapped|"
    r"undifferentiated|includ)",
    re.I,
)
# Column headers of a table legend, never a unit name.
_HEADER_RE = re.compile(r"^(map\s+)?(unit|symbol|label)s?$", re.I)


def _legend_age_heading(r: Row) -> bool:
    """A short age heading ("WISCONSIN EPISODE (~55,000 - 12,000 years B.P.)",
    "QUATERNARY DEPOSITS", or its second line "(10,000–0 years before
    present)"), not a sentence that mentions an age."""
    t = r.text.strip()
    if not t or len(t.split()) > 12 or t.endswith(".") or ";" in t:
        return False
    # A prose line that mentions an age ("lite Climacograptus putillus
    # indicates an upper Ordovician age. The") is not a heading.
    if not (t[0].isupper() or t[0].isdigit() or t[0] in "(~") or re.search(
        r"[a-z]\.\s", t
    ):
        return False
    if t.startswith("(") and t.endswith(")") and _YEARS_RE.search(t):
        return True
    if AGE_RE.search(t):
        return True
    # Kerning-split caps ("CRETACEOU S"): only for rows that are mostly capitals,
    # or a fossil list ("... Climacograptus ...") would match inside a word.
    letters = re.sub(r"[^A-Za-z]", "", t)
    return (
        bool(letters)
        and sum(ch.isupper() for ch in letters) >= 0.7 * len(letters)
        and bool(_AGE_COMPACT_RE.search(letters))
    )


# An all-caps run-in name, then the age in brackets and/or a dash, then the
# description (OGS OGQ sheets): "ALLUVIUM (Holocene)–Clay, silt, ...",
# "NELLIE BLY FORMATION (Pennsylvanian, Missourian) - In the Sperry Quad",
# "TERRACE GRAVEL—Unconsolidated gravel". The dash is often a text block of
# its own, missing from the line. The name's last word may not run into a
# capitalised word ("ALLUVIUM Clay": 'C' is not part of the name). Names
# join units with '&' ("SYLVAN SHALE & VIOLA GROUP", "BROMIDE, TULIP CREEK,
# & MCLISH FORMATIONS") and may be misspelt ("ARBUCKLE GROUP, undifferentated");
# a kerning gap may split "Mc LISH" (OGQ-90).
_CAPS_HEAD_RE = re.compile(
    r"^(?P<name>(?:Mc ?)?[A-Z][A-Z0-9'’.&/-]*(?:,?\s+(?:&\s+)?(?:Mc ?)?[A-Z][A-Z0-9'’.&/-]*)*"
    r"(?:,\s+[Uu]ndiff\w*|,\s+[Uu]ndivided)?)(?![A-Za-z0-9])"
    r"(?:\s*\((?P<age>(?:[^()]|\([^()]*\)){3,80})\))?"  # "(Holocene and Pleistocene(?))"
    r"\s*(?P<sep>[-–—⎯]+|:)?\s*"
    r"(?P<rest>\S.*)$",
    re.S,
)


def _caps_head(text: str) -> tuple[str, str | None, str] | None:
    """(name, age, rest) of an all-caps run-in head, or None."""
    m = _CAPS_HEAD_RE.match(text.strip())
    if not m:
        return None
    name, age, rest = m["name"].strip(" ,"), m["age"], m["rest"]
    if len(re.sub(r"[^A-Z]", "", name)) < 4 or not re.search(r"[a-z]", rest[:40]):
        return None
    if not (age or m["sep"] or re.match(r"[A-Z][a-z]", rest)):
        return None
    if age and not AGE_RE.search(age):
        # A map label in the head before the dash ("... FORMATIONS
        # UNDIFFERENTIATED (IPaw)—The West ...", OGQ-88) is not its age.
        # Otherwise "(N5)": a Munsell colour, not an age.
        if not (m["sep"] and BOX_CODE_RE.fullmatch(age.strip())):
            return None
        age = None
    return name, age, rest


# North American stages and series names used as age headings on
# correlation charts, beside the AGE_RE periods and epochs; and the British
# Ordovician and Cambrian series some charts use (OGQ-63, OGQ-88:
# "Blackriverian", "Llandeilo-Ashgillian", "Dolgellian- Maentwrogian").
_STAGE_RE = re.compile(
    r"\b(WOLFCAMPIAN|LEONARDIAN|GUADALUPIAN|OCHOAN|VIRGILIAN|MISSOURIAN|DESMOINESIAN|"
    r"ATOKAN|MORROWAN|CHESTERIAN|MERAMECIAN|OSAGEAN|KINDERHOOKIAN|CINCINNATIAN|"
    r"MOHAWKIAN|CHAZYAN|CANADIAN|CROIXAN|GULFIAN|COMANCHEAN|"
    r"BLACKRIVERI?AN|ROCKLANDIAN|KIRKFIELDIAN|SHERMANIAN|EDENIAN|MAYSVILLIAN|RICHMONDIAN|"
    r"WHITEROCKIAN|IBEXIAN|TURINIAN|CHATFIELDIAN|"
    r"TREMADOC(?:IAN)?|ARENIG(?:IAN)?|LLANVIRN(?:IAN)?|LLANDEILO(?:AN)?|CARADOC(?:IAN)?|"
    r"ASHGILL(?:IAN)?|DOLGELLI(?:AN)?|MAENTWROG(?:IAN)?|FFESTINIOG(?:IAN)?)\b",
    re.I,
)
_AGE_FILLER_RE = re.compile(
    r"\b(UPPER|LOWER|MIDDLE|LATE|EARLY|AND|TO|OR|SERIES|SYSTEM|STAGE)\b|\b[ULM]\.|[-–—?,/()\s]",
    re.I,
)


def _heading_name(name: str) -> bool:
    """A DMU or correlation heading, or a run of ages, not a unit name."""
    if DMU_HEADING_RE.match(name):
        return True
    rest = _STAGE_RE.sub(" ", AGE_RE.sub(" ", name))
    return bool(rest != name and not _AGE_FILLER_RE.sub("", rest))


# Contact labels set between legend boxes; never a unit name.
_SEPARATOR_RE = re.compile(r"^(angular\s+)?(un|dis|non)conformity\??$", re.I)


def _descriptive(text: str | None) -> bool:
    """Prose, not a name or a list of names ("McNairy Formation",
    "Mississippian and Devonian undifferentiated St. Laurent and ...")."""
    if not text:
        return False
    # Notes in brackets ("(cross sections only)") don't make a name prose.
    words = re.findall(r"[A-Za-z]+", re.sub(r"\([^)]*\)", " ", text))
    content = [w for w in words if w.islower() and w not in _STOP and len(w) > 2]
    return len(content) >= 3


def _legend_name(lines: list[Row]) -> str:
    """Name lines above a box, in order. A lowercase note line ("cross
    sections only") is put in brackets unless it has them already."""
    parts: list[str] = []
    note = False  # inside a bracketed note
    ordered = _reading_order(lines)
    for r in ordered:
        t = _clean(r.text)
        # A note is set apart from the name (bold name, plain note) or says
        # where the unit is shown; "Near-surface / Pennsylvanian / bedrock"
        # is one name.
        if (
            parts
            and t[:1].islower()
            and (note or _NOTE_RE.match(t) or (ordered[0].all_bold and not r.all_bold))
        ):
            if note:  # the note wraps: "(cross sections" + "only)"
                parts[-1] = parts[-1][:-1] + " " + t + ")"
                continue
            t, note = f"({t})", True
        else:
            note = False
        parts.append(t)
    return _join_lines(parts)


def _wordy(r: Row) -> bool:
    """Real text, not map-face OCR noise ("£2", "| AAT", "ea A!")."""
    return len(re.findall(r"[A-Za-z]{3,}", r.text)) >= 2 or (
        len(r.text.split()) == 1
        and bool(re.fullmatch(r"[A-Za-z]{4,}[.,;:]?", r.text.strip()))
    )


def _same_line(a: Row, b: Row) -> bool:
    ha, hb = a.y1 - a.y0, b.y1 - b.y0
    return abs(a.cy - b.cy) < 0.3 * max(min(ha, hb), 1.0)


def _reading_order(rows: list[Row]) -> list[Row]:
    """Rows top to bottom, pieces of one baseline left to right."""
    out: list[Row] = []
    for r in sorted(rows, key=lambda r: r.y0):
        if out and _same_line(r, out[-1]):
            # same baseline: insert by x among the trailing run
            j = len(out)
            while j > 0 and _same_line(r, out[j - 1]) and out[j - 1].x0 > r.x0:
                j -= 1
            out.insert(j, r)
        else:
            out.append(r)
    return out


def _legend_side_x0(
    col: list[LegendBox],
    starts: list[float],
    side_rows: list[Row],
    size: float,
    left: bool,
) -> float | None:
    """Left edge of the text column on one side of the boxes.

    For each box, the row nearest the box at the start of its entry votes
    with its x0. A column is accepted when enough boxes agree, so a map label
    that happens to sit next to one box can't define it.
    """
    cx0, cx1 = min(b.x0 for b in col), max(b.x1 for b in col)
    bw = sorted(b.width for b in col)[len(col) // 2]
    reach = max(3 * bw, 60.0)
    votes: list[float] = []
    for top in starts:
        near = [
            r
            for r in side_rows
            if top - 0.5 * size <= r.cy <= top + 3 * size and _wordy(r)
        ]
        if left:
            near = [r for r in near if r.x1 <= cx0 + 1 and cx0 - r.x1 <= reach]
            pick = max(near, key=lambda r: r.x1, default=None)
        else:
            near = [r for r in near if r.x0 >= cx1 - 1 and r.x0 - cx1 <= reach]
            pick = min(near, key=lambda r: r.x0, default=None)
        if pick is not None:
            votes.append(pick.x0)
    best, support = None, 0
    for v in votes:
        n = sum(1 for o in votes if abs(o - v) <= 1.5 * size)
        if n > support:
            best, support = v, n
    return best if support >= max(2, 0.4 * len(col)) else None


def _column_units(
    col: list[LegendBox], rows: list[Row], others: list[list[LegendBox]] = ()
) -> list[dict]:
    """One dict per box: code, name, description, age, page and bbox.

    ``others``: the page's other box columns. Text set between another
    column's boxes and this column's is that column's (UGS M-208: the
    surficial units' descriptions run up to the bedrock column's boxes), not
    a left-hand text column of this one."""
    pno = col[0].page
    label_ids = {id(r) for b in col for r in b.label_rows}
    page_rows = [r for r in rows if r.page == pno and id(r) not in label_ids]
    size = sorted(r.size for b in col for r in b.label_rows)[len(col) // 2] or 8.0
    bw = sorted(b.width for b in col)[len(col) // 2]
    cx0, cx1 = min(b.x0 for b in col), max(b.x1 for b in col)

    # Unit names centred above their box (UNIT column of a table legend).
    name_rows: dict[int, list[Row]] = {}
    floor = -1.0
    for i, b in enumerate(col):
        cands = [
            r
            for r in page_rows
            if r.y1 <= b.y0 + 0.5
            and r.y0 >= floor
            and r.x0 >= b.x0 - 2.5 * bw
            and r.x1 <= b.x1 + 2.5 * bw
            and abs((r.x0 + r.x1) / 2 - b.cx) <= 0.35 * max(r.x1 - r.x0, b.width)
            and not _HEADER_RE.match(r.text.strip())
            and not _SEPARATOR_RE.match(r.text.strip())
        ]
        stack, edge = [], b.y0
        for r in sorted(cands, key=lambda r: -r.y1):
            if edge - r.y1 > 1.3 * max(size, r.size) or len(stack) == 6:
                break
            stack.insert(0, r)
            edge = r.y0
        # Age headings atop the stack head the section ("Hudson Episode",
        # "(10,000-0 years before present)"); inside it they are part of the
        # name ("Near-surface / Pennsylvanian / bedrock").
        while stack and _legend_age_heading(stack[0]):
            stack.pop(0)
        name_rows[i] = stack
        floor = b.y1
    named = {id(r) for s in name_rows.values() for r in s}
    starts = [min([b.y0] + [r.y0 for r in name_rows[i]]) for i, b in enumerate(col)]

    # Rows that cross the box column: headings (episode, system) end an
    # entry. Other prose crossing it is the description itself on sheets
    # that set it below the box and name (Maple Park-SG), when most boxes
    # have such a paragraph just below; otherwise it ends the entry too.
    crossing = [
        r
        for r in page_rows
        if id(r) not in named
        and r.x0 < cx1 - 1
        and r.x1 > cx0 + 1
        and (
            r.x0 < cx0 - 0.5 * bw
            or r.x1 > cx1 + 0.5 * bw
            or _is_heading(r)
            or _legend_age_heading(r)
            or _SEPARATOR_RE.match(r.text.strip())
        )
    ]
    # A short row on a box's own line that crosses the column is that box's
    # name, set right of the box in a paragraph whose bbox starts left of it
    # (Maple Park-SG: "\t[gp]  **Grayslake Peat**").
    inline_name: dict[int, list[Row]] = {}
    for i, b in enumerate(col):
        hits = [
            r
            for r in crossing
            if b.y0 - 0.2 * size <= r.cy <= b.y1 + 0.2 * size
            and len(r.text.split()) <= 12
            and not _legend_age_heading(r)
            and _wordy(r)
        ]
        if hits:
            inline_name[i] = hits
    inline_ids = {id(r) for hs in inline_name.values() for r in hs}
    crossing = [r for r in crossing if id(r) not in inline_ids]
    prose = [
        r
        for r in crossing
        if _wordy(r)
        and not _is_heading(r)
        and not _legend_age_heading(r)
        and not _SEPARATOR_RE.match(r.text.strip())
    ]
    below_votes = sum(
        1
        for b in col
        if any(0 <= r.y0 - b.y1 <= 2.5 * max(size, r.size) for r in prose)
    )
    below_mode = below_votes >= max(2, 0.5 * len(col))
    cuts = [r for r in crossing if not (below_mode and r in prose)]
    below = [r for r in crossing if below_mode and r in prose]
    side = [
        r
        for r in page_rows
        if id(r) not in named
        and r not in crossing
        and id(r) not in inline_ids
        and (r.x1 <= cx0 + 1 or r.x0 >= cx1 - 1)
    ]
    left_cols = [
        o for o in others if o and o[0].page == pno and max(b.x1 for b in o) <= cx0
    ]
    if left_cols:

        def theirs(r: Row) -> bool:
            return r.x1 <= cx0 + 1 and any(
                max(b.x1 for b in o) <= r.x0 + size
                and min(b.y0 for b in o) - 3 * size
                <= r.cy
                <= max(b.y1 for b in o) + 30 * size
                for o in left_cols
            )

        side = [r for r in side if not theirs(r)]
    lx0 = _legend_side_x0(col, starts, side, size, left=True)
    rx0 = _legend_side_x0(col, starts, side, size, left=False)
    log.debug(
        "box column p%d x=%.0f-%.0f (%d boxes): text columns left=%s right=%s below=%s",
        pno + 1,
        cx0,
        cx1,
        len(col),
        lx0 and round(lx0),
        rx0 and round(rx0),
        below_mode,
    )

    def indent(r: Row) -> float:
        return r.x0 - rx0 if rx0 is not None else 0.0

    # Right of the boxes, a paragraph's first line may be indented ("Unit 4
    # (IPcv4): ..." sits 18 pt in on OGQ-76). Only where indented lines are
    # few: in a hanging-indent column most lines are, the heads are the
    # outdented ones, and a box centred on its head would take the line
    # above it, the previous entry's last.
    span = [
        r
        for r in side
        if r.x0 >= cx1 - 1
        and _wordy(r)
        and col[0].y0 - 2 * size <= r.cy <= col[-1].y1 + 30 * size
    ]
    flush = sum(1 for r in span if abs(indent(r)) <= 1.5 * max(size, r.size))
    indented = sum(
        1 for r in span if 1.5 * max(size, r.size) < indent(r) <= 3 * max(size, r.size)
    )
    paragraph_indents = rx0 is not None and indented <= 0.25 * flush
    # A hanging-indent column (UGS M-180 Dutch John: "NAME (AGE) - text" at
    # the column's edge, its other lines 36 pt in). The indented lines are
    # read, but each belongs to the flush head above it, never to the box it
    # happens to sit beside: a box centred on its head would take the
    # previous entry's last line.
    hung_n = sum(
        1 for r in span if 1.5 * max(size, r.size) < indent(r) <= 6 * max(size, r.size)
    )
    hanging = rx0 is not None and flush > 0 and hung_n > 0.25 * flush

    def _hung(r: Row) -> bool:
        d, s = indent(r), max(size, r.size)
        return (
            hanging
            and 1.5 * s < d <= 6 * s
            and bool(re.search(r"[a-z]{3}", r.text))
            and not DMU_HEADING_RE.match(r.text.strip())
        )

    def in_col(r: Row, x0: float | None, left: bool) -> bool:
        if x0 is None:
            return False
        d, s = r.x0 - x0, max(size, r.size)
        indented = (
            not left
            and paragraph_indents
            and 0 < d <= 3 * s
            and re.search(r"[a-z]{3}", r.text)
            and not DMU_HEADING_RE.match(r.text.strip())
        )
        if abs(d) > 1.5 * s and not indented and not (not left and _hung(r)):
            return False
        return r.x1 <= cx0 + 1 if left else r.x0 >= cx1 - 1

    def owner(r: Row) -> int | None:
        key = r.cy + 0.5 * max(size, r.size)
        i = max(
            (k for k, top in enumerate(starts) if top <= key),
            default=None,
            key=lambda k: starts[k],
        )
        if i is None:
            return None
        if not any(starts[i] < c.cy < r.cy for c in cuts):
            return i
        # Past a heading (or a table header) that ends entry i: lines set
        # between it and the next entry's start open that entry.
        nxt = i + 1
        if (
            nxt < len(starts)
            and r.cy < starts[nxt] + 0.5 * size
            and not any(r.cy < c.cy < starts[nxt] for c in cuts)
        ):
            return nxt
        return None

    assigned: dict[int, dict[str, list[Row]]] = defaultdict(
        lambda: {"left": [], "right": [], "below": []}
    )
    heads = sorted(
        (
            r
            for r in side
            if rx0 is not None
            and r.x0 >= cx1 - 1
            and abs(indent(r)) <= 1.5 * max(size, r.size)
        ),
        key=lambda r: r.y0,
    )

    def head_owner(r: Row) -> int | None:
        """Owner of a hung line: that of the nearest flush head above it."""
        above = [
            h for h in heads if h.y0 < r.y0 and r.y0 - h.y0 <= 40 * max(size, r.size)
        ]
        return owner(max(above, key=lambda h: h.y0)) if above else None

    for r in side:
        for which, x0 in (("left", lx0), ("right", rx0)):
            if in_col(r, x0, which == "left"):
                i = head_owner(r) if which == "right" and _hung(r) else owner(r)
                if i is not None:
                    assigned[i][which].append(r)
    for r in below:
        i = owner(r)
        if i is not None and r.y0 >= col[i].y1 - 0.5 * size:
            assigned[i]["below"].append(r)
    # Pieces of a column line that came out as separate rows ("Cahokia
    # Formation" + "[c]" after OCR) join the line they continue, as long as
    # they stay inside the column's width.
    for which, x0 in (("left", lx0), ("right", rx0)):
        col_rows = [r for parts in assigned.values() for r in parts[which]]
        if not col_rows:
            continue
        # The column's right edge, from its full lines: where most entries
        # are two lines, the short second lines ("flood plains", OGQ-78A)
        # would put it inside the first lines' last pieces.
        full = [r for r in col_rows if len(r.text.split()) >= 6] or col_rows
        x1 = sorted(r.x1 for r in full)[int(0.9 * (len(full) - 1))]
        if which == "left":
            x1 = min(x1, cx0 + 1)
        taken = {id(r) for r in col_rows}
        # A piece set inside another row's span on its line is a glyph that
        # row leaves a gap for (an 'IP' age symbol, a dash): appended after
        # the row, it would land mid-sentence.
        inner = {
            id(o)
            for o in side
            for t in side
            if t is not o and t.x0 < o.x0 and o.x1 <= t.x1 and _same_line(o, t)
        }
        for parts in assigned.values():
            for r in list(parts[which]):
                # Pieces may abut ("TERRACE GRAVEL" + "—Unconsolidated ...",
                # OGS), or overlap a little where a glyph sits in a gap of the
                # next piece ("unit 2 IP" + "( cv ): consists ...").
                for o in side:
                    if (
                        id(o) not in taken
                        and id(o) not in inner
                        and max(r.x0, r.x1 - 2 * size) < o.x0 <= x1
                        and o.x1 > r.x1
                        and o.x1 <= x1 + 2 * size
                        and _same_line(o, r)
                    ):
                        parts[which].append(o)
                        taken.add(id(o))

    def other_entry(r: Row) -> bool:
        """A flush run-in head ("OOLOGAH FORMATION (Pennsylvanian) — A thin
        ..."): an entry with no box of its own, a unit found only in the
        subsurface (OGQ-85); or the References heading after the legend. A
        part of the unit above ("VAN VACTER MEMBER—...") is not another entry."""
        if _end_heading(r, page_rows):
            return True
        caps = _caps_head(r.text) if abs(indent(r)) <= 1.5 * max(size, r.size) else None
        return caps is not None and not _PART_OF_UNIT_RE.search(caps[0])

    # A paragraph gap of more than ~3 lines ends a column's text (the
    # last box has no next box to bound it), and so does the head of an
    # entry set without a box, right of the boxes.
    for parts in assigned.values():
        for which in ("left", "right", "below"):
            kept: list[Row] = []
            for r in _reading_order(parts[which]):
                if kept and r.y0 - max(k.y1 for k in kept) > 3 * max(size, r.size):
                    break
                if (
                    kept
                    and which == "right"
                    and rx0 is not None
                    and not _same_line(r, kept[0])
                    and other_entry(r)
                ):
                    break
                kept.append(r)
            parts[which] = kept

    # Age headings; a heading set on two lines is one age.
    ages: list[tuple[float, str]] = []
    last: Row | None = None
    near = [c for c in cuts if _legend_age_heading(c) and c.y0 >= starts[0] - 12 * size]
    for c in sorted(near, key=lambda c: c.y0):
        if ages and last is not None and 0 <= c.y0 - last.y1 <= 1.5 * max(size, c.size):
            ages[-1] = (ages[-1][0], f"{ages[-1][1]} {_clean(c.text)}")
        else:
            ages.append((c.y0, _clean(c.text)))
        last = c

    out = []
    for i, b in enumerate(col):
        left_rows, right_rows = assigned[i]["left"], assigned[i]["right"]
        below_rows = assigned[i]["below"]
        name = head_age = None
        head_name = False
        right_lines = [r.text for r in right_rows]
        stacked = _legend_name(name_rows[i]) if name_rows[i] else None
        if stacked and (_YEARS_RE.search(stacked) or _heading_name(stacked)):
            # An age heading over the box, not its name: the entry's own
            # head is (OGQ-63's Ctg sits under "Blackriverian").
            stacked = None
        if stacked:
            name = stacked
        elif i in inline_name:
            name = _join_lines(r.text for r in _reading_order(inline_name[i]))
        elif right_rows:
            first = _join_lines(right_lines)
            # "Grayslake Peat (gp) ..."; OCR reads the brackets as "[gpl".
            m = re.match(
                rf"^(?P<name>[A-Z][^()\[\]]{{2,120}}?)\s*[(\[]\s*{re.escape(b.label)}"
                rf"\s*[)\]l|1I](?P<rest>.*)$",
                first,
                re.S,
            )
            run_in = _run_in_name(right_rows)
            caps = _caps_head(first)
            if m:  # "Grayslake Peat (gp) Intertongues ..."
                name, right_lines = m["name"], [m["rest"]]
            elif run_in and len(run_in[0].split()) <= 15:
                name, right_lines = run_in
            elif caps:  # "ALLUVIUM (Holocene)–Clay, silt, ..."
                name, head_age, rest = caps
                right_lines, head_name = [rest], True
            elif not left_rows and len(first.split()) <= 12 and not first.endswith("."):
                name, right_lines = first, []  # name only; any text is below
        left_text = _join_lines(r.text for r in left_rows)
        right_text = _join_lines(right_lines + [r.text for r in below_rows])
        if name and not stacked:
            # "Alluvium - Unconsolidated ..." / "Spearfish Formation - TRPs - Red ..."
            right_text = re.sub(r"^\s*[-–—⎯:]+\s*", "", right_text)
            right_text = re.sub(rf"^{re.escape(b.label)}\s*[-–—⎯:]+\s*", "", right_text)
        desc = (
            _clean("; ".join(t for t in (left_text.rstrip(" ;"), right_text) if t))
            or None
        )
        if not _descriptive(desc):
            # A name-only explanation whose "text" is just names: the unit
            # has a name here and its description elsewhere (if anywhere).
            if not name and desc and len(desc.split()) <= 12:
                name = desc
            desc = None
        if name and len(name) <= 8 and _box_label(name) and not head_name:
            name = None  # another box's code, not a name
        if name and (_YEARS_RE.search(name) or _heading_name(name)):
            # A heading fragment ("HUDSON 14,600 yrs BP"), or the age beside
            # a correlation-chart box ("PLEISTOCENE", "LEONARDIAN"), which
            # would otherwise lend its "name" to the described copy.
            name = None
        mine = (
            left_rows + right_rows + below_rows + name_rows[i] + inline_name.get(i, [])
        )
        xs = [b.x0, b.x1] + [v for r in mine for v in (r.x0, r.x1)]
        ys = [b.y0, b.y1] + [v for r in mine for v in (r.y0, r.y1)]
        age = head_age or next((t for y, t in reversed(ages) if y < starts[i]), None)
        out.append(
            {
                "label": b.label,
                "readings": b.readings,
                "name": _clean(name) if name else None,
                "description": desc,
                "age_text": age,
                "page": pno + 1,
                "bbox": [
                    round(min(xs), 1),
                    round(min(ys), 1),
                    round(max(xs), 1),
                    round(max(ys), 1),
                ],
            }
        )
    return out


OCR_REGION_DPI = 300
OCR_REGION_SIDE = 420.0  # points read on each side of the box column


def _ocr_legend_rows(
    doc: pymupdf.Document,
    col: list[LegendBox],
    rows: list[Row],
    glyph_map: dict[str, str],
) -> list[Row]:
    """OCR the region around a box column whose text isn't in the text layer.

    Some sheets keep the box labels as text but set the legend prose as an
    image (Elburn-SG, Maple Park-SG). Only this region is rendered, so the
    map face never goes through Tesseract. Rows come back in page
    coordinates; text the text layer already has, and the box labels, are
    dropped.
    """
    try:
        tessdata = pymupdf.get_tessdata()
    except Exception:  # pymupdf raises when Tesseract isn't installed
        tessdata = None
    if not tessdata:
        log.warning(
            "legend text on page %d is not in the text layer and Tesseract "
            "is not installed; skipping region OCR",
            col[0].page + 1,
        )
        return []
    page = doc[col[0].page]
    cx0, cx1 = min(b.x0 for b in col), max(b.x1 for b in col)
    clip = (
        pymupdf.Rect(
            cx0 - OCR_REGION_SIDE,
            col[0].y0 - 80,
            cx1 + OCR_REGION_SIDE,
            col[-1].y1 + 300,
        )
        & page.rect
    )
    pix = page.get_pixmap(dpi=OCR_REGION_DPI, clip=clip)
    with pymupdf.open(
        "pdf", pix.pdfocr_tobytes(language="eng", tessdata=tessdata)
    ) as ocr:
        scale = clip.width / ocr[0].rect.width
        ocr_rows = read_rows(ocr, glyph_map)
    known = [r for r in rows if r.page == col[0].page]
    out = []
    for r in ocr_rows:
        bbox = (
            clip.x0 + r.x0 * scale,
            clip.y0 + r.y0 * scale,
            clip.x0 + r.x1 * scale,
            clip.y0 + r.y1 * scale,
        )
        cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
        if any(b.x0 <= cx <= b.x1 and b.y0 <= cy <= b.y1 for b in col):
            continue
        area = max((bbox[2] - bbox[0]) * (bbox[3] - bbox[1]), 1e-6)
        if any(
            max(0, min(bbox[2], k.x1) - max(bbox[0], k.x0))
            * max(0, min(bbox[3], k.y1) - max(bbox[1], k.y0))
            > 0.5 * area
            for k in known
        ):
            continue
        out.append(
            Row(
                col[0].page,
                100_000 + r.block,
                r.text,
                bbox,
                r.size * scale,
                r.bold,
                r.all_bold,
                r.bold_prefix,
                r.label,
            )
        )
    log.info("region OCR of the legend on page %d: %d rows", col[0].page + 1, len(out))
    return out


def extract_box_legend(
    doc: pymupdf.Document,
    rows: list[Row],
    codes: CodeSet | None = None,
    *,
    source: str = "pdf_text",
    allow_ocr: bool = True,
    glyph_map: dict[str, str] | None = None,
) -> tuple[list[UnitRow], list[LegendBox]]:
    """Units read from legend-box columns, one row per distinct code.

    In archetype C the box labels are the code list; in archetype B labels
    must resolve against the feature codes (or the unit name must). A column
    with no legend text in the text layer is OCR'd region-only.
    """
    # Glyph-outline labels are read by OCR, and only against a code list:
    # an OCR'd label is never a code of its own (archetype C).
    columns = find_legend_columns(
        doc, rows, glyph_labels=allow_ocr and codes is not None
    )
    boxes = [b for c in columns for b in c]
    out: list[UnitRow] = []
    for col in columns:
        units = _column_units(col, rows, [c for c in columns if c is not col])
        col_source = source
        # Only the box labels are text (Elburn-SG): OCR the legend region.
        if (
            allow_ocr
            and source == "pdf_text"
            and not any(u["description"] or u["name"] for u in units)
        ):
            ocr_rows = _ocr_legend_rows(
                doc, col, rows, {**GEOAGE_GLYPHS, **(glyph_map or {})}
            )
            if ocr_rows:
                units = _column_units(
                    col, rows + ocr_rows, [c for c in columns if c is not col]
                )
                col_source = "pdf_ocr"
        for u in units:
            if not (u["name"] or u["description"]):
                continue
            hits: list[tuple[str, str, float, bool]] = []  # (code, how, conf, verified)
            if codes is not None and u["description"]:
                for n, code, text, mconf in _numbered_units(
                    normalize_code(u["label"]), u["description"], codes
                ):
                    conf = 0.95 * mconf * NUMBERED_UNIT_FACTOR
                    if col_source != source:
                        conf *= 0.85
                    out.append(
                        UnitRow(
                            f"{u['label']}{n}",
                            code,
                            f"{u['name']}, Unit {n}" if u["name"] else f"Unit {n}",
                            u["age_text"],
                            text,
                            u["page"],
                            u["bbox"],
                            round(conf, 2),
                            "box/numbered_unit",
                            True,
                            col_source,
                        )
                    )
            if codes is None:
                conf = (
                    0.85
                    if (u["name"] and u["description"])
                    else 0.8
                    if u["description"]
                    else 0.75
                )
                hits = [
                    (normalize_code(p), "box", conf, False)
                    for p in u["label"].split(",")
                    if normalize_code(p)
                ]
            else:
                if u["readings"]:
                    resolved, method, mconf = resolve_reading(codes, u["readings"])
                    mconf *= GLYPH_OCR_FACTOR
                else:
                    resolved, method, mconf = codes.resolve(
                        normalize_code(u["label"]), u["name"]
                    )
                if resolved:
                    hits = [(resolved, f"box/{method}", 0.95 * mconf, True)]
                elif not u["readings"]:
                    # "Qat2-7", "Qlay,Qlao", "QlgpQlgbp": one box, several units.
                    hits = [
                        (c, f"box/{m}", 0.95 * mc, True)
                        for c, m, mc in codes.expand(u["label"])
                    ]
                if not hits and (byname := codes.by_name(u["name"], set())):
                    hits = [(byname, "box/name", 0.95 * 0.75, True)]
            for norm, how, conf, verified in hits:
                if col_source != source:  # region OCR
                    conf *= 0.85
                out.append(
                    UnitRow(
                        u["label"],
                        norm,
                        u["name"],
                        u["age_text"],
                        u["description"] or "",
                        u["page"],
                        u["bbox"],
                        round(conf, 2),
                        how,
                        verified,
                        col_source,
                    )
                )
    return _merge_duplicates(out), boxes


def _desc_words(text: str | None) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _same_text(a: str | None, b: str | None, n: int = 8) -> bool:
    """The two descriptions start alike: one's first words are near the
    start of the other (one pass may keep a short head the other cut).
    Not anywhere inside it: a box entry that ran on over a whole column
    (UGS M-189) would match every unit."""
    wa, wb = _desc_words(a), _desc_words(b)
    if not wa or not wb:
        return False
    ka, kb = " ".join(wa[:n]), " ".join(wb[:n])
    return ka in " ".join(wb[: 2 * n]) or kb in " ".join(wa[: 2 * n])


def _contradicted(box_rows: list[UnitRow], text_rows: list[UnitRow]) -> bool:
    """The text pass describes a unit with text the box pass gives another
    unit: one of the two passes mispaired, and it is the text pass that
    pairs by proximity alone."""
    box = {r.unit_code_norm: r for r in box_rows if r.description}
    for t in text_rows:
        if not t.description or not t.verified:
            continue
        mine = box.get(t.unit_code_norm)
        if mine is not None and _same_text(mine.description, t.description):
            continue
        if any(
            _same_text(b.description, t.description)
            for c, b in box.items()
            if c != t.unit_code_norm
        ):
            return True
    return False


# Heads naming a part of the unit above them, not a unit of their own.
_PART_OF_UNIT_RE = re.compile(
    r"\b(MEMBERS?|BEDS?|TONGUES?|LENTILS?|FACIES|PARTS?|ZONES?)\b", re.I
)
# A run-in all-caps head inside a description: "... 215 meters. STILLWATER
# FORMATION—Predominantly ...", "SENORA FORMATION (Pennsylvanian) - Complex".
_INNER_CAPS_HEAD_RE = re.compile(
    r"(?:^|[.;]\s+)[A-Z][A-Z'’.&-]+(?:,?\s+&?\s*[A-Z][A-Z'’.&-]+)*,?"
    r"(?:\s+[Uu]ndiff\w*)?\s*(?:\([^()]{1,60}\))?\s*(?:[—–⎯]|\s-\s)"
)


def _runs_on(box_rows: list[UnitRow], text_rows: list[UnitRow]) -> bool:
    """The text pass ran entries together: a unit's text there goes on into
    another entry's head that its box text stops before. Boxes the GIS
    doesn't map have no code to start an entry with (OGQ-88's Kan took the
    Stillwater Formation, its Qal every Cretaceous unit)."""
    box = {r.unit_code_norm: r.description for r in box_rows if r.description}
    for t in text_rows:
        b = box.get(t.unit_code_norm)
        if (
            b
            and t.description
            and _same_text(b, t.description)
            and len(_INNER_CAPS_HEAD_RE.findall(t.description))
            > len(_INNER_CAPS_HEAD_RE.findall(b))
        ):
            return True
    return False


def _not_box_text(box_rows: list[UnitRow], text_rows: list[UnitRow]) -> list[UnitRow]:
    """Text-pass rows whose text is not a box unit's own: the text pass
    paired that text with a label by proximity, the box by its column."""
    return [
        t
        for t in text_rows
        if not any(_same_text(b.description, t.description) for b in box_rows)
    ]


# "Unit 4 (IPcv4): A grayish orange ..." inside a formation's entry: an
# informal unit mapped with a code of its own, the formation's plus the
# number (OGQ-76's Coffeyville: Pcv1-Pcv4). The bracketed label is often
# glyph pieces ("( cv )"), so the number is what is read.
_NUMBERED_UNIT_RE = re.compile(
    r"\b[Uu]nit\s+(\d{1,2})\s*(?:IP\s*)?(?:\([^()]{0,16}\))?\s*:\s*"
)
NUMBERED_UNIT_FACTOR = 0.9


def _numbered_units(
    label_norm: str, desc: str, codes: "CodeSet"
) -> list[tuple[str, str, str, float]]:
    """(number, feature code, description, confidence) of each numbered unit
    in an entry; nothing unless at least two resolve."""
    parts = _NUMBERED_UNIT_RE.split(desc)
    out = []
    for n, text in zip(parts[1::2], parts[2::2]):
        code, _, conf = codes.resolve(label_norm + n, None)
        if code and len(text.split()) >= 3:
            out.append((n, code, text.strip(), conf))
    return out if len(out) >= 2 else []


def _labels_without_entry(
    labels: set[str], rows: list[UnitRow], codes: CodeSet | None
) -> list[str]:
    """Box labels none of whose units got a row: by code (B), so a box read
    as 'C-dh' whose unit came from the text pass as 'Cdh' is not listed."""
    if codes is None:
        return sorted(
            labels
            - {
                normalize_code(p)
                for r in rows
                for p in (r.unit_code_raw or "").split(",")
            }
        )
    found = {r.unit_code_norm for r in rows}
    out = []
    for label in labels:
        hit = codes.resolve(label, None)[0]
        units = [hit] if hit else [c for c, _, _ in codes.expand(label)]
        if not units or not set(units) & found:
            out.append(label)
    return sorted(out)


def _inherit_members(rows: list[UnitRow], codes: CodeSet) -> list[UnitRow]:
    """Rows for parenthesised members ('Qms(Jn)') with no text of their own,
    from their parent's described row ('Qms'): the document describes the
    landslide deposits once, the GIS splits them by source rock (#16)."""
    have = {r.unit_code_norm for r in rows if r.description}
    best: dict[str, UnitRow] = {}
    for r in rows:
        c = r.unit_code_norm
        if (
            r.verified
            and r.description
            and (
                c not in best or r.extraction_confidence > best[c].extraction_confidence
            )
        ):
            best[c] = r
    add = []
    for parent, members in codes.members.items():
        p = best.get(parent)
        if p is None:
            continue
        for m in members:
            if m not in have:
                add.append(
                    UnitRow(
                        p.unit_code_raw,
                        m,
                        p.name,
                        p.age_text,
                        p.description,
                        p.page,
                        p.bbox,
                        round(p.extraction_confidence * 0.85, 2),
                        f"{p.match_method}/member",
                        True,
                        p.description_source,
                    )
                )
    return [
        r for r in rows if r.unit_code_norm not in {a.unit_code_norm for a in add}
    ] + add


def _with_named_children(
    rows: list[UnitRow], report: dict, codes: CodeSet
) -> list[UnitRow]:
    """Rows for feature codes with no entry of their own that their parent's
    text names: numbered levels ("terraces are numbered Qtg1, Qtg2, Qtg3"
    under Terrace gravels, Qtg) and lettered lithologies ("quartzite (q)
    interbedded with shale and siltstone (s)" under Big Cottonwood
    Formation, Yb, for Ybq and Ybs), both UGS M-190DM. The child takes the
    parent's whole text, below the review threshold. Parenthesised members
    inherit again first (:func:`_inherit_members`): the LLM pass can
    describe their parent ("Large exotic blocks mapped separately: (n) -
    Nugget Sandstone, ..." in M-190DM's Tkb, for Tkb(n)). ``report``'s
    counts are brought up to date."""
    before = {r.unit_code_norm for r in rows if r.description}
    rows = _inherit_members(rows, codes)
    best: dict[str, UnitRow] = {}
    for r in rows:
        c = r.unit_code_norm
        if r.description and (
            c not in best or r.extraction_confidence > best[c].extraction_confidence
        ):
            best[c] = r
    add = []
    for child in sorted(codes.by_norm):
        if child in best:
            continue
        numbered = re.fullmatch(r"(.+?)\d+", child)
        if numbered and numbered[1] in best:
            p = best[numbered[1]]
            named = re.search(
                rf"(?<![A-Za-z0-9]){re.escape(child)}(?![A-Za-z0-9])", p.description
            )
        elif len(child) > 2 and child[-1].islower() and child[:-1] in best:
            p = best[child[:-1]]
            named = re.search(rf"[a-z,]\s\({child[-1]}\)", p.description)
        else:
            continue
        if named:
            add.append(
                UnitRow(
                    p.unit_code_raw,
                    child,
                    p.name,
                    p.age_text,
                    p.description,
                    p.page,
                    p.bbox,
                    round(min(p.extraction_confidence, 0.85) * 0.8, 2),
                    f"{p.match_method.split('/')[0]}/named_child",
                    p.verified,
                    p.description_source,
                )
            )
    rows = rows + add
    if {r.unit_code_norm for r in rows if r.description} != before:
        found = {r.unit_code_norm for r in rows if r.unit_code_norm}
        expected = set(codes.by_norm)
        report["units"] = len(rows)
        report["with_description"] = sum(1 for r in rows if r.description)
        report["matched"] = len(expected & found)
        report["coverage"] = (
            round(report["matched"] / len(expected), 3) if expected else None
        )
        report["missing"] = sorted(expected - found)
    if add:
        report["named_children"] = [a.unit_code_norm for a in add]
    return rows


# A member or informal unit described inside its formation's entry, its
# code in brackets at the start of a sentence: a run-in head of its own,
# "Chelsea Sandstone (IPsnc; c; c,t): Variable sandstone unit ..." (OGQ-64's
# Senora Formation; 'c' and 'c,t' are its map-face labels), or prose, "The
# Atoka Formation (IPat) consists of ..." (OGQ-88's IPaw, Atoka and
# Wapanucka undifferentiated), "The Purcell Sandstone Member (Phyp) ...".
_MEMBER_MENTION_RE = re.compile(
    r"(?:^|(?<=[.;:]))\s*(?:The\s+)?"
    r"(?P<name>[A-Z][A-Za-z'’.-]*(?:\s+[A-Za-z][A-Za-z'’.-]*){0,5}?)\s*"
    r"\((?P<labels>[^()]{1,30})\)\s*(?P<colon>:)?\s*"
)
# A run-in member head with no code ("Croweburg coal: Poorly exposed",
# "Little Osage Shale : Similar to ..."): where the member before it ends.
_RUN_IN_HEAD_RE = re.compile(
    r"(?:^|(?<=[.;]))\s*[A-Z][A-Za-z'’-]*(?:\s+[A-Za-z'’-]+){1,3}\s?:\s"
)
# A sentence ends at '.' or ';' before a space, not inside '0.5-2”'.
_SENTENCE_RE = re.compile(r".+?(?:[.;](?=\s|$)|$)", re.S)
# A member a formation's text names with its code, anywhere in a sentence:
# "Formation divided into the lower Elm Fork Member (Pbe) and the upper Van
# Vacter Member (Pbv)" (OGQ-60's Blaine Formation). Its run-in caps head,
# "ELM FORK MEMBER—Three beds of gypsum ...", then describes that code.
_NAMED_MEMBER_RE = re.compile(
    r"(?P<name>(?:[A-Z][A-Za-z'’-]+\s+){1,4}(?:Member|Bed|Tongue|Lentil))\s*"
    r"\((?P<labels>[^()]{1,30})\)"
)
# A member set as a head inside its formation's text, its code in brackets
# before a dash: "Contains VERDEN SANDSTONE lentil (mapped as Pv)—Coarse-
# grained, calcareous, fossiliferous sandstone" (OGQ-77A's Marlow Formation).
_DASHED_MEMBER_RE = re.compile(
    r"(?P<name>[A-Z][A-Z'’-]+(?:\s+[A-Z][A-Z'’-]+)*(?:\s+[a-z]+)?)\s*"
    r"\((?:mapped\s+as\s+)?(?P<labels>[^()]{1,30})\)\s*[—–⎯]\s*"
)
# An informal unit a formation's text names mid-sentence, its own text
# later in the entry: "an intervening, interbedded limestone and shale
# interval termed the Nowata flagstones (IPnwf). ... The Nowata flagstone
# interval is 100 to 130 ft of interbedded shale and limestone ..."
# (OGQ-75 and OGQ-87's Nowata Formation).
_TERMED_MEMBER_RE = re.compile(
    r"\b(?:termed|called|named|known\s+as|referred\s+to\s+as)\s+(?:the\s+)?"
    r"(?P<name>[A-Z][A-Za-z'’-]*(?:\s+[A-Za-z][A-Za-z'’-]*){0,4}?)\s*"
    r"\((?P<labels>[^()]{1,30})\)"
)
# A sentence for _termed_text: one ending at '.', so a clause after ';'
# ("...; the top of which occurs 15 ft below the top of the formation")
# stays with the sentence it belongs to.
_FULL_SENTENCE_RE = re.compile(r".+?(?:\.(?=\s|$)|$)", re.S)
# A sentence about the whole formation ends an informal unit's text:
# "Further to the south, the shales of the Nowata Formation grade into ...",
# "Only the uppermost 150 ft of the formation is exposed ...".
_FORMATION_WORD_RE = re.compile(r"\b(?:formation|group)s?\b", re.I)
# How a bracketed label may match: never by family, tail or name.
_MEMBER_METHODS = (
    "exact",
    "glyph",
    "casefold",
    "age_alias",
    "penn_p",
    "triassic_t",
    "text_glyph",
)
MEMBER_HEAD_FACTOR = 0.9  # "Name (CODE): text", a head of its own
MEMBER_SENTENCE_FACTOR = 0.75  # "The Name (CODE) is ...", a sentence in prose
MEMBER_TERMED_FACTOR = 0.7  # "termed the Name (CODE)", its text sentences later


def _member_code(labels: str, codes: CodeSet) -> str | None:
    """The one feature code among a bracket's labels ('IPsnc; c; c,t').

    A bracket that opens with a space before a lower-case label lost its
    age glyph from the text layer: OGQ-75 prints "(IPnwf)" with the IP
    glyph in a font the text layer drops, so it reads "( nwf)". It names
    the one feature code with that tail after an age prefix ('Pnwf')."""
    hits = set()
    for label in re.split(r"[;,]\s*|\s+", labels.strip()):
        norm = normalize_code(label)
        if not norm or not CODE_RE.fullmatch(norm):
            continue
        hit, method, _ = codes.resolve(norm, None)
        if hit and method in _MEMBER_METHODS:
            hits.add(hit)
    if not hits:
        m = re.fullmatch(r"\s+([a-z][a-z0-9]{1,5})\s*", labels)
        tails = codes.by_tail.get(m[1], []) if m else []
        if len(tails) == 1:
            hits.add(tails[0][1])
    return hits.pop() if len(hits) == 1 else None


def _name_stems(text: str) -> list[str]:
    """Casefolded words without a plural 's': "Nowata flagstones" and "The
    Nowata Flagstone interval" share 'nowata flagstone'."""
    return [
        re.sub(r"(?<=[a-z]{3})s$", "", w.casefold())
        for w in re.findall(r"[A-Za-z][A-Za-z'’-]*", text)
    ]


def _termed_text(text: str, m: re.Match, codes: CodeSet) -> str:
    """The text of an informal unit a sentence names (_TERMED_MEMBER_RE):
    from the first later sentence that opens with its name ("The Nowata
    flagstone interval is ...") up to a sentence about the whole formation,
    another member's bracketed mention or a run-in head. '' when no
    sentence opens with its name."""
    name = _name_stems(m["name"])
    start = None
    for s in _FULL_SENTENCE_RE.finditer(text, m.end()):
        words = _name_stems(s.group())
        if words[:1] == ["the"]:
            words = words[1:]
        if words[: len(name)] == name:
            start = s.start()
            break
    if start is None:
        return ""
    keep = []
    for i, s in enumerate(_FULL_SENTENCE_RE.finditer(text, start)):
        sentence = s.group()
        if i and (
            _FORMATION_WORD_RE.search(sentence)
            or _RUN_IN_HEAD_RE.match(sentence)
            or any(
                _member_code(o["labels"], codes)
                for o in _MEMBER_MENTION_RE.finditer(sentence)
            )
        ):
            break
        keep.append(sentence)
    return _clean("".join(keep))


def _member_text(
    text: str, m: re.Match, mentions: list[re.Match], coded: list[re.Match]
) -> str:
    """The text a bracketed mention describes (see _mentioned_members).
    ``mentions``: every bracketed mention in ``text``; ``coded``: those
    naming a feature code."""
    if m["colon"]:
        # A run-in head: its paragraph, up to the next member head.
        later = [o.start() for o in mentions if o.start() > m.start()]
        later += [h.start() for h in _RUN_IN_HEAD_RE.finditer(text, m.end())]
        return _clean(text[m.end() : min(later, default=len(text))])
    later = [o.start() for o in coded if o.start() > m.start()]
    sentences = [
        s.group()
        for s in _SENTENCE_RE.finditer(text, m.start(), min(later, default=len(text)))
    ]
    if not sentences:
        return ""
    keep = [sentences[0]]
    if len(coded) > 1:
        # Units described in turn ("The Atoka Formation (IPat) ... The
        # Wapanucka Formation (IPw) ..."): the sentences up to the next one,
        # but not one about another of them first ("The Atoka and Wapanucka
        # Formations are mapped together ...").
        mine = m["name"].split()[0].lower()
        others = {o["name"].split()[0].lower() for o in coded if o is not m} - {mine}
        for s in sentences[1:]:
            words = [w.lower() for w in re.findall(r"[A-Za-z]+", s)]
            first = next((w for w in words if w == mine or w in others), None)
            if first is not None and first != mine:
                break
            keep.append(s)
    return _clean("".join(keep))


def _mentioned_members(
    texts: list[tuple], codes: CodeSet, described: set[str]
) -> list[UnitRow]:
    """Rows for feature codes the legend describes only inside another
    unit's entry, their code in brackets.

    ``texts``: (text, page, bbox, age, confidence, source) of the result's
    described rows and of the document's entries. Four forms:

    - ``_DASHED_MEMBER_RE``: a head inside the text, its sentence.
    - ``_MEMBER_MENTION_RE``, at a sentence start. A run-in head takes its
      paragraph, up to the next member head. A prose mention takes its
      sentence; when the entry names several units in turn, each takes the
      sentences up to the next.
    - ``_TERMED_MEMBER_RE``, an informal unit named mid-sentence: the later
      sentences that open with its name (``_termed_text``).
    - A run-in caps head named like a member a text names with its code
      (``_NAMED_MEMBER_RE``): the head's paragraph.

    Codes in ``described`` are skipped, and the first text that describes
    a code wins.
    """
    out: dict[str, UnitRow] = {}

    def add(code, raw, name, desc, age, page, bbox, conf, factor, how, source):
        if code in described or code in out:
            return
        if len(desc.split()) < 3 or not _prose_like(desc, min_lower=2):
            return
        out[code] = UnitRow(
            raw.strip(),
            code,
            _clean(name),
            age,
            desc,
            page,
            bbox,
            round(conf * factor, 2),
            how,
            True,
            source,
        )

    named: dict[str, tuple[str, str]] = {}  # member name, folded -> (code, label)
    for text, *_ in texts:
        for m in _NAMED_MEMBER_RE.finditer(text or ""):
            code = _member_code(m["labels"], codes)
            if code is not None:
                named.setdefault(_clean(m["name"]).casefold(), (code, m["labels"]))
    for text, page, bbox, age, conf, source in texts:
        text = text or ""
        for m in _DASHED_MEMBER_RE.finditer(text):
            code = _member_code(m["labels"], codes)
            if code is not None:
                sentence = _SENTENCE_RE.match(text, m.end())
                add(
                    code,
                    m["labels"],
                    m["name"],
                    _clean(sentence.group()) if sentence else "",
                    age,
                    page,
                    bbox,
                    conf,
                    MEMBER_HEAD_FACTOR,
                    "member_head",
                    source,
                )
        mentions = list(_MEMBER_MENTION_RE.finditer(text))
        # "Landslide deposits labeled Qls (Tfet) between ..." (MBMG 543): the
        # bracket qualifies another unit's label, and the sentence is about
        # that unit.
        found = [
            (
                m,
                None
                if _member_code(m["name"].split()[-1], codes)
                else _member_code(m["labels"], codes),
            )
            for m in mentions
        ]
        coded = [m for m, code in found if code is not None]
        for m, code in found:
            if code is not None:
                head = bool(m["colon"])
                add(
                    code,
                    m["labels"],
                    m["name"],
                    _member_text(text, m, mentions, coded),
                    age,
                    page,
                    bbox,
                    conf,
                    MEMBER_HEAD_FACTOR if head else MEMBER_SENTENCE_FACTOR,
                    "member_head" if head else "member_mention",
                    source,
                )
        for m in _TERMED_MEMBER_RE.finditer(text):
            code = _member_code(m["labels"], codes)
            if code is not None:
                add(
                    code,
                    m["labels"],
                    m["name"],
                    _termed_text(text, m, codes),
                    age,
                    page,
                    bbox,
                    conf,
                    MEMBER_TERMED_FACTOR,
                    "member_termed",
                    source,
                )
        if named:
            heads = [0] + [
                h.start() for h in _INNER_CAPS_HEAD_RE.finditer(text) if h.start()
            ]
            for i, at in enumerate(heads):
                para = text[at : heads[i + 1] if i + 1 < len(heads) else len(text)]
                caps = _caps_head(re.sub(r"^[.;\s]+", "", para))
                hit = named.get(_clean(caps[0]).casefold()) if caps else None
                if hit is not None:
                    add(
                        hit[0],
                        hit[1],
                        caps[0],
                        _clean(caps[2]),
                        caps[1] or age,
                        page,
                        bbox,
                        conf,
                        MEMBER_HEAD_FACTOR,
                        "member_named",
                        source,
                    )
    return list(out.values())


def _member_name(e: "Entry", rows: list[Row]) -> str:
    """The name of a member head set apart from its bracket or dash: OGQ-64's
    underlined "Chelsea Sandstone" is a text block of its own, so the entry
    reads "(IPsnc; c; c,t): Variable ..."; OGQ-44's "VAN VACTER MEMBER" and
    "—Six beds of gypsum ..." are two blocks. The name is a short row
    ending just left of the bracket on its baseline; '' when there is none."""
    head = e.head
    if not re.match(r"\s*(?:[(—–⎯]|-\s)", head.text):
        return ""
    for r in rows:
        if (
            r is not head
            and r.page == head.page
            and _name_words(r.text) <= 6
            and _same_line(r, head)
            and -1 <= head.x0 - r.x1 <= 2 * head.size
        ):
            return r.text.strip() + " "
    return ""


def _with_members(
    rows: list[UnitRow],
    entries: list["Entry"],
    codes: CodeSet,
    source: str,
    doc_rows: list[Row],
) -> list[UnitRow]:
    """``rows`` plus _mentioned_members from their descriptions and from the
    document's entries; a name-only row, or one with its parent's text,
    gives way to a member's text."""
    entry_conf = 0.9 if source == "pdf_text" else round(0.9 * 0.85, 2)
    texts = [
        (
            r.description,
            r.page,
            r.bbox,
            r.age_text,
            r.extraction_confidence,
            r.description_source,
        )
        for r in rows
        if r.verified and r.description
    ]
    texts += [
        (
            _member_name(e, doc_rows) + e.text,
            e.page + 1,
            e.bbox,
            e.age_text,
            entry_conf,
            source,
        )
        for e in entries
    ]
    # A row whose text names its own code as a member of the unit it
    # describes ("Formation divided into the lower Elm Fork Member (Pbe) and
    # the upper Van Vacter Member (Pbv)") has its parent's text: a label set
    # inside the formation's box took it (OGQ-44's Pbv). The member's own
    # head may replace it.
    parents = {
        r.unit_code_norm
        for r in rows
        if r.description
        and any(
            _member_code(m["labels"], codes) == r.unit_code_norm
            for m in _NAMED_MEMBER_RE.finditer(r.description)
        )
    }
    found = _mentioned_members(
        texts, codes, {r.unit_code_norm for r in rows if r.description} - parents
    )
    if not found:
        return rows
    new = {r.unit_code_norm for r in found}
    return [r for r in rows if r.unit_code_norm not in new] + found


def _merge_passes(win: list[UnitRow], other: list[UnitRow]) -> list[UnitRow]:
    """``win`` plus the verified, described rows of ``other`` for codes
    ``win`` leaves undescribed; a name-only row of ``win`` for such a code
    gives way to the described one."""
    described = {r.unit_code_norm for r in win if r.description}
    add: dict[str, UnitRow] = {}
    for r in other:
        c = r.unit_code_norm
        if (
            r.verified
            and r.description
            and c
            and c not in described
            and (c not in add or r.extraction_confidence > add[c].extraction_confidence)
        ):
            add[c] = r
    return [r for r in win if r.unit_code_norm not in add] + list(add.values())


def _merge_duplicates(rows: list[UnitRow]) -> list[UnitRow]:
    """One row per code: a legend repeated on another sheet, or a unit boxed
    twice (once per cross-section), is one unit. The longest description wins;
    a missing name or age is taken from the other copies."""
    best: dict[str, UnitRow] = {}
    order: list[str] = []
    for r in rows:
        prior = best.get(r.unit_code_norm)
        if prior is None:
            best[r.unit_code_norm] = r
            order.append(r.unit_code_norm)
            continue

        def rank(x: UnitRow):
            return (
                bool(x.description),
                x.description_source == "pdf_text",
                len(x.description),
            )

        keep, other = (r, prior) if rank(r) > rank(prior) else (prior, r)
        keep.name = keep.name or other.name
        keep.age_text = keep.age_text or other.age_text
        best[r.unit_code_norm] = keep
    return [best[k] for k in order]


# A stratigraphic-column key before a unit name: "K   McNairy Formation Sand,
# silt, ...", "AA St. Louis Limestone ...", "4. Clore ...".
_KEY_PREFIX_RE = re.compile(r"^(?:[A-Z]{1,2}|\d{1,2})[.)]?\s+(?=[A-Z])")


def _continued(e: "Entry", order: list["Entry"]) -> list["Entry"]:
    """``e`` and the entries after it that continue its paragraph: same page
    and column, no paragraph gap, not a new keyed entry. The segmenter can
    cut a stratigraphic-column paragraph after its first line ("West Baden
    Sandstone comprises the Cypress Sandstone (youngest), ... and" /
    "Bethel Sandstone (oldest). It is composed of ...", Massac-G)."""
    out = [e]
    try:
        i = order.index(e)
    except ValueError:
        return out
    for nxt in order[i + 1 :]:
        last, head = out[-1].rows[-1], nxt.rows[0]
        size = max(last.size, head.size)
        x0 = min(r.x0 for r in out[0].rows)
        if (
            nxt.page != e.page
            or not (x0 - 2 * size <= head.x0 <= x0 + 3 * size)
            or not (-0.5 * size <= head.y0 - last.y1 <= 1.2 * size)
            or _KEY_PREFIX_RE.match(head.text.strip())
            or _is_heading(head)
        ):
            break
        out.append(nxt)
    return out


def _fill_from_text(
    units: list[UnitRow],
    text_rows: list[UnitRow],
    entry_tiers: list[list[tuple["Entry", str | None, str]]],
    order: list["Entry"] | None = None,
) -> None:
    """Give name-only legend units the description of the text entry for
    the same unit: same code first, else the entry that names the unit
    (bedrock sheets keep descriptions in a stratigraphic column keyed by
    letters, not codes: "Ullin Limestone is a light gray ...").

    ``entry_tiers`` are searched in order (entries with a head, then entries
    led by a column key, then every paragraph); the first tier with any
    match decides, and only a unique match is taken. The key is not part of
    the description. ``order`` (all DMU entries in reading order) lets a
    paragraph the segmenter cut short be read to its end.
    """
    by_code = {
        r.unit_code_norm: r
        for r in text_rows
        if r.unit_code_norm and _descriptive(r.description)
    }
    for u in units:
        if u.description:
            continue
        t = by_code.get(u.unit_code_norm)
        if t is not None:
            u.description, u.page, u.bbox = _clean(t.description), t.page, t.bbox
            u.match_method += "+text"
            continue
        want = _name_tokens(u.name)
        if not want:
            continue
        # The paragraph must open with the unit's name ("Ullin Limestone is
        # ...", "Clore Sandstone, shale, and ..."), and be more than the name
        # itself (the legend's own line is an entry too).
        n_words = len(u.name.split())
        own = _clean(u.name).lower()
        hits = []
        for tier in entry_tiers:
            for e, name, desc in tier:
                full = _KEY_PREFIX_RE.sub(
                    "", _clean(((name or "") + " " + desc)), count=1
                )
                if not full or full.lower() == own or own.startswith(full.lower()):
                    continue
                # It opens with the name: "Clore Sandstone, ...", "Mounds/Grover
                # Gravel is ...", not "The Metropolis is interpreted as ...".
                head = " ".join(full.split()[: n_words + 2])
                first = _name_tokens(full.split()[0], drop_generic=False)
                if not (
                    want <= _name_tokens(head)
                    and first & _name_tokens(u.name, drop_generic=False)
                ):
                    continue
                if order and len(full.split()) < 40:
                    more = _continued(e, order)[1:]
                    if more:
                        full = _clean(" ".join([full] + [x.text for x in more]))
                if _descriptive(full):
                    hits.append((e, full))
            if hits:
                break
        if len(hits) == 1:
            e, full = hits[0]
            u.description, u.page, u.bbox = full, e.page + 1, e.bbox
            u.match_method += "+name_text"
            u.extraction_confidence = min(u.extraction_confidence, 0.75)


def _legend_score(rows: list[UnitRow], labels: set[str], codes: CodeSet | None) -> int:
    """Described units a result gets right: codes in the feature set (B), or
    codes printed in a legend box (C); the boxes are the sheet's code list."""
    if codes is not None:
        return len({r.unit_code_norm for r in rows if r.verified and r.description})
    return len(
        {r.unit_code_norm for r in rows if r.description and r.unit_code_norm in labels}
    )


# --------------------------------------------------------------------------
# OCR
# --------------------------------------------------------------------------

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def needs_ocr(path: Path) -> bool:
    """Images, and PDFs where most pages have no usable text layer. A report
    with a few figure pages keeps its text; a 1-page scan of a map sheet, or
    a scanned pamphlet, gets OCR."""
    if path.suffix.lower() in IMAGE_EXTS:
        return True
    with pymupdf.open(path) as doc:
        counts = page_word_counts(doc)
    sparse = sum(c < MIN_WORDS_PER_PAGE for c in counts)
    return bool(counts) and sparse * 2 >= len(counts)


def _text_layer_first(path: Path) -> bool:
    """Read the text layer before OCR: at least one page has one. A map
    sheet with a photo or an inset map on a page of its own (Kalamazoo
    County SGM-24-02) keeps its vector text; OCR only runs if that text
    gives no units."""
    if path.suffix.lower() in IMAGE_EXTS:
        return False
    with pymupdf.open(path) as doc:
        return any(c >= MIN_WORDS_PER_PAGE for c in page_word_counts(doc))


OCR_TIMEOUT = 1800  # seconds; a 100-megapixel map scan takes about a minute
# Tesseract's limit per page, under OCR_TIMEOUT. ocrmypdf's default (180 s)
# skips a dense scanned plate without a word: UGS M-243DM's 120-megapixel
# Plate 2 (its whole DMU) came back with no text layer.
TESSERACT_TIMEOUT = 1200
_OCR_SKIPPED_RE = re.compile(r"took too long to OCR - skipping")


def ocr_to_pdf(path: Path, workdir: Path, timeout: float = OCR_TIMEOUT) -> Path:
    """Run ocrmypdf (Tesseract) and return the searchable PDF.

    ocrmypdf comes from the ``ocr`` dependency group (``uv run --group ocr``)
    and needs the ``tesseract`` binary; Ghostscript is not needed (it
    rasterises with pypdfium and writes plain PDF, not PDF/A). A page
    Tesseract still gives up on is logged: it is in the output with no
    text."""
    exe = shutil.which("ocrmypdf")
    if exe is None:
        raise RuntimeError(
            "ocrmypdf is not installed: run with `uv run --group ocr` "
            "(and apt install tesseract-ocr / brew install tesseract)"
        )
    out = workdir / (path.stem + ".ocr.pdf")
    cmd = [
        exe,
        "--deskew",
        "--rotate-pages",
        "--force-ocr",
        "--output-type",
        "pdf",
        "--max-image-mpixels",
        "1000",
        "--tesseract-timeout",
        str(min(TESSERACT_TIMEOUT, int(timeout))),
    ]
    if path.suffix.lower() in IMAGE_EXTS:
        cmd += ["--image-dpi", "300"]
    cmd += [str(path), str(out)]
    log.info("OCR: %s", " ".join(cmd))
    p = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=timeout)
    skipped = len(_OCR_SKIPPED_RE.findall(p.stderr or ""))
    if skipped:
        log.warning("OCR of %s: Tesseract timed out on %d page(s)", path, skipped)
    return out


def extract_file(
    path: Path,
    codes: CodeSet | None = None,
    *,
    glyph_map: dict[str, str] | None = None,
    allow_ocr: bool = True,
    llm=None,
    ocr_dir: Path | None = None,
    reference: dict[str, tuple[str | None, str | None]] | None = None,
) -> tuple[list[UnitRow], dict]:
    """Extract DMU rows from a PDF or image file. With ``ocr_dir``, the OCR
    output is kept there and reused by a later call on the same file.

    ``report["dmu_heading"]``: the DMU or explanation heading of the text
    read (the text layer, or the OCR output when it was read), or None; see
    :func:`dmu_heading` and :func:`_llm_document`."""
    path = Path(path)
    if path.suffix.lower() not in IMAGE_EXTS:
        # A bookmarked DMU needs no layout inference, and no OCR: GRI map
        # documents have figure pages that would send the whole file to it.
        with pymupdf.open(path) as doc:
            outline = extract_outline_units(
                doc, codes, glyph_map=glyph_map, reference=reference
            )
        if outline is not None and outline[0]:
            rows, report = outline
            report["description_source"] = "pdf_text"
            return rows, report
    rows, report, source = [], {}, "pdf_text"
    headed = None
    if _text_layer_first(path):
        with pymupdf.open(path) as doc:
            rows, report = extract_units(
                doc,
                codes,
                glyph_map=glyph_map,
                source=source,
                llm=llm,
                allow_ocr=allow_ocr,
            )
            headed = dmu_heading(doc)
    if not rows and allow_ocr and needs_ocr(path):
        source = "pdf_ocr"
        with tempfile.TemporaryDirectory(prefix="dmu_") as tmp:
            work = Path(ocr_dir) if ocr_dir is not None else Path(tmp)
            cached = work / (path.stem + ".ocr.pdf")
            target = cached if cached.exists() else ocr_to_pdf(path, work)
            with pymupdf.open(target) as doc:
                rows, report = extract_units(
                    doc,
                    codes,
                    glyph_map=glyph_map,
                    source=source,
                    llm=llm,
                    allow_ocr=allow_ocr,
                )
                headed = dmu_heading(doc)
    elif not report:
        with pymupdf.open(path) as doc:  # no text layer and no OCR
            rows, report = extract_units(
                doc,
                codes,
                glyph_map=glyph_map,
                source=source,
                llm=llm,
                allow_ocr=allow_ocr,
            )
    report["description_source"] = source
    report["dmu_heading"] = headed
    return rows, report


# --------------------------------------------------------------------------
# Inputs and outputs
# --------------------------------------------------------------------------

NAME_COLUMNS = (
    "Formation_Name",
    "MAPUNITS",
    "UnitName",
    "MapUnitName",
    "MapUnitNam",
    "Name",
    "GLG_NAME",
    "FORMATION_",
    "unitname",
    "name",
)


def code_glyphs(schema_family: str | None) -> dict[str, str]:
    """The code-glyph map of a detect_schema family ({} if none or unknown)."""
    if not schema_family:
        return {}
    from ingest import detect_schema

    fam = detect_schema.FAMILY_BY_NAME.get(schema_family)
    return dict(fam.code_glyphs) if fam else {}


# Glyph conventions of publishers whose GIS layouts have no schema family to
# carry them: (stand-ins in the GIS codes, as Family.code_glyphs; overrides
# for GeoAge-font text in their PDFs, as --glyph-map).
PUBLISHER_GLYPHS: dict[str, tuple[dict[str, str], dict[str, str]]] = {
    "Colorado Geological Survey": (CGS_CODE_GLYPHS, CGS_GEOAGE_GLYPHS),
}


def publisher_glyphs(publisher: str | None) -> tuple[dict[str, str], dict[str, str]]:
    """(code glyphs, PDF GeoAge overrides) for an ngmdb_item.publisher."""
    code, pdf = PUBLISHER_GLYPHS.get(publisher or "", ({}, {}))
    return dict(code), dict(pdf)


def codes_from_gis(
    src: str,
    layer: str | None,
    code_col: str,
    name_col: str | None = None,
    glyphs: dict[str, str] | None = None,
) -> CodeSet:
    import pyogrio

    df = pyogrio.read_dataframe(src, layer=layer, read_geometry=False)
    if name_col is None:
        name_col = next((c for c in NAME_COLUMNS if c in df.columns), None)
    names: dict[str, str | None] = {}
    for _, r in df.iterrows():
        c = r[code_col]
        if c is None or str(c).strip() == "":
            continue
        name = r[name_col] if name_col else None
        name = (
            None
            if name is None or name != name or not str(name).strip()
            else str(name).strip()
        )
        if names.get(str(c).strip()) is None:
            names[str(c).strip()] = name
    return CodeSet(names, glyphs)


AGE_COLUMNS = ("AGE_TEXT", "Age", "AGE", "UnitAge", "age")


def reference_from_gis(
    src: str,
    layer: str | None,
    code_col: str,
    name_col: str | None = None,
    age_col: str | None = None,
) -> dict[str, tuple[str | None, str | None]]:
    """(name, age) per code from a unit table (GRI ``<park>unit``), for
    ``extract_outline_units``."""
    import pandas as pd
    import pyogrio

    df = pyogrio.read_dataframe(src, layer=layer, read_geometry=False)
    name_col = name_col or next((c for c in NAME_COLUMNS if c in df.columns), None)
    age_col = age_col or next((c for c in AGE_COLUMNS if c in df.columns), None)

    def value(r, col):
        v = r[col] if col else None
        return None if v is None or pd.isna(v) or not str(v).strip() else str(v).strip()

    out: dict[str, tuple[str | None, str | None]] = {}
    for _, r in df.iterrows():
        c = value(r, code_col)
        if c is not None:
            out.setdefault(c, (value(r, name_col), value(r, age_col)))
    return out


PREFER_RE = re.compile(r"pamphlet|text|booklet|explanation|plate", re.I)
# A file named for the surficial map (pl3_sg.pdf, dakota_plt3_surficial.pdf,
# chis_srf.pdf): this corpus is surficial-first, like the layer the ingester
# picks (detect_schema._SURFICIAL_HINT).
SURFICIAL_DOC_RE = re.compile(
    r"(?<![a-z])(?:sg(?:pg)?|srf|surf[a-z]*|quat[a-z]*)(?![a-z])", re.I
)
# Sibling documents tried per dataset. A county atlas is six to ten plates,
# one of them the surficial map: under a cap of five, which plates were read
# was down to their order (MGS, #19).
MAX_DOCS = 12
DOC_EXTS = {".pdf"} | IMAGE_EXTS


def _ref_ext(r: dict) -> str:
    return Path(
        (r.get("storage_key") or r.get("url") or "").split("?")[0]
    ).suffix.lower()


def rank_sibling_docs(refs: list[dict]) -> list[dict]:
    """PDF/image siblings: files named for the surficial map first, then
    preferred names (pamphlet|text|...). The name is the stored file's as
    well as the URL's: a DSpace bitstream URL ends in /content."""
    ext = _ref_ext
    docs = [
        r
        for r in refs
        if ext(r) in DOC_EXTS or (r.get("file_type") or "").lower() == "pdf"
    ]

    def key(r):
        names = " ".join(
            Path((r.get(k) or "").split("?")[0]).name for k in ("url", "storage_key")
        )
        hint = f"{r.get('anchor_text') or ''} {names}"
        return (
            0 if SURFICIAL_DOC_RE.search(names) else 1 if PREFER_RE.search(hint) else 2,
            0 if ext(r) == ".pdf" else 1,
        )

    return sorted(docs, key=key)


# PDFs inside a dataset's zips (Vermont GS ships the report and map sheet
# in the GIS zip, and some records link only the zip). Members over this
# size are skipped.
MAX_MEMBER_BYTES = 400 * 1024**2


def archive_refs(refs: list[dict]) -> list[dict]:
    return [r for r in refs if _ref_ext(r) == ".zip"]


def _is_appledouble(name: str) -> bool:
    """Whether a zip member is macOS's AppleDouble metadata for another file
    (__MACOSX/Plates/._Plate1.pdf): a few KB of resource fork named like the
    file it describes, not a PDF. Archives zipped on a Mac carry one per
    member (most Colorado GS zips do)."""
    parts = name.replace("\\", "/").split("/")
    return "__MACOSX" in parts[:-1] or parts[-1].startswith("._")


def is_pdf_member(entry) -> bool:
    """Whether a zip member (an s3_cache.ZipEntry) is a PDF worth reading."""
    if entry.filename.endswith("/") or not entry.filename.lower().endswith(".pdf"):
        return False
    if _is_appledouble(entry.filename):
        return False
    if entry.file_size > MAX_MEMBER_BYTES:
        log.info("skipping zip member %s: %d bytes", entry.filename, entry.file_size)
        return False
    return True


def zip_pdfs(s3, bucket: str, ref: dict, out: Path):
    """(member name, local path) of the PDFs in a dataset's zip, read out of it
    with Range requests (s3_cache.zip_members), not by downloading the whole
    archive: a GIS zip can be gigabytes of rasters around one pamphlet. A zip
    that can't be read ends the iteration with a warning; the rest of the
    dataset's files are still tried."""
    members = s3_cache.zip_members(
        s3,
        bucket,
        ref["storage_key"],
        out,
        select=is_pdf_member,
        name=lambda e: f"member_{e.index}.pdf",
    )
    while True:
        try:
            entry, path = next(members)
        except StopIteration:
            return
        except Exception as e:
            log.warning("ref %s: cannot read zip: %s", ref["id"], e)
            return
        yield entry.filename, path


def pdf_members(zip_path: Path, out_dir: Path) -> list[tuple[str, Path]]:
    """Extract the PDF members of a zip as (member name, local path).

    Members are written under generated names, never their own paths
    (archive names are untrusted).
    """
    import zipfile

    out = []
    with zipfile.ZipFile(zip_path) as zf:
        for i, info in enumerate(zf.infolist()):
            if info.is_dir() or not info.filename.lower().endswith(".pdf"):
                continue
            if _is_appledouble(info.filename):
                continue
            if info.file_size > MAX_MEMBER_BYTES:
                log.info(
                    "skipping %s in %s: %d bytes",
                    info.filename,
                    zip_path.name,
                    info.file_size,
                )
                continue
            dest = out_dir / f"member_{i}.pdf"
            with zf.open(info) as src, dest.open("wb") as fh:
                shutil.copyfileobj(src, fh)
            out.append((info.filename, dest))
    return out


def write_review_queue(
    rows, path: Path, *, context: dict, json_fields: tuple[str, ...] = ("bbox",)
) -> int:
    """Append the rows under REVIEW_THRESHOLD to the CSV at ``path``, each
    after the ``context`` columns; the header goes in when the file is new.
    The row fields named in ``json_fields`` are written as JSON."""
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
            for k in json_fields:
                d[k] = json.dumps(d[k])
            w.writerow({**context, **d})
    return len(pending)


PDF_SOURCES = ("pdf_text", "pdf_ocr")


def _db_text(v):
    """PostgreSQL text can't hold NUL, which some PDF text layers and Word
    .doc files carry."""
    return v.replace("\x00", "") if isinstance(v, str) else v


_MAP_UNIT_UPSERT = """
    INSERT INTO map_unit (dataset_id, unit_code_raw, unit_code_norm, unit_code_fold,
                          name, age_text, description, description_source,
                          source_filereference_id, source_locator, extraction_confidence)
    VALUES (:dataset_id, :raw, :norm, :fold, :name, :age, :descr, :src, :frid,
            CAST(:loc AS jsonb), :conf)
    ON CONFLICT (dataset_id, unit_code_norm, description_source) DO UPDATE
       SET unit_code_raw = EXCLUDED.unit_code_raw, unit_code_fold = EXCLUDED.unit_code_fold,
           name = EXCLUDED.name, age_text = EXCLUDED.age_text,
           description = EXCLUDED.description,
           source_filereference_id = EXCLUDED.source_filereference_id,
           source_locator = EXCLUDED.source_locator,
           extraction_confidence = EXCLUDED.extraction_confidence,
           updated_at = NOW()
"""


def upsert_map_unit(
    conn,
    dataset_id,
    *,
    raw,
    norm,
    name,
    age,
    description,
    source,
    filereference_id,
    locator: dict,
    confidence,
    only_untagged: bool = False,
) -> None:
    """Insert or update one map_unit row (#3), keyed on (dataset, code,
    source); vgs_legend and csd_units write theirs through it too. Strings
    lose NUL bytes (``_db_text``). With ``only_untagged`` an existing row
    another extractor tagged as its own (``source_locator.extractor``) is
    left as it is."""
    from sqlalchemy import text

    sql = _MAP_UNIT_UPSERT
    if only_untagged:
        sql += "     WHERE map_unit.source_locator->>'extractor' IS NULL\n"
    params = {
        "dataset_id": dataset_id,
        "raw": raw,
        "norm": norm,
        "fold": fold_unit_code(norm),
        "name": name,
        "age": age,
        "descr": description,
        "src": source,
        "frid": filereference_id,
        "loc": json.dumps(locator),
        "conf": confidence,
    }
    conn.execute(text(sql), {k: _db_text(v) for k, v in params.items()})


def write_map_units(
    conn,
    dataset_id,
    filereference_id,
    rows: list[UnitRow],
    member: str | None = None,
    *,
    replace: bool = True,
) -> int:
    """Replace the dataset's PDF-extracted map_unit rows (#3) with ``rows``;
    rows from other sources (GIS tables, LLM, manual) are left alone, and
    so are PDF rows another extractor tagged as its own
    (``source_locator.extractor``: vgs_legend, csd_units).

    ``member`` is the PDF's path inside the archive ``filereference_id``
    when it came from one; it goes into ``source_locator``. With
    ``replace=False`` the rows are added to those already written: the
    units a second document of the same dataset describes
    (:func:`fill_from_documents`).
    """
    from sqlalchemy import text

    if conn.execute(text("SELECT to_regclass('map_unit')")).scalar() is None:
        raise RuntimeError("map_unit table missing: apply the #3 migration first")
    if replace:
        conn.execute(
            text("""
            DELETE FROM map_unit
             WHERE dataset_id = :did AND description_source = ANY(:srcs)
               AND source_locator->>'extractor' IS NULL
        """),
            {"did": dataset_id, "srcs": list(PDF_SOURCES)},
        )
    # One row per code (the upsert key): the most confident one, not the last.
    best: dict[str, UnitRow] = {}
    for r in rows:
        if r.unit_code_norm and (
            r.unit_code_norm not in best
            or r.extraction_confidence > best[r.unit_code_norm].extraction_confidence
        ):
            best[r.unit_code_norm] = r
    for r in best.values():
        upsert_map_unit(
            conn,
            dataset_id,
            raw=r.unit_code_raw or r.unit_code_norm,
            norm=r.unit_code_norm,
            name=r.name,
            age=r.age_text,
            description=r.description or None,
            source=r.description_source,
            filereference_id=filereference_id,
            locator={
                "filereference_id": str(filereference_id),
                **({"member": member} if member else {}),
                "page": r.page,
                "bbox": r.bbox,
                "match_method": r.match_method,
                "verified": r.verified,
            },
            confidence=r.extraction_confidence,
            only_untagged=True,
        )
    return len(best)


def _dataset_publisher(conn, dataset_id) -> str | None:
    from sqlalchemy import text

    return conn.execute(
        text("""
        SELECT i.publisher FROM dataset d
          JOIN ngmdb_item i
            ON d.source_url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
         WHERE d.id = :id
    """),
        {"id": dataset_id},
    ).scalar()


def _codes_from_dataset(
    conn, s3, bucket, dataset_id, workdir: Path, glyphs: dict[str, str] | None = None
) -> CodeSet | None:
    """Distinct unit codes (and names) of the dataset's features.

    From the feature parquet, which also gives unit names (name matching and
    the LLM prompt use them); else from the #7 ``feature_unit_codes`` table.
    ``glyphs``: the publisher's code glyphs, for a dataset with no family.
    """
    from sqlalchemy import text
    from ingest.feature_parquet import feature_attrs

    row = (
        conn.execute(
            text("""
        SELECT s3_feature_key, unit_column, schema_family FROM dataset WHERE id = :id
    """),
            {"id": dataset_id},
        )
        .mappings()
        .first()
    )
    names: dict[str, str | None] = {}
    if row and row["s3_feature_key"] and row["unit_column"]:
        attrs = feature_attrs(s3, bucket, row["s3_feature_key"], workdir)
        found = codes_from_attrs(
            attrs,
            row["unit_column"],
            code_glyphs(row["schema_family"]) or glyphs,
        )
        if found is not None:
            return found
    for r in conn.execute(
        text("SELECT unit_code_raw FROM feature_unit_codes WHERE dataset_id = :id"),
        {"id": dataset_id},
    ):
        names.setdefault(r[0].strip(), None)
    return CodeSet(names, glyphs) if names else None


def codes_from_attrs(
    attrs, unit_column: str, glyphs: dict[str, str] | None = None
) -> CodeSet | None:
    """CodeSet from feature attribute dicts. Each code is read by
    ``unit_value``, as feature_unit_codes reads it: the column in any case,
    and 12.0 as '12'. ``glyphs``: the family's code glyphs."""
    want = unit_column.lower()
    names: dict[str, str | None] = {}
    for a in attrs:
        c = unit_value(a, want)
        if c is None:
            continue
        name_col = next((k for k in NAME_COLUMNS if k in a), None)
        names.setdefault(c, a.get(name_col) if name_col else None)
    return CodeSet(names, glyphs) if names else None


def _reference_units(conn, dataset_id) -> dict[str, tuple[str | None, str | None]]:
    """(name, age) per unit from the dataset's own unit table rows (not PDF
    or LLM rows): what outline entries are checked against."""
    from sqlalchemy import text

    rows = conn.execute(
        text("""
        SELECT DISTINCT ON (unit_code_norm) unit_code_norm, name, age_text
          FROM map_unit
         WHERE dataset_id = :id AND unit_code_norm IS NOT NULL
           AND description_source NOT IN ('pdf_text', 'pdf_ocr', 'llm_extracted')
         ORDER BY unit_code_norm, map_unit_source_rank(description_source)
    """),
        {"id": dataset_id},
    )
    return {code: (name, age) for code, name, age in rows if name or age}


DEFAULT_RUN_LOG = Path(__file__).resolve().parents[2] / "review" / "pdf_dmu_runs.jsonl"
DOC_KEY_RE = r"\.(pdf|jpe?g|png|tiff?)$"


def _sibling_refs(conn, dataset_id) -> list[dict]:
    """The dataset's downloaded files (the dataset_file view). A dataset
    that links no document of its own borrows those of the datasets sharing
    one of its files: NGMDB's superseded SDGS records (Deadwood South 107417,
    Spearfish 107419) link only the GIS zip that their replacements link
    next to the map sheet."""
    from sqlalchemy import text

    own = [
        dict(r)
        for r in conn.execute(
            text("""
        SELECT fr.id, fr.url, fr.storage_key, fr.file_type, fr.file_size, df.anchor_text
          FROM dataset_file df JOIN filereference fr ON fr.id = df.filereference_id
         WHERE df.dataset_id = :did AND fr.status = 'downloaded'
           AND fr.storage_key IS NOT NULL
    """),
            {"did": dataset_id},
        ).mappings()
    ]
    if rank_sibling_docs(own):
        return own
    shared = [
        dict(r)
        for r in conn.execute(
            text("""
        SELECT DISTINCT fr.id, fr.url, fr.storage_key, fr.file_type, fr.file_size, df.anchor_text
          FROM dataset_file mine
          JOIN dataset_file other ON other.filereference_id = mine.filereference_id
                                 AND other.dataset_id <> mine.dataset_id
          JOIN dataset_file df ON df.dataset_id = other.dataset_id
          JOIN filereference fr ON fr.id = df.filereference_id
         WHERE mine.dataset_id = :did AND fr.status = 'downloaded'
           AND fr.storage_key IS NOT NULL
    """),
            {"did": dataset_id},
        ).mappings()
    ]
    seen = {o["id"] for o in own}
    for r in shared:
        if r["id"] not in seen:
            seen.add(r["id"])
            own.append(r)
    return own


def _score(report: dict, rows: list[UnitRow]) -> tuple[int, int]:
    """How much of the DMU a document gave: units found with a description,
    then (B) codes matched. A map sheet's box legend can name as many units
    as the pamphlet describes (NBMG OF 2013-06: 31 each, 9 described on the
    plate), and the description is what is wanted; in B a name-only box row
    matches a code without describing it (UGS M-180: 37 rows, 36 described,
    against the booklet's 37 described)."""
    described = len(
        {
            r.unit_code_norm
            for r in rows
            if r.unit_code_norm
            and r.description
            and (r.verified or "matched" not in report)
        }
    )
    return described, report.get("matched", 0)


# fill_from_documents: a second document's row is taken at this confidence
# or better (an exact or glyph match beside its text; not a case-folded
# label, a name read off the text, or a mention in another unit's entry),
# and only from a document with this many such rows for the feature codes:
# a readme matches one code by chance ("Water Resources ..." for 'water').
FILL_MIN_CONFIDENCE = 0.8
FILL_MIN_ROWS = 3


def fill_from_documents(
    rows: list[UnitRow], report: dict, others: list[tuple]
) -> tuple[list[UnitRow], list[tuple]]:
    """Feature codes the best document leaves undescribed, from the
    dataset's other documents (archetype B).

    A Colorado GS zip (#20) splits its DMU between the plate and a booklet
    ("Authors Notes", "Unit Descriptions"): OF-15-07 Paonia has 27 of its 35
    codes in the notes and four terrace units on Plate 1 only. ``others`` is
    ``(ref, member, rows)`` per document, best first. Only rows whose code was checked
    against the features, that carry text and that are confident
    (``FILL_MIN_CONFIDENCE``) are taken, one per code, from the first
    document that has it; a document with fewer than ``FILL_MIN_ROWS`` such
    rows is not a DMU and gives none. Returns ``rows`` without the name-only
    rows a later document describes, and ``(ref, member, rows)`` for each
    document that added any. ``report`` gets the new totals and
    ``also_from``. A child with only its parent's text (``named_child``)
    gives way to its own entry in another document.
    """

    def own(r: UnitRow) -> bool:
        return bool(r.description) and not r.match_method.endswith("/named_child")

    have = {r.unit_code_norm for r in rows if r.unit_code_norm and own(r)}
    extras: list[tuple] = []
    for ref, member, orows in others:
        add: dict[str, UnitRow] = {}
        good = set()
        for r in orows:
            code = r.unit_code_norm
            if not (code and r.description and r.verified):
                continue
            if r.extraction_confidence < FILL_MIN_CONFIDENCE:
                continue
            good.add(code)
            if code in have:
                continue
            if (
                code not in add
                or r.extraction_confidence > add[code].extraction_confidence
            ):
                add[code] = r
        if add and len(good) >= FILL_MIN_ROWS:
            have |= set(add)
            extras.append((ref, member, list(add.values())))
    if not extras:
        return rows, []
    added = {r.unit_code_norm for _, _, rs in extras for r in rs}
    rows = [r for r in rows if own(r) or r.unit_code_norm not in added]
    report["also_from"] = [
        {
            "filereference_id": str(ref["id"]),
            **({"member": member} if member else {}),
            "codes": sorted(r.unit_code_norm for r in rs),
        }
        for ref, member, rs in extras
    ]
    report["units"] = report.get("units", 0) + len(added)
    report["with_description"] = report.get("with_description", 0) + len(added)
    if "missing" in report:
        report["missing"] = [c for c in report["missing"] if c not in added]
        report["matched"] = report["expected"] - len(report["missing"])
        report["coverage"] = round(report["matched"] / report["expected"], 3)
    return rows, extras


def _llm_document(best: tuple, read: list[tuple], llm, codes) -> tuple:
    """The document the LLM reads, of ``read`` (score, ref, member, local,
    rows, report): the one the rules read best, unless the rules leave it to
    the LLM and its text has no DMU heading while another document's does.
    Then a "Description of map units" heading beats an explanation heading
    (the GIS zip's "Explanation of attributes"), and the higher rules score,
    the first on a tie: UGS M-243DM's sheet is a map face with a text layer
    and a scanned Plate 2 the text pass never OCRs, and the GIS zip's copy
    of Plate 2, OCR'd, holds the DMU. The other documents still fill the
    codes it leaves undescribed."""
    _, _, _, _, rows, report = best
    if report.get("method") == "outline" or report.get("dmu_heading"):
        return best
    if not llm.rules_short(report, codes, len(rows)):
        return best

    def key(doc: tuple) -> tuple:
        return _heading_rank(doc[5].get("dmu_heading")), doc[0]

    headed = [doc for doc in read if doc[5].get("dmu_heading")]
    if not headed:
        return best
    pick = max(headed, key=key)  # max() keeps the first of equal keys
    log.info(
        "LLM reads %s%s: it has a DMU heading (%r), the best-read document not",
        pick[1]["id"],
        f" ({pick[2]})" if pick[2] else "",
        pick[5]["dmu_heading"][:60],
    )
    return pick


def run_dataset(
    dataset_id: str,
    *,
    review_csv: Path,
    allow_ocr: bool = True,
    llm=None,
    max_docs: int = MAX_DOCS,
    max_mb: float = 200,
    dry_run: bool = False,
    conn_info=None,
) -> dict:
    """Extract one dataset's DMU from its sibling PDFs/images, and the PDFs
    inside its zips, and write map_unit.

    The rules run on every candidate (up to ``max_docs`` siblings, preferred
    names first, then the zips' PDFs); the LLM, if any, runs only on the
    best of them, so a dataset with five plates costs one request, not five.
    A bookmarked DMU (GRI outline) covering the map ends the search. With
    feature codes to check against, codes the best document leaves
    undescribed are then filled from the others (``fill_from_documents``).
    """
    engine, s3, bucket = conn_info or connect.engine_s3_bucket()

    with engine.connect() as conn:
        refs = _sibling_refs(conn, dataset_id)
    docs = rank_sibling_docs(refs)
    archives = archive_refs(refs)
    too_big = [r for r in docs if (r.get("file_size") or 0) > max_mb * 1e6]
    docs = [r for r in docs if r not in too_big][:max_docs]
    base = {"dataset_id": dataset_id}
    if too_big:
        base["skipped_large"] = [str(r["id"]) for r in too_big]
    if not docs and not archives:
        return {**base, "status": "skipped", "reason": "no PDF/image sibling"}

    with tempfile.TemporaryDirectory(prefix="dmu_ds_") as tmp:
        work = Path(tmp)
        with engine.connect() as conn:
            code_map, pdf_map = publisher_glyphs(_dataset_publisher(conn, dataset_id))
            codes = _codes_from_dataset(conn, s3, bucket, dataset_id, work, code_map)
            reference = _reference_units(conn, dataset_id)
        if codes is not None:
            codes.fill_names(reference)

        def candidates():
            """(ref, local path, archive member or None): siblings, then the
            PDFs inside the dataset's zips."""
            for i, ref in enumerate(docs):
                local = s3_cache.download_file(
                    s3, bucket, ref["storage_key"], work / f"doc_{i}{_ref_ext(ref)}"
                )
                yield ref, local, None
            for i, ref in enumerate(archives):
                out = work / f"archive_{i}"
                out.mkdir()
                for member, path in zip_pdfs(s3, bucket, ref, out):
                    yield ref, path, member

        tried, best, ocr_skipped = [], None, False
        found: list[tuple] = []  # (score, ref, member, rows) of every document read
        read: list[tuple] = []  # (score, ref, member, local, rows, report) of each
        for ref, local, member in candidates():
            label = {
                "filereference_id": str(ref["id"]),
                **({"member": member} if member else {}),
            }
            # OCR output is cached beside the file: zip members of different
            # archives share names (member_0.pdf). needs_ocr opens the file
            # too, so it is inside the try: an unreadable member is one
            # candidate's error, not the dataset's.
            try:
                if not allow_ocr and needs_ocr(local):
                    tried.append({**label, "skipped": "needs OCR"})
                    ocr_skipped = True
                    continue
                rows, report = extract_file(
                    local,
                    codes,
                    glyph_map=pdf_map or None,
                    allow_ocr=allow_ocr,
                    ocr_dir=local.parent,
                    reference=reference,
                )
            except Exception as e:  # one bad sibling must not stop the others
                log.warning(
                    "dataset %s ref %s%s failed: %s",
                    dataset_id,
                    ref["id"],
                    f" ({member})" if member else "",
                    e,
                )
                tried.append({**label, "error": str(e)[:300]})
                continue
            score = _score(report, rows)
            tried.append(
                {**label, "score": score, "source": report["description_source"]}
            )
            found.append((score, ref, member, rows))
            read.append((score, ref, member, local, rows, report))
            if best is None or score > best[0]:
                best = read[-1]
            if (
                report.get("method") == "outline"
                and (report.get("coverage") or 0) >= 0.9
            ):
                break  # a bookmarked DMU covering the map; skip the GIS readme etc.
        if best is None:
            status = "needs_ocr" if ocr_skipped else "failed"
            return {
                **base,
                "status": status,
                "reason": "no readable sibling",
                "tried": tried,
            }
        if llm is not None:
            best = _llm_document(best, read, llm, codes)
        _, ref, member, local, rows, report = best
        if llm is not None and report.get("method") != "outline":
            rows, report = extract_file(
                local,
                codes,
                glyph_map=pdf_map or None,
                allow_ocr=allow_ocr,
                llm=llm,
                ocr_dir=local.parent,
                reference=reference,
            )
        if (
            codes is None
            and 0 < len(rows) < MIN_BOXES
            and report.get("method") != "outline"
        ):
            # Archetype C with no code list to check: one or two "units" are
            # stray text ("Note", a citation line), not a legend (#23).
            return {
                **base,
                "status": "no_legend",
                "archetype": "C",
                "reason": f"best document gives {len(rows)} unit(s); not a legend",
                "filereference_id": str(ref["id"]),
                "tried": tried,
                **report,
            }
        extras: list[tuple] = []
        if codes is not None and report.get("method") != "outline":
            others = sorted(
                (f for f in found if (f[1], f[2]) != (ref, member)),
                key=lambda f: f[0],
                reverse=True,
            )
            rows, extras = fill_from_documents(
                rows, report, [(r, m, rs) for _, r, m, rs in others]
            )
        written = queued = pruned = 0
        if not dry_run:
            every = rows + [r for _, _, rs in extras for r in rs]
            with engine.begin() as conn:
                pruned = prune_pdf_units(conn, dataset_id, every)
                written = write_map_units(
                    conn, dataset_id, ref["id"], rows, member=member
                )
                for xref, xmember, xrows in extras:
                    written += write_map_units(
                        conn,
                        dataset_id,
                        xref["id"],
                        xrows,
                        member=xmember,
                        replace=False,
                    )
            for qref, qmember, qrows in [(ref, member, rows), *extras]:
                queued += write_review_queue(
                    qrows,
                    review_csv,
                    context={
                        "dataset_id": dataset_id,
                        "filereference_id": str(qref["id"]),
                        "member": qmember or "",
                    },
                )
    return {
        **base,
        "status": "done" if rows else ("needs_ocr" if ocr_skipped else "no_units"),
        "archetype": "B" if codes is not None else "C",
        "filereference_id": str(ref["id"]),
        **({"member": member} if member else {}),
        "written": written,
        "pruned": pruned,
        "queued_for_review": queued,
        "tried": tried,
        **report,
    }


PDF_ONLY_SQL = """
    SELECT DISTINCT d.id
      FROM dataset d
      JOIN ngmdb_item i
        ON d.source_url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
      JOIN dataset_file df ON df.dataset_id = d.id
      JOIN filereference fr ON fr.id = df.filereference_id
     WHERE d.status = 'skipped'
       AND (CAST(:publisher AS TEXT) IS NULL OR i.publisher = CAST(:publisher AS TEXT))
       AND fr.status = 'downloaded' AND fr.storage_key ~* :ext
     ORDER BY d.id
"""


def datasets_without_gis(engine, publisher: str | None) -> list[str]:
    """Datasets with nothing to ingest as features (status 'skipped') but a
    downloaded document: their units can only come from the PDFs (#23)."""
    from sqlalchemy import text

    with engine.connect() as conn:
        return [
            str(r[0])
            for r in conn.execute(
                text(PDF_ONLY_SQL), {"publisher": publisher, "ext": DOC_KEY_RE}
            )
        ]


def run_pdf_only(args, llm=None) -> int:
    """run_dataset over a publisher's GIS-less datasets, one JSON line each."""
    conn_info = connect.engine_s3_bucket()
    ids = datasets_without_gis(conn_info[0], args.publisher)
    if args.limit:
        ids = ids[: args.limit]
    log.info("%d GIS-less dataset(s) to process", len(ids))
    for did in ids:
        try:
            res = run_dataset(
                did,
                review_csv=args.review_csv,
                allow_ocr=not args.no_ocr,
                llm=llm,
                max_docs=args.max_docs,
                max_mb=args.max_mb,
                dry_run=args.dry_run,
                conn_info=conn_info,
            )
        except Exception as e:  # one bad dataset must not stop the batch
            log.exception("dataset %s failed", did)
            res = {"dataset_id": did, "status": "error", "reason": str(e)[:300]}
        res.pop("tried", None)
        print(json.dumps(res, default=str), flush=True)
    return 0


def prune_pdf_units(conn, dataset_id, rows: list[UnitRow]) -> int:
    """Drop this dataset's PDF-derived rows that the new extraction no longer
    produces (a re-run after an extractor fix). Other sources, and rows
    another extractor tagged as its own, are untouched."""
    from sqlalchemy import text

    keep = sorted({r.unit_code_norm for r in rows if r.unit_code_norm})
    return conn.execute(
        text("""
        DELETE FROM map_unit
         WHERE dataset_id = :did AND description_source IN ('pdf_text', 'pdf_ocr')
           AND source_locator->>'extractor' IS NULL
           AND NOT (unit_code_norm = ANY(:keep))
    """),
        {"did": dataset_id, "keep": keep},
    ).rowcount


# Sources written by document extractors: this script, csd_units (doc_text),
# kgs_legend, extract_fgs_ofr80, and the LLM pass.
EXTRACTED_SOURCES = ("pdf_text", "pdf_ocr", "doc_text", "llm_extracted")


def candidate_datasets(
    engine, *, include_described: bool = False, skip_pdf_described: bool = False
) -> list[str]:
    """Datasets with a downloaded PDF/image sibling and no description yet
    (from GeMS, lookup tables, attributes or metadata).

    ``skip_pdf_described`` also leaves out datasets that already have rows
    from a document extractor (``EXTRACTED_SOURCES``): per-source runs
    (csd_units, kgs_legend, GRI outlines, ...) wrote those, and a generic
    re-run would overwrite them and prune what it doesn't reproduce.
    """
    from sqlalchemy import text

    described = (
        ""
        if include_described
        else """
           AND NOT EXISTS (SELECT 1 FROM map_unit m
                            WHERE m.dataset_id = d.id AND nullif(m.description, '') IS NOT NULL
                              AND m.description_source NOT IN ('pdf_text', 'pdf_ocr', 'llm_extracted'))"""
    )
    if skip_pdf_described:
        described += """
           AND NOT EXISTS (SELECT 1 FROM map_unit m
                            WHERE m.dataset_id = d.id
                              AND m.description_source = ANY(:extracted))"""
    with engine.connect() as conn:
        return [
            str(r[0])
            for r in conn.execute(
                text(f"""
            SELECT d.id FROM dataset d
             WHERE EXISTS (SELECT 1 FROM dataset_file df
                             JOIN filereference fr ON fr.id = df.filereference_id
                            WHERE df.dataset_id = d.id AND fr.status = 'downloaded'
                              AND fr.storage_key ~* :ext){described}
             ORDER BY d.id"""),
                {"ext": DOC_KEY_RE, "extracted": list(EXTRACTED_SOURCES)},
            )
        ]


def has_extracted_rows(engine, dataset_id: str) -> bool:
    """Whether the dataset has rows from a document extractor now. A long
    ``--skip-pdf-described`` run checks again before each dataset, in case
    another session's per-source run wrote some since the run started."""
    from sqlalchemy import text

    with engine.connect() as conn:
        return conn.execute(
            text("""
            SELECT EXISTS (SELECT 1 FROM map_unit
                            WHERE dataset_id = :did AND description_source = ANY(:extracted))
        """),
            {"did": dataset_id, "extracted": list(EXTRACTED_SOURCES)},
        ).scalar()


def in_shard(dataset_id: str, shard: tuple[int, int] | None) -> bool:
    """Whether ``dataset_id`` belongs to shard ``(k, n)`` of an ``--all`` run.

    Hashes the id rather than its position, so a shard keeps its datasets
    when the candidate list shrinks between restarts.
    """
    if shard is None:
        return True
    k, n = shard
    return uuid.UUID(str(dataset_id)).int % n == k


def _parse_shard(value: str) -> tuple[int, int]:
    try:
        k, n = (int(x) for x in value.split("/"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected K/N, got {value!r}")
    if not (n > 0 and 0 <= k < n):
        raise argparse.ArgumentTypeError(f"need 0 <= K < N, got {value!r}")
    return k, n


RETRY_STATUSES = {"error", "needs_ocr"}


def _wants_llm_retry(rec: dict) -> bool:
    """A record from a run without the LLM (or out of LLM budget) that an
    ``--llm auto`` run should look at again: the rules left it mostly unread."""
    if rec.get("status") not in ("done", "no_units") or "llm_requests" in rec:
        return False
    if rec.get("llm_skipped") and not rec.get("llm_pending"):
        return False  # skipped for good reason (long document, no DMU heading)
    if rec.get("archetype") == "B":
        return (rec.get("coverage") or 0) < 0.9
    return (rec.get("units") or 0) < 3


def _logged(path: Path, *, llm: bool = False) -> set[str]:
    """Dataset ids a run can skip: the latest record of each dataset in the
    run log, except errors, documents left for OCR, and (for an LLM run)
    datasets the rules left mostly unread."""
    latest: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            latest[rec.get("dataset_id")] = rec
    return {
        did
        for did, rec in latest.items()
        if rec.get("status") not in RETRY_STATUSES
        and not (llm and _wants_llm_retry(rec))
    }


def emit_json(payload, out: str | Path | None = None, *, indent: int = 2) -> None:
    """``payload`` as JSON: to ``out`` if given, else to stdout. The end of
    an extractor's ``main``."""
    text = json.dumps(payload, indent=indent, default=str)
    if out:
        Path(out).write_text(text)
    else:
        print(text)


def append_run_log(
    run_log: Path | None, report: dict, *, drop: Sequence[str] = ("rows",)
) -> None:
    """One JSON line for a dataset's report, appended to ``run_log`` (making
    its folder). Nothing without a ``run_log``. ``drop`` names the keys left
    out: a dry run's rows are for the report, not the log."""
    if run_log is None:
        return
    run_log.parent.mkdir(parents=True, exist_ok=True)
    with run_log.open("a") as fh:
        fh.write(
            json.dumps({k: v for k, v in report.items() if k not in drop}, default=str)
            + "\n"
        )


def _require_ocr() -> None:
    if shutil.which("ocrmypdf") is None:
        raise SystemExit(
            "ocrmypdf not found: run with `uv run --group ocr ...` (and install "
            "tesseract), or pass --no-ocr to leave scans for a later run"
        )


def run_all(
    *,
    review_csv: Path,
    run_log: Path,
    allow_ocr: bool = True,
    llm=None,
    limit: int | None = None,
    redo: bool = False,
    include_described: bool = False,
    max_docs: int = MAX_DOCS,
    max_mb: float = 200,
    dry_run: bool = False,
    skip_pdf_described: bool = False,
    shard: tuple[int, int] | None = None,
) -> dict:
    import datetime as dt

    if allow_ocr:
        _require_ocr()
    conn_info = connect.engine_s3_bucket()
    ids = candidate_datasets(
        conn_info[0],
        include_described=include_described,
        skip_pdf_described=skip_pdf_described,
    )
    ids = [i for i in ids if in_shard(i, shard)]
    if not redo:
        seen = _logged(run_log, llm=llm is not None)
        ids = [i for i in ids if i not in seen]
    if limit:
        ids = ids[:limit]
    log.info("%d datasets to process%s", len(ids), " (dry run)" if dry_run else "")
    totals = defaultdict(int)
    for n, did in enumerate(ids, 1):
        if skip_pdf_described and has_extracted_rows(conn_info[0], did):
            log.info(
                "[%d/%d] %s skipped: extracted rows appeared since the run started",
                n,
                len(ids),
                did,
            )
            continue
        try:
            res = run_dataset(
                did,
                review_csv=review_csv,
                allow_ocr=allow_ocr,
                llm=llm,
                max_docs=max_docs,
                max_mb=max_mb,
                dry_run=dry_run,
                conn_info=conn_info,
            )
        except Exception as e:
            log.exception("dataset %s failed", did)
            res = {"dataset_id": did, "status": "error", "reason": str(e)[:500]}
        totals[res["status"]] += 1
        totals["written"] += res.get("written", 0)
        totals["units"] += res.get("units", 0)
        totals["queued_for_review"] += res.get("queued_for_review", 0)
        log.info(
            "[%d/%d] %s %s units=%s coverage=%s llm=%s",
            n,
            len(ids),
            did,
            res["status"],
            res.get("units"),
            res.get("coverage"),
            res.get("llm_added"),
        )
        if not dry_run:
            res["at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            append_run_log(run_log, res, drop=())
    out = {"datasets": len(ids), **totals}
    if llm is not None:
        out.update(
            llm_documents=llm.documents,
            llm_calls=llm.backend.calls,
            llm_failures=llm.backend.failures,
            llm_usd=round(llm.usd, 2),
        )
    return out


def _make_llm(args):
    if args.llm == "off":
        return None
    from descriptions.pdf_dmu_llm import ApiBackend, ClaudeCodeBackend, LlmExtractor

    cls = ClaudeCodeBackend if args.llm_backend == "claude-code" else ApiBackend
    return LlmExtractor(
        cls(model=args.model, effort=args.effort),
        mode=args.llm,
        max_usd=args.llm_max_usd,
    )


NEEDS_DESCRIPTIONS_SQL = """
    SELECT d.id, i.ngmdb_id
      FROM dataset d
      JOIN page s ON s.id = d.source_page_id
      LEFT JOIN ngmdb_item i
             ON s.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
     WHERE d.status = 'ingested'
       AND COALESCE(d.unit_column, '') <> ''
       AND (CAST(:publisher AS TEXT) IS NULL OR i.publisher = CAST(:publisher AS TEXT))
       AND EXISTS (SELECT 1 FROM feature_unit_codes f WHERE f.dataset_id = d.id)
       AND NOT EXISTS (SELECT 1 FROM map_unit m
                        WHERE m.dataset_id = d.id
                          AND m.description_source IN ('pdf_text', 'pdf_ocr'))
     ORDER BY i.ngmdb_id
"""

DESCRIPTION_RATE_SQL = """
    SELECT count(DISTINCT unit_code_norm) FILTER (WHERE has_description)::float
           / NULLIF(count(DISTINCT unit_code_norm), 0)
      FROM feature_unit_match
     WHERE dataset_id = :id
"""


def datasets_needing_descriptions(
    publisher: str | None = None, min_rate: float = 0.9
) -> list[tuple[str, int | None, float]]:
    """(dataset_id, ngmdb_id, description_rate) for ingested datasets with
    unit codes, no PDF-extracted rows yet, and fewer than ``min_rate`` of
    their codes described (#7's metric)."""
    from sqlalchemy import text

    out = []
    with connect.engine().connect() as conn:
        for did, ngmdb_id in conn.execute(
            text(NEEDS_DESCRIPTIONS_SQL), {"publisher": publisher}
        ):
            rate = conn.execute(text(DESCRIPTION_RATE_SQL), {"id": did}).scalar() or 0.0
            if rate < min_rate:
                out.append((str(did), ngmdb_id, rate))
    return out


def run_needs_descriptions(args, llm=None) -> int:
    todo = [
        t
        for t in datasets_needing_descriptions(args.publisher, args.min_rate)
        if in_shard(t[0], args.shard)
    ]
    if args.limit:
        todo = todo[: args.limit]
    log.info("%d dataset(s) under %.0f%% described", len(todo), 100 * args.min_rate)
    conn_info = connect.engine_s3_bucket() if todo else None
    for did, ngmdb_id, rate in todo:
        try:
            res = run_dataset(
                did,
                review_csv=args.review_csv,
                allow_ocr=not args.no_ocr,
                llm=llm,
                max_docs=args.max_docs,
                max_mb=args.max_mb,
                dry_run=args.dry_run,
                conn_info=conn_info,
            )
        except Exception as e:  # one dataset must not stop the batch
            log.warning("dataset %s (ngmdb %s) failed: %s", did, ngmdb_id, e)
            res = {"dataset_id": did, "status": "failed", "reason": str(e)[:300]}
        summary = {
            k: res.get(k)
            for k in ("status", "reason", "written", "matched", "description_source")
            if res.get(k) is not None
        }
        print(
            json.dumps(
                {
                    "dataset_id": did,
                    "ngmdb_id": ngmdb_id,
                    "description_rate_before": round(rate, 3),
                    **summary,
                }
            ),
            flush=True,
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    from descriptions.pdf_dmu_llm import DEFAULT_EFFORT, DEFAULT_MODEL

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", nargs="?", help="local PDF or image")
    ap.add_argument(
        "--dataset-id",
        action="append",
        help="process a dataset's sibling PDFs from the DB (repeatable)",
    )
    ap.add_argument(
        "--all",
        action="store_true",
        help="every dataset with a PDF/image sibling and no description yet",
    )
    ap.add_argument(
        "--gis", help="vector source with the feature unit codes (archetype B)"
    )
    ap.add_argument("--layer")
    ap.add_argument("--code-col")
    ap.add_argument("--name-col")
    ap.add_argument(
        "--age-col", help="unit age column in --gis (default: AGE_TEXT, Age, ...)"
    )
    ap.add_argument("--codes", help="comma-separated code list instead of --gis")
    ap.add_argument(
        "--family",
        help="schema family whose code glyphs the --gis/--codes codes "
        "are typed in, e.g. mbmg_arcinfo ('&Ma' is 'IPMa')",
    )
    ap.add_argument(
        "--glyph-map", help='JSON object of extra GeoAge glyphs, e.g. {"_": "PC"}'
    )
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument("--out", help="write rows + report as JSON here (default: stdout)")
    ap.add_argument("--review-csv", type=Path, default=DEFAULT_REVIEW_CSV)
    ap.add_argument(
        "--needs-descriptions",
        action="store_true",
        help="run every ingested dataset whose unit codes are under --min-rate "
        "described and that has no PDF rows yet",
    )
    ap.add_argument(
        "--pdf-only",
        action="store_true",
        help="every dataset with no GIS to ingest (status 'skipped') that has a "
        "downloaded PDF/image; scope it with --publisher",
    )
    ap.add_argument(
        "--publisher",
        help="with --needs-descriptions or --pdf-only: only this ngmdb_item.publisher",
    )
    ap.add_argument(
        "--min-rate",
        type=float,
        default=0.9,
        help="with --needs-descriptions: description rate to reach (default 0.9)",
    )
    g = ap.add_argument_group("database runs (--dataset-id, --all)")
    g.add_argument(
        "--dry-run",
        action="store_true",
        help="extract and report, but write neither map_unit, the review queue "
        "nor the run log",
    )
    g.add_argument(
        "--limit",
        type=int,
        help="--all / --needs-descriptions: at most this many datasets",
    )
    g.add_argument(
        "--redo",
        action="store_true",
        help="--all: include datasets already in the run log",
    )
    g.add_argument(
        "--include-described",
        action="store_true",
        help="--all: include datasets that already have descriptions from "
        "GeMS, lookup tables, attributes or metadata",
    )
    g.add_argument("--run-log", type=Path, default=DEFAULT_RUN_LOG)
    g.add_argument(
        "--max-docs",
        type=int,
        default=MAX_DOCS,
        help=f"sibling documents to try per dataset (default {MAX_DOCS})",
    )
    g.add_argument(
        "--max-mb",
        type=float,
        default=200,
        help="skip sibling documents larger than this (default 200)",
    )
    g.add_argument(
        "--skip-pdf-described",
        action="store_true",
        help="--all: leave out datasets that already have pdf_text / pdf_ocr / "
        "doc_text / llm_extracted rows, so the run only fills gaps",
    )
    g.add_argument(
        "--shard",
        type=_parse_shard,
        metavar="K/N",
        help="--all / --needs-descriptions: only datasets whose id hashes to "
        "K mod N, for parallel runs (give each --all run its own --run-log)",
    )
    g = ap.add_argument_group("LLM-assisted extraction")
    g.add_argument(
        "--llm",
        choices=["off", "auto", "always"],
        default="off",
        help="auto: only when the rules leave the document mostly unread "
        "(B: coverage < 0.9; C: fewer than 3 units)",
    )
    g.add_argument(
        "--llm-backend",
        choices=["api", "claude-code"],
        default="api",
        help="api: Messages API, billed per token; claude-code: `claude -p` "
        "with Claude Code's login",
    )
    g.add_argument("--model", default=DEFAULT_MODEL)
    g.add_argument("--effort", default=DEFAULT_EFFORT)
    g.add_argument(
        "--llm-max-usd",
        type=float,
        default=5.0,
        help="stop asking the LLM once this much is spent in the run (default 5)",
    )
    args = ap.parse_args(argv)
    llm = _make_llm(args)

    if args.all:
        print(
            json.dumps(
                run_all(
                    review_csv=args.review_csv,
                    run_log=args.run_log,
                    allow_ocr=not args.no_ocr,
                    llm=llm,
                    limit=args.limit,
                    redo=args.redo,
                    include_described=args.include_described,
                    max_docs=args.max_docs,
                    max_mb=args.max_mb,
                    dry_run=args.dry_run,
                    skip_pdf_described=args.skip_pdf_described,
                    shard=args.shard,
                ),
                indent=2,
                default=str,
            )
        )
        return 0
    if args.needs_descriptions:
        if not args.no_ocr:
            _require_ocr()
        return run_needs_descriptions(args, llm=llm)
    if args.pdf_only:
        if not args.no_ocr:
            _require_ocr()
        return run_pdf_only(args, llm=llm)
    if args.dataset_id:
        if not args.no_ocr:
            _require_ocr()
        for did in args.dataset_id:
            print(
                json.dumps(
                    run_dataset(
                        did,
                        review_csv=args.review_csv,
                        allow_ocr=not args.no_ocr,
                        llm=llm,
                        max_docs=args.max_docs,
                        max_mb=args.max_mb,
                        dry_run=args.dry_run,
                    ),
                    indent=2,
                    default=str,
                ),
                flush=True,
            )
        return 0
    if not args.path:
        ap.error("path, --dataset-id or --all is required")

    codes = reference = None
    if args.gis:
        if not args.code_col:
            ap.error("--gis needs --code-col")
        codes = codes_from_gis(
            args.gis,
            args.layer,
            args.code_col,
            args.name_col,
            glyphs=code_glyphs(args.family),
        )
        reference = reference_from_gis(
            args.gis, args.layer, args.code_col, args.name_col, args.age_col
        )
    elif args.codes:
        codes = CodeSet(
            {c.strip(): None for c in args.codes.split(",") if c.strip()},
            code_glyphs(args.family),
        )
    glyphs = json.loads(args.glyph_map) if args.glyph_map else None

    rows, report = extract_file(
        Path(args.path),
        codes,
        glyph_map=glyphs,
        allow_ocr=not args.no_ocr,
        llm=llm,
        reference=reference,
    )
    queued = write_review_queue(rows, args.review_csv, context={"file": args.path})
    report["queued_for_review"] = queued
    emit_json({"report": report, "units": [asdict(r) for r in rows]}, args.out)
    if args.out:
        emit_json(report)  # the units are in the file; the report is still shown
    return 0


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        sys.exit(main())
