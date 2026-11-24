/** BOMs: each parent and its components, level by level. Placeholder: the screens stream fills it. */
const BomsView = {
  async render(container) {
    container.innerHTML = `
      <div class="page-header"><h1>BOMs</h1><p>The bills of materials the ERP sends</p></div>
      <div class="empty-state">Loading…</div>`;
  },
};
