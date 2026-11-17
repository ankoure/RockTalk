"""Persistent-identifier redirects: handle.net and doi.org.

`hdl.handle.net/<prefix>/<suffix>` URLs are redirects to wherever the
landing page actually lives (e.g. repository.arizona.edu). This
resolver follows the redirect chain once and returns the final URL so
the main dispatcher can re-run the resolver chain against the target.
"""

from urllib.parse import urlparse

import requests


_HANDLE_HOSTS = {"hdl.handle.net", "handle.net"}
_DOI_HOSTS = {"doi.org", "dx.doi.org", "www.doi.org"}
_TIMEOUT = (10, 30)


def is_handle(url: str) -> bool:
    return urlparse(url).netloc.lower() in _HANDLE_HOSTS


def is_doi(url: str) -> bool:
    return urlparse(url).netloc.lower() in _DOI_HOSTS


def follow_handle(url: str) -> str:
    """Return the final URL after following handle.net redirects.

    Raises on network errors — caller decides how to record the failure.
    """
    r = requests.head(url, allow_redirects=True, timeout=_TIMEOUT)
    # Some handle targets only answer GET. Fall back if HEAD returned
    # an error or an obviously wrong status.
    if r.status_code >= 400:
        r = requests.get(url, allow_redirects=True, stream=True, timeout=_TIMEOUT)
        r.close()
    return r.url
