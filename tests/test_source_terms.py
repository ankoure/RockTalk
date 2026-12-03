"""source_terms.py (#182): metadata terms parsing, classification, publisher CSV."""

import hashlib
import io
import zipfile

import pytest

from publish import source_terms as st


FGDC_XML = """<?xml version="1.0" encoding="UTF-8"?>
<metadata>
  <idinfo>
    <citation><citeinfo><title>Geologic map</title></citeinfo></citation>
    <accconst>None</accconst>
    <useconst>Any hard copies or published datasets utilizing these datasets shall
      clearly indicate their source.</useconst>
    <datacred>Funded by the State of Alaska.</datacred>
  </idinfo>
  <distinfo>
    <distliab>The State of Alaska makes no expressed or implied warranties.</distliab>
  </distinfo>
  <metainfo><metuc>Metadata may be copied freely.</metuc></metainfo>
</metadata>
"""

FGDC_TEXT = """Identification_Information:
  Citation:
    Citation_Information:
      Title: Geologic map of the Example quadrangle
  Access_Constraints: None
  Use_Constraints:
    ISGS information is the property of and copyrighted by the Board of
    Trustees of the University of Illinois with all rights reserved.
      Note: individuals may make fair use of copyrighted ISGS material.
  Point_of_Contact:
    Contact_Information:
Distribution_Information:
  Distribution_Liability:
    The ISGS makes no warranty.
"""

ISO_XML = """<?xml version="1.0"?>
<gmd:MD_Metadata xmlns:gmd="http://www.isotc211.org/2005/gmd"
                 xmlns:gco="http://www.isotc211.org/2005/gco">
  <gmd:identificationInfo>
    <gmd:MD_DataIdentification>
      <gmd:credit><gco:CharacterString>Kansas Geological Survey</gco:CharacterString></gmd:credit>
      <gmd:resourceConstraints>
        <gmd:MD_LegalConstraints>
          <gmd:useLimitation><gco:CharacterString>Not for commercial resale.</gco:CharacterString></gmd:useLimitation>
          <gmd:accessConstraints>
            <gmd:MD_RestrictionCode codeList="x" codeListValue="otherRestrictions"/>
          </gmd:accessConstraints>
        </gmd:MD_LegalConstraints>
      </gmd:resourceConstraints>
    </gmd:MD_DataIdentification>
  </gmd:identificationInfo>
  <gmd:metadataConstraints>
    <gmd:MD_Constraints><gmd:useLimitation><gco:CharacterString>meta only</gco:CharacterString></gmd:useLimitation></gmd:MD_Constraints>
  </gmd:metadataConstraints>
</gmd:MD_Metadata>
"""

ARCGIS_XML = """<?xml version="1.0"?>
<metadata xml:lang="en">
  <Esri><CreaDate>20200101</CreaDate></Esri>
  <dataIdInfo>
    <idCredit>Wyoming State Geological Survey</idCredit>
    <resConst>
      <Consts>
        <useLimit>&lt;DIV&gt;&lt;P&gt;&lt;SPAN&gt;USE CONSTRAINTS: Users are cautioned against
        using the data at other scales.&lt;/SPAN&gt;&lt;/P&gt;&lt;/DIV&gt;</useLimit>
      </Consts>
      <LegConsts>
        <useConsts><RestrictCd value="005"/></useConsts>
      </LegConsts>
    </resConst>
  </dataIdInfo>
  <mdConst><Consts><useLimit>about the metadata</useLimit></Consts></mdConst>
</metadata>
"""

PLACEHOLDER_XML = """<metadata><idinfo>
  <accconst>REQUIRED: Restrictions and legal prerequisites for accessing the data set.</accconst>
  <useconst>REQUIRED: Restrictions and legal prerequisites for using the data set after access is granted.</useconst>
</idinfo></metadata>"""


def test_fgdc_xml():
    t = st.parse_terms(FGDC_XML)
    assert t.standard == "fgdc"
    assert t.use_constraints == (
        "Any hard copies or published datasets utilizing these "
        "datasets shall clearly indicate their source."
    )
    assert t.access_constraints == "None"
    assert t.distribution_liability.startswith("The State of Alaska makes no")
    assert t.data_credit == "Funded by the State of Alaska."
    # metainfo/metuc is about the metadata record, not the data.
    assert "copied freely" not in (t.use_constraints or "")


def test_fgdc_text_keeps_deeper_note_lines():
    t = st.parse_terms(FGDC_TEXT)
    assert t.standard == "fgdc"
    assert t.access_constraints == "None"
    assert t.use_constraints.startswith("ISGS information is the property of")
    assert t.use_constraints.endswith("fair use of copyrighted ISGS material.")
    assert "Point_of_Contact" not in t.use_constraints
    assert t.distribution_liability == "The ISGS makes no warranty."


def test_iso_19139_resource_constraints_only():
    t = st.parse_terms(ISO_XML)
    assert t.standard == "iso19115"
    assert t.use_constraints == "Not for commercial resale."
    assert t.access_constraints == "otherRestrictions"
    assert t.data_credit == "Kansas Geological Survey"


def test_arcgis_unescapes_html_and_codes():
    t = st.parse_terms(ARCGIS_XML)
    assert t.standard == "arcgis"
    assert t.use_constraints == (
        "USE CONSTRAINTS: Users are cautioned against using the data "
        "at other scales.\n\nlicense"
    )
    assert t.data_credit == "Wyoming State Geological Survey"
    assert "about the metadata" not in t.use_constraints


def test_template_placeholders_are_not_terms():
    assert st.parse_terms(PLACEHOLDER_XML) is None


def test_no_terms_and_bad_xml():
    assert st.parse_terms("<metadata><idinfo><citation/></idinfo></metadata>") is None
    assert st.parse_terms("<metadata><idinfo>") is None
    assert st.parse_terms("Identification_Information:\n  Citation:\n") is None


@pytest.mark.parametrize(
    "use,access,liab,cls",
    [
        # Real statements from the corpus.
        (
            "Copyright 2025 by the California Department of Conservation California Geological "
            "Survey. All rights reserved. No part of this publication may be reproduced without "
            "written consent of the California Geological Survey.",
            None,
            None,
            "restricted",
        ),
        (
            "ISGS information is the property of and copyrighted by the Board of Trustees of the "
            "University of Illinois with all rights reserved.",
            None,
            None,
            "restricted",
        ),
        (
            "None",
            "Copyright ©2005 by the Louisiana Geological Survey",
            None,
            "restricted",
        ),
        (
            "None. Acknowledgment of the Indiana Geological and Water Survey would be appreciated.",
            None,
            "COPYRIGHT 2023 THE TRUSTEES OF INDIANA UNIVERSITY, INDIANA GEOLOGICAL AND WATER "
            "SURVEY, ALL RIGHTS RESERVED",
            "restricted",
        ),
        ("Not for commercial resale.", None, None, "restricted"),
        ("Licensed under CC BY-NC 4.0.", None, None, "restricted"),
        (
            "Any hard copies or published datasets utilizing these datasets shall clearly indicate "
            "their source.",
            None,
            None,
            "attribution",
        ),
        (
            "Citation of the Colorado Geological Survey required",
            "None",
            None,
            "attribution",
        ),
        (
            "User should acknowledge data development by the Kansas Geological Survey.",
            None,
            None,
            "attribution",
        ),
        (
            "The Geological Survey of Alabama should be acknowledged as the originator of the data.",
            None,
            None,
            "attribution",
        ),
        (
            "Users should cite the Oklahoma Geological Survey as the original source of the data. "
            "There are no restrictions on the distribution of the data.",
            None,
            None,
            "attribution",
        ),
        (
            None,
            None,
            "Although this information product, for the most part, is in the public "
            "domain, it also may contain copyrighted material as noted in the text. Permission to "
            "reproduce copyrighted items must be secured from the copyright owner.",
            "public_domain",
        ),
        (
            "None. Users are advised to read the dataset's metadata thoroughly to understand "
            "appropriate use and data limitations.",
            "None",
            None,
            "public_domain",
        ),
        (
            "Data should not be used at higher resolution than 1:24,000 scale.\n\nNo Constraints",
            None,
            None,
            "public_domain",
        ),
        # Disclaimers say nothing about rights.
        (
            "These data are not intended for use at scales other than the published scale "
            "(1:50,000) and are designed for use in general planning.",
            "None",
            None,
            "unknown",
        ),
        (
            "By using these data the user acknowledges that they may contain errors.",
            None,
            None,
            "unknown",
        ),
        (None, "None", None, "unknown"),
        (None, None, None, "unknown"),
    ],
)
def test_classify_terms(use, access, liab, cls):
    got, evidence = st.classify_terms(use, access, liab)
    assert got == cls
    assert (evidence is None) == (cls == "unknown")


def test_third_party_base_layer_licences_are_ignored():
    agrc = (
        "Data released to the Receiving Agency (RA) remains the property of the "
        "originating data source and cannot be reproduced for sale by the RA without the "
        "written consent of that data source."
    )
    esri = (
        "Proprietary Rights and Copyright: Licensee acknowledges that the Data and Related "
        "Materials contain proprietary and confidential property of ESRI and its licensor(s)."
    )
    assert st.classify_terms(agrc) == ("unknown", None)
    assert st.classify_terms(esri) == ("unknown", None)
    assert st.classify_terms(
        "None, The USDA-FSA Aerial Photography Field Office asks to be "
        "credited in derived products."
    ) == ("unknown", None)


def test_evidence_stays_in_its_field_and_keeps_the_match():
    cls, ev = st.classify_terms(
        "Data should not be used at scales greater than 1:100,000.",
        "None. Acknowledgment of the IGWS would be appreciated.",
        "COPYRIGHT 2024 THE TRUSTEES OF INDIANA UNIVERSITY, ALL RIGHTS RESERVED The information "
        "on these media is proprietary",
    )
    assert cls == "restricted"
    assert ev.startswith("COPYRIGHT 2024")
    long = (
        "This research is supported by the U. S. Geological Survey under award 04HQAG0073 "
        + "and the views and conclusions are those of the authors " * 8
        + "Copyright ©2005 by the Louisiana Geological Survey."
    )
    cls, ev = st.classify_terms(long)
    assert (
        cls == "restricted"
        and "Copyright ©2005" in ev
        and len(ev) <= st.MAX_EVIDENCE + 40
    )


def test_classify_evidence_is_the_sentence():
    cls, ev = st.classify_terms(
        "Data are generalized. Citation of the CGS is required. Use at 1:24,000."
    )
    assert cls == "attribution"
    assert ev == "Citation of the CGS is required."
    assert (
        st.classify_terms(
            "Any hardcopies utilizing these datasets shall clearly indicate "
            "their source. Use at 1:24,000."
        )[1]
        == "Any hardcopies utilizing these datasets shall clearly indicate their source."
    )
    assert (
        st.classify_terms(
            "None. Acknowledgment of the U.S. Geological Survey would be appreciated."
        )[1]
        == "Acknowledgment of the U.S. Geological Survey would be appreciated."
    )


def _file(ref, path, use=None, access=None, liab=None):
    return {
        "filereference_id": ref,
        "member_path": path,
        "use_constraints": use,
        "access_constraints": access,
        "distribution_liability": liab,
    }


def test_classify_dataset_strictest_file_and_publisher():
    files = [
        _file("a", "x.xml", use="None"),
        _file("a", "y.xml", use="Please cite the survey."),
    ]
    c = st.classify_dataset(files, None)
    assert (c.terms_class, c.metadata_class, c.publisher_class, c.basis) == (
        "attribution",
        "attribution",
        None,
        "metadata",
    )
    assert (c.filereference_id, c.member_path) == ("a", "y.xml")

    # The publisher's website is stricter: it wins, and the evidence is its summary.
    pub = {"terms_class": "restricted", "summary": "All content copyrighted."}
    c = st.classify_dataset(files, pub)
    assert (c.terms_class, c.basis, c.evidence) == (
        "restricted",
        "publisher",
        "All content copyrighted.",
    )
    assert c.filereference_id is None

    # Metadata can't make a dataset looser than its publisher's terms.
    c = st.classify_dataset(
        [_file("a", "x.xml", use="None")],
        {"terms_class": "attribution", "summary": "Credit us."},
    )
    assert (c.terms_class, c.metadata_class, c.basis) == (
        "attribution",
        "public_domain",
        "publisher",
    )

    c = st.classify_dataset(
        [_file("a", "y.xml", use="Please cite.")],
        {"terms_class": "attribution", "summary": "Credit us."},
    )
    assert c.basis == "both"


def test_classify_dataset_unknown():
    c = st.classify_dataset([_file("a", "x.xml", use="Use at 1:24,000 only.")], None)
    assert (c.terms_class, c.metadata_class, c.basis, c.evidence) == (
        "unknown",
        None,
        "none",
        None,
    )
    c = st.classify_dataset(
        [], {"terms_class": "unknown", "summary": "No terms found."}
    )
    assert (c.terms_class, c.publisher_class, c.basis) == ("unknown", "unknown", "none")


def test_wanted_member_and_priority():
    assert st.wanted_member("a/b.shp.xml", "xml-fgdc")
    assert not st.wanted_member("__MACOSX/a/._b.xml", "xml-fgdc")
    assert not st.wanted_member("a/._b.xml", "xml-fgdc")
    assert st.wanted_member("c34_dvd/metadata/sandrock_meta.xml", "xml")
    assert st.wanted_member("roads.shp.xml", "xml")
    assert not st.wanted_member("dem.tif.aux.xml", "xml")
    paths = [
        "pkg/shp/poly.shp.xml",
        "pkg/geol.lyr.xml",
        "pkg/metadata/pkg.txt",
        "pkg/a.shp.xml",
    ]
    assert sorted(paths, key=st.member_priority) == [
        "pkg/metadata/pkg.txt",
        "pkg/a.shp.xml",
        "pkg/shp/poly.shp.xml",
        "pkg/geol.lyr.xml",
    ]


def test_nested_split():
    assert st.nested_split("a/foo_unz/b/x.xml") == ("a/foo_unz", "b/x.xml")
    assert st.nested_split("a/b/x.xml") is None


class _Body(io.BytesIO):
    def iter_chunks(self, size):
        while chunk := self.read(size):
            yield chunk


class _FakeS3:
    """get_object (with Range) and head_object over one object."""

    def __init__(self, data: bytes):
        self.data = data
        self.gets = 0

    def head_object(self, Bucket, Key):
        return {"ContentLength": len(self.data), "ETag": '"e"'}

    def get_object(self, Bucket, Key, Range=None, **kw):
        self.gets += 1
        body = self.data
        if Range:
            a, _, b = Range.removeprefix("bytes=").partition("-")
            body = self.data[int(a) : int(b) + 1] if b else self.data[int(a) :]
        return {"Body": _Body(body), "ContentLength": len(body), "ETag": '"e"'}


def _key(data: bytes, name: str) -> str:
    """A raw-download key: s3_cache checks the sha256 in it."""
    return f"rocktalk/page/{hashlib.sha256(data).hexdigest()}/{name}"


def test_reader_zip_members_and_nested(tmp_path):
    inner = tmp_path / "inner.zip"
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("in/meta.xml", FGDC_XML)
    outer = tmp_path / "pkg.zip"
    with zipfile.ZipFile(outer, "w") as zf:
        zf.writestr("pkg/metadata.txt", FGDC_TEXT)
        zf.writestr(
            "pkg/poly.shp.xml", "<metadata><idinfo><citation/></idinfo></metadata>"
        )
        zf.writestr("pkg/sub.zip", inner.read_bytes())
    data = outer.read_bytes()
    reader = st.Reader(_FakeS3(data), "bucket", max_download_bytes=10**6)
    ref = {"storage_key": _key(data, "pkg.zip"), "file_size": len(data)}
    paths = sorted(
        ["pkg/poly.shp.xml", "pkg/metadata.txt", "pkg/sub_unz/in/meta.xml"],
        key=st.member_priority,
    )
    res = reader.read(ref, paths)
    got = {r.member_path: r for r in res}
    assert got["pkg/metadata.txt"].terms.use_constraints.startswith("ISGS information")
    assert got["pkg/sub_unz/in/meta.xml"].terms.standard == "fgdc"
    # Two files with terms are enough: the rest of the list isn't reported.
    assert len(res) == 2


def test_reader_reports_missing_members(tmp_path):
    outer = tmp_path / "pkg.zip"
    with zipfile.ZipFile(outer, "w") as zf:
        zf.writestr(
            "pkg/a.shp.xml", "<metadata><idinfo><citation/></idinfo></metadata>"
        )
    data = outer.read_bytes()
    reader = st.Reader(_FakeS3(data), "bucket", max_download_bytes=10**6)
    ref = {"storage_key": _key(data, "pkg.zip"), "file_size": len(data)}
    res = reader.read(ref, ["pkg/a.shp.xml", "pkg/gone.xml"])
    assert [(r.member_path, r.terms, r.error) for r in res] == [
        ("pkg/a.shp.xml", None, None),
        ("pkg/gone.xml", None, "not read: member not found in the zip"),
    ]


def test_reader_reports_oversized_members(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "MAX_METADATA_BYTES", 1000)
    outer = tmp_path / "pkg.zip"
    with zipfile.ZipFile(outer, "w") as zf:
        zf.writestr("pkg/big.shp.xml", FGDC_XML + "<!--" + "x" * 5000 + "-->")
        zf.writestr("pkg/small.xml", FGDC_XML)
    data = outer.read_bytes()
    reader = st.Reader(_FakeS3(data), "bucket", max_download_bytes=10**6)
    ref = {"storage_key": _key(data, "pkg.zip"), "file_size": len(data)}
    big, small = reader.read(ref, ["pkg/big.shp.xml", "pkg/small.xml"])
    assert big.terms is None and "over the 0 MB metadata file limit" in big.error
    assert small.terms.standard == "fgdc"


def test_reader_skips_big_non_zip_archives():
    s3 = _FakeS3(b"7z\xbc\xaf\x27\x1c" + b"\0" * 100)
    reader = st.Reader(s3, "bucket", max_download_bytes=50)
    ref = {"storage_key": _key(s3.data, "pkg.7z"), "file_size": 10**9}
    [r] = reader.read(ref, ["a.xml", "b.xml"])
    assert r.terms is None and r.error.startswith("not read: the archive is 1000 MB")
    assert s3.gets == 0


def test_reader_plain_metadata_file():
    s3 = _FakeS3(FGDC_XML.encode())
    reader = st.Reader(s3, "bucket", max_download_bytes=50)
    ref = {"storage_key": _key(s3.data, "of06_1276.xml"), "file_size": len(s3.data)}
    [r] = reader.read(ref, ["of06_1276.xml"])
    assert r.terms.standard == "fgdc"


def _write_csv(tmp_path, rows):
    p = tmp_path / "pt.csv"
    head = "publisher,terms_class,terms_url,checked_on,summary,decision,decision_note\n"
    p.write_text(head + "\n".join(rows) + "\n")
    return p


def test_read_publisher_csv(tmp_path):
    p = _write_csv(
        tmp_path,
        [
            'U.S. Geological Survey,public_domain,https://usgs.gov/x,2026-11-22,"Federal work",,',
            'Some Survey,unknown,,,"No terms on the site",,',
            'Strict Survey,restricted,https://s.gov,2026-11-22,"All rights reserved",pending,ask',
            'Open Survey,restricted,https://o.gov,2026-11-22,"No resale",permitted,"value-added use"',
        ],
    )
    rows = st.read_publisher_csv(p)
    assert [r["decision"] for r in rows] == ["none", "none", "pending", "permitted"]
    assert rows[1]["terms_url"] is None


@pytest.mark.parametrize(
    "row,msg",
    [
        ('X,maybe,https://a,2026-11-22,"s",,', "terms_class"),
        ('X,restricted,,2026-11-22,"s",,', "terms_url and checked_on"),
        ('X,restricted,https://a,2026-11-22,"s",later,', "decision"),
        ("X,unknown,,,,,", "summary"),
    ],
)
def test_read_publisher_csv_rejects(tmp_path, row, msg):
    with pytest.raises(SystemExit, match=msg):
        st.read_publisher_csv(_write_csv(tmp_path, [row]))


def test_read_publisher_csv_dataset_use(tmp_path):
    p = tmp_path / "pt.csv"
    p.write_text(
        "publisher,terms_class,terms_url,checked_on,summary,decision,decision_note,"
        "dataset_use\n"
        'Open Survey,restricted,https://o.gov,2026-11-22,"No resale",permitted,"policy",'
        "permitted\n"
        'Some Survey,unknown,,,"No terms",,,\n'
    )
    assert [r["dataset_use"] for r in st.read_publisher_csv(p)] == ["permitted", None]
    p.write_text(p.read_text().replace(',"policy",permitted', ",,permitted"))
    with pytest.raises(SystemExit, match="decision_note"):
        st.read_publisher_csv(p)
    p.write_text(p.read_text().replace(",,permitted", ',"x",maybe'))
    with pytest.raises(SystemExit, match="dataset_use"):
        st.read_publisher_csv(p)


def test_read_publisher_csv_rejects_duplicates(tmp_path):
    p = _write_csv(tmp_path, ['X,unknown,,,"a",,', 'X,unknown,,,"b",,'])
    with pytest.raises(SystemExit, match="twice"):
        st.read_publisher_csv(p)


def test_publisher_csv_in_repo_is_valid():
    if st.PUBLISHER_CSV.exists():
        rows = st.read_publisher_csv(st.PUBLISHER_CSV)
        assert rows
