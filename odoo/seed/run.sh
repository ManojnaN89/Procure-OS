#!/bin/sh
set -eu
: "${PGPASSWORD:?Set ODOO_DB_PASSWORD in the owner .env}"
exec odoo shell --no-http < /opt/p2p/seed.py
