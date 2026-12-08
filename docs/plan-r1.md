# R1 · Harvester interface (copy)

> Copied from Grimoire's v2 plan (`.claude/plans/v2-living-plan.md`, commit 2c8d129), region R1. **The Grimoire plan is authoritative**: if this copy and it disagree, the Grimoire plan wins. Decisions cited as Dnn are in that plan's decision log; the ones Harvester depends on are summarised in this repo's CLAUDE.md. The C1 files themselves (OpenAPI, manifest schema, fixtures, conformance suite) are in the Grimoire repo under `contracts/` (package `grimoire-contracts`, import `grimoire_contracts`).

Harvester acquires literature from publishers and hands it to Grimoire through contract C1, the Payload API. This section defines C1, its conformance kit, and Harvester's own design as far as Grimoire depends on it. Harvester's code lives in its own repo (D33).

### Boundary

| Concern | Harvester | Grimoire |
| --- | --- | --- |
| Publisher credentials, TDM API clients, SFTP intake | owns | never sees |
| Rate limits, retries against publishers, schedules | owns | — |
| Inventory of what each publisher has, and its entitlement | owns | — |
| Classifying fetched XML (structured / raw / partial / metadata-only) | owns | stores the result |
| Grouping deliveries into payloads, writing manifests | owns | validates |
| Temporary storage until acknowledged | owns | — |
| Permanent storage, dedup, identification, parsing, OCR, embedding | — | owns |
| Deciding whether a record is new, a duplicate or a new version | — | owns, and reports back |
| Licence of each file (metadata, D56) | records `license_id` | stores and shows it; never gates on it |

Harvester never writes to Grimoire's database or file store, and Grimoire never calls publishers. On the NAS there is no Harvester. The local ingest paths (`grimoire ingest`, Zotero import, a future upload form) build the same manifest internally and go through the same code.

### Harvester design

Harvester is a plain, unattended server: a scheduler, publisher adapters, a staging store, a C1 client and a small file server (D34). It does no parsing.

**Roles (D54).** One image, two roles. Only `harvester-grimoire` speaks C1, and only it touches the pool and Postgres.

| Role | Where it runs | What it does |
| --- | --- | --- |
| `harvester-grimoire` | inside the enclave, beside Grimoire | runs publisher adapters, pulls from the DMZ if there is one, writes files into the shared pool, speaks C1 |
| `harvester-dmz` (optional) | outside, on a DMZ host | receives pushed deliveries (SFTP or a listener); checks each package is complete; holds it until harvester-grimoire has fetched and verified it |

A DMZ exists only when someone must push to us. Publishers we can pull from directly need none. The DMZ never sees the pool, and holds publisher content only until harvester-grimoire has it (invariant 14, D37).

**DMZ to enclave handoff.** harvester-grimoire always pulls, by rsync or SFTP over SSH. The DMZ back end is one of:

| Back end | How harvester-grimoire learns a package is ready | How completeness is known | Connections the firewall must allow |
| --- | --- | --- | --- |
| (i) harvester-dmz, `notify` | a short "package ready" message, plus a long-interval poll in case one is lost | harvester-dmz checks the package | enclave → DMZ (SSH, HTTPS), plus one HTTPS endpoint DMZ → enclave |
| (ii) harvester-dmz, `poll` (default) | asks the DMZ every `handoff.poll_interval` | harvester-dmz checks the package | enclave → DMZ (SSH, HTTPS) |
| (iii) bare SFTP drop | polls the drop | a done-marker agreed with the sender; "unchanged for N minutes" is a fallback, logged whenever used | enclave → DMZ (SSH); harvester-grimoire needs write access to remove verified packages |

After fetching, harvester-grimoire checks the hashes, then marks the package received (i, ii) or removes it from the drop (iii). The DMZ never holds credentials for the inside network.

**Database (D51).** One Postgres server per enclave, shared with Grimoire, with four schemas and separate roles:

- `harvester`: written only by the harvester role. Tables below.
- `grimoire`: written only by the grimoire role; the harvester role has no access.
- `c1`: versioned views over Harvester's data (`c1.works_v1`, …), owned by Harvester and part of contract C1. Grimoire's only grant on Harvester data is SELECT on `c1`; it never reads `harvester.*`.
- `pool`: `refs(sha256, owner, ref_id)`. Each role inserts and deletes only its own rows (row-level security).

harvester-dmz never connects to this server; it keeps a local store of its own.

`harvester` schema tables, mapped from the prototype:

| Table | Holds | From the prototype |
| --- | --- | --- |
| `publishers`, `journals` | catalog: priority (P0–P2), ISSNs, start year, enabled flag, RAG-use note | same tables |
| `works` | one row per publisher record: identifiers, CSL-JSON metadata, inventory status, entitlement status, XML kind | `articles`; Elsevier-only columns move to a `publisher_data` JSON column |
| `objects` | fetched files: sha256, role, media type, size (the path follows from the sha256, D52) | `article_assets` |
| `requests` | every publisher call, with status and quota headers | `request_log` |
| `inventory_shards` | resumable inventory progress per journal and year | same |
| `deliveries` | C1 payloads sent: manifest, status, per-record outcomes from Grimoire | new |

**Files (D52).** Harvester writes fetched files straight into the enclave's shared content-addressed pool, `{root}/{ab}/{cd}/{sha256}`, and records a ref in `pool.refs`.

- **Writes:** to `{root}/tmp/<uuid>`, then fsync, hash and rename into place. If the target already exists, the bytes are identical.
- **Delivery moves no bytes:** the manifest names `pool://<sha256>` (D53), Grimoire verifies the hash in place and adds its own ref.
- **Harvester drops its ref** once every delivery referencing the file has a terminal outcome (D4).
- **Deletion:** a GC worker is the only deleter. A file goes only when its sha256 has zero refs, no non-terminal delivery references it, and it has been unreferenced for at least 24 h.
- **Permissions:** service users share a group; directories are setgid 2775.

The path function and write rule live in `grimoire-contracts`, so both sides compute them identically.

**Code layout, reorganising the prototype:**

```
harvester/
  core/          config, rate limiter, retry, scheduler, staging, db, c1_client, file_server
  publishers/
    base.py      Publisher protocol: inventory(journal, year) · fetch(work) · probe()
    elsevier/    client (requests), sd_inventory, scopus_catalog, article_retrieval, xml_classify, probe
  roles/edge/    SFTP intake, package check, "what is ready?" endpoint
  cli.py         harvester inventory | fetch | deliver | probe --publisher <name> ...
```

Where the prototype's modules go:

| Prototype module | Destination |
| --- | --- |
| `client.py` | rate limiter → `core/`; HTTP client → `elsevier/`, on plain `requests` (D48) |
| `harvest.py` (1,342 lines) | split into `cli.py`, inventory (ScienceDirect, D49), Scopus catalog enrichment and `article_retrieval` |
| `inventory.py` | schema → `core/db`, with `publisher_key` on every row; XML classification → `elsevier/xml_classify` |
| `capabilities.py` | → `elsevier/probe`, behind a generic `harvester probe` command |
| `epub_tei.py`, `tei_html.py`, bake-off outputs | **leave Harvester**: to the extraction service (D35) and Grimoire's parser test set |

**Publisher adapters (D24).** Each publisher is a small class over the shared base. The base handles auth headers, rate limits, paging, retries and staging. Keys and tokens come from site config and never enter the repo.

Elsevier comes first:

- ScienceDirect and Scopus are one adapter, using the same API key and institutional token.
- **Inventory** comes from ScienceDirect's Article Metadata API, per journal and year. Scopus supplies catalog data and citation counts (D49).
- **Fetch** takes the full PDF for every work, plus the article XML of whatever kind exists, with the kind recorded (D50).
- **Keys:** works are keyed by the unformatted PII (e.g. `S0149197002000987`), never the formatted form (`S0149-1970(02)00098-7`).
- The May 2026 capability audit got HTTP 200 from every retrieval API (Scopus Search, Abstract, Serial Title, ScienceDirect Search, Article Metadata, Article Retrieval in XML, text, JSON, PDF and page PNG, Object Retrieval).
- Hosting-permission and entitlement endpoints returned 403.

Whether a config file alone can describe a publisher is decided once a second publisher exists.

### Contract C1 · Payload API

Harvester announces a payload. Grimoire pulls the files, verifies them and reports an outcome per record. Harvester deletes its copy only after a terminal status. Base path: `/api/ingest/v1`.

| Method and path | Caller | Purpose | Success | Errors |
| --- | --- | --- | --- | --- |
| `POST /payloads` | Harvester | announce a payload with its manifest | `202` with `payload_id`, `status`, `status_url`; `200` if the same ID and an identical manifest were already sent | `400` malformed JSON, `422` schema-invalid, `409` same ID with a different manifest, `413` too large, `401` |
| `GET /payloads/{payload_id}` | Harvester | status and per-record outcomes | `200` | `404` |
| `GET /payloads?status=&since=&cursor=` | Harvester | list payloads for reconciliation | `200`, paged | `400` |
| `POST /payloads/{payload_id}/retry` | Harvester or operator | re-fetch after Harvester fixed a file | `202` | `409` if already `stored` |

**Payload status.** Two working states and three terminal states:

| Status | Kind | Meaning |
| --- | --- | --- |
| `received` | working | manifest accepted, fetching not started |
| `fetching` | working | files being fetched and verified |
| `stored` | terminal | every record ended `created`, `merged`, `new_version`, `duplicate` or `attached` |
| `partially_stored` | terminal | at least one record `rejected`, at least one not |
| `rejected` | terminal | every record `rejected`, or the manifest failed after acceptance |

`POST /retry` moves `partially_stored` or `rejected` back to `fetching`, for the failed records only.

**Status response:**

```json
{
  "payload_id": "elsevier-tdm-2026-10-14-000123",
  "status": "partially_stored",
  "received_at": "2026-10-14T18:03:00Z",
  "finished_at": "2026-10-14T18:05:41Z",
  "records": [
    {"record_id": "r1", "outcome": "created", "item_id": "0192f1c2-…"},
    {"record_id": "r2", "outcome": "new_version", "item_id": "0192a7e0-…"},
    {"record_id": "r3", "outcome": "duplicate", "item_id": "0191ff03-…"},
    {"record_id": "r4", "outcome": "rejected", "error": {"code": "hash_mismatch", "message": "…"}}
  ]
}
```

**Record outcomes:**

| Outcome | Meaning |
| --- | --- |
| `created` | new item |
| `merged` | added to an existing item |
| `new_version` | new file for an existing item, e.g. a correction |
| `duplicate` | identical file already stored; nothing changed |
| `attached` | a notice (correction, retraction, withdrawal) applied to its target work (D55) |
| `rejected` | with an error code |

These outcomes are the ledger for invariant 1 (D30).

**Optional callback.** If the manifest carries `callback_url`, Grimoire POSTs `{payload_id, status, at}` there on every status change. Polling stays authoritative; a missed callback must never lose data.

**Harvester's side of the contract.** Every file `uri` answers `HEAD` and `GET` with `Range` support, and stays available until the payload is terminal.

### Manifest schema v1

A manifest is one payload: a source, and up to 1,000 records. Each record has identifiers, publisher metadata in CSL-JSON, and one or more files.

```json
{
  "manifest_version": 1,
  "payload_id": "elsevier-tdm-2026-10-14-000123",
  "created_at": "2026-10-14T18:02:11Z",
  "source": {
    "publisher": "Elsevier",
    "channel": "tdm-api",
    "license_id": "SITE-TDM-2025",
    "harvester_version": "0.4.2"
  },
  "callback_url": "https://harvester.example.org/api/callbacks/grimoire",
  "records": [
    {
      "record_id": "r1",
      "kind": "work",
      "identifiers": {"doi": "10.1016/j.anucene.2024.110123", "pii": "S0306454924001234", "issn": "0306-4549"},
      "metadata": {"type": "article-journal", "title": "…", "author": [{"family": "…", "given": "…"}], "issued": {"date-parts": [[2024, 3]]}, "container-title": "Annals of Nuclear Energy", "volume": "198", "page": "110123"},
      "xml_kind": "structured",
      "files": [
        {"role": "fulltext_pdf", "uri": "https://harvester.example.org/files/…/a.pdf", "sha256": "…", "size_bytes": 1843211, "media_type": "application/pdf"},
        {"role": "fulltext_xml", "uri": "https://harvester.example.org/files/…/a.xml", "sha256": "…", "size_bytes": 402118, "media_type": "application/xml", "xml_profile": "elsevier-ja", "structured": true}
      ]
    }
  ]
}
```

| Field | Rule |
| --- | --- |
| `payload_id` | unique per Harvester, stable across retries; the idempotency key |
| `source.channel` | `tdm-api`, `sftp`, `manual`, `local` (NAS ingest paths) |
| `source.license_id` | optional on every channel. Recorded as metadata (D56); a publisher record without one is stored and flagged, not rejected |
| `record.kind` | `work` (a paper, book, chapter or report), or a notice: `correction`, `retraction` or `withdrawal`, which points at an existing work by identifiers |
| `identifiers` | at least one of `doi`, `pii`, `publisher_id`, `isbn`, `report_number`; DOI lowercased |
| `metadata` | CSL-JSON; trusted above GROBID extraction, below manual edits |
| `xml_kind` | Harvester's classification: `structured`, `raw`, `partial`, `metadata_only`, or `none` (fetched, no XML from the publisher, D55); optional |
| `files[].role` | `fulltext_pdf`, `fulltext_xml`, `fulltext_epub`, `page_images`, `supplement`, `metadata_xml` |
| `files[].xml_profile` | `jats`, `elsevier-ja`, `springer-a++`, `other`; `structured: false` marks raw-body XML |
| Limits | ≤ 1,000 records and ≤ 5 MB of manifest JSON per payload; no limit on file sizes |

**Versions and corrections.** A record whose identifiers match an existing item, but whose file hash is new, becomes a new file version on that item (`new_version`). The old file stays stored and cited. A `retraction` notice flags the item, and retrieval results carry the flag.

The Elsevier inventory already contains real test data:
- 7,639 Erratum records, for `correction`.
- 746 Retracted records, for `retraction`.

### Transfer, integrity and errors

Grimoire trusts nothing it has not hashed itself, and every step can be repeated without changing the outcome.

- **Pull, not push.** Grimoire fetches each file from its `uri`. Fetches resume with `Range` and run with bounded concurrency (default 4 per payload).
- **Integrity.** Grimoire checks `sha256` and `size_bytes` on every file. A mismatch rejects that record with `hash_mismatch`; the rest of the payload continues.
- **Idempotency.** Re-sending a `payload_id` with an identical manifest returns the existing status. A file whose hash is already stored is linked, not re-downloaded.
- **Atomicity per record.** A record is stored completely or not at all.
- **Retries.** Grimoire retries transient fetch errors (timeouts, `5xx`) with backoff, up to 5 times. After that it rejects the record with `fetch_failed`.
- **Auth.** Harvester calls Grimoire with a bearer token issued per Harvester instance. Grimoire fetches files with a token Harvester issues, or with short-lived signed URLs in the manifest.
- **Versioning.** Within v1, changes are additive. Harvester must ignore unknown response fields, and Grimoire rejects unknown required fields with `422`.

**Error codes (stable):** `manifest_invalid`, `payload_conflict`, `payload_too_large`, `unauthorized`, `hash_mismatch`, `size_mismatch`, `fetch_failed`, `unsupported_media_type`, `identifier_missing`, `notice_target_unknown`.

### Conformance kit

The kit lets Harvester be built and tested against the contract with no running Grimoire, and the other way round.

| Piece | Path in the Grimoire repo | Used by |
| --- | --- | --- |
| OpenAPI spec | `contracts/src/grimoire_contracts/payload/v1/openapi.yaml` | both |
| Manifest JSON Schema | `contracts/src/grimoire_contracts/payload/v1/manifest.schema.json`; `grimoire_contracts.payload.validate_manifest()` | Harvester validates before sending |
| Fixtures (14 payloads) | `contracts/src/grimoire_contracts/payload/v1/fixtures/`, with `expected.json` | both (list below) |
| Mock Grimoire | `python -m grimoire_contracts.mock payload --port 8099 --pool-root DIR` | Harvester's tests: in-memory C1 server; verifies `pool://` and `https://` files, gives D55 outcomes; no Postgres |
| Mock Harvester file server | `python -m grimoire_contracts.mock files --port 8098 [--certfile --keyfile]` | Grimoire's CI; HTTPS with a throwaway cert, since C1 file URIs are `https://` |
| Conformance suite | `pytest contracts/conformance/ --target <url> --pool-root <dir> --files-base <url>` | runs against either side's real implementation |
| Package | `grimoire-contracts` in `contracts/` (D33): schema, fixtures, `validate_manifest`, the D52 `pool_path` and write rule, enums, mocks; depends on jsonschema only, never imports `grimoire` | Harvester pins a tag: `grimoire-contracts @ git+https://github.com/deOliveira-R/grimoire.git@contracts-v1.0.0#subdirectory=contracts` |

The ~12 fixtures:
- valid single-record and multi-record payloads;
- XML + PDF;
- raw-body XML;
- a correction and a retraction;
- a hash mismatch;
- a duplicate;
- an oversize payload;
- an unknown field;
- a publisher payload with no licence, which is still stored (D56).

The two prototype articles are the first real fixtures:
- **Modern:** a 2025 Progress in Nuclear Energy article with structured XML, PDF, figures and a supplement.
- **Old:** a 2003 article with raw XML, PDF and page slices.

### Milestones and gates

- [x] **H0 · Port the prototype** `human`, **closed 2026-12-04**: Harvester repo created; `elsevier_access` moved into the layout above with no new features. `harvester inventory` runs for the three target journals (D45) and reproduces the prototype's counts for them. A Harvester test forbids importing Grimoire code. Secrets come only from config.
  - Done as specified, then extended with Rodrigo's approval: plain `requests` (D48), ScienceDirect inventory (D49), PDF plus any XML (D50), Postgres and the shared pool (D51, D52). The SQLite inventory is retired.
- [x] **H1 · Contract draft** `human`, **approved 2026-12-07**: OpenAPI, JSON Schema and fixtures reviewed by Rodrigo; frozen as `v1.0-draft` (git tag `c1-v1.0-draft`). Drafted jointly by the Grimoire and Harvester sessions in `contracts/payload/v1/`: `openapi.yaml`, `manifest.schema.json`, 14 synthetic fixtures with `expected.json`, and the conformance suite. Additions beyond this section's original text are D55 and D56.
- [x] **H2 · Kit** `auto`, **approved 2026-12-08**: mock Grimoire, mock file server and conformance suite pass against each other in CI; `grimoire-contracts` published.
  - `grimoire-contracts` 1.0.1 (tags `contracts-v1.0.0`, `contracts-v1.0.1`): schema, fixtures, `validate_manifest`, the D52 pool rules, enums and mocks; conformance 27/27 mock-against-mock in Grimoire's CI. Harvester's C1 client (`harvester deliver`) runs against the mock in its own CI and uses the package's pool writer, so there is one implementation.
- [ ] **H3 · Grimoire implementation** `auto`: `/api/ingest/v1` on Postgres (needs S1). Every fixture gives its expected outcome; re-sending every fixture changes nothing; the D30 ledger reconciles.
- [ ] **H4 · Local sources** `auto`: `grimoire ingest` and the Zotero import go through the same manifest path; the v1 ingest tests still pass.
- [ ] **H5 · Real Harvester** `site`: the three journals end to end at the institutional site; conformance suite green against the real Harvester; XML kind measured per journal and year; contract `v1.0` tagged.

### Open questions

- [ ] Does Harvester serve files over HTTPS, or does Grimoire read a shared directory for SFTP-delivered files?
- [ ] Which XML profiles do later publishers deliver (JATS, Springer)?
- [ ] How long must Harvester keep `rejected` payloads for inspection before deleting?
- [ ] Does the site allow one HTTPS call from the DMZ host inward? If not, its edge stays on `poll`.
- [ ] Which publisher is second, to test whether a config-only adapter is enough?
- [ ] How does Grimoire resolve references to works it hasn't received yet? Only ~9% of Elsevier XML references carry a DOI; the rest resolve by journal + volume + first page (88% of in-scope references in the E0 sample). Delivered works resolve against Grimoire's own items, whose CSL-JSON already has container-title, volume and page. Undelivered ones need either a C1 lookup endpoint over Harvester's inventory, or OpenAlex/Crossref. Decide in H1. (E0 reads Harvester's index directly, as a one-off.)

