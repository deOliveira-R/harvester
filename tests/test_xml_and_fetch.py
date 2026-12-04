"""XML classification and article registration, on synthetic XML only (D37)."""

import json

import pytest

from harvester.core import db
from harvester.publishers.elsevier import article_retrieval as ar
from harvester.publishers.elsevier import scopus_inventory as si
from harvester.publishers.elsevier.xml_classify import classify_article_xml

from .conftest import FakeScopus, scopus_entry, write_xml

STRUCTURED = '<ce:sections><ce:section><ce:para>Text <ce:formula/></ce:para></ce:section></ce:sections><ce:table/>'
RAW = '<originalText><rawtext>Scanned text of an old article.</rawtext></originalText>'
PARTIAL = '<ce:para>Only a paragraph.</ce:para>'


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


def test_raw_xml_makes_pdf_required(conn, tmp_path):
    from harvester.core import staging
    xml = staging.describe(write_xml(tmp_path / "a.xml", RAW))
    result = ar.register_article_xml(conn, xml)
    assert (result["xml_kind"], result["pdf_required"], result["download_status"]) == ("raw", 1, "needs_pdf")
    work = conn.execute("SELECT * FROM works").fetchone()
    assert work["journal_key"] == "progress-in-nuclear-energy"
    assert work["publication_year"] == 2003


def test_register_with_pdf_records_both_objects_with_hashes(conn, tmp_path):
    from harvester.core import staging
    pdf = tmp_path / "main.pdf"
    pdf.write_bytes(b"%PDF-1.4 synthetic")
    xml = staging.describe(write_xml(tmp_path / "a.xml", RAW))
    result = ar.register_article_xml(conn, xml, pdf_path=pdf)
    assert result["download_status"] == "raw_xml_pdf_ready"
    rows = conn.execute("SELECT role, xml_kind, sha256, size_bytes, status FROM objects ORDER BY role").fetchall()
    assert [r["role"] for r in rows] == ["fulltext_pdf", "fulltext_xml"]
    assert all(len(r["sha256"]) == 64 and r["size_bytes"] > 0 and r["status"] == "downloaded" for r in rows)
    assert rows[1]["xml_kind"] == "raw"


def test_register_attaches_to_an_inventoried_work(conn, pne, tmp_path):
    from harvester.core import staging
    entry = scopus_entry(7)
    si.inventory_year(FakeScopus([entry]), conn, pne, 2003)
    xml = staging.describe(write_xml(tmp_path / "a.xml", STRUCTURED, pii=entry["pii"], doi=entry["prism:doi"],
                                     title="XML title"))
    result = ar.register_article_xml(conn, xml)
    assert result["work_key"] == entry["pii"]
    work = conn.execute("SELECT title, xml_kind, download_status FROM works").fetchone()
    assert tuple(work) == ("Synthetic work 7", "structured", "structured_xml_ready")  # inventory fields kept


def test_fetch_writes_through_staging_and_logs(conn, tmp_path):
    body = write_xml(tmp_path / "src.xml", STRUCTURED).read_bytes()

    class Client:
        quota = {"limit": "10", "remaining": "9", "reset": None, "status": None}
        def get(self, url, accept):
            assert accept == "text/xml"
            self.url = url
            return type("R", (), {"content": body})()
    client = Client()
    out = tmp_path / "data" / "elsevier" / "x" / "article.xml"
    result = ar.fetch_article_xml(client, conn, out, pii="S0149-1970(02)00098-7")
    assert out.read_bytes() == body
    assert client.url == "https://api.elsevier.com/content/article/pii/S0149-1970%2802%2900098-7"
    obj = conn.execute("SELECT source, source_url, sha256 FROM objects").fetchone()
    assert obj["source"] == "article_retrieval" and obj["sha256"] == result["sha256"]
    assert conn.execute("SELECT endpoint, status FROM requests").fetchone()[:] == ("article_retrieval", "ok")
