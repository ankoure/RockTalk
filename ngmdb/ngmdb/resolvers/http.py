"""Shared HTTP session for resolvers.

Every resolver request goes out with the same identifying User-Agent as
the Scrapy crawler (see settings.USER_AGENT) instead of the default
python-requests string, so site operators can tell who we are.
"""

import requests

from ngmdb.settings import USER_AGENT


TIMEOUT = (10, 60)  # (connect, read) seconds

_session = None


def session() -> requests.Session:
    global _session
    if _session is None:
        s = requests.Session()
        s.headers["User-Agent"] = USER_AGENT
        _session = s
    return _session
