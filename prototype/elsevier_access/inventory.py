"""SQLite-backed article inventory for planned Elsevier downloads."""

import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple


DEFAULT_JOURNALS_PATH = Path("config/journals.json")


@dataclass(frozen=True)
class Publisher:
    key: str
    name: str
    platform: str = ""
    catalog_source: str = ""
    catalog_generated_at: str = ""
    notes: str = ""


@dataclass(frozen=True)
class Journal:
    key: str
    title: str
    print_issn: str
    online_issn: str
    alternate_issns: Tuple[str, ...]
    start_year: Optional[int]
    notes: str = ""
    publisher_key: str = "elsevier"
    priority: str = ""
    mission_tags: Tuple[str, ...] = ()
    catalog_section: str = ""
    rag_use: str = ""
    catalog_source: str = ""
    scopus_source_id: str = ""
    scopus_serial_title: str = ""
    scopus_coverage_start_year: Optional[int] = None
    scopus_coverage_end_year: Optional[int] = None
    scopus_enrichment_status: str = ""

    @property
    def search_issn(self) -> str:
        return self.print_issn or self.online_issn

    @property
    def all_issns(self) -> Tuple[str, ...]:
        values = [self.print_issn, self.online_issn, *self.alternate_issns]
        return tuple(dict.fromkeys(value for value in values if value))


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "item"


def load_journals(path: Path = DEFAULT_JOURNALS_PATH) -> List[Journal]:
    with path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)

    return [
        Journal(
            key=item["key"],
            title=item["title"],
            print_issn=item.get("print_issn", ""),
            online_issn=item.get("online_issn", ""),
            alternate_issns=tuple(item.get("alternate_issns", [])),
            start_year=item.get("start_year"),
            notes=item.get("notes", ""),
            publisher_key=item.get("publisher_key", "elsevier"),
            priority=item.get("priority", ""),
            mission_tags=tuple(item.get("mission_tags", [])),
            catalog_section=item.get("catalog_section", ""),
            rag_use=item.get("rag_use", ""),
            catalog_source=item.get("catalog_source", ""),
            scopus_source_id=item.get("scopus_source_id", ""),
            scopus_serial_title=item.get("scopus_serial_title", ""),
            scopus_coverage_start_year=item.get("scopus_coverage_start_year"),
            scopus_coverage_end_year=item.get("scopus_coverage_end_year"),
            scopus_enrichment_status=item.get("scopus_enrichment_status", ""),
        )
        for item in raw
    ]


def parse_publisher_catalog(path: Path) -> Tuple[Publisher, List[Journal]]:
    """Parse the site publisher catalog markdown-ish text format."""
    lines = path.read_text(encoding="utf-8").splitlines()
    publisher_name = "Unknown publisher"
    catalog_generated_at = ""
    current_section = ""
    raw_entries: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None

    def finish_current() -> None:
        nonlocal current
        if current:
            raw_entries.append(current)
            current = None

    for line in lines:
        if line.startswith("Publisher catalog:"):
            publisher_name = line.split(":", 1)[1].strip()
            continue
        if line.startswith("Generated:"):
            catalog_generated_at = line.split(":", 1)[1].strip()
            continue
        if line.startswith("## "):
            finish_current()
            current_section = line[3:].strip()
            continue

        match = re.match(r"^- \[(P[0-9]+)\]\s+(.+?)\s*$", line)
        if match:
            finish_current()
            current = {
                "priority": match.group(1),
                "title": match.group(2),
                "tags": [],
                "rag_use": "",
                "section": current_section,
            }
            continue

        stripped = line.strip()
        if current and stripped.startswith("Tags:"):
            current["tags"] = [
                tag.strip()
                for tag in stripped.split(":", 1)[1].split(",")
                if tag.strip()
            ]
            continue
        if current and stripped.startswith("RAG use:"):
            current["rag_use"] = stripped.split(":", 1)[1].strip()
            continue

    finish_current()

    if "/" in publisher_name:
        publisher_part, platform = [part.strip() for part in publisher_name.split("/", 1)]
    else:
        publisher_part, platform = publisher_name, ""
    publisher_key = slugify(publisher_part)
    publisher = Publisher(
        key=publisher_key,
        name=publisher_part,
        platform=platform,
        catalog_source=str(path),
        catalog_generated_at=catalog_generated_at,
    )

    def journal_key(title: str) -> str:
        title_key = slugify(title)
        if publisher_key == "elsevier":
            return title_key
        return "%s-%s" % (publisher_key, title_key)

    journals = [
        Journal(
            key=journal_key(entry["title"]),
            title=entry["title"],
            print_issn="",
            online_issn="",
            alternate_issns=(),
            start_year=None,
            notes="",
            publisher_key=publisher_key,
            priority=entry["priority"],
            mission_tags=tuple(entry["tags"]),
            catalog_section=entry["section"],
            rag_use=entry["rag_use"],
            catalog_source=str(path),
        )
        for entry in raw_entries
    ]
    return publisher, journals


@contextmanager
def connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _column_names(conn: sqlite3.Connection, table: str) -> Tuple[str, ...]:
    return tuple(row["name"] for row in conn.execute("PRAGMA table_info(%s)" % table))


def _add_column_if_missing(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    definition: str,
) -> None:
    if column not in _column_names(conn, table):
        conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, definition))


def initialize_database(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS publishers (
            key TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            platform TEXT,
            catalog_source TEXT,
            catalog_generated_at TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS journals (
            key TEXT PRIMARY KEY,
            publisher_key TEXT NOT NULL DEFAULT 'elsevier',
            title TEXT NOT NULL,
            print_issn TEXT,
            online_issn TEXT,
            alternate_issns TEXT NOT NULL DEFAULT '[]',
            start_year INTEGER,
            notes TEXT,
            priority TEXT,
            mission_tags TEXT NOT NULL DEFAULT '[]',
            catalog_section TEXT,
            rag_use TEXT,
            catalog_source TEXT,
            catalog_seen_at TEXT,
            scopus_source_id TEXT,
            scopus_serial_title TEXT,
            scopus_coverage_start_year INTEGER,
            scopus_coverage_end_year INTEGER,
            scopus_enriched_at TEXT,
            scopus_enrichment_status TEXT,
            scopus_enrichment_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS articles (
            article_key TEXT PRIMARY KEY,
            publisher_key TEXT NOT NULL DEFAULT 'elsevier',
            journal_key TEXT NOT NULL REFERENCES journals(key),
            source TEXT NOT NULL,
            title TEXT,
            creator TEXT,
            publication_name TEXT,
            issn TEXT,
            volume TEXT,
            issue TEXT,
            page_range TEXT,
            cover_date TEXT,
            cover_display_date TEXT,
            publication_year INTEGER,
            doi TEXT,
            pii TEXT,
            scopus_id TEXT,
            scopus_eid TEXT,
            source_id TEXT,
            article_api_url TEXT,
            abstract_api_url TEXT,
            scopus_url TEXT,
            openaccess TEXT,
            openaccess_flag INTEGER,
            subtype TEXT,
            subtype_description TEXT,
            citedby_count INTEGER,
            raw_json TEXT NOT NULL,
            inventory_status TEXT NOT NULL DEFAULT 'inventoried',
            download_status TEXT NOT NULL DEFAULT 'pending',
            entitlement_status TEXT NOT NULL DEFAULT 'unknown',
            xml_status TEXT NOT NULL DEFAULT 'not_requested',
            xml_kind TEXT NOT NULL DEFAULT 'unknown',
            xml_view TEXT,
            xml_source TEXT,
            xml_path TEXT,
            xml_checked_at TEXT,
            xml_has_body INTEGER,
            xml_has_tables INTEGER,
            xml_has_figures INTEGER,
            xml_has_equations INTEGER,
            pdf_required INTEGER NOT NULL DEFAULT 0,
            pdf_status TEXT NOT NULL DEFAULT 'not_requested',
            pdf_source TEXT,
            pdf_path TEXT,
            pdf_checked_at TEXT,
            last_error TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        );

        DROP INDEX IF EXISTS idx_articles_doi;
        DROP INDEX IF EXISTS idx_articles_pii;
        DROP INDEX IF EXISTS idx_articles_scopus_id;

        CREATE INDEX IF NOT EXISTS idx_articles_doi
            ON articles(doi) WHERE doi IS NOT NULL AND doi != '';
        CREATE INDEX IF NOT EXISTS idx_articles_pii
            ON articles(pii) WHERE pii IS NOT NULL AND pii != '';
        CREATE INDEX IF NOT EXISTS idx_articles_scopus_id
            ON articles(scopus_id) WHERE scopus_id IS NOT NULL AND scopus_id != '';
        CREATE INDEX IF NOT EXISTS idx_articles_journal_year
            ON articles(journal_key, publication_year);
        CREATE INDEX IF NOT EXISTS idx_articles_download_status
            ON articles(download_status);

        CREATE TABLE IF NOT EXISTS article_assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            article_key TEXT NOT NULL REFERENCES articles(article_key),
            publisher_key TEXT NOT NULL,
            asset_type TEXT NOT NULL,
            asset_kind TEXT,
            source TEXT,
            source_url TEXT,
            local_path TEXT NOT NULL DEFAULT '',
            content_type TEXT,
            byte_size INTEGER,
            sha256 TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(article_key, asset_type, local_path)
        );

        CREATE INDEX IF NOT EXISTS idx_article_assets_article
            ON article_assets(article_key);
        CREATE INDEX IF NOT EXISTS idx_article_assets_type
            ON article_assets(asset_type, status);

        CREATE TABLE IF NOT EXISTS request_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            journal_key TEXT,
            query TEXT NOT NULL,
            year INTEGER,
            start_index INTEGER,
            page_size INTEGER,
            total_results INTEGER,
            retrieved INTEGER,
            status TEXT NOT NULL,
            status_message TEXT,
            quota_limit TEXT,
            quota_remaining TEXT,
            quota_reset TEXT,
            els_status TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS inventory_shards (
            source TEXT NOT NULL,
            journal_key TEXT NOT NULL REFERENCES journals(key),
            year INTEGER NOT NULL,
            query TEXT NOT NULL,
            page_size INTEGER,
            total_results INTEGER,
            seen INTEGER NOT NULL DEFAULT 0,
            unique_articles INTEGER NOT NULL DEFAULT 0,
            complete INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            last_error TEXT,
            first_started_at TEXT NOT NULL,
            last_completed_at TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (source, journal_key, year)
        );
        """
    )
    _add_column_if_missing(
        conn, "journals", "alternate_issns", "TEXT NOT NULL DEFAULT '[]'"
    )
    _add_column_if_missing(
        conn, "journals", "publisher_key", "TEXT NOT NULL DEFAULT 'elsevier'"
    )
    _add_column_if_missing(conn, "journals", "priority", "TEXT")
    _add_column_if_missing(
        conn, "journals", "mission_tags", "TEXT NOT NULL DEFAULT '[]'"
    )
    _add_column_if_missing(conn, "journals", "catalog_section", "TEXT")
    _add_column_if_missing(conn, "journals", "rag_use", "TEXT")
    _add_column_if_missing(conn, "journals", "catalog_source", "TEXT")
    _add_column_if_missing(conn, "journals", "catalog_seen_at", "TEXT")
    _add_column_if_missing(conn, "journals", "scopus_source_id", "TEXT")
    _add_column_if_missing(conn, "journals", "scopus_serial_title", "TEXT")
    _add_column_if_missing(conn, "journals", "scopus_coverage_start_year", "INTEGER")
    _add_column_if_missing(conn, "journals", "scopus_coverage_end_year", "INTEGER")
    _add_column_if_missing(conn, "journals", "scopus_enriched_at", "TEXT")
    _add_column_if_missing(conn, "journals", "scopus_enrichment_status", "TEXT")
    _add_column_if_missing(conn, "journals", "scopus_enrichment_error", "TEXT")

    article_columns = {
        "publisher_key": "TEXT NOT NULL DEFAULT 'elsevier'",
        "xml_status": "TEXT NOT NULL DEFAULT 'not_requested'",
        "xml_kind": "TEXT NOT NULL DEFAULT 'unknown'",
        "xml_view": "TEXT",
        "xml_source": "TEXT",
        "xml_path": "TEXT",
        "xml_checked_at": "TEXT",
        "xml_has_body": "INTEGER",
        "xml_has_tables": "INTEGER",
        "xml_has_figures": "INTEGER",
        "xml_has_equations": "INTEGER",
        "pdf_required": "INTEGER NOT NULL DEFAULT 0",
        "pdf_status": "TEXT NOT NULL DEFAULT 'not_requested'",
        "pdf_source": "TEXT",
        "pdf_path": "TEXT",
        "pdf_checked_at": "TEXT",
    }
    for column, definition in article_columns.items():
        _add_column_if_missing(conn, "articles", column, definition)

    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_articles_publisher
            ON articles(publisher_key);
        CREATE INDEX IF NOT EXISTS idx_articles_xml_kind
            ON articles(xml_kind);
        CREATE INDEX IF NOT EXISTS idx_articles_pdf_required
            ON articles(pdf_required, pdf_status);
        """
    )

    upsert_publisher(
        conn,
        Publisher(
            key="elsevier",
            name="Elsevier",
            platform="ScienceDirect",
            notes="Default publisher for existing Elsevier inventory records.",
        ),
    )
    conn.execute(
        """
        UPDATE articles
        SET publisher_key = COALESCE(
            (SELECT publisher_key FROM journals WHERE journals.key = articles.journal_key),
            publisher_key,
            'elsevier'
        )
        WHERE publisher_key IS NULL OR publisher_key = ''
        """
    )


def upsert_publisher(conn: sqlite3.Connection, publisher: Publisher) -> None:
    now = utc_now()
    conn.execute(
        """
        INSERT INTO publishers (
            key, name, platform, catalog_source, catalog_generated_at,
            notes, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            name = excluded.name,
            platform = COALESCE(NULLIF(excluded.platform, ''), publishers.platform),
            catalog_source = COALESCE(NULLIF(excluded.catalog_source, ''), publishers.catalog_source),
            catalog_generated_at = COALESCE(NULLIF(excluded.catalog_generated_at, ''), publishers.catalog_generated_at),
            notes = COALESCE(NULLIF(excluded.notes, ''), publishers.notes),
            updated_at = excluded.updated_at
        """,
        (
            publisher.key,
            publisher.name,
            publisher.platform,
            publisher.catalog_source,
            publisher.catalog_generated_at,
            publisher.notes,
            now,
            now,
        ),
    )


def upsert_journals(conn: sqlite3.Connection, journals: Iterable[Journal]) -> None:
    now = utc_now()
    for journal in journals:
        conn.execute(
            """
            INSERT INTO journals (
                key, publisher_key, title, print_issn, online_issn,
                alternate_issns, start_year, notes, priority, mission_tags,
                catalog_section, rag_use, catalog_source, catalog_seen_at,
                scopus_source_id, scopus_serial_title,
                scopus_coverage_start_year, scopus_coverage_end_year,
                scopus_enrichment_status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                publisher_key = COALESCE(NULLIF(excluded.publisher_key, ''), journals.publisher_key),
                title = excluded.title,
                print_issn = COALESCE(NULLIF(excluded.print_issn, ''), journals.print_issn),
                online_issn = COALESCE(NULLIF(excluded.online_issn, ''), journals.online_issn),
                alternate_issns = CASE
                    WHEN excluded.alternate_issns != '[]' THEN excluded.alternate_issns
                    ELSE journals.alternate_issns
                END,
                start_year = COALESCE(excluded.start_year, journals.start_year),
                notes = COALESCE(NULLIF(excluded.notes, ''), journals.notes),
                priority = COALESCE(NULLIF(excluded.priority, ''), journals.priority),
                mission_tags = CASE
                    WHEN excluded.mission_tags != '[]' THEN excluded.mission_tags
                    ELSE journals.mission_tags
                END,
                catalog_section = COALESCE(NULLIF(excluded.catalog_section, ''), journals.catalog_section),
                rag_use = COALESCE(NULLIF(excluded.rag_use, ''), journals.rag_use),
                catalog_source = COALESCE(NULLIF(excluded.catalog_source, ''), journals.catalog_source),
                catalog_seen_at = COALESCE(excluded.catalog_seen_at, journals.catalog_seen_at),
                scopus_source_id = COALESCE(NULLIF(excluded.scopus_source_id, ''), journals.scopus_source_id),
                scopus_serial_title = COALESCE(NULLIF(excluded.scopus_serial_title, ''), journals.scopus_serial_title),
                scopus_coverage_start_year = COALESCE(excluded.scopus_coverage_start_year, journals.scopus_coverage_start_year),
                scopus_coverage_end_year = COALESCE(excluded.scopus_coverage_end_year, journals.scopus_coverage_end_year),
                scopus_enrichment_status = COALESCE(NULLIF(excluded.scopus_enrichment_status, ''), journals.scopus_enrichment_status),
                updated_at = excluded.updated_at
            """,
            (
                journal.key,
                journal.publisher_key,
                journal.title,
                journal.print_issn,
                journal.online_issn,
                json.dumps(list(journal.alternate_issns)),
                journal.start_year,
                journal.notes,
                journal.priority,
                json.dumps(list(journal.mission_tags)),
                journal.catalog_section,
                journal.rag_use,
                journal.catalog_source,
                now if journal.catalog_source or journal.priority else None,
                journal.scopus_source_id,
                journal.scopus_serial_title,
                journal.scopus_coverage_start_year,
                journal.scopus_coverage_end_year,
                journal.scopus_enrichment_status,
                now,
                now,
            ),
        )


def _json_list(value: Any) -> Tuple[str, ...]:
    if not value:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(str(item) for item in value if item)
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return ()
    if isinstance(decoded, list):
        return tuple(str(item) for item in decoded if item)
    return ()


def _row_to_journal(row: sqlite3.Row) -> Journal:
    return Journal(
        key=row["key"],
        title=row["title"],
        print_issn=row["print_issn"] or "",
        online_issn=row["online_issn"] or "",
        alternate_issns=_json_list(row["alternate_issns"]),
        start_year=row["start_year"],
        notes=row["notes"] or "",
        publisher_key=row["publisher_key"] or "elsevier",
        priority=row["priority"] or "",
        mission_tags=_json_list(row["mission_tags"]),
        catalog_section=row["catalog_section"] or "",
        rag_use=row["rag_use"] or "",
        catalog_source=row["catalog_source"] or "",
        scopus_source_id=row["scopus_source_id"] or "",
        scopus_serial_title=row["scopus_serial_title"] or "",
        scopus_coverage_start_year=row["scopus_coverage_start_year"],
        scopus_coverage_end_year=row["scopus_coverage_end_year"],
        scopus_enrichment_status=row["scopus_enrichment_status"] or "",
    )


def load_journals_from_database(
    conn: sqlite3.Connection,
    publisher_key: str = "elsevier",
    priorities: Optional[Iterable[str]] = None,
    journal_key: Optional[str] = None,
) -> List[Journal]:
    clauses = ["publisher_key = ?"]
    params: List[Any] = [publisher_key]
    if priorities:
        values = [value for value in priorities if value]
        if values:
            clauses.append("priority IN (%s)" % ",".join("?" for _ in values))
            params.extend(values)
    if journal_key:
        clauses.append("key = ?")
        params.append(journal_key)

    rows = conn.execute(
        """
        SELECT *
        FROM journals
        WHERE %s
        ORDER BY
            CASE priority
                WHEN 'P0' THEN 0
                WHEN 'P1' THEN 1
                WHEN 'P2' THEN 2
                WHEN 'P3' THEN 3
                ELSE 9
            END,
            title
        """
        % " AND ".join(clauses),
        params,
    ).fetchall()
    return [_row_to_journal(row) for row in rows]


def update_journal_scopus_metadata(
    conn: sqlite3.Connection,
    journal_key: str,
    source_id: str = "",
    serial_title: str = "",
    print_issn: str = "",
    online_issn: str = "",
    coverage_start_year: Optional[int] = None,
    coverage_end_year: Optional[int] = None,
    status: str = "matched",
    error: str = "",
) -> None:
    now = utc_now()
    conn.execute(
        """
        UPDATE journals
        SET
            scopus_source_id = COALESCE(NULLIF(?, ''), scopus_source_id),
            scopus_serial_title = COALESCE(NULLIF(?, ''), scopus_serial_title),
            print_issn = COALESCE(NULLIF(?, ''), print_issn),
            online_issn = COALESCE(NULLIF(?, ''), online_issn),
            start_year = COALESCE(start_year, ?),
            scopus_coverage_start_year = COALESCE(?, scopus_coverage_start_year),
            scopus_coverage_end_year = COALESCE(?, scopus_coverage_end_year),
            scopus_enriched_at = ?,
            scopus_enrichment_status = ?,
            scopus_enrichment_error = ?,
            updated_at = ?
        WHERE key = ?
        """,
        (
            source_id,
            serial_title,
            print_issn,
            online_issn,
            coverage_start_year,
            coverage_start_year,
            coverage_end_year,
            now,
            status,
            error,
            now,
            journal_key,
        ),
    )


def normalize_title_for_match(value: str) -> str:
    value = value.replace("&", "and").lower()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    value = re.sub(r"\b(the|and)\b", " ", value)
    return " ".join(value.split())


def select_serial_title_match(
    journal_title: str,
    entries: Iterable[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    target = normalize_title_for_match(journal_title)
    suffix = re.search(r"\b([ab])\s*$", journal_title, re.IGNORECASE)
    entry_list = list(entries)
    if suffix and "nuclear instruments" in target:
        section = "section %s" % suffix.group(1).lower()
        for entry in entry_list:
            candidate = normalize_title_for_match(str(entry.get("dc:title") or ""))
            if section in candidate:
                return entry

    scored: List[Tuple[float, Dict[str, Any]]] = []
    target_tokens = set(target.split())

    for entry in entry_list:
        title = str(entry.get("dc:title") or "")
        candidate = normalize_title_for_match(title)
        if not candidate:
            continue
        if candidate == target:
            return entry

        candidate_tokens = set(candidate.split())
        if not candidate_tokens or not target_tokens:
            continue
        overlap = len(target_tokens & candidate_tokens)
        union = len(target_tokens | candidate_tokens)
        score = overlap / union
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


def _publication_year(cover_date: Optional[str]) -> Optional[int]:
    if not cover_date or len(cover_date) < 4:
        return None
    try:
        return int(cover_date[:4])
    except ValueError:
        return None


def _article_key(entry: Dict[str, Any]) -> str:
    for field in ("pii", "prism:doi", "eid", "dc:identifier"):
        value = entry.get(field)
        if value:
            return str(value)
    raise ValueError("Cannot inventory article without PII, DOI, EID, or identifier.")


def normalize_scopus_entry(
    journal_key: str,
    entry: Dict[str, Any],
    publisher_key: str = "elsevier",
) -> Tuple[str, Dict[str, Any]]:
    cover_date = entry.get("prism:coverDate")
    article = {
        "article_key": _article_key(entry),
        "publisher_key": publisher_key,
        "journal_key": journal_key,
        "source": "scopus_search",
        "title": entry.get("dc:title"),
        "creator": entry.get("dc:creator"),
        "publication_name": entry.get("prism:publicationName"),
        "issn": entry.get("prism:issn"),
        "volume": entry.get("prism:volume"),
        "issue": entry.get("prism:issueIdentifier"),
        "page_range": entry.get("prism:pageRange"),
        "cover_date": cover_date,
        "cover_display_date": entry.get("prism:coverDisplayDate"),
        "publication_year": _publication_year(cover_date),
        "doi": entry.get("prism:doi"),
        "pii": entry.get("pii"),
        "scopus_id": _scopus_id(entry),
        "scopus_eid": entry.get("eid"),
        "source_id": entry.get("source-id"),
        "article_api_url": _link_href(entry, "full-text"),
        "abstract_api_url": _link_href(entry, "self"),
        "scopus_url": _link_href(entry, "scopus"),
        "openaccess": entry.get("openaccess"),
        "openaccess_flag": 1 if entry.get("openaccessFlag") else 0,
        "subtype": entry.get("subtype"),
        "subtype_description": entry.get("subtypeDescription"),
        "citedby_count": int(entry.get("citedby-count") or 0),
        "raw_json": json.dumps(entry, sort_keys=True),
    }
    return article["article_key"], article


def upsert_article(conn: sqlite3.Connection, article: Dict[str, Any]) -> None:
    now = utc_now()
    params = dict(article)
    params.setdefault("publisher_key", "elsevier")
    params["first_seen_at"] = now
    params["last_seen_at"] = now
    conn.execute(
        """
        INSERT INTO articles (
            article_key, publisher_key, journal_key, source, title, creator,
            publication_name, issn, volume, issue, page_range, cover_date,
            cover_display_date, publication_year, doi, pii, scopus_id,
            scopus_eid, source_id, article_api_url, abstract_api_url,
            scopus_url, openaccess, openaccess_flag, subtype,
            subtype_description, citedby_count, raw_json, first_seen_at,
            last_seen_at
        )
        VALUES (
            :article_key, :publisher_key, :journal_key, :source, :title,
            :creator, :publication_name, :issn, :volume, :issue,
            :page_range, :cover_date, :cover_display_date, :publication_year,
            :doi, :pii, :scopus_id, :scopus_eid, :source_id,
            :article_api_url, :abstract_api_url, :scopus_url, :openaccess,
            :openaccess_flag, :subtype, :subtype_description, :citedby_count,
            :raw_json, :first_seen_at, :last_seen_at
        )
        ON CONFLICT(article_key) DO UPDATE SET
            publisher_key = excluded.publisher_key,
            journal_key = excluded.journal_key,
            source = excluded.source,
            title = excluded.title,
            creator = excluded.creator,
            publication_name = excluded.publication_name,
            issn = excluded.issn,
            volume = excluded.volume,
            issue = excluded.issue,
            page_range = excluded.page_range,
            cover_date = excluded.cover_date,
            cover_display_date = excluded.cover_display_date,
            publication_year = excluded.publication_year,
            doi = excluded.doi,
            pii = excluded.pii,
            scopus_id = excluded.scopus_id,
            scopus_eid = excluded.scopus_eid,
            source_id = excluded.source_id,
            article_api_url = excluded.article_api_url,
            abstract_api_url = excluded.abstract_api_url,
            scopus_url = excluded.scopus_url,
            openaccess = excluded.openaccess,
            openaccess_flag = excluded.openaccess_flag,
            subtype = excluded.subtype,
            subtype_description = excluded.subtype_description,
            citedby_count = excluded.citedby_count,
            raw_json = excluded.raw_json,
            inventory_status = 'inventoried',
            last_seen_at = excluded.last_seen_at
        """,
        params,
    )


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _first_text(root: ET.Element, local_name: str) -> str:
    for elem in root.iter():
        if _local_name(elem.tag) == local_name and elem.text:
            return " ".join(elem.text.split())
    return ""


def _exists(root: ET.Element, *local_names: str) -> bool:
    names = set(local_names)
    for elem in root.iter():
        if _local_name(elem.tag) in names:
            return True
    return False


def _articleinfo(root: ET.Element) -> str:
    for elem in root.iter():
        if _local_name(elem.tag) == "articleinfo" and elem.text:
            return elem.text
    return ""


def _strip_pii(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", value)


def classify_article_xml(xml_path: Path) -> Dict[str, Any]:
    """Classify Elsevier article XML as structured full text, raw text, or metadata."""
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

    pii = _first_text(root, "pii-unformatted") or _strip_pii(_first_text(root, "pii"))
    doi = _first_text(root, "doi")
    eid = _first_text(root, "eid")
    cover_date = _first_text(root, "coverDate") or _first_text(root, "cover-date-start")

    return {
        "xml_kind": xml_kind,
        "xml_has_body": 1 if has_body else 0,
        "xml_has_tables": 1 if has_tables else 0,
        "xml_has_figures": 1 if has_figures else 0,
        "xml_has_equations": 1 if has_equations else 0,
        "article_key": pii or doi or eid,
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


def _journal_key_for_publication(
    conn: sqlite3.Connection,
    publication_name: str,
    publisher_key: str,
) -> Optional[str]:
    if not publication_name:
        return None
    row = conn.execute(
        """
        SELECT key FROM journals
        WHERE lower(title) = lower(?) AND publisher_key = ?
        """,
        (publication_name, publisher_key),
    ).fetchone()
    if row:
        return str(row["key"])
    row = conn.execute(
        """
        SELECT key FROM journals
        WHERE lower(title) = lower(?)
        """,
        (publication_name,),
    ).fetchone()
    return str(row["key"]) if row else None


def register_article_xml(
    conn: sqlite3.Connection,
    xml_path: Path,
    pdf_path: Optional[Path] = None,
    publisher_key: str = "elsevier",
    journal_key: Optional[str] = None,
    source: str = "local_elsevier_xml",
) -> Dict[str, Any]:
    metadata = classify_article_xml(xml_path)
    publication_name = metadata["publication_name"]
    resolved_journal_key = journal_key or _journal_key_for_publication(
        conn, publication_name, publisher_key
    )
    if not resolved_journal_key:
        resolved_journal_key = slugify(publication_name or "unknown-journal")
        upsert_journals(
            conn,
            [
                Journal(
                    key=resolved_journal_key,
                    title=publication_name or "Unknown Journal",
                    print_issn=metadata["issn"],
                    online_issn="",
                    alternate_issns=(),
                    start_year=None,
                    publisher_key=publisher_key,
                )
            ],
        )

    article_key = metadata["article_key"]
    if not article_key:
        raise ValueError("Could not determine article key from XML: %s" % xml_path)

    article = {
        "article_key": article_key,
        "publisher_key": publisher_key,
        "journal_key": resolved_journal_key,
        "source": source,
        "title": metadata["title"],
        "creator": metadata["creator"],
        "publication_name": publication_name,
        "issn": metadata["issn"],
        "volume": metadata["volume"],
        "issue": metadata["issue"],
        "page_range": metadata["page_range"],
        "cover_date": metadata["cover_date"],
        "cover_display_date": metadata["cover_display_date"],
        "publication_year": _publication_year(metadata["cover_date"]),
        "doi": metadata["doi"],
        "pii": metadata["pii"],
        "scopus_id": metadata["scopus_id"],
        "scopus_eid": metadata["scopus_eid"],
        "source_id": "",
        "article_api_url": metadata["article_api_url"],
        "abstract_api_url": "",
        "scopus_url": "",
        "openaccess": "",
        "openaccess_flag": 0,
        "subtype": "",
        "subtype_description": "",
        "citedby_count": 0,
        "raw_json": json.dumps(metadata, sort_keys=True),
    }
    upsert_article(conn, article)

    pdf_required = 1 if metadata["xml_kind"] == "raw" else 0
    pdf_downloaded = bool(pdf_path and pdf_path.exists())
    if pdf_downloaded:
        pdf_status = "downloaded"
    elif pdf_required:
        pdf_status = "pending"
    else:
        pdf_status = "not_required"

    if metadata["xml_kind"] == "raw" and pdf_status != "downloaded":
        download_status = "needs_pdf"
    elif metadata["xml_kind"] == "raw":
        download_status = "raw_xml_pdf_ready"
    elif metadata["xml_kind"] == "structured":
        download_status = "structured_xml_ready"
    else:
        download_status = "xml_registered"

    now = utc_now()
    conn.execute(
        """
        UPDATE articles
        SET
            xml_status = 'downloaded',
            xml_kind = ?,
            xml_view = COALESCE(xml_view, ''),
            xml_source = ?,
            xml_path = ?,
            xml_checked_at = ?,
            xml_has_body = ?,
            xml_has_tables = ?,
            xml_has_figures = ?,
            xml_has_equations = ?,
            pdf_required = ?,
            pdf_status = ?,
            pdf_source = CASE WHEN ? != '' THEN ? ELSE pdf_source END,
            pdf_path = CASE WHEN ? != '' THEN ? ELSE pdf_path END,
            pdf_checked_at = CASE WHEN ? != '' THEN ? ELSE pdf_checked_at END,
            download_status = ?,
            last_error = NULL
        WHERE article_key = ?
        """,
        (
            metadata["xml_kind"],
            source,
            str(xml_path),
            now,
            metadata["xml_has_body"],
            metadata["xml_has_tables"],
            metadata["xml_has_figures"],
            metadata["xml_has_equations"],
            pdf_required,
            pdf_status,
            str(pdf_path or ""),
            source,
            str(pdf_path or ""),
            str(pdf_path or ""),
            str(pdf_path or ""),
            now,
            download_status,
            article_key,
        ),
    )
    upsert_article_asset(
        conn,
        article_key=article_key,
        publisher_key=publisher_key,
        asset_type="xml",
        asset_kind=metadata["xml_kind"],
        local_path=xml_path,
        source=source,
        content_type="text/xml",
        status="downloaded",
    )
    if pdf_path:
        upsert_article_asset(
            conn,
            article_key=article_key,
            publisher_key=publisher_key,
            asset_type="pdf",
            asset_kind="source_pdf",
            local_path=pdf_path,
            source=source,
            content_type="application/pdf",
            status="downloaded" if pdf_path.exists() else "pending",
        )

    metadata.update(
        {
            "journal_key": resolved_journal_key,
            "publisher_key": publisher_key,
            "pdf_required": pdf_required,
            "pdf_status": pdf_status,
            "download_status": download_status,
        }
    )
    return metadata


def upsert_article_asset(
    conn: sqlite3.Connection,
    article_key: str,
    publisher_key: str,
    asset_type: str,
    asset_kind: str,
    local_path: Path,
    source: str,
    content_type: str,
    status: str,
    source_url: str = "",
    sha256: str = "",
    last_error: str = "",
) -> None:
    now = utc_now()
    byte_size = local_path.stat().st_size if local_path.exists() else None
    conn.execute(
        """
        INSERT INTO article_assets (
            article_key, publisher_key, asset_type, asset_kind, source,
            source_url, local_path, content_type, byte_size, sha256,
            status, last_error, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(article_key, asset_type, local_path) DO UPDATE SET
            publisher_key = excluded.publisher_key,
            asset_kind = excluded.asset_kind,
            source = excluded.source,
            source_url = excluded.source_url,
            content_type = excluded.content_type,
            byte_size = excluded.byte_size,
            sha256 = excluded.sha256,
            status = excluded.status,
            last_error = excluded.last_error,
            updated_at = excluded.updated_at
        """,
        (
            article_key,
            publisher_key,
            asset_type,
            asset_kind,
            source,
            source_url,
            str(local_path),
            content_type,
            byte_size,
            sha256,
            status,
            last_error,
            now,
            now,
        ),
    )


def log_request(
    conn: sqlite3.Connection,
    source: str,
    query: str,
    status: str,
    journal_key: Optional[str] = None,
    year: Optional[int] = None,
    start_index: Optional[int] = None,
    page_size: Optional[int] = None,
    total_results: Optional[int] = None,
    retrieved: Optional[int] = None,
    status_message: Optional[str] = None,
    quota_headers: Optional[Dict[str, Any]] = None,
) -> None:
    headers = quota_headers or {}
    conn.execute(
        """
        INSERT INTO request_log (
            source, journal_key, query, year, start_index, page_size,
            total_results, retrieved, status, status_message, quota_limit,
            quota_remaining, quota_reset, els_status, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source,
            journal_key,
            query,
            year,
            start_index,
            page_size,
            total_results,
            retrieved,
            status,
            status_message,
            headers.get("X-RateLimit-Limit"),
            headers.get("X-RateLimit-Remaining"),
            headers.get("X-RateLimit-Reset"),
            headers.get("X-ELS-Status"),
            utc_now(),
        ),
    )


def upsert_inventory_shard(
    conn: sqlite3.Connection,
    source: str,
    journal_key: str,
    year: int,
    query: str,
    page_size: int,
    total_results: int,
    seen: int,
    unique_articles: int,
    complete: bool,
    status: str,
    last_error: Optional[str] = None,
) -> None:
    now = utc_now()
    conn.execute(
        """
        INSERT INTO inventory_shards (
            source, journal_key, year, query, page_size, total_results,
            seen, unique_articles, complete, status, last_error,
            first_started_at, last_completed_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source, journal_key, year) DO UPDATE SET
            query = excluded.query,
            page_size = excluded.page_size,
            total_results = excluded.total_results,
            seen = excluded.seen,
            unique_articles = excluded.unique_articles,
            complete = excluded.complete,
            status = excluded.status,
            last_error = excluded.last_error,
            last_completed_at = excluded.last_completed_at,
            updated_at = excluded.updated_at
        """,
        (
            source,
            journal_key,
            year,
            query,
            page_size,
            total_results,
            seen,
            unique_articles,
            1 if complete else 0,
            status,
            last_error,
            now,
            now if status in {"complete", "partial", "empty", "error"} else None,
            now,
        ),
    )


def inventory_summary(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            j.key AS journal_key,
            j.title AS title,
            a.publication_year AS year,
            COUNT(*) AS articles,
            SUM(CASE WHEN a.pii IS NOT NULL AND a.pii != '' THEN 1 ELSE 0 END) AS with_pii,
            SUM(CASE WHEN a.doi IS NOT NULL AND a.doi != '' THEN 1 ELSE 0 END) AS with_doi,
            SUM(CASE WHEN a.article_api_url IS NOT NULL AND a.article_api_url != '' THEN 1 ELSE 0 END) AS with_article_url,
            s.total_results AS source_total,
            s.seen AS source_seen,
            s.complete AS shard_complete,
            s.status AS shard_status
        FROM articles a
        JOIN journals j ON j.key = a.journal_key
        LEFT JOIN inventory_shards s
            ON s.source = 'scopus_search'
            AND s.journal_key = a.journal_key
            AND s.year = a.publication_year
        GROUP BY j.key, j.title, a.publication_year
        ORDER BY j.key, a.publication_year
        """
    ).fetchall()


def article_count_for_journal_year(
    conn: sqlite3.Connection,
    journal_key: str,
    year: int,
) -> int:
    row = conn.execute(
        """
        SELECT COUNT(*) AS articles
        FROM articles
        WHERE journal_key = ? AND publication_year = ?
        """,
        (journal_key, year),
    ).fetchone()
    return int(row["articles"])


def article_count_for_journal(conn: sqlite3.Connection, journal_key: str) -> int:
    row = conn.execute(
        """
        SELECT COUNT(*) AS articles
        FROM articles
        WHERE journal_key = ?
        """,
        (journal_key,),
    ).fetchone()
    return int(row["articles"])


def journal_counts(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            j.publisher_key AS publisher_key,
            j.key AS journal_key,
            j.title AS title,
            j.priority AS priority,
            j.mission_tags AS mission_tags,
            COUNT(a.article_key) AS articles,
            MIN(a.publication_year) AS first_year,
            MAX(a.publication_year) AS last_year
        FROM journals j
        LEFT JOIN articles a ON a.journal_key = j.key
        GROUP BY j.publisher_key, j.key, j.title, j.priority, j.mission_tags
        ORDER BY j.publisher_key, j.priority, j.title
        """
    ).fetchall()


def publisher_catalog_summary(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        """
        WITH journal_rollup AS (
            SELECT
                publisher_key,
                COUNT(*) AS journals,
                SUM(CASE WHEN priority = 'P0' THEN 1 ELSE 0 END) AS p0,
                SUM(CASE WHEN priority = 'P1' THEN 1 ELSE 0 END) AS p1,
                SUM(CASE WHEN priority = 'P2' THEN 1 ELSE 0 END) AS p2,
                SUM(CASE WHEN priority = 'P3' THEN 1 ELSE 0 END) AS p3,
            SUM(
                CASE
                    WHEN COALESCE(print_issn, '') != ''
                      OR COALESCE(online_issn, '') != ''
                      OR alternate_issns != '[]'
                      OR COALESCE(scopus_source_id, '') != ''
                    THEN 1 ELSE 0
                END
            ) AS harvestable_with_issn
            FROM journals
            GROUP BY publisher_key
        ),
        article_rollup AS (
            SELECT publisher_key, COUNT(*) AS articles
            FROM articles
            GROUP BY publisher_key
        )
        SELECT
            p.key AS publisher_key,
            p.name AS publisher_name,
            p.platform AS platform,
            COALESCE(jr.journals, 0) AS journals,
            COALESCE(jr.p0, 0) AS p0,
            COALESCE(jr.p1, 0) AS p1,
            COALESCE(jr.p2, 0) AS p2,
            COALESCE(jr.p3, 0) AS p3,
            COALESCE(jr.harvestable_with_issn, 0) AS harvestable_with_issn,
            COALESCE(ar.articles, 0) AS articles
        FROM publishers p
        LEFT JOIN journal_rollup jr ON jr.publisher_key = p.key
        LEFT JOIN article_rollup ar ON ar.publisher_key = p.key
        ORDER BY p.key
        """
    ).fetchall()


def download_status_summary(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            p.key AS publisher_key,
            COALESCE(a.xml_kind, 'unknown') AS xml_kind,
            COALESCE(a.xml_status, 'unknown') AS xml_status,
            COALESCE(a.pdf_status, 'unknown') AS pdf_status,
            COALESCE(a.pdf_required, 0) AS pdf_required,
            COUNT(*) AS articles
        FROM articles a
        LEFT JOIN publishers p ON p.key = a.publisher_key
        GROUP BY
            p.key,
            COALESCE(a.xml_kind, 'unknown'),
            COALESCE(a.xml_status, 'unknown'),
            COALESCE(a.pdf_status, 'unknown'),
            COALESCE(a.pdf_required, 0)
        ORDER BY p.key, xml_kind, pdf_status
        """
    ).fetchall()
