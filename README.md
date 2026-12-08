# Harvester

Harvester acquires scholarly literature from publishers (TDM APIs, SFTP deliveries) and hands it to
[Grimoire](https://github.com/deOliveira-R/grimoire) through contract C1, the Payload API.

It is a plain, unattended server: publisher adapters, an inventory (Postgres), a scheduler, the
enclave's shared content-addressed file pool and a C1 client. It never parses, OCRs or embeds; Grimoire does that.

Design and milestones: Grimoire's v2 plan, region R1 (`.claude/plans/v2-living-plan.md` in the
Grimoire repo). The C1 schemas, fixtures and conformance suite come from Grimoire's
`grimoire-contracts` package.

## Status

Milestone H0 (port the May 2026 Elsevier prototype) is done; the inventory runs on Postgres and files go to
the enclave's shared pool. Next is H1, the C1 contract draft with Grimoire. The layout:

```
harvester/
  core/          config, http (rate limiter + retry), db (Postgres), pool, catalog
  publishers/
    base.py      Publisher protocol: inventory(journal, year) · fetch(work) · probe()
    elsevier/    client, scopus_inventory, sciencedirect_inventory, article_retrieval, xml_classify, probe
  cli.py
deploy/postgres/ enclave.sql (roles, schemas, pool.refs) and cluster.sh (a user-run cluster)
attic/           the prototype's EPUB/TEI parsers, bound for Grimoire's extraction service
```

H1 (the C1 contract) is approved. The C1 client (`harvester deliver`) is built in H2 against
Grimoire's mock; the scheduler, the HTTPS file server and the edge role come later.

## Run

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'
pytest                       # offline tests (start a throwaway Postgres cluster)
deploy/postgres/cluster.sh init /path/to/cluster enclave   # once per enclave
# config/harvester.json: "database": "host=/path/to/cluster/run dbname=enclave user=harvester",
#                        "pool_root": "/path/to/pool"
harvester status config      # which credentials are set (never prints them)
harvester inventory --publisher elsevier --journal progress-in-nuclear-energy --all-years
harvester inventory --publisher elsevier --source scopus --all-journals --priority P0 --whole-journal
harvester fetch --publisher elsevier --pii "S0149-1970(02)00098-7"
harvester fetch --publisher elsevier --journal progress-in-nuclear-energy --year 2024 --limit 10
harvester status downloads
harvester deliver --publisher elsevier --limit 100   # C1: build, send, poll, release refs
harvester status deliveries
harvester probe --publisher elsevier --quick
```

**Elsevier.** The inventory comes from ScienceDirect's Article Metadata API by default: it lists
what ScienceDirect holds, which is what can be fetched. `--source scopus` uses Scopus Search, as
the prototype did. For every work, `fetch` gets:

- the article XML, of whatever kind exists, classified as `structured` (sectioned body), `raw`
  (the whole text in one unsectioned block, typical of scanned-era articles), `partial`,
  `metadata_only`, or `none` when there is no XML;
- the PDF, always, from Object Retrieval. For raw or missing XML it is the text source. For
  structured XML it is kept as a reference for evaluating and training OCR.

A PDF is about 2 MB, so a whole journal is gigabytes. Run bulk fetches where publisher content
may be stored (D37), not on a personal machine.

Credentials come from the environment, a `.env` file (`ELSEVIER_API_KEY`, `ELSEVIER_INST_TOKEN`)
or the site config (`config/harvester.example.json` shows the shape). `config/journals.json` is the
journal seed; a site's publisher catalog is imported with `harvester journals import-catalog` and
stays out of the repo.

The live acceptance test compares a fresh inventory with the prototype's:

```bash
HARVESTER_PROTOTYPE_DB=/path/to/articles.sqlite pytest -m live -s
```

## Secrets and data

API keys, institutional tokens and site settings come from config or the environment, never from
this repo. Harvested data, the pool and logs are git-ignored.

## Licence

MIT
