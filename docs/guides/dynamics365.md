# Microsoft Dynamics 365

## Register the integration in Azure

1. In Microsoft Entra ID, open **App registrations**, create a single-tenant app, and copy the directory (tenant) ID and application (client) ID. Under **Certificates & secrets**, create a client secret and copy its **Value**. Record the HTTPS origin of the Dynamics environment for the app’s resource URL. [Microsoft app registration guide](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app)
2. For Finance and Operations, Microsoft lists **Microsoft Dynamics ERP** under **API permissions**. Follow its web-app permission and consent instructions. Under **System administration → Setup → Microsoft Entra applications**, register the client ID against a dedicated Dynamics service user. Give that user read access to the chosen entities for one legal entity and permission to run the posting action only if you enable outbound orders. The app-only token uses the environment URL with `/.default`. [Finance and Operations authentication](https://learn.microsoft.com/en-us/dynamics365/fin-ops-core/dev-itpro/data-entities/services-home-page#authentication)
3. For Dataverse, create an **application user** for the app in the target environment and assign a role scoped to the mapped tables and legal entity. The application user’s role grants the app-only access. Delegated impersonation is for user sign-in flows. [Dataverse OAuth](https://learn.microsoft.com/en-us/power-apps/developer/data-platform/authenticate-oauth), [Manage application users](https://learn.microsoft.com/en-us/power-platform/admin/manage-application-users)

## Set up the ProcureOS connection

The owner provisions the connection from the platform terminal. Save the public profile outside the repo. Enter the secret at the hidden prompt and rotate it by running the same command again. ProcureOS encrypts the value with its existing tenant encryption key and records the change in the audit log.

```json
{
  "driver": "dynamics365",
  "api": "finance_operations",
  "resource_url": "https://dynamics.example",
  "tenant_id": "00000000-0000-0000-0000-000000000001",
  "client_id": "00000000-0000-0000-0000-000000000002",
  "company": "IN01",
  "enabled_entities": ["item_master", "supplier_master"],
  "modified_field": "modifiedon"
}
```

From `backend/` in the app environment, replace `company-slug` and the profile file path with your own.

```powershell
python -c "import json; from pathlib import Path; from getpass import getpass; from sqlalchemy.orm import Session; from p2p.erp import sync; from p2p.platform import routing; from p2p.platform.sod import Actor; slug='company-slug'; db=Session(routing.engine_for(slug)); sync.set_connection(db, Actor('service', 'cli'), tenant=slug, kind='api', config=json.loads(Path('path-to-dynamics-profile.json').read_text(encoding='utf-8')), client_secret=getpass('Entra client secret: ')); db.close()"
```

Open **Data → ERP**, use **Test connection**, then **Sync now**. In the run log, open a refused row to see what to correct before retrying. A refused feed keeps its last accepted checkpoint.

When replacing a source with prior syncs, reconcile pending postings first. Confirm the source change by setting `bootstrap_from` in the public profile to the source name shown in the provisioning message.

## What syncs

| Direction | Dynamics data | ProcureOS |
| --- | --- | --- |
| In | Released products and vendors | Item and supplier masters, subject to field ownership |
| In | Purchase requisition lines | ERP requisition demand, under the company’s request mode |
| In | Confirmed open PO headers and lines | Open orders, retaining the native order and whole-number line references |
| In | Product receipt lines | ERP goods receipts in ERP receiving mode, linked to the corresponding PO item and unit |
| In | Vendor invoice headers | ERP invoice observations for reconciliation |
| Out | Approved ProcureOS purchase order version | PO handoff and Dynamics PO-number acknowledgement |

Finance and Operations uses `/data`. The built-in profile starts with `ReleasedProductsV2`, `VendorsV2`, `PurchaseRequisitionLines`, `PurchaseOrderHeadersV2`, `PurchaseOrderLines`, `ProductReceiptLines` and `VendorInvoiceHeaders`. Check the tenant’s `$metadata` for the actual public entities and properties. Dataverse uses `/api/data/v9.2` and needs explicit collection and field mappings for each enabled feed, including `po_headers` when `open_po` is enabled. Each `entities` entry accepts `collection`, `fields` (platform column to OData property) and `statuses` (source value to platform value). For example, `"entities": {"item_master": {"collection": "msdyn_sharedproductdetails", "fields": {"code": "msdyn_itemnumber", "name": "msdyn_name", "category_code": "cr1_categorycode"}}}` illustrates the mapping shape. [Finance and Operations OData](https://learn.microsoft.com/en-us/dynamics365/fin-ops-core/dev-itpro/data-entities/odata), [Dataverse dual-write mappings](https://learn.microsoft.com/en-us/dynamics365/fin-ops-core/dev-itpro/data-entities/dual-write/mapping-reference)

Every feed must expose the `company_field` (default `dataAreaId`) and a filterable, time-zoned `modified_field` (default `modifiedon`). Use the actual Finance and Operations timestamp property or an integration view that exposes one. Use existing ProcureOS item, vendor, site, category and unit codes in the projection. Supply prices per purchase unit and one stable whole-number ID for each PO line. Reconcile deleted, cancelled or amended ERP POs and receipt reversals through the agreed order and receiving processes.

## Enable PO posting

Set `post_action` to a tenant-side OData POST action or integration collection once it has been installed and tested. It takes `Company`, `IdempotencyKey`, `PlatformOrderNumber`, `PlatformVersion` and `OrderSnapshot`. The snapshot is a JSON string containing the approved header, lines and charges. The action must create or reconcile the complete order atomically, preserve the platform line references for later receipts and use a durable unique key for retries. Return the same `IdempotencyKey` and the Dynamics `PurchaseOrderNumber` after the complete order is committed. A retry with the same key and payload must return the original number. An approved amendment must reconcile with the original Dynamics order under the tenant’s amendment process.

Before enabling production sync, check both company and entity permissions, actual collection and field names, lifecycle states, date and price precision, paging and delta boundaries, receipt links, and the posting action’s handling of retries and duplicate orders in a non-production tenant.
