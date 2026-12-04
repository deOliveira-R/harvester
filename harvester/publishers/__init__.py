"""Publisher adapters, by key."""

from typing import Any, Dict, Type

from harvester.core.config import ConfigSource


def adapters() -> Dict[str, Type[Any]]:
    from .elsevier import Elsevier

    return {Elsevier.key: Elsevier}


def load(key: str, source: ConfigSource) -> Any:
    try:
        cls = adapters()[key]
    except KeyError:
        raise SystemExit("Unknown publisher: %s (known: %s)" % (key, ", ".join(adapters())))
    return cls(source)
