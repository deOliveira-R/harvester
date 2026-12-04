# Harvester

Harvester acquires scholarly literature from publishers (TDM APIs, SFTP deliveries) and hands it to
[Grimoire](https://github.com/deOliveira-R/grimoire) through contract C1, the Payload API.

It is a plain, unattended server: publisher adapters, an inventory, a scheduler, a staging store and
a C1 client. It never parses, OCRs or embeds; Grimoire does that.

Design and milestones: Grimoire's v2 plan, region R1 (`.claude/plans/v2-living-plan.md` in the
Grimoire repo). The C1 schemas, fixtures and conformance suite come from Grimoire's
`grimoire-contracts` package.

## Status

`prototype/` is the May 2026 Elsevier prototype (`elsevier_access`), imported unchanged except for
removing site names. Milestone H0 moves it into the target layout:

```
harvester/
  core/          config, rate limiter, retry, scheduler, staging, db, c1_client, file_server
  publishers/
    base.py      Publisher protocol: inventory(journal, year) · fetch(work) · probe()
    elsevier/    client (elsapy), scopus_inventory, article_retrieval, xml_classify, probe
  roles/edge/    SFTP intake, package check, "what is ready?" endpoint
  cli.py
```

## Secrets and data

API keys, institutional tokens and site settings come from config or the environment, never from
this repo. Harvested data, staging and logs are git-ignored.

## Licence

MIT
