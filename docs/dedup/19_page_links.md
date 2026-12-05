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

- [ ] `resolvers/html.py` `page_links`, with tests.
- [ ] kgs, generic_html, dogami, nmbgmr, scgs, usgs_pubs.
- [ ] The ten without the skip, one at a time.

## Tests

Every resolver here has fixture-based tests that assert the files found.

## Done when

`grep -rn 'startswith(("#"' rocktalk/rocktalk` finds `html.py`, plus kgs's and usgs_pubs's `?` check if kept apart.
