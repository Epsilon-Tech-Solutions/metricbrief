(() => {
  const state = {
    user: null,
    agency: null,
    csrfToken: null,
    currentView: "dashboard",
    clients: [],
    selectedClientId: null,
    selectedReportId: null,
    selectedVersionId: null,
    stagedCsvImport: null,
    pendingVerifyToken: null,
  };

  function esc(v) {
    return String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function hasPerm(perm) {
    return Boolean(state.user && Array.isArray(state.user.permissions) && state.user.permissions.includes(perm));
  }

  function toast(msg, kind = "info") {
    const box = document.getElementById("toast-container");
    const el = document.createElement("div");
    el.className = `toast toast-${kind}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (opts.body !== undefined && !(opts.body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
    }
    if (state.csrfToken && ["POST", "PUT", "PATCH", "DELETE"].includes((opts.method || "GET").toUpperCase())) {
      headers["X-CSRF-Token"] = state.csrfToken;
    }
    const resp = await fetch(path, {
      method: opts.method || "GET",
      credentials: "same-origin",
      headers,
      body: opts.body !== undefined && !(opts.body instanceof FormData) ? JSON.stringify(opts.body) : opts.body,
    });
    const text = await resp.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) { data = { raw: text }; }
    if (!resp.ok) {
      const msg = data?.error?.message || `Request failed (${resp.status})`;
      const err = new Error(msg);
      err.code = data?.error?.code;
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  function statusPill(st) {
    const s = String(st || "").toLowerCase();
    if (["connected", "clean", "approved", "sent", "imported", "healthy"].includes(s)) {
      return `<span class="pill pill-green">${esc(s)}</span>`;
    }
    if (["warnings", "partial", "stale", "reviewed", "staged", "draft"].includes(s)) {
      return `<span class="pill pill-amber">${esc(s)}</span>`;
    }
    if (["blocked", "revoked", "quota_error", "failed", "rejected", "disconnected"].includes(s)) {
      return `<span class="pill pill-red">${esc(s)}</span>`;
    }
    return `<span class="pill pill-slate">${esc(s)}</span>`;
  }

  function fmtMetricVal(m, which = "current") {
    const val = which === "current" ? m.current_value : m.previous_value;
    const st = which === "current" ? m.current_state : m.previous_state;
    if (st === "missing") return "Unavailable";
    if (st === "na") return "N/A";
    const num = st === "zero" || val === null ? 0 : Number(val);
    if (m.unit_type === "currency") {
      const sym = { USD: "$", GBP: "£", EUR: "€", KES: "KES " }[m.currency || "USD"] || `${m.currency || "USD"} `;
      return `${sym}${num.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    }
    if (m.unit_type === "percent") return `${num.toFixed(2)}%`;
    return num.toLocaleString(undefined, { maximumFractionDigits: m.decimals || 0 });
  }

  function fmtPctDelta(m) {
    if (m.change_state === "ok" && m.pct_change !== null) {
      return `${m.pct_change > 0 ? "+" : ""}${Number(m.pct_change).toFixed(1)}%`;
    }
    if (m.change_state === "zero_denominator") return "N/A (0 baseline)";
    if (m.change_state === "na") return "N/A";
    return "Unavailable";
  }

  function openModal(htmlStr) {
    const backdrop = document.getElementById("modal-backdrop");
    const dialog = document.getElementById("modal-dialog");
    dialog.innerHTML = htmlStr;
    backdrop.classList.remove("hidden");
  }

  function closeModal() {
    document.getElementById("modal-backdrop").classList.add("hidden");
    document.getElementById("modal-dialog").innerHTML = "";
  }

  function applyBranding() {
    if (!state.agency) return;
    document.documentElement.style.setProperty("--primary", state.agency.brand_primary_color || "#1d4ed8");
    document.documentElement.style.setProperty("--secondary", state.agency.brand_secondary_color || "#0f172a");
    document.getElementById("nav-agency-badge").textContent = state.agency.logo_initials || "MB";
    document.getElementById("nav-agency-name").textContent = state.agency.name;
    document.getElementById("nav-user-name").textContent = `${state.user.full_name} (${state.user.email})`;
    document.getElementById("nav-user-role").textContent = state.user.role.replace("_", " ");
  }

  async function refreshSession() {
    try {
      const me = await api("/api/auth/me");
      state.user = me.user;
      state.agency = me.agency;
      state.csrfToken = me.csrf_token;
      document.getElementById("auth-view").classList.add("hidden");
      document.getElementById("app-shell").classList.remove("hidden");
      applyBranding();
      await loadClientsCache();
      await switchView(state.currentView);
    } catch (_) {
      state.user = null;
      document.getElementById("auth-view").classList.remove("hidden");
      document.getElementById("app-shell").classList.add("hidden");
    }
  }

  async function loadClientsCache() {
    const res = await api("/api/clients");
    state.clients = res.clients || [];
    if (!state.selectedClientId && state.clients.length) {
      state.selectedClientId = state.clients[0].id;
    } else if (state.selectedClientId && !state.clients.some((c) => c.id === state.selectedClientId)) {
      state.selectedClientId = state.clients[0]?.id || null;
    }
  }

  async function switchView(view) {
    state.currentView = view;
    document.querySelectorAll(".nav-item").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === view);
    });
    document.querySelectorAll(".view-panel").forEach((s) => s.classList.add("hidden"));
    document.getElementById(`view-${view}`).classList.remove("hidden");

    if (view === "dashboard") await renderDashboard();
    else if (view === "clients") await renderClients();
    else if (view === "csv") await renderCsvView();
    else if (view === "metrics") await renderMetricsView();
    else if (view === "reports") await renderReportsView();
    else if (view === "settings") await renderSettingsView();
  }

  // ---- Dashboard ----
  async function renderDashboard() {
    const el = document.getElementById("view-dashboard");
    const data = await api("/api/dashboard");
    const s = data.summary;
    const ch = s.connector_health;
    const canRunSched = hasPerm("manage_schedules");

    el.innerHTML = `
      <div class="page-header">
        <div>
          <h2>Agency Operations Dashboard</h2>
          <div class="muted">${esc(data.agency.name)} • Tenant ID: <code>${esc(data.agency.id)}</code></div>
        </div>
        ${canRunSched ? `<button type="button" class="btn btn-primary" id="btn-run-schedules">Run Due Schedules Now</button>` : ""}
      </div>

      <div class="grid-4" style="margin-bottom:18px;">
        <div class="kpi-card"><div class="kpi-title">Active Clients</div><div class="kpi-num">${s.active_clients}</div><div class="muted">${s.total_clients} total</div></div>
        <div class="kpi-card"><div class="kpi-title">Healthy Connectors</div><div class="kpi-num">${ch.connected || 0}</div><div class="muted">${(ch.stale || 0) + (ch.quota_error || 0) + (ch.revoked || 0)} attention needed</div></div>
        <div class="kpi-card"><div class="kpi-title">Reports Pending Approval</div><div class="kpi-num">${s.reports_pending_approval}</div><div class="muted">${s.reports_total} total reports</div></div>
        <div class="kpi-card"><div class="kpi-title">Reports Delivered</div><div class="kpi-num">${s.reports_sent}</div><div class="muted">Audited deliveries</div></div>
      </div>

      <div class="grid-2">
        <div class="card">
          <h3>Connector Health &amp; Validation Alerts</h3>
          ${data.alerts.length ? data.alerts.map((a) => `
            <div class="alert-banner ${a.status === "revoked" || a.status === "quota_error" ? "alert-blocking" : "alert-warning"}">
              <strong>${esc(a.client_name)}</strong> (${esc(a.provider)}): ${statusPill(a.status)}<br/>
              ${esc(a.message)}
            </div>
          `).join("") : `<div class="alert-banner alert-clean">All connected data sources are healthy.</div>`}
          ${data.blocked_or_failed_deliveries.length ? `
            <h3 style="margin-top:16px;">Blocked / Failed Auto-Sends</h3>
            ${data.blocked_or_failed_deliveries.map((b) => `
              <div class="alert-banner alert-warning">
                <strong>${esc(b.client_name)}</strong> — ${statusPill(b.status)}<br/>
                ${esc(b.failure_reason || "Blocked")}
              </div>
            `).join("")}
          ` : ""}
        </div>

        <div class="card">
          <h3>Next Scheduled Reports</h3>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Client</th><th>Frequency</th><th>Timezone</th><th>Next Run (UTC)</th><th>Approval</th></tr></thead>
              <tbody>
                ${data.upcoming_schedules.length ? data.upcoming_schedules.map((u) => `
                  <tr>
                    <td><strong>${esc(u.client_name)}</strong></td>
                    <td>${esc(u.frequency)}</td>
                    <td class="mono">${esc(u.timezone)}</td>
                    <td class="mono">${esc((u.next_run_at || "").slice(0, 19))}</td>
                    <td>${u.require_approval ? statusPill("reviewed") : statusPill("clean")}</td>
                  </tr>
                `).join("") : `<tr><td colspan="5" class="muted">No scheduled recurring deliveries enabled.</td></tr>`}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div class="card">
        <h3>Recent Report History</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Report</th><th>Client</th><th>Period</th><th>Version</th><th>Validation</th><th>Status</th><th></th></tr></thead>
            <tbody>
              ${data.recent_reports.map((r) => `
                <tr>
                  <td><strong>${esc(r.title)}</strong></td>
                  <td>${esc(r.client_name)}</td>
                  <td class="mono">${esc(r.period_start)} .. ${esc(r.period_end)}</td>
                  <td>v${r.current_version_number || 1}</td>
                  <td>${statusPill(r.validation_status)}</td>
                  <td>${statusPill(r.status)}</td>
                  <td><button type="button" class="btn btn-sm btn-ghost" data-open-report="${esc(r.id)}">Open</button></td>
                </tr>
              `).join("") || `<tr><td colspan="7" class="muted">No reports yet.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
    `;

    const schedBtn = document.getElementById("btn-run-schedules");
    if (schedBtn) {
      schedBtn.addEventListener("click", async () => {
        try {
          const res = await api("/api/scheduler/run", { method: "POST", body: { force_due: false } });
          toast(`Scheduler evaluated ${res.runs.length} due client(s).`, "success");
          await renderDashboard();
        } catch (err) {
          toast(err.message, "error");
        }
      });
    }
    el.querySelectorAll("[data-open-report]").forEach((b) => {
      b.addEventListener("click", async () => {
        state.selectedReportId = b.dataset.openReport;
        state.selectedVersionId = null;
        await switchView("reports");
      });
    });
  }

  // ---- Clients & Connectors ----
  async function renderClients() {
    const el = document.getElementById("view-clients");
    await loadClientsCache();
    let detail = null;
    if (state.selectedClientId) {
      detail = await api(`/api/clients/${state.selectedClientId}`);
    }

    const canManage = hasPerm("manage_clients");
    const canConn = hasPerm("manage_connectors");
    const canSync = hasPerm("sync_connectors");
    const canDelete = hasPerm("delete_client_data");

    el.innerHTML = `
      <div class="page-header">
        <h2>Clients &amp; Data Connectors</h2>
        ${canManage ? `<button type="button" id="btn-new-client" class="btn btn-primary">+ New Client Account</button>` : ""}
      </div>

      <div class="grid-2" style="grid-template-columns: 320px 1fr;">
        <div class="card">
          <h3>Agency Clients (${state.clients.length})</h3>
          <div style="display:grid;gap:8px;">
            ${state.clients.map((c) => `
              <button type="button" class="btn ${c.id === state.selectedClientId ? "btn-primary" : "btn-ghost"}" style="justify-content:space-between;" data-select-client="${esc(c.id)}">
                <span>${esc(c.name)}</span>
                <span class="mono">${esc(c.settings.currency)}</span>
              </button>
            `).join("")}
          </div>
        </div>

        <div>
          ${detail ? `
            <div class="card">
              <div class="page-header" style="margin-bottom:10px;">
                <div>
                  <h3 style="margin:0;">${esc(detail.client.name)}</h3>
                  <div class="muted">${esc(detail.client.industry)} • ${esc(detail.client.settings.timezone)} • ${esc(detail.client.settings.currency)} • ${esc(detail.client.settings.frequency)}</div>
                </div>
                <div class="actions-row">
                  ${canManage ? `<button type="button" class="btn btn-sm btn-ghost" id="btn-edit-client">Edit Settings &amp; Schedule</button>` : ""}
                  ${hasPerm("export_client_data") ? `<button type="button" class="btn btn-sm btn-ghost" id="btn-export-client">Export JSON</button>` : ""}
                  ${canDelete ? `<button type="button" class="btn btn-sm btn-danger" id="btn-delete-client">Delete Client Data</button>` : ""}
                </div>
              </div>
              <div class="muted" style="font-size:12.5px;">
                <strong>Recipients:</strong> ${esc((detail.client.settings.default_recipients || []).join(", ") || "None configured")} &nbsp;|&nbsp;
                <strong>Mandatory sources:</strong> ${esc((detail.client.settings.mandatory_sources || []).join(", ") || "None")} &nbsp;|&nbsp;
                <strong>Schedule:</strong> ${detail.client.settings.schedule_enabled ? `Enabled (Next: ${(detail.client.settings.next_run_at || "").slice(0, 16)})` : "Manual"}
              </div>
            </div>

            <div class="card">
              <div class="page-header" style="margin-bottom:10px;">
                <h3 style="margin:0;">GA4 &amp; Google Ads OAuth Connectors</h3>
                ${canConn ? `
                  <div class="actions-row">
                    <button type="button" class="btn btn-sm btn-primary" data-oauth-provider="ga4">Connect GA4</button>
                    <button type="button" class="btn btn-sm btn-secondary" data-oauth-provider="google_ads">Connect Google Ads</button>
                  </div>
                ` : ""}
              </div>
              <div class="table-wrap">
                <table>
                  <thead><tr><th>Provider</th><th>Account / Property</th><th>Status &amp; Health</th><th>Last Sync</th><th>Actions</th></tr></thead>
                  <tbody>
                    ${detail.client.connections.length ? detail.client.connections.map((dc) => `
                      <tr>
                        <td><strong>${esc(dc.provider)}</strong><div class="mono">v${dc.token_version}</div></td>
                        <td>${esc(dc.external_account_name)}<div class="mono">${esc(dc.external_account_id)}</div></td>
                        <td>${statusPill(dc.status)}<div class="muted" style="font-size:12px;">${esc(dc.health_message)}</div></td>
                        <td class="mono">${esc((dc.last_synced_at || "Never").slice(0, 19))}</td>
                        <td>
                          <div class="actions-row">
                            ${canSync ? `<button type="button" class="btn btn-sm btn-primary" data-sync-conn="${esc(dc.id)}">Sync 30d</button>` : ""}
                            ${canConn ? `
                              <button type="button" class="btn btn-sm btn-ghost" data-refresh-conn="${esc(dc.id)}">Refresh</button>
                              <select data-sim-conn="${esc(dc.id)}" style="width:auto;padding:4px 8px;font-size:12px;">
                                ${["normal", "partial", "stale", "quota_error", "revoked"].map((m) => `<option value="${m}" ${dc.simulate_mode === m ? "selected" : ""}>Sim: ${m}</option>`).join("")}
                              </select>
                              <button type="button" class="btn btn-sm btn-danger" data-revoke-conn="${esc(dc.id)}">Revoke</button>
                            ` : ""}
                          </div>
                        </td>
                      </tr>
                    `).join("") : `<tr><td colspan="5" class="muted">No OAuth connectors linked yet. Connect GA4/Google Ads or import CSV fallback.</td></tr>`}
                  </tbody>
                </table>
              </div>
            </div>

            <div class="card">
              <h3>Recent Sync Runs &amp; Connector Errors</h3>
              <div class="table-wrap">
                <table>
                  <thead><tr><th>Provider</th><th>Window</th><th>Status</th><th>Rows / Pages</th><th>Error</th></tr></thead>
                  <tbody>
                    ${detail.sync_history.sync_runs.map((sr) => `
                      <tr>
                        <td>${esc(sr.provider)}</td>
                        <td class="mono">${esc(sr.window_start)} .. ${esc(sr.window_end)}</td>
                        <td>${statusPill(sr.status)}</td>
                        <td>${sr.rows_fetched} rows / ${sr.pages_fetched} pages</td>
                        <td class="muted">${esc(sr.error_message || "—")}</td>
                      </tr>
                    `).join("") || `<tr><td colspan="5" class="muted">No sync runs yet.</td></tr>`}
                  </tbody>
                </table>
              </div>
            </div>
          ` : `<div class="card muted">Select or create a client account.</div>`}
        </div>
      </div>
    `;

    el.querySelectorAll("[data-select-client]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.selectedClientId = btn.dataset.selectClient;
        await renderClients();
      });
    });

    const newBtn = document.getElementById("btn-new-client");
    if (newBtn) newBtn.addEventListener("click", () => showClientFormModal(null));

    const editBtn = document.getElementById("btn-edit-client");
    if (editBtn && detail) editBtn.addEventListener("click", () => showClientFormModal(detail.client));

    const expBtn = document.getElementById("btn-export-client");
    if (expBtn && detail) {
      expBtn.addEventListener("click", async () => {
        const bundle = await api(`/api/clients/${detail.client.id}/export`);
        const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `${detail.client.id}-gdpr-export.json`;
        a.click();
        URL.revokeObjectURL(url);
        toast("Client data export downloaded.", "success");
      });
    }

    const delBtn = document.getElementById("btn-delete-client");
    if (delBtn && detail) {
      delBtn.addEventListener("click", async () => {
        if (!confirm(`Permanently delete ${detail.client.name} and all associated metrics, CSVs, and PDFs?`)) return;
        try {
          await api(`/api/clients/${detail.client.id}`, { method: "DELETE" });
          toast("Client data permanently deleted.", "success");
          state.selectedClientId = null;
          await renderClients();
        } catch (err) {
          toast(err.message, "error");
        }
      });
    }

    el.querySelectorAll("[data-oauth-provider]").forEach((btn) => {
      btn.addEventListener("click", () => showOAuthModal(detail.client.id, btn.dataset.oauthProvider));
    });
    el.querySelectorAll("[data-sync-conn]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/clients/${detail.client.id}/connections/${btn.dataset.syncConn}/sync`, { method: "POST", body: {} });
          toast(`Sync status: ${res.status} (${res.rows_fetched || 0} rows)`, res.status === "success" ? "success" : "info");
          await renderClients();
        } catch (err) { toast(err.message, "error"); }
      });
    });
    el.querySelectorAll("[data-refresh-conn]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/clients/${detail.client.id}/connections/${btn.dataset.refreshConn}/refresh`, { method: "POST", body: {} });
          toast(`Token version: v${res.token_version} (refreshed=${res.refreshed})`, "success");
          await renderClients();
        } catch (err) { toast(err.message, "error"); }
      });
    });
    el.querySelectorAll("[data-sim-conn]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        try {
          await api(`/api/clients/${detail.client.id}/connections/${sel.dataset.simConn}/simulate`, {
            method: "POST",
            body: { simulate_mode: sel.value },
          });
          toast(`Connector simulation set to '${sel.value}'.`, "info");
          await renderClients();
        } catch (err) { toast(err.message, "error"); }
      });
    });
    el.querySelectorAll("[data-revoke-conn]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/clients/${detail.client.id}/connections/${btn.dataset.revokeConn}/revoke`, { method: "POST", body: {} });
          toast("Connector revoked & disconnected.", "info");
          await renderClients();
        } catch (err) { toast(err.message, "error"); }
      });
    });
  }

  function showClientFormModal(existingClient) {
    const s = existingClient?.settings || {};
    openModal(`
      <h3>${existingClient ? `Edit ${esc(existingClient.name)}` : "Create Client Account"}</h3>
      <form id="client-modal-form" style="display:grid;gap:12px;">
        <label>Client Name <input type="text" id="cm-name" required value="${esc(existingClient?.name || "")}" /></label>
        <div class="grid-2">
          <label>Industry <input type="text" id="cm-industry" value="${esc(existingClient?.industry || "E-commerce")}" /></label>
          <label>Website <input type="text" id="cm-website" value="${esc(existingClient?.website || "")}" placeholder="https://example.com" /></label>
        </div>
        <div class="grid-3">
          <label>Timezone <input type="text" id="cm-tz" required value="${esc(s.timezone || state.agency.default_timezone || "UTC")}" /></label>
          <label>Currency <input type="text" id="cm-cur" required maxlength="3" value="${esc(s.currency || state.agency.default_currency || "USD")}" /></label>
          <label>Frequency
            <select id="cm-freq">
              <option value="monthly" ${s.frequency !== "weekly" ? "selected" : ""}>Monthly</option>
              <option value="weekly" ${s.frequency === "weekly" ? "selected" : ""}>Weekly</option>
            </select>
          </label>
        </div>
        <label>Email Recipients (comma-separated)
          <input type="text" id="cm-recipients" value="${esc((s.default_recipients || []).join(", "))}" placeholder="cmo@client.com, team@client.com" />
        </label>
        <label>Mandatory Sources (comma-separated: ga4, google_ads, csv)
          <input type="text" id="cm-mandatory" value="${esc((s.mandatory_sources || ["ga4"]).join(", "))}" />
        </label>
        <div class="grid-2">
          <label style="flex-direction:row;align-items:center;gap:8px;">
            <input type="checkbox" id="cm-sched" style="width:auto;" ${s.schedule_enabled ? "checked" : ""} /> Enable Recurring Schedule
          </label>
          <label style="flex-direction:row;align-items:center;gap:8px;">
            <input type="checkbox" id="cm-req-app" style="width:auto;" ${s.require_approval !== false ? "checked" : ""} /> Require Operator Approval
          </label>
        </div>
        <div class="actions-row" style="justify-content:flex-end;">
          <button type="button" class="btn btn-ghost" id="cm-cancel">Cancel</button>
          <button type="submit" class="btn btn-primary">${existingClient ? "Save Changes" : "Create Client"}</button>
        </div>
      </form>
    `);
    document.getElementById("cm-cancel").addEventListener("click", closeModal);
    document.getElementById("client-modal-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        name: document.getElementById("cm-name").value,
        industry: document.getElementById("cm-industry").value,
        website: document.getElementById("cm-website").value,
        timezone: document.getElementById("cm-tz").value,
        currency: document.getElementById("cm-cur").value,
        frequency: document.getElementById("cm-freq").value,
        recipients: document.getElementById("cm-recipients").value.split(",").map((x) => x.trim()).filter(Boolean),
        mandatory_sources: document.getElementById("cm-mandatory").value.split(",").map((x) => x.trim()).filter(Boolean),
        schedule_enabled: document.getElementById("cm-sched").checked,
        require_approval: document.getElementById("cm-req-app").checked,
      };
      try {
        if (existingClient) {
          await api(`/api/clients/${existingClient.id}`, { method: "PUT", body: payload });
          toast("Client settings updated.", "success");
        } else {
          const res = await api("/api/clients", { method: "POST", body: payload });
          state.selectedClientId = res.client.id;
          toast("Client created.", "success");
        }
        closeModal();
        await renderClients();
      } catch (err) { toast(err.message, "error"); }
    });
  }

  async function showOAuthModal(clientId, provider) {
    try {
      const startRes = await api(`/api/clients/${clientId}/oauth/start`, {
        method: "POST",
        body: { provider },
      });
      openModal(`
        <h3>Simulated Google OAuth 2.0 Consent (${esc(provider)})</h3>
        <p class="muted">Minimum read-only scope requested:</p>
        <div class="mono" style="background:#f8fafc;padding:8px;border-radius:6px;margin-bottom:12px;">${esc(startRes.scope)}</div>
        <form id="oauth-cb-form" style="display:grid;gap:12px;">
          <label>External ${provider === "ga4" ? "GA4 Property ID" : "Google Ads Customer ID"}
            <input type="text" id="oa-ext-id" required value="${provider === "ga4" ? "properties/481002910" : "602-881-4421"}" />
          </label>
          <label>Account Label
            <input type="text" id="oa-ext-name" required value="${provider === "ga4" ? "Primary Web Property (GA4)" : "Primary Google Ads Account"}" />
          </label>
          <div class="actions-row" style="justify-content:flex-end;">
            <button type="button" class="btn btn-ghost" id="oa-cancel">Cancel</button>
            <button type="submit" class="btn btn-primary">Grant Consent &amp; Store Encrypted Tokens</button>
          </div>
        </form>
      `);
      document.getElementById("oa-cancel").addEventListener("click", closeModal);
      document.getElementById("oauth-cb-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await api(`/api/clients/${clientId}/oauth/callback`, {
            method: "POST",
            body: {
              state: startRes.state,
              code: "simulated_consent_code_ok",
              external_account_id: document.getElementById("oa-ext-id").value,
              external_account_name: document.getElementById("oa-ext-name").value,
              scope: startRes.scope,
            },
          });
          toast(`${provider} connected and tokens encrypted at rest.`, "success");
          closeModal();
          await renderClients();
        } catch (err) { toast(err.message, "error"); }
      });
    } catch (err) { toast(err.message, "error"); }
  }

  // ---- CSV Imports ----
  async function renderCsvView() {
    const el = document.getElementById("view-csv");
    await loadClientsCache();
    const cid = state.selectedClientId;
    const detail = cid ? await api(`/api/clients/${cid}`) : null;
    const canImport = hasPerm("import_csv");
    const canPurge = hasPerm("purge_csv_raw");

    el.innerHTML = `
      <div class="page-header">
        <h2>CSV Import Workflow &amp; Header Mapping</h2>
        <div class="actions-row">
          <select id="csv-client-sel" style="width:auto;">
            ${state.clients.map((c) => `<option value="${esc(c.id)}" ${c.id === cid ? "selected" : ""}>${esc(c.name)} (${esc(c.settings.currency)})</option>`).join("")}
          </select>
          <a href="/api/csv/template" class="btn btn-ghost">Download Sample CSV Template</a>
        </div>
      </div>

      ${canImport && cid ? `
        <div class="card">
          <h3>Stage &amp; Validate CSV Data</h3>
          <form id="csv-stage-form" style="display:grid;gap:12px;">
            <div class="grid-3">
              <label>Source Label
                <input type="text" id="csv-source-label" value="meta_ads_csv" required />
              </label>
              <label>Upload .csv File
                <input type="file" id="csv-file-input" accept=".csv,text/csv" />
              </label>
              <label>Filename Label
                <input type="text" id="csv-filename" value="pasted_channel_export.csv" />
              </label>
            </div>
            <label>Or Paste CSV Content
              <textarea id="csv-text-input" placeholder="date,campaign,channel,currency,impressions,clicks,spend,conversions&#10;2026-11-01,Meta Prospecting,meta_ads_csv,USD,12400,380,295.40,14"></textarea>
            </label>
            <details>
              <summary style="cursor:pointer;font-size:12.5px;font-weight:600;color:#475569;">Optional Custom Header Mapping Override (JSON)</summary>
              <input type="text" id="csv-mapping-json" placeholder='{"date":"day","ad_spend":"amount_spent","conversions":"results"}' style="margin-top:6px;" />
            </details>
            <div class="actions-row">
              <button type="submit" class="btn btn-primary">Preview Mapping &amp; Validate</button>
              <button type="button" id="btn-load-sample-csv" class="btn btn-ghost">Fill Sample Template</button>
            </div>
          </form>
        </div>
      ` : ""}

      <div id="csv-preview-container">
        ${state.stagedCsvImport ? renderStagedCsvPreview(state.stagedCsvImport) : ""}
      </div>

      <div class="card">
        <h3>CSV Import History</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Filename</th><th>Source</th><th>SHA-256 Checksum</th><th>Rows (Valid / Dup / Invalid)</th><th>Status</th><th>Actions</th></tr></thead>
            <tbody>
              ${(detail?.csv_imports || []).map((imp) => `
                <tr>
                  <td><strong>${esc(imp.original_filename)}</strong><div class="mono">${esc(imp.created_at.slice(0, 19))}</div></td>
                  <td>${esc(imp.source_label)}</td>
                  <td class="mono">${esc(imp.sha256_checksum.slice(0, 16))}...</td>
                  <td>${imp.valid_row_count} valid / ${imp.duplicate_row_count} dup / ${imp.rejected_row_count} invalid</td>
                  <td>${statusPill(imp.status)}</td>
                  <td>
                    <div class="actions-row">
                      <button type="button" class="btn btn-sm btn-ghost" data-inspect-csv="${esc(imp.id)}">Inspect</button>
                      ${canPurge && !imp.raw_deleted_at ? `<button type="button" class="btn btn-sm btn-warning" data-purge-csv="${esc(imp.id)}">Purge Raw</button>` : ""}
                    </div>
                  </td>
                </tr>
              `).join("") || `<tr><td colspan="6" class="muted">No CSV imports recorded for this client.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
    `;

    document.getElementById("csv-client-sel")?.addEventListener("change", async (e) => {
      state.selectedClientId = e.target.value;
      state.stagedCsvImport = null;
      await renderCsvView();
    });

    document.getElementById("csv-file-input")?.addEventListener("change", async (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      document.getElementById("csv-filename").value = f.name;
      document.getElementById("csv-text-input").value = await f.text();
    });

    document.getElementById("btn-load-sample-csv")?.addEventListener("click", async () => {
      const resp = await fetch("/api/csv/template", { credentials: "same-origin" });
      document.getElementById("csv-text-input").value = await resp.text();
      document.getElementById("csv-filename").value = "metricbrief_sample_template.csv";
    });

    document.getElementById("csv-stage-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const mapRaw = document.getElementById("csv-mapping-json")?.value.trim();
        const headerMapping = mapRaw ? JSON.parse(mapRaw) : undefined;
        const res = await api(`/api/clients/${cid}/csv/preview`, {
          method: "POST",
          body: {
            csv_text: document.getElementById("csv-text-input").value,
            filename: document.getElementById("csv-filename").value,
            source_label: document.getElementById("csv-source-label").value,
            header_mapping: headerMapping,
          },
        });
        state.stagedCsvImport = res.csv_import;
        toast(`Staged ${res.csv_import.valid_row_count} valid rows.`, "success");
        await renderCsvView();
      } catch (err) { toast(err.message, "error"); }
    });

    el.querySelectorAll("[data-inspect-csv]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await api(`/api/clients/${cid}/csv/${btn.dataset.inspectCsv}`);
        state.stagedCsvImport = res.csv_import;
        await renderCsvView();
      });
    });

    el.querySelectorAll("[data-purge-csv]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/clients/${cid}/csv/${btn.dataset.purgeCsv}/purge-raw`, { method: "POST", body: {} });
          toast("Raw CSV file purged per retention policy.", "success");
          await renderCsvView();
        } catch (err) { toast(err.message, "error"); }
      });
    });

    const commitBtn = document.getElementById("btn-commit-csv");
    if (commitBtn) {
      commitBtn.addEventListener("click", async () => {
        try {
          const res = await api(`/api/clients/${cid}/csv/${state.stagedCsvImport.id}/commit`, { method: "POST", body: {} });
          state.stagedCsvImport = res.csv_import;
          toast("CSV metrics normalized and committed!", "success");
          await renderCsvView();
        } catch (err) { toast(err.message, "error"); }
      });
    }
  }

  function renderStagedCsvPreview(imp) {
    const mapEntries = Object.entries(imp.header_mapping || {}).map(([k, v]) => `<code>${esc(k)} &larr; ${esc(v || "unmapped")}</code>`).join(" &nbsp; ");
    return `
      <div class="card">
        <div class="page-header" style="margin-bottom:10px;">
          <div>
            <h3 style="margin:0;">Preview: ${esc(imp.original_filename)} ${statusPill(imp.status)}</h3>
            <div class="mono muted">SHA-256: ${esc(imp.sha256_checksum)} • Currencies: ${esc(imp.detected_currency || "default")}</div>
          </div>
          ${imp.status === "staged" && imp.valid_row_count > 0 ? `<button type="button" id="btn-commit-csv" class="btn btn-success">Commit ${imp.valid_row_count} Valid Row(s)</button>` : ""}
        </div>
        <div style="margin-bottom:12px;"><strong>Detected Mapping:</strong> ${mapEntries}</div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Row</th><th>Date</th><th>Campaign</th><th>Currency</th><th>Metrics</th><th>Validation</th></tr></thead>
            <tbody>
              ${(imp.rows || []).slice(0, 25).map((r) => `
                <tr>
                  <td>#${r.row_number}</td>
                  <td class="mono">${esc(r.obs_date || "—")}</td>
                  <td>${esc(r.dimension_value || "all")}</td>
                  <td>${esc(r.currency || "—")}</td>
                  <td class="mono">${esc(JSON.stringify(r.normalized?.metrics || {}))}</td>
                  <td>${statusPill(r.validation_status)} ${r.validation_errors?.length ? `<div class="muted" style="font-size:11.5px;">${esc(r.validation_errors.join("; "))}</div>` : ""}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  // ---- Metrics & Validation ----
  async function renderMetricsView() {
    const el = document.getElementById("view-metrics");
    await loadClientsCache();
    const cid = state.selectedClientId;
    if (!cid) { el.innerHTML = `<div class="card">Create a client first.</div>`; return; }

    const endD = new Date(Date.now() - 86400000).toISOString().slice(0, 10);
    const startD = new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10);
    const pStart = state._mStart || startD;
    const pEnd = state._mEnd || endD;
    const compMode = state._mComp || "previous_equivalent";

    const data = await api(`/api/clients/${cid}/metrics?period_start=${encodeURIComponent(pStart)}&period_end=${encodeURIComponent(pEnd)}&comparison_mode=${encodeURIComponent(compMode)}`);
    const mp = data.metrics_payload;
    const val = data.validation;

    el.innerHTML = `
      <div class="page-header">
        <h2>Metrics &amp; Data Validation Explorer</h2>
        <form id="metrics-filter-form" class="actions-row">
          <select id="mf-client" style="width:auto;">
            ${state.clients.map((c) => `<option value="${esc(c.id)}" ${c.id === cid ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
          </select>
          <input type="date" id="mf-start" value="${esc(pStart)}" style="width:auto;" />
          <input type="date" id="mf-end" value="${esc(pEnd)}" style="width:auto;" />
          <select id="mf-comp" style="width:auto;">
            <option value="previous_equivalent" ${compMode === "previous_equivalent" ? "selected" : ""}>Previous Equivalent Days</option>
            <option value="previous_month" ${compMode === "previous_month" ? "selected" : ""}>Previous Calendar Month</option>
          </select>
          <button type="submit" class="btn btn-primary">Recalculate</button>
        </form>
      </div>

      <div class="card">
        <div class="actions-row" style="justify-content:space-between;">
          <div>
            <strong>Window:</strong> <span class="mono">${esc(mp.windows.period_start)} .. ${esc(mp.windows.period_end)}</span> (${mp.windows.period_days}d, ${esc(mp.windows.timezone)})
            &nbsp;|&nbsp; <strong>Prior:</strong> <span class="mono">${esc(mp.windows.prev_period_start)} .. ${esc(mp.windows.prev_period_end)}</span>
          </div>
          <div>Validation: ${statusPill(val.validation_status)} &nbsp; Auto-Send: ${val.can_auto_send ? statusPill("clean") : statusPill("blocked")}</div>
        </div>
        <div style="margin-top:10px;">
          ${val.issues.map((i) => `<div class="alert-banner alert-${i.severity === "blocking" ? "blocking" : "warning"}"><strong>${esc(i.code)}</strong> (${esc(i.source)}): ${esc(i.message)}</div>`).join("") || `<div class="alert-banner alert-clean">All validation checks passed.</div>`}
        </div>
      </div>

      <div class="card">
        <h3>Canonical Metric Scorecard (Strict Missing / Zero / N/A Handling)</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Metric</th><th>Source</th><th class="num">Current</th><th class="num">Previous</th><th class="num">% Change</th><th>State</th></tr></thead>
            <tbody>
              ${mp.metrics.map((m) => `
                <tr>
                  <td><strong>${esc(m.display_name)}</strong><div class="muted" style="font-size:11.5px;">${esc(m.formula_description)}</div></td>
                  <td>${esc(m.source_provider)}</td>
                  <td class="num"><strong>${esc(fmtMetricVal(m, "current"))}</strong></td>
                  <td class="num">${esc(fmtMetricVal(m, "previous"))}</td>
                  <td class="num">${esc(fmtPctDelta(m))}</td>
                  <td>${statusPill(m.current_state === "ok" ? "clean" : (m.current_state === "zero" ? "draft" : "blocked"))}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <h3>Deterministic Commentary Preview</h3>
        <ul>
          ${data.narratives.map((n) => `
            <li style="margin-bottom:8px;">
              <div>${esc(n.text)}</div>
              <div class="mono muted">rule=${esc(n.rule_id)} | metrics=[${esc(n.metric_ids.join(", "))}] | sources=[${esc(n.sources.join(", "))}] | window=${esc(n.window_label)}</div>
            </li>
          `).join("")}
        </ul>
      </div>
    `;

    document.getElementById("metrics-filter-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      state.selectedClientId = document.getElementById("mf-client").value;
      state._mStart = document.getElementById("mf-start").value;
      state._mEnd = document.getElementById("mf-end").value;
      state._mComp = document.getElementById("mf-comp").value;
      await renderMetricsView();
    });
  }

  // ---- Reports, Versions, Approvals, Delivery ----
  async function renderReportsView() {
    const el = document.getElementById("view-reports");
    await loadClientsCache();
    const listRes = await api("/api/reports");
    const reports = listRes.reports || [];
    if (!state.selectedReportId && reports.length) {
      state.selectedReportId = reports[0].id;
    }

    let detail = null;
    if (state.selectedReportId) {
      try {
        const qs = state.selectedVersionId ? `?version_id=${encodeURIComponent(state.selectedVersionId)}` : "";
        detail = await api(`/api/reports/${state.selectedReportId}${qs}`);
      } catch (_) {
        state.selectedReportId = reports[0]?.id || null;
        if (state.selectedReportId) detail = await api(`/api/reports/${state.selectedReportId}`);
      }
    }

    const endD = new Date(Date.now() - 86400000).toISOString().slice(0, 10);
    const startD = new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10);
    const canGen = hasPerm("generate_report");

    el.innerHTML = `
      <div class="page-header">
        <h2>Reports, Versioning, Approvals &amp; Delivery</h2>
      </div>

      ${canGen ? `
        <div class="card">
          <h3>Generate New Client Report</h3>
          <form id="gen-report-form" class="actions-row">
            <select id="gr-client" style="width:auto;">
              ${state.clients.map((c) => `<option value="${esc(c.id)}" ${c.id === state.selectedClientId ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
            </select>
            <input type="date" id="gr-start" value="${startD}" style="width:auto;" required />
            <input type="date" id="gr-end" value="${endD}" style="width:auto;" required />
            <select id="gr-comp" style="width:auto;">
              <option value="previous_equivalent">Previous Equivalent Period</option>
              <option value="previous_month">Previous Calendar Month</option>
            </select>
            <button type="submit" class="btn btn-primary">Generate Draft Report</button>
          </form>
        </div>
      ` : ""}

      <div class="grid-2" style="grid-template-columns: 310px 1fr;">
        <div class="card">
          <h3>Report History (${reports.length})</h3>
          <div style="display:grid;gap:8px;">
            ${reports.map((r) => `
              <button type="button" class="btn ${r.id === state.selectedReportId ? "btn-primary" : "btn-ghost"}" style="display:block;text-align:left;" data-sel-report="${esc(r.id)}">
                <div style="font-weight:700;">${esc(r.client_name)}</div>
                <div style="font-size:11.5px;opacity:0.9;">${esc(r.period_start)}..${esc(r.period_end)} • v${r.current_version_number || 1} • ${esc(r.status)}</div>
              </button>
            `).join("") || `<div class="muted">No reports generated yet.</div>`}
          </div>
        </div>

        <div>
          ${detail ? renderReportWorkspace(detail) : `<div class="card muted">Select or generate a report.</div>`}
        </div>
      </div>
    `;

    document.getElementById("gen-report-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api("/api/reports/generate", {
          method: "POST",
          body: {
            client_id: document.getElementById("gr-client").value,
            period_start: document.getElementById("gr-start").value,
            period_end: document.getElementById("gr-end").value,
            comparison_mode: document.getElementById("gr-comp").value,
          },
        });
        state.selectedReportId = res.report.id;
        state.selectedVersionId = res.version.id;
        toast("Report draft & PDF generated!", "success");
        await renderReportsView();
      } catch (err) { toast(err.message, "error"); }
    });

    el.querySelectorAll("[data-sel-report]").forEach((b) => {
      b.addEventListener("click", async () => {
        state.selectedReportId = b.dataset.selReport;
        state.selectedVersionId = null;
        await renderReportsView();
      });
    });

    wireReportWorkspaceEvents(detail);
  }

  function renderReportWorkspace(detail) {
    const rep = detail.report;
    const ver = detail.version;
    const canEdit = hasPerm("edit_report_summary") && ["draft", "reviewed"].includes(ver.status);
    const canAck = hasPerm("acknowledge_warnings");
    const canReview = hasPerm("review_report") && ver.status === "draft";
    const canApprove = hasPerm("approve_report") && ["draft", "reviewed"].includes(ver.status);
    const canSend = hasPerm("send_report") && ["approved", "failed"].includes(ver.status);
    const canShare = hasPerm("create_share_link");
    const canRevokeShare = hasPerm("revoke_share_link");
    const canGen = hasPerm("generate_report");

    return `
      <div class="card">
        <div class="page-header" style="margin-bottom:10px;">
          <div>
            <h3 style="margin:0;">${esc(rep.title)}</h3>
            <div class="muted">${esc(rep.timezone)} • ${esc(rep.currency)} • Version v${ver.version_number} • Status: ${statusPill(ver.status)} • Validation: ${statusPill(ver.validation_status)}</div>
          </div>
          <div class="actions-row">
            <select id="rep-ver-select" style="width:auto;">
              ${detail.versions.map((v) => `<option value="${esc(v.id)}" ${v.id === ver.id ? "selected" : ""}>v${v.version_number} (${esc(v.status)})</option>`).join("")}
            </select>
            ${canGen ? `<button type="button" id="btn-regen-ver" class="btn btn-sm btn-ghost">Re-run New Version</button>` : ""}
            <a href="/api/reports/${esc(rep.id)}/versions/${esc(ver.id)}/pdf" class="btn btn-sm btn-primary">Download PDF (${Math.round((ver.pdf_size_bytes || 0) / 1024)} KB)</a>
          </div>
        </div>

        ${ver.validation_issues.length ? `
          <div style="margin-bottom:12px;">
            ${ver.validation_issues.map((i) => `<div class="alert-banner alert-${i.severity === "blocking" ? "blocking" : "warning"}"><strong>${esc(i.code)}</strong>: ${esc(i.message)}</div>`).join("")}
            ${ver.warnings_acknowledged ? `<div class="alert-banner alert-clean">Warnings acknowledged: ${esc(ver.ack_note || "")}</div>` : (canAck && ver.validation_status === "warnings" ? `
              <div class="actions-row">
                <input type="text" id="ack-note-input" placeholder="Operator acknowledgment note..." style="max-width:340px;" />
                <button type="button" id="btn-ack-warnings" class="btn btn-sm btn-warning">Acknowledge Warnings</button>
              </div>
            ` : "")}
          </div>
        ` : `<div class="alert-banner alert-clean">All validation checks clean for this version.</div>`}

        <div class="actions-row" style="margin-bottom:14px;">
          ${canReview ? `<button type="button" id="btn-review-rep" class="btn btn-sm btn-ghost">Mark Reviewed</button>` : ""}
          ${canApprove ? `<button type="button" id="btn-approve-rep" class="btn btn-sm btn-success">Approve Report</button>` : ""}
        </div>

        <label>Executive Summary (Operator Editable)
          <textarea id="exec-summary-input" ${canEdit ? "" : "readonly"}>${esc(ver.executive_summary)}</textarea>
        </label>
        ${canEdit ? `<div style="margin-top:8px;"><button type="button" id="btn-save-summary" class="btn btn-sm btn-secondary">Save Executive Summary</button></div>` : ""}
      </div>

      <div class="card">
        <h3>Delivery &amp; Expiring Share Links</h3>
        <div class="grid-2">
          <div>
            <div style="font-weight:700;margin-bottom:8px;">Email Delivery</div>
            ${canSend ? `
              <form id="deliver-form" style="display:grid;gap:8px;">
                <label>Recipients (comma-separated)
                  <input type="text" id="del-recips" value="${esc((detail.client.settings.default_recipients || []).join(", "))}" />
                </label>
                <label style="flex-direction:row;align-items:center;gap:8px;">
                  <input type="checkbox" id="del-sim-fail" style="width:auto;" /> Simulate SMTP Failure (to test retry)
                </label>
                <button type="submit" class="btn btn-sm ${ver.status === "failed" ? "btn-warning" : "btn-primary"}">
                  ${ver.status === "failed" ? "Retry Delivery (Same Version)" : "Send Report Email"}
                </button>
              </form>
            ` : `<div class="muted" style="font-size:12.5px;">${ver.status === "sent" ? "Version already sent (duplicate sends blocked)." : "Approve report before sending email."}</div>`}
            <div style="margin-top:10px;font-size:12px;">
              ${detail.delivery_events.slice(0, 5).map((ev) => `<div class="mono muted">${esc(ev.created_at.slice(0, 19))} • ${esc(ev.event_type)} • ${esc(ev.detail)}</div>`).join("")}
            </div>
          </div>

          <div>
            <div style="font-weight:700;margin-bottom:8px;">Expiring &amp; Revocable Share Links</div>
            ${canShare ? `
              <div class="actions-row" style="margin-bottom:8px;">
                <input type="number" id="share-hours" value="168" min="1" max="2160" style="width:90px;" />
                <span class="muted">hours</span>
                <button type="button" id="btn-create-share" class="btn btn-sm btn-secondary">Create Share Link</button>
              </div>
            ` : ""}
            <div id="new-share-output"></div>
            <div class="table-wrap">
              <table>
                <thead><tr><th>Prefix</th><th>Expires</th><th>Views</th><th>State</th><th></th></tr></thead>
                <tbody>
                  ${detail.share_links.map((sl) => `
                    <tr>
                      <td class="mono">${esc(sl.token_prefix)}...</td>
                      <td class="mono">${esc(sl.expires_at.slice(0, 16))}</td>
                      <td>${sl.access_count}</td>
                      <td>${sl.revoked_at ? statusPill("revoked") : statusPill("clean")}</td>
                      <td>${canRevokeShare && !sl.revoked_at ? `<button type="button" class="btn btn-sm btn-danger" data-revoke-share="${esc(sl.id)}">Revoke</button>` : ""}</td>
                    </tr>
                  `).join("") || `<tr><td colspan="5" class="muted">No share links created.</td></tr>`}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>

      <div class="card">
        <h3>Branded HTML Report Preview</h3>
        <iframe class="preview-frame" title="Report Preview" src="/api/reports/${esc(rep.id)}/versions/${esc(ver.id)}/preview"></iframe>
      </div>
    `;
  }

  function wireReportWorkspaceEvents(detail) {
    if (!detail) return;
    const repId = detail.report.id;
    const verId = detail.version.id;

    document.getElementById("rep-ver-select")?.addEventListener("change", async (e) => {
      state.selectedVersionId = e.target.value;
      await renderReportsView();
    });
    document.getElementById("btn-regen-ver")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/reports/generate", {
          method: "POST",
          body: {
            client_id: detail.report.client_id,
            period_start: detail.report.period_start,
            period_end: detail.report.period_end,
            comparison_mode: detail.report.comparison_mode,
            existing_report_id: repId,
          },
        });
        state.selectedVersionId = res.version.id;
        toast(`Generated v${res.version.version_number}!`, "success");
        await renderReportsView();
      } catch (err) { toast(err.message, "error"); }
    });
    document.getElementById("btn-save-summary")?.addEventListener("click", async () => {
      try {
        await api(`/api/reports/${repId}/versions/${verId}/summary`, {
          method: "PUT",
          body: { executive_summary: document.getElementById("exec-summary-input").value },
        });
        toast("Executive summary updated & PDF refreshed.", "success");
        await renderReportsView();
      } catch (err) { toast(err.message, "error"); }
    });
    document.getElementById("btn-ack-warnings")?.addEventListener("click", async () => {
      try {
        await api(`/api/reports/${repId}/versions/${verId}/acknowledge-warnings`, {
          method: "POST",
          body: { note: document.getElementById("ack-note-input")?.value || "Reviewed incomplete source warning" },
        });
        toast("Validation warnings acknowledged.", "success");
        await renderReportsView();
      } catch (err) { toast(err.message, "error"); }
    });
    document.getElementById("btn-review-rep")?.addEventListener("click", async () => {
      try {
        await api(`/api/reports/${repId}/versions/${verId}/review`, { method: "POST", body: {} });
        toast("Report marked reviewed.", "success");
        await renderReportsView();
      } catch (err) { toast(err.message, "error"); }
    });
    document.getElementById("btn-approve-rep")?.addEventListener("click", async () => {
      try {
        await api(`/api/reports/${repId}/versions/${verId}/approve`, { method: "POST", body: {} });
        toast("Report approved!", "success");
        await renderReportsView();
      } catch (err) { toast(err.message, "error"); }
    });
    document.getElementById("deliver-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api(`/api/reports/${repId}/versions/${verId}/deliver`, {
          method: "POST",
          body: {
            recipients: document.getElementById("del-recips").value.split(",").map((x) => x.trim()).filter(Boolean),
            trigger_type: detail.version.status === "failed" ? "retry" : "manual",
            simulate_failure: document.getElementById("del-sim-fail").checked,
          },
        });
        toast(`Delivery ${res.status} (attempt ${res.attempt_count})`, res.status === "sent" ? "success" : "error");
        await renderReportsView();
      } catch (err) { toast(err.message, "error"); }
    });
    document.getElementById("btn-create-share")?.addEventListener("click", async () => {
      try {
        const hrs = Number(document.getElementById("share-hours").value || 168);
        const res = await api(`/api/reports/${repId}/versions/${verId}/share-links`, {
          method: "POST",
          body: { expires_in_hours: hrs },
        });
        const fullUrl = `${window.location.origin}${res.share_link.share_path}`;
        toast("Expiring share link generated!", "success");
        await renderReportsView();
        const out = document.getElementById("new-share-output");
        if (out) {
          out.innerHTML = `<div class="alert-banner alert-clean">New Share URL: <a href="${esc(res.share_link.share_path)}" target="_blank" rel="noopener">${esc(fullUrl)}</a></div>`;
        }
      } catch (err) { toast(err.message, "error"); }
    });
    document.querySelectorAll("[data-revoke-share]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/share-links/${btn.dataset.revokeShare}/revoke`, { method: "POST", body: {} });
          toast("Share link revoked.", "info");
          await renderReportsView();
        } catch (err) { toast(err.message, "error"); }
      });
    });
  }

  // ---- Agency Settings & Governance ----
  async function renderSettingsView() {
    const el = document.getElementById("view-settings");
    const agRes = await api("/api/agency");
    const usersRes = await api("/api/agency/users");
    const canBrand = hasPerm("manage_branding");
    const canInvite = hasPerm("invite_users");
    const canAudit = hasPerm("view_audit");
    const canBackup = hasPerm("manage_backups");
    const auditRes = canAudit ? await api("/api/audit-events?limit=40") : { events: [] };
    const bkRes = canBackup ? await api("/api/backups") : { backups: [] };

    const ag = agRes.agency;
    el.innerHTML = `
      <div class="page-header"><h2>Agency Branding, Team RBAC &amp; Governance</h2></div>

      <div class="grid-2">
        <div class="card">
          <h3>Agency Branding &amp; Defaults</h3>
          <form id="branding-form" style="display:grid;gap:12px;">
            <label>Agency Name <input type="text" id="br-name" value="${esc(ag.name)}" ${canBrand ? "" : "readonly"} /></label>
            <div class="grid-3">
              <label>Logo Initials <input type="text" id="br-init" maxlength="4" value="${esc(ag.logo_initials)}" ${canBrand ? "" : "readonly"} /></label>
              <label>Primary Color <input type="color" id="br-prim" value="${esc(ag.brand_primary_color)}" ${canBrand ? "" : "disabled"} /></label>
              <label>Secondary Color <input type="color" id="br-sec" value="${esc(ag.brand_secondary_color)}" ${canBrand ? "" : "disabled"} /></label>
            </div>
            <label>Report Footer Text <input type="text" id="br-foot" value="${esc(ag.report_footer_text)}" ${canBrand ? "" : "readonly"} /></label>
            <div class="grid-3">
              <label>Default Timezone <input type="text" id="br-tz" value="${esc(ag.default_timezone)}" ${canBrand ? "" : "readonly"} /></label>
              <label>Currency <input type="text" id="br-cur" maxlength="3" value="${esc(ag.default_currency)}" ${canBrand ? "" : "readonly"} /></label>
              <label>CSV Retention (days) <input type="number" id="br-ret" value="${ag.retention_days}" ${canBrand ? "" : "readonly"} /></label>
            </div>
            ${canBrand ? `<button type="submit" class="btn btn-primary">Save Agency Branding</button>` : `<div class="muted">Only Owners can modify branding.</div>`}
          </form>
        </div>

        <div class="card">
          <h3>Security: Optional TOTP MFA &amp; Backups</h3>
          <div style="margin-bottom:16px;">
            <div><strong>MFA Status:</strong> ${state.user.mfa_enabled ? statusPill("clean") : statusPill("draft")}</div>
            ${!state.user.mfa_enabled ? `<button type="button" id="btn-setup-mfa" class="btn btn-sm btn-secondary" style="margin-top:8px;">Configure 2FA / TOTP</button>` : ""}
            <div id="mfa-setup-box" style="margin-top:10px;"></div>
          </div>
          ${canBackup ? `
            <hr style="border:none;border-top:1px solid var(--border);margin:14px 0;" />
            <div class="actions-row" style="justify-content:space-between;margin-bottom:8px;">
              <strong>Encrypted Backups</strong>
              <button type="button" id="btn-create-backup" class="btn btn-sm btn-primary">Create Encrypted Backup</button>
            </div>
            <div class="mono muted">
              ${bkRes.backups.slice(0, 5).map((b) => `<div>${esc(b.filename)} (${b.size_bytes} B)</div>`).join("") || "No backups created yet."}
            </div>
          ` : ""}
        </div>
      </div>

      <div class="card">
        <h3>Team Members &amp; Role Permissions</h3>
        ${canInvite ? `
          <form id="invite-user-form" class="actions-row" style="margin-bottom:14px;">
            <input type="text" id="inv-name" placeholder="Full Name" required style="max-width:180px;" />
            <input type="email" id="inv-email" placeholder="teammate@agency.com" required style="max-width:220px;" />
            <select id="inv-role" style="width:auto;">
              <option value="account_director">Account Director</option>
              <option value="account_manager" selected>Account Manager</option>
              <option value="viewer">Viewer</option>
              <option value="owner">Owner</option>
            </select>
            <input type="password" id="inv-pass" placeholder="Initial password" required minlength="8" style="max-width:160px;" />
            <button type="submit" class="btn btn-primary">Invite User</button>
          </form>
        ` : ""}
        <div class="table-wrap">
          <table>
            <thead><tr><th>Name</th><th>Email</th><th>Role</th><th>MFA</th><th>Last Login</th></tr></thead>
            <tbody>
              ${usersRes.users.map((u) => `
                <tr>
                  <td><strong>${esc(u.full_name)}</strong></td>
                  <td>${esc(u.email)}</td>
                  <td>${esc(u.role)}</td>
                  <td>${u.mfa_enabled ? statusPill("clean") : statusPill("slate")}</td>
                  <td class="mono">${esc((u.last_login_at || "—").slice(0, 19))}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </div>

      ${canAudit ? `
        <div class="card">
          <h3>Append-Only Audit Log (Latest 40 Events)</h3>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Timestamp</th><th>Actor</th><th>Action</th><th>Resource</th><th>Details</th></tr></thead>
              <tbody>
                ${auditRes.events.map((ev) => `
                  <tr>
                    <td class="mono">${esc(ev.created_at.slice(0, 19))}</td>
                    <td>${esc(ev.actor_email || "system")}</td>
                    <td><code>${esc(ev.action)}</code></td>
                    <td class="mono">${esc(ev.resource_type)}:${esc(ev.resource_id.slice(0, 14))}</td>
                    <td class="mono muted">${esc(JSON.stringify(ev.metadata))}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      ` : ""}
    `;

    document.getElementById("branding-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api("/api/agency/branding", {
          method: "PUT",
          body: {
            name: document.getElementById("br-name").value,
            logo_initials: document.getElementById("br-init").value,
            brand_primary_color: document.getElementById("br-prim").value,
            brand_secondary_color: document.getElementById("br-sec").value,
            report_footer_text: document.getElementById("br-foot").value,
            default_timezone: document.getElementById("br-tz").value,
            default_currency: document.getElementById("br-cur").value,
            retention_days: Number(document.getElementById("br-ret").value),
          },
        });
        state.agency = res.agency;
        applyBranding();
        toast("Agency branding updated!", "success");
      } catch (err) { toast(err.message, "error"); }
    });

    document.getElementById("invite-user-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/agency/users", {
          method: "POST",
          body: {
            full_name: document.getElementById("inv-name").value,
            email: document.getElementById("inv-email").value,
            role: document.getElementById("inv-role").value,
            password: document.getElementById("inv-pass").value,
          },
        });
        toast("Team member invited!", "success");
        await renderSettingsView();
      } catch (err) { toast(err.message, "error"); }
    });

    document.getElementById("btn-create-backup")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/backups", { method: "POST", body: {} });
        toast(`Encrypted backup created: ${res.filename}`, "success");
        await renderSettingsView();
      } catch (err) { toast(err.message, "error"); }
    });

    document.getElementById("btn-setup-mfa")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/auth/mfa/setup", { method: "POST", body: {} });
        document.getElementById("mfa-setup-box").innerHTML = `
          <div class="alert-banner alert-warning">
            TOTP Secret: <code>${esc(res.secret)}</code>
            <form id="mfa-confirm-form" class="actions-row" style="margin-top:8px;">
              <input type="text" id="mfa-confirm-code" maxlength="6" placeholder="6-digit code" required style="width:130px;" />
              <button type="submit" class="btn btn-sm btn-primary">Activate MFA</button>
            </form>
          </div>
        `;
        document.getElementById("mfa-confirm-form").addEventListener("submit", async (ev) => {
          ev.preventDefault();
          try {
            await api("/api/auth/mfa/confirm", { method: "POST", body: { code: document.getElementById("mfa-confirm-code").value } });
            toast("MFA activated for your account!", "success");
            await refreshSession();
          } catch (err) { toast(err.message, "error"); }
        });
      } catch (err) { toast(err.message, "error"); }
    });
  }

  // ---- Auth & Bootstrap Event Listeners ----
  document.getElementById("tab-login-btn").addEventListener("click", () => {
    document.getElementById("tab-login-btn").classList.add("active");
    document.getElementById("tab-register-btn").classList.remove("active");
    document.getElementById("login-form").classList.remove("hidden");
    document.getElementById("register-form").classList.add("hidden");
  });

  document.getElementById("tab-register-btn").addEventListener("click", () => {
    document.getElementById("tab-register-btn").classList.add("active");
    document.getElementById("tab-login-btn").classList.remove("active");
    document.getElementById("register-form").classList.remove("hidden");
    document.getElementById("login-form").classList.add("hidden");
  });

  document.getElementById("demo-login-buttons").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-demo-email]");
    if (!btn) return;
    document.getElementById("tab-login-btn").click();
    document.getElementById("login-email").value = btn.dataset.demoEmail;
    document.getElementById("login-password").value = "MetricBrief!2026";
  });

  document.getElementById("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/auth/login", {
        method: "POST",
        body: {
          email: document.getElementById("login-email").value,
          password: document.getElementById("login-password").value,
          mfa_code: document.getElementById("login-mfa-code").value || undefined,
        },
      });
      state.csrfToken = res.csrf_token;
      if (res.mfa_required) {
        document.getElementById("login-mfa-wrap").classList.remove("hidden");
        toast("Enter your 6-digit MFA code to finish signing in.", "info");
        return;
      }
      state.currentView = "dashboard";
      state.selectedClientId = null;
      state.selectedReportId = null;
      await refreshSession();
      toast(`Signed in as ${res.user.full_name}`, "success");
    } catch (err) { toast(err.message, "error"); }
  });

  document.getElementById("register-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/auth/register", {
        method: "POST",
        body: {
          agency_name: document.getElementById("reg-agency").value,
          full_name: document.getElementById("reg-name").value,
          email: document.getElementById("reg-email").value,
          password: document.getElementById("reg-password").value,
          default_timezone: document.getElementById("reg-tz").value,
          default_currency: document.getElementById("reg-cur").value,
        },
      });
      state.pendingVerifyToken = res.verification_token;
      document.getElementById("verify-token-display").textContent = res.verification_token;
      document.getElementById("verify-email-box").classList.remove("hidden");
      toast("Agency registered! Confirm email verification below.", "success");
    } catch (err) { toast(err.message, "error"); }
  });

  document.getElementById("btn-complete-verify").addEventListener("click", async () => {
    if (!state.pendingVerifyToken) return;
    try {
      const res = await api("/api/auth/verify-email", { method: "POST", body: { token: state.pendingVerifyToken } });
      document.getElementById("verify-email-box").classList.add("hidden");
      document.getElementById("tab-login-btn").click();
      document.getElementById("login-email").value = res.email;
      toast("Email verified! You can sign in now.", "success");
    } catch (err) { toast(err.message, "error"); }
  });

  document.getElementById("btn-logout").addEventListener("click", async () => {
    try { await api("/api/auth/logout", { method: "POST", body: {} }); } catch (_) {}
    state.user = null;
    state.csrfToken = null;
    state.clients = [];
    await refreshSession();
  });

  document.getElementById("main-nav").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-view]");
    if (btn) switchView(btn.dataset.view);
  });

  document.getElementById("modal-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "modal-backdrop") closeModal();
  });

  refreshSession();
})();
