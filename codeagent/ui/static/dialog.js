import { icon } from "./icons.js";
import { api, attempt, h, pretty, replace, short, statusPill } from "./lib.js";
import { markdown } from "./markdown.js";
import { SessionFeed } from "./timeline.js";

const MARKET = new Set(["market_check", "market_notice", "market_error", "skill_updated", "skill_installed", "update_candidate", "update_decided", "skill_rolled_back", "gate_progress"]);

const view = { feed: new SessionFeed(), scroller: null, timeline: null, cards: null, composer: null, head: null, showAll: false, app: null, load: "idle" };

export async function render(container, app, alive) {
  view.app = app;
  view.timeline = null;
  view.load = "loading";
  view.feed.begin(app.state.sessionId);
  const sessionId = view.feed.sessionId;
  if (!sessionId) {
    replace(container, h("div", { class: "empty" }, "Pick a session on the left or start a new one."));
    return;
  }
  const [detail, history] = await fetchSession(sessionId);
  if (!alive()) return;
  if (!detail || !history) {
    const reconnectedMeanwhile = view.load === "resync_pending";
    view.load = "failed";
    if (reconnectedMeanwhile) return app.setTab("dialog");
    replace(container, h("div", { class: "empty" }, "Could not load this session. It reloads when the connection returns."));
    return;
  }
  view.head = h("div", { class: "dialog-head" });
  view.timeline = h("div", { class: "column timeline", role: "log", "aria-live": "polite" });
  view.scroller = h("div", { class: "scroller" }, view.timeline);
  view.cards = h("div", {});
  view.composer = composer();
  replace(container, view.head, view.scroller, h("div", { class: "dock" }, h("div", { class: "column" }, view.cards, view.composer)));
  view.feed.load(sessionId, history);
  drawTimeline();
  showDetail(detail);
  const missed = view.load === "resync_pending";
  view.load = "ready";
  if (missed) resync();
}

export function onMessage(message, app, visible) {
  if (!visible) return;
  const data = message.data;
  if (message.kind === "reconnected") return reconnected();
  if (message.kind === "event" && view.feed.receive(data) && view.timeline) appendEvent(data);
  const ours = data && data.session_id === view.feed.sessionId;
  if ((message.kind === "turn" || message.kind === "failure") && ours) refreshDetail();
  if (message.kind === "activity") refreshDetail();
}

function fetchSession(sessionId) {
  return Promise.all([
    attempt(() => api("GET", `/api/sessions/${sessionId}`)),
    attempt(() => api("GET", `/api/sessions/${sessionId}/events`)),
  ]);
}

function reconnected() {
  if (view.load === "failed") return view.app.setTab("dialog");
  if (view.load === "loading") {
    view.load = "resync_pending";
    return;
  }
  return resync();
}

async function resync() {
  const sessionId = view.feed.sessionId;
  if (!sessionId || !view.timeline) return;
  const [detail, history] = await fetchSession(sessionId);
  if (!history || !view.feed.load(sessionId, history)) return;
  drawTimeline();
  if (detail) showDetail(detail);
}

function appendEvent(event) {
  const item = itemFor(event);
  if (item) appendItem(item);
}

function itemFor(event) {
  const item = describe(event);
  if (item && event.time) item.dataset.time = event.time;
  return item;
}

function appendItem(item) {
  view.timeline.querySelector(":scope > .empty")?.remove();
  const scroller = view.scroller;
  const atBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
  place(item);
  if (atBottom) scroller.scrollTop = scroller.scrollHeight;
}

function place(item) {
  const last = view.timeline.lastElementChild;
  const openGroup = last && last.classList.contains("work") ? last : null;
  if (!item.classList.contains("line")) {
    if (openGroup && item.classList.contains("message") && !openGroup.classList.contains("single") && !openGroup.querySelector(".line.error")) openGroup.open = false;
    return view.timeline.append(item);
  }
  const group = openGroup || view.timeline.appendChild(workGroup());
  group.querySelector(".work-rows").append(item);
  summarize(group);
}

function workGroup() {
  return h("details", { class: "work", open: true }, h("summary", {}, h("span", { class: "work-label" }), icon("chevron")), h("div", { class: "work-rows" }));
}

function summarize(group) {
  const rows = group.querySelectorAll(".work-rows > .line");
  const single = rows.length < 2;
  group.classList.toggle("single", single);
  if (single) group.open = true;
  const times = [...rows].map((row) => Date.parse(row.dataset.time)).filter((value) => !Number.isNaN(value));
  const seconds = times.length > 1 ? Math.round((Math.max(...times) - Math.min(...times)) / 1000) : 0;
  const duration = seconds >= 60 ? `${Math.floor(seconds / 60)}m ${seconds % 60}s` : `${seconds}s`;
  replace(group.querySelector(".work-label"), `Worked for ${duration}`, h("span", { class: "work-count" }, ` · ${rows.length} steps`));
}

async function refreshDetail() {
  const sessionId = view.feed.sessionId;
  if (!sessionId || !view.timeline) return;
  const detail = await attempt(() => api("GET", `/api/sessions/${sessionId}`));
  if (detail && detail.id === view.feed.sessionId) showDetail(detail);
}

function drawTimeline() {
  replace(view.timeline);
  for (const item of view.feed.events.map(itemFor).filter(Boolean)) place(item);
  if (!view.timeline.children.length) view.timeline.append(h("div", { class: "empty" }, "Say what you want done."));
  view.scroller.scrollTop = view.scroller.scrollHeight;
}

function showDetail(detail) {
  replace(
    view.head,
    h("span", { class: "title" }, detail.title || "New session"),
    statusPill(detail.attention),
    h("span", { class: "head-meta" }, `${detail.mode} mode · ${detail.skills_enabled ? "skills on" : "skills off"} · `, h("span", { class: "mono" }, detail.id)),
    h("span", { class: "spacer" }),
    h("label", { class: "muted" }, h("input", { type: "checkbox", checked: view.showAll, onchange: (e) => { view.showAll = e.target.checked; drawTimeline(); } }), " all events"),
    h("button", { class: "small", onclick: showTools }, "offered tools"),
  );
  const scroller = view.scroller;
  const atBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
  replace(view.cards, card(detail));
  if (atBottom) scroller.scrollTop = scroller.scrollHeight;
  const ready = detail.attention === "ready" && !view.app.busy();
  for (const control of view.composer.querySelectorAll("textarea, button")) control.disabled = !ready;
}

async function showTools() {
  const result = await attempt(() => api("GET", `/api/sessions/${view.feed.sessionId}/tools`));
  if (result) appendItem(line("run", "tools", result.tools.join(", ")));
}

function composer() {
  const input = h("textarea", { placeholder: "Ask the agent to do something", rows: 2, "aria-label": "Message" });
  const send = async () => {
    const text = input.value.trim();
    if (!text) return;
    const sent = await attempt(() => api("POST", `/api/sessions/${view.feed.sessionId}/messages`, { text }));
    if (sent) input.value = "";
  };
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      send();
    }
  });
  return h(
    "div",
    { class: "composer" },
    input,
    h("div", { class: "composer-foot" }, h("span", { class: "hint" }, "Enter sends · Shift+Enter adds a line"), h("button", { class: "send", onclick: send, "aria-label": "Send", title: "Send" }, icon("send"))),
  );
}

function card(detail) {
  const runId = detail.runs.length ? detail.runs[detail.runs.length - 1].id : null;
  const last = detail.runs[detail.runs.length - 1];
  const act = (path, body) => attempt(() => api("POST", `/api/sessions/${detail.id}/runs/${runId}/${path}`, body || {}));
  switch (detail.attention) {
    case "working":
      return h("div", { class: "card" }, h("h4", {}, "The agent is working…"), h("span", { class: "muted" }, "Events appear above as they happen."));
    case "approval":
      return approvalCard(detail.pending, act);
    case "interrupted":
      return interruptionCard(detail.id, runId, act);
    case "blocked":
      return h(
        "div",
        { class: "card attention bad" },
        h("h4", {}, `Run ${runId} is blocked`),
        h("div", {}, last.note),
        h("div", { class: "actions" },
          h("button", { class: "primary", onclick: () => act("resume") }, "Resume (files put back)"),
          h("button", { class: "danger", onclick: () => act("abort", { reason: "the user abandoned the blocked run" }) }, "Abandon run")),
      );
    case "cut_short":
      return h(
        "div",
        { class: "card attention bad" },
        h("h4", {}, `Run ${runId} was cut short`),
        h("div", { class: "muted" }, "The process stopped while this run was in progress. Continue it from its saved state or stop it."),
        h("div", { class: "actions" },
          h("button", { class: "primary", onclick: () => act("resume") }, "Resume"),
          h("button", { class: "danger", onclick: () => act("abort", { reason: "stopped from the UI after a restart" }) }, "Abort")),
      );
    case "plan":
      return h(
        "div",
        { class: "card attention" },
        h("h4", {}, `Run ${runId} waits for a plan decision`),
        h("div", { class: "actions" }, h("button", { onclick: () => act("abort", { reason: "plan mode is not used in the UI" }) }, "Abort run")),
      );
    default:
      return null;
  }
}

function approvalCard(pending, act) {
  if (!pending) return null;
  const reason = h("input", { type: "text", class: "reason", placeholder: "Reason for the model if you deny", "aria-label": "Reason" });
  return h(
    "div",
    { class: "approval" },
    h("div", { class: "approval-head" },
      h("span", { class: "approval-label" }, icon("shield"), "Approval needed"),
      h("span", { class: "approval-title" }, pending.name)),
    argumentList(pending.arguments),
    h("div", { class: "approval-foot" },
      reason,
      h("button", { class: "decline", onclick: () => act("decision", { approve: false, reason: reason.value }) }, "Deny"),
      h("button", { class: "primary", onclick: () => act("decision", { approve: true, reason: reason.value }) }, "Approve")),
  );
}

function argumentList(args) {
  if (!args || typeof args !== "object" || Array.isArray(args)) return h("pre", { class: "approval-code" }, pretty(args));
  return h(
    "div",
    { class: "approval-args" },
    Object.entries(args).map(([key, value]) => {
      const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
      const long = text.includes("\n") || text.length > 90;
      return [h("span", { class: "arg-key" }, key), long ? h("pre", { class: "approval-code" }, text) : h("span", { class: "arg-value" }, text)];
    }),
  );
}

function interruptionCard(sessionId, runId, act) {
  const box = h("div", { class: "card attention bad" }, h("h4", {}, "Interrupted call: status uncertain"), h("span", { class: "muted" }, "Loading…"));
  api("GET", `/api/sessions/${sessionId}/runs/${runId}/interruption`).then(
    (info) => {
      const adopt = h("select", {}, h("option", { value: "" }, "files: choose"), h("option", { value: "true" }, "adopt: this call made the changes"), h("option", { value: "false" }, "disown: changes are external"));
      const hints = { retry: "run it again", fail: "mark it failed, continue", abort: "mark it failed, stop the run" };
      replace(
        box,
        h("h4", {}, `${info.call.name} was cut short; its outcome is unknown`),
        h("pre", { class: "mono" }, pretty(info.call.arguments)),
        info.drift_paths.length ? [h("div", {}, `Files changed since it started: ${info.drift_paths.join(", ")}`), h("pre", { class: "mono" }, info.drift)] : null,
        h("div", { class: "actions" },
          info.drift_paths.length ? adopt : null,
          info.options.map((option) =>
            h("button", {
              class: option === "retry" ? "primary" : option === "abort" ? "danger" : "",
              title: hints[option],
              onclick: () => {
                const chosen = adopt.value === "" ? null : adopt.value === "true";
                if (info.drift_paths.length && chosen === null) return alert("Choose whether to adopt or disown the changed files first.");
                act("resolution", { resolution: option, adopt: chosen });
              },
            }, `${option}: ${hints[option]}`))),
      );
    },
    (error) => replace(box, h("h4", {}, "Interrupted call"), h("div", {}, error.message)),
  );
  return box;
}

function runLine(runId, data) {
  if (data.status === "completed") return h("div", { class: "run-end" }, h("span", {}, `run ${runId} completed`));
  if (data.status === "awaiting_approval") return view.showAll ? line("policy", "pause", "Waiting for approval", runId) : null;
  return line("error", "alert", `Run ${data.status.replaceAll("_", " ")}`, `${runId}${data.note ? ` · ${data.note}` : ""}`);
}

function line(tone, iconName, title, detail, extra) {
  const text = detail === undefined || detail === null ? "" : String(detail);
  return h(
    "div",
    { class: `line ${tone}` },
    icon(iconName),
    h("div", { class: "line-body" },
      h("span", { class: "line-title" }, title),
      text ? h("span", { class: "line-detail", title: text }, text) : null,
      extra || null),
  );
}

function expandable(content) {
  return h("details", { class: "line-more" }, h("summary", {}, "output"), h("pre", {}, pretty(content)));
}

function counted(n, word) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function describe(event) {
  const data = event.data || {};
  switch (event.type) {
    case "user_message":
      return h("div", { class: "bubble user" }, data.text);
    case "assistant_message":
      return h("div", { class: "message agent" }, markdown(data.text));
    case "skills_discovered": {
      const names = (data.skills || []).map((s) => `${s.name}@${s.version}`).join(", ") || "none";
      const off = data.disabled && data.disabled.length ? ` · disabled: ${data.disabled.join(", ")}` : "";
      return line("skill", "skills", `Found ${counted(data.count, "skill")}`, `${names}${off}`);
    }
    case "skill_loaded":
      return line("skill", "skills", "Loaded skill", `${data.name} v${data.version || "?"}`);
    case "skill_invalid":
      return line("error", "alert", "Invalid skill", `${data.path}: ${data.error}`);
    case "skill_warning":
      return line("policy", "alert", "Skill warning", data.error);
    case "tool_call":
      return data.server
        ? line("mcp", "mcp", `${data.server}/${data.tool}`, short(data.arguments))
        : line("tool", data.name.includes("file") ? "file" : "tool", data.name, short(data.arguments));
    case "tool_result":
      return line("ok", "check", `${data.server ? `${data.server}/${data.tool}` : data.name} finished`, data.truncated ? "output truncated" : "", expandable(data.result));
    case "tool_error":
      return line("error", "alert", `${data.name} failed`, data.error || short(data.result, 300));
    case "policy_denied":
      return line("policy", "shield", `Denied ${data.name}`, data.reason);
    case "approval_requested":
      return line("policy", "shield", "Approval needed", `${data.name} · ${data.effect}`);
    case "approval_decided":
      return line(data.approved ? "ok" : "policy", data.approved ? "check" : "shield", `${data.approved ? "Approved" : "Denied"} ${data.name}`, data.reason || "");
    case "mcp_status":
      return data.state === "ready"
        ? line("mcp", "mcp", `${data.server} ready`, `${data.transport} · ${data.tools.join(", ")}`)
        : line("error", "mcp", `${data.server} ${data.state}`, `${data.transport} · ${data.error || ""}`);
    case "mcp_connected":
      return line("mcp", "mcp", `${data.server} connected`, `${data.transport} · ${data.tools.join(", ")}`);
    case "mcp_error":
      return line("error", "mcp", `${data.server} error`, `${data.tool || data.stage || ""} ${data.error}`);
    case "mcp_tools_withheld":
      return line("policy", "mcp", "Tools not offered", Object.entries(data.tools).map(([n, r]) => `${n}: ${r}`).join("; "));
    case "run_started":
      return view.showAll ? line("run", "play", "Run started", event.run_id) : null;
    case "run_stopped":
      return runLine(event.run_id, data);
    case "model_error":
      return line("error", "alert", "Model error", data.error);
    case "budget_exhausted":
      return line("error", "alert", "Budget exhausted", data.counter);
    case "doctor_report":
      return line("run", "doctor", "Doctor review", `${counted(data.findings, "finding")} reviewed by the model`);
  }
  if (MARKET.has(event.type)) return line("market", "skills", event.type.replaceAll("_", " "), data.message || short(data));
  return view.showAll ? line("", "dot", event.type, short(data, 400)) : null;
}
