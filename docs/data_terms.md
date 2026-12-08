# Source use terms (#182, #233)

RockTalk serves other publishers' polygons and unit descriptions, so it has
to know which sources allow that. USGS data is public domain. State surveys'
terms vary: many ask for credit, and some reserve their copyright or forbid
commercial reuse. This page says how each dataset's terms are recorded, what
they came to on 2026-11-22, and what still needs deciding. The last
section covers the hand-labelled training dataset and models built from the
descriptions (#232, #233).

RockTalk is free behind a login and funded by sponsors who cover its running
costs; nothing is sold (#181). That avoids the clauses aimed at commercial
use, but not copyright reservations: showing or exporting a reserved source
needs its publisher's permission, free or not.

## Classes

Every dataset RockTalk serves gets one class in `dataset_terms.terms_class`:
the ingested ones, and the skipped or failed ones that still hold map units
(read from a PDF's DMU, for example).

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
2. **The publisher's website.** `rocktalk/publish/publisher_terms.csv`, researched by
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
`rocktalk/publish/source_terms.py`:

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

**Update, 2026-12-03 (#233).** `extract` and `classify` covered only
`status = 'ingested'`, so 241 skipped or failed datasets that hold map
units had no class. Most are PDF-only maps whose units came from the DMU
readers. That left 4,015 described units unclassified. Both now cover
every dataset with map units: 1,759 datasets, of which 233 are
`public_domain`, 296 `attribution`, 457 `restricted` and 773 `unknown`.
The per-publisher dataset counts below are from 2026-11-22; `report` gives
current ones (California GS, for example, now has 29 restricted datasets,
21 of them PDF-only).

Nine publishers of those PDF-only datasets have no row in
`publisher_terms.csv`, so their 51 datasets (906 described units) are
`unknown`: Nevada BMG (16 datasets), North Dakota GS (14), Arkansas GS (11),
Iowa GS (4), Alabama GS (2), and one each for Michigan GLMD, Massachusetts,
Ohio and South Carolina GS. Researching their websites, as #182 did for the
others, would settle them.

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
`rocktalk/publish/publisher_terms.csv` (`decision`, with the reasoning in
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
uv run python rocktalk/publish/source_terms.py extract [--publisher P | --dataset-id ID]
uv run python rocktalk/publish/source_terms.py load-publishers   # after editing the CSV
uv run python rocktalk/publish/source_terms.py classify
uv run python rocktalk/publish/source_terms.py report [--csv out.csv]
uv run python rocktalk/publish/source_terms.py show some_metadata.xml   # test the parser
```

`extract` skips downloads it has already read (rows with no `read_error`);
`--refresh` re-reads them. `classify` rewrites `dataset_terms` for every
served dataset (ingested, or holding map units) and is cheap, so run it
after every `extract` or CSV change, and after new datasets are ingested.
`report`'s acceptance lines count served datasets and described units
without a class; both should be 0.

## Datasets and models (#233)

Decided 2026-12-03, for the hand-labelled training dataset (#232). The
labels are RockTalk's, but the text belongs to its publishers, under the
terms above. A dataset that holds the text redistributes it. A model
trained on it derives from it, and published weights can reproduce
passages the model memorised. `rocktalk/nlp/terms.py` holds the rule, so the
corpus (#234), the Label Studio tasks (`ls_tasks.py`, #244) and the packaged
dataset (#243) all filter the same way.

### What each release carries

| Release | Where | Text |
|---|---|---|
| `private` (the default) | S3 (`nlp/`), a private Hugging Face repo, the self-hosted Label Studio | Every class: the same text RockTalk already stores and shows behind its login |
| `public` | A public Hugging Face repo, optionally with a Zenodo DOI | `public_domain` and `attribution` datasets, unless their publisher refused; and any dataset whose publisher agreed (`dataset_use = 'permitted'`) |

- A unit with no `dataset_terms` row is never public: the rule fails
  closed.
- A text that several units share is public if any of its copies is, and
  is credited to those copies' sources. `ls_tasks.py` marks each task
  `public` and shows a public copy first; `--release public` keeps only
  public copies.
- Every public row carries its source's citation (title, authors,
  publisher, URL), its `terms_class` and its licence. Attribution rows need
  the credit; the others get it anyway, since RockTalk cites every map.
- `restricted` and `unknown` text stays private until its publisher agrees
  to dataset use. If a public release is the aim, label those texts last
  (#245).

Described units on 2026-12-03 (`source_terms.py report`). Texts are
distinct prose descriptions, grouped as `ls_tasks.py` groups them:
lowercased, with whitespace collapsed and the OGDC-8 attribute templates
left out.

| Class | Described units | Distinct texts | Public texts |
|---|---:|---:|---:|
| `public_domain` | 12,005 | 6,918 | 6,918 |
| `attribution` | 10,078 | 8,982 | 8,982 |
| `restricted` | 9,144 | 6,746 | 355 (Vermont) |
| `unknown` | 24,886 | 20,416 | 0 |

A public release can carry 16,155 distinct texts (19,444 units). The
column sums to more because a few texts occur in two classes.

### Recording a publisher's answer

`publisher_terms.dataset_use` (migration 032; the CSV's `dataset_use`
column):

| Value | Meaning |
|---|---|
| empty | Not asked, or no answer yet |
| `permitted` | The publisher agreed, or its published terms allow it |
| `refused` | The publisher said no. Its text stays private, even if its class is `public_domain` or `attribution` |

`decision_note` says why. `decision` stays about RockTalk's map and
exports, so a publisher can allow one and not the other. Both letter drafts
in `docs/permission_requests.md` ask about the dataset too. After editing
the CSV, run `source_terms.py load-publishers`. Nothing else needs
re-running: the rule reads `publisher_terms` whenever a corpus or dataset
is built.

Vermont is `permitted`. Its open geodata policy allows free, value-added
reproduction, the same grounds as its `decision` for the map. Rows from
records licensed CC BY-SA 4.0 keep that licence, labels included.

### The labels' licence

The annotations are licensed CC BY 4.0 (`nlp.terms.LABEL_LICENSE`). That
covers the spans, the per-span choices, the relations and the records
derived from them. The text in each row keeps its source's terms, recorded
per row (`terms_class`, `license`, `attribution`; #243).

- CC BY asks for a credit, which attribution rows need anyway, and it
  credits everyone who labelled.
- Material under CC BY can go into CC BY-SA work, so Vermont's BY-SA rows
  can carry their labels under BY-SA.

### Models (#239)

- Weights may be published only for a model trained on public rows alone.
  Its card lists every source in its training data, with licence and
  citation (from #243's per-row fields).
- Models trained on the private dataset stay private, in
  `s3://$BUCKET/nlp/models/`. They run only inside RockTalk:
  pre-annotations in Label Studio (#245), and records for units not
  labelled yet (#236).
- Scores from either kind can be published, in the dataset card and
  `docs/nlp/results.md`. A score reproduces no text.

### Model output served in RockTalk (#236)

This follows the split the rules-derived fields use today
(`tile_schema.py`):

- **Values** a model reads from a description are facts about the unit:
  ages in Ma, thickness in metres, a GeoMaterial term, a deposition
  environment. They are served for every class, like the harmonised values.
- **Quoted spans**, the words a value was read from, follow the description
  they come from. They appear wherever the description appears. They stay
  out of the tiles and exports wherever `api.catalog.exportable_ids`
  withholds the description.

### If an LLM ever writes pre-annotations

#245 doesn't use one by default. If Claude's suggestions are used,
Anthropic's terms apply (read 2026-11-24):

- The **Consumer Terms** (effective 2025-10-08) cover Pro and Max, and
  `claude -p` run under them. They forbid using the services "To develop
  any products or services that compete with our Services, including to
  develop or train any artificial intelligence or machine learning
  algorithms or models".
- The **Commercial Terms** (effective 2025-06-17, the API) forbid building
  "a competing product or service, including to train competing AI
  models".

So use the API, not a subscription. Ask Anthropic for confirmation before
publishing a dataset that Claude's suggestions shaped. #243 records which
pre-annotator each value's suggestion came from (`from_suggestion`), so
those rows can be left out of a public release if needed.

This isn't legal advice.

## Place names (places.json)

The names the map's "Go to a place" field matches (`build_places.py`,
`docs/tile_schema.md`) are not geologic data, and come from two federal
sources, both public domain:

- **U.S. Census Bureau, Gazetteer Files (2024)**: incorporated places,
  census-designated places and counties, each with a name, a land area and an
  internal point.
- **U.S. Geological Survey, The National Map, Map Indices**: the 7.5-minute
  quadrangle cells, each with its name and primary state.

Both are named in the file's `sources`.
