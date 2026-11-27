import { h } from "./lib.js";

const INLINE = /(`[^`\n]+`|\*\*[^*\n]+\*\*)/g;

/** Render the small markdown subset agents use (paragraphs, lists, headings, code, bold) as DOM nodes, never as HTML. */
export function markdown(text) {
  const nodes = [];
  const parts = String(text || "").split(/^```[^\n]*\n?/m);
  parts.forEach((part, index) => {
    if (index % 2 === 1) nodes.push(h("pre", { class: "code" }, part.replace(/\n$/, "")));
    else nodes.push(...blocks(part));
  });
  return nodes;
}

function blocks(text) {
  return text
    .split(/\n{2,}/)
    .map((block) => block.replace(/^\n+|\n+$/g, ""))
    .filter(Boolean)
    .flatMap(block);
}

function block(text) {
  const lines = text.split("\n");
  if (lines.every((line) => /^\s*[-*] /.test(line))) return h("ul", {}, lines.map((line) => h("li", {}, inline(line.replace(/^\s*[-*] /, "")))));
  if (lines.every((line) => /^\s*\d+[.)] /.test(line))) return h("ol", {}, lines.map((line) => h("li", {}, inline(line.replace(/^\s*\d+[.)] /, "")))));
  if (lines.length >= 2 && lines.every((line) => /^\s*\|.*\|\s*$/.test(line)) && /^[\s|:-]+$/.test(lines[1])) return grid(lines);
  const heading = /^(#{1,6}) (.*)$/.exec(lines[0]);
  if (heading && lines.length === 1) return h("p", { class: "heading" }, inline(heading[2]));
  if (heading) return [h("p", { class: "heading" }, inline(heading[2])), block(lines.slice(1).join("\n"))];
  return h("p", {}, lines.flatMap((line, index) => (index ? [h("br", {}), ...inline(line)] : inline(line))));
}

function cells(line) {
  return line.trim().replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim());
}

function grid(lines) {
  const numeric = (value) => /^[-+]?[\d.,]+%?$/.test(value);
  return h("div", { class: "md-table" }, h("table", {},
    h("thead", {}, h("tr", {}, cells(lines[0]).map((cell) => h("th", {}, inline(cell))))),
    h("tbody", {}, lines.slice(2).map((line) => h("tr", {}, cells(line).map((cell) => h("td", { class: numeric(cell) ? "num" : "" }, inline(cell))))))));
}

function inline(text) {
  return text
    .split(INLINE)
    .filter((piece) => piece !== "")
    .map((piece) => {
      if (piece.startsWith("`") && piece.endsWith("`") && piece.length > 2) return h("code", {}, piece.slice(1, -1));
      if (piece.startsWith("**") && piece.endsWith("**") && piece.length > 4) return h("strong", {}, piece.slice(2, -2));
      return piece;
    });
}
