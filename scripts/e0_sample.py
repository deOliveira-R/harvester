"""One-off: pick and fetch Grimoire's E0 sample (not a Harvester feature).

Grimoire's retrieval eval set (E0) needs full text for a sample of the three D45
journals. Per journal, pick N research works (full-length articles, reviews, short
communications), 70% from RECENT_FROM onwards and 30% earlier, spread evenly over
the years in each band, with a fixed seed. Then fetch each with Harvester's normal
flow (D50: XML of any kind, plus the PDF). Re-running resumes: completed works are
skipped. The pick list is written beside the data, so the sample is reproducible.

    python scripts/e0_sample.py pick   [--per-journal 1000]
    python scripts/e0_sample.py fetch
    python scripts/e0_sample.py report
"""

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

from harvester.core import db
from harvester.core.config import ConfigSource, HarvesterSettings
from harvester.publishers.elsevier import article_retrieval as ar
from harvester.publishers.elsevier.client import ElsevierClient, ElsevierSettings, format_quota

JOURNALS = ["progress-in-nuclear-energy", "annals-of-nuclear-energy", "nuclear-engineering-and-design"]
RESEARCH_TYPES = ("fla", "rev", "sco")
RECENT_FROM = 2005
RECENT_SHARE = 0.7
SEED = 20261204


def spread(rows_by_year, n, rng):
    """n works spread as evenly as possible over the years (round-robin, random within a year)."""
    pools = {y: rng.sample(rows, len(rows)) for y, rows in sorted(rows_by_year.items()) if rows}
    picked = []
    while len(picked) < n and pools:
        for year in list(pools):
            if len(picked) >= n:
                break
            picked.append(pools[year].pop())
            if not pools[year]:
                del pools[year]
    return picked


def cmd_pick(conn, out: Path, per_journal: int) -> None:
    rng = random.Random(SEED)
    sample = []
    for journal in JOURNALS:
        rows = conn.execute(
            "SELECT work_key, publication_year FROM works WHERE publisher_key = 'elsevier' AND journal_key = ? "
            "AND work_type IN (%s) AND publication_year IS NOT NULL ORDER BY work_key" % ",".join("?" * len(RESEARCH_TYPES)),
            (journal, *RESEARCH_TYPES),
        ).fetchall()
        recent, early = defaultdict(list), defaultdict(list)
        for key, year in rows:
            (recent if year >= RECENT_FROM else early)[year].append(key)
        n_recent = round(per_journal * RECENT_SHARE)
        picked = spread(recent, n_recent, rng)
        picked += spread(early, per_journal - len(picked), rng)
        sample += [{"journal": journal, "work_key": key} for key in picked]
        print("%s: %d eligible, picked %d" % (journal, len(rows), len(picked)))
    out.write_text(json.dumps({"seed": SEED, "recent_from": RECENT_FROM, "recent_share": RECENT_SHARE,
                               "types": RESEARCH_TYPES, "works": sample}, indent=1))
    print("Wrote %d picks to %s" % (len(sample), out))


def cmd_fetch(conn, out: Path, data_dir: Path) -> int:
    picks = json.loads(out.read_text())["works"]
    client = ElsevierClient(ElsevierSettings.load(ConfigSource.load()))
    counts = Counter()
    for i, pick in enumerate(picks, 1):
        row = conn.execute(
            "SELECT * FROM works WHERE publisher_key = 'elsevier' AND work_key = ?", (pick["work_key"],)
        ).fetchone()
        if row["download_status"] == "complete":
            counts["already"] += 1
            continue
        data = json.loads(row["publisher_data"])
        out_dir = data_dir / "elsevier" / row["journal_key"] / str(row["publication_year"]) / ar.safe_name(row["work_key"])
        try:
            result = ar.fetch_work(client, conn, out_dir, pii=row["publisher_id"], sd_eid=data.get("sd_eid"),
                                   work_key=row["work_key"])
            outcome = "%s+pdf" % result["xml_kind"] if result["pdf_status"] == "downloaded" else "%s, no pdf" % result["xml_kind"]
        except Exception as exc:  # record and continue; the report lists failures
            conn.execute("UPDATE works SET download_status = 'failed', last_error = ? WHERE publisher_key = 'elsevier' AND work_key = ?",
                         (str(exc)[:500], row["work_key"]))
            conn.commit()
            outcome = "failed"
            if "QUOTA_EXCEEDED" in str(exc):
                print("Quota exceeded; stopping. Re-run to resume.", file=sys.stderr)
                break
        counts[outcome] += 1
        if i % 50 == 0:
            print("%d/%d %s | %s" % (i, len(picks), dict(counts), format_quota(client.quota)), flush=True)
    print("Done: %s" % dict(counts))
    return 0 if not counts["failed"] else 1


def cmd_report(conn, out: Path) -> None:
    keys = [p["work_key"] for p in json.loads(out.read_text())["works"]]
    marks = ",".join("?" * len(keys))
    print("journal | decade | works | structured | raw | partial | metadata_only | none | pdf | failed")
    for row in conn.execute(
        """
        SELECT journal_key, (publication_year / 10) * 10 AS decade, COUNT(*),
            SUM(xml_kind = 'structured'), SUM(xml_kind = 'raw'), SUM(xml_kind = 'partial'),
            SUM(xml_kind = 'metadata_only'), SUM(xml_kind = 'none'),
            SUM(pdf_status = 'downloaded'), SUM(download_status = 'failed')
        FROM works WHERE publisher_key = 'elsevier' AND work_key IN (%s)
        GROUP BY 1, 2 ORDER BY 1, 2
        """ % marks, keys,
    ):
        print(" | ".join(str(v) for v in row))
    total = conn.execute(
        "SELECT COUNT(*), SUM(download_status = 'complete'), SUM(download_status = 'failed'), "
        "SUM(xml_kind = 'structured') FROM works WHERE publisher_key = 'elsevier' AND work_key IN (%s)" % marks, keys
    ).fetchone()
    size = conn.execute(
        "SELECT role, COUNT(*), SUM(size_bytes) FROM objects WHERE publisher_key = 'elsevier' AND work_key IN (%s) GROUP BY role" % marks, keys
    ).fetchall()
    print("total %s | complete %s | failed %s | structured %s" % tuple(total))
    for role, n, b in size:
        print("%s: %d files, %.2f GB" % (role, n, (b or 0) / 1e9))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["pick", "fetch", "report"])
    parser.add_argument("--per-journal", type=int, default=1000)
    args = parser.parse_args()
    settings = HarvesterSettings.load(ConfigSource.load())
    out = settings.data_dir / "e0" / "e0_sample.json"
    with db.connect(settings.db_path) as conn:
        if args.command == "pick":
            cmd_pick(conn, out, args.per_journal)
        elif args.command == "fetch":
            return cmd_fetch(conn, out, settings.data_dir)
        else:
            cmd_report(conn, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
