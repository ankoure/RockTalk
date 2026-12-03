"""Shared resolver for DSpace 7 institutional repositories
(UMN Conservancy, AZGS on repository.arizona.edu, UMass ScholarWorks).

DSpace 7 front ends are Angular apps: the `/handle/...` and `/items/...`
pages either return a JS shell or, on conservancy.umn.edu, a 403 to a
non-browser client. The REST API under `<host>/server/api` is public, so
we go through it:

1. `pid/find?id=hdl:<prefix>/<suffix>` redirects to the item JSON
   (`core/items/<uuid>`); `/items/<uuid>` links skip this step.
2. `core/items/<uuid>/bundles?embed=bitstreams/accessStatus` lists every
   bundle with its bitstreams and their access status in one request.
   Embedded bitstream lists are paged (20 by default), so longer bundles
   are fetched from `core/bundles/<uuid>/bitstreams`.

Bundles we emit:

- `ORIGINAL`: the deposited files (GIS zips, map PDFs, ...).
- `TEXT`: DSpace's full-text extraction of each PDF (`<name>.pdf.txt`).
  It's the cheapest source of unit descriptions when the PDF has a text
  layer (#5/#6). Scanned PDFs get a 1-byte file, so tiny ones are dropped.

`LICENSE` and `THUMBNAIL` are skipped. Bitstreams that aren't open access
(embargo, restricted, metadata-only) are skipped too. When nothing is
left, `DSpaceItemUnavailable` is raised with a reason for the worker log.

Requests go through the shared resolver session (`http.session()`), so
they carry the crawler's User-Agent. repository.arizona.edu answers the
default `python-requests/...` User-Agent with 403 Forbidden (#113). A
401/403 from the API raises `triage.Unresolvable` (`login_required` /
`blocked`), so a refusal isn't mistaken for an empty item (`no_files`).

Each candidate URL is the bitstream's `/content` link. It has no file
extension, and DSpace streams it chunked (no Content-Length), but it sends
`Content-Disposition: attachment; filename="..."`, which the download
worker uses to name the S3 object.

Repositories are listed in `REPOSITORIES` (host -> API root) and
`HANDLE_PREFIXES` (handle prefix -> host), so `hdl.handle.net` links can
be resolved without first following the redirect to the (403) UI page.
"""

import re
from urllib.parse import parse_qsl, unquote, urlencode, urlparse

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _FILE_EXTENSIONS
from rocktalk.resolvers.http import session
from rocktalk.triage import Outcome, Unresolvable, classify_http


# host -> REST API root.
REPOSITORIES = {
    # Minnesota Geological Survey (University Digital Conservancy).
    "conservancy.umn.edu": "https://conservancy.umn.edu/server/api",
    # Arizona Geological Survey (UA Campus Repository).
    "repository.arizona.edu": "https://repository.arizona.edu/server/api",
    # Massachusetts State Geologist (UMass ScholarWorks).
    "scholarworks.umass.edu": "https://scholarworks.umass.edu/server/api",
}

# handle prefix -> host in REPOSITORIES.
HANDLE_PREFIXES = {
    "11299": "conservancy.umn.edu",
    "10150": "repository.arizona.edu",
}

_HANDLE_HOSTS = {"hdl.handle.net", "handle.net"}
_TIMEOUT = (10, 60)
_PAGE_SIZE = 100

EMIT_BUNDLES = ("ORIGINAL", "TEXT")
# TEXT extractions smaller than this are empty (scanned PDFs give 1 byte).
MIN_TEXT_BYTES = 64

_HANDLE_PATH_RE = re.compile(r"^/(?:handle/)?(\d+(?:\.\d+)*)/([^/?#]+)")
_UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_ITEM_PATH_RE = re.compile(
    rf"^/(?:items|entities/[^/]+|server/api/core/items)/({_UUID_RE})", re.IGNORECASE
)


class DSpaceItemUnavailable(Exception):
    """The item has no publicly downloadable files."""


def file_type_for(name):
    """Extension of a bitstream name, honoring compound ones (`.gdb.zip`)."""
    lower = (name or "").lower()
    for ext in _FILE_EXTENSIONS:
        if lower.endswith(ext):
            return ext.lstrip(".")
    if "." not in lower:
        return None
    return lower.rsplit(".", 1)[-1][:32] or None


def parse_target(url):
    """Return (api_root, kind, value) for a DSpace 7 URL, else None.

    kind is "handle" (value "11299/60085") or "item" (value is the UUID).
    """
    parsed = urlparse(url)
    host = parsed.netloc.lower().split(":")[0]
    path = unquote(parsed.path)

    if host in _HANDLE_HOSTS:
        m = _HANDLE_PATH_RE.match(path)
        if not m or m.group(1) not in HANDLE_PREFIXES:
            return None
        return (
            REPOSITORIES[HANDLE_PREFIXES[m.group(1)]],
            "handle",
            f"{m.group(1)}/{m.group(2)}",
        )

    api = REPOSITORIES.get(host)
    if api is None:
        return None
    if path.startswith("/handle/"):
        m = _HANDLE_PATH_RE.match(path)
        if m:
            return api, "handle", f"{m.group(1)}/{m.group(2)}"
    m = _ITEM_PATH_RE.match(path)
    if m:
        return api, "item", m.group(1).lower()
    return None


def _with_params(href, **params):
    parsed = urlparse(href)
    query = dict(parse_qsl(parsed.query))
    query.update({k: str(v) for k, v in params.items()})
    return parsed._replace(query=urlencode(query, safe="/")).geturl()


class DSpace7Resolver(Resolver):
    name = "dspace7"

    def matches(self, url: str) -> bool:
        return parse_target(url) is not None

    def _get_json(self, url, what):
        """JSON body of `url`, or (None, 404) when it doesn't exist.

        `what` names the request in the reason of a refusal
        ("handle 10150/630944: item lookup").
        """
        r = session().get(url, timeout=_TIMEOUT, headers={"Accept": "application/json"})
        if r.status_code == 404:
            return None, r.status_code
        if r.status_code in (401, 403):
            # A refusal says nothing about whether the item has files.
            outcome = classify_http(url, r.status_code, r.headers, r.content)
            raise Unresolvable(
                Outcome(
                    outcome.status,
                    f"{what}: {outcome.reason}",
                    r.status_code,
                    url,
                )
            )
        r.raise_for_status()
        return r.json(), r.status_code

    def _item(self, api, kind, value):
        what = f"{kind} {value}: item lookup"
        if kind == "handle":
            data, status = self._get_json(f"{api}/pid/find?id=hdl:{value}", what)
        else:
            data, status = self._get_json(f"{api}/core/items/{value}", what)
        if data is None:
            raise DSpaceItemUnavailable(f"{kind} {value}: item lookup HTTP {status}")
        if data.get("type") != "item":
            raise DSpaceItemUnavailable(
                f"{kind} {value} is a {data.get('type')}, not an item"
            )
        if data.get("withdrawn"):
            raise DSpaceItemUnavailable(f"item {data.get('uuid')} is withdrawn")
        return data

    def _pages(self, url, key):
        """Yield `_embedded[key]` entries across every page of a list."""
        while url:
            data, status = self._get_json(url, f"list {key}")
            if data is None:
                raise DSpaceItemUnavailable(f"list {url}: HTTP {status}")
            yield from data.get("_embedded", {}).get(key, [])
            url = data.get("_links", {}).get("next", {}).get("href")

    def _bitstreams(self, api, bundle):
        embedded = bundle.get("_embedded", {}).get("bitstreams") or {}
        page = embedded.get("page") or {}
        if embedded and page.get("totalPages", 1) <= 1:
            return embedded.get("_embedded", {}).get("bitstreams", [])
        url = _with_params(
            f"{api}/core/bundles/{bundle['uuid']}/bitstreams",
            embed="accessStatus",
            size=_PAGE_SIZE,
        )
        return list(self._pages(url, "bitstreams"))

    def bundles(self, api, item_uuid, names=EMIT_BUNDLES):
        """Yield (bundle, bitstreams) for the bundles named in `names`.

        Other bundles (THUMBNAIL, LICENSE) are skipped before their
        bitstreams are listed.
        """
        url = _with_params(
            f"{api}/core/items/{item_uuid}/bundles",
            embed="bitstreams/accessStatus",
            size=_PAGE_SIZE,
        )
        for bundle in self._pages(url, "bundles"):
            if names is not None and bundle.get("name") not in names:
                continue
            yield bundle, self._bitstreams(api, bundle)

    def resolve(self, url: str):
        target = parse_target(url)
        if target is None:
            return
        api, kind, value = target
        item = self._item(api, kind, value)

        emitted = 0
        skipped = []
        for bundle, bitstreams in self.bundles(api, item["uuid"]):
            bundle_name = bundle.get("name")
            if bundle_name not in EMIT_BUNDLES:
                continue
            for bs in bitstreams:
                href = bs.get("_links", {}).get("content", {}).get("href")
                if not href:
                    continue
                access = (bs.get("_embedded", {}).get("accessStatus") or {}).get(
                    "status"
                )
                if access not in (None, "open.access"):
                    skipped.append(f"{bs.get('name')} ({access})")
                    continue
                if (
                    bundle_name == "TEXT"
                    and (bs.get("sizeBytes") or 0) < MIN_TEXT_BYTES
                ):
                    continue
                emitted += 1
                yield FileCandidate(
                    url=href,
                    file_type=file_type_for(bs.get("name")),
                    resolver=self.name,
                )

        if not emitted:
            reason = f"item {item.get('handle') or item['uuid']} has no open ORIGINAL bitstreams"
            if skipped:
                reason += f"; not open: {', '.join(skipped[:5])}"
            raise DSpaceItemUnavailable(reason)
