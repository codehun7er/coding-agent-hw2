import { icon } from "./icons.js";
import { api, attempt, debounce, h, replace, since, statusPill, toast } from "./lib.js";
import * as dialog from "./dialog.js";
import * as insight from "./insight.js";
import * as manage from "./manage.js";
import { nextLink } from "./timeline.js";

const TABS = [
  { id: "dialog", label: "Dialog", panel: dialog },
  { id: "skills", label: "Skills & Market", panel: manage.skills },
  { id: "mcp", label: "MCP", panel: manage.mcp },
  { id: "stats", label: "Stats", panel: insight.stats },
  { id: "doctor", label: "Doctor", panel: insight.doctor },
  { id: "evals", label: "Evals", panel: insight.evals },
  { id: "settings", label: "Settings", panel: manage.settings },
];

const app = {
  state: {
    tab: localStorage.getItem("codeagent.tab") || "dialog",
    sessionId: localStorage.getItem("codeagent.session") || null,
    sessions: [],
    status: { activity: "starting" },
    link: "connecting",
  },
  async refreshSessions() {
    const sessions = await attempt(() => api("GET", "/api/sessions"));
    if (sessions) {
      app.state.sessions = sessions;
      if (app.state.sessionId && !sessions.some((item) => item.id === app.state.sessionId)) app.state.sessionId = null;
      renderSessions();
    }
  },
  async refreshStatus() {
    const status = await attempt(() => api("GET", "/api/status"));
    if (status) {
      app.state.status = status;
      renderStatus();
    }
  },
  selectSession(id) {
    app.state.sessionId = id;
    localStorage.setItem("codeagent.session", id || "");
    renderSessions();
    renderPanel();
  },
  setTab(id) {
    app.state.tab = id;
    localStorage.setItem("codeagent.tab", id);
    renderTabs();
    renderPanel();
  },
  currentSession() {
    return app.state.sessions.find((item) => item.id === app.state.sessionId) || null;
  },
  busy() {
    return app.state.status.activity === "working";
  },
};

function currentTab() {
  return TABS.find((tab) => tab.id === app.state.tab) || TABS[0];
}

function renderTabs() {
  replace(
    document.getElementById("tabs"),
    TABS.map((tab) =>
      h(
        "button",
        { class: tab.id === app.state.tab ? "active" : "", "aria-current": tab.id === app.state.tab ? "page" : null, onclick: () => app.setTab(tab.id) },
        icon(tab.id),
        h("span", {}, tab.label),
      ),
    ),
  );
}

function renderStatus() {
  const status = app.state.status;
  const working = status.activity === "working";
  const live = app.state.link === "live";
  replace(
    document.getElementById("status"),
    h("div", { class: "foot-row" }, h("span", { class: `dot ${working ? "info working" : status.activity === "idle" ? "good" : "warn"}` }), working ? `${status.action} in ${status.session_id}` : status.activity),
    status.eval && status.eval.state === "running" ? h("div", { class: "foot-row" }, h("span", { class: "dot info working" }), "eval running") : null,
    h("div", { class: "foot-row mono" }, status.model || "model from OPENAI_MODEL"),
    h(
      "div",
      { class: "foot-row" },
      h("span", { class: `dot ${status.openai_api_key_set ? "good" : "warn"}` }),
      status.openai_api_key_set ? "API key set" : "OPENAI_API_KEY missing",
      h("span", { class: "foot-spacer" }),
      h("span", { class: `dot ${live ? "good" : "bad"}` }),
      live ? "live" : "offline",
    ),
  );
}

function renderSessions() {
  const list = document.getElementById("session-list");
  if (!app.state.sessions.length) {
    replace(list, h("div", { class: "empty small" }, "No sessions yet. Start one above."));
    return;
  }
  replace(
    list,
    app.state.sessions.map((session) =>
      h(
        "button",
        {
          class: `session-item ${session.id === app.state.sessionId ? "active" : ""}`,
          onclick: () => app.selectSession(session.id),
          title: session.id,
        },
        h("span", { class: "session-title" }, session.title || "New session"),
        h(
          "span",
          { class: "session-meta" },
          statusPill(session.last_status),
          h("span", {}, `${session.mode}${session.skills_enabled ? "" : ", no skills"}`),
          h("span", {}, `${session.run_count} ${session.run_count === 1 ? "run" : "runs"}`),
          h("span", { class: "session-time" }, since(session.created_at)),
        ),
      ),
    ),
  );
}

let renderToken = 0;

async function renderPanel() {
  const token = ++renderToken;
  const main = document.getElementById("main");
  const container = h("div", { class: "dialog" });
  replace(main, container);
  await currentTab().panel.render(container, app, () => token === renderToken);
}

const refreshSessionsSoon = debounce(() => app.refreshSessions(), 300);

function onMessage(kind, data) {
  const message = { kind, data };
  if (kind === "activity") {
    app.state.status = { ...app.state.status, ...data };
    renderStatus();
  }
  if (kind === "turn" || kind === "failure") refreshSessionsSoon();
  if (kind === "failure") toast(`Run stopped with an error: ${data.error}`, "bad");
  if (kind === "event" && data.type === "user_message") refreshSessionsSoon();
  if (kind === "system") systemNotice(data);
  if (kind === "eval_started" || kind === "eval_finished") app.refreshStatus();
  if (kind === "config_applied") app.refreshStatus();
  for (const tab of TABS) tab.panel.onMessage?.(message, app, tab.id === app.state.tab);
}

function systemNotice(notice) {
  const data = notice.data || {};
  const text = {
    market_notice: data.message,
    skill_updated: `skill ${data.name} updated ${data.old_version} → ${data.new_version}`,
    update_candidate: `update candidate ${data.name} ${data.new_version}: evaluating`,
    update_decided: `update ${data.name} ${data.new_version}: ${data.outcome} (${data.reason || ""})`,
    skill_rolled_back: `skill ${data.name} rolled back to ${data.to_version}`,
    skill_installed: `installed ${data.name} ${data.version}`,
    market_error: `market error (${data.source || data.stage}): ${data.error}`,
  }[notice.type];
  if (text) toast(text, notice.type === "market_error" ? "bad" : "");
}

function connect() {
  const source = new EventSource("/api/stream");
  const kinds = ["hello", "event", "turn", "failure", "activity", "system", "config_applied", "mcp_changed", "eval_started", "eval_progress", "eval_finished"];
  for (const kind of kinds) {
    source.addEventListener(kind, (event) => {
      const data = JSON.parse(event.data);
      if (kind === "hello") {
        app.state.status = { ...app.state.status, ...data };
        renderStatus();
        return;
      }
      onMessage(kind, data);
    });
  }
  const signal = (name) => {
    const next = nextLink(app.state.link, name);
    app.state.link = next.state;
    renderStatus();
    if (name === "open") app.refreshStatus();
    if (next.resync) {
      refreshSessionsSoon();
      onMessage("reconnected", {});
    }
  };
  source.onerror = () => signal("error");
  source.onopen = () => signal("open");
}

document.getElementById("new-session").addEventListener("submit", async (event) => {
  event.preventDefault();
  const mode = document.getElementById("new-mode").value;
  const skills = document.getElementById("new-skills").checked;
  const session = await attempt(() => api("POST", "/api/sessions", { mode, skills_enabled: skills }));
  if (session) {
    await app.refreshSessions();
    app.selectSession(session.id);
    app.setTab("dialog");
  }
});

async function start() {
  renderTabs();
  connect();
  await Promise.all([app.refreshStatus(), app.refreshSessions()]);
  const mode = document.getElementById("new-mode");
  if (app.state.status.default_mode) mode.value = app.state.status.default_mode;
  document.getElementById("new-skills").checked = app.state.status.skills_enabled !== false;
  renderPanel();
}

start();
