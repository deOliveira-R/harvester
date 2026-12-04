import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from harvester.core import db
from harvester.core.db import Journal, Publisher

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def conn(tmp_path):
    with db.connect(tmp_path / "h.sqlite") as connection:
        db.initialize(connection)
        db.upsert_publisher(connection, Publisher(key="elsevier", name="Elsevier"))
        db.upsert_journals(connection, db.load_journals(REPO / "config" / "journals.json"))
        yield connection


@pytest.fixture
def pne(conn):
    (journal,) = db.load_journals_from_database(conn, "elsevier", journal_key="progress-in-nuclear-energy")
    return journal


def scopus_entry(n, year=2003, pii=True, source_id="13182"):
    entry = {
        "dc:identifier": "SCOPUS_ID:%010d" % n,
        "eid": "2-s2.0-%010d" % n,
        "dc:title": "Synthetic work %d" % n,
        "dc:creator": "Author %d" % n,
        "prism:publicationName": "Progress in Nuclear Energy",
        "prism:issn": "01491970",
        "prism:volume": "42",
        "prism:coverDate": "%d-01-01" % year,
        "prism:doi": "10.1016/synthetic.%d" % n,
        "source-id": source_id,
        "subtype": "ar",
        "subtypeDescription": "Article",
        "citedby-count": "3",
        "link": [{"@ref": "full-text", "@href": "https://api.elsevier.com/content/article/eid/x%d" % n}],
    }
    if pii:
        entry["pii"] = "S01491970%08d" % n
    return entry


class FakeScopus:
    """Answers Scopus Search URLs from an in-memory list of entries."""

    def __init__(self, entries, duplicate_every=0):
        self.entries = entries
        self.urls = []
        self.duplicate_every = duplicate_every
        self.quota = {"limit": "20000", "remaining": "19999", "reset": None, "status": None}

    def get_json(self, url):
        self.urls.append(url)
        params = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        count = int(params["count"])
        if "cursor" in params:
            start = 0 if params["cursor"] == "*" else int(params["cursor"])
        else:
            start = int(params.get("start", 0))
        page = self.entries[start : start + count]
        links = []
        if start + count < len(self.entries):
            links.append({"@ref": "next", "@href": url.split("&cursor=")[0] + "&cursor=%d" % (start + count)
                          if "cursor" in params else url})
        return {"search-results": {"opensearch:totalResults": str(len(self.entries)), "entry": page, "link": links}}


def write_xml(path: Path, body: str, pii="S0149-1970(02)00098-7", doi="10.1016/S0149-1970(02)00098-7",
              title="Synthetic article", journal="Progress in Nuclear Energy", cover_date="2003-01-01") -> Path:
    path.write_text(
        """<?xml version="1.0"?>
<full-text-retrieval-response xmlns="http://www.elsevier.com/xml/svapi/article/dtd"
    xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/"
    xmlns:dc="http://purl.org/dc/elements/1.1/"
    xmlns:ce="http://www.elsevier.com/xml/common/dtd">
  <coredata>
    <prism:doi>%s</prism:doi>
    <pii>%s</pii>
    <dc:title>%s</dc:title>
    <prism:publicationName>%s</prism:publicationName>
    <prism:coverDate>%s</prism:coverDate>
  </coredata>
  %s
</full-text-retrieval-response>
""" % (doi, pii, title, journal, cover_date, body),
        encoding="utf-8",
    )
    return path


def as_json(value):
    return json.loads(value)
