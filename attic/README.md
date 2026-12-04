# Attic

Two parsing modules from the May 2026 prototype (`elsevier_access`), kept unchanged for reference.
They are **not** part of Harvester, which never parses, OCRs or embeds (D34):

- `epub_tei.py`: converts a scholarly EPUB into prototype TEI plus a normalised article IR.
- `tei_html.py`: renders that TEI as reader HTML.

They belong to Grimoire's extraction service (D35, Grimoire v2 plan) and to its parser test set.
Once that service takes them over, delete them here. Nothing in `harvester/` imports them.
