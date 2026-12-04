"""Parse a site's publisher catalog file (journals with priority, tags and RAG-use notes).

The catalog itself is site data and stays out of the repo. Format:

    Publisher catalog: Elsevier / ScienceDirect
    Generated: 2026-05-01
    ## Section
    - [P0] Journal Title
      Tags: a, b
      RAG use: ...
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .db import Journal, Publisher


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "item"


def parse_publisher_catalog(path: Path) -> Tuple[Publisher, List[Journal]]:
    publisher_name = "Unknown publisher"
    generated_at = ""
    section = ""
    entries: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None

    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Publisher catalog:"):
            publisher_name = line.split(":", 1)[1].strip()
            continue
        if line.startswith("Generated:"):
            generated_at = line.split(":", 1)[1].strip()
            continue
        if line.startswith("## "):
            current = None
            section = line[3:].strip()
            continue

        match = re.match(r"^- \[(P[0-9]+)\]\s+(.+?)\s*$", line)
        if match:
            current = {"priority": match.group(1), "title": match.group(2), "tags": [], "rag_use": "", "section": section}
            entries.append(current)
            continue

        stripped = line.strip()
        if current and stripped.startswith("Tags:"):
            current["tags"] = [tag.strip() for tag in stripped.split(":", 1)[1].split(",") if tag.strip()]
        elif current and stripped.startswith("RAG use:"):
            current["rag_use"] = stripped.split(":", 1)[1].strip()

    if "/" in publisher_name:
        name, platform = [part.strip() for part in publisher_name.split("/", 1)]
    else:
        name, platform = publisher_name, ""
    publisher_key = slugify(name)
    publisher = Publisher(
        key=publisher_key, name=name, platform=platform,
        catalog_source=str(path), catalog_generated_at=generated_at,
    )

    def journal_key(title: str) -> str:
        # Elsevier keys are bare slugs, as in the prototype inventory.
        return slugify(title) if publisher_key == "elsevier" else "%s-%s" % (publisher_key, slugify(title))

    journals = [
        Journal(
            key=journal_key(entry["title"]),
            title=entry["title"],
            publisher_key=publisher_key,
            priority=entry["priority"],
            mission_tags=tuple(entry["tags"]),
            catalog_section=entry["section"],
            rag_use=entry["rag_use"],
            catalog_source=str(path),
        )
        for entry in entries
    ]
    return publisher, journals
