# The links on a page (cluster 19)

**What we found:** about 17 loops over `soup.find_all("a", href=True)`; one resolver has the generator the others need. **Effort:** S–M. **Payoff:** about four lines per site; the lowest of the resolver clusters.

## Why

Most HTML resolvers start the same way: every `<a href>`, made absolute, skipping in-page and `mailto:` links. Then each filters for its own site.

## Where it is

Paths are under `rocktalk/rocktalk/`.

| Where | Skips `#`, `mailto:`, `javascript:` | Notes |
|---|---|---|
| `resolvers/kgs.py:101` `_links` | yes, and `?` | **already a generator of (url, text)**; upgrades to https |
| `resolvers/generic_html.py:79` | yes | |
| `resolvers/dogami.py:113` | yes | |
| `resolvers/nmbgmr.py:81` | yes | anchors of `table.DirTable` first |
| `resolvers/usgs_pubs.py:621` | yes, and `?` | drops the fragment |
| `parsers/scgs.py:94` | yes | per table row; `requote_uri` |
| `parsers/igs.py:67` | yes | only anchors with a known id |
| `resolvers/mdeq.py:85`, `:176` | no | |
| `resolvers/mbmg.py:115` | no | |
| `resolvers/isgs.py:80`, `:92` | no | |
| `resolvers/vermont.py:225`, `:365` | no | |
| `resolvers/dggs.py:146` | no | |
| `resolvers/nbmg.py:121` | no | |
| `resolvers/mn_dnr_cga.py:110` | no | |
| `resolvers/beg_store.py:76` | skips empty | within one field |
| `parsers/cgs.py:217` | no | |

## Design

Promote kgs's generator to a shared one, taking any tag to search in:

```python
def page_links(root, base_url) -> Iterator[tuple[str, str]]:
    """(absolute URL, anchor text) for each <a href> under ``root``, in page
    order. In-page, mailto: and javascript: links are left out."""
```

It goes in a new `resolvers/html.py`: `http.py` is about the session, and `generic_html.py` is a resolver. Filtering and dropping repeats stay in the caller: they are the site's rules, and half the callers keep a list, half a set.

## Before / after

`resolvers/mdeq.py:85`:

```python
for a in soup.find_all("a", href=True):
    url = urljoin(base_url, a["href"].strip())
    path = urlparse(url).path
    if _UPLOADS not in path or _IMAGE_RE.search(path) or url in seen:
        continue
    seen.add(url)
    out.append(UploadLink(url=url, anchor_text=a.get_text(" ", strip=True)))
```

```python
for url, text in page_links(soup, base_url):
    path = urlparse(url).path
    if _UPLOADS not in path or _IMAGE_RE.search(path) or url in seen:
        continue
    seen.add(url)
    out.append(UploadLink(url=url, anchor_text=text))
```

## Decisions to make first

- **Is it worth it?** The saving per site is one or two lines, and the win is that the skip list is written once. If only some are converted, take the seven that already skip.
- **The skip is new for ten sites.** A `mailto:` or `#` link made absolute never passes their filters (a host, a path prefix, a file extension), so nothing changes.
- **kgs keeps `?` and https** as its own steps after the shared generator; usgs_pubs keeps `?` and the fragment.
- **Loops that need the tag**, not just its text (`parsers/igs.py` reads `a["id"]`; `indiana_dnr.py:175` maps anchor text to roles within a list), stay as they are.

## Steps

- [x] `page_links`, with a test.
- [x] kgs, generic_html, dogami, nmbgmr, scgs, and usgs_pubs' second loop.
- [x] The ten without the skip: mdeq (both), mbmg, isgs (both), vermont (both), dggs, nbmg, mn_dnr_cga, beg_store, `parsers/cgs.py`.

### What changed from the design

- **It is in `parsers/links.py`, not `resolvers/html.py`.** Two of the loops are in `parsers/` (`scgs.py`, `cgs.py`). The parsers import nothing from the resolvers, and the resolvers import the parsers, so a helper both use has to be on the parsers' side. It is also what the parsers are: reading a page, with no request.
- **`skip=` for kgs's `?`.** The design had kgs check for `?` after the generator. After `urljoin` a `?sort=name` link is the page's own URL with a query, and can't be told from a real link to it, so the check has to see the href. `page_links(root, base, skip=("?",))` leaves those out too.
- **usgs_pubs' main loop stays a loop.** `harvest_page_links` (`:623`) reads the href as the page wrote it after joining it (`href.endswith("/")` for a directory in a listing, and its hint patterns), so the generator's two values aren't enough. It takes the skip list, `NOT_A_LINK`, from the shared module. Its second loop (the "superseded by" link) is converted.
- **Three more copies of the skip list**, in `parsers/ogs.py`, `parsers/mgs.py` and `parsers/igs.py`, which the review didn't list. They work on one tag, not a page, so they keep their code and take `NOT_A_LINK` too.
- **`javascript:` and `mailto:` are matched in any case.** The copies matched lower case only, so `JavaScript:void(0)` went through as a link.

### What reads differently now

| Where | Case | Before | Now |
|---|---|---|---|
| The ten that didn't skip | a `#`, `mailto:` or `javascript:` href | made absolute, then dropped by the site's own filter (a host, a path, a file type) | left out first |
| beg_store | a `mailto:` or `#` link inside the download field | listed as a free download | left out |
| vermont's directory index | an href with spaces around it | joined as written | stripped |
| All | `JavaScript:` or `MAILTO:` in capitals | a link | left out |

beg_store is the one with no filter of its own after the loop, so it is the one whose output can change; an address in the download field was never a file.

### Left as they are

- `indiana_dnr.py:180` and `parsers/igs.py`: they need the tag (a role from the text within one list; the anchor's `id`).
- `wsgs.py:117`: reads the raw href for an id and doesn't join it.
- usgs_pubs' main loop, above.

Ten lines shorter over the 18 files, counting the new module.

## Tests

Every resolver here has fixture-based tests that assert the files found; they pass unchanged, and the whole suite passes (3665 passed, 58 skipped). Added to `tests/test_resolvers.py`: `test_page_links_gives_each_link_absolute_with_its_text` (relative and absolute hrefs, nested text, an empty href, an anchor with no href, `#`, `mailto:`, `javascript:` in two cases, a repeat, a subtree as the root, and `skip`).

## Done when

`grep -rn 'startswith(("#"' rocktalk/rocktalk` finds nothing: the list is `NOT_A_LINK` in `parsers/links.py`. ✓
