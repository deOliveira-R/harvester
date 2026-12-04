"""Rate limiting and retries (ported from the prototype's RateLimitedElsClient)."""

import pytest
import requests

from harvester.core import http
from harvester.publishers.elsevier.client import ElsevierClient, ElsevierSettings


class Resp:
    def __init__(self, status, headers=None, text="{}"):
        self.status_code = status
        self.headers = headers or {}
        self.text = text
        self.content = text.encode()

    def json(self):
        import json
        return json.loads(self.text)


@pytest.fixture
def clock(monkeypatch):
    state = {"now": 1000.0, "sleeps": []}
    monkeypatch.setattr(http.time, "monotonic", lambda: state["now"])

    def sleep(seconds):
        state["sleeps"].append(seconds)
        state["now"] += seconds
    monkeypatch.setattr(http.time, "sleep", sleep)
    return state


def scripted(monkeypatch, responses, seen):
    def get(url, headers, timeout):
        seen.append({"url": url, "headers": headers, "timeout": timeout})
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
    monkeypatch.setattr(http.requests, "get", get)


def settings(**overrides):
    values = dict(api_key="k", inst_token="t", max_requests_per_second=1.0,
                  request_timeout_seconds=60, max_retries=3, scopus_use_cursor=False)
    values.update(overrides)
    return ElsevierSettings(**values)


def test_requests_are_paced_at_the_configured_rate(monkeypatch, clock):
    seen = []
    scripted(monkeypatch, [Resp(200), Resp(200), Resp(200)], seen)
    client = ElsevierClient(settings(max_requests_per_second=2.0))
    for _ in range(3):
        client.get("u")
    assert clock["sleeps"] == [pytest.approx(0.5), pytest.approx(0.5)]


def test_elsevier_headers(monkeypatch, clock):
    seen = []
    scripted(monkeypatch, [Resp(200)], seen)
    ElsevierClient(settings()).get("u", accept="text/xml")
    assert seen[0]["headers"] == {"X-ELS-APIKey": "k", "User-Agent": "elsapy-v0.5.1",
                                  "Accept": "text/xml", "X-ELS-Insttoken": "t"}
    assert seen[0]["timeout"] == 60


def test_no_token_header_without_token(monkeypatch, clock):
    seen = []
    scripted(monkeypatch, [Resp(200)], seen)
    ElsevierClient(settings(inst_token=None)).get("u")
    assert "X-ELS-Insttoken" not in seen[0]["headers"]


def test_retries_5xx_and_429_with_backoff_then_succeeds(monkeypatch, clock):
    seen = []
    scripted(monkeypatch, [Resp(503), Resp(429, {"Retry-After": "7"}), Resp(200)], seen)
    ElsevierClient(settings()).get("u")
    assert len(seen) == 3
    # backoff max(1s * 2**0, 1) after the 503, then Retry-After 7s
    assert 1.0 in clock["sleeps"] and 7.0 in clock["sleeps"]


def test_quota_exceeded_is_not_retried(monkeypatch, clock):
    seen = []
    scripted(monkeypatch, [Resp(429, {"X-ELS-Status": "QUOTA_EXCEEDED - weekly"})], seen)
    with pytest.raises(requests.HTTPError):
        ElsevierClient(settings()).get("u")
    assert len(seen) == 1


def test_gives_up_after_max_retries(monkeypatch, clock):
    seen = []
    scripted(monkeypatch, [Resp(500)] * 4, seen)
    with pytest.raises(requests.HTTPError):
        ElsevierClient(settings(max_retries=3)).get("u")
    assert len(seen) == 4


def test_client_errors_fail_at_once(monkeypatch, clock):
    seen = []
    scripted(monkeypatch, [Resp(403, text="AUTHORIZATION_ERROR")], seen)
    with pytest.raises(requests.HTTPError, match="403"):
        ElsevierClient(settings()).get("u")
    assert len(seen) == 1


def test_connection_errors_are_retried(monkeypatch, clock):
    seen = []
    scripted(monkeypatch, [requests.ConnectionError("x"), Resp(200)], seen)
    ElsevierClient(settings()).get("u")
    assert len(seen) == 2


def test_settings_reject_placeholder_key(monkeypatch, tmp_path):
    from harvester.core.config import ConfigSource
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    source = ConfigSource({"publishers": {"elsevier": {"apikey": "replace-with-your-elsevier-api-key"}}}, {})
    with pytest.raises(RuntimeError, match="Missing Elsevier API key"):
        ElsevierSettings.load(source)


def test_environment_overrides_env_file_and_config(monkeypatch):
    from harvester.core.config import ConfigSource
    monkeypatch.setenv("ELSEVIER_API_KEY", "from-env")
    source = ConfigSource({"publishers": {"elsevier": {"apikey": "from-json"}}}, {"ELSEVIER_API_KEY": "from-dotenv"})
    assert ElsevierSettings.load(source).api_key == "from-env"
    monkeypatch.delenv("ELSEVIER_API_KEY")
    assert ElsevierSettings.load(source).api_key == "from-dotenv"
