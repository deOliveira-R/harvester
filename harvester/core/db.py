"""Harvester's database: catalog, works, staged objects, request log, inventory shards.

Tables follow R1 (Grimoire v2 plan) and map from the prototype like this:

    publishers, journals    same tables; publisher-only fields -> journals.publisher_data
    works                   articles; publisher-only fields -> works.publisher_data
    objects                 article_assets
    requests                request_log
    inventory_shards        same, keyed by publisher too

Every row carries publisher_key. The DDL keeps to the subset SQLite and Postgres
share; the few differences (identity columns) are in _DIALECT. H0 runs on SQLite;
the switch to Postgres (D34) is its own change. `deliveries` arrives with the C1
client (H1).
"""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

DEFAULT_JOURNALS_PATH = Path("config/journals.json")

_DIALECT = {"sqlite": {"identity": "INTEGER PRIMARY KEY"}}

SCHEMA = """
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
    publisher_key TEXT NOT NULL REFERENCES publishers(key),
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
    publisher_data TEXT NOT NULL DEFAULT '{{}}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS works (
    publisher_key TEXT NOT NULL REFERENCES publishers(key),
    work_key TEXT NOT NULL,
    journal_key TEXT NOT NULL REFERENCES journals(key),
    source TEXT NOT NULL,
    doi TEXT,
    publisher_id TEXT,
    title TEXT,
    creator TEXT,
    publication_name TEXT,
    issn TEXT,
    volume TEXT,
    issue TEXT,
    page_range TEXT,
    cover_date TEXT,
    publication_year INTEGER,
    work_type TEXT,
    publisher_data TEXT NOT NULL DEFAULT '{{}}',
    inventory_status TEXT NOT NULL DEFAULT 'inventoried',
    download_status TEXT NOT NULL DEFAULT 'pending',
    entitlement_status TEXT NOT NULL DEFAULT 'unknown',
    xml_status TEXT NOT NULL DEFAULT 'not_requested',
    xml_kind TEXT NOT NULL DEFAULT 'unknown',
    xml_view TEXT,
    xml_checked_at TEXT,
    xml_has_body INTEGER,
    xml_has_tables INTEGER,
    xml_has_figures INTEGER,
    xml_has_equations INTEGER,
    pdf_required INTEGER NOT NULL DEFAULT 0,
    pdf_status TEXT NOT NULL DEFAULT 'not_requested',
    pdf_checked_at TEXT,
    last_error TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (publisher_key, work_key)
);

CREATE INDEX IF NOT EXISTS idx_works_doi ON works(doi) WHERE doi IS NOT NULL AND doi != '';
CREATE INDEX IF NOT EXISTS idx_works_publisher_id
    ON works(publisher_key, publisher_id) WHERE publisher_id IS NOT NULL AND publisher_id != '';
CREATE INDEX IF NOT EXISTS idx_works_journal_year ON works(journal_key, publication_year);
CREATE INDEX IF NOT EXISTS idx_works_download_status ON works(download_status);
CREATE INDEX IF NOT EXISTS idx_works_xml_kind ON works(xml_kind);
CREATE INDEX IF NOT EXISTS idx_works_pdf_required ON works(pdf_required, pdf_status);

CREATE TABLE IF NOT EXISTS objects (
    id {identity},
    publisher_key TEXT NOT NULL,
    work_key TEXT NOT NULL,
    role TEXT NOT NULL,
    xml_kind TEXT,
    source TEXT,
    source_url TEXT,
    local_path TEXT NOT NULL DEFAULT '',
    media_type TEXT,
    size_bytes INTEGER,
    sha256 TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (publisher_key, work_key, role, local_path),
    FOREIGN KEY (publisher_key, work_key) REFERENCES works(publisher_key, work_key)
);

CREATE INDEX IF NOT EXISTS idx_objects_work ON objects(publisher_key, work_key);
CREATE INDEX IF NOT EXISTS idx_objects_role ON objects(role, status);
CREATE INDEX IF NOT EXISTS idx_objects_sha256 ON objects(sha256);

CREATE TABLE IF NOT EXISTS requests (
    id {identity},
    publisher_key TEXT NOT NULL,
    endpoint TEXT NOT NULL,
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
    quota_status TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inventory_shards (
    publisher_key TEXT NOT NULL,
    source TEXT NOT NULL,
    journal_key TEXT NOT NULL REFERENCES journals(key),
    year INTEGER NOT NULL,
    query TEXT NOT NULL,
    page_size INTEGER,
    total_results INTEGER,
    seen INTEGER NOT NULL DEFAULT 0,
    unique_works INTEGER NOT NULL DEFAULT 0,
    complete INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    last_error TEXT,
    first_started_at TEXT NOT NULL,
    last_completed_at TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (publisher_key, source, journal_key, year)
);
"""

# Columns of `journals` that are not publisher-specific. Anything else in a
# journals.json entry goes to publisher_data.
_JOURNAL_FIELDS = {
    "key", "publisher_key", "title", "print_issn", "online_issn", "alternate_issns",
    "start_year", "notes", "priority", "mission_tags", "catalog_section", "rag_use",
    "catalog_source",
}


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
    print_issn: str = ""
    online_issn: str = ""
    alternate_issns: Tuple[str, ...] = ()
    start_year: Optional[int] = None
    notes: str = ""
    publisher_key: str = "elsevier"
    priority: str = ""
    mission_tags: Tuple[str, ...] = ()
    catalog_section: str = ""
    rag_use: str = ""
    catalog_source: str = ""
    publisher_data: Dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    @property
    def all_issns(self) -> Tuple[str, ...]:
        values = [self.print_issn, self.online_issn, *self.alternate_issns]
        return tuple(dict.fromkeys(value for value in values if value))


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- connection and schema -------------------------------------------------

@contextmanager
def connect(db_path: Path, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    if read_only:
        conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        if not read_only:
            conn.commit()
    finally:
        conn.close()


def initialize(conn: sqlite3.Connection, dialect: str = "sqlite") -> None:
    conn.executescript(SCHEMA.format(**_DIALECT[dialect]))


# --- catalog ---------------------------------------------------------------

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
            publisher.key, publisher.name, publisher.platform, publisher.catalog_source,
            publisher.catalog_generated_at, publisher.notes, now, now,
        ),
    )


def load_journals(path: Path = DEFAULT_JOURNALS_PATH) -> List[Journal]:
    """Read the journal seed file (config/journals.json)."""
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
            publisher_data={k: v for k, v in item.items() if k not in _JOURNAL_FIELDS},
        )
        for item in raw
    ]


def _merge_data(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """New non-empty values win; "" keeps what was there (the prototype's COALESCE rule);
    None removes the key (e.g. clearing an old error)."""
    merged = dict(old)
    for key, value in new.items():
        if value is None:
            merged.pop(key, None)
        elif value != "":
            merged[key] = value
    return merged


def _json_dict(value: Any) -> Dict[str, Any]:
    try:
        decoded = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _json_list(value: Any) -> Tuple[str, ...]:
    try:
        decoded = json.loads(value or "[]")
    except (TypeError, ValueError):
        return ()
    return tuple(str(item) for item in decoded if item) if isinstance(decoded, list) else ()


def upsert_journals(conn: sqlite3.Connection, journals: Iterable[Journal]) -> None:
    now = utc_now()
    for journal in journals:
        row = conn.execute(
            "SELECT publisher_data FROM journals WHERE key = ?", (journal.key,)
        ).fetchone()
        publisher_data = _merge_data(_json_dict(row["publisher_data"]) if row else {}, journal.publisher_data)
        conn.execute(
            """
            INSERT INTO journals (
                key, publisher_key, title, print_issn, online_issn,
                alternate_issns, start_year, notes, priority, mission_tags,
                catalog_section, rag_use, catalog_source, catalog_seen_at,
                publisher_data, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                publisher_data = excluded.publisher_data,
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
                json.dumps(publisher_data, sort_keys=True),
                now,
                now,
            ),
        )


def _row_to_journal(row: sqlite3.Row) -> Journal:
    return Journal(
        key=row["key"],
        title=row["title"],
        print_issn=row["print_issn"] or "",
        online_issn=row["online_issn"] or "",
        alternate_issns=_json_list(row["alternate_issns"]),
        start_year=row["start_year"],
        notes=row["notes"] or "",
        publisher_key=row["publisher_key"],
        priority=row["priority"] or "",
        mission_tags=_json_list(row["mission_tags"]),
        catalog_section=row["catalog_section"] or "",
        rag_use=row["rag_use"] or "",
        catalog_source=row["catalog_source"] or "",
        publisher_data=_json_dict(row["publisher_data"]),
    )


def load_journals_from_database(
    conn: sqlite3.Connection,
    publisher_key: str,
    priorities: Optional[Iterable[str]] = None,
    journal_key: Optional[str] = None,
) -> List[Journal]:
    clauses = ["publisher_key = ?"]
    params: List[Any] = [publisher_key]
    values = [value for value in (priorities or []) if value]
    if values:
        clauses.append("priority IN (%s)" % ",".join("?" for _ in values))
        params.extend(values)
    if journal_key:
        clauses.append("key = ?")
        params.append(journal_key)

    rows = conn.execute(
        """
        SELECT * FROM journals
        WHERE %s
        ORDER BY
            CASE priority
                WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 WHEN 'P2' THEN 2 WHEN 'P3' THEN 3
                ELSE 9
            END,
            title
        """
        % " AND ".join(clauses),
        params,
    ).fetchall()
    return [_row_to_journal(row) for row in rows]


def update_journal(
    conn: sqlite3.Connection,
    journal_key: str,
    publisher_data: Dict[str, Any],
    print_issn: str = "",
    online_issn: str = "",
    start_year: Optional[int] = None,
) -> None:
    """Record what a publisher lookup learned about a journal.

    ISSNs fill in only when given; start_year fills in only when missing.
    publisher_data merges with what is there (empty values don't overwrite).
    """
    row = conn.execute("SELECT publisher_data FROM journals WHERE key = ?", (journal_key,)).fetchone()
    if row is None:
        raise KeyError(journal_key)
    merged = _merge_data(_json_dict(row["publisher_data"]), publisher_data)
    conn.execute(
        """
        UPDATE journals
        SET
            print_issn = COALESCE(NULLIF(?, ''), print_issn),
            online_issn = COALESCE(NULLIF(?, ''), online_issn),
            start_year = COALESCE(start_year, ?),
            publisher_data = ?,
            updated_at = ?
        WHERE key = ?
        """,
        (print_issn, online_issn, start_year, json.dumps(merged, sort_keys=True), utc_now(), journal_key),
    )


def journal_key_for_publication(
    conn: sqlite3.Connection, publication_name: str, publisher_key: str
) -> Optional[str]:
    if not publication_name:
        return None
    for clause, params in (
        ("lower(title) = lower(?) AND publisher_key = ?", (publication_name, publisher_key)),
        ("lower(title) = lower(?)", (publication_name,)),
    ):
        row = conn.execute("SELECT key FROM journals WHERE %s" % clause, params).fetchone()
        if row:
            return str(row["key"])
    return None


# --- works and objects -----------------------------------------------------

_WORK_FIELDS = (
    "publisher_key", "work_key", "journal_key", "source", "doi", "publisher_id", "title",
    "creator", "publication_name", "issn", "volume", "issue", "page_range", "cover_date",
    "publication_year", "work_type", "publisher_data",
)


def _scalar(value: Any) -> Any:
    """Column values must be scalars; anything structured is stored as JSON text."""
    if value is None or isinstance(value, (str, int, float)):
        return value
    return json.dumps(value, sort_keys=True)


def upsert_work(conn: sqlite3.Connection, work: Dict[str, Any]) -> None:
    """Insert or refresh a work's inventory fields; download/XML status is kept.

    publisher_data merges with what is stored, so a work seen by two sources (e.g.
    Scopus and ScienceDirect) keeps both sources' fields.
    """
    now = utc_now()
    params = {name: _scalar(work.get(name)) for name in _WORK_FIELDS}
    row = conn.execute(
        "SELECT publisher_data FROM works WHERE publisher_key = ? AND work_key = ?",
        (work["publisher_key"], work["work_key"]),
    ).fetchone()
    stored = _json_dict(row["publisher_data"]) if row else {}
    params["publisher_data"] = json.dumps(_merge_data(stored, work.get("publisher_data") or {}), sort_keys=True)
    params["now"] = now
    updates = ",\n            ".join(
        "%s = excluded.%s" % (name, name)
        for name in _WORK_FIELDS
        if name not in ("publisher_key", "work_key")
    )
    conn.execute(
        """
        INSERT INTO works (%s, first_seen_at, last_seen_at)
        VALUES (%s, :now, :now)
        ON CONFLICT(publisher_key, work_key) DO UPDATE SET
            %s,
            inventory_status = 'inventoried',
            last_seen_at = excluded.last_seen_at
        """
        % (", ".join(_WORK_FIELDS), ", ".join(":" + name for name in _WORK_FIELDS), updates),
        params,
    )


def work_exists(conn: sqlite3.Connection, publisher_key: str, work_key: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM works WHERE publisher_key = ? AND work_key = ?",
        (publisher_key, work_key),
    ).fetchone() is not None


def find_work_key(
    conn: sqlite3.Connection,
    publisher_key: str,
    doi: str = "",
    publisher_id: str = "",
) -> Optional[str]:
    """The work_key of an already inventoried work, matched by publisher ID or DOI."""
    for column, value in (("publisher_id", publisher_id), ("lower(doi)", doi.lower())):
        if not value:
            continue
        row = conn.execute(
            "SELECT work_key FROM works WHERE publisher_key = ? AND %s = ?" % column,
            (publisher_key, value),
        ).fetchone()
        if row:
            return str(row["work_key"])
    return None


XML_KINDS = ("structured", "raw", "partial", "metadata_only", "none")


def record_download(
    conn: sqlite3.Connection,
    publisher_key: str,
    work_key: str,
    classification: Optional[Dict[str, Any]],
    pdf_present: bool,
    xml_view: Optional[str] = None,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    """Record what a fetch got for a work: its XML kind and whether the PDF is here.

    classification is the XML classifier's result, or None when the publisher had
    no XML (xml_kind 'none'). The PDF is always wanted: it is the only source when
    the XML is not structured, and the OCR reference when it is. pdf_required marks
    the works whose text depends on the PDF (anything but structured XML).
    """
    xml_kind = classification["xml_kind"] if classification else "none"
    pdf_required = 0 if xml_kind == "structured" else 1
    pdf_status = "downloaded" if pdf_present else "pending"
    if error:
        download_status = "failed"
    elif pdf_present:
        download_status = "complete"
    else:
        download_status = "needs_pdf"

    flags = classification or {}
    now = utc_now()
    conn.execute(
        """
        UPDATE works
        SET
            xml_status = ?,
            xml_kind = ?,
            xml_view = COALESCE(?, xml_view, ''),
            xml_checked_at = ?,
            xml_has_body = ?,
            xml_has_tables = ?,
            xml_has_figures = ?,
            xml_has_equations = ?,
            pdf_required = ?,
            pdf_status = ?,
            pdf_checked_at = ?,
            download_status = ?,
            last_error = ?
        WHERE publisher_key = ? AND work_key = ?
        """,
        (
            "downloaded" if classification else "not_available", xml_kind, xml_view, now,
            flags.get("xml_has_body"), flags.get("xml_has_tables"),
            flags.get("xml_has_figures"), flags.get("xml_has_equations"),
            pdf_required, pdf_status, now, download_status, error,
            publisher_key, work_key,
        ),
    )
    return {"xml_kind": xml_kind, "pdf_required": pdf_required, "pdf_status": pdf_status,
            "download_status": download_status}


def works_to_fetch(
    conn: sqlite3.Connection,
    publisher_key: str,
    journal_key: Optional[str] = None,
    year: Optional[int] = None,
    limit: int = 0,
    retry_failed: bool = False,
    newest_first: bool = False,
    work_types: Optional[Iterable[str]] = None,
) -> List[sqlite3.Row]:
    """Inventoried works whose download is not complete, oldest year first by default."""
    statuses = ["pending", "needs_pdf"] + (["failed"] if retry_failed else [])
    clauses = ["publisher_key = ?", "download_status IN (%s)" % ",".join("?" * len(statuses))]
    params: List[Any] = [publisher_key, *statuses]
    types = [t for t in (work_types or []) if t]
    if types:
        clauses.append("work_type IN (%s)" % ",".join("?" * len(types)))
        params.extend(types)
    if journal_key:
        clauses.append("journal_key = ?")
        params.append(journal_key)
    if year is not None:
        clauses.append("publication_year = ?")
        params.append(year)
    order = "publication_year DESC, work_key" if newest_first else "publication_year, work_key"
    sql = "SELECT * FROM works WHERE %s ORDER BY %s" % (" AND ".join(clauses), order)
    if limit:
        sql += " LIMIT %d" % limit
    return conn.execute(sql, params).fetchall()


def upsert_object(
    conn: sqlite3.Connection,
    publisher_key: str,
    work_key: str,
    role: str,
    local_path: Path,
    source: str,
    media_type: str,
    status: str,
    xml_kind: str = "",
    source_url: str = "",
    sha256: str = "",
    size_bytes: Optional[int] = None,
    last_error: str = "",
) -> None:
    now = utc_now()
    conn.execute(
        """
        INSERT INTO objects (
            publisher_key, work_key, role, xml_kind, source, source_url,
            local_path, media_type, size_bytes, sha256, status, last_error,
            created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(publisher_key, work_key, role, local_path) DO UPDATE SET
            xml_kind = excluded.xml_kind,
            source = excluded.source,
            source_url = excluded.source_url,
            media_type = excluded.media_type,
            size_bytes = excluded.size_bytes,
            sha256 = excluded.sha256,
            status = excluded.status,
            last_error = excluded.last_error,
            updated_at = excluded.updated_at
        """,
        (
            publisher_key, work_key, role, xml_kind, source, source_url, str(local_path),
            media_type, size_bytes, sha256, status, last_error, now, now,
        ),
    )


# --- request log and shards ------------------------------------------------

def log_request(
    conn: sqlite3.Connection,
    publisher_key: str,
    endpoint: str,
    query: str,
    status: str,
    journal_key: Optional[str] = None,
    year: Optional[int] = None,
    start_index: Optional[int] = None,
    page_size: Optional[int] = None,
    total_results: Optional[int] = None,
    retrieved: Optional[int] = None,
    status_message: Optional[str] = None,
    quota: Optional[Dict[str, Optional[str]]] = None,
) -> None:
    quota = quota or {}
    conn.execute(
        """
        INSERT INTO requests (
            publisher_key, endpoint, journal_key, query, year, start_index,
            page_size, total_results, retrieved, status, status_message,
            quota_limit, quota_remaining, quota_reset, quota_status, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            publisher_key, endpoint, journal_key, query, year, start_index, page_size,
            total_results, retrieved, status, status_message,
            quota.get("limit"), quota.get("remaining"), quota.get("reset"), quota.get("status"),
            utc_now(),
        ),
    )


def upsert_inventory_shard(
    conn: sqlite3.Connection,
    publisher_key: str,
    source: str,
    journal_key: str,
    year: int,
    query: str,
    page_size: int,
    total_results: int,
    seen: int,
    unique_works: int,
    complete: bool,
    status: str,
    last_error: Optional[str] = None,
) -> None:
    now = utc_now()
    conn.execute(
        """
        INSERT INTO inventory_shards (
            publisher_key, source, journal_key, year, query, page_size, total_results,
            seen, unique_works, complete, status, last_error,
            first_started_at, last_completed_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(publisher_key, source, journal_key, year) DO UPDATE SET
            query = excluded.query,
            page_size = excluded.page_size,
            total_results = excluded.total_results,
            seen = excluded.seen,
            unique_works = excluded.unique_works,
            complete = excluded.complete,
            status = excluded.status,
            last_error = excluded.last_error,
            last_completed_at = excluded.last_completed_at,
            updated_at = excluded.updated_at
        """,
        (
            publisher_key, source, journal_key, year, query, page_size, total_results,
            seen, unique_works, 1 if complete else 0, status, last_error, now,
            now if status in {"complete", "partial", "empty", "error"} else None, now,
        ),
    )


def shard_complete(conn: sqlite3.Connection, publisher_key: str, source: str, journal_key: str, year: int) -> bool:
    row = conn.execute(
        """
        SELECT complete FROM inventory_shards
        WHERE publisher_key = ? AND source = ? AND journal_key = ? AND year = ?
        """,
        (publisher_key, source, journal_key, year),
    ).fetchone()
    return bool(row and row["complete"])


# --- counts and summaries --------------------------------------------------

def work_count(conn: sqlite3.Connection, journal_key: str, year: Optional[int] = None) -> int:
    if year is None:
        row = conn.execute("SELECT COUNT(*) FROM works WHERE journal_key = ?", (journal_key,)).fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) FROM works WHERE journal_key = ? AND publication_year = ?",
            (journal_key, year),
        ).fetchone()
    return int(row[0])


def counts_by_year(conn: sqlite3.Connection, journal_key: str) -> Dict[int, int]:
    rows = conn.execute(
        """
        SELECT publication_year, COUNT(*) FROM works
        WHERE journal_key = ? AND publication_year IS NOT NULL
        GROUP BY publication_year
        """,
        (journal_key,),
    ).fetchall()
    return {int(year): int(count) for year, count in rows}


def inventory_summary(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            w.publisher_key AS publisher_key,
            j.key AS journal_key,
            w.publication_year AS year,
            COUNT(*) AS works,
            SUM(CASE WHEN COALESCE(w.publisher_id, '') != '' THEN 1 ELSE 0 END) AS with_publisher_id,
            SUM(CASE WHEN COALESCE(w.doi, '') != '' THEN 1 ELSE 0 END) AS with_doi,
            s.total_results AS source_total,
            s.seen AS source_seen,
            s.status AS shard_status
        FROM works w
        JOIN journals j ON j.key = w.journal_key
        LEFT JOIN inventory_shards s
            ON s.publisher_key = w.publisher_key
            AND s.journal_key = w.journal_key
            AND s.year = w.publication_year
        GROUP BY w.publisher_key, j.key, w.publication_year, s.total_results, s.seen, s.status
        ORDER BY w.publisher_key, j.key, w.publication_year
        """
    ).fetchall()


def journal_counts(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            j.publisher_key AS publisher_key,
            j.key AS journal_key,
            j.title AS title,
            j.priority AS priority,
            COUNT(w.work_key) AS works,
            MIN(w.publication_year) AS first_year,
            MAX(w.publication_year) AS last_year
        FROM journals j
        LEFT JOIN works w ON w.journal_key = j.key
        GROUP BY j.publisher_key, j.key, j.title, j.priority
        ORDER BY j.publisher_key, j.priority, j.title
        """
    ).fetchall()


def catalog_summary(conn: sqlite3.Connection) -> List[sqlite3.Row]:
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
                          OR publisher_data != '{}'
                        THEN 1 ELSE 0
                    END
                ) AS harvestable
            FROM journals
            GROUP BY publisher_key
        ),
        work_rollup AS (
            SELECT publisher_key, COUNT(*) AS works FROM works GROUP BY publisher_key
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
            COALESCE(jr.harvestable, 0) AS harvestable,
            COALESCE(wr.works, 0) AS works
        FROM publishers p
        LEFT JOIN journal_rollup jr ON jr.publisher_key = p.key
        LEFT JOIN work_rollup wr ON wr.publisher_key = p.key
        ORDER BY p.key
        """
    ).fetchall()


def download_summary(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            publisher_key, xml_kind, xml_status, pdf_status, pdf_required,
            COUNT(*) AS works
        FROM works
        GROUP BY publisher_key, xml_kind, xml_status, pdf_status, pdf_required
        ORDER BY publisher_key, xml_kind, pdf_status
        """
    ).fetchall()
