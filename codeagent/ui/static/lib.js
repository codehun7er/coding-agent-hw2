export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export async function api(method, path, body) {
  const options = { method, headers: { "X-Codeagent": "1" } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const text = await response.text();
  const data = text ? JSON.parse(text) : null;
  if (!response.ok) {
    const detail = data && (data.error || (Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : data.detail));
    throw new ApiError(response.status, detail || response.statusText);
  }
  return data;
}

export function h(tag, attributes, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) element.addEventListener(key.slice(2), value);
    else if (key === "class") element.className = value;
    else if (key === "value") element.value = value;
    else if (key === "checked") element.checked = Boolean(value);
    else element.setAttribute(key, value === true ? "" : value);
  }
  append(element, children);
  return element;
}

function append(element, children) {
  for (const child of children) {
    if (child === undefined || child === null || child === false) continue;
    if (Array.isArray(child)) append(element, child);
    else element.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

export function replace(element, ...children) {
  element.replaceChildren();
  append(element, children);
  return element;
}

/** Text with soft line-break points after "/", "_", "-" and "." so long identifiers wrap at readable places. */
export function breakable(text) {
  return String(text ?? "").split(/(?<=[/_.-])/).flatMap((part, index) => (index ? [h("wbr"), part] : [part]));
}

export function toast(text, tone = "") {
  const box = document.getElementById("toasts");
  const item = h("div", { class: `toast ${tone}` }, text);
  box.append(item);
  setTimeout(() => item.remove(), tone === "bad" ? 9000 : 5000);
}

export async function attempt(work, success) {
  try {
    const result = await work();
    if (success) toast(typeof success === "function" ? success(result) : success);
    return result;
  } catch (error) {
    toast(error.message || String(error), "bad");
    return undefined;
  }
}

export function pretty(value) {
  if (value === undefined || value === null) return "";
  if (typeof value === "string") {
    try {
      return JSON.stringify(JSON.parse(value), null, 2);
    } catch {
      return value;
    }
  }
  return JSON.stringify(value, null, 2);
}

export function short(value, limit = 160) {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text && text.length > limit ? `${text.slice(0, limit)}…` : text || "";
}

export function time(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

/** Short age of a timestamp for lists, such as "5m ago"; older than a week falls back to the date. */
export function since(iso) {
  const date = new Date(iso);
  if (!iso || Number.isNaN(date.getTime())) return "";
  const seconds = Math.max(0, (Date.now() - date.getTime()) / 1000);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  if (seconds < 604800) return `${Math.floor(seconds / 86400)}d ago`;
  return date.toLocaleDateString();
}

export function number(value) {
  return value === null || value === undefined ? "—" : Number(value).toLocaleString();
}

export const TONES = {
  completed: "good",
  ready: "good",
  awaiting_approval: "warn",
  approval: "warn",
  uncertain: "bad",
  interrupted: "bad",
  blocked: "bad",
  cut_short: "bad",
  failed: "bad",
  exhausted: "bad",
  running: "info",
  working: "info working",
  finished: "good",
  accepted: "good",
  rejected: "bad",
  announced: "info",
  invalid_package: "bad",
  updated: "good",
  pending_eval: "warn",
  gate_error: "bad",
  rolled_back: "warn",
  stale: "warn",
  cancelled: "",
  starting: "info",
  stopped: "",
  disabled: "",
  mcp_off: "warn",
};

export function statusPill(status) {
  return h("span", { class: `pill ${TONES[status] || ""}` }, (status || "new").replaceAll("_", " "));
}

export function table(headers, rows) {
  return h(
    "table",
    {},
    h("thead", {}, h("tr", {}, headers.map((label) => h("th", { class: label.startsWith("#") ? "num" : "" }, label.replace(/^#/, ""))))),
    h("tbody", {}, rows),
  );
}

export function field(label, control) {
  return [h("label", {}, label), control];
}

export function debounce(work, wait = 250) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => work(...args), wait);
  };
}
