/**
 * Assistant: ask where something stands, or say what is needed in plain words.
 *
 * A13a kit: .page-header/.page-actions, .card, .callout, .chip, .pill, UI.callout/UI.pill/UI.emptyState. The thread and
 * its rendering stay in ui/js/assistant.js and the shared Conversation state; every answer comes from the tools the
 * assistant may call, and the records it read are the links in the answer. It never sets a price, a ranking or a
 * quantity, so this page has no figure of its own and no confidence percentage.
 */
const AssistantPageView = {
  unsubscribe: null,
  unsubscribeTrail: null,

  PROMPTS: [
    "What is waiting for me?",
    "Which invoices are blocked, and why?",
    "Where is my last purchase request?",
    "Which stock is below its reorder level?",
  ],

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Assistant</h1>
          <p>Ask where something stands, or say what you need in plain words. It reads the company's records and answers;
             it drafts, but a person confirms everything it changes.</p>
        </div>
        <div class="page-actions">
          <span class="pill pill-info" id="statusPill" role="status"><span class="dot" aria-hidden="true"></span>Assistant ready</span>
        </div>
      </div>
      <div class="two-col" style="align-items:start;">
        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">Conversation</h2>
              <p class="card-sub">Answers are read from the platform's records. An answer that rests on a record links to it; when it found nothing, it says so.</p>
            </div>
          </div>
          <div class="card-body" style="display:flex;flex-direction:column;min-height:420px;">
            <div class="chat-thread" id="assistantThread" style="flex:1;overflow-y:auto;max-height:440px;"></div>
            <div class="attach-chip-row" id="assistantAttachChip"></div>
            <div class="chat-composer">
              <input type="file" id="assistantFileInput" accept=".pdf,.xlsx,.xls,.csv" style="display:none;" />
              <i class="ti ti-paperclip composer-attach-btn" id="assistantAttachBtn" title="Attach a quote or a CSV" role="button" tabindex="0" aria-label="Attach a quote or a CSV"></i>
              <input type="text" id="assistantInput" placeholder="Ask a question, or say what you need…" autocomplete="off" aria-label="Ask the assistant">
              <button type="button" class="send-btn" id="assistantSendBtn" aria-label="Send"><i class="ti ti-arrow-right" aria-hidden="true"></i></button>
            </div>
            <div id="assistantPrompts" class="filter-bar" style="margin-top:var(--space-3);" role="group" aria-label="Example questions"></div>
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:var(--space-4);">
        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">What it can answer</h2>
              <p class="card-sub">It reads records; it does not calculate a total or approve anything.</p>
            </div>
          </div>
          <div class="card-body">
            ${UI.callout("info", "Answers come from the records", "Each answer is checked against what the platform's own records returned. It cannot change a price, a ranking or a quantity, and every change it drafts waits for a person.")}
            <ul style="margin-top:var(--space-3);padding-left:var(--space-4);font-size:var(--text-sm);color:var(--color-text-secondary);line-height:1.7;">
              <li>Where a request, order, invoice or payment stands</li>
              <li>What is waiting for you or your role</li>
              <li>Why an invoice is blocked, with the rule that blocked it</li>
              <li>What is short, at risk or below its reorder level</li>
            </ul>
          </div>
        </div>
        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">Agent trail</h2>
              <p class="card-sub">The last steps it took for you.</p>
            </div>
            <div class="card-actions"><a class="btn btn-sm" id="openTrailBtn" href="#/trail"><i class="ti ti-history" aria-hidden="true"></i>Open agent trail</a></div>
          </div>
          <div class="card-body"><div class="trail-list" id="miniTrailList"></div></div>
        </div>
        </div>
      </div>`;

    const thread = document.getElementById("assistantThread");
    const input = document.getElementById("assistantInput");
    const sendBtn = document.getElementById("assistantSendBtn");
    const statusPill = document.getElementById("statusPill");
    const miniTrail = document.getElementById("miniTrailList");

    const prefill = Prefill.consume();
    if (prefill) input.value = prefill;

    const attachment = ComposerAttachment.makeController(
      document.getElementById("assistantFileInput"),
      document.getElementById("assistantAttachChip"),
    );
    const attachBtn = document.getElementById("assistantAttachBtn");
    attachBtn.addEventListener("click", () => {
      document.getElementById("assistantFileInput").click();
    });
    attachBtn.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        document.getElementById("assistantFileInput").click();
      }
    });

    const submit = () => {
      const text = input.value.trim();
      if (!text && !attachment.hasPending()) return;
      input.value = "";
      sendBtn.disabled = true;
      Conversation.send(attachment.buildMessage(text));
      attachment.clear();
      document.getElementById("assistantPrompts").innerHTML = "";
    };
    sendBtn.addEventListener("click", submit);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); });
    input.focus();

    this.prompts(sendBtn);
    Assistant.renderThread(thread, Conversation.messages);

    this.unsubscribe = Conversation.subscribe((messages, category) => {
      Assistant.renderThread(thread, messages);
      statusPill.innerHTML = `<span class="dot" aria-hidden="true"></span>${Assistant.statusLabel(category)}`;
      sendBtn.disabled = false;
      if (messages.length) {
        const box = document.getElementById("assistantPrompts");
        if (box) box.innerHTML = "";
      }
    });

    const renderMiniTrail = () => {
      miniTrail.innerHTML = "";
      if (!Trail.recent.length) {
        miniTrail.innerHTML = UI.emptyState({
          title: "No agent activity yet",
          text: "The steps the assistant takes appear here.",
          compact: true,
          icon: "ti-route",
        });
        return;
      }
      Trail.recent.slice(0, 6).forEach((evt, i) => {
        miniTrail.appendChild(Trail.renderEntry(evt, { isNew: i === 0 }));
      });
    };
    renderMiniTrail();
    this.unsubscribeTrail = Trail.subscribe(renderMiniTrail);
  },

  /** Example questions only, never an answer: a person still has to ask. */
  prompts(sendBtn) {
    const box = document.getElementById("assistantPrompts");
    if (!box || Conversation.messages.length) return;
    box.innerHTML = this.PROMPTS.map((p) => `<button type="button" class="chip" data-prompt="${escapeHtml(p)}">${escapeHtml(p)}</button>`).join("");
    box.querySelectorAll("[data-prompt]").forEach((chip) => chip.addEventListener("click", () => {
      Conversation.send(chip.dataset.prompt);
      sendBtn.disabled = true;
      box.innerHTML = "";
    }));
  },

  unmount() {
    if (this.unsubscribe) this.unsubscribe();
    if (this.unsubscribeTrail) this.unsubscribeTrail();
  },
};
