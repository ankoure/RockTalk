"""Resolver for Montana Bureau of Mines and Geology catalog pages (issue #26).

NGMDB links MBMG publications as catalog citation pages:
    https://www.mbmg.mtech.edu/mbmgcat/public/ListCitation.asp?pub_id=11323&
and one record links a DOI under MBMG's prefix (`doi.org/10.59691/...`),
which redirects to such a page.

The page lists its files as `<a class="mlnk">` links to
`FileDirector.asp?fn=<n>&`. Those links have no extension, so
`generic_html` finds nothing on these pages. Each one 302s to the real file,
e.g. `FileShare/Geology/GeoMap100k/MBMG450_Belt.zip`. We follow that
redirect here and emit the final URL. That way the stored URL, the S3 name and
`file_type` all carry the real extension (#8).

The link text gives the role. Across the 56 citation pages NGMDB links, we see:

- "Download GIS Data Bundle": GeMS-like `*.gdb` plus `Shapefile/`. Its
  `MapUnitPolys` has `MapUnit`/`MapUnitNam`/`MapUnitDes`.
- "Download ArcInfo Digital Data": `.e00` coverages plus `ge*.text` unit
  descriptions (older maps).
- "Download ArcGIS Map Package": `.mpk`. Most of these now return a soft 404.
- "Download report" / "text explanation" / "pamphlet": PDF descriptions.
- "Download map" / "plate N" / "Map (tiled)": PDF map sheets.
- "Download georeferenced tif", "KMZ", "Appendix data", "web application".
  We skip all of these.

Selection:
- vector: every live link of the best role available, in the order
  GIS Data Bundle > ArcInfo > Map Package
- documents: every live report. With no report we keep the untiled maps,
  and fall back to tiled maps if that's all there is, because MBMG sheets
  carry the unit descriptions.

"Live" means the redirect goes somewhere other than `Missing.asp`, and a HEAD
on the target returns a non-HTML 2xx/3xx. MBMG serves soft 404s: a missing
`FileShare/...mpk` returns HTTP 200 with an HTML error page. One ArcInfo link
points at the retired `ftp://sun2.mtech.edu/pub/geology/`. The same files
are on `https://mbmg.mtech.edu/FileShare/geology/`, so we rewrite it.

If a page has nothing to download (e.g. OF-469, "Superseded by MBMG 648"),
we raise `MbmgNoDownloads`, an `Unobtainable` with a #9 status and the
page's status and description in the reason:

- `no_files`: no FileDirector links at all;
- `dead_link`: links of a role we take, none of them live (OF-460's
  ArcInfo zip is a soft 404 since MBMG 632/633 superseded it);
- `webmap_only` / `raster_only`: only a web application, or only
  georeferenced TIFFs / KMZs, which we don't take.
"""

import re
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from rocktalk.resolvers.base import FileCandidate, Resolver, Unobtainable
from rocktalk.resolvers.direct_file import _extension_for


_TIMEOUT = (10, 60)
_HOSTS = ("mbmg.mtech.edu",)
_DOI_PREFIX = "/10.59691/"
_FTP_MIRROR = "ftp://sun2.mtech.edu/pub/geology/"
_HTTPS_MIRROR = "https://mbmg.mtech.edu/FileShare/geology/"

# Role names, best first within each group.
VECTOR_ROLES = ("gis_bundle", "arcinfo", "map_package")

_TILED_RE = re.compile(r"\btiled\b")
_REPORT_RE = re.compile(r"report|text|pamphlet|explanation|information|booklet")
_MAP_RE = re.compile(r"\bmap\b|\bplate|\bsheet")


class MbmgNoDownloads(Unobtainable):
    """The citation page has no file we can download."""


def classify(text):
    """Map a FileDirector link's text to a role."""
    t = " ".join((text or "").lower().split())
    if not t:
        return "other"
    if "gis data bundle" in t:
        return "gis_bundle"
    if "arcinfo" in t:
        return "arcinfo"
    if "map package" in t:
        return "map_package"
    if "tif" in t:
        return "raster"
    if "kmz" in t or "google earth" in t:
        return "kmz"
    if "web application" in t or "interactive" in t:
        return "web_app"
    if "appendix" in t or "excel" in t:
        return "data"
    if _TILED_RE.search(t):
        return "map_tiled"
    if _REPORT_RE.search(t):
        return "report"
    if _MAP_RE.search(t):
        return "map"
    return "other"


def parse_citation(html, base_url=""):
    """Return (links, info) for a ListCitation page.

    links: [(role, text, absolute FileDirector URL)] in page order, deduplicated.
    info: {"status": ..., "description": ...} from the citation table.
    """
    soup = BeautifulSoup(html, "html.parser")
    links, seen = [], set()
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"].strip())
        if "filedirector.asp" not in url.lower() or url in seen:
            continue
        seen.add(url)
        text = a.get_text(" ", strip=True)
        links.append((classify(text), text, url))

    info = {}
    for th in soup.find_all("th"):
        label = th.get_text(" ", strip=True).lower()
        key = {"document status": "status", "description": "description"}.get(label)
        td = th.find_next_sibling("td")
        if key and td:
            info[key] = " ".join(td.get_text(" ", strip=True).split())
    return links, info


def select(links):
    """Split links into (vector groups, document groups), best role first.

    Each group is a list of links for one role. For each kind, the resolver
    takes every live link in the first group that has one.
    """
    by_role = {}
    for link in links:
        by_role.setdefault(link[0], []).append(link)
    vector = [by_role[r] for r in VECTOR_ROLES if r in by_role]
    docs = [by_role[r] for r in ("report", "map", "map_tiled") if r in by_role]
    return vector, docs


def _no_download_status(links, usable_groups):
    """(#9 status, reason) for a page where no link yielded a file."""
    if not links:
        return "no_files", "no files listed for download"
    if usable_groups:
        n = sum(len(g) for g in usable_groups)
        return (
            "dead_link",
            f"none of {len(links)} FileDirector links are live ({n} checked)",
        )
    roles = {role for role, _, _ in links}
    if roles == {"web_app"}:
        return "webmap_only", "only a web application is linked"
    if roles <= {"raster", "kmz", "web_app"}:
        return "raster_only", "only georeferenced images / KMZ are linked"
    return (
        "no_files",
        f"none of {len(links)} FileDirector links is a map, report or GIS file",
    )


def make_session():
    """Session that retries MBMG's intermittent connect timeouts (about 1 in 6
    connections in Nov 2026) and 5xx responses."""
    retry = Retry(
        total=4,
        connect=4,
        read=1,
        status=2,
        backoff_factor=1.5,
        status_forcelist=(502, 503, 504),
        allowed_methods=("GET", "HEAD"),
        raise_on_status=False,
        respect_retry_after_header=True,
    )
    s = requests.Session()
    adapter = HTTPAdapter(max_retries=retry)
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    return s


def _rewrite(url):
    if url.lower().startswith(_FTP_MIRROR):
        return _HTTPS_MIRROR + url[len(_FTP_MIRROR) :]
    return url


class MbmgResolver(Resolver):
    name = "mbmg"

    def __init__(self, session=None):
        self.http = session or make_session()

    def matches(self, url: str) -> bool:
        p = urlparse(url)
        host = p.netloc.lower()
        if host in ("doi.org", "dx.doi.org"):
            return p.path.startswith(_DOI_PREFIX)
        if not any(host == h or host.endswith("." + h) for h in _HOSTS):
            return False
        return p.path.lower().endswith("/listcitation.asp") and "pub_id" in parse_qs(
            p.query
        )

    def follow(self, director_url):
        """Return the live file URL behind a FileDirector link, or None."""
        r = self.http.get(director_url, timeout=_TIMEOUT, allow_redirects=False)
        location = r.headers.get("Location")
        if r.status_code not in (301, 302, 303, 307, 308) or not location:
            return None
        target = _rewrite(urljoin(director_url, location))
        p = urlparse(target)
        if p.scheme not in ("http", "https") or p.path.lower().endswith("/missing.asp"):
            return None
        h = self.http.head(target, timeout=_TIMEOUT, allow_redirects=True)
        ctype = (h.headers.get("Content-Type") or "").lower()
        if h.status_code >= 400 or "html" in ctype:
            return None
        return h.url

    def _first_live(self, groups):
        for group in groups:
            live = [(role, u) for role, _, link in group if (u := self.follow(link))]
            if live:
                return live
        return []

    def resolve(self, url: str):
        r = self.http.get(url, timeout=_TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        links, info = parse_citation(r.text, r.url)
        vector_groups, doc_groups = select(links)

        chosen = self._first_live(vector_groups) + self._first_live(doc_groups)

        if not chosen:
            status, reason = _no_download_status(links, vector_groups + doc_groups)
            detail = "; ".join(f"{k}: {v}" for k, v in info.items() if v)
            raise MbmgNoDownloads(
                status, f"{reason} ({detail})" if detail else reason, r.url
            )

        seen = set()
        for _, file_url in chosen:
            if file_url in seen:
                continue
            seen.add(file_url)
            name = urlparse(file_url).path.rsplit("/", 1)[-1]
            ext = _extension_for(file_url) or (
                name.rsplit(".", 1)[-1].lower() if "." in name else None
            )
            yield FileCandidate(url=file_url, file_type=ext, resolver=self.name)
