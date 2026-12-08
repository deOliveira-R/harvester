# Harvester — working notes for Claude Code

Harvester acquires scholarly literature from publishers and hands it to Grimoire through contract C1,
the Payload API. It is a plain, unattended server: publisher adapters, an inventory, a scheduler, a
shared file pool, a C1 client and a small file server. **It never parses, OCRs or embeds anything**;
Grimoire and its extraction service do that.

## Where the design lives

- **Grimoire's v2 plan is authoritative**: `~/grimoire/.claude/plans/v2-living-plan.md`,
  region R1 (and the decision log in its Overview). Read R1 before writing code.
- `docs/plan-r1.md` is a copy of R1 for convenience. If the two disagree, the Grimoire plan wins.
- Changes to C1 (the Payload API, manifest schema, fixtures) are made in the Grimoire repo, under
  `contracts/payload/v1/`, never here. Harvester consumes them as the `grimoire-contracts` package
  once it exists (milestone H2). Until then, code against the manifest example and field rules in R1.

## Decisions Harvester depends on (summary; see the Grimoire plan for the full rows)

- **D33**: Harvester lives in this repo. `contracts/` stays in Grimoire's repo.
- **D34** (what remains of it): Harvester never parses. Its one content judgement is classifying
  fetched XML as `structured`, `raw`, `partial` or `metadata_only`.
- **D51**: one Postgres server, schemas `harvester` (ours), `grimoire` (no access), `c1` (versioned
  views we own; Grimoire's only read path into our data) and `pool` (`refs`, RLS by owner).
- **D52**: one content-addressed pool per enclave, `{root}/{ab}/{cd}/{sha256}`, written via
  tmp → fsync → hash → rename. Harvester and Grimoire each hold refs; only the GC deletes files
  (zero refs, no in-flight delivery, 24 h grace).
- **D53**: C1 file URIs are `pool://<sha256>` inside an enclave, `https://` otherwise. Re-delivering a
  file Grimoire already references gives `duplicate` and adds no ref.
- **D54** (supersedes D23): `harvester-grimoire` inside, beside Grimoire (only it touches the pool and
  Postgres); `harvester-dmz` optional, outside. The inside always pulls from the DMZ, which is
  harvester-dmz with notify, harvester-dmz poll-only, or a bare SFTP drop (poll, done-marker). The
  DMZ never sees the pool and holds content only until it's verified and fetched.
- **D24**: each publisher is a small adapter over a shared base. Elsevier first. A config-only
  generic adapter is decided after the second publisher.
- **D4** (refined by D52): Harvester drops its pool ref once every delivery referencing the file
  has a terminal status.
- **D37**: publisher content stays inside the institution's network. Nothing harvested goes to a
  personal machine or a public place, including this repo.
- **D38**: TDM rights are settled with the publishers (the institutional token has data-mining
  authority). Don't re-litigate them; respect the rate limits.
- **D56**: a licence is metadata, never a gate. The site's research library agrees TDM terms;
  Harvester never refuses to fetch or deliver because a licence is missing or unknown, and gives
  no legal advice. `source.license_id` is sent when known and omitted otherwise.
- **D48**: the Elsevier adapter uses plain `requests`; elsapy is dropped.
- **D49**: the Elsevier inventory comes from ScienceDirect's Article Metadata API, per journal
  and year. Scopus supplies catalog data and citation counts. Works are keyed by the
  unformatted PII. Scopus Search pages by cursor, never by `start` offsets (offsets lose works).
- **D50**: fetch always gets the full PDF (Object Retrieval), plus the article XML of whatever
  kind exists, recording the kind (`structured`, `raw`, `partial`, `metadata_only`, `none`).
  The PDF is kept even beside structured XML, as OCR ground truth.
- **D45**: first targets are Progress in Nuclear Energy (6,330 articles), Annals of Nuclear Energy
  (12,686) and Nuclear Engineering and Design (17,854).

## Milestones

**H0 · Port the prototype: done** (closed by Rodrigo, 2026-12-04). The May 2026 `elsevier_access`
prototype is ported into `core/` and `publishers/elsevier/`; its five acceptance criteria hold
(live counts reproduce the prototype's, a test forbids importing `grimoire`, a secret scan covers
the config files, the layout exists, `prototype/` is gone and the two parsers are in `attic/`).
Since then: the ScienceDirect inventory and the PDF-plus-any-XML fetch (D49, D50), then Postgres and
the shared pool (D51, D52), with the SQLite inventory migrated and removed.

```
harvester/
  core/          config, http (rate limiter + retry), db (Postgres), pool, catalog
  publishers/
    base.py      Publisher protocol: inventory(journal, year) · fetch(work) · probe()
    elsevier/    client, scopus_inventory, sciencedirect_inventory, article_retrieval, xml_classify, probe
  cli.py         harvester inventory | fetch | probe | journals | status
deploy/postgres/ enclave.sql (roles, schemas, pool.refs) · cluster.sh (a user-run cluster)
```

The cluster runs as an ordinary user with `deploy/postgres/cluster.sh` (binaries from the
`pgserver` wheel: this machine has no root and rootless containers don't work).
`deploy/postgres/enclave.sql` moves to grimoire-contracts at H2. Ask before changing the data model
(same rule as Grimoire).

**H1 · Contract draft: done** (approved by Rodrigo, 2026-12-07). C1 v1 is frozen as
`c1-v1.0-draft` in the Grimoire repo, `contracts/payload/v1/`: `openapi.yaml`,
`manifest.schema.json`, 14 synthetic fixtures with `expected.json`, and the conformance suite.
Harvester drafted the schema and fixtures, Grimoire the OpenAPI and suite (D55, D56).
`c1.works_v1` (in `core/db.py`) is Grimoire's read path into the inventory.

**H2 · Kit: done** (approved by Rodrigo, 2026-12-08). `grimoire-contracts` 1.0.1 (pinned in
`pyproject.toml`) supplies the schema, `validate_manifest`, the pool rules (`core/pool.py` only
re-exports them) and the mock Grimoire. Harvester's C1 client is `core/c1_client.py` with
`publishers/elsevier/manifest_record.py`: `harvester deliver` builds, sends, polls and releases
pool refs; `deliveries` and `delivery_records` are its ledger. CI runs the offline suite on push.

**Next: H3** is Grimoire's (`/api/ingest/v1` on Postgres, after S1). Harvester's first real
delivery (`harvester deliver --limit 10`) waits for that endpoint; the Grimoire session will give
the URL and token. Not yet: the scheduler, the HTTPS file server, the DMZ role, a second
publisher.

## Real data on this machine (not in the repo)

- Prototype inventory (6 GB SQLite, ~1.38M Elsevier articles across 72 journals, read-only):
  `~/imports/elsevier_access_zip/extracted/elsevier_access/data/inventory/articles.sqlite`.
  Open it with `?mode=ro`. Also there: `data/inventory/audits/` (capability audit, extraction
  bake-off) and two downloaded articles under `data/elsevier/`.
- Credentials: the prototype's `.env` (Elsevier API key and institutional token) is only inside
  the zip, `~/imports/elsevier_access_zip/elsevier_access.zip`, member `elsevier_access/.env`. A
  copy is extracted to this repo's root as `.env` (git-ignored, mode 600), where the CLI reads it.
  Recreate it with `unzip -p <zip> elsevier_access/.env > .env`. Never print values, never commit
  them, never send them anywhere but Elsevier's API.
- `/home` has only a few GB free. Don't copy the inventory; read it in place.

## Rules

1. Read R1 in the Grimoire plan before writing code.
2. Oracle checks first: write a milestone's acceptance tests before its code.
3. Bias toward deletion; no speculative modules. No features beyond the current milestone.
4. Ask Rodrigo before changing the data model.
5. Site names, hostnames and personal details stay out of tracked files: this repo is public
   (or will be). Use generic wording, as the prototype import did.
6. Commit as `deOliveira-R <deOliveira-R@users.noreply.github.com>` (set in this repo's git config).

## Working with the Grimoire session

A Claude Code session usually runs in `~/grimoire` at the same time. Use `ListAgents` to
find it and `SendMessage` to ask it something, e.g. about C1, the manifest, or a plan decision.
Contract changes are proposed to that session, and land in the Grimoire repo.

## Run

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'
pytest                                        # offline; starts a throwaway Postgres cluster in /tmp
HARVESTER_PROTOTYPE_DB=~/imports/elsevier_access_zip/extracted/elsevier_access/data/inventory/articles.sqlite \
  pytest -m live -s                           # criterion 1, ~6 min at 1 req/s
deploy/postgres/cluster.sh start <cluster dir> # after a reboot: the site cluster (path in config/harvester.json)
harvester status where <pii>                  # a work's files in the pool
```

A running batch fetch stops cleanly between works when its `--stop-file` appears.

**Host dependencies:** `deploy/machine-requirements.md` lists everything Harvester needs from the
machine beyond the virtualenv (Postgres, services, accounts, disk). Add to it whenever a new host
need appears; Rodrigo will hand it to IT for a formal install once the setup is stable.
