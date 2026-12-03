"""Indiana DNR aquifer-systems maps: county catalog extractor (issue #21).

NGMDB lists 90 Indiana DNR records, all titled "Unconsolidated aquifer
systems of <County> County, Indiana". The links are unusable as they stand:

- 47 point to per-county pages
  (`.../aquifer-systems-mapping-148000/wabash-county/`), which return 404;
- 43 point to the generic catalog page
  (`.../aquifer-systems-mapping-148000/`), which lists files for all 92
  counties. `generic_html` would attach all ~555 files to every record.

The catalog page has one `<div class="county_<slug> county-intro-content">`
per county. Each div holds a "Bedrock ..." and an "Unconsolidated Aquifer
Systems of X County, Indiana" heading, and each heading is followed by a
`<ul>` with:

    PDF Format       *_UNC_AQSYS_map.pdf   (or <county>_unconsolidated.pdf)
    Image            *.png / *.gif          (skipped: same map as the PDF)
    Shape Files      *_AQSYS_shapefiles.zip (one zip per county, both kinds)
    Additional Text  *_UNC_AQSYS_text.pdf   (unit descriptions)

After the lists come extra PDFs (high-capacity wells table, karst text).
We skip those because they aren't part of the map publication.

`IndianaDnrCatalogResolver` is a CatalogResolver (see catalog.py) for
every link into the catalog tree, including the 404 per-county pages, so
`generic_html` never runs on it. It fetches the catalog page once per
run, takes each linking record's county from its title (or the link
slug), and emits only that county's files, tagged with
`catalog_key = "<county>:<kind>"`.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate
from rocktalk.resolvers.catalog import CatalogMatch, CatalogResolver, CatalogResult
from rocktalk.resolvers.direct_file import _extension_for


CATALOG = "indiana_dnr_aqsys"
CATALOG_URL = (
    "https://www.in.gov/dnr/water/ground-water-wells/"
    "assessment-maps-and-publications/aquifer-systems-mapping-148000/"
)
_PATH_RE = re.compile(
    r"/dnr/water/ground-water-wells/assessment-maps-and-publications/"
    r"aquifer-systems-mapping-\d+/?(?P<slug>[^/]+)?/?$",
    re.IGNORECASE,
)
_TITLE_RE = re.compile(
    r"\b(?P<kind>unconsolidated|bedrock)\s+aquifer\s+systems?\s+of\s+"
    r"(?P<county>.+?)\s+county\b",
    re.IGNORECASE,
)
_TIMEOUT = (10, 60)

# Anchor text in the per-kind <ul> -> role we record.
_ROLES = {
    "pdf format": "map_pdf",
    "shape files": "shapefiles",
    "additional text": "text_pdf",
}


def county_key(name):
    """Normalise a county name for matching.

    "St. Joseph", "St_Joseph", "st-joseph-county" -> "stjoseph";
    "LaGrange" / "lagrange" -> "lagrange".
    """
    if not name:
        return None
    s = name.lower().replace("\xa0", " ")
    s = re.sub(r"\bcounty\b", "", s)
    s = re.sub(r"\bsaint\b", "st", s)
    s = re.sub(r"[^a-z]", "", s)
    return s or None


def county_from_title(title):
    """Return (kind, county key) from an NGMDB title, or (None, None)."""
    m = _TITLE_RE.search((title or "").replace("\xa0", " "))
    if not m:
        return None, None
    return m.group("kind").lower(), county_key(m.group("county"))


def county_from_url(url):
    """County key from a per-county URL slug (`.../wabash-county/`), else None."""
    m = _PATH_RE.search(urlparse(url).path)
    if not m or not m.group("slug"):
        return None
    return county_key(m.group("slug"))


def is_catalog_url(url):
    p = urlparse(url)
    return p.netloc.lower().endswith("in.gov") and _PATH_RE.search(p.path) is not None


def _canonical(url):
    # Drop `?language_id=1`: the dA/<hash>/<name> path alone serves the file,
    # and FileReference.url should be stable across page edits. Legacy
    # `http://www.in.gov/dnr/static/...` zips just 302 to https.
    p = urlparse(url)
    scheme = "https" if p.netloc.lower().endswith("in.gov") else p.scheme
    return urlunparse(p._replace(scheme=scheme, query="", fragment=""))


@dataclass
class CountyEntry:
    key: str
    name: str
    # kind -> role -> url
    files: dict = field(default_factory=dict)

    def catalog_key(self, kind="unconsolidated"):
        return f"{self.key}:{kind}"

    def candidates(self, kind="unconsolidated"):
        """Shapefile zip, map PDF and text PDF for one kind, in that order."""
        roles = self.files.get(kind, {})
        out = []
        for role in ("shapefiles", "map_pdf", "text_pdf"):
            url = roles.get(role)
            if url:
                out.append(
                    FileCandidate(
                        url=url,
                        file_type=_extension_for(url),
                        resolver=CATALOG,
                        catalog_key=self.catalog_key(kind),
                    )
                )
        return out


def parse_catalog(html, base_url=CATALOG_URL):
    """Parse the catalog page into {county key: CountyEntry}."""
    soup = BeautifulSoup(html, "html.parser")
    entries = {}
    for div in soup.select("div.county-intro-content"):
        slug = next(
            (
                c[len("county_") :]
                for c in div.get("class", [])
                if c.startswith("county_")
            ),
            None,
        )
        key = county_key(slug)
        if not key:
            continue
        entry = entries.setdefault(
            key, CountyEntry(key=key, name=slug.replace("_", " ").title())
        )
        # Headings are usually <p><strong>…</strong></p>, but LaPorte's are
        # bare <p>. Its intro paragraph ("Unconsolidated and Bedrock Aquifer
        # Systems of …") is followed by another <p>, so requiring the very
        # next element to be the <ul> skips it.
        for p in div.find_all("p"):
            m = _TITLE_RE.search(p.get_text(" ", strip=True).replace("\xa0", " "))
            if not m or county_key(m.group("county")) != key:
                continue
            ul = p.find_next_sibling()
            if ul is None or ul.name != "ul":
                continue
            kind = m.group("kind").lower()
            entry.name = m.group("county").strip()
            roles = entry.files.setdefault(kind, {})
            for a in ul.find_all("a", href=True):
                role = _ROLES.get(
                    re.sub(r"\s+", " ", a.get_text(" ", strip=True)).lower()
                )
                if role and role not in roles:
                    roles[role] = _canonical(urljoin(base_url, a["href"].strip()))
    return entries


def fetch_catalog(url=CATALOG_URL, session=None):
    get = session.get if session is not None else requests.get
    r = get(url, timeout=_TIMEOUT)
    r.raise_for_status()
    return parse_catalog(r.text, base_url=r.url or url)


@dataclass
class Match:
    status: str  # 'matched' | 'unmatched'
    entry: CountyEntry | None = None
    kind: str | None = None
    method: str | None = None
    reason: str | None = None


def match_record(title, link_urls, catalog):
    """Match one NGMDB record to a county entry.

    The title is authoritative ("Unconsolidated aquifer systems of Wabash
    County, Indiana"). The per-county URL slug is used when the title has no
    county, and recorded as a reason when the two disagree.
    """
    kind, title_key = county_from_title(title)
    url_keys = {k for k in (county_from_url(u) for u in link_urls) if k}

    key, method = title_key, "title"
    if not key and len(url_keys) == 1:
        key, method = next(iter(url_keys)), "url_slug"
    if not key:
        return Match("unmatched", reason=f"no county in title {title!r} or link slug")

    entry = catalog.get(key)
    if entry is None:
        return Match("unmatched", reason=f"county {key!r} not on catalog page")

    kind = kind or "unconsolidated"
    if not entry.candidates(kind):
        return Match(
            "unmatched",
            entry=entry,
            kind=kind,
            reason=f"no {kind} files listed for {entry.name}",
        )

    reason = None
    if url_keys and key not in url_keys:
        reason = f"title county {key!r} disagrees with link slug {sorted(url_keys)}"
    return Match("matched", entry=entry, kind=kind, method=method, reason=reason)


class IndianaDnrCatalogResolver(CatalogResolver):
    """Per-record matching for the Indiana DNR aquifer catalog tree."""

    name = CATALOG

    def __init__(self, fetch=fetch_catalog):
        self._fetch = fetch
        self._catalog = None  # fetched once per run, shared by every page

    def matches(self, url: str) -> bool:
        return is_catalog_url(url)

    def catalog(self):
        if self._catalog is None:
            self._catalog = self._fetch()
        return self._catalog

    def resolve_catalog(self, url, seeds) -> CatalogResult:
        catalog = self.catalog()
        matches, candidates, seen = [], [], set()
        for seed in seeds:
            m = match_record(seed.title, [url], catalog)
            if m.status != "matched":
                matches.append(CatalogMatch(seed.seed_page_id, None, reason=m.reason))
                continue
            matches.append(
                CatalogMatch(
                    seed.seed_page_id,
                    m.entry.catalog_key(m.kind),
                    method=m.method,
                    reason=m.reason,
                )
            )
            for c in m.entry.candidates(m.kind):
                if c.url not in seen:
                    seen.add(c.url)
                    candidates.append(c)
        return CatalogResult(matches=matches, candidates=candidates)
