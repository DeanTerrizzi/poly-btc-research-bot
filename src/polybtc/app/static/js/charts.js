// Charts. Time charts use TradingView's Lightweight Charts (static/vendor, Apache 2.0); the
// research charts are drawn as SVG here. Colours have one meaning each, across the app:
//   Up blue, Down orange (always with a ▲/▼ and the word), our model aqua, the market light
//   gray, the feed (BTC's 1-minute average) muted gray. Validated together on the dark
//   surface: every pair clears the colour-vision checks.

import { clock, clockSeconds, h, pct, s, usd } from "./util.js";

export const COLORS = {
  up: "#3987e5", down: "#d95926", model: "#199e70", market: "#c3c2b7", feed: "#898781",
  ink: "#f0efec", ink2: "#c3c2b7", ink3: "#898781", grid: "#2c2c2a", axis: "#383835",
  surface: "#1a1a19",
};
const FONT = '-apple-system, BlinkMacSystemFont, system-ui, "Segoe UI", sans-serif';
const LWC = () => window.LightweightCharts;

const plain = (p, digits = 2) =>
  p.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });

function options({ percent = false, interactive = false, money = false, whole = false } = {}) {
  const L = LWC();
  return {
    autoSize: true,
    // TradingView's logo is off; the app credits Lightweight Charts on its System page
    layout: { background: { type: "solid", color: COLORS.surface }, textColor: COLORS.ink3,
      fontFamily: FONT, fontSize: 11, attributionLogo: false },
    grid: { vertLines: { visible: false }, horzLines: { color: COLORS.grid } },
    rightPriceScale: { borderColor: COLORS.axis, scaleMargins: { top: 0.14, bottom: 0.1 } },
    timeScale: { borderColor: COLORS.axis, timeVisible: true, secondsVisible: false,
      tickMarkFormatter: (time) => clock(time) },
    localization: {
      timeFormatter: (time) => clockSeconds(time),
      priceFormatter: percent ? (p) => pct(p) : money ? (p) => usd(p) : (p) => plain(p, whole ? 0 : 2),
    },
    crosshair: {
      mode: L.CrosshairMode.Normal,
      vertLine: { color: "rgba(195,194,183,0.45)", width: 1, style: L.LineStyle.Solid,
        labelBackgroundColor: "#383835" },
      horzLine: { color: "rgba(195,194,183,0.3)", width: 1, style: L.LineStyle.Solid,
        labelBackgroundColor: "#383835" },
    },
    handleScroll: interactive, handleScale: interactive,
  };
}

const quiet = { priceLineVisible: false, lastValueVisible: false };
// Keeps the time axis spanning a whole window, with the time still to come as empty space.
// Charts here have about one point a second, so the empty space is counted in seconds.
function spanner(chart) {
  const times = new Set();
  let from = null;
  let to = null;
  const apply = () => {
    if (from === null || !times.size) return;
    const sorted = [...times].sort((a, b) => a - b);
    const first = sorted[0];
    const last = sorted[sorted.length - 1];
    chart.timeScale().setVisibleLogicalRange({
      from: -Math.max(0, first - from) - 0.5,
      to: sorted.length - 1 + Math.max(0, to - last) + 0.5,
    });
  };
  return {
    window(start, end) { from = Math.floor(start); to = Math.floor(end); apply(); },
    reset() { times.clear(); },
    add(time) { times.add(Math.floor(time)); },
    apply,
  };
}

// One tooltip for every series at the hovered time: the value leads, the name follows,
// each keyed by a short line in its colour.
function tooltip(chart, container, rows) {
  const tip = h("div", { class: "chart-tip", role: "status" });
  container.append(tip);
  chart.subscribeCrosshairMove((param) => {
    if (!param.time || !param.point || param.point.x < 0 || param.point.y < 0) {
      tip.style.display = "none";
      return;
    }
    tip.replaceChildren(h("div", { class: "tip-time" }, clockSeconds(param.time)));
    let any = false;
    for (const row of rows) {
      const value = row.value(param);
      if (value === null || value === undefined) continue;
      any = true;
      tip.append(h("div", { class: "tip-row" },
        h("i", { class: "key", style: { background: row.color } }),
        h("b", {}, row.format(value)), h("span", {}, row.label)));
    }
    if (!any) { tip.style.display = "none"; return; }
    tip.style.display = "block";
    const width = tip.offsetWidth;
    const left = param.point.x + 16 + width > container.clientWidth
      ? param.point.x - width - 16 : param.point.x + 16;
    tip.style.left = `${Math.max(4, left)}px`;
    tip.style.top = "10px";
  });
}

const valueOf = (series) => (param) => {
  const point = param.seriesData.get(series);
  return point && point.value !== undefined ? point.value : null;
};

// Appends only moving forward in time (the chart refuses anything older than its last point)
function feeder(series, span) {
  let last = -Infinity;
  return {
    set(rows) {
      const clean = [];
      for (const r of rows) {
        const time = Math.floor(r.time);
        if (r.value === null || r.value === undefined || Number.isNaN(r.value)) continue;
        if (clean.length && clean[clean.length - 1].time === time) clean[clean.length - 1] = { time, value: r.value };
        else if (!clean.length || time > clean[clean.length - 1].time) clean.push({ time, value: r.value });
      }
      series.setData(clean);
      if (span) for (const r of clean) span.add(r.time);
      last = clean.length ? clean[clean.length - 1].time : -Infinity;
    },
    push(t, value) {
      const time = Math.floor(t);
      if (value === null || value === undefined || time < last) return;
      series.update({ time, value });
      if (span) span.add(time);
      last = time;
    },
  };
}

// BTC against the price to beat: blue above it (Up winning), orange below (Down winning),
// with the feed's 1-minute average behind it in gray.
export function priceChart(container) {
  const L = LWC();
  const chart = L.createChart(container, options({ whole: true }));
  const span = spanner(chart);
  const feed = chart.addLineSeries({ ...quiet, color: COLORS.feed, lineWidth: 2,
    crosshairMarkerVisible: false });
  const price = chart.addBaselineSeries({
    baseValue: { type: "price", price: 0 }, lineWidth: 2, priceLineVisible: false,
    topLineColor: COLORS.up, topFillColor1: "rgba(57,135,229,0.20)",
    topFillColor2: "rgba(57,135,229,0.03)",
    bottomLineColor: COLORS.down, bottomFillColor1: "rgba(217,89,38,0.03)",
    bottomFillColor2: "rgba(217,89,38,0.20)",
    crosshairMarkerRadius: 4, crosshairMarkerBorderColor: COLORS.surface,
  });
  let strikeLine = null;
  let strike = null;
  let windowStart = null;
  const priceFeed = feeder(price, span);
  const markStart = () => {
    if (windowStart === null) { price.setMarkers([]); return; }
    price.setMarkers([{ time: Math.floor(windowStart), position: "aboveBar", shape: "arrowDown",
      color: COLORS.ink3, text: "start" }]);
  };
  const feedFeed = feeder(feed, span);
  tooltip(chart, container, [
    { label: "BTC live", color: COLORS.up, value: valueOf(price), format: (v) => usd(v) },
    { label: "vs price to beat", color: "transparent",
      value: (p) => { const v = valueOf(price)(p); return v === null || strike === null ? null : v - strike; },
      format: (v) => `${v >= 0 ? "▲ +" : "▼ −"}${usd(Math.abs(v))}` },
    { label: "1-min average", color: COLORS.feed, value: valueOf(feed), format: (v) => usd(v) },
  ]);
  return {
    chart,
    setWindow(from, to, toBeat, start) {
      span.reset();
      span.window(from, to);
      windowStart = start ?? null;
      strike = toBeat;
      if (strikeLine) { price.removePriceLine(strikeLine); strikeLine = null; }
      if (toBeat !== null && toBeat !== undefined) {
        price.applyOptions({ baseValue: { type: "price", price: toBeat } });
        strikeLine = price.createPriceLine({ price: toBeat, color: COLORS.ink2, lineWidth: 1,
          lineStyle: L.LineStyle.Dashed, axisLabelVisible: true, title: "to beat" });
      }
    },
    setData(priceRows, feedRows) {
      priceFeed.set(priceRows.map(([t, v]) => ({ time: t, value: v })));
      feedFeed.set(feedRows.map(([t, v]) => ({ time: t, value: v })));
      if (priceRows.some(([t]) => Math.floor(t) === Math.floor(windowStart ?? -1))) markStart();
      span.apply();
    },
    push(liveT, live, feedT, feedPx) {
      priceFeed.push(liveT, live);
      feedFeed.push(feedT, feedPx);
      span.apply();
    },
    remove() { chart.remove(); },
  };
}

// The chance of Up through the window: our model against the market's midpoint
export function probabilityChart(container) {
  const L = LWC();
  const chart = L.createChart(container, options({ percent: true }));
  const range = () => ({ priceRange: { minValue: 0, maxValue: 1 } });
  const span = spanner(chart);
  const market = chart.addLineSeries({ ...quiet, color: COLORS.market, lineWidth: 2,
    autoscaleInfoProvider: range, crosshairMarkerBorderColor: COLORS.surface });
  const model = chart.addLineSeries({ ...quiet, color: COLORS.model, lineWidth: 2,
    autoscaleInfoProvider: range, crosshairMarkerBorderColor: COLORS.surface });
  model.createPriceLine({ price: 0.5, color: COLORS.axis, lineWidth: 1,
    lineStyle: L.LineStyle.Solid, axisLabelVisible: false });
  const quotes = new Map(); // time -> [bid, ask], for the tooltip
  const modelFeed = feeder(model, span);
  const marketFeed = feeder(market, span);
  tooltip(chart, container, [
    { label: "model", color: COLORS.model, value: valueOf(model), format: (v) => pct(v, 1) },
    { label: "market (midpoint)", color: COLORS.market, value: valueOf(market),
      format: (v) => pct(v, 1) },
    { label: "bid / ask", color: "transparent",
      value: (p) => quotes.get(p.time) || null,
      format: ([bid, ask]) => `${bid === null ? "–" : Math.round(bid * 100)} / ${ask === null ? "–" : Math.round(ask * 100)}¢` },
  ]);
  const mid = (bid, ask) => (bid !== null && ask !== null && bid !== undefined && ask !== undefined
    ? (bid + ask) / 2 : null);
  return {
    chart,
    setWindow(from, to) { span.reset(); span.window(from, to); },
    // rows: [t, live, feed, bid, ask]
    setData(rows) {
      quotes.clear();
      for (const [t, , , bid, ask] of rows) quotes.set(Math.floor(t), [bid, ask]);
      modelFeed.set(rows.map(([t, live, feedP]) => ({ time: t, value: live ?? feedP })));
      marketFeed.set(rows.map(([t, , , bid, ask]) => ({ time: t, value: mid(bid, ask) })));
      span.apply();
    },
    push(t, live, feedP, bid, ask) {
      quotes.set(Math.floor(t), [bid, ask]);
      modelFeed.push(t, live ?? feedP);
      marketFeed.push(t, mid(bid, ask));
      span.apply();
    },
    remove() { chart.remove(); },
  };
}

// The paper account's equity after each settled trade
export function equityChart(container, points, start) {
  const L = LWC();
  const chart = L.createChart(container, { ...options({ interactive: true, money: true }),
    timeScale: { ...options().timeScale,
      tickMarkFormatter: (time, type) => (type <= 2 ? new Date(time * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : clock(time)) } });
  const area = chart.addAreaSeries({ lineColor: COLORS.model, lineWidth: 2,
    topColor: "rgba(25,158,112,0.14)", bottomColor: "rgba(25,158,112,0.01)",
    priceLineVisible: false, crosshairMarkerBorderColor: COLORS.surface });
  area.createPriceLine({ price: start, color: COLORS.axis, lineWidth: 1,
    lineStyle: L.LineStyle.Solid, axisLabelVisible: true, title: "start" });
  feeder(area).set(points.map(([t, v]) => ({ time: t, value: v })));
  chart.timeScale().fitContent();
  tooltip(chart, container, [
    { label: "equity", color: COLORS.model, value: valueOf(area), format: (v) => usd(v) },
  ]);
  return chart;
}

// SVG charts for the research page --------------------------------------------------------

function svgTip(container) {
  const tip = h("div", { class: "chart-tip", role: "status" });
  container.append(tip);
  return {
    show(x, y, lines) {
      tip.replaceChildren(...lines.map((line) => (line.time
        ? h("div", { class: "tip-time" }, line.time)
        : h("div", { class: "tip-row" }, h("i", { class: "key", style: { background: line.color || "transparent" } }),
          h("b", {}, line.value), h("span", {}, line.label)))));
      tip.style.display = "block";
      const left = x + 14 + tip.offsetWidth > container.clientWidth ? x - tip.offsetWidth - 14 : x + 14;
      tip.style.left = `${Math.max(4, left)}px`;
      tip.style.top = `${Math.max(4, y - tip.offsetHeight / 2)}px`;
    },
    hide() { tip.style.display = "none"; },
  };
}

// Calibration: x is what a forecaster said, y how often Up won. On the diagonal is perfect.
export function reliabilityChart(container, series) {
  container.replaceChildren();
  container.classList.add("svg-chart");
  const width = Math.max(320, container.clientWidth);
  const height = 320;
  const m = { top: 14, right: 18, bottom: 40, left: 48 };
  const w = width - m.left - m.right;
  const hgt = height - m.top - m.bottom;
  const x = (v) => m.left + v * w;
  const y = (v) => m.top + (1 - v) * hgt;
  const svg = s("svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img",
    "aria-label": "Calibration: forecast against how often Up won" });
  for (const v of [0, 0.25, 0.5, 0.75, 1]) {
    svg.append(s("line", { x1: m.left, x2: m.left + w, y1: y(v), y2: y(v), class: "grid" }));
    svg.append(s("text", { x: m.left - 8, y: y(v) + 4, class: "tick", "text-anchor": "end", text: pct(v) }));
    svg.append(s("text", { x: x(v), y: m.top + hgt + 18, class: "tick", "text-anchor": "middle", text: pct(v) }));
  }
  svg.append(s("text", { x: m.left + w / 2, y: height - 4, class: "axis-title", "text-anchor": "middle", text: "Forecast chance of Up" }));
  svg.append(s("text", { x: 12, y: m.top + hgt / 2, class: "axis-title", "text-anchor": "middle",
    transform: `rotate(-90 12 ${m.top + hgt / 2})`, text: "How often Up won" }));
  svg.append(s("line", { x1: x(0), y1: y(0), x2: x(1), y2: y(1), class: "reference" }));
  const tip = svgTip(container);
  for (const one of series) {
    const points = one.bins.map((b) => [x(b.said), y(b.won)]);
    svg.append(s("polyline", { points: points.map((p) => p.join(",")).join(" "), fill: "none",
      stroke: one.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }));
    one.bins.forEach((b, i) => {
      const [cx, cy] = points[i];
      svg.append(s("circle", { cx, cy, r: 5, fill: one.color, stroke: COLORS.surface, "stroke-width": 2 }));
      const hit = s("circle", { cx, cy, r: 13, fill: "transparent", tabindex: 0, class: "hit" });
      const lines = [{ time: `${one.name}: forecasts of ${pct(b.lo)}–${pct(b.hi)}` },
        { value: pct(b.said, 1), label: "said, on average", color: one.color },
        { value: pct(b.won, 1), label: "Up actually won", color: "transparent" },
        { value: b.n.toLocaleString(), label: "forecasts", color: "transparent" }];
      const show = () => tip.show(cx, cy, lines);
      hit.addEventListener("pointerenter", show);
      hit.addEventListener("focus", show);
      hit.addEventListener("pointerleave", () => tip.hide());
      hit.addEventListener("blur", () => tip.hide());
      svg.append(hit);
    });
  }
  container.append(svg);
}

// Brier score by time left: the market's dot and the model's, joined. Lower is better.
export function dumbbellChart(container, rows, names) {
  container.replaceChildren();
  container.classList.add("svg-chart");
  const width = Math.max(360, container.clientWidth);
  const rowHeight = 34;
  const m = { top: 8, right: 24, bottom: 34, left: 150 };
  const height = m.top + rows.length * rowHeight + m.bottom;
  const max = Math.max(...rows.flatMap((r) => r.values.filter((v) => v !== null))) * 1.08;
  const w = width - m.left - m.right;
  const x = (v) => m.left + (v / max) * w;
  const svg = s("svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img",
    "aria-label": "Brier score by time left" });
  const ticks = [0, max / 4, max / 2, (3 * max) / 4].map((v) => Math.round(v * 100) / 100);
  for (const v of ticks) {
    svg.append(s("line", { x1: x(v), x2: x(v), y1: m.top, y2: height - m.bottom + 4, class: "grid" }));
    svg.append(s("text", { x: x(v), y: height - m.bottom + 18, class: "tick", "text-anchor": "middle", text: v.toFixed(2) }));
  }
  svg.append(s("text", { x: m.left + w / 2, y: height - 4, class: "axis-title", "text-anchor": "middle",
    text: "Brier score (lower is better)" }));
  const tip = svgTip(container);
  rows.forEach((row, i) => {
    const cy = m.top + i * rowHeight + rowHeight / 2;
    svg.append(s("text", { x: m.left - 12, y: cy + 4, class: "row-label", "text-anchor": "end", text: row.label }));
    const xs = row.values.map((v) => (v === null ? null : x(v)));
    const present = xs.filter((v) => v !== null);
    if (present.length > 1) {
      svg.append(s("line", { x1: Math.min(...present), x2: Math.max(...present), y1: cy, y2: cy,
        stroke: COLORS.axis, "stroke-width": 2 }));
    }
    // Dots closer than their own width are nudged apart vertically, so neither hides
    const crowded = present.length > 1 && Math.max(...present) - Math.min(...present) < 12;
    row.values.forEach((v, j) => {
      if (v === null) return;
      const dy = crowded ? (j - (row.values.length - 1) / 2) * 7 : 0;
      svg.append(s("circle", { cx: xs[j], cy: cy + dy, r: 5, fill: names[j].color, stroke: COLORS.surface, "stroke-width": 2 }));
    });
    const hit = s("rect", { x: m.left, y: cy - rowHeight / 2, width: w, height: rowHeight, fill: "transparent", tabindex: 0, class: "hit" });
    const lines = [{ time: `${row.label} · ${row.n.toLocaleString()} forecasts` },
      ...row.values.map((v, j) => ({ value: v === null ? "–" : v.toFixed(4), label: names[j].name, color: names[j].color }))];
    const show = () => tip.show(Math.max(...present) + 8, cy, lines);
    hit.addEventListener("pointerenter", show);
    hit.addEventListener("focus", show);
    hit.addEventListener("pointerleave", () => tip.hide());
    hit.addEventListener("blur", () => tip.hide());
    svg.append(hit);
  });
  container.append(svg);
}

// A legend: a short line or dot in each series' colour, then its name
export function legend(items) {
  return h("div", { class: "legend" }, items.map((item) => h("span", { class: "legend-item" },
    h("i", { class: `key ${item.shape || "line"} ${item.dashed ? "dashed" : ""}`, style: { background: item.dashed ? "transparent" : item.color, borderColor: item.color } }),
    item.name)));
}

// Profit per contract at each price level, one small panel per market: a dot for the mean,
// a line for ±2 standard errors, and the zero line. One neutral colour; the panels name the
// markets.
export function levelsChart(container, panels, opts = {}) {
  const describe = opts.describe || ((panel, r) => `${panel.name}, sides priced ${r.label}`);
  const lines = opts.lines || ((r) => [[`${(r.won * 100).toFixed(1)}%`, `won, at ${(r.cost * 100).toFixed(1)}¢ with the fee`], [r.n.toLocaleString(), "quotes"]]);
  container.replaceChildren();
  container.classList.add("svg-chart");
  const width = Math.max(480, container.clientWidth);
  const height = 300;
  const gap = 18;
  const m = { top: 26, right: 8, bottom: 52, left: 46 };
  const panelWidth = (width - m.left - m.right - gap * (panels.length - 1)) / panels.length;
  const values = panels.flatMap((p) => p.rows.flatMap((r) => [r.mean - r.se2, r.mean + r.se2]));
  const extent = Math.max(0.02, ...values.map(Math.abs)) * 1.1;
  const plotH = height - m.top - m.bottom;
  const y = (v) => m.top + (1 - (v + extent) / (2 * extent)) * plotH;
  const svg = s("svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img",
    "aria-label": "Profit per contract by price level" });
  const step = extent > 0.06 ? 0.04 : extent > 0.03 ? 0.02 : 0.01;
  for (let v = -Math.floor(extent / step) * step; v <= extent + 1e-9; v += step) {
    svg.append(s("line", { x1: m.left, x2: width - m.right, y1: y(v), y2: y(v), class: Math.abs(v) < 1e-9 ? "zero" : "grid" }));
    svg.append(s("text", { x: m.left - 8, y: y(v) + 4, class: "tick", "text-anchor": "end",
      text: `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v * 100).toFixed(0)}¢` }));
  }
  const tip = (() => {
    const node = h("div", { class: "chart-tip", role: "status" });
    container.append(node);
    return node;
  })();
  panels.forEach((panel, i) => {
    const left = m.left + i * (panelWidth + gap);
    svg.append(s("text", { x: left + panelWidth / 2, y: 14, class: "row-label", "text-anchor": "middle", text: panel.name }));
    const n = panel.rows.length;
    const x = (j) => left + ((j + 0.5) / n) * panelWidth;
    panel.rows.forEach((r, j) => {
      const cx = x(j);
      svg.append(s("line", { x1: cx, x2: cx, y1: y(r.mean - r.se2), y2: y(r.mean + r.se2), stroke: COLORS.ink3, "stroke-width": 2, "stroke-linecap": "round" }));
      svg.append(s("circle", { cx, cy: y(r.mean), r: 4.5, fill: COLORS.ink2, stroke: COLORS.surface, "stroke-width": 2 }));
      if (j % 2 === 0 || n < 7) {
        svg.append(s("text", { x: cx, y: height - m.bottom + 16, class: "tick", "text-anchor": "middle", text: r.label }));
      }
      const hit = s("rect", { x: cx - panelWidth / n / 2, y: m.top, width: panelWidth / n, height: plotH, fill: "transparent", tabindex: 0, class: "hit" });
      const show = () => {
        tip.replaceChildren(h("div", { class: "tip-time" }, describe(panel, r)),
          h("div", { class: "tip-row" }, h("b", {}, `${r.mean >= 0 ? "+" : "−"}${Math.abs(r.mean * 100).toFixed(2)}¢`), h("span", {}, `per contract, ±${(r.se2 * 100).toFixed(2)}¢`)),
          ...lines(r).map(([bold, text]) => h("div", { class: "tip-row" }, h("b", {}, bold), h("span", {}, text))));
        tip.style.display = "block";
        const lx = cx + 14 + tip.offsetWidth > container.clientWidth ? cx - tip.offsetWidth - 14 : cx + 14;
        tip.style.left = `${Math.max(4, lx)}px`;
        tip.style.top = `${Math.max(4, y(r.mean) - 30)}px`;
      };
      hit.addEventListener("pointerenter", show);
      hit.addEventListener("focus", show);
      hit.addEventListener("pointerleave", () => { tip.style.display = "none"; });
      hit.addEventListener("blur", () => { tip.style.display = "none"; });
      svg.append(hit);
    });
  });
  svg.append(s("text", { x: m.left + (width - m.left - m.right) / 2, y: height - 8, class: "axis-title", "text-anchor": "middle", text: opts.xTitle || "Price of the side bought (fee added on top)" }));
  container.append(svg);
}

// What a fill is worth over time, per contract: at the moment (against the fair value), a few
// seconds later (against the market's midpoint), and at settlement. One line per series, a
// dot with ±2 standard errors at each moment, and the zero line. Falling = the traders on the
// other side knew something.
export function markoutChart(container, series, moments) {
  container.replaceChildren();
  container.classList.add("svg-chart");
  const width = Math.max(420, container.clientWidth);
  const height = 280;
  const m = { top: 16, right: 24, bottom: 44, left: 52 };
  const values = series.flatMap((one) => one.points.filter((p) => p).flatMap((p) => [p.mean - (p.se2 || 0), p.mean + (p.se2 || 0)]));
  const extent = Math.max(0.02, ...values.map(Math.abs)) * 1.1;
  const plotH = height - m.top - m.bottom;
  const y = (v) => m.top + (1 - (v + extent) / (2 * extent)) * plotH;
  const plotW = width - m.left - m.right;
  const x = (j) => m.left + ((j + 0.5) / moments.length) * plotW;
  const svg = s("svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img",
    "aria-label": "Value of a fill per contract, from the fill to settlement" });
  const step = extent > 0.12 ? 0.05 : extent > 0.06 ? 0.02 : 0.01;
  for (let v = -Math.floor(extent / step) * step; v <= extent + 1e-9; v += step) {
    svg.append(s("line", { x1: m.left, x2: width - m.right, y1: y(v), y2: y(v), class: Math.abs(v) < 1e-9 ? "zero" : "grid" }));
    svg.append(s("text", { x: m.left - 8, y: y(v) + 4, class: "tick", "text-anchor": "end",
      text: `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v * 100).toFixed(0)}¢` }));
  }
  moments.forEach((label, j) => {
    svg.append(s("text", { x: x(j), y: height - m.bottom + 18, class: "tick", "text-anchor": "middle", text: label }));
  });
  svg.append(s("text", { x: m.left + plotW / 2, y: height - 6, class: "axis-title", "text-anchor": "middle",
    text: "Per contract, from the maker's side" }));
  const tip = svgTip(container);
  const offset = (i) => (i - (series.length - 1) / 2) * 8; // side by side, so error bars don't overlap
  series.forEach((one, i) => {
    const pts = one.points.map((p, j) => (p ? [x(j) + offset(i), y(p.mean)] : null)).filter((p) => p);
    if (pts.length > 1) {
      svg.append(s("polyline", { points: pts.map((p) => p.join(",")).join(" "), fill: "none", stroke: one.color, "stroke-width": 2, "stroke-linejoin": "round" }));
    }
    one.points.forEach((p, j) => {
      if (!p) return;
      const cx = x(j) + offset(i);
      if (p.se2) {
        svg.append(s("line", { x1: cx, x2: cx, y1: y(p.mean - p.se2), y2: y(p.mean + p.se2), stroke: one.color, "stroke-width": 2, "stroke-linecap": "round", opacity: 0.55 }));
      }
      svg.append(s("circle", { cx, cy: y(p.mean), r: 5, fill: one.color, stroke: COLORS.surface, "stroke-width": 2 }));
    });
  });
  moments.forEach((label, j) => {
    const hit = s("rect", { x: x(j) - plotW / moments.length / 2, y: m.top, width: plotW / moments.length, height: plotH, fill: "transparent", tabindex: 0, class: "hit" });
    const lines = [{ time: label }, ...series.map((one) => {
      const p = one.points[j];
      return { value: p ? `${p.mean >= 0 ? "+" : "−"}${Math.abs(p.mean * 100).toFixed(2)}¢${p.se2 ? ` ±${(p.se2 * 100).toFixed(2)}` : ""}` : "–", label: one.name, color: one.color };
    })];
    const show = () => tip.show(x(j) + 16, m.top + 30, lines);
    hit.addEventListener("pointerenter", show);
    hit.addEventListener("focus", show);
    hit.addEventListener("pointerleave", () => tip.hide());
    hit.addEventListener("blur", () => tip.hide());
    svg.append(hit);
  });
  container.append(svg);
}

// Effects with their uncertainty, one row each: a dot for the estimate, a line for ±2 standard
// errors, and the zero line. Labels on the left; `format` writes the axis's numbers.
export function effectChart(container, rows, opts = {}) {
  container.replaceChildren();
  container.classList.add("svg-chart");
  const format = opts.format || ((v) => v.toFixed(2));
  const width = Math.max(320, container.clientWidth);
  const rowHeight = 26;
  const m = { top: 8, right: 20, bottom: 40, left: 150 };
  const height = m.top + rows.length * rowHeight + m.bottom;
  const extent = Math.max(opts.min || 0, ...rows.flatMap((r) => [Math.abs(r.mean - (r.se2 || 0)), Math.abs(r.mean + (r.se2 || 0))])) * 1.1;
  const w = width - m.left - m.right;
  const x = (v) => m.left + ((v + extent) / (2 * extent)) * w;
  const svg = s("svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": opts.label || "Effects" });
  for (const v of [-extent / 1.1, -extent / 2.2, 0, extent / 2.2, extent / 1.1]) {
    svg.append(s("line", { x1: x(v), x2: x(v), y1: m.top, y2: height - m.bottom + 4, class: Math.abs(v) < 1e-12 ? "zero" : "grid" }));
    svg.append(s("text", { x: x(v), y: height - m.bottom + 18, class: "tick", "text-anchor": "middle", text: format(v) }));
  }
  if (opts.axis) svg.append(s("text", { x: m.left + w / 2, y: height - 4, class: "axis-title", "text-anchor": "middle", text: opts.axis }));
  const tip = svgTip(container);
  rows.forEach((r, i) => {
    const cy = m.top + i * rowHeight + rowHeight / 2;
    svg.append(s("text", { x: m.left - 10, y: cy + 4, class: "row-label", "text-anchor": "end", text: r.label }));
    if (r.se2) svg.append(s("line", { x1: x(r.mean - r.se2), x2: x(r.mean + r.se2), y1: cy, y2: cy, stroke: COLORS.ink3, "stroke-width": 2, "stroke-linecap": "round" }));
    svg.append(s("circle", { cx: x(r.mean), cy, r: 4.5, fill: r.color || COLORS.ink2, stroke: COLORS.surface, "stroke-width": 2 }));
    const hit = s("rect", { x: m.left, y: cy - rowHeight / 2, width: w, height: rowHeight, fill: "transparent", tabindex: 0, class: "hit" });
    const show = () => tip.show(x(r.mean) + 8, cy, [{ time: r.title || r.label }, ...(r.lines || [])]);
    hit.addEventListener("pointerenter", show);
    hit.addEventListener("focus", show);
    hit.addEventListener("pointerleave", () => tip.hide());
    hit.addEventListener("blur", () => tip.hide());
    svg.append(hit);
  });
  container.append(svg);
}
