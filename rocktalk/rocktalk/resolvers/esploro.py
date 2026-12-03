"""Resolver for Ex Libris Esploro research repositories (issue #42).

The Iowa Geological Survey's open-file maps are in the University of
Iowa's Esploro repository (Iowa Research Online). NGMDB links them as
`10.25820/...` DOIs, which register asset pages such as
    https://iro.uiowa.edu/esploro/outputs/map/9984438814902771

The page is an Angular shell, so generic_html finds nothing. The app
loads the asset from the public portal API:
    GET <host>/esplorows/rest/research/fullAssetPage/assets/<mmsId>
        ?institution=<code>&language=en&forceView=false&userId=

The JSON's `esploroAssetForPortalFullAssetPage.filesMetadata[]` lists
the deposited files. For each one, `esploroFileModel` carries `repId`,
`mid`, `fileOriginalName`, `fileExtension`, `fileSizeBytes` and
`fileEmbargoExpiryDateEsploro`. We emit
    <host>/view/delivery/<code>/<repId>/<mid>
which 302s to a signed S3 URL for the original file. The JSON's own
`downloadURL` (`/view/pdfCoverPage?...`) would prepend a repository
cover page to every PDF and shift the map off page 1, so it's only used
when `repId`/`mid` are missing.

Files under embargo or not in storage are skipped. An asset with no
files raises `EsploroAssetUnavailable` (recorded as no_files).

DOI URLs are claimed directly: the DOI is looked up through the doi.org
handle API to get the asset id, so the publisher's HTML shell is never
fetched.

Access note (2026-11-17): iro.uiowa.edu answers HTTP 403 (text/plain,
on every path, API included) to our self-identifying User-Agent, while
robots.txt allows all agents with crawl-delay 5. So in practice these
records are recorded as `blocked` until that changes. See
docs/sources/long_tail_a.md.
"""

import re
from datetime import date
from urllib.parse import urlparse

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.doi import doi_from_url, is_doi
from rocktalk.resolvers.handle import lookup_handle
from rocktalk.resolvers.http import TIMEOUT, session


# host -> Esploro institution code.
REPOSITORIES = {
    "iro.uiowa.edu": "01IOWA_INST",
}

# DOI prefix -> host in REPOSITORIES.
DOI_PREFIXES = {
    "10.25820": "iro.uiowa.edu",
}

_OUTPUT_RE = re.compile(r"^/esploro/outputs/[A-Za-z]+/(?:[^/]+/)?(\d{10,})(?:/|$)")
_API = "https://{host}/esplorows/rest/research/fullAssetPage/assets/{mms_id}"
_DELIVERY = "https://{host}/view/delivery/{inst}/{rep_id}/{mid}"


class EsploroAssetUnavailable(Exception):
    """The asset has no downloadable files."""


class EsploroLinkError(Exception):
    """A DOI registers a URL that isn't an Esploro asset page."""


def asset_from_url(url: str):
    """(host, mmsId) for an Esploro asset page, or None."""
    p = urlparse(url)
    host = p.netloc.lower()
    if host not in REPOSITORIES:
        return None
    m = _OUTPUT_RE.match(p.path)
    return (host, m.group(1)) if m else None


def _doi_host(url: str):
    if not is_doi(url):
        return None
    try:
        doi = doi_from_url(url)
    except Exception:
        return None
    return DOI_PREFIXES.get(doi.split("/", 1)[0])


def _embargoed(value, today: date) -> bool:
    if not value:
        return False
    try:
        return date.fromisoformat(str(value)[:10]) > today
    except ValueError:
        return False


def files_from_asset(payload: dict, host: str, today: date = None):
    """FileCandidates for an asset page JSON; skips embargoed/offline files."""
    today = today or date.today()
    inst = REPOSITORIES[host]
    asset = payload.get("esploroAssetForPortalFullAssetPage") or {}
    out = []
    for meta in asset.get("filesMetadata") or []:
        f = meta.get("esploroFileModel") or {}
        if f.get("inStorage") is False:
            continue
        if _embargoed(f.get("fileEmbargoExpiryDateEsploro"), today):
            continue
        rep_id, mid = f.get("repId"), f.get("mid")
        if rep_id and mid:
            url = _DELIVERY.format(host=host, inst=inst, rep_id=rep_id, mid=mid)
        elif meta.get("downloadURL"):
            url = meta["downloadURL"]
        else:
            continue
        ext = (f.get("fileExtension") or "").lower() or None
        out.append(FileCandidate(url=url, file_type=ext, resolver=EsploroResolver.name))
    return out


class EsploroResolver(Resolver):
    name = "esploro"

    def matches(self, url: str) -> bool:
        return asset_from_url(url) is not None or _doi_host(url) is not None

    def resolve(self, url: str):
        target = asset_from_url(url)
        if target is None:
            registered = lookup_handle("doi.org", doi_from_url(url))
            target = asset_from_url(registered)
            if target is None:
                raise EsploroLinkError(
                    f"{url} registers {registered}, not an Esploro asset page"
                )
        host, mms_id = target

        r = session().get(
            _API.format(host=host, mms_id=mms_id),
            params={
                "institution": REPOSITORIES[host],
                "language": "en",
                "forceView": "false",
                "userId": "",
            },
            headers={"Accept": "application/json"},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        files = files_from_asset(r.json(), host)
        if not files:
            raise EsploroAssetUnavailable(
                f"Esploro asset {mms_id} on {host} has no open files"
            )
        yield from files
