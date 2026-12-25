# Labelling plan: order, suggestions and checks (#245)

Part of #232. How the 46,057 distinct unit descriptions go to Label Studio
(#244): in what order, with which suggestions, and what gets checked after
every batch. The code is in `rocktalk/nlp/` (`order.py`, `near_dup.py`,
`transfer.py`, `ls_checks.py`, `ls_progress.py`). `rocktalk/nlp/ls_tasks.py`
runs it.

## The size of the job

| | |
|---|---|
| Distinct prose texts | 46,057 (56,613 described units; OGDC-8 templates left out); 18,337 may go in a public release (#233) |
| Near-duplicate clusters | 42,813, of which 2,464 hold more than one text |
| Characters | 23.3 M in the plan |
| Median text | 321 characters |

Reading alone takes hundreds of hours, so the plan has two aims. The dataset
should be usable wherever labelling stops, and each task should take as
little time as it can without the suggestions biasing the labels.

## Tiers and order

`ls_tasks.py plan` gives every text a `tier` and a `priority` (1 is labelled
first). Numbers are from the live database on 2026-12-03 (plan rebuilt for #259):

| Tier | Texts | Suggestions | What |
|---|---:|---|---|
| `gold` | 150 | none | Labelled blind; scores everything else (#235). Spread by source, length and publisher. `--gold-units` draws #12's sample in first |
| `core` | 2,000 | `rules-v2` | One text per cluster, a proportional sample by source, length, region and publisher, in random order. If labelling stops inside it, what's done is still a fair sample |
| `queue` | 40,663 | `rules-v2`, then `baseline-<version>` | The other clusters' representatives, in batches of about 2,000 (see below) |
| `sibling` | 3,244 | `sibling-transfer` | The other texts of each cluster, last |

A cluster's **representative** is the text the most map units use, then the
one from the most trusted source. Gold, core and queue are representatives
only.

**Queue order** is recomputed for every batch from what's been labelled. A
text's score is the sum of:

- the model's uncertainty (0–1), once the model in the loop exists (#239);
- 0.3 if its rule suggestions hold a `THICKNESS` or `HAZARD` span;
- its source's shortfall, `max(0, 1 − labelled / 300)`. A source with
  fewer than 300 labels so far (`pdf_ocr`, `doc_text`, `attribute`,
  `fgdc_metadata` after the core) is pulled forward until it reaches that.

Each pick counts toward its source, so one rare source can't fill a batch.
Texts a public release can't carry go to the end of the queue, so the public
dataset (#243) gets as many rows as it can. That's each task's `public` flag
(#233, `nlp.terms.is_public`), not its class. A text is public when its class
is public domain or attribution and the publisher hasn't refused dataset use,
or when the publisher has permitted use. So `unknown` texts go last, and a
`restricted` text whose publisher permits use doesn't (#259).
`--nonpublic-in-order` turns that off. A plan made before the flag existed
falls back to the class alone, and `batch` warns about it.

At plan time, with nothing labelled yet, the queue holds 16,740 public texts
before its 23,923 others (18,099 `unknown`, 5,824 `restricted`). The first
batch takes pdf_text 789, gems_dmu 779, pdf_ocr 177, attribute 99,
lookup_table 98 and fgdc_metadata 58, all public. 1,809 of the 2,000 mention
a thickness or hazard. Before #259 the queue went by class alone, and 1,527
of its first 2,000 texts couldn't go in a public release.

## Near-duplicate clusters

`nlp/near_dup.py` is the interim clustering until #234's corpus has its own.

- **Near copies:** MinHash over word 5-grams after `unit_grouping.norm_text`,
  with 20 bands of 6 rows. Each candidate pair is checked by exact Jaccard,
  and pairs at 0.8 or more join a cluster.
- **#220's text variants** (`unit_group_member.group_id, text_variant`) give
  candidate pairs that are checked by containment instead: the share of the
  shorter text's 5-grams found in the longer one, at 0.8 or more. That links a
  description cut at 254 characters (a shapefile field) to its full text,
  which Jaccard misses.

Joining #220's groups whole was tried first. It made a 283-text cluster, and
"Alluvium" chained the groups of three publishers into one. Containment with a
minimum of 5 shingles (9 words) leaves out names and headings such as "Gravel
one" and "Williams Fork Formation".

## Suggestions (pre-annotations)

A task carries one prediction, named by its `model_version`. **A batch holds
one pre-annotator only.** Label Studio's labelling stream
(`/api/projects/<id>/next`, `Task.get_predictions_for_prelabeling`) shows only
the predictions whose `model_version` equals the project's. The first import
with predictions sets the project's version, and it stays until changed.

This was checked on Label Studio 1.23.2. With the project on `rules-v1`, a
`sibling-transfer` task came up in the stream with no suggestion. After the
setting changed, it came up with its suggestion. (`GET /api/tasks/<id>`
returns every prediction, so the Data Manager's preview doesn't show the
problem.)

So after importing a batch, set *Settings → Annotation → Prelabeling* to the
version that `batch` printed. `PATCH /api/projects/<id>` with
`{"model_version": "..."}` does the same.

- **`rules-v2`** (`nlp/rules.py`, #246): regex spans, the GeoMaterial from
  `source` values or rule answers ≥ 0.7, and the "fields swapped" flag.
  The name is `rules.VERSION`. It was `rules-v1` until 2026-12-09; v2 adds
  hyphenated and plural environment keywords ("shallow-marine",
  "melt-water", "glacial-lake") and thicknesses written "12-m-thick" or
  in words ("several meters thick"), and the keywords `nlp/mine_keywords.py`
  found in text the rules left unmarked (rock names such as "monzogranite"
  and "wackestone", "welded", "terrace deposits", "erupted", "renewed
  movement"). A worded thickness has no value, so an accepted one shows up
  under `thickness_no_number`.
- **`rules-v3`** (2026-12-22): from the n-gram mining
  (`review/keywords-ngrams/shortlist.txt`). Two logic fixes: an age carried
  by correlation ("correlated with Pleistocene strata") keeps its span with
  `age_method: correlation` instead of being dropped, and the relation hand
  no longer eats an environment keyword after a comparison ("more than
  23 m Flood-plain alluvium"; the object-of-relation drops stay). New
  keyword forms: age suffixes "cal. yr B.P.", "14C yr" and bare "m.y."; the
  inverted thickness "as thick as 25 m"; bare "proglacial"; size-modifier
  compounds before a rock noun ("fine sandy", "coarse gravelly"); clasts
  "eroded from"; HAZARD "stream/sheet flooding" and "lateral erosion"; PART
  "Sandstone member" (lowercase and plural rank words). Tasks imported
  before a version bump keep their earlier prediction.
  Tasks imported earlier keep their `rules-v1` prediction.
- **`sibling-transfer`** (`nlp/transfer.py`): the labelled text of the cluster
  most like the sibling (`difflib` ratio) is aligned with it character by
  character.
  - A span moves when both its ends fall in matched text and the text
    there is the same, ignoring case and whitespace. An edited span is
    dropped, so a changed number never moves.
  - A span the alignment can't place still moves when its text occurs
    exactly once in both texts (a reordered sentence).
  - Choices go with their span. A relation moves when both its ends do.
  - The GeoMaterial is copied. Flags and the note are not.
  - The task records `transfer_from` and `transfer_similarity`.
  - A sibling whose best match is under 0.8 similarity imports with no
    suggestions: the alignment would place too little to save the clicks
    it costs. `progress` measures the transfer's acceptance from the
    siblings that carry one.
- **`baseline-<version>`**: the model in the loop (#239). Its suggestions
  and uncertainty pass through `ls_model.py predict` (see the cycle below).
  The batch then takes the most uncertain texts and keeps
  `data.model_uncertainty`.
- **No LLM suggestions by default.** They'd bring in Anthropic's terms on
  training models (#233), and they pull labels toward the model's answers.

**Keeping suggestions from biasing labels:**

- Gold has no suggestions.
- Every batch after the core adds blind re-labels: 2% of the batch size,
  drawn from earlier labelled tasks that aren't gold. Each is a second task
  over the same text, with `tier` `relabel`, `relabel_of` set and no
  prediction, put at a random place in the batch. A text is re-labelled at
  most once.
- `progress` reports the acceptance rate of each pre-annotator, and the span
  agreement between each re-label and the first label.

## Task fields

These are added to #244's task data. All of them are hidden from the
labeller, and they all show as Data Manager columns.

| Field | |
|---|---|
| `cluster_id`, `cluster_size`, `near_duplicates` | Cluster, its number of texts, and this text's near-duplicate links |
| `tier`, `priority` | As above; `priority` 1 is first |
| `batch`, `preannotator` | `03-queue`, and the `model_version` shown (`none` when blind) |
| `relabel_of` | Blind re-labels only: the `text_id` labelled before |
| `length`, `length_bucket`, `region` | For strata and pace (`region` is coarse, from the dataset's bbox centre) |
| `hint` | `THICKNESS` / `HAZARD` if the rules found them |
| `source_geomaterial`, `source_genesis` | The GeMS GeoMaterial and the UGS `Genesis`, for the checks |
| `geomaterial_prefill`, `flags_prefill` | What the rules pre-fill |
| `model_uncertainty` | From the model in the loop |
| `transfer_from`, `transfer_similarity` | Sibling transfer only |

## The cycle

```sh
L="uv run python rocktalk/nlp/ls_tasks.py"
$L plan --out review/ls_plan.json                      # once; with --export after re-ingests
$L batch --plan review/ls_plan.json --out review/ls_batches/01.json        # gold
# import and set the pre-annotator in one step (or both by hand, docs/nlp/labelstudio.md):
$L import --project-id 1 --batch review/ls_batches/01.json   # --dry-run shows the counts first
# ... label, then export every task (docs/nlp/labelstudio.md):
$L export --project-id 1 --out ls_export.json
$L score --export ls_export.json                       # #235: the rules against gold
$L batch --plan review/ls_plan.json --export ls_export.json --out review/ls_batches/02.json   # core
$L checks --export ls_export.json --batch 02-core --project-id 1 --post
$L progress --plan review/ls_plan.json --export ls_export.json --batches review/ls_batches/*.json
# with the model in the loop (#239):
$L pending --plan review/ls_plan.json --export ls_export.json --out review/ls_queue.json
<ls_model.py> predict <model> review/ls_queue.json   # #239
$L batch --plan review/ls_plan.json --export ls_export.json \
    --model-predictions review/ls_queue.json --out review/ls_batches/04.json
# score a model the same way once it has predictions:
$L score --export ls_export.json --model-predictions review/ls_queue.json
# siblings, last (or any time, to measure sibling-transfer early):
$L batch --plan review/ls_plan.json --export ls_export.json --tier sibling --out review/ls_batches/09.json
```

- `batch` picks the first tier with texts not yet imported. `--tier`
  overrides that.
- `plan --export` keeps the tier of every text already in Label Studio, so
  a re-plan after new ingests doesn't move gold or the core.
- `--model-predictions` also reads JSON lines
  (`{"text_id", "model_version", "result", "uncertainty"}`).

## Checks on every batch

`ls_tasks.py checks` (`nlp/ls_checks.py`) lists labelled tasks to look at
again:

| Check | Lists |
|---|---|
| `age_unparsed` | `AGE` spans `harmonize/age.py` can't parse |
| `thickness_no_number` | `THICKNESS` spans with no number, in digits or words |
| `thickness_worded` | `THICKNESS` spans whose number is in words only ("several metres thick"): the worded form the rules suggest on purpose, each needing a decision when the record is built |
| `thickness_kind_missing` | a `THICKNESS` span with no kind chosen |
| `no_dominant_lithology` | no `LITHOLOGY` span with role `dominant` |
| `environment_missing` | a `DEPOSITION` span with no environment chosen |
| `environment_outside_vocabulary` | an environment not in the vocabulary (from an older config) |
| `hazard_type_missing` | a `HAZARD` span with no type chosen |
| `relation_orphan` | a `THICKNESS` span with no `applies_to` relation while the task names a `PART` — an unlinked thickness applies to the whole unit, so only a thickness beside named parts is listed |
| `genesis_disagrees` | UGS `Genesis` names an environment family that no `DEPOSITION` span has |
| `geomaterial_disagrees` | the GeMS GeoMaterial and the labelled one are on different branches of the tree |
| `geomaterial_missing` | the task names no dominant GeoMaterial |
| `needs_second_look` | the task carries the "needs a second look" flag |
| `has_note` | the labeller left a note |

- Tasks flagged "not a unit description" or "OCR garbage" are skipped by the
  lithology, Genesis and GeoMaterial checks; "several units in one text" is
  skipped by them too (there needn't be one dominant material).
- The Genesis crosswalk is the environment patterns, run over the Genesis
  value, plus a few extra terms ("volcanic", "human derived", "gravity
  slide"). 3,083 of the 3,542 texts with a Genesis map to an environment.
  The 459 that don't are mostly igneous or metamorphic, which have no
  depositional environment.
- `--post` creates one Data Manager view per check (`POST /api/dm/views`),
  filtered on task ids. Runs of ids become ranges, and a check needing more
  than 500 filters is split into parts. Re-running it with the same
  `--batch` replaces its earlier views instead of adding another set.
  `--views` writes the payloads instead.
- `--post` reads `LABEL_STUDIO_URL` and `LABEL_STUDIO_API_KEY`. The key is a
  personal access token, exchanged at `/api/token/refresh/`; 1.23 turns legacy
  tokens off per organization. A legacy token is still accepted.
- Checked on 1.23.2: each view returned exactly the tasks its check listed.

## Progress report

After the core, `ls_tasks.py progress` gives what the go / no-go decision
on all 46,057 texts needs:

- labelled texts done and left, per tier;
- median seconds per task by length bucket (Label Studio's `lead_time`),
  and the hours left at that pace;
- the acceptance rate of each pre-annotator: the share of suggested spans
  kept unchanged, per label, plus GeoMaterial outcomes;
- the failure rate of each check;
- the span F1 of the blind re-labels against the first labels, per label,
  and the agreement of the per-span choices on the spans they matched
  (spans agreeing but choices differing shows there, not in the F1).

A suggested span counts as `accepted` when the final annotation has the same
label, offsets and choices. It's `edited` when a span with the same label
overlaps it, and `deleted` otherwise. Spans the labeller made alone count as
`added`. The suggestions shown come from the batch files (`--batches`),
because the export lists predictions by id only.

## Not done here

- `split`: #234 assigns it, and its clusters replace `near_dup.py`'s.
- Gold's self-agreement re-labels (25 tasks, #235); `score.py` scores
  whatever pre-annotator is named (`ls_tasks.py score`).
- The Label Studio stack, project settings, export and backups (#244): [labelstudio.md](labelstudio.md).
