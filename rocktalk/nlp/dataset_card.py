"""The dataset card (#243): docs/nlp/dataset_card.md, filled in from a build.

The template is Markdown with ``{{ name }}`` placeholders; :func:`fragments`
computes every one from the version's manifest and rows. HTML comments in the
template are notes for whoever edits it and are left out. The YAML front
matter that Hugging Face reads (licence, task, splits) is generated here, so
its ``configs`` always list the split files that exist.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from nlp import rules as R

DOCS = Path(__file__).resolve().parents[2] / "docs" / "nlp"
TEMPLATE = DOCS / "dataset_card.md"
RESULTS = DOCS / "results.md"  # #239's baseline scores, once they exist
SPLITS = ("train", "dev", "test", "test_publisher")
TOP_PUBLISHERS = 12


def _table(header: list[str], rows: list[list], align: str | None = None) -> str:
    align = align or "l" + "r" * (len(header) - 1)
    sep = ["---:" if a == "r" else "---" for a in align]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(sep) + " |"]
    lines += [
        "| " + " | ".join("" if c is None else str(c) for c in r) + " |" for r in rows
    ]
    return "\n".join(lines)


def _pct(x: float | None) -> str:
    return "–" if x is None else f"{x:.0%}" if x >= 0.1 or x == 0 else f"{x:.1%}"


def _f(x: float | None) -> str:
    return "–" if x is None else f"{x:.2f}"


def _size_category(n: int) -> str:
    return (
        "n<1K"
        if n < 1000
        else "1K<n<10K"
        if n < 10_000
        else "10K<n<100K"
        if n < 100_000
        else "100K<n<1M"
    )


def front_matter(manifest: dict, splits: list[str]) -> str:
    files = "\n".join(f"  - split: {s}\n    path: data/{s}.parquet" for s in splits)
    return f"""---
pretty_name: RockTalk map-unit descriptions, hand-labelled ({manifest["version"]})
language:
- en
license: other
license_name: per-row-source-terms
task_categories:
- token-classification
task_ids:
- named-entity-recognition
tags:
- geology
- geologic-maps
- information-extraction
size_categories:
- {_size_category(manifest["counts"]["texts"])}
configs:
- config_name: default
  data_files:
{files}
---

"""


def _quality_table(q: dict, what: str, empty: str) -> str:
    if not q.get("tasks"):
        return empty
    rows = [
        [lab, _f(v["exact_f1"]), _f(v["overlap_f1"]), v["spans"]]
        for lab, v in q.items()
        if lab in R.LABELS
    ]
    n = q["tasks"]
    out = f"{n:,} task{'' if n == 1 else 's'} {what}.\n\n" + _table(
        ["Label", "Span F1, exact", "Span F1, overlap", "Spans compared"], rows
    )
    if q.get("choices"):
        out += "\n\n" + _table(
            ["Per-span choice", "Same on exactly matched spans"],
            [[k, _pct(v)] for k, v in q["choices"].items()],
        )
    if q.get("geomaterial") is not None:
        out += f"\n\nDominant GeoMaterial: the same term in {_pct(q['geomaterial'])} of the pairs."
    return out


def _acceptance_table(acc: dict) -> str:
    if not acc:
        return "No annotation in this version started from a suggestion."
    rows = []
    for mv, labs in acc.items():
        for lab, c in labs.items():
            lab = "GeoMaterial (document)" if lab == "geomaterial" else lab
            rows.append(
                [
                    mv,
                    lab,
                    c["suggested"],
                    c["accepted"],
                    c["edited"],
                    c["deleted"],
                    c["added"],
                    _pct(c["acceptance"]),
                ]
            )
    return _table(
        [
            "Pre-annotator",
            "Label",
            "Suggested",
            "Accepted unchanged",
            "Edited",
            "Deleted",
            "Added by hand",
            "Acceptance",
        ],
        rows,
        "llrrrrrr",
    )


def _source_table(src: dict) -> str:
    if not src:
        return "No row has both a human value and a publisher's field to compare."
    rels = ("same", "narrower", "broader", "overlap", "different")
    rows = []
    for k, c in src.items():
        n = sum(c.values())
        rows.append([k, n] + [_pct(c.get(r, 0) / n) if r in c else "" for r in rels])
    return _table(
        [
            "Human value against",
            "Compared",
            "Same",
            "Narrower",
            "Broader",
            "Ages overlap",
            "Different",
        ],
        rows,
    )


def _pace(q: dict) -> str:
    if not q["lead_time_median_s"]:
        return "No lead times recorded."
    rows = [[k, v] for k, v in q["lead_time_median_s"].items()]
    rows += [[f"tier: {k}", v] for k, v in q["lead_time_median_s_by_tier"].items()]
    return _table(["Text length (characters)", "Median seconds per task"], rows)


def _coverage(manifest: dict) -> str:
    corpus = (manifest["inputs"] or {}).get("corpus") or {}
    by_source = (corpus.get("counts") or {}).get("by_source")
    mine = manifest["counts"]["by_source"]
    if not by_source:
        return (
            f"This version holds {manifest['counts']['texts']:,} labelled texts. The corpus "
            "manifest wasn't given to the build, so the share of the corpus labelled isn't "
            "shown."
        )
    rows = []
    for src, n in sorted(by_source.items(), key=lambda kv: -kv[1]):
        k = mine.get(src, 0)
        rows.append([src, f"{k:,}", f"{n:,}", _pct(k / n if n else None)])
    return _table(["Description source", "Labelled", "In the corpus", "Share"], rows)


def _counts_table(d: dict, total: int, header: str, top: int | None = None) -> str:
    items = sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))
    rows = [[k, f"{v:,}", _pct(v / total if total else None)] for k, v in items[:top]]
    if top and len(items) > top:
        rest = sum(v for _, v in items[top:])
        rows.append([f"{len(items) - top} others", f"{rest:,}", _pct(rest / total)])
    return _table([header, "Texts", "Share"], rows)


def fragments(manifest: dict, rows: list[dict], vdir: Path) -> dict[str, str]:
    c = manifest["counts"]
    q = manifest["quality"]
    n = c["texts"]
    split_rows = [
        [s, v.get("gold", 0), v.get("labelled", 0), sum(v.values())]
        for s, v in c["by_split_tier"].items()
    ]
    licences = {}
    for r in rows:
        licences.setdefault(r["terms_class"], r["license"])
    terms = _table(
        ["Terms class", "Texts", "Licence of the text"],
        [[k, f"{v:,}", licences.get(k, "")] for k, v in c["by_terms_class"].items()],
    )
    labels = _table(
        ["Label", "Spans", "Texts with one"],
        [
            [
                lab,
                f"{c['spans_by_label'].get(lab, 0):,}",
                f"{c['texts_with_label'].get(lab, 0):,}",
            ]
            for lab in R.LABELS
        ],
    )
    prov = _table(
        ["Provenance", "Values"],
        [[k, f"{v:,}"] for k, v in c["values_by_provenance"].items()],
    )
    origin = _table(
        ["Human spans", "Count"],
        [[k, f"{v:,}"] for k, v in c["human_spans_by_origin"].items()],
    )
    changelog = (vdir / "CHANGELOG.md").read_text(encoding="utf-8")
    changelog = re.sub(r"^# Changelog\s*", "", changelog).replace("\n## ", "\n### ")
    changelog = re.sub(r"^## ", "### ", changelog)
    baselines = "No baseline scores yet: #239 trains the first models on this dataset."
    if RESULTS.exists():
        baselines = re.sub(r"^# .*\n+", "", RESULTS.read_text(encoding="utf-8"))
    code = manifest["code"]
    commit = (code.get("commit") or "unknown")[:12] + (
        " (with local changes)" if code.get("dirty") else ""
    )
    ex = manifest["inputs"]["export"]
    ctx = manifest["inputs"]["context"]
    corpus = (manifest["inputs"] or {}).get("corpus") or {}
    version = manifest["version"]
    variant = (
        "This is the **public** build. It holds only texts whose source allows a public "
        "release (`nlp.terms.is_public`, #233). Label-quality numbers are measured on the "
        "full dataset."
        if manifest["public"]
        else f"This is the **private** build. It holds every labelled text, {c['public']:,} of "
        "them public. The rest come from sources whose terms don't allow redistributing "
        "them, so this build stays private. The public build (`-public`) holds only the "
        "public rows."
    )
    disagree = sum(1 for r in rows if r["disagreements"] != "[]")
    return {
        "version": version,
        "scheme_version": manifest["scheme_version"],
        "built_on": manifest["built_on"] or "–",
        "variant": variant,
        "n_texts": f"{n:,}",
        "n_units": f"{c['units']:,}",
        "n_clusters": f"{c['clusters']:,}",
        "n_gold": f"{c['by_tier'].get('gold', 0):,}",
        "n_characters": f"{c['characters']:,}",
        "n_fixups": f"{manifest['fixups']:,}",
        "n_disagreements": f"{disagree:,}",
        "fixups_by_label": ", ".join(
            f"{k} {v:,}" for k, v in manifest.get("fixups_by_label", {}).items()
        )
        or "none",
        "split_table": _table(["Split", "Gold", "Labelled", "Texts"], split_rows),
        "source_table": _counts_table(c["by_source"], n, "Description source"),
        "publisher_table": _counts_table(
            c["by_publisher"], n, "Publisher", TOP_PUBLISHERS
        ),
        "terms_table": terms,
        "label_table": labels,
        "provenance_table": prov,
        "origin_table": origin,
        "coverage": _coverage(manifest),
        "inter_annotator": _quality_table(
            q["inter_annotator"],
            "labelled blind by two different people",
            "Not measured yet: no task in this export was labelled blind by two people.",
        ),
        "n_annotators": str(len(c["by_annotator"])),
        "n_public": f"{c['public']:,}",
        "self_agreement": _quality_table(
            q["self_agreement"],
            "labelled twice, blind both times",
            "Not measured yet: no task in this export was labelled blind twice (#235's 25 "
            "re-labels).",
        ),
        "blind_vs_suggested": _quality_table(
            q["blind_vs_suggested"],
            "labelled once blind and once with suggestions",
            "Not measured yet: no task in this export has both a blind label and a suggested "
            "one (#245's 2% re-labels).",
        ),
        "acceptance_table": _acceptance_table(q["acceptance"]),
        "source_agreement": _source_table(q["source_agreement"]),
        "pace_table": _pace(q),
        "baselines": baselines,
        "changelog": changelog.strip(),
        "labels_license": manifest["args"]["labels_license"],
        "code_commit": commit,
        "export_file": ex["file"],
        "export_sha": ex["sha256"][:12],
        "export_id": str(ex.get("export_id") or "–"),
        "context_file": ctx["file"],
        "snapshot_at": str(ctx.get("snapshot_at") or "–"),
        "corpus_version": str(corpus.get("version") or "– (#234 not built yet)"),
        "bibtex": _bibtex(
            version, manifest["built_on"], manifest["args"]["labels_license"]
        ),
    }


def _bibtex(version: str, built_on: str | None, labels_license: str) -> str:
    key = "rocktalk_unit_descriptions_" + re.sub(r"\W", "_", version)
    year = (built_on or "")[:4] or "n.d."
    return (
        f"@misc{{{key},\n"
        f"  title  = {{RockTalk map-unit descriptions, hand-labelled, version {version}}},\n"
        f"  author = {{RockTalk}},\n"
        f"  year   = {{{year}}},\n"
        f"  note   = {{Labels {labels_license}; each description keeps its source's terms}}\n"
        f"}}"
    )


def render(manifest: dict, rows: list[dict], vdir: Path) -> str:
    tpl = TEMPLATE.read_text(encoding="utf-8")
    tpl = re.sub(r"<!--.*?-->\n?", "", tpl, flags=re.S)
    values = fragments(manifest, rows, vdir)
    missing = sorted(set(re.findall(r"\{\{\s*(\w+)\s*\}\}", tpl)) - set(values))
    if missing:
        raise KeyError(f"{TEMPLATE}: no value for {missing}")
    body = re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: values[m.group(1)], tpl)
    splits = [s for s in SPLITS if s in manifest["counts"]["by_split_tier"]]
    return (
        front_matter(manifest, splits) + re.sub(r"\n{3,}", "\n\n", body).strip() + "\n"
    )


def quality_json(manifest: dict) -> str:
    return json.dumps(manifest["quality"], indent=2, sort_keys=True)
