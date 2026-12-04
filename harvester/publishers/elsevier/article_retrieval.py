"""Fetch ScienceDirect article XML, classify it, and record the work and its files.

Ported from the prototype's fetch-article-xml and register-local-article-xml,
merged: a fetched file and a file already on disk are recorded the same way.
Every file goes through harvester.core.staging and gets a sha256.
"""

import re
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote, urlencode

from harvester.core import db, staging
from harvester.core.db import Journal

from . import scopus_inventory
from .client import API_BASE, ElsevierClient
from .xml_classify import classify_article_xml

PUBLISHER = "elsevier"
ENDPOINT = "article_retrieval"


def article_retrieval_url(
    doi: Optional[str] = None,
    pii: Optional[str] = None,
    eid: Optional[str] = None,
    view: Optional[str] = None,
) -> str:
    if doi:
        uri = API_BASE + "content/article/doi/%s" % quote(doi, safe="")
    elif pii:
        uri = API_BASE + "content/article/pii/%s" % quote(pii, safe="")
    elif eid:
        uri = API_BASE + "content/article/eid/%s" % quote(eid, safe="")
    else:
        raise ValueError("A DOI, PII, or ScienceDirect EID is required.")

    if view:
        uri = uri + "?" + urlencode({"view": view})
    return uri


def safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("_")[:160] or "elsevier"


def fetch_article_xml(
    client: ElsevierClient,
    conn: Any,
    output: Path,
    doi: Optional[str] = None,
    pii: Optional[str] = None,
    eid: Optional[str] = None,
    view: Optional[str] = None,
    pdf_path: Optional[Path] = None,
    journal_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Download one article's XML to output, then classify and record it."""
    url = article_retrieval_url(doi=doi, pii=pii, eid=eid, view=view)
    query = doi or pii or eid or ""
    try:
        response = client.get(url, accept="text/xml")
    except Exception as exc:
        db.log_request(conn, PUBLISHER, ENDPOINT, query, "error", status_message=str(exc), quota=client.quota)
        conn.commit()
        raise
    db.log_request(conn, PUBLISHER, ENDPOINT, query, "ok", quota=client.quota)
    staged = staging.write_file(output, response.content)
    return register_article_xml(
        conn,
        staged,
        pdf_path=pdf_path,
        journal_key=journal_key,
        source=ENDPOINT,
        source_url=url,
        xml_view=view,
    )


def _work_from_xml(meta: Dict[str, Any], work_key: str, journal_key: str, source: str) -> Dict[str, Any]:
    return {
        "publisher_key": PUBLISHER,
        "work_key": work_key,
        "journal_key": journal_key,
        "source": source,
        "doi": meta["doi"],
        "publisher_id": meta["pii"],
        "title": meta["title"],
        "creator": meta["creator"],
        "publication_name": meta["publication_name"],
        "issn": meta["issn"],
        "volume": meta["volume"],
        "issue": meta["issue"],
        "page_range": meta["page_range"],
        "cover_date": meta["cover_date"],
        "publication_year": scopus_inventory.publication_year(meta["cover_date"]),
        "work_type": "",
        "publisher_data": {
            "cover_display_date": meta["cover_display_date"],
            "scopus_id": meta["scopus_id"],
            "scopus_eid": meta["scopus_eid"],
            "article_eid": meta["article_eid"],
            "article_api_url": meta["article_api_url"],
            "xml_metadata": meta,
        },
    }


def register_article_xml(
    conn: Any,
    xml: staging.StagedFile,
    pdf_path: Optional[Path] = None,
    journal_key: Optional[str] = None,
    source: str = "local_elsevier_xml",
    source_url: str = "",
    xml_view: Optional[str] = None,
) -> Dict[str, Any]:
    """Classify an article XML file and record it, and an optional PDF, as objects.

    A work already in the inventory (matched by PII or DOI) keeps its inventory
    fields; otherwise a work is created from the XML's own metadata.
    """
    meta = classify_article_xml(xml.path)
    work_key = db.find_work_key(conn, PUBLISHER, doi=meta["doi"], publisher_id=meta["pii"])
    if work_key is None:
        work_key = meta["pii"] or meta["doi"] or meta["article_eid"]
        if not work_key:
            raise ValueError("Could not determine a work key from XML: %s" % xml.path)
        resolved_journal = journal_key or db.journal_key_for_publication(
            conn, meta["publication_name"], PUBLISHER
        )
        if not resolved_journal:
            resolved_journal = re.sub(
                r"[^a-z0-9]+", "-", (meta["publication_name"] or "unknown-journal").lower()
            ).strip("-")
            db.upsert_journals(
                conn,
                [Journal(
                    key=resolved_journal,
                    title=meta["publication_name"] or "Unknown Journal",
                    print_issn=meta["issn"],
                    publisher_key=PUBLISHER,
                )],
            )
        db.upsert_work(conn, _work_from_xml(meta, work_key, resolved_journal, source))

    pdf = staging.describe(pdf_path) if pdf_path and pdf_path.exists() else None
    status = db.record_xml(conn, PUBLISHER, work_key, meta, pdf_present=pdf is not None)
    if xml_view:
        conn.execute(
            "UPDATE works SET xml_view = ? WHERE publisher_key = ? AND work_key = ?",
            (xml_view, PUBLISHER, work_key),
        )

    db.upsert_object(
        conn, PUBLISHER, work_key, role="fulltext_xml", local_path=xml.path, source=source,
        media_type="text/xml", status="downloaded", xml_kind=meta["xml_kind"],
        source_url=source_url, sha256=xml.sha256, size_bytes=xml.size_bytes,
    )
    if pdf_path:
        db.upsert_object(
            conn, PUBLISHER, work_key, role="fulltext_pdf", local_path=pdf_path, source=source,
            media_type="application/pdf", status="downloaded" if pdf else "pending",
            sha256=pdf.sha256 if pdf else "", size_bytes=pdf.size_bytes if pdf else None,
        )
    conn.commit()

    return {**meta, **status, "publisher_key": PUBLISHER, "work_key": work_key, "sha256": xml.sha256}
