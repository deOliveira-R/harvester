-- The enclave's shared database (D51): roles, schemas, grants and pool.refs.
--
-- Run once per enclave, as the cluster's superuser, in the enclave database:
--     psql -v ON_ERROR_STOP=1 -d <database> -f deploy/postgres/enclave.sql
-- It is idempotent, so re-running it is safe. Each side creates its own tables
-- (Harvester: harvester.core.db.initialize). This file moves to grimoire-contracts
-- once that package exists (H2).
--
--   harvester  written only by the harvester role
--   grimoire   written only by the grimoire role; harvester has no access
--   c1         versioned views over Harvester's data, owned by harvester (contract C1);
--              Grimoire's only read path into Harvester's data
--   pool       refs(sha256, owner, ref_id): who holds which pool file (D52)

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'harvester') THEN
        CREATE ROLE harvester LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'grimoire') THEN
        CREATE ROLE grimoire LOGIN;
    END IF;
END
$$;

-- Only the two services connect.
DO $$
BEGIN
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT CONNECT, TEMPORARY ON DATABASE %I TO harvester, grimoire', current_database());
END
$$;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

CREATE SCHEMA IF NOT EXISTS harvester AUTHORIZATION harvester;
CREATE SCHEMA IF NOT EXISTS grimoire AUTHORIZATION grimoire;
CREATE SCHEMA IF NOT EXISTS c1 AUTHORIZATION harvester;
CREATE SCHEMA IF NOT EXISTS pool;

REVOKE ALL ON SCHEMA harvester FROM PUBLIC;
REVOKE ALL ON SCHEMA grimoire FROM PUBLIC;
REVOKE ALL ON SCHEMA c1 FROM PUBLIC;
REVOKE ALL ON SCHEMA pool FROM PUBLIC;

-- c1: Grimoire may read whatever views Harvester publishes there, and nothing else.
GRANT USAGE ON SCHEMA c1 TO grimoire;
ALTER DEFAULT PRIVILEGES FOR ROLE harvester IN SCHEMA c1 GRANT SELECT ON TABLES TO grimoire;

-- pool.refs: both sides see every ref (the GC rule needs that); each inserts and
-- deletes only its own. No one updates a ref. FORCE makes the table owner obey the
-- policies too, so no ordinary role can drop the other side's refs.
GRANT USAGE ON SCHEMA pool TO harvester, grimoire;

CREATE TABLE IF NOT EXISTS pool.refs (
    sha256 TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    owner TEXT NOT NULL DEFAULT current_user,
    ref_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (sha256, owner, ref_id)
);
CREATE INDEX IF NOT EXISTS refs_owner_ref ON pool.refs (owner, ref_id);

REVOKE ALL ON pool.refs FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON pool.refs TO harvester, grimoire;

ALTER TABLE pool.refs ENABLE ROW LEVEL SECURITY;
ALTER TABLE pool.refs FORCE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS refs_read ON pool.refs;
DROP POLICY IF EXISTS refs_insert_own ON pool.refs;
DROP POLICY IF EXISTS refs_delete_own ON pool.refs;
CREATE POLICY refs_read ON pool.refs FOR SELECT USING (true);
CREATE POLICY refs_insert_own ON pool.refs FOR INSERT WITH CHECK (owner = current_user);
CREATE POLICY refs_delete_own ON pool.refs FOR DELETE USING (owner = current_user);
