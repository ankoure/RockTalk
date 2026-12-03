"""Group one publisher's occurrences of a map unit across neighboring sheets (#220).

Pure logic: no DB, env or network. ``group_units.py`` reads ``map_unit_best``
rows from Postgres, runs :func:`build_groups`, and writes ``unit_group`` and
``unit_group_member`` (migrations/026_unit_group.sql).

An *occurrence* is one ``(dataset_id, unit_code_norm)``: one map_unit_best
row on one sheet.

1. **Candidates** (:func:`candidate_pairs`). Two occurrences of one
   publisher with the same ``unit_code_norm``, on sheets whose bboxes are
   within ``BBOX_TOL`` degrees of each other. Each pair records whether the
   sheets *touch* or *overlap* (by more than ``OVERLAP_MIN`` on both axes),
   and whether they have the same scale.
2. **Link kinds** (:func:`classify`).
   - ``identical``: the normalized texts are equal.
   - ``near_duplicate``: text similarity >= ``NEAR_DUPLICATE`` (editorial
     edits, PDF and OCR variants).
   - ``same_unit``: the texts differ, but the names agree (:func:`names_agree`)
     and the evidence passes :func:`same_unit_evidence`.
   - A shared code alone never links a pair. A reviewer's verdict
     (``unit_pair_verdict``) overrides all of this: ``same_text`` and
     ``same_unit`` link the pair (``manual``), and ``different_unit`` keeps
     it apart.
3. **Groups without chaining** (:func:`build_groups`). Plain union-find
   would let A~B and B~C pull in a C that is unlike A. Instead:
   - text variants are built from identical, near-duplicate and manual
     same-text links, and every member of a variant must stay similar to
     the variant's anchor (``VARIANT_ANCHOR_MIN``);
   - variants are joined into a group only through same-unit links, and every
     name in a variant must agree with every name in the group's anchor
     variant;
   - each merge recomputes the anchor and re-checks every member, so a merge
     that would leave one member failing the check is not made.

Text similarity is pg_trgm's ``similarity()`` (trigram Jaccard), computed
here in Python over the first ``SIM_CHARS`` characters of the normalized
text, the same measure #219's numbers used.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from itertools import combinations

from api.catalog import scale_denominator
from api.search import SYNONYM_GROUPS

METHOD_VERSION = "2026-11-24.1"

BBOX_TOL = 0.01  # degrees: sheets this close count as neighbors
OVERLAP_MIN = 0.05  # degrees on both axes: more than this is 'overlaps'
SIM_CHARS = 2000  # similarity reads this much normalized text (#219)
NEAR_DUPLICATE = 0.7  # link: text similarity at or above this (labelled sample, #220)
VARIANT_ANCHOR_MIN = 0.65  # every member of a text variant vs its anchor
MIN_TEXT_WORDS = 4  # shorter texts link on text only if the names agree
NAME_LIKE_WORDS = 8  # a text this short stands in for a missing name ("water")

LINK_KINDS = ("identical", "near_duplicate", "same_unit", "manual")
TEXT_KINDS = ("identical", "near_duplicate")
VERDICTS = ("same_text", "same_unit", "different_unit")

# map_unit_source_rank() in schema.sql: lower is more trusted.
SOURCE_RANK = {
    "gems_dmu": 0,
    "lookup_table": 1,
    "attribute": 2,
    "fgdc_metadata": 3,
    "pdf_text": 4,
    "doc_text": 4,
    "llm_extracted": 5,
    "pdf_ocr": 6,
}

_WORD = re.compile(r"[^\W_]+")  # pg_trgm's word characters: letters and digits

# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------

_QUOTES = str.maketrans(
    {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "­": None}
)


def norm_text(s: str | None) -> str:
    """Lower-case, NFKC, curly quotes and dashes made plain, words split
    across a line break joined, whitespace collapsed."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s).translate(_QUOTES)
    s = re.sub(r"(\w)-[ \t]*\r?\n\s*(\w)", r"\1\2", s)
    return re.sub(r"\s+", " ", s.lower()).strip()


def text_key(normalized: str) -> str:
    """The words of a normalized text, punctuation dropped: equal keys are
    'identical' text."""
    return " ".join(_WORD.findall(normalized))


def trigrams(s: str) -> frozenset[str]:
    """pg_trgm's trigram set: each word lower-cased and padded with two
    spaces in front and one behind."""
    out: set[str] = set()
    for w in _WORD.findall(s.lower()):
        p = f"  {w} "
        out.update(p[i : i + 3] for i in range(len(p) - 2))
    return frozenset(out)


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    """pg_trgm ``similarity()``: shared trigrams over all distinct trigrams."""
    union = len(a | b)
    return len(a & b) / union if union else 0.0


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

# One spelling per synonym group (rocktalk/api/search.py), single words only.
_SYNONYM = {t: g[0] for g in SYNONYM_GROUPS for t in g if " " not in t}
_NAME_DROP = frozenset(
    {"the", "of", "and", "deposit", "undivided", "undifferentiated", "unit", "map"}
)
_NOT_PLURAL = frozenset({"series", "gneiss", "glacis", "chaos", "lens", "breccias"})


def _singular(t: str) -> str:
    if t in _NOT_PLURAL or len(t) <= 3:
        return t
    if t.endswith("ies"):
        return t[:-3] + "y"
    if t.endswith("s") and not t.endswith(("ss", "us", "is")):
        return t[:-1]
    return t


def _is_word_code(code: str) -> bool:
    """A code that is a plain word, not a symbol: 'water', 'Mine Dump'. A
    name equal to it is still a name; a name equal to 'Qal' or 'Zi' is not."""
    return " " in code.strip() or (len(code) >= 4 and code.isalpha() and code.islower())


def _codes(row: Mapping) -> set[str]:
    """The row's unit codes, lower-cased, that a name can't be made of."""
    return {
        c.lower()
        for c in (row.get("unit_code_norm"), row.get("unit_code_raw"))
        if c and not _is_word_code(c)
    }


def name_key(name: str | None, codes: Iterable[str] = ()) -> str | None:
    """Normalized name: lower-case, parentheses dropped (ages: "Alluvium
    (Holocene)"), a leading unit code dropped, synonyms folded ('alluvial'
    -> 'alluvium'), plurals made singular, filler words ('deposits',
    'undivided', 'of') dropped, and the words sorted. None if nothing is
    left, or only the unit code."""
    if not name:
        return None
    s = unicodedata.normalize("NFKC", name).translate(_QUOTES).lower()
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s).replace("&", " and ")
    tokens = _WORD.findall(s)
    codes = {c.lower() for c in codes}
    while tokens and tokens[0] in codes:
        tokens.pop(0)
    out = set()
    for t in tokens:
        t = _singular(_SYNONYM.get(t, t))
        t = _SYNONYM.get(t, t)
        if t not in _NAME_DROP:
            out.add(t)
    if not out or out <= codes:
        return None
    return " ".join(sorted(out))


# Formal names: "<geographic name> <rank>", e.g. Entrada Sandstone, Inkom
# Formation, Ferron Sandstone Member. A lithologic term counts as a
# formation-rank word (Entrada Sandstone ~ Entrada Formation); followed by
# Member it is part of the member's name.
_RANK = {
    "formation": "fm",
    "alloformation": "fm",
    "member": "mbr",
    "allomember": "mbr",
    "tongue": "mbr",
    "bed": "bed",
    "group": "gp",
    "allogroup": "gp",
    "subgroup": "gp",
    "supergroup": "gp",
    "complex": "cx",
    "suite": "cx",
    "batholith": "cx",
    "pluton": "cx",
}
_LITHO_RANK = frozenset(
    {
        "sandstone",
        "shale",
        "limestone",
        "dolomite",
        "quartzite",
        "conglomerate",
        "siltstone",
        "mudstone",
        "claystone",
        "chalk",
        "marl",
        "tuff",
        "basalt",
        "rhyolite",
        "andesite",
        "dacite",
        "granite",
        "granodiorite",
        "diorite",
        "gabbro",
        "gneiss",
        "schist",
        "slate",
        "argillite",
        "phyllite",
        "volcanics",
        "breccia",
        "diamictite",
    }
)
# Words that end a geographic name when read backwards from the rank word.
_FORMAL_STOP = frozenset(
    {
        "of",
        "the",
        "and",
        "or",
        "in",
        "to",
        "with",
        "includes",
        "including",
        "upper",
        "lower",
        "middle",
        "basal",
        "unnamed",
        "informal",
        "undivided",
        "undifferentiated",
    }
)
# Right before the rank word, these make an informal unit ("upper member").
_INFORMAL = frozenset({"upper", "lower", "middle", "basal", "unnamed", "informal"})
_FORMAL_TOKEN = re.compile(r"[^\W_]+(?:['.-][^\W_]+)*|[,;]")


def _geo_words(words: list[str], cased: list[str] | None) -> list[str]:
    """The geographic name in the words before a rank word, read backwards
    to a comma or a stop word. With ``cased`` (the same words as written, in
    a mixed-case name) every word must be capitalised."""
    out: list[str] = []
    for j in range(len(words) - 1, -1, -1):
        w = words[j]
        if w in (",", ";"):
            break
        if w in _FORMAL_STOP:
            if not out and w in _INFORMAL:
                out.append(w)
            break
        if cased is not None and not cased[j][:1].isupper():
            break
        out.append(w)
    return out[::-1]


def formal_chain(name: str | None) -> tuple[str, ...] | None:
    """The formal names in a unit name, most specific first, each as
    '<geographic name> <rank>': "Ferron Sandstone Member of the Mancos
    Shale" -> ('ferron mbr', 'mancos fm'). A lithologic term is a
    formation-rank word (Entrada Sandstone -> 'entrada fm'); in a mixed-case
    name its geographic name must be capitalised, so "biotite granite" is
    not one. An informal member keeps its qualifier and needs a formal name
    after it ("upper member of the Moenkopi Formation" -> ('upper mbr',
    'moenkopi fm'); "upper member" alone -> None). None if there is no
    formal name."""
    if not name:
        return None
    raw = re.sub(
        r"\([^)]*\)", " ", unicodedata.normalize("NFKC", name).translate(_QUOTES)
    )
    cased_toks = _FORMAL_TOKEN.findall(raw)
    toks = [t.lower() for t in cased_toks]
    mixed = any(c.isupper() for c in raw) and any(c.islower() for c in raw)
    chain: list[str] = []
    start = 0  # words before this belong to an earlier formal name
    i = 0
    while i < len(toks):
        t = toks[i]
        rank = _RANK.get(_singular(t))
        end, litho = i, False
        if rank is None and t in _LITHO_RANK:
            nxt = _RANK.get(_singular(toks[i + 1])) if i + 1 < len(toks) else None
            if nxt:  # "Ferron Sandstone Member": the member's name, minus the lithology
                rank, i = nxt, i + 1
            elif mixed and not cased_toks[i][:1].isupper():
                rank = None  # "Biotite granite": a rock name, not a formal one
            else:
                rank, litho = "fm", True
        if rank is None:
            i += 1
            continue
        lo = max(start, end - 4)
        words = _geo_words(
            toks[lo:end], cased_toks[lo:end] if (litho and mixed) else None
        )
        if words and not (litho and words[0] in _INFORMAL):
            chain.append(" ".join(words) + " " + rank)
        start = i + 1
        i += 1
    if not chain or (len(chain) == 1 and chain[0].split()[0] in _INFORMAL):
        return None
    return tuple(chain)


def _chains_agree(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    """One chain starts the other: ('inkom fm',) ~ ('inkom fm', 'brigham gp')."""
    n = min(len(a), len(b))
    return a[:n] == b[:n]


def name_keys(row: Mapping) -> frozenset[str]:
    """Normalized name and full name. A row with neither, but with a text
    of at most ``NAME_LIKE_WORDS`` words, uses that text: FGDC and attribute
    sources often store only the unit's name there ("Bluffton Till
    Subsystem", "water")."""
    codes = _codes(row)
    keys = {
        k
        for k in (
            name_key(row.get("name"), codes),
            name_key(row.get("full_name"), codes),
        )
        if k
    }
    desc = row.get("description")
    if not keys and desc and len(_WORD.findall(desc)) <= NAME_LIKE_WORDS:
        k = name_key(desc, codes)
        if k:
            keys.add(k)
    return frozenset(keys)


def formal_chains(row: Mapping) -> frozenset[tuple[str, ...]]:
    return frozenset(
        c
        for c in (formal_chain(row.get("name")), formal_chain(row.get("full_name")))
        if c
    )


def _edit1(a: str, b: str) -> bool:
    """One substitution, insertion or deletion apart."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if len(a) > len(b):
        a, b = b, a
    return any(b[:i] + b[i + 1 :] == a for i in range(len(b)))


def _keys_typo(ka: str, kb: str) -> bool:
    """Two name keys that differ only by a typo in one word of six or more
    letters ('sanadine' ~ 'sanidine', 'depsoits'); digits never count."""
    ta, tb = ka.split(), kb.split()
    if len(ta) != len(tb):
        return False
    diff = [(x, y) for x, y in zip(ta, tb) if x != y]
    if len(diff) != 1:
        # sorted keys: a typo can move a word; compare as multisets minus one word each
        ra, rb = sorted(set(ta) - set(tb)), sorted(set(tb) - set(ta))
        if len(ra) != 1 or len(rb) != 1:
            return False
        diff = [(ra[0], rb[0])]
    x, y = diff[0]
    return min(len(x), len(y)) >= 6 and x.isalpha() and y.isalpha() and _edit1(x, y)


def names_agree(a: Mapping, b: Mapping) -> str | None:
    """Do two occurrences' names say they are the same unit?

    ``a`` and ``b`` are mappings with ``name``, ``full_name`` and
    ``unit_code_norm`` (``unit_code_raw`` optional), or :class:`Occurrence`
    objects. Returns 'name' when the normalized names agree (:func:`name_key`;
    a typo in one long word is allowed),
    'formal' when the most specific formal names agree
    (:func:`formal_chain`: Entrada Formation ~ Entrada Sandstone, Inkom
    Formation ~ Inkom Formation of Brigham Group), else None.
    """
    ka = a.name_keys if isinstance(a, Occurrence) else name_keys(a)
    kb = b.name_keys if isinstance(b, Occurrence) else name_keys(b)
    if ka & kb or any(_keys_typo(x, y) for x in ka for y in kb):
        return "name"
    fa = a.formal_chains if isinstance(a, Occurrence) else formal_chains(a)
    fb = b.formal_chains if isinstance(b, Occurrence) else formal_chains(b)
    if any(_chains_agree(x, y) for x in fa for y in fb):
        return "formal"
    return None


# ---------------------------------------------------------------------------
# Occurrences and candidate pairs
# ---------------------------------------------------------------------------


@dataclass(eq=False)
class Occurrence:
    dataset_id: str
    unit_code_norm: str
    publisher: str
    bbox: tuple[float, float, float, float]
    scale: int | None = None
    map_unit_id: str | None = None
    name: str | None = None
    full_name: str | None = None
    unit_code_raw: str | None = None
    description: str | None = None
    description_source: str | None = None
    text: str = ""
    key_text: str = ""
    n_words: int = 0
    grams: frozenset = frozenset()
    name_keys: frozenset = frozenset()
    formal_chains: frozenset = frozenset()

    @property
    def key(self) -> tuple[str, str]:
        return (self.dataset_id, self.unit_code_norm)

    @classmethod
    def from_row(cls, r: Mapping) -> Occurrence:
        o = cls(
            dataset_id=str(r["dataset_id"]),
            unit_code_norm=r["unit_code_norm"],
            publisher=r["publisher"],
            bbox=(r["bbox_minx"], r["bbox_miny"], r["bbox_maxx"], r["bbox_maxy"]),
            scale=scale_denominator(r.get("map_scale"), r.get("title")),
            map_unit_id=str(r["map_unit_id"]) if r.get("map_unit_id") else None,
            name=r.get("name"),
            full_name=r.get("full_name"),
            unit_code_raw=r.get("unit_code_raw"),
            description=r.get("description"),
            description_source=r.get("description_source"),
        )
        o.text = norm_text(o.description)
        o.key_text = text_key(o.text)
        o.n_words = len(o.key_text.split())
        o.grams = trigrams(o.text[:SIM_CHARS]) if o.text else frozenset()
        o.name_keys = name_keys(r)
        o.formal_chains = formal_chains(r)
        return o


def anchor_order(o: Occurrence) -> tuple:
    """Which occurrence anchors a variant: the most trusted source, then the
    longest text, then the key (so the choice is stable)."""
    return (SOURCE_RANK.get(o.description_source or "", 7), -o.n_words, o.key)


def neighbors(a: tuple, b: tuple, tol: float = BBOX_TOL) -> bool:
    return (
        a[0] <= b[2] + tol
        and b[0] <= a[2] + tol
        and a[1] <= b[3] + tol
        and b[1] <= a[3] + tol
    )


def relation(a: tuple, b: tuple) -> str:
    ox = min(a[2], b[2]) - max(a[0], b[0])
    oy = min(a[3], b[3]) - max(a[1], b[1])
    return "overlaps" if ox > OVERLAP_MIN and oy > OVERLAP_MIN else "touches"


@dataclass(eq=False)
class Pair:
    a: Occurrence
    b: Occurrence
    relation: str | None  # None: not neighbors (a manual verdict's pair)
    same_scale: bool | None
    identical: bool
    sim: float
    names: str | None  # names_agree()
    kind: str | None = None  # link kind, see classify()
    verdict: str | None = None

    @property
    def key(self) -> tuple:
        return (self.a.key, self.b.key)


def make_pair(a: Occurrence, b: Occurrence, rel: str | None = "") -> Pair:
    if b.key < a.key:
        a, b = b, a
    if rel == "":
        rel = relation(a.bbox, b.bbox) if neighbors(a.bbox, b.bbox) else None
    ident = bool(a.key_text) and a.key_text == b.key_text
    sim = 1.0 if ident else similarity(a.grams, b.grams)
    same_scale = None if a.scale is None or b.scale is None else a.scale == b.scale
    return Pair(a, b, rel, same_scale, ident, round(sim, 4), names_agree(a, b))


def candidate_pairs(occs: Iterable[Occurrence], tol: float = BBOX_TOL) -> list[Pair]:
    """Neighbor pairs: same publisher, same unit_code_norm, bboxes within ``tol``."""
    by: dict[tuple, list[Occurrence]] = defaultdict(list)
    for o in occs:
        by[(o.publisher, o.unit_code_norm)].append(o)
    out = []
    for group in by.values():
        group.sort(key=lambda o: o.key)
        for a, b in combinations(group, 2):
            if a.dataset_id != b.dataset_id and neighbors(a.bbox, b.bbox, tol):
                out.append(make_pair(a, b, relation(a.bbox, b.bbox)))
    return out


def sim_band(p: Pair) -> str:
    """#219's similarity bands, plus 'no_text' when a side has no text."""
    if not p.a.text or not p.b.text:
        return "no_text"
    if p.identical:
        return "identical"
    return (
        "near"
        if p.sim >= NEAR_DUPLICATE
        else "0.5-0.8"
        if p.sim >= 0.5
        else "0.3-0.5"
        if p.sim >= 0.3
        else "<0.3"
    )


# ---------------------------------------------------------------------------
# Link kinds
# ---------------------------------------------------------------------------


def same_unit_evidence(p: Pair) -> bool:
    """Is a name agreement enough to call the pair one unit?"""
    return p.names is not None


def classify(p: Pair) -> str | None:
    """The pair's link kind, or None. Sets and returns ``p.kind``."""
    if p.verdict in ("same_text", "same_unit"):
        p.kind = "manual"
    elif p.verdict == "different_unit":
        p.kind = None
    elif p.identical:
        p.kind = "identical"
    elif (
        p.a.text
        and p.b.text
        and p.sim >= NEAR_DUPLICATE
        and (min(p.a.n_words, p.b.n_words) >= MIN_TEXT_WORDS or p.names)
    ):
        p.kind = "near_duplicate"
    elif same_unit_evidence(p):
        p.kind = "same_unit"
    else:
        p.kind = None
    return p.kind


# ---------------------------------------------------------------------------
# Groups
# ---------------------------------------------------------------------------


@dataclass
class Member:
    occ: Occurrence
    text_variant: int
    joined_by: str | None = None
    score: float | None = None
    relation: str | None = None
    same_scale: bool | None = None
    via: Occurrence | None = None


@dataclass
class Group:
    publisher: str
    kind: str  # 'same_text' | 'same_unit'
    anchor: Occurrence
    members: list[Member] = field(default_factory=list)

    @property
    def member_keys(self) -> set[tuple[str, str]]:
        return {m.occ.key for m in self.members}


class _Clusters:
    """Clusters that merge only when every member passes ``ok(anchor, m)``
    against the merged cluster's anchor, and no 'apart' pair spans them."""

    def __init__(self, items, anchor_key, ok, apart: set[frozenset]):
        self.of = {id(x): i for i, x in enumerate(items)}
        self.members = {i: [x] for i, x in enumerate(items)}
        self.anchor_key, self.ok, self.apart = anchor_key, ok, apart
        self.edges: list[tuple] = []  # (x, y, pair, kind) that merged clusters

    def find(self, x) -> int:
        return self.of[id(x)]

    def anchor(self, ms):
        return min(ms, key=self.anchor_key)

    def try_merge(self, x, y, pair, kind, check: bool = True) -> bool:
        cx, cy = self.find(x), self.find(y)
        if cx == cy:
            return False
        mx, my = self.members[cx], self.members[cy]
        if self.apart and any(
            frozenset((id(u), id(v))) in self.apart for u in mx for v in my
        ):
            return False
        merged = mx + my
        if check:
            a = self.anchor(merged)
            if not all(m is a or self.ok(a, m) for m in merged):
                return False
        keep, gone = (cx, cy) if len(mx) >= len(my) else (cy, cx)
        self.members[keep] = merged
        for m in self.members.pop(gone):
            self.of[id(m)] = keep
        self.edges.append((x, y, pair, kind))
        return True

    def clusters(self) -> list[list]:
        return list(self.members.values())


def build_groups(
    occs: Iterable[Occurrence],
    pairs: Iterable[Pair] | None = None,
    verdicts: Mapping[tuple, str] | None = None,
) -> list[Group]:
    """Groups of two or more occurrences, one publisher at a time.

    ``pairs`` defaults to :func:`candidate_pairs`. ``verdicts`` maps an
    ordered pair of occurrence keys ``(key_a, key_b)`` with key_a < key_b to
    'same_text', 'same_unit' or 'different_unit'; pairs that aren't
    neighbors are added for it.
    """
    occs = list(occs)
    by_key = {o.key: o for o in occs}
    pairs = list(candidate_pairs(occs) if pairs is None else pairs)
    verdicts = dict(verdicts or {})
    seen = {p.key: p for p in pairs}
    for (ka, kb), v in verdicts.items():
        if ka in by_key and kb in by_key and (ka, kb) not in seen:
            p = make_pair(by_key[ka], by_key[kb])
            seen[p.key] = p
            pairs.append(p)
    for p in pairs:
        p.verdict = verdicts.get(p.key)
        classify(p)

    groups: list[Group] = []
    by_pub: dict[str, list[Occurrence]] = defaultdict(list)
    for o in occs:
        by_pub[o.publisher].append(o)
    pairs_by_pub: dict[str, list[Pair]] = defaultdict(list)
    for p in pairs:
        if p.a.publisher == p.b.publisher:
            pairs_by_pub[p.a.publisher].append(p)
    for pub in sorted(by_pub):
        groups.extend(_publisher_groups(pub, by_pub[pub], pairs_by_pub.get(pub, [])))
    return groups


def named(var: list[Occurrence]) -> list[Occurrence]:
    """The members of a text variant that have a name."""
    return [o for o in var if o.name_keys or o.formal_chains]


def _link_order(p: Pair) -> tuple:
    return (p.kind != "manual", not p.identical, -p.sim, p.key)


def _publisher_groups(
    pub: str, occs: list[Occurrence], pairs: list[Pair]
) -> list[Group]:
    linked = [p for p in pairs if p.kind]
    if not linked:
        return []
    involved = {id(o) for p in linked for o in (p.a, p.b)}
    occs = sorted((o for o in occs if id(o) in involved), key=lambda o: o.key)

    # Pairs the variant stage must keep apart: a reviewer said 'different_unit'
    # or 'same_unit' (one unit, but not one text).
    apart_text = {
        frozenset((id(p.a), id(p.b)))
        for p in pairs
        if p.verdict in ("different_unit", "same_unit")
    }

    # 1. Text variants.
    sims: dict[tuple[int, int], float] = {}

    def text_ok(anchor: Occurrence, m: Occurrence) -> bool:
        k = (id(anchor), id(m))
        if k not in sims:
            sims[k] = (
                1.0
                if anchor.key_text == m.key_text
                else similarity(anchor.grams, m.grams)
            )
        return sims[k] >= VARIANT_ANCHOR_MIN

    v = _Clusters(occs, anchor_order, text_ok, apart_text)
    for p in sorted(
        (
            p
            for p in linked
            if p.kind in TEXT_KINDS or (p.kind == "manual" and p.verdict == "same_text")
        ),
        key=_link_order,
    ):
        v.try_merge(p.a, p.b, p, p.kind, check=p.kind != "manual")
    variants = [sorted(c, key=anchor_order) for c in v.clusters()]
    variant_of = {id(o): i for i, c in enumerate(variants) for o in c}

    # 2. Groups of variants, through same-unit links (or text links whose
    # variant merge failed the anchor check, when the names agree).
    def names_ok(anchor: list[Occurrence], var: list[Occurrence]) -> bool:
        # Every name against every name. A variant's members share a text
        # but can carry different names (AZGS DGM-137 has DGM-138's 'very
        # high old' text under DGM-139's name 'old'); if any one name were
        # enough, such a variant would bridge two different units.
        na, nb = named(anchor), named(var)
        return bool(na and nb) and all(names_agree(x, y) for x in na for y in nb)

    def variant_order(var: list[Occurrence]) -> tuple:
        return (-len(var), anchor_order(var[0]))

    apart_variants = {
        frozenset(
            (id(variants[variant_of[id(p.a)]]), id(variants[variant_of[id(p.b)]]))
        )
        for p in pairs
        if p.verdict == "different_unit"
        and id(p.a) in variant_of
        and id(p.b) in variant_of
    }
    g = _Clusters(variants, variant_order, names_ok, apart_variants)
    for p in sorted(linked, key=_link_order):
        va, vb = variant_of[id(p.a)], variant_of[id(p.b)]
        if va == vb:
            continue
        if p.kind == "manual":
            g.try_merge(variants[va], variants[vb], p, "manual", check=False)
        elif p.kind == "same_unit" or (p.kind in TEXT_KINDS and p.names):
            g.try_merge(variants[va], variants[vb], p, "same_unit")

    out = []
    edges_by_occ: dict[int, list[tuple]] = defaultdict(list)
    for x, y, p, kind in v.edges:
        edges_by_occ[id(x)].append((y, p, kind))
        edges_by_occ[id(y)].append((x, p, kind))
    for x, y, p, kind in g.edges:  # x, y are variants; the link is between p.a and p.b
        edges_by_occ[id(p.a)].append((p.b, p, kind))
        edges_by_occ[id(p.b)].append((p.a, p, kind))
    for cluster in g.clusters():
        n = sum(len(var) for var in cluster)
        if n < 2:
            continue
        cluster.sort(key=variant_order)
        anchor = cluster[0][0]
        number = {id(o): i for i, var in enumerate(cluster, 1) for o in var}
        group = Group(pub, "same_text" if len(cluster) == 1 else "same_unit", anchor)
        # Spanning tree from the anchor over the links that merged clusters.
        done = {id(anchor)}
        group.members.append(Member(anchor, 1))
        queue = [anchor]
        while queue:
            x = queue.pop(0)
            for y, p, kind in sorted(
                edges_by_occ[id(x)], key=lambda e: _link_order(e[1])
            ):
                if id(y) in done or id(y) not in number:
                    continue
                done.add(id(y))
                group.members.append(
                    Member(y, number[id(y)], kind, p.sim, p.relation, p.same_scale, x)
                )
                queue.append(y)
        assert len(group.members) == n, (pub, anchor.key, len(group.members), n)
        out.append(group)
    return out
