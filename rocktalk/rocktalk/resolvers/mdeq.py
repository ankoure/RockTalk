"""Resolver for Mississippi DEQ Office of Geology publication pages (#37).

NGMDB links each MDEQ Open-File Report to a WordPress post under
`www.mdeq.ms.gov/geology/work-areas/publications-and-map-sales/categories/…`.
The post links its files from `/wp-content/uploads/`, typically:

- the map sheet PDF (`OF0353.pdf`, `OF148_32090d1_Madison.pdf`), and
- a "GeMS Database" / "GeMS Level 3 Database" zip.

Two quirks that `generic_html` gets wrong:

1. **Redirect stubs.** About half the GeMS links (and every OF-323 sheet)
   point at an `.html` upload whose only content is a meta refresh to the
   real file on `geology.deq.ms.gov`, e.g.
   `uploads/2022/06/MS_2022_Cranfield_113489.html` →
   `geology.deq.ms.gov/Publications/OFR/326/MS_2022_Cranfield_113489.zip`.
   `generic_html` skips them (no file extension), so it loses the GIS data.
   Some stubs are malformed (a whole second HTML document pasted into the
   first `content="0;url=…"`), so the target is pulled with a regex over the
   raw text rather than from the first <meta> tag.
2. **Shared category page.** Four records (OF-320 to OF-323) link the
   paginated `geology_publication_categories/open-file-reports/` listing
   instead of their own post. Harvesting it would attach the same files to
   all four records, so the resolver emits nothing for it. Those records are
   matched to their post by OF number in `match_mdeq_catalog.py`.

Only `/wp-content/uploads/` anchors are considered, which drops site chrome
and the anchored thumbnail JPGs.
"""

import logging
import re
import time
from dataclasses import dataclass
from typing import Iterator, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.settings import USER_AGENT


log = logging.getLogger(__name__)

_TIMEOUT = (10, 60)
_HOST_SUFFIX = "mdeq.ms.gov"
_UPLOADS = "/wp-content/uploads/"
_CATEGORY_PREFIX = "/geology_publication_categories/"
_IMAGE_RE = re.compile(r"\.(jpe?g|png|gif|webp|svg)$", re.I)
_STUB_TARGET_RE = re.compile(r"url\s*=\s*['\"]?(https?://[^'\"\s<>]+)", re.I)
_OF_ANCHOR_RE = re.compile(r"^\s*OF-?\s*0*(\d+)\b", re.I)
_SERIES_NUMBER_RE = re.compile(r"(\d+)\s*$")


def _session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    return s


def is_mdeq_url(url: str) -> bool:
    host = urlparse(url).netloc.lower().split(":")[0]
    return host == _HOST_SUFFIX or host.endswith("." + _HOST_SUFFIX)


def is_category_page(url: str) -> bool:
    return is_mdeq_url(url) and urlparse(url).path.startswith(_CATEGORY_PREFIX)


# ---------------------------------------------------------------------------
# Publication pages
# ---------------------------------------------------------------------------


@dataclass
class UploadLink:
    url: str
    anchor_text: str

    @property
    def is_stub(self) -> bool:
        return urlparse(self.url).path.lower().endswith((".html", ".htm"))


def extract_upload_links(html: str, base_url: str) -> List[UploadLink]:
    """Non-image `/wp-content/uploads/` anchors on a publication post, in page order."""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"].strip())
        path = urlparse(url).path
        if _UPLOADS not in path or _IMAGE_RE.search(path) or url in seen:
            continue
        seen.add(url)
        out.append(UploadLink(url=url, anchor_text=a.get_text(" ", strip=True)))
    return out


def parse_redirect_stub(html: str) -> Optional[str]:
    """Return the meta-refresh target of an MDEQ `.html` redirect stub."""
    m = _STUB_TARGET_RE.search(html)
    return m.group(1) if m else None


class MDEQResolver(Resolver):
    name = "mdeq"

    def __init__(self, session: Optional[requests.Session] = None):
        self._session = session

    @property
    def session(self) -> requests.Session:
        if self._session is None:
            self._session = _session()
        return self._session

    def matches(self, url: str) -> bool:
        # Direct file URLs on the host are left to DirectFileResolver.
        return is_mdeq_url(url) and _extension_for(url) is None

    def resolve(self, url: str) -> Iterator[FileCandidate]:
        if is_category_page(url):
            log.info(
                "mdeq: %s is the shared category listing; "
                "records are matched by match_mdeq_catalog.py",
                url,
            )
            return
        r = self.session.get(url, timeout=_TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        seen = set()
        for link in extract_upload_links(r.text, r.url):
            target = link.url
            if link.is_stub:
                target = self._follow_stub(link.url)
                if target is None:
                    continue
            ext = _extension_for(target)
            if not ext or target in seen:
                continue
            seen.add(target)
            yield FileCandidate(url=target, file_type=ext, resolver=self.name)

    def _follow_stub(self, url: str) -> Optional[str]:
        try:
            r = self.session.get(url, timeout=_TIMEOUT)
            r.raise_for_status()
        except requests.RequestException as e:
            log.warning("mdeq: redirect stub %s failed: %s", url, e)
            return None
        target = parse_redirect_stub(r.text)
        if target is None:
            log.warning("mdeq: no refresh target in stub %s", url)
        return target


# ---------------------------------------------------------------------------
# Category listing (catalog match for records that link the shared page)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CatalogEntry:
    of_number: int
    title: str
    url: str


def parse_catalog_page(
    html: str, base_url: str
) -> Tuple[List[CatalogEntry], Optional[str]]:
    """Return (entries, next_page_url) for one page of the category listing.

    Entries are keyed on the OF number in the anchor *text*: post slugs are
    unreliable (OF-317's slug says `of-316`, OF-310's names another quad).
    """
    soup = BeautifulSoup(html, "html.parser")
    entries, seen = [], set()
    next_url = None
    for a in soup.find_all("a", href=True):
        text = a.get_text(" ", strip=True)
        url = urljoin(base_url, a["href"].strip())
        if next_url is None and text.lower().endswith("next page"):
            next_url = url
            continue
        m = _OF_ANCHOR_RE.match(text)
        if not m or not is_mdeq_url(url) or is_category_page(url) or url in seen:
            continue
        seen.add(url)
        entries.append(CatalogEntry(of_number=int(m.group(1)), title=text, url=url))
    return entries, next_url


def of_number_from_series(series: Optional[str]) -> Optional[int]:
    """'Open-File Report 320' / 'Open-File Report OF-148' -> 320 / 148."""
    if not series:
        return None
    m = _SERIES_NUMBER_RE.search(series.strip())
    return int(m.group(1)) if m else None


def find_catalog_entries(
    start_url: str, wanted, session=None, delay_s=0.5, max_pages=100
):
    """Walk the paginated listing until every OF number in `wanted` is found.

    Returns {of_number: CatalogEntry}. The listing is not strictly ordered
    by OF number, so this pages until done or the listing ends.
    """
    session = session or _session()
    wanted = set(wanted)
    found = {}
    url = start_url
    for _ in range(max_pages):
        if not url or wanted <= found.keys():
            break
        r = session.get(url, timeout=_TIMEOUT)
        r.raise_for_status()
        entries, url = parse_catalog_page(r.text, r.url)
        for e in entries:
            if e.of_number in wanted and e.of_number not in found:
                found[e.of_number] = e
        time.sleep(delay_s)
    return found
