"""XML classification and the fetch flow, on synthetic XML and PDFs only (D37).

Flow: XML of whatever kind when the publisher has it, and the PDF always.
"""

import pytest
import requests

from harvester.core import db, pool
from harvester.publishers.elsevier import article_retrieval as ar
from harvester.publishers.elsevier import scopus_inventory as si
from harvester.publishers.elsevier.xml_classify import classify_article_xml

from .conftest import FakeScopus, scopus_entry, write_xml

STRUCTURED = '<ce:sections><ce:section><ce:para>Text <ce:formula/></ce:para></ce:section></ce:sections><ce:table/>'
RAW = '<originalText><rawtext>Scanned text of an old article.</rawtext></originalText>'
PARTIAL = '<ce:para>Only a paragraph.</ce:para>'
ATTACHMENT = '<xocs:attachment-eid xmlns:xocs="x">1-s2.0-S0149197002000987-main.pdf</xocs:attachment-eid>'
PDF = b"%PDF-1.4 synthetic"


@pytest.mark.parametrize("body,kind", [
    (STRUCTURED, "structured"), (RAW, "raw"), (PARTIAL, "partial"), ("", "metadata_only"),
])
def test_classification(tmp_path, body, kind):
    assert classify_article_xml(write_xml(tmp_path / "a.xml", body))["xml_kind"] == kind


def test_structured_flags_and_identifiers(tmp_path):
    meta = classify_article_xml(write_xml(tmp_path / "a.xml", STRUCTURED))
    assert (meta["xml_has_body"], meta["xml_has_tables"], meta["xml_has_equations"]) == (1, 1, 1)
    assert meta["pii"] == "S0149197002000987"
    assert meta["doi"] == "10.1016/S0149-1970(02)00098-7"


def test_main_pdf_eid():
    assert ar.main_pdf_eid(ATTACHMENT.encode(), None, None) == "1-s2.0-S0149197002000987-main.pdf"
    assert ar.main_pdf_eid(b"<x/>", "1-s2.0-S0149197024003500", None) == "1-s2.0-S0149197024003500-main.pdf"
    assert ar.main_pdf_eid(None, None, "S0149-1970(85)90009-5") == "1-s2.0-S0149197085900095-main.pdf"


class Resp:
    def __init__(self, content):
        self.content = content


class FakeElsevier:
    """Article Retrieval returns xml (or 404 if None); Object Retrieval returns pdf (or 404)."""

    def __init__(self, xml=None, pdf=PDF):
        self.xml, self.pdf = xml, pdf
        self.calls = []
        self.last_status_code = 200
        self.quota = {"limit": None, "remaining": None, "reset": None, "status": None}

    def get(self, url, accept):
        self.calls.append((url, accept))
        body = self.xml if "/content/article/" in url else self.pdf
        if body is None:
            self.last_status_code = 404
            raise requests.HTTPError("HTTP 404 Error from %s" % url)
        self.last_status_code = 200
        return Resp(body)


def _xml_bytes(tmp_path, body, **kw):
    return write_xml(tmp_path / "src.xml", body, **kw).read_bytes()


def test_structured_xml_still_fetches_the_pdf(conn, tmp_path, pool_root):
    client = FakeElsevier(xml=_xml_bytes(tmp_path, STRUCTURED + ATTACHMENT))
    result = ar.fetch_work(client, conn, pool_root, pii="S0149-1970(02)00098-7")
    assert [c[1] for c in client.calls] == ["text/xml", "application/pdf"]
    assert client.calls[1][0] == "https://api.elsevier.com/content/object/eid/1-s2.0-S0149197002000987-main.pdf"
    assert (result["xml_kind"], result["pdf_status"], result["pdf_required"], result["download_status"]) == \
        ("structured", "downloaded", 0, "complete")
    assert pool.path_for(pool_root, result["pdf_sha256"]).read_bytes() == PDF


def test_raw_xml_gets_xml_and_pdf(conn, tmp_path, pool_root):
    client = FakeElsevier(xml=_xml_bytes(tmp_path, RAW))
    result = ar.fetch_work(client, conn, pool_root, pii="S0149-1970(02)00098-7")
    assert (result["xml_kind"], result["pdf_required"], result["download_status"]) == ("raw", 1, "complete")
    rows = conn.execute("SELECT role, xml_kind, source, sha256, size_bytes FROM objects ORDER BY role").fetchall()
    assert [(r["role"], r["source"]) for r in rows] == [("fulltext_pdf", "object_retrieval"), ("fulltext_xml", "article_retrieval")]
    assert rows[1]["xml_kind"] == "raw"
    assert all(len(r["sha256"]) == 64 and r["size_bytes"] > 0 for r in rows)


def test_no_xml_gets_the_pdf_for_an_inventoried_work(conn, pne, pool_root):
    entry = scopus_entry(9)
    si.inventory_year(FakeScopus([entry]), conn, pne, 2003)
    client = FakeElsevier(xml=None)
    result = ar.fetch_work(client, conn, pool_root, pii=entry["pii"])
    assert (result["work_key"], result["xml_kind"], result["pdf_status"]) == (entry["pii"], "none", "downloaded")
    work = conn.execute("SELECT xml_status, pdf_required FROM works").fetchone()
    assert tuple(work) == ("not_available", 1)
    assert conn.execute("SELECT status FROM requests WHERE endpoint = 'article_retrieval'").fetchone()[0] == "not_found"


def test_missing_pdf_leaves_work_needing_pdf(conn, tmp_path, pool_root):
    client = FakeElsevier(xml=_xml_bytes(tmp_path, RAW), pdf=None)
    result = ar.fetch_work(client, conn, pool_root, pii="S0149-1970(02)00098-7")
    assert (result["xml_kind"], result["pdf_status"], result["download_status"]) == ("raw", "pending", "needs_pdf")


def test_non_pdf_body_is_an_error(conn, tmp_path, pool_root):
    client = FakeElsevier(xml=_xml_bytes(tmp_path, RAW), pdf=b"<html>login</html>")
    with pytest.raises(RuntimeError, match="non-PDF"):
        ar.fetch_work(client, conn, pool_root, pii="S0149-1970(02)00098-7")


def test_fetch_attaches_to_an_inventoried_work(conn, pne, tmp_path, pool_root):
    entry = scopus_entry(7)
    si.inventory_year(FakeScopus([entry]), conn, pne, 2003)
    client = FakeElsevier(xml=_xml_bytes(tmp_path, STRUCTURED, pii=entry["pii"], doi=entry["prism:doi"], title="XML title"))
    result = ar.fetch_work(client, conn, pool_root, pii=entry["pii"])
    assert result["work_key"] == entry["pii"]
    work = conn.execute("SELECT title, xml_kind, download_status FROM works").fetchone()
    assert tuple(work) == ("Synthetic work 7", "structured", "complete")  # inventory fields kept


def test_register_local_files(conn, tmp_path, pool_root):
    pdf = tmp_path / "main.pdf"
    pdf.write_bytes(PDF)
    result = ar.register_local(conn, pool_root, write_xml(tmp_path / "a.xml", RAW), pdf)
    assert pdf.exists() and pool.path_for(pool_root, result["pdf_sha256"]).read_bytes() == PDF
    assert (result["xml_kind"], result["download_status"]) == ("raw", "complete")
    work = conn.execute("SELECT journal_key, publication_year FROM works").fetchone()
    assert tuple(work) == ("progress-in-nuclear-energy", 2003)


def test_batch_fetches_pending_works_and_skips_complete(conn, pne, tmp_path, pool_root):
    entries = [scopus_entry(n) for n in range(3)]
    si.inventory_year(FakeScopus(entries), conn, pne, 2003)
    client = FakeElsevier(xml=_xml_bytes(tmp_path, RAW))
    counts = ar.fetch_batch(client, conn, pool_root)
    assert counts == {"raw+pdf": 3}
    assert {r[0] for r in conn.execute("SELECT download_status FROM works")} == {"complete"}
    assert conn.execute("SELECT COUNT(*) FROM objects").fetchone()[0] == 6
    # Same synthetic bytes for every work: one pool file each for XML and PDF, one ref per object.
    assert conn.execute("SELECT COUNT(DISTINCT sha256) FROM objects").fetchone()[0] == 2
    refs = conn.execute("SELECT owner, ref_id FROM pool.refs ORDER BY ref_id").fetchall()
    assert len(refs) == 6 and {r["owner"] for r in refs} == {"harvester"}
    assert sorted(p.name for p in pool_root.glob("??/??/*")) == sorted(
        r[0] for r in conn.execute("SELECT DISTINCT sha256 FROM objects"))
    assert not list((pool_root / "tmp").iterdir())
    assert ar.fetch_batch(client, conn, pool_root) == {}


def test_batch_records_failures_and_continues(conn, pne, tmp_path, pool_root):
    si.inventory_year(FakeScopus([scopus_entry(n) for n in range(2)]), conn, pne, 2003)
    client = FakeElsevier(xml=None, pdf=None)
    counts = ar.fetch_batch(client, conn, pool_root)
    assert counts == {"failed": 2}
    assert {r[0] for r in conn.execute("SELECT download_status FROM works")} == {"failed"}
    assert ar.fetch_batch(client, conn, pool_root) == {}
    assert ar.fetch_batch(client, conn, pool_root, retry_failed=True) == {"failed": 2}


def test_batch_newest_first_and_types(conn, pne, tmp_path):
    entries = [scopus_entry(1, year=1990), scopus_entry(2, year=2020), scopus_entry(3, year=2005)]
    entries[2]["subtypeDescription"] = "Editorial"
    for e in entries:
        si.inventory_year(FakeScopus([e]), conn, pne, int(e["prism:coverDate"][:4]))
    rows = db.works_to_fetch(conn, "elsevier", newest_first=True)
    assert [r["publication_year"] for r in rows] == [2020, 2005, 1990]
    rows = db.works_to_fetch(conn, "elsevier", newest_first=True, work_types=["Article"])
    assert [r["publication_year"] for r in rows] == [2020, 1990]


def test_batch_stops_at_disk_reserve(conn, pne, tmp_path, pool_root, monkeypatch):
    import shutil
    si.inventory_year(FakeScopus([scopus_entry(n) for n in range(3)]), conn, pne, 2003)
    client = FakeElsevier(xml=_xml_bytes(tmp_path, RAW))
    free = iter([10**12, 10**12, 1])  # plenty, plenty, then almost full

    class Usage:
        def __init__(self, f):
            self.free = f
    monkeypatch.setattr(shutil, "disk_usage", lambda path: Usage(next(free)))
    counts = ar.fetch_batch(client, conn, pool_root, min_free_bytes=5 * 10**9)
    assert counts == {"raw+pdf": 2, "stopped_disk": 1}


def test_batch_stops_before_used_limit(conn, pne, tmp_path, pool_root, monkeypatch):
    """Hard check: stop before a work if used + 2 x largest object would pass the limit."""
    import shutil
    si.inventory_year(FakeScopus([scopus_entry(n) for n in range(5)]), conn, pne, 2003)
    client = FakeElsevier(xml=_xml_bytes(tmp_path, RAW))
    used = iter([0, 0, 10**9 - 10])  # third check: near the limit, so 2 x largest passes it

    class Usage:
        def __init__(self, u):
            self.used, self.free = u, 10**12
    monkeypatch.setattr(shutil, "disk_usage", lambda path: Usage(next(used)))
    seen = []
    counts = ar.fetch_batch(client, conn, pool_root, max_used_bytes=10**9,
                            progress=lambda row, outcome: seen.append(outcome))
    assert counts == {"raw+pdf": 2, "stopped_disk": 1}
    assert seen == ["raw+pdf", "raw+pdf", "stopped_disk"]
    assert conn.execute("SELECT COUNT(*) FROM works WHERE download_status = 'complete'").fetchone()[0] == 2


def test_batch_stops_at_stop_file(conn, pne, tmp_path, pool_root):
    si.inventory_year(FakeScopus([scopus_entry(n) for n in range(3)]), conn, pne, 2003)
    stop = tmp_path / "stop"
    client = FakeElsevier(xml=_xml_bytes(tmp_path, RAW))
    seen = []

    def progress(row, outcome):
        seen.append(outcome)
        if len(seen) == 1:
            stop.touch()
    counts = ar.fetch_batch(client, conn, pool_root, progress=progress, stop_file=stop)
    assert counts == {"raw+pdf": 1, "stopped": 1} and seen == ["raw+pdf", "stopped"]


def test_refetch_with_new_bytes_moves_the_ref(conn, pne, tmp_path, pool_root):
    entry = scopus_entry(4)
    si.inventory_year(FakeScopus([entry]), conn, pne, 2003)
    first = ar.fetch_work(FakeElsevier(xml=None, pdf=PDF), conn, pool_root, pii=entry["pii"])
    second = ar.fetch_work(FakeElsevier(xml=None, pdf=PDF + b" v2"), conn, pool_root, pii=entry["pii"])
    refs = [r["sha256"] for r in conn.execute("SELECT sha256 FROM pool.refs")]
    assert refs == [second["pdf_sha256"]] != [first["pdf_sha256"]]
    assert pool.path_for(pool_root, first["pdf_sha256"]).exists()  # only the GC deletes


def test_failed_work_holds_no_refs(conn, pne, tmp_path, pool_root):
    si.inventory_year(FakeScopus([scopus_entry(5)]), conn, pne, 2003)
    client = FakeElsevier(xml=_xml_bytes(tmp_path, RAW), pdf=b"<html>login</html>")
    assert ar.fetch_batch(client, conn, pool_root) == {"failed": 1}
    assert conn.execute("SELECT COUNT(*) FROM pool.refs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM objects").fetchone()[0] == 0
