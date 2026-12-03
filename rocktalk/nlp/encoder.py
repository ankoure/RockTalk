"""The encoder span tagger: the model in the labelling loop (#239).

A base-size encoder (DeBERTa-v3-base by default) with two small heads:

* **Span tags:** BIO per label (:mod:`nlp.bio`), so spans of different
  labels may overlap.
* **Per-span choices:** for each choice control in
  :data:`nlp.labelstudio.PER_SPAN` (thickness kind, role, basis,
  environment ...), a classifier over the span's first, last and mean token
  states plus an embedding of its label. Single choices have a "none" class,
  since a span can leave a choice blank. Environment is multi-label.

THICKNESS -> PART relations come from the rules' heuristic
(:func:`nlp.rules.relations`) over the model's spans. GeoMaterial and flags
stay with the rules' prediction, which reads them from the source fields.

Runs in fp16 with PyTorch's SDPA attention where the model has it: Turing
GPUs (the workstation's RTX 2070 SUPER) have neither bf16 nor FlashAttention 2.
On CPU it runs in fp32.

A saved model is a directory: ``model.safetensors``, the tokenizer, the
encoder's ``encoder/config.json``, ``tagger.json`` (labels, choice lists,
training settings), and the ``card.md`` and ``metrics.json`` that #236's
``nlp/artifacts.py`` publishes to ``s3://$BUCKET_NAME/nlp/models/<name>/<version>/``.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import time
from dataclasses import dataclass, field
from pathlib import Path

# Before torch loads: fewer OOMs from fragmentation on an 8 GB card.
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

import torch  # noqa: E402
from torch import nn  # noqa: E402
from torch.nn import functional as F  # noqa: E402

from nlp import bio  # noqa: E402
from nlp import rules as R  # noqa: E402
from nlp.labelstudio import PER_SPAN, Labelled  # noqa: E402

DEFAULT_BASE = "microsoft/deberta-v3-base"
TOP_K_UNCERTAIN = 10  # task uncertainty: mean of its K least sure tokens


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------


@dataclass
class Encoded:
    text: str
    ids: list[int]
    offsets: list[tuple[int, int]]
    wins: list[tuple[int, int]]
    owner: list[tuple[int, int]]
    tags: list[list[int]] | None = None
    # (tok_start, tok_end, label index, {control: target})
    spans: list[tuple[int, int, int, dict]] = field(default_factory=list)


def encode(
    tok,
    text: str,
    labels: tuple[str, ...],
    heads: list[tuple],
    max_len: int,
    stride: int,
    gold: Labelled | None = None,
) -> Encoded:
    enc = tok(text, add_special_tokens=False, return_offsets_mapping=True)
    ids, offsets = enc["input_ids"], [tuple(o) for o in enc["offset_mapping"]]
    wins = bio.windows(len(ids), max_len - 2, stride)
    ex = Encoded(text, ids, offsets, wins, bio.owners(len(ids), wins))
    if gold is not None:
        ex.tags = bio.tags(
            offsets, [(s.label, s.start, s.end) for s in gold.spans], labels
        )
        lab_index = {lab: k for k, lab in enumerate(labels)}
        for s in gold.spans:
            rng = bio.token_range(offsets, s.start, s.end)
            if rng is None or s.label not in lab_index:
                continue
            targets = {}
            for name, lab, values, kind in heads:
                if lab != s.label:
                    continue
                got = [v for v in s.choices.get(name) or [] if v in values]
                if kind == "multiple":
                    targets[name] = [float(v in got) for v in values]
                else:  # class 0 is "none"
                    targets[name] = values.index(got[0]) + 1 if got else 0
            ex.spans.append((*rng, lab_index[s.label], targets))
    return ex


def split_long(
    ex: Encoded, max_windows: int, max_len: int, stride: int
) -> list[Encoded]:
    """A training text with more windows than a batch holds, as pieces that each fit.

    Pieces are contiguous token ranges; a span cut by a piece boundary keeps its
    tags but loses its per-span choice targets in both pieces.
    """
    if len(ex.wins) <= max_windows:
        return [ex]
    size = max_len - 2
    step = max(1, size - stride)
    piece = size + step * (max_windows - 1)  # tokens covered by max_windows windows
    out = []
    a = 0
    while a < len(ex.ids):
        b = min(a + piece, len(ex.ids))
        wins = bio.windows(b - a, size, stride)
        sub = Encoded(
            ex.text,
            ex.ids[a:b],
            ex.offsets[a:b],
            wins,
            bio.owners(b - a, wins),
            ex.tags[a:b] if ex.tags is not None else None,
            [
                (s - a, e - a, lab, tg)
                for s, e, lab, tg in ex.spans
                if a <= s and e <= b
            ],
        )
        out.append(sub)
        if b == len(ex.ids):
            break
        a = b - stride  # overlap so no token lacks context twice
    return out


MAX_WINDOWS = (
    32  # per batch: DeBERTa's relative-position tensors grow with it, not with length
)


def batches(
    examples: list[Encoded], budget: int, max_len: int, shuffle: random.Random | None
) -> list[list[int]]:
    """Index batches of at most ``budget`` padded tokens and MAX_WINDOWS windows."""
    order = sorted(range(len(examples)), key=lambda i: len(examples[i].ids))
    out, cur, cur_w, cur_len = [], [], 0, 0
    for i in order:
        ex = examples[i]
        w = len(ex.wins)
        ln = min(max_len, max(b - a for a, b in ex.wins) + 2)
        if cur and ((cur_w + w) * max(cur_len, ln) > budget or cur_w + w > MAX_WINDOWS):
            out.append(cur)
            cur, cur_w, cur_len = [], 0, 0
        cur.append(i)
        cur_w += w
        cur_len = max(cur_len, ln)
    if cur:
        out.append(cur)
    if shuffle:
        shuffle.shuffle(out)
    return out


def collate(tok, examples: list[Encoded], heads: list[tuple], device) -> dict:
    cls = tok.cls_token_id if tok.cls_token_id is not None else tok.bos_token_id
    sep = tok.sep_token_id if tok.sep_token_id is not None else tok.eos_token_id
    pad = tok.pad_token_id or 0
    rows = [[cls, *ex.ids[a:b], sep] for ex in examples for a, b in ex.wins]
    L = max(len(r) for r in rows)
    ids = torch.full((len(rows), L), pad, dtype=torch.long)
    mask = torch.zeros((len(rows), L), dtype=torch.long)
    for i, r in enumerate(rows):
        ids[i, : len(r)] = torch.tensor(r)
        mask[i, : len(r)] = 1
    gather, bounds, w0, t0 = [], [], 0, 0
    span_rows, targets = [], {name: [] for name, *_ in heads}
    for ex in examples:
        gather += [(w0 + w) * L + pos + 1 for w, pos in ex.owner]
        for s, e, lab, tg in ex.spans:
            k = len(span_rows)
            span_rows.append((t0 + s, t0 + e, lab))
            for name, value in tg.items():
                targets[name].append((k, value))
        bounds.append((t0, t0 + len(ex.ids)))
        w0 += len(ex.wins)
        t0 += len(ex.ids)
    out = {
        "input_ids": ids.to(device),
        "attention_mask": mask.to(device),
        "gather": torch.tensor(gather, dtype=torch.long, device=device),
        "bounds": bounds,
        "spans": torch.tensor(span_rows, dtype=torch.long, device=device).view(-1, 3),
        "targets": targets,
    }
    if examples[0].tags is not None:
        out["tags"] = torch.tensor(
            [t for ex in examples for t in ex.tags], dtype=torch.long, device=device
        ).view(len(gather), -1)
    return out


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


def load_encoder(name_or_config, pretrained: bool = True):
    """The encoder in fp32, with SDPA attention if it has it (DeBERTa doesn't).

    transformers 5 loads a checkpoint in the dtype it was saved in, often fp16;
    training keeps fp32 weights and runs the forward pass in fp16 (autocast).
    """
    from transformers import AutoModel

    load = AutoModel.from_pretrained if pretrained else AutoModel.from_config
    try:
        enc = load(name_or_config, attn_implementation="sdpa")
    except (ValueError, ImportError):
        # explicit: a failed from_config has already set "sdpa" on the config
        enc = load(name_or_config, attn_implementation="eager")
    return enc.float()


class SpanTagger(nn.Module):
    def __init__(
        self, encoder, labels: tuple[str, ...], heads: list[tuple], dropout: float = 0.1
    ):
        super().__init__()
        self.encoder = encoder
        self.labels = tuple(labels)
        self.heads = [tuple(h) for h in heads]
        h = encoder.config.hidden_size
        self.drop = nn.Dropout(dropout)
        self.tag = nn.Linear(h, 3 * len(self.labels))
        self.label_emb = nn.Embedding(len(self.labels), 3 * h)
        self.span_proj = nn.Sequential(
            nn.Linear(3 * h, h), nn.GELU(), nn.Dropout(dropout)
        )
        self.choice = nn.ModuleDict(
            {
                name: nn.Linear(h, len(values) + (kind != "multiple"))
                for name, _, values, kind in self.heads
            }
        )

    def token_states(self, batch: dict, chunk: int | None = None) -> torch.Tensor:
        """Each text token's final state, from the window that gives it most context.

        ``chunk`` runs the encoder over at most that many windows at a time
        (prediction: a long text's windows may not fit in one pass).
        """
        ids, mask = batch["input_ids"], batch["attention_mask"]
        step = chunk or ids.size(0)
        hidden = torch.cat(
            [
                self.encoder(
                    input_ids=ids[i : i + step], attention_mask=mask[i : i + step]
                ).last_hidden_state
                for i in range(0, ids.size(0), step)
            ]
        )
        return hidden.reshape(-1, hidden.size(-1))[batch["gather"]]

    def tag_logits(self, states: torch.Tensor) -> torch.Tensor:
        return self.tag(self.drop(states)).view(states.size(0), len(self.labels), 3)

    def choice_logits(
        self, states: torch.Tensor, spans: torch.Tensor
    ) -> dict[str, torch.Tensor]:
        """Logits per control for ``spans`` rows ``(tok_start, tok_end, label)``."""
        if spans.numel() == 0:
            return {}
        x = states.float()
        cs = torch.cat([x.new_zeros(1, x.size(1)), x.cumsum(0)])
        s, e, lab = spans[:, 0], spans[:, 1], spans[:, 2]
        mean = (cs[e] - cs[s]) / (e - s).clamp(min=1).unsqueeze(1)
        rep = torch.cat([x[s], x[e - 1], mean], dim=1) + self.label_emb(lab)
        rep = self.span_proj(rep.to(self.span_proj[0].weight.dtype))
        return {name: head(rep) for name, head in self.choice.items()}

    def loss(self, batch: dict) -> torch.Tensor:
        states = self.token_states(batch)
        logits = self.tag_logits(states).float()
        loss = F.cross_entropy(
            logits.reshape(-1, 3), batch["tags"].reshape(-1), ignore_index=bio.IGNORE
        )
        heads = self.choice_logits(states, batch["spans"])
        kinds = {name: kind for name, _, _, kind in self.heads}
        parts = []
        for name, items in batch["targets"].items():
            if not items:
                continue
            idx = torch.tensor([k for k, _ in items], device=states.device)
            lg = heads[name][idx].float()
            if kinds[name] == "multiple":
                tgt = torch.tensor(
                    [v for _, v in items], device=states.device, dtype=torch.float
                )
                parts.append(F.binary_cross_entropy_with_logits(lg, tgt))
            else:
                tgt = torch.tensor([v for _, v in items], device=states.device)
                parts.append(F.cross_entropy(lg, tgt))
        if parts:
            loss = loss + torch.stack(parts).mean()
        return loss


# ---------------------------------------------------------------------------
# Prediction
# ---------------------------------------------------------------------------


@dataclass
class Prediction:
    spans: list[R.Span]
    relations: list[tuple[int, int]]
    uncertainty: float  # mean of the task's TOP_K_UNCERTAIN least sure tokens, 0..1


def _autocast(device):
    return (
        torch.autocast("cuda", dtype=torch.float16)
        if device.type == "cuda"
        else torch.autocast("cpu", enabled=False)
    )


@torch.no_grad()
def predict(
    model: SpanTagger,
    tok,
    texts: list[str],
    max_len: int,
    stride: int,
    budget: int = 8192,
    device=None,
) -> list[Prediction]:
    device = device or next(model.parameters()).device
    model.eval()
    exs = [encode(tok, t, model.labels, model.heads, max_len, stride) for t in texts]
    out: list[Prediction | None] = [None] * len(exs)
    for idx in batches(exs, budget, max_len, None):
        todo = [i for i in idx if exs[i].ids]
        for i in idx:
            if not exs[i].ids:
                out[i] = Prediction([], [], 0.0)
        if not todo:
            continue
        batch = collate(tok, [exs[i] for i in todo], model.heads, device)
        with _autocast(device):
            states = model.token_states(
                batch, chunk=max(1, budget // batch["input_ids"].size(1))
            )
            probs = model.tag_logits(states).float().softmax(-1)  # [T, labels, 3]
        tags = probs.argmax(-1).tolist()
        best = probs.max(-1).values  # [T, labels]
        tok_unc = (1 - best.prod(-1)).tolist()
        best = best.tolist()
        found = []  # (example position, label, start, end, t0, t1) in batch token indexes
        for b, i in enumerate(todo):
            ex, (t0, t1) = exs[i], batch["bounds"][b]
            for lab, s, e, a, z in bio.decode(
                ex.offsets, tags[t0:t1], model.labels, ex.text
            ):
                found.append((b, lab, s, e, t0 + a, t0 + z))
        lab_index = {lab: k for k, lab in enumerate(model.labels)}
        rows = torch.tensor(
            [(a, z, lab_index[lab]) for _, lab, _, _, a, z in found],
            dtype=torch.long,
            device=device,
        ).view(-1, 3)
        with _autocast(device):
            heads = {k: v.float() for k, v in model.choice_logits(states, rows).items()}
        per_text: dict[int, list[R.Span]] = {b: [] for b in range(len(todo))}
        for n, (b, lab, s, e, a, z) in enumerate(found):
            k = lab_index[lab]
            sp = R.Span(
                lab,
                s,
                e,
                exs[todo[b]].text[s:e],
                rule="model",
                score=sum(best[t][k] for t in range(a, z)) / (z - a),
            )
            for name, hl, values, kind in model.heads:
                if hl != lab:
                    continue
                lg = heads[name][n]
                if kind == "multiple":
                    p = lg.sigmoid()
                    picked = [v for v, q in zip(values, p.tolist()) if q >= 0.5]
                    if picked:
                        sp.choices[name] = picked
                else:
                    c = int(lg.argmax())
                    if c:
                        sp.choices[name] = [values[c - 1]]
            per_text[b].append(sp)
        for b, i in enumerate(todo):
            spans = sorted(per_text[b], key=lambda s: (s.start, -s.end))
            t0, t1 = batch["bounds"][b]
            unc = sorted(tok_unc[t0:t1], reverse=True)[:TOP_K_UNCERTAIN]
            out[i] = Prediction(
                spans, R.relations(exs[i].text, spans), sum(unc) / len(unc)
            )
    return out


def as_labelled(src: Labelled, pred: Prediction) -> Labelled:
    return Labelled(src.text_id, src.text, pred.spans, pred.relations, src.data)


# ---------------------------------------------------------------------------
# Training
# ---------------------------------------------------------------------------


def dev_split(item: Labelled, dev_pct: int) -> str:
    """``train`` / ``dev`` / ``test``: the task's own ``split`` (#234) if it has one."""
    split = item.data.get("split")
    if item.data.get("tier") == "gold":
        return "test"
    if split in ("train", "dev", "test", "test_publisher"):
        return "test" if split.startswith("test") else split
    h = int(hashlib.md5(item.text_id.encode()).hexdigest()[:8], 16) % 100
    return "dev" if h < dev_pct else "train"


def auto_epochs(n_texts: int) -> int:
    """About 60,000 text passes, between 3 and 15 epochs.

    2,000 texts get 15 epochs (5 min on the RTX 2070 SUPER); the whole corpus,
    about 38,000, gets 3 (about 17 min): retraining stays well under an hour.
    """
    return max(3, min(15, -(-60_000 // max(n_texts, 1))))


@dataclass
class TrainConfig:
    base: str = DEFAULT_BASE
    epochs: int | None = None  # None: auto_epochs(number of training texts)
    lr: float = 5e-5
    head_lr: float = 1e-3
    warmup: float = 0.06
    weight_decay: float = 0.01
    budget: int = 4096  # padded tokens per batch: fits DeBERTa-v3-base in 8 GB
    max_len: int = 512
    stride: int = 128
    patience: int = 3
    seed: int = 1
    # The input embeddings stay as pretrained. DeBERTa-v3's 128k-word matrix
    # would otherwise cost ~1.2 GB of gradients and optimizer state.
    freeze_embeddings: bool = True


def train(
    train_items: list[Labelled],
    dev_items: list[Labelled],
    cfg: TrainConfig,
    device=None,
    log=print,
) -> tuple[SpanTagger, object, dict]:
    """Fine-tune ``cfg.base``; keep the epoch with the best exact span F1 on dev."""
    from transformers import AutoTokenizer

    from nlp import score as S

    device = device or torch.device("cuda" if torch.cuda.is_available() else "cpu")
    random.seed(cfg.seed)
    torch.manual_seed(cfg.seed)
    tok = AutoTokenizer.from_pretrained(cfg.base)
    labels, heads = R.LABELS, [tuple(h) for h in PER_SPAN]
    model = SpanTagger(load_encoder(cfg.base), labels, heads).to(device)
    if cfg.freeze_embeddings:
        model.encoder.get_input_embeddings().weight.requires_grad_(False)
    t_start = time.time()
    max_windows = max(1, cfg.budget // cfg.max_len)
    exs = [
        piece
        for it in train_items
        for piece in split_long(
            encode(tok, it.text, labels, heads, cfg.max_len, cfg.stride, it),
            max_windows,
            cfg.max_len,
            cfg.stride,
        )
        if piece.ids
    ]
    log(
        f"encoded {len(train_items)} training texts ({len(exs)} pieces) in "
        f"{time.time() - t_start:.0f}s, {sum(len(e.ids) for e in exs):,} tokens"
    )
    rng = random.Random(cfg.seed)
    epochs = cfg.epochs or auto_epochs(len(train_items))
    steps = epochs * len(batches(exs, cfg.budget, cfg.max_len, None))
    enc_params = [p for p in model.encoder.parameters() if p.requires_grad]
    enc_ids = {id(p) for p in model.encoder.parameters()}
    rest = [p for p in model.parameters() if id(p) not in enc_ids]
    opt = torch.optim.AdamW(
        [{"params": enc_params, "lr": cfg.lr}, {"params": rest, "lr": cfg.head_lr}],
        weight_decay=cfg.weight_decay,
    )
    warm = max(1, int(cfg.warmup * steps))
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt, lambda s: min((s + 1) / warm, max(0.0, (steps - s) / max(1, steps - warm)))
    )
    scaler = torch.amp.GradScaler("cuda", enabled=device.type == "cuda")
    best, best_state, bad, history = -1.0, None, 0, []
    log(f"{epochs} epochs, {steps} steps")
    for epoch in range(1, epochs + 1):
        model.train()
        t0, total, nb = time.time(), 0.0, 0
        for idx in batches(exs, cfg.budget, cfg.max_len, rng):
            batch = collate(tok, [exs[i] for i in idx], heads, device)
            with _autocast(device):
                loss = model.loss(batch)
            opt.zero_grad(set_to_none=True)
            scaler.scale(loss).backward()
            scaler.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            scaler.step(opt)
            scaler.update()
            sched.step()
            total += loss.item()
            nb += 1
        row = {"epoch": epoch, "loss": total / max(nb, 1), "train_s": time.time() - t0}
        if dev_items:
            preds = predict(
                model,
                tok,
                [d.text for d in dev_items],
                cfg.max_len,
                cfg.stride,
                cfg.budget,
                device,
            )
            res = S.score(
                dev_items, [as_labelled(d, p) for d, p in zip(dev_items, preds)]
            )
            tally = res["all"]["all"]
            row |= {
                "dev_f1_exact": tally.micro_f1(exact=True),
                "dev_f1_overlap": tally.micro_f1(),
            }
        history.append(row)
        log(
            json.dumps(
                {k: round(v, 4) if isinstance(v, float) else v for k, v in row.items()}
            )
        )
        f1 = row.get("dev_f1_exact", -row["loss"])
        if f1 > best:
            best, bad = f1, 0
            best_state = {
                k: v.detach().to("cpu", copy=True)
                for k, v in model.state_dict().items()
            }
        else:
            bad += 1
            if bad >= cfg.patience:
                log(f"no better on dev for {bad} epochs: stopping")
                break
    if best_state is not None:
        model.load_state_dict(best_state)
    info = {
        "history": history,
        "train_seconds": round(time.time() - t_start, 1),
        "best_epoch": max(history, key=lambda r: r.get("dev_f1_exact", -r["loss"]))[
            "epoch"
        ],
        "device": torch.cuda.get_device_name(device)
        if device.type == "cuda"
        else "cpu",
    }
    return model, tok, info


# ---------------------------------------------------------------------------
# Saving and loading
# ---------------------------------------------------------------------------


def save(
    model: SpanTagger, tok, out: Path, meta: dict, files: dict[str, str] | None = None
) -> None:
    """The model folder; ``files`` are extra text files by name (card.md, metrics.json)."""
    from safetensors.torch import save_model

    out.mkdir(parents=True, exist_ok=True)
    tok.save_pretrained(out)
    model.encoder.config.save_pretrained(out / "encoder")
    save_model(model, str(out / "model.safetensors"))
    meta = {
        **meta,
        "labels": list(model.labels),
        "heads": [list(h) for h in model.heads],
    }
    (out / "tagger.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    for name, text in (files or {}).items():
        (out / name).write_text(text, encoding="utf-8")


def load(path: Path, device=None) -> tuple[SpanTagger, object, dict]:
    from safetensors.torch import load_model
    from transformers import AutoConfig, AutoTokenizer

    device = device or torch.device("cuda" if torch.cuda.is_available() else "cpu")
    meta = json.loads((path / "tagger.json").read_text(encoding="utf-8"))
    enc = load_encoder(AutoConfig.from_pretrained(path / "encoder"), pretrained=False)
    model = SpanTagger(enc, tuple(meta["labels"]), [tuple(h) for h in meta["heads"]])
    load_model(model, str(path / "model.safetensors"), device="cpu")
    return model.to(device).eval(), AutoTokenizer.from_pretrained(path), meta
