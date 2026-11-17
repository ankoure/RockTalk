"""Normalisation helpers shared by catalog extractors and the matcher."""

import re
import unicodedata


# Single words only; multi-word names ("new york") contribute their parts.
US_STATES = frozenset(
    """
    alabama alaska arizona arkansas california colorado connecticut delaware florida
    georgia hawaii idaho illinois indiana iowa kansas kentucky louisiana maine maryland
    massachusetts michigan minnesota mississippi missouri montana nebraska nevada new
    hampshire jersey mexico york carolina dakota ohio oklahoma oregon pennsylvania rhode
    island tennessee texas utah vermont virginia washington wisconsin wyoming
    """.split()
)

_ABBREVIATIONS = {"mt": "mount", "pt": "point", "st": "saint", "ft": "fort"}

_QUOTES = str.maketrans({c: "'" for c in "‘’´′`"})


def fold(text: str | None) -> str:
    """ASCII-fold and lowercase; straighten quotes."""
    if not text:
        return ""
    text = text.translate(_QUOTES)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return text.lower()


def norm_text(text: str | None) -> str:
    """Lowercase alphanumeric words separated by single spaces."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", fold(text)).split())


def series_key(text: str | None) -> str | None:
    """Compare series numbers ignoring case and punctuation: 'OGQ-34' == 'ogq 34'."""
    key = re.sub(r"[^A-Z0-9]", "", (text or "").upper())
    return key or None


# Words that describe a map area rather than name it.
_PLACE_NOISE_RE = re.compile(
    r"\b(?:the|quadrangles?|quads?|quadrangle\s+area|county|counties|parish|"
    r"\d+(?:\s+\d+)?\s*(?:minute|min)|minute|"
    r"maryland|portions?|parts?|part|of|only|area|vicinity|"
    r"(?:north|south|east|west|northern|southern|eastern|western|central)\s+half|"
    r"(?:ne|nw|se|sw)\s+quarter)\b"
)


def norm_place(name: str | None) -> str:
    """Canonical form of one quadrangle/county name: 'Mt. George' -> 'mount george'."""
    text = norm_text(re.sub(r"\(.*?\)", " ", fold(name)))
    words = [_ABBREVIATIONS.get(w, w) for w in text.split()]
    text = _PLACE_NOISE_RE.sub(" ", " ".join(words))
    return " ".join(text.split())


def split_places(names: str) -> list[str]:
    """'Accident & McHenry' / 'Hancock, Cherry Run and Big Pool' -> one name each."""
    parts = re.split(r"\s*(?:,|&|\band\b|/)\s*", fold(names))
    return [p for p in (norm_place(x) for x in parts) if p]


# "... of the Coweta 7.5' quadrangle, Wagoner County" / "... Oakdale 30' x 60' quadrangle"
_QUAD_RE = re.compile(
    r"(?:\bof\b|\bfor\b|:)\s+(?:the\s+)?"
    r"(?:(?:maryland|northern|southern|eastern|western|north|south|east|west)\s+"
    r"(?:portions?|parts?|half)\s+of\s+(?:the\s+)?)?"
    r"(?P<names>[a-z0-9 .,'&/-]+?)\s*"
    r"(?:\d+(?:\.\d+)?\s*'?(?:\s*x\s*\d+\s*'?)?(?:\s*-?\s*minutes?)?\s*)?"
    r"quadrangles?\b"
)
_COUNTY_RE = re.compile(r"\bof\s+(?P<name>[a-z .'-]+?)\s+county\b")


def places_from_title(title: str | None) -> list[str]:
    """Quadrangle names in a map title, normalised; [] if none found."""
    text = fold(title)
    m = _QUAD_RE.search(text)
    if not m:
        return []
    names = re.sub(r"\b(?:portions?|parts?)\s+of\s+(?:the\s+)?", " ", m.group("names"))
    return split_places(names)


def county_from_title(title: str | None) -> str | None:
    m = _COUNTY_RE.search(fold(title))
    return norm_place(m.group("name")) if m else None


def scale_class(*texts: str | None) -> str | None:
    """'24k', '100k', '250k' or None from a title / scale string."""
    blob = fold(" ".join(t for t in texts if t))
    if re.search(r"\b7\.5|1:24,?000\b|\b24k\b", blob):
        return "24k"
    if re.search(r"30\s*'?\s*(?:-?\s*(?:by|x)\s*-?)\s*60|1:100,?000\b|\b100k\b", blob):
        return "100k"
    if re.search(r"1\s*(?:deg|degree|°)?\s*x\s*2|1:250,?000\b|\b250k\b|2-degree", blob):
        return "250k"
    return None
