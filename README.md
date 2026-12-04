# Harvester

Harvester acquires scholarly literature from publishers (TDM APIs, SFTP deliveries) and hands it to
[Grimoire](https://github.com/deOliveira-R/grimoire) through contract C1, the Payload API.

It is a plain, unattended server: publisher adapters, an inventory, a scheduler, a staging store and
a C1 client. It never parses, OCRs or embeds; Grimoire does that.

Design and milestones: Grimoire's v2 plan, region R1 (`.claude/plans/v2-living-plan.md` in the
Grimoire repo). The C1 schemas, fixtures and conformance suite come from Grimoire's
`grimoire-contracts` package.

## Status

Milestone H0 (port the May 2026 Elsevier prototype, no new features) is in review. The layout:

```
harvester/
  core/          config, http (rate limiter + retry), db, staging, catalog
  publishers/
    base.py      Publisher protocol: inventory(journal, year) · fetch(work) · probe()
    elsevier/    client, scopus_inventory, article_retrieval, xml_classify, probe
  cli.py
attic/           the prototype's EPUB/TEI parsers, bound for Grimoire's extraction service
```

The scheduler, C1 client, file server and the edge role arrive in H1 and later.

## Run

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'
pytest                       # offline tests
harvester status config      # which credentials are set (never prints them)
harvester inventory --publisher elsevier --journal progress-in-nuclear-energy --year 2003
harvester inventory --publisher elsevier --all-journals --priority P0 --whole-journal
harvester fetch --publisher elsevier --pii "S0149-1970(02)00098-7"
harvester probe --publisher elsevier --quick
```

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
this repo. Harvested data, staging and logs are git-ignored.

## Licence

MIT
