"""Elsevier adapter: Scopus for the inventory, ScienceDirect for full text.

Both use the same API key and institutional token (R1).
"""

from pathlib import Path
from typing import Any, Dict, Optional

from harvester.core.config import ConfigSource
from harvester.core.db import Journal

from . import article_retrieval, probe, scopus_inventory
from .client import ElsevierClient, ElsevierSettings


class Elsevier:
    key = "elsevier"
    name = "Elsevier"
    platform = "ScienceDirect"

    def __init__(self, source: ConfigSource) -> None:
        self.settings = ElsevierSettings.load(source)
        self.client = ElsevierClient(self.settings)

    def inventory(self, conn: Any, journal: Journal, year: Optional[int], **options: Any) -> Dict[str, Any]:
        if year is None:
            return scopus_inventory.inventory_journal(self.client, conn, journal, **options)
        return scopus_inventory.inventory_year(self.client, conn, journal, year, **options)

    def fetch(self, conn: Any, identifier: Dict[str, str], output: Path, **options: Any) -> Dict[str, Any]:
        return article_retrieval.fetch_article_xml(self.client, conn, output, **identifier, **options)

    def probe(self) -> Dict[str, Any]:
        return probe.run_capability_audit(self.settings)

    def enrich(self, conn: Any, journal: Journal, force: bool = False) -> Dict[str, Any]:
        return scopus_inventory.enrich_journal(self.client, conn, journal, force=force)

    @staticmethod
    def journal_query(journal: Journal, year: Optional[int]) -> str:
        if year is None:
            return scopus_inventory.journal_selector(journal)
        return scopus_inventory.journal_year_query(journal, year)
