# Planner guide

Start on **Dashboard** for shortages and stock checks. Use **Planning** for production orders, MRP runs and follow-up.

## Sales orders

Load sales orders in **Demand imports** (file kind Sales orders). Each line needs the product and the stock location it ships from. The import says what each line became: a made product gets a production order for **Run MRP** (unless your ERP sends production orders), a bought product is checked against stock and only the shortfall is bought, and a subcontracted product is bought from its subcontractor. Send the line again to change it or with status `cancelled` to cancel it: what it made follows, and the buyer gets a high-priority case when an order is already with the supplier.

## With Autopilot on

When the company's Autopilot policy is enabled (and not in trial), the chain runs by itself: a production order with no components from the ERP, or one a sales order made, is planned by MRP for its place and released through the release guard; the store check on it is confirmed by Autopilot, and what is short goes into approval as a purchase request. A company whose ERP plans material never runs MRP here: its MRP results are the demand. Each step keeps its checks: if the policy keeps **MRP** with a person, the release guard holds a run, or stock on quality hold could cover a need, the step stops and its owner gets a task that says why. With Autopilot off, everything below is done by hand as before.

## Run MRP

If the company's ERP sends its own MRP results, **MRP** shows them and does not offer **Run MRP**.

1. In **Demand imports**, open **Load from the ERP**. Choose the file kind, check the file, fix any rows left out and load it. **Import history** shows the orders and changes. Stores can also load files. An ERP requisition is made by the system, so it needs no approval at any value.
2. Open **MRP** and choose **Run MRP**. The dialog starts at **All places**: one run for each place with open production orders (in your places only), each netted on that place's own stock and supply, never another place's. The result lists each place's run, any place that could not be planned and why (the other places are still planned), and the items at or below their reorder point; MRP does not request those, the daily replenishment run does. Or choose a place to plan its open orders together, or one production order. A new run saves the figures it used and supersedes overlapping unreleased runs at that place.
   An administrator can switch on the daily MRP run (setting `auto_mrp_run`, off by default): every morning at its hour (setting `mrp_run_hour`, 05:00 India time by default, before the store check at 05:30) the system runs the same all-places sweep, and its release follows the MRP release settings. It does not run when the ERP plans material.
3. Open the run from **MRP runs** to check demand, stock, safety stock and order dates. Expand Make items to see their components. MRP rounds planned quantities up for items counted in whole units. Lengths and weights keep their decimals.
4. Choose **Release** from the preview, or use the release button on the full run. Review and confirm the buy items. This raises material requests and a stock check for the storekeeper. The make lines stay on the plan. A request made by this planning run is made by the system, so it needs no approval at any value.

NOS, SET and EA use whole quantities by default. An item master can override this with the `whole_numbers_only` attribute.

## Follow up

- **Shortages** shows what the store cannot cover. Check **Production orders** to follow the line through the stock check, purchase request and quotation.
- Use **Planning exceptions** for changes in demand and supply that will arrive too late. Ask the storekeeper to confirm a stock check if it is waiting.
- Open **Master Data** for **Items**, **Bills of material** and **Locations**. In a company with an ERP they are read only here: if a value is wrong, have it corrected in the ERP. In a standalone company use **Upload items** or **Upload bills of material**: check the file, read what it would change, then load it. A company that makes nothing has no bills of material and no MRP.
- To change one bill without a file (standalone only), open it under **Bills of material** and choose **Edit bill**. Change a **Quantity per** or **Scrap %**, **Remove** a component or **Add component**, choose the date it is **In force from** (today or later) and give a **Reason**, then **Save new version**. The version before stays in the bill's history. A bill that would come round to itself is refused. Run MRP again for the orders the toast names: a plan made before the change can no longer be released.
- To change an open production order or sales order line, open **Demand imports** → **Open orders** and choose **Change**: a new quantity, a new need-by, or zero to cancel, with a reason. It is applied exactly as if the order had been sent again in a file: more buys only the difference, less cuts what the buyer does not have yet and releases stock, and what the buyer already ordered becomes a case. Orders the ERP sends are changed in the ERP.
