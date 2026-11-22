# Source use terms (#182)

RockTalk serves other publishers' polygons and unit descriptions, so it has
to know which sources allow that. USGS data is public domain. State surveys'
terms vary: many ask for credit, and some reserve their copyright or forbid
commercial reuse. This page says how each dataset's terms are recorded, what
they came to on 2026-11-22, and what still needs deciding.

RockTalk is free behind a login and funded by sponsors who cover its running
costs; nothing is sold (#181). That avoids the clauses aimed at commercial
use, but not copyright reservations: showing or exporting a reserved source
needs its publisher's permission, free or not.

## Classes

Every ingested dataset gets one class in `dataset_terms.terms_class`:

| Class | Meaning |
|---|---|
| `public_domain` | No conditions on use: a public-domain statement, a US federal work, CC0, or metadata saying there are no use constraints ("None") |
| `attribution` | Free to use, but the source must (or asks to) be credited |
| `restricted` | Copyright reserved; no reproduction, resale or commercial use without permission; a licence agreement; non-commercial only |
| `unknown` | Neither the dataset's metadata nor its publisher's website says |

RockTalk cites every source map anyway (title, authors, publisher and URL,
which `/report` and `/features/at` already return), so `public_domain` and
`attribution` need nothing more. The classes that matter are `restricted`
and `unknown`.

## Where the class comes from

Two sources, and the stricter one wins:

1. **The dataset's metadata files.** `source_terms.py extract` reads the
   FGDC metadata in each download: `idinfo/useconst`, `idinfo/accconst`,
   `distinfo/distliab` and `idinfo/datacred`, the ISO 19115 legal
   constraints (`resourceConstraints`), and the ArcGIS item-metadata
   equivalents (`dataIdInfo/resConst`, `idCredit`), in XML or FGDC's
   indented-text form. Each file read becomes a `metadata_terms` row, also
   when it states nothing. The files come from `archive_member` (kind
   `xml-fgdc`, plus `.shp.xml` and `*meta*.xml` members that weren't sniffed
   as FGDC). Up to five per download are read, the package's own metadata
   file first, stopping once two state terms.
2. **The publisher's website.** `rocktalk/publisher_terms.csv`, researched by
   hand: one row per `dataset.publisher` string, with the URL read, the date,
   a quote, and, for restricted publishers, the decision. `load-publishers`
   loads it into `publisher_terms`.

`classify` classifies each metadata file by its strongest statement, takes
the strictest file as the dataset's `metadata_class`, and then the stricter
of that and the publisher's class. A publisher's website terms cover
everything it distributes, so a "Use_Constraints: None" in one dataset's
metadata doesn't waive the publisher's copyright notice; the metadata can
only make a dataset stricter. `dataset_terms` keeps both classes, the
`basis` (`metadata`, `publisher`, `both` or `none`), the sentence that
decided it (`evidence`) and the metadata file it came from.

The classifier (`classify_terms`) is a list of regular expressions, in
`rocktalk/source_terms.py`:

- **restricted**: "all rights reserved", a copyright notice with a year or
  "by" ("Copyright ©2005 by the Louisiana Geological Survey"), "property of",
  "proprietary to", "may not ... be reproduced / redistributed / sold",
  "without (written) permission / consent", non-commercial, licence
  agreements, CC BY-NC / ND. USGS's "may contain copyrighted material ...
  Permission to reproduce copyrighted items must be secured from the
  copyright owner" does not match: it is about third-party items.
- **attribution**: cite / citation, acknowledge(ment), credit, "shall clearly
  indicate their source", "as the source / originator", CC BY.
- **public_domain**: "public domain", CC0, "no restrictions on the use /
  distribution", or a use-constraint sentence that is just "None" / "No
  constraints". "Access_Constraints: None" doesn't count: it is about
  getting the data, not using it.
- Everything else is scale and accuracy disclaimers, which say nothing about
  rights.

Ignored on purpose:

- **Template placeholders** ("REQUIRED: Restrictions and legal prerequisites
  for using the data set ...").
- **Third-party base layers** bundled in a package: Utah AGRC's state
  boundary ("Data released to the Receiving Agency (RA) remains the property
  of the originating data source ...") and ESRI Data & Maps ("... property of
  ESRI and its licensor(s)"). RockTalk serves only the geologic polygons and
  their units.
- **Website footers.** A site-wide "Copyright © 2026 ... All Rights
  Reserved" covers the website, not the maps. Only statements about the
  publisher's publications or data count.

Not read:

- Archives that aren't zips (7-zip, ArcGIS packages, tarballs) over 50 MB,
  and nested archives over that size. A batch-runner pass with
  `--max-download-mb` raised reads them without egress cost.
- Metadata stored inside file geodatabases (`GDB_Items`) rather than as
  files. Datasets with no metadata file fall back to their publisher's class.

## Results (2026-11-22)

All 1,518 ingested datasets have a class. Polygons are `dataset.feature_count`.

| Class | Datasets | Polygons | Share of polygons |
|---|---:|---:|---:|
| `public_domain` | 223 | 678,937 | 24.0% |
| `attribution` | 294 | 904,197 | 31.9% |
| `restricted` | 364 | 310,300 | 11.0% |
| `unknown` | 637 | 939,779 | 33.2% |
| Total | 1,518 | 2,833,213 | |

`source_terms.py report` prints the same table per publisher.

**Where the classes came from.** 1,174 datasets have at least one metadata
file; `extract` read 3,679 files out of 1,730 downloads. 2,146 files state
some terms text (FGDC 1,780, ArcGIS 364, ISO 19115 2), but most of it is
scale and accuracy disclaimers: the metadata of only 640 datasets says
anything about rights. The deciding source (`basis`) was the metadata for
567 datasets, the publisher's website for 281, both for 33, and neither for
the 637 unknowns. 74 files in 42 downloads weren't read: archives that
aren't zips, and nested archives, over 50 MB.

**Restricted, 364 datasets.** From the publisher's website: California GS,
GSA, ISGS, Kansas GS, MNDNR Waters, NMBGMR (both names), UT BEG and Vermont.
From the datasets' own metadata, for publishers whose websites say nothing:
Indiana DNR (90 aquifer maps), Louisiana GS (82 quadrangles), IGWS (7),
Geological Survey of Alabama (4) and one AZGS map (Blythe). Every restricted
evidence sentence was read by hand; all are real copyright notices or
permission requirements.

**Unknown, 637 datasets (33% of polygons).** Concentrated in eight
publishers whose websites have no terms page and whose metadata only
carries disclaimers, or who ship no metadata file:

| Publisher | Datasets | Polygons | No metadata file |
|---|---:|---:|---:|
| Arizona Geological Survey | 160 | 207,316 | 130 |
| Utah Geological Survey | 119 | 240,047 | 1 |
| Minnesota Geological Survey | 81 | 326,863 | 41 |
| Oklahoma Geological Survey | 67 | 14,598 | 46 |
| Montana Bureau of Mines and Geology | 53 | 62,911 | 17 |
| Colorado Geological Survey | 46 | 33,020 | 2 |
| UNL Conservation and Survey Division | 35 | 14,813 | |
| South Dakota Geological Survey | 31 | 23,804 | 31 |
| 9 others | 45 | 16,407 | 4 |

272 of the unknowns have no metadata file, mostly file geodatabases. Their
embedded metadata (`GDB_Items.Documentation`) can be read with Range
requests from the four system tables alone (a few kB per package), but a
sample of six (AZGS ×2, OGS, MGS, SDGS, MBMG) carried credits and no rights
statement, so no reader was added.

Same-publisher datasets differ: most AZGS, UGS and MGS datasets are unknown,
while some say "Use_Constraints: None" (public domain) and some ask for
credit. The publisher's answer would settle all of them at once.

## Decisions (2026-11-22)

Each publisher with restricted datasets has a decision in
`rocktalk/publisher_terms.csv` (`decision`, with the reasoning in
`decision_note`), made for the free, sponsor-funded model. The owner is
contacting the publishers; email drafts and contacts are in
`docs/permission_requests.md`.

| Publisher | Datasets | Polygons | Basis | Decision |
|---|---:|---:|---|---|
| California Geological Survey | 8 | 171,620 | website + 2025 metadata | ask_permission (includes the statewide map) |
| Indiana DNR, Division of Water | 90 | 2,504 | metadata | ask_permission |
| Louisiana Geological Survey | 82 | 6,663 | metadata | ask_permission |
| NM Bureau of Geology (both names) | 58 | 64,366 | website | ask_permission |
| Vermont Geological Survey | 47 | 17,543 | website | permitted: only selling the data unchanged is banned; CC BY-SA records keep that licence in exports |
| Illinois State Geological Survey | 41 | 11,592 | website + metadata | ask_permission |
| UT Bureau of Economic Geology | 7 | 14,220 | website | ask_permission |
| Kansas Geological Survey | 13 | 1,404 | website | ask_permission, to confirm its noncommercial allowance covers GIS data |
| Indiana Geological and Water Survey | 7 | 4,166 | metadata | ask_permission |
| Geological Society of America | 5 | 4,505 | website | ask_permission; drop if it wants a fee |
| Geological Survey of Alabama | 4 | 547 | metadata | ask_permission |
| MN DNR, Division of Waters | 1 | 10,442 | website | ask_permission (derivative works are allowed, whole-dataset display isn't) |
| Arizona Geological Survey | 1 | 728 | metadata | ask_permission, with the unknowns below |

For the unknowns, one email per publisher asking for their data terms would
settle 592 datasets: AZGS, UGS, MGS, OGS, MBMG, Colorado GS, UNL CSD and
SDGS. Until they answer, `unknown` means no permission has been given.

**Exports** (#187) redistribute the data, which matters more than showing it
on a map. Until a publisher answers, exports should include only
`public_domain` and `attribution` datasets, plus restricted ones whose
publisher's decision is `permitted`.

When a publisher answers, set its `decision` to `permitted` or `drop`
(`exclude_paid` is left over from the paid-plan model), then run
`load-publishers && classify`. `report`'s acceptance line counts restricted
publishers with no decision; on 2026-11-22 there were none.

## Re-running

```sh
uv run python rocktalk/source_terms.py extract [--publisher P | --dataset-id ID]
uv run python rocktalk/source_terms.py load-publishers   # after editing the CSV
uv run python rocktalk/source_terms.py classify
uv run python rocktalk/source_terms.py report [--csv out.csv]
uv run python rocktalk/source_terms.py show some_metadata.xml   # test the parser
```

`extract` skips downloads it has already read (rows with no `read_error`);
`--refresh` re-reads them. `classify` rewrites `dataset_terms` for every
ingested dataset and is cheap, so run it after every `extract` or CSV
change.
