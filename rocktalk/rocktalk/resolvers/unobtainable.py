"""Record known dead-end destinations instead of fetching them.

Some NGMDB links can never yield a file: online-store product pages, or
a publisher homepage that isn't about any one publication. Without a
rule they fall through to `generic_html`, which either errors on every
run (the store returns HTTP 500) or harvests unrelated PDFs from the
page and attaches them to the record.

Each rule emits a single `skipped` candidate for the URL itself, with a
reason that starts with a #9 status word. That gives the record an
explicit, queryable outcome:

    SELECT url, last_error FROM filereference WHERE resolver = 'unobtainable';

Per-source issues add rules here. Keep patterns narrow, so one rule
can't swallow a host's real file links.
"""

import re
from dataclasses import dataclass

from rocktalk.resolvers.base import FileCandidate, Resolver


@dataclass(frozen=True)
class Rule:
    pattern: re.Pattern
    file_type: str
    reason: str


RULES = (
    # Michigan GS (#39): WMU's TouchNet uStores product pages. The store
    # moved to secure.touchnet.com; the .net host NGMDB links returns HTTP
    # 500 (2026-11-17 and 2026-11-19).
    Rule(
        re.compile(
            r"^https?://secure\.touchnet\.(?:net|com)/[^/]*_ustores/web/product_detail\.jsp",
            re.I,
        ),
        "store_page",
        "paywalled: TouchNet uStores product page (online store), not a file download",
    ),
    # Michigan GS (#39): bare survey homepage (redirects to mgs.wmich.edu).
    # generic_html would attach the site's outreach flyer PDF. The real
    # files are attached through curated_links/michigan_gs.csv.
    Rule(
        re.compile(r"^https?://(?:www\.)?wmich\.edu/geologysurvey/?$", re.I),
        "landing_page",
        "needs_catalog_match: publisher homepage, not specific to one publication",
    ),
    # NGMDB-hosted GeMS databases (#31; Maine in docs/sources/long_tail_a.md).
    # The fact page's "GIS data" button opens a form behind Cloudflare
    # Turnstile; without a token gems_download.pl answers 403 "Missing
    # Turnstile token!", and robots.txt disallows /ngm-bin/. A person can
    # download it from the fact page.
    Rule(
        re.compile(r"^https?://ngmdb\.usgs\.gov/ngm-bin/gems_download\.pl\?", re.I),
        "gems_download",
        "blocked: NGMDB GeMS download sits behind a Cloudflare Turnstile form and robots.txt "
        "disallows /ngm-bin/; download it by hand from the NGMDB fact page",
    ),
)


def rule_for(url: str):
    for rule in RULES:
        if rule.pattern.search(url):
            return rule
    return None


class UnobtainableResolver(Resolver):
    name = "unobtainable"

    def matches(self, url: str) -> bool:
        return rule_for(url) is not None

    def resolve(self, url: str):
        rule = rule_for(url)
        yield FileCandidate(
            url=url,
            file_type=rule.file_type,
            resolver=self.name,
            status="skipped",
            reason=rule.reason,
        )
