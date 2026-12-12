/**
 * The award prompt when the company has limits for small decisions (owner, 12 Dec): a side panel that shows the extra cost
 * against the recommended supplier (or the days late and the stock cover), the buyer's limit and how close this award is,
 * a required reason, and who decides when it is over. Every figure is the server's (`POST /api/rfqs/{no}/award/preview`);
 * nothing is added up here. Resolves with { code, note } or null when cancelled.
 */
const esc = (value) => escapeHtml(value ?? "");
const money = (value) => UI.money(value, true);
const pct = (value) => `${Number(value).toFixed(1)}%`;

const DECIDERS = { buyer: "Award", manager: "Send for approval", operations: "Send to Operations" };
const WHO = { manager: "The Manager", operations: "Operations" };

function bar(share, over) {
  return `<span class="sp-bar${over ? " is-over" : ""}" role="img" aria-label="${esc(`${share}% of your limit`)}"><i style="inline-size:${Math.min(100, Number(share) || 0)}%"></i></span>`;
}

function figures(preview) {
  if (preview.kind === "late_quote") {
    const cover = preview.cover_days == null ? "Not known" : `${Number(preview.cover_days).toFixed(1)} days`;
    return UI.panelRows([["Late by", `${esc(preview.days_late)} ${preview.days_late === 1 ? "day" : "days"}`],
      ["Stock cover", esc(cover)], ["Award", `${esc(money(preview.award_value))}<span class="sp-muted">before GST</span>`]]);
  }
  return UI.panelRows([
    ["Recommended", `<span title="${esc(preview.recommended)}">${esc(preview.recommended)}</span>`, `${money(preview.recommended_total)} before GST`],
    ["Your pick", `<span title="${esc(preview.pick)}">${esc(preview.pick)}</span>`, `${money(preview.pick_total)} before GST`],
    ["Extra cost", `<span class="${preview.within ? "" : "sp-over"}">${esc(money(preview.extra))} · ${esc(pct(preview.pct))}</span>`]]);
}

function limit(preview) {
  const ok = preview.within;
  const [bounds, ...rest] = String(preview.limit).split("; ");
  const who = preview.decider === "operations" ? "Operations" : "the Manager";
  const head = ok ? `Within your limit: ${bounds}` : preview.decider === "buyer" ? "" : `Above your limit, sends to ${who} for approval`;
  const award = `${money(preview.award_value)}`;
  const sub = ok
    ? [rest[0] && `${rest[0].charAt(0).toUpperCase()}${rest[0].slice(1)}`, preview.kind === "late_quote" ? preview.words : `this award ${pct(preview.pct)}, ${award}`].filter(Boolean).join(" · ")
    : preview.always?.length ? preview.always.join("; ")
      : `Your limit is ${bounds}${preview.kind === "late_quote" ? "" : ` · this award ${pct(preview.pct)}, ${award}`}`;
  return `<p class="sp-value ${ok ? "is-ok" : "is-over"}">${esc(head)}</p>
    <p class="sp-note">${esc(sub.charAt(0).toUpperCase() + sub.slice(1))}</p>${preview.share == null ? "" : bar(preview.share, !ok)}`;
}

/** Opens the panel; `reasons` is the server's pick list ([{code, label}]). */
export function askSmallAward({ preview, title, sub, reasons }) {
  return new Promise((resolve) => {
    const opener = document.activeElement;
    const form = "smallAwardForm";
    const options = ['<option value="">Choose a reason</option>', ...reasons.map((x) => `<option value="${esc(x.code)}">${esc(x.label)}</option>`)].join("");
    const note = preview.decider === "buyer" ? "Goes on the Manager's monthly review"
      : `${WHO[preview.decider]} decides; your reason goes with it`;
    const html = UI.sidePanel({
      id: "smallAward", title, subtitle: esc(sub), amount: preview.award_value, amountNote: "before GST",
      status: UI.pill("Quotes in, to award", "waiting"), form, novalidate: true, modal: true,
      groups: [
        { label: preview.kind === "late_quote" ? "A late quote" : "Against the recommended supplier", html: figures(preview) },
        { label: "Your limit", html: limit(preview) },
        { label: "Reason, required", html: `<div class="sp-fields"><select name="code" aria-label="Reason">${options}</select>
          <textarea name="note" placeholder="Add detail" aria-label="Detail"></textarea>
          <p class="field-error" role="alert" data-small-error></p></div>` },
        { label: "", html: `<p class="sp-note sp-review-note${preview.decider === "buyer" ? "" : " is-over"}"><i class="ti ${preview.decider === "buyer" ? "ti-info-circle" : "ti-alert-triangle"}" aria-hidden="true"></i> ${esc(note)}</p>` },
      ],
      footer: UI.panelButtons({ form, primary: DECIDERS[preview.decider] || "Award" }),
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
      const problem = !code ? "Choose a reason." : code === "other" && !text ? "Write the reason when you choose Other." : "";
      if (problem) { panel.querySelector("[data-small-error]").textContent = problem; return; }
      finish({ code, note: text });
      close();
    });
  });
}
