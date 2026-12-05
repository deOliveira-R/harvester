"""The interface every publisher adapter implements (D24).

The shared pieces (rate-limited HTTP, retries, the database, the pool) are in
harvester.core; an adapter supplies the publisher's own endpoints and parsing.
Whether a config-only adapter is enough is decided after the second publisher.
"""

from pathlib import Path
from typing import Any, Dict, Optional, Protocol

from harvester.core.db import Connection, Journal


class Publisher(Protocol):
    key: str

    def inventory(
        self,
        conn: Connection,
        journal: Journal,
        year: Optional[int],
        **options: Any,
    ) -> Dict[str, Any]:
        """List the publisher's works for a journal; year=None means the whole journal."""
        ...

    def fetch(
        self,
        conn: Connection,
        identifier: Dict[str, str],
        pool_root: Path,
        **options: Any,
    ) -> Dict[str, Any]:
        """Fetch one work's full text into the pool and record it."""
        ...

    def probe(self) -> Dict[str, Any]:
        """Check which of the publisher's APIs the configured credentials can use."""
        ...
