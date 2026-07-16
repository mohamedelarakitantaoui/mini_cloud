-- app/schema.sql - the login demo's one table (Part 6B).
--
-- Apply it once (PowerShell 5.1 syntax; psql runs INSIDE the DB container):
--
--     Get-Content app\schema.sql | docker exec -i app-db-1 psql -U appuser -d appdb
--
-- IF NOT EXISTS makes re-applying harmless, matching cloudctl's
-- everything-is-idempotent rule.

CREATE TABLE IF NOT EXISTS users (
    id            SERIAL PRIMARY KEY,          -- auto-incrementing user id
    username      TEXT UNIQUE NOT NULL,        -- UNIQUE: signup enforces one account per name
    password_hash TEXT NOT NULL,               -- salted hash, NEVER the plaintext password
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
