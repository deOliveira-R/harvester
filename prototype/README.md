# Elsevier Access

Small Python starter service for harvesting Elsevier records through `elsapy`.

## Setup

```bash
source .venv/bin/activate
pip install -r requirements.txt
cp config/elsevier.example.json config/elsevier.json
```

Edit `config/elsevier.json` with your Elsevier API key. If your access requires
an institutional token, add it as `insttoken`. You can also use environment
variables instead:

```bash
export ELSEVIER_API_KEY="..."
export ELSEVIER_INST_TOKEN="..."
```

The default request pace is `1.0` request per second. That is deliberately below
Elsevier's published throttling limits for the Scopus Search, Scopus Abstract
Retrieval, and ScienceDirect Article Retrieval APIs used here. Tune it with
`ELSEVIER_MAX_REQUESTS_PER_SECOND` or `max_requests_per_second` if you need a
different pace for a specific API.

Scopus cursor pagination is disabled by default because some API keys are not
enabled for it. Set `ELSEVIER_SCOPUS_USE_CURSOR=true` or pass `--use-cursor`
only after Elsevier has enabled cursor pagination for your key.

## Commands

Validate local credentials/configuration without calling Elsevier:

```bash
python -m elsevier_access.harvest check-config
```

Make one low-volume request to validate the API key and show returned quota
headers:

```bash
python -m elsevier_access.harvest test-api
```

Initialize the article inventory database and load configured journals:

```bash
python -m elsevier_access.harvest init-db
python -m elsevier_access.harvest list-journals
```

Import a publisher catalog, such as a site's Elsevier/ScienceDirect catalog:

```bash
python -m elsevier_access.harvest import-publisher-catalog \
  --catalog /path/to/Elsevier_ScienceDirect.txt

python -m elsevier_access.harvest catalog-summary
```

Inventory article candidates for one journal-year using Scopus Search:

```bash
python -m elsevier_access.harvest inventory-scopus \
  --journal-key progress-in-nuclear-energy \
  --year 2003
```

Inventory a journal range:

```bash
python -m elsevier_access.harvest inventory-scopus \
  --journal-key annals-of-nuclear-energy \
  --start-year 1975 \
  --end-year 1980
```

Plan the full configured inventory without calling the API:

```bash
python -m elsevier_access.harvest inventory-scopus \
  --all-journals \
  --all-years \
  --dry-run
```

Inventory every configured journal from its configured `start_year` through the
current year:

```bash
python -m elsevier_access.harvest inventory-scopus \
  --all-journals \
  --all-years
```

Summarize the current inventory:

```bash
python -m elsevier_access.harvest inventory-summary
python -m elsevier_access.harvest download-summary
```

The inventory lives in `data/inventory/articles.sqlite` by default. With the current
non-institutional key, ScienceDirect Search V2 returns an authorization error, so
the inventory command uses Scopus Search as the interim source. Scopus Search
records include DOI/PII/full-text API links that can drive Article Retrieval once
the institutional token is available.

To add another journal, append a record to `config/journals.json` with a stable
`key`, title, print/online ISSNs, optional `alternate_issns`, and `start_year`.
The same `inventory-scopus --all-journals --all-years` command will include it.

Harvest Scopus search results:

```bash
python -m elsevier_access.harvest search-scopus \
  --query 'TITLE-ABS-KEY("machine learning") AND PUBYEAR > 2020' \
  --limit 50
```

Fetch a ScienceDirect full-text retrieval payload:

```bash
python -m elsevier_access.harvest fetch-full-text --doi "10.1016/j.example.2024.01.001"
```

The article retrieval command defaults to `META_ABS`, which is the safest
metadata-plus-abstract view. Use `--view FULL` only when your Elsevier key or
session has full-text entitlement for the target article.

Fetch article XML for downstream parsing/RAG:

```bash
python -m elsevier_access.harvest fetch-article-xml \
  --pii "S0149-1970(02)00098-7" \
  --output data/article.xml
```

Register an already-downloaded article XML and optional source PDF in the
inventory. The registration records whether the XML is structured publisher XML,
raw text XML, partial XML, or metadata-only XML. Raw XML marks the PDF as
required, because the PDF becomes the source for later GROBID/OCR repair.

```bash
python -m elsevier_access.harvest register-local-article-xml \
  --xml data/elsevier/old_S0149-1970_02_00098-7/elsevier_xml/article_XML_S0149-1970_02_00098-7.xml \
  --pdf data/elsevier/old_S0149-1970_02_00098-7/objects/main.pdf
```

Fetch a Scopus abstract retrieval payload:

```bash
python -m elsevier_access.harvest fetch-abstract --scopus-id "85123456789"
```

Convert a scholarly EPUB package into prototype TEI plus a normalized article
IR:

```bash
python3 -m elsevier_access.epub_tei \
  "Path Toward a Breeding  Proliferation-Resistant  Thermal-Spectrum Molten Salt Reactor.epub"
```

Outputs are written under `data/` by default. The local config file and harvested
data are ignored so API credentials and downloaded payloads do not get mixed into
source files.

The `data/README.md` file describes the current provenance layout for Elsevier
source artifacts and processing outputs.
