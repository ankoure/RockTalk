"""The links on a page: where most HTML resolvers and parsers start."""

from collections.abc import Iterator
from urllib.parse import urljoin

# An href that names no other document: a place in this page, an address,
# a script.
NOT_A_LINK = ("#", "mailto:", "javascript:")


def page_links(
    root, base_url: str, skip: tuple[str, ...] = ()
) -> Iterator[tuple[str, str]]:
    """(absolute URL, anchor text) for each ``<a href>`` under ``root`` (a
    BeautifulSoup document or any tag in one), in page order.

    An empty href is left out, and one that starts with ``#``, ``mailto:``
    or ``javascript:`` (in any case), or with anything in ``skip``: kgs
    leaves out ``?``, a link to the page itself with another query.
    Filtering by host or file type, and dropping
    repeats, is the caller's: those are each site's rules.
    """
    for a in root.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.lower().startswith(NOT_A_LINK + tuple(skip)):
            continue
        yield urljoin(base_url, href), a.get_text(" ", strip=True)
