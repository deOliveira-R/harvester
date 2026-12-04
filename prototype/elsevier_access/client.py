"""Client factory for Elsevier API calls."""

import json
import time
from typing import Any, Dict, Optional

import requests
from elsapy import version
from elsapy.elsclient import ElsClient

from .config import ElsevierSettings


class RateLimitedElsClient(ElsClient):
    """ElsClient with configurable request pacing and safer 429 handling."""

    def __init__(
        self,
        *args: Any,
        max_requests_per_second: float,
        request_timeout_seconds: float,
        max_retries: int,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.max_requests_per_second = max_requests_per_second
        self.request_timeout_seconds = request_timeout_seconds
        self.max_retries = max_retries
        self._last_request_started_at = 0.0
        self._last_headers: Dict[str, str] = {}

    @property
    def min_request_interval_seconds(self) -> float:
        return 1.0 / self.max_requests_per_second

    @property
    def last_rate_limit_headers(self) -> Dict[str, Optional[str]]:
        return {
            "X-RateLimit-Limit": self._last_headers.get("X-RateLimit-Limit"),
            "X-RateLimit-Remaining": self._last_headers.get("X-RateLimit-Remaining"),
            "X-RateLimit-Reset": self._last_headers.get("X-RateLimit-Reset"),
            "X-ELS-Status": self._last_headers.get("X-ELS-Status"),
        }

    def _sleep_for_rate_limit(self) -> None:
        elapsed = time.monotonic() - self._last_request_started_at
        delay = self.min_request_interval_seconds - elapsed
        if delay > 0:
            time.sleep(delay)

    def _retry_delay_seconds(self, response: requests.Response, attempt: int) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return max(float(retry_after), self.min_request_interval_seconds)
            except ValueError:
                pass

        status = response.headers.get("X-ELS-Status", "")
        if status.startswith("QUOTA_EXCEEDED"):
            return 0

        return max(self.min_request_interval_seconds * (2**attempt), 1.0)

    def _headers(self, accept: str) -> Dict[str, str]:
        headers = {
            "X-ELS-APIKey": self.api_key,
            "User-Agent": "elsapy-v%s" % version,
            "Accept": accept,
        }
        if self.inst_token:
            headers["X-ELS-Insttoken"] = self.inst_token
        return headers

    def exec_raw_request(self, url: str, accept: str = "application/json") -> requests.Response:
        headers = self._headers(accept)
        for attempt in range(self.max_retries + 1):
            self._sleep_for_rate_limit()
            self._last_request_started_at = time.monotonic()
            try:
                response = requests.get(
                    url,
                    headers=headers,
                    timeout=self.request_timeout_seconds,
                )
            except requests.RequestException as exc:
                if attempt < self.max_retries:
                    delay = max(self.min_request_interval_seconds * (2**attempt), 1.0)
                    time.sleep(delay)
                    continue
                self._status_msg = "Request error from %s: %s" % (url, exc)
                raise

            self._last_headers = dict(response.headers)
            self._status_code = response.status_code

            if response.status_code == 200:
                self._status_msg = "data retrieved"
                return response

            if response.status_code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                delay = self._retry_delay_seconds(response, attempt)
                if delay > 0:
                    time.sleep(delay)
                    continue

            self._status_msg = (
                "HTTP %s Error from %s: %s"
                % (response.status_code, url, response.text)
            )
            raise requests.HTTPError(self._status_msg)

        raise requests.HTTPError("Request failed after retries: %s" % url)

    def exec_request(self, url: str) -> Dict[str, Any]:
        response = self.exec_raw_request(url, accept="application/json")
        return json.loads(response.text)


def build_client(settings: ElsevierSettings) -> RateLimitedElsClient:
    return RateLimitedElsClient(
        settings.api_key,
        inst_token=settings.inst_token,
        num_res=settings.num_results,
        local_dir=settings.data_dir,
        max_requests_per_second=settings.max_requests_per_second,
        request_timeout_seconds=settings.request_timeout_seconds,
        max_retries=settings.max_retries,
    )
