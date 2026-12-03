"""resolve_links.resolve_page routing and triage statuses (issue #9).

The network is stubbed: these tests check which resolver runs and what
page status (resolve_status + reason) is recorded.
"""

import pytest

from links import resolve_links
from rocktalk.resolvers import arcgis_item
from rocktalk.resolvers.base import FileCandidate
from rocktalk.resolvers.generic_html import GenericHtmlResolver
from rocktalk.resolvers.sniff import ContentTypeSniffer
from rocktalk.triage import Outcome, Unresolvable


@pytest.fixture
def generic(monkeypatch):
    calls = []

    def fake_generic(self, url):
        calls.append(url)
        yield FileCandidate(url + "a.zip", "zip", "generic_html")

    monkeypatch.setattr(GenericHtmlResolver, "resolve", fake_generic)
    # The sniffer would HEAD extensionless URLs; make it pass them on.
    monkeypatch.setattr(ContentTypeSniffer, "resolve", lambda self, url: iter(()))
    return calls


def blocked(self, url):
    raise Unresolvable(
        Outcome("blocked", "Akamai WAF/bot protection (HTTP 403)", 403, url)
    )
    yield  # pragma: no cover


def test_shared_page_creates_no_files(generic):
    # No catalog resolver: the page is fetched to diagnose it, but its files
    # are not attached to the 39 records that share it.
    out = resolve_links.resolve_page(
        "https://www.wvgs.wvnet.edu/wvges2/publications/pubcat_faqs.aspx", 39
    )
    assert out.candidates == []
    assert out.status == "needs_catalog_match"
    assert out.error == (
        "shared page linked by 39 record(s); page lists 1 file link(s); "
        "no catalog resolver yet"
    )


def test_blocked_shared_page_reports_the_block(generic, monkeypatch):
    monkeypatch.setattr(GenericHtmlResolver, "resolve", blocked)
    out = resolve_links.resolve_page("https://www.des.nh.gov/land/geology", 26)
    assert (out.status, out.http_status) == ("blocked", 403)
    assert (
        out.error
        == "Akamai WAF/bot protection (HTTP 403) (shared page linked by 26 record(s))"
    )
    assert out.candidates == []


def test_hand_listed_generic_page_is_shared_with_one_record(generic):
    out = resolve_links.resolve_page(
        "https://www.deq.nc.gov/about/divisions/energy-mineral-and-land-resources/"
        "nc-geological-survey/ncgs-publications",
        1,
    )
    assert out.status == "needs_catalog_match" and out.candidates == []


def test_unshared_page_uses_generic_html(generic):
    out = resolve_links.resolve_page(
        "https://geoinfo.example.org/publications/maps/details.cfml?Volume=1", 1
    )
    assert out.status == "resolved" and len(out.candidates) == 1 and generic


def test_shared_direct_file_still_resolves(generic):
    # ND's Driscoll PDF is linked by 4 records; a direct file is fine to share.
    out = resolve_links.resolve_page(
        "https://www.dmr.nd.gov/ndgs/documents/Driscoll_24K_sg.pdf", 4
    )
    assert out.status == "resolved" and len(out.candidates) == 1
    assert generic == []


def test_ngmdb_gems_download_is_recorded_as_blocked(generic):
    # SCGS OFR-269 (#31): the fact page's GeMS button, parsed into a link.
    url = "https://ngmdb.usgs.gov/ngm-bin/gems_download.pl?id=2864&pid=117524"
    out = resolve_links.resolve_page(url, 1)
    assert generic == []
    [c] = out.candidates
    assert (c.url, c.status, c.resolver) == (url, "skipped", "unobtainable")
    assert c.reason.startswith(
        "blocked: NGMDB GeMS download sits behind a Cloudflare Turnstile"
    )


def test_login_wall_wins_over_shared(generic):
    out = resolve_links.resolve_page(
        "https://floridadep.gov/user/login?destination=node/4192", 67
    )
    assert out.status == "login_required" and generic == []


def test_dead_arcgis_item_recorded(generic, monkeypatch):
    # WVGES's "GIS data" link, shared by 35 records (#10).
    monkeypatch.setattr(
        arcgis_item,
        "_get",
        lambda url, params: {
            "error": {
                "code": 400,
                "messageCode": "CONT_0001",
                "message": "Item does not exist or is inaccessible.",
            }
        },
    )
    out = resolve_links.resolve_page(
        "https://experience.arcgis.com/experience/9cbdcc9d316d462cbc6c8c6714c8570d", 35
    )
    assert (out.status, out.http_status) == ("dead_link", 400)
    assert "does not exist" in out.error and generic == []


NJ_ITEM = (
    "https://njdep.maps.arcgis.com/home/item.html?id=87b001bf832c46a58e554077324fda81"
)


def test_document_link_to_landing_page_is_followed(generic, monkeypatch):
    monkeypatch.setattr(
        arcgis_item,
        "fetch_item",
        lambda item_id: {
            "id": item_id,
            "type": "Document Link",
            "url": "https://www.nj.gov/dep/njgs/geodata/dgs99-3.htm",
        },
    )
    out = resolve_links.resolve_page(NJ_ITEM, 2)
    assert out.status == "resolved"
    assert [c.url for c in out.candidates] == [
        "https://www.nj.gov/dep/njgs/geodata/dgs99-3.htma.zip"
    ]
    assert out.resolved_url == "https://www.nj.gov/dep/njgs/geodata/dgs99-3.htm"
    assert out.chain[0] == {
        "step": "arcgis_document_link",
        "url": "https://www.nj.gov/dep/njgs/geodata/dgs99-3.htm",
    }


def test_document_link_loop_is_cut_off(generic, monkeypatch):
    monkeypatch.setattr(
        arcgis_item,
        "fetch_item",
        lambda item_id: {"id": item_id, "type": "Document Link", "url": NJ_ITEM},
    )
    out = resolve_links.resolve_page(NJ_ITEM, 1)
    assert out.status == "unreachable" and "resolver hops" in out.error


def test_unresolvable_page_recorded(generic, monkeypatch):
    monkeypatch.setattr(GenericHtmlResolver, "resolve", blocked)
    out = resolve_links.resolve_page(
        "https://www.des.nh.gov/sites/g/files/x/geo-087.htm", 1
    )
    assert out.status == "blocked"
    assert out.evidence_url == "https://www.des.nh.gov/sites/g/files/x/geo-087.htm"


def test_unsupported_scheme(generic):
    out = resolve_links.resolve_page("ftp://ftp.example.gov/pub/map.e00.gz", 1)
    assert (out.status, out.error) == (
        "unreachable",
        "no resolver for URL scheme 'ftp'",
    )
