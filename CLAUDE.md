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
- **D48**: the Elsevier adapter uses plain `requests`; elsapy is dropped.
- **D49**: the Elsevier inventory comes from ScienceDirect's Article Metadata API, per journal
  and year. Scopus supplies catalog data and citation counts. Works are keyed by the
  unformatted PII. Scopus Search pages by cursor, never by `start` offsets (offsets lose works).
- **D50**: fetch always gets the full PDF (Object Retrieval), plus the article XML of whatever
  kind exists, recording the kind (`structured`, `raw`, `partial`, `metadata_only`, `none`).
  The PDF is kept even beside structured XML, as OCR ground truth.
- **D45**: first targets are Progress in Nuclear Energy (6,330 articles), Annals of Nuclear Energy
  (12,686) and Nuclear Engineering and Design (17,854).

## Current milestone: H0 · Port the prototype (gate: `human`)

`prototype/elsevier_access/` is the May 2026 prototype, imported unchanged. H0 moves it into the
target layout **with no new features**:

```
harvester/
  core/          config, rate limiter, retry, scheduler, pool, db, c1_client, file_server
  publishers/
    base.py      Publisher protocol: inventory(journal, year) · fetch(work) · probe()
    elsevier/    client (elsapy), scopus_inventory, article_retrieval, xml_classify, probe
  roles/edge/    SFTP intake, package check, "what is ready?" endpoint
  cli.py         harvester inventory | fetch | deliver | probe --publisher <name> ...
```

Module mapping (from R1):

| Prototype module | Destination |
| --- | --- |
| `client.py` | rate limiter → `core/`; elsapy wrapper → `publishers/elsevier/` |
| `harvest.py` (1,342 lines) | split into `cli.py`, `scopus_inventory`, `article_retrieval` |
| `inventory.py` | schema → `core/db`, with `publisher_key` on every row; XML classification → `publishers/elsevier/xml_classify` |
| `capabilities.py` | → `publishers/elsevier/probe`, behind a generic `harvester probe` |
| `epub_tei.py`, `tei_html.py` | **leave Harvester** (parsing). Don't port them; leave them in `prototype/` and note them for Grimoire's extraction service |

H0 is done when all of these hold (write them as tests first):

1. `harvester inventory --publisher elsevier --journal <key> --year <y>` runs for the three target
   journals and reproduces the prototype's article counts for them (compare against the prototype
   inventory, below).
2. A test fails if any module imports `grimoire`.
3. Secrets come only from config or the environment. A test checks that no config file in the repo
   contains a non-placeholder key or token.
4. `core/`, `publishers/base.py` and `publishers/elsevier/` exist per the layout, and the prototype's
   behaviour is unchanged (same API calls, same rate limit, same DB rows modulo the new column).
5. `prototype/` is deleted at the end of H0, except `epub_tei.py` and `tei_html.py`, which move to
   `attic/` with a note pointing at Grimoire's extraction service (D35).

**Database and files (done after H0, approved by Rodrigo):** Postgres per D51, in the `harvester`
schema of the enclave database; files in the shared pool per D52 (`core/pool.py`). The cluster is
run as an ordinary user with `deploy/postgres/cluster.sh` (binaries from the `pgserver` wheel, since
this machine has no root and rootless containers don't work). `deploy/postgres/enclave.sql` sets up
roles, schemas and `pool.refs`, and moves to grimoire-contracts at H2. Ask before changing the data
model (same rule as Grimoire).

**Not in H0:** the C1 client, the file server, the scheduler, the edge role, a second
publisher. Those are H1 and later.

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
2. Oracle checks first: write the H0 acceptance tests before porting.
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
