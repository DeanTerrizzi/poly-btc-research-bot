// Windows: every settled window the recorder saw, what was said near the end, and its charts.

import { COLORS, legend, priceChart, probabilityChart } from "../charts.js";
import {
  api, clock, dayLabel, empty, h, pct, setText, side, signedUsd, tile, tone,
  usd,
} from "../util.js";

const MARK = { "5m": "60", "15m": "60" }; // the checkpoint compared in the table (seconds left)

export function windows(root, app) {
  const horizon = app.horizon; // the app's switch: only this length's windows
  let data = [];
  const tiles = {
    count: tile("Windows settled", "–"), up: tile("Ended Up", "–"),
    move: tile("Typical move", "–", "start to end, median"),
    model: tile("Model right, 60 s left", "–"), market: tile("Market right, 60 s left", "–"),
  };
  const rows = h("tbody");
  const detail = h("section", { class: "card detail", style: { display: "none" } });
  let charts = [];

  root.append(
    h("div", { class: "filter-row" }, h("span", { class: "hint" }, `The ${app.lengthName()} windows of the last two days the recorder saw. Click a window for its charts.`)),
    h("section", { class: "card" }, h("div", { class: "kpis five" }, Object.values(tiles))),
    detail,
    h("section", { class: "card" }, h("div", { class: "table-wrap tall" }, h("table", { class: "clickable" },
      h("thead", {}, h("tr", {}, h("th", {}, "Ended"), h("th", {}, "Window"),
        h("th", { class: "num" }, "Start price"), h("th", { class: "num" }, "End price"),
        h("th", { class: "num" }, "Move"), h("th", {}, "Outcome"),
        h("th", { class: "num" }, "Market, 60 s left"), h("th", { class: "num" }, "Model, 60 s left"),
        h("th", { class: "num" }, "Paper"), h("th", { class: "num" }, "Maker"))), rows))),
  );

  // Which side a forecast favoured, and whether that's what happened
  const right = (p, outcome) => (p === null || p === undefined ? null : (p >= 0.5) === (outcome === "up"));

  function mark(w) {
    const m = (w.marks || {})[MARK[w.h]] || {};
    const market = m.bid !== null && m.bid !== undefined && m.ask !== null && m.ask !== undefined ? (m.bid + m.ask) / 2 : null;
    return { market, model: m.live ?? m.feed ?? null };
  }

  function render() {
    const shown = data.filter((w) => w.h === horizon);
    setText(tiles.count.value, shown.length.toLocaleString());
    const ups = shown.filter((w) => w.outcome === "up").length;
    setText(tiles.up.value, shown.length ? pct(ups / shown.length) : "–");
    setText(tiles.up.note, shown.length ? `${ups} Up, ${shown.length - ups} Down` : "");
    const moves = shown.map((w) => Math.abs(w.settle - w.to_beat)).sort((a, b) => a - b);
    setText(tiles.move.value, moves.length ? usd(moves[Math.floor(moves.length / 2)]) : "–");
    for (const [key, which] of [["model", "model"], ["market", "market"]]) {
      const scored = shown.map((w) => right(mark(w)[which], w.outcome)).filter((v) => v !== null);
      setText(tiles[key].value, scored.length ? pct(scored.filter(Boolean).length / scored.length) : "–");
      setText(tiles[key].note, scored.length ? `of ${scored.length} window${scored.length === 1 ? "" : "s"}` : "not yet measured");
    }
    rows.replaceChildren(...shown.map((w) => {
      const m = mark(w);
      const move = w.settle - w.to_beat;
      const paperCell = w.paper && w.paper.pnl !== undefined
        ? h("span", { class: tone(w.paper.pnl) }, signedUsd(w.paper.pnl))
        : w.paper ? "open" : "–";
      const row = h("tr", { tabindex: 0, onclick: () => open(w), onkeydown: (e) => { if (e.key === "Enter") open(w); } },
        h("td", {}, `${dayLabel(w.end)} ${clock(w.end)}`),
        h("td", {}, w.h === "5m" ? "5-minute" : "15-minute"),
        h("td", { class: "num" }, usd(w.to_beat)), h("td", { class: "num" }, usd(w.settle)),
        h("td", { class: "num" }, signedUsd(move)),
        h("td", {}, side(w.outcome)),
        h("td", { class: "num" }, m.market === null ? "–" : pct(m.market)),
        h("td", { class: "num" }, m.model === null ? "–" : pct(m.model)),
        h("td", { class: "num" }, paperCell),
        h("td", { class: "num" }, w.maker
          ? h("span", { class: tone(w.maker.pnl), title: `${w.maker.fills} fills, ${Math.round(w.maker.volume)} contracts` }, signedUsd(w.maker.pnl))
          : "–"));
      return row;
    }));
    if (!shown.length) {
      rows.append(h("tr", {}, h("td", { colspan: 10 }, empty("No settled windows yet", "Windows appear here as the recorder sees them settle."))));
    }
  }

  async function open(w) {
    for (const chart of charts) chart.remove();
    charts = [];
    const priceBox = h("div", { class: "chart chart-price" });
    const probBox = h("div", { class: "chart chart-prob" });
    detail.style.display = "block";
    const marks = Object.entries(w.marks || {}).sort((a, b) => Number(b[0]) - Number(a[0]));
    detail.replaceChildren(
      h("div", { class: "card-head" }, h("h2", {}, `${w.h === "5m" ? "5-minute" : "15-minute"} window, ${dayLabel(w.start)} ${clock(w.start)} – ${clock(w.end)}`),
        h("button", { class: "link", onclick: () => { detail.style.display = "none"; for (const c of charts) c.remove(); charts = []; } }, "Close")),
      h("div", { class: "figures" },
        tile("Price to beat", usd(w.to_beat)), tile("Settled at", usd(w.settle), signedUsd(w.settle - w.to_beat)),
        tile("Outcome", side(w.outcome))),
      h("div", { class: "chart-head" }, h("span", { class: "chart-title" }, "BTC against the price to beat"),
        legend([{ name: "BTC above", color: COLORS.up }, { name: "below", color: COLORS.down },
          { name: "1-min average", color: COLORS.feed }, { name: "price to beat", color: COLORS.ink2, dashed: true }])),
      priceBox,
      h("div", { class: "chart-head" }, h("span", { class: "chart-title" }, "Chance of Up"),
        legend([{ name: "model", color: COLORS.model }, { name: "market", color: COLORS.market }])),
      probBox,
      marks.length ? h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {},
        h("th", {}, "Seconds left"), h("th", { class: "num" }, "Market bid / ask"), h("th", { class: "num" }, "Model (live)"),
        h("th", { class: "num" }, "Model (feed only)"))), h("tbody", {}, marks.map(([left, m]) => h("tr", {},
        h("td", {}, left), h("td", { class: "num" }, `${m.bid === null ? "–" : Math.round(m.bid * 100)} / ${m.ask === null ? "–" : Math.round(m.ask * 100)}¢`),
        h("td", { class: "num" }, m.live === null ? "–" : pct(m.live, 1)), h("td", { class: "num" }, m.feed === null ? "–" : pct(m.feed, 1))))))) : null);
    detail.scrollIntoView({ behavior: "smooth", block: "start" });
    const price = priceChart(priceBox);
    const prob = probabilityChart(probBox);
    charts = [price, prob];
    price.setWindow(w.start - (w.h === "5m" ? 60 : 120), w.end, w.to_beat, w.start);
    prob.setWindow(w.start, w.end);
    try {
      const series = await api(`/api/series?slug=${encodeURIComponent(w.slug)}`);
      price.setData(series.price, series.feed);
      prob.setData(series.prob);
    } catch (e) { /* the charts stay empty */ }
  }

  async function refresh() {
    try { data = (await api(`/api/windows?days=2&h=${horizon}`)).windows; } catch (e) { return; }
    render();
  }

  refresh();
  const timer = setInterval(refresh, 30_000);
  return { destroy() { clearInterval(timer); for (const c of charts) c.remove(); } };
}
