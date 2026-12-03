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
as GenericHtmlResolver would.

**No button.** A few recent pages say "Digital ZIP download" but render no
button (OF-23-09 Montezuma, OF-25-08 La Plata Mountains, 2026-11-21). The
file is still in the WordPress media library, which the public REST API
searches (`/wp-json/wp/v2/media?search=OF-23-09`). We take only an
attachment whose file name is exactly the page's series number
(`OF-23-09.zip`), so covers (`OF-23-09-cover-1200.webp`) never match. A page
with neither raises `CgsPublicationUnavailable` (#9 `no_files`).

**One page, one publication.** Each page is a catalog of one entry, keyed by
its slug. Every NGMDB record that links the page is checked against it: by
series number (`Open-File Report 22-07` = `OF-22-07 Geologic Map of ...`),
then by the place in the title (`... of the Georgetown Quadrangle`), which
covers NGMDB series typos (Georgetown is OF-01-05; NGMDB says OF-01-03).
A record whose series and place both disagree with the page gets an
`unmatched` catalog_match and none of the page's files: NGMDB's `41277`
(OF-96-01, Cattle Creek) links the OF-14-11 Rules Hill page, and would
otherwise ingest the Rules Hill map as its own.
"""

import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.catalog import (
    CatalogMatch,
    CatalogResolver,
    CatalogResult,
    candidates_for,
)
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import session


_TIMEOUT = (10, 60)
_MAX_BYTES = 5 * 1024 * 1024
_CGS_HOST = "coloradogeologicalsurvey.org"
_DOI_HOSTS = {"doi.org", "dx.doi.org"}
_CGS_DOI_PREFIX = "/10.58783/"
MEDIA_API = "https://coloradogeologicalsurvey.org/wp-json/wp/v2/media"

# CGS series as they lead a page title ("OF-22-13D Digital Compilation ...",
# "RS-42 Geology and ...", "MS-04 ...").
_TITLE_SERIES = re.compile(r"^\s*([A-Z]{2,3})-(\d{2,3})(?:-(\d{2}[A-Z]?))?\b")
# NGMDB series fields: "Open-File Report OF-96-01", "Open-File Report 22-07",
# "Open-File Map OF-19-02", "Resource Series RS-37".
_NGMDB_SERIES = (
    (re.compile(r"\bopen[- ]file\b.*?\b(?:OF-?)?(\d{2})-(\d{2}[A-Z]?)\b", re.I), "OF"),
    (re.compile(r"\bresource series\b.*?\b(?:RS-?)?(\d{1,3})\b", re.I), "RS"),
    (re.compile(r"\bmap series\b.*?\b(?:MS-?)?(\d{1,3})\b", re.I), "MS"),
)
# The place a map covers: "... of the Georgetown Quadrangle", "... of the
# Pikeview 7.5 Minute Quadrangle", "... of the Severy Creek Watershed",
# "... Geology of the Montrose 30' x 60' Quadrangle". The greedy lead-in
# takes the last "of" before the quadrangle.
_PLACE = re.compile(
    r"^.*\bof\s+(?:the\s+)?(.+?)\s+"
    r"(?:7\.5[- ]minute\s+|30[′'’]?\s*x\s*60[′'’]?\s+)?(?:quadrangle|watershed)\b",
    re.I,
)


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


def page_key(url: str) -> str:
    """The catalog key of a publication page: its slug, lowercased."""
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1].lower()


def title_series(title: str | None) -> str | None:
    """'OF-22-13D Digital Compilation ...' -> 'OF-22-13D'; 'RS-42 ...' -> 'RS-42'."""
    m = _TITLE_SERIES.match(title or "")
    if not m:
        return None
    prefix, a, b = m.group(1).upper(), m.group(2), m.group(3)
    return f"{prefix}-{a}-{b.upper()}" if b else f"{prefix}-{int(a)}"


def ngmdb_series(series: str | None) -> str | None:
    """NGMDB's series field in title_series() form, or None."""
    for pat, prefix in _NGMDB_SERIES:
        m = pat.search(series or "")
        if m:
            if prefix == "OF":
                return f"OF-{m.group(1)}-{m.group(2).upper()}"
            return f"{prefix}-{int(m.group(1))}"
    return None


def place(title: str | None) -> str | None:
    """'Geologic Map of the Mount Blue Sky (formerly Mount Evans) Quadrangle'
    -> 'mount blue sky'."""
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title or "")
    m = _PLACE.search(text)
    if not m:
        return None
    return " ".join(re.sub(r"[^a-z0-9]+", " ", m.group(1).lower()).split()) or None


def _title(soup):
    h1 = soup.select_one("h1.publications-content__title") or soup.find("h1")
    return h1.get_text(" ", strip=True) if h1 else None


def _buttons(soup, base_url: str):
    out = []
    for a in soup.select("a#download-publication[href]"):
        url = urljoin(base_url, a["href"].strip())
        if urlparse(url).scheme not in ("http", "https"):
            continue
        if any(u == url for u, _ in out):
            continue
        out.append((url, _extension_for(url)))
    return out


def extract_downloads(html: str, base_url: str):
    """Return [(absolute url, file_type)] for the page's download button(s).

    Raises CgsPublicationUnavailable if there is no usable button.
    """
    soup = BeautifulSoup(html, "html.parser")
    out = _buttons(soup, base_url)
    if not out:
        title = _title(soup) or base_url
        raise CgsPublicationUnavailable(
            f"no download button on CGS publication page: {title}"
        )
    return out


def media_files(series: str, items: list) -> list:
    """[(url, file_type)] of WordPress media items named exactly `series`.

    `items` is the JSON list from MEDIA_API. Only .zip and .pdf files whose
    stem is the series (case-insensitive) count; zips come first, then the
    newest upload.
    """
    found = []
    for item in items if isinstance(items, list) else []:
        url = (item or {}).get("source_url") or ""
        if not url or not _is_cgs_host(urlparse(url).netloc):
            continue
        name = urlparse(url).path.rsplit("/", 1)[-1]
        stem, _, ext = name.rpartition(".")
        if stem.upper() != series.upper() or ext.lower() not in ("zip", "pdf"):
            continue
        found.append((ext.lower() != "zip", item.get("date") or "", url, ext.lower()))
    found.sort(key=lambda t: t[1], reverse=True)  # newest upload first
    found.sort(key=lambda t: t[0])  # stable: zips before PDFs
    out = []
    for _, _, url, ext in found:
        if ext not in {e for _, e in out}:
            out.append((url, ext))
    return out


@dataclass
class Publication:
    url: str  # final URL of the page
    title: str | None
    files: list  # [(url, file_type)]

    @property
    def key(self) -> str:
        return page_key(self.url)

    @property
    def series(self) -> str | None:
        return title_series(self.title)

    @property
    def place(self) -> str | None:
        return place(self.title)


def match_seed(seed, pub: Publication) -> CatalogMatch:
    """Whether NGMDB record `seed` is the publication on `pub`'s page.

    A record is matched unless its series and its place both disagree with
    the page's (or its series disagrees and the place can't be compared).
    With nothing to compare it stays matched: the NGMDB link is the only
    evidence, and nothing contradicts it.
    """
    s_seed, s_page = ngmdb_series(seed.series), pub.series
    p_seed, p_page = place(seed.title), pub.place
    if s_seed and s_page and s_seed == s_page:
        return CatalogMatch(seed.seed_page_id, pub.key, method="series")
    if p_seed and p_page and p_seed == p_page:
        return CatalogMatch(seed.seed_page_id, pub.key, method="place")
    if s_seed and s_page:
        record = f"{s_seed} ({p_seed})" if p_seed else s_seed
        reason = (
            f"NGMDB link is to another publication: the record is {record}, "
            f"the page is {pub.title} ({pub.url})"
        )
        return CatalogMatch(seed.seed_page_id, None, reason=reason[:500])
    return CatalogMatch(seed.seed_page_id, pub.key, method="link")


def fetch_publication(url: str) -> Publication:
    """Fetch a CGS publication page (or DOI) and find its download(s).

    Raises CgsPublicationUnavailable if the page has no button and the
    media library has no file named after its series.
    """
    r = session().get(url, timeout=_TIMEOUT, stream=True, allow_redirects=True)
    r.raise_for_status()
    final = r.url
    body = r.raw.read(_MAX_BYTES, decode_content=True)
    r.close()

    if not is_publication_page(final):
        # A CGS DOI that lands somewhere other than a publication
        # page; we don't know that page's layout.
        raise CgsPublicationUnavailable(
            f"{url} redirected to non-publication page {final}"
        )

    soup = BeautifulSoup(
        body.decode(r.encoding or "utf-8", errors="replace"), "html.parser"
    )
    title = _title(soup)
    files = _buttons(soup, final)
    series = title_series(title)
    if not files and series:
        m = session().get(
            MEDIA_API, params={"search": series, "per_page": 100}, timeout=_TIMEOUT
        )
        try:
            files = media_files(series, m.json()) if m.ok else []
        except ValueError:  # not JSON
            files = []
    if not files:
        raise CgsPublicationUnavailable(
            f"no download button on CGS publication page"
            f"{' and no ' + series + ' file in its media library' if series else ''}: "
            f"{title or final}"
        )
    return Publication(final, title, files)


class ColoradoPublicationResolver(CatalogResolver):
    name = "colorado_gs"

    def matches(self, url: str) -> bool:
        return is_publication_page(url) or is_cgs_doi(url)

    def resolve_catalog(self, url: str, seeds) -> CatalogResult:
        return self.match_publication(fetch_publication(url), seeds)

    def match_publication(self, pub: Publication, seeds) -> CatalogResult:
        matches = [match_seed(seed, pub) for seed in seeds]
        if not any(m.catalog_key for m in matches):
            return CatalogResult(matches=matches, candidates=[])
        files = [(file_type, url) for url, file_type in pub.files]
        return CatalogResult(
            matches=matches, candidates=candidates_for(pub.key, files, self.name)
        )
