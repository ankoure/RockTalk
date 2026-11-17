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


class Unobtainable(Exception):
    """The destination is understood but yields no downloadable file.

    Unlike a generic failure (network error, parse bug), this is a final
    answer: a store page with a price, a removed item, a login wall.
    `status` uses the vocabulary proposed in issue #9 (`paywalled`,
    `dead_link`, `login_required`, ...). `evidence` is a short string
    showing why, e.g. the price shown on the page.
    """

    def __init__(self, status: str, reason: str, evidence_url: Optional[str] = None):
        super().__init__(f"{status}: {reason}")
        self.status = status
        self.reason = reason
        self.evidence_url = evidence_url


class Resolver:
    name: str = ""

    def matches(self, url: str) -> bool:
        raise NotImplementedError

    def resolve(self, url: str) -> Iterable[FileCandidate]:
        raise NotImplementedError
