# Unit groups across neighboring sheets (#220)

Part of #219. When one publisher maps the same unit on several neighboring sheets, `rocktalk/units/group_units.py` puts its occurrences in one group. An occurrence is `(dataset_id, unit_code_norm)`, one `map_unit_best` row. Groups sit beside `map_unit` and never change it. #221 picks one canonical text per group and #222 serves the groups.

- **Tables** (`migrations/026_unit_group.sql`):
  - `unit_group`: one row per group of two or more occurrences.
  - `unit_group_member`: one row per occurrence. An occurrence is in at most one group.
  - `unit_pair_verdict`: reviewers' verdicts on pairs of occurrences.
- **Rules:** `rocktalk/units/unit_grouping.py`. Pure Python, no DB.
- **CLI:** `rocktalk/units/group_units.py`. Postgres only, no parquet or S3 reads. A full-corpus build takes about 20 s.
- **Labeled sample:** `rocktalk/units/unit_group_labels.csv`, with its strata in `unit_group_labels.strata.json`.

## How a group is made

1. **Candidates.** Two occurrences are candidates when all of these hold:
   - same `dataset.publisher`;
   - same `unit_code_norm`;
   - both datasets are `ingested` and have bboxes within 0.01° of each other.

   Each pair records:
   - `touches` or `overlaps`: overlaps means by more than 0.05° on both axes, as with a compilation over its quads or a new edition over an old one;
   - whether both sheets have the same scale.
2. **Link kinds.** The code alone never makes a link.
   - `identical`: the words of the normalized texts are equal. Texts are lower-cased and NFKC-normalized, curly quotes and dashes are made plain, words split at a line break are joined, and punctuation is dropped.
   - `near_duplicate`: pg_trgm `similarity()` ≥ **0.70** on the first 2,000 characters. This is computed in Python and agrees with Postgres to within 2e-8. Texts under 4 words also need their names to agree.
   - `same_unit`: the texts differ, but the names agree (`unit_grouping.names_agree`). Either the normalized names are equal, or the most specific formal names are.
     - Normalizing drops ages in parentheses and a leading unit code, folds synonyms (`SYNONYM_GROUPS` from `api/search.py`), makes plurals singular, drops "deposits", "undivided", "undifferentiated" and "of", and sorts the words. A typo in one word of six or more letters still agrees.
     - Formal names: "Entrada Formation" ~ "Entrada Sandstone", and "Inkom Formation" ~ "Inkom Formation of Brigham Group". "Ferron Sandstone Member of the Mancos Shale" and "Frontier Sandstone Member of the Mancos Shale" don't agree, and neither do "upper member of the Moenkopi Formation" and "upper member of the Chinle Formation".
     - A name that is only the unit code (`Zi`, `Tb`) is no name. A word code (`water`, `Mine Dump`) is a name.
     - A row with no name, but a text of 8 words or fewer, uses that text as its name. FGDC and attribute sources often store only the name there.
   - `manual`: a `unit_pair_verdict` of `same_text` or `same_unit`. A `different_unit` verdict keeps the pair apart.
3. **No chaining.** Plain union-find would let A~B and B~C pull in a C that is unlike A. Instead:
   - **Text variants.** Variants are built first, from identical, near-duplicate and manual `same_text` links, strongest first. Every member must stay at similarity ≥ **0.65** to the variant's anchor. The anchor is the most trusted source, then the longest text.
   - **Groups.** Variants are joined into a group only through `same_unit` links. A text link that failed the variant check also counts, if the names agree. Every name in a joining variant must agree with every name in the group's anchor variant. A variant's members share a text but can carry different names: AZGS DGM-137 has DGM-138's "very high old alluvial fan" text under DGM-139's name, "old alluvial fan". If any one name were enough, such a variant would join those two units.
   - **Re-checking.** Each merge recomputes the anchor and re-checks every member. A merge that would leave a member failing is not made.
4. **Output.**
   - `kind` is `same_text` when the group has one text variant, else `same_unit`.
   - `text_variant` numbers the texts 1..n; variant 1 holds the anchor.
   - `joined_by`, `score` (the text similarity), `relation`, `same_scale` and `via_*` describe the spanning-tree link through which each member joined. All of them are NULL for the group's anchor.

## Rebuilds

- **What a run rebuilds.** `run --publisher P` (or `--dataset-id`, for that dataset's publisher, or `--all`) rebuilds every group of the publishers it covers, in one transaction per publisher.
- **Ids.** A group whose anchor occurrence is unchanged keeps its integer id and `created_at`. It also keeps `canonical_map_unit_id` when that row is still a member. Ids are still not durable keys: key anything that must survive on `(dataset_id, unit_code_norm)`.
- **Verdicts** are keyed on the two occurrences, so they survive reruns and re-ingests. Load them with `apply-review <csv>`. The CSV needs `dataset_id_a`, `unit_code_norm_a`, `dataset_id_b`, `unit_code_norm_b`, `verdict` (`same_text`, `same_unit`, `different_unit` or `clear`) and an optional `note`. Then rerun the publisher.
- **When to rerun.** Rerun a publisher after a re-ingest, new PDF or OCR rows, or a harmonize pass. Then run #221's `canonical_units.py run --publisher P`. The step is in the per-source "Applying to the live DB" lists.

```sh
uv run python rocktalk/units/group_units.py run --publisher 'Colorado Geological Survey'
uv run python rocktalk/units/group_units.py run --all --dry-run --pairs-csv review/unit_pairs.csv   # every pair, its link and outcome
uv run python rocktalk/units/group_units.py report
```

## Labeled sample and results

- **Draw.** `sample --per-cell 5` drew 231 neighbor pairs: up to 5 per similarity band × publisher cell.
  - Bands: identical, ≥ 0.8, 0.5–0.8, 0.3–0.5, < 0.3, and no text on one side.
  - Publishers: AZGS, UGS, OGS, Colorado GS, SDGS, Vermont GS, USGS, and the rest.
  - The sample has 105 PDF-text sides and 18 OCR sides.
- **Who labeled.** Claude labeled every pair, not a geologist: `same_text`, `same_unit` or `different_unit`.
- **The text dimension.** First labels were made on excerpts. Every pair whose label disagreed with the text measures was then re-checked against the full texts with one written rule. `same_text` means one text is an edit of the other: the shorter is at least 70% inside the longer in shared word runs, and the longer adds at most 2.5× or 25 words, or both are at least 55% covered. That changed 14 labels, seven each way. One was set back by reading: Klf states the same facts reordered.
- **The unit dimension** is judgment from names and content. AZGS piedmont units whose names say different things (e.g. "very high old" vs "old" alluvial fan deposits) are `different_unit`, following #219. Notes say where a label is uncertain.

**Precision and recall** (`evaluate`, 2026-11-24). Labels: 107 `same_text`, 110 `same_unit`, 14 `different_unit`.

| | Links | Correct | Rate |
|---|---|---|---|
| `identical` | 40 | 40 | 1.000 |
| `near_duplicate` | 51 | 51 | 1.000 |
| `same_unit` | 86 | 86 | 1.000 |
| Grouped after the run (same group) | 176 | 176 | 1.000 |

- **Recall.**
  - Text: `same_text` pairs in one variant, 0.850 (population-weighted 0.793).
  - Groups: one-unit pairs in one group, 0.811 (weighted 0.685).
  - The misses are mostly:
    - names that differ (AZGS piedmont names such as "Young tributary alluvium" vs "Holocene alluvium");
    - pairs where neither side has a name;
    - texts where one side is a small part of a long compilation.
- **Caveats.**
  - Zero errors in 91 text links and 86 same-unit links still leaves room for about 3% errors at 95% confidence.
  - The thresholds (0.70 and 0.65) were chosen on this same sample, so the rates are optimistic.
  - A fresh labeled sample, or a geologist's review of `unit_group_labels.csv`, would firm them up.
- **Known cases.**
  - `Qel` on Colorado GS OF-22-12D, 15D, 17D and 18D is one group with one text variant. 18D joins at 0.82 to 15D and passes the anchor check at 0.79.
  - AZGS `Qo` (DGM-138/139) and `Qy2` (DGM-114/130) are in different groups.

**Full corpus** (dry run, 2026-11-24, live data):
- 47,960 occurrences, 25,919 candidate pairs.
- 5,426 groups: 2,422 `same_text` and 3,004 `same_unit`.
- 16,404 occurrences grouped. Members joined by: 2,898 identical, 2,706 near-duplicate, 5,374 same-unit.

`group_units.py report` gives the per-publisher numbers from the tables.

## Open questions from the issue

- **Should groups cross scales?** Yes. Overlapping pairs are allowed and recorded as `relation = 'overlaps'`. The sample's 1:100k and 1:250k compilations over quads were mostly the same unit, and grouping never mislinked them.
- **A size cap, or connected sheets only?**
  - Groups are connected through neighbor links by construction, but there's no size cap.
  - The largest are generic units: OGS `Qal` "Alluvium" has 41 sheets, UGS `Qc` "Colluvium" 38.
  - Every labeled pair inside such groups was the same unit, so no cap for now.
  - If #222 finds them too broad for search, a cap or a `same_scale`-only rule can be added without changing the tables.
- **Name normalization:** answered above. It drops "deposits", plurals and "undivided", and reuses `SYNONYM_GROUPS`.
