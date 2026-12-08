"""The enclave's shared content-addressed pool (D52). Every file Harvester keeps goes here.

The layout and write rule are grimoire-contracts' (one implementation for both sides):
`{root}/{ab}/{cd}/{sha256}`; writes go to `{root}/tmp/<uuid>`, are fsynced, hashed from
disk and renamed into place, the directory is fsynced, directories are setgid 2775 and
files 0444. Nothing here deletes a pool file: that is the GC's job, for sha256s no one
holds a ref on (pool.refs, written by harvester.core.db).
"""

from grimoire_contracts.pool import (  # noqa: F401  (re-exported for Harvester's callers)
    DIR_MODE,
    FILE_MODE,
    PoolError,
    StoredFile,
    copy_in,
    pool_path,
    sha256_of,
    verify,
    write_bytes,
)

path_for = pool_path
