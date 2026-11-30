"""Label Studio labelling config, tasks and predictions (#244).

The config is generated from the choice lists in :mod:`nlp.rules` and the
GeMS GeoMaterial dictionary, so a pre-annotation can only use values the
config offers. Control names (``from_name``) used in predictions:

* ``label``: the span labels (``nlp.rules.LABELS``), over ``text``;
* per-span choices, shown when a span with that label is selected:
  ``age_certainty``, ``age_method`` (AGE), ``thickness_kind`` (THICKNESS),
  ``environment``, ``basis`` (DEPOSITION), ``role`` (LITHOLOGY),
  ``hazard_type`` (HAZARD);
* ``rel``: the THICKNESS -> PART relation ``applies_to``;
* document level: ``geomaterial`` (the dominant GeoMaterial, a taxonomy),
  ``flags`` and ``note``.

In Label Studio's JSON, a span's per-span choices are separate result items
that share the span's ``id``.
"""

from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import quoteattr

from nlp import rules as R

GEOMATERIAL_DICT = (Path(__file__).resolve().parent.parent / "harmonize" / "vocab"
                    / "geomaterial_dict.csv")

FLAGS = ("not a unit description", "fields swapped", "OCR garbage", "several units in one text",
         "needs a second look")

# Label -> (background colour, hotkey)
_LABEL_STYLE = {
    "AGE": ("#7b61ff", "a"), "THICKNESS": ("#e5484d", "t"), "DEPOSITION": ("#12a594", "d"),
    "LITHOLOGY": ("#f76b15", "l"), "CLAST": ("#ab4aba", "c"), "CONSOLIDATION": ("#3e63dd", "o"),
    "HAZARD": ("#ffc53d", "h"), "PART": ("#8d8d86", "p"),
}

# (control name, label it belongs to, values, single/multiple)
PER_SPAN: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    ("age_certainty", "AGE", R.AGE_CERTAINTY, "single"),
    ("age_method", "AGE", R.AGE_METHODS, "single"),
    ("thickness_kind", "THICKNESS", R.THICKNESS_KINDS, "single"),
    ("environment", "DEPOSITION", tuple(dict.fromkeys(e for e, _ in R.ENVIRONMENTS)), "multiple"),
    ("basis", "DEPOSITION", R.DEPOSITION_BASIS, "single"),
    ("role", "LITHOLOGY", R.LITHOLOGY_ROLES, "single"),
    ("hazard_type", "HAZARD", R.HAZARD_TYPES, "single"),
)


@lru_cache(maxsize=1)
def geomaterial_tree() -> dict[str, list[str]]:
    """GeoMaterial term -> its path from the root (names), from the HierarchyKey."""
    with open(GEOMATERIAL_DICT, newline="", encoding="utf-8-sig") as fh:
        rows = [(r["HierarchyKey"].strip(), r["GeoMaterial"].strip()) for r in csv.DictReader(fh)]
    by_key = dict(rows)
    out = {}
    for key, name in rows:
        parts = key.split(".")
        out[name] = [by_key[".".join(parts[:i])] for i in range(1, len(parts) + 1)]
    return out


def _taxonomy_xml() -> str:
    tree: dict = {}
    for path in geomaterial_tree().values():   # CSV order: parents before children
        node = tree
        for name in path:
            node = node.setdefault(name, {})

    def render(node: dict, depth: int) -> str:
        pad = "  " * depth
        return "".join(
            f"{pad}<Choice value={quoteattr(k)}>\n{render(v, depth + 1)}{pad}</Choice>\n" if v
            else f"{pad}<Choice value={quoteattr(k)}/>\n" for k, v in node.items())
    return render(tree, 3)


def label_config() -> str:
    """The Label Studio labelling config (XML)."""
    labels = "".join(
        f'      <Label value="{lab}" background="{_LABEL_STYLE[lab][0]}" hotkey="{_LABEL_STYLE[lab][1]}"/>\n'
        for lab in R.LABELS)
    per_span = ""
    for name, lab, values, choice in PER_SPAN:
        opts = "".join(f"        <Choice value={quoteattr(v)}/>\n" for v in values)
        per_span += (
            f'    <View visibleWhen="region-selected" whenTagName="label" whenLabelValue="{lab}">\n'
            f'      <Header value="{name.replace("_", " ")}" size="6"/>\n'
            f'      <Choices name="{name}" toName="text" perRegion="true" choice="{choice}"'
            f' showInline="true">\n{opts}      </Choices>\n    </View>\n')
    flags = "".join(f"      <Choice value={quoteattr(f)}/>\n" for f in FLAGS)
    return f"""<View>
  <Header value="$header" size="5"/>
  <Text name="context" value="$context"/>
  <Labels name="label" toName="text">
{labels}  </Labels>
  <Text name="text" value="$text" granularity="word"/>
  <Relations name="rel" toName="text">
    <Relation value="applies_to"/>
  </Relations>
  <View style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px">
{per_span}  </View>
  <Header value="Dominant GeoMaterial" size="6"/>
  <Taxonomy name="geomaterial" toName="text" maxUsages="1" leafsOnly="false">
{_taxonomy_xml()}  </Taxonomy>
  <Header value="Flags" size="6"/>
  <Choices name="flags" toName="text" choice="multiple" showInline="true">
{flags}  </Choices>
  <TextArea name="note" toName="text" rows="2" maxSubmissions="1" placeholder="Note"/>
</View>
"""


def prediction(sugg: R.Suggestions, model_version: str, geomaterial: str | None = None,
               flags: list[str] | None = None) -> dict:
    """One Label Studio prediction from rule suggestions plus document-level values."""
    result = []
    for i, sp in enumerate(sugg.spans):
        rid = f"r{i}"
        where = {"start": sp.start, "end": sp.end, "text": sp.text}
        result.append({"id": rid, "from_name": "label", "to_name": "text", "type": "labels",
                       "value": {**where, "labels": [sp.label]}})
        for name, values in sp.choices.items():
            result.append({"id": rid, "from_name": name, "to_name": "text", "type": "choices",
                           "value": {**where, "choices": values}})
    for a, b in sugg.relations:
        result.append({"type": "relation", "from_id": f"r{a}", "to_id": f"r{b}",
                       "direction": "right", "labels": ["applies_to"]})
    path = geomaterial_tree().get(geomaterial) if geomaterial else None
    if path:
        result.append({"id": "doc-geomaterial", "from_name": "geomaterial", "to_name": "text",
                       "type": "taxonomy", "value": {"taxonomy": [path]}})
    if flags:
        result.append({"id": "doc-flags", "from_name": "flags", "to_name": "text",
                       "type": "choices", "value": {"choices": flags}})
    return {"model_version": model_version, "result": result}
