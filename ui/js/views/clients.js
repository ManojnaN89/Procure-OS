/** Platform client provisioning, opened from the development super admin's switcher. */
globalThis.ClientsView = {
  show(overlay, original) {
    const pane = document.createElement("main");
    pane.className = "card card-body u-stack";
    pane.style.cssText = "width:min(960px,96vw);margin:auto;max-height:92vh;overflow:auto;text-align:left";
    const intro = overlay.querySelector(".login-intro");
    const panel = original.parentElement;
    const columns = overlay.style.gridTemplateColumns;
    intro.style.display = "none";
    panel.style.display = "none";
    overlay.style.gridTemplateColumns = "1fr";
    overlay.append(pane);
    overlay.classList.add("open");
    document.getElementById("app")?.setAttribute("inert", "");
    this.render(pane, {
      close: () => {
        pane.remove();
        intro.style.removeProperty("display");
        panel.style.removeProperty("display");
        overlay.style.gridTemplateColumns = columns;
        history.replaceState(null, "", "/");
        void DevSwitch.chooseFirst();
        panel.querySelector("[data-clients-link]")?.focus();
      },
    });
  },

  render(root, { close } = {}) {
    if (!DevSwitch.isSuperAdmin()) {
      root.innerHTML = UI.noAccess({ what: "Clients" });
      return;
    }
    const stages = {
      queued: "Queued", creating_database: "Creating database and running migrations",
      loading_reference: "Loading reference data", database_ready: "Database ready", inviting_administrator: "Inviting administrator",
      ready: "Administrator invited", failed: "Setup failed", retry_database: "Database setup failed",
    };
    root.innerHTML = `
      <header class="page-header page-header-row"><h1 tabindex="-1">Clients</h1>
        <div class="u-inline">
          ${close ? '<button type="button" class="btn" data-close>Company switcher</button>' : ""}
          <button type="button" class="btn" data-sign-out>Sign out</button>
          <button type="button" class="btn btn-primary" data-new disabled>New client</button>
        </div>
      </header>
      <form class="u-stack" data-client-form hidden>
        <div class="suite-filters suite-filter-fields">
          <label class="field">Company legal name<input name="name" required maxlength="200"></label>
          <label class="field">Short code
            <input name="slug" required pattern="[a-z][a-z0-9_]{1,30}" maxlength="31" autocapitalize="none"
              title="2 to 31 lowercase letters, digits or underscores, starting with a letter">
          </label>
          <label class="field">GSTIN<input name="gstin" required minlength="15" maxlength="15"></label>
          <label class="field">Registered state<select name="state_code" required></select></label>
          <label class="field">First administrator's name<input name="admin_name" required maxlength="200"></label>
          <label class="field">First administrator's email<input name="admin_email" type="email" required maxlength="254"></label>
        </div>
        <div class="u-inline">
          <button type="submit" class="btn btn-primary">Create client</button>
          <button type="button" class="btn" data-cancel>Cancel</button>
        </div>
      </form>
      <p data-client-status role="status" tabindex="-1"></p>
      <p class="field-error" data-client-error role="alert"></p>
      <div data-client-list>${UI.loadingState(5, "Loading clients…")}</div>`;
    const esc = escapeHtml;
    const form = root.querySelector("[data-client-form]");
    const newButton = root.querySelector("[data-new]");
    const error = root.querySelector("[data-client-error]");
    const status = root.querySelector("[data-client-status]");
    const list = root.querySelector("[data-client-list]");
    const submit = form.querySelector('[type="submit"]');
    let timer;
    let clientsBySlug = new Map();
    const load = async () => {
      clearTimeout(timer);
      try {
        const { clients, states } = await API.getJSON("/api/clients");
        if (!root.isConnected) return;
        clientsBySlug = new Map(clients.map((client) => [client.slug, client]));
        if (!form.elements.state_code.options.length) {
          form.elements.state_code.innerHTML = '<option value="">Choose a state</option>'
            + Object.entries(states).sort(([, a], [, b]) => a.localeCompare(b))
              .map(([code, name]) => `<option value="${esc(code)}">${esc(name)}</option>`).join("");
        }
        newButton.disabled = false;
        const columns = [
          { key: "name", label: "Company" }, { key: "slug", label: "Short code" },
          { key: "state", label: "State" }, { key: "created", label: "Created" },
          { key: "admin", label: "Administrator" }, { key: "people", label: "People" },
          { key: "progress", label: "Setup progress", sort: false }, { key: "cutover", label: "Cutover", sort: false },
        ];
        list.innerHTML = UI.dataTable({
          label: "Clients", columns, minWidth: 740, empty: "No clients yet",
          rows: clients.map((client) => ({
            key: client.slug,
            values: { name: client.name, slug: client.slug, state: client.state, created: client.created_at,
              admin: client.admin, people: client.people_count },
            cells: {
              name: UI.tableText(client.name), slug: UI.tableText(client.slug),
              state: UI.statusChip(client.state.charAt(0).toUpperCase() + client.state.slice(1), client.state === "live" ? "done" : "draft"),
              created: client.created_at ? UI.date(client.created_at) : "—",
              admin: `${esc(client.admin || "—")}${client.admin_email ? `<br><small class="cell-muted">${esc(client.admin_email)}</small>` : ""}`,
              people: String(client.people_count),
              progress: `${esc(stages[client.stage] || "—")}${client.can_retry
                ? ` <button class="btn btn-sm" data-retry="${esc(client.slug)}" type="button">Retry</button>` : ""}`,
              cutover: this.cutoverCell(client),
            },
          })),
        });
        UI.bindTable(list.querySelector(".suite-table-scroll"));
        if (clients.some((client) => client.cutover_status === "running" ||
          client.stage && !["ready", "failed", "retry_database"].includes(client.stage))) {
          timer = setTimeout(load, 2500);
        }
      } catch (failure) {
        if (!root.isConnected) return;
        list.innerHTML = '<button type="button" class="btn" data-reload>Retry loading clients</button>';
        list.querySelector("[data-reload]").onclick = load;
        error.textContent = failure.detail || "Could not load clients.";
      }
    };
    const post = async (path, body) => {
      const result = await API.postJSON(path, body);
      if (!result.ok) {
        const detail = result.data.detail;
        throw new Error(typeof detail === "string" ? detail : "Check the company details and try again.");
      }
      return result.data;
    };
    root.querySelector("[data-close]")?.addEventListener("click", () => { clearTimeout(timer); close(); });
    root.querySelector("[data-sign-out]").onclick = () => Auth.signOut();
    newButton.onclick = () => { form.hidden = false; form.elements.name.focus(); };
    form.querySelector("[data-cancel]").onclick = () => { form.hidden = true; newButton.focus(); };
    form.onsubmit = async (event) => {
      event.preventDefault();
      error.textContent = "";
      submit.disabled = true;
      try {
        const { slug } = await post("/api/clients", Object.fromEntries(new FormData(form)));
        status.textContent = `Setup requested for ${slug}.`;
        form.reset();
        form.hidden = true;
        await load();
      } catch (failure) {
        error.textContent = failure.message;
      } finally {
        submit.disabled = false;
      }
    };
    list.onclick = async ({ target }) => {
      const cutover = target.closest("[data-start-cutover]");
      if (cutover) {
        await this.openCutover(root, cutover, clientsBySlug.get(cutover.dataset.startCutover), async (slug) => {
          status.textContent = `Cutover started for ${slug}.`;
          status.focus();
          await load();
        });
        return;
      }
      const button = target.closest("[data-retry]");
      if (!button) return;
      error.textContent = "";
      button.disabled = true;
      try {
        await post(`/api/clients/${encodeURIComponent(button.dataset.retry)}/retry`);
        status.textContent = `Retry requested for ${button.dataset.retry}.`;
        await load();
      } catch (failure) {
        error.textContent = failure.message;
        button.disabled = false;
      }
    };
    root.querySelector("h1").focus();
    void load();
  },

  cutoverCell(client) {
    const labels = { running: ["Running", "waiting"], done: ["Done", "done"], failed: ["Failed", "blocked"] };
    const progress = labels[client.cutover_status];
    const button = client.can_cutover && (client.cutover_status !== "running" || client.can_retry_cutover)
      ? `<button type="button" class="btn btn-sm" data-start-cutover="${escapeHtml(client.slug)}">${
        client.can_retry_cutover ? "Retry cutover" : "Start cutover"}</button>` : "";
    return `${progress ? UI.pill(...progress) : ""}${client.cutover_reason ? `<div>${escapeHtml(client.cutover_reason)}</div>` : ""}
      ${client.cutover_error ? `<p class="field-error">${escapeHtml(client.cutover_error)}</p>` : ""}${button || (progress ? "" : "—")}`;
  },

  cutoverError(data, fallback) {
    const findings = data.findings?.map(({ message }) => message) || data.blockers;
    return `<p>${escapeHtml(typeof data.detail === "string" ? data.detail : fallback)}</p>${findings?.length
      ? `<ul class="u-list">${findings.map((message) => `<li>${escapeHtml(message)}</li>`).join("")}</ul>` : ""}`;
  },

  async openCutover(root, opener, client, onStarted) {
    const panel = UI.openPreview(root, {
      id: "client-cutover", title: `${client.can_retry_cutover ? "Retry cutover" : "Start cutover"} · ${client.name}`,
      body: `<div data-cutover-preview>${UI.skeletonRows(3, "Checking what will be carried")}</div>`,
    }, { opener });
    const host = panel.querySelector("[data-cutover-preview]");
    const path = `/api/clients/${encodeURIComponent(client.slug)}/cutover`;
    try {
      const { ok, data } = await API.postJSON(`${path}/preview`);
      if (!host.isConnected) return;
      if (!ok) {
        host.innerHTML = this.cutoverError(data, "Could not preview cutover.");
        return;
      }
      const carried = Object.entries(data.carried);
      const total = carried.reduce((sum, [, count]) => sum + count, 0);
      host.innerHTML = `<form class="u-stack">
        <p>Cutover archives the setup database and starts a clean one. Setup transactions stay in the archive.</p>
        <details><summary>${plural(total, "row")} to carry</summary><ul class="u-list">${carried
          .filter(([, count]) => count > 0).map(([table, count]) => `<li>${escapeHtml(table.replaceAll("_", " "))} (${count})</li>`).join("")}</ul></details>
        <label class="field">Reason<textarea name="reason" required maxlength="1000">${escapeHtml(client.cutover_reason || "")}</textarea></label>
        <div class="field-error" data-cutover-error role="alert"></div>
        <div><button type="submit" class="btn btn-primary">Start cutover</button></div>
      </form>`;
      const form = host.querySelector("form");
      const button = form.querySelector('[type="submit"]');
      const error = form.querySelector("[data-cutover-error]");
      form.onsubmit = async (event) => {
        event.preventDefault();
        const reason = form.elements.reason.value.trim();
        if (!reason) {
          error.textContent = "Enter a reason for cutover.";
          form.elements.reason.focus();
          return;
        }
        button.disabled = true;
        error.textContent = "";
        try {
          const result = await API.postJSON(path, { reason });
          if (!result.ok) {
            error.innerHTML = this.cutoverError(result.data, "Could not start cutover.");
            return;
          }
          panel.querySelector("[data-close-panel]").click();
          await onStarted(client.slug);
        } catch {
          error.textContent = "Could not start cutover. Check the client’s status and try again.";
        } finally {
          button.disabled = false;
        }
      };
    } catch {
      if (host.isConnected) host.textContent = "Could not preview cutover. Try again.";
    }
  },
};

if (typeof Router !== "undefined") Router.register("clients", globalThis.ClientsView);

