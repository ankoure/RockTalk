# ArcInfo export (.e00) fixture (issue #88)

| file | source | contents |
|---|---|---|
| `of00-444_5a2.e00` | USGS Open-File Report 00-444 (public domain), uncompressed export as published | coverage `SF-EFHSPYS`: 10 arcs, 7 polygons with a PAT, NAD27 / UTM 10N (EPSG:26710) |

It is small enough for GDAL's AVCE00 PAL reader to finish instantly, so
`tests/test_ingest_e00.py` checks that `e00_polygons.read_pal` matches the
reader's output row for row.
