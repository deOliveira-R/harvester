"""The C1 client against Grimoire's mock (grimoire_contracts.mock), fully offline.

Synthetic works only (D37). The mock verifies pool:// files in the test's throwaway
pool, and keeps its state in memory; it does not touch Postgres, so Harvester's own
refs are what these tests check.
"""

import json
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
from grimoire_contracts import payload as contract
from grimoire_contracts import pool as contract_pool

from harvester import cli
from harvester.core import c1_client, db, pool
from harvester.publishers.elsevier import article_retrieval as ar
from harvester.publishers.elsevier import manifest_record
from harvester.publishers.elsevier import scopus_inventory as si

from .conftest import REPO, FakeScopus, scopus_entry, write_xml
from .test_xml_and_fetch import RAW, STRUCTURED, FakeElsevier

SOURCE = {"publisher": "Elsevier", "publisher_key": "elsevier", "channel": "tdm-api", "harvester_version": "test"}


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def mock_grimoire(pool_root):
    pool_root.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    proc = subprocess.Popen([sys.executable, "-m", "grimoire_contracts.mock", "payload", "--port", str(port),
                             "--pool-root", str(pool_root)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = "http://127.0.0.1:%d" % port
    for _ in range(100):
        try:
            urllib.request.urlopen(url + "/api/ingest/v1/payloads", timeout=0.2)
            break
        except OSError:
            time.sleep(0.05)
    yield url
    proc.terminate()
    proc.wait(5)


def _fetch(conn, pne, tmp_path, pool_root, n, body=STRUCTURED, pdf=None):
    entry = scopus_entry(n)
    entry["prism:pageRange"] = "%d-%d" % (100 + n, 110 + n)
    si.inventory_year(FakeScopus([entry]), conn, pne, 2003)
    xml = write_xml(tmp_path / ("x%d.xml" % n), body, pii=entry["pii"], doi=entry["prism:doi"]).read_bytes()
    ar.fetch_work(FakeElsevier(xml=xml, pdf=pdf or b"%%PDF-1.4 synthetic %d" % n), conn, pool_root, pii=entry["pii"])
    return entry


def _refs(conn):
    return conn.execute("SELECT COUNT(*) FROM pool.refs WHERE owner = current_user").fetchone()[0]


def test_record_maps_inventory_to_csl_and_pool_files(conn, pne, tmp_path, pool_root):
    entry = _fetch(conn, pne, tmp_path, pool_root, 1)
    conn.execute("UPDATE works SET publisher_data = ? WHERE work_key = ?",
                 (json.dumps({"sd_authors": ["Example, A.", "Sample, B."], "sd_article_number": "104512",
                              "sd_eid": "1-s2.0-%s" % entry["pii"]}), entry["pii"]))
    (work,) = c1_client.works_to_deliver(conn, "elsevier")
    record = manifest_record.build_record("r1", work, c1_client._objects(conn, "elsevier", work["work_key"]))
    meta = record["metadata"]
    assert meta["container-title"] == "Progress in Nuclear Energy" and meta["volume"] == "42"
    assert meta["page"] == "101-111" and meta["number"] == "104512"
    assert meta["DOI"] == entry["prism:doi"].lower() and meta["ISSN"] == "0149-1970"
    assert meta["author"] == [{"family": "Example", "given": "A."}, {"family": "Sample", "given": "B."}]
    assert record["identifiers"]["pii"] == entry["pii"] and record["xml_kind"] == "structured"
    for f in record["files"]:
        assert f["uri"] == "pool://" + f["sha256"]
        contract_pool.verify(pool_root, f["sha256"], f["size_bytes"])  # same layout both sides
    assert {f["role"] for f in record["files"]} == {"fulltext_pdf", "fulltext_xml"}


def test_build_validates_and_batches(conn, pne, tmp_path, pool_root):
    for n in range(5):
        _fetch(conn, pne, tmp_path, pool_root, n)
    ids = c1_client.build_payloads(conn, "elsevier", SOURCE, manifest_record.build_record, batch_size=2,
                                   payload_prefix="t")
    assert ids == ["t-0001", "t-0002", "t-0003"]
    for row in conn.execute("SELECT manifest_json, record_count FROM deliveries ORDER BY payload_id"):
        contract.validate_manifest(json.loads(row["manifest_json"]))
    assert [r[0] for r in conn.execute("SELECT record_count FROM deliveries ORDER BY payload_id")] == [2, 2, 1]
    assert c1_client.works_to_deliver(conn, "elsevier") == []  # in flight: not offered twice


def test_deliver_end_to_end_releases_refs(conn, pne, tmp_path, pool_root, mock_grimoire):
    for n in range(3):
        _fetch(conn, pne, tmp_path, pool_root, n)
    assert _refs(conn) == 6
    c1_client.build_payloads(conn, "elsevier", SOURCE, manifest_record.build_record, payload_prefix="e2e")
    client = c1_client.Client(mock_grimoire)
    assert c1_client.send(conn, client, "elsevier") == {"sent": 1}
    assert c1_client.poll(conn, client, "elsevier") == {"stored": 1}
    outcomes = [r[0] for r in conn.execute("SELECT outcome FROM delivery_records ORDER BY record_id")]
    assert outcomes == ["created"] * 3
    assert c1_client.release_refs(conn, "elsevier") == {"payloads": 1, "refs_dropped": 6}
    assert _refs(conn) == 0
    assert conn.execute("SELECT COUNT(*) FROM objects").fetchone()[0] == 6  # the inventory keeps them
    assert c1_client.release_refs(conn, "elsevier") == {"payloads": 0, "refs_dropped": 0}
    assert c1_client.works_to_deliver(conn, "elsevier") == []


def test_resend_is_identical_and_idempotent(conn, pne, tmp_path, pool_root, mock_grimoire):
    _fetch(conn, pne, tmp_path, pool_root, 1)
    c1_client.build_payloads(conn, "elsevier", SOURCE, manifest_record.build_record, payload_prefix="idem")
    client = c1_client.Client(mock_grimoire)
    c1_client.send(conn, client, "elsevier")
    conn.execute("UPDATE deliveries SET status = 'built'")  # e.g. the answer to the first send was lost
    assert c1_client.send(conn, client, "elsevier") == {"already_sent": 1}


def test_rejected_record_keeps_refs_and_is_offered_again(conn, pne, tmp_path, pool_root, mock_grimoire):
    entry = _fetch(conn, pne, tmp_path, pool_root, 1, body=RAW)
    _fetch(conn, pne, tmp_path, pool_root, 2)
    # Break one pool file behind Harvester's back: Grimoire must reject that record.
    (sha,) = conn.execute("SELECT sha256 FROM objects WHERE work_key = ? AND role = 'fulltext_pdf'",
                          (entry["pii"],)).fetchone()
    path = pool.path_for(pool_root, sha)
    path.chmod(0o644)
    path.write_bytes(b"corrupted")
    c1_client.build_payloads(conn, "elsevier", SOURCE, manifest_record.build_record, payload_prefix="rej")
    client = c1_client.Client(mock_grimoire)
    c1_client.send(conn, client, "elsevier")
    assert c1_client.poll(conn, client, "elsevier") == {"partially_stored": 1}
    rows = {r["work_key"]: r for r in conn.execute("SELECT * FROM delivery_records")}
    assert rows[entry["pii"]]["outcome"] == "rejected" and rows[entry["pii"]]["error_code"] in (
        "hash_mismatch", "size_mismatch")
    assert c1_client.release_refs(conn, "elsevier")["refs_dropped"] == 2  # only the stored work's
    assert _refs(conn) == 2
    assert [w["work_key"] for w in c1_client.works_to_deliver(conn, "elsevier")] == [entry["pii"]]


def test_failed_announce_is_recorded_and_reoffered(conn, pne, tmp_path, pool_root, mock_grimoire):
    _fetch(conn, pne, tmp_path, pool_root, 1)
    (pid,) = c1_client.build_payloads(conn, "elsevier", SOURCE, manifest_record.build_record, payload_prefix="bad")
    client = c1_client.Client(mock_grimoire)
    c1_client.send(conn, client, "elsevier")
    # Same payload ID, different manifest: 409 payload_conflict.
    manifest = json.loads(conn.execute("SELECT manifest_json FROM deliveries").fetchone()[0])
    manifest["created_at"] = "2000-01-01T00:00:00Z"
    conn.execute("UPDATE deliveries SET status = 'built', manifest_json = ?", (json.dumps(manifest),))
    assert c1_client.send(conn, client, "elsevier") == {"failed_409": 1}
    assert conn.execute("SELECT last_error FROM deliveries").fetchone()[0].startswith("payload_conflict")
    assert len(c1_client.works_to_deliver(conn, "elsevier")) == 1


def test_cli_deliver(tmp_path, dsn, pool_root, mock_grimoire, capsys):
    config = tmp_path / "site.json"
    config.write_text(json.dumps({"pool_root": str(pool_root), "grimoire_url": mock_grimoire}))
    with db.connect(dsn) as conn:
        cli._seed(conn, REPO / "config" / "journals.json")
        (pne,) = db.load_journals_from_database(conn, "elsevier", journal_key="progress-in-nuclear-energy")
        _fetch(conn, pne, tmp_path, pool_root, 1)
    argv = ["--env-file", str(tmp_path / "none.env"), "--config", str(config), "--db", dsn,
            "--journals", str(REPO / "config" / "journals.json")]
    assert cli.main(argv + ["deliver", "--publisher", "elsevier"]) == 0
    out = capsys.readouterr().out
    assert "Built 1 payload" in out and "'stored': 1" in out and "'refs_dropped': 2" in out
    assert cli.main(argv + ["status", "deliveries"]) == 0
    assert "stored | payloads=1 | records=1 | stored=1 | rejected=0" in capsys.readouterr().out
