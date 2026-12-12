"""Resolver for Kentucky Geological Survey publication pages (kgs.uky.edu).

NGMDB links a KGS publication as

    https://kgs.uky.edu/kygeode/services/pubs/moreinfo.asp?id=<old id>

which redirects to `.../pubs/pub.htm?id=<publication id>`. That page is a
JavaScript shell: it has no static links, and fills itself in from the
survey's Directus API,

    https://kgs.uky.edu/dpub/items/publications/<publication id>

The record's `url_download` is the file (for a digitally vectorized
geologic quadrangle, `kgs.uky.edu/kgsweb/download/dvgqdata/dvgqs/<quad>.zip`),
`url_webpage` an external page for it, and `pockets` its plates and
inserts, each with a `url_download` of its own. The two ids differ
(`moreinfo.asp?id=5183` is publication 5362), so the redirect has to be
followed to learn which record to ask for.

robots.txt
----------
As of 2026-12-12 kgs.uky.edu/robots.txt asks every crawler to stay out
of both ends of that route:

    User-Agent:*
    Disallow: /*?                  (any URL with a query: moreinfo.asp?id=,
                                    pub.htm?id=, the API with ?fields[]=)
    Disallow: /kgsweb/download/    (where the dataset zips are)
    Disallow: /kygeode/download/

(Python's robotparser does not read the `*` in `/*?` as a wildcard, so
`http.robots_allowed` lets the publication pages through; the intent is
plain, so we don't rely on a live robots check here.)

So by default this resolver claims the publication pages and the files
under the disallowed download folders and refuses them without touching
the network, with triage status `blocked` and robots.txt as evidence.
That keeps `generic_html` and `direct_file` off the disallowed paths. Set
`KYGS_CRAWL_PERMITTED=1` only once KGS has granted permission; the
resolver then follows the redirect and reads the API as described above,
waiting `_CRAWL_DELAY` seconds between requests (the host began refusing
connections after a few hundred quick ones on 2026-12-12).
docs/sources/kentucky_gs.md has the steps to run after that.
"""

import os
import re
import time
from urllib.parse import parse_qs, urlparse

from rocktalk.resolvers.base import FileCandidate, FollowUrl, Resolver
from rocktalk.resolvers.direct_file import file_type_for, url_extension
from rocktalk.resolvers.http import TIMEOUT, session
from rocktalk.triage import Outcome, Unresolvable


_HOSTS = {"kgs.uky.edu", "www.kgs.uky.edu"}
_PUB_PAGE_RE = re.compile(
    r"^/kygeode/services/pubs/(?:moreinfo\.asp|pub\.htm)$", re.IGNORECASE
)
# Folders robots.txt disallows that hold publication files.
_BLOCKED_DIRS_RE = re.compile(r"^/(?:kgsweb|kygeode)/download/", re.IGNORECASE)
_API = "https://kgs.uky.edu/dpub/items/publications/"
_ROBOTS = "https://kgs.uky.edu/robots.txt"

# Seconds to wait before each request to the host.
_CRAWL_DELAY = 2.0

ROBOTS_REASON = (
    "KGS robots.txt disallows URLs with a query string and /kgsweb/download/; "
    "set KYGS_CRAWL_PERMITTED=1 once permission is granted"
)


class KygsPublicationUnavailable(Exception):
    """The publication has nothing to download (triage status `no_files`)."""


def crawl_permitted() -> bool:
    return os.getenv("KYGS_CRAWL_PERMITTED", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def robots_refusal() -> Unresolvable:
    """The `blocked` outcome for a KGS URL we may not fetch."""
    return Unresolvable(Outcome("blocked", ROBOTS_REASON, None, _ROBOTS))


def is_pub_page(url: str) -> bool:
    p = urlparse(url)
    return p.netloc.lower() in _HOSTS and bool(_PUB_PAGE_RE.match(p.path))


def is_blocked_file(url: str) -> bool:
    p = urlparse(url)
    return p.netloc.lower() in _HOSTS and bool(_BLOCKED_DIRS_RE.match(p.path))


def publication_id(url: str):
    """The Directus publication id in a `pub.htm?id=<n>` URL, or None.
    `moreinfo.asp?id=` carries an older id, so it gives None."""
    p = urlparse(url)
    if not p.path.lower().endswith("/pub.htm"):
        return None
    value = (parse_qs(p.query).get("id") or [""])[0]
    return value if value.isdigit() else None


def _https(url: str) -> str:
    """KGS's own links, upgraded to https; other hosts' left alone."""
    p = urlparse(url)
    if p.scheme == "http" and p.netloc.lower() in _HOSTS:
        return p._replace(scheme="https").geturl()
    return url


def select_files(publication: dict):
    """[(url, file_type)] for a publication record: its own download, then
    each pocket's (plates, inserts). Order kept, duplicates dropped."""
    urls = [publication.get("url_download")]
    for pocket in publication.get("pockets") or []:
        if isinstance(pocket, dict):
            urls.append(pocket.get("url_download"))
    chosen = []
    for url in dict.fromkeys(_https(u.strip()) for u in urls if u and u.strip()):
        chosen.append((url, file_type_for(url) or url_extension(url)))
    return chosen


class KygsResolver(Resolver):
    name = "kygs"

    def __init__(self, permitted=None):
        # None: read KYGS_CRAWL_PERMITTED at resolve time.
        self._permitted = permitted

    @property
    def permitted(self):
        return crawl_permitted() if self._permitted is None else self._permitted

    def matches(self, url: str) -> bool:
        # Files in the disallowed folders are claimed so direct_file
        # doesn't hand them to the downloader while robots.txt says no.
        return is_pub_page(url) or is_blocked_file(url)

    def _get(self, url, **kw):
        time.sleep(_CRAWL_DELAY)
        return session().get(url, timeout=TIMEOUT, **kw)

    def _publication_id(self, url):
        pub_id = publication_id(url)
        if pub_id:
            return pub_id
        r = self._get(url, allow_redirects=True, stream=True)
        r.close()
        if r.status_code == 404:
            raise KygsPublicationUnavailable(f"{url} returned HTTP 404")
        r.raise_for_status()
        pub_id = publication_id(r.url or "")
        if not pub_id:
            raise KygsPublicationUnavailable(
                f"{url} led to {r.url}, not a publication page"
            )
        return pub_id

    def _publication(self, pub_id):
        r = self._get(_API + pub_id, params={"fields[]": ["*", "pockets.*"]})
        if r.status_code in (403, 404):
            raise KygsPublicationUnavailable(
                f"publication {pub_id}: the API answered HTTP {r.status_code}"
            )
        r.raise_for_status()
        return (r.json() or {}).get("data") or {}

    def resolve(self, url: str):
        if not self.permitted:
            raise robots_refusal()

        url = _https(url)
        if is_blocked_file(url):
            ext = file_type_for(url) or url_extension(url)
            if not ext:
                raise KygsPublicationUnavailable(f"{url} is not a downloadable file")
            yield FileCandidate(url=url, file_type=ext, resolver=self.name)
            return

        pub_id = self._publication_id(url)
        publication = self._publication(pub_id)
        files = select_files(publication)
        if not files:
            # No file of its own: the record may point at a page elsewhere
            # (a DOI, UKnowledge) that another resolver understands.
            elsewhere = publication.get("url_webpage") or publication.get("doi")
            if elsewhere and not is_pub_page(elsewhere):
                raise FollowUrl(elsewhere.strip(), "kygs_webpage")
            raise KygsPublicationUnavailable(f"publication {pub_id} lists no download")
        for file_url, ext in files:
            yield FileCandidate(url=file_url, file_type=ext, resolver=self.name)
