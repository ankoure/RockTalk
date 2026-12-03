"""Classify why a URL yields no files (issue #9).

Pure functions that turn an HTTP response, a requests exception or a page
with no file links into an `Outcome(status, reason)`. resolve_links.py
writes these to `page.resolve_status` / `resolve_error`; the downloader
stores the status in `filereference.failure_status`; triage_status.py
rolls both (and catalog_match) up into one `record_status` per record.

The status vocabulary is the CHECK constraint in migrations/010.
"""

import html as html_lib
import re
import socket
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

import requests

from rocktalk.resolvers.base import Unobtainable


STATUSES = (
    "needs_catalog_match",
    "login_required",
    "blocked",
    "dead_link",
    "paywalled",
    "webmap_only",
    "raster_only",
    "no_link",
    "out_of_scope",
    "relocated",
    "unreachable",
    "no_files",
)


@dataclass(frozen=True)
class Outcome:
    status: str
    reason: str
    http_status: int | None = None
    evidence_url: str | None = None

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError(f"unknown triage status {self.status!r}")


class Unresolvable(Unobtainable):
    """Raised by a resolver when a URL definitively yields no files.

    An `Unobtainable` that carries a full Outcome (HTTP status included).
    """

    def __init__(self, outcome: Outcome):
        super().__init__(outcome.status, outcome.reason, outcome.evidence_url)
        self.outcome = outcome


# --------------------------------------------------------------------------
# HTTP responses
# --------------------------------------------------------------------------

# (vendor, header-name substrings, body substrings). Any one hit counts.
_WAF_FINGERPRINTS = (
    ("Incapsula", ("x-iinfo",), ("_incapsula_resource", "incapsula incident")),
    ("Imperva", (), ("imperva",)),
    ("Akamai", (), ("errors.edgesuite.net", "akamaighost")),
    (
        "Cloudflare",
        (),
        ("cf-chl-", "cf_chl_", "attention required! | cloudflare", "just a moment..."),
    ),
    (
        "F5",
        (),
        ("the requested url was rejected. please consult with your administrator",),
    ),
    ("Sucuri", ("x-sucuri-id",), ("sucuri website firewall",)),
)


def _text(body) -> str:
    if body is None:
        return ""
    if isinstance(body, bytes):
        return body[:200_000].decode("utf-8", errors="replace")
    return body[:200_000]


def waf_vendor(headers, body) -> str | None:
    """Name of the WAF/bot-challenge vendor that produced this response."""
    names = {k.lower() for k in (headers or {})}
    server = str((headers or {}).get("Server", "")).lower()
    # Akamai entity-encodes its error page ("errors&#46;edgesuite&#46;net").
    text = html_lib.unescape(_text(body)).lower()
    for vendor, header_keys, body_keys in _WAF_FINGERPRINTS:
        if any(h in n for h in header_keys for n in names):
            return vendor
        if any(b in text for b in body_keys):
            return vendor
    if "akamaighost" in server:
        return "Akamai"
    return None


def classify_http(url, status_code, headers=None, body=None) -> Outcome | None:
    """Status for an HTTP response, or None if it looks like a usable page.

    A WAF challenge wins regardless of status code (Incapsula serves its
    challenge with 200).
    """
    vendor = waf_vendor(headers, body)
    if vendor and (status_code >= 400 or len(_text(body)) < 20_000):
        return Outcome(
            "blocked",
            f"{vendor} WAF/bot protection (HTTP {status_code})",
            status_code,
            url,
        )
    if status_code < 400:
        return None
    if status_code == 401:
        return Outcome("login_required", "HTTP 401 Unauthorized", 401, url)
    if status_code == 402:
        return Outcome("paywalled", "HTTP 402 Payment Required", 402, url)
    if status_code == 403:
        return Outcome("blocked", "HTTP 403 Forbidden", 403, url)
    if status_code in (404, 410):
        return Outcome("dead_link", f"HTTP {status_code}", status_code, url)
    if status_code == 429:
        return Outcome("unreachable", "HTTP 429 rate limited", 429, url)
    return Outcome("unreachable", f"HTTP {status_code}", status_code, url)


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------

_DNS_MARKERS = (
    "nameresolutionerror",
    "name or service not known",
    "nodename nor servname",
    "temporary failure in name resolution",
    "getaddrinfo failed",
    "no address associated with hostname",
)


def _chain(exc):
    """The exception plus everything it wraps (cause, context, urllib3 .reason, args)."""
    stack, seen = [exc], set()
    while stack:
        e = stack.pop()
        if not isinstance(e, BaseException) or id(e) in seen:
            continue
        seen.add(id(e))
        yield e
        stack.extend([e.__cause__, e.__context__, getattr(e, "reason", None), *e.args])


def _is_dns_failure(exc) -> bool:
    for e in _chain(exc):
        if isinstance(e, socket.gaierror):
            return True
        if any(m in f"{type(e).__name__} {e}".lower() for m in _DNS_MARKERS):
            return True
    return False


def classify_exception(exc, url) -> Outcome:
    if isinstance(exc, Unresolvable):
        return exc.outcome
    if isinstance(exc, Unobtainable):
        status = exc.status if exc.status in STATUSES else "no_files"
        return Outcome(status, exc.reason, None, exc.evidence_url or url)
    # Host resolvers' "this item has no files" exceptions (DSpaceItemUnavailable,
    # UgsPubUnavailable, CgsPublicationUnavailable, ...) and unregistered
    # DOIs/handles (handle.IdentifierError).
    name = type(exc).__name__
    if name.endswith("Unavailable"):
        return Outcome("no_files", str(exc)[:500] or name, None, url)
    if name == "IdentifierError":
        return Outcome("dead_link", str(exc)[:500], None, url)
    host = urlsplit(url).hostname or url
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        r = exc.response
        body = None
        try:
            body = r.content[:200_000]
        except Exception:
            pass
        outcome = classify_http(url, r.status_code, r.headers, body)
        if outcome:
            return outcome
    if isinstance(exc, requests.exceptions.SSLError):
        detail = (
            "certificate verification failed"
            if "certificate" in str(exc).lower()
            else "handshake failed"
        )
        return Outcome("unreachable", f"TLS error for {host}: {detail}", None, url)
    if isinstance(exc, requests.exceptions.ConnectionError) and _is_dns_failure(exc):
        return Outcome("dead_link", f"DNS lookup failed for {host}", None, url)
    if isinstance(exc, requests.Timeout):
        return Outcome("unreachable", f"timed out connecting to {host}", None, url)
    if isinstance(exc, requests.TooManyRedirects):
        return Outcome("unreachable", "redirect loop", None, url)
    if isinstance(exc, requests.exceptions.ConnectionError):
        return Outcome("unreachable", f"connection to {host} failed", None, url)
    msg = str(exc).splitlines()[0][:300] if str(exc) else ""
    return Outcome(
        "unreachable", f"{type(exc).__name__}: {msg}".rstrip(": "), None, url
    )


# --------------------------------------------------------------------------
# Pages that load but link no files
# --------------------------------------------------------------------------

_LOGIN_PATH_RE = re.compile(
    r"/(?:user/)?(?:log-?in|sign-?in|auth(?:enticate)?)\b", re.I
)
_PASSWORD_RE = re.compile(r"<input[^>]+type=[\"']?password", re.I)
# Strong signals only: words like "checkout" turn up in ordinary site chrome.
_STORE_RE = re.compile(
    r"add[\s_-]?to[\s_-]?cart|addtocart|volusion|shopify|touchnet|upay|woocommerce",
    re.I,
)
_LOGIN_TITLE_RE = re.compile(r"<title[^>]*>[^<]*\b(?:log\s?in|sign\s?in)\b", re.I)
# A password field on a page with more text than this is a header login box
# (DSpace, Drupal), not a login wall.
_LOGIN_PAGE_MAX_TEXT = 3000
_WEBMAP_HOST_RE = re.compile(
    r"(?:^|\.)(?:experience\.arcgis\.com|storymaps\.arcgis\.com|"
    r"[\w-]+\.maps\.arcgis\.com|[\w-]+\.hub\.arcgis\.com|arcgis\.com)$",
    re.I,
)
_TAG_RE = re.compile(r"<script\b.*?</script>|<style\b.*?</style>|<[^>]+>", re.I | re.S)


def visible_text_length(html) -> int:
    return len(" ".join(_TAG_RE.sub(" ", _text(html)).split()))


def classify_url(url) -> Outcome | None:
    """Verdict from the URL alone (no fetch): login walls like /user/login."""
    parts = urlsplit(url)
    if _LOGIN_PATH_RE.search(parts.path):
        return Outcome(
            "login_required", f"login URL {parts.netloc}{parts.path}", None, url
        )
    return None


def classify_page_without_files(url, final_url=None, body=None) -> Outcome:
    """Explain a page that loaded fine but has no downloadable file links."""
    final_url = final_url or url
    parts = urlsplit(final_url)
    html = _text(body)
    login_form = _PASSWORD_RE.search(html) and (
        _LOGIN_TITLE_RE.search(html) or visible_text_length(html) < _LOGIN_PAGE_MAX_TEXT
    )
    if _LOGIN_PATH_RE.search(parts.path) or login_form:
        return Outcome(
            "login_required",
            f"login form at {parts.netloc}{parts.path}",
            200,
            final_url,
        )
    host = (parts.hostname or "").lower()
    if host.startswith(("store.", "shop.")) or _STORE_RE.search(html):
        return Outcome(
            "paywalled", "online store page with no free file links", 200, final_url
        )
    if _WEBMAP_HOST_RE.search(host):
        return Outcome(
            "webmap_only",
            "ArcGIS web app/map with no static file links (see #10)",
            200,
            final_url,
        )
    if "<script" in html.lower() and visible_text_length(html) < 300:
        return Outcome(
            "no_files", "JavaScript app shell with no static links", 200, final_url
        )
    return Outcome(
        "no_files", "page has no links to downloadable files", 200, final_url
    )


# --------------------------------------------------------------------------
# ArcGIS Online items (Experience/Web App Builder/Hub links)
# --------------------------------------------------------------------------

_ITEM_ID_RE = re.compile(r"\b([0-9a-f]{32})\b", re.I)
_ARCGIS_ITEM_URL = "https://www.arcgis.com/sharing/rest/content/items/{id}"


def arcgis_item_id(url) -> str | None:
    """The ArcGIS Online item id in an app/item URL, if any."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host.endswith("arcgis.com") or "/rest/services/" in parts.path:
        return None
    m = re.search(r"/experience/([0-9a-f]{32})", parts.path, re.I)
    if m:
        return m.group(1).lower()
    qs = parse_qs(parts.query)
    for key in ("id", "appid", "webmap", "itemId"):
        for v in qs.get(key, []):
            if _ITEM_ID_RE.fullmatch(v):
                return v.lower()
    return None


def classify_arcgis_error(label, err, evidence) -> Outcome:
    """Status for an ArcGIS REST `error` body (sharing API or a service).

    `label` names the object, e.g. "ArcGIS item <id>".
    """
    code = err.get("code")
    message = err.get("message") or ""
    if code in (498, 499) or "token" in message.lower() or code == 403:
        return Outcome("login_required", f"{label} requires sign-in", code, evidence)
    if code in (400, 404) or "does not exist" in message.lower():
        return Outcome(
            "dead_link", f"{label}: {message or 'does not exist'}", code, evidence
        )
    return Outcome("unreachable", f"{label}: {code} {message}".strip(), code, evidence)


def classify_arcgis_item_json(item_id, payload) -> Outcome | None:
    """Status for an ArcGIS sharing-API item response; None if the item is live."""
    err = (payload or {}).get("error")
    if not err:
        return None
    evidence = _ARCGIS_ITEM_URL.format(id=item_id) + "?f=json"
    return classify_arcgis_error(f"ArcGIS item {item_id}", err, evidence)


def check_arcgis_item(item_id, session, timeout=(10, 30)) -> Outcome | None:
    r = session.get(
        _ARCGIS_ITEM_URL.format(id=item_id), params={"f": "json"}, timeout=timeout
    )
    if r.status_code >= 400:
        return classify_http(r.url, r.status_code, r.headers, r.content)
    return classify_arcgis_item_json(item_id, r.json())


# --------------------------------------------------------------------------
# Per-record roll-up
# --------------------------------------------------------------------------

RASTER_TYPES = frozenset({"jpg", "jpeg", "png", "gif", "tif", "tiff", "geotiff", "sid"})

# Most actionable first: when a record's links fail in different ways, the
# record gets the first of these that applies; the rest go in the reason.
ROLLUP_PRIORITY = (
    "relocated",
    "needs_catalog_match",
    "login_required",
    "paywalled",
    "blocked",
    "webmap_only",
    "dead_link",
    "unreachable",
    "no_files",
    "raster_only",
    "out_of_scope",
    "no_link",
)


@dataclass
class FileEvidence:
    status: str  # filereference.status
    file_type: str | None = None
    failure_status: str | None = None
    last_error: str | None = None


@dataclass
class LinkEvidence:
    url: str
    # page.resolve_status: 'resolved', a STATUSES value, or None if the
    # resolver hasn't reached the page yet.
    page_status: str | None = None
    page_reason: str | None = None
    evidence_url: str | None = None
    files: list = None  # list[FileEvidence]
    # Links to shared catalog pages: this record's catalog_match row.
    catalog_status: str | None = None  # 'matched' | 'unmatched'
    catalog_resolver: str | None = None
    catalog_reason: str | None = None

    def __post_init__(self):
        self.files = self.files or []


# download_worker marks a service-level ArcGIS row with this reason once it
# has queued one row per layer; the layer rows carry the verdict.
EXPANDED_PREFIX = "expanded:"


def _file_verdict(link: LinkEvidence) -> Outcome:
    verdicts = []
    files = [
        f for f in link.files if not (f.last_error or "").startswith(EXPANDED_PREFIX)
    ]
    if not files:
        return Outcome(
            "webmap_only",
            "ArcGIS service expanded into layers that are not linked here",
            None,
            link.url,
        )
    for f in files:
        # Resolvers may lead a skip reason with a status ("raster_only: GeoTiff - Zip").
        prefix = (f.last_error or "").split(":", 1)[0].strip()
        if f.status == "failed":
            status = f.failure_status or "unreachable"
            err = (
                (f.last_error or "").splitlines()[0][:160]
                if f.last_error
                else "unknown error"
            )
            verdicts.append(Outcome(status, f"download failed: {err}", None, link.url))
        elif f.status == "deferred_large":
            verdicts.append(
                Outcome(
                    "unreachable",
                    f"not downloaded: {f.last_error or 'over MAX_DOWNLOAD_BYTES'}",
                    None,
                    link.url,
                )
            )
        elif (
            f.status == "deferred_arcgis" or f.file_type == "arcgis_service"
        ) and prefix not in STATUSES:
            verdicts.append(
                Outcome(
                    "webmap_only",
                    f.last_error or "ArcGIS service not exported (#10)",
                    None,
                    link.url,
                )
            )
        else:  # skipped
            status = prefix if prefix in STATUSES else "no_files"
            verdicts.append(
                Outcome(
                    status,
                    f"download skipped: {f.last_error or 'no reason'}",
                    None,
                    link.url,
                )
            )
    return min(verdicts, key=lambda o: ROLLUP_PRIORITY.index(o.status))


def _link_verdict(link: LinkEvidence) -> Outcome | None:
    """Why this link gave the record no file; None if it isn't known yet."""
    if link.files:
        return _file_verdict(link)
    if link.catalog_status == "unmatched":
        # A catalog resolver that found the record's entry but no file leads
        # its reason with a status ("paywalled: sold in print only").
        status, reason = "needs_catalog_match", link.catalog_reason or "unmatched"
        prefix, _, rest = reason.partition(":")
        if prefix.strip() in STATUSES and rest.strip():
            status, reason = prefix.strip(), rest.strip()
        return Outcome(
            status, f"catalog {link.catalog_resolver}: {reason}", None, link.url
        )
    if link.catalog_status == "matched":
        return Outcome(
            "no_files",
            f"catalog {link.catalog_resolver}: matched entry lists no files",
            None,
            link.url,
        )
    if link.page_status in STATUSES:
        return Outcome(
            link.page_status,
            link.page_reason or link.page_status,
            None,
            link.evidence_url or link.url,
        )
    return None  # not resolved yet (or resolved and its files aren't in yet)


def rollup_record(links: list) -> Outcome | None:
    """One status for a record from the evidence on all its links.

    Returns None when no status is needed (a usable file was downloaded) or
    can't be given yet (downloads pending, or a link not yet resolved).
    """
    if not links:
        return Outcome("no_link", "fact page has no outbound links")

    files = [f for link in links for f in link.files]
    if any(f.status in ("pending", "downloading") for f in files):
        return None
    downloaded = [f for f in files if f.status == "downloaded"]
    if downloaded:
        types = sorted({(f.file_type or "?").lower() for f in downloaded})
        if all(t in RASTER_TYPES for t in types):
            return Outcome(
                "raster_only", f"only scanned images downloaded ({', '.join(types)})"
            )
        return None

    verdicts = []
    for link in links:
        verdict = _link_verdict(link)
        if verdict is None:
            return None
        verdicts.append(verdict)

    verdicts.sort(key=lambda o: ROLLUP_PRIORITY.index(o.status))
    best = verdicts[0]
    reason = best.reason
    others = []
    for v in verdicts[1:]:
        text = f"{v.status}: {v.reason}"
        if text not in others and text != f"{best.status}: {best.reason}":
            others.append(text)
    if others:
        reason += " | also " + " | ".join(others)
    return Outcome(best.status, reason[:4000], None, best.evidence_url)
