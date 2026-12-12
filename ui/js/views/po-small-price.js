/**
 * Accepting a supplier's price rise inside the buyer's limit (owner, 12 Dec): a side panel with the old and new price, the
 * rise on the line and on the order so far, the limit and how close it is, and a required reason. The figures are the
 * server's (`assessment` of the change); resolves with the reason text, or null when cancelled.
 */
const SmallPrice = {
  REASONS: ["Supplier's raw material cost rose", "Market rate checked", "Supplier's new price list", "Other, written below"],

  ask(po, change) {
    return new Promise((resolve) => {
      const a = change.assessment;
      const esc = escapeHtml;
      const opener = document.activeElement;
      const form = "smallPriceForm";
      const pct = (value) => `${Number(value).toFixed(1)}%`;
      const options = ['<option value="">Choose a reason</option>', ...this.REASONS.map((x) => `<option>${esc(x)}</option>`)].join("");
      const unit = change.unit ? ` a ${esc(change.unit)}` : "";
      const html = UI.sidePanel({
        id: "smallPrice", title: "Accept price rise", subtitle: esc(`${po.id} · ${po.supplier_name || po.supplier || ""}`), amount: a.line_after, amountNote: "before GST",
        status: UI.pill("Change asked", "waiting"), form, novalidate: true, modal: true,
        groups: [
          { label: "The change", html: UI.panelRows([["Old price", `${esc(UI.money(a.old_price, true))}${unit}`], ["New price", `${esc(UI.money(a.new_price, true))}${unit}`],
            ["This line", `${esc(UI.money(a.line_before, true))} to ${esc(UI.money(a.line_after, true))} before GST`],
            ["Rise", `${esc(pct(a.rise_pct))} · ${esc(UI.money(a.rise, true))}`]]) },
          { label: "Your limit", html: `<p class="sp-value ${a.within ? "is-ok" : "is-over"}">${a.within ? `Within your limit: ${esc(a.limit)}` : esc(a.words)}</p>
            <p class="sp-note">This line ${esc(pct(a.rise_pct))}, ${esc(UI.money(a.rise, true))} · the order so far ${esc(pct(a.order_pct))} of the ${esc(pct(a.order_limit_pct))} allowed</p>
            <span class="sp-bar${a.within ? "" : " is-over"}" role="img" aria-label="${esc(`${a.share}% of your limit`)}"><i style="inline-size:${Math.min(100, Number(a.share) || 0)}%"></i></span>` },
          { label: "Reason, required", html: `<div class="sp-fields"><select name="code" aria-label="Reason">${options}</select>
            <textarea name="note" placeholder="Add detail" aria-label="Detail"></textarea><p class="field-error" role="alert" data-small-error></p></div>` },
          { label: "", html: '<p class="sp-note sp-review-note"><i class="ti ti-info-circle" aria-hidden="true"></i> Goes on the Manager\'s monthly review</p>' },
        ],
        footer: UI.panelButtons({ form, primary: "Accept" }),
      });
      document.body.insertAdjacentHTML("beforeend", html);
      const panel = document.body.lastElementChild;
      let done = false;
      let stay = () => {};
      const finish = (value) => { if (!done) { done = true; stay(); resolve(value); } };
      const close = UI.bindPanel(panel, { opener, onClose: () => { finish(null); } });
      stay = UI.closeOnLeave(close); // another page: closed as cancelled
      panel.querySelector(`#${form}`).addEventListener("submit", (event) => {
        event.preventDefault();
        const code = panel.querySelector("[name=code]").value;
        const text = panel.querySelector("[name=note]").value.trim();
        const problem = !code ? "Choose a reason." : code.startsWith("Other") && !text ? "Write the reason when you choose Other." : "";
        if (problem) { panel.querySelector("[data-small-error]").textContent = problem; return; }
        finish(code.startsWith("Other") ? text : `${code}${text ? `: ${text}` : ""}`);
        close();
      });
    });
  },
};
