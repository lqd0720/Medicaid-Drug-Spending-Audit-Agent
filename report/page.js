"use strict";
// Reads the data in this page and draws everything from it. Text always goes in as text, never as HTML.
const data = JSON.parse(document.getElementById("data").textContent);
const board = data.dashboard;

// ---------- Words and numbers ----------
const minus = (text) => text.replace("-", "\u2212");
const sign = (v, signed) => (signed && v > 0 ? "+" : "");
function money(v, signed) {
  if (v === null || v === undefined) return "not shown";
  const size = Math.abs(v);
  const text = size >= 999.5e6 ? (size / 1e9).toFixed(2) + "B" : size >= 999.5e3 ? (size / 1e6).toFixed(1) + "M" : size >= 1e3 ? Math.round(size / 1e3) + "K" : String(Math.round(size));
  return sign(v, signed) + (v < 0 && Math.round(size) > 0 ? "\u2212\u2060" : "") + "$" + text;  // the joiner keeps the minus on the same line
}
const percent = (v, signed = true, digits = 0) => (v === null || v === undefined ? "unknown" : minus(sign(v, signed) + (100 * v).toFixed(digits) + "%").replace(/^\u2212(0(\.0+)?%)$/, "$1"));
const name = (quarter) => "Q" + quarter.slice(-1) + " " + quarter.slice(0, 4);
const count = (n, one, many) => n.toLocaleString("en-US") + " " + (n === 1 ? one : many);
const flagged = (text) => text.replace(/(^|\s)-(?=[\d.])/g, "$1\u2212").replace(/[+\u2212]0%/g, "0%");  // a check's message, with a real minus
const upper = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const day = (iso) => new Date(iso).toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric" });

// ---------- Building blocks ----------
function make(node, given, children) {
  for (const [k, v] of Object.entries(given || {})) if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v === true ? "" : v);
  for (const c of children.flat(Infinity)) if (c !== null && c !== undefined && c !== false) node.append(c);
  return node;
}
const el = (tag, given, ...children) => make(document.createElement(tag), given, children);
const svg = (tag, given, ...children) => make(document.createElementNS("http://www.w3.org/2000/svg", tag), given, children);
const color = (c) => `var(--${c})`;

const pen = document.createElement("canvas").getContext("2d");
function wide(text, size = 12) {
  pen.font = `${size}px system-ui, -apple-system, "Segoe UI", sans-serif`;
  return pen.measureText(text).width;
}
function fit(text, room, size) {
  if (wide(text, size) <= room) return text;
  while (text && wide(text + "\u2026", size) > room) text = text.slice(0, -1);
  return text.trimEnd() + "\u2026";
}
function key(c, shape) {
  const k = el("span", { class: "key " + (shape || "") });
  if (shape === "ring") k.style.borderColor = color(c); else k.style.background = color(c);
  return k;
}

const tip = document.getElementById("tip");
function hover(node, title, lines) {
  const show = (x, y) => {
    tip.replaceChildren(el("div", {}, el("span", { class: "quiet" }, title)), ...lines.map(([c, value, label]) => el("div", {}, key(c, "line"), el("b", {}, value), el("span", { class: "quiet" }, label))));
    tip.hidden = false;
    const box = tip.getBoundingClientRect();
    tip.style.left = Math.max(8, Math.min(x + 14, innerWidth - box.width - 8)) + "px";
    tip.style.top = (y + 16 + box.height > innerHeight ? Math.max(8, y - box.height - 12) : y + 16) + "px";
  };
  const hide = () => { tip.hidden = true; };
  node.setAttribute("tabindex", "0");
  node.setAttribute("role", "img");
  node.setAttribute("aria-label", title + ": " + lines.map(([, value, label]) => value + " " + label).join(", "));
  node.addEventListener("pointermove", (e) => show(e.clientX, e.clientY));
  node.addEventListener("pointerdown", (e) => show(e.clientX, e.clientY));
  node.addEventListener("pointerleave", hide);
  node.addEventListener("focus", () => { const r = node.getBoundingClientRect(); show(r.left + r.width / 2, r.top + r.height / 2); });
  node.addEventListener("blur", hide);
  return node;
}

function table(head, rows) {
  const numeric = head.map((_, i) => rows.length > 0 && rows.every((r) => r[i] === "" || /^[+\u2212]?\u2060?\$?[\d.,]+[KMB%]?$|^(unknown|not shown|held)$/.test(r[i])));
  const cell = (tag, i, text, scope) => el(tag, { scope, class: numeric[i] ? "number" : null }, text);
  return el("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": "Table" }, el("table", {},
    el("thead", {}, el("tr", {}, head.map((h, i) => cell("th", i, h, "col")))),
    el("tbody", {}, rows.map((r) => el("tr", {}, r.map((v, i) => (i ? cell("td", i, v) : cell("th", i, v, "row"))))))));
}
const more = (title, ...inside) => el("details", {}, el("summary", {}, title), ...inside);

function plot(draw) {
  const box = el("div", { class: "plot" });
  let last = 0;
  new ResizeObserver(([entry]) => {
    const width = Math.floor(entry.contentRect.width);
    if (width > 0 && width !== last) requestAnimationFrame(() => { last = width; tip.hidden = true; box.replaceChildren(draw(width)); });
  }).observe(box);
  return box;
}
function chart({ title, note, legend, span, body, head, rows }) {
  return el("figure", { class: span ? "wide" : null }, el("h3", {}, title), note && el("p", { class: "note" }, note),
    legend && el("div", { class: "legend" }, legend.map(([c, label, shape]) => el("span", {}, key(c, shape), label))),
    body, more("Show as a table", table(head, rows)));
}

// ---------- Marks ----------
// A horizontal bar from a to b: square where it starts, rounded where it ends
function bar(a, b, y, h, c) {
  const w = Math.abs(b - a), r = Math.min(4, w), d = b >= a ? 1 : -1;
  return svg("path", { fill: color(c), d: `M${a} ${y}H${b - d * r}Q${b} ${y} ${b} ${y + Math.min(r, h / 2)}V${y + h - Math.min(r, h / 2)}Q${b} ${y + h} ${b - d * r} ${y + h}H${a}Z` });
}
function ticks(low, high, about) {
  const raw = (high - low) / about, unit = 10 ** Math.floor(Math.log10(raw));
  const step = unit * [1, 2, 2.5, 5, 10].find((m) => m * unit >= raw);
  const out = [];
  for (let v = Math.floor(low / step) * step; v < high + step * 0.999; v += step) out.push(Math.round(v / step) * step);
  return out;
}
const across = (x1, x2, y, c = "grid") => svg("line", { x1, x2, y1: y, y2: y, stroke: color(c), "stroke-width": 1, "shape-rendering": "crispEdges" });
const down = (x, y1, y2, c = "grid") => svg("line", { x1: x, x2: x, y1, y2, stroke: color(c), "stroke-width": 1, "shape-rendering": "crispEdges" });
const label = (x, y, text, given) => svg("text", { x, y, ...given }, text);

// Rows of bars, each with its name above it: any length of name fits. parts: [value, color]
function barList(rows, most) {
  const row = 40, thick = 12;
  return plot((width) => {
    const room = width - 8 - Math.max(...rows.map((r) => wide(r.label))), scale = (v) => (Math.abs(v) / most) * room;
    return svg("svg", { width, height: rows.length * row }, rows.map((r, i) => {
      const y = i * row, marks = [];
      let x = 0;
      for (const [value, c] of r.parts) {
        const w = scale(value);
        if (w > 0) marks.push(bar(x, x + Math.max(w - (marks.length ? 2 : 0), 1), y + 20, thick, c));
        x += w;
        if (w > 0 && r.parts.length > 1) marks.at(-1).setAttribute("transform", marks.length > 1 ? "translate(2 0)" : "");
      }
      return hover(svg("g", { class: "mark" }, svg("rect", { class: "hit", x: -4, y, width: width + 8, height: row - 2, rx: 4 }),
        label(0, y + 14, fit(r.name, width, 13), { class: "name" }), marks, label(x + 6, y + 30, r.label, { class: "strong" })), r.name, r.tip);
    }));
  });
}

// ---------- The charts: the same seven on every page ----------
function tiles() {
  const t = board.total;
  const tile = (title, value, ...lines) => el("div", { class: "card tile" }, el("div", { class: "label" }, title), el("div", { class: "value" }, value), ...lines);
  const small = (text) => el("p", { class: "quiet" }, text);
  const change = (period) => {
    const approved = t[`change_from_last_${period}`], share = t[`change_from_last_${period}_pct`];
    if (approved === null) return tile(`Change from last ${period}`, "No earlier data");
    const rest = small(`As reported: ${money(t[`reported_change_from_last_${period}`], true)} (${percent(t[`reported_change_from_last_${period}_pct`], true, 1)}). Typical state: ${percent(t[`typical_change_from_last_${period}_pct`], true, 1)}`);
    return t[`last_${period}_direction_is_clear`]
      ? tile(`Change from last ${period}`, money(approved, true), small(`${percent(share, true, 1)}, counting approved numbers`), rest)
      : tile(`Change from last ${period}`, "Not settled", small(`Approved numbers say ${money(approved, true)}, but what's held could turn that around`), rest);
  };
  const meter = el("div", { class: "meter" }, el("div"));
  meter.firstChild.style.width = 100 * t.approved_share + "%";
  return el("div", { class: "tiles" },
    tile(`Spending reported, ${name(data.quarter)}`, money(t.spend), small("Before drug makers' rebates")), change("quarter"), change("year"),
    tile("Approved", percent(t.approved_share, false, 1), meter, small(`${money(t.spend * (1 - t.approved_share))} is held back or in review`)));
}

function trend() {
  const all = board.quarters, good = all.filter((q) => !q.is_held && q.spend_index !== null);
  const values = all.flatMap((q) => [q.spend_index, q.is_held ? null : q.typical_spend_index]).filter((v) => v !== null);
  const draw = (width) => {
    const height = 270, left = 34, top = 12, base = height - 38, last = good.at(-1);
    const names = [[data.state, last.spend_index], ["Typical state", last.typical_spend_index]];
    const marksY = ticks(Math.min(...values) - 2, Math.max(...values) + 2, 5);
    const y = (v) => base - ((v - marksY[0]) / (marksY.at(-1) - marksY[0])) * (base - top);
    // Names go at the line ends only where they don't touch; the legend names both either way
    const apart = Math.abs(y(names[0][1]) - y(names[1][1])) >= 16, held = all.length > good.length;
    const right = apart && !held ? 96 : 24, gap = (width - left - right) / (all.length - 1), x = (i) => left + i * gap;
    const line = (field, c) => svg("path", { fill: "none", stroke: color(c), "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round",
      d: all.map((q, i) => (q.is_held || q[field] === null ? "" : `${i && !all[i - 1].is_held ? "L" : "M"}${x(i)} ${y(q[field])}`)).join("") });
    const dot = (i, v, c) => svg("circle", { cx: x(i), cy: y(v), r: 4, fill: color(c), stroke: color("surface"), "stroke-width": 2 });
    const end = all.indexOf(last);
    return svg("svg", { width, height },
      marksY.map((v) => [across(left, width - right + 8, y(v)), label(left - 8, y(v) + 4, String(v), { "text-anchor": "end" })]),
      all.map((q, i) => [label(x(i), base + 18, q.quarter.slice(-2), { "text-anchor": "middle" }), (i === 0 || q.quarter.endsWith("Q1")) && label(x(i), base + 33, q.quarter.slice(0, 4), { "text-anchor": "middle" })]),
      // A held quarter is an open point on a dotted line: reported, but not to be trusted yet
      all.map((q, i) => q.is_held && [i && svg("line", { x1: x(i - 1), y1: y(all[i - 1].spend_index), x2: x(i), y2: y(q.spend_index), stroke: color("gray"), "stroke-width": 2, "stroke-dasharray": "2 5", "stroke-linecap": "round" }),
        svg("circle", { cx: x(i), cy: y(q.spend_index), r: 4.5, fill: color("surface"), stroke: color("gray"), "stroke-width": 2 }), label(x(i) - 10, y(q.spend_index) + 4, "Held", { "text-anchor": "end", class: "strong" })]),
      line("typical_spend_index", "aqua"), line("spend_index", "blue"), dot(end, last.typical_spend_index, "aqua"), dot(end, last.spend_index, "blue"),
      apart && !held && names.map(([n, v]) => label(x(end) + 10, y(v) + 4, n, { class: "strong" })),
      all.map((q, i) => {
        const cross = down(x(i), top, base, "axis");
        cross.style.visibility = "hidden";
        const g = svg("g", { class: "cross" }, cross, svg("rect", { fill: "transparent", x: x(i) - gap / 2, y: top, width: gap, height: base - top + 36 }));
        for (const on of ["pointerenter", "focus"]) g.addEventListener(on, () => { cross.style.visibility = "visible"; });
        for (const off of ["pointerleave", "blur"]) g.addEventListener(off, () => { cross.style.visibility = "hidden"; });
        return hover(g, name(q.quarter), q.is_held ? [["gray", q.spend_index.toFixed(1), `${data.state}, held (${money(q.spend)})`]]
          : [["blue", q.spend_index.toFixed(1), `${data.state} (${money(q.spend)})`], ["aqua", q.typical_spend_index.toFixed(1), "Typical state"]]);
      }));
  };
  return chart({ title: "Spending by quarter, against the typical state", span: true, body: plot(draw), note: `As reported, with ${name(all[0].quarter)} set to 100. The typical state is the middle one of all the others.`,
    legend: [["blue", data.state, "line"], ["aqua", "Typical state", "line"], ...(all.length > good.length ? [["gray", "Held as a whole", "ring"]] : [])],
    head: ["Quarter", `${data.state} spending`, `${data.state}, index`, "Typical state, index"],
    rows: all.map((q) => [name(q.quarter) + (q.is_held ? " (held)" : ""), money(q.spend), q.spend_index.toFixed(1), q.is_held ? "" : q.typical_spend_index.toFixed(1)]) });
}

function types() {
  const all = board.types, sum = (r) => r.approved + r.review;
  const shown = all.filter((r) => r.name !== "All other drugs").slice(0, 10), rest = all.filter((r) => !shown.includes(r));
  return chart({ title: "Where the money goes", note: `The largest types of drug, ${name(data.quarter)}.` + (rest.length ? ` The other ${rest.length} add up to ${money(rest.reduce((a, r) => a + sum(r), 0))}.` : ""), legend: [["blue", "Approved"], ["gray", "Held or in review"]],
    body: barList(shown.map((r) => ({ name: r.name, label: money(sum(r)), parts: [[r.approved, "blue"], [r.review, "gray"]], tip: [["blue", money(r.approved), "approved"], ["gray", money(r.review), "held or in review"]] })), Math.max(...shown.map(sum))),
    head: ["Type of drug", "Total", "Approved", "Held or in review"], rows: all.map((r) => [r.name, money(sum(r)), money(r.approved), money(r.review)]) });
}

function movers() {
  const { up, down: fell, in_review: held } = board, most = Math.max(1, ...[...up, ...fell, ...held].map((r) => Math.abs(r.change)));
  const list = (title, rows, c) => el("div", {}, el("h4", {}, title), rows.length ? barList(rows.map((r) => ({ name: r.name, label: money(r.change, true), parts: [[r.change, c]],
    tip: [[c, money(r.change, true), c === "gray" ? "as reported, not confirmed" : "over a year"]] })), most) : el("p", { class: "quiet" }, "None this quarter"));
  return chart({ title: "What moved most over a year", span: true, note: `Change in spending by drug, ${name(data.quarter)} against a year earlier. All three lists use the same scale.`,
    body: el("div", { class: "thirds" }, list("Largest increases", up, "blue"), list("Largest decreases", fell, "orange"), list("Still in review", held, "gray")),
    head: ["Drug", "Change", "List"], rows: [...up.map((r) => [r.name, money(r.change, true), "Increase"]), ...fell.map((r) => [r.name, money(r.change, true), "Decrease"]), ...held.map((r) => [r.name, money(r.change, true), "In review"])] });
}

function bridge() {
  const b = board.bridge, title = "Price or use?";
  if (!b) return chart({ title, body: el("p", { class: "quiet" }, "There is no earlier quarter to compare with."), head: [], rows: [] });
  const total = b.now - b.before;
  const steps = [["Price", b.price, "what each unit cost"], ["Amount used", b.volume, "how much was dispensed, and of which products"], ["Still in review", b.review, "held numbers, not confirmed"], ["Hidden by CMS", b.hidden, "small counts hidden in one of the two quarters"]];
  let sum = 0;
  const rows = steps.map(([n, v, why], i) => ({ name: n, why, from: sum, to: (sum += v), value: v, color: i > 1 ? "gray" : v < 0 ? "orange" : "blue" }));
  rows.push({ name: "Total change", why: "as reported", from: 0, to: total, value: total, color: "ink-2" });
  const draw = (width) => {
    const row = 44, thick = 14, room = Math.max(...rows.map((r) => wide(money(r.value, true)))) + 10;
    const low = Math.min(...rows.flatMap((r) => [r.from, r.to])), high = Math.max(...rows.flatMap((r) => [r.from, r.to]));
    const from = low < 0 ? room : 0, to = width - (high > 0 ? room : 2), x = (v) => from + ((v - low) / (high - low || 1)) * (to - from);
    return svg("svg", { width, height: rows.length * row }, down(x(0), 0, rows.length * row, "axis"), rows.map((r, i) => {
      const y = i * row, left = r.value < 0;
      return [i < rows.length - 2 && down(x(r.to), y + 22 + thick, y + row + 22, "axis"),
        hover(svg("g", { class: "mark" }, svg("rect", { class: "hit", x: 0, y: y + 1, width, height: row - 2, rx: 4 }), label(low < 0 ? 0 : 8, y + 15, r.name, { class: "name halo" }),
          bar(x(r.from), Math.abs(x(r.to) - x(r.from)) < 1 ? x(r.from) + (left ? -1 : 1) : x(r.to), y + 22, thick, r.color),
          label(x(r.to) + (left ? -6 : 6), y + 33, money(r.value, true), { class: "strong", "text-anchor": left ? "end" : "start" })), r.name, [[r.color, money(r.value, true), r.why]])];
    }));
  };
  return chart({ title, note: `What made spending go from ${money(b.before)} last quarter to ${money(b.now)}.`, legend: [...(rows.some((r) => r.color === "blue") ? [["blue", "Added"]] : []), ...(rows.some((r) => r.color === "orange") ? [["orange", "Took away"]] : []), ["gray", "Not confirmed"]],
    body: plot(draw), head: ["Part", "Change", "What it is"], rows: rows.map((r) => [r.name, money(r.value, true), r.why]) });
}

function compared() {
  const rows = board.compared, cap = 1.5;  // beyond +150%, a point sits at the edge and its label says how far
  const draw = (width) => {
    const row = 30, top = 22, left = Math.min(130, Math.max(...rows.map((r) => wide(r.name, 13))) + 12), right = width - 44, height = top + rows.length * row;
    const shares = rows.flatMap((r) => [r.mine, r.typical]).map((v) => Math.min(v, cap));
    const marks = ticks(Math.min(0, ...shares), Math.max(0.25, ...shares), width < 420 ? 3 : 5), x = (v) => left + 40 + ((Math.min(v, cap) - marks[0]) / (marks.at(-1) - marks[0])) * (right - left - 40);
    return svg("svg", { width, height }, marks.map((v) => [down(x(v), top, height, Math.abs(v) < 1e-9 ? "axis" : "grid"), label(x(v), 12, percent(v), { "text-anchor": "middle" })]), rows.map((r, i) => {
      const y = top + i * row + row / 2, side = r.mine < r.typical ? -1 : 1;
      const dot = (v, c) => svg("circle", { cx: x(v), cy: y, r: 5, fill: color(c), stroke: color("surface"), "stroke-width": 2 });
      return hover(svg("g", { class: "mark" }, svg("rect", { class: "hit", x: 0, y: y - row / 2 + 1, width, height: row - 2, rx: 4 }), label(0, y + 4, fit(r.name, left - 8, 13), { class: "name" }),
        svg("line", { x1: x(r.mine), x2: x(r.typical), y1: y, y2: y, stroke: color("axis"), "stroke-width": 2 }), dot(r.typical, "aqua"), dot(r.mine, "blue"),
        label(x(r.mine) + side * 10, y + 4, percent(r.mine), { class: "strong halo", "text-anchor": side < 0 ? "end" : "start" })), r.name, [["blue", percent(r.mine), data.state], ["aqua", percent(r.typical), "Typical state"], ["gray", money(r.change, true), `in ${data.state}`]]);
    }));
  };
  return chart({ title: `Is it just ${data.state}?`, note: "The approved changes that moved the most dollars over a year, in percent, against the typical state.", legend: [["blue", data.state, "dot"], ["aqua", "Typical state", "dot"]],
    body: rows.length ? plot(draw) : el("p", { class: "quiet" }, "No approved change to compare yet."), head: ["Drug", data.state, "Typical state", "Dollars"], rows: rows.map((r) => [r.name, percent(r.mine), percent(r.typical), money(r.change, true)]) });
}

function trust() {
  const all = board.quarters, share = (q) => (q.spend ? q.approved / q.spend : 0);
  const draw = (width) => {
    const height = 250, left = 48, top = 20, base = height - 38, slot = (width - left) / all.length, thick = Math.min(24, slot - 8);
    const marks = ticks(0, Math.max(...all.map((q) => q.spend)), 4), y = (v) => base - (v / marks.at(-1)) * (base - top);
    return svg("svg", { width, height }, marks.map((v) => [across(left, width, y(v), v ? "grid" : "axis"), label(left - 8, y(v) + 4, v ? money(v).replace(/\.?0+(?=[MB]$)/, "") : "$0", { "text-anchor": "end" })]), all.map((q, i) => {
      const x = left + i * slot + (slot - thick) / 2, parts = [[q.approved, "blue"], [q.review, "gray"], [q.error, "critical"]].filter(([v]) => v > 0);
      let sum = 0;
      return hover(svg("g", { class: "mark" }, svg("rect", { class: "hit", x: left + i * slot + 1, y: top - 16, width: slot - 2, height: base - top + 52, rx: 4 }),
        parts.map(([v, c], k) => {
          const low = y(sum) - (k ? 2 : 0), high = Math.min(y((sum += v)), low - 1), r = k === parts.length - 1 ? Math.min(4, low - high) : 0;
          return svg("path", { fill: color(c), d: `M${x} ${low}V${high + r}Q${x} ${high} ${x + r} ${high}H${x + thick - r}Q${x + thick} ${high} ${x + thick} ${high + r}V${low}Z` });
        }),
        (q.quarter === data.quarter || q.is_held) && label(x + thick / 2, y(q.spend) - 6, percent(share(q), false), { "text-anchor": "middle", class: "strong" }),
        label(x + thick / 2, base + 18, q.quarter.slice(-2), { "text-anchor": "middle" }), (i === 0 || q.quarter.endsWith("Q1")) && label(x + thick / 2, base + 33, q.quarter.slice(0, 4), { "text-anchor": "middle" })),
      name(q.quarter), [["blue", money(q.approved), `approved (${percent(share(q), false)})`], ["gray", money(q.review), "waiting or not reviewed"], ["critical", money(q.error), "likely error"]]);
    }));
  };
  return chart({ title: "How much can be trusted", note: "Reported spending by quarter. The labels show the share approved. Only the newest quarters have been reviewed.",
    legend: [["blue", "Approved"], ["gray", "Waiting or not reviewed"], ["critical", "Likely error"]], body: plot(draw),
    head: ["Quarter", "Approved", "Waiting or not reviewed", "Likely error", "Share approved"], rows: all.map((q) => [name(q.quarter), money(q.approved), money(q.review), money(q.error), percent(share(q), false)]) });
}

// ---------- The error report ----------
function level(of) {
  const icon = { high: ["critical", "M6 0a6 6 0 100 12A6 6 0 006 0z"], medium: ["warning", "M6 0.5L12 11.5H0z"], low: ["gray", "M6 3a3 3 0 100 6 3 3 0 000-6z"] }[of];
  return el("span", { class: "level" }, svg("svg", { width: 12, height: 12, "aria-hidden": "true" }, svg("path", { d: icon[1], fill: color(icon[0]) })), upper(of));
}
const said = (f) => [f.explanation && el("p", {}, "What it concluded: " + f.explanation),
  (f.outdated > 0 || f.explanation_outdated) && el("p", { class: "quiet" }, `Left out because the data or a calculation has changed since: ${[f.outdated > 0 && count(f.outdated, "figure", "figures"), f.explanation_outdated && "the agent's explanation"].filter(Boolean).join(" and ")}.`)];
const proof = (f) => f.evidence.length > 0 && [el("p", {}, "Figures the audit agent used:"), el("ul", {}, f.evidence.map((e) => el("li", {}, `${upper(e.shows)} (${e.what}: ${e.value === "" || e.value === null ? "blank" : e.value})`)))];
function finding(f) {
  const inside = [el("ul", {}, f.flags.map((t) => el("li", {}, flagged(t))))];
  inside.push(proof(f));
  inside.push(...said(f));
  if (f.why_waiting) inside.push(el("p", {}, "Why it waits: " + f.why_waiting + "."));
  return el("article", { class: "finding" }, el("header", {}, el("b", {}, `${f.drug}, ${name(f.quarter)}`), level(f.severity), el("span", { class: "amount" }, money(f.dollars))),
    el("p", {}, upper(f.cause) + "."), el("p", { class: "quiet" }, "Next: " + f.next_step), more("Why it was flagged, and the evidence", ...inside));
}
function attention() {
  const { errors, waiting, whole } = data, first = 3;
  const column = (title, note, list) => el("section", { class: "card column" }, el("h3", {}, title), el("p", { class: "quiet" }, note), list.slice(0, first).map(finding),
    list.length > first && more(`Show ${list.length - first} more`, ...list.slice(first).map(finding)));
  const all = [...errors, ...waiting], now = all.filter((f) => f.quarter === data.audited), older = all.length - now.length;
  const unread = waiting.filter((f) => f.unreviewed).length;
  const files = data.file_notes.filter((n) => n.ours), elsewhere = data.file_notes.filter((n) => !n.ours);
  const note = (n) => `${n.about}${n.quarter ? ", " + name(n.quarter) : ""}: ${n.detail}`;
  return [el("h2", { id: "attention" }, "What needs attention"),
    el("p", { class: "lead" }, `The checks and the audit agent hold back ${count(now.length, "number", "numbers")} that may be wrong, worth ${money(now.reduce((a, f) => a + (f.spend || 0), 0))} of ${name(data.audited)} spending`
      + (older ? `, and ${count(older, "older one", "older ones")} the agent looked into. ` : ". ")
      + "Amounts show the dollars in question, largest first." + (data.older_unreviewed ? ` ${count(data.older_unreviewed, "older flagged number has", "older flagged numbers have")} not been reviewed.` : "")),
    whole.map((w) => el("section", { class: "card whole" }, el("h3", {}, `All of ${name(w.quarter)} is held back: ${money(w.spend)}`), el("p", {}, `${flagged(w.reason)}. ${w.is_error ? "Likely cause: " + w.cause : upper(w.cause)}.`),
      el("p", { class: "quiet" }, "Next: " + w.next_step), (w.explanation || w.explanation_outdated || w.evidence.length > 0) && more("What the audit agent found", proof(w), ...said(w)))),
    files.length > 0 && el("section", { class: "card whole" }, el("h3", {}, "The file checks noted something about this data"), el("ul", {}, files.map((n) => el("li", {}, note(n)))),
      el("p", { class: "quiet" }, "Next: Compare the file with the one CMS publishes, then ask the state about it.")),
    el("div", { class: "grid" }, column(`Likely errors (${errors.length})`, !errors.length ? "None found so far." : "The audit agent found what's wrong. The charts keep them apart from approved numbers until the file is corrected.", errors),
      column(`Waiting for a decision (${waiting.length})`, "The evidence isn't clear enough, or a person has to confirm it." + (unread ? ` The audit agent hasn't looked at ${unread === waiting.length ? "these" : unread + " of these"} yet.` : ""), waiting)),
    data.released.length > 0 && more(`Show ${count(data.released.length, "flagged number", "flagged numbers")} approved after a review`,
      table(["Drug", "Quarter", "Spending", "Reason", "Approved by"], data.released.map((r) => [r.drug, name(r.quarter), money(r.spend), upper(r.cause), upper(r.by)]))),
    elsewhere.length > 0 && more(`Show ${count(elsewhere.length, "note", "notes")} from the file checks about other states, none about ${data.state}`,
      el("p", {}, "These can only move the typical state, and not by much."), el("ul", {}, elsewhere.map((n) => el("li", {}, note(n))))),
    data.file_notes.length === 0 && el("p", { class: "quiet after" }, "The file checks found nothing to report.")];
}

// ---------- What it means ----------
// The insight agent's words. Code filled in every figure and set how sure each cause may sound.
const LABELS = { confirmed: ["Confirmed cause", "An official source backs it."], likely: ["Likely cause", "The figures support it, but no official source confirms it."],
  possible: ["Possible cause", "No reviewed cause explains this."] };
const month = (when) => new Date(when.slice(0, 7) + "-15T12:00").toLocaleDateString("en-US", { year: "numeric", month: "short" });
// One drug, Illinois against the typical state. Always the same form; code picked price or prescriptions
function drugChart(c, web) {
  const all = c.quarters, use = c.what === "used", high = Math.max(...all.flatMap((q) => [q.mine, q.typical]).filter((v) => v !== null));
  const events = web.map((w, i) => ({ n: i + 1, when: w.when, drug: w.drug })).filter((w) => w.drug === c.drug);
  const draw = (width) => {
    const height = 190, left = 30, top = 18, base = height - 36, right = 46, marksY = ticks(0, high, 3), end = all.length - 1;
    const gap = (width - left - right) / end, x = (i) => left + i * gap, y = (v) => base - (v / marksY.at(-1)) * (base - top);
    const line = (field, c) => svg("path", { fill: "none", stroke: color(c), "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round",
      d: all.map((q, i) => (q[field] === null ? "" : `${i && all[i - 1][field] !== null ? "L" : "M"}${x(i)} ${y(q[field])}`)).join("") });
    // Every point has a dot, so one that stands alone beside a held quarter is seen too
    const dots = (field, c) => all.map((q, i) => q[field] !== null && svg("circle", { cx: x(i), cy: y(q[field]), r: i === end ? 4 : 2.5, fill: color(c), stroke: color("surface"), "stroke-width": i === end ? 2 : 0 }));
    // A quarter's point stands for its middle month
    const at = (when) => { const [Y, M] = when.split("-").map(Number), [y0, q0] = [Number(all[0].quarter.slice(0, 4)), Number(all[0].quarter.slice(-1))]; return ((Y - y0) * 12 + M - (3 * q0 - 1)) / 3; };
    const last = all[end], apart = last.typical === null || Math.abs(y(last.mine) - y(last.typical)) >= 14;
    return svg("svg", { width, height },
      marksY.map((v) => [across(left, width - right + 6, y(v), v ? "grid" : "axis"), label(left - 6, y(v) + 4, String(v), { "text-anchor": "end" })]),
      all.map((q, i) => [(width > 300 || i % 2 === 0) && label(x(i), base + 16, q.quarter.slice(-2), { "text-anchor": "middle" }), (i === 0 || q.quarter.endsWith("Q1")) && label(x(i), base + 31, q.quarter.slice(0, 4), { "text-anchor": "middle" }),
        q.is_held && [svg("rect", { x: x(i) - gap / 2, y: top, width: gap, height: base - top, fill: color("wash") }), label(x(i), base - 6, "held", { "text-anchor": "middle" })]]),
      events.filter((w) => at(w.when) >= 0 && at(w.when) <= end).map((w, i) => [svg("line", { x1: x(at(w.when)), x2: x(at(w.when)), y1: top, y2: base, stroke: color("ink-2"), "stroke-width": 1, "stroke-dasharray": "3 3" }),
        label(x(at(w.when)), top - 6, events.filter((v) => v.when.slice(0, 7) === w.when.slice(0, 7)).map((v) => `[${v.n}]`).join(""), { "text-anchor": "middle", class: "strong" })]),
      line("typical", "aqua"), dots("typical", "aqua"), line("mine", "blue"), dots("mine", "blue"),
      label(x(end) + 8, y(last.mine) + 4, minus(c.mine_text), { class: "strong" }), apart && last.typical !== null && label(x(end) + 8, y(last.typical) + 4, minus(c.typical_text)),
      all.map((q, i) => {
        const g = svg("g", { class: "mark" }, svg("rect", { class: "hit", x: x(i) - gap / 2, y: top, width: gap, height: base - top + 34, rx: 4 }));
        return hover(g, name(q.quarter), [q.is_held ? ["gray", "held", `${data.state}, in review`] : q.mine === null ? ["gray", "not shown", `${data.state}, hidden by CMS`]
          : ["blue", q.mine.toFixed(0), data.state + (use ? ` (${count(q.prescriptions, "prescription", "prescriptions")})` : "")], q.typical !== null && ["aqua", q.typical.toFixed(0), "Typical state"]].filter(Boolean));
      }));
  };
  const number = (v) => (v === null ? "" : v.toFixed(1));
  return el("div", { class: "drug" }, el("h4", {}, `${c.drug}: ${use ? "prescriptions" : "price"} by quarter`), el("p", { class: "note" }, `${name(c.base)} is set to 100. ` + (use ? "" : "The price compares the same products. ") + (events.length ? "A dashed line marks when a numbered source says something changed." : "")),
    plot(draw), more("Show as a table", table(["Quarter", ...(use ? ["Prescriptions"] : []), data.state, "Typical state"],
      all.map((q) => [name(q.quarter), ...(use ? [q.is_held ? "held" : q.prescriptions === null ? "not shown" : q.prescriptions.toLocaleString("en-US")] : []), q.is_held ? "held" : number(q.mine), number(q.typical)]))));
}
const listed = (names) => new Intl.ListFormat("en", { type: "conjunction" }).format(names);
function story(s) {
  const [label, note] = LABELS[s.label];
  const words = el("div", {}, el("h3", {}, s.title), el("p", {}, s.what_changed),
    el("div", { class: "cause " + s.label }, el("h4", {}, label), el("p", {}, s.why), el("p", { class: "quiet" }, s.causes.length ? `The review found: ${s.causes.join("; ")}. ${note}` : note)),
    el("h4", {}, "Other states"), el("p", {}, s.comparison), el("h4", {}, "Next"), el("p", {}, s.next_step),
    s.web.length > 0 && [el("h4", {}, "From the web"), el("ol", { class: "web" }, s.web.map((w) => el("li", {}, el("a", { href: /^https?:/.test(w.url) ? w.url : undefined, rel: "noreferrer" }, w.title), ` (${w.site}, about ${month(w.when)}): \u201c${w.quote}\u201d`)))],
    s.in_review.map((r) => el("p", { class: "quiet" }, `Still in review and left out: ${r.drug}, ${listed(r.quarters)}.`)),
    more("Figures and sources", table(["Drug", "Figure", "Where", "When", "Value"], s.figures.map((f) => [f.about, upper(f.what), upper(f.where), f.when || "", f.text])),
      s.sources.length > 0 ? el("ul", {}, s.sources.map((x) => el("li", {}, el("a", { href: /^https?:/.test(x.url) ? x.url : undefined }, x.title), `, ${day(x.published + "T12:00")}`)))
        : el("p", { class: "quiet" }, "The figures come from the CMS files named below." + (s.web.length ? "" : " No outside source was found for this story."))));
  return el("article", { class: "card story" + (s.charts.length ? " drawn" : "") }, words, s.charts.length > 0 && el("div", { class: "drawings" },
    el("div", { class: "legend" }, [["blue", data.state], ["aqua", "Typical state"]].map(([c, text]) => el("span", {}, key(c, "line"), text))), s.charts.map((c) => drugChart(c, s.web))));
}
function stories() {
  const { written, stories: all, outdated } = data.insight, command = "python -m agent.insight";
  if (!all.length) return el("p", { class: "lead" }, !written ? `No stories have been written about ${name(data.quarter)} yet. Run ${command}.`
    : outdated ? `The stories about ${name(data.quarter)} no longer fit the numbers, so they aren't shown. For new ones, run ${command}.` : `The insight agent found no story about ${name(data.quarter)} that passed the checks.`);
  return [el("p", { class: "lead" }, "An AI agent wrote these from approved numbers. Code filled in every figure, drew the charts and set how sure each cause may sound."
      + (all.some((s) => s.web.length) ? " A number in brackets is a source from the web: code checked that the quote is on its page, not that it moved the numbers." : "") + " Read them as leads to check, not as findings."),
    el("div", { class: "stories" }, all.map(story)),
    outdated > 0 && el("p", { class: "quiet after" }, `${count(outdated, "more story", "more stories")} no longer fit the numbers and ${outdated === 1 ? "isn't" : "aren't"} shown. For new ones, run ${command}.`)];
}

// ---------- The page ----------
const banner = () => data.planted && el("p", { class: "banner" }, "Demo: this data contains planted errors. Don't use these numbers.");
const show = (...parts) => document.getElementById("page").replaceChildren(...parts.flat(Infinity).filter(Boolean));

// The pipeline stopped: say why, and show no numbers
function stopped() {
  document.title = `${data.state} Medicaid drug spending: the run stopped`;
  show(banner(), el("h1", {}, document.title), el("p", { class: "quiet" }, `Tried ${day(data.made)}`),
    el("section", { class: "card whole after" }, el("h3", {}, "There are no new numbers"), el("p", {}, `Why: ${data.failed}`),
      el("p", { class: "quiet" }, "Next: Fix the problem or wait for a corrected file, then run the pipeline again.")),
    data.last_good && el("p", { class: "after" }, el("a", { href: data.last_good }, "Open the last report that has numbers")));
}
// One line at the top, so that a problem isn't missed below the charts
function alarm() {
  const whole = data.whole.map((w) => name(w.quarter)), problems = [whole.length && `All of ${listed(whole)} is held back.`, data.errors.length && `${count(data.errors.length, "number is a likely error", "numbers are likely errors")}.`,
    data.waiting.length && `${count(data.waiting.length, "number waits", "numbers wait")} for a decision.`].filter(Boolean);
  return problems.length > 0 && el("p", { class: "alarm" }, problems.join(" ") + " ", el("a", { href: "#attention" }, "See what needs attention"));
}
function report() {
  document.title = `${data.state} Medicaid drug spending, ${name(data.quarter)}`;
  show(banner(), el("h1", {}, document.title), el("p", { class: "quiet" }, `Made ${day(data.made)} from CMS data checked ${day(data.data_from)}`),
    data.no_charts ? [el("p", { class: "lead after" }, `No charts or stories this time: ${data.no_charts}.`), attention()] : [
      alarm(), el("h2", {}, "Dashboard"),
      el("p", { class: "lead" }, (data.quarter === data.audited ? "" : `${name(data.audited)} is only ${percent(data.audited_share, false, 1)} approved, and it takes ${percent(data.min_approved, false)}. `)
        + `The charts show ${name(data.quarter)}, the newest quarter with at least ${percent(data.min_approved, false)} of spending approved.`),
      tiles(), el("div", { class: "grid" }, trend(), movers(), el("div", { class: "stack" }, types(), trust()), el("div", { class: "stack" }, bridge(), compared())),
      el("h2", {}, "What it means"),
      stories(), attention()],
    el("footer", {}, el("p", {}, "Spending is what Medicaid paid for drugs before makers' rebates, so the final cost is lower. CMS hides counts under 11, so small drugs can be missing."),
      el("p", {}, "Other states' numbers haven't been reviewed. The typical state is the middle one, so a few wrong numbers can't move it much."),
      el("p", {}, "Source: Centers for Medicare & Medicaid Services, State Drug Utilization Data and National Average Drug Acquisition Cost.")));
}
if (data.failed) stopped(); else report();
