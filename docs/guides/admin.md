# Admin guide: rules and automation controls

Open **Company setup** to set up the company, and open it again whenever a step needs another look. Under **Company** (a link at the top of that page) choose **How the company runs**: **Has an ERP** (the ERP owns items and bills of material) or **Standalone** (the Planner keeps them here and MRP runs here). Use **What was loaded** to review items, bills of materials, locations, suppliers and opening stock. Enter a reason when asked. Control changes take effect when saved. The app records the change and emails the director.

## People and rules

Your menu is **Dashboard**, **Company setup**, **Users and roles**, **Rules and settings**, **Integrations** and **Audit and jobs**. Items and bills of material belong to the Planner, and the Exceptions and Monthly review to the Manager.

- Open **Users and roles** → **People**. Use **Add person**, or open a person to tick their **Jobs** and choose **Save jobs**. Under **Other changes** choose **Set approval limit** or **Change manager**. Use **Role permissions** to manage what a role can do.
- Open **Rules and settings**: its pages are **Approval rules**, **Buying rules**, **Policies**, **Automation**, **AI models** and **Email**. In **Approval rules**, manage approval bands. Use **Approvers** to set who decides and **Test approvals** to check where a decision would go. A request a person types is approved automatically at Rs 50,000.00 or less and waits for the Manager only above Rs 50,000, and a request the system makes needs no approval at any value.
- Open **Buying rules** to review **Buying route**, **Supplier selection**, **Touchless orders** and **Price thresholds**. Use **New version** where offered. Earlier decisions keep the version they used. Use **Single-source items** for approved single sources and **Bills without a PO** for category limits and evidence. **Supplier selection** recommends one supplier by default and suggests a split only when the best supplier cannot cover the quantity or date, or the split saves at least 2% (the setting), to at most three suppliers.
- Use **Policies** for budget, payment and matching settings. Use **Tolerance history** to see earlier versions. Use **Email** for mailboxes and document wording.

## ERP and master data

Open **Integrations** → **ERP**. Use **Test connection** or **Sync now** on the configured connection, then check the sync log. **ERP master data** shows freshness, field ownership, unit conversions and postings.

In a company that has an ERP, items and bills of material are the ERP's: read-only for everyone, updated by its import. In a standalone company no item field is the ERP's and the Planner loads and changes them. ERP-owned fields in **Items**, **Bills of material** and **Locations** are read-only. Later master data imports add new rows and update allowed fields. Existing rows stay if the file leaves them out. After go-live, opening stock and bank accounts are controlled separately.

## Go live

1. Clear the blockers at the top of **Company setup**. Each finding shows its owner and where to fix it. Use **Check again** to refresh readiness.
2. Request cutover from **Company setup**. Once the platform team starts cutover, Finance opens **Go-live** and uses **Load documents**. Use **Check files** first, fix refused rows, then switch to **Load files** and give a reason. Review the control totals.
3. When cutover is ready, choose **Go live** at the top of **Company setup**, enter a reason and confirm.

## Automation and audit

Under **Automation**, review the **Autopilot policy** and what each capability can do. Use **Emergency stop** → **Stop automation** with a reason to halt automatic actions. Use **Resume automation** to restart them. A supplier price change is never accepted automatically, whatever its size; every one waits for the buyer.

Open **Audit and jobs** for the **Audit log**, **Agent runs**, **Rule decisions** and **Model calls**. If a job runs out of retries, open **Background jobs**, choose **Review job**, fix the cause and choose **Run again**.
