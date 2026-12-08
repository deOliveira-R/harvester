"""harvester: inventory, fetch, probe, journals, status.

    harvester inventory --publisher elsevier --journal KEY --year 2003      (ScienceDirect)
    harvester inventory --publisher elsevier --source scopus --journal KEY --whole-journal
    harvester fetch     --publisher elsevier --pii S0149-1970(02)00098-7    (XML + PDF)
    harvester fetch     --publisher elsevier --journal KEY [--year Y] [--limit N]
    harvester fetch     --publisher elsevier --xml article.xml --pdf main.pdf
    harvester probe     --publisher elsevier [--quick]
    harvester journals  list | import-catalog --catalog FILE | enrich
    harvester status    inventory | catalog | downloads

Files go into the enclave's shared pool (`pool_root`), the inventory into the
enclave database (`database`, D51). `deliver` hands fetched works to Grimoire over C1
(`grimoire_url`, `grimoire_token`).
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional

from harvester import publishers
from harvester.core import db
from harvester.core.catalog import parse_publisher_catalog
from harvester.core.config import ConfigSource, HarvesterSettings
from harvester.core.db import Journal, Publisher


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harvester", description=__doc__.split("\n")[0])
    parser.add_argument("--config", type=Path, default=None, help="Site config JSON (default config/harvester.json).")
    parser.add_argument("--env-file", type=Path, default=Path(".env"), help="Optional .env file.")
    parser.add_argument("--db", default=None, help="Database conninfo (default: `database` in the config).")
    parser.add_argument("--journals", type=Path, default=db.DEFAULT_JOURNALS_PATH, help="Journal seed file.")
    sub = parser.add_subparsers(dest="command", required=True)

    def with_publisher(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument("--publisher", required=True, help="Publisher key, e.g. elsevier.")
        return p

    inv = with_publisher(sub.add_parser("inventory", help="List a publisher's works per journal."))
    target = inv.add_mutually_exclusive_group(required=True)
    target.add_argument("--journal", help="Journal key.")
    target.add_argument("--all-journals", action="store_true", help="Every journal of this publisher.")
    inv.add_argument("--source", default=None,
                     help="Inventory source; elsevier: sciencedirect (default) or scopus.")
    inv.add_argument("--priority", action="append", default=None, help="With --all-journals: only these priorities.")
    years = inv.add_mutually_exclusive_group(required=True)
    years.add_argument("--year", type=int, help="One publication year.")
    years.add_argument("--start-year", type=int, help="First year of a range (end: --end-year or next year).")
    years.add_argument("--all-years", action="store_true", help="Each journal's start_year to --end-year, one query per year.")
    years.add_argument("--whole-journal", action="store_true", help="Scopus only: the whole journal in one query.")
    inv.add_argument("--end-year", type=int, default=None)
    inv.add_argument("--page-size", type=int, default=None, help="Records per page (default 200, the Scopus maximum).")
    inv.add_argument("--limit", type=int, default=0, help="Max records per shard; 0 means all.")
    inv.add_argument("--view", default=None, help="API view (default: COMPLETE for ScienceDirect, STANDARD for Scopus).")
    inv.add_argument("--rerun-complete", action="store_true", help="--whole-journal: redo complete journals.")
    inv.add_argument("--dry-run", action="store_true", help="Print the planned queries; no API calls.")

    fetch = with_publisher(sub.add_parser(
        "fetch", help="Fetch works' XML (any kind) and PDF; or register files already on disk."))
    ident = fetch.add_mutually_exclusive_group()
    ident.add_argument("--doi")
    ident.add_argument("--pii")
    ident.add_argument("--eid")
    ident.add_argument("--xml", type=Path, help="Register an XML file already on disk instead of fetching.")
    fetch.add_argument("--pdf", type=Path, default=None, help="With --xml: the work's PDF, already on disk.")
    fetch.add_argument("--journal", default=None,
                       help="Without an identifier: fetch this journal's inventoried works. Else the journal key.")
    fetch.add_argument("--all-journals", action="store_true", help="Batch: every inventoried journal of this publisher.")
    fetch.add_argument("--year", type=int, default=None, help="Batch: only this publication year.")
    fetch.add_argument("--limit", type=int, default=0, help="Batch: at most this many works.")
    fetch.add_argument("--retry-failed", action="store_true", help="Batch: also retry works that failed.")
    fetch.add_argument("--newest-first", action="store_true", help="Batch: newest publication year first.")
    fetch.add_argument("--types", default=None,
                       help="Batch: only these work types, comma-separated (Elsevier: fla,rev,sco = research).")
    fetch.add_argument("--min-free-gb", type=float, default=0,
                       help="Batch: stop when the data volume has less than this many GB free.")
    fetch.add_argument("--max-used-gb", type=float, default=0,
                       help="Batch: stop before the data volume's used space (plus twice the largest object so far) passes this many GB.")
    fetch.add_argument("--no-pdf", action="store_true", help="XML only (not the default: the PDF is always wanted).")
    fetch.add_argument("--view", default=None)
    fetch.add_argument("--stop-file", type=Path, default=None,
                       help="Batch: stop cleanly before the next work once this file exists.")

    probe = with_publisher(sub.add_parser("probe", help="Check which publisher APIs the credentials can use."))
    probe.add_argument("--quick", action="store_true", help="One low-volume request instead of the full audit.")
    probe.add_argument("--output", type=Path, default=None, help="Audit report path (default data/<publisher>_capability_audit.json).")

    deliver = with_publisher(sub.add_parser(
        "deliver", help="Hand fetched works to Grimoire (C1): build, send, poll, release refs."))
    deliver.add_argument("--limit", type=int, default=0, help="Build payloads for at most this many works.")
    deliver.add_argument("--batch-size", type=int, default=1000, help="Records per payload (max 1,000).")
    deliver.add_argument("--build-only", action="store_true", help="Build and store payloads; send nothing.")
    deliver.add_argument("--poll-only", action="store_true", help="Only poll sent payloads and release refs.")
    deliver.add_argument("--grimoire", default=None, help="Grimoire base URL (default: `grimoire_url`).")

    journals = sub.add_parser("journals", help="Journal catalog.")
    jsub = journals.add_subparsers(dest="journals_command", required=True)
    jsub.add_parser("list", help="Journals with work counts.")
    imp = jsub.add_parser("import-catalog", help="Import a site publisher catalog file.")
    imp.add_argument("--catalog", type=Path, required=True)
    enrich = with_publisher(jsub.add_parser("enrich", help="Resolve journals to publisher source IDs and coverage."))
    enrich.add_argument("--priority", action="append", default=None)
    enrich.add_argument("--journal", default=None)
    enrich.add_argument("--limit", type=int, default=0)
    enrich.add_argument("--force", action="store_true")
    enrich.add_argument("--dry-run", action="store_true")

    status = sub.add_parser("status", help="Summaries, or where a work's files are.")
    status.add_argument("what", choices=["inventory", "catalog", "downloads", "deliveries", "config", "where"])
    status.add_argument("key", nargs="?", default=None, help="where: a work key, PII or DOI.")
    return parser


def _seed(conn: Any, journals_path: Path) -> None:
    """Create the schema and load the journal seed file, as the prototype's init-db did."""
    db.initialize(conn)
    for adapter in publishers.adapters().values():
        db.upsert_publisher(conn, Publisher(key=adapter.key, name=adapter.name, platform=adapter.platform))
    if journals_path.exists():
        db.upsert_journals(conn, db.load_journals(journals_path))


def _select_journals(conn: Any, args: argparse.Namespace) -> List[Journal]:
    selected = db.load_journals_from_database(
        conn, args.publisher, priorities=args.priority, journal_key=args.journal
    )
    if args.journal and not selected:
        raise SystemExit("Unknown journal key for %s: %s" % (args.publisher, args.journal))
    return selected


def _source_kw(adapter: Any, args: argparse.Namespace) -> dict:
    sources = getattr(adapter, "inventory_sources", ())
    if not args.source:
        if args.whole_journal and "scopus" in sources:
            raise SystemExit("--whole-journal needs --source scopus (ScienceDirect inventories per year).")
        return {}
    if args.source not in sources:
        raise SystemExit("Unknown --source %s for %s (known: %s)" % (args.source, args.publisher, ", ".join(sources)))
    if args.whole_journal and args.source != "scopus":
        raise SystemExit("--whole-journal needs --source scopus.")
    return {"source": args.source}


def _plan(journals: List[Journal], args: argparse.Namespace) -> List[tuple]:
    if args.whole_journal:
        return [(journal, None) for journal in journals]
    # Default to next year: publishers list in-press articles under the coming year's
    # issues (127 for Progress in Nuclear Energy in Dec 2026).
    end_year = args.end_year or datetime.now().year + 1
    plan = []
    for journal in journals:
        if args.year:
            first, last = args.year, args.year
        elif args.all_years:
            if journal.start_year is None:
                raise SystemExit("Journal %s has no start_year configured." % journal.key)
            first, last = journal.start_year, end_year
        else:
            first, last = args.start_year, end_year
        if last < first:
            raise SystemExit("End year %s is before start year %s for %s." % (last, first, journal.key))
        plan.extend((journal, year) for year in range(first, last + 1))
    return plan


def cmd_inventory(args: argparse.Namespace, source: ConfigSource, database: str) -> int:
    with db.connect(database) as conn:
        _seed(conn, args.journals)
        plan = _plan(_select_journals(conn, args), args)
        if args.dry_run:
            adapter_cls = publishers.adapters()[args.publisher]
            for journal, year in plan:
                print("%s %s | %s | %s" % (
                    journal.key, year if year is not None else "all", journal.title,
                    adapter_cls.journal_query(journal, year, **_source_kw(adapter_cls, args)),
                ))
            print("Planned shards: %s (minimum API requests: %s)" % (len(plan), len(plan)))
            return 0

        adapter = publishers.load(args.publisher, source)
        for journal, year in plan:
            options = {"page_size": args.page_size or 200, "limit": args.limit, **_source_kw(adapter, args)}
            if args.view:
                options["view"] = args.view
            if year is None:
                options["skip_complete"] = not args.rerun_complete
            result = adapter.inventory(conn, journal, year, **options)
            print("%s %s: seen=%s unique=%s total=%s complete=%s%s" % (
                journal.key, year if year is not None else "all", result["seen"], result["unique"],
                result["total_results"], "yes" if result["complete"] else "no",
                " skipped" if result.get("skipped") else "",
            ))
        _print_quota(adapter)
    return 0


def _print_quota(adapter: Any) -> None:
    from harvester.publishers.elsevier.client import format_quota

    if hasattr(adapter.client, "quota"):
        print(format_quota(adapter.client.quota))


def cmd_fetch(args: argparse.Namespace, source: ConfigSource, settings: HarvesterSettings, database: str) -> int:
    from harvester.publishers.elsevier import article_retrieval

    identifier = {name: getattr(args, name) for name in ("doi", "pii", "eid") if getattr(args, name)}
    if not identifier and not args.xml and not args.journal and not args.all_journals:
        raise SystemExit("fetch needs --doi/--pii/--eid, --xml, or --journal/--all-journals for a batch.")

    pool_root = settings.pool_root
    with db.connect(database) as conn:
        _seed(conn, args.journals)
        if args.xml:
            result = article_retrieval.register_local(conn, pool_root, args.xml, args.pdf, journal_key=args.journal)
        elif identifier:
            adapter = publishers.load(args.publisher, source)
            result = adapter.fetch(conn, identifier, pool_root, view=args.view, journal_key=args.journal,
                                   with_pdf=not args.no_pdf)
            _print_quota(adapter)
        else:
            adapter = publishers.load(args.publisher, source)

            tally = {"n": 0}

            def progress(row: Any, outcome: str) -> None:
                if outcome in ("stopped_disk", "stopped"):
                    import shutil
                    usage = shutil.disk_usage(pool_root)
                    print("Stopped%s at %s %s %s (next work, not fetched) | %.1f GB used, %.1f GB free" % (
                        "" if outcome == "stopped_disk" else " (stop file)",
                        row["journal_key"], row["publication_year"], row["work_key"],
                        usage.used / 1e9, usage.free / 1e9), flush=True)
                    return
                tally["n"] += 1
                tally[outcome] = tally.get(outcome, 0) + 1
                if outcome == "failed" or args.limit and args.limit <= 20:
                    print("%s %s %s: %s" % (row["journal_key"], row["publication_year"], row["work_key"], outcome), flush=True)
                if tally["n"] % 100 == 0:
                    import shutil
                    free = shutil.disk_usage(pool_root).free / 1e9
                    print("%d done, at %s %s | %s | %.1f GB free" % (
                        tally["n"], row["journal_key"], row["publication_year"],
                        ", ".join("%s=%s" % kv for kv in sorted(tally.items()) if kv[0] != "n"), free), flush=True)

            counts = adapter.fetch_batch(conn, pool_root, journal_key=args.journal, year=args.year,
                                         limit=args.limit, retry_failed=args.retry_failed,
                                         with_pdf=not args.no_pdf, newest_first=args.newest_first,
                                         work_types=args.types.split(",") if args.types else None,
                                         min_free_bytes=int(args.min_free_gb * 1e9),
                                         max_used_bytes=int(args.max_used_gb * 1e9), progress=progress,
                                         stop_file=args.stop_file)
            if counts.pop("stopped", None):
                print("Stopped: stop file %s exists. Remove it and re-run to resume." % args.stop_file)
            if counts.pop("stopped_disk", None):
                print("Stopped: disk limit reached (min free %s GB, max used %s GB). Re-run to resume." % (
                    args.min_free_gb, args.max_used_gb))
            print("Fetched: " + (", ".join("%s=%s" % item for item in sorted(counts.items())) or "nothing to do"))
            _print_quota(adapter)
            return 0 if "failed" not in counts else 1
    print("%s | %s | xml=%s | pdf=%s | pdf_required=%s | xml_sha256=%s | pdf_sha256=%s | %s" % (
        result["publisher_key"], result["work_key"], result["xml_kind"], result["pdf_status"],
        result["pdf_required"], result["xml_sha256"][:12], result["pdf_sha256"][:12], result["title"],
    ))
    return 0


def cmd_probe(args: argparse.Namespace, source: ConfigSource, settings: HarvesterSettings) -> int:
    adapter = publishers.load(args.publisher, source)
    if args.quick:
        from harvester.publishers.elsevier.client import api_url

        url = api_url("content/search/scopus", {"query": 'TITLE-ABS-KEY("elsevier")', "count": 1})
        total = adapter.client.get_json(url).get("search-results", {}).get("opensearch:totalResults")
        print("API test ok: %s matching Scopus records." % total)
        _print_quota(adapter)
        return 0

    from harvester.publishers.elsevier.probe import print_capability_audit, write_capability_audit

    audit = adapter.probe()
    output = args.output or settings.data_dir / ("%s_capability_audit.json" % args.publisher)
    write_capability_audit(audit, output)
    print_capability_audit(audit)
    print("Wrote capability audit to %s" % output)
    return 0


def cmd_journals(args: argparse.Namespace, source: ConfigSource, database: str) -> int:
    with db.connect(database) as conn:
        _seed(conn, args.journals)
        if args.journals_command == "list":
            for row in db.journal_counts(conn):
                print("%s | %s | %s | %s | works=%s | years=%s-%s" % (
                    row["publisher_key"], row["priority"] or "", row["journal_key"], row["title"],
                    row["works"], row["first_year"] or "", row["last_year"] or "",
                ))
            return 0

        if args.journals_command == "import-catalog":
            publisher, journals = parse_publisher_catalog(args.catalog)
            db.upsert_publisher(conn, publisher)
            db.upsert_journals(conn, journals)
            print("Imported %s journals for %s/%s." % (len(journals), publisher.name, publisher.platform))
            return 0

        selected = db.load_journals_from_database(conn, args.publisher, args.priority, args.journal)
        if args.limit:
            selected = selected[: args.limit]
        if args.dry_run:
            for journal in selected:
                print("%s | %s | %s" % (journal.priority, journal.key, journal.title))
            print("Selected journals: %s" % len(selected))
            return 0
        adapter = publishers.load(args.publisher, source)
        matched = unmatched = 0
        for journal in selected:
            result = adapter.enrich(conn, journal, force=args.force)
            conn.commit()
            if result["status"] in {"matched", "already_matched"}:
                matched += 1
            else:
                unmatched += 1
            print("%s | %s | %s | %s" % (journal.key, result["status"], result.get("source_id", ""),
                                         result.get("serial_title", journal.title)))
        print("Enrichment complete: matched=%s unmatched=%s" % (matched, unmatched))
        _print_quota(adapter)
    return 0


def cmd_status(args: argparse.Namespace, source: ConfigSource, settings: HarvesterSettings, database: str) -> int:
    if args.what == "config":
        print("Data directory: %s" % settings.data_dir)
        print("Database: %s" % (database or "not configured"))
        print("Pool: %s" % settings.pool_root)
        for key in publishers.adapters():
            try:
                adapter = publishers.load(key, source)
            except RuntimeError as exc:
                print("%s: not configured (%s)" % (key, exc))
                continue
            s = adapter.settings
            print("%s: api key configured, institutional token %s, %s req/s, timeout %ss, retries %s" % (
                key, "configured" if s.inst_token else "not set", s.max_requests_per_second,
                s.request_timeout_seconds, s.max_retries,
            ))
        return 0

    if args.what == "where":
        return cmd_where(args, settings, database)
    if args.what == "deliveries":
        from harvester.core import c1_client

        with db.connect(database) as conn:
            _seed(conn, args.journals)
            for row in c1_client.summary(conn):
                print("%s | %s | payloads=%s | records=%s | stored=%s | rejected=%s" % (
                    row["publisher_key"], row["status"], row["payloads"], row["records"],
                    row["stored"] or 0, row["rejected"] or 0))
        return 0

    with db.connect(database) as conn:
        _seed(conn, args.journals)
        if args.what == "inventory":
            for row in db.inventory_summary(conn):
                print("%s | %s | %s | works=%s | publisher_id=%s | doi=%s | source_seen=%s/%s | shard=%s" % (
                    row["publisher_key"], row["journal_key"], row["year"], row["works"],
                    row["with_publisher_id"], row["with_doi"],
                    "" if row["source_seen"] is None else row["source_seen"],
                    "" if row["source_total"] is None else row["source_total"],
                    row["shard_status"] or "unknown",
                ))
        elif args.what == "catalog":
            for row in db.catalog_summary(conn):
                print("%s | %s%s | journals=%s | P0=%s P1=%s P2=%s P3=%s | harvestable=%s | works=%s" % (
                    row["publisher_key"], row["publisher_name"],
                    (" / " + row["platform"]) if row["platform"] else "", row["journals"],
                    row["p0"], row["p1"], row["p2"], row["p3"], row["harvestable"], row["works"],
                ))
        else:
            for row in db.download_summary(conn):
                print("%s | xml=%s/%s | pdf=%s required=%s | works=%s" % (
                    row["publisher_key"], row["xml_status"], row["xml_kind"], row["pdf_status"],
                    row["pdf_required"], row["works"],
                ))
    return 0


def cmd_deliver(args: argparse.Namespace, settings: HarvesterSettings, database: str) -> int:
    import importlib
    from importlib.metadata import version

    from harvester.core import c1_client

    adapter_cls = publishers.adapters()[args.publisher]
    build_record = importlib.import_module(
        "harvester.publishers.%s.manifest_record" % args.publisher).build_record
    source = {"publisher": adapter_cls.name, "publisher_key": adapter_cls.key, "channel": "tdm-api",
              "harvester_version": version("harvester")}
    with db.connect(database) as conn:
        _seed(conn, args.journals)
        if not args.poll_only:
            built = c1_client.build_payloads(conn, args.publisher, source, build_record,
                                             limit=args.limit, batch_size=args.batch_size)
            print("Built %d payload(s): %s" % (len(built), ", ".join(built) or "nothing to deliver"))
            if args.build_only:
                return 0
        url = args.grimoire or settings.grimoire_url
        if not url:
            raise SystemExit("No Grimoire configured: set `grimoire_url` or pass --grimoire.")
        client = c1_client.Client(url, settings.grimoire_token)
        if not args.poll_only:
            print("Sent: %s" % (c1_client.send(conn, client, args.publisher) or "nothing"))
        print("Polled: %s" % (c1_client.poll(conn, client, args.publisher) or "nothing in flight"))
        print("Released: %s" % c1_client.release_refs(conn, args.publisher))
    return 0


def cmd_where(args: argparse.Namespace, settings: HarvesterSettings, database: str) -> int:
    """A work's files in the pool, found by work key, PII or DOI."""
    from harvester.core import pool

    if not args.key:
        raise SystemExit("status where needs a work key, PII or DOI.")
    unformatted = "".join(ch for ch in args.key if ch.isalnum())
    with db.connect(database, read_only=True) as conn:
        works = conn.execute(
            "SELECT publisher_key, work_key, journal_key, publication_year, title, xml_kind, download_status "
            "FROM works WHERE work_key = ? OR work_key = ? OR publisher_id = ? OR lower(doi) = lower(?)",
            (args.key, unformatted, unformatted, args.key),
        ).fetchall()
        if not works:
            print("No work matches %s." % args.key)
            return 1
        for w in works:
            print("%s | %s | %s %s | xml=%s | %s | %s" % (
                w["publisher_key"], w["work_key"], w["journal_key"], w["publication_year"],
                w["xml_kind"], w["download_status"], w["title"] or ""))
            for o in conn.execute(
                "SELECT role, sha256, size_bytes FROM objects WHERE publisher_key = ? AND work_key = ? ORDER BY role",
                (w["publisher_key"], w["work_key"]),
            ).fetchall():
                path = pool.path_for(settings.pool_root, o["sha256"])
                print("  %s | %s bytes | %s%s" % (o["role"], o["size_bytes"], path, "" if path.exists() else " (missing)"))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    source = ConfigSource.load(args.config, args.env_file)
    settings = HarvesterSettings.load(source)
    database = args.db or settings.database

    if args.command == "inventory":
        return cmd_inventory(args, source, database)
    if args.command == "fetch":
        return cmd_fetch(args, source, settings, database)
    if args.command == "probe":
        return cmd_probe(args, source, settings)
    if args.command == "journals":
        return cmd_journals(args, source, database)
    if args.command == "deliver":
        return cmd_deliver(args, settings, database)
    return cmd_status(args, source, settings, database)


if __name__ == "__main__":
    raise SystemExit(main())
