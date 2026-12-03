# The encoder in the labelling loop (#239)

Part of #232. A span tagger trained on the hand labels. It does three jobs:

- **Model in the loop (#245):** it pre-annotates each new labelling batch as `baseline-…` predictions, and its uncertainty orders the batch.
- **Baseline (#243):** its gold scores go on the dataset card.
- **Coverage (#236):** it fills records for units not labelled yet.

**Status (2026-12-03):** built and tested on silver labels (the `rules-v1` suggestions). No hand labels exist yet. Gold scores wait on #235, and the first real model on the first 2,000 labels (#245).

The generative LLM baseline that #239 first planned is dropped. The epic's models are NER-style taggers.

## The loop

After each batch of about 2,000 tasks, export the Label Studio project as JSON, then:

```sh
# retrain on every annotation in the export: about 5 min for 2,000 texts
uv run --group encoder python rocktalk/nlp/ls_model.py train review/ls_export.json --corpus-version <#234 snapshot>
# gold scores, next to the rules (#235's gold tasks: tier gold or split test)
uv run --group encoder python rocktalk/nlp/ls_model.py predict review/nlp/models/<version> review/ls_export.json \
    --out review/ls_export.baseline.json
uv run --group encoder python rocktalk/nlp/ls_model.py score review/ls_export.json --split gold \
    --pred review/ls_export.baseline.json --pred-from prediction:rules-v1 --pred-from prediction:<version>
# pre-annotate the next batch (#245: ls_tasks.py pending, then batch)
uv run --group encoder python rocktalk/nlp/ls_model.py predict review/nlp/models/<version> queue.json --out queue.baseline.json
# publish to s3://$BUCKET_NAME/nlp/models/baseline/<version>/ (#236)
uv run python rocktalk/nlp/artifacts.py publish review/nlp/models/<version>
```

- **Which labels it trains on.** Each task's ground-truth annotation, or else its earliest one that wasn't skipped. Later annotations are blind re-labels (#235, #245) and don't replace it. `--from prediction:rules-v1` trains on a pre-annotator's suggestions instead, which is how the pipeline was tested.
- **Splits.** Gold tasks (`tier: gold`, or a `test` / `test_publisher` split) are never trained on. Dev is the task's `split` from #234; until that exists, a stable hash of `text_id` puts 10% in dev.
- **Version.** The model's version is `baseline-<corpus version>-<git sha>`. It names the model folder and is the Label Studio `model_version`, which #245's `batch` matches by the `baseline-` prefix.
- **Folder.** The model folder holds the weights, the tokenizer, `tagger.json` (labels, choice lists, settings, training log), `card.md` and `metrics.json`. The last two are in the format #236's `nlp/artifacts.py` publishes. `metrics.json` has the dev scores; its `gold` entry stays empty until gold exists.

## The model

`rocktalk/nlp/encoder.py`. The base is a pretrained encoder, `microsoft/deberta-v3-base` by default. Any Hugging Face encoder works through `--base`, including a local folder.

- **Spans:** BIO tags per label, eight labels with O/B/I each (`rocktalk/nlp/bio.py`), so spans of different labels may overlap. Tags are set on the encoder's own subword tokens, from the character spans. Predicted spans are widened to whole words, as Label Studio's word granularity selects them.
- **Per-span choices:** one small classifier per choice control: age certainty and method, thickness kind, environment, basis, role and hazard type. Each reads the span's first, last and mean token states, plus its label. Single choices have a "none" class, since a labeller may leave one blank. Environment is multi-label.
- **Not predicted:**
  - THICKNESS → PART relations come from the rules' heuristic (`nlp.rules.relations`), run over the model's spans.
  - GeoMaterial and flags are copied from the task's `rules-v1` prediction, or from #245's `*_prefill` fields.
- **Long texts:** read in 512-token windows that overlap by 128 tokens. Each token is read from the window where it has most context. In training, a text too long for one batch is split into pieces.
- **Uncertainty:** each token gets 1 − Π over labels of max(P(O), P(B), P(I)). A task's uncertainty is the mean of its 10 least sure tokens, so a long text isn't diluted by its easy tokens. `predict` writes it as `data.model_uncertainty`, and as the prediction's `score` (1 − uncertainty), which Label Studio can sort by. Each span also gets a `score`: the mean probability of its tags.

### On an 8 GB Turing GPU (RTX 2070 SUPER)

- fp16 autocast with fp32 weights. Turing has no bf16, and transformers 5 loads checkpoints in their stored dtype, so weights are cast to fp32 first.
- SDPA attention where the model supports it (ModernBERT). DeBERTa has no SDPA and runs eager.
- The input embeddings stay frozen. DeBERTa-v3's 128k-word matrix would otherwise cost about 1.2 GB of gradients and optimizer state.
- A batch holds at most 4,096 padded tokens and 32 windows. DeBERTa's relative-position tensors grow with the number of windows, not their length, so a batch of 180 short texts runs out of memory. Peak use is about 6.5 GB.
- Epochs: about 60,000 text passes, between 3 and 15 epochs (`auto_epochs`), so a retrain stays well under an hour as labels grow.

## Pipeline check on silver labels (2026-12-03)

These runs trained on the `rules-v1` suggestions for all 42,782 distinct texts, and scored against the same suggestions on held-out dev texts. That shows the model can learn the labels and how long it takes. It says nothing about whether the labels are right. Times are on the workstation's RTX 2070 SUPER.

| Base | lr | Train texts | Epochs | Retrain | Dev F1 exact | Dev F1 overlap |
|---|---:|---:|---:|---:|---:|---:|
| ModernBERT-base | 3e-5 | 2,000 | 10 | 3.0 min | 0.646 | 0.788 |
| DeBERTa-v3-base | 3e-5 | 2,000 | 10 | 3.5 min | 0.687 | 0.808 |
| DeBERTa-v3-base | 5e-5 | 2,000 | 15 | 5.3 min | 0.802 | 0.876 |
| DeBERTa-v3-base | 5e-5 | 38,459 (all) | 3 | 17.3 min | 0.921 | 0.949 |

Per label, DeBERTa-v3-base at 5e-5. Dev is 1,000 texts for the 2,000-text model and 2,000 for the full one:

| Label | F1 overlap, 2,000 | F1 exact, 2,000 | F1 overlap, all | F1 exact, all |
|---|---:|---:|---:|---:|
| AGE | 0.821 | 0.686 | 0.913 | 0.841 |
| THICKNESS | 0.838 | 0.697 | 0.896 | 0.831 |
| DEPOSITION | 0.843 | 0.738 | 0.933 | 0.902 |
| LITHOLOGY | 0.928 | 0.893 | 0.978 | 0.969 |
| CLAST | 0.495 | 0.232 | 0.781 | 0.645 |
| CONSOLIDATION | 0.905 | 0.846 | 0.981 | 0.970 |
| HAZARD | 0.381 | 0.333 | 0.679 | 0.429 |
| PART | 0.797 | 0.685 | 0.895 | 0.852 |

Per-span choices on matched spans, 2,000 / all: age certainty 0.98 / 1.00, age method 0.84 / 0.96, thickness kind 0.93 / 0.99, environment 0.80 / 0.96 (exact set), basis 0.97 / 1.00, role 0.96 / 0.99.

Notes:

- **Default base: DeBERTa-v3-base.** It scored above ModernBERT-base at the same settings, for 0.5 min more. ModernBERT stays an option (`--base answerdotai/ModernBERT-base`). It's the encoder #240 can continue pretraining: DeBERTa-v3's release has no masked-LM head.
- **Recall runs ahead of precision** (0.94 against 0.82 by overlap at 2,000 texts, 0.98 against 0.92 on all). Some of that is the model marking things the rules miss, which silver counts as false positives. Decoding by P(B)+P(I) > P(O), instead of argmax, changed nothing (0.862 against 0.862).
- **CLAST and HAZARD are weak** with this few examples: 177 and 22 dev spans. The batch order's thickness and hazard hint (#245) is there to feed them.

## Inference

The full-silver model, on a random 5,000 tasks (GPU) and 500 of them (CPU):

| Where | Texts/min | Units/min | Whole corpus (42,782 texts) |
|---|---:|---:|---:|
| RTX 2070 SUPER, fp16 | 17,862 | 21,956 | 2.4 min |
| CPU, 16 threads, fp32 | 222 | 294 | 3.2 h |

A new dataset of a few hundred units runs on CPU in a minute or two (`predict --device cpu`).

Uncertainty on those 5,000 tasks: median 0.05, p90 0.27, max 0.58.

## What's left in #239

- Gold scores per label, per choice and per stratum, for `rules-v1` (the floor) and the encoder, in `docs/nlp/results.md` and the card. Self-agreement (#235) is the ceiling. Needs #235's gold set.
- The first real model, after the 2,000-task core (#245). Then the acceptance rate of `baseline-…` suggestions per batch (#243's `from_suggestion`, #245's report).
- Thickness in metres and age overlap in `score.py`. These need #241's record conversion.
