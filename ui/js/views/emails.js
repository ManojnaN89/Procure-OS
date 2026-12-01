const EmailsView = {
  render(container, params = {}) {
    this.dispose = Inbox.mount(container, {
      title: "Emails",
      path: "/api/emails",
      firstId: params.id,
      instantSearch: true,
      request: async (path, { method = "GET", body } = {}) => {
        const response = await Auth.fetch(path, {
          method,
          cache: "no-store",
          ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
        });
        if (!response.ok) throw await API.failure(path, response);
        return response;
      },
    });
  },

  unmount() {
    this.dispose?.();
  },
};
