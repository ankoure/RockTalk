"""Resolver framework.

A Resolver turns an unresolved destination URL (a shell Page row linked
from a fact page) into zero or more concrete FileReference candidates.
Each candidate is a dict that the resolver worker will INSERT into the
`filereference` table with status='pending'.

Keep resolvers stateless and cheap to construct. `matches()` must be a
pure function of the URL. `resolve()` may perform network I/O but should
tolerate failures by raising — the worker catches and records the error.
"""

from dataclasses import dataclass
from typing import Iterable, Optional


@dataclass
class FileCandidate:
    url: str
    file_type: Optional[str] = None
    # Name of the resolver that produced this candidate (for auditing).
    resolver: str = ""
    # When set, the row is recorded with status='skipped' and this reason
    # in last_error instead of being queued for download (e.g.
    # "raster_only: GeoTiff - Zip").
    skip_reason: Optional[str] = None


class Resolver:
    name: str = ""

    def matches(self, url: str) -> bool:
        raise NotImplementedError

    def resolve(self, url: str) -> Iterable[FileCandidate]:
        raise NotImplementedError
