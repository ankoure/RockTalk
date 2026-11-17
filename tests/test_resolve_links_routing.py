"""resolve_links.resolve_page routing (issue #9).

The DB writes and the network are stubbed: these tests check which
resolver runs and what page_status is recorded.
"""

import pytest

import resolve_links
from ngmdb.resolvers.base import FileCandidate
from ngmdb.triage import Outcome, Unresolvable


@pytest.fixture
def calls(monkeypatch):
    log = {"files": [], "status": [], "cleared": [], "generic": []}
    monkeypatch.setattr(resolve_links, "insert_file_reference",
                        lambda conn, pid, c: log["files"].append(c.url))
    monkeypatch.setattr(resolve_links, "set_page_status",
                        lambda conn, pid, o: log["status"].append(o))
    monkeypatch.setattr(resolve_links, "clear_page_status",
                        lambda conn, pid: log["cleared"].append(pid))
    monkeypatch.setattr(resolve_links, "check_arcgis_item", lambda item_id, session: None)

    generic = resolve_links.RESOLVERS[-1]
    assert generic.name == "generic_html"

    def fake_generic(url):
        log["generic"].append(url)
        yield FileCandidate(url + "a.zip", "zip", "generic_html")

    monkeypatch.setattr(generic, "resolve", fake_generic)
    return log


def run(url, n_records):
    return resolve_links.resolve_page(None, "page-1", url, n_records, session=None)


def test_shared_page_creates_no_files(calls):
    # No extractor: the page is fetched to diagnose it, but its files are not
    # attached to the 39 records that share it.
    assert run("https://www.wvgs.wvnet.edu/wvges2/publications/pubcat_faqs.aspx", 39) == 0
    assert calls["files"] == []
    [o] = calls["status"]
    assert o.status == "needs_catalog_match"
    assert o.reason == ("shared/generic page linked by 39 record(s); page lists 1 file link(s); "
                        "no catalog extractor yet")


def test_blocked_shared_page_reports_the_block(calls, monkeypatch):
    def blocked(url):
        raise Unresolvable(Outcome("blocked", "Akamai WAF/bot protection (HTTP 403)", 403, url))
        yield  # pragma: no cover

    monkeypatch.setattr(resolve_links.RESOLVERS[-1], "resolve", blocked)
    run("https://www.des.nh.gov/land/geology", 26)
    [o] = calls["status"]
    assert o.status == "blocked"
    assert o.reason == "Akamai WAF/bot protection (HTTP 403) (shared/generic page linked by 26 record(s))"
    assert calls["files"] == []


def test_extractor_page_is_not_fetched_even_with_one_record(calls):
    url = ("https://www.in.gov/dnr/water/ground-water-wells/assessment-maps-and-publications/"
           "aquifer-systems-mapping-148000/wabash-county/")
    run(url, 1)
    assert calls["generic"] == []
    assert "indiana_dnr_aquifer" in calls["status"][0].reason


def test_unshared_page_uses_generic_html(calls):
    assert run("https://geoinfo.nmt.edu/publications/maps/geologic/ofdm/details.cfml?Volume=1", 1) == 1
    assert calls["generic"] and calls["files"] and calls["cleared"] == ["page-1"]


def test_shared_direct_file_still_resolves(calls):
    # ND's Driscoll PDF is linked by 4 records; a direct file is fine to share.
    assert run("https://www.dmr.nd.gov/ndgs/documents/Driscoll_24K_sg.pdf", 4) == 1
    assert calls["generic"] == [] and calls["status"] == []


def test_login_wall_wins_over_shared(calls):
    run("https://floridadep.gov/user/login?destination=node/4192", 67)
    assert calls["status"][0].status == "login_required"


def test_dead_arcgis_item_recorded(calls, monkeypatch):
    monkeypatch.setattr(resolve_links, "check_arcgis_item",
                        lambda item_id, session: Outcome("dead_link", f"ArcGIS item {item_id} gone"))
    run("https://experience.arcgis.com/experience/9cbdcc9d316d462cbc6c8c6714c8570d", 35)
    assert calls["status"][0].status == "dead_link" and calls["generic"] == []


def test_unresolvable_page_recorded(calls, monkeypatch):
    def blocked(url):
        raise Unresolvable(Outcome("blocked", "Akamai WAF/bot protection (HTTP 403)", 403, url))
        yield  # pragma: no cover

    monkeypatch.setattr(resolve_links.RESOLVERS[-1], "resolve", blocked)
    run("https://www.des.nh.gov/sites/g/files/x/geo-087.htm", 1)
    assert calls["status"][0].status == "blocked"


def test_unsupported_scheme(calls):
    run("ftp://ftp.example.gov/pub/map.e00.gz", 1)
    assert calls["status"][0].reason == "no resolver for URL scheme 'ftp'"
