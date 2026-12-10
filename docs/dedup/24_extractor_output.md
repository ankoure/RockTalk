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

- [ ] `indiana_aqsys.py`: `with s3_cache.exit_on_cap(): sys.exit(main())`.
- [ ] `extract_pdf_dmu.py`: `emit_json` and `append_run_log`.
- [ ] kgs_legend, vgs_legend, fgs_county, indiana_aqsys, extract_fgs_ofr80: the tail of `main` calls `emit_json`.
- [ ] fgs_county and vgs_legend `run`: `append_run_log(run_log, rep)`.
- [ ] csd_units: its local mode can call `emit_json(...)`; `--report` stays.

## Tests

Each extractor has a test file. Whether any of them runs `main()` wasn't checked; the `run()` functions are patched in `test_extract_pdf_dmu.py`.

New, beside `write_map_units`' tests: `emit_json` to a file and to stdout (`capsys`), with a `Path` and a UUID in the payload; `append_run_log` twice to a path whose folder doesn't exist, checking two lines and no `rows`.

## Done when

- `grep -rn 'exit_on_cap' rocktalk/descriptions` finds every module with a `__main__` that reads S3.
- `grep -rn 'run_log.open' rocktalk/descriptions` finds only `append_run_log` (and `extract_pdf_dmu`'s own, if it stays).
