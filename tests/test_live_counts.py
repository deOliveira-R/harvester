"""H0 criterion 1 (live): `harvester inventory` reproduces the prototype's counts.

Runs the real CLI per journal and year for the three D45 journals, then compares
works per publication year with the prototype inventory (opened read-only):
exact for every year up to 2025; 2026 is reported, not asserted (Scopus is still
adding it). Needs Elsevier credentials and HARVESTER_PROTOTYPE_DB. Run with:

    HARVESTER_PROTOTYPE_DB=.../articles.sqlite pytest -m live -s

The inventory is written to data/inventory/h0-live.sqlite (git-ignored) so it can
be inspected afterwards; re-running refreshes it.
"""

import os
import sqlite3
from pathlib import Path

import pytest

from harvester import cli
from harvester.core import db

from .conftest import REPO

JOURNALS = ["progress-in-nuclear-energy", "annals-of-nuclear-energy", "nuclear-engineering-and-design"]
LAST_EXACT_YEAR = 2025
REPORT_YEAR = 2026

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def prototype_db():
    path = os.environ.get("HARVESTER_PROTOTYPE_DB")
    if not path or not Path(path).exists():
        pytest.skip("HARVESTER_PROTOTYPE_DB not set")
    conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    yield conn
    conn.close()


@pytest.fixture(scope="module")
def harvested():
    out = REPO / "data" / "inventory" / "h0-live.sqlite"
    for journal in JOURNALS:
        code = cli.main([
            "--db", str(out), "--journals", str(REPO / "config" / "journals.json"),
            "inventory", "--publisher", "elsevier", "--journal", journal,
            "--all-years", "--end-year", str(REPORT_YEAR), "--page-size", "200",
        ])
        assert code == 0
    return out


def _prototype_keys(conn, journal):
    return {k: y for k, y in conn.execute(
        "SELECT article_key, publication_year FROM articles WHERE journal_key = ?", (journal,))}


def _prototype_counts(conn, journal):
    rows = conn.execute(
        "SELECT publication_year, COUNT(*) FROM articles WHERE journal_key = ? GROUP BY 1", (journal,)
    ).fetchall()
    return {int(y): int(n) for y, n in rows if y is not None}


@pytest.mark.parametrize("journal", JOURNALS)
def test_counts_match_prototype(journal, prototype_db, harvested):
    expected = _prototype_counts(prototype_db, journal)
    with db.connect(harvested, read_only=True) as conn:
        got = db.counts_by_year(conn, journal)

    years = sorted(set(expected) | set(got))
    diffs = {y: (expected.get(y, 0), got.get(y, 0)) for y in years
             if y <= LAST_EXACT_YEAR and expected.get(y, 0) != got.get(y, 0)}
    print("\n%s: prototype %s, now %s (to %s: %s vs %s); %s: %s vs %s" % (
        journal, sum(expected.values()), sum(got.values()), LAST_EXACT_YEAR,
        sum(n for y, n in expected.items() if y <= LAST_EXACT_YEAR),
        sum(n for y, n in got.items() if y <= LAST_EXACT_YEAR),
        REPORT_YEAR, expected.get(REPORT_YEAR, 0), got.get(REPORT_YEAR, 0)))
    for y, (e, g) in diffs.items():
        print("  %s: prototype %s, now %s (%+d)" % (y, e, g, g - e))
    # A year may differ only because Scopus re-dated a work that is still inventoried
    # (e.g. an article moved from 2025 to 2026). Losses are what this test is for.
    with db.connect(harvested, read_only=True) as conn:
        now = {k: y for k, y in conn.execute(
            "SELECT work_key, publication_year FROM works WHERE journal_key = ?", (journal,))}
    old = _prototype_keys(prototype_db, journal)
    lost = sorted(k for k, y in old.items() if y is not None and y <= LAST_EXACT_YEAR and k not in now)
    redated = {k: (y, now[k]) for k, y in old.items() if k in now and now[k] != y}
    explained = {}
    for y0, y1 in redated.values():
        explained[y0] = explained.get(y0, 0) - 1
        explained[y1] = explained.get(y1, 0) + 1
    unexplained = {y: d for y, d in diffs.items() if d[1] - d[0] != explained.get(y, 0)}
    if redated:
        print("  re-dated by Scopus since May: %s" % redated)
    assert not lost, "%d works from the prototype are missing: %s" % (len(lost), lost[:10])
    assert not unexplained, "per-year counts differ beyond re-dated works: %s" % unexplained
