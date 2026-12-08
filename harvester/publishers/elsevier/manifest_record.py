"""One inventoried Elsevier work as a C1 manifest record (contract c1-v1.0-draft).

The core C1 client (harvester.core.c1_client) batches records into payloads; this
module knows how Elsevier's inventory maps onto the record: identifiers, CSL-JSON
metadata and the work's files in the pool (D53: pool://<sha256>).

Citation linking on Grimoire's side needs container-title, volume, page and DOI, so
they are always sent when the inventory has them. An article number goes in `page`
when there are no pages, and in `number` too (D55). A licence is never required
(D56); none is sent per record.
"""

import json
import re
from typing import Any, Dict, List, Optional

# Elsevier document types (ScienceDirect subtype codes) mapped to CSL types.
# Notices (errata, retractions) are records of their own kind in C1, but only once
# their target is known; until then they travel as plain works, like the publisher
# lists them.
CSL_TYPES = {
    "fla": "article-journal", "sco": "article-journal", "rev": "review", "edi": "article-journal",
    "edb": "article-journal", "brv": "review", "cnf": "paper-conference", "abs": "article-journal",
}
DEFAULT_CSL_TYPE = "article-journal"
XML_PROFILE = "elsevier-ja"


def _issn(value: Optional[str]) -> Optional[str]:
    digits = re.sub(r"[^0-9Xx]", "", value or "").upper()
    return "%s-%s" % (digits[:4], digits[4:]) if len(digits) == 8 else None


def _name(author: str) -> Dict[str, str]:
    """ScienceDirect gives "Family, G." strings."""
    family, sep, given = author.partition(",")
    if sep and family.strip():
        name = {"family": family.strip()}
        if given.strip():
            name["given"] = given.strip()
        return name
    return {"literal": author.strip()}


def _issued(cover_date: Optional[str], year: Optional[int]) -> Optional[Dict[str, Any]]:
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", cover_date or "")
    if match:
        return {"date-parts": [[int(match.group(1)), int(match.group(2)), int(match.group(3))]]}
    return {"date-parts": [[int(year)]]} if year else None


def build_record(record_id: str, work: Any, objects: List[Any]) -> Dict[str, Any]:
    """The manifest record for one work. `work` is a works row; `objects` its objects rows."""
    data = json.loads(work["publisher_data"] or "{}")
    doi = (work["doi"] or "").strip().lower() or None
    article_number = data.get("sd_article_number") or None
    page = work["page_range"] or article_number

    metadata: Dict[str, Any] = {
        "type": CSL_TYPES.get(work["work_type"] or "", DEFAULT_CSL_TYPE),
        "title": (work["title"] or "").strip() or "(untitled)",
        "author": [_name(a) for a in data.get("sd_authors") or [] if isinstance(a, str) and a.strip()],
        "issued": _issued(work["cover_date"], work["publication_year"]),
        "container-title": work["publication_name"] or None,
        "volume": work["volume"] or None,
        "issue": work["issue"] or None,
        "page": page,
        "number": article_number,
        "DOI": doi,
        "ISSN": _issn(work["issn"]),
        "abstract": data.get("sd_abstract") or None,
    }
    metadata = {k: v for k, v in metadata.items() if v not in (None, [], "")}

    identifiers = {"doi": doi, "pii": work["publisher_id"] or None, "issn": _issn(work["issn"]),
                   "eid": data.get("sd_eid") or None}
    identifiers = {k: v for k, v in identifiers.items() if v}

    files = []
    for obj in sorted(objects, key=lambda o: o["role"]):
        entry = {"role": obj["role"], "uri": "pool://" + obj["sha256"], "sha256": obj["sha256"],
                 "size_bytes": int(obj["size_bytes"]), "media_type": obj["media_type"]}
        if obj["role"] == "fulltext_xml":
            entry["xml_profile"] = XML_PROFILE
            entry["structured"] = work["xml_kind"] == "structured"
        files.append(entry)

    record: Dict[str, Any] = {"record_id": record_id, "kind": "work", "identifiers": identifiers,
                              "metadata": metadata, "files": files}
    if work["xml_kind"] in ("structured", "raw", "partial", "metadata_only", "none"):
        record["xml_kind"] = work["xml_kind"]
    if work["work_type"]:
        record["publisher_type"] = work["work_type"]
    return record
