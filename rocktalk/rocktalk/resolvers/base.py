"""Resolver framework.

A Resolver turns an unresolved destination URL (a shell Page row linked
from a fact page) into zero or more concrete FileReference candidates.
Each candidate is a dict that the resolver worker will INSERT into the
`filereference` table with status='pending'.

Keep resolvers stateless and cheap to construct. `matches()` must be a
pure function of the URL. `resolve()` may perform network I/O but should
tolerate failures by raising — the worker catches and records the error.

A resolver can also record that a URL is a known dead end (a store page,
a generic landing page) by yielding a candidate with status='skipped'
and a `reason`. The row is then queryable instead of the URL silently
producing nothing and being re-fetched on every run. Reasons start with
a #9 status word, e.g. "paywalled: ...".
"""

from dataclasses import dataclass
from typing import Iterable, Optional
from urllib.parse import urlsplit


@dataclass
class FileCandidate:
    url: str
    file_type: Optional[str] = None
    # Name of the resolver that produced this candidate (for auditing).
    resolver: str = ""
    # Set by catalog resolvers: which catalog entry this file belongs to.
    # Restricts the file to the seed records matched to that entry (see
    # the catalog_match table and the dataset_file view).
    catalog_key: Optional[str] = None
    # 'pending' rows go to the downloader; 'skipped' rows are recorded
    # with `reason` (stored in filereference.last_error) and left alone.
    status: str = "pending"
    reason: Optional[str] = None


def on_domain(url: str, domain: str) -> bool:
    """True if `url`'s host is `domain` or one of its subdomains.

    A bare `host.endswith("usgs.gov")` also matches `evilusgs.gov`, and
    `netloc` keeps the port, so `usgs.gov:443` fails it.
    """
    host = (urlsplit(url).hostname or "").lower()
    return host == domain or host.endswith("." + domain)


class Unobtainable(Exception):
    """The destination is understood but yields no downloadable file.

    Unlike a generic failure (network error, parse bug), this is a final
    answer: a store page with a price, a removed item, a login wall.
    `status` uses the vocabulary proposed in issue #9 (`paywalled`,
    `dead_link`, `login_required`, ...). `evidence` is a short string
    showing why, e.g. the price shown on the page.
    """

    def __init__(self, status: str, reason: str, evidence_url: Optional[str] = None):
        super().__init__(f"{status}: {reason}")
        self.status = status
        self.reason = reason
        self.evidence_url = evidence_url


class FollowUrl(Exception):
    """The URL is only a pointer: resolve `url` instead.

    Raised by a resolver whose target names another URL it doesn't own
    (an ArcGIS `Document Link` item pointing at a landing page). The
    dispatcher records a hop named `step` and runs `url` through the whole
    chain again (canonicalisation included).
    """

    def __init__(self, url: str, step: str):
        super().__init__(f"{step} -> {url}")
        self.url = url
        self.step = step


class Resolver:
    name: str = ""
    # When True (the default) the dispatcher stops at this resolver once
    # it matches, even if it yields nothing. A non-exclusive resolver
    # that yields nothing hands the URL on to the next match.
    exclusive: bool = True

    def matches(self, url: str) -> bool:
        raise NotImplementedError

    def resolve(self, url: str) -> Iterable[FileCandidate]:
        raise NotImplementedError
