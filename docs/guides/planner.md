# Planner guide

Start on **Dashboard** for shortages and stock checks. Use **Planning** for production orders, MRP runs and follow-up.

## Run MRP

If the company's ERP sends its own MRP results, **MRP** shows them and does not offer **Run MRP**.

1. In **Demand imports**, open **Load from the ERP**. Choose the file kind, check the file, fix any rows left out and load it. **Import history** shows the orders and changes. Stores can also load files. An ERP requisition is made by the system, so it needs no approval at any value.
2. Open **MRP** and choose **Run MRP**. The dialog starts at your place. Choose a place to plan its open orders together, or choose one production order. A new run saves the figures it used and supersedes overlapping unreleased runs at that place.
3. Open the run from **MRP runs** to check demand, stock, safety stock and order dates. Expand Make items to see their components. MRP rounds planned quantities up for items counted in whole units. Lengths and weights keep their decimals.
4. Choose **Release** from the preview, or use the release button on the full run. Review and confirm the buy items. This raises material requests and a stock check for the storekeeper. The make lines stay on the plan. A request made by this planning run is made by the system, so it needs no approval at any value.

NOS, SET and EA use whole quantities by default. An item master can override this with the `whole_numbers_only` attribute.

## Follow up

- **Shortages** shows what the store cannot cover. Check **Production orders** to follow the line through the stock check, purchase request and quotation.
- Use **Planning exceptions** for changes in demand and supply that will arrive too late. Ask the storekeeper to confirm a stock check if it is waiting.
- Open **Master Data** for **Items**, **Bills of material** and **Locations**. In a company with an ERP they are read only here: if a value is wrong, have it corrected in the ERP. In a standalone company use **Upload items** or **Upload bills of material**: check the file, read what it would change, then load it. A company that makes nothing has no bills of material and no MRP.
- To change one bill without a file (standalone only), open it under **Bills of material** and choose **Edit bill**. Change a **Quantity per** or **Scrap %**, **Remove** a component or **Add component**, choose the date it is **In force from** (today or later) and give a **Reason**, then **Save new version**. The version before stays in the bill's history. A bill that would come round to itself is refused. Run MRP again for the orders the toast names: a plan made before the change can no longer be released.
- To change an open production order or sales order line, open **Demand imports** → **Open orders** and choose **Change**: a new quantity, a new need-by, or zero to cancel, with a reason. It is applied exactly as if the order had been sent again in a file: more buys only the difference, less cuts what the buyer does not have yet and releases stock, and what the buyer already ordered becomes a case. Orders the ERP sends are changed in the ERP.
