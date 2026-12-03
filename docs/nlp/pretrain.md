# Pretraining a spaCy span model on the descriptions (#240)

Part of #232. #240 asks whether a model trained on the hand labels extracts better when it first learns from RockTalk's unlabelled descriptions. #240's text describes an LLM: next-token pretraining with LoRA. The models #232 wants are spaCy pipelines, so the experiment is run in spaCy terms. Does a `spancat` model do better when its token-to-vector layer (`tok2vec`) starts from the 42,782 descriptions?

There are two ways to use the text, alone or together:

- **Corpus vectors:** floret vectors trained on the descriptions. floret builds each word's vector from character n-grams, so rare and misspelt words still get one: "diamicton", "Pliestocene", unit codes. `tok2vec` reads them as static vectors.
- **`spacy pretrain`:** `tok2vec` is pretrained on the raw text by predicting each word's first and last 4 characters from its context. Training then starts from those weights (`[initialize] init_tok2vec`).

**Status:** the real go/no-go needs hand labels: #235's gold set, and training labels from #245's batches via #243's export. None exist yet. Until then, the [silver pilot](#silver-pilot) rehearses the whole experiment on the rules' suggestions (`rules-v1`).

On those silver labels, `spacy pretrain` adds 2.5–4.6 points of span F1, about as much as four times the labels, and corpus vectors add about 1. Pretraining also made the model lose one rare label, CLAST.

- **Code:** `rocktalk/nlp/pretrain.py` (`corpus`, `docbin`, `run`, `report`) and `rocktalk/nlp/floret_vectors.py`.
- **Pipeline config:** `rocktalk/nlp/spacy/spancat.cfg`.
- **Tests:** `tests/test_nlp_pretrain.py`. The spaCy ones run with `uv run --group nlp pytest`.
- **Dependencies:** the `nlp` group (`spacy`). Everything runs on CPU.

## Steps

```sh
C=units.parquet           # #234's corpus; the pilot used a provisional split (below)
R=runs/pretrain

# 1. Train-split text: pretrain.jsonl for spacy pretrain, floret.txt (spaCy tokens) for floret
uv run --group nlp python rocktalk/nlp/pretrain.py corpus --corpus $C --out $R
# 2. Corpus vectors (floret has no Python 3.13 wheel, so it runs in its own 3.12 environment)
uv run --no-project --python 3.12 --with floret==0.10.5 python rocktalk/nlp/floret_vectors.py $R/floret.txt $R/vectors.floret
uv run --group nlp python -m spacy init vectors en $R/vectors.floret $R/vectors --mode floret
# 3. Pretrain tok2vec, once without and once with the vectors (the layer's shape differs)
uv run --group nlp python -m spacy pretrain rocktalk/nlp/spacy/spancat.cfg $R/chars --paths.raw_text $R/pretrain.jsonl
uv run --group nlp python -m spacy pretrain rocktalk/nlp/spacy/spancat.cfg $R/chars_vec --paths.raw_text $R/pretrain.jsonl \
    --paths.vectors $R/vectors --components.tok2vec.model.embed.include_static_vectors true
# 4. Labels as DocBins: nested train samples, dev_early (for early stopping), dev, dev_publisher
uv run --group nlp python rocktalk/nlp/pretrain.py docbin --corpus $C --out $R/silver
# 5. The grid: 4 arms x train sizes x 3 seeds, 8 at a time; prints the report at the end
uv run --group nlp python rocktalk/nlp/pretrain.py run --docbins $R/silver --out $R/grid \
    --arm vectors:vectors=$R/vectors \
    --arm pretrain:init_tok2vec=$R/chars/model-last.bin \
    --arm both:vectors=$R/vectors:init_tok2vec=$R/chars_vec/model-last.bin
uv run --group nlp python rocktalk/nlp/pretrain.py report $R/grid/results.jsonl
```

- **Pretraining text:** only the train split. Dev, test, gold and held-out-publisher texts stay unseen, even unlabelled.
- **Terms (#233):** a model whose weights may be published is trained on public rows alone, so pass `--release public` to both `corpus` and `docbin`. The rule is `nlp.terms`'s: the corpus's `public` column, or else `terms_class` and the publisher's `dataset_use`. A private model (the default, `--release private`) uses every row. In the pilot corpus, public text is 35% of the train split: 11,738 texts and 975k tokens.
- **Resuming:** `run` skips a model that is already trained and scored, so arms can be added to a grid later.

## Silver pilot

Run on 2026-12-03 to test the plumbing, and to see whether the effect is large enough to be worth the gold run. **The labels are the rules' own output (`rules-v1`), dev sets included.** The scores measure how well a model copies the rules, not how well it reads a description. This is a proxy, not the go/no-go.

### Setup

- **Corpus:** a provisional stand-in for #234, read from the live DB. It has one row per distinct cleaned description (`ls_tasks`' text key and template filter), 42,782 in all.
  - Texts are clustered by MinHash near copies (word 5-grams, Jaccard ≥ 0.8) and #220 unit groups.
  - Two publishers are held out as `dev_publisher` (1,182 texts): Oregon DOGAMI and the Nevada BMG.
  - The other clusters split 80/10/10 by hash.
  - The train split is 33,234 texts: 16.1M characters, 3.07M spaCy tokens.
- **Labels:** `rules-v1` spans, with the dominant lithology from the rules' `role` choice. 120 of 12,397 spans in `train_2000` were widened to token boundaries; none were dropped.
  - `train_2000` span counts: LITHOLOGY 7,197, DEPOSITION 2,113, THICKNESS 974, AGE 909, PART 472, CONSOLIDATION 374, CLAST 284, HAZARD 74.
  - `train_500`, the first 500 of those texts: 3,385 spans.
  - `dev` (1,000 texts, 6,277 spans), `dev_publisher` (1,000) and `dev_early` (300 of dev, for early stopping).
- **Vectors:** floret, 100 dimensions, 50,000 buckets, trained in 20 s on 8 threads. Nearest neighbours:

  | word | nearest |
  |---|---|
  | diamicton | Diamicton, diamictons, diamicts, micton, diamict |
  | colluvium | Colluvium, colluvial, colluvially, colluviated |
  | loess | loessal, loessial, loesses, Loess, Qess, Peoria |
  | Pleistocene | leistocene, tocene, Holocene, locene, Pliestocene |
  | Qal | Qal3, Qal1, Qaly, Qalo, Qalp |

- **Pretraining:** 10 epochs over the train text, run twice (with and without the vectors). Each run took 90 minutes on one core, alongside the grid.
  - Loss per word fell from 2.57 to 1.35 without vectors, and from 2.65 to 1.49 with them.
  - It was still falling about 3% an epoch, so more epochs might help; that wasn't tried.
  - Each arm used one pretraining run. The seed spread below covers training, not pretraining.
- **Grid:** 4 arms × 2 train sizes × 3 seeds is 24 models. Each trains on one thread, 12 at a time on a 32-core machine, and takes 45–60 minutes. Training stops early on `dev_early` (patience 1,600 steps, at most 8,000).

### Results

Span F1 overall, ×100, mean of 3 seeds:

| arm | dev, 500 texts | dev, 2,000 texts | held-out publishers, 500 | held-out publishers, 2,000 |
|---|---|---|---|---|
| plain | 83.9 | 88.5 | 81.1 | 86.9 |
| vectors | 84.9 | 89.6 | 82.2 | 87.6 |
| pretrain | 86.8 | 91.1 | 85.7 | 90.4 |
| both | 87.5 | 91.8 | 86.6 | 90.2 |

- **`spacy pretrain` is what helps.** It adds 2.5–2.9 points on dev and 3.4–4.6 on the held-out publishers. Corpus vectors alone add about 1. Vectors on top of pretraining add 0.7 or less on dev and 0.9 or less on the held-out publishers, and at 2,000 texts on the publishers they are 0.2 behind pretraining alone.
- **Here, pretraining is worth about four times the labels.** `both` trained on 500 texts nearly matches `plain` on 2,000: 87.5 against 88.5 on dev, and 86.6 against 86.9 on the held-out publishers.
- **It learns faster.** Mean `dev_early` F1 during training:

  | arm | texts | step 200 | step 600 | step 1,000 | step 2,000 | best step |
  |---|---|---|---|---|---|---|
  | plain | 500 | 43.9 | 66.2 | 71.5 | 77.0 | 5,267 |
  | vectors | 500 | 46.3 | 67.1 | 73.0 | 78.9 | 5,533 |
  | pretrain | 500 | 56.7 | 72.1 | 79.6 | 85.2 | 4,067 |
  | both | 500 | 56.2 | 72.6 | 79.8 | 86.2 | 4,467 |
  | plain | 2,000 | 48.6 | 68.1 | 73.4 | 80.6 | 4,400 |
  | vectors | 2,000 | 50.2 | 68.1 | 73.7 | 81.7 | 5,933 |
  | pretrain | 2,000 | 58.9 | 75.0 | 80.8 | 88.1 | 5,200 |
  | both | 2,000 | 57.6 | 74.0 | 80.8 | 89.0 | 5,067 |

- **#240's rule, applied to silver,** would pass on the four fields and fail on "no other field worse":
  - `both` at 2,000 texts gains ≥ 2 points on age and deposition on dev (+2.5, +2.9), and on thickness and dominant lithology on the held-out publishers (+3.5, +3.4). Each gain is larger than the spread between seeds.
  - It fails "no other field worse" because of CLAST (next point).
- **Rare labels are learned or not, per seed.** An F1 of 0 means a model never learned the label at all. Where CLAST wasn't learned, its probability is 0.000 on every gold CLAST span, so a lower threshold wouldn't bring it back. Models, of the 6 per arm (2 sizes × 3 seeds), that learned each label:

  | label (train spans at 2,000) | plain | vectors | pretrain | both |
  |---|---|---|---|---|
  | CONSOLIDATION (374) | 4 | 3 | 6 | 6 |
  | PART (472) | 1 | 3 | 6 | 6 |
  | CLAST (284) | 5 | 2 | 2 | 1 |
  | HAZARD (74) | 0 | 0 | 0 | 0 |

  - Pretraining rescues CONSOLIDATION and PART, but costs CLAST. At 2,000 texts, no model with vectors or pretraining learned CLAST.
  - In `rules-v1`, CLAST is a clast's lithology ("chert", "volcanic", "basalt"). Those words are LITHOLOGY everywhere else, and only context separates the two.
  - Seeds matter as much as arms for these labels, which is why their means carry sds of 20–50.
- **Public text:** a `--release public` model would pretrain on about a third of this text. That wasn't run.

### Full tables

`pretrain.py report` output. Dominant LITHOLOGY is an accuracy; the other columns are span F1.

**dev, 500 training texts:**

| arm | ALL | AGE | THICKNESS | DEPOSITION | dominant LITHOLOGY | LITHOLOGY | CLAST | CONSOLIDATION | HAZARD | PART |
|---|---|---|---|---|---|---|---|---|---|---|
| plain | 83.9 ± 1.5 | 78.6 ± 0.3 | 76.2 ± 3.4 | 76.2 ± 1.9 | 90.7 ± 1.2 | 92.6 ± 0.3 | 42.1 ± 1.4 | 51.6 ± 47.0 | 0.0 ± 0.0 | 22.3 ± 38.7 |
| vectors | 84.9 ± 0.3 [+1.0] | 82.3 ± 1.3 [+3.7] | 77.9 ± 0.8 [+1.6] | 78.9 ± 0.6 [+2.7] | 92.4 ± 0.2 [+1.7] | 93.2 ± 0.4 [+0.6] | 27.6 ± 24.0 [-14.5] | 23.7 ± 41.1 [-27.8] | 0.0 ± 0.0 [+0.0] | 46.3 ± 40.5 [+23.9] |
| pretrain | 86.8 ± 0.2 [+2.9] | 83.2 ± 0.8 [+4.6] | 81.0 ± 1.0 [+4.7] | 77.9 ± 0.4 [+1.7] | 90.5 ± 0.8 [-0.2] | 93.2 ± 0.5 [+0.6] | 25.2 ± 21.8 [-16.9] | 91.8 ± 2.4 [+40.2] | 0.0 ± 0.0 [+0.0] | 75.9 ± 3.2 [+53.5] |
| both | 87.5 ± 0.4 [+3.5] | 84.4 ± 1.5 [+5.9] | 80.9 ± 1.4 [+4.7] | 79.4 ± 0.6 [+3.3] | 93.0 ± 1.4 [+2.3] | 93.8 ± 0.3 [+1.2] | 15.1 ± 26.1 [-27.1] | 86.8 ± 6.0 [+35.3] | 0.0 ± 0.0 [+0.0] | 80.7 ± 2.6 [+58.4] |

**dev, 2,000 training texts:**

| arm | ALL | AGE | THICKNESS | DEPOSITION | dominant LITHOLOGY | LITHOLOGY | CLAST | CONSOLIDATION | HAZARD | PART |
|---|---|---|---|---|---|---|---|---|---|---|
| plain | 88.5 ± 0.8 | 88.1 ± 1.1 | 86.1 ± 0.8 | 84.0 ± 0.9 | 95.0 ± 0.8 | 95.6 ± 0.6 | 35.0 ± 30.3 | 61.0 ± 53.0 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| vectors | 89.6 ± 0.4 [+1.1] | 89.3 ± 1.9 [+1.2] | 87.1 ± 0.3 [+1.0] | 87.6 ± 1.0 [+3.6] | 95.0 ± 0.3 [+0.0] | 95.7 ± 0.1 [+0.2] | 0.0 ± 0.0 [-35.0] | 62.0 ± 53.9 [+1.0] | 0.0 ± 0.0 [+0.0] | 28.2 ± 48.9 [+28.2] |
| pretrain | 91.1 ± 0.2 [+2.5] | 89.8 ± 1.3 [+1.7] | 87.8 ± 0.5 [+1.7] | 85.7 ± 0.5 [+1.7] | 95.5 ± 1.4 [+0.5] | 95.9 ± 0.3 [+0.3] | 0.0 ± 0.0 [-35.0] | 94.9 ± 0.6 [+33.9] | 0.0 ± 0.0 [+0.0] | 89.1 ± 2.4 [+89.1] |
| both | 91.8 ± 0.2 [+3.3] | 90.6 ± 0.5 [+2.5] | 87.8 ± 1.2 [+1.7] | 86.9 ± 0.8 [+2.9] | 96.8 ± 1.2 [+1.8] | 96.5 ± 0.2 [+0.9] | 0.0 ± 0.0 [-35.0] | 96.2 ± 1.1 [+35.2] | 0.0 ± 0.0 [+0.0] | 89.0 ± 1.1 [+89.0] |

**held-out publishers, 500 training texts:**

| arm | ALL | AGE | THICKNESS | DEPOSITION | dominant LITHOLOGY | LITHOLOGY | CLAST | CONSOLIDATION | HAZARD | PART |
|---|---|---|---|---|---|---|---|---|---|---|
| plain | 81.1 ± 1.9 | 77.9 ± 2.2 | 65.5 ± 4.2 | 83.2 ± 0.4 | 89.5 ± 2.2 | 88.6 ± 1.0 | 31.8 ± 1.0 | 55.0 ± 49.4 | 0.0 ± 0.0 | 18.0 ± 31.2 |
| vectors | 82.2 ± 0.6 [+1.1] | 80.7 ± 2.4 [+2.8] | 66.9 ± 1.0 [+1.4] | 84.2 ± 1.7 [+1.0] | 90.8 ± 1.2 [+1.3] | 89.5 ± 0.5 [+0.9] | 23.2 ± 20.4 [-8.6] | 25.0 ± 43.3 [-30.0] | 0.0 ± 0.0 [+0.0] | 43.6 ± 38.1 [+25.6] |
| pretrain | 85.7 ± 0.3 [+4.6] | 82.7 ± 0.3 [+4.8] | 73.7 ± 1.3 [+8.1] | 83.9 ± 0.5 [+0.7] | 91.9 ± 0.9 [+2.4] | 90.9 ± 0.7 [+2.3] | 22.1 ± 19.2 [-9.7] | 95.7 ± 0.8 [+40.7] | 0.0 ± 0.0 [+0.0] | 72.1 ± 5.1 [+54.0] |
| both | 86.6 ± 0.7 [+5.5] | 85.4 ± 2.3 [+7.5] | 74.2 ± 0.7 [+8.7] | 86.3 ± 0.5 [+3.1] | 92.8 ± 1.5 [+3.4] | 91.0 ± 0.5 [+2.4] | 12.1 ± 21.0 [-19.6] | 94.1 ± 1.0 [+39.1] | 0.0 ± 0.0 [+0.0] | 77.8 ± 2.1 [+59.8] |

**held-out publishers, 2,000 training texts:**

| arm | ALL | AGE | THICKNESS | DEPOSITION | dominant LITHOLOGY | LITHOLOGY | CLAST | CONSOLIDATION | HAZARD | PART |
|---|---|---|---|---|---|---|---|---|---|---|
| plain | 86.9 ± 0.7 | 86.4 ± 1.7 | 77.1 ± 0.8 | 90.1 ± 0.3 | 93.4 ± 2.9 | 93.6 ± 1.6 | 25.0 ± 21.8 | 64.3 ± 55.7 | 0.0 ± 0.0 | 0.0 ± 0.0 |
| vectors | 87.6 ± 0.2 [+0.6] | 86.2 ± 1.6 [-0.2] | 78.1 ± 2.6 [+1.0] | 90.2 ± 1.2 [+0.1] | 95.4 ± 0.6 [+2.0] | 94.1 ± 0.6 [+0.4] | 0.0 ± 0.0 [-25.0] | 64.7 ± 56.0 [+0.3] | 0.0 ± 0.0 [+0.0] | 25.0 ± 43.3 [+25.0] |
| pretrain | 90.4 ± 0.8 [+3.4] | 87.8 ± 2.4 [+1.4] | 81.7 ± 1.2 [+4.6] | 90.6 ± 0.5 [+0.6] | 95.6 ± 1.9 [+2.2] | 94.4 ± 0.8 [+0.8] | 0.0 ± 0.0 [-25.0] | 98.1 ± 0.9 [+33.7] | 0.0 ± 0.0 [+0.0] | 85.1 ± 1.4 [+85.1] |
| both | 90.2 ± 0.6 [+3.2] | 88.0 ± 0.3 [+1.7] | 80.6 ± 2.0 [+3.5] | 91.7 ± 0.8 [+1.6] | 96.7 ± 0.3 [+3.4] | 94.2 ± 1.1 [+0.5] | 0.0 ± 0.0 [-25.0] | 98.2 ± 0.5 [+33.8] | 0.0 ± 0.0 [+0.0] | 80.0 ± 7.5 [+80.0] |

## When labels exist

1. Make `docbin` read #243's export instead of `rules-v1`. `make_doc` already takes any `(start, end, label)` spans and a dominant-lithology span.
2. Score on #235's gold set, not on silver dev, and apply #240's rule: keep it if at least two of age, thickness, deposition and dominant lithology gain ≥ 2 points, with no other field getting worse.
3. **Seeds:** one gold task is 0.7 points of a field's accuracy, and more for a field that only some tasks have. Run at least three seeds per arm, and count a field as improved only when the mean gain is ≥ 2 points and larger than the spread between seeds.
4. **Rare labels:** count, per arm, the seeds that learned each label, as in the pilot. On silver, pretraining cost CLAST. If it does on gold too, that is a field getting worse.
   - Remedies to try before calling it: more CLAST examples in #245's batches. More steps didn't help on silver: `model-last` lost CLAST too.
   - Or define CLAST so it doesn't share its words with LITHOLOGY, for example as the whole clast phrase ("clasts of chert and quartzite").
5. Put the numbers, either way, in `docs/nlp/results.md`.

## Encoders

#239's model in the loop is a PyTorch DeBERTa-v3-base tagger, not spaCy. DeBERTa-v3 can't be continue-pretrained as released. Its checkpoint is an ELECTRA-style discriminator, and its masked-LM head doesn't predict tokens: MLM loss on dev text is 16.1 (random guessing), against 1.75 for ModernBERT-base. Pretraining an encoder on this corpus would mean ModernBERT-base, or a fresh MLM head.
