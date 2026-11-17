"""Polite HTTP helpers for the non-Scrapy stages (resolvers, triage, catalogs).

Requests made outside Scrapy used to go out with python-requests' default
User-Agent and without a robots.txt check. These helpers send the same
User-Agent as the spider (ngmdb/settings.py) and honour robots.txt, so a
site that blocks us is recorded as `blocked` rather than worked around.
"""

from functools import lru_cache
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

from ngmdb.settings import USER_AGENT


ROBOTS_TIMEOUT = (10, 20)


def polite_session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    return s


@lru_cache(maxsize=512)
def _robots_for(origin: str) -> RobotFileParser | None:
    """Parsed robots.txt for `scheme://host`, or None meaning "allow all".

    Follows RFC 9309: a 4xx (including 401/403) or a network error means
    there are no rules to obey; a 5xx means assume full disallow.
    """
    parser = RobotFileParser()
    try:
        r = requests.get(
            origin + "/robots.txt",
            headers={"User-Agent": USER_AGENT},
            timeout=ROBOTS_TIMEOUT,
        )
    except requests.RequestException:
        return None
    if r.status_code >= 500:
        parser.disallow_all = True
        return parser
    if r.status_code >= 400:
        return None
    parser.parse(r.text.splitlines())
    return parser


def robots_allowed(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return True
    parser = _robots_for(f"{parts.scheme}://{parts.netloc}")
    return True if parser is None else parser.can_fetch(USER_AGENT, url)
