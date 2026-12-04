"""Stratified samples for hand checks: how many to take from each stratum,
and a seeded draw of that many.

A caller buckets its rows into strata, computes a quota with ``allocate``
(proportional, every stratum seen) or ``allocate_shares`` (fixed shares),
or its own rule, then calls ``draw``. Used by ``harmonize/evaluate.py``,
``units/borrow_descriptions.py``, ``units/canonical_units.py`` and
``units/group_units.py``.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from typing import Any


def allocate(sizes: Mapping[Any, int], n: int) -> dict[Any, int]:
    """At least one per stratum, the rest proportional (largest remainder).
    With fewer places than strata, one each to the largest (ties by key)."""
    n = min(n, sum(sizes.values()))
    out = dict.fromkeys(sizes, 0)
    for k in sorted((k for k in sizes if sizes[k]), key=lambda k: (-sizes[k], k))[:n]:
        out[k] = 1
    left = n - sum(out.values())
    if left <= 0:
        return out
    room = {k: sizes[k] - out[k] for k in sizes}
    total = sum(room.values())
    quotas = {k: left * r / total for k, r in room.items()} if total else {}
    for k, q in quotas.items():
        out[k] += min(int(q), room[k])
    left = n - sum(out.values())
    for k in sorted(quotas, key=lambda k: quotas[k] - int(quotas[k]), reverse=True):
        if left <= 0:
            break
        if out[k] < sizes[k]:
            out[k] += 1
            left -= 1
    return out


def allocate_shares(
    sizes: dict[str, int], n: int, shares: dict[str, float]
) -> dict[str, int]:
    """``shares`` of n per stratum (largest remainder). A stratum too small
    for its share gives the rest to the others, in proportion to theirs."""
    keys = [k for k in shares if sizes.get(k)]
    out = {k: 0 for k in keys}
    left = min(n, sum(sizes[k] for k in keys))
    while left > 0:
        room = [k for k in keys if out[k] < sizes[k]]
        total = sum(shares[k] for k in room)
        quotas = {k: left * shares[k] / total for k in room}
        add = {k: min(int(q), sizes[k] - out[k]) for k, q in quotas.items()}
        if not any(add.values()):
            for k in sorted(
                room, key=lambda k: quotas[k] - int(quotas[k]), reverse=True
            )[:left]:
                out[k] += 1
            break
        for k, a in add.items():
            out[k] += a
        left -= sum(add.values())
    return out


def draw(
    strata: Mapping[Any, Sequence],
    quota: Mapping[Any, int],
    seed: int,
    key: Callable[[Any], Any] | None = None,
) -> dict[Any, list]:
    """``quota[k]`` members of each stratum ``k`` (none without a quota), drawn
    with one RNG seeded with ``seed``, strata in key order. Each stratum is
    sorted by ``key`` first, so a seed draws the same members whatever order
    they came in."""
    rng = random.Random(seed)
    return {
        k: rng.sample(sorted(strata[k], key=key), quota.get(k, 0))
        for k in sorted(strata)
    }
