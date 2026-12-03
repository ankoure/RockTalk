# Model runs (#236)

One row per `nlp/extract.py run` that wrote to the live database. Each run
prints its row (`results_row`), and `nlp/extract.py runs` lists them from
`model_run`. [`models.md`](models.md) explains the step and the write-back
rule.

- **texts**: distinct inputs the model read.
- **rows**: `map_unit_extraction` rows written.
- **kept / dropped**: values that passed the checks against the text, and
  those that didn't.
- **geo, age written**: `map_unit` answers the run set to its own value,
  not counting reverts to the rules.

Trial runs on a scratch database aren't listed.

| Run | Date | Version | Scope | Texts | Rows | Kept / dropped | Geo written | Age written | Units/min |
|---|---|---|---|---|---|---|---|---|---|
