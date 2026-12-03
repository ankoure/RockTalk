"""Resolvers for Vermont Geological Survey pages (issue #30).

VGS files (`anrmaps.vermont.gov/websites/geology/*.zip`,
`anrweb.vt.gov/PubDocs/DEC/GEO/...pdf`, `dec.vermont.gov/sites/dec/files/
geo/...pdf`) end in an extension, so `direct_file` handles them. This
module covers the VGS pages without one.

`VermontCatalogResolver` handles the two shared catalog pages:

- The Open File Report list. NGMDB links it under two paths that serve
  the same page:
      dec.vermont.gov/geological-survey/publications-gis/open-file-reports
      dec.vermont.gov/geological-survey/publication-gis/ofr
  17 records link only this page. Each entry starts with a bold series
  number (`<strong>VG2025-1</strong>`), then a citation that includes the
  title, then links to the report, plates and GIS data. Newer entries are
  one `<p>` each; some continue in the next `<p>` (the VG2024-1 plates),
  and older ones share a `<p>` separated by `<br>`. We split on the
  series `<strong>` in document order, so all three layouts work.
  Series labels are not unique on the page (VG98-335A is used twice),
  so matching goes by title, not series.
- The `anrmaps.vermont.gov/websites/geology/` IIS directory listing of
  GIS zips. Two records (Calais, Cabot) link it next to their PDFs.

Matching:
- OFR entries match on the normalised citation title ("7 1/2" and "7.5"
  treated the same, punctuation and a trailing "Vermont" dropped).
- Index zips match on the place name in the file name (`CabotQuadrangle
  Surficial.zip` -> "cabot"). Bedrock/rock zips are skipped unless the
  title says bedrock. If more than one place matches, we return nothing.
- The OFR entries whose GIS link is an ArcGIS Hub document (VG2022-1..5)
  get their zip from the index instead.

`VermontResolver` handles the other dec.vermont.gov pages
(`groundwater/town-gw/<town>`). They are per-publication, so we harvest
the PDFs and zips in the page body only, leaving out site navigation and
footer links.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.catalog import CatalogMatch, CatalogResolver, CatalogResult
from rocktalk.resolvers.direct_file import _extension_for, file_type_for
from rocktalk.resolvers.http import TIMEOUT, session
from rocktalk.settings import USER_AGENT


CATALOG = "vermont_vgs"
OFR_URLS = (
    "https://dec.vermont.gov/geological-survey/publications-gis/open-file-reports",
    "https://dec.vermont.gov/geological-survey/publication-gis/ofr",
)
INDEX_URL = "https://anrmaps.vermont.gov/websites/geology/"

_HOSTS = ("dec.vermont.gov", "anrmaps.vermont.gov", "anrweb.vt.gov")
_TIMEOUT = (10, 60)
_OFR_PATHS = (
    "/geological-survey/publications-gis/open-file-reports",
    "/geological-survey/publication-gis/ofr",
)
_INDEX_PATH = "/websites/geology"

_SERIES_RE = re.compile(r"^\s*(VG\s?\d{2,4}[-_]\d+[A-Z]?)\b", re.IGNORECASE)
_FILE_EXT_RE = re.compile(r"\.(pdf|zip)$", re.IGNORECASE)


def _host(url):
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def is_ofr_url(url):
    p = urlparse(url)
    return _host(url) == "dec.vermont.gov" and p.path.rstrip("/").lower() in _OFR_PATHS


def is_index_url(url):
    p = urlparse(url)
    return (
        _host(url) == "anrmaps.vermont.gov"
        and p.path.rstrip("/").lower() == _INDEX_PATH
    )


def is_shared_catalog(url):
    return is_ofr_url(url) or is_index_url(url)


# --- Open File Report list -------------------------------------------------


@dataclass
class CatalogEntry:
    series: str
    citation: str
    title: str
    # (anchor text, absolute url), in page order, deduplicated by url.
    files: list = field(default_factory=list)
    # Non-file links in the entry (ArcGIS Hub documents, web maps).
    other_links: list = field(default_factory=list)
    # catalog_key: the series, plus "#n" when the page reuses the label.
    key: str = ""


def _clean(text):
    text = unicodedata.normalize("NFKC", text).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _title_from_citation(citation):
    """Pull the publication title out of a VGS citation.

    "Wright, S.F., 2025, Surficial Geologic Map ... Vermont: Vermont
    Geological Survey Open File Report VG2025-1, ..." -> the part between
    the year and the publisher. Entries without an author/year prefix
    (VG2024-1) start with the title.
    """
    # Cut at the publisher first: continuation paragraphs (VG2024-1's
    # plates) carry their own "Author, 2024, Title" citations.
    head = re.split(
        r":\s*(?:Vermont Geological Survey|VGS|VT Geological Survey)\b", citation
    )[0]
    m = re.search(r"\b(?:19|20)\d{2}[a-z]?,\s*(.+)", head)
    return (m.group(1) if m else head).strip(" .,:")


def _assign_keys(entries):
    """Key each entry by its series, numbering labels the page reuses."""
    counts = {}
    for e in entries:
        counts[e.series] = counts.get(e.series, 0) + 1
    seen = {}
    for e in entries:
        if counts[e.series] == 1:
            e.key = e.series
        else:
            seen[e.series] = seen.get(e.series, 0) + 1
            e.key = f"{e.series}#{seen[e.series]}"
    return entries


def parse_ofr_catalog(html, base_url=OFR_URLS[0]):
    soup = BeautifulSoup(html, "html.parser")
    bodies = soup.find_all("div", class_="field--name-body") or [
        soup.find("main") or soup
    ]
    entries = []
    current = None
    texts = []

    def finish():
        if current is not None:
            current.citation = _clean("".join(texts))
            current.title = _title_from_citation(current.citation)
            entries.append(current)

    for node in (n for body in bodies for n in body.descendants):
        if isinstance(node, Tag) and node.name in ("strong", "b"):
            m = _SERIES_RE.match(node.get_text())
            if m:
                finish()
                series = re.sub(r"\s", "", m.group(1)).upper().replace("_", "-")
                current = CatalogEntry(series=series, citation="", title="")
                texts = []
                continue
        if current is None:
            continue
        if isinstance(node, Tag) and node.name in ("h1", "h2", "h3", "h4"):
            # Year headings separate entries; nothing after one belongs
            # to the previous entry.
            finish()
            current = None
            continue
        if isinstance(node, Tag) and node.name == "a" and node.get("href"):
            url = urljoin(base_url, node["href"].strip())
            anchor = _clean(node.get_text(" "))
            target = (
                current.files
                if _FILE_EXT_RE.search(urlparse(url).path)
                else current.other_links
            )
            if url not in {u for _, u in target}:
                target.append((anchor, url))
        elif isinstance(node, NavigableString):
            parent = node.parent
            # Skip the series label's own text.
            if (
                parent is not None
                and parent.name in ("strong", "b")
                and _SERIES_RE.match(parent.get_text())
            ):
                continue
            texts.append(str(node))
    finish()
    return _assign_keys(entries)


def normalize_title(title):
    t = _clean(title).lower()
    t = t.replace("7 1/2", "7.5").replace("7½", "7.5")
    t = re.sub(r"[^a-z0-9.]+", " ", t)
    t = re.sub(r"\.(?!\d)", " ", t)
    t = re.sub(r"\bvermont\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def match_ofr(title, entries):
    """The entry whose citation title equals `title` (normalised), or None."""
    key = normalize_title(title or "")
    hits = [e for e in entries if normalize_title(e.title) == key]
    return hits[0] if len(hits) == 1 else None


# --- anrmaps directory index -----------------------------------------------


def parse_directory_index(html, base_url=INDEX_URL):
    """Zip URLs from the anrmaps IIS directory listing."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"])
        if urlparse(url).path.lower().endswith(".zip") and url not in out:
            out.append(url)
    return out


# Words that describe the product, not the place, in index file names.
_ZIP_NOISE = re.compile(
    r"^vt_\d{4}_|quadrangle|quad|town|area|surficial|surf|hydrogeo|geology|map|rock|bedrock|_|\d",
)


def _zip_name(zip_url):
    return urlparse(zip_url).path.rsplit("/", 1)[-1]


def _place_key(zip_url):
    stem = _zip_name(zip_url).rsplit(".", 1)[0].lower()
    return _ZIP_NOISE.sub("", stem)


def match_index_zip(title, zip_urls):
    """The index zip for the place named in `title`, or None if not exactly one."""
    compact = re.sub(r"[^a-z]", "", (title or "").lower())
    want_bedrock = "bedrock" in compact
    hits = []
    for url in zip_urls:
        is_rock = "rock" in _zip_name(url).lower()
        if is_rock != want_bedrock:
            continue
        key = _place_key(url)
        if len(key) >= 4 and key in compact:
            hits.append((len(key), url))
    if not hits:
        return None
    hits.sort(reverse=True)
    best_len = hits[0][0]
    best = [u for n, u in hits if n == best_len]
    # A longer place name that contains a shorter one ("newportcenter"
    # vs "newport") wins; two different places of the same length don't.
    return best[0] if len(best) == 1 else None


# --- per-record match --------------------------------------------------------


def files_for_record(title, linked_url, entries, zip_urls):
    """(catalog_key, [(anchor, url), ...], method) for one record that links
    a VGS catalog page, or (None, [], reason) when nothing matched.

    The key is the OFR entry's key, or "index:<zip name>" for the anrmaps
    listing. For OFR entries whose GIS link is an ArcGIS Hub document
    (VG2022-1..5) the zip is only in the anrmaps index, so we add it from
    there.
    """
    if is_index_url(linked_url):
        z = match_index_zip(title, zip_urls)
        if z is None:
            return None, [], f"no single anrmaps index zip names the place in {title!r}"
        return f"index:{_zip_name(z)}", [("GIS data", z)], "index_place_name"
    if not is_ofr_url(linked_url):
        return None, [], f"not a VGS catalog page: {linked_url}"
    e = match_ofr(title, entries)
    if e is None:
        return None, [], f"no Open File Report entry has the title {title!r}"
    files = list(e.files)
    if not any(urlparse(u).path.lower().endswith(".zip") for _, u in files):
        z = match_index_zip(title, zip_urls)
        if z:
            files.append(("GIS data (anrmaps index)", z))
    return e.key, files, "ofr_title"


def _fetch(url):
    r = session().get(url, timeout=TIMEOUT)
    r.raise_for_status()
    return r.text


class VermontCatalogResolver(CatalogResolver):
    """Matches records linking the OFR list or the anrmaps index to their files."""

    name = CATALOG

    def __init__(self, fetch=_fetch):
        self._fetch = fetch
        self._entries = None
        self._zips = None

    def matches(self, url: str) -> bool:
        return is_shared_catalog(url)

    def entries(self):
        if self._entries is None:
            self._entries = parse_ofr_catalog(self._fetch(OFR_URLS[0]))
        return self._entries

    def zips(self):
        if self._zips is None:
            self._zips = parse_directory_index(self._fetch(INDEX_URL))
        return self._zips

    def resolve_catalog(self, url, seeds) -> CatalogResult:
        # Both pages are needed for an OFR match (Hub-only GIS entries take
        # their zip from the index), only the index for an index match.
        entries = self.entries() if is_ofr_url(url) else []
        zips = self.zips()
        matches, candidates, seen = [], [], set()
        for seed in seeds:
            key, files, why = files_for_record(seed.title, url, entries, zips)
            if key is None:
                matches.append(CatalogMatch(seed.seed_page_id, None, reason=why))
                continue
            matches.append(CatalogMatch(seed.seed_page_id, key, method=why))
            for _anchor, file_url in files:
                if file_url not in seen:
                    seen.add(file_url)
                    candidates.append(
                        FileCandidate(
                            url=file_url,
                            file_type=file_type_for(file_url),
                            resolver=CATALOG,
                            catalog_key=key,
                        )
                    )
        return CatalogResult(matches=matches, candidates=candidates)


# --- per-publication pages -------------------------------------------------


def harvest_body_files(html, base_url):
    """(url, ext) for each file linked from the page body, in order."""
    soup = BeautifulSoup(html, "html.parser")
    # Drupal layout-builder pages split the body over several blocks.
    bodies = soup.find_all("div", class_="field--name-body") or [
        soup.find("main") or soup
    ]
    seen = []
    for a in (a for body in bodies for a in body.find_all("a", href=True)):
        url = urljoin(base_url, a["href"].strip())
        ext = _extension_for(url)
        if ext and url not in {u for u, _ in seen}:
            seen.append((url, ext))
    return seen


class VermontResolver(Resolver):
    name = "vermont"

    def matches(self, url):
        p = urlparse(url)
        return (
            p.scheme in ("http", "https")
            and _host(url) in _HOSTS
            and _extension_for(url) is None
            and not is_shared_catalog(url)
        )

    def resolve(self, url):
        r = requests.get(url, timeout=_TIMEOUT, headers={"User-Agent": USER_AGENT})
        r.raise_for_status()
        for file_url, ext in harvest_body_files(r.text, r.url):
            yield FileCandidate(url=file_url, file_type=ext, resolver=self.name)
