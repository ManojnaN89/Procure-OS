/** Plan to RFQ: one row per plan line through ERP sync, MRP, store check, shortages, request, approval and RFQ. Placeholder: the visibility stream fills it. */
const PlanTrackerView = {
  async render(container) {
    container.innerHTML = `
      <div class="page-header"><h1>Plan to RFQ</h1><p>Where every production plan line is in the flow, and who it waits on</p></div>
      <div class="empty-state">Loading…</div>`;
  },
};
