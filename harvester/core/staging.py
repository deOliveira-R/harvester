"""Every file Harvester writes or registers goes through here.

H0 keeps the prototype's paths (the caller chooses them). D34's content-addressed
layout, staging/<sha256[0:2]>/<sha256>, replaces this after H0, in this one module.
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class StagedFile:
    path: Path
    sha256: str
    size_bytes: int


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def write_file(path: Path, data: bytes) -> StagedFile:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return StagedFile(path, hashlib.sha256(data).hexdigest(), len(data))


def describe(path: Path) -> StagedFile:
    """Hash a file that is already on disk (e.g. one registered from a local path)."""
    return StagedFile(path, sha256_of(path), path.stat().st_size)
