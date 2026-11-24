/** MRP: Run MRP, the explosion and its netting table, release the buy lines to the store check. Placeholder: the MRP stream fills it. */
const MrpView = {
  async render(container) {
    container.innerHTML = `
      <div class="page-header"><h1>MRP</h1><p>Explode the production plan through the bills of materials and net what the store and the suppliers cover</p></div>
      <div class="empty-state">Loading…</div>`;
  },
};
