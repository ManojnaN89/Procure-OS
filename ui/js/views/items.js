/** Items: what we make and what we buy, lead time and the bill of materials link. Placeholder: the screens stream fills it. */
const ItemsView = {
  async render(container) {
    container.innerHTML = `
      <div class="page-header"><h1>Items</h1><p>The item master the ERP sends</p></div>
      <div class="empty-state">Loading…</div>`;
  },
};
