# Tesseract: running it and reading its TSV output (cluster 6)

**What we found:** four tesseract runners and two TSV parsers. **Effort:** M. **Payoff:** one place for timeouts and the missing-binary policy. kgs and vgs OCR get a timeout they don't have today.

## Why

Four extractors shell out to tesseract, and each decides on its own:

- how to find the binary;
- what to do if it's missing;
- whether to pass the image on stdin or as a temp file;
- **whether to time out.** kgs and vgs set no timeout, so a pathological image can hang a run.

Two of them also parse tesseract's TSV output with the same filter: word level, not blank, confidence at least 10, grouped by `(block, par, line)`, scaled back to PDF points.

## Where it is

Paths are under `rocktalk/descriptions/`.

| What | Where |
|---|---|
| Runner | `extract_pdf_dmu.py:3713` `_tesseract(png, psm, whitelist)` |
| Runner | `kgs_legend.py:442` `ocr_lines` (lines 450–473) |
| Runner | `vgs_legend.py:384` `_tesseract()` and `vgs_legend.py:391` `_ocr_image` |
| Runner | `csd_units.py:420` `_ocr_label` (the `subprocess.run` at 455) |
| TSV parser | `kgs_legend.py:477` `parse_tsv` |
| TSV parser | `vgs_legend.py:486` `ocr_lines` (the DictReader loop at about 496–511) |

## What's the same, what varies

```
runner
  same:    shutil.which("tesseract"); a PNG in; --psm N; capture the output
  varies:  binary missing  – dmu returns "" · csd: OSError → None · kgs and vgs raise RuntimeError
           timeout         – dmu and csd: 60 s · kgs and vgs: none
           I/O             – dmu: stdin → stdout · kgs, vgs, csd: a temp PNG file
           output          – dmu: text, all whitespace removed · csd: raw text · kgs and vgs: TSV
           extra config    – dmu: tessedit_char_whitelist · vgs: arbitrary extra arguments

TSV parse
  same:    csv.DictReader(delimiter="\t", quoting=QUOTE_NONE); level == "5"; text not blank;
           conf >= 10; key (block_num, par_num, line_num); left/top/width/height → PDF points
  varies:  vgs drops words whose centre is inside a skip box (a legend box's own label),
           and splits a line at a gap wider than 2.5 × the word height
           kgs builds kgs Line objects; vgs builds vgs Line objects
```

## Design

Add a new `descriptions/ocr.py`. It could go in `extract_pdf_dmu.py` by the family's convention, but that file is 6,800 lines and OCR is a separate concern.

- **The runner takes parameters.** Each caller's choices become arguments.
- **For TSV, only the parse, filter and scale step is shared.** Each module keeps its own grouping into lines. A grouping-strategy callback would be harder to read than the two short loops.

```python
def tesseract(png: bytes, *, psm: int, config: Sequence[str] = (), tsv: bool = False,
              timeout: float = 60, required: bool = False) -> str:
    """tesseract's stdout for a PNG (stdin → stdout). If the binary is missing or
    the run fails: RuntimeError when `required`, otherwise ''."""


@dataclass(frozen=True)
class OcrWord:
    text: str
    bbox: tuple[float, float, float, float]   # PDF points
    line: tuple[str, str, str]                # (block_num, par_num, line_num)


def tsv_words(tsv: str, *, origin=(0.0, 0.0), scale: float = 1.0,
              min_conf: float = 10) -> list[OcrWord]:
    """Tesseract's words (level 5, not blank, conf >= min_conf), in PDF points:
    origin + pixels / scale."""
```

Each caller keeps its own choices:

| Caller | Call |
|---|---|
| dmu | `tesseract(png, psm=psm, config=whitelist_cfg)` → strip the whitespace itself, as it does now |
| csd | `tesseract(png, psm=7)` → its own `_label_text(...)` |
| kgs | `tesseract(png, psm=4, tsv=True, required=True)` → `tsv_words(...)` → group into kgs `Line`s |
| vgs | `tesseract(png, psm=psm, config=extra, tsv=True, required=True)` → `tsv_words(...)` → skip boxes, split gaps, build vgs `Line`s |

## Before / after

`vgs_legend.py:496–511`, the inline TSV filter:

```python
groups: dict[tuple, list[dict]] = {}
for w in csv.DictReader(tsv.splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE):
    if w.get("level") != "5" or not (w.get("text") or "").strip():
        continue
    if float(w.get("conf") or -1) < 10:
        continue
    x0 = rect.x0 + int(w["left"]) * scale
    y0 = rect.y0 + int(w["top"]) * scale
    x1 = x0 + int(w["width"]) * scale
    y1 = y0 + int(w["height"]) * scale
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    if any(b.x0 <= cx <= b.x1 and b.y0 <= cy <= b.y1 for b in skip):
        continue
    w["bbox"] = (x0, y0, x1, y1)
    groups.setdefault((w["block_num"], w["par_num"], w["line_num"]), []).append(w)
```

```python
groups: dict[tuple, list[OcrWord]] = {}
for w in tsv_words(tsv, origin=(rect.x0, rect.y0), scale=dpi / 72):
    cx, cy = (w.bbox[0] + w.bbox[2]) / 2, (w.bbox[1] + w.bbox[3]) / 2
    if any(b.x0 <= cx <= b.x1 and b.y0 <= cy <= b.y1 for b in skip):
        continue
    groups.setdefault(w.line, []).append(w)
```

## Decisions to make first

- **Adding a timeout to kgs and vgs.** I consider the missing timeout a latent bug, but it is a behaviour change. Use 60 s, the same as dmu and csd, unless large KGS sheets need more. Check the slowest region in `tests/test_kgs_legend.py`.
- **Missing-binary policy.** Keep each caller's current behaviour through `required=`: kgs and vgs raise, dmu and csd degrade quietly. csd currently runs `"tesseract"` without `shutil.which`. Through the helper it gets the same `''` result, and its `_label_text('')` gives `None`, as now.
- **stdin vs temp file.** tesseract reads PNG from stdin (`tesseract stdin stdout`), which drops the temp directories in kgs, vgs and csd. If any tesseract version in use doesn't accept stdin, keep a temp-file fallback inside the helper.
- **Scale direction.** vgs multiplies pixels by `72 / dpi`, and kgs divides by `zoom = dpi / 72`. These are equivalent, but compare the bboxes in the tests to catch float drift.

## Steps

- [x] `descriptions/ocr.py`: `tesseract`, `tsv_words` and `OcrWord`, plus `require_tesseract` and `REGION_TIMEOUT`. `tests/test_ocr.py` covers `tsv_words` on a hand-written TSV, the command and failure policy with a fake `subprocess.run`, and one real read behind the `skipif`.
- [x] dmu: `_tesseract` stays as a three-line wrapper (whitelist → `config`, whitespace stripped) over `ocr.tesseract`, so its four call sites are unchanged.
- [x] csd: `_ocr_label` passes each filtered crop to `ocr.tesseract(png, psm=7)` as PNG bytes; the temp directory is gone.
- [x] kgs: `ocr_lines` calls `ocr.tesseract(..., tsv=True, required=True)`, and `parse_tsv` (same name and signature) groups `ocr.tsv_words`.
- [x] vgs: `_tesseract` is gone and `_ocr_image` calls `ocr.tesseract`; `ocr_lines` and `read_labels` read `ocr.tsv_words`. The preflight in `run` calls `ocr.require_tesseract()`.

### What changed from the design

- **kgs and vgs get 300 s, not 60 s** (`ocr.REGION_TIMEOUT`). They OCR whole legend regions, not labels. Timed on two large cached sheets (MBMG 480, OGQ-87) at the sizes they read, the slowest was 11 s for a 63 Mpx panel at 300 dpi (vgs's code-led panel); a KGS-sized strip at 600 dpi took 1.6–3.5 s, on a 32-core machine. Text-dense legends and smaller batch machines are slower, so 60 s was too close. 300 s still ends a hung run. dmu and csd keep 60 s for single labels.
- **`require_tesseract()`** is public: vgs's `run` calls it before the first dataset, so a missing binary stops the run at once.
- **A third TSV reader.** `vgs_legend.read_labels` filtered TSV itself too (not in the table above), with no confidence floor. It calls `tsv_words(tsv, min_conf=None)`, so its readings don't change.
- **Every call reads the PNG from stdin**, as dmu already did; tesseract 5.3.4 accepts it, so there's no temp-file fallback. Output is decoded as UTF-8 with replacement, as dmu did; kgs, vgs and csd used the locale's decoding.
- **Small behaviour changes:**
  - csd: a failed or timed-out run used to give up on the label; now, like an empty read, it moves on to the next filter setting. A missing binary is now caught by `shutil.which` rather than an `OSError`; the result is the same `None`.
  - kgs: a missing binary raises the same `RuntimeError`, but after the region is rendered rather than before.
  - dmu: the log line is "tesseract failed: …", no longer "… on a box label".
- **Scale direction.** `tsv_words` divides by pixels per point. kgs did the same; vgs multiplied by `72 / dpi`.

## Tests

- `tests/test_kgs_legend.py` (uses `parse_tsv` and `ocr_lines`)
- `tests/test_vgs_legend.py` (its OCR tests skip without tesseract)
- `tests/test_extract_pdf_dmu.py`

Run the suite with tesseract installed. With it missing, the OCR tests skip, and the refactor wouldn't be checked.

Done with tesseract 5.3.4 installed: the vgs and dmu OCR tests ran rather than skipped. The 12 dmu tests that need `DMU_TEST_PDF_DIR` (Michigan and Nevada sheets) did not run; those sheets aren't in the local S3 cache.

Compared with the previous code (HEAD) on the same input, on three cached sheets (MBMG 480, OGQ-40, OGQ-87):

- kgs `ocr_lines` and vgs `ocr_lines`, on two regions per sheet at 300 dpi: kgs's lines are identical; vgs's have the same text and boxes equal to 1e-9 points (the scale direction).
- csd `_ocr_label` and dmu `_tesseract` (both its reads), on 12 word-sized crops per sheet: the same result on all 36.

## Done when

- `grep -rn 'tesseract' rocktalk/descriptions --include=*.py | grep -v ocr.py` finds no `subprocess` calls or `shutil.which("tesseract")`. ✓
- `grep -rn 'DictReader(.*delimiter="\\t"' rocktalk/descriptions` finds only `ocr.py`. ✓
