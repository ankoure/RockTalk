"""Resolver for USGS Publications Warehouse records (issue #14).

NGMDB links USGS publications in three ways:

- Pubs Warehouse landing pages: `pubs.usgs.gov/publication/<indexId>`
  (also the legacy `pubs.er.usgs.gov/publication/<indexId>` host)
- DOIs: `doi.org/10.3133/<indexId>`
- Series index pages: `pubs.usgs.gov/{of,sim,mf,imap,ds,...}/...`, static
  HTML pages that list the files

For each we combine two sources, because neither is complete on its own:

1. The JSON API, `pubs-services/publication/<indexId>`. Its `links[]` are
   typed; we keep the file-bearing types (Plate, Sheet, Document,
   Additional Report Piece, Companion Files, Read Me, Database, Dataset,
   Metadata). For some records (SIM 3062, OFR 2006-1276) it lists only a
   thumbnail and the index page.
2. The Index Page HTML. We keep links that point into the publication's own
   directory and look like files. Some records file their index page under
   the "Document" type (OFR 2006-1199); a Document link that is a series
   directory rather than a file counts as an Index Page.

Many index pages list only PDFs and point at a "Downloads Directory"
(`downloads/`, `contents/`: Apache listings), a data page
(`html/catalog.html`) or, for the California State Waters series, a
"Data Catalog" page under DS 781 (some OFRs link theirs only as the API's
"Dataset" link, which is scraped like an index page). When the API and the
index pages give no GIS data, `crawl()` follows those sub-pages (breadth
first, at most `MAX_SUBPAGES`, `MAX_SUBPAGE_DEPTH` deep). Files must stay
inside the publication's directory, or the data catalog's own directory.
When a directory offers the same archive as `X.zip` and `X.tar.gz`, only
the zip is kept. Still no GIS: archives a readme names are tried next to
it (`files_named_in_readmes()`).

Series paths have no indexId in them, and the API can't be searched by URL,
so `candidate_index_ids()` guesses (`of/1997/0097/` -> `ofr9797`). A guess
is accepted only if the record's Index Page link matches the URL, so a
wrong guess costs one request but can't attach another publication's files.

Data Release links (`doi.org/10.5066/...`) are handed to
`ScienceBaseResolver` after following the DOI. `scienceBaseUri` is tried
only when nothing else turned up: for legacy records it points at the
Pubs mirror item, which ScienceBase returns as 404.

When nothing turns up, the resolver says why (issue #9 statuses):

- a page that says it has been "superseded by" another USGS publication
  hands that publication back to the dispatcher (`FollowUrl`, hop
  `superseded`): DDS-38 -> DS 656;
- a record whose only Index Page is on a retired USGS host
  (`ok.water.usgs.gov/gis/geology/`, OFR 96-370 to 96-381) raises
  `Unobtainable('dead_link')`;
- anything else raises `UsgsPubsNoFiles` (status `no_files`).
"""

import logging
import re
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, FollowUrl, Resolver, Unobtainable
from rocktalk.resolvers.http import TIMEOUT, session
from rocktalk.resolvers.sciencebase import ScienceBaseResolver


log = logging.getLogger(__name__)

_API = "https://pubs.usgs.gov/pubs-services/publication/{}"
_MAX_HTML_BYTES = 5 * 1024 * 1024

_PUBS_HOSTS = {"pubs.usgs.gov", "pubs.er.usgs.gov"}
_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
_PUBS_DOI_PREFIX = "10.3133/"
_DATA_RELEASE_DOI_PREFIX = "10.5066/"

# Series directories on pubs.usgs.gov that hold static index pages.
_SERIES_DIRS = {
    "of",
    "sim",
    "mf",
    "imap",
    "i",
    "ds",
    "dds",
    "gq",
    "gp",
    "hp",
    "ha",
    "mr",
    "oc",
    "om",
    "pp",
    "bul",
    "b",
    "c",
    "cir",
    "sir",
    "wri",
    "pfs",
    "fs",
}

_PUBLICATION_RE = re.compile(r"^/publication/([^/]+)")

# API link types that carry files we want.
KEEP_LINK_TYPES = {
    "Plate",
    "Sheet",
    "Document",
    "Additional Report Piece",
    "Companion Files",
    "Read Me",
    "Database",
    "Dataset",
    "Spatial Data",
    "Metadata",
    "Appendix",
}
DATA_RELEASE_TYPE = "Data Release"
INDEX_PAGE_TYPE = "Index Page"
DATASET_TYPE = "Dataset"

# Extensions (lowercase, longest first) we treat as downloadable files.
# `.met` is FGDC metadata; the ingester reads a layer's CRS from it.
_FILE_EXTENSIONS = (
    ".tar.z",
    ".tar.gz",
    ".tgz",
    ".gdb.zip",
    ".shp.zip",
    ".zip",
    ".pdf",
    ".e00",
    ".mdb",
    ".gpkg",
    ".kmz",
    ".kml",
    ".tif",
    ".tiff",
    ".txt",
    ".xml",
    ".met",
    ".csv",
    ".xlsx",
    ".xls",
    ".dbf",
    ".gz",
    ".z",
    ".tar",
)
# Extensions that carry GIS data, as opposed to documents and metadata.
_DATA_EXTENSIONS = {
    "tar.z",
    "tar.gz",
    "tgz",
    "gdb.zip",
    "shp.zip",
    "zip",
    "e00",
    "mdb",
    "gpkg",
    "kmz",
    "kml",
    "dbf",
    "gz",
    "z",
    "tar",
}
_TAR_SUFFIXES = (".tar.z", ".tar.gz", ".tgz", ".tar")
# Split archives: `sim3480_gis1.zip.001`.
_SPLIT_RE = re.compile(r"\.(zip|7z|tar)\.\d{3}$")
# Files that never help: version notes, ArcMap project/style files,
# PostScript/EPS plot files, checksums, photo appendices, and base maps and
# rasters (bathymetry, backscatter, sidescan, zipped TIFFs, I-1420's
# *IMG.zip page images): never map units, often hundreds of MB.
_SKIP_NAMES_RE = re.compile(
    r"(version_?hist|\.mxd$|\.mxd\.zip$|\.style$|\.lyr$|\.md5$|\.e?ps(\.gz|\.z)?$"
    r"|/[^/]*(basemaps?|bathymetry|backscatter|sidescan|hillshade)[^/]*/"
    r"|/(bathymetry|backscatter)[^/]*$|_bases?\.(zip|tar|tgz)"
    r"|/[^/]*(basemap|topo_?base)[^/]*$"
    r"|\.(tiff?|img|jpe?g|jp2|sid|png)\.zip$|(img|images?|photos?|photographs?)\.zip$)",
    re.IGNORECASE,
)

# Sub-pages worth following from an index page: link text or path that
# names downloads, data or a catalog ("Downloads Directory", "Data
# Directory", html/catalog.html, html/data.html, gis_data/).
_SUBPAGE_HINT_RE = re.compile(
    r"download|catalog|\bdata\b|\bgis\b|spatial|database|director(?:y|ies)|"
    r"shape ?files?|geodatabase|arc ?info|\be00\b|\bexport\b|\bcontents\b",
    re.IGNORECASE,
)
# California State Waters maps link "Data Catalog—Offshore of ..." pages
# under DS 781, outside the publication's own directory.
_DATA_CATALOG_RE = re.compile(r"data[ _-]?catalog", re.IGNORECASE)
# Directory-listing children never worth opening.
_SKIP_DIR_RE = re.compile(
    r"^(pdfs?|images?|imgs?|thumbs?|thumbnails?|figures?|figs?|photos?|css|styles?|js|scripts?)$",
    re.IGNORECASE,
)
_LISTING_RE = re.compile(r"<title>\s*Index of /", re.IGNORECASE)
_NGMDB_FACT_PAGE_RE = re.compile(
    r"^https?://ngmdb\.usgs\.gov/Prodesc/proddesc_\d+\.htm", re.IGNORECASE
)
_SUPERSEDED_RE = re.compile(r"superseded\s+by", re.IGNORECASE)

MAX_SUBPAGES = 12
MAX_SUBPAGE_DEPTH = 2
MAX_DATA_CATALOGS = 3

# Old OFRs list their archives in a readme that the index page doesn't link
# (OF 03-367: readme.txt names of367.tar.gz). Bare archive file names only.
_README_RE = re.compile(r"(?:^|/)(?:00)?read_?me[^/]*\.txt$", re.IGNORECASE)
_NAMED_ARCHIVE_RE = re.compile(
    r"(?<![\w./-])([\w-][\w.-]*\.(?:tar\.gz|tar\.z|tgz|tar|zip|e00(?:\.gz)?|mdb))(?![\w.-])",
    re.IGNORECASE,
)
MAX_READMES = 3
MAX_README_BYTES = 256 * 1024
MAX_README_PROBES = 6


class UsgsPubsNoFiles(Unobtainable):
    """Neither the API nor the index pages listed any usable file."""

    def __init__(self, reason, evidence_url=None):
        super().__init__("no_files", reason, evidence_url)


def file_extension(url: str):
    """Return the file extension (lowercase, no dot) or None."""
    path = unquote(urlparse(url).path).lower()
    m = _SPLIT_RE.search(path)
    if m:
        return m.group(1)
    for ext in _FILE_EXTENSIONS:
        if path.endswith(ext):
            return ext.lstrip(".")
    return None


def is_data_file(url: str) -> bool:
    """A file that may hold GIS data (archive, coverage, geodatabase)."""
    return file_extension(url) in _DATA_EXTENSIONS


def _norm(url: str) -> str:
    """Normalize a URL for comparison: scheme/host/case/trailing slash/index.html."""
    p = urlparse(url.strip())
    host = p.netloc.lower().removesuffix(":443").removesuffix(":80")
    if host == "pubs.er.usgs.gov":
        host = "pubs.usgs.gov"
    path = unquote(p.path).lower()
    for idx in ("index.html", "index.htm", "default.htm", "default.html"):
        if path.endswith("/" + idx):
            path = path[: -len(idx)]
    return host + "/" + path.strip("/")


def _dir_of(url: str) -> str:
    """_norm() of the directory a page lives in (the page itself if it's a dir)."""
    return _norm(url if url.endswith("/") else url.rsplit("/", 1)[0] + "/")


def _host(url: str) -> str:
    return urlparse(url).netloc.lower().removesuffix(":443").removesuffix(":80")


def doi_of(url: str):
    """Return the DOI ('10.3133/sim3062') for a doi.org URL, else None."""
    if _host(url) not in _DOI_HOSTS:
        return None
    doi = unquote(urlparse(url).path).lstrip("/")
    return doi or None


def index_id_from_url(url: str):
    """indexId for /publication/<id> URLs and 10.3133 DOIs, else None."""
    host = _host(url)
    if host in _PUBS_HOSTS:
        m = _PUBLICATION_RE.match(unquote(urlparse(url).path))
        return m.group(1) if m else None
    doi = doi_of(url)
    if doi and doi.lower().startswith(_PUBS_DOI_PREFIX):
        return doi[len(_PUBS_DOI_PREFIX) :] or None
    return None


def is_series_page(url: str) -> bool:
    """A pubs.usgs.gov series index page (not a file inside one, which
    DirectFileResolver handles)."""
    if _host(url) not in _PUBS_HOSTS or file_extension(url):
        return False
    parts = [p for p in unquote(urlparse(url).path).split("/") if p]
    return len(parts) >= 2 and parts[0].lower() in _SERIES_DIRS


def candidate_index_ids(url: str):
    """Guess Pubs Warehouse indexIds for a series index page URL.

    Examples:
        sim/3062/             -> sim3062
        sim/2004/2847/        -> sim2847
        of/1997/0097/         -> ofr9797
        of/2006/1276/         -> ofr20061276
        of/2002/of02-370/     -> ofr20020370, ofr02370
        mf/2000/mf-2345/      -> mf2345
        imap/i-1420/nk-14/    -> i1420(NK14)
        imap/i2600/           -> i2600
        ds/123/               -> ds123
    """
    if not is_series_page(url):
        return []
    parts = [p.lower() for p in unquote(urlparse(url).path).split("/") if p]
    if parts and re.fullmatch(r"(index|default)\.html?", parts[-1]):
        parts = parts[:-1]
    if not parts:
        return []
    series, rest = parts[0], parts[1:]
    out = []

    def add(x):
        if x and x not in out:
            out.append(x)

    if series == "of":
        year = rest[0] if rest and re.fullmatch(r"\d{4}", rest[0]) else None
        tail = rest[1] if len(rest) > 1 else None
        m = re.fullmatch(r"(?:ofr?\d{2,4}-)?0*(\d+)", tail or "")
        if year and m:
            num = m.group(1)
            if int(year) < 2000:
                add(f"ofr{year[2:]}{num}")
            else:
                add(f"ofr{year}{num.zfill(4)}")
                if not re.fullmatch(r"\d{4}", tail):  # of02-370 -> ofr02370
                    add(f"ofr{year[2:]}{num}")
        return out

    if series in ("imap", "i"):
        m = re.fullmatch(r"i-?(\d+)([a-z]?)", rest[0]) if rest else None
        if m:
            base = f"i{m.group(1)}{m.group(2).upper()}"
            if len(rest) > 1:
                sheet = re.sub(r"[^a-z0-9]", "", rest[1]).upper()
                add(f"{base}({sheet})")
            add(base)
        return out

    # Remaining series: `<series>/<num>/`, `<series>/<year>/<num>/`,
    # `<series>/<year>/<series>-<num>/`. The number is the last segment.
    prefix = {"bul": "b", "c": "cir"}.get(series, series)
    m = re.fullmatch(r"(?:[a-z]+-?)?0*(\d+)([a-z]?)", rest[-1]) if rest else None
    if m:
        add(f"{prefix}{m.group(1)}{m.group(2).upper()}")
    return out


# NGMDB's series string ("Miscellaneous Field Studies Map MF-2354",
# "Open-File Report OF-98-38", "... Map I-1420(NG-14)", "... Map I-856-H")
# -> the Pubs Warehouse indexId (mf2354, ofr9838, i1420(NG14), i856H).
_SERIES_NUMBER_RE = re.compile(
    r"\b(MF|GQ|OM|OC|HA|MR|SIM|DS|DDS|PP|I|OF|OFR|SIR)[- ]?"
    r"(\d{2,4}(?:-\d{1,4})?[A-Z]?(?:-[A-Z])?(?:\([A-Z]{2}-?\d{1,2}\))?)\s*$",
    re.IGNORECASE,
)


def index_id_from_series(series):
    """Pubs Warehouse indexId named by an NGMDB series string, or None."""
    m = _SERIES_NUMBER_RE.search((series or "").strip())
    if not m:
        return None
    kind, num = m.group(1).lower(), m.group(2).upper()
    if kind in ("of", "ofr"):
        y = re.fullmatch(r"(\d{2}|\d{4})-(\d{1,4})", num)
        if not y:
            return None
        year, n = y.groups()
        return f"ofr{year}{n.zfill(4)}" if len(year) == 4 else f"ofr{year}{int(n)}"
    if kind == "sir":
        y = re.fullmatch(r"(\d{4})-(\d{1,4})", num)
        return f"sir{y.group(1)}{y.group(2).zfill(4)}" if y else None
    sheet = re.search(r"\(([A-Z]{2})-?(\d{1,2})\)$", num)
    base = re.sub(r"\(.*\)$", "", num)
    m2 = re.fullmatch(r"(\d+)(?:-?([A-Z]))?", base)
    if not m2:
        return None
    out = f"{kind}{int(m2.group(1))}{m2.group(2) or ''}"
    if sheet:
        out += f"({sheet.group(1)}{int(sheet.group(2))})"
    return out


def _title_tokens(title):
    t = (title or "").lower()
    t = re.sub(r"\[[^\]]*\]", " ", t)  # "[GIS data]", "[see map]"
    t = t.replace("°", " degrees ").replace("º", " degrees ")
    t = re.sub(r"(\d+)\s*'", r"\1 minute ", t)
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    stop = {
        "the",
        "of",
        "and",
        "a",
        "an",
        "in",
        "x",
        "by",
        "for",
        "map",
        "minute",
        "degrees",
        "degree",
    }
    return {w for w in t.split() if w not in stop}


# Words every geologic map title has; the place names are what tell two
# I-1420 sheets ("Quaternary geologic map of the Austin / Monterrey 4° x 6°
# quadrangle, United States") apart.
_GENERIC_TITLE_WORDS = {
    "quaternary",
    "geologic",
    "geology",
    "geological",
    "quadrangle",
    "quadrangles",
    "united",
    "states",
    "state",
    "digital",
    "database",
    "preliminary",
    "surficial",
    "bedrock",
    "county",
    "counties",
    "area",
    "vicinity",
    "gis",
    "data",
    "part",
    "parts",
    "sheet",
    "series",
    "structure",
    "compilation",
    "survey",
    "usgs",
    "north",
    "south",
    "east",
    "west",
    "central",
    "northern",
    "southern",
    "eastern",
    "western",
    "northernmost",
    "southernmost",
    "greater",
    "deposits",
    "units",
}


def titles_match(a, b, threshold=0.75):
    """Whether two publication titles name the same map: the shorter
    title's words are (nearly) all in the longer one, and so are its
    distinctive (non-generic) words, i.e. the place names."""
    ta, tb = _title_tokens(a), _title_tokens(b)
    if not ta or not tb:
        return False

    def covered(x, y):
        small, big = (x, y) if len(x) <= len(y) else (y, x)
        return len(small & big) / len(small) >= threshold

    def distinctive(t):
        return {w for w in t if w not in _GENERIC_TITLE_WORDS and not w.isdigit()}

    da, db = distinctive(ta), distinctive(tb)
    if da and db and not covered(da, db):
        return False
    return covered(ta, tb)


def _link_type(link):
    t = link.get("type")
    return (t.get("text") if isinstance(t, dict) else t) or ""


def _is_external_usgs(url: str) -> bool:
    """A USGS host other than Pubs and NGMDB (e.g. a science center's site)."""
    host = _host(url)
    return (
        host.endswith(".usgs.gov")
        and host not in _PUBS_HOSTS
        and host != "ngmdb.usgs.gov"
    )


def index_page_urls(record):
    """Index Page links worth scraping.

    Pubs-hosted Index Pages, file-type links (Document, Database, ...) that
    are series directories rather than files (OFR 2006-1199's index page,
    SIM 3443's `database` directory), and Index Pages on other USGS hosts
    (science-center sites, often retired). Records sometimes list the NGMDB
    fact page as their Index Page; that's our own seed, so it's dropped.
    """
    out = []
    for link in record.get("links") or []:
        url = (link.get("url") or "").strip()
        ltype = _link_type(link)
        if not url:
            continue
        if ltype == INDEX_PAGE_TYPE and (
            _host(url) in _PUBS_HOSTS or _is_external_usgs(url)
        ):
            pass
        elif ltype in KEEP_LINK_TYPES and is_series_page(url):
            pass
        else:
            continue
        if url not in out:
            out.append(url)
    return out


def data_catalog_urls(record):
    """A record's "Dataset" links to a USGS data catalog page. California
    State Waters OFRs (2015-1135, -1140, -1211) link their DS 781 catalog
    only there: their own directory is a bare listing of sheet PDFs."""
    out = []
    for link in record.get("links") or []:
        url = (link.get("url") or "").strip()
        if (
            url
            and _link_type(link) == DATASET_TYPE
            and _host(url).endswith("usgs.gov")
            and _DATA_CATALOG_RE.search(urlparse(url).path)
            and url not in out
        ):
            out.append(url)
    return out


def _file_dirs(record):
    """_loose() directories of a record's file links (its sheets, pamphlet,
    metadata). A record with no Pubs Index Page link (California State
    Waters OFRs) still owns the series directory its own files are in."""
    return {
        _loose(u.rsplit("/", 1)[0] + "/")
        for u in ((link.get("url") or "").strip() for link in record.get("links") or [])
        if u and _host(u) in _PUBS_HOSTS and file_extension(u)
    }


def _loose(url):
    """_norm() with series prefixes and zero padding dropped from each path
    segment, so `mf/2000/mf-2345` and `mf/2000/2345` compare equal."""
    host, _, path = _norm(url).partition("/")
    segs = [
        re.sub(r"^[a-z]+-(?=\d)", "", seg).lstrip("0") or "0" for seg in path.split("/")
    ]
    return host + "/" + "/".join(segs)


def drop_tar_twins(urls):
    """Drop `dir/X.tar.gz` (or .tgz/.tar.Z/.tar) when `dir/X.zip` is listed too:
    USGS ships the same files in both."""
    zips = {_norm(u)[: -len(".zip")] for u in urls if _norm(u).endswith(".zip")}
    out = []
    for u in urls:
        n = _norm(u)
        stem = next((n[: -len(s)] for s in _TAR_SUFFIXES if n.endswith(s)), None)
        if stem is not None and stem in zips:
            continue
        out.append(u)
    return out


@dataclass
class PageLinks:
    """What one HTML page offers: files in scope, sub-pages to visit
    ((url, scope) pairs), and the publication it says supersedes it."""

    files: list = field(default_factory=list)
    subpages: list = field(default_factory=list)
    superseded_by: str | None = None
    series_catalogs: int = 0  # data catalogs not opened (series-wide index)


def parse_page(page_url, html, scope=None) -> PageLinks:
    """Files and sub-pages on a page.

    `scope` is the _norm()'d directory files and sub-pages must stay in;
    it defaults to the page's own directory. Data catalog pages elsewhere
    on Pubs are the exception: they get their own directory as scope. A
    page linking more than MAX_DATA_CATALOGS data catalogs is a series-wide
    index (DS 781 lists ~30 per-block catalogs, each block its own
    publication and record): none of them is opened, and `series_catalogs`
    says how many there were.
    """
    soup = BeautifulSoup(html, "html.parser")
    page_dir = _dir_of(page_url)
    scope = scope or page_dir
    listing = bool(
        _LISTING_RE.search(html if isinstance(html, str) else html.decode("latin-1"))
    )
    out = PageLinks()
    seen_pages = set()
    subpages = []  # (url, scope, is_data_catalog)
    shp_stems = set()  # loose shapefiles in a listing: their .dbf alone is useless
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "?")):
            continue
        abs_url = urljoin(page_url, href).split("#", 1)[0]
        if urlparse(abs_url).query and not file_extension(abs_url):
            continue
        n = _norm(abs_url)
        text = a.get_text(" ", strip=True)
        in_scope = n.startswith(scope + "/")
        if n.endswith(".shp"):
            shp_stems.add(n[: -len(".shp")])
            continue
        if file_extension(abs_url):
            if (
                in_scope
                and not _SKIP_NAMES_RE.search(abs_url)
                and abs_url not in out.files
            ):
                out.files.append(abs_url)
            continue
        if n in seen_pages or n in (_norm(page_url), page_dir, scope):
            continue
        catalog = _host(abs_url) in _PUBS_HOSTS and bool(
            _DATA_CATALOG_RE.search(f"{href} {text}")
        )
        if in_scope:
            if listing:
                # An Apache listing: open child directories, except figures & co.
                follow = href.endswith("/") and not _SKIP_DIR_RE.match(
                    n.rsplit("/", 1)[-1]
                )
            else:
                follow = catalog or bool(_SUBPAGE_HINT_RE.search(f"{href} {text}"))
            sub_scope = scope
        else:
            follow, sub_scope = catalog, _dir_of(abs_url)
        if follow:
            seen_pages.add(n)
            subpages.append((abs_url, sub_scope, catalog))
    out.files = [
        f
        for f in out.files
        if not (file_extension(f) == "dbf" and _norm(f)[: -len(".dbf")] in shp_stems)
    ]
    n_catalogs = sum(1 for *_, catalog in subpages if catalog)
    if n_catalogs > MAX_DATA_CATALOGS:
        out.series_catalogs = n_catalogs
        subpages = [s for s in subpages if not s[2]]
    out.subpages = [(u, s) for u, s, _ in subpages]
    if not out.files and _SUPERSEDED_RE.search(soup.get_text(" ")):
        for a in soup.find_all("a", href=True):
            target = urljoin(page_url, a["href"].strip()).split("#", 1)[0]
            if (
                is_series_page(target)
                or (_host(target) in _PUBS_HOSTS and index_id_from_url(target))
            ) and not page_dir.startswith(_dir_of(target)):
                out.superseded_by = target
                break
    return out


@dataclass
class CrawlResult:
    files: list = field(default_factory=list)
    superseded_by: str | None = None
    series_catalogs: int = 0
    # External (non-Pubs) Index Pages that are gone: [(url, why)].
    dead: list = field(default_factory=list)
    pages: list = field(default_factory=list)  # every page fetched


class UsgsPubsResolver(Resolver):
    name = "usgs_pubs"

    def __init__(self, sciencebase=None):
        self.sciencebase = sciencebase or ScienceBaseResolver()

    def matches(self, url: str) -> bool:
        return index_id_from_url(url) is not None or is_series_page(url)

    # -- network ---------------------------------------------------------

    def fetch_record(self, index_id):
        r = session().get(
            _API.format(requests.utils.quote(index_id, safe="()")), timeout=TIMEOUT
        )
        if r.status_code == 404:
            return None
        r.raise_for_status()
        try:
            data = r.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) and data.get("indexId") else None

    def fetch_html(self, url):
        """Return (final_url, html bytes) or (url, None) if not HTML."""
        r = session().get(url, timeout=TIMEOUT, stream=True, allow_redirects=True)
        try:
            if r.status_code == 404:
                return url, None
            r.raise_for_status()
            if "html" not in (r.headers.get("Content-Type") or "").lower():
                return r.url, None
            return r.url, r.raw.read(_MAX_HTML_BYTES, decode_content=True)
        finally:
            r.close()

    def fetch_text(self, url):
        """The first MAX_README_BYTES of a text file, or None."""
        r = session().get(url, timeout=TIMEOUT, stream=True, allow_redirects=True)
        try:
            if r.status_code >= 400:
                return None
            return r.raw.read(MAX_README_BYTES, decode_content=True).decode("latin-1")
        finally:
            r.close()

    def exists(self, url):
        """Whether a file (not an HTML error page) is served at ``url``."""
        try:
            r = session().head(url, allow_redirects=True, timeout=TIMEOUT)
        except requests.RequestException:
            return False
        return (
            r.status_code == 200
            and "html" not in (r.headers.get("Content-Type") or "").lower()
        )

    def follow_doi(self, url):
        r = session().head(url, allow_redirects=True, timeout=TIMEOUT)
        if r.status_code >= 400:
            r = session().get(url, allow_redirects=True, stream=True, timeout=TIMEOUT)
            r.close()
        return r.url

    # -- parsing ---------------------------------------------------------

    def files_from_record(self, record):
        """Yield (url, kind) for kept API links. kind is 'file' or 'data_release'."""
        for link in record.get("links") or []:
            url = (link.get("url") or "").strip()
            if not url:
                continue
            ltype = _link_type(link)
            doi = doi_of(url)
            if ltype == DATA_RELEASE_TYPE or (
                doi and doi.lower().startswith(_DATA_RELEASE_DOI_PREFIX)
            ):
                yield url, "data_release"
            elif (
                ltype in KEEP_LINK_TYPES
                and file_extension(url)
                and not _SKIP_NAMES_RE.search(url)
            ):
                yield url, "file"

    def _fetch_external(self, url, result):
        """Fetch an Index Page on another USGS host; record it as dead
        instead of raising when it's gone or redirects away."""
        try:
            final_url, html = self.fetch_html(url)
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else None
            final = e.response.url if e.response is not None else url
            moved = (
                f" (redirects to {final})"
                if final and _dir_of(final) != _dir_of(url)
                else ""
            )
            result.dead.append((url, f"HTTP {code}{moved}"))
            return url, None
        except requests.RequestException as e:
            result.dead.append((url, type(e).__name__))
            return url, None
        if not _dir_of(final_url).startswith(_dir_of(url)):
            result.dead.append((url, f"redirects to {final_url}"))
            return final_url, None
        if html is None:
            result.dead.append((url, "no HTML page there (HTTP 404 or a file)"))
        return final_url, html

    def _visit(self, url, scope, result, external=False):
        """Fetch one page, add its files to `result`; return its PageLinks."""
        if external:
            final_url, html = self._fetch_external(url, result)
        else:
            final_url, html = self.fetch_html(url)
        result.pages.append(final_url)
        if not html:
            return None
        links = parse_page(final_url, html, scope)
        for f in links.files:
            if f not in result.files:
                result.files.append(f)
        return links

    def crawl(self, pages, follow_subpages=True):
        """Files on the index pages and, when those (and the API) hold no
        GIS data and `follow_subpages`, on the download / data / catalog
        sub-pages they point to."""
        result = CrawlResult()
        visited = set()
        queue = deque()
        for url in pages:
            if _norm(url) in visited:
                continue
            visited.add(_norm(url))
            links = self._visit(url, None, result, external=_is_external_usgs(url))
            if links:
                result.superseded_by = result.superseded_by or links.superseded_by
                result.series_catalogs = max(
                    result.series_catalogs, links.series_catalogs
                )
                queue.extend((sub, scope, 1) for sub, scope in links.subpages)
        if not follow_subpages or any(is_data_file(f) for f in result.files):
            return result
        fetched = 0
        while queue:
            url, scope, depth = queue.popleft()
            if _norm(url) in visited:
                continue
            if fetched >= MAX_SUBPAGES:
                log.info(
                    "usgs_pubs: sub-page cap %d reached; %d not opened",
                    MAX_SUBPAGES,
                    len(queue) + 1,
                )
                break
            visited.add(_norm(url))
            fetched += 1
            links = self._visit(url, scope, result)
            if links and depth < MAX_SUBPAGE_DEPTH:
                queue.extend(
                    (sub, sub_scope, depth + 1) for sub, sub_scope in links.subpages
                )
        return result

    # -- resolve ---------------------------------------------------------

    def _record_for(self, url):
        """Return (record or None, index page URLs to scrape). A record's
        data catalog pages are scraped too."""
        index_id = index_id_from_url(url)
        if index_id:
            record = self.fetch_record(index_id)
            pages = (
                index_page_urls(record) + data_catalog_urls(record) if record else []
            )
            return record, pages

        want = _loose(url)
        for guess in candidate_index_ids(url):
            record = self.fetch_record(guess)
            if record and (
                want in {_loose(u) for u in index_page_urls(record)}
                or want in _file_dirs(record)
            ):
                return record, [url] + data_catalog_urls(record)
        return None, [url]

    def files_named_in_readmes(self, urls):
        """Archives a readme among ``urls`` names but nothing links, that
        are there: each name is tried next to its readme, MAX_README_PROBES
        at most. OF 03-367's readme.txt names of367.tar.gz (the coverages)."""
        known = {_norm(u) for u in urls}
        out, probes = [], 0
        for readme in [u for u in urls if _README_RE.search(urlparse(u).path)][
            :MAX_READMES
        ]:
            try:
                text = self.fetch_text(readme)
            except requests.RequestException as e:
                log.info("usgs_pubs: readme %s not read: %s", readme, e)
                continue
            for name in dict.fromkeys(
                m.group(1) for m in _NAMED_ARCHIVE_RE.finditer(text or "")
            ):
                cand = urljoin(readme, name)
                if _norm(cand) in known or _SKIP_NAMES_RE.search(cand):
                    continue
                if probes >= MAX_README_PROBES:
                    return out
                probes += 1
                known.add(_norm(cand))
                if self.exists(cand):
                    log.info(
                        "usgs_pubs: %s names %s, which no page links", readme, cand
                    )
                    out.append(cand)
        return out

    def resolve(self, url: str):
        record, pages = self._record_for(url)

        found = []  # (url, kind), order preserved
        seen = set()

        def add(u, kind):
            key = _norm(u)
            if key not in seen:
                seen.add(key)
                found.append((u, kind))

        if record:
            for u, kind in self.files_from_record(record):
                add(u, kind)

        # DS 781's "Data Release" is an anchor on its own index page, not a DOI.
        has_data = any(
            is_data_file(u)
            if kind == "file"
            else bool(doi_of(u) or self.sciencebase.matches(u))
            for u, kind in found
        )
        crawl = self.crawl(pages, follow_subpages=not has_data)
        for u in crawl.files:
            add(u, "file")
        listed = [u for u, kind in found if kind == "file"]
        if not has_data and not any(is_data_file(u) for u in listed):
            for u in self.files_named_in_readmes(listed):
                add(u, "file")

        files = drop_tar_twins([u for u, kind in found if kind == "file"])
        n_files = 0
        ngmdb_hosted = []  # data releases whose DOI lands on an NGMDB fact page
        for u, kind in found:
            if kind == "file":
                if u not in files:
                    continue
                n_files += 1
                yield FileCandidate(
                    url=u, file_type=file_extension(u), resolver=self.name
                )
            else:
                n_files += yield from self._resolve_data_release(u, ngmdb_hosted)

        if n_files == 0 and record and record.get("scienceBaseUri"):
            sb = f"https://www.sciencebase.gov/catalog/item/{record['scienceBaseUri']}"
            n_files += yield from self._delegate_sciencebase(sb)

        if n_files:
            return
        if crawl.superseded_by:
            raise FollowUrl(crawl.superseded_by, "superseded")
        what = (
            f"indexId {record['indexId']}"
            if record
            else "no Pubs Warehouse record matched"
        )
        if ngmdb_hosted:
            doi, target = ngmdb_hosted[0]
            raise Unobtainable(
                "blocked",
                f"{what}: its data release {doi} is served by NGMDB ({target}), whose GeMS "
                "'GIS data' download is a form behind a Cloudflare Turnstile challenge",
                target,
            )
        if crawl.dead and len(crawl.dead) == len(pages):
            gone = "; ".join(f"{u} {why}" for u, why in crawl.dead)
            raise Unobtainable(
                "dead_link",
                f"{what}: its only Index Page is gone ({gone})",
                crawl.dead[0][0],
            )
        why = "list no files"
        if crawl.series_catalogs:
            why += (
                f"; it indexes {crawl.series_catalogs} data catalogs of a map series, "
                "each its own publication, so none was opened"
            )
        raise UsgsPubsNoFiles(
            f"{what}; API and index page ({', '.join(pages) or 'none'}) {why}"
        )

    def _resolve_data_release(self, url, ngmdb_hosted=None):
        target = url
        if doi_of(url):
            try:
                target = self.follow_doi(url)
            except Exception as e:
                log.warning("data release DOI %s did not resolve: %s", url, e)
                return 0
        if _NGMDB_FACT_PAGE_RE.search(target):
            # Since 2025 USGS GeMS data releases are hosted by NGMDB itself.
            if ngmdb_hosted is not None:
                ngmdb_hosted.append((url, target))
            return 0
        if _host(target).endswith("usgs.gov") and _DATA_CATALOG_RE.search(
            urlparse(target).path
        ):
            # California State Waters blocks published after DS 781: the DOI
            # lands on cmgds.marine.usgs.gov/data/csmp/<Block>/data_catalog_<Block>.html.
            return (yield from self._resolve_data_catalog(target))
        if not self.sciencebase.matches(target):
            log.info(
                "data release %s -> %s is not a ScienceBase item; skipped", url, target
            )
            return 0
        return (yield from self._delegate_sciencebase(target))

    def _resolve_data_catalog(self, url):
        """Files on a USGS data catalog page, within its own directory."""
        try:
            final_url, html = self.fetch_html(url)
        except requests.RequestException as e:
            log.warning("data catalog %s failed: %s", url, e)
            return 0
        if not html:
            return 0
        files = drop_tar_twins(parse_page(final_url, html).files)
        for f in files:
            yield FileCandidate(url=f, file_type=file_extension(f), resolver=self.name)
        return len(files)

    def _delegate_sciencebase(self, url):
        n = 0
        try:
            for c in self.sciencebase.resolve(url):
                n += 1
                yield c
        except Exception as e:
            log.warning("sciencebase %s failed: %s", url, e)
        return n
