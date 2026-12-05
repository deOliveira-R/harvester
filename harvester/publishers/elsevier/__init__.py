"""Elsevier adapter: ScienceDirect for the inventory and full text, Scopus for catalog data.

Both use the same API key and institutional token (R1). The inventory comes from
ScienceDirect by default (what can be fetched); Scopus remains available with
source="scopus", and gives journal source IDs and citation counts.
"""

from pathlib import Path
from typing import Any, Dict, Optional

from harvester.core.config import ConfigSource
from harvester.core.db import Journal

from . import article_retrieval, probe, scopus_inventory, sciencedirect_inventory
from .client import ElsevierClient, ElsevierSettings

SOURCES = ("sciencedirect", "scopus")


class Elsevier:
    key = "elsevier"
    name = "Elsevier"
    platform = "ScienceDirect"
    inventory_sources = SOURCES

    def __init__(self, source: ConfigSource) -> None:
        self.settings = ElsevierSettings.load(source)
        self.client = ElsevierClient(self.settings)

    def inventory(
        self, conn: Any, journal: Journal, year: Optional[int], source: str = "sciencedirect", **options: Any
    ) -> Dict[str, Any]:
        if source == "sciencedirect":
            if year is None:
                raise ValueError("ScienceDirect inventory runs per year; use a year option.")
            options.pop("skip_complete", None)
            if options.get("view") == "STANDARD":
                options["view"] = "COMPLETE"
            return sciencedirect_inventory.inventory_year(self.client, conn, journal, year, **options)
        if year is None:
            return scopus_inventory.inventory_journal(self.client, conn, journal, **options)
        return scopus_inventory.inventory_year(self.client, conn, journal, year, **options)

    def fetch(self, conn: Any, identifier: Dict[str, str], pool_root: Path, **options: Any) -> Dict[str, Any]:
        return article_retrieval.fetch_work(self.client, conn, pool_root, **identifier, **options)

    def fetch_batch(self, conn: Any, pool_root: Path, **options: Any) -> Dict[str, int]:
        return article_retrieval.fetch_batch(self.client, conn, pool_root, **options)

    def probe(self) -> Dict[str, Any]:
        return probe.run_capability_audit(self.settings)

    def enrich(self, conn: Any, journal: Journal, force: bool = False) -> Dict[str, Any]:
        return scopus_inventory.enrich_journal(self.client, conn, journal, force=force)

    @staticmethod
    def journal_query(journal: Journal, year: Optional[int], source: str = "sciencedirect") -> str:
        if source == "sciencedirect" and year is not None:
            return sciencedirect_inventory.journal_year_query(journal, year)
        if year is None:
            return scopus_inventory.journal_selector(journal)
        return scopus_inventory.journal_year_query(journal, year)
