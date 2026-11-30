#!/bin/sh
set -eu
: "${ODOO_DB_PASSWORD:?Set ODOO_DB_PASSWORD in the owner .env}"

psql --no-psqlrc --set ON_ERROR_STOP=1 <<'SQL'
\getenv odoo_password ODOO_DB_PASSWORD
select 'create role p2p_odoo login nosuperuser nocreatedb nocreaterole noinherit'
where not exists (select 1 from pg_roles where rolname = 'p2p_odoo') \gexec
alter role p2p_odoo password :'odoo_password';
select 'create database p2p_odoo owner p2p_odoo'
where not exists (select 1 from pg_database where datname = 'p2p_odoo') \gexec
revoke connect on database p2p_odoo from public;
SQL
