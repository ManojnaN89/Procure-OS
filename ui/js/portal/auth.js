const PortalSignIn = {
  identity: null,
  awaitingCode: false,

  render(host, message) {
    const signin = this.awaitingCode && this.identity;
    host.innerHTML = UI.card({ cls: "portal-login", body: `
      ${PortalUI.heading(signin ? "Enter your code" : "Sign in",
        signin ? "If these details are registered, a code will arrive by email." : "Use the details given to you by the buying company.")}
      ${message ? UI.callout("info", "", escapeHtml(message)) : ""}
      <form class="portal-form" id="portalSignIn">
        ${signin ? `
          <p class="muted">Email <strong>${escapeHtml(this.identity.email)}</strong></p>
          <label>Email code<input name="code" type="text" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]+" maxlength="32" required></label>
          <div class="btn-row">
            <button class="btn btn-primary" type="submit" value="verify">Sign in</button>
            <button class="btn" type="submit" value="resend" formnovalidate>Send a new code</button>
            <button class="btn btn-ghost" type="button" data-change-identity>Change sign-in details</button>
          </div>` : `
          <label>Company code<input name="company" value="${escapeHtml(this.identity?.company)}" maxlength="100" autocomplete="off" required></label>
          <label>Supplier code<input name="supplier_code" value="${escapeHtml(this.identity?.supplier_code)}" maxlength="100" autocomplete="off" required></label>
          <label>Registered email<input type="email" name="email" value="${escapeHtml(this.identity?.email)}" maxlength="320" autocomplete="username" required></label>
          <button type="submit" class="btn btn-primary">Send code</button>`}
        ${PortalUI.notice()}
      </form>` });

    const form = host.querySelector("form");
    form.querySelector("[data-change-identity]")?.addEventListener("click", () => {
      this.awaitingCode = false;
      this.render(host);
      formFocus(host, "company");
    });
    PortalUI.bind(form, async (data, button, notice) => {
      const action = button?.value;
      if (!signin) {
        this.identity = {
          company: data.get("company").trim().toLowerCase(),
          supplier_code: data.get("supplier_code").trim(),
          email: data.get("email").trim().toLowerCase(),
        };
        if (Object.values(this.identity).some((part) => !part)) throw new Error("Enter the company, supplier code and email.");
      }
      if (action !== "verify" && (!signin || action === "resend")) {
        await PortalAPI.json("/auth/code", { method: "POST", body: this.identity, anonymous: true });
        if (!form.isConnected) return;
        if (signin) {
          form.reset();
          PortalUI.message(notice, "Check your email for the latest code.");
        } else {
          this.awaitingCode = true;
          this.render(host);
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
          throw new Error("The code is wrong or has expired. Check your email or ask for a new code.");
        }
        throw error;
      }
      if (!form.isConnected) return;
      PortalAPI.remember(this.identity, response);
      this.reset();
      PortalApp.show();
    });
  },

  reset() {
    this.identity = null;
    this.awaitingCode = false;
  },
};

function formFocus(host, name) {
  host.querySelector(`input[name="${name}"]`)?.focus();
}
