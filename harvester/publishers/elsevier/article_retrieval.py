"""Fetch a ScienceDirect article's XML and PDF, classify the XML, record both.

The flow for every work:

1. Article Retrieval as XML. Classify it: structured (sectioned body, the best RAG
   source), raw (the full text in one unsectioned block, typical of scanned-era
   articles), partial, or metadata_only. No XML at all (404) is xml_kind 'none'.
2. The PDF, always, from Object Retrieval (<eid>-main.pdf). Article Retrieval's own
   PDF is the first page only. For raw or no XML the PDF is the text source; for
   structured XML it is kept as the reference for evaluating and training OCR.

Every file goes into the enclave's shared pool (harvester.core.pool), named by its
sha256, and the work's objects rows hold Harvester's refs on it (D52).
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlencode

import requests

from harvester.core import db, pool
from harvester.core.db import Journal

from . import scopus_inventory
from .client import API_BASE, ElsevierClient
from .xml_classify import classify_article_xml

PUBLISHER = "elsevier"
ENDPOINT_XML = "article_retrieval"
ENDPOINT_PDF = "object_retrieval"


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


def object_url(object_eid: str) -> str:
    return API_BASE + "content/object/eid/%s" % quote(object_eid, safe="")


def main_pdf_eid(xml_bytes: Optional[bytes], sd_eid: Optional[str], pii: Optional[str]) -> Optional[str]:
    """The PDF's object EID: as the XML names it, else built from the article EID."""
    if xml_bytes:
        match = re.search(rb"<xocs:attachment-eid\b[^>]*>\s*([^<\s]+-main\.pdf)\s*</xocs:attachment-eid>", xml_bytes)
        if match:
            return match.group(1).decode()
    if sd_eid:
        return "%s-main.pdf" % sd_eid
    if pii:
        return "1-s2.0-%s-main.pdf" % re.sub(r"[^A-Za-z0-9]+", "", pii)
    return None


def _get(client: ElsevierClient, conn: Any, endpoint: str, url: str, query: str, accept: str):
    """GET one object; 404 returns None (the publisher has no such object)."""
    try:
        response = client.get(url, accept=accept)
    except requests.HTTPError as exc:
        status = "not_found" if client.last_status_code == 404 else "error"
        db.log_request(conn, PUBLISHER, endpoint, query, status, status_message=str(exc)[:500], quota=client.quota)
        conn.commit()
        if status == "not_found":
            return None
        raise
    db.log_request(conn, PUBLISHER, endpoint, query, "ok", quota=client.quota)
    return response


def fetch_work(
    client: ElsevierClient,
    conn: Any,
    pool_root: Path,
    doi: Optional[str] = None,
    pii: Optional[str] = None,
    eid: Optional[str] = None,
    view: Optional[str] = None,
    journal_key: Optional[str] = None,
    sd_eid: Optional[str] = None,
    with_pdf: bool = True,
    work_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch one work's XML (if any) and PDF into the pool, and record them.

    work_key, when given (batch fetch), is the inventoried work the files belong to;
    otherwise the work is found by identifier or created from the XML.
    """
    query = doi or pii or eid or ""
    xml_url = article_retrieval_url(doi=doi, pii=pii, eid=eid, view=view)
    xml_response = _get(client, conn, ENDPOINT_XML, xml_url, query, "text/xml")
    xml_bytes = xml_response.content if xml_response is not None else None

    xml = pool.write_bytes(pool_root, xml_bytes) if xml_bytes else None
    pdf = None
    pdf_url = None
    if with_pdf:
        pdf_eid = main_pdf_eid(xml_bytes, sd_eid or (eid if eid and eid.startswith("1-s2.0-") else None), pii)
        if pdf_eid:
            pdf_url = object_url(pdf_eid)
            pdf_response = _get(client, conn, ENDPOINT_PDF, pdf_url, pdf_eid, "application/pdf")
            if pdf_response is not None:
                if not pdf_response.content.startswith(b"%PDF"):
                    raise RuntimeError("Object Retrieval returned a non-PDF body for %s" % pdf_eid)
                pdf = pool.write_bytes(pool_root, pdf_response.content)

    if xml is None and pdf is None:
        raise RuntimeError("Neither XML nor PDF is available for %s" % query)

    return record_files(
        conn, xml, pdf, journal_key=journal_key, source=ENDPOINT_XML,
        xml_url=xml_url, pdf_url=pdf_url or "", xml_view=view,
        fallback={"doi": doi, "pii": pii}, work_key=work_key,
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
        },
    }


def _resolve_work(
    conn: Any,
    meta: Optional[Dict[str, Any]],
    journal_key: Optional[str],
    source: str,
    fallback: Dict[str, Optional[str]],
) -> str:
    """The work these files belong to: an inventoried one, else one created from the XML."""
    meta = meta or {}
    doi = meta.get("doi") or fallback.get("doi") or ""
    pii = meta.get("pii") or re.sub(r"[^A-Za-z0-9]+", "", fallback.get("pii") or "")
    work_key = db.find_work_key(conn, PUBLISHER, doi=doi, publisher_id=pii)
    if work_key:
        return work_key
    if not meta:
        raise ValueError("No XML and no inventoried work for %s; inventory it first." % (doi or pii))

    work_key = meta["pii"] or meta["doi"] or meta["article_eid"]
    if not work_key:
        raise ValueError("Could not determine a work key from the XML.")
    resolved = journal_key or db.journal_key_for_publication(conn, meta["publication_name"], PUBLISHER)
    if not resolved:
        resolved = re.sub(r"[^a-z0-9]+", "-", (meta["publication_name"] or "unknown-journal").lower()).strip("-")
        db.upsert_journals(conn, [Journal(
            key=resolved, title=meta["publication_name"] or "Unknown Journal",
            print_issn=meta["issn"], publisher_key=PUBLISHER,
        )])
    db.upsert_work(conn, _work_from_xml(meta, work_key, resolved, source))
    return work_key


def record_files(
    conn: Any,
    xml: Optional[pool.StoredFile],
    pdf: Optional[pool.StoredFile],
    journal_key: Optional[str] = None,
    source: str = "local_elsevier_xml",
    xml_url: str = "",
    pdf_url: str = "",
    xml_view: Optional[str] = None,
    fallback: Optional[Dict[str, Optional[str]]] = None,
    work_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Classify the XML (if any) and record the work's XML and PDF as objects.

    The work's status and its objects (with their pool refs) commit together, so a
    work is never complete without its refs, nor holds refs while still pending.
    """
    meta = classify_article_xml(xml.path) if xml else None
    if not (work_key and db.work_exists(conn, PUBLISHER, work_key)):
        work_key = _resolve_work(conn, meta, journal_key, source, fallback or {})
    status = db.record_download(conn, PUBLISHER, work_key, meta, pdf_present=pdf is not None, xml_view=xml_view)

    if xml:
        db.upsert_object(
            conn, PUBLISHER, work_key, role="fulltext_xml", sha256=xml.sha256, source=source,
            media_type="text/xml", status="downloaded", xml_kind=status["xml_kind"],
            source_url=xml_url, size_bytes=xml.size_bytes,
        )
    if pdf:
        db.upsert_object(
            conn, PUBLISHER, work_key, role="fulltext_pdf", sha256=pdf.sha256,
            source=ENDPOINT_PDF if pdf_url else source, media_type="application/pdf",
            status="downloaded", source_url=pdf_url, size_bytes=pdf.size_bytes,
        )
    conn.commit()

    title = (meta or {}).get("title") or (conn.execute(
        "SELECT title FROM works WHERE publisher_key = ? AND work_key = ?", (PUBLISHER, work_key)
    ).fetchone() or [""])[0]
    return {
        **status, "publisher_key": PUBLISHER, "work_key": work_key, "title": title,
        "xml_sha256": xml.sha256 if xml else "", "pdf_sha256": pdf.sha256 if pdf else "",
    }


def register_local(
    conn: Any,
    pool_root: Path,
    xml_path: Optional[Path],
    pdf_path: Optional[Path],
    journal_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Copy an XML and/or PDF already on disk into the pool and record them
    (the prototype's register-local-article-xml). The originals are left alone."""
    xml = pool.copy_in(pool_root, xml_path) if xml_path else None
    pdf = pool.copy_in(pool_root, pdf_path) if pdf_path and pdf_path.exists() else None
    return record_files(conn, xml, pdf, journal_key=journal_key)


def fetch_batch(
    client: ElsevierClient,
    conn: Any,
    pool_root: Path,
    journal_key: Optional[str] = None,
    year: Optional[int] = None,
    limit: int = 0,
    retry_failed: bool = False,
    with_pdf: bool = True,
    newest_first: bool = False,
    work_types: Optional[List[str]] = None,
    min_free_bytes: int = 0,
    max_used_bytes: int = 0,
    progress=None,
    stop_file: Optional[Path] = None,
) -> Dict[str, int]:
    """Fetch every inventoried work whose download is not complete.

    Stops before a work (and returns counts["stopped_disk"] = 1) when the data
    volume has less than min_free_bytes free, or when its used space plus twice
    the largest object fetched so far would pass max_used_bytes. The work it
    stopped at is passed to progress with outcome "stopped_disk"; a re-run
    resumes there, since completed works are skipped. If stop_file exists before a
    work, it stops there too (counts["stopped"] = 1): a clean stop between works.
    """
    import shutil

    counts: Dict[str, int] = {}
    rows = db.works_to_fetch(conn, PUBLISHER, journal_key, year, limit, retry_failed, newest_first, work_types)
    for row in rows:
        if stop_file is not None and stop_file.exists():
            counts["stopped"] = 1
            if progress:
                progress(row, "stopped")
            break
        if min_free_bytes or max_used_bytes:
            pool_root.mkdir(parents=True, exist_ok=True)
            usage = shutil.disk_usage(pool_root)
            largest = conn.execute(
                "SELECT COALESCE(MAX(size_bytes), 0) FROM objects WHERE publisher_key = ?", (PUBLISHER,)
            ).fetchone()[0]
            if (min_free_bytes and usage.free < min_free_bytes) or (
                max_used_bytes and usage.used + 2 * largest > max_used_bytes
            ):
                counts["stopped_disk"] = 1
                if progress:
                    progress(row, "stopped_disk")
                break
        data = db._json_dict(row["publisher_data"])
        try:
            result = fetch_work(
                client, conn, pool_root,
                pii=row["publisher_id"] or None,
                doi=None if row["publisher_id"] else row["doi"],
                sd_eid=data.get("sd_eid"),
                with_pdf=with_pdf,
                work_key=row["work_key"],
            )
            key = "%s+pdf" % result["xml_kind"] if result["pdf_status"] == "downloaded" else "%s, no pdf" % result["xml_kind"]
        except (requests.HTTPError, requests.RequestException, RuntimeError, ValueError) as exc:
            # No work state was written yet (record_files writes it all, last), so
            # the request log rows of this attempt are kept and committed here.
            conn.execute(
                "UPDATE works SET download_status = 'failed', last_error = ? WHERE publisher_key = ? AND work_key = ?",
                (str(exc)[:500], PUBLISHER, row["work_key"]),
            )
            conn.commit()
            key = "failed"
            if "QUOTA_EXCEEDED" in str(exc):
                counts[key] = counts.get(key, 0) + 1
                break
        counts[key] = counts.get(key, 0) + 1
        if progress:
            progress(row, key)
    return counts
