"""Elsevier settings and HTTP client (Scopus and ScienceDirect share one key and token)."""

from dataclasses import dataclass
from typing import Any, Dict, Optional
from urllib.parse import urlencode

import requests

from harvester.core.config import ConfigSource, as_bool
from harvester.core.http import RateLimitedClient, RateLimiter

API_BASE = "https://api.elsevier.com/"
PLACEHOLDER_KEY = "replace-with-your-elsevier-api-key"
# The prototype sent elsapy's User-Agent; keep it so requests look the same to Elsevier.
USER_AGENT = "elsapy-v0.5.1"


@dataclass(frozen=True)
class ElsevierSettings:
    api_key: str
    inst_token: Optional[str]
    max_requests_per_second: float
    request_timeout_seconds: float
    max_retries: int
    scopus_use_cursor: bool

    @classmethod
    def load(cls, source: ConfigSource) -> "ElsevierSettings":
        section = source.section("elsevier")
        api_key = str(section.get("ELSEVIER_API_KEY", "apikey", "api_key", default="")).strip()
        if not api_key or api_key == PLACEHOLDER_KEY:
            raise RuntimeError(
                "Missing Elsevier API key. Set ELSEVIER_API_KEY in the environment or .env, "
                "or publishers.elsevier.apikey in the site config."
            )
        inst_token = str(
            section.get("ELSEVIER_INST_TOKEN", "insttoken", "inst_token", default="")
        ).strip() or None

        rate = float(section.get("ELSEVIER_MAX_REQUESTS_PER_SECOND", "max_requests_per_second", default=1.0))
        if rate <= 0:
            raise RuntimeError("ELSEVIER_MAX_REQUESTS_PER_SECOND must be greater than 0.")
        retries = int(section.get("ELSEVIER_MAX_RETRIES", "max_retries", default=3))
        if retries < 0:
            raise RuntimeError("ELSEVIER_MAX_RETRIES must be zero or greater.")

        return cls(
            api_key=api_key,
            inst_token=inst_token,
            max_requests_per_second=rate,
            request_timeout_seconds=float(
                section.get("ELSEVIER_REQUEST_TIMEOUT_SECONDS", "request_timeout_seconds", default=60)
            ),
            max_retries=retries,
            scopus_use_cursor=as_bool(
                section.get("ELSEVIER_SCOPUS_USE_CURSOR", "scopus_use_cursor", default=False)
            ),
        )


def api_url(path: str, params: Dict[str, Any]) -> str:
    clean = {key: value for key, value in params.items() if value is not None}
    return API_BASE + path.lstrip("/") + "?" + urlencode(clean)


class ElsevierClient(RateLimitedClient):
    """Adds Elsevier's auth headers and quota handling to the shared client."""

    def __init__(self, settings: ElsevierSettings) -> None:
        super().__init__(
            RateLimiter(settings.max_requests_per_second),
            request_timeout_seconds=settings.request_timeout_seconds,
            max_retries=settings.max_retries,
        )
        self.settings = settings

    def headers(self, accept: str) -> Dict[str, str]:
        headers = {
            "X-ELS-APIKey": self.settings.api_key,
            "User-Agent": USER_AGENT,
            "Accept": accept,
        }
        if self.settings.inst_token:
            headers["X-ELS-Insttoken"] = self.settings.inst_token
        return headers

    def retry_delay_seconds(self, response: requests.Response, attempt: int) -> float:
        # Retry-After wins; an exhausted weekly quota is not worth retrying.
        if not response.headers.get("Retry-After"):
            if response.headers.get("X-ELS-Status", "").startswith("QUOTA_EXCEEDED"):
                return 0
        return super().retry_delay_seconds(response, attempt)

    @property
    def quota(self) -> Dict[str, Optional[str]]:
        return {
            "limit": self.last_headers.get("X-RateLimit-Limit"),
            "remaining": self.last_headers.get("X-RateLimit-Remaining"),
            "reset": self.last_headers.get("X-RateLimit-Reset"),
            "status": self.last_headers.get("X-ELS-Status"),
        }


def format_quota(quota: Dict[str, Optional[str]]) -> str:
    visible = {key: value for key, value in quota.items() if value}
    if not visible:
        return "Quota headers: not returned"
    return "Quota headers: " + ", ".join("%s=%s" % item for item in visible.items())
