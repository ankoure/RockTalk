"""CSV files that people review in a spreadsheet: one way to write them and
one way to read them back.

The ``units/`` scripts and ``harmonize/evaluate.py`` write rows for hand
review (``run --csv``, ``review``, ``sample``, ``evaluate --scored-out``) and
read the reviewed file (``apply-review``, ``evaluate``). A spreadsheet often
saves a CSV with a byte-order mark; read as plain UTF-8, that mark becomes
part of the first column's name. ``read_rows`` drops it.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path


def write_rows(
    path: str | Path, rows: Iterable[Mapping], columns: Sequence[str] | None = None
) -> None:
    """``rows`` to a UTF-8 CSV with a header, making its folder. A key that
    isn't in ``columns`` is left out. Without ``columns``, every key of every
    row is a column, in first-seen order."""
    if columns is None:
        rows = list(rows)
        columns = list(dict.fromkeys(k for r in rows for k in r))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def read_rows(path: str | Path) -> list[dict]:
    """A CSV's rows, one dict per row. A byte-order mark at the start of the
    file (Excel's "CSV UTF-8") is not part of the first column's name."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))
