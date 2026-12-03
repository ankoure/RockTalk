"""Shared HTTP session for resolvers.

Every resolver request goes out with the same identifying User-Agent as
the Scrapy crawler (see settings.USER_AGENT) instead of the default
python-requests string, so site operators can tell who we are (#113).
Resolvers call `session()`; one that needs a session of its own (cookies
per item, or retries) calls `new_session()`, which carries the same
User-Agent.
"""

from functools import lru_cache
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from rocktalk.settings import USER_AGENT


TIMEOUT = (10, 60)  # (connect, read) seconds

_session = None


def new_session(*, retries: Retry | None = None) -> requests.Session:
    """A fresh session with the crawler User-Agent, for a resolver that can't
    share `session()`: one whose site keys state to a cookie, or that retries."""
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    if retries is not None:
        adapter = HTTPAdapter(max_retries=retries)
        s.mount("http://", adapter)
        s.mount("https://", adapter)
    return s


def session() -> requests.Session:
    """The session every resolver shares."""
    global _session
    if _session is None:
        _session = new_session()
    return _session


ROBOTS_TIMEOUT = (10, 20)


@lru_cache(maxsize=512)
def _robots_for(origin: str) -> RobotFileParser | None:
    """Parsed robots.txt for `scheme://host`, or None meaning "allow all".

    Follows RFC 9309: a 4xx (including 401/403) or a network error means
    there are no rules to obey; a 5xx means assume full disallow.
    """
    parser = RobotFileParser()
    try:
        r = session().get(origin + "/robots.txt", timeout=ROBOTS_TIMEOUT)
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
    """Whether robots.txt lets our crawler fetch `url`."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return True
    parser = _robots_for(f"{parts.scheme}://{parts.netloc}")
    return True if parser is None else parser.can_fetch(USER_AGENT, url)
