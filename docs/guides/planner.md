# Planner guide

You decide what the plant must make and what must be bought, and by when, so production starts on time.

## What you see when you log in

**My work** is where you land: the plan lines whose next step is yours, each with the stage it waits at, and a button to
that record. **Decisions** is one list of anything waiting for your decision. **Plan to RFQ** shows every line from the
ERP sync to the RFQ; **MRP** is where a run starts and its figures are read. **Items**, **Bills of material** and **Locations** are in
the Master data group below those seven, and show what the ERP sent, read only.

## The ERP sync is not yours

The Admin owns the **ERP connection**: connecting, testing it, syncing it now and reading its log. You read what it sent. Items, bills of materials, stock and the production plan arrive from it; the screens mark them "Source: ERP (simulated) · synced …" and nothing on them is edited. A wrong lead time, make-or-buy flag, minimum lot or BOM line is the Admin's to correct, not yours.

## Run MRP

1. Open **MRP**. The top says which production plan and which run are on screen, and when and by whom it was made.
2. Click **Run MRP**. It reads the open production orders, the bills of materials and the stock, explodes the plan level by level, and saves the run with the figures it used.
3. A later run replaces the earlier one: the older run stays in the list, marked superseded, and keeps its own figures. Nothing is bought or made by a run.

## Read the netting

Each line shows the item, its level and the parent that asked for it, then gross, stock, incoming, safety, net, planned quantity, the order-by date and make or buy.

Free stock is what can be used: quarantine and blocked stock never count, and safety stock is kept back. Incoming counts only when the supplier has acknowledged it and it is promised by the need-by date. The net is gross plus safety, less usable stock and less incoming, never below zero. The planned quantity is the net, raised to the item's minimum lot. Scrap is added on a line and a make item's parts take its planned quantity, not its gross. The order-by date is the lead time counted back on working days.

## Release the buy lines

On a run that is not yet released, click **Release** (the button names how many buy items). It raises a material request for each buy line, with the quantity MRP netted and the need-by date, and makes a **Store check** for the storekeeper. It sets no stock aside and buys nothing: the storekeeper confirms the check.

After that confirmation, **Shortages** lists what the shelf could not cover, and the draft request goes for approval. Once approved, **Quotations** holds the requests for quotation until the buyer confirms and sends them; the buyer takes it from there.

## What stays a planned production order

Make lines are never released to buying. They stay planned production orders on the run, so the shop knows what to build and when to start. The parts under a make item were already netted against its planned quantity, so nothing is counted twice.

There is no shop-floor step here: confirming that an order was built happens in the plant's own system. A make item with no bill of materials cannot be exploded; ask the Admin to add its BOM.

## If you are stuck

Only a planner or an administrator may run MRP or release a run. A run marked superseded has been replaced: release the latest one. A store check nobody confirms leaves its lines short with nothing bought, so ask the storekeeper to confirm it on **Store check**. A refused action says why, in words.
