"""Florida Geological Survey (FGS): login wall, public file catalog (#25).

NGMDB links 67 of its 69 FGS records (the 1992-94 county geologic maps,
Open-File Map Series 3-68) to one URL, a Drupal login form:
    https://floridadep.gov/user/login?destination=node/4192
The other two link `floridadep.gov/fgs` (Map Series 146, the state map)
and `doi.org/10.35256/RI123`, which redirects to a Qlik publication
browser. None of these pages carries the publication's files.

FGS publishes the same files on an anonymous IIS file server, one folder
per series, files named by series code and number:

    publicfiles.dep.state.fl.us/FGS/FGS_Publications/
        OFMS/lr/OFMS03.pdf ... OFMS68.pdf   county map scans (zero-padded)
        OFMS/OFMS58_DesotoCo.tif            occasional high-res scan
        MS/MS146.pdf, MS/MS146_StateGeologicMap/MS146*.pdf
        OFR/OFR80.pdf                       text for MS146
        RI/RI123/RI123*.pdf                 report + plates

So this module has two parts:

- `FgsCatalog`: reads those directory listings and maps a series code
  and number (parsed from `ngmdb_item.series`) to file URLs.
  `match_fgs_catalog.py` uses it to add a `seed -> file` link per record;
  `direct_file` / `arcgis_rest` then resolve those links as usual.
- `FgsResolver`: claims the login wall, the floridadep.gov landing pages
  and FGS DOIs, and raises `FgsPageUnavailable`. Without it the login
  page (shared by 67 records) and `/fgs` (which links P15.pdf and
  RI124.pdf) would fall through to `generic_html`, and any file on them
  would be attached to the wrong records.

The only GIS FGS publishes for these records is the statewide map: the
"Surficial Geology of Florida" hub item (80f5b31c966d4b0aaf57b06f2503e2f2,
"compiled ... to produce the 2001 Geologic Map of the State of Florida")
is ArcGIS layer FGS_PUBLIC/MapServer/6, with GEOLOGICUNITCODE, LITHOLOGY
and GEOLOGICHISTORY per polygon. The ingester knows it as schema family
`fgs` (detect_schema.py), and `extract_fgs_ofr80.py` adds its unit
descriptions from OFR 80. The county maps are vector PDFs whose text is
drawn as outlines (no text layer), so they are archetype C: document only.

Probed 2026-12-05 and found to hold nothing more for these 69 records:
- The "Download STATEMAP Products" page lists only OFMS 83-117, the
  STATEMAP quadrangle maps that came after the county series.
- The geodata.dep.state.fl.us search for "geology" returns 52 items. The
  one other geologic map is "STATEMAP Geology" (FGS_PUBLIC/MapServer/9):
  40 polygons compiled from the STATEMAP mapping of 1995-2018, with no
  OFMS number per polygon. None of the 69 records is in that series.
"""

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from rocktalk.resolvers.base import Resolver
from rocktalk.resolvers.http import TIMEOUT, session


PUBLICFILES = "https://publicfiles.dep.state.fl.us/FGS/FGS_Publications/"

# NGMDB series name -> FGS folder / file prefix.
SERIES_CODES = {
    "open-file map series": "OFMS",
    "map series": "MS",
    "open-file report": "OFR",
    "report of investigations": "RI",
    "bulletin": "B",
    "information circular": "IC",
    "special publication": "SP",
}

# Extra folders to search for a series besides its own.
_EXTRA_FOLDERS = {"OFMS": ("OFMS/lr/",)}

# File types worth downloading. Thumbnails (.jpg) and the like are not.
_KEEP_EXTENSIONS = (".pdf", ".tif", ".tiff", ".zip")

# Known GIS for a publication that isn't on the file server.
GIS_LAYERS = {
    ("MS", 146): (
        "https://ca.dep.state.fl.us/arcgis/rest/services/OpenData/FGS_PUBLIC/MapServer/6",
    ),
}

_SERIES_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z][A-Za-z\- ]*?)\s+(?P<num>\d+)(?:\s*/\s*(?P<sheet>\d+))?\s*$"
)
# "Geologic map of the State of Florida ... [See report at Open-File Report 80.]"
_COMPANION_RE = re.compile(
    r"\bsee report at (?P<name>[A-Za-z][A-Za-z\- ]*?)\s+(?P<num>\d+)\b", re.IGNORECASE
)


class FgsPageUnavailable(Exception):
    """An FGS landing page that carries no files for the linking record."""


@dataclass(frozen=True)
class SeriesId:
    code: str
    number: int
    sheet: int = None

    def __str__(self):
        s = f"{self.code} {self.number}"
        return f"{s}/{self.sheet:02d}" if self.sheet is not None else s


def parse_series(series):
    """'Open-File Map Series 66/01' -> SeriesId('OFMS', 66, 1); else None."""
    m = _SERIES_RE.match(series or "")
    if not m:
        return None
    code = SERIES_CODES.get(m.group("name").strip().lower())
    if code is None:
        return None
    sheet = m.group("sheet")
    return SeriesId(code, int(m.group("num")), int(sheet) if sheet else None)


def companion_series(title):
    """Series named in a 'See report at <series> N' title note, or None."""
    m = _COMPANION_RE.search(title or "")
    if not m:
        return None
    return parse_series(f"{m.group('name')} {m.group('num')}")


@dataclass(frozen=True)
class ListingEntry:
    name: str
    url: str
    is_dir: bool


class _AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.anchors = []
        self._href = None
        self._text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.anchors.append((self._href, "".join(self._text).strip()))
            self._href = None


def parse_listing(html, base_url):
    """Entries of an IIS directory listing (skips the parent link)."""
    p = _AnchorParser()
    p.feed(html)
    base_path = urlparse(base_url).path
    out = []
    for href, text in p.anchors:
        url = urljoin(base_url, href)
        path = urlparse(url).path
        # Parent and anything outside this folder.
        if not path.startswith(base_path) or path == base_path:
            continue
        is_dir = href.endswith("/")
        out.append(
            ListingEntry(
                name=text or path.rstrip("/").rsplit("/", 1)[-1], url=url, is_dir=is_dir
            )
        )
    return out


def _name_re(sid):
    # OFMS3 must match OFMS03.pdf / OFMS03_x.pdf but not OFMS30.pdf.
    return re.compile(rf"^{re.escape(sid.code)}0*{sid.number}(?!\d)", re.IGNORECASE)


def _keep(name):
    return name.lower().endswith(_KEEP_EXTENSIONS)


@dataclass
class FgsCatalog:
    """Look up FGS publication files by series, reading listings lazily.

    `fetch(url) -> html` is injectable for tests; the default uses the
    shared resolver session. Listings are cached for the life of the
    catalog.
    """

    fetch: object = None
    base_url: str = PUBLICFILES
    _cache: dict = field(default_factory=dict)

    def _fetch(self, url):
        if self.fetch is not None:
            return self.fetch(url)
        r = session().get(url, timeout=TIMEOUT)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.text

    def listing(self, folder):
        url = urljoin(self.base_url, folder)
        if url not in self._cache:
            html = self._fetch(url)
            self._cache[url] = parse_listing(html, url) if html else []
        return self._cache[url]

    def files_for(self, sid):
        """File URLs for one publication, in listing order, deduplicated.

        Searches the series folder (and `OFMS/lr/` for OFMS). Takes
        files named `<code><number>*` and, inside matching subfolders,
        files with the same prefix (MS146_StateGeologicMap/ also holds
        an unrelated ofms49_BrevardCo.tif).
        """
        name_re = _name_re(sid)
        folders = (f"{sid.code}/",) + _EXTRA_FOLDERS.get(sid.code, ())
        urls = []
        for folder in folders:
            for entry in self.listing(folder):
                if not name_re.match(entry.name):
                    continue
                if entry.is_dir:
                    sub = urlparse(entry.url).path[len(urlparse(self.base_url).path) :]
                    urls.extend(
                        e.url
                        for e in self.listing(sub)
                        if not e.is_dir and name_re.match(e.name) and _keep(e.name)
                    )
                elif _keep(entry.name):
                    urls.append(entry.url)
        return list(dict.fromkeys(urls))


@dataclass
class Match:
    ngmdb_id: int
    series: SeriesId = None
    urls: list = field(default_factory=list)
    reason: str = None  # set when urls is empty


def match_record(catalog, ngmdb_id, series, title):
    """Match one NGMDB record to its FGS files (and companion report)."""
    sid = parse_series(series)
    if sid is None:
        return Match(ngmdb_id, reason=f"unrecognised series {series!r}")
    urls = catalog.files_for(sid)
    urls += GIS_LAYERS.get((sid.code, sid.number), ())
    companion = companion_series(title)
    if companion is not None:
        urls += catalog.files_for(companion)
    urls = list(dict.fromkeys(urls))
    if not urls:
        return Match(ngmdb_id, sid, reason=f"{sid} not found under {catalog.base_url}")
    return Match(ngmdb_id, sid, urls)


# --------------------------------------------------------------------------
# Resolver for the pages NGMDB actually links
# --------------------------------------------------------------------------

_FGS_DOI_PREFIX = "/10.35256/"


def is_fgs_landing(url):
    """True for floridadep.gov pages and FGS DOIs (not direct files)."""
    u = urlparse(url)
    host = u.netloc.lower()
    if host.endswith("doi.org"):
        return u.path.startswith(_FGS_DOI_PREFIX)
    return host == "floridadep.gov" or host.endswith(".floridadep.gov")


class FgsResolver(Resolver):
    name = "fgs"

    def matches(self, url: str) -> bool:
        return is_fgs_landing(url)

    def resolve(self, url: str):
        u = urlparse(url)
        if u.path.startswith("/user/login"):
            reason = "login wall"
        elif u.netloc.lower().endswith("doi.org"):
            reason = "FGS DOI resolves to the Qlik publication browser"
        else:
            reason = "FGS landing page, not a per-publication page"
        raise FgsPageUnavailable(f"{reason}; files come from match_fgs_catalog.py")
        yield  # pragma: no cover  (makes this a generator like other resolvers)
