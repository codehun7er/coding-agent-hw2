import { markdown } from "./markdown.js";
import { api, attempt, debounce, h, number, pretty, replace, statusPill, table, time } from "./lib.js";

function panelIn(container) {
  const panel = h("div", { class: "panel" });
  replace(container, panel);
  return panel;
}

function needSession(panel, app) {
  if (app.state.sessionId) return false;
  replace(panel, h("div", { class: "empty" }, "Pick a session on the left first."));
  return true;
}

function metric(label, value, hint) {
  return h("div", { class: "metric" }, h("div", { class: "metric-value" }, value), h("div", { class: "metric-label" }, label), hint ? h("div", { class: "metric-hint" }, hint) : null);
}

function tokens(usage, key) {
  if (!usage || usage.coverage === "unknown" || usage[key] === null || usage[key] === undefined) return "unknown";
  return `${number(usage[key])}${usage.lower_bound ? "+" : ""}`;
}

function coveragePill(usage) {
  const coverage = (usage && usage.coverage) || "unknown";
  const tone = { complete: "good", partial: "warn", unknown: "bad" }[coverage] || "";
  return h("span", { class: `pill ${tone}`, title: coverage === "partial" ? "some requests reported no usage; totals are lower bounds" : "" }, coverage);
}

function sum(counter) {
  return Object.values(counter || {}).reduce((a, b) => a + b, 0);
}

export const stats = {
  async render(container, app, alive) {
    const panel = panelIn(container);
    if (needSession(panel, app)) return;
    const data = await attempt(() => api("GET", `/api/sessions/${app.state.sessionId}/stats`));
    if (!alive() || !data) return;
    const totals = data.totals;
    const agent = totals.agent_usage;
    const cached = agent.cached_input_tokens === null ? "cached unknown" : `${agent.cached_complete ? "" : "at least "}${number(agent.cached_input_tokens)} cached`;
    replace(
      panel,
      h("div", { class: "page-head" }, h("h2", {}, "Statistics"), h("span", { class: "page-sub mono" }, app.state.sessionId)),
      h("section", { class: "section" },
        h("div", { class: "section-title" }, "Session"),
        h("div", { class: "metrics" },
          metric("runs", totals.runs.length),
          metric("model requests", number(agent.responses)),
          metric("input tokens", tokens(agent, "input_tokens"), cached),
          metric("output tokens", tokens(agent, "output_tokens")),
          metric("usage coverage", coveragePill(agent)),
          metric("tool calls", sum(totals.tool_calls)),
          metric("MCP calls", sum(totals.mcp_calls)),
          metric("skill loads", sum(totals.skill_loads)),
          metric("errors", sum(totals.tool_errors) + sum(totals.mcp_errors)),
          metric("denials", sum(totals.policy_denials)))),
      h("section", { class: "section" },
        h("div", { class: "section-title" }, `Runs · ${data.runs.length}`),
        h("div", { class: "rows" }, data.runs.map(runRow))),
      totals.doctor_usage.responses ? h("div", { class: "muted" }, `Doctor review usage, kept apart from the agent: ${number(totals.doctor_usage.responses)} requests`) : null,
      h("details", { class: "section raw" }, h("summary", {}, "Text report"), h("pre", { class: "block" }, data.text)),
    );
  },
  onMessage(message, app, visible) {
    if (visible && message.kind === "turn" && message.data.session_id === app.state.sessionId) refreshLater(app);
  },
};

const refreshLater = debounce((app) => app.setTab(app.state.tab), 400);

export const doctor = {
  async render(container, app, alive) {
    const panel = panelIn(container);
    const findings = h("div", {});
    const review = h("input", { type: "checkbox" });
    const run = async () => {
      if (!app.state.sessionId) return replace(findings, h("div", { class: "muted" }, "Pick a session first."));
      replace(findings, h("div", { class: "muted" }, review.checked ? "Running rules and the model review…" : "Running rules…"));
      const path = `/api/sessions/${app.state.sessionId}/doctor`;
      const data = await attempt(() => (review.checked ? api("POST", `${path}/review`) : api("GET", path)));
      if (data) replace(findings, reportView(data.report));
    };
    const updates = h("div", {}, h("div", { class: "muted" }, "Loading…"));
    replace(
      panel,
      h("h2", {}, "Doctor"),
      h("div", { class: "inline" },
        h("button", { class: "primary", onclick: run }, `Examine ${app.state.sessionId || "session"}`),
        h("label", {}, review, " with model review (one model call, journaled as doctor)")),
      findings,
      h("h3", {}, "Skill updates and gate decisions"),
      updates,
    );
    if (app.state.sessionId) run();
    const [data, skillData] = await Promise.all([attempt(() => api("GET", "/api/market/updates")), attempt(() => api("GET", "/api/skills"))]);
    if (!alive() || !data) return;
    replace(updates, updatesView(data, skillData, app));
  },
  onMessage: () => {},
};

function reportView(report) {
  return h(
    "div",
    {},
    table(
      ["run", "status", "#requests", "coverage", "#workspace", "#mcp", "#skills", "#errors", "#denials"],
      report.runs.map((run) =>
        h("tr", {},
          h("td", { class: "mono" }, run.run_id),
          h("td", {}, statusPill(run.status)),
          h("td", { class: "num" }, run.model_requests),
          h("td", {}, coveragePill(run.usage)),
          h("td", { class: "num" }, run.tool_calls.workspace),
          h("td", { class: "num" }, run.tool_calls.mcp),
          h("td", { class: "num" }, run.tool_calls.skill_loads),
          h("td", { class: "num" }, run.errors),
          h("td", { class: "num" }, run.denials))),
    ),
    h("h3", {}, `Findings (${report.findings.length})`),
    report.findings.length
      ? report.findings.map((f) =>
          h("div", { class: `finding ${f.severity}` },
            h("strong", {}, f.kind), " ", h("span", { class: "muted mono" }, `${f.run_id} · ${f.event_ids.join(", ")}`),
            h("div", {}, f.interpretation),
            h("div", {}, h("em", {}, "Suggestion: "), f.suggestion),
            Object.keys(f.counts).length ? h("div", { class: "muted mono" }, Object.entries(f.counts).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join("  ")) : null))
      : h("div", { class: "muted" }, "No findings."),
    report.limitations.length ? [h("h3", {}, "Limitations"), h("ul", {}, report.limitations.map((l) => h("li", {}, l)))] : null,
    report.narrative ? [h("h3", {}, "Model review"), h("pre", { class: "block" }, report.narrative)] : null,
  );
}

function updatesView(data, skillData, app) {
  const withHistory = (skillData ? skillData.skills : []).filter((s) => s.installed && s.installed.history.length);
  return h(
    "div",
    {},
    data.history.length
      ? table(["time", "event", "skill", "versions", "outcome / reason"], data.history.map((item) => {
          const row = historyRow(item);
          return h("tr", {},
            h("td", {}, time(row.time)),
            h("td", {}, row.event),
            h("td", {}, row.skill),
            h("td", { class: "mono" }, row.versions),
            h("td", {}, row.outcome ? statusPill(row.outcome) : null, " ", row.reason));
        }))
      : h("div", { class: "muted" }, "No update events yet."),
    withHistory.length
      ? h("div", { class: "inline", style: "margin-top:10px" }, "Roll back:", withHistory.map((s) =>
          h("button", { class: "small", onclick: () => attempt(() => api("POST", `/api/skills/${encodeURIComponent(s.name)}/rollback`), (r) => `${r.name} is back at ${r.version}`).then(() => app.setTab("doctor")) }, `${s.name} ${s.version}`)))
      : null,
    h("h3", {}, "Gate runs"),
    gateRuns(data.gates),
  );
}

export function historyRow(item) {
  const from = item.old_version || item.from_version || item.replaced || "";
  const to = item.new_version || item.to_version || item.version || "";
  return {
    time: item.time,
    event: item.type.replaceAll("_", " "),
    skill: item.name,
    versions: to ? `${from}${from ? " → " : ""}${to}` : from,
    outcome: item.outcome || null,
    reason: item.reason || "",
  };
}

export function gateRuns(gates) {
  if (!gates.length) return h("div", { class: "muted" }, "No gate runs on disk.");
  return gates.map((gate) =>
    h("details", { class: "box", style: "margin-bottom:8px" },
      h("summary", {}, h("strong", {}, gate.label), " ", gate.decision ? statusPill(gate.decision.accept ? "accepted" : "rejected") : null),
      gate.decision_md ? h("div", { class: "doc" }, markdown(gate.decision_md)) : null,
      gate.summary_md ? h("details", {}, h("summary", {}, "summary.md"), h("div", { class: "doc" }, markdown(gate.summary_md))) : null,
      gate.summary ? h("details", {}, h("summary", {}, "summary.json"), h("pre", { class: "block" }, pretty(gate.summary))) : null));
}

export const evals = {
  async render(container, app, alive) {
    const panel = panelIn(container);
    const [data, updates] = await Promise.all([attempt(() => api("GET", "/api/evals")), attempt(() => api("GET", "/api/market/updates"))]);
    if (!alive() || !data) return;
    evals.log = h("pre", { class: "block" }, data.job ? data.job.lines.join("\n") : "");
    evals.jobBox = h("div", {}, jobView(data.job));
    const detail = h("div", {});
    replace(
      panel,
      h("h2", {}, "Evaluations"),
      h("div", { class: "grid" }, launchBox(data.suite), h("div", { class: "box" }, h("h3", {}, "Current job"), evals.jobBox, evals.log)),
      h("h3", {}, "Results"),
      data.results.length
        ? table(["name", "#trials", "summary", "modified", ""], data.results.map((r) =>
            h("tr", {}, h("td", { class: "mono" }, r.name), h("td", { class: "num" }, r.trials), h("td", {}, r.has_summary ? "yes" : "no"), h("td", {}, time(r.modified)),
              h("td", {}, h("button", { class: "small", onclick: () => showResult(detail, r.name) }, "Show")))))
        : h("div", { class: "muted" }, "No results yet."),
      detail,
      h("h3", {}, "Skill version comparisons (gate runs)"),
      gateRuns(updates ? updates.gates : []),
    );
  },
  onMessage(message, app, visible) {
    if (!visible || !evals.log) return;
    if (message.kind === "eval_progress") {
      evals.log.textContent += `${evals.log.textContent ? "\n" : ""}${message.data.line}`;
      evals.log.scrollTop = evals.log.scrollHeight;
    }
    if (message.kind === "eval_started") {
      evals.log.textContent = "";
      replace(evals.jobBox, jobView(message.data));
    }
    if (message.kind === "eval_finished") refreshLater(app);
  },
};

function launchBox(suite) {
  if (!suite) return h("div", { class: "box" }, h("h3", {}, "Run"), h("div", { class: "muted" }, "No eval suite found at the gate_suite path in Settings."));
  const boxes = suite.cases.map((id) => h("input", { type: "checkbox", value: id, checked: true }));
  const trials = h("input", { type: "number", min: "1", max: "20", value: suite.trials, style: "width:80px" });
  const fresh = h("input", { type: "checkbox" });
  const run = () => {
    const cases = boxes.filter((b) => b.checked).map((b) => b.value);
    if (!confirm(`Run ${cases.length} cases × ${trials.value} trials × ${suite.variants.length} variants with ${suite.model}? This makes real model calls.`)) return;
    attempt(() => api("POST", "/api/evals/run", { cases, trials: Number(trials.value), fresh: fresh.checked }), "Evaluation started");
  };
  return h(
    "div",
    { class: "box" },
    h("h3", {}, `Run suite ${suite.name}`),
    h("div", { class: "muted" }, suite.hypothesis),
    h("div", { class: "inline", style: "margin:8px 0" }, suite.variants.map((v) => h("span", { class: "pill info" }, v.describe))),
    h("div", { style: "display:grid;gap:2px" }, boxes.map((box, i) => h("label", { class: "mono" }, box, ` ${suite.cases[i]}`))),
    h("div", { class: "inline", style: "margin-top:8px" }, "trials", trials, h("label", {}, fresh, " fresh (move old results aside)"), h("button", { class: "primary", onclick: run }, "Run A/B")),
  );
}

function jobView(job) {
  if (!job) return h("div", { class: "muted" }, "No evaluation started from this UI yet.");
  return h(
    "div",
    { class: "inline" },
    statusPill(job.state === "running" ? "working" : job.state),
    h("span", {}, `${job.kind}: ${job.label}`),
    job.error ? h("span", { class: "pill bad" }, job.error) : null,
    job.result && job.result.reason ? h("span", {}, `${job.result.accept ? "accepted" : "rejected"}: ${job.result.reason}`) : null,
  );
}

async function showResult(box, name) {
  const data = await attempt(() => api("GET", `/api/evals/results/${encodeURIComponent(name)}`));
  if (!data) return;
  replace(
    box,
    h("h3", {}, name),
    data.summary_md ? h("div", { class: "doc" }, markdown(data.summary_md)) : h("div", { class: "muted" }, "No summary.md yet."),
    data.summary ? h("details", {}, h("summary", {}, "summary.json"), h("pre", { class: "block" }, pretty(data.summary))) : null,
  );
}

function runRow(run) {
  const usage = run.usage;
  const groups = [["Tools", run.tool_calls], ["MCP", run.mcp_calls], ["Skills", run.skill_loads]].filter(([, counter]) => Object.keys(counter || {}).length);
  return h(
    "div",
    { class: "run-row" },
    h("div", { class: "run-row-head" },
      h("span", { class: "mono run-id" }, run.run_id),
      statusPill(run.status),
      usage.coverage === "complete" ? null : coveragePill(usage),
      h("span", { class: "run-meta" },
        `${number(usage.responses)} ${usage.responses === 1 ? "request" : "requests"} · ${tokens(usage, "input_tokens")} in · ${tokens(usage, "output_tokens")} out`,
        run.errors ? h("span", { class: "bad-text" }, ` · ${run.errors} errors`) : null,
        run.denials ? h("span", { class: "warn-text" }, ` · ${run.denials} denials`) : null)),
    groups.length
      ? h("div", { class: "run-row-body" }, groups.map(([label, counter]) => h("div", { class: "chip-line" }, h("span", { class: "chip-label" }, label), counts(counter))))
      : null,
  );
}

function counts(byName) {
  return Object.entries(byName).map(([name, count]) => h("span", { class: "chip" }, name, count > 1 ? h("span", { class: "chip-count" }, `×${count}`) : null));
}
