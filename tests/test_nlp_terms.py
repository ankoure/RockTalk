"""Which text the training dataset may carry (#233): nlp/terms.py.

No Postgres: the SQL rule runs in DuckDB, over every combination of class
and publisher answer, and must agree with the Python one.
"""

from __future__ import annotations

import itertools

import duckdb
import pytest

from nlp import terms as T

CLASSES = [None, *T.CLASSES]  # None: the dataset has no dataset_terms row
USES = [None, "permitted", "refused"]  # None: not asked, or no answer


@pytest.mark.parametrize(
    "terms_class,dataset_use,public",
    [
        ("public_domain", None, True),
        ("attribution", None, True),
        ("restricted", None, False),
        ("unknown", None, False),
        (None, None, False),
        ("restricted", "permitted", True),  # the publisher agreed
        ("unknown", "permitted", True),
        ("attribution", "refused", False),  # the publisher said no
        (None, "permitted", False),  # no class yet: fail closed
    ],
)
def test_is_public(terms_class, dataset_use, public):
    assert T.is_public(terms_class, dataset_use) is public


def test_public_sql_agrees_with_is_public():
    con = duckdb.connect()
    con.execute("CREATE TABLE unit (id INTEGER, dataset_id INTEGER, publisher VARCHAR)")
    con.execute("CREATE TABLE dataset_terms (dataset_id INTEGER, terms_class VARCHAR)")
    con.execute("CREATE TABLE publisher_terms (publisher VARCHAR, dataset_use VARCHAR)")
    cases = list(itertools.product(CLASSES, USES + ["no row"]))
    for i, (cls, use) in enumerate(cases):
        con.execute("INSERT INTO unit VALUES (?, ?, ?)", [i, i, f"pub{i}"])
        if cls is not None:
            con.execute("INSERT INTO dataset_terms VALUES (?, ?)", [i, cls])
        if use != "no row":
            con.execute("INSERT INTO publisher_terms VALUES (?, ?)", [f"pub{i}", use])
    got = dict(
        con.execute(f"""
        SELECT u.id, {T.PUBLIC_SQL}
          FROM unit u
          LEFT JOIN dataset_terms t ON t.dataset_id = u.dataset_id
          LEFT JOIN publisher_terms p ON p.publisher = u.publisher
    """).fetchall()
    )
    for i, (cls, use) in enumerate(cases):
        want = T.is_public(cls, None if use == "no row" else use)
        assert got[i] is want, (cls, use)


def test_in_release():
    assert T.in_release("private", False) and T.in_release("private", True)
    assert T.in_release("public", True) and not T.in_release("public", False)
    assert T.DEFAULT_RELEASE == "private"
    with pytest.raises(ValueError):
        T.in_release("everything", True)
