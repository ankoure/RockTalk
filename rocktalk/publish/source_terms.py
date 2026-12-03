"""Each source's use constraints and attribution terms (#182).

A paid product that serves the corpus's polygons and descriptions has to
know which sources allow it. USGS data is public domain; state surveys'
terms vary. This script records them in three tables
(migrations/025_source_terms.sql):

* ``metadata_terms``: what each downloaded metadata file says. FGDC
  ``idinfo/useconst``, ``idinfo/accconst``, ``distinfo/distliab`` and
  ``idinfo/datacred``, the ISO 19115 legal constraints, and their ArcGIS
  item-metadata equivalents (``dataIdInfo/resConst``), one row per file.
* ``publisher_terms``: each publisher's website terms, researched by hand,
  with the URL and the date checked, and the decision taken for publishers
  whose terms restrict use. Loaded from ``publisher_terms.csv``.
* ``dataset_terms``: one class per dataset RockTalk serves (ingested, or
  holding map units, such as the PDF-only datasets #34's DMU reader filled),
  the stricter of what its metadata says and what its publisher's website
  says:

  public_domain  no conditions on use: a public-domain statement, a US
                 federal work, CC0, or metadata saying there are no use
                 constraints ("None")
  attribution    use is free, but the source must be credited
  restricted     copyright reserved, no reproduction or resale without
                 permission, non-commercial only, a licence agreement, ...
  unknown        neither the metadata nor the publisher's website says

  The publisher's website terms cover everything it distributes, so a
  dataset's metadata can make its class stricter but never looser: a
  "None" in the metadata doesn't waive the publisher's copyright notice.

Subcommands:
    extract [--publisher P] [--dataset-id ID ...] [--refresh] [--max-download-mb N]
            read the metadata files of served datasets from S3 into
            metadata_terms. Zip members are read with Range requests; other
            archives are downloaded whole only up to --max-download-mb
            (default 50), and the rest are recorded as unread. Files already
            read are skipped unless --refresh.
    load-publishers [CSV]   replace publisher_terms with the CSV
                            (default publisher_terms.csv next to this script)
    classify                recompute dataset_terms for every served dataset
    report [--csv OUT]      datasets and polygons per class by publisher, the
                            unknowns, and the restricted publishers' decisions
    show PATH ...           print the terms and class of local metadata files

Typical order:
    source_terms.py extract && source_terms.py load-publishers
    && source_terms.py classify && source_terms.py report

Acceptance (#182, #233):
    SELECT count(*) FROM dataset d LEFT JOIN dataset_terms t ON t.dataset_id = d.id
     WHERE (d.status = 'ingested' OR EXISTS (SELECT 1 FROM map_unit m
                                               WHERE m.dataset_id = d.id))
       AND t.dataset_id IS NULL;                                       -- 0
    and every publisher with a restricted dataset has a decision in
    publisher_terms ('report' checks both, and counts described units with
    no class).
"""

from __future__ import annotations

import argparse
import csv
import html
import logging
import os
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

if __package__ in (
    None,
    "",
):  # run as rocktalk/publish/source_terms.py: put rocktalk/ on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import s3_cache
from ingest import sidecars
from nlp import terms as NT


log = logging.getLogger("source_terms")

PUBLISHER_CSV = Path(__file__).with_name("publisher_terms.csv")

CLASSES = ("public_domain", "attribution", "restricted", "unknown")
# Strictness: the stricter class wins when sources disagree.
RANK = {"unknown": 0, "public_domain": 1, "attribution": 2, "restricted": 3}
# For publishers with restricted datasets. 'permitted': the terms allow
# RockTalk's use as it is (free, credited, value-added), or the publisher
# granted permission; decision_note says which.
DECISIONS = ("none", "pending", "ask_permission", "permitted", "exclude_paid", "drop")
# Whether the publisher's text may go in a public release of the training
# dataset (#233, nlp/terms.py). Empty: not asked, or no answer yet.
DATASET_USES = ("permitted", "refused")

# The datasets that need a class: every one RockTalk serves text or
# polygons from. That is the ingested ones, and also skipped or failed
# datasets whose units came from somewhere else, such as a PDF's DMU
# (#34, the PDF DMU gap run): 221 of them had no class on 2026-12-03.
SERVED = """(d.status = 'ingested'
       OR EXISTS (SELECT 1 FROM map_unit m WHERE m.dataset_id = d.id))"""

# extract: metadata files read per downloaded file, at most, in priority
# order; reading stops early once this many stated terms. A package's
# shapefiles repeat the same boilerplate.
MAX_FILES_PER_REF = 5
ENOUGH_WITH_TERMS = 2
# ArcGIS metadata can carry a base64 thumbnail: 7-26 MB files exist (VGS
# Groton, UGS OFR-734). Bigger members are recorded as unread.
MAX_METADATA_BYTES = 32 * 1024 * 1024


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


@dataclass
class Terms:
    """The terms one metadata file states. Text is whitespace-normalised;
    several statements of one kind are joined with a blank line."""

    standard: str  # 'fgdc' | 'iso19115' | 'arcgis'
    use_constraints: str | None = None
    access_constraints: str | None = None
    distribution_liability: str | None = None
    data_credit: str | None = None

    def any(self) -> bool:
        return bool(
            self.use_constraints
            or self.access_constraints
            or self.distribution_liability
            or self.data_credit
        )


_TAG_RE = re.compile(r"<[^>]+>")
# Unfilled template text (ArcGIS / USGS metadata wizards):
# "REQUIRED: Restrictions and legal prerequisites for using the data set ..."
_PLACEHOLDER_RE = re.compile(r"^\s*REQUIRED:")


def _clean(text: str | None) -> str | None:
    """Whitespace-normalised text. ArcGIS stores rich text as escaped HTML
    (``&lt;DIV&gt;...``), so markup is unescaped and dropped first."""
    if not text:
        return None
    if "<" in text or "&lt;" in text or "&amp;" in text:
        text = html.unescape(_TAG_RE.sub(" ", html.unescape(text)))
        text = _TAG_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text or _PLACEHOLDER_RE.match(text):
        return None
    return text


def _join(parts: list[str | None]) -> str | None:
    seen: list[str] = []
    for p in parts:
        p = _clean(p)
        if p and p not in seen:
            seen.append(p)
    return "\n\n".join(seen) or None


_local = sidecars._local

# ISO 19115 MD_RestrictionCode values, by ArcGIS's numeric RestrictCd.
_RESTRICTION_CODES = {
    "001": "copyright",
    "002": "patent",
    "003": "patentPending",
    "004": "trademark",
    "005": "license",
    "006": "intellectualPropertyRights",
    "007": "restricted",
    "008": "otherRestrictions",
}


def _code(el: ET.Element) -> str | None:
    """An MD_RestrictionCode element's value: codeListValue (ISO 19139) or
    value (ArcGIS RestrictCd), else its text."""
    for sub in el.iter():
        v = sub.get("codeListValue") or sub.get("value") or (sub.text or "").strip()
        if v:
            return _RESTRICTION_CODES.get(v, v)
    return None


def _text_of(el: ET.Element) -> str:
    return " ".join(t for t in el.itertext() if t.strip())


def _xml_terms(root: ET.Element) -> Terms | None:
    use: list[str | None] = []
    access: list[str | None] = []
    liab: list[str | None] = []
    credit: list[str | None] = []
    standards: list[str] = []

    # FGDC CSDGM: only under idinfo / distinfo (metainfo/metuc is about the
    # metadata record, not the data).
    for parent in root.iter():
        t = _local(parent.tag)
        if t not in ("idinfo", "distinfo"):
            continue
        for child in parent:
            c = _local(child.tag)
            if t == "idinfo" and c == "useconst":
                use.append(_text_of(child))
            elif t == "idinfo" and c == "accconst":
                access.append(_text_of(child))
            elif t == "idinfo" and c == "datacred":
                credit.append(_text_of(child))
            elif t == "distinfo" and c == "distliab":
                liab.append(_text_of(child))
    if _join(use + access + liab + credit):
        standards.append("fgdc")

    # ArcGIS item metadata: dataIdInfo/resConst/{Consts,LegConsts,SecConsts}
    # and dataIdInfo/idCredit. mdConst (metadata constraints) is skipped.
    arc: list[str | None] = []
    for info in root.iter():
        if _local(info.tag) != "dataidinfo":
            continue
        for child in info:
            c = _local(child.tag)
            if c == "idcredit":
                credit.append(child.text)
                arc.append(child.text)
            elif c == "resconst":
                for el in child.iter():
                    e = _local(el.tag)
                    if e in ("uselimit", "othconsts"):
                        use.append(el.text)
                        arc.append(el.text)
                    elif e == "useconsts":
                        use.append(_code(el))
                        arc.append(_code(el))
                    elif e == "accessconsts":
                        access.append(_code(el))
                        arc.append(_code(el))
    if _join(arc):
        standards.append("arcgis")

    # ISO 19139 (gmd:) and 19115-3 (mco:): resourceConstraints, not
    # metadataConstraints.
    iso: list[str | None] = []
    for rc in root.iter():
        if _local(rc.tag) != "resourceconstraints":
            continue
        for el in rc.iter():
            e = _local(el.tag)
            if e in ("uselimitation", "otherconstraints"):
                v = _text_of(el)
                use.append(v)
            elif e == "useconstraints":
                v = _code(el)
                use.append(v)
            elif e == "accessconstraints":
                v = _code(el)
                access.append(v)
            else:
                continue
            iso.append(v)
    for el in root.iter():
        if _local(el.tag) == "credit":
            credit.append(_text_of(el))
            iso.append(_text_of(el))
    if _join(iso):
        standards.append("iso19115")

    if not standards:
        return None
    return Terms(standards[0], _join(use), _join(access), _join(liab), _join(credit))


# FGDC indented-text form.
_TXT_FIELDS = {
    "Use_Constraints": "use_constraints",
    "Access_Constraints": "access_constraints",
    "Distribution_Liability": "distribution_liability",
    "Data_Set_Credit": "data_credit",
}
_TXT_KEY = sidecars._TXT_KEY


def _text_terms(text: str) -> Terms | None:
    """FGDC indented text: a field's value is the rest of its line plus every
    following line up to the next ``Key:`` at the same or a shallower indent,
    so deeper ``Note:`` lines stay part of the value."""
    found: dict[str, list[str]] = {f: [] for f in _TXT_FIELDS.values()}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = _TXT_KEY.match(lines[i])
        field = _TXT_FIELDS.get(m.group("key")) if m else None
        i += 1
        if not field:
            continue
        indent = len(m.group("indent").expandtabs(4))
        parts = [m.group("val")]
        while i < len(lines):
            k = _TXT_KEY.match(lines[i])
            if k and len(k.group("indent").expandtabs(4)) <= indent:
                break
            parts.append(lines[i])
            i += 1
        found[field].append(" ".join(parts))
    terms = Terms("fgdc", **{f: _join(v) for f, v in found.items()})
    return terms if terms.any() else None


def read_metadata_text(path: Path) -> str:
    """A metadata file's text: UTF-8, else cp1252, at most MAX_METADATA_BYTES
    (sidecars._read_text stops at 5 MB, which cuts thumbnail-laden XML short)."""
    with open(path, "rb") as fh:
        raw = fh.read(MAX_METADATA_BYTES)
    for enc in ("utf-8", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_terms(text: str) -> Terms | None:
    """The terms a metadata file states (FGDC XML or text, ISO 19115 XML,
    ArcGIS item metadata), or None if it states none."""
    stripped = text.lstrip("﻿ \t\r\n")
    if stripped.startswith("<"):
        try:
            root = ET.fromstring(stripped.encode("utf-8"))
        except ET.ParseError as e:
            log.debug("metadata XML unparsable: %s", e)
            return None
        return _xml_terms(root)
    return _text_terms(text)


# ---------------------------------------------------------------------------
# Classifying
# ---------------------------------------------------------------------------


def _rx(*patterns: str) -> list[re.Pattern]:
    return [re.compile(p, re.IGNORECASE) for p in patterns]


# Read in every field: use, access and liability. Publishers put copyright
# notices in any of them (IGWS and IDNR in distliab, LGS in accconst).
RESTRICTED = _rx(
    r"all rights reserved",
    r"\bcopyright(?:ed)?\s*(?:©|\(c\))?\s*(?:\d{4}|by\b)",
    r"©\s*\d{4}",
    r"\bproperty of\b",
    r"\bproprietary to\b",
    r"\b(?:no part of|may not|shall not|must not|cannot)\b[^.;]{0,80}?"
    r"\b(?:reproduc|redistribut|resell|resale|sell\b|sold\b|sublicens|copied\b)\w*",
    r"\bwithout (?:the )?(?:prior |express |expressed )?(?:written )?(?:permission|consent)\b",
    r"\bnon-?commercial\b",
    r"\bnot for (?:commercial|resale|sale)\b",
    r"\bfor (?:personal|internal|educational|research|non-?profit)\b[^.;]{0,30}?\buse only\b",
    r"\bcommercial (?:use|purposes?)\b[^.;]{0,40}?\b(?:prohibit|not (?:permitted|allowed)|requires?)",
    r"\b(?:end[- ]user )?licen[cs]e agreement\b",
    r"\bcc[- ]by[- ](?:nc|nd)\b",
    r"\bcreative ?commons attribution[- ](?:non-?commercial|no ?deriv)",
    r"\bnot (?:in )?(?:the )?public domain\b",
)
ATTRIBUTION = _rx(
    r"\bcit(?:e|ed|ing|ation)\b",
    r"\backnowledged\b",
    r"\backnowledge?ment\b",
    r"\backnowledg(?:e|ing)\s+(?:the\s+)?(?!that\b)(?:[\w&.,-]+\s+){0,8}?"
    r"(?:as\s+the\s+)?(?:source|originator|author|survey|division|department|bureau|"
    r"usgs|agency|university|data development)",
    r"\bcredit(?:ed)?\b",
    r"\bindicate (?:their|the|its) (?:source|origin)\b",
    r"\bas the (?:original |data )?(?:source|originator)\b",
    r"\battribution\b",
    r"\bcc[- ]by\b",
)
PUBLIC_DOMAIN = _rx(
    r"\bpublic domain\b",
    r"\bcc0\b",
    r"\bcreative ?commons zero\b",
    r"\bno restrictions? on (?:the )?(?:use|distribution|access|reproduction)\b",
)
# Licences of third-party base layers that publishers bundle with a map:
# the state boundary from Utah's AGRC ("Data released to the Receiving
# Agency (RA) remains the property of the originating data source ..."),
# ESRI Data & Maps ("... proprietary and confidential property of ESRI and its
# licensor(s)"), USDA NAIP orthophotos on MGS atlas DVDs ("The USDA-FSA Aerial
# Photography Field Office asks to be credited"). RockTalk serves only the
# geologic polygons and their units, so a file stating one of these says
# nothing about the map's own terms.
THIRD_PARTY = _rx(
    r"\bReceiving Agency\b",
    r"\bAutomated Geographic Reference Center\b",
    r"\bESRI and its licensors?\b",
    r"\bAerial Photography Field Office\b",
)
# A sentence of the use-constraint statement that says there are none
# ("None. Users are advised to read the metadata ...", WSGS's "... scale.
# No Constraints"). Only use_constraints counts: "Access_Constraints: None"
# is about getting the data, not about using it.
NO_CONSTRAINTS = re.compile(
    r"^\s*(?:none|no constraints?|no use constraints?|no restrictions?|unrestricted|"
    r"not applicable|n/?a)\b\s*(?:[.;:]|$)",
    re.IGNORECASE,
)

# A sentence ends at a full stop that doesn't follow a capital ("U.S.
# Geological Survey" is one sentence), or at a newline between fields.
_BOUNDARY = re.compile(r"(?<![A-Z])[.;]\s+|\n")
MAX_EVIDENCE = 300


def _hit(patterns: list[re.Pattern], text: str) -> str | None:
    best = None
    for p in patterns:
        m = p.search(text)
        if m and (best is None or m.start() < best.start()):
            best = m
    if best is None:
        return None
    # The sentence around the match, for the evidence column. Fields are
    # joined with newlines, which end a sentence too.
    starts = [m.end() for m in _BOUNDARY.finditer(text, 0, best.start())]
    start = starts[-1] if starts else 0
    after = _BOUNDARY.search(text, best.end())
    end = after.start() + 1 if after else len(text)
    if end - start > MAX_EVIDENCE:
        # A run-on sentence: keep a window around the match itself.
        start = max(start, best.start() - MAX_EVIDENCE // 3)
        end = min(end, max(best.end(), start + MAX_EVIDENCE))
    return text[start:end].strip()


def classify_terms(
    use: str | None, access: str | None = None, liability: str | None = None
) -> tuple[str, str | None]:
    """(class, evidence) for one metadata file's statements. The evidence is
    the sentence that decided it; ``unknown`` means the file says nothing
    about rights (scale and accuracy disclaimers only)."""
    every = "\n".join(t for t in (use, access, liability) if t)
    if not every or _hit(THIRD_PARTY, every):
        return "unknown", None
    if ev := _hit(RESTRICTED, every):
        return "restricted", ev
    if ev := _hit(ATTRIBUTION, every):
        return "attribution", ev
    if ev := _hit(PUBLIC_DOMAIN, every):
        return "public_domain", ev
    for sentence in _BOUNDARY.split(use or ""):
        if NO_CONSTRAINTS.match(sentence):
            return "public_domain", sentence.strip()
    return "unknown", None


def stricter(a: str | None, b: str | None) -> str:
    a, b = a or "unknown", b or "unknown"
    return a if RANK[a] >= RANK[b] else b


@dataclass
class DatasetClass:
    terms_class: str
    metadata_class: str | None
    publisher_class: str | None
    basis: str  # 'metadata' | 'publisher' | 'both' | 'none'
    evidence: str | None
    filereference_id: str | None
    member_path: str | None


def classify_dataset(files: list[dict], publisher: dict | None) -> DatasetClass:
    """The class of one dataset from its metadata_terms rows (``files``) and
    its publisher_terms row. The strictest file decides the metadata class;
    then the stricter of that and the publisher's class wins."""
    meta_cls, meta_ev, meta_file = None, None, None
    for f in sorted(files, key=lambda f: (f["filereference_id"], f["member_path"])):
        cls, ev = classify_terms(
            f.get("use_constraints"),
            f.get("access_constraints"),
            f.get("distribution_liability"),
        )
        if cls != "unknown" and (meta_cls is None or RANK[cls] > RANK[meta_cls]):
            meta_cls, meta_ev, meta_file = cls, ev, f
    pub_cls = publisher["terms_class"] if publisher else None
    if pub_cls == "unknown":
        pub_cls = None
    final = stricter(meta_cls, pub_cls)
    from_meta = meta_cls is not None and meta_cls == final
    from_pub = pub_cls is not None and pub_cls == final
    basis = (
        "both"
        if from_meta and from_pub
        else "metadata"
        if from_meta
        else "publisher"
        if from_pub
        else "none"
    )
    if from_meta:
        evidence = meta_ev
    elif from_pub:
        evidence = publisher.get("summary")
    else:
        evidence = None
    return DatasetClass(
        final,
        meta_cls,
        publisher["terms_class"] if publisher else None,
        basis,
        evidence,
        meta_file["filereference_id"] if from_meta else None,
        meta_file["member_path"] if from_meta else None,
    )


# ---------------------------------------------------------------------------
# Reading metadata files out of the downloads
# ---------------------------------------------------------------------------

_SEVEN_ZIP = {".7z", ".mpk", ".mpkx", ".lpk", ".lpkx", ".ppkx", ".gpk"}
_TAR = (".tar", ".tar.gz", ".tgz", ".tar.z", ".gz", ".z", ".tar.bz2")
_PLAIN = {".xml", ".met", ".txt", ".htm", ".html"}
# 'xml' members (not sniffed as FGDC) that may still be ISO 19115 or ArcGIS
# metadata. GDAL .aux.xml sidecars and the rest are not.
_XML_METADATA_RE = re.compile(r"(?i)(?:\.shp\.xml|(?:^|/)[^/]*(?:meta|iso)[^/]*\.xml)$")


def _norm(name: str) -> str:
    name = name.replace("\\", "/")
    while name.startswith("./"):
        name = name[2:]
    return name.rstrip("/")


def wanted_member(path: str, kind: str) -> bool:
    """Whether an archive_member row is a metadata file worth reading."""
    if "__MACOSX" in path or PurePosixPath(path).name.startswith("._"):
        return False
    if kind == "xml-fgdc":
        return True
    return kind == "xml" and bool(_XML_METADATA_RE.search(path))


def member_priority(path: str) -> tuple:
    """Sort key: a package's own metadata file first ('metadata/', '*meta*'),
    layer files ('.lyr.xml') and table sidecars ('.csv.xml') last, then
    shallower paths."""
    p = path.lower()
    name = PurePosixPath(p).name
    return (
        "meta" not in p,
        name.endswith((".lyr.xml", ".csv.xml", ".txt.xml", ".dbf.xml")),
        p.count("/"),
        len(p),
        p,
    )


def nested_split(path: str) -> tuple[str, str] | None:
    """('a/foo_unz', 'x.xml') for a member of a nested archive, which the
    ingester expands next to itself as ``foo_unz/`` (expand_archive)."""
    parts = path.split("/")
    for i, part in enumerate(parts[:-1]):
        if part.endswith("_unz"):
            return "/".join(parts[: i + 1]), "/".join(parts[i + 1 :])
    return None


def _suffix(key: str) -> str:
    k = key.lower()
    for s in (".tar.gz", ".tar.z", ".tar.bz2"):
        if k.endswith(s):
            return s
    return PurePosixPath(k).suffix


@dataclass
class ReadResult:
    member_path: str
    terms: Terms | None = None
    error: str | None = None


class Reader:
    """Reads metadata members out of one downloaded file in S3."""

    def __init__(self, s3, bucket: str, max_download_bytes: int):
        self.s3, self.bucket = s3, bucket
        self.max_download = max_download_bytes

    def _cached(self, key: str) -> bool:
        root = s3_cache.cache_root()
        return (
            root is not None and s3_cache.object_path(root, self.bucket, key).is_file()
        )

    def _parse(self, path: Path) -> Terms | None:
        return parse_terms(read_metadata_text(path))

    def read(self, ref: dict, paths: list[str]) -> list[ReadResult]:
        """``paths`` in priority order; stops after ENOUGH_WITH_TERMS state terms."""
        key, size = ref["storage_key"], ref["file_size"] or 0
        suffix = _suffix(key)
        work = Path(tempfile.mkdtemp(prefix="terms_"))
        try:
            if suffix in _PLAIN or (
                suffix not in _SEVEN_ZIP
                and not suffix.endswith(_TAR)
                and suffix != ".zip"
                and len(paths) == 1
                and paths[0] == PurePosixPath(key).name
            ):
                # The download is the metadata file itself.
                local = s3_cache.download_file(
                    self.s3, self.bucket, key, work / "metadata"
                )
                return [ReadResult(paths[0], self._parse(local))]
            if suffix in _SEVEN_ZIP or suffix.endswith(_TAR):
                return self._whole(key, size, paths, work)
            try:
                return self._zip(key, size, paths, work)
            except Exception as e:  # not a zip after all, or unreadable remotely
                log.info("%s: range read failed (%s); trying the whole file", key, e)
                return self._whole(key, size, paths, work)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _too_big(self, key: str, size: int, what: str) -> str | None:
        if size > self.max_download and not self._cached(key):
            return (
                f"not read: {what} is {size / 1e6:.0f} MB, over the "
                f"{self.max_download / 1e6:.0f} MB download limit"
            )
        return None

    def _whole(
        self, key: str, size: int, paths: list[str], work: Path
    ) -> list[ReadResult]:
        from ingest import ingest_features as ing

        if err := self._too_big(key, size, "the archive"):
            return [ReadResult(p, error=err) for p in paths[:1]]
        (work / "dl").mkdir(parents=True, exist_ok=True)
        local = s3_cache.download_file(
            self.s3, self.bucket, key, work / "dl" / ("archive" + _suffix(key))
        )
        root = ing.expand_archive(local, work / "x")
        return self._from_root(root, paths)

    def _from_root(self, root: Path, paths: list[str]) -> list[ReadResult]:
        out: list[ReadResult] = []
        for p in paths:
            f = root / p
            if not f.is_file():
                out.append(
                    ReadResult(p, error="not read: member not found in the archive")
                )
                continue
            out.append(ReadResult(p, self._parse(f)))
            if sum(1 for r in out if r.terms) >= ENOUGH_WITH_TERMS:
                break
        return out

    def _zip(
        self, key: str, size: int, paths: list[str], work: Path
    ) -> list[ReadResult]:
        """Direct members by Range read; members of a nested archive by
        fetching that archive member (if small enough) and expanding it."""
        from ingest import ingest_features as ing

        direct = [p for p in paths if nested_split(p) is None]
        nested: dict[str, list[str]] = defaultdict(list)
        for p in paths:
            if (ns := nested_split(p)) is not None:
                nested[ns[0]].append(p)

        results: dict[str, ReadResult] = {}
        found_terms = 0
        if direct:
            want = set(direct)

            def pick(e) -> bool:
                p = _norm(e.filename)
                if p not in want:
                    return False
                if e.file_size > MAX_METADATA_BYTES:
                    results[p] = ReadResult(
                        p,
                        error=(
                            f"not read: {e.file_size / 1e6:.0f} MB, over the "
                            f"{MAX_METADATA_BYTES / 1e6:.0f} MB metadata file limit"
                        ),
                    )
                    return False
                return True

            # zip_members yields in central-directory order; read every wanted
            # member (they're small), then keep the priority order.
            for entry, local in s3_cache.zip_members(
                self.s3, self.bucket, key, work / "m", select=pick
            ):
                p = _norm(entry.filename)
                results[p] = ReadResult(p, self._parse(local))
        for unz_dir, members in nested.items():
            stem_dir = PurePosixPath(unz_dir)
            stem = stem_dir.name[: -len("_unz")]
            inner = {
                str(stem_dir.with_name(stem + s)) for s in ing.NESTED_ARCHIVE_SUFFIXES
            }
            got = list(
                s3_cache.zip_members(
                    self.s3,
                    self.bucket,
                    key,
                    work / "n",
                    select=lambda e: (
                        _norm(e.filename) in inner and e.file_size <= self.max_download
                    ),
                    name=lambda e: (
                        f"inner_{e.index}{PurePosixPath(e.filename).suffix.lower()}"
                    ),
                )
            )
            if not got:
                for p in members:
                    results[p] = ReadResult(
                        p,
                        error="not read: nested archive missing or "
                        "over the download limit",
                    )
                continue
            entry, local = got[0]
            root = ing.expand_archive(local, work / "n" / f"x{entry.index}", depth=2)
            for p in members:
                f = root / nested_split(p)[1]
                results[p] = (
                    ReadResult(p, self._parse(f))
                    if f.is_file()
                    else ReadResult(
                        p, error="not read: member not found in the nested archive"
                    )
                )

        out = []
        for p in paths:
            r = results.get(p) or ReadResult(
                p, error="not read: member not found in the zip"
            )
            out.append(r)
            found_terms += bool(r.terms)
            if found_terms >= ENOUGH_WITH_TERMS:
                break
        return out


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


def _engine():
    from dotenv import load_dotenv
    from sqlalchemy import create_engine

    load_dotenv()
    conn = os.getenv("CONNECTION_STRING")
    if not conn:
        raise SystemExit("CONNECTION_STRING is required")
    return create_engine(conn)


def _s3():
    import boto3

    profile = os.getenv("AWS_PROFILE")
    return (boto3.Session(profile_name=profile) if profile else boto3.Session()).client(
        "s3"
    )


MEMBERS_SQL = f"""
SELECT DISTINCT fr.id::text AS filereference_id, fr.storage_key, fr.file_size,
       am.path, am.kind
  FROM dataset d
  JOIN dataset_file df   ON df.dataset_id = d.id
  JOIN filereference fr  ON fr.id = df.filereference_id
  JOIN archive_member am ON am.filereference_id = fr.id
 WHERE {SERVED}
   AND fr.status = 'downloaded' AND fr.storage_key IS NOT NULL
   AND am.kind IN ('xml-fgdc', 'xml')
"""


def cmd_extract(args) -> None:
    from sqlalchemy import bindparam, text

    engine = _engine()
    bucket = os.getenv("BUCKET_NAME")
    if not bucket:
        raise SystemExit("BUCKET_NAME is required")
    sql, params = MEMBERS_SQL, {}
    if args.publisher:
        sql += " AND d.publisher ILIKE :publisher"
        params["publisher"] = args.publisher
    if args.dataset_id:
        sql += " AND d.id::text IN :ids"
        params["ids"] = tuple(args.dataset_id)
    stmt = text(sql)
    if args.dataset_id:
        stmt = stmt.bindparams(bindparam("ids", expanding=True))
    with engine.connect() as conn:
        rows = conn.execute(stmt, params).mappings().all()
        done = (
            set()
            if args.refresh
            else {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT DISTINCT filereference_id::text FROM metadata_terms "
                        "WHERE read_error IS NULL"
                    )
                )
            }
        )

    refs: dict[str, dict] = {}
    for r in rows:
        if r["filereference_id"] in done or not wanted_member(r["path"], r["kind"]):
            continue
        ref = refs.setdefault(
            r["filereference_id"],
            {
                "id": r["filereference_id"],
                "storage_key": r["storage_key"],
                "file_size": r["file_size"],
                "paths": [],
            },
        )
        ref["paths"].append(r["path"])
    log.info("%d files to read metadata from (%d already read)", len(refs), len(done))

    reader = Reader(_s3(), bucket, int(args.max_download_mb * 1e6))
    n_terms = n_err = 0
    for n, ref in enumerate(sorted(refs.values(), key=lambda r: r["id"]), 1):
        paths = sorted(ref["paths"], key=member_priority)[:MAX_FILES_PER_REF]
        try:
            results = reader.read(ref, paths)
        except s3_cache.EgressCapExceeded:
            raise
        except Exception as e:
            log.warning("ref %s (%s): %s", ref["id"], ref["storage_key"], e)
            results = [
                ReadResult(paths[0], error=f"not read: {type(e).__name__}: {e}"[:500])
            ]
        _store(engine, ref["id"], results)
        n_terms += any(r.terms for r in results)
        n_err += all(r.error for r in results)
        if n % 50 == 0:
            log.info(
                "%d/%d files: %d with terms, %d unread", n, len(refs), n_terms, n_err
            )
    log.info("done: %d files, %d with terms, %d unread", len(refs), n_terms, n_err)


def _store(engine, ref_id: str, results: list[ReadResult]) -> None:
    from sqlalchemy import text

    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM metadata_terms WHERE filereference_id = :id"),
            {"id": ref_id},
        )
        for r in results:
            t = r.terms
            conn.execute(
                text("""
                INSERT INTO metadata_terms
                    (filereference_id, member_path, standard, use_constraints,
                     access_constraints, distribution_liability, data_credit, read_error)
                VALUES (:id, :path, :standard, :use, :access, :liab, :credit, :error)
            """),
                {
                    "id": ref_id,
                    "path": r.member_path,
                    "standard": t.standard if t else None,
                    "use": t.use_constraints if t else None,
                    "access": t.access_constraints if t else None,
                    "liab": t.distribution_liability if t else None,
                    "credit": t.data_credit if t else None,
                    "error": r.error,
                },
            )


def read_publisher_csv(path: Path) -> list[dict]:
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        for i, r in enumerate(csv.DictReader(fh), 2):
            r = {
                k: (v.strip() if isinstance(v, str) else v) or None
                for k, v in r.items()
            }
            if not r.get("publisher"):
                raise SystemExit(f"{path}:{i}: publisher is empty")
            if r.get("terms_class") not in CLASSES:
                raise SystemExit(
                    f"{path}:{i}: terms_class {r.get('terms_class')!r} "
                    f"is not one of {CLASSES}"
                )
            r["decision"] = r.get("decision") or "none"
            if r["decision"] not in DECISIONS:
                raise SystemExit(
                    f"{path}:{i}: decision {r['decision']!r} is not one of {DECISIONS}"
                )
            if r["terms_class"] != "unknown" and not (
                r.get("terms_url") and r.get("checked_on")
            ):
                raise SystemExit(
                    f"{path}:{i}: a researched class needs terms_url and checked_on"
                )
            if not r.get("summary"):
                raise SystemExit(f"{path}:{i}: summary is empty")
            if r.get("dataset_use") not in (None,) + DATASET_USES:
                raise SystemExit(
                    f"{path}:{i}: dataset_use {r['dataset_use']!r} is not empty "
                    f"or one of {DATASET_USES}"
                )
            if r.get("dataset_use") and not r.get("decision_note"):
                raise SystemExit(
                    f"{path}:{i}: a dataset_use needs a decision_note saying why"
                )
            rows.append(r)
    dup = {
        r["publisher"]
        for r in rows
        if sum(x["publisher"] == r["publisher"] for x in rows) > 1
    }
    if dup:
        raise SystemExit(f"{path}: publishers listed twice: {sorted(dup)}")
    return rows


def cmd_load_publishers(args) -> None:
    from sqlalchemy import text

    rows = read_publisher_csv(args.csv)
    with _engine().begin() as conn:
        conn.execute(text("DELETE FROM publisher_terms"))
        for r in rows:
            conn.execute(
                text("""
                INSERT INTO publisher_terms (publisher, terms_class, terms_url, checked_on,
                                             summary, decision, decision_note, dataset_use)
                VALUES (:publisher, :terms_class, :terms_url, :checked_on, :summary,
                        :decision, :decision_note, :dataset_use)
            """),
                {
                    k: r.get(k)
                    for k in (
                        "publisher",
                        "terms_class",
                        "terms_url",
                        "checked_on",
                        "summary",
                        "decision",
                        "decision_note",
                        "dataset_use",
                    )
                },
            )
        known = {
            r[0]
            for r in conn.execute(
                text(f"SELECT DISTINCT publisher FROM dataset d WHERE {SERVED}")
            )
        }
    log.info("loaded %d publishers", len(rows))
    missing = sorted(p for p in known if p and p not in {r["publisher"] for r in rows})
    if missing:
        log.warning("publishers with no row in %s: %s", args.csv.name, missing)


def cmd_classify(args) -> None:
    from sqlalchemy import text

    engine = _engine()
    with engine.connect() as conn:
        datasets = (
            conn.execute(
                text(
                    f"SELECT d.id::text AS id, d.publisher FROM dataset d WHERE {SERVED}"
                )
            )
            .mappings()
            .all()
        )
        files = (
            conn.execute(
                text(f"""
            SELECT DISTINCT df.dataset_id::text AS dataset_id,
                   mt.filereference_id::text AS filereference_id, mt.member_path,
                   mt.use_constraints, mt.access_constraints, mt.distribution_liability
              FROM metadata_terms mt
              JOIN dataset_file df ON df.filereference_id = mt.filereference_id
              JOIN dataset d ON d.id = df.dataset_id
             WHERE mt.standard IS NOT NULL AND {SERVED}
        """)
            )
            .mappings()
            .all()
        )
        pubs = {
            r["publisher"]: dict(r)
            for r in conn.execute(
                text("SELECT publisher, terms_class, summary FROM publisher_terms")
            ).mappings()
        }
    by_ds: dict[str, list[dict]] = defaultdict(list)
    for f in files:
        by_ds[f["dataset_id"]].append(dict(f))

    counts: dict[str, int] = defaultdict(int)
    with engine.begin() as conn:
        conn.execute(
            text(f"""
            DELETE FROM dataset_terms t
             USING dataset d
             WHERE d.id = t.dataset_id AND NOT {SERVED}
        """)
        )
        for d in datasets:
            c = classify_dataset(by_ds.get(d["id"], []), pubs.get(d["publisher"]))
            counts[c.terms_class] += 1
            conn.execute(
                text("""
                INSERT INTO dataset_terms (dataset_id, terms_class, metadata_class,
                       publisher_class, basis, evidence, filereference_id, member_path,
                       classified_at)
                VALUES (:id, :cls, :meta, :pub, :basis, :evidence, :fr, :path, NOW())
                ON CONFLICT (dataset_id) DO UPDATE SET
                       terms_class = EXCLUDED.terms_class,
                       metadata_class = EXCLUDED.metadata_class,
                       publisher_class = EXCLUDED.publisher_class,
                       basis = EXCLUDED.basis, evidence = EXCLUDED.evidence,
                       filereference_id = EXCLUDED.filereference_id,
                       member_path = EXCLUDED.member_path,
                       classified_at = EXCLUDED.classified_at
            """),
                {
                    "id": d["id"],
                    "cls": c.terms_class,
                    "meta": c.metadata_class,
                    "pub": c.publisher_class,
                    "basis": c.basis,
                    "evidence": c.evidence,
                    "fr": c.filereference_id,
                    "path": c.member_path,
                },
            )
    log.info(
        "classified %d datasets: %s",
        len(datasets),
        ", ".join(f"{k} {counts[k]}" for k in CLASSES),
    )


REPORT_SQL = f"""
SELECT d.publisher, t.terms_class, t.basis, count(*) AS datasets,
       coalesce(sum(d.feature_count), 0) AS polygons
  FROM dataset d
  LEFT JOIN dataset_terms t ON t.dataset_id = d.id
 WHERE {SERVED}
 GROUP BY 1, 2, 3
"""

# Described units per class (#233): what the training dataset (#232) can
# carry. ``texts`` counts distinct prose descriptions as ls_tasks.py groups
# them: lowercased, whitespace collapsed, OGDC-8 attribute templates left
# out. ``public_texts``: those a public release may carry (nlp/terms.py).
_TEXT_KEY = "md5(lower(regexp_replace(m.description, '\\s+', ' ', 'g')))"
_PROSE = "m.description !~ '\\[MSU:'"
UNITS_REPORT_SQL = f"""
SELECT coalesce(t.terms_class, 'unclassified') AS terms_class, count(*) AS units,
       count(DISTINCT {_TEXT_KEY}) FILTER (WHERE {_PROSE}) AS texts,
       count(DISTINCT {_TEXT_KEY}) FILTER (WHERE {_PROSE} AND {NT.PUBLIC_SQL}) AS public_texts
  FROM map_unit m
  JOIN dataset d ON d.id = m.dataset_id
  LEFT JOIN dataset_terms t ON t.dataset_id = m.dataset_id
  LEFT JOIN publisher_terms p ON p.publisher = d.publisher
 WHERE m.description <> ''
 GROUP BY 1
"""
PUBLIC_TEXTS_SQL = f"""
SELECT count(DISTINCT {_TEXT_KEY}) AS public_texts, count(*) AS public_units
  FROM map_unit m
  JOIN dataset d ON d.id = m.dataset_id
  LEFT JOIN dataset_terms t ON t.dataset_id = m.dataset_id
  LEFT JOIN publisher_terms p ON p.publisher = d.publisher
 WHERE m.description <> '' AND {_PROSE} AND {NT.PUBLIC_SQL}
"""


def cmd_report(args) -> None:
    from sqlalchemy import text

    with _engine().connect() as conn:
        rows = conn.execute(text(REPORT_SQL)).mappings().all()
        pubs = {
            r["publisher"]: dict(r)
            for r in conn.execute(
                text(
                    "SELECT publisher, terms_class, decision, decision_note FROM publisher_terms"
                )
            ).mappings()
        }
        meta = (
            conn.execute(
                text(f"""
            SELECT count(DISTINCT d.id) FILTER (WHERE t.metadata_class IS NOT NULL) AS stated,
                   count(DISTINCT d.id) AS total
              FROM dataset d LEFT JOIN dataset_terms t ON t.dataset_id = d.id
             WHERE {SERVED}
        """)
            )
            .mappings()
            .one()
        )
        units = {
            r["terms_class"]: r for r in conn.execute(text(UNITS_REPORT_SQL)).mappings()
        }
        public = conn.execute(text(PUBLIC_TEXTS_SQL)).mappings().one()

    table: dict[str, dict] = defaultdict(
        lambda: {c: [0, 0] for c in CLASSES + ("unclassified",)}
    )
    totals = {c: [0, 0] for c in CLASSES + ("unclassified",)}
    for r in rows:
        cls = r["terms_class"] or "unclassified"
        for tgt in (table[r["publisher"]], totals):
            tgt[cls][0] += r["datasets"]
            tgt[cls][1] += int(r["polygons"])

    cols = CLASSES + ("unclassified",)
    print(f"{'publisher':<58}" + "".join(f"{c:>22}" for c in cols))
    for pub in sorted(table, key=lambda p: -sum(v[0] for v in table[p].values())):
        print(
            f"{(pub or '-')[:57]:<58}"
            + "".join(
                f"{table[pub][c][0]:>8} ds {table[pub][c][1]:>8} pg" for c in cols
            )
        )
    print(
        f"{'TOTAL':<58}"
        + "".join(f"{totals[c][0]:>8} ds {totals[c][1]:>8} pg" for c in cols)
    )
    print(
        f"\ndatasets whose metadata states rights terms: {meta['stated']} of {meta['total']}"
    )
    print(f"unknown: {totals['unknown'][0]} datasets, {totals['unknown'][1]} polygons")

    restricted = sorted(p for p in table if table[p]["restricted"][0])
    print("\nPublishers with restricted datasets, and their decision:")
    undecided = []
    for p in restricted:
        pt = pubs.get(p) or {}
        decision = pt.get("decision") or "none"
        if decision in ("none", "pending"):
            undecided.append(p)
        print(
            f"  {p}: {table[p]['restricted'][0]} datasets, {table[p]['restricted'][1]} "
            f"polygons; decision {decision}"
            + (f" ({pt['decision_note']})" if pt.get("decision_note") else "")
        )

    print(
        "\nDescribed units by class (#233; texts: distinct prose descriptions; "
        "public: may go in a public release):"
    )
    for c in CLASSES + ("unclassified",):
        if c in units:
            print(
                f"  {c:<14}{units[c]['units']:>8} units {units[c]['texts']:>8} texts "
                f"{units[c]['public_texts']:>8} public"
            )
    print(
        f"  a public release can carry {public['public_texts']} distinct texts "
        f"({public['public_units']} units)"
    )

    print("\nAcceptance (#182, #233):")
    print(f"  served datasets without a class: {totals['unclassified'][0]}")
    print(
        f"  described units without a class: "
        f"{units['unclassified']['units'] if 'unclassified' in units else 0}"
    )
    print(
        f"  restricted publishers without a decision: {len(undecided)}"
        + (f" ({', '.join(undecided)})" if undecided else "")
    )

    if args.csv:
        with open(args.csv, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["publisher", "terms_class", "basis", "datasets", "polygons"])
            for r in sorted(
                rows, key=lambda r: (r["publisher"] or "", r["terms_class"] or "")
            ):
                w.writerow(
                    [
                        r["publisher"],
                        r["terms_class"],
                        r["basis"],
                        r["datasets"],
                        r["polygons"],
                    ]
                )


def cmd_show(args) -> None:
    for p in args.paths:
        t = parse_terms(read_metadata_text(p))
        print(f"== {p}")
        if t is None:
            print("   no terms")
            continue
        for k in (
            "standard",
            "use_constraints",
            "access_constraints",
            "distribution_liability",
            "data_credit",
        ):
            if getattr(t, k):
                print(f"   {k}: {getattr(t, k)}")
        cls, ev = classify_terms(
            t.use_constraints, t.access_constraints, t.distribution_liability
        )
        print(f"   class: {cls}" + (f"  <- {ev}" if ev else ""))


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s"
    )
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("extract", help="read metadata files of served datasets from S3")
    p.add_argument("--publisher", help="only datasets whose publisher ILIKE this")
    p.add_argument(
        "--dataset-id", action="append", help="only this dataset (repeatable)"
    )
    p.add_argument("--refresh", action="store_true", help="re-read files already read")
    p.add_argument(
        "--max-download-mb",
        type=float,
        default=50,
        help="download whole archives (non-zip, nested) only up to this size",
    )
    p.set_defaults(func=cmd_extract)
    p = sub.add_parser("load-publishers", help="replace publisher_terms with the CSV")
    p.add_argument("csv", nargs="?", type=Path, default=PUBLISHER_CSV)
    p.set_defaults(func=cmd_load_publishers)
    p = sub.add_parser("classify", help="recompute dataset_terms")
    p.set_defaults(func=cmd_classify)
    p = sub.add_parser("report", help="datasets and polygons per class by publisher")
    p.add_argument("--csv", type=Path, help="also write the counts here")
    p.set_defaults(func=cmd_report)
    p = sub.add_parser("show", help="terms and class of local metadata files")
    p.add_argument("paths", nargs="+", type=Path)
    p.set_defaults(func=cmd_show)
    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    with s3_cache.exit_on_cap():
        main(sys.argv[1:])
