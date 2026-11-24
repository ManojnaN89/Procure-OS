/** ERP connection: the simulated system we pull from, Test connection, Sync now, and the sync log. Placeholder: the ERP stream fills it. */
const ErpView = {
  async render(container) {
    container.innerHTML = `
      <div class="page-header"><h1>ERP connection</h1><p>The system we pull master data, stock and the production plan from</p></div>
      <div class="empty-state">Loading…</div>`;
  },
};
