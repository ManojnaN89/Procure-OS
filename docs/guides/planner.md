# Planner guide

Start on **Dashboard** for shortages and stock checks. Use **Material Planning** for runs and follow-up.

## Run MRP

1. In **Demand Imports**, open **Load from the ERP**. Choose the file kind, check the file, fix any refused rows and load it. **Import history** shows the orders and changes. Stores can also load files. An ERP requisition is made by the system, so it needs no approval at any value.
2. Open **MRP** and choose **Run MRP**. The dialog starts at your place. Choose a place to plan its open orders together, or choose one production order. A new run saves the figures it used and supersedes overlapping unreleased runs at that place.
3. Open **Net requirements** to check demand, stock, safety stock and order dates. In **BOM tree**, expand Make items to see their components. MRP rounds planned quantities up for items counted in whole units. Lengths and weights keep their decimals.
4. Choose **Release shortages** from the preview, or use the release button on the full run. Review and confirm the buy items. This raises material requests and a stock check for the storekeeper. The make lines stay on the plan. A request made by this planning run is made by the system, so it needs no approval at any value.

NOS, SET and EA use whole quantities by default. An item master can override this with the `whole_numbers_only` attribute.

## Follow up

- **Material Shortages** shows what the store cannot cover. Check **Plan tracker** to follow the line through the stock check, purchase request and quotation.
- Use **Planning Exceptions** for changes in demand and supply that will arrive too late. Ask the storekeeper to confirm a stock check if it is waiting.
- Open **Master Data** to read **Items**, **Bills of Material** and **Locations**. If an ERP value is wrong, ask the administrator to arrange the correction.
