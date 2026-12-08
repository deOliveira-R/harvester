"""The enclave's shared content-addressed pool (D52). Every file Harvester keeps goes here.

Layout `{root}/{ab}/{cd}/{sha256}`, the same as Grimoire's store, so both sides find a
file from its hash alone. Writes go to `{root}/tmp/<uuid>`, are fsynced, hashed and
renamed into place; if the target already exists the bytes are identical, and the
temporary file is dropped. Nothing here deletes a pool file: that is the GC's job,
for sha256s no one holds a ref on (pool.refs, written by harvester.core.db).

The path rule comes from grimoire-contracts (one rule for both sides). The writer here
is Harvester's own, stricter than the package's: it hashes the bytes on disk after the
fsync rather than the bytes in memory, fsyncs the directory after the rename, and sets
the setgid directory mode and read-only file mode D52 asks for.
"""

import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from grimoire_contracts.pool import pool_path

DIR_MODE = 0o2775  # setgid: service users share the pool's group (D52)
FILE_MODE = 0o444  # content-addressed files never change


@dataclass(frozen=True)
class StoredFile:
    sha256: str
    size_bytes: int
    path: Path


def path_for(root: Path, sha256: str) -> Path:
    """D52's layout, {root}/{ab}/{cd}/{sha256}, as grimoire-contracts defines it."""
    return pool_path(root, sha256)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _makedirs(path: Path) -> None:
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for directory in reversed(missing):
        try:
            directory.mkdir()
        except FileExistsError:
            continue
        os.chmod(directory, DIR_MODE)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _place(root: Path, tmp: Path, sha256: str, size: int) -> StoredFile:
    """Move a finished temporary file to its content address (or drop it if one is there)."""
    target = path_for(root, sha256)
    if target.exists():
        tmp.unlink()
    else:
        _makedirs(target.parent)
        os.chmod(tmp, FILE_MODE)
        os.rename(tmp, target)
        _fsync_dir(target.parent)
    return StoredFile(sha256, size, target)


def _tmp_path(root: Path) -> Path:
    tmp_dir = Path(root) / "tmp"
    _makedirs(tmp_dir)
    return tmp_dir / uuid.uuid4().hex


def write_bytes(root: Path, data: bytes) -> StoredFile:
    tmp = _tmp_path(root)
    with tmp.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    # Hash what is on disk, not what we meant to write.
    return _place(root, tmp, sha256_of(tmp), tmp.stat().st_size)


def copy_in(root: Path, source: Path) -> StoredFile:
    """Copy a file that is already on disk into the pool (the source is left alone)."""
    tmp = _tmp_path(root)
    with Path(source).open("rb") as src, tmp.open("wb") as dst:
        for block in iter(lambda: src.read(1 << 20), b""):
            dst.write(block)
        dst.flush()
        os.fsync(dst.fileno())
    return _place(root, tmp, sha256_of(tmp), tmp.stat().st_size)
