"""Classify Elsevier article XML: structured, raw, partial or metadata_only (D34).

This is Harvester's one content judgement. It decides whether the PDF must also
be fetched: raw XML (scanned-era text with no body structure) needs the PDF.
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _first_text(root: ET.Element, local_name: str) -> str:
    for elem in root.iter():
        if _local_name(elem.tag) == local_name and elem.text:
            return " ".join(elem.text.split())
    return ""


def _exists(root: ET.Element, *local_names: str) -> bool:
    names = set(local_names)
    return any(_local_name(elem.tag) in names for elem in root.iter())


def _articleinfo(root: ET.Element) -> str:
    for elem in root.iter():
        if _local_name(elem.tag) == "articleinfo" and elem.text:
            return elem.text
    return ""


def strip_pii(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", value)


def classify_article_xml(xml_path: Path) -> Dict[str, Any]:
    root = ET.parse(xml_path).getroot()
    info = _articleinfo(root)
    has_rawtext = _exists(root, "rawtext") or "rawtext" in info.split()
    has_sections = _exists(root, "section", "sections")
    has_paragraphs = _exists(root, "para")
    has_tables = _exists(root, "table", "tgroup")
    has_figures = _exists(root, "figure", "objects", "object")
    has_equations = _exists(root, "formula", "math")
    has_body = has_rawtext or has_sections or has_paragraphs

    if has_rawtext and not (has_sections and has_paragraphs):
        xml_kind = "raw"
    elif has_sections and has_paragraphs:
        xml_kind = "structured"
    elif has_body:
        xml_kind = "partial"
    else:
        xml_kind = "metadata_only"

    pii = _first_text(root, "pii-unformatted") or strip_pii(_first_text(root, "pii"))
    doi = _first_text(root, "doi")
    eid = _first_text(root, "eid")
    cover_date = _first_text(root, "coverDate") or _first_text(root, "cover-date-start")

    return {
        "xml_kind": xml_kind,
        "xml_has_body": 1 if has_body else 0,
        "xml_has_tables": 1 if has_tables else 0,
        "xml_has_figures": 1 if has_figures else 0,
        "xml_has_equations": 1 if has_equations else 0,
        "doi": doi,
        "pii": pii,
        "scopus_id": _first_text(root, "scopus-id"),
        "scopus_eid": _first_text(root, "scopus-eid"),
        "article_eid": eid,
        "title": _first_text(root, "title"),
        "publication_name": _first_text(root, "publicationName") or _first_text(root, "srctitle"),
        "issn": _first_text(root, "issn-primary-formatted") or _first_text(root, "issn"),
        "volume": _first_text(root, "volume") or _first_text(root, "volume-list"),
        "issue": _first_text(root, "issueIdentifier") or _first_text(root, "issue"),
        "page_range": _first_text(root, "pageRange"),
        "cover_date": cover_date,
        "cover_display_date": _first_text(root, "coverDisplayDate") or _first_text(root, "cover-date-text"),
        "creator": _first_text(root, "creator"),
        "article_api_url": _first_text(root, "url"),
    }
