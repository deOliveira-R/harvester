"""H0 criterion 4: the port makes the same API calls as the prototype.

The expected URLs were computed by running the prototype's own functions
(prototype/elsevier_access/harvest.py) on the same inputs.
"""

import pytest

from harvester.core.db import Journal
from harvester.publishers.elsevier import article_retrieval as ar
from harvester.publishers.elsevier import scopus_inventory as si
from harvester.publishers.elsevier.client import api_url

PNE = Journal(
    key="progress-in-nuclear-energy", title="Progress in Nuclear Energy",
    print_issn="0149-1970", online_issn="1878-4224", start_year=1977,
    publisher_data={"scopus_source_id": "13182"},
)


def test_per_year_query():
    # Same query as the prototype; paging is by cursor now (the prototype's `start`
    # offsets lost works, see scopus_inventory._inventory_cursor).
    assert si.journal_year_query(PNE, 2003) == "SOURCE-ID(13182) AND PUBYEAR IS 2003"


def test_cursor_search_url():
    url = api_url("content/search/scopus", {
        "query": si.journal_selector(PNE), "count": 200, "cursor": "*", "view": "STANDARD"})
    assert url == ("https://api.elsevier.com/content/search/scopus?query=SOURCE-ID%2813182%29"
                   "&count=200&cursor=%2A&view=STANDARD")


def test_selector_falls_back_to_issns_then_title():
    issn = Journal(key="k", title="t", print_issn="0149-1970", online_issn="1878-4224")
    assert si.journal_selector(issn) == "(ISSN(0149-1970) OR ISSN(1878-4224))"
    assert si.journal_selector(Journal(key="x", title='A "Q" Journal')) == 'SRCTITLE("A \\"Q\\" Journal")'


def test_serial_title_url():
    url = api_url("content/serial/title", {
        "title": "Annals of Nuclear Energy", "content": "journal", "count": 100, "view": "STANDARD"})
    assert url == ("https://api.elsevier.com/content/serial/title?title=Annals+of+Nuclear+Energy"
                   "&content=journal&count=100&view=STANDARD")


@pytest.mark.parametrize("kwargs,expected", [
    ({"pii": "S0149-1970(02)00098-7"},
     "https://api.elsevier.com/content/article/pii/S0149-1970%2802%2900098-7"),
    ({"doi": "10.1016/j.pnucene.2025.106109", "view": "FULL"},
     "https://api.elsevier.com/content/article/doi/10.1016%2Fj.pnucene.2025.106109?view=FULL"),
    ({"eid": "1-s2.0-S0149197002000987"},
     "https://api.elsevier.com/content/article/eid/1-s2.0-S0149197002000987"),
])
def test_article_retrieval_url(kwargs, expected):
    assert ar.article_retrieval_url(**kwargs) == expected


def test_page_count():
    assert si.scopus_page_count(25, 25, "STANDARD") == 25
    assert si.scopus_page_count(200, 200, "COMPLETE") == 25
    assert si.scopus_page_count(500, 500, None) == 200


def test_serial_title_match():
    entries = [{"dc:title": "Annals of Nuclear Energy", "source-id": "29363"},
               {"dc:title": "Progress in Nuclear Energy", "source-id": "13182"}]
    assert si.select_serial_title_match("Annals of Nuclear Energy", entries)["source-id"] == "29363"
    assert si.select_serial_title_match("Journal of Something Else", entries) is None
