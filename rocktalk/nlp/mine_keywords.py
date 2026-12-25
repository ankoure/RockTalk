"""Mine the unit descriptions for keywords the pre-annotation rules miss (#245).

:mod:`nlp.rules` suggests spans from hand-written keyword lists. This script
reads every distinct description, runs the rules over it, and looks at the
text they leave unmarked for words that behave like the ones they know:

* **frames**: a slot next to a fixed cue ("___ deposits", "susceptible to
  ___", "weakly ___", "Capitalised Name ___"), counting the fillers that no
  span of that label covers;
* **n-grams**: the bigrams and trigrams that live inside the rules' own
  spans of a label and yet appear with no span of it touching them
  elsewhere — a *vocabulary gap* (the rules don't mark the phrase alone) or
  a *context loss* (they mark it alone, so one of the drops in the rules is
  the problem). Ranked by the unmarked texts the rules stand to win back;
* **neighbours**: word2vec vectors trained on the descriptions; words whose
  nearest neighbours are the rules' own keywords (the tokens inside each
  label's spans) but which the rules rarely mark;
* **genesis gap**: UGS ``Genesis`` names an environment and the rules found
  none of that family in the text; the words that set those texts apart.

Nothing here is a label, and nothing is written to the database (one
read-only transaction). The output is a list to read: a candidate goes into
``rules.py`` only after someone has looked at its examples.

    uv run --with gensim python rocktalk/nlp/mine_keywords.py --out review/keywords

``--cache`` keeps the texts and the rule spans between runs (the database
read and the rules take most of the time).
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import math
import multiprocessing
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nlp import rules as R

TOKEN = re.compile(r"[A-Za-z]+(?:[-'][A-Za-z]+)*")
STOP = set(
    """a an the and or of in on at to from by with without for as is are was were be been
    being it its this that these those which who whom whose what where when while than then
    there here also not no nor but if so such both each either neither other others some
    any all most more less much many few several very too only just about over under into
    onto within between among along across through throughout during before after above
    below near up down out off may can could would should will shall has have had do does
    did their them they he she we our you your his her one two three four five six seven
    eight nine ten per etc ie eg vs via well generally commonly locally typically usually
    mostly mainly chiefly predominantly largely partly parts part unit units map area areas
    contains contain containing includes include including consists consist consisting
    composed forms form forming occurs occur occurring present found shown mapped see fig
    figure table plate""".split()
)


# ---------------------------------------------------------------------------
# Texts and rule spans
# ---------------------------------------------------------------------------


def load_texts() -> list[dict]:
    from nlp import ls_tasks as L

    out = []
    for rows in L.load_units(None).values():
        d = L.task_data(rows)
        out.append(
            {
                "id": d["text_id"],
                "text": d["text"],
                "units": len(rows),
                "genesis": d["source_genesis"],
                "source": d["description_source"],
            }
        )
    out.sort(key=lambda d: d["id"])
    return out


def _suggest(text: str) -> list[tuple]:
    return [
        (
            s.label,
            s.start,
            s.end,
            tuple(sorted(x for v in s.choices.values() for x in v)),
        )
        for s in R.suggest(text).spans
    ]


def rule_spans(texts: list[dict], jobs: int) -> list[list[tuple]]:
    with multiprocessing.Pool(jobs) as pool:
        return pool.map(_suggest, [d["text"] for d in texts], chunksize=200)


def covered(spans: list[tuple], label: str, s: int, e: int) -> bool:
    return any(sp[0] == label and sp[1] < e and s < sp[2] for sp in spans)


def kwic(text: str, s: int, e: int, width: int = 45) -> str:
    left = text[max(0, s - width) : s].replace("\n", " ")
    right = text[e : e + width].replace("\n", " ")
    return f"…{left}[{text[s:e]}]{right}…"


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------

_W = r"[a-z]+(?:-[a-z]+)*"
_CAP = r"[A-Z][a-z]+"
_ADV = (
    r"(?:very|weakly|poorly|moderately|well|strongly|slightly|partly|partially|firmly"
    r"|highly|locally|variably|loosely|densely|tightly)"
)
_KNOWN_MOD = (
    r"(?:sandy|silty|clayey|gravelly|pebbly|cobbly|bouldery|muddy|calcareous|arkosic|lithic"
    r"|quartzose|micaceous|tuffaceous|carbonaceous|conglomeratic|cherty|dolomitic|shaly"
    r"|marly|gypsiferous|feldspathic|volcaniclastic|fine-grained|medium-grained"
    r"|coarse-grained)"
)
_CLASTS = r"(?:clasts?|pebbles?|cobbles?|boulders?|fragments?)"
_NUMW = (
    r"(?:a few|few|several|tens of|hundreds of|many|one|two|three|four|five|six|seven"
    r"|eight|nine|ten|twenty|thirty|fifty|hundred|thousand)"
)

# (label, frame name, pattern with a group ``x``, case-insensitive?)
FRAMES: tuple[tuple[str, str, str, bool], ...] = (
    (
        "DEPOSITION",
        "___ deposits/sediments/facies",
        rf"\b(?P<x>{_W}(?: {_W})?) (?:deposits?|sediments?|facies|environments?|origin)\b",
        True,
    ),
    (
        "DEPOSITION",
        "deposited in/by ___",
        rf"\b(?:deposited|laid down|accumulated|emplaced|formed) (?:in|by|on|as|from|along|during)"
        rf" (?:an? |the )?(?P<x>{_W}(?: {_W})?)",
        True,
    ),
    (
        "HAZARD",
        "susceptible/prone/subject to ___",
        rf"\b(?:susceptible|prone|subject|vulnerable|liable) to (?P<x>{_W}(?: {_W})?)",
        True,
    ),
    (
        "HAZARD",
        "___ hazard/potential/susceptibility",
        rf"\b(?P<x>{_W}(?: {_W})?) (?:hazards?|susceptibility|potential|problems?|risk)\b",
        True,
    ),
    ("HAZARD", "potential for ___", rf"\bpotential for (?P<x>{_W}(?: {_W})?)", True),
    ("CONSOLIDATION", "adverb ___", rf"\b{_ADV}[- ](?P<x>[a-z]+)\b", True),
    (
        "LITHOLOGY",
        "rock-suffix noun",
        r"(?<![\w-])(?P<x>[a-z]{3,}(?:ite|ites|yte|ytes|stone|stones|lith|liths|rock|rocks"
        r"|clastite|ose))(?![\w-])",
        False,
    ),
    (
        "LITHOLOGY",
        "known modifier + ___",
        rf"\b{_KNOWN_MOD} (?P<x>[a-z]+)\b",
        True,
    ),
    (
        "LITHOLOGY",
        "___ + known rock noun",
        rf"\b(?P<x>{_W}) (?=(?:{R._LITH_NOUN})(?![\w-]))",
        True,
    ),
    ("CLAST", "___ clasts/pebbles", rf"\b(?P<x>{_W}) {_CLASTS}\b", True),
    (
        "CLAST",
        "clasts ___ (verb the rule lacks)",
        rf"\b{_CLASTS} (?P<x>{_W}(?: {_W})?)",
        True,
    ),
    (
        "PART",
        "Capitalised Name ___ (rank word)",
        rf"(?<![.!?]\s)\b(?:{_CAP}\s+){{1,4}}(?P<x>{_CAP})\b",
        False,
    ),
    (
        "PART",
        "upper/lower/basal ___",
        r"\b(?:upper|lower|middle|basal|uppermost|lowermost|top|bottom) (?P<x>[a-z]+)\b",
        True,
    ),
    (
        "PART",
        "___ part/member/unit",
        r"\b(?P<x>[a-z]+) (?:part|member|portion|section|half|third|sequence)\b",
        True,
    ),
    (
        "AGE",
        "early/late ___ (capitalised)",
        rf"\b(?:[Ee]arl(?:y|iest)|[Mm]iddle|[Ll]ate(?:st)?|[Uu]pper|[Ll]ower|[Pp]re|[Pp]ost)[- ]"
        rf"(?P<x>{_CAP}(?: {_CAP})?)\b",
        False,
    ),
    (
        "AGE",
        "___ age/time/glaciation",
        rf"\b(?P<x>{_CAP}(?: {_CAP})?)[- ](?:age|time|glaciation|stage|interglacial|glacial"
        rf"|stade|substage)\b",
        False,
    ),
    (
        "AGE",
        "number + unit the age grammar lacks",
        r"\d\s*(?P<x>(?:[a-zA-Z.]+ ){0,2}(?:b\.?\s?p\.?|ago|old)|[kmgKMG]\.?\s?[ay]\.?[r.]*)(?![a-zA-Z])",
        False,
    ),
    (
        "THICKNESS",
        "words for a number + thick",
        rf"\b(?P<x>(?:{_W} ){{0,2}}{_NUMW} (?:{_W} )?{R.LEN_UNIT}) (?:thick|in thickness)\b",
        True,
    ),
    (
        "THICKNESS",
        "thickness ___ (no span in the sentence)",
        rf"\bthickness (?P<x>{_W}(?: {_W})?)",
        True,
    ),
    (
        "THICKNESS",
        "number + unit + ___ (thickness cue the rule lacks)",
        rf"\d\s*{R.LEN_UNIT} (?P<x>{_W})\b",
        True,
    ),
)


def mine_frames(texts: list[dict], spans: list[list[tuple]]) -> list[dict]:
    rows = []
    for label, name, pat, icase in FRAMES:
        rx = re.compile(pat, re.I if icase else 0)
        df: dict[str, set[int]] = collections.defaultdict(set)
        seen: collections.Counter = collections.Counter()
        ex: dict[str, list[str]] = collections.defaultdict(list)
        for i, d in enumerate(texts):
            text = d["text"]
            for m in rx.finditer(text):
                s, e = m.span("x")
                key = m.group("x").lower() if icase else m.group("x")
                key = re.sub(r"\s+", " ", key)
                if all(w in STOP for w in key.lower().split()):
                    continue
                seen[key] += 1
                if covered(spans[i], label, s, e):
                    continue
                if label == "THICKNESS" and name.startswith("thickness ___"):
                    ss, se = R._sentence(text, s, e)
                    if covered(spans[i], label, ss, se):
                        continue
                df[key].add(i)
                if len(ex[key]) < 3 and (not ex[key] or len(df[key]) % 7 == 0):
                    ex[key].append(kwic(text, s, e))
        for key, ids in df.items():
            rows.append(
                {
                    "label": label,
                    "method": f"frame: {name}",
                    "term": key,
                    "texts": len(ids),
                    "units": sum(texts[i]["units"] for i in ids),
                    "frame_hits": seen[key],
                    "examples": ex[key],
                }
            )
    return rows


# ---------------------------------------------------------------------------
# Vectors
# ---------------------------------------------------------------------------


def tokenise(text: str) -> list[tuple[str, int, int]]:
    return [(m.group().lower(), m.start(), m.end()) for m in TOKEN.finditer(text)]


def span_class(sp: tuple) -> list[str]:
    """The seed classes a rule span stands for: its environments or hazard
    type, else its label."""
    label, _, _, choices = sp
    if label == "DEPOSITION":
        envs = [c for c in choices if c not in R.DEPOSITION_BASIS]
        return [f"DEPOSITION/{e}" for e in envs] if len(envs) == 1 else []
    if label == "HAZARD":
        return [f"HAZARD/{c}" for c in choices]
    return [label] if label in ("LITHOLOGY", "CONSOLIDATION", "CLAST") else []


def mine_neighbours(
    texts: list[dict], spans: list[list[tuple]], dim: int, min_count: int, top: int
) -> tuple[list[dict], object]:
    from gensim.models import Word2Vec
    from gensim.models.phrases import ENGLISH_CONNECTOR_WORDS, Phrases

    toks = [tokenise(d["text"]) for d in texts]
    phrases = Phrases(
        ([t for t, _, _ in ts] for ts in toks),
        min_count=15,
        threshold=12.0,
        connector_words=ENGLISH_CONNECTOR_WORDS,
    ).freeze()

    sents: list[list[str]] = []
    df: collections.Counter = collections.Counter()
    in_class: dict[str, collections.Counter] = collections.defaultdict(
        collections.Counter
    )
    in_label: dict[str, collections.Counter] = collections.defaultdict(
        collections.Counter
    )
    ex: dict[str, list[tuple[int, int, int]]] = collections.defaultdict(list)
    for i, ts in enumerate(toks):
        words = [t for t, _, _ in ts]
        joined, k = [], 0
        for w in phrases[words]:
            n = w.count("_") + 1 if w not in words[k : k + 1] else 1
            s, e = ts[k][1], ts[k + n - 1][2]
            joined.append(w)
            k += n
            for sp in spans[i]:
                if sp[1] < e and s < sp[2]:
                    in_label[sp[0]][w] += 1
                    for c in span_class(sp):
                        in_class[c][w] += 1
            if len(ex[w]) < 40:
                ex[w].append((i, s, e))
        sents.append(joined)
        df.update(set(joined))
    cf = collections.Counter(w for s in sents for w in s)

    model = Word2Vec(
        sents, vector_size=dim, window=4, min_count=min_count, sg=1, negative=10,
        epochs=15, workers=8, seed=1,
    )  # fmt: skip
    wv = model.wv

    def usable(w: str) -> bool:
        return w in wv.key_to_index and w not in STOP and len(w) > 2

    rows = []
    for cls, counts in sorted(in_class.items()):
        label = cls.split("/")[0]
        seeds = [
            w for w, n in counts.items()
            if usable(w) and n >= 8 and n / cf[w] >= 0.6
        ]  # fmt: skip
        if len(seeds) < 2:
            continue
        seed_set = set(seeds)
        scored = []
        for w in wv.index_to_key:
            if not usable(w) or w in seed_set or df[w] < 5:
                continue
            if in_label[label][w] / cf[w] > 0.2:
                continue
            sims = sorted(
                ((float(wv.similarity(w, s)), s) for s in seeds), reverse=True
            )[:3]
            score = sum(x for x, _ in sims) / len(sims)
            scored.append((score, w, sims))
        scored.sort(reverse=True)
        for score, w, sims in scored[:top]:
            picks = ex[w][:: max(1, len(ex[w]) // 3)][:3]
            rows.append(
                {
                    "label": label,
                    "method": f"neighbours: {cls}",
                    "term": w.replace("_", " "),
                    "texts": df[w],
                    "score": round(score, 3),
                    "marked": round(in_label[label][w] / cf[w], 2),
                    "nearest": ", ".join(s.replace("_", " ") for _, s in sims),
                    "examples": [kwic(texts[i]["text"], s, e) for i, s, e in picks],
                }
            )

    def sim_to(label: str, term: str) -> float | None:
        """Mean similarity of a term's words to the label's three nearest seeds."""
        seeds = [
            w for w, n in in_label[label].items()
            if usable(w) and n >= 8 and n / cf[w] >= 0.6
        ]  # fmt: skip
        words = [w for w in term.lower().split() if w in wv.key_to_index]
        joined = "_".join(term.lower().split())
        if joined in wv.key_to_index:
            words = [joined]
        if not words or not seeds:
            return None
        best = []
        for w in words:
            top3 = sorted((float(wv.similarity(w, s)) for s in seeds), reverse=True)[:3]
            best.append(sum(top3) / len(top3))
        return round(max(best), 3)

    return rows, sim_to


# ---------------------------------------------------------------------------
# Genesis gap
# ---------------------------------------------------------------------------


def mine_genesis(texts: list[dict], spans: list[list[tuple]], top: int) -> list[dict]:
    from nlp import ls_checks as C

    env_rx = R._env_res()
    grams: list[set[str]] = []
    idx = [i for i, d in enumerate(texts) if d["genesis"]]
    for i in idx:
        words = [w for w, _, _ in tokenise(texts[i]["text"])]
        g = {w for w in words if w not in STOP and len(w) > 2}
        g |= {
            f"{a} {b}" for a, b in zip(words, words[1:])
            if a not in STOP and b not in STOP
        }  # fmt: skip
        grams.append({x for x in g if not any(rx.search(x) for _, rx in env_rx)})
    total: collections.Counter = collections.Counter(x for g in grams for x in g)

    rows = []
    families = sorted({C.family(env) for env, _ in R.ENVIRONMENTS})
    for fam in families:
        miss = []
        for n, i in enumerate(idx):
            named = {C.family(e) for e in C.genesis_environments(texts[i]["genesis"])}
            found = {
                C.family(c) for sp in spans[i] if sp[0] == "DEPOSITION" for c in sp[3]
            }
            if fam in named and fam not in found:
                miss.append(n)
        if len(miss) < 5:
            continue
        a: collections.Counter = collections.Counter(x for n in miss for x in grams[n])
        na, nb = len(miss), len(idx) - len(miss)
        scored = []
        for x, ca in a.items():
            if ca < 3:
                continue
            cb = total[x] - ca
            # log-odds of appearing in a missed text, with a +0.5 prior
            lo = math.log((ca + 0.5) / (na - ca + 0.5)) - math.log(
                (cb + 0.5) / (nb - cb + 0.5)
            )
            se = math.sqrt(
                1 / (ca + 0.5)
                + 1 / (na - ca + 0.5)
                + 1 / (cb + 0.5)
                + 1 / (nb - cb + 0.5)
            )
            scored.append((lo / se, x, ca, cb))
        scored.sort(reverse=True)
        for z, x, ca, cb in scored[:top]:
            n = next(n for n in miss if x in grams[n])
            text = texts[idx[n]]["text"]
            m = re.search(re.escape(x).replace(r"\ ", r"\W+"), text, re.I)
            rows.append(
                {
                    "label": "DEPOSITION",
                    "method": f"genesis gap: {fam} ({na} texts)",
                    "term": x,
                    "texts": ca,
                    "score": round(z, 1),
                    "elsewhere": cb,
                    "examples": [kwic(text, *m.span())] if m else [],
                }
            )
    return rows


# ---------------------------------------------------------------------------
# N-grams
# ---------------------------------------------------------------------------

# The n-gram miner harvests the bigrams and trigrams that live inside the
# rules' own spans, then counts where the same phrases occur with no span of
# the label touching them (only "no overlap" counts: a partly covered window
# is a boundary question, not evidence). Words a phrase never sensibly starts
# or ends with are filtered here.
_NGRAM_MIN_POS = 8


def _ngram_key(tokens: list[tuple[str, int, int]], k: int, n: int) -> str:
    return " ".join(tokens[j][0] for j in range(k, k + n))


def _ngram_ok(tokens: list[tuple[str, int, int]], k: int, n: int) -> bool:
    ws = [tokens[j][0] for j in range(k, k + n)]
    if ws[0] in STOP or ws[-1] in STOP:
        return False
    return not all(w in STOP for w in ws)


def _harvest_one(arg: tuple) -> list[str]:
    """The n-grams fully inside one text's rule spans, as ``label\\x1fphrase``."""
    i, text, spans_i = arg
    by_label: dict[str, list[tuple[int, int]]] = collections.defaultdict(list)
    for lab, s, e, _ in spans_i:
        by_label[lab].append((s, e))
    toks = tokenise(text)
    out = []
    for n in (2, 3):
        for k in range(len(toks) - n + 1):
            if not _ngram_ok(toks, k, n):
                continue
            s, e = toks[k][1], toks[k + n - 1][2]
            for lab, ss in by_label.items():
                if any(a <= s and e <= b for a, b in ss):
                    out.append(f"{lab}\x1f{_ngram_key(toks, k, n)}")
    return out


def harvest_ngram_candidates(
    texts: list[dict], spans: list[list[tuple]], jobs: int
) -> dict[str, set[int]]:
    """``label\\x1fphrase`` -> the texts with it fully inside a rule span."""
    with multiprocessing.Pool(jobs) as pool:
        per_text = pool.map(
            _harvest_one, ((i, t["text"], spans[i]) for i, t in enumerate(texts)), 400
        )
    out: dict[str, set[int]] = collections.defaultdict(set)
    for i, keys in enumerate(per_text):
        for key in keys:
            out[key].add(i)
    return out


def _uncovered_pass_init(index: dict) -> None:
    global _INDEX
    _INDEX = index


_INDEX: dict[str, set[str]] = {}

# A window that spans a sentence break or a coordination is not a phrase:
# "River. Terrace" is two sentences, "quartz, and quartzite" a list item.
_BREAK = re.compile(r"[,;]|(?<=[.;:])\s")


def _uncovered_one(arg: tuple) -> dict[str, tuple[int, list[str]]]:
    """For one text: harvested n-grams present with no span of their label
    overlapping, as ``key -> (occurrences, [kwic])``."""
    i, text, spans_i = arg
    by_label: dict[str, list[tuple[int, int]]] = collections.defaultdict(list)
    for lab, s, e, _ in spans_i:
        by_label[lab].append((s, e))
    clasts = by_label.get("CLAST", ())
    toks = tokenise(text)
    out: dict[str, tuple[int, list[str]]] = {}
    for n in (2, 3):
        for k in range(len(toks) - n + 1):
            if not _ngram_ok(toks, k, n):
                continue
            s, e = toks[k][1], toks[k + n - 1][2]
            if _BREAK.search(text[s:e]):
                continue
            labs = _INDEX.get(_ngram_key(toks, k, n))
            if not labs:
                continue
            for lab in labs:
                ss = by_label.get(lab, ())
                if any(a <= s and e <= b for a, b in ss):
                    continue
                if any(s < b and a < e for a, b in ss):
                    continue  # partly covered: a boundary question, not evidence
                if lab != "CLAST" and any(s < b and a < e for a, b in clasts):
                    continue  # inside a clast span: dropped by design
                key = f"{lab}\x1f{_ngram_key(toks, k, n)}"
                n_seen, ex = out.get(key, (0, []))
                if len(ex) < 2 and (not ex or n_seen % 5 == 4):
                    ex = ex + [kwic(text, s, e)]
                out[key] = (n_seen + 1, ex)
    return out


def _isolated_label(lab: str, phrase: str) -> bool:
    """Do the rules mark the phrase alone as ``lab``? A probe on a short
    string, not a run over the corpus."""
    return any(
        sp.label == lab and sp.start == 0 and sp.end >= len(phrase)
        for sp in R.suggest(phrase).spans
    )


def mine_ngrams(
    texts: list[dict],
    spans: list[list[tuple]],
    jobs: int,
    min_pos: int = _NGRAM_MIN_POS,
    share_at: float = 0.6,
    top: int = 60,
) -> list[dict]:
    """The bigrams and trigrams that behave like a label's keywords: often
    fully inside the rules' spans of that label, and yet appearing with no
    span of it touching them elsewhere. Each row is one of

    * a *vocabulary gap* — the rules don't mark the phrase even alone
      (``ls_tasks.py show`` on it gives nothing of the label), so a keyword
      or pattern is missing;
    * a *context loss* — the rules mark the phrase alone but leave
      occurrences unmarked in the corpus, so the hand that drops it (a
      nested CLAST, a negation, an overlap trim) is the problem.

    Windows don't count as evidence when they span a sentence break or a
    comma, when a span of the label covers them only partly (a boundary
    question, not evidence), or when they sit inside a CLAST span — the
    rules drop AGE, DEPOSITION and LITHOLOGY there on purpose. Phrases the
    rules leave uncovered nowhere don't appear: nothing to fix. ``texts``
    is the distinct texts the marked phrase appears in, ``unmarked`` the distinct texts where it was left uncovered, and
    ``share`` the marked rate: ranked by the texts the rules stand to win
    back, among phrases that pass ``share_at`` with at least ``min_pos``
    marked texts."""
    pos = harvest_ngram_candidates(texts, spans, jobs)
    cand = {key: ids for key, ids in pos.items() if len(ids) >= min_pos}
    index: dict[str, set[str]] = collections.defaultdict(set)
    for key in cand:
        lab, ng = key.split("\x1f")
        index[ng].add(lab)
    with multiprocessing.Pool(jobs, _uncovered_pass_init, (index,)) as pool:
        per_text = pool.map(
            _uncovered_one, ((i, t["text"], spans[i]) for i, t in enumerate(texts)), 400
        )
    neg_texts: dict[str, set[int]] = collections.defaultdict(set)
    neg_ex: dict[str, list[str]] = collections.defaultdict(list)
    for i, d in enumerate(per_text):
        for key, (_, ex) in d.items():
            neg_texts[key].add(i)
            if ex:
                neg_ex[key] = ex

    rows = []
    for key, pids in cand.items():
        nn = len(neg_texts.get(key, ()))
        if nn == 0:
            continue  # already marked in every text it occurs in: nothing to fix
        np_ = len(pids)
        share = np_ / (np_ + nn)
        if share < share_at:
            continue
        lab, ng = key.split("\x1f")
        rows.append(
            {
                "label": lab,
                "term": ng,
                "texts": np_,
                "unmarked": nn,
                "share": round(share, 3),
                "examples": neg_ex.get(key, []),
            }
        )
    rows.sort(key=lambda r: (r["label"], -r["unmarked"], -r["texts"]))
    per_label: dict[str, list[dict]] = collections.defaultdict(list)
    for r in rows:
        per_label[r["label"]].append(r)
    out = []
    for lab, rs in per_label.items():
        for r in rs[:top]:
            known = _isolated_label(lab, r["term"])
            out.append(
                {
                    **r,
                    "method": f"n-grams: {'context loss' if known else 'vocabulary gap'}",
                }
            )
    out.sort(
        key=lambda r: (
            R.LABELS.index(r["label"]),
            r["method"],
            -r["unmarked"],
            -r["texts"],
        )
    )
    return out


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def write_report(rows: list[dict], stats: dict, out: Path, per_table: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    cols = [
        "label",
        "method",
        "term",
        "texts",
        "units",
        "frame_hits",
        "unmarked",
        "share",
        "score",
        "sim",
        "marked",
        "elsewhere",
        "nearest",
        "examples",
    ]
    with (out / "candidates.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({**r, "examples": " ‖ ".join(r.get("examples", []))})

    lines = [
        "# Keyword candidates for nlp/rules.py",
        "",
        f"{stats['texts']:,} distinct descriptions, {stats['units']:,} units. "
        "Counts are distinct texts in which no rule span of that label covers the term.",
        "",
        "Rule coverage now (texts with at least one span):",
        "",
        "| Label | Texts | Share |",
        "|---|---:|---:|",
    ]
    for label in R.LABELS:
        n = stats["with_label"].get(label, 0)
        lines.append(f"| {label} | {n:,} | {n / stats['texts']:.0%} |")
    groups: dict[tuple[str, str], list[dict]] = collections.defaultdict(list)
    for r in rows:
        groups[(r["label"], r["method"])].append(r)
    for label in R.LABELS:
        mine = [(k, v) for k, v in groups.items() if k[0] == label]
        if not mine:
            continue
        lines += ["", f"## {label}"]
        for (_, method), rs in mine:
            lines += ["", f"### {method}", ""]
            extra = [
                c
                for c in ("score", "unmarked", "share", "sim", "marked", "nearest")
                if any(c in r and r[c] is not None for r in rs)
            ]
            lines.append(
                "| Term | Texts | "
                + " | ".join(extra)
                + (" | " if extra else "")
                + "Example |"
            )
            lines.append("|---|---:|" + "---|" * (len(extra) + 1))
            for r in rs[:per_table]:
                e = (r.get("examples") or [""])[0].replace("|", "\\|")
                vals = [
                    str(r.get(c, "") if r.get(c) is not None else "") for c in extra
                ]
                lines.append(
                    f"| {r['term']} | {r['texts']:,} | "
                    + " | ".join(vals)
                    + (" | " if extra else "")
                    + f"{e} |"
                )
    (out / "report.md").write_text("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=Path("review/keywords"))
    ap.add_argument(
        "--cache", type=Path, help="JSON of the texts and rule spans, read if it exists"
    )
    ap.add_argument(
        "--jobs", type=int, default=max(1, (multiprocessing.cpu_count() or 2) // 2)
    )
    ap.add_argument(
        "--min-texts", type=int, default=5, help="drop frame fillers in fewer texts"
    )
    ap.add_argument("--top", type=int, default=60, help="neighbours kept per class")
    ap.add_argument(
        "--per-table", type=int, default=40, help="rows per table in report.md"
    )
    ap.add_argument(
        "--min-pos",
        type=int,
        default=_NGRAM_MIN_POS,
        help="n-grams: marked texts a phrase needs",
    )
    ap.add_argument(
        "--share-at",
        type=float,
        default=0.6,
        help="n-grams: the marked rate a phrase needs",
    )
    ap.add_argument("--dim", type=int, default=100)
    ap.add_argument("--no-vectors", action="store_true")
    args = ap.parse_args(argv)

    if args.cache and args.cache.exists():
        blob = json.loads(args.cache.read_text())
        texts, spans = (
            blob["texts"],
            [[tuple(map(_tup, s)) for s in ss] for ss in blob["spans"]],
        )
    else:
        texts = load_texts()
        print(f"{len(texts):,} texts; running the rules", file=sys.stderr)
        spans = rule_spans(texts, args.jobs)
        if args.cache:
            args.cache.parent.mkdir(parents=True, exist_ok=True)
            args.cache.write_text(json.dumps({"texts": texts, "spans": spans}))

    stats = {
        "texts": len(texts),
        "units": sum(d["units"] for d in texts),
        "with_label": collections.Counter(
            lab for ss in spans for lab in {s[0] for s in ss}
        ),
    }
    rows = [r for r in mine_frames(texts, spans) if r["texts"] >= args.min_texts]
    sim_to = None
    nb: list[dict] = []
    if not args.no_vectors:
        nb, sim_to = mine_neighbours(texts, spans, args.dim, 5, args.top)
        for r in rows:
            r["sim"] = sim_to(r["label"], r["term"])
    rows += nb + mine_ngrams(texts, spans, args.jobs, args.min_pos, args.share_at)
    rows += mine_genesis(texts, spans, 20)

    def rank(r: dict) -> float:
        if r["method"].startswith(("neigh", "genesis")):
            return -(r["score"] or 0)
        if r["method"].startswith("n-grams"):
            return -(r.get("unmarked") or 0)
        return -(r["texts"])

    rows.sort(key=lambda r: (R.LABELS.index(r["label"]), r["method"], rank(r)))
    write_report(rows, stats, args.out, args.per_table)
    print(
        f"{len(rows):,} candidates -> {args.out}/report.md, candidates.csv",
        file=sys.stderr,
    )
    return 0


def _tup(x):
    return tuple(x) if isinstance(x, list) else x


if __name__ == "__main__":
    raise SystemExit(main())
