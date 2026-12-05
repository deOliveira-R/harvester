"""Schema (R1 tables, publisher_key everywhere), layout, and the CLI without network."""

import json

import pytest

from harvester import cli
from harvester.core import db

from .conftest import REPO

R1_TABLES = {"publishers", "journals", "works", "objects", "requests", "inventory_shards"}


def test_r1_tables_exist_in_the_harvester_schema(conn):
    tables = {r[0] for r in conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'harvester'")}
    assert R1_TABLES <= tables


@pytest.mark.parametrize("table", sorted(R1_TABLES - {"publishers"}))
def test_publisher_key_on_every_row(conn, table):
    row = conn.execute(
        "SELECT is_nullable FROM information_schema.columns "
        "WHERE table_schema = 'harvester' AND table_name = ? AND column_name = 'publisher_key'", (table,)
    ).fetchone()
    assert row is not None and row["is_nullable"] == "NO"


def test_objects_name_no_path(conn):
    """D52: a file's place follows from its sha256; objects store no path."""
    columns = {r[0] for r in conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'harvester' AND table_name = 'objects'")}
    assert "sha256" in columns and not {c for c in columns if "path" in c}


def test_harvester_cannot_touch_grimoire_or_its_refs(conn, enclave):
    import psycopg

    from .conftest import _admin
    with _admin(enclave) as admin:
        admin.execute("CREATE TABLE IF NOT EXISTS grimoire.files (sha256 TEXT)")
        admin.execute("SET ROLE grimoire")
        admin.execute("INSERT INTO pool.refs (sha256, ref_id) VALUES (%s, 'item-1')", ("a" * 64,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT * FROM grimoire.files")
    conn.rollback()
    assert conn.execute("SELECT owner FROM pool.refs").fetchone()[0] == "grimoire"  # refs are readable
    assert conn.execute("DELETE FROM pool.refs WHERE owner = 'grimoire'").rowcount == 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("INSERT INTO pool.refs (sha256, owner, ref_id) VALUES (?, 'grimoire', 'x')", ("b" * 64,))
    conn.rollback()


def test_initialize_is_idempotent(conn):
    db.initialize(conn)
    db.initialize(conn)


def test_seed_puts_source_ids_in_publisher_data(conn):
    (ane,) = db.load_journals_from_database(conn, "elsevier", journal_key="annals-of-nuclear-energy")
    assert ane.publisher_data == {"scopus_source_id": "29363"}
    assert ane.priority == "P0"


def test_layout():
    for path in ("harvester/core/db.py", "harvester/core/config.py", "harvester/core/http.py",
                 "harvester/core/pool.py", "harvester/publishers/base.py",
                 "harvester/publishers/elsevier/client.py",
                 "harvester/publishers/elsevier/scopus_inventory.py",
                 "harvester/publishers/elsevier/article_retrieval.py",
                 "harvester/publishers/elsevier/xml_classify.py",
                 "harvester/publishers/elsevier/probe.py", "harvester/cli.py"):
        assert (REPO / path).is_file(), path


def test_no_elsapy_dependency():
    for path in (REPO / "harvester").rglob("*.py"):
        assert "import elsapy" not in path.read_text() and "from elsapy" not in path.read_text()


@pytest.fixture
def run(tmp_path, dsn):
    def _run(*argv):
        return cli.main(["--env-file", str(tmp_path / "none.env"), "--config", str(tmp_path / "none.json"),
                         "--db", dsn, "--journals", str(REPO / "config" / "journals.json"), *argv])
    return _run


def test_inventory_requires_an_explicit_year_mode(run, tmp_path):
    with pytest.raises(SystemExit):
        run("inventory", "--publisher", "elsevier", "--journal", "progress-in-nuclear-energy")


def test_inventory_dry_run(run, capsys):
    assert run("inventory", "--publisher", "elsevier", "--journal",
               "progress-in-nuclear-energy", "--year", "2003", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "issn(01491970) AND pub-date IS 2003" in out and "Planned shards: 1" in out
    run("inventory", "--publisher", "elsevier", "--source", "scopus", "--journal",
        "progress-in-nuclear-energy", "--year", "2003", "--dry-run")
    assert "SOURCE-ID(13182) AND PUBYEAR IS 2003" in capsys.readouterr().out


def test_whole_journal_needs_scopus(run, tmp_path):
    with pytest.raises(SystemExit, match="--source scopus"):
        run("inventory", "--publisher", "elsevier", "--journal", "progress-in-nuclear-energy",
            "--whole-journal", "--dry-run")


def test_whole_journal_dry_run(run, capsys):
    run("inventory", "--publisher", "elsevier", "--source", "scopus", "--all-journals",
        "--priority", "P0", "--whole-journal", "--dry-run")
    out = capsys.readouterr().out
    assert "Planned shards: 3" in out and "SOURCE-ID(17882)" in out


def test_unknown_journal(run, tmp_path):
    with pytest.raises(SystemExit, match="Unknown journal"):
        run("inventory", "--publisher", "elsevier", "--journal", "nope", "--year", "2003", "--dry-run")


def test_import_catalog(run, tmp_path, dsn, capsys):
    catalog = tmp_path / "catalog.txt"
    catalog.write_text("Publisher catalog: Elsevier / ScienceDirect\nGenerated: 2026-05-01\n"
                       "## Reactor physics\n- [P1] Annals of Nuclear Energy\n  Tags: neutronics, codes\n"
                       "  RAG use: methods\n- [P2] Some Other Journal\n")
    run("journals", "import-catalog", "--catalog", str(catalog))
    with db.connect(dsn) as conn:
        (ane,) = db.load_journals_from_database(conn, "elsevier", journal_key="annals-of-nuclear-energy")
        assert ane.priority == "P1" and ane.mission_tags == ("neutronics", "codes")
        assert ane.publisher_data["scopus_source_id"] == "29363"  # seed data kept
        assert db.load_journals_from_database(conn, "elsevier", journal_key="some-other-journal")


def test_fetch_needs_a_target(run, tmp_path):
    with pytest.raises(SystemExit, match="fetch needs"):
        run("fetch", "--publisher", "elsevier")


def test_status_config_without_credentials(run, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    assert run("status", "config") == 0
    assert "elsevier: not configured" in capsys.readouterr().out


def test_status_where_finds_a_works_pool_files(run, tmp_path, dsn, capsys):
    from harvester.core import pool
    from harvester.publishers.elsevier import article_retrieval as ar

    from .conftest import write_xml
    config = tmp_path / "site.json"
    config.write_text(json.dumps({"pool_root": str(tmp_path / "pool")}))
    with db.connect(dsn) as conn:
        cli._seed(conn, REPO / "config" / "journals.json")
        result = ar.register_local(conn, tmp_path / "pool", write_xml(tmp_path / "a.xml", "<rawtext>x</rawtext>"), None)
    assert cli.main(["--env-file", str(tmp_path / "none.env"), "--config", str(config), "--db", dsn,
                     "status", "where", "S0149-1970(02)00098-7"]) == 0
    out = capsys.readouterr().out
    assert "S0149197002000987" in out and str(pool.path_for(tmp_path / "pool", result["xml_sha256"])) in out


def test_c1_works_v1_is_grimoires_read_path(conn, pne, enclave, tmp_path):
    """D51: Grimoire reads Harvester data through c1 views only. works_v1 has the
    columns reference resolution needs (by DOI, or journal + volume + first page)."""
    from harvester.publishers.elsevier import article_retrieval as ar
    from harvester.publishers.elsevier import sciencedirect_inventory as sd
    from harvester.publishers.elsevier import scopus_inventory as si

    from .conftest import FakeScopus, _admin, scopus_entry
    entry = scopus_entry(3)
    entry["prism:doi"] = "10.1016/Synthetic.3"
    entry["prism:pageRange"] = "112-120"
    si.inventory_year(FakeScopus([entry]), conn, pne, 2003)
    conn.execute("UPDATE works SET publisher_data = ? WHERE work_key = ?",
                 ('{"sd_article_number": "104512"}', entry["pii"]))
    from .test_xml_and_fetch import PDF, FakeElsevier
    ar.fetch_work(FakeElsevier(xml=None, pdf=PDF), conn, tmp_path / "pool", pii=entry["pii"])
    conn.commit()
    with _admin(enclave) as admin:
        admin.execute("SET ROLE grimoire")
        row = admin.execute(
            "SELECT work_key, doi, publisher_id, volume, first_page, article_number, xml_kind, "
            "fulltext_xml_sha256, fulltext_pdf_sha256 FROM c1.works_v1").fetchone()
        assert row[:8] == (entry["pii"], "10.1016/synthetic.3", entry["pii"], "42", "112", "104512", "none", None)
        assert len(row[8]) == 64
        import psycopg
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            admin.execute("SELECT 1 FROM harvester.works")
