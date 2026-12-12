/**
 * Choosing the award on the quote comparison. The buyer picks a supplier for each item in the item rows (the server's
 * recommendation is picked to begin with: one supplier, or the split it recommends), then "Award as selected" at the top
 * asks for what the choice needs (a reason against the recommendation, the note to the suppliers that won nothing).
 * "Award all to this supplier" in the last row awards the whole quote in one step. The page never adds money up: the
 * selection shown in the recommendation banner is the supplier's own total when one supplier gets every item, else a count.
 */
import { saveAward } from "./rfq-compare.js";
import { askSmallAward } from "./rfq-small-award.js";

const esc = (value) => escapeHtml(value ?? "");
const money = (value) => (value == null || value === "" ? "—" : UI.money(value, true));
const lines = (r) => r.comparison.lines;

/** The parts of the split the server recommends for an item, as [supplier, quantity] pairs, or null when it recommends none. */
export function splitPlan(line) {
  const allocation = line.supplier_allocation;
  if (allocation?.status === "ready" && allocation.parts.length > 1) return allocation.parts.map((part) => [part.supplier_code, part.qty]);
  if (line.split?.worthwhile && line.split.parts.length > 1) return line.split.parts.map((part) => [part.supplier_code, part.qty]);
  return null;
}

/** What the server recommends for an item: { code } for one supplier, { split } for a split, or null when it recommends nothing. */
export function defaultPick(view, line) {
  const allocation = line.supplier_allocation;
  if (allocation?.status === "stop") return null;
  const plan = splitPlan(line);
  if (plan) return { split: plan };
  const code = allocation?.status === "ready" ? allocation.parts[0].supplier_code : line.recommended;
  const offer = line.offers.find((entry) => entry.supplier_code === code);
  return offer && view.offerChoice(line, offer).eligible ? { code } : null;
}

/** The offers a selection stands on: one per item picked, or one per part of a split. */
export function entriesOf(r, picks) {
  return [...picks].flatMap(([no, pick]) => {
    const line = lines(r).find((entry) => entry.rfq_line_no === no);
    if (!pick) return [];
    const parts = pick.split || [[pick.code, line.qty]];
    return parts.map(([code, qty]) => ({ line, qty, split: Boolean(pick.split), offer: line.offers.find((o) => o.supplier_code === code) }));
  });
}

/** Under the table, in a line: who is recommended (names and quantities), what a split saves (the server's figure). */
export function planWords(view, r, open) {
  const nameOf = (code) => esc(view.supplierName(r, code));
  const parts = open.map((line) => ({ line, pick: defaultPick(view, line) }));
  const codes = new Set(parts.map(({ pick }) => pick?.code));
  if (parts.length && parts.every(({ pick }) => pick?.code) && codes.size === 1) {
    return `<strong>Recommended:</strong> ${nameOf([...codes][0])}${parts.length > 1 ? " for every item" : ""}`;
  }
  const words = parts.map(({ line, pick }) => {
    const what = pick?.split ? pick.split.map(([code, qty]) => `${nameOf(code)} ${esc(UI.quantity(qty, line.uom))}`).join(" + ")
      : pick?.code ? nameOf(pick.code) : "you choose";
    const saving = pick?.split && line.split?.saving && Number(line.split.saving) > 0 ? ` <span class="rfq-muted">· saves ${money(line.split.saving)}</span>` : "";
    return `${parts.length > 1 ? `${esc(line.name)}: ` : ""}${what}${saving}`;
  });
  return `<strong>Recommended:</strong> ${words.join(" · ")}`;
}

// ---- the award dialog

/** Asks for the award: what it is, the reason from the list and a note when one is needed, the note to the suppliers that won nothing. */
function askAward({ r, title, kind, mine, recommended, warnings, failures, reasonNeeded, codeNeeded, confirmLabel, regret, completes, reasons, picks, figure }) {
  return new Promise((resolve) => {
    const opener = document.activeElement;
    const dialog = document.createElement("dialog");
    dialog.className = "suite-confirm rfq-award-dialog";
    dialog.setAttribute("aria-label", title);
    const day = (value) => (value ? UI.date(value, { short: true }) : "");
    const box = (label, name, quote, strong) => `<div${strong ? ' class="chosen"' : ""}>${label}<b>${esc(name)}</b>${esc(quote)}</div>`;
    const figures = (c) => [money(c.quote.total_compared), c.quote.delivery_date ? `delivery ${day(c.quote.delivery_date)}` : "",
      c.score != null ? `score ${formatQty(c.score.toFixed(1))}` : ""].filter(Boolean).join(" · ");
    const compare = kind === "other" && recommended && mine ? `<div class="rfq-cmp">${box("Awarding", mine.name, figures(mine), true)}${box("Recommended", recommended.name, figures(recommended))}</div>` : "";
    const list = picks?.length ? `<ul class="rfq-picks">${picks.map((pick) => `<li>${esc(pick)}</li>`).join("")}</ul>` : "";
    const fail = kind === "ineligible" ? `<div class="rfq-failbox"><b>Fails ${esc(plural(failures.length, "must-have"))}</b>${
      failures.map((check) => `<br>${esc(UI.displayText(check.detail).replace(/^./, (ch) => ch.toUpperCase()))}`).join("")}</div>
      <p class="rfq-approval"><span class="rfq-pill-amber">Needs approval</span> Goes to the Purchase Manager before the order is made</p>` : "";
    const choose = kind === "ineligible"
      ? `<select data-award-code aria-label="Reason"><option value="">Choose a reason</option>${reasons.map((x) => `<option value="${esc(x.code)}">${esc(x.label)}</option>`).join("")}</select>`
      : `<div class="rfq-opts" role="radiogroup" aria-label="Reason">${reasons.map((x) => `<label class="rfq-opt"><input type="radio" name="award-code" value="${esc(x.code)}"> ${esc(x.label)}</label>`).join("")}</div>`;
    dialog.innerHTML = `<div class="suite-confirm-body"><h2>${esc(title)}</h2>
      <p class="rfq-dialog-sub">${esc(r.id)} · ${esc(plural(r.lines?.length || lines(r).length, "item"))}${figure ? ` · ${esc(figure)}` : ""}</p>
      ${list}${compare}${fail}
      ${warnings.length ? `<ul class="rfq-warnings">${warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
      ${reasonNeeded ? `<label class="rfq-field-label">Reason${codeNeeded ? " (required)" : ""}</label>${choose}
        <label class="field">Note<textarea rows="3" data-award-note-text></textarea></label>` : ""}
      ${kind === "other" ? '<p><span class="rfq-pill-green">No approval needed</span></p>' : ""}
      ${regret ? `<label class="u-row"${completes ? "" : ` title="Sent when the RFQ is fully awarded"`}><input type="checkbox" data-award-regret checked${completes ? "" : " disabled"}> ${r.kind === "period" ? "Send regret notes" : "Tell the other suppliers"}</label>` : ""}
      <p class="field-error" role="alert" data-award-error></p>
      <div class="btn-row suite-confirm-actions"><button type="button" class="btn" data-cancel>Cancel</button>
        <button type="button" class="btn btn-primary" data-confirm>${esc(confirmLabel)}</button></div></div>`;
    let leave = () => {};
    const finish = (value) => {
      leave();
      if (dialog.open) dialog.close();
      dialog.remove();
      if (opener?.isConnected) opener.focus({ preventScroll: true });
      resolve(value);
    };
    dialog.querySelector("[data-cancel]").onclick = () => finish(null);
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(null); });
    dialog.querySelector("[data-confirm]").onclick = () => {
      const code = dialog.querySelector("[data-award-code]")?.value || dialog.querySelector('input[name="award-code"]:checked')?.value || "";
      const noteText = dialog.querySelector("[data-award-note-text]")?.value.trim() || "";
      const problem = !reasonNeeded ? "" : codeNeeded && !code ? "Choose a reason."
        : code === "other" && !noteText ? "Write the reason when you choose Other."
          : !code && !noteText ? "Enter the reason for this award." : "";
      if (problem) {
        dialog.querySelector("[data-award-error]").textContent = problem;
        (dialog.querySelector("[data-award-code]") || dialog.querySelector("[data-award-note-text]"))?.focus();
        return;
      }
      finish({ code, note: noteText, regret: dialog.querySelector("[data-award-regret]:not(:disabled)")?.checked });
    };
    document.body.append(dialog);
    leave = UI.closeOnLeave(() => finish(null)); // another page: closed as cancelled
    dialog.showModal();
    (dialog.querySelector("[data-award-code], [data-award-note-text]") || dialog.querySelector("[data-confirm]")).focus();
  });
}

function awardWarnings(r, entries, leftOut) {
  const warnings = [];
  if (entries.some(({ offer }) => offer.flags?.some((flag) => flag.startsWith("delivers ")))) warnings.push("It delivers after the due date.");
  const few = entries.find(({ line }) => line.qualifying < r.comparison.min_quotes);
  if (few) warnings.push(`Only ${plural(few.line.qualifying, "quote")} qualify and ${r.comparison.min_quotes} are wanted. A Manager may need to approve.`);
  if (leftOut) warnings.push(leftOut);
  return warnings;
}

// ---- the selection and its wiring

/**
 * Wires the item picks, the header's Award as selected and the Award all buttons of the last row. `model` is the matrix's
 * supplier columns ({ columns }): each has the quote, its must-have results and whether it is the recommended one.
 */
export function wirePicks(view, host, r, model) {
  const area = host.querySelector("[data-rfq-comparison]");
  const header = host.querySelector("#awardSelected");
  const note = host.querySelector("[data-award-note]");
  if (!area) return;
  const open = lines(r).filter((line) => !line.awarded);
  const picks = new Map(open.map((line) => [line.rfq_line_no, defaultPick(view, line)]));
  const column = (code) => model.columns.find((c) => c.code === code);
  const sum = host.querySelector("[data-award-sum]");
  const plan = host.querySelector("[data-rfq-plan]");
  if (plan) plan.innerHTML = planWords(view, r, open);

  /** The selection in the banner: a supplier's own total when it gets every item in full, else the count. */
  const figure = () => {
    const entries = entriesOf(r, picks);
    const codes = [...new Set(entries.map(({ offer }) => offer.supplier_code))];
    if (!entries.length) return { text: "Pick a supplier for an item", title: "" };
    const whole = codes.length === 1 && entries.length === open.length && entries.every(({ split }) => !split)
      && column(codes[0])?.quote.lines_quoted === lines(r).length;
    const left = entries.length < open.length ? ` · ${entries.length} of ${open.length} items` : "";
    return whole
      ? { text: `${money(column(codes[0]).quote.total_compared)} · ${plural(1, "supplier")}`, title: r.comparison.basis ? `Delivered cost. ${r.comparison.basis}` : "" }
      : { text: `${plural(codes.length, "supplier")}${left}`, title: "" };
  };

  const sync = () => {
    area.querySelectorAll("[data-pick]").forEach((button) => {
      const pick = picks.get(Number(button.dataset.line));
      const on = button.dataset.pickKind === "split" ? Boolean(pick?.split) : pick?.code === button.dataset.supplier && !pick.split;
      button.setAttribute("aria-pressed", String(on));
      button.classList.toggle("is-on", on);
      button.textContent = `${on ? "✓ " : ""}${button.dataset.label}`;
    });
    const total = figure();
    if (sum) { sum.textContent = total.text; sum.title = total.title; }
    if (header) header.disabled = !entriesOf(r, picks).length;
    if (note) note.textContent = "";
  };

  area.addEventListener("click", (event) => {
    const button = event.target.closest("[data-pick]");
    if (!button) return;
    const no = Number(button.dataset.line);
    const next = button.dataset.pickKind === "split" ? { split: JSON.parse(button.dataset.parts) } : { code: button.dataset.supplier };
    const same = JSON.stringify(picks.get(no)) === JSON.stringify(next);
    picks.set(no, same ? null : next);
    sync();
  });
  sync();

  /** Asks and saves: `entries` are the offers awarded, `payload` the choices and splits the server takes. */
  const award = async (button, { title, entries, payload, leftOut, shown = "" }) => {
    const codes = [...new Set(entries.map(({ offer }) => offer.supplier_code))];
    const chosen = codes.map(column);
    const failing = chosen.filter((c) => !c.compliant);
    const failures = failing.flatMap((c) => c.must.failures);
    const against = entries.some(({ line, offer, split }) => !split && view.offerChoice(line, offer).reason);
    const kind = failing.length ? "ineligible" : against ? "other" : "recommended";
    const warnings = awardWarnings(r, entries, leftOut).filter((w) => !failing.length || !/after the need-by/.test(w));
    const extraReason = warnings.some((w) => /after the need-by|qualify and/.test(w));
    const verb = r.kind === "period" ? "Propose award" : "Award";
    if (r.kind !== "period") { // the company's small-decision limits: a side panel instead of the dialog (owner, 12 Dec)
      const sent = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/award/preview`, payload).catch(() => null);
      const preview = sent?.ok ? sent.data : null;
      if (preview?.rule_in_force && preview.kind !== "recommended") {
        const first = entries[0];
        const answer = await askSmallAward({ preview, title: preview.pick && !preview.pick.includes(",") ? `${verb} to ${preview.pick}` : title, reasons: r.comparison.award_reasons || [],
          sub: `${r.id} · ${first.line.name}${entries.length > 1 ? ` and ${plural(entries.length - 1, "more item")}` : ` · ${UI.quantity(first.qty, first.line.uom)}`}` });
        if (!answer || !button.isConnected) return;
        await saveAward(view, host, r, button, note, { ...payload, reason: answer.note, reason_code: answer.code || undefined });
        return;
      }
    }
    const covered = new Set(entries.map(({ line }) => line.rfq_line_no)).size;
    const completes = r.kind === "period" || covered >= open.length;
    const answer = await askAward({ r, title, kind, failures, warnings, mine: chosen.length === 1 ? chosen[0] : null,
      recommended: model.columns.find((c) => c.recommended), reasonNeeded: kind !== "recommended" || extraReason,
      codeNeeded: kind !== "recommended", confirmLabel: kind === "ineligible" ? "Submit" : verb, regret: true, completes,
      reasons: r.comparison.award_reasons || [], figure: shown,
      picks: entries.map(({ line, offer, qty }) => `${line.name} · ${offer.supplier_name} · ${UI.quantity(qty, line.uom)}`) });
    if (!answer || !button.isConnected) return;
    await saveAward(view, host, r, button, note, { ...payload, reason: answer.note, reason_code: answer.code || undefined,
      ...(r.kind === "period" ? { regret_notes: answer.regret !== false } : { tell_others: answer.regret !== false }) });
  };

  header?.addEventListener("click", () => {
    const entries = entriesOf(r, picks);
    if (!entries.length) return;
    const choices = {}, splits = {};
    for (const [no, pick] of picks) {
      if (pick?.split) splits[no] = pick.split;
      else if (pick) choices[no] = pick.code;
    }
    const verb = r.kind === "period" ? "Propose award" : "Award";
    void award(header, { title: `${verb} as selected`, entries, payload: { choices, splits }, shown: figure().text,
      leftOut: [...picks.values()].some((pick) => !pick) ? "Items you did not pick stay open." : "" });
  });

  area.addEventListener("click", (event) => {
    const button = event.target.closest("[data-award-supplier]");
    if (!button || button.disabled) return;
    const c = column(button.dataset.awardSupplier);
    const entries = c.entries.filter(({ line }) => !line.awarded).map((entry) => ({ ...entry, qty: entry.line.qty, split: false }));
    const verb = r.kind === "period" ? "Propose award" : "Award";
    void award(button, { title: `${verb} to ${c.name}`, entries, shown: entries.length === lines(r).length ? money(c.quote.total_compared) : "", payload: { choices: Object.fromEntries(entries.map(({ line, offer }) => [line.rfq_line_no, offer.supplier_code])) },
      leftOut: entries.length < open.length ? "It did not quote every item: the others stay open." : "" });
  });
}
