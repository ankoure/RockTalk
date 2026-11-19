"""Resolver for Colorado Geological Survey publication pages (issue #20).

NGMDB links CGS maps as WordPress publication pages:
    https://coloradogeologicalsurvey.org/publications/<slug>/
or as CGS DOIs (prefix 10.58783), which 302 to the same pages:
    https://doi.org/10.58783/cgs.of2208.lfhf7370

Every publication page renders one download button:
    <a id="download-publication" href="..." class="button button--download">

A sweep of all 194 geologic-map pages in the CGS sitemap (2026-11-17)
found exactly one such button on 192 of them, pointing at three
locations:
    /wp-content/uploads/<yyyy>/<mm>/OF-22-08.zip     (recent uploads)
    /wp-content/uploads/woocommerce_uploads/OF-..    (most older OFs)
    /Docs/Pubs/OF-09-02.zip                          (28 pages)
About two-thirds are zips (GeMS/ESRI packages); the rest are PDF-only.

So we follow the button instead of filtering on `wp-content/uploads`,
which would drop the `/Docs/Pubs/` files. The rest of the page links
cover images, favicons and other publications, so we don't harvest it
as GenericHtmlResolver would. Pages with no button (e.g. OF-23-09
Montezuma, which says "Digital ZIP download" but has no button) raise
`CgsPublicationUnavailable` with a reason.
"""

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import session


_TIMEOUT = (10, 60)
_MAX_BYTES = 5 * 1024 * 1024
_CGS_HOST = "coloradogeologicalsurvey.org"
_DOI_HOSTS = {"doi.org", "dx.doi.org"}
_CGS_DOI_PREFIX = "/10.58783/"


class CgsPublicationUnavailable(Exception):
    """The publication page offers no downloadable file."""


def _is_cgs_host(host: str) -> bool:
    host = host.lower().split(":")[0]
    return host == _CGS_HOST or host.endswith("." + _CGS_HOST)


def is_publication_page(url: str) -> bool:
    p = urlparse(url)
    return _is_cgs_host(p.netloc) and p.path.lower().startswith("/publications/")


def is_cgs_doi(url: str) -> bool:
    p = urlparse(url)
    return p.netloc.lower() in _DOI_HOSTS and p.path.lower().startswith(_CGS_DOI_PREFIX)


def _title(soup):
    h1 = soup.select_one("h1.publications-content__title") or soup.find("h1")
    return h1.get_text(" ", strip=True) if h1 else None


def extract_downloads(html: str, base_url: str):
    """Return [(absolute url, file_type)] for the page's download button(s).

    Raises CgsPublicationUnavailable if there is no usable button.
    """
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for a in soup.select("a#download-publication[href]"):
        url = urljoin(base_url, a["href"].strip())
        if urlparse(url).scheme not in ("http", "https"):
            continue
        if any(u == url for u, _ in out):
            continue
        out.append((url, _extension_for(url)))

    if not out:
        title = _title(soup) or base_url
        raise CgsPublicationUnavailable(f"no download button on CGS publication page: {title}")
    return out


class CgsResolver(Resolver):
    name = "colorado_gs"

    def matches(self, url: str) -> bool:
        return is_publication_page(url) or is_cgs_doi(url)

    def resolve(self, url: str):
        r = session().get(url, timeout=_TIMEOUT, stream=True, allow_redirects=True)
        r.raise_for_status()
        final = r.url
        body = r.raw.read(_MAX_BYTES, decode_content=True)
        r.close()

        if not is_publication_page(final):
            # A CGS DOI that lands somewhere other than a publication
            # page; we don't know that page's layout.
            raise CgsPublicationUnavailable(f"{url} redirected to non-publication page {final}")

        html = body.decode(r.encoding or "utf-8", errors="replace")
        for download_url, ext in extract_downloads(html, final):
            yield FileCandidate(url=download_url, file_type=ext, resolver=self.name)
