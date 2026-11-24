/** Locations: the places stock is held and demand is planned for. Placeholder: the screens stream fills it. */
const LocationsView = {
  async render(container) {
    container.innerHTML = `
      <div class="page-header"><h1>Locations</h1><p>Where stock is held and production is planned</p></div>
      <div class="empty-state">Loading…</div>`;
  },
};
