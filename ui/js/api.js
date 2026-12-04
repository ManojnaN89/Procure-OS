/**
 * All backend calls. Read endpoints are plain fetch/JSON; chat streams
 * over SSE. Nothing here writes data directly except sendMessage, which
 * is the one path into the agent/skill layer.
 */
const API = {
  base: "",

  async getJSON(path) {
    const res = await Auth.fetch(`${this.base}${path}`);
    if (!res.ok) throw await this.failure(path, res);
    return res.json();
  },

  /**
   * A failed call as an Error that keeps what the server said: `status`, `detail` (its sentence, when it sent one),
   * `permission` (the permission it asked for, when it sent one) and `path`. A screen tells a refusal (403) from a
   * failure with these, and shows the reason in words instead of "could not load".
   */
  async failure(path, res) {
    let detail = "";
    let permission = "";
    try {
      const body = await res.clone().json();
      const d = body && body.detail;
      detail = typeof d === "string" ? d : (d && d.message) || "";
      permission = (body && body.permission) || (d && d.permission) || "";
    } catch { /* the body was not JSON */ }
    const err = new Error(detail || `Request failed: ${path} (${res.status})`);
    err.status = res.status;
    err.detail = detail;
    err.permission = permission;
    err.path = path;
    return err;
  },

  async downloadResponse(response, fallback) {
    const disposition = response.headers.get("Content-Disposition") || "";
    const named = disposition.match(/filename="([^"]+)"/i)?.[1];
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = named || fallback;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  },

  getDashboard() { return this.getJSON("/api/dashboard"); },

  getSettings() { return this.getJSON("/api/settings"); },
  async updateSettings(payload) {
    const res = await Auth.fetch(`${this.base}/api/settings`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    return res.json();
  },

  getBriefing() { return this.getJSON("/api/briefing"); },

  async transcribeAudio(audioBlob) {
    const formData = new FormData();
    formData.append("file", audioBlob, "recording.wav");
    const res = await Auth.fetch(`${this.base}/api/voice/transcribe`, { method: "POST", body: formData });
    if (!res.ok) throw new Error(`Transcription failed (${res.status})`);
    return res.json();
  },

  async speakText(text) {
    const formData = new FormData();
    formData.append("text", text);
    const res = await Auth.fetch(`${this.base}/api/voice/speak`, { method: "POST", body: formData });
    if (!res.ok) throw new Error(`Speech synthesis failed (${res.status})`);
    return res.blob();
  },

  listAuctions() { return this.getJSON("/api/auctions"); },
  getAuction(id) { return this.getJSON(`/api/auctions/${id}`); },

  listRfqs() { return this.getJSON("/api/rfqs"); },
  getRfq(id) { return this.getJSON(`/api/rfqs/${id}`); },

  listRequisitions() { return this.getJSON("/api/requisitions"); },
  getRequisition(id) { return this.getJSON(`/api/requisitions/${id}`); },
  // For actions that change something. Resolves with { ok, data } so the screen can show the server's reason when refused.
  async putJSON(path, body = {}) {
    const res = await Auth.fetch(`${this.base}${path}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    let data = {};
    try { data = await res.json(); } catch {}
    return { ok: res.ok, data };
  },
  async postJSON(path, body = {}) {
    const res = await Auth.fetch(`${this.base}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    let data = {};
    try { data = await res.json(); } catch {}
    return { ok: res.ok, data };
  },
  // A file and fields together (a payment's proof, a returned payment's line): same { ok, data } answer.
  async postForm(path, formData) {
    const res = await Auth.fetch(`${this.base}${path}`, { method: "POST", body: formData });
    let data = {};
    try { data = await res.json(); } catch {}
    return { ok: res.ok, data };
  },
  async upload(path, formData, options = {}) {
    const files = [...formData.values()].filter((value) => value instanceof File && value.name);
    return this.uploadFiles(files, () => this.postForm(path, formData), options);
  },
  async uploadFiles(files, send, { inputs, buttons, success, problem, href } = {}) {
    const done = UI.uploadProgress(files, { inputs, buttons });
    let result;
    try { result = await send(); }
    catch { result = { ok: false, data: { detail: "Could not reach the server. Try again." } }; }
    finally { done(); }
    if (!files.length) return result;
    const names = files.map((file) => file.name).join(", ");
    const detail = result.data?.detail;
    const error = result.ok ? problem?.(result.data) :
      (typeof detail === "string" ? detail : detail?.message || detail?.[0]?.msg) || "Upload failed.";
    if (error) UI.toast(`${names}: ${error}`, "error", href);
    else if (success !== false) UI.toast(`${names} ${success?.(result.data) || "uploaded"}`, "success", href);
    return result;
  },
  demandUpload(kind, form, options, dryRun = false) {
    const nouns = { production_order: "production order", production_order_line: "component", mrp_result: "MRP line",
      sales_order: "sales order line", demand_plan: "demand plan line", erp_pr: "purchase requisition line" };
    return this.upload(`/api/demand/import/${encodeURIComponent(kind)}?dry_run=${dryRun}`, form, {
      ...options,
      problem: (data) => data.rejected?.length && !(data.loaded || data.changed || data.already_loaded)
        ? data.rejected[0].reason : "",
      success: (data) => {
        const loaded = data.loaded ? plural(data.loaded, nouns[kind] || "row") : "";
        const changed = data.changed ? `${plural(data.changed, "row")} updated` : "";
        const left = data.rejected?.length ? `${plural(data.rejected.length, "row")} left out` : "";
        const created = data.material_requests?.length ? `${data.material_requests.join(", ")} created` : "";
        const facts = [loaded, changed, created, left].filter(Boolean).join(", ");
        return `${dryRun ? "checked" : "loaded"}: ${facts || (data.already_loaded ? "already up to date" : "0 rows")}`;
      },
    });
  },
  async runReplenishment(dryRun) {
    const res = await Auth.fetch(`${this.base}/api/replenishment/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: dryRun }),
    });
    if (!res.ok) throw new Error(`Replenishment failed (${res.status})`);
    return res.json();
  },

  listVendors() { return this.getJSON("/api/vendors"); },
  getVendor(id) { return this.getJSON(`/api/vendors/${id}`); },

  listPurchaseOrders() { return this.getJSON("/api/purchase-orders"); },
  getPurchaseOrder(id) { return this.getJSON(`/api/purchase-orders/${id}`); },

  listPayments() { return this.getJSON("/api/payments"); },

  listContracts() { return this.getJSON("/api/contracts"); },
  getContract(id) { return this.getJSON(`/api/contracts/${id}`); },

  listNotifications(params = {}) {
    const qs = new URLSearchParams(params).toString();
    return this.getJSON(`/api/notifications${qs ? "?" + qs : ""}`);
  },  getUnreadNotificationCount() { return this.getJSON("/api/notifications/unread-count"); },
  async markNotificationRead(id) {
    const res = await Auth.fetch(`${this.base}/api/notifications/${id}/read`, { method: "POST" });
    return res.json();
  },
  async resolveNotification(id) {
    const res = await Auth.fetch(`${this.base}/api/notifications/${id}/resolve`, { method: "POST" });
    return res.json();
  },

  getTrail(params = {}) {
    const qs = new URLSearchParams(params).toString();
    return this.getJSON(`/api/trail${qs ? "?" + qs : ""}`);
  },

  /**
   * Streams an assistant reply over SSE. Callbacks fire as chunks arrive.
   * This is the single write path: every domain action goes through here.
   */
  async sendMessage(sessionId, message, { onSession, onToken, onRecords, onChart, onExtras, onSuggestions, onDone, onError }, agent = null, currentRecord = "") {
    try {
      const res = await Auth.fetch(`${this.base}/api/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId, message, agent: agent || undefined, current_record: currentRecord || undefined }),
      });
      if (!res.ok || !res.body) throw new Error(`Server returned ${res.status}`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop();

        for (const part of parts) {
          const line = part.trim();
          if (!line.startsWith("data:")) continue;
          const jsonStr = line.slice(5).trim();
          if (!jsonStr) continue;
          let evt;
          try { evt = JSON.parse(jsonStr); } catch { continue; }

          if (evt.type === "session") onSession && onSession(evt.session_id, evt.category);
          if (evt.type === "token") onToken && onToken(evt.content);
          if (evt.type === "records") onRecords?.(evt.links, evt.open);
          if (evt.type === "chart") onChart && onChart(evt.chart);
          if (evt.type === "extras") onExtras && onExtras(evt.extras);
          if (evt.type === "suggestions") onSuggestions && onSuggestions(evt.suggestions);
          if (evt.type === "done") onDone && onDone();
        }
      }
    } catch (err) {
      onError && onError(err);
    }
  },
};
