# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Working geologists: consultants, survey staff and engineers who need to know
what the published geologic maps say about a site or project area, usually as
part of paid work. They know the vocabulary (map units, lithology, ages,
publishers, map scales) and expect it used correctly. They arrive with a place
in mind and leave with something they can cite or hand on.

## Product Purpose

RockTalk gathers the geologic maps catalogued in the USGS National Geologic Map
Database (NGMDB), and the USGS and state geological survey sites that host
their data, into one queryable corpus. It answers "what do the maps say about
this area?" for any bounding box, with each source reported in its own
vocabulary.

Success is a geologist getting, for their area, every map that covers it, the
units each one maps there and their descriptions, with the source of each
named, without visiting each survey's site in turn.

## Positioning

Four things together, which a synthesised map or a single survey's viewer
cannot truthfully claim:

- **Each source's own words.** Every map is reported in its own units and
  descriptions and cited to its source. Maps are not blended into one
  synthesised map.
- **Complete coverage, accounted for.** Every NGMDB record with GIS data ends
  with a download or a stated reason it has none, including state survey maps.
- **Search across descriptions.** Full-text search over unit descriptions from
  all maps at once, including descriptions read from PDFs, scans and Word
  documents.
- **Reports for an area.** Draw a box and get a downloadable report of every
  map and unit in it.

## Operating Context

- The site is https://rocktalk.andrewkoure.com; the API is under `/api` on the
  same origin, with open docs at `/api/docs`.
- Pages: Landing (`/`), Explore (`/explore`, the map), Reports (`/reports`),
  Report (`/reports/<id>`), Account (`/account`), Callback (`/callback`).
  `web/README.md` describes each.
- Explore is the core: pan and zoom the map, click a polygon for its unit and
  attributes, draw a box to list the maps in it, search unit descriptions, turn
  individual maps off to see one beneath another, and save a box as a report.
- Reports run as jobs: queued, running, done or failed, then a download.
- Sign-in is through the identity provider's hosted pages (email and a
  confirmation code). Nobody pastes an API key or token into the browser.
- Scripts and other programs use the API with a login token or an API key.

## Capabilities and Constraints

- Stack: a static build (Vite, React, TypeScript) with MapLibre GL drawing
  vector tiles from a PMTiles file; `web/` holds it.
- Lithology and age are harmonised per unit (GeMS GeoMaterial, ICS ages), but
  each source's own unit text stays the primary record.
- Each dataset carries use terms (public domain, attribution, restricted,
  unknown). Restricted descriptions and source attributes are only served
  behind the sign-in.
- Limits on the heavier features (large reports and exports) grow with
  sponsorship.
- Terminology to keep: map, unit, unit description, publisher, source, box,
  report, classification.
- Undecided: usage limits and API keys on the Account page (issue #189).

## Brand Commitments

- Name: RockTalk.
- **Source citation always shown.** Every result names the map and publisher
  it came from and respects that dataset's use terms. The maps belong to the
  USGS and the state surveys that published them.
- **Free and sponsor-funded.** Nothing is sold. No upsell language and no
  pricing; sponsorship is mentioned plainly, with a link to GitHub Sponsors.
- **The map is open without an account.** An account is asked for only where a
  feature needs one, with the reason stated, and the person returns to the same
  box or search at the same view.
- **Plain, factual voice.** Copy says what a thing does. No marketing claims.

## Evidence on Hand

- The live site and its public map tiles.
- `README.md`, `web/README.md`, and `docs/` (tile schema, data terms, report
  outputs, per-source notes).
- `rocktalk/units/unit_coverage.py` reports the acceptance metric: how many
  feature unit codes join to a unit row, and how many of those have a
  description.
- No testimonials, user counts, customer names or press exist. Future work
  must not invent them, nor state coverage figures that were not read from the
  database or a release.

## Product Principles

1. The source is the authority. RockTalk reports what a map says and who
   published it; it does not speak over the map.
2. Start from a place. The map and the box are the way in; everything else
   follows from an area the geologist cares about.
3. Account for gaps. Where a map, a unit description or a download is missing,
   say so and say why.
4. Ask for nothing before it is needed. No account, key or setting stands
   between a visitor and the map.
5. Write for a professional. Use the field's terms precisely and skip the
   explanation a geologist does not need.
