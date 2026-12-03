"""Near-duplicate clusters of description texts (#234, #245).

Texts are compared as sets of word 5-grams, after :func:`unit_grouping.norm_text`
(case, quotes, dashes, line-break hyphens, whitespace). MinHash with
locality-sensitive hashing finds candidate pairs, and each candidate is
checked with the exact Jaccard similarity. Pairs at or above
:data:`THRESHOLD` join a cluster, and so do the texts of one #220 unit group
(``unit_group_member``), whatever their similarity.

#220's text variants (``unit_group_member``) give candidate pairs of their
own, checked by containment instead: the share of the shorter text's
5-grams found in the longer one. That links a description cut at 254
characters (a shapefile field) to the full text, which Jaccard misses, and
leaves out the names and headings some variants hold ("Gravel one",
"Williams Fork Formation"), which are too short to contain anything.

A cluster's id is its smallest member key, so it stays the same while its
membership does.

This is the interim clustering for the labelling order (#245). #234's corpus
build makes the clusters its splits use; when it exists, the plan reads them
from there instead.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

import numpy as np

from units.unit_grouping import norm_text, text_key

NGRAM = 5
NUM_PERM = 120
BANDS = 20  # 20 bands of 6 rows: a pair at Jaccard 0.8 is a candidate 99.8% of the time
THRESHOLD = 0.8
CONTAINMENT = 0.8  # #220 candidates: share of the shorter text's 5-grams in the longer
MIN_SHINGLES = 5  # ... and the shorter text has at least this many (9 words)
_PRIME = np.uint64((1 << 61) - 1)


def shingles(text: str, n: int = NGRAM) -> frozenset[int]:
    """64-bit hashes of the text's word n-grams (the whole text if it has fewer words)."""
    words = text_key(norm_text(text)).split()
    grams = [" ".join(words[i : i + n]) for i in range(max(len(words) - n + 1, 1))]
    return frozenset(
        int.from_bytes(hashlib.blake2b(g.encode(), digest_size=8).digest(), "little")
        for g in grams
        if g
    )


def jaccard(a: frozenset[int], b: frozenset[int]) -> float:
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def containment(a: frozenset[int], b: frozenset[int]) -> float:
    """Share of the smaller set found in the larger."""
    small = min(len(a), len(b))
    return len(a & b) / small if small else 0.0


def signatures(
    sets: list[frozenset[int]], num_perm: int = NUM_PERM, seed: int = 1
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    a = rng.integers(1, int(_PRIME), size=num_perm, dtype=np.uint64)
    b = rng.integers(0, int(_PRIME), size=num_perm, dtype=np.uint64)
    out = np.full((len(sets), num_perm), np.iinfo(np.uint64).max, dtype=np.uint64)
    with np.errstate(over="ignore"):
        for i, s in enumerate(sets):
            if s:
                h = np.fromiter(s, dtype=np.uint64, count=len(s))[:, None]
                out[i] = ((h * a + b) % _PRIME).min(axis=0)
    return out


def candidate_pairs(sigs: np.ndarray, bands: int = BANDS) -> set[tuple[int, int]]:
    rows = sigs.shape[1] // bands
    pairs: set[tuple[int, int]] = set()
    for band in range(bands):
        buckets: dict[bytes, list[int]] = {}
        chunk = np.ascontiguousarray(sigs[:, band * rows : (band + 1) * rows])
        for i in range(len(chunk)):
            buckets.setdefault(chunk[i].tobytes(), []).append(i)
        for members in buckets.values():
            for x in range(len(members)):
                for y in range(x + 1, len(members)):
                    pairs.add((members[x], members[y]))
    return pairs


class _UnionFind:
    def __init__(self, keys: Iterable[str]):
        self.parent = {k: k for k in keys}

    def find(self, k: str) -> str:
        root = k
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[k] != root:
            self.parent[k], k = root, self.parent[k]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def clusters(
    texts: dict[str, str],
    candidates: Iterable[Iterable[str]] = (),
    groups: Iterable[Iterable[str]] = (),
    threshold: float = THRESHOLD,
    seed: int = 1,
) -> tuple[dict[str, str], dict[str, list[tuple[str, float]]]]:
    """Cluster ``texts`` (key -> text).

    Returns key -> cluster id, and key -> its near-duplicate neighbours with
    their similarity (Jaccard, or containment for a ``candidates`` pair).
    ``candidates`` are sets of keys whose pairs are checked by containment
    (#220's text variants). ``groups`` are sets of keys that belong together
    whatever their text.
    """
    keys = sorted(texts)
    sets = [shingles(texts[k]) for k in keys]
    sigs = signatures(sets, seed=seed)
    uf = _UnionFind(keys)
    edges: dict[str, list[tuple[str, float]]] = {k: [] for k in keys}
    for i, j in candidate_pairs(sigs):
        sim = jaccard(sets[i], sets[j])
        if sim >= threshold:
            uf.union(keys[i], keys[j])
            edges[keys[i]].append((keys[j], sim))
            edges[keys[j]].append((keys[i], sim))
    index = {k: i for i, k in enumerate(keys)}
    for cand in candidates:
        members = sorted(index[k] for k in set(cand) if k in index)
        for x, i in enumerate(members):
            for j in members[x + 1 :]:
                a, b = sets[i], sets[j]
                if min(len(a), len(b)) < MIN_SHINGLES or uf.find(keys[i]) == uf.find(
                    keys[j]
                ):
                    continue
                c = containment(a, b)
                if c >= CONTAINMENT:
                    uf.union(keys[i], keys[j])
                    edges[keys[i]].append((keys[j], c))
                    edges[keys[j]].append((keys[i], c))
    for group in groups:
        members = [k for k in group if k in uf.parent]
        for k in members[1:]:
            uf.union(members[0], k)
    return {k: uf.find(k) for k in keys}, edges
