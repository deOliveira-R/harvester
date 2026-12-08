"""Configuration: a JSON file, then a .env file, then the process environment.

Secrets (API keys, tokens) come only from here: the site's config file or the
environment. Nothing in the repo holds a real value (see tests/test_boundaries.py).
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_CONFIG_PATH = Path("config/harvester.json")
DEFAULT_ENV_PATH = Path(".env")


def parse_env_file(path: Path) -> Dict[str, str]:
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


def first_value(*values: Any, default: Any = None) -> Any:
    for value in values:
        if value is not None and value != "":
            return value
    return default


def as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


class ConfigSource:
    """Looks a setting up in the environment, then .env, then the JSON file."""

    def __init__(self, raw: Dict[str, Any], env_file: Dict[str, str]) -> None:
        self.raw = raw
        self.env_file = env_file

    @classmethod
    def load(
        cls,
        config_path: Optional[Path] = None,
        env_path: Optional[Path] = DEFAULT_ENV_PATH,
    ) -> "ConfigSource":
        path = config_path or DEFAULT_CONFIG_PATH
        raw: Dict[str, Any] = {}
        if path.exists():
            with path.open("r", encoding="utf-8") as handle:
                raw = json.load(handle)
        return cls(raw, parse_env_file(env_path) if env_path else {})

    def section(self, name: str) -> "ConfigSource":
        """The JSON sub-object for one publisher; the environment is shared."""
        publishers = self.raw.get("publishers") or {}
        return ConfigSource(publishers.get(name) or {}, self.env_file)

    def get(self, env_name: str, *json_keys: str, default: Any = None) -> Any:
        return first_value(
            os.environ.get(env_name),
            self.env_file.get(env_name),
            *(self.raw.get(key) for key in json_keys),
            default=default,
        )


@dataclass(frozen=True)
class HarvesterSettings:
    """Where Harvester keeps things: the enclave database (a libpq conninfo string,
    D51), the shared pool (D52), and a data directory for logs and reports."""

    data_dir: Path
    database: str
    pool_root: Path
    grimoire_url: str = ""
    grimoire_token: str = ""

    @classmethod
    def load(cls, source: ConfigSource) -> "HarvesterSettings":
        data_dir = Path(source.get("HARVESTER_DATA_DIR", "data_dir", default="data"))
        return cls(
            data_dir=data_dir,
            database=str(source.get("HARVESTER_DATABASE", "database", default="")),
            pool_root=Path(source.get("HARVESTER_POOL", "pool_root", default=data_dir / "pool")),
            grimoire_url=str(source.get("GRIMOIRE_URL", "grimoire_url", default="")),
            grimoire_token=str(source.get("GRIMOIRE_TOKEN", "grimoire_token", default="")),
        )
