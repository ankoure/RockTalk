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
   directory and look like files.

Series paths have no indexId in them, and the API can't be searched by URL,
so `candidate_index_ids()` guesses (`of/1997/0097/` -> `ofr9797`). A guess
is accepted only if the record's Index Page link matches the URL, so a
wrong guess costs one request but can't attach another publication's files.

Data Release links (`doi.org/10.5066/...`) are handed to
`ScienceBaseResolver` after following the DOI. `scienceBaseUri` is tried
only when nothing else turned up: for legacy records it points at the
Pubs mirror item, which ScienceBase returns as 404.

Records with no files at all raise `UsgsPubsNoFiles` with a reason.
"""

import logging
import re
from urllib.parse import unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.sciencebase import ScienceBaseResolver


log = logging.getLogger(__name__)

_API = "https://pubs.usgs.gov/pubs-services/publication/{}"
_TIMEOUT = (10, 60)
_MAX_HTML_BYTES = 5 * 1024 * 1024

_PUBS_HOSTS = {"pubs.usgs.gov", "pubs.er.usgs.gov"}
_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
_PUBS_DOI_PREFIX = "10.3133/"
_DATA_RELEASE_DOI_PREFIX = "10.5066/"

# Series directories on pubs.usgs.gov that hold static index pages.
_SERIES_DIRS = {
    "of", "sim", "mf", "imap", "i", "ds", "gq", "gp", "hp", "ha", "mr",
    "oc", "om", "pp", "bul", "b", "c", "cir", "sir", "wri", "pfs", "fs",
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

# Extensions (lowercase, longest first) we treat as downloadable files.
_FILE_EXTENSIONS = (
    ".tar.z", ".tar.gz", ".tgz", ".gdb.zip", ".shp.zip",
    ".zip", ".pdf", ".e00", ".mdb", ".gpkg", ".kmz", ".kml",
    ".tif", ".tiff", ".txt", ".xml", ".csv", ".xlsx", ".xls",
    ".dbf", ".gz", ".z", ".tar",
)
# Split archives: `sim3480_gis1.zip.001`.
_SPLIT_RE = re.compile(r"\.(zip|7z|tar)\.\d{3}$")
# Files that never help: version notes, ArcMap project/style files,
# PostScript/EPS plot files.
_SKIP_NAMES_RE = re.compile(
    r"(version_?hist|\.mxd$|\.style$|\.lyr$|\.e?ps(\.gz|\.z)?$)", re.IGNORECASE
)


class UsgsPubsNoFiles(Exception):
    """Neither the API nor the index page listed any usable file."""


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
        return doi[len(_PUBS_DOI_PREFIX):] or None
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


def _link_type(link):
    t = link.get("type")
    return (t.get("text") if isinstance(t, dict) else t) or ""


def index_page_urls(record):
    """pubs.usgs.gov Index Page links. Records sometimes list the NGMDB fact
    page as their Index Page; that's our own seed, so it's dropped."""
    return [
        l["url"] for l in record.get("links") or []
        if _link_type(l) == "Index Page" and l.get("url") and _host(l["url"]) in _PUBS_HOSTS
    ]


def _loose(url):
    """_norm() with series prefixes and zero padding dropped from each path
    segment, so `mf/2000/mf-2345` and `mf/2000/2345` compare equal."""
    host, _, path = _norm(url).partition("/")
    segs = [re.sub(r"^[a-z]+-(?=\d)", "", seg).lstrip("0") or "0" for seg in path.split("/")]
    return host + "/" + "/".join(segs)


class UsgsPubsResolver(Resolver):
    name = "usgs_pubs"

    def __init__(self, sciencebase=None):
        self.sciencebase = sciencebase or ScienceBaseResolver()

    def matches(self, url: str) -> bool:
        return index_id_from_url(url) is not None or is_series_page(url)

    # -- network ---------------------------------------------------------

    def fetch_record(self, index_id):
        r = requests.get(_API.format(requests.utils.quote(index_id, safe="()")), timeout=_TIMEOUT)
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
        r = requests.get(url, timeout=_TIMEOUT, stream=True, allow_redirects=True)
        try:
            if r.status_code == 404:
                return url, None
            r.raise_for_status()
            if "html" not in (r.headers.get("Content-Type") or "").lower():
                return r.url, None
            return r.url, r.raw.read(_MAX_HTML_BYTES, decode_content=True)
        finally:
            r.close()

    def follow_doi(self, url):
        r = requests.head(url, allow_redirects=True, timeout=_TIMEOUT)
        if r.status_code >= 400:
            r = requests.get(url, allow_redirects=True, stream=True, timeout=_TIMEOUT)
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
            if ltype == DATA_RELEASE_TYPE or (doi and doi.lower().startswith(_DATA_RELEASE_DOI_PREFIX)):
                yield url, "data_release"
            elif ltype in KEEP_LINK_TYPES and file_extension(url) and not _SKIP_NAMES_RE.search(url):
                yield url, "file"

    @staticmethod
    def files_from_html(page_url, html):
        """File links on an index page that stay inside its directory."""
        soup = BeautifulSoup(html, "html.parser")
        base = _norm(page_url if page_url.endswith("/") else page_url.rsplit("/", 1)[0] + "/")
        out = []
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            abs_url = urljoin(page_url, href).split("#", 1)[0]
            if not _norm(abs_url).startswith(base + "/"):
                continue
            if not file_extension(abs_url) or _SKIP_NAMES_RE.search(abs_url):
                continue
            if abs_url not in out:
                out.append(abs_url)
        return out

    # -- resolve ---------------------------------------------------------

    def _record_for(self, url):
        """Return (record or None, index page URLs to scrape)."""
        index_id = index_id_from_url(url)
        if index_id:
            record = self.fetch_record(index_id)
            pages = index_page_urls(record) if record else []
            return record, pages

        want = _loose(url)
        for guess in candidate_index_ids(url):
            record = self.fetch_record(guess)
            if record and want in {_loose(u) for u in index_page_urls(record)}:
                return record, [url]
        return None, [url]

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

        for page in pages:
            final_url, html = self.fetch_html(page)
            if html:
                for u in self.files_from_html(final_url, html):
                    add(u, "file")

        n_files = 0
        for u, kind in found:
            if kind == "file":
                n_files += 1
                yield FileCandidate(url=u, file_type=file_extension(u), resolver=self.name)
            else:
                n_files += yield from self._resolve_data_release(u)

        if n_files == 0 and record and record.get("scienceBaseUri"):
            sb = f"https://www.sciencebase.gov/catalog/item/{record['scienceBaseUri']}"
            n_files += yield from self._delegate_sciencebase(sb)

        if n_files == 0:
            what = f"indexId {record['indexId']}" if record else "no Pubs Warehouse record matched"
            raise UsgsPubsNoFiles(
                f"{what}; API and index page ({', '.join(pages) or 'none'}) list no files"
            )

    def _resolve_data_release(self, url):
        target = url
        if doi_of(url):
            try:
                target = self.follow_doi(url)
            except Exception as e:
                log.warning("data release DOI %s did not resolve: %s", url, e)
                return 0
        if not self.sciencebase.matches(target):
            log.info("data release %s -> %s is not a ScienceBase item; skipped", url, target)
            return 0
        return (yield from self._delegate_sciencebase(target))

    def _delegate_sciencebase(self, url):
        n = 0
        try:
            for c in self.sciencebase.resolve(url):
                n += 1
                yield c
        except Exception as e:
            log.warning("sciencebase %s failed: %s", url, e)
        return n
