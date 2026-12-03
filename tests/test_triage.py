"""Triage classification and per-record roll-up (issue #9).

The HTTP bodies below are trimmed copies of what the issue's probes saw.
"""

import socket

import pytest
import requests
import urllib3

from rocktalk.resolvers.base import Unobtainable
from rocktalk.triage import (
    FileEvidence,
    LinkEvidence,
    Outcome,
    Unresolvable,
    arcgis_item_id,
    classify_arcgis_item_json,
    classify_exception,
    classify_http,
    classify_page_without_files,
    classify_url,
    rollup_record,
)

AKAMAI_403 = (
    "<HTML><HEAD>\n<TITLE>Access Denied</TITLE>\n</HEAD><BODY>\n<H1>Access Denied</H1>\n"
    'You don\'t have permission to access "http&#58;&#47;&#47;www&#46;des&#46;nh&#46;gov" on this server.<P>\n'
    "Reference&#32;&#35;18&#46;4d213017\n"
    "<P>https&#58;&#47;&#47;errors&#46;edgesuite&#46;net&#47;18&#46;4d213017</P>\n</BODY>\n</HTML>\n"
)
INCAPSULA_200 = (
    '<html><head><META NAME="robots" CONTENT="noindex,nofollow">'
    '<script src="/_Incapsula_Resource?SWJIYLWA=5074a744"></script></head><body></body></html>'
)


# --- HTTP ------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, headers, body, expected",
    [
        (404, {}, "Not found", "dead_link"),
        (410, {}, "", "dead_link"),
        (401, {}, "", "login_required"),
        (403, {}, "Forbidden", "blocked"),
        (403, {}, AKAMAI_403, "blocked"),
        (200, {}, INCAPSULA_200, "blocked"),
        (503, {}, "", "unreachable"),
        (429, {}, "", "unreachable"),
    ],
)
def test_classify_http(status, headers, body, expected):
    assert (
        classify_http("https://example.org/x", status, headers, body).status == expected
    )


def test_classify_http_names_waf_vendor():
    assert "Akamai" in classify_http("u", 403, {}, AKAMAI_403).reason
    assert "Incapsula" in classify_http("u", 200, {}, INCAPSULA_200).reason


def test_classify_http_ok_page_is_none():
    assert (
        classify_http("u", 200, {"Content-Type": "text/html"}, "<html>" + "x" * 50_000)
        is None
    )


# --- exceptions ------------------------------------------------------------


def _dns_error(host):
    reason = urllib3.exceptions.NameResolutionError(
        host, None, socket.gaierror(8, "nodename nor servname provided, or not known")
    )
    return requests.exceptions.ConnectionError(
        urllib3.exceptions.MaxRetryError(None, f"http://{host}/", reason=reason)
    )


def test_dns_failure_is_dead_link():
    o = classify_exception(
        _dns_error("www.geo.umass.edu"),
        "http://www.geo.umass.edu/stategeologist/frame_maps.htm",
    )
    assert o.status == "dead_link"
    assert "www.geo.umass.edu" in o.reason


@pytest.mark.parametrize(
    "exc, expected",
    [
        (requests.exceptions.SSLError("certificate verify failed"), "unreachable"),
        (requests.exceptions.ConnectTimeout("timed out"), "unreachable"),
        (requests.exceptions.ConnectionError("Connection refused"), "unreachable"),
        (ValueError("weird"), "unreachable"),
        (Unresolvable(Outcome("paywalled", "store")), "paywalled"),
    ],
)
def test_classify_exception(exc, expected):
    assert classify_exception(exc, "https://www.nysm.nysed.gov/x").status == expected


def test_resolver_exceptions():
    url = "https://x.org/item"
    o = classify_exception(
        Unobtainable("paywalled", "$12.00 store item", "https://x.org/cart"), url
    )
    assert (o.status, o.reason, o.evidence_url) == (
        "paywalled",
        "$12.00 store item",
        "https://x.org/cart",
    )

    class DSpaceItemUnavailable(Exception):
        pass

    o = classify_exception(
        DSpaceItemUnavailable("item 123 has no open ORIGINAL bitstreams"), url
    )
    assert (o.status, o.reason) == (
        "no_files",
        "item 123 has no open ORIGINAL bitstreams",
    )

    class IdentifierError(Exception):
        pass

    assert (
        classify_exception(IdentifierError("10.9999/x: responseCode=100"), url).status
        == "dead_link"
    )


def test_http_error_uses_response():
    r = requests.Response()
    r.status_code = 404
    r._content = b"gone"
    r.url = "https://www.lsu.edu/lgs/maps/24k-Geology/x.pdf"
    assert (
        classify_exception(requests.HTTPError(response=r), r.url).status == "dead_link"
    )


# --- pages without files ---------------------------------------------------


def test_login_url_and_form():
    assert (
        classify_url("https://floridadep.gov/user/login?destination=node/4192").status
        == "login_required"
    )
    assert classify_url("https://example.org/authors/smith") is None
    page = '<form><input type="text" name="u"><input type="password" name="p"></form>'
    assert (
        classify_page_without_files("https://x.org/a", body=page).status
        == "login_required"
    )


def test_header_login_box_is_not_a_login_wall():
    # DSpace 7 / Drupal pages carry a login dropdown in the header.
    page = (
        "<title>Surficial geologic map</title><form><input type=password></form>"
        + "<p>"
        + "Abstract text. " * 400
        + "</p>"
    )
    assert (
        classify_page_without_files(
            "https://scholarworks.umass.edu/x", body=page
        ).status
        == "no_files"
    )
    login = (
        "<title>Log in | FDEP</title><form><input type='password'></form>" + "x " * 3000
    )
    assert (
        classify_page_without_files("https://floridadep.gov/x", body=login).status
        == "login_required"
    )


def test_checkout_word_alone_is_not_a_store():
    page = "<p>Check out our new maps!</p><a href='/checkout'>checkout</a>"
    assert (
        classify_page_without_files(
            "https://www.conservation.ca.gov/cgs", body=page
        ).status
        == "no_files"
    )


def test_store_page():
    assert (
        classify_page_without_files(
            "https://store.beg.utexas.edu/", body="<p>Maps</p>"
        ).status
        == "paywalled"
    )
    body = "<div>Geologic map <button>Add to Cart</button></div>"
    assert (
        classify_page_without_files("https://x.org/item/1", body=body).status
        == "paywalled"
    )


def test_arcgis_app_and_js_shell():
    url = "https://experience.arcgis.com/experience/abc"
    assert (
        classify_page_without_files(
            url, body="<div id=root></div><script></script>"
        ).status
        == "webmap_only"
    )
    shell = "<html><title>GSA/OGB</title><div id=app></div><script src=main.js></script></html>"
    o = classify_page_without_files(
        "https://www.ogb.state.al.us/gsa/geologic/mapping", body=shell
    )
    assert (o.status, o.reason) == (
        "no_files",
        "JavaScript app shell with no static links",
    )


# --- ArcGIS items ----------------------------------------------------------


def test_arcgis_item_id():
    assert arcgis_item_id(
        "https://experience.arcgis.com/experience/9cbdcc9d316d462cbc6c8c6714c8570d"
    ) == ("9cbdcc9d316d462cbc6c8c6714c8570d")
    assert (
        arcgis_item_id(
            "https://x.maps.arcgis.com/apps/webappviewer/index.html?id=0123456789abcdef0123456789abcdef"
        )
        == "0123456789abcdef0123456789abcdef"
    )
    assert (
        arcgis_item_id(
            "https://services.arcgis.com/x/arcgis/rest/services/a/FeatureServer/0"
        )
        is None
    )
    assert (
        arcgis_item_id("https://example.org/?id=0123456789abcdef0123456789abcdef")
        is None
    )


def test_deleted_arcgis_item_is_dead_link():
    payload = {
        "error": {
            "code": 400,
            "messageCode": "CONT_0001",
            "message": "Item does not exist or is inaccessible.",
            "details": [],
        }
    }
    o = classify_arcgis_item_json("9cbdcc9d316d462cbc6c8c6714c8570d", payload)
    assert o.status == "dead_link"
    assert classify_arcgis_item_json("x", {"id": "x", "type": "Web Experience"}) is None


# --- roll-up ---------------------------------------------------------------


def link(url="https://a.org/", status=None, reason=None, files=(), catalog=None):
    """catalog: (status, resolver, reason) of the record's catalog_match row."""
    cat_status, cat_resolver, cat_reason = catalog or (None, None, None)
    return LinkEvidence(
        url, status, reason, None, list(files), cat_status, cat_resolver, cat_reason
    )


def test_no_links():
    assert rollup_record([]).status == "no_link"


def test_downloaded_file_needs_no_status():
    assert rollup_record([link(files=[FileEvidence("downloaded", "zip")])]) is None


def test_pending_download_is_in_progress():
    links = [
        link(status="dead_link", reason="HTTP 404"),
        link(files=[FileEvidence("pending", "zip")]),
    ]
    assert rollup_record(links) is None


def test_link_not_yet_resolved():
    assert rollup_record([link(status="dead_link", reason="HTTP 404"), link()]) is None


def test_raster_only():
    o = rollup_record([link(files=[FileEvidence("downloaded", "jpg")])])
    assert o.status == "raster_only"


def test_wv_style_combination_keeps_both_reasons():
    links = [
        link(
            "https://www.wvgs.wvnet.edu/wvges2/publications/pubcat_faqs.aspx",
            "needs_catalog_match",
            "shared page linked by 39 record(s); no catalog extractor yet",
        ),
        link(
            "https://experience.arcgis.com/experience/9cbdcc9d316d462cbc6c8c6714c8570d",
            "dead_link",
            "ArcGIS item 9cbd…: Item does not exist or is inaccessible.",
        ),
    ]
    o = rollup_record(links)
    assert o.status == "needs_catalog_match"
    assert "dead_link: ArcGIS item" in o.reason
    assert o.evidence_url.endswith("pubcat_faqs.aspx")


def test_unmatched_catalog_record_needs_catalog_match():
    links = [
        link(
            "https://www.mgs.md.gov/publications/quadrangle_geo.html",
            "resolved",
            catalog=("unmatched", "mgs_quadrangle", "no catalog row for FUNKSKST20091"),
        )
    ]
    o = rollup_record(links)
    assert o.status == "needs_catalog_match"
    assert o.reason == "catalog mgs_quadrangle: no catalog row for FUNKSKST20091"


@pytest.mark.parametrize(
    "reason, status, text",
    [
        # SCGS (#31): the record's row was found, but it is a print product.
        (
            "paywalled: catalog row OFR-30 is sold in print only ($2.50), no download",
            "paywalled",
            "catalog scgs_publications: catalog row OFR-30 is sold in print only ($2.50), no download",
        ),
        (
            "no_files: series number OFR-269 is newer than the catalog",
            "no_files",
            "catalog scgs_publications: series number OFR-269 is newer than the catalog",
        ),
        # Not a #9 status word: still waiting on a match.
        (
            "email_required: the PDF is sent by email",
            "needs_catalog_match",
            "catalog scgs_publications: email_required: the PDF is sent by email",
        ),
        (
            "catalog row OFR-30 is titled 'Oakwood: map', which does not name 'graniteville'",
            "needs_catalog_match",
            None,
        ),
        ("paywalled:", "needs_catalog_match", None),
        ("paywalled:  ", "needs_catalog_match", None),
    ],
)
def test_catalog_reason_with_status_prefix(reason, status, text):
    links = [
        link(
            "https://www.dnr.sc.gov/geology/publications.html",
            "resolved",
            catalog=("unmatched", "scgs_publications", reason),
        )
    ]
    o = rollup_record(links)
    assert o.status == status
    assert o.reason == (text or f"catalog scgs_publications: {reason}")


def test_failed_catalog_files_explain_the_record():
    links = [
        link(
            "https://www.ou.edu/ogs/maps/ogq",
            "resolved",
            catalog=("matched", "ogs_ogq", None),
            files=[
                FileEvidence(
                    "failed", "zip", "dead_link", "404 Client Error: Not Found"
                )
            ],
        ),
    ]
    o = rollup_record(links)
    assert o.status == "dead_link"
    assert "404" in o.reason


def test_skip_reason_with_status_prefix():
    f = FileEvidence("skipped", "zip", None, "raster_only: GeoTiff - Zip")
    assert rollup_record([link(files=[f])]).status == "raster_only"


def test_deferred_large_is_explained():
    f = FileEvidence(
        "deferred_large", "zip", None, "10700000000 bytes exceeds MAX_DOWNLOAD_BYTES"
    )
    o = rollup_record([link(files=[f])])
    assert o.status == "unreachable" and "MAX_DOWNLOAD_BYTES" in o.reason


def test_skipped_arcgis_service_is_webmap_only():
    f = FileEvidence(
        "skipped",
        "arcgis_service",
        None,
        "service-level ArcGIS URL; layer enumeration not implemented",
    )
    assert rollup_record([link(files=[f])]).status == "webmap_only"


def test_out_of_scope_arcgis_service_keeps_its_status():
    # USGS 118545: a 5.8 GB national compilation service (#10).
    f = FileEvidence(
        "skipped",
        "arcgis_service",
        None,
        "out_of_scope: 'Earth's Surface Geology' is a 5.8 GB ArcGIS service",
    )
    assert rollup_record([link(files=[f])]).status == "out_of_scope"


def test_expanded_service_row_defers_to_its_layers():
    service = FileEvidence(
        "skipped", "arcgis_service", None, "expanded: 2 layer row(s) queued"
    )
    layer = FileEvidence("failed", "arcgis_service", "dead_link", "404 Not Found")
    o = rollup_record([link(files=[service, layer])])
    assert o.status == "dead_link" and "expanded" not in o.reason
