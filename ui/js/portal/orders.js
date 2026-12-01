const PortalOrders = {
  render(host, no) {
    if (no) return this.detail(host, no);
    host.innerHTML = PortalUI.heading("Purchase Orders") + '<div class="portal-stack" data-order-list></div>';
    const list = host.querySelector("[data-order-list]");
    return PortalUI.paged(list, "/orders", "Loading purchase orders…", (items) => {
      list.innerHTML = items.length ? PortalUI.table(["Purchase order", "Version", "Status", "Your answer"], items.map((order) => [
        UI.recordButton(order.no),
        PortalUI.text(order.version), PortalUI.status(order.status), PortalUI.status(order.answer_status),
      ]), { keys: items.map((order) => order.no), open: true }) : UI.emptyState({ title: "No purchase orders yet" });
      if (!items.length) return;
      const table = list.querySelector(".suite-table-scroll");
      table.dataset.portalBound = "";
      UI.bindTable(table, { onOpen: (no, opener) => {
        const order = items.find((item) => item.no === no);
        PortalUI.preview(host, opener, {
          title: "Purchase order", number: no, status: PortalUI.status(order.status), href: `#/orders/${encodeURIComponent(no)}`,
          facets: [["Version", PortalUI.text(order.version)], ["Your answer", PortalUI.status(order.answer_status)]],
        });
      } });
    });
  },

  detail(host, no) {
    host.innerHTML = UI.backLink("#/orders", "Purchase Orders") + '<div class="portal-stack" data-order-detail></div>';
    const detail = host.querySelector("[data-order-detail]");
    return PortalUI.load(detail, "Loading the purchase order…",
      () => PortalAPI.json(`/orders/${encodeURIComponent(no)}`), (order) => this.paintDetail(detail, order));
  },

  paintDetail(host, order) {
    const pdfPath = order.pdf_url?.startsWith(PortalAPI.base + "/orders/")
      ? order.pdf_url.slice(PortalAPI.base.length) : null;
    host.innerHTML = UI.objectHeader({
      title: order.no, status: PortalUI.status(order.status),
      facets: [["Version", PortalUI.text(order.version)], ["Your answer", PortalUI.status(order.answer_status)]],
      actions: pdfPath ? '<button type="button" class="btn" data-order-pdf>Download order PDF</button>' : "",
    }) + (pdfPath ? PortalUI.notice() : "") +
      UI.card({ title: "Delivery Schedule", body: order.lines.length ? PortalUI.table(
        ["Line", "Item", "Quantity", "Unit price", "Delivery date"], order.lines.map((line) => [
          PortalUI.text(line.line_no), PortalUI.item(line),
          `${escapeHtml(PortalUI.quantity(line.qty, line.uom))}`,
          escapeHtml(PortalUI.money(line.unit_price, line.currency)), PortalUI.date(line.delivery_on),
        ])) : UI.emptyState({ title: "No lines on this order", compact: true }) }) +
      '<div data-order-answer></div>';

    if (pdfPath) {
      const button = host.querySelector("[data-order-pdf]");
      const notice = host.querySelector("[data-message]");
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          const response = await PortalAPI.response(pdfPath, { accept: "application/pdf" });
          const file = await response.blob();
          if (!host.isConnected) return;
          if (file.type.split(";")[0] !== "application/pdf") throw new Error("The order PDF could not be opened.");
          const url = URL.createObjectURL(file);
          const link = document.createElement("a");
          link.href = url;
          link.download = `${String(order.no).replace(/[^a-z0-9_-]/gi, "_")}-v${order.version}.pdf`;
          link.click();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
        } catch (error) {
          if (host.isConnected) PortalUI.message(notice, PortalUI.error(error), true);
        } finally { button.disabled = false; }
      });
    }
    // An accepted order can still be the subject of a later change request.
    if (order.status === "sent" && ["unanswered", "accepted"].includes(order.answer_status)) {
      this.answer(host.querySelector("[data-order-answer]"), order);
    }
  },

  answer(host, order) {
    const canAnswer = order.answer_status === "unanswered";
    const changeLines = order.lines.map((line) => {
      const no = escapeHtml(line.line_no);
      return `<fieldset class="portal-line" data-change-line="${no}">
        <legend>Line ${no} · ${PortalUI.text(line.description || line.item_name || "Item")}${line.item_code ? ` <span class="doc-no cell-muted">${PortalUI.text(line.item_code)}</span>` : ""}</legend>
        <div class="portal-fields">
          ${PortalUI.dateField("New delivery date", `delivery_on-${no}`)}
          <label>New quantity<input name="qty-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,4})?"></label>
          <label>New unit price (${escapeHtml((line.currency || "INR") === "INR" ? "₹" : line.currency)})<input name="unit_price-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,2})?"></label>
        </div>
      </fieldset>`;
    }).join("");
    host.innerHTML = UI.card({ title: canAnswer ? "Order Response" : "Change Request", body: `
      <form class="portal-form">
        <label>Answer<select name="answer" required>
          ${canAnswer ? '<option value="">Choose an answer</option><option value="accept">Accept</option><option value="decline">Decline</option>' : ""}
          <option value="change">Ask for a change</option>
        </select></label>
        <div class="portal-stack" data-order-changes>
          ${changeLines}
        </div>
        <label data-order-reason>Reason<textarea name="reason" rows="3" maxlength="500"></textarea></label>
        <div class="btn-row"><button type="submit" class="btn btn-primary">Send answer</button></div>
        ${PortalUI.notice()}
      </form>` });
    const form = host.querySelector("form");
    const changes = form.querySelector("[data-order-changes]");
    const changeFields = [...changes.querySelectorAll("input")];
    const reason = form.elements.reason;
    const update = () => {
      const answer = form.elements.answer.value;
      changes.hidden = answer !== "change";
      changeFields.forEach((field) => { field.disabled = changes.hidden; });
      reason.required = ["decline", "change"].includes(answer);
      reason.disabled = !reason.required;
      reason.closest("label").hidden = !reason.required;
    };
    form.elements.answer.addEventListener("change", update);
    update();
    const write = PortalAPI.writer();
    PortalUI.bind(form, async (data) => {
      const answer = data.get("answer");
      const fields = ["delivery_on", "qty", "unit_price"];
      const proposals = answer === "change" ? order.lines.flatMap((line) => fields.flatMap((field) => {
        const value = data.get(`${field}-${line.line_no}`)?.trim();
        return value ? [{ line_no: line.line_no, field, value }] : [];
      })) : [];
      const explanation = data.get("reason")?.trim() || null;
      if (answer !== "accept" && !explanation) throw new Error("Enter a reason for your answer.");
      if (answer === "change" && !proposals.length) throw new Error("Enter at least one change.");
      const result = await write(`/orders/${encodeURIComponent(order.no)}/answer`, "POST", {
        po_version: order.version, answer, changes: proposals, reason: explanation,
      });
      if (!host.isConnected) return;
      const note = {
        accepted: "The buyer can now see your acceptance.",
        declined: "Your reason was sent to the buyer.",
        change_pending: "The buying company will review your request.",
        change_applied: "Reload the order to see the updated schedule.",
      };
      host.innerHTML = UI.card({ title: "Answer Sent", actions: PortalUI.status(result.status), body: `
        <p role="status">${escapeHtml(Object.hasOwn(note, result.status) ? note[result.status] : "The buyer can now see your answer.")}</p>
        <button class="btn" type="button" data-reload-order>Reload order</button>` });
      host.querySelector("[data-reload-order]").addEventListener("click", () => PortalApp.show());
    });
  },
};
