# Local Apex Odoo connector

The `odoo` Compose profile uses Community `19.0-20261123`, the dedicated `p2p_odoo` Postgres database and role, and a loopback HTTP port. The initial setup installs Inventory, Manufacturing, Sales, Purchase, Accounting and the included LGPL-3 bridge. [Official image and pinned tag](https://raw.githubusercontent.com/docker-library/official-images/master/library/odoo) · [Community source and licence](https://github.com/odoo/odoo/tree/19.0) · [JSON-2 model API](https://raw.githubusercontent.com/odoo/documentation/19.0/content/developer/reference/external_api.rst)

## Seed and connect

1. In the root `.env`, set `POSTGRES_PASSWORD`, `ODOO_DB_PASSWORD`, `ODOO_SEED_LOGIN` (an address ending in `.example`), `ODOO_SEED_PASSWORD` and `ODOO_TENANT` to the platform company slug. The seed creates a separate integration login scoped to that one Odoo company.
2. From the repository root run `python -I datagen/generator/company_profile.py apex`, then `docker compose --profile odoo up -d --wait odoo`. Run `docker compose --profile odoo --profile odoo-seed run --rm -T odoo-seed`. Review the created counts and omissions. Rerunning the seed uses the same source IDs.
3. On the owner terminal run `docker compose --profile odoo --profile odoo-seed run --rm -T -e ODOO_PREPARE=key odoo-seed`. Enter its integration key in `.env` as `ODOO_API_KEY`. Set `ODOO_DATABASE=p2p_odoo`, `ODOO_COMPANY_ID=1` and `ODOO_URL=http://127.0.0.1:8069` for the default database and port. Restart the platform process if it already loaded its settings.
4. In `backend/`, provision the connection for the same tenant using the platform CLI and a JSON file for the connection coordinates.

```json
{"driver":"odoo","url":"http://127.0.0.1:8069","database":"p2p_odoo","company_id":1}
```

```powershell
python -m p2p.cli erp connect apex --kind api --config path/to/odoo-connection.json
python -m p2p.cli erp sync apex
```

The connection defaults to all 24 feeds. Set `page_size` to exercise pagination. The existing connection test, schedule, Sync now, run details and posting routes all use this connection. For an expired checkpoint, re-run provisioning with a new `baseline` identifier after reviewing the source. This clears its freshness evidence and starts a new checkpoint while retaining the source's business references.

Use the existing Autopilot stage settings for local, ERP or off MRP. To run the native scheduler against seeded demand, run `docker compose --profile odoo --profile odoo-seed run --rm -T -e ODOO_PREPARE=plan -e ODOO_PLAN=APEX-DEMO -e ODOO_PLAN_DAY=2026-11-30 odoo-seed` before syncing. The run key makes repeat delivery idempotent. Native scheduler proposals remain linked to their net requirements, and the platform treats the planned-order feed as evidence.

Approved platform POs are confirmed in Purchase and read back under their native numbers. A newer approved platform version can update that mirror while the order has no completed receipt or invoice and its native content still matches the last read-back. Orders with ambiguous item lines or unmapped commercial charges are reported for review. The local Odoo profile disables outgoing supplier mail.

## Replay source preparation

Use a fresh dedicated local Odoo database for replay. Generate the Step 2 dataset with `python -I datagen/generator/company_profile.py apex --replay`. Run the seed command with `-e ODOO_PREPARE=opening`, then generate the scoped key for the replay tenant. At each eligible arrival in `replay/erp_export.csv`, run it with `-e ODOO_PREPARE=replay -e ODOO_REPLAY_DAY=YYYY-MM-DD` before the platform sync. The source refuses to publish out of order and retains the export timestamp on repeated reads. Gross planning inputs become native stock demand before the scheduler produces net results.

The Step 2 replay runner must drive preparation at its export-arrival slot and sync with its pinned observation clock. The runner and independent oracle are maintained with Step 2.
