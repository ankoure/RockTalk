"""Find unit descriptions in sidecar files inside a downloaded archive (#5).

Many GIS downloads carry geometry plus a unit code, while the unit
descriptions live in another file in the same archive: a CSV / DBF /
XLS(X) / ODS lookup table (or a non-spatial table in the polygon layer's
own geodatabase), a plain-text or small text-PDF description of map units
(Maryland GS ``Geologic_text/<quad>_gtext.pdf``), or the enumerated
domain (``edomv`` / ``edomvd``) of the unit attribute in FGDC metadata.

The closed set of unit codes found on the map-unit polygons is the anchor:
a candidate file only counts if its rows / paragraphs / domain values cover
at least ``MIN_COVERAGE`` of those codes. That keeps field dictionaries,
readmes and unrelated tables out without a list of file names.

Entry points:

* :func:`build_manifest` lists every member of an expanded archive with a
  sniffed kind (stored in ``archive_member``).
* :func:`find_sidecar_units` scores every candidate and returns at most one
  :class:`SidecarUnits` per description source (``lookup_table`` for tables,
  plain text and text PDFs, ``fgdc_metadata`` for FGDC enumerated domains).
* :func:`parse_fgdc_domains` / :func:`parse_text_units` /
  :func:`parse_pdf_units` are the parsers, usable on their own
  (fgdc_edom_report.py uses the first).

A text PDF's units are ``lookup_table`` rows, like a plain-text DMU's: the
file is a stand-alone DMU the publisher shipped next to the GIS data, so it
outranks FGDC enumerated domains (often just the unit name). ``pdf_text``
stays reserved for extract_pdf_dmu.py's reading of map sheets and pamphlets
(#6), whose rows the ingester never replaces. A small PDF's ruled tables
(:func:`pdf_tables`, e.g. Alaska DGGS's ``metadata/<pub>_codeset.pdf``) are
scored like any other lookup table.

Archive contents are untrusted data: everything here only reads them.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import geopandas as gpd
import pandas as pd

from ingest import detect_schema
from ingest import read_dmu
from units.unit_codes import (
    fold_unit_code,
    font_glyph_map,
    normalize_unit_code,
    parse_unit_code,
)


log = logging.getLogger(__name__)

# A sidecar must contain at least this share of the feature unit codes.
MIN_COVERAGE = 0.5
# Never read more than this from one text / metadata member.
MAX_TEXT_BYTES = 5 * 1024 * 1024
# Tables bigger than this are not lookup tables.
MAX_TABLE_BYTES = 50 * 1024 * 1024
# A spreadsheet's header row is looked for in this many rows from the top.
HEADER_SEARCH_ROWS = 20
# A unit-code column has few distinct, short values.
MAX_CODES = 2000
MAX_CODE_LEN = 32
# An integer column is a code column only if its values repeat: at most this
# share of its values is distinct. IDs and counts (OBJECTID, an integer AREA)
# have about one value per feature.
MAX_INT_DISTINCT_SHARE = 0.5
# Polygon codes that are not map units; left out of the coverage denominator
# (UGS M-127DR 'water', MD BENED 'Water').
NON_UNIT_CODES = {
    "water",
    "h2o",
    "w",
    "ice",
    "lake",
    "open water",
    "nodata",
    "no data",
    "unmapped",
    "none",
    "0",
}
# Attributes of a map unit that are never its key: its age range and
# qualifiers on it. With no unit column known, a sidecar can match their few
# values ('Quaternary', 'Thru', 'Y') better than the real codes. USGS DS 424
# (Geologic Map of North America) got MIN_AGE as its unit column from its
# FGDC age domain, next to 922 undescribed UNIT_ABBRE codes. Plain AGE is
# left alone; shapefiles truncate names to 10 characters (AGE_UNCERT).
NON_UNIT_COLUMN_RE = re.compile(
    r"(?i)^(?:(?:min|max)(?:imum)?_?age|age_?(?:min|max)|(?:young|old)(?:est)?_?age"
    r"|era|eon|period|epoch"
    r"|\w*_(?:relate|relation|uncer|uncert|uncertainty|confidence))$"
)
# Classifications every unit of a map shares with others. An FGDC domain of
# one (DS 424's ROCKTYPE, LITHOLOGY) is a vocabulary, not a list of units, so
# it never chooses the unit column. A family or the tagger can still pick one.
CLASS_COLUMN_RE = re.compile(r"(?i)^(?:rock_?type|rock_?class|lithology|lith_?class)$")


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------

KINDS = (
    "csv",
    "dbf_without_shp",
    "mdb",
    "xls",
    "xlsx",
    "ods",
    "txt",
    "xml-fgdc",
    "xml",
    "pdf",
    "e00",
    "coverage-dir",
    "gdb-dir",
    "shp",
    "raster",
    "archive",
    "other",
)
# Spreadsheet kinds; calamine reads all three.
SPREADSHEET_KINDS = ("xls", "xlsx", "ods")

_EXT_KIND = {
    ".csv": "csv",
    ".mdb": "mdb",
    ".accdb": "mdb",
    ".xls": "xls",
    ".xlsx": "xlsx",
    ".ods": "ods",
    ".txt": "txt",
    ".met": "txt",
    ".pdf": "pdf",
    ".e00": "e00",
    ".shp": "shp",
    ".zip": "archive",
    ".tar": "archive",
    ".gz": "archive",
    ".tgz": "archive",
    ".z": "archive",
    ".7z": "archive",
    # ArcGIS packages are 7-zip archives (ingest_features.SEVEN_ZIP_SUFFIXES)
    ".mpk": "archive",
    ".mpkx": "archive",
    ".lpk": "archive",
    ".lpkx": "archive",
    ".ppkx": "archive",
    ".gpk": "archive",
}
RASTER_EXTS = {".tif", ".tiff", ".img", ".jp2", ".ecw", ".sid", ".asc", ".dem"}
_FGDC_MARKERS = re.compile(
    rb"<metadata[\s>]|<idinfo>|<eainfo>|Identification_Information:|Entity_and_Attribute_Information:",
    re.IGNORECASE,
)


@dataclass
class Member:
    path: str  # POSIX path relative to the archive root
    size: int  # bytes; directories: sum of their files
    kind: str  # one of KINDS


def _head(path: Path, n: int = 64 * 1024) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(n)
    except OSError:
        return b""


def sniff_kind(path: Path) -> str:
    """Kind of one archive member, from its suffix and (for text/xml) its content."""
    if path.is_dir():
        if detect_schema.is_coverage(path):
            return "coverage-dir"
        if detect_schema.is_file_gdb(path):
            return "gdb-dir"
        return "other"
    name = path.name.lower()
    ext = path.suffix.lower()
    if ext in RASTER_EXTS:
        return "raster"
    if ext == ".dbf":
        has_shp = path.with_suffix(".shp").exists() or path.with_suffix(".SHP").exists()
        return "shp" if has_shp else "dbf_without_shp"
    if ext == ".xml" or name.endswith(".shp.xml"):
        return "xml-fgdc" if _FGDC_MARKERS.search(_head(path)) else "xml"
    kind = _EXT_KIND.get(ext, "other")
    if kind == "txt" and _FGDC_MARKERS.search(_head(path)):
        return "xml-fgdc"  # FGDC in indented-text form; same parser handles both
    return kind


def build_manifest(root: Path) -> list[Member]:
    """Every file under an expanded archive (plus coverage / gdb directories)."""
    root = Path(root)
    if root.is_file():
        return [Member(root.name, root.stat().st_size, sniff_kind(root))]
    out: list[Member] = []
    containers: list[Path] = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_dir():
            if detect_schema.is_coverage(p) or detect_schema.is_file_gdb(p):
                size = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
                out.append(Member(rel, size, sniff_kind(p)))
                containers.append(p)
            continue
        if any(c in p.parents for c in containers):
            continue  # the container entry stands for its internal files
        try:
            size = p.stat().st_size
        except OSError:
            continue
        out.append(Member(rel, size, sniff_kind(p)))
    return out


# ---------------------------------------------------------------------------
# Unit codes on the features
# ---------------------------------------------------------------------------


def feature_code_sets(
    df: pd.DataFrame, unit_column: str | None = None
) -> dict[str, set[str]]:
    """Candidate unit-code columns of the polygon layer -> their distinct codes.

    With ``unit_column`` set only that column is used. Otherwise every text
    column whose values look like codes (few, short, distinct) is a candidate,
    and so is every integer column whose values repeat (USGS DS 425's
    UNIT_CODE: 11, 12, 321, ...). Integer codes are compared as strings.
    Float columns (Shape_Area) are measurements, not codes, and age ranges
    and qualifiers (MIN_AGE, AGE_UNCERT; :data:`NON_UNIT_COLUMN_RE`) are
    attributes of a unit.
    """
    geom = df.geometry.name if isinstance(df, gpd.GeoDataFrame) else None
    cols = [c for c in df.columns if c != geom]
    if unit_column:
        cols = [c for c in cols if c.lower() == unit_column.lower()]
    else:
        cols = [c for c in cols if not NON_UNIT_COLUMN_RE.match(str(c))]
    out: dict[str, set[str]] = {}
    for c in cols:
        s = df[c]
        integer = pd.api.types.is_integer_dtype(s)
        if not (integer or s.dtype == object or pd.api.types.is_string_dtype(s)):
            continue
        # Only scalar text/number cells; coverage layers carry list fields.
        vals = [v for v in s.dropna().tolist() if isinstance(v, (str, int))]
        codes = {normalize_unit_code(read_dmu._clean(v)) for v in vals}
        codes = {c for c in codes if c is not None and c.lower() not in NON_UNIT_CODES}
        if not codes or len(codes) > MAX_CODES:
            continue
        if not unit_column and (
            len(codes) < 2 or max(len(x) for x in codes) > MAX_CODE_LEN
        ):
            continue
        if (
            not unit_column
            and integer
            and len(codes) > MAX_INT_DISTINCT_SHARE * len(vals)
        ):
            continue
        out[c] = codes
    return out


@lru_cache(maxsize=65536)
def _components(code: str) -> tuple[str, ...]:
    u = parse_unit_code(code)
    return u.components if u else ()


def _with_components(codes: set[str]) -> set[str]:
    """``codes`` plus the parts of its composite and overlay codes."""
    return codes | {p for c in codes for p in _components(c)}


def _n_described(found: set[str], codes: set[str]) -> int:
    """How many of ``codes`` ``found`` describes: the code itself or, for a
    composite or overlay label ('Qal/Tb', 'Q on Ce', 'water CZl'), any of
    its parts. The same rule as the feature_unit_match view (#7)."""
    return sum(
        1 for c in codes if c in found or any(p in found for p in _components(c))
    )


def _coverage(found: set[str], codes: set[str]) -> float:
    return _n_described(found, codes) / len(codes) if codes else 0.0


def _score(found: set[str], codes: set[str]) -> tuple[bool, int, float]:
    """How well a sidecar's codes ``found`` describe a polygon column's
    ``codes``: whether coverage reaches MIN_COVERAGE, then how many codes are
    described, then coverage. Higher is better.

    The count goes before coverage so that a column with a few values can't
    win on coverage alone. In USGS DS 425 a 2-value FGDC age domain covers
    MIN_AGE 100%, and the DMU sheet covers the 50 UNIT_CODE codes 98% (#94).
    """
    n = _n_described(found, codes)
    cov = n / len(codes) if codes else 0.0
    return cov >= MIN_COVERAGE, n, cov


_NO_SCORE = (False, 0, 0.0)


def _best_column(
    found: set[str], code_sets: dict[str, set[str]]
) -> tuple[str | None, tuple]:
    """The polygon column ``found`` describes best, and its :func:`_score`.
    None if it describes none. Ties go to the first column."""
    best, top = None, _NO_SCORE
    for col, codes in code_sets.items():
        s = _score(found, codes)
        if s > top:
            best, top = col, s
    return best, top


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass
class SidecarUnits:
    description_source: str  # 'lookup_table' | 'fgdc_metadata'
    path: str  # member path relative to the archive root
    kind: str  # 'table' | 'text' | 'fgdc'
    unit_column: str  # polygon column the codes were matched on
    coverage: float  # share of that column's codes described
    units: list[dict] = field(default_factory=list)


def _unit(code_raw, *, locator: dict, **fields) -> dict:
    """map_unit dict; ``fields`` are canonical columns (name, description, ...).
    A family crosswalk can map any of them, hierarchy_key included."""
    u = {c: None for c in detect_schema.CANONICAL_COLUMNS if c != "unit_code"}
    u.update(fields)
    u["unit_code_raw"] = code_raw
    u["unit_code_norm"] = normalize_unit_code(code_raw)
    u["unit_code_fold"] = fold_unit_code(u["unit_code_norm"])
    u["source_locator"] = locator
    return u


# ---------------------------------------------------------------------------
# Tables: CSV / DBF / XLS(X) / ODS
# ---------------------------------------------------------------------------

_HEADER_HINTS = (
    ("description", re.compile(r"desc|explan|narrat|^text$|^unit_?text$|^remarks?$")),
    (
        "name",
        re.compile(
            r"^(?:unit_?|map_?unit_?|geo_?|strat_?|fm_?|formation_?)?name$|^formation$|^unitnam"
        ),
    ),
    ("full_name", re.compile(r"^full_?name$|^label$|^unit_?label$")),
    (
        "age_text",
        re.compile(
            r"^(?:unit_?|strat_?|geo_?)?age(?:_?strat|_?text|_?desc)?$|^period$|^era$"
        ),
    ),
    # Before geomaterial, whose 'geomat' would also take GeoMaterialConfidence.
    ("geomaterial_confidence", re.compile(r"geo_?mat\w*conf")),
    ("geomaterial", re.compile(r"lith|compos|geomat|rock_?type|^genesis$")),
)


_excel_reader_warned = False


def _warn_no_excel_reader(err: ImportError) -> None:
    """Warn once per process: every Excel sidecar is skipped until it's fixed."""
    global _excel_reader_warned
    if not _excel_reader_warned:
        _excel_reader_warned = True
        log.warning("Spreadsheet sidecars (.xls/.xlsx/.ods) are skipped: %s", err)


def _sheet_table(grid: pd.DataFrame) -> pd.DataFrame:
    """Sheet cells (read with ``header=None``) -> table under its header row.

    The header is the first row with at least half of the columns filled,
    usually row 0. Some sheets open with a title banner, so the header
    is a few rows down. The GeMS Geologic Names Check report is one: a
    title, a help line and column-group labels, then 'HierarchyKey',
    'MapUnit', 'Name', .... Blank and repeated names become 'Unnamed: n'
    and 'Name.1', as pandas would name them.
    """
    if grid.empty:
        return grid
    filled = (grid != "").sum(axis=1).iloc[:HEADER_SEARCH_ROWS]
    wide = filled.index[filled * 2 >= grid.shape[1]]
    at = wide[0] if len(wide) else grid.index[0]
    names, seen = [], {}
    for j, v in enumerate(grid.loc[at]):
        name = str(v).strip() or f"Unnamed: {j}"
        n = seen.get(name, 0)
        seen[name] = n + 1
        names.append(f"{name}.{n}" if n else name)
    table = grid.loc[at + 1 :].reset_index(drop=True)
    table.columns = names
    return table


def _csv_grid(path: Path) -> pd.DataFrame:
    """A CSV member's cells as strings, like a sheet read with ``header=None``.

    Read with :func:`detect_schema.iter_csv_rows`, so bare-CR and '|'-delimited
    exports work, and short rows are padded instead of dropped.
    :func:`_sheet_table` then finds the header below any title banner (UGS
    Saltair NE: a title line, a blank line, then the header).
    """
    rows = list(detect_schema.iter_csv_rows(path))
    width = max(map(len, rows), default=0)
    return pd.DataFrame([r + [""] * (width - len(r)) for r in rows])


def _read_tables(path: Path, kind: str) -> list[tuple[str, pd.DataFrame]]:
    """(sheet/table name, string DataFrame) for one tabular member."""
    try:
        if path.stat().st_size > MAX_TABLE_BYTES:
            return []
    except OSError:
        return []
    try:
        if kind == "csv":
            return [(path.stem, _sheet_table(_csv_grid(path)))]
        if kind == "dbf_without_shp":
            layer = detect_schema.Layer(
                path=path, layer=None, name=path.stem, geom_type=None
            )
            return [(path.stem, read_dmu.read_table(layer).astype(object))]
        if kind in SPREADSHEET_KINDS:
            # calamine reads .xls (BIFF), .xlsx and .ods, so openpyxl / xlrd /
            # odfpy aren't needed. Without an explicit engine pandas would
            # pick openpyxl for .xlsx.
            sheets = pd.read_excel(
                path, sheet_name=None, header=None, dtype=str, engine="calamine"
            )
            return [(name, _sheet_table(df.fillna(""))) for name, df in sheets.items()]
    except ImportError as e:  # python-calamine not installed
        _warn_no_excel_reader(e)
        log.debug("cannot read %s: %s", path.name, e)
    except Exception as e:
        log.debug("unreadable table %s: %s", path, e)
    return []


def _header_key(col) -> str:
    """'Unit Name' / 'unit-name' -> 'unit_name'."""
    return re.sub(r"[\s\-]+", "_", str(col).strip().lower())


def _crosswalk_columns(df: pd.DataFrame, key_col: str) -> dict:
    """canonical -> source column(s).

    A #3 family crosswalk whose unit-code column is ``key_col`` comes first;
    header-name hints fill whatever it leaves unmapped (DBF exports truncate
    names, e.g. 'Composition' -> 'Compositio').
    """
    lower = {c.lower(): c for c in df.columns}
    mapped: dict[str, tuple[str, ...]] = {}
    for fam in detect_schema.FAMILIES:
        if fam.columns and fam.columns.get("unit_code", "").lower() == key_col.lower():
            for canon, src in fam.columns.items():
                if canon == "unit_code":
                    continue
                srcs = src if isinstance(src, tuple) else (src,)
                hits = tuple(lower[s.lower()] for s in srcs if s.lower() in lower)
                if hits:
                    mapped[canon] = hits
            break

    used = {key_col} | {c for hits in mapped.values() for c in hits}
    for canon, pat in _HEADER_HINTS:
        if canon in mapped:
            continue
        hits = tuple(
            c for c in df.columns if c not in used and pat.search(_header_key(c))
        )
        if hits:
            if canon == "description":
                # Several description-ish columns: keep the wordiest one, but
                # the unit's own description beats its parent's. USGS DS 425's
                # ParentMapUnitDescription is longer, and blank for 10 units.
                hits = (
                    max(
                        hits,
                        key=lambda c: (
                            "parent" not in _header_key(c),
                            df[c].astype(str).str.len().mean(),
                        ),
                    ),
                )
            mapped[canon] = hits
            used.update(hits)
    if "description" not in mapped:
        # No header says so: the long free-text column is the description.
        rest = [c for c in df.columns if c not in used]
        if rest:
            wordiest = max(rest, key=lambda c: df[c].astype(str).str.len().mean())
            if df[wordiest].astype(str).str.len().mean() >= 40:
                mapped["description"] = (wordiest,)
    return mapped


def parse_table(df: pd.DataFrame, code_sets: dict[str, set[str]]):
    """Best (key column, polygon column, coverage) of a table by
    :func:`_score`, or None."""
    best, top = None, _NO_SCORE
    for col in df.columns:
        vals = {normalize_unit_code(read_dmu._clean(v)) for v in df[col].tolist()}
        vals.discard(None)
        if not vals:
            continue
        pcol, score = _best_column(vals, code_sets)
        if pcol and score > top:
            best, top = (col, pcol, score[2]), score
    return best


def _table_units(df: pd.DataFrame, key_col: str, rel: str, table: str) -> list[dict]:
    mapping = _crosswalk_columns(df, key_col)
    if not ({"description", "name"} & mapping.keys()):
        return []  # a bare code list, nothing to describe the units with
    units = []
    for i, rec in enumerate(df.to_dict(orient="records")):
        code = read_dmu._clean(rec.get(key_col))
        if code is None:
            continue
        fields = {}
        for canon, srcs in mapping.items():
            vals = [v for v in (read_dmu._clean(rec.get(s)) for s in srcs) if v]
            fields[canon] = "; ".join(vals) if vals else None
        units.append(
            _unit(code, **fields, locator={"path": rel, "table": table, "row": i})
        )
    return units


# ---------------------------------------------------------------------------
# Plain text
# ---------------------------------------------------------------------------

_AGE_WORDS = re.compile(
    r"holocene|pleistocene|pliocene|miocene|oligocene|eocene|paleocene|quaternary|"
    r"tertiary|neogene|paleogene|cretaceous|jurassic|triassic|permian|pennsylvanian|"
    r"mississippian|carboniferous|devonian|silurian|ordovician|cambrian|proterozoic|"
    r"archean|precambrian|mesozoic|paleozoic|cenozoic",
    re.IGNORECASE,
)
# Separator between a code and its text: whitespace, '.', ':', '-', dashes, '='.
_SEP = r"(?=[\s.:,;=)\-–—]|$)"


def _read_text(path: Path) -> str:
    raw = _head(path, MAX_TEXT_BYTES)
    for enc in ("utf-8", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _split_name_age(body: str) -> tuple[str | None, str | None]:
    """'Alluvium (Holocene)--Sand and gravel' -> ('Alluvium', 'Holocene')."""
    head = re.split(r"\s*(?:—|–|--|:|(?<!\bSt)\.\s)", body, maxsplit=1)[0].strip()
    age = None
    m = re.search(r"\(([^)]{2,80})\)", head)
    if m and _AGE_WORDS.search(m.group(1)):
        age = m.group(1).strip()
        head = (head[: m.start()] + head[m.end() :]).strip()
    # No separator means no name/description split: leave the name empty.
    has_split = len(head) < len(body.strip())
    name = head if has_split and 0 < len(head) <= 80 else None
    return name, age


def parse_text_units(
    text: str, codes: set[str]
) -> dict[str, tuple[int, str, str | None]]:
    """Paragraphs of a plain-text DMU, split on lines that start with a known code.

    Returns ``{code: (line_number, paragraph, title)}``. ``title`` is the
    short line right after a code that stands alone (MD BENED's ``[Qal]`` /
    ``Alluvium`` layout), else None; it is not repeated in the paragraph.
    A paragraph runs from its
    code line to the next code line, or to a blank line followed by an
    all-caps heading. When a code starts several paragraphs (a list of units
    above the descriptions, say), the longest one wins.
    """
    if not codes:
        return {}
    alt = "|".join(re.escape(c) for c in sorted(codes, key=len, reverse=True))
    start = re.compile(
        rf"^[ \t]*[\(\[]?(?P<code>{alt})[\)\]]?{_SEP}[\s.:=\-–—]*(?P<rest>.*)$"
    )
    lines = text.splitlines()
    found: dict[str, tuple[int, str, str | None]] = {}
    cur_code, cur_line, buf = None, 0, []

    def flush():
        if cur_code is None:
            return
        lines_ = [ln for ln in buf if ln]
        title = None
        if (
            buf
            and not buf[0]
            and lines_
            and len(lines_[0]) <= 80
            and not lines_[0].endswith(".")
            and len(lines_) > 1
        ):
            title, lines_ = lines_[0], lines_[1:]
        para = re.sub(r"\s+", " ", " ".join(lines_)).strip()
        if para and len(para) > len(found.get(cur_code, (0, ""))[1]):
            found[cur_code] = (cur_line, para, title)

    prev_blank = False
    for n, line in enumerate(lines, 1):
        m = start.match(line)
        if m:
            flush()
            cur_code, cur_line, buf = m.group("code"), n, [m.group("rest").strip()]
        elif cur_code is not None:
            stripped = line.strip()
            if (
                prev_blank
                and stripped
                and stripped.upper() == stripped
                and re.search(r"[A-Z]{3}", stripped)
            ):
                flush()
                cur_code, buf = None, []  # a section heading ends the unit
            else:
                buf.append(stripped)
        prev_blank = not line.strip()
    flush()
    return found


# ---------------------------------------------------------------------------
# PDF text: a stand-alone description of map units
# ---------------------------------------------------------------------------

# A text DMU is a few pages. Bigger PDFs (map sheets, report pamphlets) are
# left to extract_pdf_dmu.py (#6), which reads their layout.
MAX_PDF_BYTES = 2 * 1024 * 1024
MAX_PDF_PAGES = 30


@dataclass
class PdfLine:
    text: str  # spans joined; GeoAge / AGES glyphs mapped ('\h' -> 'Ch')
    bold: bool  # every non-blank span is bold
    page: int  # 1-based


def pdf_lines(path: Path) -> list[PdfLine]:
    """Text lines of a small PDF with a text layer, in reading order.

    Empty when the PDF is too big, unreadable, or has no text (a scan).
    """
    try:
        import pymupdf

        with pymupdf.open(path) as doc:
            if doc.page_count > MAX_PDF_PAGES:
                return []
            out = []
            for pno, page in enumerate(doc, 1):
                for block in page.get_text("dict")["blocks"]:
                    for line in block.get("lines", []):
                        spans = [s for s in line["spans"] if s["text"].strip()]
                        if not spans:
                            continue
                        text = ""
                        for s in line["spans"]:
                            glyphs = font_glyph_map(s["font"])
                            text += (
                                "".join(glyphs.get(ch, ch) for ch in s["text"])
                                if glyphs
                                else s["text"]
                            )
                        bold = all(
                            "bold" in s["font"].lower() or s["flags"] & 16
                            for s in spans
                        )
                        out.append(
                            PdfLine(re.sub(r"\s+", " ", text).strip(), bold, pno)
                        )
            return out
    except Exception as e:  # untrusted file; a broken PDF is just not a sidecar
        log.debug("unreadable PDF %s: %s", path, e)
        return []


# '[Qal]' alone or before a title ('[Qal] Alluvium'), or several codes
# sharing one entry ('[Zcr] [Zcrf] [Zcrp]'). Only square brackets: a bare
# code on its own line is also how map plates lay out legend boxes, cross
# sections and correlation charts, and reading those as prose DMUs gave
# number lists and place names as 'descriptions' across the corpus.
_PDF_CODE = re.compile(r"\[\s*([^\]\s]{1,16})\s*\]")
_PDF_CODE_LINE = re.compile(
    r"^(?P<codes>(?:\[\s*[^\]\s]{1,16}\s*\]\s*)+)(?P<rest>\S.*)?$"
)
# An age heading: '(Quaternary)', '(Late Proterozoic? – Cambrian?)'.
_PDF_AGE_LINE = re.compile(r"^\((?P<age>[^()]{3,80})\)$")


@dataclass
class PdfUnit:
    code: str
    name: str | None
    age: str | None
    description: str
    page: int
    line: int


def parse_pdf_units(lines: list[PdfLine], codes: set[str]) -> dict[str, PdfUnit]:
    """Units of a text DMU laid out as code line, title, then description.

    Maryland GS's geologic text (``Geologic_text/<quad>_gtext.pdf``)::

        (Cambrian)            <- age heading, applies to the units below
        [Ch]                  <- code line (a known code in square brackets)
        Harpers Formation     <- title (bold, or short without a full stop)
        Brownish gray to ...  <- description
        Weverton Formation    <- bold line without a code: a parent unit;
        Primarily light ...      it ends Ch and is not part of any unit

    A unit ends at the next code line, age heading, bold line or all-caps
    heading. A line of several codes (``[Zcr] [Zcrf] [Zcrp]``) gives them
    one shared title and description. When a code starts several entries,
    the longest wins.
    """
    found: dict[str, PdfUnit] = {}
    cur: dict | None = None
    expect_title = False
    age: str | None = None

    def flush():
        if cur is None:
            return
        desc = ""
        for t in cur["desc"]:
            # A line that ends in a hyphen breaks a compound word
            # ('quartz-microcline-' / 'plagioclase'): join, keep the hyphen.
            desc = (
                desc + t
                if desc.endswith("-") and t[:1].islower()
                else (desc + " " + t if desc else t)
            )
        for code in cur["codes"]:
            prev = found.get(code)
            if desc and (prev is None or len(desc) > len(prev.description)):
                found[code] = PdfUnit(
                    code, cur["name"], cur["age"], desc, cur["page"], cur["line"]
                )

    for n, ln in enumerate(lines, 1):
        t = ln.text
        if not t:
            continue
        m = _PDF_CODE_LINE.match(t)
        line_codes = (
            [normalize_unit_code(c) for c in _PDF_CODE.findall(m["codes"])] if m else []
        )
        line_codes, rest = (
            [c for c in line_codes if c in codes],
            (m["rest"] if m else None),
        )
        if line_codes:
            flush()
            cur = {
                "codes": line_codes,
                "name": None,
                "age": age,
                "desc": [],
                "page": ln.page,
                "line": n,
            }
            expect_title = not rest
            if rest:
                cur["name"] = rest
            continue
        am = _PDF_AGE_LINE.match(t)
        if am and _AGE_WORDS.search(am["age"]):
            flush()
            cur, age = None, am["age"].strip()
            continue
        if cur is None:
            continue
        if expect_title:
            expect_title = False
            if ln.bold or (len(t) <= 80 and not t.endswith(".")):
                cur["name"] = t
                continue
        if ln.bold or (t.upper() == t and re.search(r"[A-Z]{3}", t)):
            flush()  # a parent unit or section heading: not this unit's text
            cur = None
            continue
        cur["desc"].append(t)
    flush()
    return found


# Alaska DGGS codesets (``metadata/<pub>_codeset.pdf``, which the FGDC
# metadata names in a Codeset_Domain): a paragraph per unit, the code, a
# colon, the name, an em dash and the description::
#
#     Qa: UNDIFFERENTIATED STREAM ALLUVIUM — Elongate deposits of ...
#     Ts: Gravel and sand (Miocene? to Paleocene?) — Orange- to buff-...
#     Qa: Stream Alluvium—Elongate deposits of moderately to well ...
#
# A long name wraps, and its dash can start the next line. Only the em dash
# ends the name: en dashes join words ('ROCK–GLACIER DEPOSITS').
_CODESET_LINE = re.compile(r"^(?P<code>[^\s:\[\]]{1,16}):\s+(?P<rest>\S.*)$")
_PAGE_NUMBER = re.compile(r"^\d{1,3}$")
_MAX_CODESET_NAME = 200


def _join_wrapped(parts: list[str]) -> str:
    """Lines of a paragraph as one string. A line that ends in a hyphen or
    en dash ('clast-' / 'supported', 'pebble–' / 'cobble') joins the next
    without a space and keeps the dash."""
    out = ""
    for t in parts:
        out = (
            out + t
            if out.endswith(("-", "–")) and t[:1].islower()
            else (out + " " + t if out else t)
        )
    return out


def _codeset_head(head: str) -> tuple[str | None, str | None]:
    """'Gravel and sand (Miocene? to Paleocene?)' -> ('Gravel and sand',
    'Miocene? to Paleocene?'). A parenthesis that isn't an age (a citation)
    stays in the name."""
    age = None
    for m in re.finditer(r"\(([^()]{2,80})\)", head):
        if _AGE_WORDS.search(m.group(1)):
            age = m.group(1).strip()
            head = head[: m.start()] + head[m.end() :]
            break
    head = re.sub(r"\s+", " ", head).strip(" ,;")
    return (head if 0 < len(head) <= _MAX_CODESET_NAME else None), age


def parse_codeset_units(lines: list[PdfLine], codes: set[str]) -> dict[str, PdfUnit]:
    """Units of a DGGS-style codeset: ``CODE: Name (age) — description``.

    A unit starts at a line that opens with one of ``codes`` and a colon,
    and runs to the next such line, a bold line or a short all-caps line
    (group headings: 'KAHILTNA ASSEMBLAGE'). Lone page numbers are skipped.
    A paragraph without an em dash is not a unit. When a code starts
    several paragraphs, the longest description wins.
    """
    found: dict[str, PdfUnit] = {}
    cur: dict | None = None

    def flush():
        if cur is None:
            return
        head, sep, desc = _join_wrapped(cur["text"]).partition("—")
        desc = desc.strip()
        if not sep or not desc:
            return
        name, age = _codeset_head(head)
        prev = found.get(cur["code"])
        if prev is None or len(desc) > len(prev.description):
            found[cur["code"]] = PdfUnit(
                cur["code"], name, age, desc, cur["page"], cur["line"]
            )

    for n, ln in enumerate(lines, 1):
        t = ln.text
        if not t or _PAGE_NUMBER.match(t):
            continue
        m = _CODESET_LINE.match(t)
        code = normalize_unit_code(m["code"]) if m else None
        if code is not None and code in codes:
            flush()
            cur = {"code": code, "text": [m["rest"]], "page": ln.page, "line": n}
            continue
        if ln.bold or (t.upper() == t and re.search(r"[A-Z]{3}", t) and len(t) <= 60):
            flush()
            cur = None
            continue
        if cur is not None:
            cur["text"].append(t)
    flush()
    return found


# ---------------------------------------------------------------------------
# PDF tables: a unit table typeset as a PDF
# ---------------------------------------------------------------------------

# Table detection reads every page's drawings; a unit table is a page or a
# few (Alaska DGGS PIR 2009-6B's codeset: 5 pages, one table continued).
MAX_PDF_TABLE_PAGES = 10
# find_tables() takes a second or more per page, even on a text-only page.
# A ruled table is drawn with lines, so a page with fewer drawn line or
# rectangle segments than this is not searched.
MIN_TABLE_RULES = 4


def _cell_text(words: list) -> str:
    """Words in reading order; a line-end hyphen joins the next word
    ('fine-' / 'grained' -> 'fine-grained')."""
    text = ""
    for w in words:
        t = w[1]
        text = (
            text + t
            if text.endswith("-") and t[:1].islower()
            else (text + " " + t if text else t)
        )
    return text


def pdf_tables(path: Path) -> list[tuple[str, pd.DataFrame]]:
    """(table name, string DataFrame under its header row) for the ruled
    tables of a small PDF with a text layer.

    A table continued on the next pages under a repeated header is joined
    into one. Cell text is read from the page's words rather than from
    ``Table.extract()``, which interleaves the characters of tightly spaced
    lines (Alaska DGGS PIR 2008-3B's codeset, a landscape ``/Rotate 90``
    page). Empty for big, scanned or unreadable PDFs.
    """
    try:
        import pymupdf

        with pymupdf.open(path) as doc:
            if doc.page_count > MAX_PDF_TABLE_PAGES:
                return []
            out: list[tuple[str, pd.DataFrame]] = []
            for pno, page in enumerate(doc, 1):
                rules = sum(
                    1
                    for d in page.get_drawings()
                    for item in d["items"]
                    if item[0] in ("l", "re")
                )
                if rules < MIN_TABLE_RULES:
                    continue
                tables = page.find_tables().tables
                if not tables:
                    continue
                # Table cells are in the rotated page's coordinates, words
                # in the unrotated page's.
                rot = page.rotation_matrix
                words = []
                for w in page.get_text("words"):
                    r = pymupdf.Rect(w[:4]) * rot
                    words.append(((r.tl + r.br) * 0.5, w[4], tuple(w[5:8])))
                for t in tables:
                    grid = []
                    for row in t.rows:
                        cells = []
                        for cell in row.cells:
                            if cell is None:
                                cells.append("")
                                continue
                            box = pymupdf.Rect(cell)
                            inside = sorted(
                                (w for w in words if box.contains(w[0])),
                                key=lambda w: w[2],
                            )
                            cells.append(_cell_text(inside))
                        grid.append(cells)
                    df = _sheet_table(pd.DataFrame(grid))
                    if df.empty:
                        continue
                    if out and list(out[-1][1].columns) == list(df.columns):
                        name, prev = out[-1]
                        out[-1] = (name, pd.concat([prev, df], ignore_index=True))
                    else:
                        out.append((f"page {pno} table {len(out) + 1}", df))
            return out
    except Exception as e:  # untrusted file; a broken PDF is just not a sidecar
        log.debug("unreadable PDF tables %s: %s", path, e)
        return []


_DESCRIPTION_HINT = dict(_HEADER_HINTS)["description"]
# A property table has at least this many text columns besides the code.
MIN_PROPERTY_COLUMNS = 3


def _pdf_table_units(
    df: pd.DataFrame, key_col: str, rel: str, table: str
) -> list[dict]:
    """Units of a table read from a PDF.

    A table with a description column reads like any lookup table. A
    property table has none: one row per unit and a column per property
    (Alaska DGGS's engineering-geologic codesets: component geologic units,
    surface drainage, frost susceptibility, permafrost, slope stability,
    ...). Its description is then every other column as 'Header: value',
    so no property is dropped and each keeps its label.
    """
    mapping = _crosswalk_columns(df, key_col)
    hinted = any(_DESCRIPTION_HINT.search(_header_key(c)) for c in df.columns)
    used = {key_col} | {
        c for canon, cols in mapping.items() if canon != "description" for c in cols
    }
    props = [c for c in df.columns if c not in used]
    if hinted or len(props) < MIN_PROPERTY_COLUMNS:
        units = _table_units(df, key_col, rel, table)
    else:
        units = []
        for i, rec in enumerate(df.to_dict(orient="records")):
            code = read_dmu._clean(rec.get(key_col))
            if code is None:
                continue
            parts = []
            for c in props:
                v = read_dmu._clean(rec.get(c))
                if v:
                    label = str(c).strip().rstrip("*").strip()
                    parts.append(
                        v if label.startswith("Unnamed: ") else f"{label}: {v}"
                    )
            fields = {
                canon: "; ".join(
                    v for v in (read_dmu._clean(rec.get(c)) for c in cols) if v
                )
                or None
                for canon, cols in mapping.items()
                if canon != "description"
            }
            units.append(
                _unit(
                    code,
                    **fields,
                    description="; ".join(parts) or None,
                    locator={"path": rel, "table": table, "row": i},
                )
            )
    for u in units:
        u["extraction_confidence"] = 0.8  # layout-read, like PDF text
    return units


# ---------------------------------------------------------------------------
# FGDC metadata
# ---------------------------------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _fgdc_xml_domains(text: str) -> dict[str, list[tuple[str, str | None]]]:
    root = ET.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    out: dict[str, list[tuple[str, str | None]]] = {}
    for attr in root.iter():
        if _local(attr.tag) != "attr":
            continue
        label = None
        pairs = []
        for child in attr:
            t = _local(child.tag)
            if t == "attrlabl":
                label = (child.text or "").strip()
            elif t == "attrdomv":
                for edom in child:
                    if _local(edom.tag) != "edom":
                        continue
                    v = d = None
                    for e in edom:
                        if _local(e.tag) == "edomv":
                            v = (e.text or "").strip()
                        elif _local(e.tag) == "edomvd":
                            d = re.sub(r"\s+", " ", (e.text or "")).strip() or None
                    if v:
                        pairs.append((v, d))
        if label:
            out.setdefault(label, []).extend(pairs)
    return out


_TXT_KEY = re.compile(r"^(?P<indent>[ \t]*)(?P<key>[A-Za-z_]+):[ \t]*(?P<val>.*)$")


def _fgdc_text_domains(text: str) -> dict[str, list[tuple[str, str | None]]]:
    """FGDC indented-text form: Attribute_Label / Enumerated_Domain_Value(_Definition).
    Continuation lines (deeper indent, no ``Key:``) are joined to the value."""
    out: dict[str, list[tuple[str, str | None]]] = {}
    label = None
    value = None
    last_key, last_indent, defn = None, 0, []

    def flush_pair():
        nonlocal value, defn
        if label is not None and value:
            d = re.sub(r"\s+", " ", " ".join(defn)).strip() or None
            out.setdefault(label, []).append((value, d))
        value, defn = None, []

    for line in text.splitlines():
        m = _TXT_KEY.match(line)
        key = m.group("key") if m else None
        if key == "Attribute_Label":
            flush_pair()
            label = m.group("val").strip()
            out.setdefault(label, [])
        elif key == "Enumerated_Domain_Value":
            flush_pair()
            value = m.group("val").strip()
        elif key == "Enumerated_Domain_Value_Definition":
            defn = [m.group("val")]
        elif key is not None:
            if key in ("Attribute", "Detailed_Description", "Overview_Description"):
                flush_pair()
                if key != "Attribute":
                    label = None
        elif last_key == "Enumerated_Domain_Value_Definition" and line.strip():
            indent = len(line) - len(line.lstrip())
            if indent > last_indent:
                defn.append(line.strip())
                continue
        if m:
            last_key, last_indent = key, len(m.group("indent").expandtabs(4))
    flush_pair()
    return out


def parse_fgdc_domains(text: str) -> dict[str, list[tuple[str, str | None]]]:
    """``{attribute label: [(edomv, edomvd), ...]}`` from FGDC XML or text.

    Attributes without an enumerated domain map to an empty list, so callers
    can tell "no domain" from "no such attribute".
    """
    stripped = text.lstrip("﻿ \t\r\n")
    if stripped.startswith("<"):
        try:
            return _fgdc_xml_domains(stripped)
        except ET.ParseError as e:
            log.debug("FGDC XML unparsable: %s", e)
            return {}
    return _fgdc_text_domains(text)


def _fgdc_units(domains, code_sets, rel, unit_column):
    best, top = None, _NO_SCORE
    for label, pairs in domains.items():
        if not pairs:
            continue
        if not unit_column and (
            NON_UNIT_COLUMN_RE.match(label) or CLASS_COLUMN_RE.match(label)
        ):
            continue  # an attribute's vocabulary, not the map's units
        vals = {normalize_unit_code(v) for v, _ in pairs} - {None}
        sets = code_sets
        if unit_column:  # the domain of the polygon's unit column, by label
            sets = {
                k: v for k, v in code_sets.items() if k.lower() == label.lower()
            } or code_sets
        pcol, score = _best_column(vals, sets)
        if pcol and score > top:
            best, top = (label, score[2], pcol, pairs), score
    if best is None:
        return None
    label, cov, pcol, pairs = best
    return _fgdc_sidecar(rel, label, pairs, pcol, cov)


def _fgdc_sidecar(rel, label, pairs, pcol, cov) -> SidecarUnits | None:
    units = [
        _unit(v, description=d, locator={"path": rel, "attribute": label, "row": i})
        for i, (v, d) in enumerate(pairs)
    ]
    if not any(u["description"] for u in units):
        return None
    return SidecarUnits("fgdc_metadata", rel, "fgdc", pcol, cov, units)


def _fgdc_domain_of(
    column: str, codes: set[str], files: list[tuple[str, dict]]
) -> SidecarUnits | None:
    """The FGDC enumerated domain of the attribute named ``column``, however
    few of its codes it lists: once the unit column is known, its own domain
    describes those codes even when the rest are in a codeset document.
    Alaska DGGS's RI 2001-1C lists only ``b``, ``bc``, ``lake`` and
    ``glacier`` under ``UNIT`` (the Quaternary units are in
    ``RI2001-1_codeset.pdf``), so the domain covers 15% of the codes and is
    never chosen on its own. The best-covering file wins."""
    best, top = None, 0.0
    for rel, domains in files:
        label = next(
            (k for k, v in domains.items() if k.lower() == column.lower() and v), None
        )
        if label is None:
            continue
        pairs = domains[label]
        described = {normalize_unit_code(v) for v, d in pairs if d} - {None}
        cov = _coverage(described, codes)
        if cov > top:
            res = _fgdc_sidecar(rel, label, pairs, column, cov)
            if res is not None:
                best, top = res, cov
    return best


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

# GeMS / NCGMP09 tables that never describe map units. A Glossary's IDs
# matched a polygon LocationSourceID column in PA's Beaver/Lawrence drift-
# thickness gdb, which would have made a "unit column" of it.
_NON_UNIT_TABLE = detect_schema.named(
    "glossary|datasources|geomaterialdict|extendedattributes|miscellaneousmapinformation"
    "|standardlithology|layerlist|cmu\\w*"
)


def _unit_codes_in(codes: set[str]) -> set[str]:
    """Codes to look for in a text: the polygon codes and the parts of their
    composite / overlay labels ('Ce' of 'Q on Ce'), but not 'water'."""
    return {c for c in _with_components(codes) if c.lower() not in NON_UNIT_CODES}


def _pdf_sidecars(
    lines: list[PdfLine], code_sets: dict[str, set[str]], rel: str, min_coverage: float
) -> list[SidecarUnits]:
    out = []
    for pcol, codes in code_sets.items():
        found = {}
        if lines:
            wanted = _unit_codes_in(codes)
            found = max(
                parse_pdf_units(lines, wanted),
                parse_codeset_units(lines, wanted),
                key=len,
            )
        cov = _coverage(set(found), codes)
        if cov < min_coverage:
            continue
        units = []
        for u in sorted(found.values(), key=lambda u: u.line):
            units.append(
                _unit(
                    u.code,
                    name=u.name,
                    age_text=u.age,
                    description=u.description,
                    locator={
                        "path": rel,
                        "page": u.page,
                        "line": u.line,
                        "row": len(units),
                    },
                )
            )
            units[-1]["extraction_confidence"] = 0.8  # layout-read, like plain text
        out.append(SidecarUnits("lookup_table", rel, "pdf", pcol, cov, units))
    return out


def find_sidecar_units(
    root: Path,
    features: pd.DataFrame,
    *,
    unit_column: str | None = None,
    exclude: tuple[Path, ...] = (),
    sources: tuple[str, ...] = ("lookup_table", "fgdc_metadata"),
    min_coverage: float = MIN_COVERAGE,
    tables: tuple = (),
) -> list[SidecarUnits]:
    """Score every sidecar candidate under ``root`` against the feature codes.

    ``features`` is the polygon layer's attribute table. ``exclude`` lists
    files already used (the polygon layer's own DBF, the family's unit
    table). ``tables`` are non-spatial tables inside the selected container
    (``detect_schema.Layer``), e.g. a gdb's ``AccidentMcHenryDMU``; they are
    scored as lookup tables too. Small text PDFs (a stand-alone description
    of map units, see :func:`parse_pdf_units`) are scored as lookup tables.
    A sidecar counts when it covers at least ``min_coverage`` of a polygon
    column's codes.

    Without ``unit_column``, the polygon column whose sidecars describe the
    most of its codes between them becomes the unit column; a column needs
    at least one sidecar over ``min_coverage``, and ties go to the strongest
    single sidecar (see :func:`_score`). Sidecars of any other column are
    dropped. Returns at most one
    result per description source in ``sources``: the best one for that
    column. The unit column's own FGDC domain (by attribute label) is kept
    whatever its coverage (:func:`_fgdc_domain_of`), so codes it alone
    describes ('bc', 'glacier') aren't lost when no other domain qualifies.
    """
    root = Path(root)
    code_sets = feature_code_sets(features, unit_column)
    if not code_sets or root.is_file():
        return []
    excluded = {Path(p).resolve() for p in exclude}
    found: list[SidecarUnits] = []
    fgdc_files: list[tuple[str, dict]] = []  # (member path, parsed domains)

    def offer(res: SidecarUnits | None):
        if res is None or res.coverage < min_coverage or not res.units:
            return
        if res.description_source in sources:
            found.append(res)

    def rank(res: SidecarUnits) -> tuple:
        described = round(res.coverage * len(code_sets[res.unit_column]))
        # Ties: tables beat prose (structured columns), then more units.
        return described, res.coverage, res.kind == "table", len(res.units)

    for m in build_manifest(root):
        path = root / m.path
        if path.resolve() in excluded:
            continue
        rel = m.path
        if (
            m.kind in ("csv", "dbf_without_shp", *SPREADSHEET_KINDS)
            and "lookup_table" in sources
        ):
            for table, df in _read_tables(path, m.kind):
                hit = parse_table(df, code_sets)
                if not hit:
                    continue
                key_col, pcol, cov = hit
                units = _table_units(df, key_col, rel, table)
                offer(SidecarUnits("lookup_table", rel, "table", pcol, cov, units))
        elif m.kind == "txt" and "lookup_table" in sources:
            text = _read_text(path)
            for pcol, codes in code_sets.items():
                paras = parse_text_units(text, _unit_codes_in(codes))
                cov = _coverage(set(paras), codes)
                if cov < min_coverage:
                    continue
                units = []
                for code, (line, para, title) in sorted(
                    paras.items(), key=lambda kv: kv[1][0]
                ):
                    if title:  # a line of its own: all of it is the name
                        name, age = _split_name_age(title + " --")
                        name = name or title
                    else:
                        name, age = _split_name_age(para)
                    units.append(
                        _unit(
                            code,
                            name=name,
                            age_text=age,
                            description=para,
                            locator={"path": rel, "line": line, "row": len(units)},
                        )
                    )
                    # Prose split on code lines is less certain than a table row.
                    units[-1]["extraction_confidence"] = 0.8
                offer(SidecarUnits("lookup_table", rel, "text", pcol, cov, units))
        elif m.kind == "pdf" and "lookup_table" in sources and m.size <= MAX_PDF_BYTES:
            for res in _pdf_sidecars(pdf_lines(path), code_sets, rel, min_coverage):
                offer(res)
            for table, df in pdf_tables(path):
                hit = parse_table(df, code_sets)
                if not hit:
                    continue
                key_col, pcol, cov = hit
                offer(
                    SidecarUnits(
                        "lookup_table",
                        rel,
                        "table",
                        pcol,
                        cov,
                        _pdf_table_units(df, key_col, rel, table),
                    )
                )
        elif m.kind == "xml-fgdc" and "fgdc_metadata" in sources:
            domains = parse_fgdc_domains(_read_text(path))
            fgdc_files.append((rel, domains))
            offer(_fgdc_units(domains, code_sets, rel, unit_column))

    if "lookup_table" in sources:
        for layer in tables:
            if _NON_UNIT_TABLE.match(detect_schema.normalize_name(layer.name)):
                continue
            try:
                df = read_dmu.read_table(layer).astype(object)
            except Exception as e:
                log.debug("unreadable table %s: %s", layer.label(), e)
                continue
            hit = parse_table(df, code_sets)
            if not hit:
                continue
            key_col, pcol, cov = hit
            try:
                rel = layer.path.relative_to(root).as_posix()
            except ValueError:
                rel = layer.path.name
            offer(
                SidecarUnits(
                    "lookup_table",
                    rel,
                    "table",
                    pcol,
                    cov,
                    _table_units(df, key_col, rel, layer.label()),
                )
            )

    own_fgdc: dict[str, SidecarUnits | None] = {}

    def fgdc_of(col: str) -> SidecarUnits | None:
        if col not in own_fgdc:
            own_fgdc[col] = (
                _fgdc_domain_of(col, code_sets[col], fgdc_files)
                if "fgdc_metadata" in sources and fgdc_files
                else None
            )
        return own_fgdc[col]

    def together(col: str) -> int:
        """Codes of ``col`` its sidecars describe between them, its own FGDC
        domain included. DGGS RI 2001-1C's codeset describes 16 codes of
        both UNIT and JUSTBED (a copy with b and bc merged into BX); UNIT's
        domain adds b, bc and glacier, JUSTBED's only BX and glacier."""
        docs = [r for r in found if r.unit_column == col] + [
            r for r in [fgdc_of(col)] if r
        ]
        got = {
            u["unit_code_norm"]
            for r in docs
            for u in r.units
            if u["unit_code_norm"] and (u.get("description") or u.get("name"))
        }
        return _n_described(got, code_sets[col])

    if found:
        column = max(
            found, key=lambda r: (together(r.unit_column), rank(r))
        ).unit_column
    elif unit_column and fgdc_files:
        column = next(iter(code_sets))  # the given column, in the layer's spelling
    else:
        return []
    best: dict[str, SidecarUnits] = {}
    for res in found:  # in manifest order: the first of equals wins
        if res.unit_column != column:
            log.info(
                "sidecar %s: %s describes %s, not %s; dropped",
                res.description_source,
                res.path,
                res.unit_column,
                column,
            )
            continue
        cur = best.get(res.description_source)
        if cur is None or rank(res) > rank(cur):
            best[res.description_source] = res
    if "fgdc_metadata" not in best and fgdc_of(column) is not None:
        best["fgdc_metadata"] = fgdc_of(column)

    for res in best.values():
        log.info(
            "sidecar %s: %s (%s) covers %.0f%% of %s codes, %d units",
            res.description_source,
            res.path,
            res.kind,
            100 * res.coverage,
            res.unit_column,
            len(res.units),
        )
    return list(best.values())
