<!--
The dataset card (#243). `rocktalk/nlp/build_dataset.py build` fills in every
{{ name }} from the build (rocktalk/nlp/dataset_card.py), adds the YAML front
matter Hugging Face reads, and writes the result to the version's README.md.
Comments like this one are left out. Edit the prose here; the numbers come
from the build.
-->
# RockTalk map-unit descriptions, hand-labelled

Version {{ version }}, annotation scheme {{ scheme_version }}, labels up to {{ built_on }}.

These are descriptions of map units from US geologic maps, labelled by hand. Each one has
spans for the unit's age, thickness, deposition, lithology, clasts,
consolidation, hazards and named parts, a few choices per span, and a
structured record derived from them: ages in Ma, thickness in metres and
GeoMaterial terms.

{{ variant }}

## Purpose

The labels are for training and scoring models that read a map unit's description and
return a structured record. RockTalk gathers the geologic maps in the USGS
National Geologic Map Database and the state surveys' catalogues, and
reports what the maps say about any area. Its harmonised fields give a
GeoMaterial term and an age range, but nothing about thickness, how a unit
was deposited, what its clasts are made of, or its hazards. Those are in the
prose. Models trained on this dataset:

- pre-annotate later labelling batches (the model in the loop, #245);
- give the baseline scores below (#239);
- fill records for units no one has labelled yet (#236).

## Loading it

```python
import json
from datasets import load_dataset

ds = load_dataset("OWNER/NAME")          # or the path of a local copy
row = ds["train"][0]
for s in row["spans"]:
    if s["start"] is not None:
        assert row["text"][s["start"]:s["end"]] == s["text"]
record = json.loads(row["record"])
```

`data/` holds each split as Parquet (what `load_dataset` reads) and as JSON
Lines. For encoder training, `rocktalk/nlp/export_bio.py` writes token-level
BIO tags.

## Composition

{{ n_texts }} distinct texts ({{ n_characters }} characters) from {{ n_units }} map
units, in {{ n_clusters }} near-duplicate clusters. {{ n_gold }} texts are gold.

One row is one distinct text. Copies (the same text after lowercasing and
collapsing whitespace) are one row, and `unit_ids` lists every map unit that
shares it. Unlabelled texts aren't in the dataset.

**Splits** assign whole clusters, never single texts, so near-copies of a
test text aren't in train (#234). `test_publisher` holds out whole
publishers, to score a model on a source it has never seen. Gold texts are
always in a test split.

{{ split_table }}

**Tiers:** `gold` texts (#235) were labelled blind, with no suggestions
shown, and score everything else. `labelled` texts were labelled with
suggestions shown (#245).

**Where the descriptions come from** (`description_source`):

{{ source_table }}

- `gems_dmu`: a GeMS or NCGMP09 DescriptionOfMapUnits table.
- `lookup_table`: a unit table shipped with the map (UGS, NPS GRI and
  others).
- `attribute`: text carried as polygon attributes.
- `fgdc_metadata`: unit descriptions in the map's FGDC metadata.
- `pdf_text`: read from the map's PDF, by layout rules.
- `pdf_ocr`: the same, from a scanned sheet, after OCR.
- `doc_text`: read from a report or a Word document.

**Publishers.** In the corpus, UGS, AZGS and USGS hold 45% of the described
units (2026-11-24). The task order (#245) samples across publishers, but
the big three still dominate.

{{ publisher_table }}

**Use terms**, per row (#182, #233):

{{ terms_table }}

**How much of the corpus is labelled:**

{{ coverage }}

## Fields

| Field | What it holds |
|---|---|
| `text_id` | The text's id: a hash of its lowercased, whitespace-collapsed form |
| `text` | The text that was labelled (#234's `text_clean`). Every offset points into it |
| `text_raw` | The description as the source gave it |
| `unit_ids`, `n_units` | Every `map_unit` id that shares the text |
| `unit_code`, `name`, `age_text`, `source_lithology` | The unit's code, name, age field and lithology field, from the representative copy |
| `description_source`, `schema_family` | Where the text was read from, and the map's schema |
| `dataset_id`, `dataset_title`, `publisher`, `source_url`, `citation` | The source map |
| `terms_class`, `terms_classes`, `dataset_use`, `public` | The source's use terms; the classes of every copy; whether the publisher allows dataset use; whether the row can be public |
| `license`, `labels_license`, `attribution`, `terms_evidence`, `terms_url` | The text's licence, the labels' licence, the credit line, and where the terms were read |
| `split`, `cluster_id`, `tier` | Split, near-duplicate cluster, and `gold` or `labelled` |
| `record` | The schema record as JSON: lists of ages, thicknesses, depositions, lithologies, clasts, consolidations, hazards and parts, each with offsets, choices and normalised values; the dominant GeoMaterial, flags and a note |
| `spans` | One entry per value (below) |
| `disagreements` | JSON: human values that disagree with the publisher's own fields |
| `scheme_version`, `task_id`, `annotation_id`, `annotator`, `lead_time`, `labelled_at` | The annotation: scheme, Label Studio ids, a label for the annotator (no names), seconds spent, when |
| `suggested_by`, `predictions_available`, `n_relabels` | The pre-annotation the labeller started from, every pre-annotator the task had, and how many more times it was labelled |

Each entry in `spans`:

| Field | What it holds |
|---|---|
| `field` | `age`, `thickness`, `deposition`, `lithology`, `clast`, `consolidation`, `hazard`, `part` (human spans); `age_ma`, `thickness_m`, `lithology_geomaterial` (rule values); `geomaterial`, `flags` (document level); `geomaterial`, `age` (source fields) |
| `label`, `start`, `end`, `text` | The span label and its characters. Null for document-level and source values |
| `value` | JSON. Per-span choices for human spans, normalised numbers or terms for rule values, the raw field and its reading for source values |
| `provenance` | `human`, `rule` or `source` |
| `origin`, `from_suggestion`, `suggested_by` | For human values: `accepted` (a suggestion kept unchanged, so `from_suggestion` is true), `edited` or `manual`; and the pre-annotator that suggested it |
| `source_field` | For source values: the publisher's column, such as `GeoMaterial` or `Composition; Genesis` |
| `rule`, `region_id` | For rule values: the code that computed it, and the human span it came from |

## Collection

1. **Crawl.** RockTalk crawls NGMDB's publication fact pages and the state
   surveys' own catalogues, and downloads the GIS files and PDFs they link.
2. **Ingest.** It recognises each download's schema (GeMS, NCGMP09, UGS, NPS
   GRI and about twenty others) and reads every map unit into a `map_unit`
   row: code, name, age, lithology field and description. Maps with no unit
   table have their description of map units read from the PDF, with OCR for
   scans. `description_source` records which.
3. **Corpus (#234).** A snapshot of the described units, with cleaned text,
   copies collapsed, near-duplicate clusters (MinHash over word 5-grams,
   joined with the groups of the same unit on neighbouring sheets, #220),
   and splits by cluster.
4. **Tasks.** One Label Studio task per distinct text (`ls_tasks.py`). The
   OGDC-8 attribute templates ("[Thickness is no data, ...]: [MSU: ...]")
   are left out: they aren't prose, and rules parse them.

## Labelling

Labelling is done in a self-hosted Label Studio (#244), following the guideline in
`docs/nlp/schema.md` (#241). {{ n_annotators }} annotator(s) so far.

| Label | Marks | Choices per span | Normalised to |
|---|---|---|---|
| `AGE` | "early Holocene to latest Pleistocene", "about 12–30 ka" | certainty; dating method | `age_ma`: Ma, by `harmonize.age` |
| `THICKNESS` | "as much as 5 m thick", "ranges from 53 to 70 m" | kind (total, typical, local, exposed, maximum) | `thickness_m`: min and max in metres, and the qualifier |
| `DEPOSITION` | "Fluvial, deltaic, and marginal marine deposits" | environments; stated or inferred | |
| `LITHOLOGY` | "sandy cobble conglomerate" | role (dominant, subordinate, interbedded, lens, matrix) | `lithology_geomaterial`: a GeoMaterial term, by `harmonize.geomaterial` |
| `CLAST` | "derived from Tertiary volcanic and granitic rocks" | | never the unit's own material |
| `CONSOLIDATION` | "unconsolidated", "well-indurated" | | |
| `HAZARD` | "susceptible to periodic flooding" | type | |
| `PART` | "Lytle Sandstone", "upper part" | | |

A `THICKNESS` linked to a `PART` applies to that part. An unlinked one
applies to the whole unit. At document level, the labeller sets the dominant
GeoMaterial and flags texts that aren't unit descriptions, have swapped
fields, are OCR garbage or hold several units.

{{ label_table }}

**Pre-annotations (#245).** Most tasks open with suggestions that the labeller
accepts, edits or deletes:

- `rules-v1`: regular expressions (`nlp/rules.py`), and the GeoMaterial from
  the publisher's field or the harmoniser;
- `sibling-transfer`: labels copied from a labelled near-duplicate;
- `baseline-<version>`: the encoder trained on earlier batches (#239).

No language model wrote suggestions. Gold tasks had none shown.

**Order.** Gold first, then a representative core of 2,000 tasks (one text
per cluster, stratified by source, publisher, length and region), then
batches chosen by model uncertainty and by the sources there are fewest of.

{{ provenance_table }}

{{ origin_table }}

## Label quality

### Self-agreement

The same annotator labelled a text twice, blind, weeks apart (#235). This is the
ceiling any model or pre-annotator is judged against.

{{ self_agreement }}

### Agreement between annotators

{{ inter_annotator }}

### Pre-annotations accepted

The table counts suggested spans kept unchanged, edited or deleted, and spans the labeller added. A
high acceptance rate saves time but can pull labels toward the suggestion.
The next table measures how far.

{{ acceptance_table }}

### Blind labels against suggested ones

Some texts were labelled once with suggestions and again blind (#245's 2% per batch).

{{ blind_vs_suggested }}

### Against the publishers' own fields

These are human values set against `source` values: the dominant GeoMaterial against
GeMS `GeoMaterial` and other lithology fields (same term, narrower, broader
or different), and the human ages against the source's age field (overlap
or not). {{ n_disagreements }} rows have a disagreement. They stay in the
dataset, listed in `disagreements`. Some are the publisher's error, some the
labeller's.

{{ source_agreement }}

### Values that didn't normalise

{{ n_fixups }} human spans have no rule value because a normaliser couldn't read
them (by label: {{ fixups_by_label }}). That happens with an age
`harmonize.age` can't parse, a thickness with no number, or a lithology no
GeoMaterial term matches ("loam", "breccia", "pebbles"). They're listed in
`fixups.jsonl`, and the spans themselves are in the dataset. A lithology
fix-up usually means the GeoMaterial rules need a term, not that the span is
wrong.

### Pace

{{ pace_table }}

## Known limits

- **Few annotators.** Most texts were labelled once, by one person.
  Self-agreement bounds that person's consistency, not their accuracy.
- **OCR noise.** `pdf_ocr` texts carry OCR errors. They're kept as read,
  so offsets match, and are flagged "OCR garbage" when unreadable.
- **Swapped fields.** The PDF readers sometimes put a unit's name in its age
  field, or the reverse. Such rows are flagged "fields swapped".
- **Several units in one text.** A PDF row can have a neighbouring unit's
  description glued on. These are flagged too.
- **OGDC-8 templates left out.** Attribute dumps that aren't prose aren't in
  the dataset.
- **US maps, in English.** State surveys and the USGS, unevenly: a few
  publishers hold most of the units.
- **Partly labelled.** See "How much of the corpus is labelled" above. The
  labelled share follows the task order, so it isn't a random sample.
- **Scheme {{ scheme_version }}.** Until #241 freezes scheme v1, labels and
  choices may still change between versions. The changelog says when.
- **Rule values are only as good as their rules.** `age_ma`, `thickness_m`
  and `lithology_geomaterial` come from code, not from the labeller. Train on
  the human spans when that matters.

## Licence and attribution

- **Labels:** {{ labels_license }}. This covers the spans, the choices, the
  relations and the records. On text licensed CC BY-SA, the labels take the
  text's licence (`labels_license` per row).
- **Text:** each row's text keeps its source's terms: `terms_class`,
  `license`, and `terms_evidence` with `terms_url` say what they are. Credit
  the source map (`attribution`) when you use a row's text.
- **Public build:** only rows whose source allows a public release
  (`nlp.terms.is_public`: `public_domain` and `attribution` text unless the
  publisher refused, and any publisher that agreed to dataset use).
- **Models:** weights may be published only for a model trained on public
  rows alone (`docs/data_terms.md`, "Datasets and models").

## Baseline scores

{{ baselines }}

## Versions

Each version records the inputs it was built from, and
`build_dataset.py verify` rebuilds it from them and checks that every data
file is identical.

| Input | This version |
|---|---|
| Label Studio export | `{{ export_file }}` (sha256 `{{ export_sha }}…`, export id {{ export_id }}) |
| Context table | `{{ context_file }}`, database snapshot {{ snapshot_at }} |
| Corpus (#234) | {{ corpus_version }} |
| Code | commit `{{ code_commit }}` |

{{ changelog }}

## Citation

```bibtex
{{ bibtex }}
```

Cite the source maps of the rows you use as well (`citation`).

## Datasheet

These are short answers to the questions in Gebru et al., "Datasheets for Datasets".

**Motivation.** It was made to train and score models that turn map-unit descriptions
into structured records, for RockTalk, a free project funded by sponsors.

**Composition.** Each instance is one distinct description with its labels, the map units
that share it, and its source's citation and terms. The labelled texts are a
chosen sample of the corpus, not a random one (see "Order"). Missing values
are null: a unit with no age field, or a span with no rule value. There's
no personal data. Author names appear only in the citations of published
maps.

**Collection.** Descriptions were read from published maps, their tables
and their PDFs (see "Collection"). The labels come from Label Studio, made by
the annotators listed in `annotator` (by number only).

**Preprocessing.** Whitespace collapsed; line-break hyphens joined where the
joined word is a word (#234). The original is in `text_raw`.

**Uses.** Use it for information extraction from geologic descriptions, and for
scoring extractors. Don't use it to decide about a site. A hazard span
records what a map says, not a site investigation.

**Distribution.** The private build lives in a private Hugging Face repo and
in S3. The public build holds only rows whose sources allow it.

**Maintenance.** New versions come as labelling goes on. The changelog lists
what each one adds and changes. Errors in a label are fixed in Label Studio
and appear in the next version.
