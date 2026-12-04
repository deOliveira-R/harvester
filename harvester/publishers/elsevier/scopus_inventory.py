"""Inventory Elsevier journals through Scopus Search, and resolve journals to Scopus sources.

Ported from the prototype's harvest.py and inventory.py. Two inventory modes:

- per year: one query per journal and year;
- whole journal: one query per journal. The prototype built its 1.38M-row inventory this way.

Both page with a Scopus cursor (see _inventory_cursor).

Elsevier-only fields go in publisher_data (on works and journals).
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

from harvester.core import db
from harvester.core.db import Journal

from .client import ElsevierClient, api_url

PUBLISHER = "elsevier"
ENDPOINT_YEAR = "scopus_search"
ENDPOINT_CURSOR = "scopus_search_cursor"
SCOPUS_SMALL_RESULT_VIEWS = {"COMPLETE", "COMPONENT"}
MAX_CURSOR_RESTARTS = 2


# --- queries ---------------------------------------------------------------

def scopus_page_count(page_size: int, limit: int, view: Optional[str]) -> int:
    max_count = 25 if view and view.upper() in SCOPUS_SMALL_RESULT_VIEWS else 200
    return max(1, min(page_size, limit, max_count))


def _scopus_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def source_id(journal: Journal) -> str:
    return str(journal.publisher_data.get("scopus_source_id") or "")


def journal_selector(journal: Journal) -> str:
    if source_id(journal):
        return "SOURCE-ID(%s)" % source_id(journal)

    issn_terms = ["ISSN(%s)" % issn for issn in journal.all_issns]
    if issn_terms:
        if len(issn_terms) == 1:
            return issn_terms[0]
        return "(" + " OR ".join(issn_terms) + ")"

    return 'SRCTITLE("%s")' % _scopus_literal(journal.title)


def journal_year_query(journal: Journal, year: int) -> str:
    return "%s AND PUBYEAR IS %s" % (journal_selector(journal), year)


def _next_link(links: Iterable[Dict[str, Any]]) -> Optional[str]:
    for link in links:
        if link.get("@ref") == "next":
            return link.get("@href")
    return None


def _as_entries(value: Any) -> List[Dict[str, Any]]:
    """Search entries, without the placeholder Scopus sends for an empty result:
    [{"@_fa": "true", "error": "Result set was empty"}]."""
    if not value:
        return []
    if isinstance(value, dict):
        value = [value]
    return [entry for entry in value if not (set(entry) <= {"@_fa", "error"} and "error" in entry)]


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_invalid_cursor_error(exc: requests.HTTPError) -> bool:
    message = str(exc)
    return "INVALID_INPUT" in message and "cursor" in message.lower()


# --- Scopus entries -> works -----------------------------------------------

def _link_href(entry: Dict[str, Any], ref: str) -> Optional[str]:
    links = entry.get("link") or []
    if isinstance(links, dict):
        links = [links]
    for link in links:
        if link.get("@ref") == ref or link.get("@rel") == ref:
            return link.get("@href")
    return None


def _scopus_id(entry: Dict[str, Any]) -> Optional[str]:
    identifier = entry.get("dc:identifier", "")
    if identifier.startswith("SCOPUS_ID:"):
        return identifier.split(":", 1)[1]
    return None


def publication_year(cover_date: Optional[str]) -> Optional[int]:
    if not cover_date or len(cover_date) < 4:
        return None
    try:
        return int(cover_date[:4])
    except ValueError:
        return None


def unformatted_pii(value: Optional[str]) -> str:
    """0149-1970(77)90115-9 -> 0149197077901159. Scopus gives old PIIs formatted,
    ScienceDirect and the XML unformatted; work keys always use the unformatted form."""
    return re.sub(r"[^A-Za-z0-9]+", "", value or "")


def work_key(entry: Dict[str, Any]) -> str:
    pii = unformatted_pii(entry.get("pii"))
    if pii:
        return pii
    for name in ("prism:doi", "eid", "dc:identifier"):
        value = entry.get(name)
        if value:
            return str(value)
    raise ValueError("Cannot inventory a work without PII, DOI, EID or identifier.")


def normalize_entry(journal_key: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    cover_date = entry.get("prism:coverDate")
    return {
        "publisher_key": PUBLISHER,
        "work_key": work_key(entry),
        "journal_key": journal_key,
        "source": ENDPOINT_YEAR,
        "doi": entry.get("prism:doi"),
        "publisher_id": unformatted_pii(entry.get("pii")) or None,
        "title": entry.get("dc:title"),
        "creator": entry.get("dc:creator"),
        "publication_name": entry.get("prism:publicationName"),
        "issn": entry.get("prism:issn"),
        "volume": entry.get("prism:volume"),
        "issue": entry.get("prism:issueIdentifier"),
        "page_range": entry.get("prism:pageRange"),
        "cover_date": cover_date,
        "publication_year": publication_year(cover_date),
        "work_type": entry.get("subtypeDescription"),
        "publisher_data": {
            "cover_display_date": entry.get("prism:coverDisplayDate"),
            "scopus_id": _scopus_id(entry),
            "scopus_eid": entry.get("eid"),
            "source_id": entry.get("source-id"),
            "article_api_url": _link_href(entry, "full-text"),
            "abstract_api_url": _link_href(entry, "self"),
            "scopus_url": _link_href(entry, "scopus"),
            "openaccess": entry.get("openaccess"),
            "openaccess_flag": 1 if entry.get("openaccessFlag") else 0,
            "subtype": entry.get("subtype"),
            "citedby_count": int(entry.get("citedby-count") or 0),
            "scopus_entry": entry,
        },
    }


# --- inventory -------------------------------------------------------------

def _status(complete: bool, unique: int) -> str:
    if complete and unique == 0:
        return "empty"
    return "complete" if complete else "partial"


def _source_from_entries(conn: Any, journal: Journal, entries: List[Dict[str, Any]]) -> None:
    """Learn a journal's Scopus source ID from its first cursor page, if not known."""
    if source_id(journal) or not entries:
        return
    ids = [str(entry.get("source-id") or "") for entry in entries if entry.get("source-id")]
    if not ids:
        return
    db.update_journal(
        conn,
        journal.key,
        publisher_data={
            "scopus_source_id": max(set(ids), key=ids.count),
            "scopus_serial_title": str(entries[0].get("prism:publicationName") or ""),
            "scopus_enrichment_status": "matched_from_article_search",
            "scopus_enriched_at": db.utc_now(),
        },
        print_issn=str(entries[0].get("prism:issn") or ""),
    )


def _inventory_cursor(
    client: ElsevierClient,
    conn: Any,
    journal: Journal,
    endpoint: str,
    shard_year: int,
    query: str,
    page_size: int,
    limit: int,
    view: Optional[str],
) -> Dict[str, Any]:
    """Page one Scopus query with a cursor and record every work.

    Cursor paging, not `start` offsets: Scopus does not keep a stable order between
    offset requests, so offset paging repeats some works and skips others (seen in
    H0's live run: 0.1-0.2% of works lost on multi-page years). shard_year 0 means
    the whole journal.
    """
    year = shard_year or None
    count = scopus_page_count(page_size, page_size, view)
    total_results = 0
    retrieved = 0
    cursor_restarts = 0
    initial_url = api_url(
        "content/search/scopus",
        {"query": query, "count": count, "cursor": "*", "view": view},
    )
    url: Optional[str] = initial_url

    while url:
        if limit and retrieved >= limit:
            break

        try:
            response = client.get_json(url)
        except requests.HTTPError as exc:
            if _is_invalid_cursor_error(exc) and retrieved > 0 and cursor_restarts < MAX_CURSOR_RESTARTS:
                cursor_restarts += 1
                db.log_request(
                    conn, PUBLISHER, endpoint, query, "invalid_cursor_restart",
                    journal_key=journal.key, year=shard_year, page_size=count,
                    total_results=total_results, retrieved=retrieved,
                    status_message=str(exc), quota=client.quota,
                )
                conn.commit()
                total_results = 0
                retrieved = 0
                url = initial_url
                continue

            db.log_request(
                conn, PUBLISHER, endpoint, query, "error",
                journal_key=journal.key, year=shard_year, page_size=count,
                total_results=total_results, retrieved=0,
                status_message=str(exc), quota=client.quota,
            )
            db.upsert_inventory_shard(
                conn, PUBLISHER, endpoint, journal.key, shard_year, query, count,
                total_results, retrieved, db.work_count(conn, journal.key, year),
                complete=False, status="error", last_error=str(exc),
            )
            conn.commit()
            raise

        search_results = response.get("search-results", {})
        total_results = int(search_results.get("opensearch:totalResults") or 0)
        entries = _as_entries(search_results.get("entry"))
        if limit:
            entries = entries[: max(limit - retrieved, 0)]

        _source_from_entries(conn, journal, entries)
        for entry in entries:
            db.upsert_work(conn, normalize_entry(journal.key, entry))

        retrieved += len(entries)
        db.log_request(
            conn, PUBLISHER, endpoint, query, "ok",
            journal_key=journal.key, year=shard_year, page_size=count,
            total_results=total_results, retrieved=len(entries), quota=client.quota,
        )
        conn.commit()

        if not entries or retrieved >= total_results:
            break
        if limit and retrieved >= limit:
            break
        url = _next_link(search_results.get("link", []))

    complete = retrieved >= total_results
    if limit and retrieved >= limit and retrieved < total_results:
        complete = False
    unique = db.work_count(conn, journal.key, year)
    db.upsert_inventory_shard(
        conn, PUBLISHER, endpoint, journal.key, shard_year, query, count,
        total_results, retrieved, unique, complete=complete, status=_status(complete, unique),
    )
    conn.commit()

    return {
        "total_results": total_results,
        "seen": retrieved,
        "unique": unique,
        "complete": complete,
        "cursor_restarts": cursor_restarts,
    }


def inventory_year(
    client: ElsevierClient,
    conn: Any,
    journal: Journal,
    year: int,
    page_size: int = 200,
    limit: int = 0,
    view: Optional[str] = "STANDARD",
) -> Dict[str, Any]:
    """Inventory one journal-year through Scopus Search."""
    return _inventory_cursor(
        client, conn, journal, ENDPOINT_YEAR, year, journal_year_query(journal, year),
        page_size, limit, view,
    )


def inventory_journal(
    client: ElsevierClient,
    conn: Any,
    journal: Journal,
    page_size: int = 200,
    limit: int = 0,
    view: Optional[str] = "STANDARD",
    skip_complete: bool = True,
) -> Dict[str, Any]:
    """Inventory a whole journal through Scopus Search, in one cursor-paged query."""
    if skip_complete and db.shard_complete(conn, PUBLISHER, ENDPOINT_CURSOR, journal.key, 0):
        unique = db.work_count(conn, journal.key)
        return {"total_results": unique, "seen": 0, "unique": unique, "complete": True, "skipped": True}
    result = _inventory_cursor(
        client, conn, journal, ENDPOINT_CURSOR, 0, journal_selector(journal), page_size, limit, view,
    )
    return {**result, "skipped": False}


# --- Serial Title: journal -> Scopus source ---------------------------------

def normalize_title_for_match(value: str) -> str:
    value = value.replace("&", "and").lower()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    value = re.sub(r"\b(the|and)\b", " ", value)
    return " ".join(value.split())


def select_serial_title_match(
    journal_title: str, entries: Iterable[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    target = normalize_title_for_match(journal_title)
    suffix = re.search(r"\b([ab])\s*$", journal_title, re.IGNORECASE)
    entry_list = list(entries)
    if suffix and "nuclear instruments" in target:
        section = "section %s" % suffix.group(1).lower()
        for entry in entry_list:
            if section in normalize_title_for_match(str(entry.get("dc:title") or "")):
                return entry

    scored: List[Tuple[float, Dict[str, Any]]] = []
    target_tokens = set(target.split())

    for entry in entry_list:
        candidate = normalize_title_for_match(str(entry.get("dc:title") or ""))
        if not candidate:
            continue
        if candidate == target:
            return entry

        candidate_tokens = set(candidate.split())
        if not candidate_tokens or not target_tokens:
            continue
        score = len(target_tokens & candidate_tokens) / len(target_tokens | candidate_tokens)
        if target in candidate or candidate in target:
            score += 0.25
        if str(entry.get("prism:aggregationType", "")).lower() == "journal":
            score += 0.05
        scored.append((score, entry))

    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    score, entry = scored[0]
    return entry if score >= 0.72 else None


def _serial_title_variants(title: str) -> List[str]:
    variants = [title]
    if "&" in title:
        variants.append(title.replace("&", "and"))
    section = re.search(
        r"^(Nuclear Instruments and Methods in Physics Research)\s+([AB])$", title, re.IGNORECASE
    )
    if section:
        variants.append("%s Section %s" % (section.group(1), section.group(2).upper()))
        variants.append("%s, Section %s" % (section.group(1), section.group(2).upper()))
    return list(dict.fromkeys(variants))


def serial_title_search(client: ElsevierClient, title: str, count: int = 100) -> List[Dict[str, Any]]:
    all_entries: List[Dict[str, Any]] = []
    seen = set()
    for variant in _serial_title_variants(title):
        url = api_url(
            "content/serial/title",
            {"title": variant, "content": "journal", "count": count, "view": "STANDARD"},
        )
        payload = client.get_json(url)
        for entry in _as_entries(payload.get("serial-metadata-response", {}).get("entry")):
            sid = entry.get("source-id")
            if sid and sid in seen:
                continue
            if sid:
                seen.add(sid)
            all_entries.append(entry)
    return all_entries


def enrich_journal(
    client: ElsevierClient, conn: Any, journal: Journal, force: bool = False
) -> Dict[str, Any]:
    """Resolve a journal to its Scopus source ID, ISSNs and coverage years."""
    if source_id(journal) and not force:
        return {"journal_key": journal.key, "status": "already_matched", "source_id": source_id(journal)}

    def record(status: str, error: str = "", **data: Any) -> None:
        db.update_journal(
            conn,
            journal.key,
            publisher_data={
                **{key: value for key, value in data.items() if key.startswith("scopus_")},
                "scopus_enrichment_status": status,
                "scopus_enrichment_error": error or None,
                "scopus_enriched_at": db.utc_now(),
            },
            print_issn=data.get("print_issn", ""),
            online_issn=data.get("online_issn", ""),
            start_year=data.get("scopus_coverage_start_year"),
        )

    try:
        match = select_serial_title_match(journal.title, serial_title_search(client, journal.title))
    except requests.HTTPError as exc:
        record("error", str(exc))
        raise

    if not match:
        record("unmatched", "No sufficiently close Serial Title API match.")
        return {"journal_key": journal.key, "status": "unmatched", "source_id": ""}

    found = {
        "scopus_source_id": str(match.get("source-id") or ""),
        "scopus_serial_title": str(match.get("dc:title") or ""),
        "scopus_coverage_start_year": _as_int(match.get("coverageStartYear")),
        "scopus_coverage_end_year": _as_int(match.get("coverageEndYear")),
        "print_issn": str(match.get("prism:issn") or ""),
        "online_issn": str(match.get("prism:eIssn") or ""),
    }
    record("matched", **found)
    return {
        "journal_key": journal.key,
        "status": "matched",
        "source_id": found["scopus_source_id"],
        "serial_title": found["scopus_serial_title"],
        "start_year": found["scopus_coverage_start_year"],
        "end_year": found["scopus_coverage_end_year"],
    }
