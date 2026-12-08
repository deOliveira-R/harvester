"""Harvester's side of contract C1, the Payload API (c1-v1.0-draft, grimoire-contracts).

    build    batch fetched works that have no stored delivery into payloads of at most
             1,000 records; validate each manifest (grimoire_contracts) and keep its
             exact JSON in `deliveries`, one row per record in `delivery_records`
    send     POST each built manifest; 202 (new) and 200 (already sent, identical) both
             mean Grimoire has it
    poll     GET the status of every sent, non-terminal payload; record each record's
             outcome once the payload is terminal
    release  for every record with a non-rejected outcome, drop Harvester's pool refs
             on its files (D4, D52). Grimoire holds its own refs before it reports such
             an outcome (C1), so a file never has zero refs. Rejected records keep them.

The manifest is immutable: a re-send sends the stored text, never a rebuilt manifest. A
work whose record was rejected is picked up again by the next build, in a new payload.
A licence never gates anything (D56). Publisher-specific mapping lives in each
adapter's manifest_record module.
"""

import json
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import requests
from grimoire_contracts import payload as contract

from harvester.core import db

BuildRecord = Callable[[str, Any, List[Any]], Dict[str, Any]]
API_PATH = "/api/ingest/v1"
DONE_OUTCOMES = ("created", "merged", "new_version", "duplicate", "attached")


class C1Error(RuntimeError):
    """Grimoire answered a send with an error envelope (or not at all)."""


def _now() -> str:
    return db.utc_now()


def works_to_deliver(conn: db.Connection, publisher_key: str, limit: int = 0) -> List[Any]:
    """Fetched works not in any delivery that is pending or done.

    A work is skipped while a delivery that carries it is not yet terminal, and once a
    record for it has a non-rejected outcome. Rejected-only works are offered again.
    """
    sql = """
        SELECT w.* FROM works w
        WHERE w.publisher_key = ? AND w.download_status = 'complete'
        AND NOT EXISTS (
            SELECT 1 FROM delivery_records r JOIN deliveries d ON d.payload_id = r.payload_id
            WHERE r.publisher_key = w.publisher_key AND r.work_key = w.work_key
            AND (r.outcome IS NULL OR r.outcome <> 'rejected')
        )
        ORDER BY w.journal_key, w.publication_year, w.work_key
    """
    if limit:
        sql += " LIMIT %d" % int(limit)
    return conn.execute(sql, (publisher_key,)).fetchall()


def _objects(conn: db.Connection, publisher_key: str, work_key: str) -> List[Any]:
    return conn.execute(
        "SELECT role, sha256, size_bytes, media_type FROM objects "
        "WHERE publisher_key = ? AND work_key = ? AND status = 'downloaded' ORDER BY role",
        (publisher_key, work_key),
    ).fetchall()


def build_payloads(
    conn: db.Connection,
    publisher_key: str,
    source: Dict[str, Any],
    build_record: BuildRecord,
    limit: int = 0,
    batch_size: int = contract.MAX_RECORDS,
    payload_prefix: Optional[str] = None,
) -> List[str]:
    """Build and store payloads for works not yet delivered. Returns their payload IDs."""
    if not 1 <= batch_size <= contract.MAX_RECORDS:
        raise ValueError("batch_size must be 1..%d" % contract.MAX_RECORDS)
    works = works_to_deliver(conn, publisher_key, limit)
    prefix = payload_prefix or "%s-%s" % (publisher_key, datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    ids = []
    for start in range(0, len(works), batch_size):
        batch = works[start:start + batch_size]
        payload_id = "%s-%04d" % (prefix, start // batch_size + 1)
        records = [build_record("r%d" % (i + 1), w, _objects(conn, publisher_key, w["work_key"]))
                   for i, w in enumerate(batch)]
        manifest = {"manifest_version": 1, "payload_id": payload_id, "created_at": _now(),
                    "source": source, "records": records}
        text = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        contract.validate_manifest(manifest, raw_bytes=len(text.encode()))
        now = _now()
        conn.execute(
            "INSERT INTO deliveries (payload_id, publisher_key, manifest_json, record_count, status, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, 'built', ?, ?)",
            (payload_id, publisher_key, text, len(records), now, now),
        )
        for record, work in zip(records, batch):
            conn.execute(
                "INSERT INTO delivery_records (payload_id, record_id, publisher_key, work_key, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (payload_id, record["record_id"], publisher_key, work["work_key"], now),
            )
        conn.commit()
        ids.append(payload_id)
    return ids


class Client:
    """A small HTTP client for one Grimoire's Payload API."""

    def __init__(self, base_url: str, token: str = "", timeout: float = 60.0,
                 session: Optional[requests.Session] = None) -> None:
        self.base = base_url.rstrip("/")
        if not self.base.endswith(API_PATH):
            self.base += API_PATH
        self.session = session or requests.Session()
        if token:
            self.session.headers["Authorization"] = "Bearer %s" % token
        self.timeout = timeout

    def announce(self, manifest_json: str) -> requests.Response:
        return self.session.post(self.base + "/payloads", data=manifest_json.encode(),
                                 headers={"Content-Type": "application/json"}, timeout=self.timeout)

    def status(self, payload_id: str) -> requests.Response:
        return self.session.get(self.base + "/payloads/" + payload_id, timeout=self.timeout)


def _error_of(response: requests.Response) -> str:
    try:
        error = response.json()["error"]
        return "%s: %s" % (error["code"], error.get("message", ""))
    except (ValueError, KeyError, TypeError):
        return "HTTP %d: %s" % (response.status_code, response.text[:200])


def send(conn: db.Connection, client: Client, publisher_key: str) -> Dict[str, int]:
    """Announce every built payload. 202 and 200 move it to 'sent'; errors are recorded."""
    counts: Dict[str, int] = {}
    rows = conn.execute(
        "SELECT payload_id, manifest_json FROM deliveries WHERE publisher_key = ? AND status = 'built' "
        "ORDER BY payload_id", (publisher_key,),
    ).fetchall()
    for row in rows:
        try:
            response = client.announce(row["manifest_json"])
        except requests.RequestException as exc:
            conn.execute("UPDATE deliveries SET last_error = ?, updated_at = ? WHERE payload_id = ?",
                         (str(exc)[:500], _now(), row["payload_id"]))
            conn.commit()
            counts["unreachable"] = counts.get("unreachable", 0) + 1
            continue
        if response.status_code in (200, 202):
            status, key = "sent", "sent" if response.status_code == 202 else "already_sent"
            error = None
        else:
            # 409 (same ID, different manifest), 413, 422: this manifest will never be
            # accepted as is. It stays on record; its works are offered to a new build
            # once the delivery is marked failed.
            status, key, error = "failed", "failed_%d" % response.status_code, _error_of(response)
        conn.execute(
            "UPDATE deliveries SET status = ?, http_status = ?, last_error = ?, sent_at = COALESCE(sent_at, ?), "
            "updated_at = ? WHERE payload_id = ?",
            (status, response.status_code, error, _now(), _now(), row["payload_id"]),
        )
        if status == "failed":
            conn.execute("UPDATE delivery_records SET outcome = 'rejected', error_code = ?, updated_at = ? "
                         "WHERE payload_id = ?", (error.split(":")[0], _now(), row["payload_id"]))
        conn.commit()
        counts[key] = counts.get(key, 0) + 1
    return counts


def poll(conn: db.Connection, client: Client, publisher_key: str) -> Dict[str, int]:
    """Fetch the status of every sent payload; record outcomes once it is terminal."""
    counts: Dict[str, int] = {}
    rows = conn.execute(
        "SELECT payload_id FROM deliveries WHERE publisher_key = ? AND status IN ('sent', 'received', 'fetching') "
        "ORDER BY payload_id", (publisher_key,),
    ).fetchall()
    for row in rows:
        try:
            response = client.status(row["payload_id"])
        except requests.RequestException:
            counts["unreachable"] = counts.get("unreachable", 0) + 1
            continue
        if response.status_code != 200:
            counts["error_%d" % response.status_code] = counts.get("error_%d" % response.status_code, 0) + 1
            continue
        body = response.json()
        status = body["status"]
        now = _now()
        if status in contract.TERMINAL_STATUSES:
            for result in body.get("records", []):
                error = result.get("error") or {}
                conn.execute(
                    "UPDATE delivery_records SET outcome = ?, item_id = ?, error_code = ?, error_message = ?, "
                    "updated_at = ? WHERE payload_id = ? AND record_id = ?",
                    (result["outcome"], result.get("item_id"), error.get("code"), error.get("message"),
                     now, row["payload_id"], result["record_id"]),
                )
        conn.execute(
            "UPDATE deliveries SET status = ?, finished_at = ?, updated_at = ? WHERE payload_id = ?",
            (status, body.get("finished_at") if status in contract.TERMINAL_STATUSES else None, now,
             row["payload_id"]),
        )
        conn.commit()
        counts[status] = counts.get(status, 0) + 1
    return counts


def release_refs(conn: db.Connection, publisher_key: str) -> Dict[str, int]:
    """Drop Harvester's pool refs for records Grimoire has stored (D4, D52).

    Only terminal payloads, only non-rejected records. The objects rows stay: they
    are the inventory's record of what was fetched. Idempotent.
    """
    rows = conn.execute(
        """
        SELECT d.payload_id, r.work_key FROM deliveries d
        JOIN delivery_records r ON r.payload_id = d.payload_id
        WHERE d.publisher_key = ? AND d.refs_released_at IS NULL
        AND d.status IN ('stored', 'partially_stored', 'rejected')
        AND r.outcome IN ('created', 'merged', 'new_version', 'duplicate', 'attached')
        """,
        (publisher_key,),
    ).fetchall()
    dropped = 0
    for row in rows:
        for obj in conn.execute("SELECT role, sha256 FROM objects WHERE publisher_key = ? AND work_key = ?",
                                (publisher_key, row["work_key"])).fetchall():
            dropped += conn.execute(
                "DELETE FROM pool.refs WHERE sha256 = ? AND owner = current_user AND ref_id = ?",
                (obj["sha256"], db.object_ref_id(publisher_key, row["work_key"], obj["role"])),
            ).rowcount
    payloads = conn.execute(
        "UPDATE deliveries SET refs_released_at = ?, updated_at = ? WHERE publisher_key = ? "
        "AND refs_released_at IS NULL AND status IN ('stored', 'partially_stored', 'rejected')",
        (_now(), _now(), publisher_key),
    ).rowcount
    conn.commit()
    return {"payloads": payloads, "refs_dropped": dropped}


def summary(conn: db.Connection) -> List[Any]:
    return conn.execute(
        """
        SELECT d.publisher_key, d.status, COUNT(DISTINCT d.payload_id) AS payloads,
            COUNT(r.record_id) AS records,
            SUM(CASE WHEN r.outcome IN ('created', 'merged', 'new_version', 'duplicate', 'attached')
                THEN 1 ELSE 0 END) AS stored,
            SUM(CASE WHEN r.outcome = 'rejected' THEN 1 ELSE 0 END) AS rejected
        FROM deliveries d LEFT JOIN delivery_records r ON r.payload_id = d.payload_id
        GROUP BY d.publisher_key, d.status ORDER BY d.publisher_key, d.status
        """
    ).fetchall()
