"""The labelling plan (#245): near-duplicate clusters, sibling transfer, task
order and batches, checks and acceptance. No DB, no network."""

from __future__ import annotations

import json
import random
from collections import Counter

import pytest

from nlp import ls_tasks
from nlp import labelstudio as LS
from nlp import ls_checks as C
from nlp import ls_export as X
from nlp import ls_progress as P
from nlp import near_dup, order as O
from nlp import rules as R
from nlp import transfer as T

QTDL = (
    "Unconsolidated, little-weathered gravel and sand flanking Little Washougal River; as much as "
    "5 m thick. Gravel is poorly sorted, composed of subangular to well-rounded clasts derived from "
    "Tertiary volcanic and granitic rocks of Cascade Range, Columbia River Basalt Group, and "
    "Troutdale Formation."
)
DAKOTA = (
    "Fluvial, deltaic, and marginal marine deposits composed of light-gray and tan sandstone, "
    "carbonaceous shale, shaly sandstone, coal, and chert-pebble conglomerate. The lower part "
    "includes the Lytle Sandstone, a white, fine- to coarse-grained sandstone with variegated clay "
    "and pebbly beds (approximately 11 m thick), and the Glencairn Shale, which consists of "
    "olive-brown thin-bedded sandstone, gray and black shale, and clay (approximately 7.5 m thick). "
    "Total thickness of the Dakota Group ranges from 53 to 70 m (Taylor, 1975)."
)


def rules_labels(text: str, geomaterial: str | None = None) -> X.Labels:
    return X.parse_result(
        LS.prediction(R.suggest(text), "rules-v1", geomaterial)["result"]
    )


# ---------------------------------------------------------------------------
# Near-duplicate clusters
# ---------------------------------------------------------------------------


def test_near_duplicates_cluster_and_different_texts_do_not():
    texts = {
        "a": QTDL,
        "b": QTDL.replace(
            "Little Washougal River", "Little  Washougal river"
        ),  # case, spacing
        "c": DAKOTA,
        "d": "Alluvium",
    }
    cluster, edges = near_dup.clusters(texts)
    assert cluster["a"] == cluster["b"] == "a"
    assert len({cluster["a"], cluster["c"], cluster["d"]}) == 3
    assert edges["a"][0][0] == "b" and edges["a"][0][1] >= near_dup.THRESHOLD


def test_candidates_link_a_truncated_copy_but_not_a_name():
    texts = {"full": DAKOTA, "cut": DAKOTA[:254], "name": "Dakota Group"}
    assert len(set(near_dup.clusters(texts)[0].values())) == 3  # Jaccard alone: apart
    cluster, _ = near_dup.clusters(texts, candidates=[{"full", "cut", "name"}])
    assert cluster["full"] == cluster["cut"]
    assert cluster["name"] == "name"


def test_groups_join_whatever_the_text():
    cluster, _ = near_dup.clusters({"x": QTDL, "y": DAKOTA}, groups=[{"x", "y"}])
    assert cluster["x"] == cluster["y"]


# ---------------------------------------------------------------------------
# Label Studio results
# ---------------------------------------------------------------------------


def test_parse_result_round_trips_a_prediction():
    pred = LS.prediction(R.suggest(DAKOTA), "rules-v1", "Sandstone", ["fields swapped"])
    labels = X.parse_result(pred["result"])
    assert labels.geomaterial[-1] == "Sandstone"
    assert labels.flags == ("fields swapped",)
    assert labels.relations  # Dakota's member thicknesses
    again = X.parse_result(X.to_result(labels))
    assert again == labels
    for r in labels.regions:
        assert DAKOTA[r.start : r.end] == r.text


def test_final_annotation_skips_cancelled_and_takes_latest():
    task = {
        "annotations": [
            {"id": 1, "result": [], "updated_at": "2027-06-01T10:00:00Z"},
            {"id": 2, "result": [], "updated_at": "2027-06-02T10:00:00Z"},
            {
                "id": 3,
                "result": [],
                "updated_at": "2027-06-03T10:00:00Z",
                "was_cancelled": True,
            },
        ]
    }
    assert X.final_annotation(task)["id"] == 2
    assert X.final_annotation({"annotations": []}) is None


# ---------------------------------------------------------------------------
# Sibling transfer
# ---------------------------------------------------------------------------


def test_transfer_keeps_unchanged_spans_and_drops_edited_ones():
    src = rules_labels(QTDL, "Sand and gravel of unspecified origin")
    src.flags = ("fields swapped",)
    dst_text = QTDL.replace("as much as 5 m thick", "as much as 8 m thick").replace(
        "Unconsolidated", "Loose"
    )
    tr = T.transfer(QTDL, src, dst_text)
    got = {(r.label, r.text) for r in tr.labels.regions}
    assert ("THICKNESS", "as much as 8 m thick") not in got
    assert not any(r.label == "THICKNESS" for r in tr.labels.regions)
    assert not any(r.label == "CONSOLIDATION" for r in tr.labels.regions)
    assert any(r.label == "CLAST" for r in tr.labels.regions)
    assert tr.dropped == 2 and tr.kept == len(src.regions) - 2
    for r in tr.labels.regions:
        assert dst_text[r.start : r.end] == r.text
    lith = next(r for r in tr.labels.regions if r.label == "LITHOLOGY")
    assert lith.choices.get("role") == ("dominant",)
    assert tr.labels.geomaterial[-1] == "Sand and gravel of unspecified origin"
    assert tr.labels.flags == ()  # flags are about the one row


def test_transfer_places_a_moved_sentence_and_keeps_relations():
    src = rules_labels(DAKOTA)
    first, rest = DAKOTA.split(". ", 1)
    dst = rest + " " + first + "."
    tr = T.transfer(DAKOTA, src, dst)
    assert tr.labels.relations and len(tr.labels.relations) == len(src.relations)
    by_id = {r.id: r for r in tr.labels.regions}
    for a, b in tr.labels.relations:
        assert by_id[a].label == "THICKNESS" and by_id[b].label == "PART"
    assert any(
        r.label == "DEPOSITION" and r.text.startswith("Fluvial")
        for r in tr.labels.regions
    )


def test_transfer_onto_a_truncated_copy():
    src = rules_labels(DAKOTA)
    cut = DAKOTA[:254]
    tr = T.transfer(DAKOTA, src, cut)
    assert all(
        r.end <= len(cut) and cut[r.start : r.end] == r.text for r in tr.labels.regions
    )
    assert tr.kept == sum(1 for r in src.regions if r.end <= 254)


def test_best_source_picks_the_most_similar():
    best = T.best_source(QTDL, [("dak", DAKOTA), ("near", QTDL.replace("5 m", "6 m"))])
    assert best[0] == "near" and best[1] > 0.95


# ---------------------------------------------------------------------------
# Order and batches
# ---------------------------------------------------------------------------

SOURCES = ["gems_dmu"] * 5 + ["pdf_text"] * 4 + ["pdf_ocr"]


def terms_of(c: int) -> tuple[str, bool]:
    """(terms_class, public) for cluster ``c``: the class alone doesn't say
    which texts may go public (#233, #259)."""
    if c % 9 == 0:
        return "restricted", c % 18 != 0  # odd multiples: the publisher permits use
    if c % 11 == 0:
        return "unknown", False
    return "public_domain", True


def population(n_clusters: int = 120, seed: int = 0) -> list[dict]:
    rng = random.Random(seed)
    tasks = []
    for c in range(n_clusters):
        size = 3 if c % 10 == 0 else 1
        src = SOURCES[c % len(SOURCES)]
        for m in range(size):
            length = rng.choice([80, 300, 700, 1500])
            tasks.append(
                {
                    "data": {
                        "text_id": f"t{c:03d}{m}",
                        "cluster_id": f"c{c:03d}",
                        "unit_ids": ["u"] * (size - m),
                        "description_source": src,
                        "publisher": f"P{c % 7}",
                        "length": length,
                        "length_bucket": O.length_bucket(length),
                        "region": ["west", "east"][c % 2],
                        "terms_class": terms_of(c)[0],
                        "public": terms_of(c)[1],
                        "hint": ["THICKNESS"] if c % 4 == 0 else [],
                        "text": f"text {c} {m}",
                    }
                }
            )
    return tasks


def test_assign_tiers_and_priority():
    tasks = population()
    tiers = O.assign(tasks, seed=1, n_gold=10, n_core=30)
    assert tiers["gold"] == 10 and tiers["core"] == 30
    d = [t["data"] for t in tasks]
    assert sorted(x["priority"] for x in d) == list(range(1, len(d) + 1))
    # gold, core and queue are one text per cluster, each its cluster's representative
    firsts = [x for x in d if x["tier"] in ("gold", "core", "queue")]
    assert len({x["cluster_id"] for x in firsts}) == len(firsts) == 120
    assert all(x["text_id"].endswith("0") for x in firsts)
    assert {x["tier"] for x in d if not x["text_id"].endswith("0")} == {"sibling"}
    # tiers in order
    by_prio = sorted(d, key=lambda x: x["priority"])
    seq = [x["tier"] for x in by_prio]
    assert seq == sorted(seq, key=O.TIERS.index)
    # texts a public release can't carry last in the queue: by the public
    # flag, not the class
    queue = [x for x in by_prio if x["tier"] == "queue"]
    flags = [not x["public"] for x in queue]
    assert flags == sorted(flags)
    assert any(x["terms_class"] == "restricted" and x["public"] for x in queue)
    assert any(x["terms_class"] == "restricted" and not x["public"] for x in queue)
    assert any(x["terms_class"] == "unknown" for x in queue)
    # siblings come after their cluster's representative
    rank = {x["cluster_id"]: x["priority"] for x in firsts}
    assert all(
        x["priority"] > rank[x["cluster_id"]] for x in d if x["tier"] == "sibling"
    )


def test_assign_keeps_fixed_tiers_and_draws_given_gold():
    tasks = population()
    O.assign(tasks, seed=1, n_gold=10, n_core=30)
    gold_before = {t["data"]["text_id"] for t in tasks if t["data"]["tier"] == "gold"}
    fresh = population()
    O.assign(
        fresh,
        seed=99,
        n_gold=12,
        n_core=30,
        gold_ids=["t0050"],
        fixed={k: "gold" for k in gold_before},
    )
    gold_after = {t["data"]["text_id"] for t in fresh if t["data"]["tier"] == "gold"}
    assert gold_before < gold_after and "t0050" in gold_after and len(gold_after) == 12


def test_core_sample_is_proportional():
    tasks = population(n_clusters=1000)
    O.assign(tasks, seed=3, n_gold=0, n_core=200)
    core = Counter(
        t["data"]["description_source"] for t in tasks if t["data"]["tier"] == "core"
    )
    assert core == {"gems_dmu": 100, "pdf_text": 80, "pdf_ocr": 20}


def test_queue_order_prefers_uncertain_rare_and_hinted():
    tasks = population()
    reps = [t for t in tasks if t["data"]["text_id"].endswith("0")]
    rng = random.Random(0)
    many_gems = Counter({"gems_dmu": 1000, "pdf_text": 1000, "pdf_ocr": 0})
    order = O.queue_order(reps, many_gems, rng, public_first=False)
    assert order[0]["data"]["description_source"] == "pdf_ocr"
    unc = {reps[50]["data"]["text_id"]: 1.0}
    all_past_target = Counter({s: O.RARE_TARGET for s in SOURCES})
    order = O.queue_order(
        reps, all_past_target, rng, uncertainty=unc, public_first=False
    )
    assert order[0] is reps[50]
    same = [
        t
        for t in O.queue_order(reps, Counter(), rng, public_first=False)
        if t["data"]["description_source"] == "gems_dmu"
    ]
    hinted = [bool(t["data"]["hint"]) for t in same]
    assert hinted == sorted(hinted, reverse=True)


def test_queue_order_public_flag_and_fallback():
    def task(i: int, cls: str, public: bool | None) -> dict:
        d = {
            "text_id": f"t{i}",
            "description_source": "gems_dmu",
            "terms_class": cls,
            "hint": [],
        }
        if public is not None:
            d["public"] = public
        return {"data": d}

    rng = random.Random(0)
    tasks = [
        task(0, "unknown", False),
        task(1, "restricted", True),
        task(2, "public_domain", True),
        task(3, "restricted", False),
        task(4, "attribution", True),
    ]
    order = [t["data"]["text_id"] for t in O.queue_order(tasks, Counter(), rng)]
    assert set(order[:3]) == {"t1", "t2", "t4"} and set(order[3:]) == {"t0", "t3"}
    assert len(O.queue_order(tasks, Counter(), rng, public_first=False)) == 5
    # a plan from before the flag: the class alone decides, so a permitted
    # restricted text can't be told apart and goes last too
    old = [task(i, t["data"]["terms_class"], None) for i, t in enumerate(tasks)]
    order = [t["data"]["text_id"] for t in O.queue_order(old, Counter(), rng)]
    assert set(order[:2]) == {"t2", "t4"} and set(order[2:]) == {"t0", "t1", "t3"}


def fake_export(
    batch_tasks: list[dict], start_id: int, label: bool = True
) -> list[dict]:
    out = []
    for i, t in enumerate(batch_tasks):
        anns = (
            [
                {
                    "id": 1,
                    "result": (t.get("predictions") or [{"result": []}])[0]["result"],
                    "lead_time": 60.0,
                }
            ]
            if label
            else []
        )
        out.append({"id": start_id + i, "data": t["data"], "annotations": anns})
    return out


def test_batches_go_gold_core_queue_sibling_with_relabels():
    plan = population(n_clusters=400)
    for t in plan:
        t["data"]["text"] = (
            f"Sand and gravel, as much as {t['data']['cluster_id'][1:]} m thick."
        )
    O.assign(plan, seed=1, n_gold=10, n_core=100)
    exported: list[dict] = []
    seen = []
    for _ in range(4):
        tier, batch, relabel = O.next_batch(plan, exported, n=100, seed=1)
        tasks, version, stats = ls_tasks.assemble_batch(
            tier, batch, relabel, exported, ls_tasks.batch_name(exported, tier)
        )
        seen.append((tier, version, stats["relabel"]))
        exported += fake_export(tasks, len(exported) + 1)
    assert seen == [
        ("gold", None, 0),
        ("core", "rules-v3", 0),
        ("queue", "rules-v3", 2),
        ("queue", "rules-v3", 2),
    ]
    gold = [t for t in exported if t["data"]["tier"] == "gold"]
    assert all("predictions" not in t for t in gold)
    relabels = [t for t in exported if t["data"]["tier"] == "relabel"]
    assert all(t["data"]["relabel_of"] == t["data"]["text_id"] for t in relabels)
    assert (
        len({t["data"]["relabel_of"] for t in relabels}) == 4
    )  # never the same text twice
    assert not any(
        t["data"]["relabel_of"] in {g["data"]["text_id"] for g in gold}
        for t in relabels
    )
    # siblings of labelled representatives, with transferred suggestions
    tier, batch, relabel = O.next_batch(plan, exported, n=100, seed=1, tier="sibling")
    labelled_clusters = {t["data"]["cluster_id"] for t in exported if t["annotations"]}
    assert batch and all(t["data"]["cluster_id"] in labelled_clusters for t in batch)
    tasks, version, stats = ls_tasks.assemble_batch(
        tier, batch, relabel, exported, "05-sibling"
    )
    assert version == "sibling-transfer"
    sib = [t for t in tasks if t["data"]["tier"] == "sibling"]
    assert all(t["predictions"][0]["model_version"] == "sibling-transfer" for t in sib)
    assert all(t["data"]["transfer_from"] for t in sib)


def test_model_predictions_from_ls_model_output_and_jsonl(tmp_path):
    result = LS.prediction(R.suggest(QTDL), "x")["result"]
    tasks = [
        {
            "data": {"text_id": "a", "model_uncertainty": 0.7},
            "predictions": [
                {"model_version": "rules-v1", "result": []},
                {"model_version": "baseline-v3", "score": 0.3, "result": result},
            ],
        },
        {
            "data": {"text_id": "b"},
            "predictions": [
                {"model_version": "baseline-v3", "score": 0.9, "result": []}
            ],
        },
        {
            "data": {"text_id": "c"},
            "predictions": [{"model_version": "rules-v1", "result": []}],
        },
    ]
    p = tmp_path / "scored.json"
    p.write_text(json.dumps(tasks))
    got = ls_tasks.load_model_predictions(p)
    assert set(got) == {"a", "b"}
    assert got["a"]["uncertainty"] == 0.7 and got["a"]["result"] == result
    assert abs(got["b"]["uncertainty"] - 0.1) < 1e-9
    j = tmp_path / "scored.jsonl"
    j.write_text(
        json.dumps(
            {
                "text_id": "a",
                "model_version": "baseline-v3",
                "result": [],
                "uncertainty": 0.2,
            }
        )
        + "\n"
    )
    assert ls_tasks.load_model_predictions(j)["a"]["uncertainty"] == 0.2


# ---------------------------------------------------------------------------
# Checks and acceptance
# ---------------------------------------------------------------------------


def region(rid, label, text, start, choices=None):
    return X.Region(rid, label, start, start + len(text), text, choices or {})


def test_checks_list_what_does_not_normalise():
    labels = X.Labels(
        regions=[
            region("1", "AGE", "Pleistocene", 0),
            region("2", "AGE", "very old", 20),
            region("3", "THICKNESS", "as much as 5 m thick", 40),
            region("4", "THICKNESS", "a few meters thick", 70),
            region("5", "LITHOLOGY", "gravel", 100, {"role": ("subordinate",)}),
            region("6", "DEPOSITION", "alluvial", 120),
            region(
                "7", "DEPOSITION", "lake", 140, {"environment": ("lacustrine", "lunar")}
            ),
        ],
        geomaterial=LS.geomaterial_tree()["Sandstone"],
    )
    task = {
        "id": 7,
        "data": {
            "text_id": "x",
            "source_genesis": "eolian",
            "source_geomaterial": "Alluvial sediment",
        },
    }
    found = Counter(f.check for f in C.check_task(task, labels))
    assert found == {
        "age_unparsed": 1,
        "thickness_worded": 1,
        "thickness_kind_missing": 2,
        "no_dominant_lithology": 1,
        "environment_missing": 1,
        "environment_outside_vocabulary": 1,
        "genesis_disagrees": 1,
        "geomaterial_disagrees": 1,
    }


def test_checks_worded_and_teens_thicknesses():
    # the teens are numbers too
    teen = X.Labels(regions=[region("1", "THICKNESS", "seventeen meters thick", 0)])
    assert Counter(f.check for f in C.check_task({"data": {"text_id": "t"}}, teen)) == {
        "thickness_worded": 1,
        "thickness_kind_missing": 1,
        "no_dominant_lithology": 1,
        "geomaterial_missing": 1,
    }
    # and a span with no number at all is the real gap
    blank = X.Labels(
        regions=[region("1", "THICKNESS", "very thick", 0)],
        flags=("not a unit description",),  # only so the document checks stay out
    )
    found = Counter(f.check for f in C.check_task({"data": {"text_id": "u"}}, blank))
    assert found == {"thickness_no_number": 1, "thickness_kind_missing": 1}


def test_checks_the_document_level_gaps():
    tree = LS.geomaterial_tree()
    task = {"id": 3, "data": {"text_id": "t", "source_geomaterial": "Sandstone"}}
    # no GeoMaterial, a HAZARD with no type, an unlinked THICKNESS next to a PART
    labels = X.Labels(
        regions=[
            region("1", "THICKNESS", "5 m thick", 0),
            region("2", "PART", "upper part", 12),
            region("3", "HAZARD", "collapsible", 30),
        ],
        note="check the part code later",
    )
    found = Counter(f.check for f in C.check_task(task, labels))
    assert found == {
        "thickness_kind_missing": 1,
        "relation_orphan": 1,
        "hazard_type_missing": 1,
        "geomaterial_missing": 1,
        "has_note": 1,
        # already covered before: no LITHOLOGY at all, and the source's
        # GeoMaterial against nothing labelled
        "no_dominant_lithology": 1,
        "geomaterial_disagrees": 1,
    }
    # the relation linked, a type chosen and a GeoMaterial named: none of it
    linked = X.Labels(
        regions=[
            region("1", "THICKNESS", "5 m thick", 0, {"thickness_kind": ("total",)}),
            region("2", "PART", "upper part", 12),
            region("4", "HAZARD", "collapsible", 30, {"hazard_type": ("collapse",)}),
            region("5", "LITHOLOGY", "sandstone", 40, {"role": ("dominant",)}),
        ],
        relations=[("1", "2")],
        geomaterial=tree["Sandstone"],
    )
    assert C.check_task(task, linked) == []
    # "several units in one text" excuses the dominant-answer checks
    several = X.Labels(flags=("several units in one text",))
    assert C.check_task(task, several) == []


def test_checks_flags_a_second_look():
    flagged = X.Labels(flags=("needs a second look",))
    found = Counter(f.check for f in C.check_task({"data": {"text_id": "v"}}, flagged))
    assert found == {
        "geomaterial_missing": 1,
        "no_dominant_lithology": 1,
        "needs_second_look": 1,
    }


def test_clean_task_passes_and_related_geomaterial_agrees():
    tree = LS.geomaterial_tree()
    child = next(k for k, v in tree.items() if len(v) > 2)
    parent = tree[child][-2]
    labels = X.Labels(
        regions=[
            region("1", "LITHOLOGY", "sand", 0, {"role": ("dominant",)}),
            region("2", "DEPOSITION", "eolian sand", 10, {"environment": ("eolian",)}),
        ],
        geomaterial=tree[parent],
    )
    task = {
        "id": 1,
        "data": {
            "text_id": "y",
            "source_genesis": "eolian",
            "source_geomaterial": child,
        },
    }
    assert C.check_task(task, labels) == []
    flagged = X.Labels(flags=("not a unit description",))
    assert (
        C.check_task(
            {"id": 2, "data": {"text_id": "z", "source_genesis": "eolian"}}, flagged
        )
        == []
    )


def test_genesis_crosswalk():
    assert C.genesis_environments("shallow-marine") == {"marine"}
    assert C.genesis_environments("mixed alluvial and colluvial") == {
        "fluvial",
        "colluvial",
    }
    assert C.genesis_environments("human derived") == {"anthropogenic"}
    assert C.genesis_environments("igneous, intrusion") == set()
    assert C.genesis_environments("nonmarine") == {"nonmarine"}


def test_views_use_ranges_and_split():
    findings = [
        C.Finding("age_unparsed", i, f"t{i}", "") for i in [1, 2, 3, 4, 9, 11, 12]
    ]
    (view,) = C.view_payloads(findings, project_id=5)
    items = view["data"]["filters"]["items"]
    assert view["project"] == 5 and view["data"]["filters"]["conjunction"] == "or"
    assert items[0] == {
        "filter": "filter:tasks:id",
        "operator": "in",
        "type": "Number",
        "value": {"min": 1, "max": 4},
    }
    assert [i["value"] for i in items[1:]] == [9, 11, 12]
    many = [C.Finding("age_unparsed", i, "", "") for i in range(0, 30, 2)]
    views = C.view_payloads(many, 5, max_filters=10)
    assert [v["data"]["title"] for v in views] == [
        "check: age_unparsed (1/2)",
        "check: age_unparsed (2/2)",
    ]


def test_acceptance_counts():
    suggested = X.Labels(
        regions=[
            region("a", "AGE", "Pleistocene", 0),
            region("b", "LITHOLOGY", "gravel", 20, {"role": ("dominant",)}),
            region("c", "THICKNESS", "5 m thick", 40),
            region("d", "HAZARD", "flooding", 60),
        ],
        geomaterial=["Sediment"],
    )
    final = X.Labels(
        regions=[
            region("a", "AGE", "Pleistocene", 0),
            region(
                "b", "LITHOLOGY", "gravel", 20, {"role": ("subordinate",)}
            ),  # choice changed
            region("c", "THICKNESS", "as much as 5 m thick", 32),  # widened
            region("e", "CONSOLIDATION", "loose", 80),
        ],
        geomaterial=["Sediment"],
    )
    acc = C.Acceptance()
    C.compare(suggested, final, acc)
    assert acc.accepted == {"AGE": 1} and acc.edited == {"LITHOLOGY": 1, "THICKNESS": 1}
    assert acc.deleted == {"HAZARD": 1} and acc.added == {"CONSOLIDATION": 1}
    assert (
        acc.rate() == 0.25
        and acc.geomaterial == {"accepted": 1}
        and acc.unchanged_tasks == 0
    )
    same = C.Acceptance()
    C.compare(suggested, suggested, same)
    assert same.rate() == 1.0 and same.unchanged_tasks == 1


# ---------------------------------------------------------------------------
# Export from Label Studio (#244)
# ---------------------------------------------------------------------------


class _Resp:
    def __init__(self, body=None, chunks=()):
        self.body, self.chunks = body, chunks

    def raise_for_status(self):
        pass

    def json(self):
        return self.body

    def iter_content(self, size):
        yield from self.chunks

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_export_every_project_and_refuse_a_cut_off_download(tmp_path, monkeypatch):
    import requests

    exports = {
        1: [b'[{"id": 1, ', b'"data": {"text": "x"}}]\n'],
        2: [b'[{"id": 2, "da'],
    }
    params = []

    def get(url, **kw):
        if "/export" in url:
            params.append(kw["params"])
            return _Resp(chunks=exports[int(url.split("/")[-2])])
        if url.endswith("page=2"):
            return _Resp({"results": [{"id": 2}], "next": None})
        return _Resp({"results": [{"id": 1}], "next": "http://ls/api/projects?page=2"})

    monkeypatch.setattr(ls_tasks, "ls_api", lambda: ("http://ls", {}))
    monkeypatch.setattr(requests, "get", get)

    assert [p["id"] for p in ls_tasks.ls_projects()] == [1, 2]

    one = tmp_path / "one.json"
    assert ls_tasks.main(["export", "--project-id", "1", "--out", str(one)]) == 0
    assert X.load_tasks(one) == [{"id": 1, "data": {"text": "x"}}]
    assert params[-1] == {"exportType": "JSON", "download_all_tasks": "true"}

    out = tmp_path / "all"
    try:
        ls_tasks.main(["export", "--out", str(out)])
        raise AssertionError("a cut-off export was kept")
    except SystemExit as e:
        assert "project 2" in str(e)
    assert sorted(p.name for p in out.iterdir()) == ["project-1.json"]

    # no projects yet: nothing to export, and not an error (the nightly backup)
    monkeypatch.setattr(ls_tasks, "ls_projects", lambda: [])
    assert ls_tasks.main(["export", "--out", str(tmp_path / "none")]) == 0


# ---------------------------------------------------------------------------
# The review additions (#265): regions, the transfer floor, relabel choices,
# import, config-check, score
# ---------------------------------------------------------------------------


def test_regions_keep_hawaii_and_the_caribbean_apart():
    assert O.region(-157.8, 19.5, -157.0, 20.3) == "pacific"  # Hawaii
    assert O.region(-170.0, -14.3, -169.0, -14.0) == "pacific"  # American Samoa
    assert O.region(-67.3, 17.9, -65.2, 18.5) == "caribbean"  # Puerto Rico
    assert O.region(-106.0, 39.5, -104.5, 40.2) == "mountain"


def test_sibling_below_the_transfer_floor_is_blind():
    def sibling(text_id: str, text: str) -> dict:
        return {
            "data": {
                "text_id": text_id,
                "cluster_id": "c1",
                "tier": "sibling",
                "description_source": "gems_dmu",
                "publisher": "P",
                "text": text,
            }
        }

    rep = {
        "data": {
            "text_id": "rep",
            "cluster_id": "c1",
            "tier": "core",
            "description_source": "gems_dmu",
            "publisher": "P",
            "text": QTDL,
        },
        "annotations": [
            {"id": 1, "result": LS.prediction(R.suggest(QTDL), "rules-v2")["result"]}
        ],
    }
    # a sibling unlike the labelled one: imported blind, recorded as such
    tasks, version, stats = ls_tasks.assemble_batch(
        "sibling", [sibling("sib", "Sandstone.")], [], [rep], "01-sibling"
    )
    d = tasks[0]["data"]
    assert "predictions" not in tasks[0]
    assert d["preannotator"] == "none" and "transfer_from" not in d
    assert version == "sibling-transfer" and stats["sibling blind"] == 1
    # a close sibling still gets the transfer
    close = sibling("csib", QTDL.replace("5 m thick", "6 m thick"))
    tasks, _, stats = ls_tasks.assemble_batch(
        "sibling", [close], [], [rep], "01-sibling"
    )
    assert tasks[0]["predictions"][0]["model_version"] == "sibling-transfer"
    assert "sibling blind" not in stats


def test_progress_relabel_reports_choices():
    plan = [
        {
            "data": {
                "text_id": "gold1",
                "tier": "gold",
                "priority": 1,
                "text": QTDL,
                "length_bucket": O.length_bucket(len(QTDL)),
            }
        }
    ]
    gold_result = LS.prediction(R.suggest(QTDL), "rules-v2")["result"]
    relabel_result = json.loads(json.dumps(gold_result))
    for item in relabel_result:  # the one label's role choice was changed
        if item.get("from_name") == "role":
            item["value"]["choices"] = ["subordinate"]
    exported = [
        {
            "id": 1,
            "data": {**plan[0]["data"], "batch": "01-gold"},
            "annotations": [{"id": 1, "result": gold_result}],
        },
        {
            "id": 2,
            "data": {
                "text_id": "gold1",
                "tier": "relabel",
                "relabel_of": "gold1",
                "text": QTDL,
                "length_bucket": O.length_bucket(len(QTDL)),
            },
            "annotations": [{"id": 1, "result": relabel_result}],
        },
    ]
    r = P.progress(plan, exported)["relabel"]
    assert r["tasks"] == 1
    # the spans agree exactly; the changed role shows up in the choices, not the F1
    assert r["mean_f1"] == 1.0
    assert r["per_label_f1"] and all(v == 1.0 for v in r["per_label_f1"].values())
    assert r["choices"]["role"][0] == 0.0 and r["choices"]["role"][1] == 1


def test_progress_report_relabel_lines(capsys):
    plan = [
        {
            "data": {
                "text_id": "gold1",
                "tier": "gold",
                "priority": 1,
                "text": QTDL,
                "length_bucket": O.length_bucket(len(QTDL)),
            }
        }
    ]
    result = LS.prediction(R.suggest(QTDL), "rules-v2")["result"]
    exported = [
        {
            "id": 1,
            "data": {**plan[0]["data"], "batch": "01-gold"},
            "annotations": [{"id": 1, "result": result}],
        },
        {
            "id": 2,
            "data": {
                "text_id": "gold1",
                "tier": "relabel",
                "relabel_of": "gold1",
                "text": QTDL,
                "length_bucket": O.length_bucket(len(QTDL)),
            },
            "annotations": [
                {"id": 1, "result": [r for r in result if r.get("from_name") != "role"]}
            ],
        },
    ]
    report = P.format_report(P.progress(plan, exported))
    assert "blind re-labels: 1" in report
    assert "by label (exact F1)" in report
    assert "choices on matched spans" in report


def test_import_sends_the_file_and_sets_the_preannotator(tmp_path, monkeypatch):
    import requests

    batch = tmp_path / "02-core.json"
    tasks = [
        {
            "data": {"text_id": "a"},
            "predictions": [{"model_version": "rules-v2", "result": []}],
        },
        {"data": {"text_id": "b"}},
    ]
    batch.write_text(json.dumps(tasks))
    calls: list[tuple[str, str, dict]] = []

    def post(url, **kw):
        calls.append(("post", url, kw))
        return _Resp({"task_count": 2})

    def patch(url, **kw):
        calls.append(("patch", url, kw))
        return _Resp({})

    monkeypatch.setattr(ls_tasks, "ls_api", lambda: ("http://ls", {}))
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "patch", patch)

    assert ls_tasks.main(["import", "--project-id", "5", "--batch", str(batch)]) == 0
    assert calls[0][1] == "http://ls/api/projects/5/import"
    assert calls[0][2]["files"]["file"][0] == "02-core.json"
    assert calls[1][2]["json"] == {"model_version": "rules-v2"}

    # a short import is refused, so it isn't mistaken for a whole batch
    monkeypatch.setattr(requests, "post", lambda url, **kw: _Resp({"task_count": 1}))
    with pytest.raises(SystemExit, match="took 1 of the 2"):
        ls_tasks.main(["import", "--project-id", "5", "--batch", str(batch)])

    # a batch mixing pre-annotators is refused before anything is sent
    mixed = tmp_path / "03-mixed.json"
    mixed.write_text(
        json.dumps(
            [
                *tasks,
                {
                    "data": {"text_id": "c"},
                    "predictions": [{"model_version": "rules-v1", "result": []}],
                },
            ]
        )
    )
    with pytest.raises(SystemExit, match="several pre-annotators"):
        ls_tasks.main(["import", "--project-id", "5", "--batch", str(mixed)])

    # a blind batch imports and skips the PATCH
    blind = tmp_path / "01-gold.json"
    blind.write_text(json.dumps([{"data": {"text_id": "a"}}]))
    calls.clear()

    def post_one(url, **kw):
        calls.append(("post", url, kw))
        return _Resp({"task_count": 1})

    monkeypatch.setattr(requests, "post", post_one)
    monkeypatch.setattr(
        requests,
        "patch",
        lambda url, **kw: calls.append(("patch", url, kw)) or _Resp({}),
    )
    assert ls_tasks.main(["import", "--project-id", "5", "--batch", str(blind)]) == 0
    assert [c[0] for c in calls] == ["post"]


def test_import_dry_run_touches_nothing(tmp_path, monkeypatch, capsys):
    batch = tmp_path / "01-gold.json"
    batch.write_text(json.dumps([{"data": {"text_id": "a"}}]))
    monkeypatch.setattr(
        ls_tasks, "ls_api", lambda: (_ for _ in ()).throw(AssertionError("no API"))
    )
    assert (
        ls_tasks.main(
            ["import", "--project-id", "5", "--batch", str(batch), "--dry-run"]
        )
        == 0
    )
    assert "1 tasks, pre-annotator none (dry run)" in capsys.readouterr().out


def test_config_check_catches_drift(tmp_path, monkeypatch, capsys):
    import requests

    generated = LS.label_config()
    monkeypatch.setattr(ls_tasks, "ls_api", lambda: ("http://ls", {}))

    monkeypatch.setattr(
        requests, "get", lambda url, **kw: _Resp({"label_config": generated})
    )
    assert ls_tasks.main(["config-check", "--project-id", "1"]) == 0
    assert "matches" in capsys.readouterr().out

    # re-pasted with different indentation but the same tree: still matches
    monkeypatch.setattr(
        requests, "get", lambda url, **kw: _Resp({"label_config": generated + "\n\n"})
    )
    assert ls_tasks.main(["config-check", "--project-id", "1"]) == 0
    capsys.readouterr()

    # a changed choice is the drift the check is for
    drift = generated.replace(
        '<Choice value="collapse"/>', '<Choice value="collapsed"/>'
    )
    assert drift != generated
    monkeypatch.setattr(
        requests, "get", lambda url, **kw: _Resp({"label_config": drift})
    )
    with pytest.raises(SystemExit, match="is not the generated one"):
        ls_tasks.main(["config-check", "--project-id", "1"])


def test_checks_post_replaces_its_earlier_views(monkeypatch, capsys):
    import requests

    payloads = [
        {
            "project": 1,
            "data": {
                "title": "check: age_unparsed",
                "filters": {
                    "items": [
                        {
                            "filter": "filter:tasks:id",
                            "operator": "equal",
                            "type": "Number",
                            "value": 3,
                        }
                    ]
                },
            },
        }
    ]
    monkeypatch.setattr(ls_tasks, "ls_api", lambda: ("http://ls", {}))
    calls: list[tuple[str, str]] = []

    def get(url, **kw):
        return _Resp(
            {
                "results": [
                    {"id": 10, "data": {"title": "check: age_unparsed"}},
                    {"id": 11, "data": {"title": "check: another, earlier batch"}},
                ],
                "next": None,
            }
        )

    def delete(url, **kw):
        calls.append(("delete", url))
        return _Resp({})

    def post(url, **kw):
        calls.append(("post", url))
        return _Resp({"id": 20})

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(requests, "delete", delete)
    monkeypatch.setattr(requests, "post", post)

    ls_tasks._post_views(payloads)
    assert ("delete", "http://ls/api/dm/views/10") in calls
    assert not any("11" in c[1] for c in calls if c[0] == "delete")
    assert ("post", "http://ls/api/dm/views") in calls
    assert "replaced 1 earlier check view" in capsys.readouterr().out


def test_score_against_gold(tmp_path):
    data = {
        "text_id": "g1",
        "tier": "gold",
        "priority": 1,
        "description_source": "gems_dmu",
        "text": QTDL,
        "geomaterial_prefill": None,
        "flags_prefill": [],
    }
    exported = [
        {
            "id": 1,
            "data": data,
            "annotations": [
                {
                    "id": 1,
                    "result": LS.prediction(R.suggest(QTDL), "rules-v2")["result"],
                }
            ],
        },
        # a core task and a relabel: outside the gold tier, so not scored
        {
            "id": 2,
            "data": {**data, "text_id": "c1", "tier": "core"},
            "annotations": [{"id": 1, "result": []}],
        },
        {
            "id": 3,
            "data": {
                **data,
                "text_id": "g1",
                "tier": "relabel",
                "relabel_of": "g1",
            },
            "annotations": [{"id": 1, "result": []}],
        },
    ]
    export_path = tmp_path / "ls_export.json"
    export_path.write_text(json.dumps(exported))
    out = tmp_path / "score.json"
    assert (
        ls_tasks.main(["score", "--export", str(export_path), "--out", str(out)]) == 0
    )
    metrics = json.loads(out.read_text())
    assert metrics["all"]["texts"] == 1
    assert metrics["all"]["f1_overlap"] == 1.0  # the labels were the rules'
    assert "description_source" in metrics

    # an export with no labelled gold tier is refused
    plain = tmp_path / "plain_export.json"
    plain.write_text(
        json.dumps(
            [
                {
                    "id": 4,
                    "data": {"text_id": "z", "tier": "queue"},
                    "annotations": [{"id": 1, "result": []}],
                }
            ]
        )
    )
    with pytest.raises(SystemExit, match="no labelled gold-tier tasks"):
        ls_tasks.main(["score", "--export", str(plain)])


def test_export_prints_task_and_label_counts(tmp_path, monkeypatch, capsys):
    import requests

    tasks = [
        {"id": 1, "data": {"text_id": "a"}, "annotations": [{"id": 1, "result": []}]},
        {"id": 2, "data": {"text_id": "b"}, "annotations": []},
    ]
    body = json.dumps(tasks).encode()
    monkeypatch.setattr(ls_tasks, "ls_api", lambda: ("http://ls", {}))
    monkeypatch.setattr(
        requests,
        "get",
        lambda url, **kw: _Resp(chunks=[body]) if "/export" in url else None,
    )
    out = tmp_path / "one.json"
    ls_tasks.main(["export", "--project-id", "1", "--out", str(out)])
    printed = capsys.readouterr().out
    assert "2 tasks, 1 labelled" in printed
