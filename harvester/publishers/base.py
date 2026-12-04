"""The interface every publisher adapter implements (D24).

The shared pieces (rate-limited HTTP, retries, the database, staging) are in
harvester.core; an adapter supplies the publisher's own endpoints and parsing.
Whether a config-only adapter is enough is decided after the second publisher.
"""

import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional, Protocol

from harvester.core.db import Journal


class Publisher(Protocol):
    key: str

    def inventory(
        self,
        conn: sqlite3.Connection,
        journal: Journal,
        year: Optional[int],
        **options: Any,
    ) -> Dict[str, Any]:
        """List the publisher's works for a journal; year=None means the whole journal."""
        ...

    def fetch(
        self,
        conn: sqlite3.Connection,
        identifier: Dict[str, str],
        output: Path,
        **options: Any,
    ) -> Dict[str, Any]:
        """Fetch one work's full text into output and record it."""
        ...

    def probe(self) -> Dict[str, Any]:
        """Check which of the publisher's APIs the configured credentials can use."""
        ...
