"""Train floret vectors on the descriptions, for spaCy's static vectors (#240).

floret's Python package has wheels only up to Python 3.12, and its source
doesn't compile with current g++. So this script runs in its own Python 3.12
environment and imports nothing from the repo:

    uv run --no-project --python 3.12 --with floret==0.10.5 \\
        python rocktalk/nlp/floret_vectors.py runs/pt/floret.txt runs/pt/vectors.floret
    uv run --group nlp python -m spacy init vectors en runs/pt/vectors.floret runs/pt/vectors --mode floret

The input is ``pretrain.py corpus``'s ``floret.txt``: one description per
line, split into tokens with spaCy's English tokenizer, so floret sees the
same words that spaCy looks up. Settings follow spaCy's floret examples,
scaled down for a corpus of a few million words: 100 dimensions, a
50,000-row hash table and character 4- and 5-grams.
"""

import argparse
import os

import floret


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("input", help="tokenised text, one document per line")
    ap.add_argument("output", help="the .floret vectors table to write")
    ap.add_argument("--dim", type=int, default=100)
    ap.add_argument("--bucket", type=int, default=50000)
    ap.add_argument("--min-count", type=int, default=3)
    ap.add_argument("--epoch", type=int, default=10)
    ap.add_argument("--threads", type=int, default=min(8, os.cpu_count() or 1))
    args = ap.parse_args()
    model = floret.train_unsupervised(
        args.input,
        model="cbow",
        mode="floret",
        hashCount=2,
        bucket=args.bucket,
        minn=4,
        maxn=5,
        minCount=args.min_count,
        dim=args.dim,
        epoch=args.epoch,
        thread=args.threads,
        verbose=1,
    )
    model.save_floret_vectors(args.output)
    print(
        f"{len(model.words)} words, {args.bucket} hash rows x {args.dim} -> {args.output}"
    )
    for w in ("diamicton", "colluvium", "plagioclase", "loess", "Pleistocene", "Qal"):
        print(w, "~", ", ".join(x for _, x in model.get_nearest_neighbors(w, k=6)))


if __name__ == "__main__":
    main()
