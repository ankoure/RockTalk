"""Resolver for ScienceBase catalog items.

A ScienceBase landing page URL looks like:
    https://www.sciencebase.gov/catalog/item/<24-hex-id>

The JSON API returns the item's attached files (each with a direct
download URL) and webLinks (pointers to external hosts — out of scope
here; those should be re-ingested as their own Page rows by a future
pass if we want to follow them).
"""

import re
from urllib.parse import urlparse

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.http import TIMEOUT, session


_ITEM_ID_RE = re.compile(r"/catalog/item/([0-9a-fA-F]{24})")
_API = "https://www.sciencebase.gov/catalog/item/{id}?format=json&fields=files,webLinks,title"


def _extension_of(name: str):
    if not name or "." not in name:
        return None
    return name.rsplit(".", 1)[-1].lower()[:32]


class ScienceBaseResolver(Resolver):
    name = "sciencebase"

    def matches(self, url: str) -> bool:
        host = urlparse(url).netloc.lower()
        if "sciencebase.gov" not in host:
            return False
        return bool(_ITEM_ID_RE.search(url))

    def resolve(self, url: str):
        m = _ITEM_ID_RE.search(url)
        if not m:
            return
        item_id = m.group(1)
        r = session().get(_API.format(id=item_id), timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()

        for f in data.get("files") or []:
            dl = f.get("url") or f.get("downloadUri")
            if not dl:
                continue
            yield FileCandidate(
                url=dl,
                file_type=_extension_of(f.get("name")) or f.get("contentType"),
                resolver=self.name,
            )
