# The labelling scheme (#241)

What the hand labeller marks on a unit description in Label Studio. This
scheme is version 1 (`nlp/record.py`'s ``SCHEME_VERSION``); the choice lists
here are the ones the labelling config (`rocktalk/nlp/label_config.xml`) is
generated from (`nlp/rules.py` and `nlp/labelstudio.py`), so a suggestion can
never use a value the config doesn't offer. `docs/nlp/dataset_card.md`
describes how the labels leave Label Studio; `docs/nlp/labelling_plan.md`
describes the order the texts are labelled in.

## The task

One task is one distinct description text. The header names the unit (code,
name, age); the context line says who published it, from which map, and how
many units share the text. Below the text sit the span labels, the document
fields, and a note box.

Label three things:

1. **Spans** over the text, with **choices** per span where the scheme has
   them. Click a label then select text, or select text then pick a label
   (hotkeys a, t, d, l, c, o, h, p).
2. **The relation** between two spans.
3. **Document level**: the dominant GeoMaterial, the flags, and, when the
   task needs a comment, the note.

The rules pre-annotate most tasks (except gold, which is labelled blind).
Check each suggestion: accept it as is when it's right, fix where it's off,
delete what isn't a span. It saves clicks, not judgement.

## Spans and their choices

| Label | Marks | Choices per span |
|---|---|---|
| `AGE` | an age statement | certainty: stated / queried / inferred; method (below) |
| `THICKNESS` | how thick the unit or a part is | kind: total / typical / local / exposed / maximum |
| `DEPOSITION` | the depositional environment | environment (multiple); basis: stated / inferred |
| `LITHOLOGY` | the unit's material | role: dominant / subordinate / interbedded / lens / matrix |
| `CLAST` | what included clasts are made of | — |
| `CONSOLIDATION` | how consolidated or indurated | — |
| `HAZARD` | a stated susceptibility | type: flooding / collapse / swelling / landslide / liquefaction / subsidence / other |
| `PART` | a named member or part of the unit | — |

### AGE

Interval names with their modifiers (`early Holocene to latest
Pleistocene`, `Lower Cretaceous`) and numeric ages (`about 12–30 ka`,
`8,500 yr B.P.`). One span, even when the sentence ranges across two
interval names. Certainty is `queried` for the question mark a source
carries after the age ("Pleistocene?"), `inferred` when the text derives
the age from correlation rather than stating it. Method is the dating
evidence the text gives — `radiocarbon`, `K-Ar`, `Ar-Ar`, `U-Pb`,
`U-series`, `luminescence`, `cosmogenic`, `tephra`, `soil development`,
`correlation`, or `unstated`. A unit name with an age in parentheses (a PDF
extractor's "fields swapped" case) is a `fields swapped` flag, not an AGE
span decision.

### THICKNESS

A length with a thickness cue: `as much as 5 m thick`, `thickness of the
Quaternary section ranges from 53 to 70 m`, `about 8 feet of loess`. The
kind is `total` when the text says so; `typical` is the ordinary thickness
of the unit; `local` one measured place; `exposed` the thickness at
outcrop; `maximum` the greatest thickness. "As much as", "up to" and the
other qualifiers in the rules keep their span: they are what the record
conversion reads as the qualifier.

A thickness written in words with no number (`several meters thick`, `a
few tens of feet thick`) is still a THICKNESS span, kind and all; the
number can't be read, and a check (`thickness_worded`) lists each one for
the record build to decide.

What is *not* thickness: bed, clast, grain and layer sizes (`pebbles`,
`boulders 1 m across`), heights above a stream or datum, elevations, depths
to water. Those stay unlabelled.

### DEPOSITION

The environment keywords of the sentence: `Fluvial, deltaic, and marginal
marine deposits` is one span with the three environments. Choose every
environment the span names — the field allows several. The vocabulary is
the one list below; nothing outside it can be chosen.

Environment: fluvial · alluvial fan · debris flow · lacustrine · playa ·
paludal · spring · eolian · glacial: till · glacial: ice-contact · glacial:
outwash · glacial: glaciolacustrine · glacial: glaciomarine · glacial ·
colluvial · mass wasting · residual · deltaic · estuarine · shoreline ·
tidal · marginal marine · marine · nonmarine · volcanic · anthropogenic

Basis is `stated` when the text says the unit was deposited there, and
`inferred` when it interprets (`consistent with`, `probably`,
`suggesting`). A negated statement ("no marine fossils", "lacks volcanic
clasts") is not a span: the unit wasn't deposited in the sea.

### LITHOLOGY

A sediment or rock noun with its grain-size, colour and composition
modifiers: `sandy cobble conglomerate`, `light-gray and tan sandstone`,
`silty sand`. Choose the role `dominant` for the material the unit is
mostly made of — every task with a LITHOLOGY span should be able to say
one — `subordinate` the rest, `interbedded` for alternating beds, `lens`
for lenticular bodies, `matrix` for what fills between clasts.

Age, deposition or lithology keywords *inside a CLAST span* are dropped by
the rules and are not labelled: they describe the source rocks, not the
unit ("clasts derived from Tertiary volcanic rocks" names no environment
of this unit).

### CLAST

The material of the included clasts, from their first word to the end of
the description of them: `clasts derived from Tertiary volcanic and
granitic rocks of Cascade Range`. Clasts are never the unit's own
material, and they carry no choices.

### CONSOLIDATION

`unconsolidated`, `loosely consolidated`, `well-indurated`, `friable`,
`cemented`. No choices.

### HAZARD

A stated susceptibility, not a mere process word: `susceptible to periodic
flooding`, `collapsible soils`, `subject to liquefaction`,
`sinkholes are common`. Pick one type; `other` only when none fits.

### PART

A named member of the unit: `includes the Lytle Sandstone`, `the upper
part`. The same span the thickness relation points at.

## The relation

`applies_to` (hotkey on the arrow button in the interface) is drawn from a
THICKNESS span to the PART span it measures: in the Dakota example,
`(approximately 11 m thick)` from the Lytle. A THICKNESS span with no
relation applies to the whole unit — don't add a relation to make that
explicit. A relation moves with its spans; leave relations alone when a
sibling transfer has placed them right.

## Document level

**Dominant GeoMaterial.** One term of the GeMS GeoMaterial dictionary, by
what the unit mostly is ("Sandstone" for a sandstone unit). It colours the
unit on the map, so leave it empty only when the text truly can't answer.
The rules pre-fill one when their answer is confident; check it.

**Flags** (several possible):

- `not a unit description` — the text describes something else (a cross
  section note, a map legend preamble). Leave the spans off.
- `fields swapped` — the extractor put the age in the name or the reverse.
- `OCR garbage` — the text can't be read; say so rather than guess.
- `several units in one text` — two or more units described together.
  Span everything as usual; no single dominant material needs to win.
- `needs a second look` — anything you want revisited. The check run
  after every batch files these into a Data Manager view.

**Note** is free text for the same purpose, read by the same check.

## Hard cases (#241)

- Clasts are not the unit's material.
- "As much as 5 m thick" keeps its qualifier; drop nothing from the span.
- A thickness with no number is still a span.
- Inferred deposition keeps the span, with basis `inferred`.
- Negation kills the span.
- Capitalised `Delta` and `Glacier` are usually place names; the plural or
  lower-case words are environments.
- When the rules and the text disagree, the text wins, and the disagreement
  is worth a `needs a second look` flag rather than a silent fix.
