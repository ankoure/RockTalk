"""Map-unit descriptions for Nebraska CSD STATEMAP quads (#29).

CSD publishes each quad's description of map units in one of three places
(see docs/sources/nebraska_csd.md):

- a separate units document, ``<Quad>_Geologic_Units.{pdf,doc,docx}`` or
  ``<Quad>_Units.pdf``: one entry per unit, in the same shape every time::

      Qa     Alluvium (Holocene)
      Silt and clay with local sandy deposits.
      Predominantly late Holocene sedimentation from smaller streams ...

  Variants: ``Name, age`` instead of ``Name (age)``; the description on the
  head line (``Qe  Eolian sand (Holocene)- Very fine ...``); sub-units
  indented under their parent (``Qap1a Deposits have abundant bar ...``);
  and, in .docx files, ``Artificial Fill`` / ``Water`` entries with no code
  (the code was in a graphic box);
- the map sheet's legend column (quads with no units document), where the
  code is a label in a coloured box left of the same head line;
- an image-only map sheet (2022-2024 quads), which needs OCR first.

The generic #6 extractor (extract_pdf_dmu.py) targets arbitrary map-sheet
layouts and misses most of these entries, so this reader parses the CSD
shape directly. Everything becomes a list of *rows* (a PDF baseline with
its page and bbox, or a Word paragraph with its index); an entry starts at
a row that begins with a unit code followed by a capitalised name, and
takes the rows below it up to the next entry.

A code counts when it matches the dataset's feature codes (archetype B,
``verified``), or, with no feature codes, when it looks like a unit code
and is set apart from the name by a tab, a run of spaces or a gap in the
PDF, or is followed by ``Name (Age)`` (archetype C, unverified). Feature
codes the document only covers indirectly get the parent's description:
``Qap2 (flood channel)`` from ``Qap2``, and ``Qal_p1a`` from ``Qal_p1``
when the parent's text names it.

Image-only sheets go through ocrmypdf (``--ocr``). Page-wide OCR drops or
garbles many of the small stippled box labels, so a head row with no
readable label has its box re-read on its own (median filter, Tesseract
``--psm 7``), and the usual digit misreads are undone (``Qapl`` -> ``Qap1``
when ``Qap2`` is on the sheet). OCR rows score under the review threshold
and are also written to ``review/csd_units_queue.csv``.

OFR 68 covers five Platte valley quads; Wann's and Ashland East's folders
hold other documents, so the runner offers OFR 68 to them as well and
keeps whichever document describes more feature codes.

Rows go to ``map_unit`` with ``description_source`` ``pdf_text``,
``pdf_ocr`` or ``doc_text`` and a ``source_locator`` of
``{"extractor": "csd_units", "filereference_id", "page", "bbox"}`` (PDF)
or ``{"paragraphs": [first, last]}`` (Word).

Usage (from the repo root)::

    # One local file; feature codes are optional
    uv run python rocktalk/descriptions/csd_units.py Columbus_SW_Geologic_Units.pdf --codes Qa,Qaf,...

    # Every Nebraska CSD dataset in the DB (--dry-run writes nothing)
    uv run python rocktalk/descriptions/csd_units.py --all --dry-run --report csd_units.json
    uv run --with ocrmypdf python rocktalk/descriptions/csd_units.py --all --ocr
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import struct
import sys
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable
from xml.etree import ElementTree

if __package__ in (
    None,
    "",
):  # run as rocktalk/descriptions/csd_units.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import s3_cache  # noqa: E402
from units.unit_codes import fold_unit_code, normalize_unit_code, parse_unit_code  # noqa: E402

log = logging.getLogger("csd_units")

EXTRACTOR = "csd_units"
PUBLISHERS = (
    "University of Nebraska Conservation and Survey Division",
    "Nebraska Geological Survey",
)
MIN_TEXT_WORDS = 50  # fewer words in a PDF's text layer -> needs OCR
REVIEW_THRESHOLD = 0.7  # rows below it go to the review queue (#6), e.g. all OCR rows
DEFAULT_REVIEW_CSV = (
    Path(__file__).resolve().parents[2] / "review" / "csd_units_queue.csv"
)

# --------------------------------------------------------------------------
# Rows: the common shape of every input
# --------------------------------------------------------------------------


@dataclass
class Row:
    text: str
    page: int | None = None  # 1-based (PDF)
    bbox: tuple[float, float, float, float] | None = None
    para: int | None = None  # paragraph index (Word)
    size: float = 12.0
    new_para: bool = True  # a paragraph break comes before this row
    new_column: bool = False  # first row of a legend column (PDF)
    sheet: bool = False  # on a map sheet, not a letter-size page
    x_text: float | None = None  # where the text starts, right of a box label
    gap: float = 0.0  # vertical gap above, in line heights (PDF)


# --------------------------------------------------------------------------
# Readers
# --------------------------------------------------------------------------

# Word's in-text control characters: paragraph/cell/row ends, line and page
# breaks, field markers, pictures, footnote refs, soft hyphens.
_WORD_CTRL = str.maketrans(
    {
        "\x07": "\r",
        "\x0b": " ",
        "\x0c": "\r",
        "\x01": "",
        "\x02": "",
        "\x08": "",
        "\x1e": "-",
        "\x1f": "",
        "\xa0": " ",
    }
)


def _strip_fields(text: str) -> str:
    """Drop Word field codes (\\x13 code \\x14 result \\x15), keep the result."""
    out, depth, hidden = [], 0, []
    for ch in text:
        if ch == "\x13":
            depth += 1
            hidden.append(True)
        elif ch == "\x14" and depth:
            hidden[-1] = False
        elif ch == "\x15" and depth:
            depth -= 1
            hidden.pop()
        elif not (hidden and hidden[-1]):
            out.append(ch)
    return "".join(out)


def read_doc_text(path: Path) -> str:
    """Main-document text of a Word 97-2003 .doc, via the FIB and piece table.

    [MS-DOC]: the FIB at the start of the WordDocument stream gives ccpText
    and the Clx offset in the 0Table/1Table stream; the Clx's PlcPcd maps
    character positions to file offsets, 8-bit cp1252 or UTF-16LE.
    """
    import olefile

    with olefile.OleFileIO(str(path)) as ole:
        wd = ole.openstream("WordDocument").read()
        if struct.unpack_from("<H", wd, 0)[0] != 0xA5EC:
            raise ValueError(f"{path.name}: not a Word 97+ document")
        flags = struct.unpack_from("<H", wd, 0x0A)[0]
        if flags & 0x0100:
            raise ValueError(f"{path.name}: encrypted")
        table_name = "1Table" if flags & 0x0200 else "0Table"
        table = ole.openstream(table_name).read()

    pos = 0x20
    csw = struct.unpack_from("<H", wd, pos)[0]
    pos += 2 + csw * 2
    cslw = struct.unpack_from("<H", wd, pos)[0]
    rglw = pos + 2
    ccp_text = struct.unpack_from("<i", wd, rglw + 3 * 4)[0]
    pos = rglw + cslw * 4
    fc_clx, lcb_clx = struct.unpack_from("<II", wd, pos + 2 + 33 * 8)

    clx = table[fc_clx : fc_clx + lcb_clx]
    i = 0
    while i < len(clx) and clx[i] == 0x01:  # Prc: skip property modifiers
        i += 3 + struct.unpack_from("<h", clx, i + 1)[0]
    if i >= len(clx) or clx[i] != 0x02:
        raise ValueError(f"{path.name}: no piece table")
    lcb = struct.unpack_from("<I", clx, i + 1)[0]
    plc = clx[i + 5 : i + 5 + lcb]
    n = (lcb - 4) // 12
    cps = struct.unpack_from(f"<{n + 1}i", plc, 0)
    parts = []
    for k in range(n):
        if cps[k] >= ccp_text:
            break
        cp_end = min(cps[k + 1], ccp_text)
        fc = struct.unpack_from("<I", plc, (n + 1) * 4 + k * 8 + 2)[0]
        count = cp_end - cps[k]
        if fc & 0x40000000:
            off = (fc & 0x3FFFFFFF) // 2
            parts.append(wd[off : off + count].decode("cp1252", errors="replace"))
        else:
            off = fc & 0x3FFFFFFF
            parts.append(
                wd[off : off + 2 * count].decode("utf-16-le", errors="replace")
            )
    return _strip_fields("".join(parts))


def _paragraph_rows(paragraphs: Iterable[str]) -> list[Row]:
    rows = []
    for i, p in enumerate(paragraphs):
        t = p.translate(_WORD_CTRL).replace("\r", " ")
        if t.strip():
            rows.append(Row(text=t.rstrip(), para=i))
    return rows


def read_doc(path: Path) -> list[Row]:
    return _paragraph_rows(read_doc_text(path).translate(_WORD_CTRL).split("\r"))


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def read_docx(path: Path) -> list[Row]:
    """One row per <w:p> in the body (tables included), tabs kept."""
    with zipfile.ZipFile(path) as z:
        root = ElementTree.fromstring(z.read("word/document.xml"))
    paras = []
    for p in root.iter(_W + "p"):
        parts = []
        for el in p.iter():
            if el.tag == _W + "t":
                parts.append(el.text or "")
            elif el.tag == _W + "tab":
                parts.append("\t")
            elif el.tag in (_W + "br", _W + "cr"):
                parts.append(" ")
        paras.append("".join(parts))
    return _paragraph_rows(paras)


def _short_token_share(text: str) -> float:
    toks = re.findall(r"[A-Za-z]+", text)
    return sum(len(t) <= 2 for t in toks) / len(toks) if toks else 0.0


def _pdf_lines(page) -> list[tuple]:
    """(bbox, text, size) for each horizontal text line on a page.

    Some CSD PDFs space glyphs individually, and PyMuPDF's inferred spaces
    then split words ("m ap p ing unit", Springview). If a page reads like
    that, only the PDF's own space characters are kept.
    """
    import pymupdf

    flags = pymupdf.TEXTFLAGS_DICT
    if _short_token_share(page.get_text("text")) > 0.3:
        inhibit = flags | pymupdf.TEXT_INHIBIT_SPACES
        if _short_token_share(page.get_text("text", flags=inhibit)) < 0.25:
            flags = inhibit
    out = []
    for block in page.get_text("dict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            if abs(line["dir"][1]) > 0.05 or line["dir"][0] < 0:
                continue  # rotated map-face labels
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans:
                continue
            text = "".join(s["text"] for s in line["spans"])
            out.append((tuple(line["bbox"]), text, max(s["size"] for s in spans)))
    return out


def _merge_baselines(lines: list[tuple]) -> list[Row]:
    """Merge lines that share a baseline and nearly touch into one row.

    A box label and its head (``Qal`` | ``Alluvium (Holocene).``), or a
    code and name the PDF wrote as separate lines, become one row joined
    by a tab, so the head parser sees the gap. Lines far apart on the
    same baseline (two legend columns) stay separate.
    """
    lines = sorted(lines, key=lambda ln: ((ln[0][1] + ln[0][3]) / 2, ln[0][0]))
    bands: list[list] = []
    for ln in lines:
        bb = ln[0]
        h = bb[3] - bb[1]
        for band in reversed(bands):
            ref = band[0][0]
            if ref[3] < bb[1] - 2 * h:
                bands.append([ln])
                break
            ov = min(bb[3], ref[3]) - max(bb[1], ref[1])
            if ov > 0.5 * min(h, ref[3] - ref[1]):
                band.append(ln)
                break
        else:
            bands.append([ln])
    rows = []
    for band in bands:
        band.sort(key=lambda ln: ln[0][0])
        cur = None
        for bbox, text, size in band:
            if cur is not None:
                gap = bbox[0] - cur[0][2]
                # A lone code (box label, or a code at a tab stop) may sit far
                # left of its head; anything longer is a separate column.
                label = bool(re.fullmatch(r"\s*[A-Za-z][\w/.]{0,14}\s*", cur[1]))
                if gap < (6.0 if label else 1.0) * max(size, cur[2]):
                    sep = (
                        "\t"
                        if gap > 0.5 * size
                        else ("" if cur[1].endswith(" ") else " ")
                    )
                    if label and sep == "\t":
                        cur[3] = bbox[0]
                    pb = cur[0]
                    cur[0] = (
                        pb[0],
                        min(pb[1], bbox[1]),
                        max(pb[2], bbox[2]),
                        max(pb[3], bbox[3]),
                    )
                    cur[1] = (
                        cur[1].rstrip() + sep + text.lstrip()
                        if sep == "\t"
                        else cur[1] + sep + text
                    )
                    cur[2] = max(cur[2], size)
                    continue
            cur = [bbox, text, size, bbox[0]]
            rows.append(cur)
    return [
        Row(
            text=t.rstrip(),
            bbox=tuple(round(v, 1) for v in b),
            size=s,
            x_text=round(x, 1),
        )
        for b, t, s, x in rows
    ]


_DMU_TITLE_RE = re.compile(
    r"^\s*(description of (the )?(map(ping)?|stratigraphic|geologic) units|"
    r"(geologic )?map(ping)? units|explanation)\b",
    re.I,
)


def _columns(rows: list[Row]) -> list[float]:
    """Left edges of text columns: x0 values shared by several prose rows.

    Rows are placed by where their text starts (right of any box label),
    and starts within 60 pt are one column.
    """
    xs = sorted(r.x_text for r in rows if len(r.text) >= 25)
    cols: list[list[float]] = []
    for x in xs:
        if cols and x - cols[-1][-1] <= 60:
            cols[-1].append(x)
        else:
            cols.append([x])
    return [min(c) for c in cols if len(c) >= 3]


def _legend_region(lines: list[tuple], page_width: float) -> list[tuple]:
    """On a map sheet, only the lines right of and below the legend title.

    Letter-size pages (units documents) are kept whole, and so is a sheet
    with no legend title (Marty, Ogallala): there, entries are found by
    their head rows alone, and map-face labels never form one.
    """
    if page_width < 1000:
        return lines
    titles = [ln for ln in lines if _DMU_TITLE_RE.match(ln[1])]
    if not titles:
        return lines
    t = min(titles, key=lambda ln: (ln[0][1], ln[0][0]))[0]
    return [ln for ln in lines if ln[0][0] >= t[0] - 80 and ln[0][3] >= t[1]]


def _legend_rows(rows: list[Row], page_width: float) -> list[Row]:
    """Rows in reading order: top to bottom, and on a map sheet column by
    column, left to right. A short row that ends left of its column's text
    is a box label whose head is elsewhere (or an OCR echo of one) and is
    dropped."""
    rows = sorted(rows, key=lambda r: (r.bbox[1], r.bbox[0]))
    if page_width < 1000 or not rows:
        return rows
    starts = _columns(rows) or [min(r.x_text for r in rows)]
    by_col: dict[float, list[Row]] = {s: [] for s in starts}
    for r in rows:
        fits = [s for s in starts if s <= r.x_text + 60]
        col = max(fits) if fits else starts[0]
        if len(r.text) <= 15 and "\t" not in r.text and r.bbox[2] <= col + 5:
            continue
        by_col[col].append(r)
    out = []
    for s in starts:
        out.extend(sorted(by_col[s], key=lambda r: (r.bbox[1], r.bbox[0])))
    return out


def _label_text(out: str) -> str | None:
    """A unit code from Tesseract's reading of a box label, or None:
    ``Qp _ al ]`` -> ``Qp_al``, ``Op Todd |`` -> ``Qp_Todd``."""
    t = re.sub(r"[|\[\]{}()’'\".,:;!]+", " ", out).strip(" -")
    t = re.sub(r"\s*_\s*|\s+", "_", t.strip()).strip("_")
    if re.match(r"O[a-z]", t):
        t = "Q" + t[1:]  # Q read as O
    return t if _PLAUSIBLE_CODE_RE.fullmatch(t) and t not in _NOT_CODES else None


def _ocr_label(page, rect) -> str | None:
    """Re-read one legend box label from the page image.

    Page-wide OCR often drops the small, stippled labels on CSD's scanned
    sheets. A median filter removes the stipple, the box border is
    blanked, and Tesseract reads the crop as a single line; a few filter
    sizes and thresholds are tried until one reads as a code.
    """
    import subprocess

    import numpy as np
    import pymupdf
    from numpy.lib.stride_tricks import sliding_window_view

    pix = page.get_pixmap(dpi=400, clip=rect, colorspace=pymupdf.csGRAY)
    if pix.width < 10 or pix.height < 10:
        return None
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[
        :, : pix.width
    ]
    with tempfile.TemporaryDirectory(prefix="csd_label_") as tmp:
        png = Path(tmp) / "label.png"
        for k, threshold in ((3, 110), (3, 90), (5, 110), (7, 110)):
            m = np.median(
                sliding_window_view(np.pad(a, k // 2, mode="edge"), (k, k)), axis=(2, 3)
            )
            b = np.where(m < threshold, 0, 255).astype(np.uint8)
            b[:, (b == 0).mean(axis=0) > 0.6] = 255
            b[(b == 0).mean(axis=1) > 0.6, :] = 255
            if not (b == 0).any():
                continue
            pymupdf.Pixmap(
                pymupdf.csGRAY, b.shape[1], b.shape[0], b.tobytes(), False
            ).save(png)
            try:
                out = subprocess.run(
                    ["tesseract", str(png), "stdout", "--psm", "7"],
                    capture_output=True,
                    text=True,
                    timeout=60,
                ).stdout
            except (OSError, subprocess.SubprocessError):
                return None
            code = _label_text(out)
            if code:
                return code
    return None


def _relabel_heads(page, rows: list[Row]) -> None:
    """OCR'd sheets: re-read the box label of a head row OCR got wrong.

    A head row starts a paragraph and reads ``Name (Age)`` after at most a
    few short junk tokens (an unread or garbled label: ``es 5D Eolian sand
    sheet (...)``). If the row doesn't already parse as a head, the label
    is re-read from the image just left of the name.
    """
    import pymupdf

    # Sub-unit boxes (Qp_al, Qp_Todd) come out as a separate junk row on the
    # same baseline, just left of the sub-unit's sentence: re-read the box.
    junk = [
        j
        for j in rows
        if "\t" not in j.text
        and len(j.text) <= 12
        and not _PLAUSIBLE_CODE_RE.fullmatch(j.text.strip())
    ]
    for r in rows:
        if (
            "\t" in r.text
            or len(r.text) < 25
            or not r.text[:1].isupper()
            or _PLAUSIBLE_CODE_RE.fullmatch(r.text.split(" ", 1)[0])
        ):
            continue
        for j in junk:
            if j is r or not j.text or not (0 <= r.bbox[0] - j.bbox[2] <= 40):
                continue
            if min(r.bbox[3], j.bbox[3]) - max(r.bbox[1], j.bbox[1]) < 0.5 * (
                r.bbox[3] - r.bbox[1]
            ):
                continue
            code = _ocr_label(page, pymupdf.Rect(j.bbox) + (-6, -5, 4, 5))
            if code:
                r.text = code + "\t" + r.text
                r.bbox = (
                    j.bbox[0],
                    min(r.bbox[1], j.bbox[1]),
                    r.bbox[2],
                    max(r.bbox[3], j.bbox[3]),
                )
                r.new_para = True
                j.text = ""  # dropped by the caller
            break
    rows[:] = [r for r in rows if r.text]

    for r in rows:
        if "\t" in r.text or not r.new_para or len(r.text) > 140:
            continue
        if match_head(r, None) is not None:
            continue  # "Qal2 Loup River Alluvium (Holocene)"
        toks = r.text.split()
        k = 0
        while k < min(3, len(toks)) and not re.fullmatch(r"[A-Z][a-z]{3,}\W?", toks[k]):
            k += 1
        name_text = " ".join(toks[k:])
        name, age, rest = split_head(name_text)
        if not (name and age) or len(rest) > 5 or not _title_like(name):
            continue  # (allow OCR crumbs after the age: "oe,")
        name_text = (
            name_text[: len(name_text) - len(rest)].rstrip() if rest else name_text
        )
        x_name = r.bbox[0]
        if k:  # find where the name starts on the page
            words = page.get_text("words", clip=pymupdf.Rect(r.bbox) + (-2, -2, 2, 2))
            hit = [w for w in words if w[4] == toks[k]]
            if not hit:
                continue
            x_name = min(w[0] for w in hit)
        rect = pymupdf.Rect(x_name - 75, r.bbox[1] - 5, x_name - 3, r.bbox[3] + 5)
        code = _ocr_label(page, rect)
        if code:
            r.text = code + "\t" + name_text
            r.bbox = (min(r.bbox[0], rect.x0 + 3), r.bbox[1], r.bbox[2], r.bbox[3])


def read_pdf(path: Path, *, ocr: bool = False) -> list[Row]:
    import pymupdf

    rows: list[Row] = []
    with pymupdf.open(path) as doc:
        for pno, page in enumerate(doc, start=1):
            lines = _legend_region(_pdf_lines(page), page.rect.width)
            page_rows = _legend_rows(_merge_baselines(lines), page.rect.width)
            sheet = page.rect.width >= 1000
            prev = None
            for r in page_rows:
                r.page, r.sheet = pno, sheet
                if prev is None:
                    # A units document's entries run on across pages; a sheet's don't.
                    r.new_para, r.gap = True, (99.0 if sheet else 0.0)
                elif r.bbox[1] < prev.bbox[1] - 3 * r.size:
                    r.new_para, r.new_column, r.gap = True, True, 0.0
                else:
                    r.gap = (r.bbox[1] - prev.bbox[3]) / max(r.size, 1.0)
                    r.new_para = (
                        r.gap > 0.6
                        or r.bbox[1] < prev.bbox[1]
                        or abs(r.bbox[0] - prev.bbox[0]) > 4 * r.size
                    )
                prev = r
            if ocr and sheet:
                _relabel_heads(page, page_rows)
            rows.extend(page_rows)
    return rows


def pdf_word_count(path: Path) -> int:
    import pymupdf

    with pymupdf.open(path) as doc:
        return sum(len(p.get_text("words")) for p in doc)


# --------------------------------------------------------------------------
# Codes
# --------------------------------------------------------------------------

# Archetype C: a unit code by shape alone. Age prefix, then lower case,
# digits or "_" (Qal, Qap1a, Qal_p1_fc, Kd, Tcr, Pcg), or W/F/P.
_PLAUSIBLE_CODE_RE = re.compile(
    r"(?:Q|T|K|J|P|IP|M|D|S|O|C|pC|TR|N)[a-z]{1,4}|"
    r"(?:Q|T|K|J|P|N)[a-z]{0,6}[0-9_][A-Za-z0-9_]{0,8}|W|F|P|Fill|Pits?|"
    r"[A-Za-z][A-Za-z0-9_]*(?:/[A-Za-z][A-Za-z0-9_]*)+"
)
# A token that would be a code, never a name word: has a digit or "_", or
# is a short Q-word (Qa, Qes, Qlp).
_CODEISH_WORD_RE = re.compile(r"[A-Za-z]{1,6}[0-9_][A-Za-z0-9_]*|Q[a-z]{1,4}")
# Capitalised words that start prose lines and fit the code shape.
_NOT_CODES = frozenset(
    """
    The This These Those That There Then They Thin Thick Tan Pale Pink Pit Peat Part Parts
    South North East West Most Some Much Many Map Maps Mid Pre Post Plate Plates Silt Sand
    Soil Soils Till Clay Note Notes Old Older Data Dark Deep Many Mostly Sheet Site Sites
    Table Figure Fig Section Cross Lower Upper Late Early Small Large Light Thus Only Over
    Both Due Then Each Most Near Note Quad Quarry
""".split()
)
# Codes that OCR / typing confuse: Qal_pl vs Qal_p1.
_CONFUSABLE = str.maketrans(
    {"l": "1", "I": "1", "O": "0", "o": "0", "_": None, "-": None}
)

# Legend entries that have no code in the document (a graphic box held it).
ALIASES: dict[str, tuple[str, ...]] = {
    "water": ("W", "Water", "water", "Wa"),
    "artificial fill": ("F", "Fill", "fill", "af", "Af"),
    "fill": ("F", "Fill", "fill", "af"),
    "gravel pits": ("P", "Pit", "Pits", "GP", "pit"),
    "gravel pit": ("P", "Pit", "Pits", "GP", "pit"),
    "pits": ("P", "Pit", "Pits", "pit"),
    "pit": ("P", "Pit", "Pits", "pit"),
    "pits and quarries": ("P", "Pit", "Pits"),
}


class CodeIndex:
    """The dataset's feature codes (raw values of its unit column)."""

    def __init__(self, raw_codes: Iterable[str]):
        self.norms: dict[str, str] = {}  # norm -> raw
        self.components: dict[str, str] = {}  # component norm -> owning norm
        for raw in raw_codes:
            u = parse_unit_code(raw)
            if u is None:
                continue
            self.norms.setdefault(u.norm, str(raw))
            for c in u.components:
                self.components.setdefault(c, u.norm)
        self._fold: dict[str, list[str]] = {}
        self._conf: dict[str, list[str]] = {}
        for n in list(self.norms) + list(self.components):
            self._fold.setdefault(n.lower(), []).append(n)
            self._conf.setdefault(n.lower().translate(_CONFUSABLE), []).append(n)

    def __bool__(self) -> bool:
        return bool(self.norms)

    def resolve(self, code: str) -> tuple[str, str] | None:
        """(feature-side norm, method) for a code read from the document."""
        n = normalize_unit_code(code.rstrip("."))
        if not n:
            return None
        if n in self.norms or n in self.components:
            return n, "exact"
        hits = set(self._fold.get(n.lower(), []))
        if len(hits) == 1:
            return hits.pop(), "fold"
        hits = set(self._conf.get(n.lower().translate(_CONFUSABLE), []))
        if len(hits) == 1:
            return hits.pop(), "confusable"
        return None

    def covered(self, described: set[str]) -> set[str]:
        """Feature codes that join to a described unit the way the
        feature_unit_match view joins them: exact, case-folded, or through
        a component of a composite label (stack units, ``Qa/Qafb/Qasg``)."""
        folded = {d.lower() for d in described}
        out = set()
        for n in self.norms:
            u = parse_unit_code(n)
            keys = [n] + list(u.components if u else ())
            if any(k in described or k.lower() in folded for k in keys):
                out.add(n)
        return out

    def resolve_alias(self, code: str | None, name: str | None = None) -> str | None:
        """A feature code for the same non-geologic unit under another
        spelling: ``P`` / ``Pit`` / ``Pits``, ``F`` / ``Fill``, or the
        entry's name (``Water``, ``Artificial Fill``)."""
        groups = []
        if code:
            groups += [g for g in ALIASES.values() if code.rstrip(".") in g]
        if name:
            key = re.sub(r"[.:\s]+$", "", name).lower()
            groups += [ALIASES[key]] if key in ALIASES else []
        for g in groups:
            for c in g:
                r = self.resolve(c)
                if r and r[1] == "exact":
                    return r[0]
        return None

    def is_parent(self, code: str) -> bool:
        """True if some feature code extends this one (Qap1 -> Qap1a)."""
        n = (normalize_unit_code(code.rstrip(".")) or "").lower().translate(_CONFUSABLE)
        if len(n) < 2:
            return False
        for k in self.norms:
            key = k.lower().translate(_CONFUSABLE)
            if (
                key.startswith(n)
                and re.fullmatch(r"[a-z0-9]{1,4}", key[len(n) :])
                and " " not in k
            ):
                return True
        return False


# --------------------------------------------------------------------------
# Entry segmentation
# --------------------------------------------------------------------------

_AGE_WORDS = (
    r"holocene|pl[ie]{1,2}stocene|pliocene|miocene|oligocene|eocene|paleocene|quaternary|"
    r"tertiary|neogene|paleogene|cretaceous|jurassic|triassic|permian|pennsylvanian|"
    r"mississippian|devonian|paleozoic|mesozoic|cenozoic|recent|modern|historic\w*|"
    r"illinoi\w*|wisconsin\w*|sangamon\w*|albian|cenomanian|wolfcampian"
)
AGE_RE = re.compile(rf"\b({_AGE_WORDS})\b", re.I)
_AGE_START_RE = re.compile(
    rf"^((latest|late|early|middle|mid|upper|lower|pre|post)[- ]+)*({_AGE_WORDS})", re.I
)

_AGE_TOKEN_RE = re.compile(
    rf"(?:(?:latest|late|early|middle|mid|upper|lower|pre|post|to|and|or|through|"
    rf"{_AGE_WORDS})(?:\(\?\)|\?)?|\(\?\)|\?|\[[^\]]{{1,40}}\]|[-–—/;,])",
    re.I,
)


def _age_prefix(text: str) -> tuple[str, str]:
    """Split ``"late Pleistocene to modern Silty sand"`` into the age phrase
    and what follows it."""
    pos, end = 0, 0
    while True:
        m = re.compile(r"\s*").match(text, pos)
        pos = m.end()
        t = _AGE_TOKEN_RE.match(text, pos)
        if not t or (
            t.group(0)[-1:].isalpha()
            and t.end() < len(text)
            and text[t.end()].isalnum()
        ):
            break  # "to" in "tons" is not a token
        pos = t.end()
        if t.group(0).strip("-–—/;,"):
            end = pos
    return text[:end].strip(" ,;"), text[end:].strip(" ,;.")


# Rows that end the current entry (and are not part of any entry).
_STOP_RE = re.compile(
    r"^(?:[\W\d]*|\S{1,3}\s+)(references( cited)?|selected references|literature cited|"
    r"(modern |historic )?test[- ]hole|figure \d|table \d|explanation\b|"
    r"correlation of (the )?map units|acknowledg|sources? of (data|information)|"
    r"base map|projection|contour interval|scale 1|disclaimer|map unit contact|"
    r"(geologic )?contact\b)",
    re.I,
)
_END_RE = re.compile(
    r"^\s*(references( cited)?|selected references|literature cited)\s*$", re.I
)
_SECTION_RE = re.compile(
    r"^\s*((quaternary|tertiary|neogene|paleogene|cretaceous|permian|pennsylvanian|"
    r"cenozoic|mesozoic|paleozoic)( system| period| era| deposits| units)?|"
    r"[A-Z][A-Za-z]+( [A-Z][A-Za-z]+)* group( \(undifferentiated\))?|"
    r"(alluvial|eolian|lacustrine|glacial|upland|valley|bedrock) (deposits|units)|"
    r"description of .*units.*|(geologic )?map(ping)? units.*)\s*:?\s*$",
    re.I,
)
_HEAD_RE = re.compile(
    r"^\s*[\[(|]?(?P<code>[A-Za-z][A-Za-z0-9_]{0,14}(?:/[A-Za-z][A-Za-z0-9_]{0,8})*)[\])|]?\.?"
    r"(?P<sep>\s*\t[\s\-–—]*|\s*[-–—:]\s*|\s{2,}|\s)(?P<rest>\S.*)$"
)
# "Qap2Quaternary alluvium ..." (no space): split only at a known code.
_GLUED_RE = re.compile(
    r"^\s*(?P<code>[A-Za-z][A-Za-z0-9_]*?)(?P<rest>[A-Z][a-z]{2,}\b.*)$"
)


@dataclass
class Head:
    code: str | None  # as written (None: alias entry)
    rest: str  # text after the code on the head row
    resolved: str | None  # feature-side norm (B mode)
    method: str  # exact / fold / confusable / parent / alias / unverified
    strong_sep: bool


def _first_word(text: str) -> str:
    m = re.match(r"[\W_]*([A-Za-z0-9_'’]+)", text)
    return m.group(1) if m else ""


def match_head(row: Row, codes: CodeIndex | None) -> Head | None:
    """Is this row the head of a map-unit entry? Return its code and rest."""
    text = row.text.strip()
    key = re.sub(r"[.:\s]+$", "", text).lower()
    if len(text) < 40 and key in ALIASES:
        if not codes:  # C: the usual CSD code for it
            return Head(None, text, ALIASES[key][0], "unverified", True)
        hit = codes.resolve_alias(None, text)
        return Head(None, text, hit, "alias", True) if hit else None
    m = re.match(r"^\s*\S{1,5}\t(?P<name>[A-Za-z ]{4,30}?)[.:\s]*$", text)
    if m and m.group("name").lower() in ALIASES and not codes:
        # C: an OCR-garbled box label ("WwW  Water"): the usual CSD code.
        return Head(
            None,
            m.group("name"),
            ALIASES[m.group("name").lower()][0],
            "unverified",
            True,
        )

    m = _HEAD_RE.match(text)
    if codes and (m is None or not codes.resolve(m.group("code"))):
        g = _GLUED_RE.match(text)
        if g and codes.resolve(g.group("code")) and len(g.group("code")) >= 2:
            r = codes.resolve(g.group("code"))
            return Head(g.group("code"), g.group("rest"), r[0], r[1], True)
    if not m:
        return None
    code, sep, rest = m.group("code"), m.group("sep"), m.group("rest")
    if rest.startswith(code + " "):  # box label + "Qal2 Loup River Alluvium"
        rest = rest[len(code) :].lstrip()
    if not rest[0].isupper() and rest[0] not in "(":
        return None  # "Qasc1 is underlain by ..."
    word = _first_word(rest)
    if not word or _CODEISH_WORD_RE.fullmatch(word):
        return None  # "Qap1   Qae1" (a figure)
    if re.match(r"[A-Z]\.(\s|$)", rest):
        return None  # "P. R. Hanson and A. R. Young" (authors)
    if codes and codes.resolve(word):
        return None
    # A tab, a run of spaces or a spaced dash sets a code apart; "Mid-Pleistocene" does not.
    strong = bool(re.search(r"\t|\s{2,}|\s[-–—:]|[-–—:]\s", sep))
    if codes:
        r = codes.resolve(code)
        if r:
            return Head(code, rest, r[0], r[1], strong)
        alias = codes.resolve_alias(code, split_head(rest)[0])
        if alias and (strong or code in ("F", "P", "W", "Fill", "Pit", "Pits")):
            return Head(code, rest, alias, "alias", strong)
        if codes.is_parent(code) and _PLAUSIBLE_CODE_RE.fullmatch(code):
            return Head(code, rest, None, "parent", strong)
    if (
        _PLAUSIBLE_CODE_RE.fullmatch(code)
        and code not in _NOT_CODES
        and len(word) >= 3
        and re.search(r"[A-Za-z]{4,}", " ".join(rest.split()[:5]))
    ):
        if strong:
            return Head(code, rest, None, "unverified", True)
        if codes:
            return None
        name, age, _ = split_head(rest)
        if (
            name and age and _title_like(name)
        ):  # OCR keeps one space: "Qal2 Loup River Alluvium (Holocene)"
            return Head(code, rest, None, "unverified", False)
    return None


def _title_like(name: str) -> bool:
    """A unit name, not a sentence: capitalised, short, few lower-case words."""
    words = re.sub(r"\([^)]*\)", " ", name).split()
    if not words or len(words) > 10 or not words[0][:1].isupper():
        return False
    lower = [
        w
        for w in words
        if w[:1].islower()
        and w.lower()
        not in (
            "of",
            "and",
            "in",
            "the",
            "to",
            "on",
            "with",
            "near",
            "at",
            "or",
            "from",
        )
    ]
    return len(lower) <= 4


def _close_paren(text: str, end: int) -> int:
    """Index of the '(' matching the ')' at text[end]."""
    depth = 0
    for i in range(end, -1, -1):
        if text[i] == ")":
            depth += 1
        elif text[i] == "(":
            depth -= 1
            if depth == 0:
                return i
    return -1


def split_head(text: str) -> tuple[str | None, str | None, str]:
    """(name, age, description) from a head paragraph minus its code.

    ``Alluvium (Holocene)``, ``Peoria Loess, late Pleistocene``,
    ``Eolian sand (Holocene)- Very fine ...``, ``Flood channel. Channels
    that ...``, ``Deposits have abundant bar and swale topography.`` (a
    sub-unit: no name, all description).
    """
    t = re.sub(r"\s+", " ", text.replace("\t", " ")).strip(" -–—:")
    pm = re.match(r"^\((?P<age>[^()]{3,80})\)\.?\s*(?P<desc>.*)$", t)
    if pm and AGE_RE.search(pm.group("age")):
        return (
            None,
            pm.group("age").strip(),
            pm.group("desc"),
        )  # "Qp2    (Late Pleistocene)"
    # Name (Age) ...
    for m in re.finditer(r"\)", t[:400]):
        i = _close_paren(t, m.start())
        if i <= 0:
            continue
        inner = t[i + 1 : m.start()]
        if AGE_RE.search(inner) and len(inner) < 120:
            name = t[:i].strip(" ,-–—")
            desc = t[m.end() :].lstrip(" .;:-–—")
            if name and len(name.split()) <= 16:
                return name, inner.strip(), desc
            break
    # Head sentence: up to the first ". X" / "- X" / end.
    sm = re.search(r"\.\s+(?=[A-Z0-9(])|\s[-–—]\s+(?=[A-Z])", t)
    head, desc = (t[: sm.start()], t[sm.end() :]) if sm else (t.rstrip("."), "")
    head = head.strip()
    # Name, late Pleistocene
    for cm in re.finditer(r",\s*", head):
        name, age = head[: cm.start()].strip(), head[cm.end() :].strip(" .")
        if 2 <= len(name) <= 120 and _AGE_START_RE.match(age):
            age, more = _age_prefix(
                age
            )  # "..., Middle Pleistocene(?) to modern Silty sand"
            return name, age, " ".join(t for t in (more, desc) if t)
    words = head.split()
    if len(words) <= 7 and not re.search(
        r"\b(is|are|have|has|was|were|include|includes)\b", head
    ):
        return head or None, None, desc
    return None, None, t  # a sentence: sub-unit description


@dataclass
class Entry:
    head: Head
    rows: list[Row] = field(default_factory=list)

    def text_paragraphs(self) -> list[str]:
        paras: list[list[str]] = []
        for r in self.rows:
            t = r.text.replace("\t", " ").strip()
            if not t:
                continue
            if r.new_para or not paras:
                paras.append([t])
            else:
                last = paras[-1][-1]
                if last.endswith("-") and not last.endswith(" -") and t[:1].islower():
                    paras[-1][-1] = last + t  # keep the hyphen: "loess-\ncovered"
                else:
                    paras[-1].append(t)
        return [re.sub(r"\s+", " ", " ".join(p)).strip() for p in paras]


def _is_noise(row: Row, codes: CodeIndex | None) -> bool:
    """Figure / chart rows: only codes, numbers and a few short words."""
    toks = re.findall(r"\S+", row.text)
    if not toks or len(re.findall(r"[A-Za-z]", row.text)) < 3:
        return True  # "C)", "©", "5" (OCR'd symbols)
    prose = [t for t in toks if re.fullmatch(r"[a-z][a-z,.;:'’()-]*", t)]
    codeish = [
        t
        for t in toks
        if all(_CODEISH_WORD_RE.fullmatch(p) for p in t.strip("()[],.?|").split("/"))
        or re.fullmatch(r"[\d.,'\"°?|-]+", t)
    ]
    if not prose:
        return len(codeish) >= max(1, len(toks) - 1)
    return len(prose) == 1 and len(codeish) >= 2 and len(codeish) >= len(toks) - 1


def segment(rows: list[Row], codes: CodeIndex | None) -> list[Entry]:
    """Cut rows into entries: each starts at a head row."""
    start = 0
    for i, r in enumerate(rows):  # skip a report's front matter
        if re.match(
            r"^\s*description of (the )?(stratigraphic|map(ping)?) units", r.text, re.I
        ):
            start = i + 1
            break
    else:  # title and authors above "Mapping Units"
        for i, r in enumerate(rows[:15]):
            if _DMU_TITLE_RE.match(r.text) and len(r.text) < 60:
                start = i + 1
                break
    entries: list[Entry] = []
    cur: Entry | None = None
    for r in rows[start:]:
        if _END_RE.match(r.text):
            break
        h = match_head(r, codes)
        if h is not None:
            cur = Entry(h, [r])
            entries.append(cur)
            continue
        if cur is None:
            continue
        if _STOP_RE.match(r.text) or _SECTION_RE.match(r.text):
            cur = None
            continue
        if (
            r.page is not None
            and cur.rows
            and (
                (r.sheet and r.page != cur.rows[-1].page)
                or r.gap > 4
                or (r.new_column and not r.text.lstrip()[:1].islower())
            )
        ):
            cur = None  # a large gap or a new column ends an entry
            continue
        if _is_noise(r, codes):
            continue
        cur.rows.append(r)
    return entries


# --------------------------------------------------------------------------
# Units
# --------------------------------------------------------------------------


@dataclass
class Unit:
    unit_code_raw: str
    unit_code_norm: str
    name: str | None
    age_text: str | None
    description: str | None
    match_method: str
    verified: bool
    extraction_confidence: float
    page: int | None = None
    bbox: list[float] | None = None
    paragraphs: list[int] | None = None
    parent: str | None = None


def _bbox_union(rows: list[Row]) -> list[float] | None:
    boxes = [r.bbox for r in rows if r.bbox]
    if not boxes:
        return None
    return [
        round(min(b[0] for b in boxes), 1),
        round(min(b[1] for b in boxes), 1),
        round(max(b[2] for b in boxes), 1),
        round(max(b[3] for b in boxes), 1),
    ]


_CONFIDENCE = {
    "exact": 0.9,
    "fold": 0.8,
    "confusable": 0.75,
    "alias": 0.8,
    "parent": 0.75,
    "unverified": 0.75,
    "family": 0.7,
    "child": 0.65,
}


def entries_to_units(
    entries: list[Entry], codes: CodeIndex | None, *, ocr: bool
) -> list[Unit]:
    units: list[Unit] = []
    for e in entries:
        head_rows = [e.rows[0]]
        for r in e.rows[1:]:
            if r.new_para:
                break
            head_rows.append(r)
        paras = e.text_paragraphs()  # paragraph 0 is the head paragraph
        if len(head_rows) > 1 and _head_row_complete(
            e.head.rest, sheet=bool(e.rows[0].sheet)
        ):
            # "Qal  Quaternary alluvium, Latest Holocene to modern" with the
            # lithology line right under it: the line is description.
            name, age, head_desc = split_head(e.head.rest)
            more = " ".join(r.text.replace("\t", " ").strip() for r in head_rows[1:])
            head_desc = " ".join(t for t in (head_desc, more) if t)
        else:
            head_text = " ".join(
                [e.head.rest] + [r.text.strip() for r in head_rows[1:]]
            )
            name, age, head_desc = split_head(head_text)
        desc = "\n".join(p for p in [head_desc] + paras[1:] if p) or None
        if desc is None and name and age is None and len(name.split()) >= 5:
            desc = name  # a sub-unit line: "Qal_st  Silty alluvium sourced primarily from Peoria Loess"
        if e.head.code is None:
            raw = norm = e.head.resolved
        elif e.head.resolved:
            raw, norm = e.head.code.rstrip("."), e.head.resolved
        else:
            raw = e.head.code.rstrip(".")
            norm = normalize_unit_code(raw)
        if not norm:
            continue
        method = e.head.method
        conf = _CONFIDENCE.get(method, 0.6)
        if not desc:
            conf -= 0.1
        if ocr:
            conf *= 0.85
        pages = {r.page for r in e.rows if r.page}
        units.append(
            Unit(
                unit_code_raw=raw,
                unit_code_norm=norm,
                name=name,
                age_text=age,
                description=desc,
                match_method=method,
                verified=method not in ("unverified", "parent"),
                extraction_confidence=round(conf, 2),
                page=min(pages) if pages else None,
                bbox=_bbox_union([r for r in e.rows if r.page == min(pages)])
                if pages
                else None,
                paragraphs=[e.rows[0].para, e.rows[-1].para]
                if e.rows[0].para is not None
                else None,
            )
        )
    if ocr and not codes:
        _repair_ocr_codes(units)
    units = _dedupe(units)
    if codes:
        units += _derived_units(units, codes)
    return units


def _repair_ocr_codes(units: list[Unit]) -> None:
    """Undo Tesseract's usual misreads of a digit in a box label, when there
    are no feature codes to check against: ``Qall`` -> ``Qal1``;
    ``Qapl`` -> ``Qap1`` when ``Qap2``/``Qap3`` are on the sheet; and
    ``Qapla`` -> ``Qap1a`` when ``Qap1`` is. The raw code keeps what OCR
    read."""
    found = {u.unit_code_norm for u in units}
    for u in units:
        c = u.unit_code_norm
        m = re.fullmatch(r"(?P<pre>[A-Z][a-z_]{1,6})l(?P<suf>[a-z]?)", c)
        pre = m.group("pre") if m else ""
        siblings = any(pre + d in found for d in "23456")
        if m and (
            c.endswith("ll")
            or (m.group("suf") and (pre + "1" in found or siblings))
            or (not m.group("suf") and len(pre) >= 3 and siblings)
        ):
            c = m.group("pre") + "1" + m.group("suf")
        if c != u.unit_code_norm:
            u.unit_code_norm = c
            u.match_method = "unverified"


def _head_row_complete(rest: str, *, sheet: bool) -> bool:
    """Is a head row a whole head, not the first line of a wrapped one?

    It is if it parses to a name and age with balanced parentheses, or, on
    a map sheet (heads are their own bold line), if it doesn't end
    mid-phrase ("... channel belts (late", "... of the").
    """
    t = rest.replace("\t", " ").strip()
    if t.count("(") != t.count(")"):
        return False
    name, age, _ = split_head(t)
    if name and age:
        return True
    return (
        sheet
        and bool(name)
        and not re.search(
            r"([,(\-–—]|\b(of|and|the|to|with|in|on|at|or|from))\s*$", t, re.I
        )
    )


def _dedupe(units: list[Unit]) -> list[Unit]:
    """One unit per code: a head with an age and name beats one without,
    then the longer description wins."""

    def quality(u):
        return (u.age_text is not None, u.name is not None, len(u.description or ""))

    best: dict[str, Unit] = {}
    for u in units:
        cur = best.get(u.unit_code_norm)
        if cur is None or quality(u) > quality(cur):
            best[u.unit_code_norm] = u
    return [u for u in units if best[u.unit_code_norm] is u]


_FAMILY_RE = re.compile(r"^(?P<base>[A-Za-z][A-Za-z0-9_]*)\s*\((?P<q>[^()]+)\)$")


def _derived_units(units: list[Unit], codes: CodeIndex) -> list[Unit]:
    """Feature codes the document covers only through a parent entry.

    ``Qap2 (flood channel)`` takes ``Qap2``'s description. ``Qal_p1a`` takes
    ``Qal_p1``'s, but only when that text names it ("Qal_p1a deposits
    have ..."), so a bare prefix (``Qal1`` vs ``Qal``) never matches.
    """
    have = {u.unit_code_norm for u in units}
    by_conf = {
        u.unit_code_norm.lower().translate(_CONFUSABLE): u
        for u in units
        if u.description
    }
    out = []
    for norm in codes.norms:
        if norm in have:
            continue
        m = _FAMILY_RE.match(norm)
        parent, method = None, None
        if m:
            parent = by_conf.get(m.group("base").lower().translate(_CONFUSABLE))
            method = "family"
        else:
            key = norm.lower().translate(_CONFUSABLE)
            for k in sorted(by_conf, key=len, reverse=True):
                if len(k) >= 2 and key.startswith(k) and key != k:
                    cand = by_conf[k]
                    if re.search(
                        rf"(?<![A-Za-z0-9_]){re.escape(norm)}(?![A-Za-z0-9_])",
                        cand.description or "",
                    ):
                        parent, method = cand, "child"
                    break
        if parent is None:
            continue
        qual = m.group("q") if m else None
        name = f"{parent.name} ({qual})" if (qual and parent.name) else parent.name
        out.append(
            Unit(
                unit_code_raw=codes.norms[norm],
                unit_code_norm=norm,
                name=name,
                age_text=parent.age_text,
                description=parent.description,
                match_method=method,
                verified=True,
                extraction_confidence=_CONFIDENCE[method],
                page=parent.page,
                bbox=parent.bbox,
                paragraphs=parent.paragraphs,
                parent=parent.unit_code_norm,
            )
        )
        have.add(norm)
    return out


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def read_rows(path: Path, *, ocr: bool = False) -> tuple[list[Row], str]:
    """(rows, description_source) for a units document or map sheet."""
    ext = path.suffix.lower()
    if ext == ".docx":
        return read_docx(path), "doc_text"
    if ext == ".doc":
        return read_doc(path), "doc_text"
    if ext == ".pdf":
        return read_pdf(path, ocr=ocr), "pdf_text"
    raise ValueError(f"unsupported file type: {path.name}")


def needs_ocr(path: Path) -> bool:
    ext = path.suffix.lower()
    return ext in IMAGE_EXTS or (
        ext == ".pdf" and pdf_word_count(path) < MIN_TEXT_WORDS
    )


def ocr_pdf(path: Path, workdir: Path, cache: Path | None = None) -> Path:
    """Searchable PDF via ocrmypdf (extract_pdf_dmu's settings), kept in
    ``cache`` when given: a sheet takes 30-60 s to OCR."""
    from descriptions.extract_pdf_dmu import ocr_to_pdf

    if cache is not None:
        hit = cache / (path.stem + ".ocr.pdf")
        if hit.exists():
            return hit
        return ocr_to_pdf(path, cache)
    return ocr_to_pdf(path, workdir)


def extract_file(
    path: Path,
    codes: CodeIndex | None = None,
    *,
    allow_ocr: bool = False,
    force_ocr: bool = False,
    ocr_cache: Path | None = None,
) -> tuple[list[Unit], dict]:
    """Units from one file. ``force_ocr`` re-reads a PDF whose text layer
    is there but unusable (Hire SW's is partial and garbled)."""
    path = Path(path)
    report: dict = {"file": path.name}
    with tempfile.TemporaryDirectory(prefix="csd_units_") as tmp:
        target, ocr = path, False
        if needs_ocr(path) or (
            force_ocr and path.suffix.lower() in IMAGE_EXTS | {".pdf"}
        ):
            if not (allow_ocr or force_ocr):
                report.update(status="needs_ocr", units=0)
                return [], report
            target, ocr = ocr_pdf(path, Path(tmp), ocr_cache), True
        rows, source = read_rows(target, ocr=ocr)
    if ocr:
        source = "pdf_ocr"
    entries = segment(rows, codes)
    units = entries_to_units(entries, codes, ocr=ocr)
    described = {u.unit_code_norm for u in units if u.description}
    report.update(
        status="ok",
        description_source=source,
        rows=len(rows),
        units=len(units),
        described=len(described),
    )
    if codes:
        covered = codes.covered(described)
        report["feature_codes"] = len(codes.norms)
        report["feature_codes_described"] = len(covered)
        report["feature_codes_missing"] = sorted(set(codes.norms) - covered)
        report["extra_codes"] = sorted(
            {u.unit_code_norm for u in units} - set(codes.norms) - set(codes.components)
        )
    return units, {**report, "source": source}


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

UNITS_DOC_RE = re.compile(r"_(geologic_)?units\.(pdf|docx?)$", re.I)
SHEET_RE = re.compile(r"_quad\.(pdf|jpe?g)$", re.I)


# Open-File Report 68 (Mason and Joeckel) describes the units of five Platte
# valley quads, surficial and stack maps. CSD files it as the units document
# of Arlington, Valley and Fremont East, but Wann's folder holds OFR 56 (the
# Fort Calhoun and Kennard quads) and Ashland East's a one-page list, so
# those quads are offered OFR 68 too; the best-scoring document wins.
SHARED_UNITS_DOCS = {
    "https://snr.unl.edu/csd-esic/download/geologysoils/digitalgeologicmapscleaned/"
    "Arlington/Arlington_Geologic_Units.pdf": (
        "Fremont_East",
        "Arlington",
        "Valley",
        "Wann",
        "Ashland_East",
    ),
}


def shared_docs_for(files: list[dict]) -> list[str]:
    """URLs of shared units documents that cover the quad of ``files``."""
    from rocktalk.resolvers.nebraska_csd import parse_url

    folders = set()
    for f in files:
        parsed = parse_url(f["url"])
        if parsed:
            folders.add(re.sub(r"_Stk$", "", parsed[0], flags=re.I).lower())
    have = {f["url"] for f in files}
    return [
        url
        for url, quads in SHARED_UNITS_DOCS.items()
        if url not in have and folders & {q.lower() for q in quads}
    ]


def rank_files(files: list[dict]) -> list[dict]:
    """Units document first (.docx, .doc, then .pdf), then the map sheet.

    Supplements are narrative overviews with no unit entries; shapefiles
    and the rest are skipped.
    """

    def key(f):
        name = f["url"].rsplit("/", 1)[-1]
        if UNITS_DOC_RE.search(name):
            return (0, {".docx": 0, ".doc": 1}.get(Path(name).suffix.lower(), 2))
        if SHEET_RE.search(name):
            return (1, 0 if name.lower().endswith(".pdf") else 1)
        return None

    keyed = [(key(f), f) for f in files]
    return [
        f
        for k, f in sorted(
            (kf for kf in keyed if kf[0] is not None), key=lambda kf: kf[0]
        )
    ]


def load_datasets(conn, dataset_ids: list[str] | None = None) -> list[dict]:
    from sqlalchemy import text

    sql = """
        SELECT d.id::text AS dataset_id, i.ngmdb_id, i.title, d.unit_column,
               d.s3_feature_key, d.status
          FROM ngmdb_item i
          JOIN page p ON p.is_seed
                     AND p.url = 'https://ngmdb.usgs.gov/Prodesc/proddesc_' || i.ngmdb_id || '.htm'
          JOIN dataset d ON d.source_page_id = p.id AND d.source_layer IS NULL
         WHERE i.publisher = ANY(:publishers)
    """
    params: dict = {"publishers": list(PUBLISHERS)}
    if dataset_ids:
        sql += " AND d.id::text = ANY(:ids)"
        params["ids"] = dataset_ids
    datasets = [
        dict(r)
        for r in conn.execute(text(sql + " ORDER BY i.ngmdb_id"), params).mappings()
    ]
    for d in datasets:
        d["files"] = [
            dict(r)
            for r in conn.execute(
                text("""
            SELECT DISTINCT fr.id::text AS id, fr.url, fr.storage_key, fr.checksum
              FROM dataset_file df JOIN filereference fr ON fr.id = df.filereference_id
             WHERE df.dataset_id = :id AND fr.status = 'downloaded' AND fr.storage_key IS NOT NULL
        """),
                {"id": d["dataset_id"]},
            ).mappings()
        ]
        shared = shared_docs_for(d["files"])
        if shared:
            d["files"] += [
                dict(r)
                for r in conn.execute(
                    text("""
                SELECT fr.id::text AS id, fr.url, fr.storage_key, fr.checksum
                  FROM filereference fr
                 WHERE fr.url = ANY(:urls) AND fr.status = 'downloaded'
                   AND fr.storage_key IS NOT NULL
            """),
                    {"urls": shared},
                ).mappings()
            ]
    return datasets


def feature_codes(
    s3, bucket: str, s3_key: str, unit_column: str, workdir: Path
) -> list[str]:
    import pandas as pd

    local = s3_cache.download_file(s3, bucket, s3_key, workdir / "features.parquet")
    attrs = pd.read_parquet(local, columns=["attrs"])["attrs"]
    out: dict[str, None] = {}
    for a in attrs:
        v = json.loads(a).get(unit_column) if isinstance(a, str) else None
        if v not in (None, ""):
            out.setdefault(str(v), None)
    return list(out)


def write_units(
    conn,
    dataset_id: str,
    filereference_id: str,
    units: list[Unit],
    *,
    source: str,
    file_format: str,
) -> int:
    """Replace this extractor's rows for the dataset with ``units``."""
    from sqlalchemy import text

    conn.execute(
        text("""
        DELETE FROM map_unit WHERE dataset_id = :id AND source_locator->>'extractor' = :ex
    """),
        {"id": dataset_id, "ex": EXTRACTOR},
    )
    for u in units:
        loc = {
            "extractor": EXTRACTOR,
            "filereference_id": filereference_id,
            "format": file_format,
            "match_method": u.match_method,
            "verified": u.verified,
        }
        if u.page is not None:
            loc.update(page=u.page, bbox=u.bbox)
        if u.paragraphs is not None:
            loc["paragraphs"] = u.paragraphs
        if u.parent:
            loc["parent"] = u.parent
        conn.execute(
            text("""
            INSERT INTO map_unit (dataset_id, unit_code_raw, unit_code_norm, unit_code_fold,
                                  name, age_text, description, description_source,
                                  source_filereference_id, source_locator, extraction_confidence)
            VALUES (:id, :raw, :norm, :fold, :name, :age, :descr, :src, :frid,
                    CAST(:loc AS jsonb), :conf)
            ON CONFLICT (dataset_id, unit_code_norm, description_source) DO UPDATE
               SET unit_code_raw = EXCLUDED.unit_code_raw, unit_code_fold = EXCLUDED.unit_code_fold,
                   name = EXCLUDED.name, age_text = EXCLUDED.age_text,
                   description = EXCLUDED.description,
                   source_filereference_id = EXCLUDED.source_filereference_id,
                   source_locator = EXCLUDED.source_locator,
                   extraction_confidence = EXCLUDED.extraction_confidence,
                   updated_at = NOW()
        """),
            {
                "id": dataset_id,
                "raw": u.unit_code_raw,
                "norm": u.unit_code_norm,
                "fold": fold_unit_code(u.unit_code_norm),
                "name": u.name,
                "age": u.age_text,
                "descr": u.description,
                "src": source,
                "frid": filereference_id,
                "loc": json.dumps(loc),
                "conf": u.extraction_confidence,
            },
        )
    return len(units)


def write_review_queue(
    path: Path, d: dict, filereference_id: str, units: list[Unit]
) -> int:
    """Append the units under REVIEW_THRESHOLD to the review CSV."""
    import csv

    pending = [u for u in units if u.extraction_confidence < REVIEW_THRESHOLD]
    if not pending:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    context = {
        "ngmdb_id": d["ngmdb_id"],
        "dataset_id": d["dataset_id"],
        "filereference_id": filereference_id,
    }
    with path.open("a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(context) + list(asdict(pending[0])))
        if new:
            w.writeheader()
        for u in pending:
            row = asdict(u)
            row["bbox"] = json.dumps(row["bbox"])
            row["paragraphs"] = json.dumps(row["paragraphs"])
            w.writerow({**context, **row})
    return len(pending)


def _score(units: list[Unit], report: dict) -> tuple:
    return (
        report.get("feature_codes_described", 0),
        sum(1 for u in units if u.description),
    )


def run_dataset(
    engine,
    s3,
    bucket: str,
    d: dict,
    *,
    dry_run: bool,
    allow_ocr: bool,
    cache: Path | None = None,
    review_csv: Path | None = None,
) -> dict:
    out = {
        "dataset_id": d["dataset_id"],
        "ngmdb_id": d["ngmdb_id"],
        "title": d["title"],
    }
    files = rank_files(d["files"])
    if not files:
        return {**out, "status": "skipped", "reason": "no units document or map sheet"}
    with tempfile.TemporaryDirectory(prefix="csd_ds_") as tmp:
        work = Path(tmp)
        codes = None
        if d["unit_column"] and d["s3_feature_key"]:
            codes = CodeIndex(
                feature_codes(s3, bucket, d["s3_feature_key"], d["unit_column"], work)
            )
        best = None
        tried = []
        seen: set = set()
        unread: set = set()  # PDFs/images whose text layer gave no described unit
        for ocr_pass in (False, True):
            if ocr_pass and (best is not None or not allow_ocr):
                break
            for f in files:
                name = f["url"].rsplit("/", 1)[-1]
                key = f.get("checksum") or f["storage_key"]
                if (key, ocr_pass) in seen:  # Leshara_Units.pdf is Leshara_Quad.pdf
                    continue
                seen.add((key, ocr_pass))
                if ocr_pass and key not in unread:
                    continue
                local = (cache or work) / Path(f["storage_key"]).name
                if not local.exists():
                    s3_cache.download_file(s3, bucket, f["storage_key"], local)
                ocr_able = local.suffix.lower() in IMAGE_EXTS | {".pdf"}
                if not ocr_pass and needs_ocr(local):
                    tried.append({"file": name, "status": "needs_ocr"})
                    unread.add(key)
                    continue
                try:
                    units, rep = extract_file(
                        local, codes, force_ocr=ocr_pass, ocr_cache=cache
                    )
                except Exception as e:  # one unreadable file must not stop the dataset
                    log.warning("%s: %s failed: %s", d["ngmdb_id"], name, e)
                    tried.append({"file": name, "status": "error", "error": str(e)})
                    continue
                rep["file"] = name
                tried.append(
                    {k: v for k, v in rep.items() if k != "feature_codes_missing"}
                )
                if ocr_able and not any(u.description for u in units):
                    unread.add(key)
                if (
                    units
                    and any(u.description for u in units)
                    and (best is None or _score(units, rep) > _score(best[1], best[2]))
                ):
                    best = (f, units, rep)
                if ocr_pass and best is not None:
                    break
    if best is None:
        return {**out, "status": "no_units", "tried": tried}
    f, units, rep = best
    fmt = Path(f["url"]).suffix.lower().lstrip(".")
    written = queued = 0
    if not dry_run:
        with engine.begin() as conn:
            written = write_units(
                conn,
                d["dataset_id"],
                f["id"],
                units,
                source=rep["source"],
                file_format=fmt,
            )
        if review_csv is not None:
            queued = write_review_queue(review_csv, d, f["id"], units)
    return {
        **out,
        "status": "ok",
        "filereference_id": f["id"],
        "file": rep["file"],
        "written": written,
        "queued_for_review": queued,
        "tried": tried,
        **{k: v for k, v in rep.items() if k != "file"},
        "units_detail": [asdict(u) for u in units],
    }


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("path", nargs="?", help="a local units document or map sheet")
    ap.add_argument("--codes", help="comma-separated feature codes (archetype B)")
    ap.add_argument(
        "--all", action="store_true", help="every Nebraska CSD dataset in the DB"
    )
    ap.add_argument("--dataset-id", action="append", help="one dataset (repeatable)")
    ap.add_argument(
        "--dry-run", action="store_true", help="extract and report, write nothing"
    )
    ap.add_argument(
        "--ocr", action="store_true", help="OCR image-only sheets (needs ocrmypdf)"
    )
    ap.add_argument(
        "--report", type=Path, help="write the per-dataset JSON report here"
    )
    ap.add_argument(
        "--cache", type=Path, help="keep downloaded files (and OCR output) here"
    )
    ap.add_argument(
        "--review-csv",
        type=Path,
        default=DEFAULT_REVIEW_CSV,
        help="append units under the review threshold here",
    )
    args = ap.parse_args(argv)

    if args.path:
        codes = (
            CodeIndex(c.strip() for c in args.codes.split(",")) if args.codes else None
        )
        units, rep = extract_file(Path(args.path), codes, allow_ocr=args.ocr)
        print(
            json.dumps({"report": rep, "units": [asdict(u) for u in units]}, indent=2)
        )
        return 0
    if not (args.all or args.dataset_id):
        ap.error("give a path, --all or --dataset-id")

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
    if args.cache:
        args.cache.mkdir(parents=True, exist_ok=True)
    with engine.connect() as conn:
        datasets = load_datasets(conn, args.dataset_id)
    results = []
    for d in datasets:
        r = run_dataset(
            engine,
            s3,
            bucket,
            d,
            dry_run=args.dry_run,
            allow_ocr=args.ocr,
            cache=args.cache,
            review_csv=args.review_csv,
        )
        results.append(r)
        log.info(
            "%s %s: %s %s %s/%s described",
            r["ngmdb_id"],
            r.get("file", "-"),
            r["status"],
            r.get("source", ""),
            r.get("feature_codes_described", r.get("described", 0)),
            r.get("feature_codes", "?"),
        )
    n_ok = sum(1 for r in results if r["status"] == "ok")
    log.info(
        "done%s: %d/%d datasets with described units",
        " (dry run)" if args.dry_run else "",
        n_ok,
        len(results),
    )
    if args.report:
        args.report.write_text(json.dumps(results, indent=1, default=str))
    return 0


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        sys.exit(main())
