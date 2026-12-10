# Extractors: the JSON result and the run log (cluster 24)

**What we found:** six copies of "print the result as JSON, or write it to `--out`", three of "append one JSON line per dataset", and one extractor that reads S3 outside the egress cap. **Effort:** S. **Payoff:** about 40 lines; `indiana_aqsys` gets the cap.

## Why

The first review rejected a shared parser for the extractors' `main()`s: their modes differ, and a builder would need a flag per mode. That still holds. This cluster is only what comes after the work is done, which doesn't differ by mode: serialise the result, and optionally log one line per dataset.

## Where it is

Paths are under `rocktalk/descriptions/`.

**The result as JSON**

| Where | Indent | Units key | With `--out` |
|---|---|---|---|
| `kgs_legend.py:1424` `main` | 2 | `units` | writes the file |
| `vgs_legend.py:2065` `main` | 2 | `units` | writes the file |
| `fgs_county.py:1298` `main` | 2 | `units` | writes the file |
| `indiana_aqsys.py:616` `main` | **1** | **`rows`** | writes the file |
| `extract_fgs_ofr80.py:407` `main` | 2 | `units` | writes the file **and prints the report** |
| `csd_units.py:1639` `main` | 2 (local), 1 (`--report`) | `units` | `--report`, database mode only |

**One JSON line per dataset, appended**

| Where | Leaves out | Adds |
|---|---|---|
| `fgs_county.py:1285`, in `run` | `rows` | |
| `vgs_legend.py:2039`, in `run` | `rows` | |
| `extract_pdf_dmu.py:7202` | | `at`, a UTC timestamp; skipped on a dry run |

**The egress cap.** Every extractor's `__main__` runs `main()` inside `s3_cache.exit_on_cap()`, except `indiana_aqsys.py:649`, which calls `raise SystemExit(main())` directly. It downloads PDFs through `s3_cache.download_file` like the others.

## What's the same, what varies

```
same:   json.dumps(payload, indent=…, default=str) → Path(out).write_text | print
        run_log.parent.mkdir → open("a") → json.dumps(rep, default=str) + "\n"
varies: indent 1 | 2
        "units" | "rows" for the local mode's rows
        ofr80 prints the report as well as writing the file
        the run log's fields (with or without "rows", with or without "at")
```

## Design

Two functions in `extract_pdf_dmu.py`, by the family's convention (see [cluster 5](05_map_unit_writers.md)). The mechanism is parameters: the copies differ in data.

```python
def emit_json(payload, out: str | Path | None = None, *, indent: int = 2) -> None:
    """``payload`` as JSON: to ``out`` if given, else to stdout."""

def append_run_log(run_log: Path | None, report: dict, *, drop: Sequence[str] = ("rows",)) -> None:
    """One JSON line for a dataset's report, appended to ``run_log`` (making
    its folder). Nothing without a ``run_log``."""
```

## Before / after

`kgs_legend.py`, the end of `main`:

```python
text = json.dumps(payload, indent=2, default=str)
if args.out:
    Path(args.out).write_text(text)
else:
    print(text)
return 0
```

```python
emit_json(payload, args.out)
return 0
```

## Decisions to make first

- **`indiana_aqsys` and `exit_on_cap`.** This looks like an omission, not a choice. Adding it is a behaviour change only when the cap is reached: the run then stops with the cap's message. Do it whether or not the rest of this cluster lands.
- **`indiana_aqsys`'s `indent=1` and `"rows"`.** Moving to `indent=2` is harmless. Renaming `"rows"` to `"units"` changes its local-mode output; check `test_indiana_aqsys.py` and anything that reads a saved report before renaming, or leave the key.
- **`extract_fgs_ofr80` printing the report with `--out`.** Keep it: print the report after `emit_json`.
- **`extract_pdf_dmu`'s run log** adds `at` and is skipped on a dry run. It can call `append_run_log` with `drop=()` after setting `at`, or stay as it is. fgs_county and vgs_legend write no timestamp; adding one to both would make the three logs alike.

## Steps

- [x] `indiana_aqsys.py`: `with s3_cache.exit_on_cap(): sys.exit(main())`.
- [x] `extract_pdf_dmu.py`: `emit_json` and `append_run_log`.
- [x] kgs_legend, vgs_legend, fgs_county, indiana_aqsys, extract_fgs_ofr80: the tail of `main` calls `emit_json`.
- [x] fgs_county and vgs_legend `run`: `append_run_log(run_log, rep)`.
- [x] csd_units: its local mode calls `emit_json(...)`; `--report` stays.

### What changed from the design

- **A seventh output tail.** `extract_pdf_dmu.py`'s own `main` ended like ofr80's: with `--out` it wrote the file and printed the report. The review's table missed it. Both now call `emit_json(payload, args.out)` and, with `--out`, `emit_json(report)`.
- **ofr80's database mode** (`print(json.dumps(run_db(...), indent=2, default=str))`) calls `emit_json` too.
- **The decisions above, as taken:**
  - `indiana_aqsys` runs inside `exit_on_cap`.
  - `indiana_aqsys` moves to `indent=2` and keeps its `"rows"` key: `test_indiana_aqsys.py` reads it, and a rename would change what the local mode prints for no gain.
  - ofr80 still prints the report with `--out`.
  - `extract_pdf_dmu`'s run log calls `append_run_log(run_log, res, drop=())` after setting `at`, still only when it isn't a dry run. fgs_county's and vgs_legend's logs get no timestamp: that would change a log's format, and nothing reads theirs for one.

### What behaves differently

- `indiana_aqsys` stops with the cap's message when the egress cap is reached; it used to end in a traceback.
- `indiana_aqsys` prints its result with an indent of 2, not 1.
- ofr80's and `extract_pdf_dmu`'s local modes, and csd_units', now serialise with `default=str`. Their payloads had nothing that needed it.
- `extract_pdf_dmu --all` makes the run log's folder when it writes the first line, not before the loop. A run with nothing to do no longer makes it.

### Size

The seven modules lose 65 lines and gain 50, the two helpers included. The summary's 40 assumed the helpers were free.

## Tests

Each extractor has a test file. Whether any of them runs `main()` wasn't checked; the `run()` functions are patched in `test_extract_pdf_dmu.py`.

Only `test_indiana_aqsys.py` ran a `main()` (its local mode, to stdout).

New, beside `write_map_units`' tests in `test_extract_pdf_dmu_cgs.py`: `emit_json` to stdout and to a file (`capsys`), with a `Path` and a UUID in the payload, and with `indent=1`; `append_run_log` twice to a path whose folder doesn't exist, checking two lines and no `rows`; `drop=()` and a `drop` of two keys; nothing written without a run log.

New in `test_indiana_aqsys.py`: `main` with `--out` writes the file and prints nothing; run as a script, an `EgressCapExceeded` ends the run as `SystemExit` with the cap's message.

The other extractors' `main()`s are still not run by a test. The full suite passes: 4004 tests, 3999 before.

## Done when

- `grep -rn 'exit_on_cap' rocktalk/descriptions` finds every module with a `__main__` that reads S3: all seven. ✓
- `grep -rn 'run_log.open' rocktalk/descriptions` finds only `append_run_log`. ✓
