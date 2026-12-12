"""Page and link upserts (rocktalk/pipelines.py), run on sqlite.

The spider pipeline and the stage-3 link scripts write through these. The
match_* scripts pass keep_title=True so a catalog title never overwrites
one the crawl or a resolver stored.
"""

import pytest
from sqlalchemy import create_engine, event, text

from rocktalk.pipelines import upsert_link, upsert_page


@pytest.fixture
def conn():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _now(dbapi_conn, _):
        dbapi_conn.create_function("NOW", 0, lambda: "now")

    with engine.begin() as c:
        c.execute(
            text(
                "CREATE TABLE page (id TEXT PRIMARY KEY, url TEXT UNIQUE, title TEXT,"
                " crawl_run_id TEXT, is_seed BOOLEAN DEFAULT FALSE, updated_at TEXT)"
            )
        )
        c.execute(
            text(
                "CREATE TABLE link (id TEXT PRIMARY KEY, source_page_id TEXT,"
                " destination_page_id TEXT, anchor_text TEXT,"
                " UNIQUE (source_page_id, destination_page_id))"
            )
        )
        yield c


def _page(conn, url):
    return conn.execute(
        text("SELECT id, title, crawl_run_id, is_seed FROM page WHERE url = :u"),
        {"u": url},
    ).one()


def test_new_title_wins_by_default(conn):
    pid = upsert_page(conn, url="u", title="old", crawl_run_id="run", is_seed=True)
    assert upsert_page(conn, url="u", title="new") == pid
    assert _page(conn, "u").title == "new"
    upsert_page(conn, url="u")  # no title: the stored one stays
    assert _page(conn, "u").title == "new"


def test_keep_title_keeps_the_stored_one_and_fills_a_gap(conn):
    pid = upsert_page(conn, url="u", title="from the crawl")
    assert upsert_page(conn, url="u", title="catalog", keep_title=True) == pid
    assert _page(conn, "u").title == "from the crawl"

    upsert_page(conn, url="v")
    upsert_page(conn, url="v", title="catalog", keep_title=True)
    assert _page(conn, "v").title == "catalog"


def test_page_defaults(conn):
    upsert_page(conn, url="u")
    assert _page(conn, "u")[2:] == (None, 0)


def test_link_is_added_once_with_a_trimmed_anchor(conn):
    a, b, c = (upsert_page(conn, url=u) for u in "abc")
    upsert_link(conn, source_page_id=a, destination_page_id=b, anchor_text="x" * 600)
    upsert_link(conn, source_page_id=a, destination_page_id=b, anchor_text="again")
    upsert_link(conn, source_page_id=a, destination_page_id=c, anchor_text="")
    rows = conn.execute(text("SELECT destination_page_id, anchor_text FROM link")).all()
    assert sorted(rows, key=lambda r: r[0] == c) == [(b, "x" * 512), (c, None)]


def test_spider_can_crawl_only_entries_without_a_seed_page():
    from rocktalk.spiders import usgs_spider

    assert usgs_spider.items_sql(False) == usgs_spider.ALL_ITEMS_SQL
    new = usgs_spider.items_sql(True)
    assert "NOT EXISTS" in new and "p.is_seed" in new and "proddesc_" in new
    assert usgs_spider.UsgsSpider(new_only=True).new_only
    assert not usgs_spider.UsgsSpider().new_only
