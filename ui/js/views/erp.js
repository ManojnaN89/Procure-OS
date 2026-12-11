/**
 * Data: the one ERP this company pulls from, what the platform keeps from it, and who owns what.
 *
 * Three tabs, one job each. Onboarding walks the four steps from a connection's first test to a matrix that says who
 * writes each field, every state read from the server. Integrations opens on a catalogue of connectors: the one working
 * for this company, the real connectors available, and the rest plainly planned; it then shows the connection in use
 * and where a connection is changed (this screen cannot change it). Master data holds what the ERP sent and what the
 * platform added to it: freshness, ownership, unit conversions, the ERP's own keys and the documents posted out. Every
 * figure is the server's; nothing here computes one.
 */
const ErpView = {
  ENTITIES: [
    ["item_master", "Item master"],
    ["bom", "Bills of material"],
    ["stock", "Stock on hand"],
    ["open_po", "Open orders"],
    ["production_plan", "Production plan"],
  ],

  // The three connectors `erp/sync.py` can build. Nothing here is a system the platform talks to: it is the kind of
  // connection, and a kind that is not one of these has no reader at all.
  KINDS: [
    {
      key: "simulated",
      name: "ERP export files",
      reads: "The five export files of the company's ERP, read from a stored folder. Used until the ERP itself can be reached.",
      posts: "Yes: the document is kept beside the exports and answered with the ERP's own number.",
    },
    {
      key: "sftp",
      name: "SFTP folder",
      reads: "The client ERP's nightly export, dropped in a folder mounted on this machine. The same five files, the same run log.",
      posts: "No: a folder drop only carries the ERP's exports out.",
    },
    {
      key: "api",
      name: "REST API",
      reads: "One GET per entity against the client's API, its field names mapped to ours. No live system has been talked to yet.",
      posts: "When its config gives the address a document is sent to (post_path); it answers with the ERP's own number.",
    },
  ],

  // The catalogue on Integrations. The first three are the kinds erp/sync.py can build; the rest are named only, with
  // no claim about a protocol, credentials, permissions or entities. Status is worked out from this company's row.
  CONNECTORS: [
    {
      key: "sap", name: "SAP S/4HANA", kind: "simulated",
      line: "Reads the five export files of the company's SAP.",
    },
    {
      key: "sftp", name: "SFTP folder", kind: "sftp",
      line: "The client's ERP writes the five export files to a folder.",
    },
    {
      key: "api", name: "REST API", kind: "api",
      line: "One endpoint per entity, fields mapped in configuration.",
    },
    {
      key: "dynamics", name: "Microsoft Dynamics 365", kind: "api",
      line: "Reads purchasing data and sends approved orders. Ask the platform team to set up the connection.",
    },
    { key: "netsuite", name: "NetSuite", line: "Not implemented in this release.", planned: true },
    { key: "epicor", name: "Epicor Kinetic", line: "Not implemented in this release.", planned: true },
    { key: "sage", name: "Sage X3", line: "Not implemented in this release.", planned: true },
    { key: "odoo", name: "Odoo", line: "Not implemented in this release.", planned: true },
  ],

  connections: [],
  connection: null,
  runs: [],
  run: null, // the run opened at #/erp/<id>, with every row it touched
  runId: null,
  freshness: [], // each entity the ERP sends: when it last came, how old it is, the hours this company allows
  ownership: [], // who writes each field: the ERP or the platform
  conversions: [], // the ERP's unit beside the one the item is kept in
  refs: [], // the ERP's own key for each of our rows
  postings: [], // the documents posted out to the ERP, one per number and version
  tab: "onboarding",
  connector: null, // the catalogue card opened on Integrations; null opens the one working for this company
  connectionsFailed: false,
  runsFailed: false,
  freshnessFailed: false,
  ownershipFailed: false,
  conversionsFailed: false,
  refsFailed: false,
  postingsFailed: false,
  testResult: null, // { ok, message, checked_at } from the last test
  syncNote: "", // markup above the tabs: what a sync did, or why it did not run
  eventResult: "", // markup under the demo event
  busy: false, // a sync is running; it does not stop a retry on another page
  retrying: false,

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  /** The whole screen is the ERP administrator's; without the permission the server refuses every call. */
  mayManage() {
    return typeof Auth !== "undefined" && typeof Auth.can === "function" && Auth.can("admin.erp");
  },

  async render(container, params) {
    if (params?.imports === "attention") return DashKit.readWorkList(container, {
      title: "Recent imports needing attention", url: "/api/workspace/imports-needing-attention",
      empty: "No recent imports need attention", subtitle: "Demand imports, master uploads and ERP syncs from the past seven days",
    });
    this.runId = params && params.id ? String(params.id) : null;
    this.workSection = params?.workSection;
    this.connections = [];
    this.connection = null;
    this.runs = [];
    this.run = null;
    this.freshness = [];
    this.ownership = [];
    this.conversions = [];
    this.refs = [];
    this.postings = [];
    this.stepPolicy = null;
    this.tab = this.workSection || "onboarding";
    this.connector = null;
    this.testResult = null;
    this.syncNote = "";
    this.eventResult = "";
    const detail = Boolean(this.runId);
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          ${detail ? UI.backLink("#/erp", "ERP") : ""}
          <div style="display:flex;align-items:center;gap:var(--space-2);flex-wrap:wrap;">
            <h1>${detail ? `Sync run ${this.esc(this.runId)}` : "ERP integrations"}</h1>
            <span id="erpHeaderStatus">${UI.pill(detail ? "Loading" : "Checking", "draft")}</span>
          </div>
        </div>
        <div class="page-actions" id="erpActions"></div>
      </div>
      <div id="erpBody">${UI.loadingState(detail ? 3 : 5, detail ? "Loading the sync run…" : "Loading the ERP data…")}</div>`;
    if (detail) await this.loadRun();
    else await this.loadAll();
  },

  // ---------- the connection and its log ----------

  async loadAll() {
    if (!document.getElementById("erpBody")) return; // the person has already gone to another page
    this.freshnessFailed = false;
    this.ownershipFailed = false;
    this.conversionsFailed = false;
    this.refsFailed = false;
    this.postingsFailed = false;
    const [connections, runs, freshness, ownership, conversions, refs, postings, policy] = await Promise.allSettled([
      API.getJSON("/api/erp/connections"),
      API.getJSON("/api/erp/runs"),
      API.getJSON("/api/erp/freshness"),
      API.getJSON("/api/erp/ownership"),
      API.getJSON("/api/erp/uom"),
      API.getJSON("/api/erp/external-refs"),
      API.getJSON("/api/erp/postings"),
      Auth.can("admin.settings") ? API.getJSON("/api/setup/autopilot") : null,
      this.mayManage() ? Nav.companyState({ refresh: true }) : null,
    ]);
    this.stepPolicy = policy.value;
    if (!document.getElementById("erpBody")) return;
    if (this.runId) return; // a run was opened while this read waited: its page owns the body now
    this.connectionsFailed = connections.status === "rejected";
    this.runsFailed = runs.status === "rejected";
    if (connections.status === "rejected" && runs.status === "rejected") {
      this.refused("The ERP data could not load", connections.reason);
      return;
    }
    this.connections = this.rows(connections);
    this.freshness = this.rows(freshness, "freshnessFailed");
    this.ownership = this.rows(ownership, "ownershipFailed");
    this.conversions = this.rows(conversions, "conversionsFailed");
    this.refs = this.rows(refs, "refsFailed");
    this.postings = this.rows(postings, "postingsFailed");
    this.connection = this.connections[0] || null;
    const all = this.rows(runs);
    const start = (run) => {
      const at = Date.parse(run?.started_at || "");
      return Number.isNaN(at) ? 0 : at;
    };
    // newest first, and only this connection's runs (a company has one today; the filter keeps it honest if it gets two)
    this.runs = all
      .filter((run) => !this.connection || run.connection_id === undefined || run.connection_id === this.connection.id)
      .slice()
      .sort((a, b) => start(b) - start(a));
    this.drawList();
  },

  /** One endpoint's answer as a list; a refusal is remembered so its card can say what did not load. */
  rows(settled, flag) {
    if (settled.status === "fulfilled" && Array.isArray(settled.value)) return settled.value;
    if (flag) this[flag] = true;
    return [];
  },

  async loadRun() {
    const wanted = this.runId;
    let detail = null;
    try {
      detail = await API.getJSON(`/api/erp/runs/${encodeURIComponent(wanted)}`);
    } catch {
      detail = null;
    }
    if (!document.getElementById("erpBody") || this.runId !== wanted) return; // another page, or another run, opened
    this.run = detail;
    this.drawRun();
  },

  /** Neither the connection nor the log answered: say who may open this screen, not just "failed". */
  refused(title, error = null) {
    const box = document.getElementById("erpBody");
    const status = document.getElementById("erpHeaderStatus");
    if (status) status.innerHTML = UI.pill("Unavailable", "blocked");
    if (!box) return;
    if (error && error.status === 403) { box.innerHTML = UI.noAccess({ what: "ERP data" }); return; }
    const text = this.mayManage()
      ? "Reload the page to try again. If it still fails, the platform logs say why."
      : "Only the ERP administrator may open this screen.";
    box.innerHTML = UI.errorState({ title, text });
  },

  drawList() {
    if (this.runId) return; // a sync that finished after a run was opened never paints the list over that run
    const box = document.getElementById("erpBody");
    if (!box) return;
    const status = document.getElementById("erpHeaderStatus");
    if (status) {
      status.innerHTML = this.connectionsFailed
        ? UI.pill("Unavailable", "blocked")
        : this.connection
          ? this.statusPill(this.connection.status)
          : UI.pill("Not connected", "draft");
    }
    // Test and Sync now act on the connection itself, so they sit in the page's action bar, over every tab
    const actions = document.getElementById("erpActions");
    if (actions) actions.innerHTML = this.connection && this.mayManage()
      ? `<button type="button" class="btn" id="erpTest"><i class="ti ti-plug-connected" aria-hidden="true"></i>Test connection</button>
         <button type="button" class="btn btn-primary" id="erpSync"><i class="ti ti-refresh" aria-hidden="true"></i>Sync now</button>`
      : "";
    const sections = [
      { key: "onboarding", label: "Onboarding", html: this.onboardingPanel() },
      { key: "integrations", label: "Integrations", html: this.integrationsPanel() },
      { key: "master-data", label: "Master data", html: this.masterDataPanel() },
    ];
    const content = this.workSection
      ? sections.find(({ key }) => key === this.workSection).html
      : UI.tabs("erpTabs", sections, this.tab);
    box.innerHTML = `${this.testResultHtml()}${this.syncNote}${content}`;
    this.wireList();
    this.wireMasterData();
    this.bindErpTables(box);
  },

  // ---------- Onboarding: four steps, each state the server's ----------

  onboardingPanel() {
    const connected = Boolean(this.connection);
    const synced = this.runs.some((run) => run.status === "done" || run.status === "partial");
    const active = !connected ? "connect" : !synced ? "sync" : "monitor";
    return `<div data-erp-stages>${UI.stageStrip({ label: "ERP setup", stages: [
      { name: "Connect", state: connected ? "done" : "current" },
      { name: "Sync", state: synced ? "done" : connected ? "current" : "todo" },
      { name: "Monitor", state: synced ? "current" : "todo" },
    ] })}</div>` + UI.tabs("erpWizard", [
      { key: "connect", label: "Connect", html: this.stepConnect() },
      { key: "sync", label: "Sync", html: this.stepFirstSync() + this.syncLogCard() },
      { key: "monitor", label: "Monitor", html: this.stepFreshness() + this.stepOwnership() },
    ], active);
  },

  stepTitle(_step, title, pill) {
    return `${this.esc(title)} ${pill}`;
  },

  stepConnect() {
    if (this.connectionsFailed) {
      return UI.card({
        title: this.stepTitle(1, "Connect and test", UI.pill("Unavailable", "blocked")),
        body: UI.errorState({
          title: "The ERP connection could not load",
          text: "Reload the page to try again. If it still fails, the platform logs say why.",
          compact: true,
        }),
      });
    }
    const c = this.connection;
    if (!c) {
      return UI.card({
        title: this.stepTitle(1, "Connect and test", UI.pill("Not yet", "draft")),
        body: UI.emptyState({
          title: "No ERP connection yet",
          text: "Connection owner · Platform team",
          icon: "ti-plug-connected",
          compact: true,
        }),
      });
    }
    const kind = this.kindName(c.kind);
    const tested = this.testResult && this.testResult.checked_at ? this.exact(this.testResult.checked_at) : null;
    return UI.card({
      title: this.stepTitle(1, "Connect and test", this.statusPill(c.status)),
      body: `<dl class="facts">
          <div><dt>System</dt><dd>${this.esc(this.systemName(c.system) || "—")}</dd></div>
          <div><dt>Kind</dt><dd>${UI.pill(kind, c.kind === "simulated" ? "info" : "done", { dot: false })}</dd></div>
          <div><dt>Status</dt><dd>${this.statusPill(c.status)}</dd></div>
          <div><dt>Last tested</dt><dd>${tested ? this.esc(tested) : `<span class="cell-muted">not tested since this page opened</span>`}</dd></div>
        </dl>
        `,
      foot: this.mayManage() ? "" : UI.callout("info", "Read only", "An ERP administrator tests the connection and runs a sync."),
    });
  },

  stepFirstSync() {
    if (this.runsFailed) {
      return UI.card({
        title: this.stepTitle(2, "First sync", UI.pill("Unavailable", "blocked")),
        body: UI.errorState({ title: "The sync history could not load", text: "Reload the page to try again.", compact: true }),
      });
    }
    const latest = this.runs[0] || null;
    const body = latest
      ? `<dl class="facts">
          <div><dt>Last run</dt><dd><a class="doc-no" href="#/erp/${encodeURIComponent(latest.id)}">Run ${this.esc(latest.id)}</a></dd></div>
          <div><dt>Started</dt><dd>${this.esc(this.exact(latest.started_at))}<div class="help">${this.esc(this.relative(latest.started_at))}</div></dd></div>
          <div><dt>Trigger</dt><dd>${this.esc(this.word(latest.trigger))}</dd></div>
          <div><dt>What it did</dt><dd>${this.esc(this.runSentence(latest))}</dd></div>
        </dl>
        <div class="stat-grid" style="margin:var(--space-4) 0 0;">${this.latestGrid(latest)}</div>`
      : UI.emptyState({
        title: "No sync has run yet",
        text: this.mayManage()
          ? "Sync now pulls the item master, bills of material, stock on hand, open orders and the production plan."
          : "A sync pulls the item master, bills of material, stock on hand, open orders and the production plan.",
        next: this.mayManage() ? "use Sync now in the action bar." : "an ERP administrator starts one.",
        icon: "ti-history",
        compact: true,
      });
    return UI.card({
      title: this.stepTitle(2, "First sync", latest ? this.runPill(latest.status) : UI.pill("Not yet", "draft")),
      body,
    });
  },

  /** Each entity's counts in the latest run: loaded, then updated or left out, exactly as the server counted them. */
  latestGrid(latest) {
    return this.entityColumns()
      .map(([key, label]) => {
        const counts = latest && latest.counts ? latest.counts[key] : null;
        if (!counts || typeof counts !== "object") {
          return UI.kpi({ label, value: "—", sub: latest ? "not in this run" : "no sync yet" });
        }
        const sub = [`${plural(Number(counts.updated) || 0, "row")} updated`];
        sub.push(Number(counts.rejected || 0) > 0 ? `${plural(Number(counts.rejected), "row")} left out` : "none left out");
        return UI.kpi({
          label,
          value: this.text(counts.loaded),
          sub: sub.join(" · "),
          tone: Number(counts.rejected || 0) > 0 ? "danger" : "",
        });
      })
      .join("");
  },

  stepFreshness() {
    if (this.freshnessFailed) {
      return UI.card({
        title: this.stepTitle(3, "Data freshness", UI.pill("Unavailable", "blocked")),
        body: UI.errorState({ title: "How old the ERP's data is could not load", text: "Reload the page to try again.", compact: true }),
      });
    }
    const rows = this.freshness;
    const tracked = rows.filter((r) => r.tracked);
    const stale = rows.filter((r) => r.stale);
    const never = rows.filter((r) => !r.tracked);
    const state = stale.length
      ? UI.pill(`${plural(stale.length, "entity", "entities")} stale`, "blocked")
      : tracked.length
        ? UI.pill("Current", "done")
        : UI.pill("Not measured", "draft");
    const lines = [];
    if (!rows.length) {
      lines.push("No sources tracked.");
    } else {
      if (!tracked.length) {
        lines.push(`Awaiting first sync · ${never.map((r) => this.entityLabel(r.entity)).join(", ")}`);
      } else {
        lines.push(`${plural(tracked.length, "entity", "entities")} synced · ${rows.length} tracked`);
        if (never.length) lines.push(`Never synced · ${never.map((r) => this.entityLabel(r.entity)).join(", ")}`);
      }
      if (stale.length) lines.push(`Stale · ${stale.map((r) => r.reason || this.entityLabel(r.entity)).join(" · ")}`);
    }
    return UI.card({
      title: this.stepTitle(3, "Data freshness", state),
      actions: `<button type="button" class="btn btn-sm" id="erpToMaster">Open master data</button>`,
      body: lines.map((line) => `<p class="help" style="margin:0 0 var(--space-2);">${this.esc(line)}</p>`).join(""),
    });
  },

  stepOwnership() {
    const matrix = this.ownership;
    const conversions = this.conversions;
    const erp = matrix.filter((r) => r.owner === "erp").length;
    const platform = matrix.filter((r) => r.owner === "platform").length;
    const state = this.ownershipFailed || this.conversionsFailed
      ? UI.pill("Unavailable", "blocked")
      : matrix.length
        ? UI.pill("On record", "done")
        : UI.pill("Not set", "draft");
    const lines = [];
    if (this.ownershipFailed) lines.push("The ownership matrix could not load.");
    else if (!matrix.length) lines.push("The ownership matrix has no row yet: a field with no row is the platform's, except the item fields a sync has always written.");
    else lines.push(`The ERP writes ${plural(erp, "field")} and the platform writes ${plural(platform, "field")}. A sync writes only what the matrix grants the ERP, and a person cannot change a field the ERP keeps.`);
    if (this.conversionsFailed) lines.push("The unit conversions could not load.");
    else if (!conversions.length) lines.push("No unit conversion is on record: a row the ERP sends in a unit the item is not kept in is refused, with the reason in its run.");
    else lines.push(`${plural(conversions.length, "unit conversion")} on record, so a quantity the ERP sends in another unit is converted to the item's own.`);
    return UI.card({
      title: this.stepTitle(4, "Ownership and units", state),
      body: lines.map((line) => `<p class="help" style="margin:0 0 var(--space-2);">${this.esc(line)}</p>`).join(""),
    });
  },

  // ---------- Integrations: the connection in use, the connectors, and where one is changed ----------

  integrationsPanel() {
    const runs = this.runs.slice(0, 4);
    const latest = runs.length ? `<ul class="u-plain-list u-stack-sm">${runs.map((run) => `<li>
      <a href="#/erp/${encodeURIComponent(run.id)}">${this.esc(UI.dateTime(run.started_at))}</a>
      ${this.runPill(run.status)}${["done", "partial", "failed"].includes(run.status)
        ? `<div class="cell-muted">${this.esc(this.runSentence(run))}</div>` : ""}
    </li>`).join("")}</ul>` : UI.recordEmpty(this.runsFailed ? "Sync history could not load." : "No sync runs recorded.");
    const freshness = this.freshness.length ? UI.facts(this.freshness.map((row) =>
      [this.entityLabel(row.entity), this.esc(plural(row.threshold_hours, "hour"))])) :
      UI.recordEmpty(this.freshnessFailed ? "Freshness settings could not load." : "No freshness limits configured.");
    const masterHref = "#/integrations/erp?tab=master-data";
    const demandHref = "#/demand?tab=loaded";
    const uploads = Auth.can("demand.import") && !Router.resolve(demandHref).restricted ? UI.card({
      title: "File uploads",
      actions: `<a class="btn btn-sm" href="${demandHref}">Demand imports</a>`,
      body: "Load CSV or Excel files and review the saved column mappings.",
    }) : "";
    return `<div class="u-stack">
      ${this.connectorCatalogueCard()}
      <div class="control-columns">
        <div class="u-stack"><div id="erpConnectorDetail">${this.connectorDetailHtml()}</div>${this.stepOwnershipCard()}</div>
        <aside class="u-stack">
          ${UI.card({ title: "Data freshness", body: freshness, actions: `<a class="btn btn-sm" href="${masterHref}">ERP master data</a>` })}
          ${UI.card({ title: "Recent syncs", body: latest })}
          ${uploads}
        </aside>
      </div>
      ${this.mayManage() ? this.planChangeCard() : ""}
    </div>`;
  },

  stepOwnershipCard() {
    const settings = this.stepPolicy?.policy;
    if (!settings) return "";
    const view = ConfigurationAutomationView;
    return UI.card({ title: "Who owns each step", body: `<div class="u-stack-sm">${view.stages.map(([key, title]) =>
      `<div class="page-header-row"><strong>${this.esc(title)}</strong><div class="btn-row" role="group" aria-label="${this.esc(title)}">
        ${view.modes.map(([value, label]) => `<button type="button" class="btn btn-sm${settings[key] === value ? " btn-primary" : ""}"
          data-erp-step="${key}" data-erp-mode="${value}" aria-pressed="${settings[key] === value}">${label}</button>`).join("")}
      </div></div>`).join("")}</div>` });
  },

  connectionCard() {
    if (this.connectionsFailed) {
      return UI.card({
        title: "The Connection in Use",
        body: UI.errorState({
          title: "The ERP connection could not load",
          text: "Reload the page to try again. If it still fails, the platform logs say why.",
          compact: true,
        }),
      });
    }
    const c = this.connection;
    if (!c) {
      return UI.card({
        title: "The Connection in Use",
        body: UI.emptyState({
          title: "No ERP connection yet",
          text: "Until one is made, no item, bill of materials, stock, open order or production order comes from an ERP.",
          icon: "ti-plug-connected",
          compact: true,
        }),
      });
    }
    const kind = this.kindName(c.kind);
    return UI.card({
      title: `${this.esc(this.systemName(c.system) || "ERP")} ${UI.pill(kind, c.kind === "simulated" ? "info" : "done", { dot: false })}`,
      sub: this.esc(c.name && c.name !== c.system ? this.systemName(c.name) : "The company's ERP connection"),
      body: `
        <dl class="facts">
          <div><dt>System</dt><dd>${this.esc(this.systemName(c.system) || "—")}</dd></div>
          <div><dt>Kind</dt><dd>${this.esc(kind)}</dd></div>
          <div><dt>Schedule</dt><dd>${this.esc(c.schedule || "—")}</dd></div>
          <div><dt>Status</dt><dd>${this.statusPill(c.status)}</dd></div>
          <div><dt>Last sync</dt><dd>${this.lastSync(c.last_sync_at)}</dd></div>
        </dl>
        `,
      foot: this.mayManage()
        ? ""
        : UI.callout("info", "Read only", "An ERP administrator runs a sync and tests the connection."),
    });
  },

  /** The catalogue above the detail: one tile per named connector, with only this company's connector marked Working. */
  connectorCatalogueCard() {
    return UI.card({
      id: "erpConnectorCatalogue",
      title: "Connector catalogue",
      body: `<div class="control-provider-grid" id="erpConnectorGrid" role="group" aria-label="Connectors">
        ${this.connectorCatalogue().map((entry) => this.connectorTile(entry)).join("")}
      </div>`,
    });
  },

  /** Stored names and one line each; a placeholder is never called connected, whatever the company's row says. */
  connectorCatalogue() {
    const working = this.workingConnectorKey();
    return this.CONNECTORS.map((entry) => {
      if (entry.planned) return { ...entry, status: "Planned · not connected", tone: "draft" };
      return entry.key === working
        ? { ...entry, status: "Working", tone: "done" }
        : { ...entry, status: "Available", tone: "info" };
    });
  },

  /** A connection's kind names one catalogue card; a kind with no card marks none Working. */
  workingConnectorKey() {
    const kind = this.connection ? String(this.connection.kind || "") : "";
    if (kind === "simulated") return "sap";
    if (kind === "sftp") return "sftp";
    if (kind === "api") return "api";
    return null;
  },

  /** A tile is a button: opening a connector here does not change the company's connection. */
  connectorTile(entry) {
    const active = (this.connector || this.workingConnectorKey() || "sap") === entry.key;
    const selected = active ? "background:var(--color-primary-soft);box-shadow:inset 0 0 0 1px var(--color-primary);" : "";
    return `<button type="button" class="kpi" data-connector="${this.esc(entry.key)}"
        aria-pressed="${active ? "true" : "false"}"
        aria-label="${this.esc(entry.name)}: ${this.esc(entry.status)}"
        style="font:inherit;text-align:left;cursor:pointer;${selected}">
        <span class="kpi-label" style="display:block;">${this.esc(entry.name)}</span>
        <span class="kpi-value" style="display:block;font-size:var(--text-md);margin-top:var(--space-2);">${UI.pill(entry.status, entry.tone, { dot: false })}</span>
        <span class="kpi-sub" style="display:block;">${this.esc(entry.line)}</span>
      </button>`;
  },

  /** The card opened by a tile: the real connection for the working one, a read-only description for the others. */
  connectorDetailHtml() {
    const entries = this.connectorCatalogue();
    const key = this.connector || this.workingConnectorKey() || "sap";
    const entry = entries.find((c) => c.key === key) || entries[0];
    if (entry.planned) return UI.emptyState({ title: "Connector planned", compact: true });
    const showConnection = entry.status === "Working" || (this.connectionsFailed && !this.connector);
    return `<div class="u-stack">
      ${showConnection ? this.connectionCard() : ""}
      ${this.connectorReadCard(entry)}
    </div>`;
  },

  /** What a real connector reads and where its connection is changed; there is no Test or Sync button in this card. */
  connectorReadCard(entry) {
    const kind = this.KINDS.find((item) => item.key === entry.kind);
    return UI.card({
      title: this.esc(entry.name), actions: UI.statusChip(entry.status, entry.tone),
      body: UI.facts([
        ["Reads", this.esc(kind?.reads || "")],
        ["Entities", this.esc(this.ENTITIES.map(([, name]) => name).join(", "))],
        ["Document posting", this.esc(kind?.posts || "")],
        ["Connection owner", "Platform team"],
      ]),
    });
  },

  // ---------- Master data: what came from the ERP and what the platform keeps beside it ----------

  masterDataPanel() {
    return `<div class="u-stack">
      ${this.mayManage() ? this.masterImportCard() : ""}
      ${this.freshnessCard()}
      ${this.ownershipCard()}
      ${this.conversionsCard()}
      ${this.refsCard()}
      ${this.postingsCard()}
    </div>`;
  },

  masterImportCard() {
    const state = Nav.currentCompanyState();
    let body = "<p>Company state is unavailable.</p>";
    if (Nav.inOnboarding()) {
      body = '<p>During onboarding, import from <a href="#/company-setup">Company onboarding</a></p>';
    } else if (state === "live") {
      body = `<div data-erp-master-bulk></div>${UI.formSection("Upload one file", this.masterImportForm())}`;
    } else if (state === "suspended") {
      body = "<p>Master uploads are paused.</p>";
    }
    return UI.card({
      title: "Import master data",
      body,
    });
  },

  masterImportForm() {
    return `<form data-master-upload>
        <div class="form-grid" data-master-pickers>
          <label>Table <select name="kind" required disabled><option value="">Choose a table</option></select></label>
          <label>CSV or Excel file <input name="file" type="file" accept=".csv,.xlsx" required></label>
        </div>
        ${UI.formActions({
          primary: '<button type="submit" class="btn btn-primary" disabled>Check the file</button>',
          secondary: `<button type="button" class="btn" data-load-master hidden>Load file</button>
            <span data-master-done hidden>${UI.pill("Done", "done")}</span>
            <button type="button" class="btn" data-master-more hidden>Load more files</button>`,
        })}
        <div data-master-upload-error role="alert" class="field-error"></div>
        <div data-master-upload-result aria-live="polite" tabindex="-1"></div>
      </form>`;
  },

  wireMasterImport(root = document, { kind: defaultKind, onLoad } = {}) {
    const form = root.querySelector("[data-master-upload]");
    if (!form || form.dataset.bound) return;
    form.dataset.bound = "";
    const kind = form.elements.kind;
    const file = form.elements.file;
    const check = form.querySelector('button[type="submit"]');
    const load = form.querySelector("[data-load-master]");
    const loadDone = form.querySelector("[data-master-done]");
    const more = form.querySelector("[data-master-more]");
    const pickers = form.querySelector("[data-master-pickers]");
    const error = form.querySelector("[data-master-upload-error]");
    const result = form.querySelector("[data-master-upload-result]");
    let busy = false;
    const openResults = () => result.focus();

    API.getJSON("/api/masters/imports/kinds").then((kinds) => {
      if (!form.isConnected) return;
      for (const table of kinds) kind.add(new Option(table.title, table.kind));
      if (defaultKind) kind.value = defaultKind;
      kind.disabled = check.disabled = false;
    }).catch(() => { error.textContent = "The list of master tables could not load."; });

    const clear = () => {
      result.innerHTML = "";
      error.textContent = "";
      load.hidden = loadDone.hidden = more.hidden = true;
      pickers.hidden = check.hidden = false;
      check.disabled = kind.disabled;
    };
    form.addEventListener("change", (event) => {
      if (event.target === kind || event.target === file) clear();
    });
    const upload = async (dryRun, columns = null, feedback = error) => {
      if (busy || !form.reportValidity()) return;
      busy = true;
      feedback.textContent = "";
      const buttons = [check, load, ...result.querySelectorAll("button")];
      const { ok, data } = await this.sendMasterFile(kind.value, file.files[0], dryRun, columns, { inputs: [file, kind], buttons });
      busy = false;
      if (!form.isConnected) return;
      if (!ok) {
        feedback.textContent = UploadColumns.error(data) || "The file could not be uploaded.";
        return;
      }
      if (data.column_matching?.status === "confirmation_required") {
        load.hidden = true;
        check.disabled = true;
        result.innerHTML = UI.formSection("Confirm column matching", UploadColumns.confirmation(data.column_matching));
        UploadColumns.wire(result, data.column_matching, (chosen, problem) => upload(false, chosen, problem), () => {
          if (busy) return;
          clear();
          file.value = "";
          file.focus();
        });
        result.querySelector("[data-column-match]")?.focus();
        UI.toast("Confirm column matching", "info", openResults);
        return;
      }
      load.hidden = !dryRun || !data.loaded;
      check.disabled = false;
      loadDone.hidden = dryRun || !data.loaded;
      more.hidden = dryRun;
      pickers.hidden = check.hidden = !loadDone.hidden && !data.rejected.length;
      const changed = data.added + data.changed;
      const unchanged = MasterBulkUpload.unchanged({
        ...data, status: "processed", warnings: data.warnings.map((reason) => ({ reason })),
      });
      const title = unchanged ? "Already loaded — unchanged" : dryRun ? "File checked" : changed ? "File loaded" : "Review load results";
      result.innerHTML = UI.formSection(title,
        UploadColumns.result(data.column_matching, dryRun)
        + `<p>${this.esc(data.file_name || file.files[0]?.name)}</p>`
        + (data.reason ? `<p class="help">${this.esc(data.reason)}</p>` : "")
        + `<p>${plural(data.loaded, "row")} ${dryRun ? "checked" : "accepted"} · ${plural(data.rejected.length, "row")} left out</p>`
        + `<p>${MasterBulkUpload.rowCounts(data, dryRun)}</p>`
        + (data.mapping_version ? `<p class="help">Column mapping version ${this.esc(data.mapping_version)}</p>` : "")
        + DemandView.rowReasons("Rows left out", data.rejected)
        + (data.warnings.length ? `<ul class="u-list">${data.warnings.map((w) => `<li>${this.esc(w)}</li>`).join("")}</ul>` : ""));
      if (dryRun) {
        UI.toast(title, "info", openResults);
      } else {
        if (changed) MasterBulkUpload.loadedToast(1, changed, openResults);
        else UI.toast(title, "info", openResults);
        result.focus({ preventScroll: true });
        onLoad?.(data);
      }
    };
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      void upload(true);
    });
    load.addEventListener("click", () => upload(false));
    more.addEventListener("click", () => {
      if (busy) return;
      clear();
      file.value = "";
      file.focus();
    });
  },

  async sendMasterFile(kind, file, dryRun, columns, controls) {
    if (!["location", "department", "bom"].includes(kind)) {
      const path = `/api/masters/imports/${encodeURIComponent(kind)}${dryRun ? "?dry_run=true" : ""}`;
      return UploadColumns.send(path, file, { ...controls, columns });
    }
    const body = new FormData();
    body.append("files", file);
    body.append("selections", JSON.stringify({ 0: { kind, columns } }));
    const result = await API.upload(`/api/masters/imports/bulk?dry_run=${dryRun}`, body, { ...controls, success: false });
    if (!result.ok) return result;
    const [entry] = result.data.files;
    if (!entry.column_matching) return { ok: false, data: { detail: entry.reason } };
    return { ok: true, data: {
      ...entry,
      warnings: entry.warnings.map(({ reason }) => reason),
    } };
  },

  /** The one table each of these cards uses: header cells and body rows, or its empty state in words. */
  table(headers, rows, empty) {
    if (!rows.length) return empty;
    return `<div class="table-wrap"><table class="data-table">
        <thead><tr>${headers.map((h) => `<th>${h}</th>`).join("")}</tr></thead>
        <tbody>${rows.join("")}</tbody>
      </table></div>`;
  },

  freshnessCard() {
    const manage = this.mayManage();
    const headers = ["Entity", "Last came", "Hours old", "Hours allowed", "State"];
    if (manage) headers.push("Change");
    const rows = this.freshness.map((r, index) => {
      const cells = [
        `<td>${UI.recordButton(this.entityLabel(r.entity))}</td>`,
        `<td class="nowrap">${r.last_synced_at
          ? `${this.esc(this.exact(r.last_synced_at))}<div class="help">${this.esc(this.relative(r.last_synced_at))}</div>`
          : `<span class="cell-muted">never</span>`}</td>`,
        `<td class="num">${this.hours(r.hours_old)}</td>`,
        `<td class="num">${this.hours(r.threshold_hours)}</td>`,
        `<td>${!r.tracked ? UI.pill("Not yet", "draft") : r.stale ? UI.pill("Stale", "blocked") : UI.pill("Current", "done")}</td>`,
      ];
      if (manage) {
        const label = this.entityLabel(r.entity);
        cells.push(`<td>
          <div style="display:flex;align-items:center;gap:var(--space-2);flex-wrap:wrap;">
            <input type="number" min="1" step="1" id="frHours-${this.esc(r.entity)}" value="${this.esc(r.threshold_hours)}" aria-label="Hours allowed for ${this.esc(label)}" style="width:6rem;">
            <button type="button" class="btn btn-sm" id="frSave-${this.esc(r.entity)}" hidden>Save</button>
          </div>
          <div class="help" id="frNote-${this.esc(r.entity)}" role="status" style="margin-top:var(--space-1);"></div>
        </td>`);
      }
      return `<tr data-erp-record="freshness" data-index="${index}">${cells.join("")}</tr>`;
    });
    return UI.card({
      id: "erpFreshnessCard",
      title: "Freshness per entity",
      body: this.freshnessFailed
        ? UI.errorState({ title: "Freshness could not load", text: "Reload the page to try again.", compact: true })
        : this.table(headers, rows,
          UI.emptyState({ title: "No entity is timed", text: "The server named no entity to time.", icon: "ti-clock", compact: true })),
    });
  },

  ownershipCard() {
    const manage = this.mayManage();
    const columns = [{ key: "entity", label: "Entity" }, { key: "field", label: "Field" },
      { key: "owner", label: "Owner" }, ...(manage ? [{ key: "actions", label: "Action", sort: false, width: 185 }] : [])];
    const rows = this.ownership.map((row) => {
      const key = `${this.esc(row.entity)}-${this.esc(row.field)}`;
      const label = `${this.entityLabel(row.entity)} · ${this.word(row.field)}`;
      return {
        key,
        cells: {
          entity: this.esc(this.entityLabel(row.entity)), field: UI.tableText(this.word(row.field)),
          owner: this.ownerPill(row.owner),
          actions: manage ? `<select id="ownOwner-${key}" aria-label="Owner for ${this.esc(label)}">
              <option value="erp"${row.owner === "erp" ? " selected" : ""}>ERP</option>
              <option value="platform"${row.owner === "platform" ? " selected" : ""}>Platform</option>
            </select><button type="button" class="btn btn-sm" id="ownSave-${key}" hidden>Save</button>
            <div class="field-error" id="ownNote-${key}" role="status"></div>` : "",
        },
      };
    });
    return UI.card({
      id: "erpOwnershipCard", title: "Field ownership",
      body: this.ownershipFailed ? UI.errorState({ title: "Field ownership could not load", compact: true })
        : UI.dataTable({ label: "Field ownership", columns, rows, empty: "No field owners configured" }),
    });
  },

  conversionsCard() {
    const rows = this.conversions.map((r, index) => `<tr data-erp-record="conversions" data-index="${index}">
      <td>${UI.recordButton(r.item_name || "Item", r.item_code)}</td>
      <td>${this.esc(r.from_uom)}</td>
      <td>${this.esc(r.to_uom)}</td>
      <td class="num">${this.esc(r.factor)}</td>
      <td>${r.note ? this.esc(r.note) : `<span class="cell-muted">—</span>`}</td>
    </tr>`);
    const list = this.conversionsFailed
      ? UI.errorState({ title: "The unit conversions could not load", text: "Reload the page to try again.", compact: true })
      : this.table(["Item", "The ERP sends", "We keep", "Factor", "Note"], rows,
        UI.emptyState({
          title: "No unit conversion on record",
          icon: "ti-ruler-measure",
          compact: true,
        }));
    const form = this.mayManage() ? `<form id="uomForm" style="margin-top:var(--space-4);" novalidate>
        <h3 class="section-title">Add a Conversion</h3>
        <div class="form-grid">
          <label>Item code<input id="uomItem" required autocomplete="off" placeholder="The item's code"></label>
          <label>The ERP sends<input id="uomFrom" required autocomplete="off" placeholder="e.g. BOX"></label>
          <label>We keep<input id="uomTo" required autocomplete="off" placeholder="e.g. NOS"></label>
          <label>Conversion factor<input id="uomFactor" type="number" min="0.000001" step="any" required placeholder="e.g. 20"></label>
          <label>Note<input id="uomNote" autocomplete="off" placeholder="Conversion reason"></label>
        </div>
        ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="uomAdd">Add conversion</button>' })}
        <div class="help" id="uomWriteNote" role="status"></div>
      </form>` : "";
    return UI.card({
      id: "erpConversionsCard",
      title: "Unit conversions",
      body: `${list}${form}`,
    });
  },

  refsCard() {
    const rows = this.refs.map((r, index) => `<tr data-erp-record="refs" data-index="${index}">
      <td>${UI.recordButton(r.label || this.entityLabel(r.entity))}</td>
      <td>${UI.documentNumber(r.internal_id)}</td>
      <td><span class="mono">${this.esc(r.external_key)}</span></td>
      <td>${r.label ? this.esc(r.label) : `<span class="cell-muted">—</span>`}</td>
      <td>${this.esc(this.systemName(r.system))}</td>
      <td class="nowrap">${r.last_seen_at ? this.esc(this.exact(r.last_seen_at)) : `<span class="cell-muted">—</span>`}</td>
    </tr>`);
    return UI.card({
      title: "External Keys",
      body: this.refsFailed
        ? UI.errorState({ title: "The external keys could not load", text: "Reload the page to try again.", compact: true })
        : this.table(["Entity", "Our row", "The ERP's key", "Its name", "System", "Last seen"], rows,
          UI.emptyState({
            title: "No external key on record",
            text: "A key is kept the first time a row arrives under it, and a key that turns up on a second row is refused with both named.",
            icon: "ti-key",
            compact: true,
          })),
    });
  },

  postingsCard() {
    const rows = this.postings.map((r, index) => `<tr data-erp-record="postings" data-index="${index}">
      <td>${UI.recordButton(r.document_no)}</td>
      <td class="num">v${this.esc(r.version)}</td>
      <td>${this.postingPill(r.status)}</td>
      <td class="num">${this.esc(r.attempts)}</td>
      <td>${r.erp_document_no ? `<span class="doc-no">${this.esc(r.erp_document_no)}</span>` : `<span class="cell-muted">—</span>`}</td>
      <td>${r.last_error ? this.esc(r.last_error) : `<span class="cell-muted">—</span>`}</td>
    </tr>`);
    return UI.card({
      title: "Outbound Postings",
      body: this.postingsFailed
        ? UI.errorState({ title: "The postings could not load", text: "Reload the page to try again.", compact: true })
        : this.table(["Order", "Version", "State", "Attempts", "The ERP's number", "Last error"], rows,
          UI.emptyState({
            title: "Nothing has been posted to the ERP",
            icon: "ti-cloud-up",
            compact: true,
          })),
    });
  },

  statusPill(status) {
    const key = String(status || "").toLowerCase();
    const tone = ["connected", "ok", "active", "live"].includes(key)
      ? "done"
      : ["error", "failed", "down", "disconnected"].includes(key)
        ? "blocked"
        : "waiting";
    return UI.pill(this.word(key || "unknown"), tone);
  },

  lastSync(iso) {
    if (!iso) return `<span class="cell-muted">never</span>`;
    return `${this.esc(this.relative(iso))}<div class="help">${this.esc(this.exact(iso))}</div>`;
  },

  testResultHtml() {
    if (!this.testResult) return "";
    const ok = this.testResult.ok === true;
    const message = this.testResult.message || (ok ? "The ERP answered." : "The ERP did not answer.");
    const when = this.testResult.checked_at ? ` Tested ${this.exact(this.testResult.checked_at)}.` : "";
    return `<div style="margin-top:var(--space-3);">${UI.callout(
      ok ? "success" : "danger",
      ok ? "Connection test passed" : "Connection test failed",
      `${this.esc(message)}${this.esc(when)}`,
    )}</div>`;
  },

  // ---------- the sync log ----------

  syncLogCard() {
    if (this.runsFailed) {
      return UI.card({
        title: "Sync Log",
        body: UI.errorState({ title: "The sync log could not load", text: "Reload the page to try again." }),
      });
    }
    if (!this.runs.length) {
      return UI.card({
        title: "Sync Log",
        body: UI.emptyState({
          title: "No sync has run yet",
          text: this.mayManage()
            ? "Sync now pulls the item master, bills of material, stock on hand, open orders and the production plan."
            : "A sync pulls the item master, bills of material, stock on hand, open orders and the production plan.",
          next: this.mayManage() ? "use Sync now in the action bar." : "an ERP administrator starts one.",
          icon: "ti-history",
          compact: true,
        }),
      });
    }
    return UI.card({
      title: "Sync log",
      body: `<div data-erp-sync-log>${UI.dataTable({
        label: "Sync log", open: true, minWidth: 625,
        columns: [{ key: "run", label: "Run" }, { key: "date", label: "Started" },
          { key: "trigger", label: "Trigger" }, { key: "status", label: "Status" }, { key: "outcome", label: "Outcome" }],
        rows: this.runs.map((run) => ({
          key: run.id, values: { date: run.started_at },
          cells: { run: UI.recordButton(`Run ${run.id}`), date: UI.dateTime(run.started_at),
            trigger: this.esc(this.word(run.trigger)), status: this.runPill(run.status),
            outcome: UI.tableText(this.runSentence(run)) },
        })),
      })}</div>`,
    });
  },

  runPill(status) {
    const key = String(status || "").toLowerCase();
    if (key === "partial") return UI.pill("Partially synced", "waiting");
    const tone = key === "done" ? "done" : key === "failed" ? "blocked" : key === "running" ? "waiting" : "draft";
    return UI.pill(this.word(key || "unknown"), tone);
  },

  /** What a run did in one line: the server's note, with the count of rows left out said in the right number. */
  runSentence(run) {
    const rejected = Object.values(run.counts || {}).reduce((n, counts) => n + Number((counts && counts.rejected) || 0), 0);
    const failed = String(run.status || "").toLowerCase() === "failed";
    if (!failed && rejected) return `${plural(rejected, "row")} left out`;
    return run.note || (failed ? "The run did not finish" : "Every row was taken in");
  },

  // ---------- the demo event ----------

  planChangeCard() {
    if (!this.mayManage()) return "";
    return UI.card({
      title: "A Change Made in the ERP",
      body: `
        <p class="help" style="margin:0 0 var(--space-3);">
          This is the inbound direction only: the ERP changes its plan and the platform reads it again. No document is posted back to the ERP.
        </p>
        <button type="button" class="btn" id="erpPlanChange"><i class="ti ti-arrows-diff" aria-hidden="true"></i>Change the plan in the ERP</button>
        ${this.eventResult}`,
    });
  },

  // ---------- one run ----------

  drawRun() {
    const box = document.getElementById("erpBody");
    if (!box) return;
    if (!this.run) {
      const status = document.getElementById("erpHeaderStatus");
      if (status) status.innerHTML = UI.pill("Not found", "blocked");
      box.innerHTML = UI.errorState({
        title: "That sync run was not found",
        text: "It may have been opened from an old link. The sync log lists every run.",
        action: `<a class="btn btn-primary btn-sm" href="#/erp">Back to the sync log</a>`,
      });
      return;
    }
    const run = this.run;
    const status = document.getElementById("erpHeaderStatus");
    if (status) status.innerHTML = this.runPill(run.status);
    const options = this.runOptions(run);
    box.innerHTML = `<div class="doc-layout">
      <div class="doc-main">${UI.card({ title: "Synced records", body: options.items })}</div>
      <div class="doc-side">${UI.card({ title: "History",
        body: options.activity.length ? UI.historyTable(options.activity) : UI.recordEmpty("No activity recorded.") })}
        <details class="card card-body"><summary>Counts by entity</summary>${this.runCounts(run)}</details>
      </div>
    </div><div id="erpRunNote" role="status"></div>`;
    const actions = document.getElementById("erpActions");
    actions.innerHTML = options.footer;
    actions.querySelector("#erpRetry")?.addEventListener("click", () => this.retry(run.id));
  },

  runOptions(run) {
    const records = run.records || [];
    const rejected = records.filter((record) => String(record.outcome).toLowerCase() === "rejected");
    const accepted = records.filter((record) => String(record.outcome).toLowerCase() !== "rejected");
    return {
      id: "erp-run-preview", title: `Sync run ${run.id}`, status: this.runPill(run.status),
      href: `#/erp/${encodeURIComponent(run.id)}`, owner: "ERP administrator",
      nextStep: rejected.length ? "Review records left out" : "Review sync results",
      facets: [["Started", UI.dateTime(run.started_at)], ["Finished", UI.dateTime(run.finished_at)],
        ["Trigger", this.esc(this.word(run.trigger))], ["Outcome", this.esc(this.runSentence(run))]],
      activity: [{ title: "Sync started", date: run.started_at }, ...(run.finished_at ? [{ title: "Sync finished", date: run.finished_at }] : [])],
      items: records.length ? `<div class="table-wrap"><table class="data-table">
        <thead><tr><th>Entity</th><th>Record</th><th>Outcome</th><th>Reason</th></tr></thead>
        <tbody>${[...rejected, ...accepted].map((record) => this.recordRow(record)).join("")}</tbody>
      </table></div>` : UI.recordEmpty("No rows in this sync."),
      footer: rejected.length && this.mayManage() ? '<button type="button" class="btn btn-primary" id="erpRetry">Retry rejected rows</button>' : "",
    };
  },

  runCounts(run) {
    return this.table(["Entity", "Loaded", "Updated", "Rejected"], this.entityColumns().map(([key, label]) => {
      const count = run.counts?.[key] || {};
      return `<tr><td>${this.esc(label)}</td><td class="num">${this.esc(count.loaded ?? "—")}</td>
        <td class="num">${this.esc(count.updated ?? "—")}</td><td class="num">${this.esc(count.rejected ?? "—")}</td></tr>`;
    }), UI.recordEmpty("No counts recorded."));
  },

  recordRow(record) {
    const key = record.key === null || record.key === undefined || record.key === "" ? null : String(record.key);
    return `<tr>
      <td>${this.esc(this.entityLabel(record.entity))}</td>
      <td>${key ? UI.documentText(key) : '<span class="cell-muted">—</span>'}</td>
      <td>${this.outcomePill(record.outcome)}</td>
      <td>${record.reason ? this.esc(record.reason) : `<span class="cell-muted">—</span>`}</td>
    </tr>`;
  },

  outcomePill(outcome) {
    const key = String(outcome || "").toLowerCase();
    const tone = key === "loaded" ? "done" : key === "updated" ? "info" : key === "rejected" ? "blocked" : "draft";
    return UI.pill(this.word(key || "unknown"), tone);
  },

  // ---------- actions ----------

  async testConnection() {
    if (!this.connection || this.busy) return;
    const btn = document.getElementById("erpTest");
    this.testResult = null;
    if (btn) {
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
    }
    const res = await API.postJSON(`/api/erp/connections/${encodeURIComponent(this.connection.id)}/test`, {}).catch(() => ({
      ok: false,
      data: { detail: "The screen could not reach the server just now." },
    }));
    const data = res.data || {};
    this.testResult = res.ok
      ? { ok: data.ok === true, message: data.message, checked_at: data.checked_at }
      : { ok: false, message: data.detail || "The connection test could not be run." };
    if (btn) {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
    }
    // redraw so the answer sits above the tabs; the button comes back in its resting state
    this.drawList();
    UI.actionToast({ outcome: this.testResult.ok ? "ERP connection verified" : "ERP connection test failed",
      next: { message: this.testResult.message }, href: "#/integrations/erp?tab=integrations", kind: this.testResult.ok ? "success" : "warning" });
  },

  async syncNow() {
    if (!this.connection || this.busy) return;
    this.busy = true;
    this.testResult = null;
    this.syncNote = "";
    const btn = document.getElementById("erpSync");
    if (btn) {
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
      btn.innerHTML = `<i class="ti ti-loader" aria-hidden="true"></i>Syncing…`;
    }
    const res = await API.postJSON("/api/erp/sync", { connection_id: this.connection.id }).catch(() => ({
      ok: false,
      data: { detail: "The screen could not reach the server just now." },
    }));
    this.busy = false;
    this.syncNote = this.actionNote(res.ok, res.data || {}, "Sync finished", "The sync did not run");
    if (res.ok) {
      const failed = String((res.data || {}).status || "").toLowerCase() === "failed";
      const href = res.data?.run_id == null ? "#/integrations/erp" : `#/erp/${encodeURIComponent(res.data.run_id)}`;
      UI.actionToast({ outcome: failed ? "ERP sync needs attention" : "ERP sync finished",
        next: { message: this.countsSentence(res.data?.counts) || "Review the sync results" }, href, kind: failed ? "warning" : "success" });
    }
    await this.loadAll();
  },

  async retry(id, surface = document) {
    if (this.retrying) return;
    this.retrying = true;
    const btn = surface.querySelector("#erpRetry");
    if (btn) {
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
    }
    const res = await API.postJSON(`/api/erp/runs/${encodeURIComponent(id)}/retry`, {}).catch(() => ({
      ok: false,
      data: { detail: "The screen could not reach the server just now." },
    }));
    this.retrying = false;
    if (btn) {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
    }
    if (!res.ok) {
      this.testResult = null;
      this.runCardNote = UI.callout("danger", "The retry did not run", this.esc((res.data || {}).detail || "The ERP connection refused it."));
      const note = surface.querySelector("#erpRunNote");
      if (note) note.innerHTML = this.runCardNote;
      return;
    }
    const made = (res.data || {}).run_id;
    if (made === undefined || made === null) {
      UI.toast("The retry ran, but the new run's number was not sent.", "warning");
      Router.go("erp");
      return;
    }
    const href = `#/erp/${encodeURIComponent(made)}`;
    UI.actionToast({ outcome: "ERP retry finished", next: { message: `Review sync run ${made}` }, href });
    if (surface.tagName === "DIALOG") {
      surface.querySelector("[data-close-panel]").click();
      await this.loadAll();
    } else Router.go(`erp/${encodeURIComponent(made)}`);
  },

  /** One sentence above the tabs for a sync: what it loaded, or the server's reason it did not. */
  actionNote(ok, data, doneTitle, failTitle) {
    if (!ok) {
      const reason = data.detail || "The ERP connection refused it.";
      return `<div style="margin-top:var(--space-3);">${UI.callout("danger", failTitle, this.esc(reason))}</div>`;
    }
    const failed = String(data.status || "").toLowerCase() === "failed";
    const lead = data.run_id !== undefined && data.run_id !== null ? `Run ${this.esc(data.run_id)}: ` : "";
    const counts = this.countsSentence(data.counts);
    const body = `${lead}${counts || "the ERP sent nothing"}.`;
    const hint = failed || body.includes("left out") ? " The rows it refused are in the sync log on Onboarding." : "";
    const link = data.run_id !== undefined && data.run_id !== null
      ? ` <a href="#/erp/${encodeURIComponent(data.run_id)}">Open the run</a>`
      : "";
    return `<div style="margin-top:var(--space-3);">${UI.callout(failed ? "danger" : "success", doneTitle, `${this.esc(body)}${this.esc(hint)}${link}`)}</div>`;
  },

  async planChange() {
    const btn = document.getElementById("erpPlanChange");
    this.eventResult = `<div class="help" style="margin-top:var(--space-2);" role="status">Asking the ERP to change its plan…</div>`;
    this.drawList();
    const again = document.getElementById("erpPlanChange");
    if (again) {
      again.disabled = true;
      again.setAttribute("aria-busy", "true");
    }
    const res = await API.postJSON("/api/erp/events/plan-change", { qty_delta: 20 }).catch(() => ({
      ok: false,
      data: { detail: "The screen could not reach the server just now." },
    }));
    const data = res.data || {};
    if (!res.ok) {
      this.eventResult = `<div style="margin-top:var(--space-3);">${UI.callout("danger", "The ERP event was not applied", this.esc(data.detail || "The ERP refused the change."))}</div>`;
    } else {
      const message = data.message || "The ERP changed the plan.";
      const href = Auth.can("mrp.view", "mrp.run") ? "#/mrp" : "#/integrations/erp";
      const link = href === "#/mrp" ? ' <a href="#/mrp">Open MRP</a>' : "";
      this.eventResult = `<div class="u-mt-3">${UI.callout("success", "Plan changed", this.esc(message) + link)}</div>`;
      UI.actionToast({ outcome: "ERP plan updated", next: { message }, href });
    }
    if (btn) {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
    }
    this.drawList();
  },

  // ---------- master data writes: each posts, answers beside the control, then re-reads its card ----------

  /** Only the ERP administrator's controls are wired, so a read-only page has no write path at all. */
  bindErpTables(root) {
    root.querySelectorAll("[data-erp-record]:not([data-bound])").forEach((row) => {
      row.dataset.bound = "";
      const open = (event) => {
        if (event.target.closest("input, select, label, a") || event.target.closest("button:not([data-row-open])")) return;
        this.masterPreview(root, row.dataset.erpRecord, this[row.dataset.erpRecord][Number(row.dataset.index)], row.querySelector("[data-row-open]"));
      };
      row.addEventListener("click", open);
    });
    const matrix = root.querySelector("#erpOwnershipCard .suite-table-scroll");
    if (matrix && !matrix.dataset.bound) {
      matrix.dataset.bound = "true";
      UI.bindTable(matrix);
    }
    const log = root.querySelector("[data-erp-sync-log]");
    if (!log || log.dataset.bound) return;
    log.dataset.bound = "true";
    UI.bindTable(log, { onOpen: (key, opener) => this.previewRun(root, key, opener) });
  },

  masterPreview(root, kind, row, opener) {
    if (!row) return;
    const facts = (items) => UI.facts(items.map(([label, value]) => [label, this.esc(value)]));
    const data = {
      freshness: () => ({
        title: this.entityLabel(row.entity), owner: "ERP administrator",
        status: row.stale ? UI.pill("Stale", "blocked") : row.tracked ? UI.pill("Current", "done") : UI.pill("Awaiting sync", "waiting"),
        nextStep: row.stale ? "Check the ERP connection" : "",
        items: facts([["Hours old", this.hours(row.hours_old)], ["Hours allowed", this.hours(row.threshold_hours)]]),
        activity: row.last_synced_at ? [{ title: "Last synced", date: row.last_synced_at }] : [],
        edit: `frHours-${row.entity}`,
      }),
      conversions: () => ({
        title: row.item_name || "Unit conversion",
        items: facts([["ERP unit", row.from_uom], ["Platform unit", row.to_uom], ["Factor", row.factor], ["Reason", row.note]]),
        activity: [],
      }),
      refs: () => ({
        title: row.label || this.entityLabel(row.entity), number: row.internal_id,
        items: facts([["ERP reference", row.external_key], ["System", this.systemName(row.system)]]),
        activity: row.last_seen_at ? [{ title: "Last seen", date: row.last_seen_at }] : [],
      }),
      postings: () => ({
        title: "ERP posting", number: row.document_no, status: this.postingPill(row.status),
        href: TrailPageView.recordLink(row.document_no),
        items: facts([["Version", row.version], ["Attempts", row.attempts], ["ERP document", row.erp_document_no]]),
        insight: row.last_error ? UI.insight({ summary: row.last_error }) : "",
        activity: row.posted_at ? [{ title: "Posted to the ERP", date: row.posted_at }] : [],
      }),
    }[kind]();
    const control = data.edit && this.mayManage() ? document.getElementById(data.edit) : null;
    const panel = UI.openPreview(root, { id: "erp-master-preview", ...data,
      footer: control ? '<button type="button" class="btn" data-edit-erp-setting>Edit threshold</button>' : "",
    }, { opener });
    panel.querySelector("[data-edit-erp-setting]")?.addEventListener("click", () => {
      panel.querySelector("[data-close-panel]").click();
      control.focus();
    });
  },

  async previewRun(root, key, opener) {
    const panel = UI.openPreview(root, {
      id: "erp-run-preview", title: `Sync run ${key}`, body: UI.skeletonRows(4, "Loading sync results"),
    }, { opener });
    try {
      const run = await API.getJSON(`/api/erp/runs/${encodeURIComponent(key)}`);
      if (!panel.open) return;
      const options = this.runOptions(run);
      UI.refreshPanel(panel, { ...options, body: '<div id="erpRunNote" role="status"></div>' });
      panel.querySelector("#erpRetry")?.addEventListener("click", () => this.retry(run.id, panel));
      UI.enhanceTables(panel);
    } catch {
      if (panel.open) panel.querySelector(".suite-side-body").innerHTML = UI.errorState({ title: "Sync results could not load", compact: true });
    }
  },

  wireMasterData() {
    if (!this.mayManage()) return;
    MasterBulkUpload.render(document.querySelector("[data-erp-master-bulk]"));
    this.wireMasterImport();
    // A row's Save shows only once its control differs from what is stored, so there is no column of idle buttons.
    const whenEdited = (control, btn, changed) => {
      if (!control || !btn) return;
      const show = () => { btn.hidden = !changed(control); };
      control.addEventListener("input", show);
      control.addEventListener("change", show);
    };
    this.freshness.forEach((r) => {
      const btn = document.getElementById(`frSave-${r.entity}`);
      if (btn) btn.onclick = () => this.saveFreshness(r.entity);
      whenEdited(document.getElementById(`frHours-${r.entity}`), btn, (input) => input.value !== input.defaultValue);
    });
    this.ownership.forEach((r) => {
      const btn = document.getElementById(`ownSave-${r.entity}-${r.field}`);
      if (btn) btn.onclick = () => this.saveOwnership(r.entity, r.field);
      whenEdited(document.getElementById(`ownOwner-${r.entity}-${r.field}`), btn, (select) => !select.options[select.selectedIndex].defaultSelected);
    });
    const form = document.getElementById("uomForm");
    if (form) {
      form.onsubmit = (event) => { event.preventDefault(); this.addConversion(); };
      const item = form.querySelector("#uomItem");
      if (!Object.hasOwn(item.dataset, "erpPicker")) {
        item.dataset.erpPicker = "";
        void FinanceDisplay.itemPicker(item);
      }
    }
  },

  /** A line under the control: the server's answer when it saved, its reason when it did not. */
  writeNote(id, ok, text) {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = text;
    el.classList.toggle("field-error", !ok);
    el.setAttribute("role", ok ? "status" : "alert");
  },

  /** Replace one card, not the tab or the other cards, so values typed elsewhere stay put. */
  replaceCard(id, html) {
    const card = document.getElementById(id);
    if (!card) { this.drawList(); return; }
    card.outerHTML = html;
    this.wireMasterData();
    this.bindErpTables(document.getElementById("erpBody"));
  },

  /** Re-read one card after a write; false means the refresh failed, not that the write did. */
  async reread(kind) {
    const path = kind === "freshness" ? "/api/erp/freshness" : kind === "ownership" ? "/api/erp/ownership" : "/api/erp/uom";
    try {
      const rows = await API.getJSON(path);
      if (!Array.isArray(rows)) return false;
      if (kind === "freshness") { this.freshness = rows; this.freshnessFailed = false; }
      else if (kind === "ownership") { this.ownership = rows; this.ownershipFailed = false; }
      else { this.conversions = rows; this.conversionsFailed = false; }
      return true;
    } catch {
      return false;
    }
  },

  async saveFreshness(entity) {
    if (!this.mayManage()) return;
    const input = document.getElementById(`frHours-${entity}`);
    const btn = document.getElementById(`frSave-${entity}`);
    const noteId = `frNote-${entity}`;
    if (!input || !btn || btn.disabled) return;
    const raw = input.value.trim();
    const hours = Number(raw);
    if (!raw || !Number.isInteger(hours) || hours < 1) {
      this.writeNote(noteId, false, "Write a positive whole number of hours.");
      input.setAttribute("aria-invalid", "true");
      input.focus();
      return;
    }
    input.removeAttribute("aria-invalid");
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
    let res;
    try {
      // the API names the body field `hours`; the listing names the same figure `threshold_hours`
      res = await API.putJSON(`/api/erp/freshness/${encodeURIComponent(entity)}`, { hours });
    } catch {
      res = { ok: false, data: { detail: "The server could not be reached. Nothing was changed." } };
    }
    if (!res.ok) {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
      this.writeNote(noteId, false, (res.data || {}).detail || "The threshold was not saved.");
      return;
    }
    const answered = Array.isArray(res.data) && res.data.length > 0;
    if (answered) this.freshness = res.data;
    const refreshed = answered ? true : await this.reread("freshness");
    this.replaceCard("erpFreshnessCard", this.freshnessCard());
    UI.actionToast({ outcome: "Freshness threshold saved", next: { message: this.entityLabel(entity) }, href: "#/integrations/erp?tab=master-data" });
    this.writeNote(noteId, true, `Saved ${hours} hours for ${this.entityLabel(entity).toLowerCase()}.${refreshed ? "" : " The card could not be refreshed now."}`);
  },

  async saveOwnership(entity, field) {
    if (!this.mayManage()) return;
    const select = document.getElementById(`ownOwner-${entity}-${field}`);
    const btn = document.getElementById(`ownSave-${entity}-${field}`);
    const noteId = `ownNote-${entity}-${field}`;
    if (!select || !btn || btn.disabled) return;
    const owner = select.value;
    if (owner !== "erp" && owner !== "platform") {
      this.writeNote(noteId, false, "Choose the ERP or the platform.");
      return;
    }
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
    let res;
    try {
      res = await API.putJSON(`/api/erp/ownership/${encodeURIComponent(entity)}/${encodeURIComponent(field)}`, { owner });
    } catch {
      res = { ok: false, data: { detail: "The server could not be reached. Nothing was changed." } };
    }
    if (!res.ok) {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
      this.writeNote(noteId, false, (res.data || {}).detail || "The field's owner was not changed.");
      return;
    }
    const refreshed = await this.reread("ownership");
    this.replaceCard("erpOwnershipCard", this.ownershipCard());
    const keptBy = owner === "erp" ? "the ERP" : "the platform";
    UI.actionToast({ outcome: "Field ownership changed", next: { message: `Managed by ${keptBy}` }, href: "#/integrations/erp?tab=master-data" });
    this.writeNote(noteId, true, `${this.word(entity)} ${field} is now kept by ${keptBy}.${refreshed ? "" : " The card could not be refreshed now."}`);
  },

  async addConversion() {
    if (!this.mayManage()) return;
    const btn = document.getElementById("uomAdd");
    if (!btn || btn.disabled) return;
    const value = (id) => {
      const el = document.getElementById(id);
      return el ? el.value.trim() : "";
    };
    const item = document.getElementById("uomItem").dataset.itemCode || value("uomItem");
    const from = value("uomFrom");
    const to = value("uomTo");
    const factor = value("uomFactor");
    const note = value("uomNote");
    const number = Number(factor);
    if (!item || !from || !to || !factor || !Number.isFinite(number) || number <= 0) {
      this.writeNote("uomWriteNote", false, "Name the item, both units and a positive factor.");
      return;
    }
    if (from.toLowerCase() === to.toLowerCase()) {
      this.writeNote("uomWriteNote", false, "A conversion needs two different units.");
      return;
    }
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
    let res;
    try {
      res = await API.postJSON("/api/erp/uom", { item_code: item, from_uom: from, to_uom: to, factor, note });
    } catch {
      res = { ok: false, data: { detail: "The server could not be reached. Nothing was changed." } };
    }
    if (!res.ok) {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
      this.writeNote("uomWriteNote", false, (res.data || {}).detail || "The conversion was not saved.");
      return;
    }
    const refreshed = await this.reread("uom");
    this.replaceCard("erpConversionsCard", this.conversionsCard());
    UI.actionToast({ outcome: "Unit conversion saved", next: { message: "Available for ERP imports" }, href: "#/integrations/erp?tab=master-data" });
    this.writeNote("uomWriteNote", true, `Saved: 1 ${from} is ${factor} ${to} for ${item}.${refreshed ? "" : " The card could not be refreshed now."}`);
  },

  // ---------- wiring ----------

  wireList() {
    const box = document.getElementById("erpBody");
    box.querySelectorAll("[data-erp-step]").forEach((button) => button.addEventListener("click", () => {
      if (button.getAttribute("aria-pressed") === "true") return;
      const { policy, revision, versions = [] } = this.stepPolicy;
      const { erpStep, erpMode } = button.dataset;
      const editor = ConfigurationAutomationView.policyEditor({ ...policy, [erpStep]: erpMode }, versions[0]?.revision ?? revision);
      ConfigurationAutomationView.openEditor(box, button, editor, () => this.loadAll());
    }));
    // a step in the strip opens its own tab (Connect, Sync, Monitor): the strip and the tabs say the same thing
    box.querySelectorAll("[data-erp-stages] .stage").forEach((stage, index) => {
      const key = ["connect", "sync", "monitor"][index];
      stage.setAttribute("role", "button");
      stage.tabIndex = 0;
      stage.style.cursor = "pointer";
      const open = () => UI.showTab("erpWizard", key);
      stage.addEventListener("click", open);
      stage.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    });
    // the tab the person is on survives a sync or a test: the page redraws, and they stay where they were
    const tabs = document.getElementById("erpTabs");
    if (tabs) tabs.addEventListener("click", (e) => {
      const btn = e.target.closest ? e.target.closest("button[data-tab]") : null;
      if (btn && btn.dataset.tabs === "erpTabs") this.tab = btn.dataset.tab;
    });
    const toMaster = document.getElementById("erpToMaster");
    if (toMaster) toMaster.addEventListener("click", () => {
      if (this.workSection) Router.go("integrations/erp", { tab: "master-data" });
      else {
        this.tab = "master-data";
        UI.showTab("erpTabs", this.tab);
      }
    });
    const test = document.getElementById("erpTest");
    if (test) test.addEventListener("click", () => this.testConnection());
    const sync = document.getElementById("erpSync");
    if (sync) sync.addEventListener("click", () => this.syncNow());
    const event = document.getElementById("erpPlanChange");
    if (event) event.addEventListener("click", () => this.planChange());
    this.wireConnectorGrid();
  },

  /** One listener on the grid: choosing a tile opens its detail, and never writes a connection. */
  wireConnectorGrid() {
    const grid = document.getElementById("erpConnectorGrid");
    if (!grid) return;
    grid.addEventListener("click", (e) => {
      const btn = e.target.closest ? e.target.closest("button[data-connector]") : null;
      if (btn && grid.contains(btn)) this.selectConnector(btn.dataset.connector);
    });
  },

  /** Replace only the tiles' pressed state and the detail; the tabs, action bar and their wiring stay put. */
  selectConnector(key) {
    if (!this.connectorCatalogue().some((entry) => entry.key === key)) return;
    this.connector = key;
    const grid = document.getElementById("erpConnectorGrid");
    if (grid) grid.innerHTML = this.connectorCatalogue().map((entry) => this.connectorTile(entry)).join("");
    const detail = document.getElementById("erpConnectorDetail");
    if (detail) detail.innerHTML = this.connectorDetailHtml();
  },

  // ---------- labels and small helpers ----------

  /** The five entities the ERP sends, plus any other the server names, so a new one still shows its own column. */
  entityColumns() {
    const known = this.ENTITIES.slice();
    const seen = new Set(known.map(([key]) => key));
    this.runs.forEach((run) => Object.keys((run && run.counts) || {}).forEach((key) => {
      if (key && !seen.has(key)) {
        seen.add(key);
        known.push([key, this.entityLabel(key)]);
      }
    }));
    if (this.run && this.run.counts) {
      Object.keys(this.run.counts).forEach((key) => {
        if (key && !seen.has(key)) {
          seen.add(key);
          known.push([key, this.entityLabel(key)]);
        }
      });
    }
    return known;
  },

  entityLabel(key) {
    const found = this.ENTITIES.find(([k]) => k === key);
    if (found) return found[1];
    return this.word(key);
  },

  // "item master 16 loaded, 2 updated; bills of material 40 loaded" — the server's figures, never a total of our own
  countsSentence(counts) {
    const parts = [];
    Object.entries(counts || {}).forEach(([entity, c]) => {
      if (!c || typeof c !== "object") return;
      const bits = [`${this.text(c.loaded)} loaded`];
      if (Number(c.updated || 0) !== 0) bits.push(`${this.text(c.updated)} updated`);
      if (Number(c.rejected || 0) !== 0) bits.push(`${this.text(c.rejected)} left out`);
      parts.push(`${this.entityLabel(entity).toLowerCase()} ${bits.join(", ")}`);
    });
    return parts.join("; ");
  },

  text(value) {
    return value === null || value === undefined || value === "" ? "—" : String(value);
  },

  // a stored word as a person reads it: item_master → Item master, retry → Retry
  word(value) {
    const labels = { abc_class: "ABC class", gl_account: "GL account", gstin: "GSTIN", hsn_sac: "HSN/SAC",
      moq: "MOQ", non_po_rule: "Non-PO rule", org_user: "Person", org_user_role: "Person's role" };
    if (Object.hasOwn(labels, value)) return labels[value];
    const words = String(value ?? "").replace(/_/g, " ").trim();
    return words ? words.charAt(0).toUpperCase() + words.slice(1) : "—";
  },

  /** A connection's system as people read it: the stored name may carry a "(simulated)" tag. */
  systemName(system) {
    return String(system || "").replace(/\s*\(simulated\)\s*$/i, "");
  },

  /** A connection's kind in the words the Integrations tab uses; a kind with no reader is left as stored. */
  kindName(kind) {
    const found = this.KINDS.find((k) => k.key === kind);
    return found ? found.name : this.word(kind);
  },

  /** Hours as the server measured them, one decimal; nothing measured is a dash, never a zero. */
  hours(value) {
    if (value === null || value === undefined || value === "") return `<span class="cell-muted">—</span>`;
    const number = Number(value);
    return Number.isNaN(number) ? this.esc(value) : `${number.toFixed(1)} h`;
  },

  ownerPill(owner) {
    const key = String(owner || "").toLowerCase();
    if (key === "erp") return UI.pill("ERP", "info");
    if (key === "platform") return UI.pill("Platform", "muted");
    return UI.pill(this.word(key || "unknown"), "draft");
  },

  postingPill(status) {
    const key = String(status || "").toLowerCase();
    const tone = key === "posted" ? "done" : key === "failed" ? "blocked" : key === "pending" ? "waiting" : "draft";
    return UI.pill(this.word(key || "unknown"), tone);
  },

  relative(iso) {
    if (!iso) return "never";
    const then = new Date(iso).getTime();
    if (Number.isNaN(then)) return "—";
    const mins = Math.floor((Date.now() - then) / 60000);
    if (mins < 1) return "just now";
    if (mins < 60) return `${mins} min ago`;
    const hours = Math.floor(mins / 60);
    if (hours < 24) return `${hours} h ago`;
    return `${Math.floor(hours / 24)} d ago`;
  },

  exact(iso) {
    return iso ? UI.dateTime(iso) : "Never";
  },
};
