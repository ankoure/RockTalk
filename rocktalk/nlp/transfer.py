"""Sibling transfer: copy a labelled text's spans onto its near-duplicates (#245).

Neighbouring sheets from one publisher often carry the same description,
with small edits. Once one text of a near-duplicate cluster is labelled,
each sibling gets that annotation as a ``sibling-transfer`` prediction:

* The two texts are aligned character by character (``difflib``). A span
  moves to its sibling when both its ends fall in matched text and the
  sibling's text there is the same after case and whitespace. A span whose
  text was edited is dropped, so a changed number is never copied
  ("5 m thick" -> "8 m thick").
* A span the alignment can't place is placed anyway when its text occurs
  exactly once in each text (a reordered sentence).
* Per-span choices move with their span; a relation moves when both its ends
  do.
* The document's GeoMaterial is copied. Flags and the note are not: they're
  about that one row.

The source is the labelled member of the cluster most like the sibling.

:data:`MIN_SIM` is the lowest similarity at which a transfer is worth
showing: below it the alignment places too little of the annotation for the
suggestion to save clicks, so :func:`best_source` callers show the sibling
nothing instead.
"""

from __future__ import annotations

import difflib
import re
from bisect import bisect_right
from dataclasses import dataclass

from nlp.ls_export import Labels, Region

MODEL_VERSION = "sibling-transfer"
MIN_SIM = 0.8
_WS = re.compile(r"\s+")


def _norm(s: str) -> str:
    return _WS.sub(" ", s).strip().casefold()


@dataclass
class Transfer:
    labels: Labels
    kept: int
    dropped: int
    similarity: float  # difflib ratio of the two texts

    @property
    def share_kept(self) -> float:
        total = self.kept + self.dropped
        return self.kept / total if total else 1.0


class _OffsetMap:
    """Maps character offsets of ``a`` into ``b`` through the matched blocks."""

    def __init__(self, a: str, b: str):
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        self.blocks = [blk for blk in sm.get_matching_blocks() if blk.size]
        self.starts = [blk.a for blk in self.blocks]
        self.ratio = sm.ratio()

    def __call__(self, pos: int) -> int | None:
        i = bisect_right(self.starts, pos) - 1
        if i < 0:
            return None
        blk = self.blocks[i]
        return blk.b + (pos - blk.a) if pos < blk.a + blk.size else None


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _place(
    region: Region, src: str, dst: str, mapping: _OffsetMap
) -> tuple[int, int] | None:
    s, e = mapping(region.start), mapping(region.end - 1)
    if (
        s is not None
        and e is not None
        and e >= s
        and _norm(dst[s : e + 1]) == _norm(src[region.start : region.end])
    ):
        return s, e + 1
    piece = src[region.start : region.end]
    if piece and src.count(piece) == 1 and dst.count(piece) == 1:
        i = dst.index(piece)
        return i, i + len(piece)
    return None


def transfer(src_text: str, src: Labels, dst_text: str) -> Transfer:
    """``src``'s labels on ``src_text`` carried over to ``dst_text``."""
    mapping = _OffsetMap(src_text, dst_text)
    regions: list[Region] = []
    new_id: dict[str, str] = {}
    taken: set[tuple[int, int, str]] = set()
    dropped = 0
    for r in src.regions:
        where = _place(r, src_text, dst_text, mapping)
        if where is None or (*where, r.label) in taken:
            dropped += 1
            continue
        taken.add((*where, r.label))
        new_id[r.id] = f"st{len(regions)}"
        regions.append(
            Region(
                new_id[r.id],
                r.label,
                where[0],
                where[1],
                dst_text[where[0] : where[1]],
                dict(r.choices),
            )
        )
    relations = [
        (new_id[a], new_id[b]) for a, b in src.relations if a in new_id and b in new_id
    ]
    labels = Labels(regions=regions, relations=relations, geomaterial=src.geomaterial)
    return Transfer(
        labels, kept=len(regions), dropped=dropped, similarity=mapping.ratio
    )


def best_source(
    dst_text: str, candidates: list[tuple[str, str]]
) -> tuple[str, float] | None:
    """The candidate (key, text) most like ``dst_text``, with its similarity.
    Below :data:`MIN_SIM` the caller shows no suggestion."""
    best = None
    for key, text in candidates:
        sm = difflib.SequenceMatcher(None, text, dst_text, autojunk=False)
        if best is not None and sm.quick_ratio() <= best[1]:
            continue
        r = sm.ratio()
        if best is None or r > best[1]:
            best = (key, r)
    return best
