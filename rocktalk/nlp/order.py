"""The labelling order: tiers, priority and import batches (#245).

Every distinct text gets a ``tier`` and a ``priority`` (1 is labelled first):

1. ``gold``: 150 texts, labelled blind (no suggestions), to score everything
   else (#235).
2. ``core``: 2,000 texts, one per near-duplicate cluster, sampled to match
   the corpus by description source, length, region and publisher. It's in
   random order, so wherever labelling stops inside it, what's done is still
   a fair sample.
3. ``queue``: every other cluster's representative, in batches of about
   2,000. A batch takes first what the model in the loop is least sure of
   (once it exists), texts from sources with fewer than 300 labels so far,
   and texts whose rule suggestions mention a thickness or a hazard. Texts a
   public release can't carry (``public`` false, #233) come last, so the
   public dataset (#243) grows as fast as it can.
4. ``sibling``: the other members of each cluster, last. Each gets the
   labelled member's spans as a ``sibling-transfer`` suggestion.

Gold, core and queue texts are each their cluster's representative: the
member used by the most map units, then from the most trusted source.

A batch holds one pre-annotator's suggestions only. Label Studio shows the
predictions whose ``model_version`` is the project's model version, so the
project's prediction setting must name the batch's pre-annotator when the
batch is imported. Every batch after the core also re-labels 2% of earlier
labelled tasks blind (``tier`` ``relabel``, ``relabel_of``), to catch drift and
measure how much the suggestions pull labels.
"""

from __future__ import annotations

import heapq
import random
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable

from nlp import terms

GOLD_N = 150
CORE_N = 2000
BATCH_N = 2000
RELABEL_SHARE = 0.02
TIERS = ("gold", "core", "queue", "sibling")
LENGTH_EDGES = (150, 400, 1000, 2500)
SOURCE_RANK = {
    "gems_dmu": 0,
    "lookup_table": 1,
    "attribute": 2,
    "fgdc_metadata": 3,
    "pdf_text": 4,
    "doc_text": 4,
    "manual": 4,
    "llm_extracted": 5,
    "pdf_ocr": 6,
}

# Queue scores. A text's score is UNCERTAINTY_W * the model's uncertainty (0-1)
# + HINT_W if its rule suggestions hold a THICKNESS or HAZARD span
# + RARE_W * its source's shortfall: max(0, 1 - labelled / RARE_TARGET), where
# ``labelled`` counts the source's texts labelled so far and picked earlier in
# the batch. A source stops being "rare" once it has RARE_TARGET labels.
UNCERTAINTY_W = 1.0
HINT_W = 0.3
RARE_W = 1.0
RARE_TARGET = 300


def length_bucket(n: int) -> str:
    lo = 0
    for hi in LENGTH_EDGES:
        if n < hi:
            return f"{lo}-{hi - 1}"
        lo = hi
    return f"{lo}+"


def region(
    minx: float | None, miny: float | None, maxx: float | None, maxy: float | None
) -> str:
    """A coarse region from the dataset's bbox centre."""
    if None in (minx, miny, maxx, maxy):
        return "unknown"
    x, y = (minx + maxx) / 2, (miny + maxy) / 2
    if y > 51 and x < -129:
        return "alaska"
    if y < 24 and x > -85:
        return "caribbean"  # Puerto Rico and the US Virgin Islands
    if x < -140 or y < 24:
        return "pacific"
    if x < -115:
        return "west"
    if x < -102:
        return "mountain"
    if x < -87:
        return "central"
    return "east"


def _d(t: dict) -> dict:
    return t.get("data", t)


def is_public(t: dict) -> bool:
    """May the task's text go in a public release (#233)? ``data.public``, which
    ``ls_tasks.py`` sets from the class and the publisher's ``dataset_use``. A
    plan written before that field existed falls back to the class alone, so
    a restricted text whose publisher permits use counts as not public there."""
    d = _d(t)
    if "public" in d:
        return bool(d["public"])
    return terms.is_public(d.get("terms_class"), None)


def representatives(tasks: Iterable[dict]) -> set[str]:
    """The text_id standing for each cluster."""
    best: dict[str, tuple] = {}
    for t in tasks:
        d = _d(t)
        key = (
            -len(d.get("unit_ids") or ()),
            SOURCE_RANK.get(d["description_source"], 9),
            d["text_id"],
        )
        cur = best.get(d["cluster_id"])
        if cur is None or key < cur:
            best[d["cluster_id"]] = key
    return {k[2] for k in best.values()}


def systematic_sample(
    pop: list[dict], n: int, sort_key: Callable[[dict], tuple], rng: random.Random
) -> list[dict]:
    """``n`` items spread evenly over ``pop`` sorted by ``sort_key``: a proportional
    sample on every key at once (implicit stratification)."""
    if n >= len(pop):
        return list(pop)
    jitter = {id(t): rng.random() for t in pop}
    ordered = sorted(pop, key=lambda t: (*sort_key(t), jitter[id(t)]))
    step = len(ordered) / n
    start = rng.random() * step
    return [ordered[int(start + i * step)] for i in range(n)]


def _strata(t: dict) -> tuple:
    d = _d(t)
    return (
        d["description_source"],
        d["length_bucket"],
        d["region"],
        d.get("publisher") or "",
    )


def _gold_strata(t: dict) -> tuple:
    d = _d(t)
    return (d["description_source"], d["length_bucket"], d.get("publisher") or "")


def shortfall(labelled: int) -> float:
    return max(0.0, 1 - labelled / RARE_TARGET)


def queue_order(
    tasks: list[dict],
    labelled_by_source: Counter,
    rng: random.Random,
    uncertainty: dict[str, float] | None = None,
    public_first: bool = True,
) -> list[dict]:
    """``tasks`` in queue order: greedy on the score above, with each pick
    counting toward its source's labels."""
    uncertainty = uncertainty or {}

    def base(t: dict) -> float:
        d = _d(t)
        return (
            UNCERTAINTY_W * uncertainty.get(d["text_id"], 0.0)
            + HINT_W * bool(d.get("hint"))
            + 1e-6 * rng.random()
        )

    def greedy(part: list[dict], counts: Counter) -> list[dict]:
        by_source: dict[str, list] = defaultdict(list)
        for t in part:
            heapq.heappush(
                by_source[_d(t)["description_source"]], (-base(t), _d(t)["text_id"], t)
            )
        out = []
        while by_source:
            src = max(
                by_source,
                key=lambda s: -by_source[s][0][0] + RARE_W * shortfall(counts[s]),
            )
            out.append(heapq.heappop(by_source[src])[2])
            counts[src] += 1
            if not by_source[src]:
                del by_source[src]
        return out

    counts = Counter(labelled_by_source)
    if not public_first:
        return greedy(tasks, counts)
    public, private = [], []
    for t in tasks:
        (public if is_public(t) else private).append(t)
    return greedy(public, counts) + greedy(private, counts)


def assign(
    tasks: list[dict],
    seed: int = 1,
    n_gold: int = GOLD_N,
    n_core: int = CORE_N,
    fixed: dict[str, str] | None = None,
    gold_ids: Iterable[str] = (),
    public_first: bool = True,
) -> Counter:
    """Set ``tier`` and ``priority`` on every task's data.

    ``fixed`` (text_id -> tier) keeps the tier of texts already imported into
    Label Studio. ``gold_ids`` are drawn into gold first (#12's sample).
    """
    rng = random.Random(seed)
    fixed = dict(fixed or {})
    by_id = {_d(t)["text_id"]: t for t in tasks}
    reps = representatives(tasks)
    tier: dict[str, str] = {k: v for k, v in fixed.items() if k in by_id}
    taken_clusters = {
        _d(by_id[k])["cluster_id"] for k, v in tier.items() if v in ("gold", "core")
    }

    def free_reps() -> list[dict]:
        return [
            by_id[k]
            for k in sorted(reps)
            if k not in tier and _d(by_id[k])["cluster_id"] not in taken_clusters
        ]

    gold = [k for k, v in tier.items() if v == "gold"]
    for k in gold_ids:
        if k in by_id and k not in tier and len(gold) < n_gold:
            tier[k] = "gold"
            gold.append(k)
            taken_clusters.add(_d(by_id[k])["cluster_id"])
    if len(gold) < n_gold:
        for t in systematic_sample(free_reps(), n_gold - len(gold), _gold_strata, rng):
            tier[_d(t)["text_id"]] = "gold"
            taken_clusters.add(_d(t)["cluster_id"])
    n_have = sum(v == "core" for v in tier.values())
    if n_have < n_core:
        for t in systematic_sample(free_reps(), n_core - n_have, _strata, rng):
            tier[_d(t)["text_id"]] = "core"
            taken_clusters.add(_d(t)["cluster_id"])
    for k in reps:
        tier.setdefault(
            k, "sibling" if _d(by_id[k])["cluster_id"] in taken_clusters else "queue"
        )
    for k in by_id:
        tier.setdefault(k, "sibling")

    # Priority: gold, then core (random order), then the queue, then siblings
    # after their cluster's representative.
    def ids(name: str) -> list[str]:
        return sorted(k for k, v in tier.items() if v == name)

    ordered = ids("gold")
    rng.shuffle(ordered)
    core = ids("core")
    rng.shuffle(core)
    ordered += core
    labelled = Counter(_d(by_id[k])["description_source"] for k in ordered)
    ordered += [
        _d(t)["text_id"]
        for t in queue_order(
            [by_id[k] for k in ids("queue")], labelled, rng, public_first=public_first
        )
    ]
    rank = {k: i for i, k in enumerate(ordered)}
    first_in_cluster: dict[str, int] = {}
    for k in ordered:
        first_in_cluster.setdefault(_d(by_id[k])["cluster_id"], rank[k])
    ordered += sorted(
        ids("sibling"),
        key=lambda k: (
            first_in_cluster.get(_d(by_id[k])["cluster_id"], len(ordered)),
            k,
        ),
    )
    for i, k in enumerate(ordered, start=1):
        _d(by_id[k]).update(tier=tier[k], priority=i)
    return Counter(tier.values())


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------


def next_batch(
    plan: list[dict],
    exported: list[dict],
    n: int = BATCH_N,
    seed: int = 1,
    uncertainty: dict[str, float] | None = None,
    only: set[str] | None = None,
    tier: str | None = None,
    public_first: bool = True,
) -> tuple[str, list[dict], list[dict]]:
    """The next batch to import: (tier, plan tasks in order, tasks to re-label blind).

    ``exported`` is Label Studio's export (every task imported so far, with
    its annotations). The batch comes from the first tier with tasks not yet
    imported, or from ``tier``. ``only`` limits it to texts that have the
    pre-annotator's predictions (the model in the loop), and ``uncertainty``
    orders the queue.
    """
    from nlp.ls_export import final_annotation

    rng = random.Random(seed)
    imported, done, labelled_src = set(), set(), Counter()
    relabelled = {_d(t).get("relabel_of") for t in exported if _d(t).get("relabel_of")}
    done_tasks = []
    for t in exported:
        d = _d(t)
        if d.get("relabel_of"):
            continue
        imported.add(d["text_id"])
        if final_annotation(t) is not None:
            done.add(d["text_id"])
            labelled_src[d["description_source"]] += 1
            done_tasks.append(t)
    waiting = [t for t in plan if _d(t)["text_id"] not in imported]
    if tier is None:
        tier = next(
            (x for x in TIERS if any(_d(t)["tier"] == x for t in waiting)), None
        )
        if tier is None:
            return "done", [], []
    pool = [
        t
        for t in waiting
        if _d(t)["tier"] == tier and (only is None or _d(t)["text_id"] in only)
    ]
    if tier == "gold":
        batch = sorted(pool, key=lambda t: _d(t)["priority"])
    elif tier == "queue":
        batch = queue_order(pool, labelled_src, rng, uncertainty, public_first)[:n]
    elif tier == "sibling":
        clusters = {_d(t)["cluster_id"] for t in plan if _d(t)["text_id"] in done}
        batch = sorted(
            (t for t in pool if _d(t)["cluster_id"] in clusters),
            key=lambda t: _d(t)["priority"],
        )[:n]
    else:
        batch = sorted(pool, key=lambda t: _d(t)["priority"])[:n]

    relabel: list[dict] = []
    if tier != "gold" and batch:
        cands = [
            t
            for t in done_tasks
            if _d(t).get("tier") != "gold" and _d(t)["text_id"] not in relabelled
        ]
        k = min(len(cands), round(RELABEL_SHARE * len(batch)))
        relabel = rng.sample(cands, k) if k else []
    return tier, batch, relabel
