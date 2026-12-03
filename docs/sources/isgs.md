# Illinois State Geological Survey: 83 records (#23)

Publisher: Illinois State Geological Survey. Probed and run on 2026-11-19.
The resolver (`resolvers/isgs.py`, #72) reads the quad pages on
`resources.isgs.illinois.edu`; the files are on `chf.isgs.illinois.edu`.

## Summary

The triage brief assumed this source was PDF-only (archetype C). It is mixed:

| What the record has | Records | Units come from | Coverage |
|---|---|---|---|
| GeMS zip | 14 | `DescriptionOfMapUnits` (`gems_dmu`) | 209/209 codes matched, 97.6% described |
| GMDM zip (Access `.mdb`) | 27 | `Geo_Unit_Legend_Tb` (`lookup_table`, family `isgs_gmdm`) | 298/298 codes matched, 95.0% described |
| map PDF (+ report PDF) only | 40 | the sheet's legend (`pdf_text`, `pdf_ocr`) | 37 records, 429 units, 394 described |
| only in IDEALS | 2 | none | `blocked` with the reason |

- **Downloaded:** 81 of 83 records (97.6%). The other 2 have an explicit status.
- **Units:** every `map_unit` row has `description_source` and `source_locator`.

## GMDM packages

`<quad>-<code>.zip` holds `IGQ…`/`IPGM….mdb` in ISGS's Geologic Map Data
Model (2009), together with its documentation PDFs. Every one of the 27 has:

- `Geo_Unit_Py`: polygons. The unit code is `GUAbbrev`; `GULabel` repeats it.
- `Geo_Unit_Legend_Tb`: the map legend. It has `GUAbbrev`, `GUName`,
  `GUAge`, `GUMatDesc` (lithology), `GUInterp` (interpretation) and thickness.

The ingester converts the `.mdb` with the system `ogr2ogr` (PGeo driver). The
`isgs_gmdm` family reads the legend table. A unit's description is
`GUMatDesc; GUInterp`, the same two columns the sheets print.

Units with no description are water, strip-mined ground, "not a unit" and
stacked labels (`Qls/Ps`).

## PDF legends

ISGS sheets draw the legend as a column of boxes, each with the unit code
printed inside, and set the unit text beside the boxes.
`extract_pdf_dmu.py`'s box-legend pass anchors on those boxes. These
arrangements occur on the 37 sheets:

| Layout | Example sheets |
|---|---|
| material \| name over [box] \| interpretation, episode headings across | Collinsville, Highland, Bethalto, Chillicothe |
| materials \| [box] \| Name (code) + interpretation | Elburn |
| [box] **bold run-in name** prose | Grafton, Alton |
| [box] **name**, paragraph below | Maple Park |
| [box] name only; descriptions in a stratigraphic column, matched by name | Alexander, Massac, Pulaski, Brownfield, Joppa |

### Details that matter

- **Box drawing.** Patterned boxes are drawn as outlines only (Elsah `csd`,
  `c/h`). Bethalto `c` is two half-boxes with the label on the seam.
- **Elburn.** Only the box labels are text; the legend prose is an image.
  That region is OCR'd on its own (9 units, `pdf_ocr`).
- **StratagemAge font.** ISGS sets age symbols in StratagemAge. `&` is
  Pennsylvanian and `|` is Paleozoic (`unit_codes.STRATAGEM_AGE_FONT_MAP`), so
  `&cm` is read as `IPcm`.
- **Key columns.** Joppa's stratigraphic column has boxes lettered A–R. A
  column like that is a key, not a legend, and is ignored.

### Precision, checked by hand against the sheets

| Sheet | Codes and names | Descriptions | Ages |
|---|---|---|---|
| Collinsville-SG | 10/10 | 10/10 | 10/10 |
| Grafton-SG | 7/7 | 7/7 | 7/7 |
| Alexander-G | 22/22 | 12/12 (10 units have no paragraph to match) | none (ages are a side column) |

### Without a unit list (3 records)

| Record | Sheet | Why |
|---|---|---|
| 54251 | Metropolis-SG | The legend is colour swatches with names, and no codes on the map sheet. The text pass reads borehole sources (`IDOT`, `ISGS`) and stratigraphic-column letters as codes |
| 54255 | Geneva-SG | The legend boxes and the materials column are a raster image, so there are no vector boxes to anchor on. The interpretation column is text: main's text pass (#6) pairs about 11 codes with it, but it also takes the cross-section letters A', B' and C' as units, so it isn't written |
| 10340 | Equality-G | A scanned sheet with no text layer. It needs `ocrmypdf`, which was not installed for the run |

## Records NGMDB links to IDEALS or to dead pages

- **IDEALS** (`hdl.handle.net/2142/…`, `www.ideals.illinois.edu`) returns 403
  to non-browser user agents. We do not spoof a browser. Its OAI-PMH endpoint
  (`/oai-pmh`) answers our client, but lists metadata only, with no file
  links.
- **119100, 119101, 119102** (Dyer, Fisher, Russellville). The IDEALS record
  and the ISGS sheet are the same publication: title, authors, series
  (`STATEMAP Dyer-SG`, …) and award G21AC10861 all match. IDEALS' "2025" is
  the deposit date. Curated links (`curated_links/isgs.csv`) point to the
  ISGS pages, or to `russellville-sg.pdf`, which has no page.
- **119098, 119099** (Jackson Park, Lake Calumet; award G22AC00573). These
  are only in IDEALS, so they have a manual `blocked` status. They need
  IDEALS to allow our client, or a manual download.
- **97646** (1939 Steger and Dyer partial quadrangles). Its NGMDB link is 404.
  A curated link points to the live page that 97630 links too
  (`steger-dyer-sg39.*`, a GMDM package).

## Geometry for PDF-only records

There is none yet. The sheets are not GeoPDFs (no `/GPTS` or `/LGIDict`;
GDAL reports no CRS), and the NGMDB fact pages show no extent. These datasets
stay `skipped` for features, but their units are searchable.

## Re-running

From `rocktalk/`:

```
uv run python links/add_curated_links.py
uv run python links/resolve_links.py
uv run python ingest/download_worker.py --publisher 'Illinois State Geological Survey'
uv run python links/triage_status.py load-manual && uv run python links/triage_status.py rollup
uv run python ingest/ingest_features.py --publisher '%Illinois State Geological%'
uv run python descriptions/extract_pdf_dmu.py --pdf-only --publisher 'Illinois State Geological Survey'
```

Since main's newer text pass, a `--pdf-only` run also writes Metropolis-SG (54251) and
Geneva-SG (54255), whose text results are wrong (see above). Delete their
`pdf_text` rows afterwards, or run `--dataset-id` on the other datasets.

Other sessions share the pending queues. Always scope the download and ingest
workers with `--publisher` (or `--url-regex`), and `--shard` within that.
