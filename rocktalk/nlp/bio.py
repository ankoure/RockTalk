"""Character spans <-> token tags, and windows over long texts (#239).

No torch here, so it's tested without the ``encoder`` dependency group.

Tags are BIO per label: every token gets O, B or I for each span label
independently, so spans of different labels may overlap or nest (a
LITHOLOGY inside a DEPOSITION phrase, a PART inside a THICKNESS clause).
Tokens come from the encoder's tokenizer, as ``(start, end)`` character
offsets into the text, so a span's tags never depend on a separate word
split. A token belongs to a span if their characters overlap.

Long texts are cut into overlapping windows of at most ``size`` tokens.
Each token is read from the window where it sits farthest from an edge, so
it always has context on both sides when the text allows.
"""

from __future__ import annotations

import re

O, B, I = 0, 1, 2  # noqa: E741 (the BIO tags' own names)
IGNORE = -100

_WORD = re.compile(r"\w", re.UNICODE)


def tags(
    offsets: list[tuple[int, int]],
    spans: list[tuple[str, int, int]],
    labels: tuple[str, ...],
) -> list[list[int]]:
    """``[token][label]`` BIO tags for ``(label, start, end)`` spans.

    A token with an empty offset (a special token) gets IGNORE for every label.
    """
    out = [[IGNORE if s == e else O for _ in labels] for s, e in offsets]
    index = {lab: k for k, lab in enumerate(labels)}
    for lab, s, e in sorted(spans, key=lambda x: (x[1], -x[2])):
        k = index.get(lab)
        if k is None:
            continue
        first = True
        for t, (ts, te) in enumerate(offsets):
            if ts == te or te <= s or ts >= e:
                continue
            # A second span of the same label that touches this one keeps its own B.
            if first or out[t][k] == O:
                out[t][k] = B if first else I
            first = False
    return out


def token_range(
    offsets: list[tuple[int, int]], start: int, end: int
) -> tuple[int, int] | None:
    """The first and last+1 token that overlap characters ``start:end``."""
    hit = [t for t, (s, e) in enumerate(offsets) if s != e and s < end and e > start]
    return (hit[0], hit[-1] + 1) if hit else None


def decode(
    offsets: list[tuple[int, int]],
    label_tags: list[list[int]],
    labels: tuple[str, ...],
    text: str,
) -> list[tuple[str, int, int, int, int]]:
    """Spans from ``[token][label]`` tags: ``(label, start, end, tok_start, tok_end)``.

    An I with no B before it starts a span. Character ends are snapped out to
    whole words and trimmed of spaces and edge punctuation, as Label Studio's
    word granularity would select them.
    """
    out = []
    for k, lab in enumerate(labels):
        cur = None
        for t, (s, e) in enumerate(offsets):
            if s == e:  # an empty token neither starts nor ends a span
                continue
            tag = label_tags[t][k]
            if tag == B or (tag == I and cur is None):
                if cur:
                    out.append((lab, *cur))
                cur = [t, t + 1]
            elif tag == I:
                cur[1] = t + 1
            elif cur:
                out.append((lab, *cur))
                cur = None
        if cur:
            out.append((lab, *cur))
    spans = []
    for lab, t0, t1 in out:
        s, e = snap(text, offsets[t0][0], offsets[t1 - 1][1])
        if e > s:
            spans.append((lab, s, e, t0, t1))
    spans.sort(key=lambda x: (x[1], -x[2], x[0]))
    return spans


def snap(text: str, s: int, e: int) -> tuple[int, int]:
    """Widen ``s:e`` to whole words, then trim spaces and edge punctuation."""
    while 0 < s < len(text) and _WORD.match(text[s - 1]) and _WORD.match(text[s]):
        s -= 1
    while 0 < e < len(text) and _WORD.match(text[e - 1]) and _WORD.match(text[e]):
        e += 1
    while s < e and (text[s].isspace() or text[s] in ",;:("):
        s += 1
    while e > s and (text[e - 1].isspace() or text[e - 1] in ",;:.)"):
        # keep a closing parenthesis opened inside the span, and the period of
        # an abbreviation ("B.P.", "ft.") when a letter comes right before it
        if text[e - 1] == ")" and "(" in text[s : e - 1]:
            break
        if text[e - 1] == "." and re.search(r"(?:\b[A-Za-z]\.){2,}$", text[s:e]):
            break
        e -= 1
    return s, e


def windows(n: int, size: int, stride: int) -> list[tuple[int, int]]:
    """Token ranges ``[a, b)`` of at most ``size`` tokens covering ``0..n``.

    Neighbours overlap by ``stride`` tokens. A text that fits is one window.
    """
    if n <= size:
        return [(0, n)]
    step = max(1, size - stride)
    out, a = [], 0
    while True:
        b = min(a + size, n)
        out.append((a, b))
        if b == n:
            return out
        a += step


def owners(n: int, wins: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """For each token, ``(window index, position in window)`` with the most context."""
    out = []
    for t in range(n):
        best = max(
            (min(t - a, b - 1 - t), w) for w, (a, b) in enumerate(wins) if a <= t < b
        )
        w = best[1]
        out.append((w, t - wins[w][0]))
    return out
