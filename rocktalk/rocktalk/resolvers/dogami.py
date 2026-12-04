"""Resolver for Oregon DOGAMI publications (issue #33).

NGMDB links DOGAMI publications in three ways:

- direct archives on `pubs.oregon.gov/dogami/<series>/...zip`
  (e.g. `gms/GMS-112.zip`, `ofr/O-80-03.zip`)
- static landing pages on `pubs.oregon.gov`: `B/B108/p-B-108.htm`,
  `gms/p-GMS-120.htm`, `ofr/p-O-20-04.htm`, `gms/GMS-122/GMS-122.htm`
- SharePoint landing pages on `www.oregon.gov/dogami/pubs/Pages/...aspx`
  whose download links point back at `pubs.oregon.gov`

`pubs.oregon.gov` is an S3 bucket, so paths are case-sensitive and a
missing key returns 403 AccessDenied rather than 404. NGMDB sometimes
lowercases the series id (`gms/gms-122/gms-122.htm`), which gives a 403
even though `gms/GMS-122/GMS-122.htm` exists. Before declaring a link
dead we retry with the series id uppercased.

Landing pages list the same data several times (GeMS geodatabase, a GIS
bundle, shapefiles, a metadata-only zip, spreadsheets, a full publication
bundle, and per-table XML). We keep one vector package, preferring
geodatabase > GIS bundle > shapefiles > data bundle > publication bundle,
plus the pamphlet/report PDF that carries the unit descriptions. File
names vary between page generations (`Geodatabase.zip`,
`Geodatabase-Only.zip`, `*_NCGMP09_v10.1.gdb.zip`, `GIS_Bundle.zip`,
`Full-GIS-Data-Bundle.zip`, `*_GIS.zip`), so we rank by keywords.

URLs that stay 403/404 under every case variant, and pages with no
publication files (e.g. the SLIDO link, which now redirects to the DOGAMI
home page), raise `DogamiUnavailable` with a `dead_link:` or `no_files:`
reason for the resolver worker to log (#9).
"""

import re
from urllib.parse import unquote, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import TIMEOUT, session


_MAX_BYTES = 5 * 1024 * 1024

_PUBS_HOST = "pubs.oregon.gov"
_DEAD_STATUSES = (403, 404, 410)

# A path segment holding a series id: "gms-122", "gms-122.htm",
# "p-gms-120.htm", "o-80-03.zip". Group 2 is the series letters.
_SERIES_SEGMENT = re.compile(r"^(p-)?([A-Za-z]+)(-\d.*)$")

# Vector packages, best first. Each tier is a predicate on the
# lowercased file name.
_VECTOR_TIERS = (
    ("geodatabase", lambda n: n.endswith(".gdb.zip") or "geodatabase" in n),
    ("gis_bundle", lambda n: "gis" in n),
    ("shapefiles", lambda n: "shapefile" in n or n.endswith(".shp.zip")),
    ("data_bundle", lambda n: "data" in n),
    ("pub_bundle", lambda n: "pub" in n or "bundle" in n),
)
# Zips that duplicate a vector package or carry no geometry.
_SKIP_ZIP = ("metadata", "spreadsheet")
# PDFs that carry unit descriptions; plates and low-res copies don't.
_TEXT_PDF = ("pamphlet", "report", "text", "bulletin")
_SKIP_PDF = ("low-res", "lowres", "plate", "summary")


class DogamiUnavailable(Exception):
    """The publication has no reachable files. Message starts with a reason tag."""


def _host(url):
    return urlparse(url).netloc.lower()


def _is_dogami(url):
    p = urlparse(url)
    host = p.netloc.lower()
    if host == _PUBS_HOST:
        return p.path.lower().startswith("/dogami/")
    if host in ("oregon.gov", "www.oregon.gov"):
        return p.path.lower().startswith("/dogami/")
    return host in ("oregongeology.org", "www.oregongeology.org")


def case_variants(url):
    """`url` plus, on pubs.oregon.gov, a copy with series ids uppercased."""
    p = urlparse(url)
    if p.netloc.lower() != _PUBS_HOST:
        return [url]

    def fix(seg):
        m = _SERIES_SEGMENT.match(seg)
        if not m:
            return seg
        stem, dot, ext = m.group(3).rpartition(".")
        rest = f"{stem.upper()}.{ext.lower()}" if dot else m.group(3).upper()
        return (m.group(1) or "").lower() + m.group(2).upper() + rest

    path = "/".join(fix(s) for s in p.path.split("/"))
    fixed = urlunparse(p._replace(path=path))
    return [url] if fixed == url else [url, fixed]


def _file_name(url):
    return unquote(urlparse(url).path.rsplit("/", 1)[-1]).lower()


def harvest_links(html, base_url):
    """Absolute pubs.oregon.gov .zip/.pdf links on a landing page, in page order."""
    soup = BeautifulSoup(html, "html.parser")
    seen, out = set(), []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        url = urljoin(base_url, href)
        if _host(url) != _PUBS_HOST:
            continue  # site chrome: oregon.gov nav PDFs, etc.
        if _extension_for(url) not in ("zip", "gdb.zip", "shp.zip", "pdf"):
            continue
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def select_files(urls):
    """Pick one vector package and the description PDFs from harvested links.

    Falls back to every harvested link when nothing matches the naming
    conventions, because some files beat a silent zero.
    """
    zips = [
        u
        for u in urls
        if _extension_for(u) != "pdf" and not any(s in _file_name(u) for s in _SKIP_ZIP)
    ]
    pdfs = [u for u in urls if _extension_for(u) == "pdf"]

    chosen = []
    for _, pred in _VECTOR_TIERS:
        hit = next((u for u in zips if pred(_file_name(u))), None)
        if hit:
            chosen.append(hit)
            break
    else:
        if zips:
            chosen.append(zips[0])

    for u in pdfs:
        name = _file_name(u)
        if any(s in name for s in _TEXT_PDF) and not any(s in name for s in _SKIP_PDF):
            chosen.append(u)

    return chosen or list(urls)


class DogamiResolver(Resolver):
    name = "dogami"

    def matches(self, url: str) -> bool:
        return _is_dogami(url)

    def _first_live(self, url, method):
        """Try `url` and its case variants; return (response, url) for the first live one."""
        statuses = []
        for candidate in case_variants(url):
            if method == "head":
                r = session().head(candidate, timeout=TIMEOUT, allow_redirects=True)
            else:
                r = session().get(
                    candidate, timeout=TIMEOUT, allow_redirects=True, stream=True
                )
            if r.status_code in _DEAD_STATUSES:
                statuses.append(f"{candidate} -> HTTP {r.status_code}")
                r.close()
                continue
            r.raise_for_status()
            return r, candidate
        raise DogamiUnavailable("dead_link: " + "; ".join(statuses))

    def resolve(self, url: str):
        ext = _extension_for(url)
        if ext is not None:
            r, live = self._first_live(url, "head")
            r.close()
            yield FileCandidate(url=live, file_type=ext, resolver=self.name)
            return

        r, _ = self._first_live(url, "get")
        ctype = (r.headers.get("Content-Type") or "").lower()
        body = r.raw.read(_MAX_BYTES, decode_content=True) if "html" in ctype else b""
        r.close()

        chosen = select_files(harvest_links(body, r.url)) if body else []
        if not chosen:
            where = url if r.url == url else f"{url} (redirected to {r.url})"
            raise DogamiUnavailable(f"no_files: no publication files on {where}")

        for u in chosen:
            yield FileCandidate(url=u, file_type=_extension_for(u), resolver=self.name)
