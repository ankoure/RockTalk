"""Resolver for Illinois State Geological Survey quadrangle map pages.

NGMDB links ISGS maps as `isgs.illinois.edu/maps/isgs-quads/<theme>[/statemap]/<slug>`
(plus a few `county-maps/...` pages). These redirect to a Drupal page at
`resources.isgs.illinois.edu/maps/<long-slug>`. Its files live on
`chf.isgs.illinois.edu/maps/quad/` and are exposed through named fields:

- `field-map-pdf-url`: the map sheet(s) (`<quad>-<code>.pdf`, sometimes `-1`/`-2`)
- `field-report-pdf-url`: the accompanying report (`<quad>-<code>-report.pdf`)
- `field-gems-url`: a GeMS package (`<quad>-<code>-gems.zip`): a file geodatabase
  plus `shapefile-version/` with `DescriptionOfMapUnits.csv`
- `field-gmdm-url`: the legacy ISGS GMDM package (`<quad>-<code>.zip`): an
  Access personal geodatabase (`.mdb`) plus PDFs

When a page has both GIS packages, we keep only GeMS. The GMDM zip holds the
same map in an older schema, and ingesting both would duplicate the polygons.

A few landing pages are gone (404) while their files are still on chf. For
those, we build the chf file names from the URL (`<slug>-<theme code>` plus
the usual suffixes), check each with HEAD, and keep whatever exists. Those
candidates are tagged `resolver='isgs_chf_guess'` so they can be audited.

If both the page and the guesses come up empty, `IsgsPageUnavailable` is
raised with a reason, which the resolver worker logs.
"""

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from rocktalk.resolvers.base import FileCandidate, Resolver
from rocktalk.resolvers.direct_file import _extension_for
from rocktalk.resolvers.http import TIMEOUT, session


_HOSTS = {"isgs.illinois.edu", "www.isgs.illinois.edu", "resources.isgs.illinois.edu"}
_CHF = "https://chf.isgs.illinois.edu/maps/quad/"

# Drupal field -> role. Order is the order candidates are emitted in.
_FIELDS = (
    ("field-gems-url", "gems"),
    ("field-gmdm-url", "gmdm"),
    ("field-map-pdf-url", "map"),
    ("field-report-pdf-url", "report"),
)

# Path segment after `isgs-quads/` -> file-name code on chf.
_THEME_CODES = {
    "surficial-geology": "sg",
    "geology": "g",
    "bedrock-geology": "bg",
}

# chf abbreviates compass words in quad names (paducah-northeast -> paducah-ne,
# new-athens-west -> new-athens-w). Compound directions must go first.
_DIRECTIONS = (
    ("northeast", "ne"),
    ("northwest", "nw"),
    ("southeast", "se"),
    ("southwest", "sw"),
    ("north", "n"),
    ("south", "s"),
    ("east", "e"),
    ("west", "w"),
)

_GUESS_SUFFIXES = ("-gems.zip", ".zip", ".pdf", "-report.pdf")


class IsgsPageUnavailable(Exception):
    """The landing page is gone and no files could be found for it."""


def _role_files(soup, base_url):
    """Return [(role, url)] for chf files in the known Drupal fields."""
    out = []
    seen = set()
    for field, role in _FIELDS:
        for div in soup.find_all(class_=f"field--name-{field}"):
            for a in div.find_all("a", href=True):
                url = urljoin(base_url, a["href"].strip())
                if url not in seen and _extension_for(url):
                    seen.add(url)
                    out.append((role, url))
    return out


def _any_files(soup, base_url):
    """Fallback for pages without the known fields: any chf file link."""
    out = []
    seen = set()
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"].strip())
        if urlparse(url).netloc.lower() != "chf.isgs.illinois.edu":
            continue
        if url in seen or not _extension_for(url):
            continue
        seen.add(url)
        role = "gems" if url.lower().endswith("-gems.zip") else "file"
        out.append((role, url))
    return out


def select_files(role_files):
    """Drop GMDM packages when a GeMS package is present."""
    if any(role == "gems" for role, _ in role_files):
        return [
            (r, u) for r, u in role_files if r != "gmdm" and not _is_plain_zip(r, u)
        ]
    return list(role_files)


def _is_plain_zip(role, url):
    # Pages without named fields: treat a non-GeMS zip as the legacy package.
    return role == "file" and url.lower().endswith(".zip")


def guess_stems(url):
    """chf file stems (no suffix) a dead `isgs-quads` URL probably maps to.

    `.../isgs-quads/bedrock-geology/statemap/paducah-northeast`
    -> ["paducah-northeast-bg", "paducah-ne-bg"]
    """
    parts = [p for p in urlparse(url).path.strip("/").split("/") if p]
    if len(parts) < 4 or parts[:2] != ["maps", "isgs-quads"]:
        return []
    code = _THEME_CODES.get(parts[2])
    if code is None:
        return []
    slug = parts[-1].lower()
    stems = [f"{slug}-{code}"]
    words = slug.split("-")
    abbrev = dict(_DIRECTIONS)
    short = "-".join(abbrev.get(w, w) for w in words)
    if short != slug:
        stems.append(f"{short}-{code}")
    return stems


def _exists(url):
    r = session().head(url, allow_redirects=True, timeout=TIMEOUT)
    if r.status_code == 405:
        r = session().get(url, allow_redirects=True, stream=True, timeout=TIMEOUT)
        r.close()
    return r.status_code == 200


def guess_files(url):
    """HEAD-check guessed chf names for the first stem that has any file."""
    for stem in guess_stems(url):
        found = []
        for suffix in _GUESS_SUFFIXES:
            candidate = f"{_CHF}{stem}{suffix}"
            if _exists(candidate):
                role = (
                    "gems"
                    if suffix == "-gems.zip"
                    else ("gmdm" if suffix == ".zip" else "map")
                )
                found.append((role, candidate))
        if found:
            return found
    return []


class IsgsResolver(Resolver):
    name = "isgs"

    def matches(self, url: str) -> bool:
        parsed = urlparse(url)
        return parsed.netloc.lower() in _HOSTS and parsed.path.startswith("/maps/")

    def _candidates(self, role_files, resolver):
        for _, file_url in select_files(role_files):
            yield FileCandidate(
                url=file_url, file_type=_extension_for(file_url), resolver=resolver
            )

    def resolve(self, url: str):
        r = session().get(url, timeout=TIMEOUT, allow_redirects=True)
        if r.status_code == 404:
            guessed = guess_files(url)
            if not guessed:
                raise IsgsPageUnavailable(
                    f"page 404 ({r.url}) and no chf files found for {guess_stems(url) or 'unparseable path'}"
                )
            yield from self._candidates(guessed, "isgs_chf_guess")
            return
        r.raise_for_status()

        soup = BeautifulSoup(r.text, "html.parser")
        role_files = _role_files(soup, r.url) or _any_files(soup, r.url)
        if not role_files:
            raise IsgsPageUnavailable(f"no chf file links on {r.url}")
        yield from self._candidates(role_files, self.name)
