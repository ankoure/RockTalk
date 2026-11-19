# Maryland Geological Survey fixtures (issue #40)

| file | source | contents |
|---|---|---|
| `middl_gtext.pdf` | `Geologic_text/middl_gtext.pdf` inside MGS's `MIDDL_2005_1.zip` (Middletown quadrangle, version MIDDLGEO2005.1), as published | 6-page description of map units: `[code]` line, bold unit name, description; age headings such as `(Cambrian)`; unit codes in the `AAAGESLight` font, where `\` is the Cambrian symbol (`[\h]` is Ch); parent units without a code (Weverton Formation, Catoctin Formation); one entry shared by three codes (`[Zcr] [Zcrf] [Zcrp]`) |

`tests/test_sidecars.py` reads it as a sidecar and `tests/test_extract_pdf_dmu.py`
checks that the AGES font maps.
