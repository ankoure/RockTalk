"""Stratified-sample quotas and the seeded draw (rocktalk/sampling.py).
harmonize's, borrow_descriptions', canonical_units' and group_units' own
tests cover their samples."""

from sampling import allocate, allocate_shares, draw

SIZES = {"a": 50, "b": 30, "c": 15, "d": 4, "e": 1, "empty": 0}


def test_allocate_never_exceeds_n_or_a_stratum():
    for n in range(0, 110):
        q = allocate(SIZES, n)
        assert sum(q.values()) == min(n, 100), n
        assert all(0 <= q[k] <= SIZES[k] for k in SIZES), n


def test_allocate_with_fewer_places_than_strata():
    # One each to the largest; it used to give every stratum one (5 for n = 3).
    assert allocate(SIZES, 3) == {"a": 1, "b": 1, "c": 1, "d": 0, "e": 0, "empty": 0}
    ties = {"x": 2, "w": 2, "v": 9}  # x and w tie: the first key wins
    assert allocate(ties, 2) == {"x": 0, "w": 1, "v": 1}


def test_allocate_from_one_each_upwards():
    assert allocate(SIZES, 10) == {"a": 4, "b": 2, "c": 2, "d": 1, "e": 1, "empty": 0}
    assert allocate(SIZES, 37) == {"a": 17, "b": 11, "c": 6, "d": 2, "e": 1, "empty": 0}


def test_allocate_shares_passes_a_short_strata_share_on():
    shares = {"ocr": 0.3, "pdf": 0.5, "structured": 0.2}
    q = allocate_shares({"ocr": 2, "pdf": 100, "structured": 100}, 25, shares)
    assert q == {"ocr": 2, "pdf": 17, "structured": 6}


def test_draw_takes_the_quota_whatever_the_order():
    strata = {"b": list(range(20)), "a": list(range(100, 110)), "c": [7]}
    quota = {"a": 3, "b": 5}
    picked = draw(strata, quota, seed=4)
    assert list(picked) == ["a", "b", "c"]  # strata in key order
    assert [len(v) for v in picked.values()] == [3, 5, 0]  # no quota, none
    assert set(picked["a"]) <= set(strata["a"]) and len(set(picked["b"])) == 5
    shuffled = {k: list(reversed(v)) for k, v in strata.items()}
    assert draw(shuffled, quota, seed=4) == picked
    assert draw(strata, quota, seed=5) != picked


def test_draw_sorts_by_key():
    rows = [{"id": i, "n": -i} for i in range(30)]
    by_id = draw({"s": rows}, {"s": 4}, seed=1, key=lambda r: r["id"])
    by_n = draw({"s": rows}, {"s": 4}, seed=1, key=lambda r: r["n"])
    assert by_id != by_n  # the same positions in a different order
