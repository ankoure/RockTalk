"""Resolver for Kansas Geological Survey (kgs.ku.edu) links (issue #32).

NGMDB links 36 KGS records in three shapes:

1. **OFR quadrangle PDFs** (`/Publications/OFR/<yyyy>/*.pdf`): direct files.
2. **County map pages** (`/General/Geology/County/<abc>/<county>.html`,
   `/General/Geology/map118.html`): one published-map PDF next to JPG
   previews, plus links to *other* publications (OFR quadrangle sheets
   under `/Publications/OFR/GeoMaps/`, Bulletins, DASC). Those are separate
   NGMDB records, so we keep only files under the page's own directory.
3. **Bulletin reports** (`/General/Geology/<County>/index.html`): an HTML
   edition of an old county ground-water bulletin. The index sometimes
   links the full `BullNN.pdf`; the map plates sit on a separate
   `NN_plates.html` page, each as full-size and `_sm`/`sm` half-size
   PDFs. We follow the plates page and drop half-size duplicates.

Repairs for links that no longer work as written:

- `http://` is upgraded to `https://` (port 80 refuses connections).
- `.../index.html` that 404s is retried as the directory URL.
- A direct PDF that 404s is looked up on its county page by normalized
  file name (NGMDB has `M-126_Miami_2022.pdf`; the file is
  `M-126-Miami_2022.pdf`, linked from `County/klm/miami.html`).

Records with nothing to download (e.g. Bulletin 37, whose directory is now
empty) raise `KgsUnavailable` with a reason, which the worker logs.
"""

import re
from urllib.parse import urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for


_TIMEOUT = (10, 60)
_MAX_BYTES = 5 * 1024 * 1024

# Extensions we harvest from KGS pages. Images only count when the page
# has no PDF (they're previews of the same sheet).
_DOC_EXTS = {"pdf", "zip", "tif", "tiff"}
_IMAGE_EXTS = {"jpg", "jpeg", "gif"}

_PLATES_RE = re.compile(r"\bplates?\b", re.IGNORECASE)
# plate1_sm.pdf, plate1sm.pdf, franklin_plate2sm.pdf -> half-size copies
_HALF_SIZE_RE = re.compile(r"^(?P<stem>.+?)_?sm\.pdf$", re.IGNORECASE)


class KgsUnavailable(Exception):
    """The KGS link has no downloadable files."""


def _ext(url):
    ext = _extension_for(url)
    if ext:
        return ext
    path = urlparse(url).path.lower()
    for e in _IMAGE_EXTS:
        if path.endswith("." + e):
            return e
    return None


def _https(url):
    p = urlparse(url)
    if p.scheme == "http":
        p = p._replace(scheme="https")
    return urlunparse(p)


def _dir_of(url):
    p = urlparse(url)
    path = p.path if p.path.endswith("/") else p.path.rsplit("/", 1)[0] + "/"
    return urlunparse(p._replace(path=path, query="", fragment=""))


def _norm_name(url):
    name = urlparse(url).path.rsplit("/", 1)[-1].lower()
    return re.sub(r"[^a-z0-9]", "", name)


def _get(url, stream=False):
    return requests.get(url, timeout=_TIMEOUT, allow_redirects=True, stream=stream)


def _fetch_html(url):
    """Return (final_url, soup) or (final_url, None) on 404."""
    r = _get(url, stream=True)
    if r.status_code == 404:
        r.close()
        return r.url or url, None
    r.raise_for_status()
    body = r.raw.read(_MAX_BYTES, decode_content=True)
    r.close()
    return r.url or url, BeautifulSoup(body, "html.parser")


def _links(base_url, soup):
    """Yield (absolute url, anchor text) for every <a href>."""
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "?", "mailto:", "javascript:")):
            continue
        yield _https(urljoin(base_url, href)), a.get_text(" ", strip=True)


def _same_site(url):
    return urlparse(url).netloc.lower().endswith("kgs.ku.edu")


def select_files(urls):
    """Filter harvested file URLs down to what we want to download.

    Drops image previews when a PDF exists and half-size plate PDFs when
    their full-size sibling exists. Keeps the input order.
    """
    urls = list(dict.fromkeys(urls))
    has_doc = any(_ext(u) in _DOC_EXTS for u in urls)
    names = {urlparse(u).path.lower() for u in urls}

    kept = []
    for u in urls:
        ext = _ext(u)
        if ext in _IMAGE_EXTS and has_doc:
            continue
        path = urlparse(u).path.lower()
        m = _HALF_SIZE_RE.match(path)
        if m and f"{m.group('stem')}.pdf" in names:
            continue
        kept.append(u)
    return kept


def page_files(page_url, soup):
    """File links on a page that belong to this publication (same dir)."""
    prefix = _dir_of(page_url)
    out = []
    for u, _ in _links(page_url, soup):
        if not u.startswith(prefix):
            continue
        if _ext(u) in _DOC_EXTS | _IMAGE_EXTS:
            out.append(u)
    return out


def plates_pages(page_url, soup):
    """HTML links in the same dir whose anchor text mentions plates."""
    prefix = _dir_of(page_url)
    out = []
    for u, text in _links(page_url, soup):
        path = urlparse(u).path.lower()
        if not u.startswith(prefix) or not path.endswith((".html", ".htm")):
            continue
        if _PLATES_RE.search(text) or "plates" in path.rsplit("/", 1)[-1]:
            out.append(u.split("#", 1)[0])
    return list(dict.fromkeys(out))


class KgsResolver(Resolver):
    name = "kgs"

    def matches(self, url: str) -> bool:
        return urlparse(url).netloc.lower().endswith("kgs.ku.edu")

    def resolve(self, url: str):
        url = _https(url)
        if _ext(url):
            files = self._resolve_file(url)
        else:
            files = self._resolve_page(url)
        for u in files:
            yield FileCandidate(url=u, file_type=_ext(u), resolver=self.name)

    # -- direct files -------------------------------------------------

    def _resolve_file(self, url):
        r = _get(url, stream=True)
        status = r.status_code
        r.close()
        if status < 400:
            return [url]
        if status != 404:
            r.raise_for_status()

        found = self._find_moved_file(url)
        if found:
            return [found]
        raise KgsUnavailable(f"{url} returned HTTP 404 and no county page links a file of that name")

    def _find_moved_file(self, url):
        """Look for the file on sibling county pages (`<dir>/<word>.html`)."""
        want = _norm_name(url)
        stem = urlparse(url).path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        words = [w.lower() for w in re.split(r"[^A-Za-z]+", stem) if len(w) > 2]
        for word in dict.fromkeys(words):
            page = urljoin(_dir_of(url), f"{word}.html")
            try:
                final, soup = _fetch_html(page)
            except requests.RequestException:
                continue
            if soup is None:
                continue
            for u, _ in _links(final, soup):
                if _norm_name(u) == want:
                    return u
        return None

    # -- HTML pages ---------------------------------------------------

    def _resolve_page(self, url):
        final, soup = _fetch_html(url)
        if soup is None and urlparse(url).path.lower().endswith(("/index.html", "/index.htm")):
            final, soup = _fetch_html(_dir_of(url))
        if soup is None:
            raise KgsUnavailable(f"{url} returned HTTP 404")

        files = page_files(final, soup)
        for plates in plates_pages(final, soup):
            try:
                p_final, p_soup = _fetch_html(plates)
            except requests.RequestException:
                continue
            if p_soup is not None:
                files.extend(page_files(p_final, p_soup))

        chosen = select_files(files)
        if not chosen:
            title = soup.title.get_text(strip=True) if soup.title else ""
            what = "empty directory listing" if title.startswith("Index of") else "page"
            raise KgsUnavailable(f"{what} {final} links no map or report files")
        return chosen
