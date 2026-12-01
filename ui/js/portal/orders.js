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
        this.open(host, no, opener, (updated) => {
          const order = items.find((item) => item.no === no);
          Object.assign(order, updated);
          const row = opener.closest("tr");
          if (row?.cells.length >= 4) {
            row.cells[2].innerHTML = PortalUI.status(order.status);
            row.cells[3].innerHTML = PortalUI.status(order.answer_status);
          }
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

  options(order) {
    return {
      title: "Purchase order", number: order.no, status: PortalUI.status(order.status),
      owner: order.answer_status === "unanswered" && order.status === "sent" ? "Supplier" : "",
      nextStep: order.status === "sent" && order.answer_status === "unanswered" ? "Send your answer"
        : order.answer_status === "change_pending" ? "Buyer reviews your changes" : "",
      facets: [["Version", PortalUI.text(order.version)], ["Your answer", PortalUI.status(order.answer_status)]],
    };
  },

  items(order) {
    return order.lines.length ? PortalUI.table(
      ["Item", "Quantity", "Unit price", "Delivery date"], order.lines.map((line) => [
        `<details><summary>${PortalUI.item(line)}</summary>${UI.facts([
          ["Order line", PortalUI.text(line.line_no)], ["Price basis", "Issued purchase order"],
        ])}</details>`,
        escapeHtml(PortalUI.quantity(line.qty, line.uom)),
        escapeHtml(PortalUI.money(line.unit_price, line.currency)), PortalUI.date(line.delivery_on),
      ])) : UI.recordEmpty("No items on this order.");
  },

  activity(order) {
    return order.answer_status && order.answer_status !== "unanswered"
      ? [{ title: "Supplier response", detail: PortalUI.labels[order.answer_status]?.[0], date: order.answered_at }] : [];
  },

  canAnswer(order) {
    return order.status === "sent" && ["unanswered", "accepted"].includes(order.answer_status);
  },

  pdfPath(order) {
    return order.pdf_url?.startsWith(PortalAPI.base + "/orders/") ? order.pdf_url.slice(PortalAPI.base.length) : "";
  },

  pdfButton(order) {
    return this.pdfPath(order) ? '<button type="button" class="btn" data-order-pdf>Download order PDF</button>' : "";
  },

  answerButton(order) {
    return this.canAnswer(order) ? `<button type="button" class="btn btn-primary" data-open-answer>
      ${order.answer_status === "unanswered" ? "Answer order" : "Request a change"}</button>` : "";
  },

  open(host, no, opener, onUpdate) {
    const href = `#/orders/${encodeURIComponent(no)}`;
    return PortalUI.recordPreview(host, opener, { title: "Purchase order", number: no, href },
      `/orders/${encodeURIComponent(no)}`, (panel, order, refresh) => {
        onUpdate?.(order);
        UI.refreshPanel(panel, {
          id: "portal-preview", ...this.options(order), href, items: this.items(order), activity: this.activity(order),
          body: '<div data-order-answer></div>' + PortalUI.notice(),
          footer: this.answerButton(order) + this.pdfButton(order),
        });
        this.wireRecord(panel, order, refresh);
        PortalUI.bindTables(panel);
      });
  },

  paintDetail(host, order) {
    host.innerHTML = UI.objectHeader({ ...this.options(order), actions: this.answerButton(order) + this.pdfButton(order) }) +
      `<div class="doc-layout"><div class="doc-main">
        ${UI.card({ title: "Delivery schedule", body: this.items(order) })}
        <div data-order-answer></div>${PortalUI.notice()}
      </div><div class="doc-side">${UI.card({ title: "Activity",
        body: this.activity(order).length ? UI.timeline(this.activity(order)) : UI.recordEmpty("No supplier response recorded.") })}</div></div>`;
    this.wireRecord(host, order, async () => {
      const refreshed = await PortalAPI.json(`/orders/${encodeURIComponent(order.no)}`);
      if (host.isConnected) {
        this.paintDetail(host, refreshed);
        PortalUI.bindTables(host);
      }
    });
  },

  wireRecord(host, order, refresh) {
    const pdfPath = this.pdfPath(order);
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
          UI.actionToast({ number: order.no, outcome: "downloaded", next: { message: "Check your downloads" }, href: `#/orders/${encodeURIComponent(order.no)}` });
        } catch (error) {
          if (host.isConnected) PortalUI.message(notice, PortalUI.error(error), true);
        } finally { button.disabled = false; }
      });
    }
    if (this.canAnswer(order)) {
      const answer = host.querySelector("[data-order-answer]");
      this.answer(answer, order, refresh);
      host.querySelector("[data-open-answer]").onclick = () => answer.querySelector("select")?.focus();
    }
  },

  answer(host, order, refresh) {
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
        ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary">Send answer</button>' })}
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
      const next = {
        accepted: "Acceptance sent to the buyer", declined: "Decline reason sent to the buyer",
        change_pending: "Buyer reviews your changes", change_applied: "Delivery schedule updated",
      }[result.status] || "Buyer can see your response";
      UI.actionToast({ number: order.no, outcome: "response sent", next: { message: next },
        href: `#/orders/${encodeURIComponent(order.no)}` });
      await refresh();
    });
  },
};
