/**
 * Shared rendering logic for the conversation thread. Both the full
 * Assistant page and the floating panel call Assistant.renderThread()
 * against their own container, reading from the same Conversation state —
 * so the two surfaces never show different content.
 *
 * Known simplification: the whole thread re-renders (and any inline chart
 * canvases get rebuilt) on every streamed token, since Conversation.notify()
 * fires per-token. Fine at this scale (short replies, 0-1 charts each); a
 * larger rewrite would diff instead of rebuild if replies got much longer.
 */
const CHART_COLORS = ["#2453C7", "#0E8A8E", "#C27803", "#7A5AF8", "#D92D20"];
const BUBBLE_SIGNAL_ACTION_LABELS = {
  exception_flagged: "Review",
  vendor_risk: "View vendor",
  stale_requisition: "Review",
  budget_overrun: "Ask about this",
  contract_expiring: "View contract",
};
/**
 * Minimal, safe markdown renderer: escapes ALL raw text first (so nothing
 * the model writes — including literal HTML tags — can ever inject markup),
 * then interprets bold, italic, lists and simple pipe tables.
 * This is not a full markdown parser on purpose — just
 * enough to make typical LLM-formatted replies readable instead of showing
 * raw asterisks.
 */
function renderMarkdownSafe(text) {
  const escapeHtml = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const inlineFormat = (s) => escapeHtml(s)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(?<!\*)\*([^*\n]+?)\*(?!\*)/g, "<em>$1</em>");

  const lines = text.split("\n");
  let html = "";
  let listType = null; // 'ul' | 'ol' | null
  const closeList = () => { if (listType) { html += listType === "ul" ? "</ul>" : "</ol>"; listType = null; } };

  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").map((value) => value.trim());
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index];
    const header = cells(line);
    const divider = cells(lines[index + 1] || "");
    if (header.length > 1 && header.length === divider.length && divider.every((cell) => /^:?-{3,}:?$/.test(cell))) {
      closeList();
      const numeric = divider.map((cell) => !cell.startsWith(":") && cell.endsWith(":"));
      const row = (values, tag) => "<tr>" + values.map((value, column) =>
        `<${tag}${tag === "th" ? ' scope="col"' : ""}${numeric[column] ? ' class="num"' : ""}>${inlineFormat(value)}</${tag}>`).join("") + "</tr>";
      html += '<div class="assistant-table-wrap"><table class="assistant-table"><thead>' + row(header, "th") + "</thead><tbody>";
      index++;
      while (index + 1 < lines.length && lines[index + 1].includes("|") && cells(lines[index + 1]).length === header.length) {
        html += row(cells(lines[++index]), "td");
      }
      html += "</tbody></table></div>";
      continue;
    }
    const bulletMatch = line.match(/^\s*[-*]\s+(.*)/);
    const numMatch = line.match(/^\s*\d+\.\s+(.*)/);
    if (bulletMatch) {
      if (listType !== "ul") { closeList(); html += "<ul>"; listType = "ul"; }
      html += `<li>${inlineFormat(bulletMatch[1])}</li>`;
    } else if (numMatch) {
      if (listType !== "ol") { closeList(); html += "<ol>"; listType = "ol"; }
      html += `<li>${inlineFormat(numMatch[1])}</li>`;
    } else {
      closeList();
      html += line.trim() === "" ? "<br>" : `<p>${inlineFormat(line)}</p>`;
    }
  }
  closeList();
  return html;
}

const Assistant = {
  questions: {
    buyer: ["Which quotes are ready to compare?", "Which POs are not accepted yet?", "Cheapest supplier for…"],
    manager: ["What is waiting for my approval?", "Which deliveries are at risk?", "Price variance this month?"],
    finance: ["What do I pay this week?", "Which small suppliers are near their legal deadline?", "Which invoices are blocked and why?"],
    operations: ["What is short for next week's production?", "What is below reorder point?", "What arrives this week?"],
    admin: ["What is switched to automatic?", "Is the company ready to go live?", "Is the emergency stop on?"],
    general: ["What is waiting for me?", "Where is my last purchase request?", "What is in stock?"],
  },

  starterQuestions() {
    const groups = {
      approver: "manager", plant_head: "manager", purchase_manager: "manager", director: "manager",
      ap: "finance", payment_preparer: "finance",
      planner: "operations", storekeeper: "operations", quality: "operations",
    };
    const categories = [...new Set(WorkViews.keys().map((role) => groups[role] || role))]
      .filter((role) => role !== "general" && Object.hasOwn(this.questions, role));
    if (!categories.length) return this.questions.general;
    return [0, 1, 2].flatMap((n) => categories.map((role) => this.questions[role][n])).slice(0, 4);
  },

  renderStarterQuestions(host, messages, input, submit) {
    if (messages.some((message) => message.role === "user")) return;
    const group = document.createElement("div");
    group.className = "suggestion-row assistant-starters";
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", "Example questions");
    for (const question of this.starterQuestions()) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "suggestion-chip";
      chip.textContent = question;
      chip.addEventListener("click", () => {
        const needsItem = question.endsWith("…"); // an open question: the person types the item
        input.value = needsItem ? question.slice(0, -1) + " " : question;
        if (needsItem) input.focus();
        else submit();
      });
      group.appendChild(chip);
    }
    host.appendChild(group);
  },

  openRecord(href) {
    FloatingAssistant.close();
    InteractiveElements.navigateTo(href);
  },

  linkRecords(container, links = []) {
    const routes = new Map(links.filter(({label, href}) => label && href.startsWith("#/"))
      .map(({label, href}) => [label.toLowerCase(), href]));
    if (!routes.size) return;
    const escapePattern = (label) => label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const labels = [...routes.keys()].sort((a, b) => b.length - a.length).map(escapePattern);
    const pattern = new RegExp(`(?<![\\p{L}\\p{N}_-])(?:${labels.join("|")})(?![\\p{L}\\p{N}_-])`, "giu");
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) {
      if (node.parentElement.closest("a")) continue;
      const value = node.textContent;
      if (!pattern.test(value)) continue;
      pattern.lastIndex = 0;
      const fragment = document.createDocumentFragment();
      let end = 0;
      for (const match of value.matchAll(pattern)) {
        const label = match[0];
        const href = routes.get(label.toLowerCase());
        if (!href) continue;
        const link = document.createElement("a");
        link.href = href;
        link.className = "assistant-record-link";
        link.textContent = label;
        const doc = UI.documentInfo(label);
        if (doc) link.title = doc.title || doc.type;
        link.addEventListener("click", (event) => {
          if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          this.openRecord(href);
        });
        fragment.append(value.slice(end, match.index), link);
        end = match.index + label.length;
      }
      fragment.append(value.slice(end));
      node.replaceWith(fragment);
    }
  },

  currentRecord() {
    const { route, id } = Router.context || {};
    const names = {
      requisitions: "Purchase requisition", rfqs: "RFQ", "purchase-orders": "Purchase order",
      receiving: "Receipt or inbound order", returns: "Supplier return", invoices: "Invoice",
      payments: "Payment run", vendors: "Supplier", contracts: "Contract", mrp: "MRP run",
      "material-requests": "Material request", "store-check": "Stock check",
    };
    if (!id || id === "new" || !Object.hasOwn(names, route)) return "";
    try {
      const code = decodeURIComponent(id);
      return /^[A-Za-z0-9._-]{1,100}$/.test(code) ? `${names[route]} ${code}` : "";
    } catch { return ""; }
  },

  renderThread(container, messages) {
    container.innerHTML = "";

    messages.forEach((m, i) => {
      const row = document.createElement("div");
      row.className = `chat-msg ${m.role}`;

      if (m.role === "assistant") {
        const avatar = document.createElement("div");
        avatar.className = "chat-avatar";
        avatar.innerHTML = '<i class="ti ti-sparkles" aria-hidden="true"></i>';
        row.appendChild(avatar);
      }

      const bubble = document.createElement("div");
      bubble.className = "chat-bubble";

      if (m.pending && m.content === "" && (!m.charts || m.charts.length === 0)) {
        bubble.innerHTML = '<p class="cell-muted" role="status">Looking up records…</p>';
      } else {
        if (m.charts && m.charts.length) {
          const chartHost = m.charts.length > 1 ? document.createElement("div") : bubble;
          if (m.charts.length > 1) {
            chartHost.className = "chart-row";
            bubble.appendChild(chartHost);
          }
          m.charts.forEach((chart, ci) => {
            const canvasWrap = document.createElement("div");
            canvasWrap.className = "chart-wrap";
            const canvas = document.createElement("canvas");
            canvas.id = `chart-${i}-${ci}-${Math.random().toString(36).slice(2, 8)}`;
            canvasWrap.appendChild(canvas);
            chartHost.appendChild(canvasWrap);
            // deferred so the canvas exists in the DOM before Chart.js measures it
            requestAnimationFrame(() => this._renderChart(canvas, chart));
          });
        }
        if (m.content) {
          const textEl = document.createElement("div");
          textEl.className = "chat-bubble-text";
          textEl.innerHTML = renderMarkdownSafe(m.content);
          bubble.appendChild(textEl);
          if (m.role === "assistant") this.linkRecords(textEl, m.links);
        }
        if (m.extras && m.extras.length) {
          InteractiveElements.renderExtras(bubble, m.extras, "bubble");
        }
        // the launch briefing carries the same two labeled sections as
        // Focus Mode's version — "Needs attention" (per-item inline
        // action) and "Spend snapshot" — styled to fit a chat bubble
        // instead of the Living Report's typography. Permanent part of
        // this message, not gated to "last message only" like the
        // suggestion chips below.
        if (m.signalTotal !== undefined) {
          const section = document.createElement("div");
          section.className = "bubble-section";
          const label = document.createElement("div");
          label.className = "bubble-section-label";
          label.textContent = "Needs attention";
          section.appendChild(label);

          if (m.signalTotal === 0) {
            const p = document.createElement("div");
            p.className = "chat-bubble-text";
            p.textContent = "Nothing needs your attention right now \u2014 everything is running as expected.";
            section.appendChild(p);
          } else {
            const counts = m.signalCounts || {};
            const parts = [];
            if (counts.high) parts.push(`${counts.high} high`);
            if (counts.medium) parts.push(`${counts.medium} medium`);
            if (counts.low) parts.push(`${counts.low} low`);
            const summary = document.createElement("div");
            summary.className = "chat-bubble-text";
            summary.textContent = `${m.signalTotal} item${m.signalTotal === 1 ? "" : "s"} need${m.signalTotal === 1 ? "s" : ""} your attention: ${parts.join(", ")}.`;
            section.appendChild(summary);

            const list = document.createElement("div");
            list.className = "bubble-signal-list";
            (m.signals || []).forEach((n) => {
              const item = document.createElement("div");
              item.className = "bubble-signal-item";
              item.innerHTML = `
                <span class="bubble-signal-dot" style="background:${Notifications.colorFor(n.severity)}"></span>
                <span class="bubble-signal-text">${escapeHtml(n.message)}</span>
                <span class="bubble-signal-action">${BUBBLE_SIGNAL_ACTION_LABELS[n.type] || "Review"}</span>
              `;
              item.addEventListener("click", () => { if (typeof Notifications !== "undefined") Notifications.handleClick(n); });
              list.appendChild(item);
            });
            section.appendChild(list);
          }
          bubble.appendChild(section);
        }
        if (m.spendSnapshot) {
          const section = document.createElement("div");
          section.className = "bubble-section";
          const label = document.createElement("div");
          label.className = "bubble-section-label";
          label.textContent = "Spend snapshot";
          section.appendChild(label);
          const text = document.createElement("div");
          text.className = "chat-bubble-text";
          text.innerHTML = renderMarkdownSafe(
            `${formatCurrency(m.spendSnapshot.total_spend)} has been ordered so far.`
          );
          section.appendChild(text);
          bubble.appendChild(section);
        }
      }
      row.appendChild(bubble);
      container.appendChild(row);

      // suggestion chips only under the most recent assistant message
      const isLast = i === messages.length - 1;
      if (isLast && m.role === "assistant" && !m.pending && m.suggestions && m.suggestions.length) {
        const chipRow = document.createElement("div");
        chipRow.className = "suggestion-row";
        m.suggestions.forEach((s) => {
          const chip = document.createElement("button");
          chip.className = "suggestion-chip";
          chip.textContent = s.label || s;
          chip.addEventListener("click", () => Conversation.send(s.prompt || s));
          chipRow.appendChild(chip);
        });
        container.appendChild(chipRow);
      }
    });

    container.scrollTop = container.scrollHeight;
  },

  _renderChart(canvas, chartSpec) {
    if (typeof Chart === "undefined") return; // Chart.js failed to load (offline) — fail quietly

    if (chartSpec.chart_type === "doughnut") {
      const ds = (chartSpec.datasets || [])[0] || { data: [] };
      new Chart(canvas, {
        type: "doughnut",
        data: {
          labels: chartSpec.labels || [],
          datasets: [{ data: ds.data, backgroundColor: CHART_COLORS, borderWidth: 0 }],
        },
        options: {
          responsive: true,
          cutout: "62%",
          plugins: {
            legend: { display: true, position: "bottom", labels: { color: "#3B4554", font: { size: 10.5 } } },
            title: {
              display: !!chartSpec.title, text: chartSpec.title || "",
              color: "#141C2B", font: { size: 12, weight: "600" }, padding: { bottom: 10 },
            },
          },
        },
      });
      return;
    }

    const datasets = (chartSpec.datasets || []).map((ds, i) => ({
      label: ds.label,
      data: ds.data,
      backgroundColor: chartSpec.chart_type === "line" ? "transparent" : CHART_COLORS[i % CHART_COLORS.length],
      borderColor: CHART_COLORS[i % CHART_COLORS.length],
      borderWidth: 2,
      tension: 0.3,
      pointBackgroundColor: CHART_COLORS[i % CHART_COLORS.length],
    }));

    new Chart(canvas, {
      type: chartSpec.chart_type === "line" ? "line" : "bar",
      data: { labels: chartSpec.labels || [], datasets },
      options: {
        responsive: true,
        plugins: {
          legend: { display: datasets.length > 1, labels: { color: "#3B4554", font: { size: 10.5 } } },
          title: {
            display: !!chartSpec.title, text: chartSpec.title || "",
            color: "#141C2B", font: { size: 12, weight: "600" }, padding: { bottom: 10 },
          },
        },
        scales: {
          x: { ticks: { color: "#5F6B7A", font: { size: 10 } }, grid: { color: "#E1E5EB" } },
          y: { ticks: { color: "#5F6B7A", font: { size: 10 } }, grid: { color: "#E1E5EB" } },
        },
      },
    });
  },

  statusLabel(category) {
    const map = {
      auction: "Auction Agent active",
      rfq: "RFQ Agent active",
      requisition: "Requisition Agent active",
      source_to_pay: "Source-to-Pay Agent active",
      insights: "Insights Agent active",
      general: "Assistant ready",
    };
    return map[category] || "Assistant ready";
  },
};
