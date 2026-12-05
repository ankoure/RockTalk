"""Packaging the hand-labelled dataset (#243).

No DB or network. A small Label Studio export is made here from the rule
pre-annotations (nlp.rules, nlp.labelstudio), with the cases a real export
has: suggestions accepted, edited and deleted, spans added by hand, an
export with no ``origin`` fields, a cancelled annotation, a blind gold task
labelled twice, a text with a character Label Studio counts as two, and an
unlabelled task. The texts are public-domain rows from the corpus (#232).
"""

from __future__ import annotations

import copy
import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from nlp import build_dataset as BD
from nlp import export_bio as EB
from nlp import labelstudio as LS
from nlp import ls_export as X
from nlp import rules as R
from nlp import terms as T

DAKOTA = (
    "Fluvial, deltaic, and marginal marine deposits composed of light-gray and tan sandstone, "
    "carbonaceous shale, shaly sandstone, coal, and chert-pebble conglomerate. The lower part "
    "includes the Lytle Sandstone, a white, fine- to coarse-grained sandstone with variegated clay "
    "and pebbly beds (approximately 11 m thick), and the Glencairn Shale, which consists of "
    "olive-brown thin-bedded sandstone, gray and black shale, and clay (approximately 7.5 m thick). "
    "Total thickness of the Dakota Group ranges from 53 to 70 m (Taylor, 1975)."
)
QTDL = (
    "Unconsolidated, little-weathered gravel and sand flanking Little Washougal River; as much as "
    "5 m thick. Gravel is poorly sorted, composed of subangular to well-rounded clasts derived from "
    "Tertiary volcanic and granitic rocks of Cascade Range, Columbia River Basalt Group, and "
    "Troutdale Formation."
)
QT = (
    "Topographic benches less than 10.5 ft above modern stream channel of Core Creek. Thickness "
    "estimated to be between 5 and 10 ft. Age is Pleistocene. Area may be susceptible to periodic "
    "flooding."
)
TUC = (
    "A well-indurated, sandy cobble conglomerate is nonconformable upon the garnetiferous quartz "
    "monzonite of Pine Canyon. Cobble clasts include pink felsite, quartzite, and rare diabase. "
    "The general poor sorting and lack of marine fossils or of trace fossils suggest that this unit "
    "is nonmarine."
)
# U+1D6FC is one character in Python and two UTF-16 code units in JavaScript.
ASTRAL = "Basalt flows with \U0001d6fc-quartz, as much as 30 m thick. Age is Miocene."

EMAIL = "labeller@example.org"


def at(text: str, phrase: str) -> tuple[int, int]:
    s = text.index(phrase)
    return s, s + len(phrase)


def region(rid, label, text, s, e, origin="manual", shift=0, **choices):
    """Result items for one span; ``shift`` adds to the offsets (UTF-16)."""
    where = {"start": s + shift, "end": e + shift, "text": text[s:e]}
    items = [
        {
            "id": rid,
            "from_name": "label",
            "to_name": "text",
            "type": "labels",
            "origin": origin,
            "value": {**where, "labels": [label]},
        }
    ]
    for name, vals in choices.items():
        items.append(
            {
                "id": rid,
                "from_name": name,
                "to_name": "text",
                "type": "choices",
                "origin": origin,
                "value": {**where, "choices": vals},
            }
        )
    return items


def geomaterial(term, origin="manual"):
    return {
        "id": "doc-geomaterial",
        "from_name": "geomaterial",
        "to_name": "text",
        "type": "taxonomy",
        "origin": origin,
        "value": {"taxonomy": [LS.geomaterial_tree()[term]]},
    }


def prediction(text, pid, geo=None):
    p = LS.prediction(R.suggest(text), "rules-v1", geo)
    return {"id": pid, "score": None, **p}


def accepted(pred, origin=True):
    out = copy.deepcopy(pred["result"])
    if origin:
        for it in out:
            if it.get("type") != "relation":
                it["origin"] = "prediction"
    return out


def annotation(
    aid,
    result,
    *,
    user=1,
    created="2026-12-01T10:00:00Z",
    pred=None,
    lead=60.0,
    cancelled=False,
):
    return {
        "id": aid,
        "completed_by": {"id": user, "email": EMAIL},
        "result": result,
        "was_cancelled": cancelled,
        "ground_truth": False,
        "created_at": created,
        "updated_at": created,
        "lead_time": lead,
        "prediction": pred or {},
        "parent_prediction": pred["id"] if pred else None,
    }


def task(tid, text, text_id, unit_ids, split, cluster, anns, preds=(), **data):
    return {
        "id": tid,
        "data": {
            "text": text,
            "text_id": text_id,
            "unit_ids": unit_ids,
            "split": split,
            "cluster_id": cluster,
            **data,
        },
        "annotations": anns,
        "predictions": list(preds),
    }


def make_export() -> list[dict]:
    tasks = []

    # Dakota: started from rules-v1; first suggestion deleted, second edited,
    # the rest kept; one span added by hand; GeoMaterial accepted.
    p = prediction(DAKOTA, 11, "Sandstone")
    res = accepted(p)
    ids = list(dict.fromkeys(it["id"] for it in res if it.get("type") == "labels"))
    deleted, edited = ids[0], ids[1]
    res = [
        it
        for it in res
        if it.get("id") != deleted
        and it.get("from_id") != deleted
        and it.get("to_id") != deleted
    ]
    for it in res:
        if it.get("id") == edited:
            it["origin"] = "prediction-changed"
    s, e = at(DAKOTA, "Taylor")
    res += region("m1", "PART", DAKOTA, s, e)
    tasks.append(
        task(
            1,
            DAKOTA,
            "t_dakota",
            ["u1"],
            "train",
            "c1",
            [annotation(101, res, pred=p, lead=95.0)],
            [p],
        )
    )

    # Qtdl: labelled by hand, after a cancelled try.
    res = (
        region("a", "LITHOLOGY", QTDL, *at(QTDL, "gravel and sand"), role=["dominant"])
        + region(
            "b",
            "THICKNESS",
            QTDL,
            *at(QTDL, "as much as 5 m thick"),
            thickness_kind=["maximum"],
        )
        + region("c", "CLAST", QTDL, *at(QTDL, "Tertiary volcanic and granitic rocks"))
        + region("d", "CONSOLIDATION", QTDL, *at(QTDL, "Unconsolidated"))
    )
    tasks.append(
        task(
            2,
            QTDL,
            "t_qtdl",
            ["u2"],
            "train",
            "c2",
            [annotation(200, [], cancelled=True), annotation(201, res, lead=120.0)],
        )
    )

    # Qt: an export without origins, every suggestion kept; later labelled
    # again, blind. Two copies, one of them public.
    p = prediction(QT, 31)
    blind = region("x", "AGE", QT, *at(QT, "Pleistocene"), age_certainty=["stated"])
    tasks.append(
        task(
            3,
            QT,
            "t_qt",
            ["u3", "u4"],
            "dev",
            "c3",
            [
                annotation(301, accepted(p, origin=False), pred=p, lead=40.0),
                annotation(302, blind, created="2026-12-20T10:00:00Z", lead=70.0),
            ],
            [p],
        )
    )

    # Tuc: gold, labelled blind twice by the same person.
    first = (
        region(
            "g1",
            "LITHOLOGY",
            TUC,
            *at(TUC, "sandy cobble conglomerate"),
            role=["dominant"],
        )
        + region(
            "g2",
            "DEPOSITION",
            TUC,
            *at(TUC, "nonmarine"),
            environment=["nonmarine"],
            basis=["inferred"],
        )
        + region("g3", "CONSOLIDATION", TUC, *at(TUC, "well-indurated"))
    )
    again = region(
        "h1", "LITHOLOGY", TUC, *at(TUC, "sandy cobble conglomerate"), role=["dominant"]
    ) + region(
        "h2",
        "DEPOSITION",
        TUC,
        *at(TUC, "nonmarine"),
        environment=["nonmarine"],
        basis=["stated"],
    )
    tasks.append(
        task(
            4,
            TUC,
            "t_tuc",
            ["u5"],
            "test",
            "c4",
            [
                annotation(401, first, lead=200.0),
                annotation(402, again, created="2026-12-28T10:00:00Z"),
            ],
            tier="gold",
        )
    )

    # A character beyond the BMP before the spans: offsets in UTF-16 units.
    res = (
        region("v1", "AGE", ASTRAL, *at(ASTRAL, "Miocene"), shift=1)
        + region(
            "v2", "THICKNESS", ASTRAL, *at(ASTRAL, "as much as 30 m thick"), shift=1
        )
        + region("v3", "LITHOLOGY", ASTRAL, *at(ASTRAL, "Basalt"))
        + [geomaterial("Mafic-composition lava flows")]
    )
    tasks.append(
        task(
            5,
            ASTRAL,
            "t_astral",
            ["u6"],
            "test_publisher",
            "c5",
            [annotation(501, res, lead=30.0)],
        )
    )

    # Not labelled yet: not in the dataset.
    tasks.append(task(6, "Alluvium.", "t_open", ["u7"], "train", "c6", []))
    return tasks


def unit(uid, **kw):
    base = {c: None for c in BD.CONTEXT_COLUMNS}
    base.update(
        map_unit_id=uid,
        dataset_id=f"d_{uid}",
        dataset_title=f"Map of {uid}",
        authors="A. Mapper",
        publisher="USGS",
        publication_date="1999",
        source_url=f"https://example.org/{uid}",
        description_source="gems_dmu",
        schema_family="gems",
        terms_class="public_domain",
        dataset_use=None,
    )
    base.update(kw)
    base["public"] = T.is_public(base["terms_class"], base["dataset_use"])
    return base


CONTEXT = [
    unit(
        "u1",
        description=DAKOTA,
        source_lithology="Sandstone",
        age_text="Early Cretaceous",
    ),
    unit(
        "u2",
        description=QTDL,
        description_source="pdf_text",
        schema_family=None,
        terms_class="unknown",
        publisher="Washington DNR",
    ),
    unit(
        "u3",
        description=QT,
        description_source="lookup_table",
        schema_family="ugs",
        terms_class="unknown",
        publisher="Utah Geological Survey",
        age_text="Holocene",
        source_lithology="Sand, silt; alluvial",
    ),
    unit(
        "u4",
        description=QT + " ",
        terms_class="attribution",
        publisher="Some State Survey",
    ),
    unit(
        "u5",
        description=TUC,
        terms_class="attribution",
        dataset_use="refused",
        publisher="Refusing Survey",
    ),
    unit(
        "u6",
        description=ASTRAL,
        terms_class="restricted",
        dataset_use="permitted",
        publisher="Vermont Geological Survey",
        terms_evidence="Licensed under a Creative Commons Attribution-ShareAlike 4.0 licence.",
    ),
    unit("u7", description="Alluvium."),
]


@pytest.fixture
def inputs(tmp_path):
    export = tmp_path / "export.json"
    export.write_text(json.dumps(make_export(), ensure_ascii=False), encoding="utf-8")
    context = tmp_path / "context.parquet"
    table = pa.Table.from_pylist(CONTEXT).replace_schema_metadata(
        {b"rocktalk": json.dumps({"snapshot_at": "2026-12-03 10:00:00+00"}).encode()}
    )
    pq.write_table(table, context)
    return export, context, tmp_path / "dataset"


@pytest.fixture
def built(inputs):
    export, context, out = inputs
    manifest = BD.build(export, context, "v0.1", out, public=True, export_id="7")
    return manifest, out / "v0.1", BD.read_rows(out / "v0.1")


def by_id(rows):
    return {r["text_id"]: r for r in rows}


# ---------------------------------------------------------------------------
# The guarantees
# ---------------------------------------------------------------------------


def test_builds_labelled_texts_only(built):
    manifest, vdir, rows = built
    assert sorted(r["text_id"] for r in rows) == [
        "t_astral",
        "t_dakota",
        "t_qt",
        "t_qtdl",
        "t_tuc",
    ]
    assert manifest["counts"]["by_tier"] == {"gold": 1, "labelled": 4}
    assert sorted(p.name for p in (vdir / "data").iterdir()) == [
        f"{s}.{x}"
        for s in ("dev", "test", "test_publisher", "train")
        for x in ("jsonl", "parquet")
    ]


def test_every_spans_offsets_give_back_its_text(built):
    _, vdir, rows = built
    parquet = [
        r
        for s in BD.SPLITS
        if (vdir / "data" / f"{s}.parquet").exists()
        for r in pq.read_table(vdir / "data" / f"{s}.parquet").to_pylist()
    ]
    for row in rows + parquet:
        located = [s for s in row["spans"] if s["start"] is not None]
        assert located
        for s in located:
            assert row["text"][s["start"] : s["end"]] == s["text"]
    assert BD.check_rows(rows) == []


def test_every_value_has_a_provenance(built):
    _, _, rows = built
    for row in rows:
        human = {s["region_id"] for s in row["spans"] if s["provenance"] == "human"}
        for s in row["spans"]:
            assert s["provenance"] in ("human", "rule", "source")
            if s["provenance"] == "source":
                assert s["source_field"] and s["start"] is None
            if s["provenance"] == "rule":
                assert s["rule"] and s["region_id"] in human
            if s["provenance"] == "human" and s["start"] is not None:
                assert s["origin"] in BD.ORIGINS


def test_no_cluster_crosses_splits(built, inputs):
    _, _, rows = built
    seen = {}
    for r in rows:
        assert seen.setdefault(r["cluster_id"], r["split"]) == r["split"]
    export, context, out = inputs
    tasks = make_export()
    tasks[1]["data"]["cluster_id"] = "c1"  # Qtdl in train, but say Dakota's cluster...
    tasks[1]["data"]["split"] = "dev"  # ...in another split
    export.write_text(json.dumps(tasks), encoding="utf-8")
    with pytest.raises(BD.DatasetError, match="cluster c1"):
        BD.build(export, context, "v0.1", out)


def test_gold_must_be_in_a_test_split(inputs):
    export, context, out = inputs
    tasks = make_export()
    tasks[3]["data"]["split"] = "train"
    tasks[3]["data"]["cluster_id"] = "c4"
    export.write_text(json.dumps(tasks), encoding="utf-8")
    with pytest.raises(BD.DatasetError, match="gold, but in split 'train'"):
        BD.build(export, context, "v0.1", out)


def test_public_build_holds_only_rows_nlp_terms_allows(built):
    manifest, vdir, rows = built
    pub = BD.read_rows(vdir.parent / "v0.1-public")
    # Qt: a public copy (attribution) represents it. Astral: Vermont, dataset
    # use permitted. Qtdl is unknown; Tuc's publisher refused.
    assert sorted(r["text_id"] for r in pub) == ["t_astral", "t_dakota", "t_qt"]
    for r in pub:
        cls = None if r["terms_class"] == "unclassified" else r["terms_class"]
        assert r["public"] and T.is_public(cls, r["dataset_use"])
    assert BD.check_rows(pub, public=True) == []
    assert BD.check_rows(rows, public=True)  # the private build isn't public
    m = json.loads((vdir.parent / "v0.1-public" / "manifest.json").read_text())
    assert m["public"] and not manifest["public"] and m["counts"]["texts"] == 3


def astral_result():
    """Spans after a character JavaScript counts twice, a relation and a flag."""
    return (
        region(
            "v1",
            "AGE",
            ASTRAL,
            *at(ASTRAL, "Miocene"),
            shift=1,
            age_certainty=["stated"],
        )
        + region(
            "v2", "THICKNESS", ASTRAL, *at(ASTRAL, "as much as 30 m thick"), shift=1
        )
        + region("v3", "LITHOLOGY", ASTRAL, *at(ASTRAL, "Basalt"))
        + [
            geomaterial("Mafic-composition lava flows"),
            {"type": "relation", "from_id": "v2", "to_id": "missing"},
            {
                "id": "doc-flags",
                "from_name": "flags",
                "type": "choices",
                "value": {"choices": ["ocr noise", "fields swapped"]},
            },
        ]
    )


def test_the_three_readers_of_a_result_agree():
    """ls_export folds a result; labelstudio and build_dataset build on the
    fold, so they see the same spans, at the same place in the text."""
    result = astral_result()
    want = {
        "AGE": "Miocene",
        "THICKNESS": "as much as 30 m thick",
        "LITHOLOGY": "Basalt",
    }
    labels = X.parse_result(result)
    assert {r.label: r.text for r in labels.regions} == want
    assert labels.flags == ("ocr noise", "fields swapped")

    spans, relations, geo, flags = LS.parse_result(ASTRAL, result)
    assert {s.label: s.text for s in spans} == want
    assert all(ASTRAL[s.start : s.end] == s.text for s in spans)
    assert [s.label for s in spans] == ["LITHOLOGY", "THICKNESS", "AGE"]
    assert next(s for s in spans if s.label == "AGE").choices == {
        "age_certainty": ["stated"]
    }
    assert (relations, geo) == ([], "Mafic-composition lava flows")
    assert flags == ["ocr noise", "fields swapped"]

    regions, doc, errors = BD.parse_result(ASTRAL, result)
    assert [(r.label, r.start, r.end) for r in regions] == [
        (s.label, s.start, s.end) for s in spans
    ]
    assert doc["geomaterial"] == geo and doc["flags"] == sorted(flags)
    assert errors == ["relation v2->missing: no such span"]


def test_fold_result_leaves_a_malformed_span_for_the_reader_to_judge():
    two = region("a", "AGE", QT, *at(QT, "Pleistocene"))
    two[0]["value"]["labels"] = ["AGE", "PART"]
    off = region("b", "AGE", QT, 0, 4)
    off[0]["value"]["text"] = "not the text"
    result = (
        two
        + off
        + [
            {
                "id": "c",
                "type": "choices",
                "from_name": "age_certainty",
                "value": {"choices": ["stated"]},
            }
        ]
    )
    assert [r.labels for r in X.fold_result(result).regions] == [
        ("AGE", "PART"),
        ("AGE",),
    ]
    regions, _, errors = BD.parse_result(QT, result)
    assert regions == []
    assert errors == [
        "region a: labels ['AGE', 'PART']",
        "region b: offsets 0-4 don't give 'not the text'",
    ]


def test_one_annotation_of_record_for_the_dataset_and_the_models():
    """build_dataset.annotations and labelstudio.labelled take the same one:
    marked ground truth, else the earliest, by id when the times tie."""
    age = region("x", "AGE", QT, *at(QT, "Pleistocene"))

    def ann(aid, created, **more):
        return annotation(
            aid, age if more.pop("labelled", False) else [], created=created, **more
        )

    def record(anns):
        t = task(9, QT, "t", ["u"], "train", "c", anns)
        first = BD.annotations(t)[0]
        assert first.id == X.annotation_of_record(t)["id"]
        assert bool(LS.labelled(t).spans) == bool(first.regions)
        return first.id

    earliest = [
        ann(12, "2026-12-02T10:00:00Z"),
        ann(11, "2026-12-01T10:00:00Z", labelled=True),
    ]
    assert record(earliest) == 11
    tie = [
        ann(10, "2026-12-01T10:00:00Z"),
        ann(9, "2026-12-01T10:00:00Z", labelled=True),
    ]
    assert record(tie) == 9  # 9 before 10: by number, not as text
    truth = [a | {"ground_truth": a["id"] == 12} for a in earliest]
    assert record(truth) == 12
    skipped = [earliest[1] | {"was_cancelled": True}, earliest[0]]
    assert record(skipped) == 12
    assert X.annotation_of_record({"annotations": []}) is None


def test_offsets_after_a_character_javascript_counts_twice(built):
    _, _, rows = built
    row = by_id(rows)["t_astral"]
    got = {
        s["label"]: s["text"]
        for s in row["spans"]
        if s["provenance"] == "human" and s["label"]
    }
    assert got == {
        "AGE": "Miocene",
        "THICKNESS": "as much as 30 m thick",
        "LITHOLOGY": "Basalt",
    }


# ---------------------------------------------------------------------------
# Provenance, suggestions and records
# ---------------------------------------------------------------------------


def human(row):
    return [s for s in row["spans"] if s["provenance"] == "human" and s["label"]]


def test_origin_and_from_suggestion(built):
    manifest, _, rows = built
    d = by_id(rows)["t_dakota"]
    origins = [s["origin"] for s in human(d)]
    assert origins.count("edited") == 1 and origins.count("manual") == 1
    assert origins.count("accepted") == len(origins) - 2
    for s in human(d):
        assert s["from_suggestion"] == (s["origin"] == "accepted")
        assert s["suggested_by"] == ("rules-v1" if s["origin"] != "manual" else None)
    geo = next(
        s
        for s in d["spans"]
        if s["field"] == "geomaterial" and s["provenance"] == "human"
    )
    assert json.loads(geo["value"]) == "Sandstone" and geo["from_suggestion"] is True
    assert d["suggested_by"] == "rules-v1" and d["predictions_available"] == [
        "rules-v1"
    ]
    # An export without origins: compared with the prediction, all kept.
    q = by_id(rows)["t_qt"]
    assert {s["origin"] for s in human(q)} == {"accepted"}
    acc = manifest["quality"]["acceptance"]["rules-v1"]
    total = {
        k: sum(v[k] for lab, v in acc.items() if lab != "geomaterial")
        for k in ("suggested", "accepted", "edited", "deleted", "added")
    }
    assert total["deleted"] == 1 and total["edited"] == 1 and total["added"] == 1
    assert total["accepted"] + total["edited"] + total["deleted"] == total["suggested"]


def test_rule_values(built):
    _, _, rows = built
    rules = {
        (r["text_id"], s["field"]): json.loads(s["value"])
        for r in rows
        for s in r["spans"]
        if s["provenance"] == "rule"
    }
    assert rules[("t_qtdl", "thickness_m")] == {
        "min_m": None,
        "max_m": 5.0,
        "qualifier": "max",
        "unit": "m",
    }
    assert rules[("t_astral", "age_ma")]["max_name"] == "Miocene"
    assert rules[("t_qtdl", "lithology_geomaterial")]["term"]
    assert rules[("t_tuc", "lithology_geomaterial")]["term"] == "Conglomerate"


def test_record_links_thickness_to_part(built):
    _, _, rows = built
    rec = json.loads(by_id(rows)["t_dakota"]["record"])
    assert (
        rec["scheme_version"] == BD.SCHEME_VERSION and rec["geomaterial"] == "Sandstone"
    )
    parts = [p["text"] for p in rec["parts"]]
    linked = {
        t["text"]: parts[t["part"]] for t in rec["thicknesses"] if t["part"] is not None
    }
    assert linked and set(linked.values()) <= {"Lytle Sandstone", "Glencairn Shale"}
    total = next(t for t in rec["thicknesses"] if "53 to 70 m" in t["text"])
    assert (total["min_m"], total["max_m"], total["part"]) == (53.0, 70.0, None)
    for key in (
        "ages",
        "thicknesses",
        "depositions",
        "lithologies",
        "clasts",
        "consolidations",
        "hazards",
        "parts",
        "flags",
        "note",
    ):
        assert key in rec
    for lith in rec["lithologies"]:
        assert set(lith) == {"text", "start", "end", "role", "geomaterial"}


def test_source_values_and_disagreements(built):
    _, _, rows = built
    d = by_id(rows)["t_dakota"]
    src = {
        s["source_field"]: json.loads(s["value"])
        for s in d["spans"]
        if s["provenance"] == "source"
    }
    assert src["GeoMaterial"]["term"] == "Sandstone"
    assert src["Age"]["raw"] == "Early Cretaceous"
    assert json.loads(d["disagreements"]) == []
    q = by_id(rows)["t_qt"]  # human Pleistocene, UGS field Holocene
    dis = json.loads(q["disagreements"])
    assert [(x["field"], x["source_field"], x["relation"]) for x in dis] == [
        ("age", "Age_Strat", "different")
    ]
    assert any(s["source_field"] == "Composition; Genesis" for s in q["spans"])
    # A PDF row has no source age field.
    assert not [
        s for s in by_id(rows)["t_qtdl"]["spans"] if s["provenance"] == "source"
    ]


def test_shared_text_is_credited_to_its_public_copy(built):
    _, _, rows = built
    q = by_id(rows)["t_qt"]
    assert q["unit_ids"] == ["u3", "u4"] and q["n_units"] == 2
    assert q["publisher"] == "Some State Survey" and q["terms_class"] == "attribution"
    assert q["terms_classes"] == ["attribution", "unknown"]
    assert q["citation"].startswith("A. Mapper, 1999, Map of u4: Some State Survey")


def test_licences(built):
    _, _, rows = built
    r = by_id(rows)
    assert (r["t_astral"]["license"], r["t_astral"]["labels_license"]) == (
        "CC-BY-SA-4.0",
    ) * 2
    assert r["t_dakota"]["license"] == "public domain"
    assert r["t_dakota"]["labels_license"] == T.LABEL_LICENSE == "CC-BY-4.0"


def test_annotators_are_numbers_not_emails(built):
    _, vdir, rows = built
    assert {r["annotator"] for r in rows} == {"annotator_1"}
    for p in vdir.parent.rglob("*"):
        if p.is_file() and p.suffix in (".jsonl", ".json", ".md", ".parquet"):
            assert EMAIL.encode() not in p.read_bytes(), p


# ---------------------------------------------------------------------------
# Label quality, card, versions
# ---------------------------------------------------------------------------


def test_quality_numbers(built):
    manifest, _, _ = built
    q = manifest["quality"]
    assert q["self_agreement"]["tasks"] == 1  # Tuc, twice blind
    assert q["self_agreement"]["LITHOLOGY"]["exact_f1"] == 1.0
    assert q["self_agreement"]["choices"]["basis"] == 0.0  # inferred, then stated
    assert q["blind_vs_suggested"]["tasks"] == 1  # Qt
    assert q["inter_annotator"]["tasks"] == 0
    assert q["source_agreement"]["age (Age_Strat)"] == {"different": 1}
    assert q["lead_time_median_s_by_tier"]["gold"] == 200.0


def test_card(built):
    _, vdir, _ = built
    card = (vdir / "README.md").read_text()
    assert card.startswith("---\n") and "{{" not in card and "<!--" not in card
    for s in BD.SPLITS:
        assert f"path: data/{s}.parquet" in card
    assert "1 task labelled twice, blind both times." in card
    assert "| rules-v1 |" in card and "Version v0.1" in card
    assert "@misc{rocktalk_unit_descriptions_v0_1," in card
    assert "**private** build" in card
    assert "**public** build" in (vdir.parent / "v0.1-public" / "README.md").read_text()


def test_rebuild_is_identical(built, inputs):
    manifest, vdir, _ = built
    export, context, _ = inputs
    assert BD.verify(vdir, export, context) == []
    assert BD.verify(vdir.parent / "v0.1-public", export, context) == []
    assert manifest["inputs"]["context"]["snapshot_at"] == "2026-12-03 10:00:00+00"
    assert manifest["inputs"]["export"]["export_id"] == "7"
    other = export.with_name("other.json")
    other.write_text(export.read_text().replace("Pleistocene", "Pliocene"))
    assert BD.verify(vdir, other, context)


def test_next_version_changelog(built, inputs):
    _, vdir, _ = built
    export, context, out = inputs
    tasks = make_export()
    tasks[5]["annotations"] = [
        annotation(601, region("z", "LITHOLOGY", "Alluvium.", 0, 8))
    ]
    export.write_text(json.dumps(tasks), encoding="utf-8")
    m = BD.build(export, context, "v0.2", out, previous=vdir)
    log = (out / "v0.2" / "CHANGELOG.md").read_text()
    assert m["previous"] == "v0.1"
    assert (
        "## v0.2" in log and "Since v0.1: 1 text added, 0 relabelled, 0 removed" in log
    )
    assert "## v0.1" in log and log.index("## v0.2") < log.index("## v0.1")


# ---------------------------------------------------------------------------
# Normalisers and BIO
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,want",
    [
        ("as much as 5 m thick", (None, 5.0, "max")),
        ("ranges from 53 to 70 m", (53.0, 70.0, None)),
        ("between 5 and 10 ft", (1.524, 3.048, None)),
        ("approximately 11 m thick", (11.0, 11.0, "approx")),
        ("more than 30 m", (30.0, None, "min")),
        ("10 ft (3 m) thick", (3.048, 3.048, None)),
        ("1,200 ft thick", (365.76, 365.76, None)),
        ("5–10 cm", (0.05, 0.1, None)),
        ("2 m or more", (2.0, None, "min")),
        ("generally less than 2 m thick", (None, 2.0, "max")),
        # The cues and forms shared with the record's reader (rules.LEN_CUES).
        ("no more than 5 m", (None, 5.0, "max")),  # not "more than"
        ("in excess of 30 m", (30.0, None, "min")),
        ("averages 5 m", (5.0, 5.0, "average")),
        ("3 or 4 m", (3.0, 4.0, None)),
        ("up to 2 to 3 m", (2.0, 3.0, "max")),  # a row keeps both ends of a range
        ("10−30 m", (10.0, 30.0, None)),  # a minus sign
        (".5 m", (0.5, 0.5, None)),
    ],
)
def test_parse_thickness(text, want):
    got = BD.parse_thickness(text)
    assert (got["min_m"], got["max_m"], got["qualifier"]) == want


def test_a_row_and_a_record_read_the_same_metres():
    """Both shapes come from nlp.record.read_length: the same numbers, each
    in its own words."""
    from nlp import record as REC

    words = {"max": "at_most", "min": "at_least", "average": "about", "approx": "about"}
    for text in (
        "as much as 5 m thick",
        "no more than 12 ft",
        "more than 30 m",
        "2 m or more",
        "approximately 11 m thick",
        "averages 1,200 ft",
        "ranges from 53 to 70 m",
        "10 ft (3 m) thick",
        "5–10 cm",
        "6 in.",
    ):
        row, th = BD.parse_thickness(text), REC.parse_thickness(text)
        assert (row["min_m"], row["max_m"]) == pytest.approx(
            (th.min_m, th.max_m), abs=1e-3
        ), text
        want = (
            "range" if th.qualifier == "range" else words.get(row["qualifier"], "exact")
        )
        assert th.qualifier == want, text


def test_parse_thickness_needs_a_unit():
    assert BD.parse_thickness("a few meters thick") is None
    assert BD.parse_thickness("thin") is None


def test_export_bio(built):
    _, vdir, rows = built
    report = EB.export(vdir)
    labels = json.loads((vdir / "bio" / "labels.json").read_text())
    assert labels["labels"] == list(R.LABELS)
    lines = [
        json.loads(x)
        for s in BD.SPLITS
        if (vdir / "bio" / f"{s}.jsonl").exists()
        for x in (vdir / "bio" / f"{s}.jsonl").read_text().splitlines()
    ]
    assert len(lines) == len(rows)
    for line in lines:
        n = len(line["tokens"])
        assert len(line["tags"]) == len(line["ner_tags"]) == len(line["starts"]) == n
        for sp in line["spans"]:
            k = R.LABELS.index(sp["label"])
            assert line["tags"][sp["token_start"]][k] == EB.B
            assert all(
                line["tags"][t][k] == EB.I
                for t in range(sp["token_start"] + 1, sp["token_end"])
            )
            assert (
                line["text"][
                    line["starts"][sp["token_start"]] : line["ends"][
                        sp["token_end"] - 1
                    ]
                ]
                == line["text"][sp["start"] : sp["end"]]
            )
    astral = next(x for x in lines if x["text_id"] == "t_astral")
    i = astral["tokens"].index("Miocene")
    assert astral["ner_tags"][i] == "B-AGE"
    assert sum(c["misaligned"] for c in report.values()) == 0


def test_label_tags_keep_overlapping_spans():
    offsets = [(0, 5), (6, 10), (11, 15)]
    spans = [("DEPOSITION", 0, 15), ("LITHOLOGY", 6, 10)]
    tags = EB.label_tags(offsets, spans)
    d, lith = R.LABELS.index("DEPOSITION"), R.LABELS.index("LITHOLOGY")
    assert [t[d] for t in tags] == [EB.B, EB.I, EB.I]
    assert [t[lith] for t in tags] == [EB.O, EB.B, EB.O]
    flat, dropped = EB.flat_tags(offsets, spans)
    assert flat == ["B-DEPOSITION", "I-DEPOSITION", "I-DEPOSITION"] and dropped == [
        "LITHOLOGY"
    ]


def test_load_dataset(built):
    datasets = pytest.importorskip("datasets")
    _, vdir, _ = built
    ds = datasets.load_dataset(str(vdir))
    assert set(ds) == set(BD.SPLITS)
    row = ds["test"][0]
    assert row["text_id"] == "t_tuc" and row["tier"] == "gold"
    assert all(
        row["text"][s["start"] : s["end"]] == s["text"]
        for s in row["spans"]
        if s["start"] is not None
    )
