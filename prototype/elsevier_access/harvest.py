"""CLI helpers for harvesting Elsevier records and article payloads."""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote, urlencode

import requests
from elsapy.elsdoc import AbsDoc, FullDoc

from .capabilities import (
    print_capability_audit,
    run_capability_audit,
    write_capability_audit,
)
from .client import build_client
from .config import load_settings
from .inventory import (
    DEFAULT_JOURNALS_PATH,
    Journal,
    article_count_for_journal,
    article_count_for_journal_year,
    connect,
    download_status_summary,
    initialize_database,
    inventory_summary,
    journal_counts,
    load_journals,
    load_journals_from_database,
    log_request,
    normalize_scopus_entry,
    parse_publisher_catalog,
    publisher_catalog_summary,
    register_article_xml,
    select_serial_title_match,
    upsert_article,
    upsert_inventory_shard,
    upsert_journals,
    upsert_publisher,
    update_journal_scopus_metadata,
)


API_BASE = "https://api.elsevier.com/"
SCOPUS_SMALL_RESULT_VIEWS = {"COMPLETE", "COMPONENT"}


def _api_url(path: str, params: Dict[str, Any]) -> str:
    clean_params = {key: value for key, value in params.items() if value is not None}
    return API_BASE + path.lstrip("/") + "?" + urlencode(clean_params)


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("_")[:160] or "elsevier"


def _scopus_page_count(page_size: int, limit: int, view: Optional[str]) -> int:
    max_count = 25 if view and view.upper() in SCOPUS_SMALL_RESULT_VIEWS else 200
    return max(1, min(page_size, limit, max_count))


def _format_quota_headers(headers: Dict[str, Any]) -> str:
    visible = {key: value for key, value in headers.items() if value}
    if not visible:
        return "Quota headers: not returned"
    return "Quota headers: " + ", ".join(
        "%s=%s" % (key, value) for key, value in visible.items()
    )


def write_json(payload: Dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")


def _next_link(links: Iterable[Dict[str, Any]]) -> Optional[str]:
    for link in links:
        if link.get("@ref") == "next":
            return link.get("@href")
    return None


def _is_invalid_cursor_error(exc: requests.HTTPError) -> bool:
    message = str(exc)
    return "INVALID_INPUT" in message and "cursor" in message.lower()


def search_scopus(
    client: Any,
    query: str,
    limit: int,
    page_size: int,
    view: Optional[str] = None,
    use_cursor: bool = False,
) -> Dict[str, Any]:
    """Harvest Scopus search entries using elsapy's authenticated client."""
    entries: List[Dict[str, Any]] = []
    url = _api_url(
        "content/search/scopus",
        {
            "query": query,
            "count": _scopus_page_count(page_size, limit, view),
            "cursor": "*" if use_cursor else None,
            "view": view,
        },
    )
    total_results = 0

    while len(entries) < limit and url:
        response = client.exec_request(url)
        search_results = response.get("search-results", {})
        total_results = int(search_results.get("opensearch:totalResults", 0))
        page_entries = search_results.get("entry", [])
        remaining = limit - len(entries)
        entries.extend(page_entries[:remaining])

        if len(entries) >= total_results:
            break
        url = _next_link(search_results.get("link", []))

    return {
        "query": query,
        "total_results": total_results,
        "retrieved": len(entries),
        "results": entries,
    }


def _scopus_journal_year_query(journal: Journal, year: int) -> str:
    return "%s AND PUBYEAR IS %s" % (_scopus_journal_selector(journal), year)


def _scopus_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _scopus_journal_selector(journal: Journal) -> str:
    if journal.scopus_source_id:
        return "SOURCE-ID(%s)" % journal.scopus_source_id

    issn_terms = ["ISSN(%s)" % issn for issn in journal.all_issns]
    if issn_terms:
        if len(issn_terms) == 1:
            return issn_terms[0]
        return "(" + " OR ".join(issn_terms) + ")"

    return 'SRCTITLE("%s")' % _scopus_literal(journal.title)


def _scopus_journal_query(journal: Journal) -> str:
    return _scopus_journal_selector(journal)


def _as_entries(value: Any) -> List[Dict[str, Any]]:
    if not value:
        return []
    if isinstance(value, dict):
        return [value]
    return list(value)


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _serial_title_variants(title: str) -> List[str]:
    variants = [title]
    if "&" in title:
        variants.append(title.replace("&", "and"))
    section = re.search(
        r"^(Nuclear Instruments and Methods in Physics Research)\s+([AB])$",
        title,
        re.IGNORECASE,
    )
    if section:
        variants.append("%s Section %s" % (section.group(1), section.group(2).upper()))
        variants.append("%s, Section %s" % (section.group(1), section.group(2).upper()))
    return list(dict.fromkeys(variants))


def serial_title_search(client: Any, title: str, count: int = 100) -> List[Dict[str, Any]]:
    all_entries: List[Dict[str, Any]] = []
    seen_source_ids = set()
    for title_variant in _serial_title_variants(title):
        entries = _serial_title_search_once(client, title_variant, count=count)
        for entry in entries:
            source_id = entry.get("source-id")
            if source_id and source_id in seen_source_ids:
                continue
            if source_id:
                seen_source_ids.add(source_id)
            all_entries.append(entry)
    return all_entries


def _serial_title_search_once(client: Any, title: str, count: int = 100) -> List[Dict[str, Any]]:
    url = _api_url(
        "content/serial/title",
        {
            "title": title,
            "content": "journal",
            "count": count,
            "view": "STANDARD",
        },
    )
    payload = client.exec_request(url)
    response = payload.get("serial-metadata-response", {})
    return _as_entries(response.get("entry"))


def enrich_journal_with_scopus_source(
    client: Any,
    conn: Any,
    journal: Journal,
    force: bool = False,
) -> Dict[str, Any]:
    if journal.scopus_source_id and not force:
        return {
            "journal_key": journal.key,
            "title": journal.title,
            "status": "already_matched",
            "source_id": journal.scopus_source_id,
        }

    try:
        entries = serial_title_search(client, journal.title)
        match = select_serial_title_match(journal.title, entries)
        if not match:
            update_journal_scopus_metadata(
                conn,
                journal.key,
                status="unmatched",
                error="No sufficiently close Serial Title API match.",
            )
            return {
                "journal_key": journal.key,
                "title": journal.title,
                "status": "unmatched",
                "source_id": "",
            }

        source_id = str(match.get("source-id") or "")
        serial_title = str(match.get("dc:title") or "")
        print_issn = str(match.get("prism:issn") or "")
        online_issn = str(match.get("prism:eIssn") or "")
        start_year = _as_int(match.get("coverageStartYear"))
        end_year = _as_int(match.get("coverageEndYear"))
        update_journal_scopus_metadata(
            conn,
            journal.key,
            source_id=source_id,
            serial_title=serial_title,
            print_issn=print_issn,
            online_issn=online_issn,
            coverage_start_year=start_year,
            coverage_end_year=end_year,
            status="matched",
        )
        return {
            "journal_key": journal.key,
            "title": journal.title,
            "status": "matched",
            "source_id": source_id,
            "serial_title": serial_title,
            "start_year": start_year,
            "end_year": end_year,
        }
    except requests.HTTPError as exc:
        update_journal_scopus_metadata(
            conn,
            journal.key,
            status="error",
            error=str(exc),
        )
        raise


def _cursor_shard_complete(conn: Any, journal_key: str) -> bool:
    row = conn.execute(
        """
        SELECT complete
        FROM inventory_shards
        WHERE source = 'scopus_search_cursor'
          AND journal_key = ?
          AND year = 0
        """,
        (journal_key,),
    ).fetchone()
    return bool(row and row["complete"])


def _update_journal_from_scopus_page(conn: Any, journal: Journal, entries: List[Dict[str, Any]]) -> None:
    if journal.scopus_source_id or not entries:
        return
    source_ids = [str(entry.get("source-id") or "") for entry in entries if entry.get("source-id")]
    if not source_ids:
        return
    source_id = max(set(source_ids), key=source_ids.count)
    update_journal_scopus_metadata(
        conn,
        journal.key,
        source_id=source_id,
        serial_title=str(entries[0].get("prism:publicationName") or ""),
        print_issn=str(entries[0].get("prism:issn") or ""),
        status="matched_from_article_search",
    )


def inventory_scopus_journal_cursor(
    client: Any,
    journal: Journal,
    conn: Any,
    page_size: int,
    limit: int,
    view: Optional[str] = "STANDARD",
    skip_complete: bool = True,
) -> Dict[str, int]:
    """Inventory one full journal through Scopus Search cursor pagination."""
    if skip_complete and _cursor_shard_complete(conn, journal.key):
        return {
            "total_results": article_count_for_journal(conn, journal.key),
            "seen": 0,
            "unique": article_count_for_journal(conn, journal.key),
            "complete": True,
            "skipped": True,
        }

    query = _scopus_journal_query(journal)
    count = _scopus_page_count(page_size, page_size, view)
    total_results = 0
    retrieved = 0
    cursor_restarts = 0
    max_cursor_restarts = 2
    initial_url = _api_url(
        "content/search/scopus",
        {
            "query": query,
            "count": count,
            "cursor": "*",
            "view": view,
        },
    )
    url = initial_url

    while url:
        if limit and retrieved >= limit:
            break

        try:
            response = client.exec_request(url)
        except requests.HTTPError as exc:
            if (
                _is_invalid_cursor_error(exc)
                and retrieved > 0
                and cursor_restarts < max_cursor_restarts
            ):
                cursor_restarts += 1
                log_request(
                    conn,
                    source="scopus_search_cursor",
                    journal_key=journal.key,
                    query=query,
                    year=0,
                    page_size=count,
                    total_results=total_results,
                    retrieved=retrieved,
                    status="invalid_cursor_restart",
                    status_message=str(exc),
                    quota_headers=client.last_rate_limit_headers,
                )
                conn.commit()
                total_results = 0
                retrieved = 0
                url = initial_url
                continue

            log_request(
                conn,
                source="scopus_search_cursor",
                journal_key=journal.key,
                query=query,
                year=0,
                page_size=count,
                total_results=total_results,
                retrieved=0,
                status="error",
                status_message=str(exc),
                quota_headers=client.last_rate_limit_headers,
            )
            upsert_inventory_shard(
                conn,
                source="scopus_search_cursor",
                journal_key=journal.key,
                year=0,
                query=query,
                page_size=count,
                total_results=total_results,
                seen=retrieved,
                unique_articles=article_count_for_journal(conn, journal.key),
                complete=False,
                status="error",
                last_error=str(exc),
            )
            conn.commit()
            raise

        search_results = response.get("search-results", {})
        total_results = int(search_results.get("opensearch:totalResults") or 0)
        entries = _as_entries(search_results.get("entry"))
        if limit:
            entries = entries[: max(limit - retrieved, 0)]

        _update_journal_from_scopus_page(conn, journal, entries)
        for entry in entries:
            _, article = normalize_scopus_entry(
                journal.key,
                entry,
                publisher_key=journal.publisher_key,
            )
            upsert_article(conn, article)

        retrieved += len(entries)
        log_request(
            conn,
            source="scopus_search_cursor",
            journal_key=journal.key,
            query=query,
            year=0,
            page_size=count,
            total_results=total_results,
            retrieved=len(entries),
            status="ok",
            quota_headers=client.last_rate_limit_headers,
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
    unique_articles = article_count_for_journal(conn, journal.key)
    if complete and unique_articles == 0:
        status = "empty"
    elif complete:
        status = "complete"
    else:
        status = "partial"
    upsert_inventory_shard(
        conn,
        source="scopus_search_cursor",
        journal_key=journal.key,
        year=0,
        query=query,
        page_size=count,
        total_results=total_results,
        seen=retrieved,
        unique_articles=unique_articles,
        complete=complete,
        status=status,
    )
    conn.commit()

    return {
        "total_results": total_results,
        "seen": retrieved,
        "unique": unique_articles,
        "complete": complete,
        "skipped": False,
        "cursor_restarts": cursor_restarts,
    }


def inventory_scopus_year(
    client: Any,
    journal: Journal,
    year: int,
    conn: Any,
    page_size: int,
    limit: int,
    view: Optional[str] = "STANDARD",
) -> Dict[str, int]:
    """Inventory one journal-year through Scopus Search."""
    query = _scopus_journal_year_query(journal, year)
    count = _scopus_page_count(page_size, page_size, view)
    start = 0
    total_results = 0
    retrieved = 0

    while True:
        if limit and retrieved >= limit:
            break

        page_count = count
        if limit:
            page_count = min(page_count, limit - retrieved)

        url = _api_url(
            "content/search/scopus",
            {
                "query": query,
                "count": page_count,
                "start": start,
                "view": view,
            },
        )

        try:
            response = client.exec_request(url)
        except requests.HTTPError as exc:
            log_request(
                conn,
                source="scopus_search",
                journal_key=journal.key,
                query=query,
                year=year,
                start_index=start,
                page_size=page_count,
                status="error",
                status_message=str(exc),
                quota_headers=client.last_rate_limit_headers,
            )
            upsert_inventory_shard(
                conn,
                source="scopus_search",
                journal_key=journal.key,
                year=year,
                query=query,
                page_size=page_count,
                total_results=total_results,
                seen=retrieved,
                unique_articles=article_count_for_journal_year(conn, journal.key, year),
                complete=False,
                status="error",
                last_error=str(exc),
            )
            raise

        search_results = response.get("search-results", {})
        total_results = int(search_results.get("opensearch:totalResults") or 0)
        entries = search_results.get("entry") or []
        if isinstance(entries, dict):
            entries = [entries]

        for entry in entries:
            _, article = normalize_scopus_entry(
                journal.key,
                entry,
                publisher_key=journal.publisher_key,
            )
            upsert_article(conn, article)

        retrieved += len(entries)
        log_request(
            conn,
            source="scopus_search",
            journal_key=journal.key,
            query=query,
            year=year,
            start_index=start,
            page_size=page_count,
            total_results=total_results,
            retrieved=len(entries),
            status="ok",
            quota_headers=client.last_rate_limit_headers,
        )

        if not entries or retrieved >= total_results:
            break
        if retrieved >= 5000:
            break

        start += len(entries)

    complete = retrieved >= total_results
    unique_articles = article_count_for_journal_year(conn, journal.key, year)
    if complete and unique_articles == 0:
        status = "empty"
    elif complete:
        status = "complete"
    else:
        status = "partial"
    upsert_inventory_shard(
        conn,
        source="scopus_search",
        journal_key=journal.key,
        year=year,
        query=query,
        page_size=count,
        total_results=total_results,
        seen=retrieved,
        unique_articles=unique_articles,
        complete=complete,
        status=status,
    )

    return {
        "total_results": total_results,
        "seen": retrieved,
        "unique": unique_articles,
        "complete": complete,
    }


def fetch_full_text(
    client: Any,
    doi: Optional[str],
    pii: Optional[str],
    view: Optional[str] = "META_ABS",
) -> Dict[str, Any]:
    if doi:
        uri = "https://api.elsevier.com/content/article/doi/%s" % quote(doi, safe="")
        identifier = doi
    elif pii:
        uri = "https://api.elsevier.com/content/article/pii/%s" % quote(pii, safe="")
        identifier = pii
    else:
        raise ValueError("A DOI or ScienceDirect PII is required.")

    if view:
        uri = uri + "?" + urlencode({"view": view})

    doc = FullDoc(uri=uri)

    if not doc.read(client):
        raise RuntimeError("Elsevier full-text retrieval failed: %s" % client.req_status)

    return {
        "identifier": identifier,
        "uri": doc.uri,
        "payload": doc.data,
    }


def _article_retrieval_url(
    doi: Optional[str] = None,
    pii: Optional[str] = None,
    eid: Optional[str] = None,
    view: Optional[str] = None,
) -> str:
    if doi:
        uri = "https://api.elsevier.com/content/article/doi/%s" % quote(doi, safe="")
    elif pii:
        uri = "https://api.elsevier.com/content/article/pii/%s" % quote(pii, safe="")
    elif eid:
        uri = "https://api.elsevier.com/content/article/eid/%s" % quote(eid, safe="")
    else:
        raise ValueError("A DOI, PII, or ScienceDirect EID is required.")

    if view:
        uri = uri + "?" + urlencode({"view": view})
    return uri


def fetch_article_xml(
    client: Any,
    output: Path,
    doi: Optional[str] = None,
    pii: Optional[str] = None,
    eid: Optional[str] = None,
    view: Optional[str] = None,
) -> Path:
    uri = _article_retrieval_url(doi=doi, pii=pii, eid=eid, view=view)
    response = client.exec_raw_request(uri, accept="text/xml")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(response.content)
    return output


def fetch_abstract(client: Any, scopus_id: str) -> Dict[str, Any]:
    doc = AbsDoc(scp_id=scopus_id)
    if not doc.read(client):
        raise RuntimeError("Elsevier abstract retrieval failed: %s" % client.req_status)

    return {
        "identifier": scopus_id,
        "uri": doc.uri,
        "payload": doc.data,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Harvest Elsevier records using elsapy and Elsevier API access."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/elsevier.json"),
        help="Path to JSON config. Environment variables override this file.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Inventory database path. Defaults to ELSEVIER_INVENTORY_DB.",
    )
    parser.add_argument(
        "--journals",
        type=Path,
        default=DEFAULT_JOURNALS_PATH,
        help="Journal registry JSON path.",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("check-config", help="Validate local configuration.")
    subparsers.add_parser("init-db", help="Create inventory tables and load journals.")
    subparsers.add_parser("list-journals", help="List configured inventory journals.")
    subparsers.add_parser("inventory-summary", help="Summarize inventoried articles.")
    subparsers.add_parser("catalog-summary", help="Summarize publisher/journal catalog.")
    subparsers.add_parser("download-summary", help="Summarize XML/PDF readiness.")

    catalog = subparsers.add_parser(
        "import-publisher-catalog",
        help="Import a site publisher catalog text file into the journal inventory.",
    )
    catalog.add_argument("--catalog", type=Path, required=True, help="Publisher catalog text file.")

    enrich = subparsers.add_parser(
        "enrich-catalog-scopus",
        help="Resolve catalog journals to Scopus source IDs, ISSNs, and coverage years.",
    )
    enrich.add_argument("--publisher-key", default="elsevier", help="Publisher key to enrich.")
    enrich.add_argument(
        "--priority",
        action="append",
        default=None,
        help="Priority to include, repeatable. Defaults to all priorities.",
    )
    enrich.add_argument("--journal-key", default=None, help="Single journal key to enrich.")
    enrich.add_argument("--limit", type=int, default=0, help="Maximum journals to enrich. 0 means all.")
    enrich.add_argument("--force", action="store_true", help="Refresh already matched journals.")
    enrich.add_argument("--dry-run", action="store_true", help="Print selected journals only.")

    catalog_inventory = subparsers.add_parser(
        "inventory-catalog-scopus",
        help="Inventory catalog journals with Scopus cursor pagination.",
    )
    catalog_inventory.add_argument("--publisher-key", default="elsevier", help="Publisher key to inventory.")
    catalog_inventory.add_argument(
        "--priority",
        action="append",
        default=None,
        help="Priority to include, repeatable. Defaults to all priorities.",
    )
    catalog_inventory.add_argument("--journal-key", default=None, help="Single journal key to inventory.")
    catalog_inventory.add_argument("--limit", type=int, default=0, help="Maximum journals to inventory. 0 means all.")
    catalog_inventory.add_argument(
        "--limit-per-journal",
        type=int,
        default=0,
        help="Maximum records per journal. 0 means all cursor results.",
    )
    catalog_inventory.add_argument("--page-size", type=int, default=200, help="Records per cursor page.")
    catalog_inventory.add_argument("--view", default="STANDARD", help="Scopus Search view.")
    catalog_inventory.add_argument("--dry-run", action="store_true", help="Print selected journals only.")
    catalog_inventory.add_argument(
        "--rerun-complete",
        action="store_true",
        help="Re-inventory journals whose cursor shard is already complete.",
    )

    register_xml = subparsers.add_parser(
        "register-local-article-xml",
        help="Register a downloaded article XML file and optional source PDF in the DB.",
    )
    register_xml.add_argument("--xml", type=Path, required=True, help="Local article XML path.")
    register_xml.add_argument("--pdf", type=Path, default=None, help="Optional local source PDF path.")
    register_xml.add_argument(
        "--publisher-key",
        default="elsevier",
        help="Publisher key to attach to the article.",
    )
    register_xml.add_argument(
        "--journal-key",
        default=None,
        help="Override journal key when it cannot be inferred from the XML.",
    )

    audit = subparsers.add_parser(
        "audit-capabilities",
        help="Probe Elsevier/Scopus capabilities enabled for the configured key/token.",
    )
    audit.add_argument(
        "--output",
        type=Path,
        default=Path("data/capability_audit.json"),
        help="Output JSON report path.",
    )

    test = subparsers.add_parser(
        "test-api",
        help="Make one low-volume Scopus Search request to validate API access.",
    )
    test.add_argument(
        "--query",
        default='TITLE-ABS-KEY("elsevier")',
        help="Query to use for the one-record API test.",
    )

    search = subparsers.add_parser("search-scopus", help="Harvest Scopus search results.")
    search.add_argument("--query", required=True, help="Scopus search query.")
    search.add_argument("--limit", type=int, default=25, help="Maximum records to fetch.")
    search.add_argument("--page-size", type=int, default=25, help="Records per API page.")
    search.add_argument("--view", default=None, help="Optional Elsevier API view.")
    search.add_argument(
        "--use-cursor",
        action="store_true",
        help="Use Scopus cursor pagination when your API key is enabled for it.",
    )
    search.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output JSON path. Defaults to data/scopus_<query>.json.",
    )

    inventory = subparsers.add_parser(
        "inventory-scopus",
        help="Inventory article candidates from Scopus Search by journal/year.",
    )
    inventory_target = inventory.add_mutually_exclusive_group(required=True)
    inventory_target.add_argument("--journal-key", help="Journal key from config/journals.json.")
    inventory_target.add_argument(
        "--all-journals",
        action="store_true",
        help="Inventory every configured journal.",
    )
    inventory_year = inventory.add_mutually_exclusive_group(required=True)
    inventory_year.add_argument("--year", type=int, help="Single publication year.")
    inventory_year.add_argument(
        "--start-year",
        type=int,
        help="First publication year for a range. Uses current year as end unless set.",
    )
    inventory_year.add_argument(
        "--all-years",
        action="store_true",
        help="Use each selected journal's configured start_year through --end-year/current year.",
    )
    inventory.add_argument("--end-year", type=int, default=None, help="Last publication year.")
    inventory.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the planned journal-year shards without calling the API.",
    )
    inventory.add_argument(
        "--limit-per-year",
        type=int,
        default=0,
        help="Maximum records per journal-year. 0 means all returned records.",
    )
    inventory.add_argument(
        "--page-size",
        type=int,
        default=25,
        help="Scopus Search page size. 25 is the safest default for basic keys.",
    )
    inventory.add_argument(
        "--view",
        default="STANDARD",
        help="Scopus Search view for inventory records.",
    )

    full = subparsers.add_parser(
        "fetch-full-text",
        help="Fetch a ScienceDirect full-text retrieval payload by DOI or PII.",
    )
    full_id = full.add_mutually_exclusive_group(required=True)
    full_id.add_argument("--doi", help="Document DOI.")
    full_id.add_argument("--pii", help="ScienceDirect PII.")
    full.add_argument(
        "--view",
        default="META_ABS",
        choices=["META", "META_ABS", "META_ABS_REF", "FULL", "ENTITLED"],
        help="Article Retrieval API view.",
    )
    full.add_argument("--output", type=Path, default=None, help="Output JSON path.")

    xml = subparsers.add_parser(
        "fetch-article-xml",
        help="Fetch a ScienceDirect Article Retrieval XML payload by DOI, PII, or EID.",
    )
    xml_id = xml.add_mutually_exclusive_group(required=True)
    xml_id.add_argument("--doi", help="Document DOI.")
    xml_id.add_argument("--pii", help="ScienceDirect PII.")
    xml_id.add_argument("--eid", help="ScienceDirect article EID, usually 1-s2.0-...")
    xml.add_argument(
        "--view",
        default=None,
        help="Optional Article Retrieval API view. Omit when XML full text is already returned.",
    )
    xml.add_argument("--output", type=Path, required=True, help="Output XML path.")

    abstract = subparsers.add_parser(
        "fetch-abstract",
        help="Fetch a Scopus abstract retrieval payload by Scopus ID.",
    )
    abstract.add_argument("--scopus-id", required=True, help="Scopus document ID.")
    abstract.add_argument("--output", type=Path, default=None, help="Output JSON path.")

    return parser


def main() -> int:
    args = build_parser().parse_args()
    settings = load_settings(args.config)
    client = build_client(settings)
    db_path = args.db or settings.inventory_db_path

    if args.command == "check-config":
        print("Elsevier config loaded.")
        print("Data directory: %s" % client.local_dir)
        print("Inventory database: %s" % db_path)
        print("Institutional token: %s" % ("configured" if settings.inst_token else "not set"))
        print("Max requests per second: %s" % settings.max_requests_per_second)
        print("Request timeout seconds: %s" % settings.request_timeout_seconds)
        print("Max retries: %s" % settings.max_retries)
        print("Scopus cursor pagination: %s" % ("enabled" if settings.scopus_use_cursor else "disabled"))
        return 0

    if args.command == "init-db":
        journals = load_journals(args.journals)
        with connect(db_path) as conn:
            initialize_database(conn)
            upsert_journals(conn, journals)
        print("Initialized %s with %s journals." % (db_path, len(journals)))
        return 0

    if args.command == "list-journals":
        journals = load_journals(args.journals)
        with connect(db_path) as conn:
            initialize_database(conn)
            upsert_journals(conn, journals)
            rows = journal_counts(conn)
        for row in rows:
            print(
                "%s | %s | %s | %s | articles=%s | years=%s-%s"
                % (
                    row["publisher_key"],
                    row["priority"] or "",
                    row["journal_key"],
                    row["title"],
                    row["articles"],
                    row["first_year"] or "",
                    row["last_year"] or "",
                )
            )
        return 0

    if args.command == "import-publisher-catalog":
        publisher, journals = parse_publisher_catalog(args.catalog)
        with connect(db_path) as conn:
            initialize_database(conn)
            upsert_publisher(conn, publisher)
            upsert_journals(conn, journals)
        print(
            "Imported %s journals for %s/%s into %s."
            % (len(journals), publisher.name, publisher.platform, db_path)
        )
        return 0

    if args.command == "enrich-catalog-scopus":
        with connect(db_path) as conn:
            initialize_database(conn)
            journals = load_journals_from_database(
                conn,
                publisher_key=args.publisher_key,
                priorities=args.priority,
                journal_key=args.journal_key,
            )
            if args.limit:
                journals = journals[: args.limit]
            if args.dry_run:
                for journal in journals:
                    print("%s | %s | %s" % (journal.priority, journal.key, journal.title))
                print("Selected journals: %s" % len(journals))
                return 0

            matched = 0
            unmatched = 0
            for journal in journals:
                result = enrich_journal_with_scopus_source(
                    client,
                    conn,
                    journal,
                    force=args.force,
                )
                conn.commit()
                if result["status"] in {"matched", "already_matched"}:
                    matched += 1
                else:
                    unmatched += 1
                print(
                    "%s | %s | %s | %s"
                    % (
                        journal.key,
                        result["status"],
                        result.get("source_id", ""),
                        result.get("serial_title", journal.title),
                    )
                )
        print("Catalog enrichment complete: matched=%s unmatched=%s" % (matched, unmatched))
        print(_format_quota_headers(client.last_rate_limit_headers))
        return 0

    if args.command == "inventory-catalog-scopus":
        with connect(db_path) as conn:
            initialize_database(conn)
            journals = load_journals_from_database(
                conn,
                publisher_key=args.publisher_key,
                priorities=args.priority,
                journal_key=args.journal_key,
            )
            if args.limit:
                journals = journals[: args.limit]
            if args.dry_run:
                for journal in journals:
                    print(
                        "%s | %s | %s | %s"
                        % (
                            journal.priority,
                            journal.key,
                            journal.title,
                            _scopus_journal_query(journal),
                        )
                    )
                print("Selected journals: %s" % len(journals))
                return 0

            completed = 0
            partial = 0
            skipped = 0
            for journal in journals:
                result = inventory_scopus_journal_cursor(
                    client,
                    journal=journal,
                    conn=conn,
                    page_size=args.page_size,
                    limit=args.limit_per_journal,
                    view=args.view,
                    skip_complete=not args.rerun_complete,
                )
                if result.get("skipped"):
                    skipped += 1
                elif result["complete"]:
                    completed += 1
                else:
                    partial += 1
                print(
                    "%s: seen=%s unique=%s total=%s complete=%s%s"
                    % (
                        journal.key,
                        result["seen"],
                        result["unique"],
                        result["total_results"],
                        "yes" if result["complete"] else "no",
                        " skipped" if result.get("skipped") else "",
                    )
                )
        print(
            "Catalog inventory complete: completed=%s partial=%s skipped=%s"
            % (completed, partial, skipped)
        )
        print(_format_quota_headers(client.last_rate_limit_headers))
        return 0

    if args.command == "catalog-summary":
        with connect(db_path) as conn:
            initialize_database(conn)
            rows = publisher_catalog_summary(conn)
        if not rows:
            print("No publisher catalog rows loaded yet.")
            return 0
        for row in rows:
            print(
                "%s | %s%s | journals=%s | P0=%s P1=%s P2=%s P3=%s | issn_ready=%s | articles=%s"
                % (
                    row["publisher_key"],
                    row["publisher_name"],
                    (" / " + row["platform"]) if row["platform"] else "",
                    row["journals"],
                    row["p0"] or 0,
                    row["p1"] or 0,
                    row["p2"] or 0,
                    row["p3"] or 0,
                    row["harvestable_with_issn"] or 0,
                    row["articles"] or 0,
                )
            )
        return 0

    if args.command == "download-summary":
        with connect(db_path) as conn:
            initialize_database(conn)
            rows = download_status_summary(conn)
        if not rows:
            print("No articles inventoried yet.")
            return 0
        for row in rows:
            print(
                "%s | xml=%s/%s | pdf=%s required=%s | articles=%s"
                % (
                    row["publisher_key"] or "",
                    row["xml_status"],
                    row["xml_kind"],
                    row["pdf_status"],
                    row["pdf_required"],
                    row["articles"],
                )
            )
        return 0

    if args.command == "register-local-article-xml":
        with connect(db_path) as conn:
            initialize_database(conn)
            result = register_article_xml(
                conn,
                xml_path=args.xml,
                pdf_path=args.pdf,
                publisher_key=args.publisher_key,
                journal_key=args.journal_key,
            )
        print(
            "%s | %s | xml=%s | pdf_required=%s | pdf=%s | %s"
            % (
                result["publisher_key"],
                result["article_key"],
                result["xml_kind"],
                result["pdf_required"],
                result["pdf_status"],
                result["title"],
            )
        )
        return 0

    if args.command == "inventory-summary":
        with connect(db_path) as conn:
            initialize_database(conn)
            rows = inventory_summary(conn)
        if not rows:
            print("No articles inventoried yet.")
            return 0
        for row in rows:
            print(
                "%s | %s | articles=%s | pii=%s | doi=%s | article_url=%s"
                % (
                    row["journal_key"],
                    row["year"],
                    row["articles"],
                    row["with_pii"],
                    row["with_doi"],
                    row["with_article_url"],
                )
                + (
                    " | source_seen=%s/%s | shard=%s"
                    % (
                        row["source_seen"] if row["source_seen"] is not None else "",
                        row["source_total"] if row["source_total"] is not None else "",
                        row["shard_status"] or "unknown",
                    )
                )
            )
        return 0

    if args.command == "audit-capabilities":
        audit = run_capability_audit(settings)
        write_capability_audit(audit, args.output)
        print_capability_audit(audit)
        print("Wrote capability audit to %s" % args.output)
        return 0

    if args.command == "test-api":
        payload = search_scopus(
            client,
            query=args.query,
            limit=1,
            page_size=1,
            use_cursor=False,
        )
        print(
            "Elsevier API test ok: retrieved %s of %s matching Scopus records."
            % (payload["retrieved"], payload["total_results"])
        )
        print(_format_quota_headers(client.last_rate_limit_headers))
        return 0

    if args.command == "search-scopus":
        payload = search_scopus(
            client,
            query=args.query,
            limit=args.limit,
            page_size=args.page_size,
            view=args.view,
            use_cursor=args.use_cursor or settings.scopus_use_cursor,
        )
        output = args.output or settings.data_dir / ("scopus_%s.json" % _safe_name(args.query))
        write_json(payload, output)
        print("Wrote %s Scopus records to %s" % (payload["retrieved"], output))
        print(_format_quota_headers(client.last_rate_limit_headers))
        return 0

    if args.command == "inventory-scopus":
        journals = load_journals(args.journals)
        selected = journals
        if args.journal_key:
            selected = [journal for journal in journals if journal.key == args.journal_key]
            if not selected:
                print("Unknown journal key: %s" % args.journal_key, file=sys.stderr)
                return 2

        end_year = args.end_year or datetime.now().year
        plan = []
        for journal in selected:
            if args.year:
                journal_start_year = args.year
                journal_end_year = args.year
            elif args.all_years:
                if journal.start_year is None:
                    print(
                        "Journal %s has no start_year configured." % journal.key,
                        file=sys.stderr,
                    )
                    return 2
                journal_start_year = journal.start_year
                journal_end_year = end_year
            else:
                journal_start_year = args.start_year
                journal_end_year = end_year

            if journal_end_year < journal_start_year:
                print(
                    "End year %s is before start year %s for %s."
                    % (journal_end_year, journal_start_year, journal.key),
                    file=sys.stderr,
                )
                return 2

            for year in range(journal_start_year, journal_end_year + 1):
                plan.append((journal, year))

        if args.dry_run:
            for journal, year in plan:
                print(
                    "%s %s | %s | %s"
                    % (
                        journal.key,
                        year,
                        journal.title,
                        _scopus_journal_year_query(journal, year),
                    )
                )
            print("Planned journal-year shards: %s" % len(plan))
            print("Minimum API requests: %s" % len(plan))
            return 0

        with connect(db_path) as conn:
            initialize_database(conn)
            upsert_journals(conn, journals)
            for journal, year in plan:
                result = inventory_scopus_year(
                    client,
                    journal=journal,
                    year=year,
                    conn=conn,
                    page_size=args.page_size,
                    limit=args.limit_per_year,
                    view=args.view,
                )
                print(
                    "%s %s: seen=%s unique=%s total=%s complete=%s"
                    % (
                        journal.key,
                        year,
                        result["seen"],
                        result["unique"],
                        result["total_results"],
                        "yes" if result["complete"] else "no",
                    )
                )
                if result["total_results"] > 5000:
                    print(
                        "  result set hit Scopus non-cursor limit; split this year further.",
                        file=sys.stderr,
                    )
        print(_format_quota_headers(client.last_rate_limit_headers))
        return 0

    if args.command == "fetch-full-text":
        payload = fetch_full_text(client, doi=args.doi, pii=args.pii, view=args.view)
        identifier = args.doi or args.pii
        output = args.output or settings.data_dir / (
            "full_text_%s.json" % _safe_name(identifier)
        )
        write_json(payload, output)
        print("Wrote full-text payload to %s" % output)
        print(_format_quota_headers(client.last_rate_limit_headers))
        return 0

    if args.command == "fetch-article-xml":
        output = fetch_article_xml(
            client,
            output=args.output,
            doi=args.doi,
            pii=args.pii,
            eid=args.eid,
            view=args.view,
        )
        print("Wrote article XML to %s" % output)
        print(_format_quota_headers(client.last_rate_limit_headers))
        return 0

    if args.command == "fetch-abstract":
        payload = fetch_abstract(client, scopus_id=args.scopus_id)
        output = args.output or settings.data_dir / (
            "abstract_%s.json" % _safe_name(args.scopus_id)
        )
        write_json(payload, output)
        print("Wrote abstract payload to %s" % output)
        print(_format_quota_headers(client.last_rate_limit_headers))
        return 0

    raise RuntimeError("Unknown command: %s" % args.command)


if __name__ == "__main__":
    raise SystemExit(main())
