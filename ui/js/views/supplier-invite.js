/**
 * The Buyer invites a supplier to register (supplier onboarding, owner 12 Dec): a name, an email and a category, then
 * the supplier gets a one-time link by email. A side panel opened from the Suppliers list; nothing is decided here.
 */
const SupplierInvite = {
  async open(host, opener) {
    host.innerHTML = "";
    let categories = [];
    try { categories = (await API.getJSON("/api/supplier-invitations")).categories; } catch { /* the form still asks the server */ }
    const options = categories.map((c) => `<option value="${escapeHtml(c.code)}">${escapeHtml(c.name)}</option>`).join("");
    const panel = UI.openPreview(host, {
      id: "inviteSupplierPanel", title: "Invite supplier", form: "inviteSupplierForm", novalidate: true,
      groups: [{ label: "Supplier", html: `<div class="sp-fields"><div class="field"><label for="invName">Name</label><input id="invName" name="name" autocomplete="off" required></div>
        <div class="field"><label for="invEmail">Email</label><input id="invEmail" name="email" type="email" autocomplete="off" required></div>
        <div class="field"><label for="invCategory">Category</label><select id="invCategory" name="category" required>${options}</select></div></div>` }],
      footer: UI.panelButtons({ form: "inviteSupplierForm", primary: "Send invitation" }),
    }, { opener });
    const form = panel.querySelector("form");
    const notice = panel.querySelector("[data-panel-notice]");
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const submit = panel.querySelector("[data-panel-primary]");
      submit.disabled = true;
      const body = Object.fromEntries(new FormData(form).entries());
      const result = await API.postJSON("/api/supplier-invitations", body);
      if (result.ok) {
        panel.querySelector("[data-close-panel]")?.click();
        UI.toast(`Invitation sent to ${body.email}`, "success");
        return;
      }
      submit.disabled = false;
      if (notice) { notice.textContent = FinKit.errorText(result, "The invitation could not be sent."); notice.hidden = false; }
    });
  },
};
