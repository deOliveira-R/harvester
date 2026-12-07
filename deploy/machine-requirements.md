# Machine requirements

What Harvester needs from the host outside its Python virtualenv. The list grows as we
find needs; once the setup is stable it is the request to IT for a formal install.
Python packages are not listed here; `pyproject.toml` has them.

Status: **in use** = we depend on it today, **workaround** = we depend on it but get it
without IT's help, **planned** = needed by a later milestone.

## Packages and services

| Need | Why | Status | Today | Ask IT for |
| --- | --- | --- | --- | --- |
| PostgreSQL 16+ server | enclave database (D51): Harvester's inventory, later Grimoire's | workaround | binaries from the `pgserver` wheel, run as an ordinary user with `deploy/postgres/cluster.sh` | `postgresql-server` (RHEL 10 AppStream), a `postgres` service on boot, data dir on the publisher volume, Unix socket only |
| pgvector, ParadeDB `pg_search` | Grimoire's retrieval (S1) in the same database | planned | `pgserver` bundles pgvector only | both extensions for the installed Postgres version |
| Python 3.12 | Harvester runtime | in use | system `python3.12` | keep it installed |
| rsync, OpenSSH client (ssh, sftp) | pulling from a DMZ or a bare SFTP drop (D54) | planned | present | keep them installed |
| git | deployment from the repo | in use | present | keep it installed |

## Host settings

| Need | Why | Status | Today | Ask IT for |
| --- | --- | --- | --- | --- |
| Start on boot | the database, then the scheduler, must come back after a reboot | planned | manual: `deploy/postgres/cluster.sh start <dir>` | system services, or `loginctl enable-linger` for the service user so user units start at boot |
| Service accounts | D52: separate `harvester` and `grimoire` users sharing one group for the pool | planned | both run as one personal account | two system users and a shared group; pool directories setgid 2775 |
| Publisher volume | the pool, the database and Harvester's data (D37: stays inside) | in use | 500 GB since 2026-12-07 (was 100 GB), writable by ACL for the personal account | owned by the shared group; back-up policy for `postgres/` and `pool/`. Sizing below |
| Outbound HTTPS to the publisher APIs | inventory and fetch | in use | works | keep it allowed |
| Rootless containers (user namespaces) | only if we ever run the compose stack here | not needed now | disabled (`max_user_namespaces = 0`) | nothing yet; the native install above replaces it |

## Sizing the publisher volume

Measured on 2026-12-04 (6,393 works fetched, XML + PDF): average size per work by decade of
publication was 1.0–1.4 MB before 2010, 2.5 MB in the 2010s and 9.4 MB in the 2020s.
For the three D45 journals' research works (36,940), that projects to about **160 GB** of
files. Add 15 GB for Grimoire's working space, ~1 GB for the database, and room for
more journals: 250 GB is the minimum, 300 GB leaves room to grow. Each further
journal costs roughly its works × these per-decade sizes.

## Not needed

- No inbound network ports: the database listens on a Unix socket only. The C1 file
  server (H1+) is the first service that might need one, and only inside the enclave.
- No root at run time.
