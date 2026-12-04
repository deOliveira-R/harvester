"""Rate-limited HTTP GET with retries, shared by publisher adapters.

Ported from the prototype's RateLimitedElsClient: the same pacing (a minimum
interval between request starts, including retries), the same retryable status
codes and the same backoff. Publisher specifics (headers, quota signals) live in
the adapter's subclass.
"""

import time
from typing import Dict, Optional

import requests

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class RateLimiter:
    """Keeps request starts at least 1 / max_requests_per_second apart."""

    def __init__(self, max_requests_per_second: float) -> None:
        if max_requests_per_second <= 0:
            raise ValueError("max_requests_per_second must be greater than 0.")
        self.max_requests_per_second = max_requests_per_second
        self._last_request_started_at = 0.0

    @property
    def min_interval_seconds(self) -> float:
        return 1.0 / self.max_requests_per_second

    def wait(self) -> None:
        elapsed = time.monotonic() - self._last_request_started_at
        delay = self.min_interval_seconds - elapsed
        if delay > 0:
            time.sleep(delay)
        self._last_request_started_at = time.monotonic()


class RateLimitedClient:
    """GET with pacing and bounded retries. Raises requests.HTTPError on failure."""

    def __init__(
        self,
        limiter: RateLimiter,
        request_timeout_seconds: float,
        max_retries: int,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be zero or greater.")
        self.limiter = limiter
        self.request_timeout_seconds = request_timeout_seconds
        self.max_retries = max_retries
        self.last_headers: Dict[str, str] = {}
        self.last_status_code: Optional[int] = None
        self.status_message = ""

    def headers(self, accept: str) -> Dict[str, str]:
        return {"Accept": accept}

    def backoff_seconds(self, attempt: int) -> float:
        return max(self.limiter.min_interval_seconds * (2**attempt), 1.0)

    def retry_delay_seconds(self, response: requests.Response, attempt: int) -> float:
        """Delay before retrying a retryable response; 0 means don't retry."""
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return max(float(retry_after), self.limiter.min_interval_seconds)
            except ValueError:
                pass
        return self.backoff_seconds(attempt)

    def get(self, url: str, accept: str = "application/json") -> requests.Response:
        headers = self.headers(accept)
        for attempt in range(self.max_retries + 1):
            self.limiter.wait()
            try:
                response = requests.get(
                    url,
                    headers=headers,
                    timeout=self.request_timeout_seconds,
                )
            except requests.RequestException as exc:
                if attempt < self.max_retries:
                    time.sleep(self.backoff_seconds(attempt))
                    continue
                self.status_message = "Request error from %s: %s" % (url, exc)
                raise

            self.last_headers = dict(response.headers)
            self.last_status_code = response.status_code

            if response.status_code == 200:
                self.status_message = "data retrieved"
                return response

            if response.status_code in RETRYABLE_STATUS and attempt < self.max_retries:
                delay = self.retry_delay_seconds(response, attempt)
                if delay > 0:
                    time.sleep(delay)
                    continue

            self.status_message = "HTTP %s Error from %s: %s" % (
                response.status_code,
                url,
                response.text,
            )
            raise requests.HTTPError(self.status_message)

        raise requests.HTTPError("Request failed after retries: %s" % url)

    def get_json(self, url: str):
        return self.get(url, accept="application/json").json()
