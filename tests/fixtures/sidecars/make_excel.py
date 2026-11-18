# /// script
# requires-python = ">=3.12"
# dependencies = ["xlwt", "xlsxwriter"]
# ///
"""Regenerate dmu.xls / dmu.xlsx for tests/test_sidecars.py (#90).

The project only reads Excel (python-calamine), so the fixtures are written
once with xlwt (BIFF8 .xls) and xlsxwriter and committed:

    uv run tests/fixtures/sidecars/make_excel.py

The layout follows the CGS Regional Geologic Map
``*_Description_of_Map_Units.xls``: one sheet keyed on the polygon PTYPE
code with Name / Age / Description columns, plus an unrelated second sheet.
"""

from pathlib import Path

import xlsxwriter
import xlwt

HERE = Path(__file__).parent

DMU = [
    ("PTYPE", "Name", "Age", "Description"),
    ("af", "Artificial fill", "late Holocene", "Man-made deposits of varying composition."),
    ("Qal", "Alluvium", "Holocene",
     "Unconsolidated sand, silt and gravel deposited by modern streams."),
    ("Qt", "Glacial till", "Pleistocene", "Poorly sorted, bouldery till of the Tioga glaciation."),
    ("Tv", "Andesite flows", "Miocene", "Dark grey porphyritic andesite flows and breccias."),
    ("Kgr", "Granodiorite", "Cretaceous", "Medium-grained hornblende-biotite granodiorite."),
    ("Jm", "Metavolcanic rocks", "Jurassic", "Metamorphosed andesitic tuff and breccia."),
]
NOTES = [("Note",), ("Compiled from 1:24,000 field maps.",), ("See the map sheet for sources.",)]


def write_xls(path: Path) -> None:
    wb = xlwt.Workbook()
    for name, rows in (("geo_poly_sum", DMU), ("notes", NOTES)):
        ws = wb.add_sheet(name)
        for r, row in enumerate(rows):
            for c, v in enumerate(row):
                ws.write(r, c, v)
    wb.save(str(path))


def write_xlsx(path: Path) -> None:
    wb = xlsxwriter.Workbook(str(path))
    for name, rows in (("geo_poly_sum", DMU), ("notes", NOTES)):
        ws = wb.add_worksheet(name)
        for r, row in enumerate(rows):
            ws.write_row(r, 0, row)
    wb.close()


if __name__ == "__main__":
    write_xls(HERE / "dmu.xls")
    write_xlsx(HERE / "dmu.xlsx")
