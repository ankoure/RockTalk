---
name: RockTalk
description: Geologic maps from the USGS NGMDB and the state surveys on one map, each reported in its own words.
colors:
  iron-oxide: "#e67700"
  iron-oxide-deep: "#a34f00"
  ink: "#1d232a"
  link-blue: "#0b5cad"
  paper: "#ffffff"
  reading-grey: "#fafafa"
  hairline: "#dddddd"
  secondary-text: "#555555"
  control-border: "#bbbbbb"
  notice-wash: "#fff4e5"
  notice-border: "#f3c58a"
  selected-wash: "#fff1e0"
  chip-wash: "#eeeeff"
  trusted-green: "#257a37"
  machine-red: "#c92a2a"
  running-blue: "#1c5bb8"
  map-outline-slate: "#4a5a6b"
  map-report-blue: "#0066cc"
  map-peek-blue: "#1c7ed6"
  map-plain: "#7d97b5"
  map-no-data: "#c4c9cf"
typography:
  display:
    fontFamily: "system-ui, sans-serif"
    fontSize: "32px"
    fontWeight: 700
  headline:
    fontFamily: "system-ui, sans-serif"
    fontSize: "22px"
    fontWeight: 700
  title:
    fontFamily: "system-ui, sans-serif"
    fontSize: "14px"
    fontWeight: 700
  lede:
    fontFamily: "system-ui, sans-serif"
    fontSize: "17px"
    fontWeight: 400
    lineHeight: 1.5
  body:
    fontFamily: "system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 400
  label:
    fontFamily: "system-ui, sans-serif"
    fontSize: "11px"
    fontWeight: 600
  mono:
    fontFamily: "ui-monospace, monospace"
    fontSize: "12px"
    fontWeight: 400
rounded:
  xs: "3px"
  sm: "4px"
  md: "6px"
  pill: "10px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
components:
  button-primary:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.paper}"
    rounded: "{rounded.md}"
    padding: "10px 16px"
  button-primary-compact:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.paper}"
    rounded: "{rounded.sm}"
    padding: "6px 12px"
  button-secondary:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "6px 10px"
  record-card:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    padding: "8px"
  notice:
    backgroundColor: "{colors.notice-wash}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    padding: "8px 10px"
  chip:
    backgroundColor: "{colors.chip-wash}"
    textColor: "{colors.ink}"
    rounded: "{rounded.pill}"
    padding: "1px 6px"
  badge-trusted:
    backgroundColor: "{colors.trusted-green}"
    textColor: "{colors.paper}"
    rounded: "{rounded.pill}"
    padding: "1px 6px"
  badge-derived:
    backgroundColor: "{colors.iron-oxide}"
    textColor: "{colors.ink}"
    rounded: "{rounded.pill}"
    padding: "1px 6px"
  badge-machine:
    backgroundColor: "{colors.machine-red}"
    textColor: "{colors.paper}"
    rounded: "{rounded.pill}"
    padding: "1px 6px"
  topbar:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    height: "44px"
    padding: "0 12px"
---

# Design System: RockTalk

## Overview

**Creative North Star: "The Reading Room"**

RockTalk looks like a survey library's map room. The published maps are the
documents; the interface is the room they are read in. Surfaces are white and
near-white, divided by hairlines, and nothing in the furniture competes with a
sheet laid out on the table. All the saturated colour on screen belongs to the
geology.

The mood is quiet and scholarly. Quiet, because the chrome is neutral and one
accent does all the pointing. Scholarly, because source names, citations and
provenance badges are set as content in their own right: every record says
which map it came from and how far its text can be trusted, in the same place
each time.

Results are catalogue cards. A map, a unit or a saved report is a small
bordered record with a fixed order: title, source, then facts. That regularity
is what lets a geologist scan a list of twenty maps and compare them.

**Key Characteristics:**
- Neutral room, coloured documents: the map and its legend carry the colour.
- One accent, Iron Oxide, meaning "this is what you selected or matched".
- Catalogue-card records: bordered, white, title then source then facts.
- Provenance is visible: source citations and trust badges sit on the record.
- System fonts and plain controls; no display typeface, no illustration.

## Colors

A neutral paper-and-ink interface with a single rust-orange accent and a small
set of status colours; the geology palettes live on the map and are data, not
decoration.

### Primary
- **Iron Oxide** (#e67700): the one accent. It marks the current page in the
  nav (a 2px underline), the border of a hovered or active record, search hits
  on the map (fill at 60% opacity), and the "derived" provenance badge. The box drawn on the map is not an accent: it is
  a dashed Ink line over white.
- **Iron Oxide Deep** (#a34f00): the outline of a search hit on the map.

### Secondary
- **Ink** (#1d232a): body text and the primary button. The primary action is
  ink, not orange.
- **Link Blue** (#0b5cad): text links and link-styled buttons.

### Tertiary
- **Trusted Green** (#257a37): the "trusted" provenance badge and a finished
  report's status.
- **Machine Red** (#c92a2a): the "machine" provenance badge, a failed report,
  and inline errors.
- **Running Blue** (#1c5bb8): a report in progress.

### Neutral
- **Paper** (#ffffff): the top bar, records, buttons, map controls.
- **Reading Grey** (#fafafa): the results panel beside the map, and empty
  states.
- **Hairline** (#dddddd): every 1px divider and record border.
- **Control Border** (#bbbbbb): the outline of secondary buttons.
- **Secondary Text** (#555555): metadata lines, table keys, counts, citations,
  the account email, footers. Nothing lighter carries text that must be read.
- **Notice Wash** (#fff4e5) with **Notice Border** (#f3c58a): messages and
  warnings.
- **Selected Wash** (#fff1e0): the hovered or active row in a unit table.
- **Chip Wash** (#eeeeff): the pale lilac behind a chip, and behind each part
  of what the panel was asked for.

### On the map
- **Outline Slate** (#4a5a6b): each map's outline and its 6% fill.
- **Report Blue** (#0066cc): the outline of maps in the drawn box's report.
- **Peek Blue** (#1c7ed6): a map previewed from the Maps list, at 35% fill.
- **Plain** (#7d97b5): polygons when no colour scheme is chosen.
- **No Data** (#c4c9cf): units not yet harmonised, drawn fainter (30%).
- **Lithology and age palettes** are defined in `web/src/explore/style.ts`.
  Age uses the ICS chart colours; lithology has one colour per GeMS
  GeoMaterial group. Treat both as reference data: do not adjust them for
  taste, and do not reuse them in the chrome.

### Named Rules
**The Coloured Documents Rule.** Saturated colour belongs to the geology. The
room around it stays paper, grey and ink.

**The One Marker Rule.** Iron Oxide always means selected, matched or current.
It is never a background for large areas and never the primary button.

## Typography

**Display Font:** the system UI font (`system-ui, sans-serif`)
**Body Font:** the same
**Label/Mono Font:** `ui-monospace, monospace` for unit codes and attribute
keys

**Character:** One family, the reader's own system font, in two weights. It
reads as a tool supplied by an institution, and it loads nothing.

### Hierarchy
- **Display** (700, 32px): the landing page's name, and nothing else.
- **Headline** (700, 22px): a page's title (Reports, Account, a report).
- **Title** (700, 14px): the heading of a record: a map's or unit's name.
- **Lede** (400, 17px, line-height 1.5): the landing page's one paragraph, in
  a 560px column.
- **Body** (400, 13px): the results panel and report results. Popups and unit
  tables step down to 12px; pages outside the map use the browser's default
  size in a 640px column.
- **Label** (11px; 600 on status pills and headings, 400 on chips and
  badges): status pills, chips, badges and the legend. Metadata
  lines are 12px in Secondary Text.
- **Mono** (ui-monospace, on a #f1f1f1 chip with 3px corners): unit codes and
  attribute keys.

The 11 to 13px sizes are recorded as they are today. They are not a standard
that new screens must match.

### Named Rules
**The Two Weights Rule.** Regular for content, bold (600 to 700) for a
record's title and a status. No italics except a borrowed description, which
is italic to show it came from a neighbouring map.

## Layout

The app is a fixed shell: a 44px top bar, then one main area that fills the
rest of the viewport (`100dvh`).

- **Explore** is a two-column grid: the map takes the remaining width and the
  results panel is `min(420px, 45vw)` on the right, scrolling on its own. The
  toolbar sits over the map's top-left corner, the legend over its bottom-left,
  and the basemap, locate, zoom and Maps controls at top right. A scale bar
  (miles and feet) sits at the bottom right.
- **Pages** (Reports, Account, a report) are a single centred column: 640px,
  or 760px for the wider report pages, with 24px top and 16px side padding.
  The landing page is a 560px column starting 12vh down.
- **Rhythm** is tight and even: 8px inside records and between them, 12px in
  the panel and top bar, 16 to 24px around pages. Gaps come from `gap` on flex
  and grid rows.
- **Report lists** use a subgrid so status, date and action line up down the
  page.
- **At 700px and below** the panel moves under the map behind a full-width
  toggle, the toolbar becomes a static strip above the map with its filters
  folded behind "Options", and report rows wrap. The panel takes 42dvh where
  the map keeps its floor (28dvh, between 120 and 200px) and gives way, down
  to 96px, where it wouldn't. "Options" folds itself when results arrive. On
  touch, a map 300px tall or less drops the zoom buttons: two fingers zoom.
- **The toolbar and the Maps list measure the map, not the window** (container
  queries on the map's column). Where the map is 520px wide or less, as beside
  the panel in a window under about 940px, the toolbar becomes the same strip
  above the map. The Maps list is as tall as the map allows; on a map 520px
  tall or less, the open list lies over the controls above it.
- **What the map can't show is said on the map**, not only in the panel,
  which starts closed on phones: a notice over the map's lower edge when the tiles
  fail, and the pill hint while they load. The panel's toggle reads "About
  this map" until there are results, and the panel folds away when a popup
  opens on a phone, except for a popup of a line or two (bare map, one map's
  outline), which fits above the panel and would otherwise hide the results
  after a stray tap.
- **The panel folds away at every width.** On a phone its toggle is a bar
  under the map with its words and an arrow; beside the map it is an 18px
  strip (40px on touch) between map and panel with the arrow alone, its words
  kept for screen readers and a tooltip.
- **The legend opens by the map's own size**, not the window's: open from
  560 by 440px, closed below, and it stays as it was left once opened or
  closed by hand. It is never taller than the map leaves under the toolbar.
- **On touch screens** (`pointer: coarse`) controls grow to a 40px minimum
  height and fields to 16px text. Two exceptions: the remove button in a
  scope pill is 32px, so the pill stays one line, and a link inside a sentence
  keeps the sentence's height.
  That exception holds in the panel, the map's card and a popup alike. A
  link or a summary on a line of its own (a card's "Zoom to map" and source,
  "Copy link", "Read full description", "Copy with citation", "N more", a
  popup's sections, the Legend and Maps headings) is 40px high, and a
  checkbox's label is too, as is the one action on a note's line ("Use it as
  the box", "Reload the page"). A link that must stay in its line keeps the
  line's height and reaches 40px by a target that extends past it, placed so
  it lies over no other target: a picked row's "Zoom to" and "N maps" reach
  to their row's edges, and a picked card's "Zoom to" into the card's padding.
  "Copy citation" stays after the citation and its line grows to 40px. A
  search card's title is not padded: the whole card is its target.

## Elevation & Depth

The system is flat. Depth is carried by hairline borders and by the step from
Paper to Reading Grey. Shadows exist today only on the controls that float
over the map, where they separate a white control from a pale basemap. This is
a description of the current state, not a rule.

### Shadow Vocabulary
- **Map control** (`box-shadow: 0 1px 3px rgba(0,0,0,.2)`): the toolbar and
  the legend.
- **Map control ring** (`box-shadow: 0 0 0 2px rgba(0,0,0,.1)`): the Maps
  control, matching MapLibre's own controls beside it.

## Shapes

Corners are small and squared-off: 4px on records, notices and compact
buttons, 6px on the landing page's buttons and the floating map controls, 3px
on code chips. Pills (10px) are reserved for small status marks: chips, badges
and report statuses. The draw hint over the map is the one fully rounded
element (16px). Borders are always 1px; the two exceptions are meaningful
ones, a 2px Iron Oxide underline for the current nav item and a 3px Iron Oxide
left edge on a matched unit in a popup. The sign-in prompt is a plain
Hairline box: its Ink button is its emphasis.

## Components

Catalogue-card precise: each result is a small bordered record with its
contents in a fixed order.

### Buttons
- **Shape:** gently squared (6px on the landing page, 4px where compact).
- **Primary:** Ink background, Paper text, 1px Ink border; 10px 16px on the
  landing page, 6px 12px inside panels and action rows.
- **Secondary:** Paper background, 1px Control Border; the border turns Ink on
  hover.
- **Link button:** no box, Link Blue, underlined; used for "show all" and
  "hide all" style actions inside controls.
- **Disabled:** 60% opacity with a progress cursor, because buttons are
  disabled while a request is under way.
- **Mode that's on:** while drawing, the Draw box button reads "Cancel" as a
  secondary button with an Iron Oxide border.

### Chips, badges and statuses
- **Chip:** Chip Wash pill, 11px, for a short fact the map states about
  itself or a unit: classification, scale, date, age, lithology. Counts and
  sentences ("12 polygons on 3 maps") are plain metadata text, not chips.
- **Provenance badge:** a pill with 11px text. Trusted Green for a
  description from the source, Iron Oxide for one derived from it, Machine Red
  for machine-read text. Text is white on green and red, and Ink on Iron
  Oxide, where white would be 3:1.
- **Report status:** a tinted pill with a 6px dot in the same colour as its
  text: grey queued, blue running (the dot pulses, and stops under reduced
  motion), green done, red failed.

### Records (cards)
- **Corner Style:** 4px.
- **Background:** Paper, on the Reading Grey panel.
- **Border:** 1px Hairline; it turns Iron Oxide on hover, focus or when
  active. A record of grouped units takes a warm border (#e9c48f) and wash
  (#fffaf2).
- **Shadow Strategy:** none.
- **Internal Padding:** 8px, with 8px between records.
- **Order:** a 14px bold title, a 12px metadata line naming the source, then a
  table of units with right-aligned counts.

### Inputs / Fields
- **Style:** search field and selects share one look: Paper, 1px Control
  Border, 4px corners, inherited type; the border turns Ink on hover. A
  select has a visible label before it ("Classification", "Colour by").
- **Focus:** one ring for every control, shown for the keyboard only: 2px
  Link Blue, 2px clear of the control's edge. On the map it sits inside the
  edge, with a crosshair at the centre.

### Navigation
- **Top bar:** 44px, Paper, a Hairline beneath. The name in bold at the left,
  then text links in #444 with no underline. The current page is darker with a
  2px Iron Oxide underline. Account controls sit at the right in 13px.
- **Phones:** the email and Sign out leave the bar, and "Create a free
  account" hides so Sign in fits.

### Notice
A Notice Wash box with a Notice Border and 4px corners. It carries messages
from sign-in, warnings and "nothing found here" explanations.

### Toolbar
The one card over the map's top-left corner (340px), read top to bottom in the
order the work is done. First the place: a "Go to a place" field with a "Go"
button, which needs no account. Its matches open in a bordered list under the
row, one line each: the name and state at left, the kind (Town, County, State,
Quadrangle, Map, Coordinates) in 12px Secondary Text at right, hairlines
between, and an Iron Oxide wash and outline on the row Enter will go to. The
place gone to stays marked on the map until "Clear all", an emptied field or the
next place: an Ink dot ringed in white for a point, a town or a county, and a
thin solid Ink outline for a quadrangle, a state or a map (solid, so it is not
taken for the dashed box). Then
the box: "Draw box" as the only Ink primary,
"Use view as box" beside it, "Clear all" as a link at the row's end. Below a
Hairline, how the map looks: "Colour by", and at that row's end a Chip Wash
pill with a remove button, "surficial maps only", whenever a classification is
on: the filter is set at the head of the panel but hides polygons here, so the
map says so with the panel folded too. The card holds what acts on the map;
the words are asked at the head of the panel (next section). While the panel
is folded the card keeps the search row alone, and searching from it reopens
the panel with the cursor in the field there. A narrow map beside
the panel gets the same strip without "Options", which would hide only
"Colour by". On phones the card becomes a
strip above the map and keeps all of the asking: search first, then the
example line, "Classification", "Hide OCR/LLM text in search results" and "Colour by" behind
"Options", and the second button reads "Use view" so the row fits a 360px
screen.

### Asking, at the head of the panel
Where the panel is beside the map and open, its head is the question and what
follows is the answer. The head is at most three rows on Reading Grey, closed
by a Hairline, and stays put while the answer scrolls: the search field with
its "Search" button; then where the words are asked, "in this box (1,240 km²)"
as a Chip Wash pill with a remove button or the plain words "on every map",
with "Copy link" at the right (before anything is asked this row is the 12px
line of example syntax); then "Classification" and "Hide OCR/LLM text in search results". The
fields themselves say what was asked, so no sentence repeats them. The count
line under the head names the words that were answered, which keeps the answer
labelled while the field is being edited.

A filter's label says what it acts on: the OCR/LLM one names search results,
because a box's report and a popup show every description with its source.
Changing either filter asks the answered words again, not whatever is being
typed. Searching with an empty field and no box says what to do and takes the
last answer away with its highlights.

### Scope line
On a phone, where the asking is above the map and the panel below it, one line
at the top of the results panel says what was asked: "Units matching
“loess” in this box", "Maps in this box · surficial maps only". Each part is a
Chip Wash pill with a small remove button, and "Copy link" sits at the right.
Every record of a map (a report card, a search result, a popup section)
carries its citation at the metadata size but in Ink, with "Copy citation":
it is the record's one source line, so the scale and year are not repeated in
chips or in the metadata line beside it (the classification, the layer and the
source link stay). A box's report has a compact secondary button, "Copy all N
citations", above its cards. Everything that changes the results has a part, "no OCR/LLM text" included,
and the address carries the same parts. A Hairline separates it from the
results. Nothing in a result is explained only by a tooltip: a units table has
its column headings, a dagger has its key under the table, and "4 maps" opens
to the maps' titles. A result whose map is turned off under Maps says so in a line of Ink
metadata with a "Turn it on" link.

### A place as the box
Going to a place only moves the view. Where the place has an extent (a
quadrangle, a map, a state), a line under the place field names it and offers
"Use it as the box", in the 12px help style with a text link. Using it runs
what a drawn box would; the place's outline then gives way to the box's line,
and the offer returns if the box is removed: removing the box, or the words,
takes away only that, and the filters and the place stay as they were set
("Clear all" is the one control that clears everything). Towns, counties and coordinates
have no extent and get no line. A place too large to list says so on
the same line, with both areas, and its link reads "Use it anyway".

### The box's size
A box always says how large it is: the draw hint shows its area while it is
dragged, and the scope line reads "this box (1,240 km²)". The largest box the
page lists comes from `/api/release`. A box over it is refused on the page,
with both areas in the message, before anyone is asked to sign in for it.
"Draw box" and "Use view as box" are disabled until the map has loaded.
While the view itself is over the limit and no box is set, a 12px help line
under the two buttons says so and says to zoom in; the narrow toolbar strip
leaves it out, and the click's message covers it there. A limit is said before
the action that would hit it, wherever the page already knows it.

The limit has one wording wherever it is said (the draw hint, the view line,
a place's line, the refusal): "too large to list here (over 250,000 km²)". It
is a limit on listing a box's maps, so it is not said while search words are
typed, when the box would only narrow a search. The refusal always has a way
on: signed in, "Save as a report" opens under it; signed out, a sign-in prompt
says a report takes a box of any size and comes back to the same box.

### Picking and zooming
One rule in every list: picking a record (a report row, a search result)
highlights it and leaves the map where it is. The picked record alone carries
a "Zoom to" text link, which goes to its polygons; each map's card has "Zoom
to map" beside its source link. A map's title is plain text. No list needs a
sentence of instructions for this.
A picked report row is told from a hovered one by an Iron Oxide line round
it and by its code in 600 weight. A picked search card is told from a hovered
or focused one, which share a 1px Iron Oxide border, by the picked row's wash
and a line twice as heavy. A click that
ends a drag across a record's text selects the words and picks nothing.

### The head of a box's report
Results come first. Above them the save form is one closed line, "Save as a
report", that opens to its button and options (it starts open only where it
is the way on from a box too large to list). Then one row: the count in 600
weight ("4 maps, 1,208 polygons in this box") with the compact "Copy all N
citations" button at its right, and the first map.

### Report rows that open
In a box's report, a unit's row has a button in a first column of its own: a
small arrow and the word "Read", which becomes "Hide" while the row is open.
The column is headed "Description", so head and cell together say what a
search card's "Read description" says. It opens a row beneath, on Reading Grey, with the map's own description
in the popup's description style (13px at 1.45) and whole: it was opened to be
read and the panel scrolls, so the 600-character opening is the popup's alone.
With it, its age and lithology chips, where the text came
from, and any "borrowed from" line. Reading and highlighting are separate: the
arrow never picks the row. A unit on several maps opens to each map's text
under that map's title in 600 weight. The text is read from the public unit
files; a row whose map keeps its text out of them says so and points to the
map. Rows are closed by default, always.

One wording opens a description everywhere: "Read description" and "Hide
description" on a search card, "Read" and "Hide" under the report's
"Description" column, "Read description" in a popup where the text is fetched
on request. A popup's long description shows its first 600 characters, so its
link is "Read full description" and "Show less": nothing there is hidden.

### Reading in full, and taking it away
A description is read in full wherever its unit is listed. A search result's
card shows the matched snippet, and under it a "Read description" text link
that opens the map's whole description in the card, on Reading Grey as an
opened report row is; "Hide description" closes it. A unit on several maps
opens to each map's own text under its title. Reading never picks the card,
and neither does a click in the opened text. While a card is open its own
"Description from…" line gives way to the opened text's, so where the words
came from is said once.

Wherever a full description is open (popup, report row, search card) a
"Copy with citation" text link copies plain text for a document: the unit's
code and name, the description, then the citation after a blank line. Words
borrowed from a neighbouring map are cited to that map and say so; words read
by OCR or extracted by a language model carry that line too. Provenance
travels with the text. Where the map the words are from has no citation in
hand, the link is not offered. "Copy citation" stays for the citation alone.

### Map popup
The record for a clicked polygon. Each map under the point is a collapsible
row with a bold summary; the matched one has a 3px Iron Oxide left edge. Below
it, in this order: the map's title and details, the description (the first
600 characters, the rest behind "Read full description"; the popup scrolls,
not the description), and the citation in the metadata style (12px Secondary
Text) with a "Copy citation" button. After the source's words, closed by
default: "Keywords (derived)", a two-column table of RockTalk's reading of the
unit, and "Source attributes". A closed row carries the map's title and scale
on a second line. The description is 13px at 1.45 line-height.

No click on the map is silent. Where nothing is drawn the popup is one
metadata line, "No map has a polygon at this point.", followed by "Only
surficial maps are shown." when a classification is on and by how many
maps are turned off under Maps when any are. A click on bare map while a
popup is open only closes it.

The popup is a named dialog that takes the focus when it opens from the map,
so Tab starts at its first control and no control is under a second Enter.
However it closes (its button, Escape, a link inside it), the focus goes back
to the map.

### Legend and Maps control
Both are collapsible panels over the map with a 600-weight summary. The legend
is open by default except on phones, and lists 14 by 10px swatches with a faint outline. The Maps control lists the
maps in view as checkbox rows with two-line titles; a map turned off is grey
and struck through, and an "only this" button appears on a row's hover or
focus (always on touch); it turns off the other maps in view.

### What a list leaves out
A list says what it left out and why. A search stops at 100 matches: the
count reads "100+" and the line says how to narrow it. With a classification
on, the line says the kept units are those among the first 100 and that later
matches weren't looked at. Where no listed unit has polygons, the line says
nothing is highlighted, and no text sends the reader to click a polygon that
isn't there.

## Do's and Don'ts

### Do:
- **Do** keep the chrome to Paper, Reading Grey, Hairline and Ink, so the
  map's colours are the only saturated thing on screen.
- **Do** use Iron Oxide (#e67700) for selected, matched and current, and for
  nothing else.
- **Do** build results as records: 1px Hairline, 4px corners, 8px padding,
  title then source then facts.
- **Do** name the source on every record and keep provenance badges and
  citations where they are now.
- **Do** make the primary action Ink, with at most one primary button in a
  group.
- **Do** keep the lithology and age colours exactly as `style.ts` defines
  them; the age colours are the ICS chart's.

### Don't:
- **Don't** use lithology or age colours in the chrome, or tint the chrome to
  match the map.
- **Don't** fill large areas with Iron Oxide or use it for the primary button.
- **Don't** add a display typeface, illustration or decorative imagery.
- **Don't** give two different meanings to a provenance colour: green is
  trusted, orange is derived, red is machine-read.
- **Don't** hide the citation or source name behind a hover or a click.
