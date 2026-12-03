"""Parsers for the California Geological Survey map catalog pages (issue #18).

Three pages list CGS geologic map publications with their files:

* `cgs/rgm/preliminary` (also served as `cgs/maps-data/rgm/preliminary`):
  Preliminary Geologic Maps (PGM). An `<h2>` opens the 1:100,000 section
  and then the 7.5-minute (1:24,000) section. Each `<li>` holds one link
  and a year:

      <li><a href="…?q=Alturas_100k_v1.0_Map.pdf">Alturas [map]</a>, 2016 (13.8 MB)</li>
      <li><a href="/cgs/documents/…/PGM_22-05-ElledgePeak-24k-a11y.pdf">Elledge Peak</a>, 2022</li>

  1:100,000 sheets have one link per role (`[map]`, `[pamphlet]`,
  `[correlation of map units]`); 7.5-minute quads have a single map PDF.
  Only files re-issued as accessible PDFs (`…-a11y.pdf`) carry the PGM
  number in their name.

* `cgs/rgm/maps`: Regional Geologic Maps (RGM 1-5, the older RGM nA
  series) and the Geologic Atlas of California (GAM) sheets. Files live in
  `/cgs/Documents/Publications/Regional-Geologic-Maps/RGM_001/…`, so
  the series number comes from the file name.

* `cgs/publications/gmc`: the Geologic Map of California, `GDM_002-…`.

Many links point at `filerequest.conservation.ca.gov/?q=<file>`. That
host is a search form over CGS's file store, and its "Request Files"
step asks for a name and email address and mails the file ("must be
emailed until it is updated to ADA standards"). That holds for zips as
well as PDFs (checked 2026-11-19), so those files cannot be fetched
automatically. See `is_email_gated`.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from bs4 import BeautifulSoup

FILEREQUEST_HOST = "filerequest.conservation.ca.gov"

_YEAR_RE = re.compile(r"\b(1[89]\d{2}|20\d{2})\b")
_ROLE_RE = re.compile(r"\s*\[([^\]]+)\]\s*$")
# PGM_22-10-Merced-…, RGM_001_…, RGM_007A_…, GAM_01-…, GDM_002-…, MS_068-…
_FILE_SERIES_RE = re.compile(
    r"^(PGM|RGM|GAM|GDM|MS)_(\d+[A-Z]?)(?:-(\d+))?", re.IGNORECASE
)
_SCALE_MARK_RE = re.compile(r"^\d+k$")


@dataclass
class CgsEntry:
    """One publication listed on a CGS catalog page."""

    key: str  # catalog key: series number when known ("PGM-22-10"), else "24k:dana point"
    name: str  # display name, e.g. "Dana Point", "San Luis Obispo west half"
    scale: int | None  # 24000 or 100000 (preliminary maps only)
    series: str | None  # normalised series number, e.g. "PGM-22-10", "RGM-1"
    year: int | None
    # (role, absolute url) pairs; role e.g. "map", "pamphlet", "gis", "cmu".
    files: list = field(default_factory=list)
    # Normalised names the entry can be matched by (link text, file name).
    aliases: set = field(default_factory=set)
    # Recorded on every catalog_match row for this entry.
    note: str | None = None


def is_email_gated(url: str) -> bool:
    """True for CGS file-request links, which deliver files only by email."""
    return urlparse(url).netloc.lower() == FILEREQUEST_HOST


def normalize_name(s: str) -> str:
    """Lowercase, unify punctuation, drop "and": `Landers-Yucca Valley North
    (northern half)` and `Landers and Yucca Valley North (northern half)`
    both become `landers yucca valley north northern half`."""
    s = (s or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(t for t in s.split() if t != "and")


def normalize_series(prefix: str, number: str, sub: str | None = None) -> str:
    """`("RGM", "001")` -> `RGM-1`; `("PGM", "22", "10")` -> `PGM-22-10`."""
    prefix = prefix.upper()
    if sub is not None:
        return f"{prefix}-{int(number):02d}-{int(sub):02d}"
    m = re.match(r"(\d+)([A-Z]?)$", number.upper())
    return (
        f"{prefix}-{int(m.group(1))}{m.group(2)}" if m else f"{prefix}-{number.upper()}"
    )


def file_name(url: str) -> str:
    """The file name a link points at, including the `?q=` of file requests."""
    p = urlparse(url)
    if p.netloc.lower() == FILEREQUEST_HOST:
        q = parse_qs(p.query).get("q")
        return unquote(q[0]) if q else ""
    return unquote(p.path.rsplit("/", 1)[-1])


def series_from_file(url: str) -> str | None:
    m = _FILE_SERIES_RE.match(file_name(url))
    if not m:
        return None
    prefix, number, sub = m.groups()
    if prefix.upper() == "PGM" and sub is None:
        return None
    return normalize_series(prefix, number, sub if prefix.upper() == "PGM" else None)


def name_from_file(url: str) -> str:
    """Best-effort quad name from a file name, used only as a match alias.

    `Arroyo_Grande_NE_24k_v1-0.pdf` -> `arroyo grande ne`,
    `ValleySprings_SW_24k_v1.0.pdf` -> `valley springs sw`,
    `PGM_22-05-ElledgePeak-24k-a11y.pdf` -> `elledge peak`.
    """
    stem = re.sub(r"\.(pdf|zip)$", "", file_name(url), flags=re.IGNORECASE)
    stem = _FILE_SERIES_RE.sub("", stem)
    stem = re.sub(
        r"^(Preliminary-Geologic-Map|Preliminary-RGM)-", "", stem, flags=re.IGNORECASE
    )
    stem = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem)  # split CamelCase
    tokens = []
    for t in re.split(r"[\s_\-]+", stem):
        if _SCALE_MARK_RE.match(t.lower()) or t.lower() in ("prelim", "preliminary"):
            break
        if re.match(r"\d+k", t.lower()):  # "Healdsburg24k" was split as one token
            break
        t = re.sub(r"\d+k(_?prelim(inary)?)?$", "", t, flags=re.IGNORECASE)
        if t:
            tokens.append(t)
    return normalize_name(" ".join(tokens))


def _role(text: str) -> str:
    t = text.lower()
    if "gis" in t:
        return "gis"
    if "pamphlet" in t or ("explanat" in t and "correlation" not in t):
        return "pamphlet"
    if "correlation" in t:
        return "cmu"
    if "tiff" in t:
        return "geotiff"
    return "map"


def _li_year(li) -> int | None:
    m = _YEAR_RE.search(li.get_text(" ", strip=True))
    return int(m.group(1)) if m else None


def _is_document(url: str) -> bool:
    if is_email_gated(url):
        return True
    p = urlparse(url)
    return "/documents/" in p.path.lower() and p.path.lower().endswith((".pdf", ".zip"))


def parse_preliminary(html: str, base_url: str) -> list:
    """Entries of the Preliminary Geologic Maps page, in page order."""
    soup = BeautifulSoup(html, "html.parser")
    entries = {}
    scale = None
    for el in soup.find_all(["h2", "li"]):
        if el.name == "h2":
            text = el.get_text(" ", strip=True)
            if "100,000" in text:
                scale = 100000
            elif "24,000" in text or "7.5" in text:
                scale = 24000
            else:
                scale = None
            continue
        if scale is None:
            continue
        a = el.find("a", href=True)
        if a is None:
            continue
        url = urljoin(base_url, a["href"].strip())
        if not _is_document(url):
            continue
        text = a.get_text(" ", strip=True)
        m = _ROLE_RE.search(text)
        role = _role(m.group(1)) if m else "map"
        name = _ROLE_RE.sub("", text).strip()
        if not name:
            continue

        ident = (scale, normalize_name(name))
        entry = entries.get(ident)
        if entry is None:
            entry = entries[ident] = CgsEntry(
                key="", name=name, scale=scale, series=None, year=_li_year(el)
            )
            entry.aliases.add(normalize_name(name))
        entry.files.append((role, url))
        entry.series = entry.series or series_from_file(url)
        alias = name_from_file(url)
        if alias:
            entry.aliases.add(alias)

    for entry in entries.values():
        entry.key = (
            entry.series or f"{entry.scale // 1000}k:{normalize_name(entry.name)}"
        )
    return list(entries.values())


def parse_series_documents(html: str, base_url: str) -> list:
    """Entries for pages whose file names carry the series number
    (`cgs/rgm/maps`, `cgs/publications/gmc`): one entry per series number,
    holding every file with that number."""
    soup = BeautifulSoup(html, "html.parser")
    entries = {}
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"].strip())
        if is_email_gated(url) or not _is_document(url):
            continue
        series = series_from_file(url)
        if series is None or series.startswith("PGM-"):
            continue
        entry = entries.get(series)
        if entry is None:
            m = re.match(
                r"[A-Z]+_\w+?[_-](.+?)[_-](1[89]\d{2}|20\d{2})", file_name(url)
            )
            name = m.group(1).replace("_", " ").replace("-", " ") if m else series
            entry = entries[series] = CgsEntry(
                key=series,
                name=name,
                scale=None,
                series=series,
                year=int(m.group(2)) if m else None,
            )
        if url not in (u for _, u in entry.files):
            entry.files.append((_role(a.get_text(" ", strip=True)), url))
    return list(entries.values())
