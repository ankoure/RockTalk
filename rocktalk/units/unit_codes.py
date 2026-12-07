"""Unit-code normaliser (#7): the join key between features and map_unit.

Features join to ``map_unit`` on ``(dataset_id, unit_code_norm)``. Codes come
from attribute tables, DMU tables, lookup CSVs and PDF text, so they have to
compare equal across all of them:

- Unicode NFKC, trim, internal whitespace collapsed to one space. A label
  typed on several lines, the same on each (``'Xbr\\r\\nXbr'``), is one code.
- Surrounding double quotes and brackets stripped (``"Qal"``, ``[Qal]``,
  ``(Qal)``). A trailing prime is kept: ``b'`` is a code.
- Subscripts and superscripts to digits (``Q₁`` -> ``Q1``, via NFKC), and
  HTML ``<sub>``/``<sup>`` tags dropped (``Qa<sub>2</sub>`` -> ``Qa2``; Colorado GS
  2018-19 attribute tables type subscripts that way).
- Prime, apostrophe and the curly quotes all become ``'`` (``b′`` == ``b'``).
- Unicode age letters (``Ꞓ`` Cambrian, ``Ʀ`` Triassic) to their ASCII
  prefixes (``pꞒ`` -> ``pC``).
- ``?`` is dropped and recorded as ``queried`` (``Qal?`` -> ``Qal``).
- **Case is kept.** ``Tb`` and ``TB`` can be different units. ``fold`` is a
  lower-cased copy used only as a fallback match (see the
  ``feature_unit_match`` view, migration 012).
- Composite labels (``Qal/Tb``, ``Qal+Qc``, ``Qa-Qc``) keep the whole label as
  the norm and list their parts in ``components``; the coverage join counts a
  match if the whole label or any part matches. A numbered range is a
  composite of every unit in it (``Qop2-4`` lists ``Qop2``, ``Qop3``,
  ``Qop4``). Overlay labels are composites
  too: ``Q on Ce`` (a Quaternary veneer on Ce) and ``water CZl`` (water over
  CZl), as Maryland GS coverages label them, list ``Q``/``Ce`` and
  ``water``/``CZl``.

FGDC GeoAge font: text typed in that font stores ASCII punctuation that the
font draws as an age symbol (``^`` is the Triassic symbol). Pass
``font_map=GEOAGE_FONT_MAP`` for text known to be in that font, i.e. PDF spans
whose font is GeoAge (#6) and attribute columns typed in it. The whole map is
never applied by default because ``/`` and ``-`` are composite separators in
ordinary text. A period glyph that *starts* a code is mapped by default,
though: ``^ * _ = |`` before a letter (``*a`` -> ``IPa``, ``_cu`` -> ``Ccu``).
No unit code starts with that punctuation, and attribute columns copied from
GeoAge-typed labels are common (Maryland GS ``MapUnitAbbrev``, ``ANNO_LABEL``).
:func:`font_glyph_map` picks the map for a PDF font, including Maryland GS's
``AGES`` font, where ``\\`` is the Cambrian symbol too, and the GeologicAge
font of older SDGS sheets, which has a keyboard map of its own.
Illinois SGS sheets use StratagemAge (``STRATAGEM_AGE_FONT_MAP``).

Run ``python rocktalk/units/unit_codes.py 'Qal?' 'Q₁/Tb'`` to see how codes normalise.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from dataclasses import dataclass

# FGDC GeoAge keyboard positions -> ASCII age prefix. From the USGS "ASCII
# text substitutions for special geologic stratigraphic characters" table
# (GeoAge_Character_Table.pdf, OF 2005-1235; the same keyboard map UGS and
# NMBGMR ship). Epoch glyphs (Pleistocene `, Pliocene ~, Miocene !,
# Oligocene @, Eocene #, Paleocene $) have no standard ASCII prefix and are
# left as-is: they still compare equal when both sides were typed in the font.
GEOAGE_FONT_MAP: dict[str, str] = {
    "^": "TR",  # Triassic
    "*": "IP",  # Pennsylvanian
    "_": "C",  # Cambrian
    "=": "pC",  # Precambrian
    "/": "Pg",  # Paleogene
    "{": "Cz",  # Cenozoic
    "}": "Mz",  # Mesozoic
    "|": "Pz",  # Paleozoic
    ":": "Ph",  # Phanerozoic
    "<": "Pt",  # Proterozoic
}

# Period glyphs mapped at the start of a code (or of a composite's part) by
# default. Bracket glyphs ('{', '}', '<') and ':' are left out: they
# enclose or separate codes in ordinary text.
_LEADING_GLYPHS = {ch: GEOAGE_FONT_MAP[ch] for ch in "^*_=|"}
_LEADING_GLYPH_RE = re.compile(r"(?:^|(?<=[\s/+&,\-–—]))([\^*_=|])(?=[A-Za-z])")

# PDF fonts whose ASCII stands for age symbols. GeoAge is the FGDC font;
# 'AGES' (AAAGESLight) is Maryland GS's, with GeoAge's keyboard map plus
# '\' for Cambrian ('\h' is Ch, Harpers Formation, in the MGS Middletown
# geologic text). A subset prefix ('ABCDEF+AAAGESLight') is allowed.
GEOAGE_FONT_RE = re.compile(r"geoage|geoafa", re.I)
AGES_FONT_RE = re.compile(r"(?:^|\+)a*ages", re.I)
AGES_FONT_MAP: dict[str, str] = {**GEOAGE_FONT_MAP, "\\": "C"}

# StratagemAge: the age-symbol font on Illinois SGS map sheets (#23). Only
# glyphs whose meaning the sheets themselves show are listed: '&' boxes the
# "Pennsylvanian bedrock" unit (Highland-SG, Marion-SG; '&cm' is "Carbondale
# and Modesto Formations" on Chillicothe-SG), and '|' the near-surface
# Mississippian/Pennsylvanian bedrock on Columbia-SG.
STRATAGEM_AGE_FONT_MAP: dict[str, str] = {
    "&": "IP",  # Pennsylvanian
    "|": "Pz",  # Paleozoic
}
STRATAGEM_FONT_RE = re.compile(r"stratagem", re.I)

# GeologicAge: the age-symbol font on SDGS map sheets from 2005 to 2018 (#34),
# with its own keyboard map. Each glyph is listed from codes the sheets set
# in it next to the GIS code for the same unit: 'O@d' is OCd (Deadwood
# Formation), 'PRm' is PPm (Minnelusa Formation), 'TPs' is TRPs (Spearfish
# Formation).
GEOLOGIC_AGE_FONT_RE = re.compile(r"geologicage", re.I)
GEOLOGIC_AGE_FONT_MAP: dict[str, str] = {
    "@": "C",  # Cambrian
    "R": "IP",  # Pennsylvanian
    "T": "TR",  # Triassic
}


# Colorado GS (#20). Its legacy GIS (2009-2019 open-file reports, no schema
# family) types age symbols as the keys of whichever font labelled the map:
# 'aaaGeology', the TTF shipped in the zips (GIS_Data/font/aaaGeology.ttf),
# or FGDCGeoAge. Rendered from that TTF and from the FGDCGeoAge subset
# embedded in the OF-19-05 plate, '$' in aaaGeology and ':' in FGDCGeoAge
# draw the same Paleogene symbol (a P with a small e): OF-18-03 Lands End
# types the Green River Formation '$g', OF-19-08 Mesa Lakes ':g', and
# OF-19-05 Hells Kitchen spells the symbol out ('PeKoc'), hence 'Pe'. '&'
# (aaaGeology) and '*' (FGDCGeoAge) are the Pennsylvanian symbol: OF-17-04
# Hartsel's GIS has '&me' where its plate prints '*me' in FGDCGeoAge.
# As with MBMG_ARCINFO_GLYPHS the stored norm does not change;
# extract_pdf_dmu.py matches through the expansion.
CGS_CODE_GLYPHS: dict[str, str] = {
    "$": "Pe",  # Paleogene (aaaGeology)
    ":": "Pe",  # Paleogene (FGDCGeoAge)
    "&": "IP",  # Pennsylvanian (aaaGeology)
    "*": "IP",  # Pennsylvanian (FGDCGeoAge)
}
# PDF text in the aaaGeology font; only the glyphs the plates use in codes.
AAA_GEOLOGY_FONT_RE = re.compile(r"aaageology", re.I)
AAA_GEOLOGY_FONT_MAP: dict[str, str] = {
    "$": "Pe",  # Paleogene
    "&": "IP",  # Pennsylvanian
}
# On CGS plates the FGDCGeoAge ':' is that Paleogene symbol, where
# GEOAGE_FONT_MAP reads it as Phanerozoic. Passed as the extractor's
# glyph-map override for CGS datasets only.
CGS_GEOAGE_GLYPHS: dict[str, str] = {":": "Pe"}


def font_glyph_map(font: str) -> dict[str, str] | None:
    """Glyph map for text in PDF font ``font``, or None for ordinary fonts."""
    if AAA_GEOLOGY_FONT_RE.search(font or ""):
        return AAA_GEOLOGY_FONT_MAP
    if GEOAGE_FONT_RE.search(font or ""):
        return GEOAGE_FONT_MAP
    if AGES_FONT_RE.search(font or ""):
        return AGES_FONT_MAP
    if STRATAGEM_FONT_RE.search(font or ""):
        return STRATAGEM_AGE_FONT_MAP
    if GEOLOGIC_AGE_FONT_RE.search(font or ""):
        return GEOLOGIC_AGE_FONT_MAP
    return None


# Montana BMG's pre-GeMS ArcInfo coverages use their own three stand-ins,
# stated in every archive's readme ("^ = Cambrian, & = Pennsylvanian,
# @ = Triassic"). '^' is Cambrian here but Triassic in GeoAge, so a family
# says which convention its codes are typed in (detect_schema.Family.
# code_glyphs), and extract_pdf_dmu.py matches the expanded code a PDF prints
# against the GIS code. The stored norm is not family-aware: the leading-
# glyph default above still makes '^s' 'TRs', on features and map_unit alike.
MBMG_ARCINFO_GLYPHS: dict[str, str] = {
    "^": "C",  # Cambrian
    "&": "IP",  # Pennsylvanian
    "@": "TR",  # Triassic
}


def expand_glyphs(code: str, glyphs: dict[str, str]) -> str:
    """``code`` with each stand-in character replaced by its age prefix."""
    return "".join(glyphs.get(ch, ch) for ch in code)


# Unicode age letters and prime-like marks seen in ordinary fonts.
_CHAR_MAP: dict[str, str] = {
    "Ꞓ": "C",  # Ꞓ  C with bar (Cambrian; pꞒ = Precambrian)
    "ꞓ": "c",  # ꞓ
    # Look-alikes typed for the Cambrian symbol in Word-made reports. Montana
    # BMG uses the Cyrillic Ukrainian Ie ('Єh' Hasmark Formation, 'pЄgg' on
    # OF 450, 480, 524, 537, 543, 579, 587) and, on OF 483 Philipsburg, the
    # euro sign ('€s', '€sm'), where the GIS has '^h' (ArcInfo) or '_s' (GeoAge).
    "Є": "C",  # U+0404 CYRILLIC CAPITAL LETTER UKRAINIAN IE
    "€": "C",  # U+20AC EURO SIGN
    "Ʀ": "TR",  # Ʀ  (Triassic)
    # KGS DASC historical county geology shapefiles store the Pennsylvanian
    # symbol as byte 0x99 ("\x99dl" = IPdl); read as cp1252 it is "™".
    "\x99": "IP",
    "™": "IP",
    # KGS's statewide_geology feature service (M-118, #32) stores it as the
    # spacing diaeresis U+00A8: '¨kc' is the Kansas City Group, IPkc on the
    # M-118 sheet. Mapped before NFKC, which would make it ' ̈'.
    "¨": "IP",
    "′": "'",  # ′ prime
    "’": "'",  # ’
    "‘": "'",  # ‘
    "ʹ": "'",  # ʹ modifier prime
    "ʼ": "'",  # ʼ modifier apostrophe
    "´": "'",  # ´ acute
    "`": "'",
    "″": "''",  # ″ double prime
    " ": " ",
}
_CHAR_TABLE = str.maketrans(_CHAR_MAP)

# Values GeMS tools and ArcGIS exports use for "no value".
_NULLS = {"", "<null>", "null", "none", "nan", "-", "?"}

_BRACKETS = {"(": ")", "[": "]", "{": "}", "<": ">"}
# HTML subscript / superscript markup typed into attribute values.
_MARKUP_RE = re.compile(r"</?\s*su[bp]\s*>", re.I)
_DQUOTES = '"“”'
# Composite separators: '/', '+', '&', ','. A dash ('Qa-Qc', 'Qa – Qc')
# only splits when every part looks like a code of its own (letter first,
# 2+ chars), so 'Tv-a' and 'Qal-1' stay whole.
_SPLIT_RE = re.compile(r"\s*[/+&,]\s*")
_DASH_RE = re.compile(r"\s*[-–—]\s*")
_CODEISH = re.compile(r"[A-Za-z]\S+")
# A numbered range: 'Qop2-4' is Qop2 to Qop4, undivided (CGS RGM-2 Oceanside
# 'Qvop10-13'). Letters, then two ascending numbers; at most _RANGE_MAX units.
_RANGE_RE = re.compile(r"([A-Za-z][A-Za-z']*)([1-9]\d*)\s*[-–—]\s*([1-9]\d*)")
_RANGE_MAX = 20
# Overlay labels: 'Q on Ce' (Quaternary veneer on Ce), 'water CZl' (water
# over CZl). Both sides must look like codes (capital first), so prose such
# as 'water bodies' or 'deposits on terraces' stays whole.
_OVERLAY_RE = re.compile(
    r"^(?:(?P<top>[A-Z][A-Za-z0-9']*)\s+on|(?P<water>(?i:water)))\s+(?P<base>[A-Z][A-Za-z0-9']*)$"
)


@dataclass(frozen=True)
class UnitCode:
    raw: str
    norm: str
    fold: str
    queried: bool = False
    components: tuple[str, ...] = ()


def _strip_enclosing(s: str) -> str:
    changed = True
    while changed and len(s) >= 2:
        changed = False
        if s[0] in _DQUOTES and s[-1] in _DQUOTES:
            s, changed = s[1:-1].strip(), True
        elif s[0] == "'" and s[-1] == "'" and len(s) > 2:
            s, changed = s[1:-1].strip(), True
        elif _BRACKETS.get(s[0]) == s[-1] and _balanced(s):
            s, changed = s[1:-1].strip(), True
    return s.strip(_DQUOTES).strip()


def _balanced(s: str) -> bool:
    """True if s[0]'s bracket closes at s[-1] (so '(a)(b)' is not stripped)."""
    open_, close = s[0], _BRACKETS[s[0]]
    depth = 0
    for i, ch in enumerate(s):
        if ch == open_:
            depth += 1
        elif ch == close:
            depth -= 1
            if depth == 0:
                return i == len(s) - 1
    return False


def fold_unit_code(norm: str | None) -> str | None:
    """Case-folded fallback key. ``str.lower`` (not casefold) so it matches
    Postgres ``lower()`` on the same text."""
    return norm.lower() if norm is not None else None


def parse_unit_code(raw, *, font_map: dict[str, str] | None = None) -> UnitCode | None:
    """Normalise ``raw``; ``None`` for empty / placeholder values."""
    if raw is None:
        return None
    if isinstance(raw, float) and raw != raw:  # NaN
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    raw_s = str(raw)
    # Before the font map: '<' is a GeoAge glyph (Proterozoic).
    s = _MARKUP_RE.sub("", raw_s)
    if font_map:
        s = expand_glyphs(s, font_map)
    s = s.translate(_CHAR_TABLE)
    s = unicodedata.normalize("NFKC", s).translate(_CHAR_TABLE)
    # One label typed on several lines is one code (OGS OGQ-88 'Xbr\r\nXbr').
    lines = {ln.strip() for ln in re.split(r"[\r\n]+", s) if ln.strip()}
    if len(lines) == 1 and re.search(r"\S\s*[\r\n]+\s*\S", s):
        s = lines.pop()
    s = re.sub(r"\s+", " ", s).strip()
    if s.lower() in _NULLS:
        return None
    s = _strip_enclosing(s)

    queried = "?" in s
    if queried:
        s = s.replace("(?)", "").replace("?", "")
        s = re.sub(r"\s+", " ", s).strip()
        s = _strip_enclosing(s)
    if not s:
        return None
    s = _LEADING_GLYPH_RE.sub(lambda m: _LEADING_GLYPHS[m.group(1)], s)

    parts = []
    for p in (_strip_enclosing(x) for x in _SPLIT_RE.split(s)):
        m = _RANGE_RE.fullmatch(p)
        if m and 0 < int(m[3]) - int(m[2]) < _RANGE_MAX:
            # The label first: 'Qa4-5/Tf' still matches a 'Qa4-5' row.
            parts.append(p)
            parts.extend(f"{m[1]}{n}" for n in range(int(m[2]), int(m[3]) + 1))
            continue
        sub = [q for q in _DASH_RE.split(p) if q]
        parts.extend(
            sub if len(sub) > 1 and all(_CODEISH.fullmatch(q) for q in sub) else [p]
        )
    parts = [p for p in parts if p]
    if len(parts) == 1:
        m = _OVERLAY_RE.match(parts[0])
        if m:
            parts = [m["top"] or m["water"], m["base"]]
    components = (
        tuple(p for p in dict.fromkeys(parts) if p != s) if len(parts) > 1 else ()
    )
    return UnitCode(
        raw=raw_s,
        norm=s,
        fold=fold_unit_code(s),
        queried=queried,
        components=components,
    )


def normalize_unit_code(raw, *, font_map: dict[str, str] | None = None) -> str | None:
    """The ``unit_code_norm`` join key for ``raw`` (``None`` if empty)."""
    u = parse_unit_code(raw, font_map=font_map)
    return u.norm if u else None


def code_text(v) -> str | None:
    """A feature attribute's value as the text of a unit code: a whole float
    as an integer (numeric PTYPE-style codes: 12.0 -> '12'), stripped; None
    if blank."""
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip() or None


def unit_value(attrs: dict, want: str) -> str | None:
    """The unit code in one feature's ``attrs``. ``want`` is the dataset's
    unit column, lower-cased; it is matched case-insensitively, since a
    dataset tagged 'LithCode' may store 'LITHCODE'."""
    key = next((k for k in attrs if k.lower() == want), None)
    return code_text(attrs[key]) if key is not None else None


if __name__ == "__main__":
    geoage = "--geoage" in sys.argv
    for a in (a for a in sys.argv[1:] if a != "--geoage"):
        print(
            repr(a),
            "->",
            parse_unit_code(a, font_map=GEOAGE_FONT_MAP if geoage else None),
        )
