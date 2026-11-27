import { api, attempt, breakable, debounce, field, h, replace, statusPill, table, time, toast } from "./lib.js";

function panelIn(container) {
  const panel = h("div", { class: "panel" });
  replace(container, panel);
  return panel;
}

function appliedNote(result) {
  return result.applied === "queued" ? "Saved; applies when the current run stops" : "Saved and applied";
}

function rerenderWhenVisible(kinds) {
  const later = debounce((app) => app.setTab(app.state.tab), 400);
  return (message, app, visible) => {
    if (visible && kinds(message)) later(app);
  };
}

export const skills = {
  async render(container, app, alive) {
    const panel = panelIn(container);
    const [market, installed] = await Promise.all([attempt(() => api("GET", "/api/market")), attempt(() => api("GET", "/api/skills"))]);
    if (!alive() || !market || !installed) return;
    replace(panel, h("h2", {}, "Skills & Market"), h("div", { class: "grid" }, sourcesBox(market, app), searchBox(market.sources.length > 0)), skillsBox(installed, app));
  },
  onMessage: rerenderWhenVisible((m) => m.kind === "config_applied" || (m.kind === "system" && m.data.type !== "gate_progress")),
};

function sourcesBox(market, app) {
  const rows = market.sources.map((source) => {
    const check = h("input", { type: "checkbox", checked: source.check });
    const auto = h("input", { type: "checkbox", checked: source.auto_update });
    const gate = h("select", {}, ["none", "eval"].map((value) => h("option", { value, selected: value === source.gate ? "selected" : null }, value)));
    const interval = h("input", { type: "number", min: "1", value: source.interval_minutes, style: "width:80px" });
    const save = () =>
      attempt(
        () => api("PUT", `/api/market/sources/${encodeURIComponent(source.name)}`, { check: check.checked, auto_update: auto.checked, gate: gate.value, interval_minutes: Number(interval.value) }),
        appliedNote,
      );
    return h(
      "tr",
      {},
      h("td", {}, h("strong", {}, source.name), h("div", { class: "muted mono" }, source.location)),
      h("td", {}, check),
      h("td", {}, auto),
      h("td", {}, gate),
      h("td", {}, interval),
      h("td", {}, h("div", {}, time(source.checked_at) || "never"), h("div", { class: "muted mono" }, (source.revision || "").slice(0, 16))),
      h("td", {}, h("button", { class: "small primary", onclick: save }, "Save")),
    );
  });
  const name = h("input", { type: "text", placeholder: "name" });
  const location = h("input", { type: "text", placeholder: "directory or git URL" });
  const add = async () => {
    const result = await attempt(() => api("POST", "/api/market/sources", { name: name.value.trim(), location: location.value.trim() }), appliedNote);
    if (result) app.setTab("skills");
  };
  return h(
    "div",
    { class: "box" },
    h("h3", {}, "Marketplaces"),
    market.sources.length ? table(["source", "check", "auto-update", "gate", "every min", "last check", ""], rows) : h("div", { class: "muted" }, "No marketplace configured."),
    h("div", { class: "inline", style: "margin-top:10px" },
      h("button", { onclick: () => attempt(() => api("POST", "/api/market/check", {}), (r) => summarizeCheck(r.results)) }, "Check all now"),
      name, location, h("button", { onclick: add }, "Add marketplace")),
    h("div", { class: "muted", style: "margin-top:6px" }, `Gate suite ${market.gate_suite}, max token increase ${Math.round(market.gate_max_token_increase * 100)}%`),
  );
}

function summarizeCheck(results) {
  return results.map((r) => (r.result === "ok" ? `${r.source}: ${r.new_skills.length} new, ${r.updates.length} updates` : `${r.source}: ${r.error}`)).join("; ") || "nothing to check";
}

function searchBox(available) {
  const query = h("input", { type: "text", placeholder: "search new skills" });
  const results = h("div", {});
  const search = async () => {
    const found = await attempt(() => api("GET", `/api/market/search?q=${encodeURIComponent(query.value)}`));
    if (!found) return;
    replace(
      results,
      found.length
        ? table(["skill", "version", "source", ""], found.map((item) =>
            h("tr", {},
              h("td", {}, h("strong", {}, item.name), h("div", { class: "muted" }, item.description)),
              h("td", {}, item.version),
              h("td", {}, item.source),
              h("td", {}, h("button", { class: "small primary", onclick: () => attempt(() => api("POST", "/api/market/install", { name: item.name, source: item.source }), (r) => `Installed ${r.name} ${r.version}`) }, "Install")))))
        : h("div", { class: "muted" }, "Nothing new. Run a check to refresh the catalog."),
    );
  };
  if (!available) return h("div", { class: "box" }, h("h3", {}, "New skills"), h("div", { class: "muted" }, "Add a marketplace to search its skills."));
  query.addEventListener("keydown", (event) => event.key === "Enter" && search());
  setTimeout(search, 0);
  return h("div", { class: "box" }, h("h3", {}, "New skills"), h("div", { class: "inline" }, query, h("button", { onclick: search }, "Search")), results);
}

function skillsBox(data, app) {
  const rows = data.skills.map((skill) => {
    const versions = skill.installed ? skill.installed.versions : [];
    const toggle = h("input", {
      type: "checkbox",
      checked: skill.enabled,
      onchange: (event) => attempt(() => api("POST", `/api/skills/${encodeURIComponent(skill.name)}/enabled`, { enabled: event.target.checked }), appliedNote),
    });
    const rollback = skill.installed && skill.installed.history.length
      ? h("button", { class: "small", onclick: () => attempt(() => api("POST", `/api/skills/${encodeURIComponent(skill.name)}/rollback`), (r) => `${r.name} is back at ${r.version}`).then(() => app.setTab("skills")) }, "Rollback")
      : null;
    return h(
      "tr",
      {},
      h("td", {}, h("strong", {}, skill.name), h("div", { class: "muted" }, skill.description)),
      h("td", {}, skill.version || "—"),
      h("td", {}, skill.source),
      h("td", {}, h("label", {}, toggle, skill.enabled ? " on" : " off")),
      h("td", { class: "mono" }, versions.map((v) => `${v.version} (${v.sha256.slice(0, 8)})`).join(" → ") || "—"),
      h("td", {}, h("div", { class: "inline" }, rollback, versions.length > 1 ? compareControl(skill.name, versions) : null)),
    );
  });
  return h(
    "div",
    { class: "box", style: "margin-top:16px" },
    h("h3", {}, "Installed and local skills"),
    table(["skill", "version", "source", "enabled", "library history", ""], rows),
    data.problems.length ? [h("h3", {}, "Problems"), data.problems.map((p) => h("div", { class: "finding error" }, `${p.path}: ${p.error}`))] : null,
  );
}

function compareControl(name, versions) {
  const label = (v) => `${v.version} (${v.sha256.slice(0, 8)})`;
  const pick = (selected) => h("select", {}, versions.map((v) => h("option", { value: v.sha256, selected: v.sha256 === selected ? "selected" : null }, label(v))));
  const old = pick(versions[0].sha256);
  const fresh = pick(versions[versions.length - 1].sha256);
  const start = () => {
    if (old.value === fresh.value) return toast("Pick two different versions to compare.", "bad");
    return attempt(() => api("POST", "/api/market/compare", { name, old_sha256: old.value, new_sha256: fresh.value }), "Gate evaluation started; follow it in Evals");
  };
  return h("span", { class: "inline" }, old, "vs", fresh, h("button", { class: "small", onclick: start, title: "Runs the eval suite with both versions (real model calls)" }, "Compare"));
}

export const mcp = {
  async render(container, app, alive) {
    const panel = panelIn(container);
    const data = await attempt(() => api("GET", "/api/mcp"));
    if (!alive() || !data) return;
    const rows = data.servers.map((server) =>
      h(
        "tr",
        {},
        h("td", {}, h("strong", {}, server.name), h("div", { class: "muted" }, server.transport)),
        h("td", {}, statusPill(server.state), server.error ? h("div", { class: "muted" }, server.error) : null),
        h("td", { class: "mono" }, breakable([server.command, ...server.args].join(" ")), Object.keys(server.env).length ? h("div", { class: "muted" }, breakable(Object.entries(server.env).map(([k, v]) => `${k}=${v}`).join(" "))) : null),
        h("td", { class: "num" }, `${server.timeout_seconds}s`),
        h("td", {}, server.tools.length ? h("details", {}, h("summary", {}, `${server.tools.length} tools`), server.tools.map((t) => h("div", { class: "mono" }, `${t.name}${t.read_only ? " (read-only)" : ""}`, h("div", { class: "muted" }, t.description)))) : "—"),
        h("td", {}, h("label", {}, h("input", { type: "checkbox", checked: server.enabled, onchange: (e) => toggleServer(app, server.name, e.target.checked) }), " enabled")),
        h("td", {}, h("button", { class: "small", disabled: !server.enabled || !data.mcp_running, onclick: () => attempt(() => api("POST", `/api/mcp/servers/${encodeURIComponent(server.name)}/reconnect`), "Reconnected").then(() => app.setTab("mcp")) }, "Reconnect")),
      ),
    );
    replace(
      panel,
      h("h2", {}, "MCP servers"),
      data.mcp_running ? null : h("div", { class: "card attention" }, "MCP is off for this UI process (started with --no-mcp). Changes are saved but no server starts."),
      table(["server", "state", "command", "#timeout", "tools", "", ""], rows),
      addServerForm(app),
    );
  },
  onMessage: rerenderWhenVisible((m) => m.kind === "mcp_changed" || m.kind === "config_applied"),
};

async function toggleServer(app, name, enabled) {
  await attempt(() => api("POST", `/api/mcp/servers/${encodeURIComponent(name)}/enabled`, { enabled }), appliedNote);
  app.setTab("mcp");
}

function addServerForm(app) {
  const name = h("input", { type: "text", placeholder: "tracker2" });
  const command = h("input", { type: "text", placeholder: "{python} or npx" });
  const args = h("textarea", { rows: 2, placeholder: "one argument per line" });
  const env = h("textarea", { rows: 2, placeholder: "NAME=value per line (no secrets: keep them in .env)" });
  const timeout = h("input", { type: "number", value: 15, min: "1", style: "width:90px" });
  const submit = async () => {
    const body = {
      name: name.value.trim(),
      command: command.value.trim(),
      args: args.value.split("\n").map((s) => s.trim()).filter(Boolean),
      env: Object.fromEntries(env.value.split("\n").map((s) => s.trim()).filter(Boolean).map((s) => [s.slice(0, s.indexOf("=")), s.slice(s.indexOf("=") + 1)])),
      timeout_seconds: Number(timeout.value),
    };
    const result = await attempt(() => api("POST", "/api/mcp/servers", body), appliedNote);
    if (result) app.setTab("mcp");
  };
  return h(
    "div",
    { class: "box", style: "margin-top:16px" },
    h("h3", {}, "Add a server"),
    h("div", { class: "form" }, field("name", name), field("command", command), field("args", args), field("env", env), field("timeout (s)", timeout)),
    h("div", { style: "margin-top:10px" }, h("button", { class: "primary", onclick: submit }, "Add and connect")),
  );
}

export const settings = {
  async render(container, app, alive) {
    const panel = panelIn(container);
    const data = await attempt(() => api("GET", "/api/settings"));
    if (!alive() || !data) return;
    const mode = h("select", {}, ["safe", "auto"].map((v) => h("option", { value: v, selected: v === data.agent.mode ? "selected" : null }, v)));
    const model = h("input", { type: "text", value: data.model.name });
    const skillsOn = h("input", { type: "checkbox", checked: data.skills.enabled });
    const dirs = h("input", { type: "text", value: data.skills.dirs.join(", ") });
    const suite = h("input", { type: "text", value: data.market.gate_suite });
    const tokens = h("input", { type: "number", step: "0.05", min: "0", value: data.market.gate_max_token_increase, style: "width:100px" });
    const save = async () => {
      const body = {
        mode: mode.value,
        model: model.value.trim(),
        skills_enabled: skillsOn.checked,
        skill_dirs: dirs.value.split(",").map((s) => s.trim()).filter(Boolean),
        gate_suite: suite.value.trim(),
        gate_max_token_increase: Number(tokens.value),
      };
      const result = await attempt(() => api("PUT", "/api/settings", body), appliedNote);
      if (result) app.refreshStatus();
    };
    replace(
      panel,
      h("h2", {}, "Settings"),
      h("div", { class: "muted", style: "margin-bottom:12px" }, `Saved to ${data.path}. Comments in the file are not kept when the UI rewrites it.`),
      h("div", { class: "form" },
        field("default mode", mode),
        field("model", model),
        field("skills for new sessions", h("label", {}, skillsOn, " enabled")),
        field("skill directories", dirs),
        field("disabled skills", h("span", { class: "mono" }, data.skills.disabled.join(", ") || "none (toggle in Skills & Market)")),
        field("gate suite", suite),
        field("gate max token increase", tokens),
        field("OPENAI_API_KEY", h("span", { class: `pill ${data.secrets.openai_api_key_set ? "good" : "warn"}` }, data.secrets.openai_api_key_set ? "set in the environment or .env" : "not set: add it to .env")),
      ),
      h("div", { style: "margin-top:14px" }, h("button", { class: "primary", onclick: save }, "Save settings")),
      h("h3", {}, "Workspace"),
      h("div", { class: "form" }, field("workspace", h("span", { class: "mono" }, data.agent.workspace)), field("policy", h("span", { class: "mono" }, data.agent.policy)), field("state", h("span", { class: "mono" }, data.agent.state))),
      h("div", { class: "muted", style: "margin-top:12px" }, "Marketplaces are edited under Skills & Market, servers under MCP. Secrets never go to agent.toml; keep them in .env."),
    );
  },
  onMessage: rerenderWhenVisible((m) => m.kind === "config_applied"),
};
