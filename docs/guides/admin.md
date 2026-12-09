# Admin guide: rules and automation controls

Open **Company onboarding** to set up the company. Use **What was loaded** to review items, bills of materials, locations, suppliers and opening stock. Enter a reason when asked. Control changes take effect when saved. The app records the change and emails the director.

## People and rules

- Open **Users and roles** → **People**. Use **Add person**, or open a person to **Add role**, **Set approval limit** or **Change manager**. Use **Role permissions** to manage what a role can do.
- Open **Approval rules** to manage approval bands. Use **Approvers** to set who decides and **Test approvals** to check where a decision would go. A request a person types is approved automatically at Rs 50,000.00 or less and waits for the Manager only above Rs 50,000, and a request the system makes needs no approval at any value.
- Open **Buying rules** to review **Buying route**, **Supplier selection**, **Touchless orders** and **Price thresholds**. Use **New version** where offered. Earlier decisions keep the version they used. Use **Single-source items** for approved single sources and **Bills without a PO** for category limits and evidence. **Supplier selection** recommends one supplier by default and suggests a split only when the best supplier cannot cover the quantity or date, or the split saves at least 2% (the setting), to at most three suppliers.
- Use **Policies** for budget, payment and matching settings. Use **Tolerance history** to see earlier versions. Use **Email** for mailboxes and document wording.

## ERP and master data

Open **Integrations** → **ERP**. Use **Test connection** or **Sync now** on the configured connection, then check the sync log. **ERP master data** shows freshness, field ownership, unit conversions and postings.

ERP-owned fields in **Items**, **Bills of Material** and **Locations** are read-only. Later master data imports add new rows and update allowed fields. Existing rows stay if the file leaves them out. After go-live, opening stock and bank accounts are controlled separately.

## Go live

1. Clear the blockers at the top of **Company onboarding**. Each finding shows its owner and where to fix it. Use **Check again** to refresh readiness.
2. Request cutover from **Company onboarding**. Once the platform team starts cutover, Finance opens **Go-live** and uses **Load documents**. Use **Check files** first, fix refused rows, then switch to **Load files** and give a reason. Review the control totals.
3. When cutover is ready, choose **Go live** at the top of **Company onboarding**, enter a reason and confirm.

## Automation and audit

Under **Automation**, review the **Autopilot policy** and what each capability can do. Use **Emergency stop** → **Stop automation** with a reason to halt automatic actions. Use **Resume automation** to restart them. A supplier price change is never accepted automatically, whatever its size; every one waits for the buyer.

Open **Audit & Jobs** for the **Audit log**, **Agent runs**, **Rule decisions** and **Model calls**. If a job runs out of retries, open **Background jobs**, choose **Review job**, fix the cause and choose **Run again**.
