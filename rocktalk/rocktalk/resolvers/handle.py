"""Persistent-identifier redirects: handle.net and doi.org.

`hdl.handle.net/<prefix>/<suffix>` URLs are redirects to wherever the
landing page actually lives (e.g. repository.arizona.edu). We ask the
Handle proxy's JSON API for the registered URL instead of following
the redirect: it doesn't touch the publisher (so bot blocks and broken
SPA landing pages don't matter), and it's deterministic.

The registered URL is then followed once more on a best-effort basis,
so e.g. `pubs.er.usgs.gov` → `pubs.usgs.gov` hops are visible to the
host-specific resolvers. If that follow fails or ends on an error
status, the registered URL is kept.

DOIs are handles too; see doi.py.
"""

from urllib.parse import unquote, urlparse

from rocktalk.resolvers.http import session


_HANDLE_HOSTS = {"hdl.handle.net", "handle.net", "www.handle.net"}
_TIMEOUT = (10, 30)
# The redirect follow is best-effort (the registered URL is kept on any
# failure), so don't let a slow or blocking publisher stall the run.
_REDIRECT_TIMEOUT = (5, 10)


class IdentifierError(Exception):
    """The identifier does not resolve to a URL."""


def is_handle(url: str) -> bool:
    return urlparse(url).netloc.lower() in _HANDLE_HOSTS


def handle_from_url(url: str) -> str:
    path = unquote(urlparse(url).path).lstrip("/")
    if path.lower().startswith("hdl:"):
        path = path[4:]
    if "/" not in path:
        raise IdentifierError(f"not a handle URL: {url}")
    return path


def lookup_handle(proxy: str, handle: str) -> str:
    """Return the URL registered for `handle` via the proxy's JSON API.

    `proxy` is the resolver host, e.g. "hdl.handle.net" or "doi.org".
    """
    r = session().get(f"https://{proxy}/api/handles/{handle}", timeout=_TIMEOUT)
    if r.status_code == 404:
        raise IdentifierError(f"{handle}: not found at {proxy}")
    r.raise_for_status()
    data = r.json()
    if data.get("responseCode") != 1:
        raise IdentifierError(f"{handle}: responseCode={data.get('responseCode')}")
    # The lowest index wins when a handle carries several URL values.
    urls = sorted(
        (v for v in data.get("values") or [] if v.get("type") == "URL"),
        key=lambda v: v.get("index", 0),
    )
    if not urls:
        raise IdentifierError(f"{handle}: no URL value registered")
    return urls[0]["data"]["value"]


def hop(step, url, **extra):
    return {"step": step, "url": url, **extra}


def follow_redirects(url: str, chain=None) -> str:
    """Best-effort: the final URL after redirects, or `url` on any failure.

    If `chain` is a list, the HTTP hops are appended to it (each 3xx
    target plus the final response's status), including failures, so a
    landing on a login page or a 403 stays visible even though `url` is
    kept.
    """
    try:
        r = session().head(url, allow_redirects=True, timeout=_REDIRECT_TIMEOUT)
        if r.status_code >= 400:
            # Some servers only answer GET.
            r = session().get(
                url, allow_redirects=True, stream=True, timeout=_REDIRECT_TIMEOUT
            )
            r.close()
    except Exception as e:
        if chain is not None:
            chain.append(hop("redirect", url, error=str(e)[:500]))
        return url
    if chain is not None:
        # history[0] is the request for `url` itself; later entries are
        # intermediate redirect targets.
        for h in r.history[1:]:
            chain.append(hop("redirect", h.url, status=h.status_code))
        if r.history or r.status_code >= 400:
            chain.append(hop("redirect", r.url, status=r.status_code))
    return r.url if r.status_code < 400 else url


def follow_handle(url: str, chain=None, redirects: bool = True) -> str:
    """Return the landing URL for a handle.net URL.

    With redirects=False, return the registered URL without contacting
    its host. Appends hops to `chain` if given. Raises IdentifierError
    (unregistered handle) or a requests exception (network) — caller
    decides how to record the failure.
    """
    registered = lookup_handle("hdl.handle.net", handle_from_url(url))
    if chain is not None:
        chain.append(hop("handle", registered))
    return follow_redirects(registered, chain) if redirects else registered
