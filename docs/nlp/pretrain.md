# Pretraining a spaCy span model on the descriptions (#240)

Part of #232. #240 asks whether a model trained on the hand labels extracts better when it first learns from RockTalk's unlabelled descriptions. #240's text describes an LLM: next-token pretraining with LoRA. The models #232 wants are spaCy pipelines, so the experiment is run in spaCy terms. Does a `spancat` model do better when its token-to-vector layer (`tok2vec`) starts from the 42,782 descriptions?

There are two ways to use the text, alone or together:

- **Corpus vectors:** floret vectors trained on the descriptions. floret builds each word's vector from character n-grams, so rare and misspelt words still get one: "diamicton", "Pliestocene", unit codes. `tok2vec` reads them as static vectors.
- **`spacy pretrain`:** `tok2vec` is pretrained on the raw text by predicting each word's first and last 4 characters from its context. Training then starts from those weights (`[initialize] init_tok2vec`).

**Status:** the real go/no-go needs hand labels: #235's gold set, and training labels from #245's batches via #243's export. None exist yet. Until then, the [silver pilot](#silver-pilot) rehearses the whole experiment on the rules' suggestions (`rules-v1`).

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
- **Terms:** pass `--terms public_domain,attribution` to `corpus` (and to `docbin`) for a model that may be published (#233). Otherwise train on every class.
- **Resuming:** `run` skips a model that is already trained and scored, so arms can be added to a grid later.

PILOT_RESULTS

## When labels exist

1. Make `docbin` read #243's export instead of `rules-v1`. `make_doc` already takes any `(start, end, label)` spans and a dominant-lithology span.
2. Score on #235's gold set, not on silver dev, and apply #240's rule: keep it if at least two of age, thickness, deposition and dominant lithology gain ≥ 2 points, with no other field getting worse.
3. **Seeds:** one gold task is 0.7 points of a field's accuracy, and more for a field that only some tasks have. Run at least three seeds per arm, and count a field as improved only when the mean gain is ≥ 2 points and larger than the spread between seeds.
4. Put the numbers, either way, in `docs/nlp/results.md`.

## Encoders

#239's model in the loop is a PyTorch DeBERTa-v3-base tagger, not spaCy. DeBERTa-v3 can't be continue-pretrained as released. Its checkpoint is an ELECTRA-style discriminator, and its masked-LM head doesn't predict tokens: MLM loss on dev text is 16.1 (random guessing), against 1.75 for ModernBERT-base. Pretraining an encoder on this corpus would mean ModernBERT-base, or a fresh MLM head.
