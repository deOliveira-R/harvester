"""Configuration loading for Elsevier API access."""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional


DEFAULT_CONFIG_PATH = Path("config/elsevier.json")
DEFAULT_ENV_PATH = Path(".env")
DEFAULT_MAX_REQUESTS_PER_SECOND = 1.0


@dataclass(frozen=True)
class ElsevierSettings:
    api_key: str
    inst_token: Optional[str]
    num_results: int
    data_dir: Path
    inventory_db_path: Path
    max_requests_per_second: float
    request_timeout_seconds: float
    max_retries: int
    scopus_use_cursor: bool


def _parse_env_file(path: Path) -> Dict[str, str]:
    if not path.exists():
        return {}

    values: Dict[str, str] = {}
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue

            key, value = stripped.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key.startswith("export "):
                key = key[len("export ") :].strip()
            if key:
                values[key] = value

    return values


def _first_value(*values: Any, default: Any = None) -> Any:
    for value in values:
        if value is not None and value != "":
            return value
    return default


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def load_settings(
    config_path: Optional[Path] = None,
    env_path: Optional[Path] = DEFAULT_ENV_PATH,
) -> ElsevierSettings:
    """Load JSON config, then .env, then process environment overrides."""
    path = config_path or DEFAULT_CONFIG_PATH
    raw: Dict[str, Any] = {}

    if path.exists():
        with path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)

    env_file = _parse_env_file(env_path) if env_path else {}

    api_key = (
        _first_value(
            os.environ.get("ELSEVIER_API_KEY"),
            env_file.get("ELSEVIER_API_KEY"),
            raw.get("apikey"),
            raw.get("api_key"),
            default="",
        )
        or ""
    ).strip()
    if not api_key or api_key == "replace-with-your-elsevier-api-key":
        raise RuntimeError(
            "Missing Elsevier API key. Set ELSEVIER_API_KEY in .env or create "
            "config/elsevier.json from config/elsevier.example.json."
        )

    inst_token = (
        _first_value(
            os.environ.get("ELSEVIER_INST_TOKEN"),
            env_file.get("ELSEVIER_INST_TOKEN"),
            raw.get("insttoken"),
            raw.get("inst_token"),
            default="",
        )
        or ""
    ).strip() or None

    num_results = int(
        _first_value(
            os.environ.get("ELSEVIER_NUM_RESULTS"),
            env_file.get("ELSEVIER_NUM_RESULTS"),
            raw.get("num_results"),
            raw.get("numRes"),
            default=25,
        )
    )
    data_dir = Path(
        _first_value(
            os.environ.get("ELSEVIER_DATA_DIR"),
            env_file.get("ELSEVIER_DATA_DIR"),
            raw.get("data_dir"),
            default="data",
        )
    )
    inventory_db_path = Path(
        _first_value(
            os.environ.get("ELSEVIER_INVENTORY_DB"),
            env_file.get("ELSEVIER_INVENTORY_DB"),
            raw.get("inventory_db_path"),
            default=data_dir / "inventory" / "articles.sqlite",
        )
    )
    max_requests_per_second = float(
        _first_value(
            os.environ.get("ELSEVIER_MAX_REQUESTS_PER_SECOND"),
            env_file.get("ELSEVIER_MAX_REQUESTS_PER_SECOND"),
            raw.get("max_requests_per_second"),
            default=DEFAULT_MAX_REQUESTS_PER_SECOND,
        )
    )
    if max_requests_per_second <= 0:
        raise RuntimeError("ELSEVIER_MAX_REQUESTS_PER_SECOND must be greater than 0.")

    request_timeout_seconds = float(
        _first_value(
            os.environ.get("ELSEVIER_REQUEST_TIMEOUT_SECONDS"),
            env_file.get("ELSEVIER_REQUEST_TIMEOUT_SECONDS"),
            raw.get("request_timeout_seconds"),
            default=60,
        )
    )
    max_retries = int(
        _first_value(
            os.environ.get("ELSEVIER_MAX_RETRIES"),
            env_file.get("ELSEVIER_MAX_RETRIES"),
            raw.get("max_retries"),
            default=3,
        )
    )
    if max_retries < 0:
        raise RuntimeError("ELSEVIER_MAX_RETRIES must be zero or greater.")

    scopus_use_cursor = _as_bool(
        _first_value(
            os.environ.get("ELSEVIER_SCOPUS_USE_CURSOR"),
            env_file.get("ELSEVIER_SCOPUS_USE_CURSOR"),
            raw.get("scopus_use_cursor"),
            default=False,
        )
    )

    return ElsevierSettings(
        api_key=api_key,
        inst_token=inst_token,
        num_results=num_results,
        data_dir=data_dir,
        inventory_db_path=inventory_db_path,
        max_requests_per_second=max_requests_per_second,
        request_timeout_seconds=request_timeout_seconds,
        max_retries=max_retries,
        scopus_use_cursor=scopus_use_cursor,
    )
