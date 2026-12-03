const PortalSignIn = {
  identity: null,
  awaitingCode: false,

  renderOrderLink(host, token, view = false) {
    const masked = this.orderLink?.token === token ? this.orderLink.masked : "";
    host.innerHTML = UI.card({ cls: "portal-login", body: `
      ${PortalUI.heading("Open your purchase order")}
      <form class="portal-form" id="portalSignIn">
        <p class="muted">${masked ? `Enter the code sent to <strong>${escapeHtml(masked)}</strong>.`
          : "We’ll send a code to the address that received this order."}</p>
        <label>Email code<input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]+" maxlength="32" required></label>
        <div class="btn-row">
          <button class="btn${masked ? " btn-primary" : ""}" type="submit" value="verify">Open order</button>
          <button class="btn${masked ? "" : " btn-primary"}" type="submit" value="resend" formnovalidate
            >${masked ? "Send a new code" : "Email me a code"}</button>
        </div>
        ${PortalUI.notice()}
      </form>` });
    const form = host.querySelector("form");
    PortalUI.bind(form, async (data, button, notice) => {
      if (button?.value !== "resend") {
        const response = await PortalAPI.json("/auth/order-link/verify", {
          method: "POST", body: { token, code: data.get("code").trim(), view }, anonymous: true,
        });
        if (!form.isConnected) return;
        PortalAPI.remember({ email: masked || "Order contact", order: response.order, view }, response);
        this.reset();
        history.replaceState(history.state, "", `#/orders/${encodeURIComponent(response.order)}`);
        PortalApp.show();
        return;
      }
      const response = await PortalAPI.json("/auth/order-link/code", {
        method: "POST", body: { token, view }, anonymous: true,
      });
      if (!form.isConnected) return;
      this.orderLink = { token, masked: response.sent_to };
      if (masked) {
        form.reset();
        PortalUI.message(notice, "Check your email for the latest code.");
      } else {
        this.renderOrderLink(host, token, view);
      }
      formFocus(host, "code");
    });
  },

  render(host, message) {
    const signin = this.awaitingCode && this.identity;
    host.innerHTML = UI.card({ cls: "portal-login", body: `
      ${PortalUI.heading(signin ? "Enter your code" : "Sign in")}
      ${message ? UI.callout("info", "", escapeHtml(message)) : ""}
      <form class="portal-form" id="portalSignIn">
        ${signin ? `
          <p class="muted">Email <strong>${escapeHtml(this.identity.email)}</strong></p>
          <label>Email code<input name="code" type="text" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]+" maxlength="32" required></label>
          <div class="btn-row">
            <button class="btn btn-primary" type="submit" value="verify">Sign in</button>
            <button class="btn" type="submit" value="resend" formnovalidate>Send a new code</button>
            <button class="btn btn-ghost" type="button" data-change-identity>Change email</button>
          </div>` : `
          <label>Email<input type="email" name="email" value="${escapeHtml(this.identity?.email)}" maxlength="320" autocomplete="username" required></label>
          <button type="submit" class="btn btn-primary">Send code</button>`}
        ${PortalUI.notice()}
      </form>` });

    const form = host.querySelector("form");
    form.querySelector("[data-change-identity]")?.addEventListener("click", () => {
      this.awaitingCode = false;
      this.render(host);
      formFocus(host, "email");
    });
    PortalUI.bind(form, async (data, button, notice) => {
      const action = button?.value;
      if (!signin) {
        this.identity = { email: data.get("email").trim().toLowerCase() };
        const link = new URLSearchParams(location.search);
        const company = link.get("company")?.trim();
        const supplier = (link.get("supplier") || link.get("supplier_code"))?.trim();
        if (company) this.identity.company = company;
        if (supplier) this.identity.supplier_code = supplier;
      }
      if (action !== "verify" && (!signin || action === "resend")) {
        await PortalAPI.json("/auth/code", { method: "POST", body: this.identity, anonymous: true });
        if (!form.isConnected) return;
        if (signin) {
          form.reset();
          PortalUI.message(notice, "Check your email for the latest code.");
        } else {
          this.awaitingCode = true;
          this.render(host, "Check your email for the code.");
        }
        formFocus(host, "code");
        return;
      }

      let response;
      try {
        response = await PortalAPI.json("/auth/verify", {
          method: "POST", body: { ...this.identity, code: data.get("code").trim() }, anonymous: true,
        });
      } catch (error) {
        if (error.code === "invalid_code") {
          form.reset();
          const recovery = this.identity.company
            ? "Ask for a new code."
            : "Ask for a new code or use your buyer’s sign-in link.";
          throw new Error("The code is wrong or has expired. " + recovery);
        }
        throw error;
      }
      if (!form.isConnected) return;
      PortalAPI.remember(this.identity, response);
      this.reset();
      if (!location.hash.startsWith("#/")) history.replaceState(history.state, "", "#/dashboard");
      PortalApp.show();
    });
  },

  reset() {
    this.identity = null;
    this.awaitingCode = false;
    this.orderLink = null;
  },
};

function formFocus(host, name) {
  host.querySelector(`input[name="${name}"]`)?.focus();
}
