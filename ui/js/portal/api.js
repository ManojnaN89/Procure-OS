/** Separate session for supplier contacts. The server scopes every record to this bearer. */
const PortalAPI = {
  base: "/api/supplier-portal",
  storageKey: "procureos.supplier.session",
  session: null,

  restore() {
    try {
      const saved = JSON.parse(sessionStorage.getItem(this.storageKey));
      if (saved?.token && saved.company && saved.supplier_code && saved.email) this.session = saved;
    } catch { /* Storage may be unavailable. */ }
  },

  remember(identity, response) {
    this.session = { ...identity, token: response.token, expires_at: response.expires_at };
    try { sessionStorage.setItem(this.storageKey, JSON.stringify(this.session)); } catch { /* Keep the session in memory. */ }
  },

  clear() {
    this.session = null;
    try { sessionStorage.removeItem(this.storageKey); } catch { /* Storage may be unavailable. */ }
  },

  async response(path, { method = "GET", body, key, anonymous = false, accept = "application/json" } = {}) {
    const session = this.session;
    const headers = { Accept: accept };
    if (!anonymous) headers.Authorization = `Bearer ${session?.token || ""}`;
    if (key) headers["Idempotency-Key"] = key;
    if (body !== undefined && !(body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }

    let response;
    try {
      response = await fetch(this.base + path, {
        method, headers, body, cache: "no-store", credentials: "omit", redirect: "error",
      });
    } catch {
      throw new Error("Could not reach the supplier portal. Try again.");
    }
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      if (response.status === 401 && !anonymous && session && this.session === session) {
        this.clear();
        this.onExpired?.();
      }
      throw Object.assign(new Error(typeof error.detail === "string" ? error.detail : "The request could not be completed."), {
        status: response.status, code: error.code, retryAfter: response.headers.get("Retry-After"),
      });
    }
    return response;
  },

  async json(path, options) {
    const response = await this.response(path, options);
    return response.status === 204 ? null : response.json();
  },

  /** Keep the same key when the user retries an identical write after an uncertain response. */
  writer() {
    let previous = null;
    return async (path, method, body) => {
      const payload = body instanceof FormData ? [...body.entries()] : JSON.stringify(body);
      const same = previous?.path === path && previous.method === method &&
        (Array.isArray(payload) ? Array.isArray(previous.payload) && payload.length === previous.payload.length &&
          payload.every(([name, value], index) => name === previous.payload[index][0] && value === previous.payload[index][1])
          : payload === previous.payload);
      if (!same) previous = { path, method, payload, key: crypto.randomUUID() };
      const result = await this.json(path, { method, body, key: previous.key });
      previous = null;
      return result;
    };
  },
};
