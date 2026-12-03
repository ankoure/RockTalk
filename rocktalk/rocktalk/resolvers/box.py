"""Box shared links (`<tenant>.box.com/s/<shared name>`) -> direct download.

A shared link opens an HTML viewer, not the file. The page embeds the
item metadata as JSON in `Box.postStreamData = {...};`:

    "/app-api/enduserapp/shared-item":
        {"sharedName": "...", "itemID": 2125717538028, "itemType": "file"}
    "/app-api/enduserapp/item/f_2125717538028":
        {"items": [{"name": "3109237_ball_surface_geology.zip",
                    "extension": "zip", "canDownload": true, ...}]}

From that we build the anonymous download endpoint

    https://<host>/index.php?rm=box_download_shared_file
        &shared_name=<shared name>&file_id=f_<item id>

which 302s to a short-lived signed `public.boxcloud.com` URL carrying
`Content-Disposition: attachment; filename="..."`. The index.php URL
itself is stable, so it is what we store in `filereference.url`.
`/shared/static/<name>` (the documented direct form) returns 404 on
lsu.box.com, so we don't use it.

Folders, login-restricted links (redirect to `/login`) and links with
downloads disabled raise `BoxItemUnavailable`.
"""

import json
import re
from dataclasses import dataclass
from urllib.parse import urlencode, urlparse

import requests

from rocktalk.resolvers.base import FileCandidate, Resolver


_SHARED_RE = re.compile(r"^/s/([A-Za-z0-9]+)/?$")
_STREAM_MARKER = "Box.postStreamData = "
_TIMEOUT = (10, 60)
# Box serves an empty shell to clients it doesn't recognise as browsers.
_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; rocktalk-resolver)"}


class BoxItemUnavailable(Exception):
    """The shared link exists but can't be downloaded anonymously."""


@dataclass
class BoxFile:
    download_url: str
    name: str
    extension: str | None


def shared_name(url: str):
    """Return the shared-link token for `https://*.box.com/s/<token>`."""
    p = urlparse(url)
    host = p.netloc.lower()
    if not (host == "box.com" or host.endswith(".box.com")):
        return None
    m = _SHARED_RE.match(p.path)
    return m.group(1) if m else None


def is_box_shared_link(url) -> bool:
    return isinstance(url, str) and shared_name(url) is not None


def parse_shared_page(html: str, host: str, token: str) -> BoxFile:
    """Pull the file metadata out of a shared-link page."""
    start = html.find(_STREAM_MARKER)
    if start < 0:
        raise BoxItemUnavailable(f"box shared link {token}: no item data in page")
    data, _ = json.JSONDecoder().raw_decode(html, start + len(_STREAM_MARKER))

    shared = data.get("/app-api/enduserapp/shared-item") or {}
    item_type = shared.get("itemType")
    item_id = shared.get("itemID")
    if item_type != "file" or not item_id:
        raise BoxItemUnavailable(
            f"box shared link {token} is a {item_type or 'unknown item'}, not a file"
        )

    items = (data.get(f"/app-api/enduserapp/item/f_{item_id}") or {}).get("items") or []
    item = next(
        (i for i in items if str(i.get("id")) == str(item_id)),
        items[0] if items else {},
    )
    if item.get("canDownload") is False:
        raise BoxItemUnavailable(f"box shared link {token}: download disabled by owner")

    name = item.get("name") or ""
    ext = (item.get("extension") or "").lower() or None
    query = urlencode(
        {
            "rm": "box_download_shared_file",
            "shared_name": token,
            "file_id": f"f_{item_id}",
        }
    )
    return BoxFile(
        download_url=f"https://{host}/index.php?{query}", name=name, extension=ext
    )


def resolve_shared_link(url: str, session=None) -> BoxFile:
    token = shared_name(url)
    if token is None:
        raise ValueError(f"not a box shared link: {url}")
    get = (session or requests).get
    r = get(url, headers=_HEADERS, timeout=_TIMEOUT, allow_redirects=True)
    if r.status_code == 404:
        raise BoxItemUnavailable(f"box shared link {token} not found (HTTP 404)")
    r.raise_for_status()
    # lsu.box.com/s/x redirects to lsu.app.box.com/s/x; download from there.
    final = urlparse(getattr(r, "url", None) or url)
    if final.path.rstrip("/").endswith("/login"):
        # Link restricted to the owner's enterprise (e.g. LSU accounts).
        raise BoxItemUnavailable(
            f"box shared link {token} requires a Box login (not public)"
        )
    host = final.netloc
    return parse_shared_page(r.text, host, token)


class BoxSharedLinkResolver(Resolver):
    """For NGMDB links that point straight at a Box shared link."""

    name = "box_shared_link"

    def matches(self, url: str) -> bool:
        return is_box_shared_link(url)

    def resolve(self, url: str):
        f = resolve_shared_link(url)
        yield FileCandidate(
            url=f.download_url, file_type=f.extension, resolver=self.name
        )
