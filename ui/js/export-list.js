/**
 * "Export" on every list page: the list as a CSV file for a spreadsheet. The server makes the file (the same rows the screen
 * shows, as exact text); this only adds the button and saves the download with the login token.
 */
const ExportList = {
  NAMES: {
    requisitions: "requests",
    rfqs: "quotations",
    "purchase-orders": "orders",
    receiving: "receipts",
    invoices: "invoices",
    payments: "payment-runs",
    vendors: "vendors",
    contracts: "contracts",
    inventory: "stock",
    reconciliation: "received-not-invoiced",
  },

  /** Called after a page has drawn. Only a list page (no case id) gets the button, and only once. */
  attach(route, id) {
    const name = this.NAMES[route] || (route.startsWith("report-") ? route : null);
    const bar = document.querySelector("#appContent .page-header");
    if (!name || id || !bar || bar.querySelector("[data-export]")) return;
    const button = document.createElement("button");
    button.className = "btn btn-sm";
    button.type = "button";
    button.dataset.export = name;
    button.innerHTML = '<i class="ti ti-download"></i>Export';
    button.addEventListener("click", () => this.download(name, button, bar.dataset.exportQuery));
    this.actionsOf(bar).appendChild(button);
  },

  /** The box of the page's buttons, at the right of its header; made around a button that sits loose in the header. */
  actionsOf(bar) {
    const own = bar.querySelector(".page-actions") || bar.querySelector(".btn")?.parentElement;
    if (own && own !== bar) return own;
    const box = document.createElement("div");
    box.className = "page-actions";
    const loose = bar.querySelector(":scope > .btn");
    if (loose) {
      loose.replaceWith(box);
      box.appendChild(loose);
    } else {
      bar.appendChild(box);
    }
    return box;
  },

  async download(name, button, query) {
    button.disabled = true;
    try {
      const res = await Auth.fetch(`/api/export/${encodeURIComponent(name)}${query ? "?" + query : ""}`);
      if (!res.ok) throw new Error(String(res.status));
      const match = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") || "");
      const link = document.createElement("a");
      link.href = URL.createObjectURL(await res.blob());
      link.download = match ? match[1] : `${name}.csv`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      if (name.startsWith("report-")) UI.actionToast({ outcome: "Report downloaded", detail: link.download, href: window.location.hash });
    } catch {
      if (name.startsWith("report-")) UI.toast("The report could not be downloaded. Try again.", "error");
      button.textContent = "Export failed. Try again.";
      setTimeout(() => { button.innerHTML = '<i class="ti ti-download"></i>Export'; }, 3000);
    } finally {
      button.disabled = false;
    }
  },
};
