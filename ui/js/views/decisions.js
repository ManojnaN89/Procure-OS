/**
 * Decisions: everything waiting for this person's decision, in one list, oldest first. Read only. Each row says what it
 * is, what it is worth, how long it has waited in working days, and where it is decided (a request, an order, an RFQ,
 * a store check, a proposal's own screen). The decisions themselves stay with the person, on the record.
 */
const DecisionsView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  items: [],
  filter: "", // a kind, or "" for all of them

  async render(container) {
    container.innerHTML = `
      <div class="page-header">
        <h1>Decisions</h1>
        <p>Everything waiting for your decision, oldest first: approvals, proposals, supplier and setup changes, store
          checks and the services you asked for. Open one to decide it on its own screen.</p>
      </div>
      <div id="decWrap"><div class="empty-state" style="padding:16px;">Loading…</div></div>`;
    let data;
    try {
      data = await API.getJSON("/api/decisions");
    } catch {
      const wrap = document.getElementById("decWrap");
      if (wrap) wrap.innerHTML = `<div class="next-up">Couldn't load your decisions. Reload the page; if it still fails, tell your administrator.</div>`;
      return;
    }
    const wrap = document.getElementById("decWrap");
    if (!wrap) return;
    this.items = data.items || [];
    this.filter = "";
    if (!this.items.length) {
      wrap.innerHTML = `
        <div class="next-up">
          <strong>Nothing is waiting for your decision.</strong><br>
          An approval, a proposal, a supplier or setup change, a stock check or a service to confirm appears here when it
          is yours to decide.<br>
          <a class="btn btn-primary" href="#/my-work">Back to My work</a>
        </div>`;
      return;
    }
    wrap.innerHTML = `
      <div class="tabs" role="group" aria-label="Filter by what the decision is">
        <button type="button" class="tab active" aria-pressed="true" data-kind="">
          All <span class="count">${this.esc(data.total)}</span>
        </button>
        ${(data.by_kind || []).map((k) => `
          <button type="button" class="tab" aria-pressed="false" data-kind="${this.esc(k.kind)}">
            ${this.esc(k.kind_label)} <span class="count">${this.esc(k.count)}</span>
          </button>`).join("")}
      </div>
      <div id="decTable"></div>`;
    wrap.querySelectorAll(".tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        this.filter = tab.dataset.kind || "";
        wrap.querySelectorAll(".tab").forEach((t) => {
          const on = t === tab;
          t.classList.toggle("active", on);
          t.setAttribute("aria-pressed", on ? "true" : "false");
        });
        this.drawTable();
      });
    });
    this.drawTable();
  },

  rows() {
    return this.filter ? this.items.filter((i) => i.kind === this.filter) : this.items;
  },

  /** How long it has waited: working days, and red once it is past three of them. */
  waited(days) {
    const n = Number(days) || 0;
    if (n <= 0) return `<span class="cell-muted">today</span>`;
    const text = plural(n, "working day");
    return n >= 4 ? `<span class="badge badge-urgent">${this.esc(text)}</span>` : this.esc(text);
  },

  drawTable() {
    const box = document.getElementById("decTable");
    if (!box) return;
    const rows = this.rows();
    box.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th scope="col">What</th>
              <th scope="col" style="width:140px;">Kind</th>
              <th scope="col" class="num" style="width:130px;">Worth</th>
              <th scope="col" style="width:130px;">Waiting</th>
              <th scope="col" style="width:110px;"><span class="cell-muted">Decide it on</span></th>
            </tr>
          </thead>
          <tbody>
            ${rows.map((i) => this.row(i)).join("")}
          </tbody>
        </table>
      </div>`;
  },

  row(item) {
    const sub = [
      item.record && item.record !== item.what ? item.record : "",
      item.detail,
      item.since ? `since ${formatDate(item.since)}` : "",
    ].filter(Boolean).join(" · ");
    const worth = item.value === null || item.value === undefined ? "—" : formatCurrency(Number(item.value));
    return `
      <tr>
        <td><strong>${this.esc(item.what)}</strong>${sub ? `<div class="cell-muted">${this.esc(sub)}</div>` : ""}</td>
        <td><span class="badge badge-waiting">${this.esc(item.kind_label)}</span></td>
        <td class="num">${this.esc(worth)}</td>
        <td>${this.waited(item.age_days)}</td>
        <td><a href="${this.esc(item.link || "#")}" style="color:var(--accent-tint);">Open ›</a></td>
      </tr>`;
  },
};
