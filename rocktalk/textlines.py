"""The wrapped lines of one paragraph, joined into running text.

A printed line can end in a hyphen because the printer broke a word
("fossil-" / "iferous") or because a compound fell at the line end ("low-" /
"water"). The text alone doesn't say which, so the caller does:
``keep_hyphen=True`` for a text layer, where a broken word is rare, and
``keep_hyphen=False`` for OCR of narrow legend columns, where it is the usual
case. Used by the extractors in ``descriptions/`` and by
``ingest/sidecars.py``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable


def join_lines(
    texts: Iterable[str], *, keep_hyphen: bool, collapse: bool = True
) -> str:
    """The lines of one paragraph as running text. A line that ends in a
    hyphen after a letter or digit, followed by a line that starts
    lower-case, joins without a space: with the hyphen ("low-water") or
    without it ("fossiliferous"). A hyphen after a digit is never a broken
    word, so it is kept under either rule ("5-foot"). A line ending in " -"
    ends in a dash: it joins with a space like any other, and so does an
    upper-case continuation. Empty lines are skipped. ``collapse`` squeezes
    runs of whitespace inside the lines."""
    out = ""
    for t in texts:
        t = t.strip()
        if not t:
            continue
        before = out[-2:-1] if out.endswith("-") else ""
        if not out:
            out = t
        elif before.isalnum() and t[0].islower():
            out = (out if keep_hyphen or before.isdigit() else out[:-1]) + t
        else:
            out += " " + t
    return re.sub(r"\s+", " ", out).strip() if collapse else out
