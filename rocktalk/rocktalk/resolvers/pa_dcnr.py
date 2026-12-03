"""Resolver for Pennsylvania Geological Survey publication pages (issue #42).

NGMDB links PA publications as detail pages on the DCNR publications app:
    https://{gis,maps}.dcnr.pa.gov/publications/Default.aspx?id=<n>

Each page is static ASP.NET HTML with one "Download Publication" button,
`<a id="dload_url">`, pointing at the DCNR Laserfiche WebLink library:
    https://elibrary.dcnr.pa.gov/GetDocument?docId=<n>&DocName=<name>

That URL is not the file either. It returns a "preparing ... for
download" page whose iframe streams the document:
    PDFProvider.ashx?action=PDFStream&docID=<n>&...&nativeExt=zip&...

The stream answers a plain GET with `Content-Type: application/zip` (or
the native type) and `Content-Disposition: attachment; filename=...`, so
that URL is what we emit. `nativeExt` gives the file_type. Recent "Map"
series items are zips with a PDF plate and a file geodatabase; older
atlases are zipped PDFs.

generic_html found nothing on these pages because both hops are
extensionless.
"""

import re
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.http import TIMEOUT, session


_PUB_HOSTS = {"gis.dcnr.pa.gov", "maps.dcnr.pa.gov"}
_PUB_PATH_RE = re.compile(r"^/publications/Default\.aspx$", re.IGNORECASE)
_LIBRARY_HOST = "elibrary.dcnr.pa.gov"
_STREAM_RE = re.compile(r"PDFProvider\.ashx\?[^\"'<>\s]+", re.IGNORECASE)


class PaDcnrFileUnavailable(Exception):
    """The page has no download button, or the library page no stream."""


def publication_id(url: str):
    p = urlparse(url)
    if p.netloc.lower() not in _PUB_HOSTS or not _PUB_PATH_RE.match(p.path):
        return None
    for key, values in parse_qs(p.query).items():
        if key.lower() == "id" and values and values[0].isdigit():
            return int(values[0])
    return None


def download_link(html: str, base_url: str):
    """The Laserfiche GetDocument URL behind the page's download button."""
    soup = BeautifulSoup(html, "html.parser")
    a = soup.find("a", id="dload_url", href=True)
    if a is None:
        return None
    url = urljoin(base_url, a["href"].strip())
    # The library 301s http to https; skip the hop.
    p = urlparse(url)
    if p.scheme == "http" and p.netloc.lower() == _LIBRARY_HOST:
        url = p._replace(scheme="https").geturl()
    return url


def stream_link(html: str, base_url: str):
    """The PDFProvider.ashx URL in a GetDocument page's iframe."""
    soup = BeautifulSoup(html, "html.parser")
    for frame in soup.find_all("iframe", src=True):
        if _STREAM_RE.search(frame["src"]):
            return urljoin(base_url, frame["src"].strip())
    # The iframe sits in the page as markup, but don't depend on the parser
    # keeping it intact.
    m = _STREAM_RE.search(html)
    if m:
        return urljoin(base_url, m.group(0).replace("&amp;", "&"))
    return None


def stream_file_type(url: str):
    for key, values in parse_qs(urlparse(url).query).items():
        if key.lower() == "nativeext" and values and values[0].strip():
            return values[0].strip().lower()
    return None


class PaDcnrResolver(Resolver):
    name = "pa_dcnr"

    def matches(self, url: str) -> bool:
        return publication_id(url) is not None

    def resolve(self, url: str):
        s = session()
        r = s.get(url, timeout=TIMEOUT)
        r.raise_for_status()
        document = download_link(r.text, r.url)
        if document is None:
            raise PaDcnrFileUnavailable(f"no 'dload_url' download button on {r.url}")

        r = s.get(document, timeout=TIMEOUT)
        r.raise_for_status()
        stream = stream_link(r.text, r.url)
        if stream is None:
            raise PaDcnrFileUnavailable(f"no PDFProvider.ashx stream on {r.url}")
        yield FileCandidate(
            url=stream, file_type=stream_file_type(stream), resolver=self.name
        )
