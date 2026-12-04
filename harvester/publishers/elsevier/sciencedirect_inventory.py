"""Inventory Elsevier journals from ScienceDirect itself, via the Article Metadata API.

This lists what ScienceDirect holds, which is what article retrieval can fetch.
Scopus (scopus_inventory) lists what Scopus indexes: it misses some items (e.g.
editorial-board pages) and dates some issues differently. Probed 2026-12-03:
Progress in Nuclear Energy has 6,846 works here against 6,576 in Scopus.

The API has no cursor, so each journal-year pages with `start`. The offsets were
stable on repeated runs, unlike Scopus Search's, but a shard is only marked
complete if the number of unique works matches the reported total.
"""

import re
from typing import Any, Dict, List, Optional

import requests

from harvester.core import db
from harvester.core.db import Journal

from .client import ElsevierClient, api_url
from .scopus_inventory import unformatted_pii

PUBLISHER = "elsevier"
ENDPOINT = "sciencedirect_metadata"
PAGE_MAX = 200


def journal_issn(journal: Journal) -> str:
    issn = journal.print_issn or journal.online_issn
    if not issn:
        raise ValueError("Journal %s has no ISSN; ScienceDirect inventory needs one." % journal.key)
    return issn.replace("-", "")


def journal_year_query(journal: Journal, year: int) -> str:
    return "issn(%s) AND pub-date IS %d" % (journal_issn(journal), year)


def _as_list(value: Any) -> List[Dict[str, Any]]:
    if not value:
        return []
    if isinstance(value, dict):
        value = [value]
    return [entry for entry in value if not (set(entry) <= {"@_fa", "error"} and "error" in entry)]


def _authors(entry: Dict[str, Any]) -> List[str]:
    authors = (entry.get("authors") or {}).get("author") or []
    if isinstance(authors, dict):
        authors = [authors]
    return [a.get("$") if isinstance(a, dict) else str(a) for a in authors if a]


def _text(value: Any) -> Optional[str]:
    """COMPLETE view wraps some fields: [{"$": "Burton, E.J."}] or {"$": ...}."""
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        value = value.get("$")
    return None if value is None else str(value)


def _year(cover_date: Optional[str]) -> Optional[int]:
    try:
        return int((cover_date or "")[:4])
    except ValueError:
        return None


def _page_range(entry: Dict[str, Any]) -> Optional[str]:
    first, last = entry.get("prism:startingPage"), entry.get("prism:endingPage")
    if first and last:
        return "%s-%s" % (first, last)
    return first or None


def normalize_entry(journal_key: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    pii = unformatted_pii(entry.get("pii"))
    work_key = pii or entry.get("prism:doi") or entry.get("eid")
    if not work_key:
        raise ValueError("Cannot inventory a work without PII, DOI or EID.")
    cover_date = entry.get("prism:coverDate")
    return {
        "publisher_key": PUBLISHER,
        "work_key": work_key,
        "journal_key": journal_key,
        "source": ENDPOINT,
        "doi": entry.get("prism:doi"),
        "publisher_id": pii or None,
        "title": entry.get("dc:title"),
        "creator": _text(entry.get("dc:creator")),
        "publication_name": entry.get("prism:publicationName"),
        "issn": entry.get("prism:issn"),
        "volume": entry.get("prism:volume"),
        "issue": entry.get("prism:issueIdentifier"),
        "page_range": _page_range(entry),
        "cover_date": cover_date,
        "publication_year": _year(cover_date),
        "work_type": entry.get("pubType"),
        "publisher_data": {
            "sd_eid": entry.get("eid"),
            "sd_pii_formatted": entry.get("pii"),
            "sd_cover_display_date": entry.get("prism:coverDisplayDate"),
            "sd_available_online_date": entry.get("available-online-date"),
            "sd_article_number": entry.get("articleNumber"),
            "sd_openaccess": entry.get("openaccess"),
            "sd_openaccess_license": entry.get("openaccessUserLicense"),
            "sd_copyright": entry.get("prism:copyright"),
            "sd_authors": _authors(entry),
            "sd_abstract": entry.get("dc:description"),
            "sd_keywords": entry.get("authkeywords"),
            "sd_entry": entry,
        },
    }


def inventory_year(
    client: ElsevierClient,
    conn: Any,
    journal: Journal,
    year: int,
    page_size: int = PAGE_MAX,
    limit: int = 0,
    view: Optional[str] = "COMPLETE",
) -> Dict[str, Any]:
    """Inventory one journal-year from ScienceDirect's Article Metadata API."""
    query = journal_year_query(journal, year)
    count = max(1, min(page_size, PAGE_MAX))
    start = 0
    total_results = 0
    seen: List[str] = []

    while True:
        page_count = min(count, limit - len(seen)) if limit else count
        if page_count <= 0:
            break
        url = api_url(
            "content/metadata/article",
            {"query": query, "count": page_count, "start": start, "view": view},
        )
        try:
            response = client.get_json(url)
        except requests.HTTPError as exc:
            db.log_request(
                conn, PUBLISHER, ENDPOINT, query, "error", journal_key=journal.key, year=year,
                start_index=start, page_size=page_count, status_message=str(exc), quota=client.quota,
            )
            db.upsert_inventory_shard(
                conn, PUBLISHER, ENDPOINT, journal.key, year, query, count, total_results,
                len(seen), len(set(seen)), complete=False, status="error", last_error=str(exc),
            )
            conn.commit()
            raise

        results = response.get("search-results", {})
        total_results = int(results.get("opensearch:totalResults") or 0)
        entries = _as_list(results.get("entry"))
        for entry in entries:
            work = normalize_entry(journal.key, entry)
            db.upsert_work(conn, work)
            seen.append(work["work_key"])

        db.log_request(
            conn, PUBLISHER, ENDPOINT, query, "ok", journal_key=journal.key, year=year,
            start_index=start, page_size=page_count, total_results=total_results,
            retrieved=len(entries), quota=client.quota,
        )
        conn.commit()

        if not entries or len(seen) >= total_results:
            break
        start += len(entries)

    unique = len(set(seen))
    complete = unique >= total_results
    if complete and unique == 0:
        status = "empty"
    elif complete:
        status = "complete"
    else:
        status = "partial"
    db.upsert_inventory_shard(
        conn, PUBLISHER, ENDPOINT, journal.key, year, query, count, total_results,
        len(seen), unique, complete=complete, status=status,
        last_error=None if complete or limit else "unique works below reported total; paging drifted",
    )
    conn.commit()
    return {"total_results": total_results, "seen": len(seen), "unique": unique, "complete": complete}
