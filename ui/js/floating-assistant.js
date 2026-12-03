/** Opens the shared conversation from the top bar and keeps the current record in view. */
const FloatingAssistant = {
  init() {
    this.ask = document.getElementById("askBtn");
    this.panel = document.getElementById("floatingPanel");
    this.body = document.getElementById("floatingPanelBody");
    this.input = document.getElementById("floatingInput");
    this.sendBtn = document.getElementById("floatingSendBtn");
    this.context = document.getElementById("floatingContext");
    this.ask.addEventListener("click", () => this.toggle());
    document.getElementById("floatingPanelClose").addEventListener("click", () => this.close());
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") this.close();
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "k" && !event.repeat) {
        event.preventDefault();
        if (FocusMode.active) FocusMode.exit();
        this.open();
      }
    });
    this.sendBtn.addEventListener("click", () => this.submit());
    this.input.addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.isComposing) this.submit(); });

    Conversation.subscribe((messages) => {
      if (this.panel.classList.contains("open")) {
        this.render(messages);
        this.sendBtn.disabled = !!messages.at(-1)?.pending;
      }
    });
  },

  toggle() {
    this.panel.classList.contains("open") ? this.close() : this.open();
  },

  updateContext() {
    const record = Assistant.currentRecord();
    this.context.hidden = !record;
    this.context.innerHTML = UI.documentText(record);
  },

  open() {
    TrailDrawer.close();
    Notifications.closeDropdown();
    if (!this.panel.classList.contains("open")) this.opener = document.activeElement;
    this.panel.classList.add("open");
    this.ask.setAttribute("aria-expanded", "true");
    this.updateContext();
    const draft = Prefill.consume();
    if (draft) this.input.value = draft;
    this.render(Conversation.messages);
    this.sendBtn.disabled = !!Conversation.messages.at(-1)?.pending;
    this.input.focus();
  },

  render(messages) {
    Assistant.renderThread(this.body, messages);
    Assistant.renderStarterQuestions(this.body, messages, this.input, () => this.submit());
  },

  close() {
    if (!this.panel.classList.contains("open")) return;
    this.panel.classList.remove("open");
    this.ask.setAttribute("aria-expanded", "false");
    if (this.panel.contains(document.activeElement)) {
      const opener = this.opener?.isConnected && this.opener !== document.body ? this.opener : this.ask;
      opener.focus({ preventScroll: true });
    }
  },

  submit() {
    const text = this.input.value.trim();
    if (!text || this.sendBtn.disabled) return;
    this.input.value = "";
    Conversation.send(text, { currentRecord: Assistant.currentRecord() });
  },
};
