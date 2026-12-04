"""Schema (R1 tables, publisher_key everywhere), layout, and the CLI without network."""

import json

import pytest

from harvester import cli
from harvester.core import db

from .conftest import REPO

R1_TABLES = {"publishers", "journals", "works", "objects", "requests", "inventory_shards"}


def test_r1_tables_exist(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert R1_TABLES <= tables


@pytest.mark.parametrize("table", sorted(R1_TABLES - {"publishers"}))
def test_publisher_key_on_every_row(conn, table):
    columns = {r["name"]: r for r in conn.execute("PRAGMA table_info(%s)" % table)}
    assert "publisher_key" in columns and columns["publisher_key"]["notnull"] == 1


def test_schema_avoids_sqlite_only_syntax():
    for token in ("AUTOINCREMENT", "PRAGMA", "WITHOUT ROWID"):
        assert token not in db.SCHEMA


def test_initialize_is_idempotent(conn):
    db.initialize(conn)
    db.initialize(conn)


def test_seed_puts_source_ids_in_publisher_data(conn):
    (ane,) = db.load_journals_from_database(conn, "elsevier", journal_key="annals-of-nuclear-energy")
    assert ane.publisher_data == {"scopus_source_id": "29363"}
    assert ane.priority == "P0"


def test_layout():
    for path in ("harvester/core/db.py", "harvester/core/config.py", "harvester/core/http.py",
                 "harvester/core/staging.py", "harvester/publishers/base.py",
                 "harvester/publishers/elsevier/client.py",
                 "harvester/publishers/elsevier/scopus_inventory.py",
                 "harvester/publishers/elsevier/article_retrieval.py",
                 "harvester/publishers/elsevier/xml_classify.py",
                 "harvester/publishers/elsevier/probe.py", "harvester/cli.py"):
        assert (REPO / path).is_file(), path


def test_no_elsapy_dependency():
    for path in (REPO / "harvester").rglob("*.py"):
        assert "import elsapy" not in path.read_text() and "from elsapy" not in path.read_text()


def run(tmp_path, *argv, monkeypatch=None):
    return cli.main(["--env-file", str(tmp_path / "none.env"), "--config", str(tmp_path / "none.json"),
                     "--db", str(tmp_path / "h.sqlite"), "--journals", str(REPO / "config" / "journals.json"),
                     *argv])


def test_inventory_requires_an_explicit_year_mode(tmp_path):
    with pytest.raises(SystemExit):
        run(tmp_path, "inventory", "--publisher", "elsevier", "--journal", "progress-in-nuclear-energy")


def test_inventory_dry_run(tmp_path, capsys):
    assert run(tmp_path, "inventory", "--publisher", "elsevier", "--journal",
               "progress-in-nuclear-energy", "--year", "2003", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "issn(01491970) AND pub-date IS 2003" in out and "Planned shards: 1" in out
    run(tmp_path, "inventory", "--publisher", "elsevier", "--source", "scopus", "--journal",
        "progress-in-nuclear-energy", "--year", "2003", "--dry-run")
    assert "SOURCE-ID(13182) AND PUBYEAR IS 2003" in capsys.readouterr().out


def test_whole_journal_needs_scopus(tmp_path):
    with pytest.raises(SystemExit, match="--source scopus"):
        run(tmp_path, "inventory", "--publisher", "elsevier", "--journal", "progress-in-nuclear-energy",
            "--whole-journal", "--dry-run")


def test_whole_journal_dry_run(tmp_path, capsys):
    run(tmp_path, "inventory", "--publisher", "elsevier", "--source", "scopus", "--all-journals",
        "--priority", "P0", "--whole-journal", "--dry-run")
    out = capsys.readouterr().out
    assert "Planned shards: 3" in out and "SOURCE-ID(17882)" in out


def test_unknown_journal(tmp_path):
    with pytest.raises(SystemExit, match="Unknown journal"):
        run(tmp_path, "inventory", "--publisher", "elsevier", "--journal", "nope", "--year", "2003", "--dry-run")


def test_import_catalog(tmp_path, capsys):
    catalog = tmp_path / "catalog.txt"
    catalog.write_text("Publisher catalog: Elsevier / ScienceDirect\nGenerated: 2026-05-01\n"
                       "## Reactor physics\n- [P1] Annals of Nuclear Energy\n  Tags: neutronics, codes\n"
                       "  RAG use: methods\n- [P2] Some Other Journal\n")
    run(tmp_path, "journals", "import-catalog", "--catalog", str(catalog))
    with db.connect(tmp_path / "h.sqlite") as conn:
        (ane,) = db.load_journals_from_database(conn, "elsevier", journal_key="annals-of-nuclear-energy")
        assert ane.priority == "P1" and ane.mission_tags == ("neutronics", "codes")
        assert ane.publisher_data["scopus_source_id"] == "29363"  # seed data kept
        assert db.load_journals_from_database(conn, "elsevier", journal_key="some-other-journal")


def test_fetch_needs_a_target(tmp_path):
    with pytest.raises(SystemExit, match="fetch needs"):
        run(tmp_path, "fetch", "--publisher", "elsevier")


def test_status_config_without_credentials(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    assert run(tmp_path, "status", "config") == 0
    assert "elsevier: not configured" in capsys.readouterr().out
