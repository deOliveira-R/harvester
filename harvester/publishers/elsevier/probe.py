"""Capability probes for an Elsevier API key and institutional token.

Ported from the prototype's capabilities.py. Each probe is one GET, paced by the
configured rate limit and never retried, so the report shows what the API answers.
"""

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote

import requests
from .client import USER_AGENT, ElsevierSettings


API_BASE = "https://api.elsevier.com"
BENCHMARK_DOI = "10.1016/S0149-1970(02)00098-7"
BENCHMARK_PII = "S0149-1970(02)00098-7"
BENCHMARK_SCOPUS_ID = "0037215891"
BENCHMARK_ARTICLE_EID = "1-s2.0-S0149197002000987"
BENCHMARK_PDF_OBJECT_EID = "1-s2.0-S0149197002000987-main.pdf"
BENCHMARK_PNG_OBJECT_EID = "1-s2.0-S0149197002000987-main_1.png"
BENCHMARK_ISSN = "0149-1970"


@dataclass(frozen=True)
class CapabilityProbe:
    category: str
    name: str
    path: str
    accept: str = "application/json"
    params: Dict[str, Any] = field(default_factory=dict)
    note: str = ""


def default_capability_probes() -> List[CapabilityProbe]:
    article_path = "/content/article/pii/%s" % quote(BENCHMARK_PII, safe="")
    article_eid_path = "/content/article/eid/%s" % quote(BENCHMARK_ARTICLE_EID, safe="")
    scopus_year_query = "ISSN(%s) AND PUBYEAR IS 2003" % BENCHMARK_ISSN
    sciencedirect_title_query = (
        'TITLE("Analytical benchmark test set for criticality code verification")'
    )
    article_metadata_year_query = (
        'srctitle("Progress in Nuclear Energy") AND pub-date AFT 20030101 '
        "AND pub-date BEF 20031231"
    )

    return [
        CapabilityProbe(
            "Scopus Search",
            "STANDARD count=1",
            "/content/search/scopus",
            params={"query": scopus_year_query, "count": 1, "start": 0, "view": "STANDARD"},
        ),
        CapabilityProbe(
            "Scopus Search",
            "STANDARD count=25",
            "/content/search/scopus",
            params={"query": scopus_year_query, "count": 25, "start": 0, "view": "STANDARD"},
        ),
        CapabilityProbe(
            "Scopus Search",
            "STANDARD count=200 service-level",
            "/content/search/scopus",
            params={"query": scopus_year_query, "count": 200, "start": 0, "view": "STANDARD"},
        ),
        CapabilityProbe(
            "Scopus Search",
            "cursor pagination",
            "/content/search/scopus",
            params={"query": scopus_year_query, "count": 1, "cursor": "*", "view": "STANDARD"},
        ),
        CapabilityProbe(
            "Scopus Abstract Retrieval",
            "JSON META_ABS",
            "/content/abstract/scopus_id/%s" % BENCHMARK_SCOPUS_ID,
            params={"view": "META_ABS"},
        ),
        CapabilityProbe(
            "Scopus Abstract Retrieval",
            "XML FULL view",
            "/content/abstract/scopus_id/%s" % BENCHMARK_SCOPUS_ID,
            accept="text/xml",
            params={"view": "FULL"},
        ),
        CapabilityProbe(
            "Serial Title",
            "ISSN STANDARD",
            "/content/serial/title/issn/%s" % BENCHMARK_ISSN,
            params={"view": "STANDARD"},
        ),
        CapabilityProbe(
            "Serial Title",
            "ISSN ENHANCED",
            "/content/serial/title/issn/%s" % BENCHMARK_ISSN,
            params={"view": "ENHANCED"},
        ),
        CapabilityProbe(
            "ScienceDirect Search V2",
            "title no view",
            "/content/search/sciencedirect",
            params={"query": sciencedirect_title_query, "count": 1, "start": 0},
        ),
        CapabilityProbe(
            "ScienceDirect Search V2",
            "title STANDARD view",
            "/content/search/sciencedirect",
            params={
                "query": sciencedirect_title_query,
                "count": 1,
                "start": 0,
                "view": "STANDARD",
            },
        ),
        CapabilityProbe(
            "Article Metadata API",
            "PII STANDARD",
            "/content/metadata/article",
            params={
                "query": "pii(S0149197002000987)",
                "count": 1,
                "start": 0,
                "view": "STANDARD",
            },
        ),
        CapabilityProbe(
            "Article Metadata API",
            "ISSN STANDARD",
            "/content/metadata/article",
            params={
                "query": "issn(01491970)",
                "count": 1,
                "start": 0,
                "view": "STANDARD",
            },
            note="Article Metadata API requires ISSN values without hyphens.",
        ),
        CapabilityProbe(
            "Article Metadata API",
            "journal/year STANDARD",
            "/content/metadata/article",
            params={
                "query": article_metadata_year_query,
                "count": 1,
                "start": 0,
                "view": "STANDARD",
            },
        ),
        CapabilityProbe(
            "Article Retrieval",
            "XML by PII",
            article_path,
            accept="text/xml",
        ),
        CapabilityProbe(
            "Article Retrieval",
            "plain text by PII",
            article_path,
            accept="text/plain",
        ),
        CapabilityProbe(
            "Article Retrieval",
            "JSON META_ABS by PII",
            article_path,
            params={"view": "META_ABS"},
        ),
        CapabilityProbe(
            "Article Retrieval",
            "JSON FULL by PII",
            article_path,
            params={"view": "FULL"},
        ),
        CapabilityProbe(
            "Article Retrieval",
            "PDF direct by PII",
            article_path,
            accept="application/pdf",
            note="Detects first-page-only warnings.",
        ),
        CapabilityProbe(
            "Article Retrieval",
            "first-page PNG by PII",
            article_path,
            accept="image/png",
        ),
        CapabilityProbe(
            "Article Retrieval",
            "RDF by PII",
            article_path,
            accept="application/rdf+xml",
        ),
        CapabilityProbe(
            "Article Retrieval",
            "XML by ScienceDirect EID",
            article_eid_path,
            accept="text/xml",
        ),
        CapabilityProbe(
            "Article Retrieval",
            "ENTITLED view by PII",
            article_path,
            params={"view": "ENTITLED"},
        ),
        CapabilityProbe(
            "Object Retrieval",
            "main PDF object",
            "/content/object/eid/%s" % BENCHMARK_PDF_OBJECT_EID,
            accept="application/pdf",
        ),
        CapabilityProbe(
            "Object Retrieval",
            "page PNG object",
            "/content/object/eid/%s" % BENCHMARK_PNG_OBJECT_EID,
            accept="image/png",
        ),
        CapabilityProbe(
            "Article Hosting Permission",
            "PII hosting permission",
            "/content/article/hostingpermission/pii/%s" % quote(BENCHMARK_PII, safe=""),
        ),
        CapabilityProbe(
            "Article Entitlement",
            "PII entitlement endpoint",
            "/content/article/entitlement/pii/%s" % quote(BENCHMARK_PII, safe=""),
        ),
    ]


def _headers(settings: ElsevierSettings, accept: str) -> Dict[str, str]:
    headers = {
        "X-ELS-APIKey": settings.api_key,
        "Accept": accept,
        "User-Agent": USER_AGENT + " capability-audit",
    }
    if settings.inst_token:
        headers["X-ELS-Insttoken"] = settings.inst_token
    return headers


def _body_excerpt(response: requests.Response) -> str:
    content_type = response.headers.get("Content-Type", "")
    if not any(marker in content_type for marker in ("json", "xml", "text", "rdf")):
        return ""
    return response.text[:800].replace("\n", " ").replace("\r", " ")


def _extract_message(response: requests.Response, body: str) -> str:
    content_type = response.headers.get("Content-Type", "")
    if "json" in content_type:
        try:
            data = response.json()
        except ValueError:
            data = None
        if isinstance(data, dict):
            entitlement = data.get("document-entitlement")
            if isinstance(entitlement, dict):
                return "%s: %s" % (
                    entitlement.get("status", ""),
                    entitlement.get("message", ""),
                )
            status = (data.get("service-error") or {}).get("status")
            if isinstance(status, dict):
                return "%s: %s" % (
                    status.get("statusCode", ""),
                    status.get("statusText", ""),
                )
    status_text = re.search(r"<statusText>(.*?)</statusText>", body)
    status_code = re.search(r"<statusCode>(.*?)</statusCode>", body)
    if status_text:
        if status_code:
            return "%s: %s" % (status_code.group(1), status_text.group(1))
        return status_text.group(1)
    return response.headers.get("X-ELS-Status") or ""


def _classify(response: requests.Response, body: str) -> str:
    signal = " ".join(
        [
            str(response.status_code),
            response.headers.get("X-ELS-Status", ""),
            body,
        ]
    ).upper()

    if "NOT_ENTITLED" in signal:
        return "blocked"
    if "RESPONSE LIMITED TO FIRST PAGE" in signal:
        return "limited"
    if "AUTHORIZATION_ERROR" in signal or response.status_code in {401, 403}:
        return "blocked"
    if response.status_code == 400 and "INVALID_INPUT" in signal:
        return "unsupported"
    if response.status_code == 404:
        return "unsupported"
    if 200 <= response.status_code < 300:
        return "working"
    return "failed"


def run_capability_audit(
    settings: ElsevierSettings,
    probes: Optional[Iterable[CapabilityProbe]] = None,
) -> Dict[str, Any]:
    results = []
    selected_probes = list(probes or default_capability_probes())
    last_request_started_at = 0.0
    min_interval = 1.0 / settings.max_requests_per_second

    for probe in selected_probes:
        elapsed = time.monotonic() - last_request_started_at
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)

        url = API_BASE + probe.path
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        last_request_started_at = time.monotonic()
        response = requests.get(
            url,
            params=probe.params,
            headers=_headers(settings, probe.accept),
            timeout=settings.request_timeout_seconds,
            allow_redirects=True,
        )
        body = _body_excerpt(response)
        result = {
            "category": probe.category,
            "name": probe.name,
            "capability": _classify(response, body),
            "status_code": response.status_code,
            "content_type": response.headers.get("Content-Type"),
            "x_els_status": response.headers.get("X-ELS-Status"),
            "rate_limit_limit": response.headers.get("X-RateLimit-Limit"),
            "rate_limit_remaining": response.headers.get("X-RateLimit-Remaining"),
            "rate_limit_reset": response.headers.get("X-RateLimit-Reset"),
            "bytes": len(response.content),
            "message": _extract_message(response, body),
            "path": probe.path,
            "params": probe.params,
            "accept": probe.accept,
            "note": probe.note,
            "started_at": started,
        }
        if result["capability"] != "working":
            result["body_excerpt"] = body
        results.append(result)

    summary: Dict[str, int] = {}
    for result in results:
        summary[result["capability"]] = summary.get(result["capability"], 0) + 1

    return {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "benchmark": {
            "doi": BENCHMARK_DOI,
            "pii": BENCHMARK_PII,
            "scopus_id": BENCHMARK_SCOPUS_ID,
            "article_eid": BENCHMARK_ARTICLE_EID,
            "issn": BENCHMARK_ISSN,
        },
        "summary": summary,
        "results": results,
    }


def write_capability_audit(audit: Dict[str, Any], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as handle:
        json.dump(audit, handle, indent=2, sort_keys=True)
        handle.write("\n")


def print_capability_audit(audit: Dict[str, Any]) -> None:
    for result in audit["results"]:
        message = result["message"] or result["x_els_status"] or ""
        print(
            "{capability:11} | {category:28} | {name:30} | HTTP {status_code:<3} | {bytes:>8} bytes | {message}".format(
                capability=result["capability"],
                category=result["category"],
                name=result["name"],
                status_code=result["status_code"],
                bytes=result["bytes"],
                message=message[:120],
            )
        )
    print("Summary: " + ", ".join("%s=%s" % item for item in sorted(audit["summary"].items())))
