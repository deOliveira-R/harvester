"""One-off: move H0's SQLite inventory into the enclave database, and its files into the pool.

H0 kept files at `<data_dir>/elsevier/<journal>/<year>/<pii>/{article.xml,main.pdf}` and
the inventory in SQLite. D51/D52 put the inventory in the `harvester` schema and the
files in the shared pool, named by sha256. This script, run with the fetch stopped:

    copy      copy every SQLite row into harvester.* (objects without local_path);
              row counts must match per table
    link      for each object: hash the old file, check it equals the recorded sha256,
              hard-link it to {pool}/{ab}/{cd}/{sha256} and take Harvester's pool ref.
              Any mismatch or missing file stops the script; nothing is deleted
    verify    re-hash every object's file from its pool path; count refs
    cleanup   only after verify passes: delete the old per-work tree (and any files no
              object row names, which belong to works that are still pending)

    python scripts/migrate_sqlite_to_pool.py --sqlite FILE copy
    python scripts/migrate_sqlite_to_pool.py --sqlite FILE link
    python scripts/migrate_sqlite_to_pool.py verify
    python scripts/migrate_sqlite_to_pool.py --old-root DIR cleanup [--yes]

The database and pool come from the site config, as for the CLI. The SQLite file is
opened read-only and never changed; until cleanup it, with the old tree, is the rollback.
"""

import argparse
import os
import shutil
import sqlite3
import sys
from pathlib import Path

from harvester.core import db, pool
from harvester.core.config import ConfigSource, HarvesterSettings

TABLES = ["publishers", "journals", "works", "inventory_shards", "requests", "objects"]
DROPPED = {"objects": {"local_path"}}  # D52: the path follows from the sha256


def _sqlite(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def cmd_copy(old: sqlite3.Connection, conn) -> int:
    db.initialize(conn)
    for table in TABLES:
        if conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]:
            print("harvester.%s is not empty; copy runs once, into an empty schema." % table, file=sys.stderr)
            return 1
    for table in TABLES:
        columns = [r["name"] for r in old.execute("PRAGMA table_info(%s)" % table)
                   if r["name"] not in DROPPED.get(table, set())]
        sql = "INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(columns), ", ".join("%s" for _ in columns))
        rows = old.execute("SELECT %s FROM %s" % (", ".join(columns), table))
        with conn.raw.cursor() as cur:
            while batch := rows.fetchmany(5000):
                cur.executemany(sql, [tuple(r) for r in batch])
        if "id" in columns:  # identity columns continue after the copied ids
            conn.execute("SELECT setval(pg_get_serial_sequence('%s', 'id'), COALESCE(MAX(id), 1)) FROM %s"
                         % (table, table))
        expected = old.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        got = conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        print("%s: %d rows%s" % (table, got, "" if got == expected else " (SQLite has %d)" % expected))
        if got != expected:
            conn.rollback()
            return 1
    conn.commit()
    return 0


def cmd_link(old: sqlite3.Connection, conn, pool_root: Path) -> int:
    """Hard-link every object's file into the pool, after checking its hash."""
    objects = old.execute("SELECT publisher_key, work_key, role, local_path, sha256 FROM objects").fetchall()
    linked = present = 0
    for i, o in enumerate(objects, 1):
        src = Path(o["local_path"])
        target = pool.path_for(pool_root, o["sha256"])
        if not src.exists():
            print("Missing file for %s/%s: %s" % (o["work_key"], o["role"], src), file=sys.stderr)
            return 1
        actual = pool.sha256_of(src)
        if actual != o["sha256"]:
            print("Hash mismatch for %s: recorded %s, file %s" % (src, o["sha256"], actual), file=sys.stderr)
            return 1
        if target.exists():
            if not os.path.samefile(src, target) and pool.sha256_of(target) != actual:
                print("Pool file %s does not match its name" % target, file=sys.stderr)
                return 1
            present += 1
        else:
            pool._makedirs(target.parent)
            os.link(src, target)
            os.chmod(target, pool.FILE_MODE)
            linked += 1
        conn.execute("INSERT INTO pool.refs (sha256, ref_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                     (o["sha256"], db.object_ref_id(o["publisher_key"], o["work_key"], o["role"])))
        if i % 1000 == 0:
            conn.commit()
            print("%d/%d checked" % (i, len(objects)), flush=True)
    conn.commit()
    print("Linked %d files into the pool (%d already there); %d refs held." % (
        linked, present, conn.execute("SELECT COUNT(*) FROM pool.refs WHERE owner = current_user").fetchone()[0]))
    return 0


def cmd_verify(conn, pool_root: Path) -> int:
    objects = conn.execute("SELECT publisher_key, work_key, role, sha256 FROM objects").fetchall()
    refs = {(r["sha256"], r["ref_id"]) for r in conn.execute(
        "SELECT sha256, ref_id FROM pool.refs WHERE owner = current_user")}
    bad = []
    for o in objects:
        path = pool.path_for(pool_root, o["sha256"])
        if not path.exists() or pool.sha256_of(path) != o["sha256"]:
            bad.append(("file", o["work_key"], o["role"]))
        if (o["sha256"], db.object_ref_id(o["publisher_key"], o["work_key"], o["role"])) not in refs:
            bad.append(("ref", o["work_key"], o["role"]))
    complete_without = conn.execute(
        "SELECT COUNT(*) FROM works w WHERE download_status = 'complete' AND NOT EXISTS "
        "(SELECT 1 FROM objects o WHERE o.publisher_key = w.publisher_key AND o.work_key = w.work_key "
        "AND o.role = 'fulltext_pdf')").fetchone()[0]
    print("%d objects, %d refs, %d problems, %d complete works without a PDF object" % (
        len(objects), len(refs), len(bad), complete_without))
    for item in bad[:10]:
        print("  %s %s %s" % item, file=sys.stderr)
    return 1 if bad or complete_without else 0


def cmd_cleanup(conn, pool_root: Path, old_root: Path, yes: bool) -> int:
    if cmd_verify(conn, pool_root):
        print("Verify failed; nothing deleted.", file=sys.stderr)
        return 1
    tree = old_root / "elsevier"
    if not yes:
        print("Would delete %s. Re-run with --yes." % tree)
        return 0
    shutil.rmtree(tree)
    print("Deleted %s." % tree)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["copy", "link", "verify", "cleanup"])
    parser.add_argument("--sqlite", type=Path, help="H0's SQLite inventory (copy, link).")
    parser.add_argument("--old-root", type=Path, help="H0's data_dir, holding elsevier/... (cleanup).")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    if args.command in ("copy", "link") and not args.sqlite:
        parser.error("%s needs --sqlite" % args.command)
    if args.command == "cleanup" and not args.old_root:
        parser.error("cleanup needs --old-root")
    settings = HarvesterSettings.load(ConfigSource.load())
    with db.connect(settings.database) as conn:
        if args.command == "copy":
            return cmd_copy(_sqlite(args.sqlite), conn)
        if args.command == "link":
            return cmd_link(_sqlite(args.sqlite), conn, settings.pool_root)
        if args.command == "verify":
            return cmd_verify(conn, settings.pool_root)
        return cmd_cleanup(conn, settings.pool_root, args.old_root, args.yes)


if __name__ == "__main__":
    raise SystemExit(main())
