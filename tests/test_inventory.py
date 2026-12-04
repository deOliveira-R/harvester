"""Scopus inventory against a fake Scopus: shards, works, publisher_data, request log."""

import json

import pytest
import requests

from harvester.core import db
from harvester.publishers.elsevier import scopus_inventory as si

from .conftest import FakeScopus, scopus_entry


def test_per_year_inventory_pages_by_cursor_and_records(conn, pne):
    fake = FakeScopus([scopus_entry(n) for n in range(77)])
    result = si.inventory_year(fake, conn, pne, 2003, page_size=25)

    assert result == {"total_results": 77, "seen": 77, "unique": 77, "complete": True, "cursor_restarts": 0}
    assert len(fake.urls) == 4  # 25 + 25 + 25 + 2
    assert "cursor=%2A" in fake.urls[0]
    assert not any("start=" in url for url in fake.urls)  # offsets drift; see _inventory_cursor
    assert db.counts_by_year(conn, pne.key) == {2003: 77}

    shard = conn.execute("SELECT * FROM inventory_shards").fetchone()
    assert (shard["publisher_key"], shard["source"], shard["year"], shard["status"]) == ("elsevier", "scopus_search", 2003, "complete")
    reqs = conn.execute("SELECT publisher_key, endpoint, year, retrieved, quota_limit FROM requests").fetchall()
    assert [tuple(r) for r in reqs] == [("elsevier", "scopus_search", 2003, n, "20000") for n in (25, 25, 25, 2)]


def test_per_year_default_page_size_is_200(conn, pne):
    fake = FakeScopus([scopus_entry(n) for n in range(250)])
    si.inventory_year(fake, conn, pne, 2003)
    assert len(fake.urls) == 2 and "count=200" in fake.urls[0]


def test_empty_year_placeholder_entry(conn, pne):
    class Empty(FakeScopus):
        def get_json(self, url):
            self.urls.append(url)
            return {"search-results": {"opensearch:totalResults": "0",
                                       "entry": [{"@_fa": "true", "error": "Result set was empty"}]}}
    result = si.inventory_year(Empty([]), conn, pne, 1978)
    assert (result["seen"], result["unique"], result["complete"]) == (0, 0, True)
    assert conn.execute("SELECT status FROM inventory_shards").fetchone()[0] == "empty"


def test_work_row_shape(conn, pne):
    si.inventory_year(FakeScopus([scopus_entry(1)]), conn, pne, 2003)
    work = conn.execute("SELECT * FROM works").fetchone()
    assert work["publisher_key"] == "elsevier"
    assert work["work_key"] == work["publisher_id"] == "S0149197000000001"
    assert work["doi"] == "10.1016/synthetic.1"
    assert work["work_type"] == "Article"
    data = json.loads(work["publisher_data"])
    assert data["scopus_id"] == "0000000001"
    assert data["source_id"] == "13182"
    assert data["citedby_count"] == 3
    assert data["scopus_entry"]["dc:title"] == "Synthetic work 1"


def test_formatted_pii_is_unformatted_in_the_key(conn, pne):
    entry = scopus_entry(6)
    entry["pii"] = "0149-1970(77)90115-9"
    si.inventory_year(FakeScopus([entry]), conn, pne, 1977)
    assert tuple(conn.execute("SELECT work_key, publisher_id FROM works").fetchone()) == ("0149197077901159",) * 2


def test_work_key_falls_back_to_doi(conn, pne):
    si.inventory_year(FakeScopus([scopus_entry(5, pii=False)]), conn, pne, 2003)
    assert conn.execute("SELECT work_key FROM works").fetchone()[0] == "10.1016/synthetic.5"


def test_reinventory_is_idempotent_and_keeps_download_state(conn, pne):
    entries = [scopus_entry(n) for n in range(3)]
    si.inventory_year(FakeScopus(entries), conn, pne, 2003)
    conn.execute("UPDATE works SET xml_kind = 'structured'")
    si.inventory_year(FakeScopus(entries), conn, pne, 2003)
    assert db.work_count(conn, pne.key) == 3
    assert {r[0] for r in conn.execute("SELECT xml_kind FROM works")} == {"structured"}


def test_whole_journal_cursor_counts_unique_works(conn, pne):
    entries = [scopus_entry(n, year=1977 + n % 40) for n in range(450)]
    entries[449] = entries[10]  # Scopus returns some works twice
    fake = FakeScopus(entries)
    result = si.inventory_journal(fake, conn, pne, page_size=200)
    assert result["seen"] == 450 and result["unique"] == 449 and result["complete"]
    assert all("cursor=" in url for url in fake.urls) and len(fake.urls) == 3
    again = si.inventory_journal(FakeScopus(entries), conn, pne)
    assert again["skipped"]


def test_cursor_learns_source_id_when_unknown(conn):
    (jnm,) = db.load_journals_from_database(conn, "elsevier", journal_key="journal-of-nuclear-materials")
    si.inventory_journal(FakeScopus([scopus_entry(1, source_id="12345")]), conn, jnm)
    (jnm,) = db.load_journals_from_database(conn, "elsevier", journal_key="journal-of-nuclear-materials")
    assert jnm.publisher_data["scopus_source_id"] == "12345"
    assert si.journal_selector(jnm) == "SOURCE-ID(12345)"


def test_error_marks_shard_and_logs(conn, pne):
    class Failing:
        quota = {}
        def get_json(self, url):
            raise requests.HTTPError("HTTP 401 Error")
    with pytest.raises(requests.HTTPError):
        si.inventory_year(Failing(), conn, pne, 2003)
    assert conn.execute("SELECT status FROM inventory_shards").fetchone()[0] == "error"
    assert conn.execute("SELECT status FROM requests").fetchone()[0] == "error"


def test_enrich_records_scopus_source(conn):
    (jnm,) = db.load_journals_from_database(conn, "elsevier", journal_key="journal-of-nuclear-materials")

    class Serial:
        quota = {}
        def get_json(self, url):
            return {"serial-metadata-response": {"entry": [{
                "dc:title": "Journal of Nuclear Materials", "source-id": "12345",
                "prism:issn": "0022-3115", "prism:eIssn": "1873-4820",
                "coverageStartYear": "1959", "coverageEndYear": "2026"}]}}
    result = si.enrich_journal(Serial(), conn, jnm)
    assert result["status"] == "matched"
    (jnm,) = db.load_journals_from_database(conn, "elsevier", journal_key="journal-of-nuclear-materials")
    assert jnm.online_issn == "1873-4820"
    assert jnm.publisher_data["scopus_coverage_end_year"] == 2026
    assert "scopus_enrichment_error" not in jnm.publisher_data


# --- ScienceDirect Article Metadata inventory --------------------------------

from harvester.publishers.elsevier import sciencedirect_inventory as sd  # noqa: E402


def sd_entry(n, year=2014, pub_type="fla"):
    return {
        "dc:identifier": "DOI:10.1016/sd.%d" % n,
        "eid": "1-s2.0-S01491970%08d" % n,
        "pii": "S0149-1970(%02d)%05d-%d" % (year % 100, n, n % 10),
        "prism:doi": "10.1016/sd.%d" % n,
        "dc:title": "SD work %d" % n,
        "dc:creator": [{"@_fa": "true", "$": "Author %d" % n}],
        "prism:publicationName": "Progress in Nuclear Energy",
        "prism:issn": "01491970",
        "prism:volume": "77",
        "prism:coverDate": "%d-11-01" % year,
        "prism:startingPage": "10", "prism:endingPage": "20",
        "pubType": pub_type,
        "dc:description": "Abstract %d" % n,
        "authors": {"author": [{"$": "A. One"}, {"$": "B. Two"}]},
        "openaccess": "0",
    }


class FakeMetadata:
    def __init__(self, entries):
        self.entries, self.urls = entries, []
        self.quota = {"limit": "20000", "remaining": "1", "reset": None, "status": None}

    def get_json(self, url):
        from urllib.parse import parse_qs, urlparse
        self.urls.append(url)
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        start, count = int(q["start"]), int(q["count"])
        return {"search-results": {"opensearch:totalResults": str(len(self.entries)),
                                   "entry": self.entries[start:start + count]}}


def test_sciencedirect_query_and_url(conn, pne):
    fake = FakeMetadata([sd_entry(n) for n in range(250)])
    result = sd.inventory_year(fake, conn, pne, 2014)
    assert result == {"total_results": 250, "seen": 250, "unique": 250, "complete": True}
    assert fake.urls[0] == ("https://api.elsevier.com/content/metadata/article?query=issn%2801491970%29"
                            "+AND+pub-date+IS+2014&count=200&start=0&view=COMPLETE")
    assert "start=200" in fake.urls[1]
    shard = conn.execute("SELECT source, status FROM inventory_shards").fetchone()
    assert tuple(shard) == ("sciencedirect_metadata", "complete")


def test_sciencedirect_work_row(conn, pne):
    sd.inventory_year(FakeMetadata([sd_entry(1)]), conn, pne, 2014)
    work = conn.execute("SELECT * FROM works").fetchone()
    assert work["work_key"] == work["publisher_id"] == "S0149197014000011"  # same form as Scopus
    assert (work["work_type"], work["page_range"], work["publication_year"]) == ("fla", "10-20", 2014)
    data = json.loads(work["publisher_data"])
    assert data["sd_eid"] == "1-s2.0-S0149197000000001"
    assert data["sd_authors"] == ["A. One", "B. Two"]
    assert data["sd_abstract"] == "Abstract 1"
    assert work["creator"] == "Author 1"


def test_sciencedirect_and_scopus_merge_on_one_work(conn, pne):
    entry = scopus_entry(1)
    si.inventory_year(FakeScopus([entry]), conn, pne, 2014)
    e = sd_entry(1)
    e["pii"] = "S0149-1970(00)00000-1"  # unformats to S0149197000000001, the Scopus PII
    sd.inventory_year(FakeMetadata([e]), conn, pne, 2014)
    assert db.work_count(conn, pne.key) == 1
    data = json.loads(conn.execute("SELECT publisher_data FROM works").fetchone()[0])
    assert data["scopus_id"] == "0000000001" and data["sd_eid"]


def test_sciencedirect_duplicate_offsets_leave_shard_partial(conn, pne):
    entries = [sd_entry(n) for n in range(250)]
    entries[220] = entries[5]
    sd.inventory_year(FakeMetadata(entries), conn, pne, 2014)
    shard = conn.execute("SELECT status, seen, unique_works FROM inventory_shards").fetchone()
    assert tuple(shard) == ("partial", 250, 249)


def test_sciencedirect_needs_an_issn(conn):
    from harvester.core.db import Journal
    with pytest.raises(ValueError, match="no ISSN"):
        sd.journal_year_query(Journal(key="x", title="X"), 2014)
