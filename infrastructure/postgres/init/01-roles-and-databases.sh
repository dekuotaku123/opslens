#!/bin/sh
# Creates OpsLens roles and databases. Executed once by the official postgres
# image on first start (empty data volume). Passwords come from the environment;
# nothing secret is stored in this file.
set -eu

: "${OPSLENS_DB_PASSWORD:?OPSLENS_DB_PASSWORD is required}"
: "${OPSLENS_READONLY_PASSWORD:?OPSLENS_READONLY_PASSWORD is required}"
: "${SHOP_DB_PASSWORD:?SHOP_DB_PASSWORD is required}"

psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-postgres}" --dbname postgres \
  -v opslens_pw="$OPSLENS_DB_PASSWORD" \
  -v ro_pw="$OPSLENS_READONLY_PASSWORD" \
  -v shop_pw="$SHOP_DB_PASSWORD" <<'EOSQL'
CREATE ROLE opslens_app LOGIN PASSWORD :'opslens_pw';
CREATE ROLE opslens_readonly LOGIN PASSWORD :'ro_pw';
CREATE ROLE shop_app LOGIN PASSWORD :'shop_pw';

CREATE DATABASE opslens OWNER opslens_app;
CREATE DATABASE shop OWNER shop_app;

REVOKE ALL ON DATABASE opslens FROM PUBLIC;
REVOKE ALL ON DATABASE shop FROM PUBLIC;
GRANT CONNECT ON DATABASE opslens TO opslens_app, opslens_readonly;
GRANT CONNECT ON DATABASE shop TO shop_app;

-- The diagnostic role can never write, even if a grant is added by mistake.
ALTER ROLE opslens_readonly SET default_transaction_read_only = on;
ALTER ROLE opslens_readonly SET statement_timeout = '5s';

\connect opslens
GRANT USAGE ON SCHEMA public TO opslens_readonly;
\connect shop
ALTER SCHEMA public OWNER TO shop_app;
EOSQL
# SELECT on deployment_events is granted by the backend's Alembic migration
# once the table exists (least privilege: no other table is readable).
