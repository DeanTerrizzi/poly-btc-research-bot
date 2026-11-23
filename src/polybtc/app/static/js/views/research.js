// Research: the calibration reports, drawn. History (30 days, minute-by-minute market prices)
// and Recorded (the live model, against quotes exact to the second).

import { COLORS, dumbbellChart, effectChart, legend, levelsChart, markoutChart, reliabilityChart } from "../charts.js";
import {
  api, ago, cents, empty, h, num, pct, post, recall, remember, side, signedCents, signedUsd, tile,
  tone, usd,
} from "../util.js";

// A chart with a table twin, switched by a small toggle
function chartCard(title, hint, keys, drawChart, buildTable) {
  const body = h("div", { class: "chart-body" });
  let mode = recall(`research.${title}`, "chart");
  const toggle = h("div", { class: "segmented small" });
  const draw = () => {
    for (const b of toggle.children) b.classList.toggle("active", b.dataset.value === mode);
    body.replaceChildren();
    if (mode === "chart") {
      const box = h("div", { class: "svg-box" });
      body.append(box);
      requestAnimationFrame(() => drawChart(box));
    } else body.append(h("div", { class: "table-wrap" }, buildTable()));
  };
  for (const [value, label] of [["chart", "Chart"], ["table", "Table"]]) {
    toggle.append(h("button", { "data-value": value, onclick: () => { mode = value; remember(`research.${title}`, mode); draw(); } }, label));
  }
  const node = h("section", { class: "card" },
    h("div", { class: "card-head" }, h("h2", {}, title), toggle),
    h("p", { class: "hint" }, hint), keys ? legend(keys) : null, body);
  node.redraw = draw;
  draw();
  return node;
}

function brierTable(rows, columns, lowerIsBetterNote = true) {
  const best = columns.map((_, i) => Math.min(...rows.map((r) => r.scores[i]).filter((v) => v !== null && v !== undefined)));
  return h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Forecaster"), columns.map((c) => h("th", { class: "num" }, c)))),
    h("tbody", {}, rows.map((r) => h("tr", { class: r.name === "market" ? "market-row" : "" },
      h("td", {}, r.name === "market" ? h("span", { class: "who" }, h("i", { class: "key dot", style: { background: COLORS.market } }), "Market")
        : h("span", { class: "who" }, h("i", { class: "key dot", style: { background: COLORS.model } }), r.name)),
      r.scores.map((v, i) => h("td", { class: `num ${v === best[i] ? "best" : ""}` },
        v === null || v === undefined ? "–" : v.toFixed(4), v === best[i] ? h("span", { class: "best-tag" }, "best") : null))))),
    lowerIsBetterNote ? h("caption", {}, "Brier score: lower is better; always saying 50% scores 0.250.") : null);
}

function verdict(rows, columns, ours) {
  const market = rows.find((r) => r.name === "market");
  const model = rows.find((r) => r.name === ours);
  if (!market || !model) return null;
  const wins = columns.filter((_, i) => model.scores[i] !== null && market.scores[i] !== null && model.scores[i] < market.scores[i]);
  const text = wins.length === 0
    ? `The market's own prices forecast better than ${ours} in every column. No edge yet.`
    : wins.length === columns.length
      ? `${ours} forecasts better than the market in every column. Worth paper trading closely.`
      : `${ours} beats the market in ${wins.join(", ")} only.`;
  return h("div", { class: `verdict ${wins.length === 0 ? "bad" : wins.length === columns.length ? "ok" : "warn"}` },
    h("i", { class: "status-icon" }), h("div", {}, h("b", {}, "What it says: "), text));
}

function tradesTable(trades, splits) {
  const statCells = (stats) => (stats
    ? [h("td", { class: "num" }, num(stats.n)), h("td", { class: "num" }, pct(stats.won)),
      h("td", { class: "num" }, cents(stats.cost, 1)),
      h("td", { class: `num ${tone(stats.mean)}` }, `${signedCents(stats.mean, 2)} ± ${cents(stats.se2, 2)}`),
      h("td", { class: `num ${tone(stats.total)}` }, signedUsd(stats.total))]
    : [h("td", { class: "num muted", colspan: 5 }, "no trades")]);
  const head = h("tr", {}, h("th", {}, "Model"), h("th", { class: "num" }, "Edge needed"),
    splits.length > 1 ? h("th", {}, "Days") : null, h("th", { class: "num" }, "Trades"), h("th", { class: "num" }, "Won"),
    h("th", { class: "num" }, "Avg cost"), h("th", { class: "num" }, "Per trade"), h("th", { class: "num" }, "Total"));
  return h("table", {}, h("thead", {}, head), h("tbody", {}, trades.map((t) => h("tr", {},
    h("td", {}, t.model), h("td", { class: "num" }, cents(t.threshold)),
    splits.length > 1 ? h("td", {}, t.split) : null, statCells(t.stats)))),
  h("caption", {}, "One contract per trade, held to settlement, after fees. ± is two standard errors: a total inside it may be luck."));
}

function calibrationTable(series) {
  return h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Forecaster"), h("th", { class: "num" }, "Forecasts of"),
    h("th", { class: "num" }, "Said"), h("th", { class: "num" }, "Up won"), h("th", { class: "num" }, "Forecasts"))),
  h("tbody", {}, series.flatMap((one) => one.bins.map((b) => h("tr", {}, h("td", {}, one.name),
    h("td", { class: "num" }, `${pct(b.lo)}–${pct(b.hi)}`), h("td", { class: "num" }, pct(b.said, 1)),
    h("td", { class: "num" }, pct(b.won, 1)), h("td", { class: "num" }, num(b.n)))))));
}

function byLeftTable(rows, names) {
  return h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Window, time left"), h("th", { class: "num" }, "Forecasts"),
    names.map((n) => h("th", { class: "num" }, n.name)))),
  h("tbody", {}, rows.map((r) => h("tr", {}, h("td", {}, r.label), h("td", { class: "num" }, num(r.n)),
    r.values.map((v) => h("td", { class: "num" }, v === null ? "–" : v.toFixed(4)))))));
}

function historyView(s) {
  const best = s.best;
  const nodes = [];
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("Days", s.days.count, `${s.days.first} to ${s.days.last}`),
    tile("Windows", num(Object.values(s.windows).reduce((a, b) => a + b, 0)), Object.entries(s.windows).map(([hz, n]) => `${num(n)} ${hz === "5m" ? "five" : "fifteen"}-minute`).join(", ")),
    tile("Forecasts", num(s.forecasts), "one per window per whole minute"),
    tile("Feed check", s.feed_check ? `${pct(s.feed_check.exact / s.feed_check.of)}` : "–",
      s.feed_check ? `${num(s.feed_check.exact)} of ${num(s.feed_check.of)} official prices matched to the cent` : "")),
  verdict(s.brier, s.columns, best),
  s.days.check ? h("p", { class: "hint" }, `Models are chosen on the explore days (${s.days.explore[0]} to ${s.days.explore[1]}) and checked on the rest (${s.days.check[0]} to ${s.days.check[1]}). Best on explore: ${best}, ranked ${s.best_check_rank} of ${s.model_count} on check days.`) : null));

  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Brier score by model")),
    h("p", { class: "hint" }, "The average squared gap between a forecast and what happened (1 for Up, 0 for Down). The market's forecast is the middle of what Up and Down cost."),
    h("div", { class: "table-wrap" }, brierTable(s.brier, s.columns))));

  const names = [{ name: "market", color: COLORS.market }, { name: best, color: COLORS.model }];
  const leftRows = s.by_left.map((r) => ({ label: `${r.horizon === "5m" ? "5m" : "15m"} · ${r.label}`, n: r.n, values: [r.market, r.model] }));
  const calSeries = [{ name: best, color: COLORS.model, bins: s.calibration.model },
    { name: "market", color: COLORS.market, bins: s.calibration.market }];
  const charts = [
    chartCard("Brier score by time left", "Closer to the end, both get better. The market's dot to the left of the model's means the market forecast better.",
      [{ name: "market", color: COLORS.market, shape: "dot" }, { name: best, color: COLORS.model, shape: "dot" }],
      (box) => dumbbellChart(box, leftRows, names), () => byLeftTable(leftRows, names)),
    chartCard("Calibration", "When a forecaster said X%, how often did Up win? Points on the diagonal are perfectly calibrated.",
      [{ name: best, color: COLORS.model, shape: "dot" }, { name: "market", color: COLORS.market, shape: "dot" },
        { name: "perfect", color: COLORS.ink3 }],
      (box) => reliabilityChart(box, calSeries), () => calibrationTable(calSeries)),
  ];
  nodes.push(h("div", { class: "grid-2" }, charts));
  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Backtest trades")),
    h("p", { class: "hint" }, "Buying whichever side a model thought cheap by more than the edge needed, at the market's minute-by-minute prices."),
    h("div", { class: "table-wrap tall" }, tradesTable(s.trades, ["explore", "check"]))));
  return { nodes, charts };
}

function pairCheckCard(s) {
  const lines = [];
  for (const [key, title] of [["pairs", "Polymarket 15-minute against Kalshi (the same bet)"],
    ["ladder", "Polymarket 5-minute against 15-minute ending together"]]) {
    const p = s[key];
    if (!p) continue;
    lines.push(h("div", { class: "kv" }, h("span", {}, title), h("b", {}, `${num(p.seconds)} seconds checked`)));
    lines.push(h("p", { class: "hint" }, p.sure
      ? `A pair cost under $1 after both fees in ${num(p.sure)} of them (${pct(p.share, 1)}), ${num(p.episodes)} separate times lasting ${p.median_run} s typically (${p.longest_run} s at most). Profit per $1 pair: median ${cents(p.median_profit, 2)}, max ${cents(p.max_profit, 2)}.${p.median_size ? ` Kalshi offered ${num(Math.round(p.median_size))} contracts typically.` : ""}`
      : "Never under $1 after fees so far."));
  }
  if (!lines.length) return null;
  return h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Live pair checks"),
    h("span", { class: "hint" }, "Every second the recorder read both prices: did a pair that pays at least $1 cost less than $1?")), lines);
}

function recordedView(s) {
  const nodes = [];
  const pairs = pairCheckCard(s);
  if (pairs) nodes.push(pairs);
  if (!s.forecasts) {
    nodes.push(h("section", { class: "card" }, empty("Nothing recorded with live prices yet",
      "The recorder saves live exchange prices and quotes every second. Give it a week or two, then make this report again.")));
    return { nodes, charts: [] };
  }
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("Days", s.days.count, `${s.days.first} to ${s.days.last}`),
    tile("Windows", num(s.windows)),
    tile("Forecasts", num(s.forecasts), `every ${s.step} seconds of each window`),
    tile("Live estimate vs BRTI", s.nowcast ? signedUsd(s.nowcast.mean) : "–", s.nowcast ? `give or take ${usd(s.nowcast.rms)}, ${num(s.nowcast.checks)} checks` : "")),
  verdict(s.brier, s.columns, "live"),
  s.windows < 500 ? h("p", { class: "hint" }, `Only ${num(s.windows)} windows so far: too few to judge. Differences this small are mostly luck until there are a few thousand.`) : null));
  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Brier score")),
    h("p", { class: "hint" }, "live uses the exchanges' prices; feed uses Polymarket's 1-minute average alone."),
    h("div", { class: "table-wrap" }, brierTable(s.brier, s.columns))));
  const names = [{ name: "market", color: COLORS.market }, { name: "feed", color: COLORS.feed }, { name: "live", color: COLORS.model }];
  const leftRows = s.by_left.map((r) => ({ label: `${r.horizon} · ${r.label}`, n: r.n, values: [r.market, r.feed, r.live] }));
  const calSeries = [{ name: "live", color: COLORS.model, bins: s.calibration.live },
    { name: "market", color: COLORS.market, bins: s.calibration.market }];
  const charts = [
    chartCard("Brier score by time left", "Lower is better.",
      names.map((n) => ({ ...n, shape: "dot" })),
      (box) => dumbbellChart(box, leftRows, names), () => byLeftTable(leftRows, names)),
    chartCard("Calibration", "When a forecaster said X%, how often did Up win?",
      [{ name: "live", color: COLORS.model, shape: "dot" }, { name: "market", color: COLORS.market, shape: "dot" },
        { name: "perfect", color: COLORS.ink3 }],
      (box) => reliabilityChart(box, calSeries), () => calibrationTable(calSeries)),
  ];
  nodes.push(h("div", { class: "grid-2" }, charts));
  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Backtest trades at the live quotes")),
    h("div", { class: "table-wrap" }, tradesTable(s.trades, ["all"]))));
  return { nodes, charts };
}

const statCells = (st) => (st
  ? [h("td", { class: "num" }, num(st.n)), h("td", { class: "num" }, pct(st.won)),
    h("td", { class: `num ${tone(st.mean)}` }, `${signedCents(st.mean, 2)} ± ${cents(st.se2, 2)}`)]
  : [h("td", { class: "num muted", colspan: 3 }, "none")]);

function ruleTag(r) {
  const e = r.explore && r.explore.mean;
  const c = r.check && r.check.mean;
  if (e === undefined || c === undefined || e === null || c === null) return h("span", { class: "tag" }, "too few");
  // With 15 rules tested, one will look good by luck on a small sample: no verdict of profit
  // without at least 100 check-day trades
  if (r.check.n < 100 && (e > 0 || c > 0)) return h("span", { class: "status neutral" }, h("i", { class: "status-icon" }), "too few to tell");
  const sure = (st) => st.mean - st.se2 > 0;
  if (e > 0 && c > 0) return h("span", { class: `status ${sure(r.check) ? "ok" : "warn"}` }, h("i", { class: "status-icon" }), sure(r.check) ? "profit, both" : "profit, within noise");
  if (e < 0 && c < 0) return h("span", { class: "status bad" }, h("i", { class: "status-icon" }), "loses");
  return h("span", { class: "status warn" }, h("i", { class: "status-icon" }), "didn't hold");
}

function strategiesView(s) {
  const nodes = [];
  const d = s.days;
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("Days", d.count, `${d.first} to ${d.last}`),
    tile("Polymarket windows", num(Object.values(s.markets.polymarket).reduce((a, b) => a + b, 0)),
      Object.entries(s.markets.polymarket).map(([hz, n]) => `${num(n)} ${hz}`).join(", ")),
    s.markets.kalshi === null || s.markets.kalshi === undefined
      ? tile("Kalshi", "–", "Kalshi lists only 15-minute windows: see the 15-minute report")
      : tile("Kalshi windows", num(s.markets.kalshi), "15-minute, the same bet as Polymarket's"),
    s.strikes_match ? tile("Same starting price", `${num(s.strikes_match.same)} of ${num(s.strikes_match.of)}`, "Kalshi against Polymarket, 15m")
      : tile("Same starting price", "–", "a Kalshi check: 15-minute report")),
  s.brier_15m ? h("p", { class: "hint", style: { marginTop: "12px" } },
    `Whose price forecast better, at the same moments of the same windows: Polymarket ${s.brier_15m.polymarket.toFixed(4)}, Kalshi ${s.brier_15m.kalshi.toFixed(4)} (Brier, lower is better).`) : null));

  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Sure-profit pairs"),
    h("span", { class: "hint" }, "Two markets settling at the same second on the same index. Up on the lower starting price plus Down on the higher pays at least $1, so any moment the pair cost under $1 after both taker fees was a sure profit, if both could be bought at once.")),
  h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Pair"),
    h("th", { class: "num" }, "Moments"), h("th", { class: "num" }, "Under $1"), h("th", { class: "num" }, "Over 1¢"),
    h("th", { class: "num" }, "Median profit"), h("th", { class: "num" }, "Largest"),
    h("th", { class: "num" }, "Pairs bought"), h("th", { class: "num" }, "Profit each"), h("th", { class: "num" }, "Total"))),
  h("tbody", {}, s.pairs.map((p) => {
    const a = p.first_per_pair.all;
    return h("tr", {}, h("td", {}, p.pair), h("td", { class: "num" }, num(p.moments)),
      h("td", { class: "num" }, `${num(p.sure)} (${pct(p.moments ? p.sure / p.moments : 0, 1)})`),
      h("td", { class: "num" }, num(p.sure_1c)),
      h("td", { class: "num" }, p.median_profit === null ? "–" : cents(p.median_profit, 2)),
      h("td", { class: "num" }, p.max_profit === null ? "–" : cents(p.max_profit, 1)),
      h("td", { class: "num" }, a ? num(a.n) : "0"),
      h("td", { class: `num ${a ? tone(a.mean) : ""}` }, a ? signedCents(a.mean, 2) : "–"),
      h("td", { class: `num ${a ? tone(a.total) : ""}` }, a ? signedUsd(a.total) : "–"));
  })), h("caption", {}, "Prices are once a minute, so the two legs may not be from the same second; the recorder checks this live, second by second (Recorded tab). Sizes: Kalshi shows thousands of contracts at its best price, and Polymarket's (30-second-old) book a few hundred.")))));

  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Trading rules")),
    h("p", { class: "hint" }, "One contract per trade at the price on offer, after the taker fee, held to settlement. Explore days are for choosing, check days for confirming. ± is two standard errors: inside it, a result may be luck."),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Rule"),
      h("th", { class: "num" }, "Explore trades"), h("th", { class: "num" }, "Won"), h("th", { class: "num" }, "Per trade"),
      h("th", { class: "num" }, "Check trades"), h("th", { class: "num" }, "Won"), h("th", { class: "num" }, "Per trade"),
      h("th", {}, "Verdict"))),
    h("tbody", {}, s.rules.map((r) => h("tr", {},
      h("td", { class: "wrap" }, h("div", { class: "rule-name" }, r.name), h("div", { class: "rule-desc" }, r.description)),
      statCells(r.explore), statCells(r.check), h("td", {}, ruleTag(r)))))))));

  const markets = ["PM 5m", "PM 15m", "Kalshi 15m"];
  const panels = markets.map((name) => ({ name, rows: s.price_levels.filter((r) => r.market === name && r.phase === "all")
    .map((r) => ({ label: `${Math.round(r.lo * 100)}–${Math.round(r.hi * 100)}¢`, mean: r.mean, se2: r.se2, won: r.won, cost: r.avg_cost, n: r.n })) }))
    .filter((p) => p.rows.length);
  const levelsTable = () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Market"), h("th", { class: "num" }, "Price"),
    h("th", { class: "num" }, "Quotes"), h("th", { class: "num" }, "Won"), h("th", { class: "num" }, "Cost with fee"), h("th", { class: "num" }, "Per contract"))),
  h("tbody", {}, panels.flatMap((p) => p.rows.map((r) => h("tr", {}, h("td", {}, p.name), h("td", { class: "num" }, r.label),
    h("td", { class: "num" }, num(r.n)), h("td", { class: "num" }, pct(r.won, 1)), h("td", { class: "num" }, cents(r.cost, 1)),
    h("td", { class: `num ${tone(r.mean)}` }, `${signedCents(r.mean, 2)} ± ${cents(r.se2, 2)}`))))));
  const levels = chartCard("Buying at each price level", "Every quoted moment, either side, grouped by its price: what one contract returned after the taker fee. Below the zero line loses money. Cheap long shots win less often than their price says.",
    null, (box) => levelsChart(box, panels), levelsTable);
  nodes.push(levels);

  const m = s.makers;
  if (m && m.rows.length) {
    const bucketLabel = (b) => (b === "all" ? "all prices" : `${Math.round(b[0] * 100)}–${Math.round(b[1] * 100)}¢`);
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Makers against takers on Kalshi"),
      h("span", { class: "hint" }, `Every Kalshi trade from ${m.days.length} day${m.days.length === 1 ? "" : "s"} (${m.days[0]} to ${m.days[m.days.length - 1]}), settled. A taker bought a side at the price shown; the maker sold it. Makers pay no fee on this market.`)),
    h("div", { class: "table-wrap tall" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "When"), h("th", { class: "num" }, "Taker paid"),
      h("th", { class: "num" }, "Contracts"), h("th", { class: "num" }, "Windows"), h("th", { class: "num" }, "Maker earned"),
      h("th", { class: "num" }, "Taker earned, after fee"))),
    h("tbody", {}, m.rows.map((row) => h("tr", {}, h("td", {}, row.phase === "late" ? "last 2 minutes" : row.phase === "early" ? "before that" : "all"),
      h("td", { class: "num" }, bucketLabel(row.bucket)), h("td", { class: "num" }, num(Math.round(row.contracts))),
      h("td", { class: "num" }, num(row.windows)),
      h("td", { class: `num ${tone(row.maker)}` }, `${signedCents(row.maker, 2)} ± ${cents(row.se2, 2)}`),
      h("td", { class: `num ${tone(row.taker)}` }, signedCents(row.taker, 2)))))))));
  }

  const streaks = Object.entries(s.streaks || {}).map(([k, v]) => `${k}: ${pct(v.same, 1)} of ${num(v.n)}`).join(" · ");
  nodes.push(h("p", { class: "hint" }, `Windows that ended the same way as the one before: ${streaks}. (Half would mean no pattern.)`));
  return { nodes, charts: [levels] };
}

// "+1.23¢ ± 0.45¢", or "+1.23¢ (1 window)" when there's nothing to compare it with
const plusMinus = (st, digits = 2) => (!st ? "–" : st.se2 === null || st.se2 === undefined
  ? `${signedCents(st.mean, digits)} (1 window)` : `${signedCents(st.mean, digits)} ± ${cents(st.se2, digits)}`);

function makingView(s) {
  const nodes = [];
  if (!s.flow) {
    nodes.push(h("section", { class: "card" }, empty("No streamed trades yet",
      "The recorder saves Polymarket's trades once API keys are in .env. Check with: uv run polybtc-account check")));
    return { nodes, charts: [] };
  }
  const f = s.flow;
  const ours = s.replay[0];
  const traded = (ours.windows || {}).n || 0;
  const all = f.groups.find((g) => g.name === "all");
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("Days recorded with trades", s.days.count, `${s.days.first} to ${s.days.last}`),
    tile("Trades with a known result", num(f.prints), all ? `${num(Math.round(all.contracts))} contracts, ${num(all.windows)} windows` : ""),
    tile("Windows our maker traded", num(traded), `${num(ours.fills)} fills, ${num(Math.round(ours.volume))} contracts`),
    tile("Our maker, per contract", ours.per_contract ? signedCents(ours.per_contract.mean, 2) : "–",
      ours.per_contract ? (ours.per_contract.se2 === null ? "one window: no error bar yet" : `± ${cents(ours.per_contract.se2, 2)} (two standard errors)`) : "")),
  traded < s.enough
    ? h("div", { class: "verdict neutral", style: { marginTop: "12px" } }, h("i", { class: "status-icon" }), h("div", {},
      h("b", {}, "Too few to tell. "), `${traded} window${traded === 1 ? "" : "s"} traded so far; ${s.enough} is the least worth judging. The recorder adds about 380 windows a day while it runs, so this fills in quickly. Make the report again later.`))
    : null));

  const moments = ["at the fill", "10 s later", "60 s later", "at settlement"];
  const point = (st) => (st ? { mean: st.mean, se2: st.se2 } : null);
  const series = [
    { name: "our maker (default rule)", color: COLORS.model,
      points: [point(ours.edge), point(ours.markouts["10"]), point(ours.markouts["60"]), point(ours.per_contract)] },
    { name: "every real maker", color: COLORS.market,
      points: [point(f.edge), point(f.markouts["10"]), point(f.markouts["60"]), point(all)] },
  ];
  const markoutTable = () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Who"), moments.map((m) => h("th", { class: "num" }, m)))),
    h("tbody", {}, series.map((one) => h("tr", {}, h("td", {}, h("span", { class: "who" }, h("i", { class: "key dot", style: { background: one.color } }), one.name)),
      one.points.map((p) => h("td", { class: `num ${p ? tone(p.mean) : ""}` }, plusMinus(p)))))),
    h("caption", {}, "At the fill: the price against the fair value then (Kalshi's midpoint for 15m, the live model for 5m). Later: against Polymarket's midpoint. At settlement: what it paid."));
  const chart = chartCard("What a fill is worth, from the moment to settlement",
    "Per contract, from the maker's side. A maker earns its edge at the fill; if the line then falls, the traders who took its orders knew something (adverse selection). Above zero at settlement is profit: makers pay no fee.",
    series.map((one) => ({ name: one.name, color: one.color, shape: "dot" })),
    (box) => markoutChart(box, series, moments), markoutTable);
  nodes.push(chart);

  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Our maker, replayed"),
    h("span", { class: "hint" }, "Each variant replays the same recorded seconds: it rests a bid and an ask around the fair value, and is filled only by real trades that would have reached it through the queue. Several variants were tried, so the best one flatters itself.")),
  h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Variant"),
    h("th", { class: "num" }, "Windows"), h("th", { class: "num" }, "Fills"), h("th", { class: "num" }, "Contracts"),
    h("th", { class: "num" }, "Per contract"), h("th", { class: "num" }, "Per window"), h("th", { class: "num" }, "Edge at fill"),
    h("th", { class: "num" }, "60 s later"), h("th", { class: "num" }, "Crossed"))),
  h("tbody", {}, s.replay.map((r) => h("tr", {}, h("td", {}, r.name),
    h("td", { class: "num" }, num((r.windows || {}).n || 0)), h("td", { class: "num" }, num(r.fills)),
    h("td", { class: "num" }, num(Math.round(r.volume))),
    h("td", { class: `num ${tone((r.per_contract || {}).mean)}` }, plusMinus(r.per_contract)),
    h("td", { class: `num ${tone((r.windows || {}).mean)}` }, r.windows ? signedUsd(r.windows.mean) : "–"),
    h("td", { class: "num" }, r.edge ? signedCents(r.edge.mean, 2) : "–"),
    h("td", { class: `num ${tone((r.markouts["60"] || {}).mean)}` }, r.markouts["60"] ? signedCents(r.markouts["60"].mean, 2) : "–"),
    h("td", { class: "num" }, r.crossed_share === null ? "–" : pct(r.crossed_share))))))),
  h("p", { class: "hint" }, "Crossed: the share of contracts filled because the market moved through the order, which happens when the price is moving against it.")));

  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "The real makers"),
    h("span", { class: "hint" }, "Every recorded Polymarket trade: what the side whose order was resting made per contract, held to settlement.")),
  h("div", { class: "table-wrap tall" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Trades"),
    h("th", { class: "num" }, "Count"), h("th", { class: "num" }, "Windows"), h("th", { class: "num" }, "Contracts"), h("th", { class: "num" }, "Maker made"))),
  h("tbody", {}, f.groups.map((g) => h("tr", {}, h("td", {}, g.name), h("td", { class: "num" }, num(g.n)), h("td", { class: "num" }, num(g.windows)),
    h("td", { class: "num" }, num(Math.round(g.contracts))),
    h("td", { class: `num ${tone(g.mean)}` }, plusMinus(g))))))),
  h("p", { class: "hint" }, "Takers by intent: ", Object.entries(f.taker_intents).map(([k, v]) => `${k.toLowerCase().replace(/_/g, " ")} ${pct(v)}`).join(" · "))));

  const ll = s.lead_lag;
  if (ll) {
    const NAMES = { model: "Our live model", kalshi: "Kalshi's midpoint", coinbase: "Coinbase", kraken: "Kraken", cryptocom: "Crypto.com", bitstamp: "Bitstamp (polled)" };
    const verdictOf = (row) => {
      const present = row.filter((c) => c !== null);
      if (!present.length) return "–";
      const lag = ll.lags[row.indexOf(Math.max(...present))];
      if (lag === 0) return "same second";
      return lag > 0 ? `${lag} s before Polymarket` : `${-lag} s after Polymarket`;
    };
    const rows = [];
    for (const horizon of ["5m", "15m"]) {
      for (const [source, row] of Object.entries(ll[horizon] || {})) {
        const present = row.filter((c) => c !== null);
        const peak = present.length ? Math.max(...present) : null;
        rows.push(h("tr", {}, h("td", {}, horizon), h("td", {}, NAMES[source] || source),
          row.map((c) => h("td", { class: `num ${c !== null && c === peak ? "best" : ""}` }, c === null ? "–" : c.toFixed(2))),
          h("td", {}, verdictOf(row))));
      }
    }
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Who moves first"),
      h("span", { class: "hint" }, "Each recorded second: how well a source's move matches Polymarket's midpoint move k seconds later (correlation, 1 = in lockstep). The largest number in a row says who moved first. A fair value that moves after Polymarket is stale, and a maker quoting around it gets picked off.")),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Window"), h("th", {}, "Source"),
      ll.lags.map((k) => h("th", { class: "num" }, k === 0 ? "same s" : k > 0 ? `${k} s before` : `${-k} s after`)),
      h("th", {}, "Moves"))), h("tbody", {}, rows)))));
  }
  const tp = s.tape;
  if (tp && tp.groups && tp.groups.all) {
    const g = tp.groups;
    const label = { sent: "Sent by the live stream (true side)", hidden: "Hidden from the stream (side guessed)", all: "Every trade" };
    const span = (r) => (r.hi === null ? `${r.lo}+ s` : `${r.lo}–${r.hi} s`);
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Every trade, and would speed help?"),
      h("span", { class: "hint" }, `Polymarket's public tape (${tp.days.join(", ")}) has every trade; the live stream leaves out about a third, mostly fast sweeps, so the numbers above flatter the makers. Here: what resting orders made on all of them, held to settlement, with the stream's true side where it sent the trade and the tape's guess where it didn't (right ${tp.guessed_right === null ? "–" : pct(tp.guessed_right)} of the time, so the hidden row leans toward zero).`)),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Trades"), h("th", { class: "num" }, "Share of volume"), h("th", { class: "num" }, "Makers made a contract"))),
      h("tbody", {}, ["sent", "hidden", "all"].filter((k) => g[k]).map((k) => h("tr", {}, h("td", {}, label[k]),
        h("td", { class: "num" }, pct(g[k].contracts / g.all.contracts, 1)), h("td", { class: `num ${tone(g[k].mean)}` }, plusMinus(g[k]))))))),
    h("div", { class: "grid-2", style: { marginTop: "12px" } },
      h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Price still for"), h("th", { class: "num" }, "Volume"), h("th", { class: "num" }, "Makers made"))),
        h("tbody", {}, tp.still.map((r) => h("tr", {}, h("td", {}, span(r)), h("td", { class: "num" }, pct(r.share, 1)), h("td", { class: `num ${tone(r.mean)}` }, plusMinus(r))))))),
      h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Step aside after a move for"), h("th", { class: "num" }, "Volume kept"), h("th", { class: "num" }, "Makers made"))),
        h("tbody", {}, tp.step_aside.map((r) => h("tr", {}, h("td", {}, r.seconds ? `${r.seconds} s` : "never"), h("td", { class: "num" }, pct(r.share, 1)), h("td", { class: `num ${tone(r.mean)}` }, plusMinus(r)))))))),
    h("p", { class: "hint" }, "\"Still for\": time since the last trade at a different price. A maker fast enough to pull its orders for a moment after every price move keeps only the calmer fills (right table). If those did no better, speed alone isn't an edge: what separates the makers who make money is more likely their place in the queue, having rested at a price before it became the best.")));
  }
  return { nodes, charts: [chart] };
}

function tapeView(s) {
  const nodes = [];
  const d = s.days;
  if (!d.count) {
    nodes.push(h("section", { class: "card" }, empty("No trade tape yet",
      "Download it with: uv run polybtc-tape download (about 15 seconds a day). The hourly history job then keeps it up to date.")));
    return { nodes, charts: [] };
  }
  const markOf = (left, price) => s.marks.find((r) => r.left === left && r.price === price);
  const askOf = (left, price) => ((s.asks || {}).rows || []).find((r) => r.left === left && r.price === price);
  const best = s.best ? markOf(s.best.left, s.best.price) : null;
  const bestAsk = best ? askOf(best.left, best.price) : null;
  const where = (r) => `the last ${r.left} s at ${Math.round(r.price * 100)}¢`;
  const tone3 = (st) => (!st || st.n < s.enough ? "neutral" : st.mean - (st.se2 || 0) > 0 ? "ok" : st.mean > 0 ? "warn" : "bad");
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("Days of trades", d.count, `${d.first} to ${d.last}`),
    tile("Trades", num(s.trades), `in ${num(s.windows)} settled windows`),
    tile("Surest late favourite, check days", best && best.check ? plusMinus(best.check) : "–",
      best ? `per contract, buying at ${where(best)}` : "needs 100+ explore windows"),
    tile("Could it be bought?", bestAsk && bestAsk.stats ? pct(bestAsk.share) : "–",
      bestAsk ? `of ${num(s.asks.windows)} recorded windows had that ask` : "needs recorded quotes")),
  best ? h("div", { class: `verdict ${tone3(best.check)}`, style: { marginTop: "12px" } },
    h("i", { class: "status-icon" }), h("div", {}, h("b", {}, "What it says: "),
      !best.check || best.check.n < s.enough
        ? `buying the favourite at ${where(best)} was the surest on explore days, but there aren't ${s.enough} check-day windows yet.`
        : best.check.mean - (best.check.se2 || 0) > 0
          ? [`buying the favourite at ${where(best)} paid on explore days and again on check days, beyond the noise (${plusMinus(best.check)} a contract over ${num(best.check.n)} windows). `,
            h("b", {}, "But the trade tape can't say whether that price could be bought: "),
            bestAsk && bestAsk.stats ? `on recorded days an ask was there in ${pct(bestAsk.share)} of windows (${num(bestAsk.stats.n)} of ${num(s.asks.windows)}).` : "the recorder's quotes will tell."]
          : best.check.mean > 0
            ? `buying the favourite at ${where(best)} stayed positive on check days, but within the noise (${plusMinus(best.check)}).`
            : `buying the favourite at ${where(best)} lost on check days (${plusMinus(best.check)}). No edge.`)) : null));

  const prices = [0.99, 0.98, 0.97, 0.95];
  const lefts = [10, 30, 60, 120];
  const panels = prices.map((price) => ({ name: `Favourite at ${Math.round(price * 100)}¢`,
    rows: lefts.map((left) => markOf(left, price)).filter((r) => r && r.all)
      .map((r) => ({ label: `${r.left} s`, mean: r.all.mean, se2: r.all.se2 || 0, won: r.all.won, cost: r.all.cost, n: r.all.n, losses: r.all.losses })) }))
    .filter((p) => p.rows.length);
  const marksTable = () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Time left"), h("th", { class: "num" }, "Price"),
    h("th", { class: "num" }, "Explore windows"), h("th", { class: "num" }, "Lost"), h("th", { class: "num" }, "Per contract"),
    h("th", { class: "num" }, "Check windows"), h("th", { class: "num" }, "Lost"), h("th", { class: "num" }, "Per contract"),
    h("th", { class: "num" }, "Break-even losses"))),
  h("tbody", {}, s.marks.map((r) => h("tr", {},
    h("td", {}, `last ${r.left} s`, best === r ? h("span", { class: "best-tag" }, "surest on explore") : null),
    h("td", { class: "num" }, cents(r.price)),
    h("td", { class: "num" }, r.explore ? num(r.explore.n) : "0"), h("td", { class: "num" }, r.explore ? num(r.explore.losses) : "–"),
    h("td", { class: `num ${tone((r.explore || {}).mean)}` }, plusMinus(r.explore)),
    h("td", { class: "num" }, r.check ? num(r.check.n) : "0"), h("td", { class: "num" }, r.check ? num(r.check.losses) : "–"),
    h("td", { class: `num ${tone((r.check || {}).mean)}` }, plusMinus(r.check)),
    h("td", { class: "num" }, pct(r.break_even, 2))))),
  h("caption", {}, `Explore days ${d.explore[0]} to ${d.explore[1]}${d.check ? `, check days ${d.check[0]} to ${d.check[1]}` : ""}. Lost: windows where the favourite lost, each costing about $1 a contract. Break-even: the most losses buying there can stand.`));
  const chart = chartCard("Buying the favourite late",
    `Each window's first trade with the favourite at this price in its last N seconds (whoever started it): what buying ${s.contracts} contracts there made per contract, with Polymarket's taker fee, held to settlement. Prices stop at 99¢, so a nearly sure favourite can't cost more. All days; the table splits explore and check days.`,
    null, (box) => levelsChart(box, panels, {
      xTitle: "Seconds left in the window",
      describe: (panel, r) => `${panel.name}, last ${r.label}`,
      lines: (r) => [[`${(r.won * 100).toFixed(2)}%`, `won, at ${(r.cost * 100).toFixed(2)}¢ with the fee`], [`${r.losses} of ${r.n.toLocaleString()}`, "windows lost"]],
    }), marksTable);
  nodes.push(chart);

  const asks = s.asks || {};
  if (asks.windows) {
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Could you have bought it?"),
      h("span", { class: "hint" }, `The tape only shows trades. Whether the favourite was for sale needs the live ask, which the recorder saves every second. On recorded days (${num(asks.windows)} windows watched to their end): the first second in the last N seconds with an ask for the favourite at that price, and how buying there turned out. In the last seconds most trades at 99¢ are people selling the favourite, not offering it.`)),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Time left"), h("th", { class: "num" }, "Price"),
      h("th", { class: "num" }, "Windows with that ask"), h("th", { class: "num" }, "Lost"), h("th", { class: "num" }, "Per contract"))),
    h("tbody", {}, asks.rows.map((r) => h("tr", {}, h("td", {}, `last ${r.left} s`), h("td", { class: "num" }, cents(r.price)),
      h("td", { class: "num" }, r.stats ? `${num(r.stats.n)} (${pct(r.share)})` : "never"),
      h("td", { class: "num" }, r.stats ? num(r.stats.losses) : "–"),
      h("td", { class: `num ${tone((r.stats || {}).mean)}` }, r.stats && r.stats.losses === 0
        ? `${signedCents(r.stats.mean, 2)} (no losses yet)` : plusMinus(r.stats)))))))));
  }

  const cap = s.capacity || {};
  if (cap.bets) {
    const lean = cap.chance_this_many < 0.05;
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "How much was for sale, and how it turned out"),
      h("span", { class: "hint" }, `Recorded order books, ${num(cap.windows)} windows watched through their end (${Math.round(cap.hours)} hours). The paper account's rule: the favourite offered at ${cents(cap.rules.price)} in the last ${cap.rules.max_left} s, buying all of it.`)),
    h("div", { class: "kpis four" },
      tile("Windows with an offer", `${num(cap.bets)} (${pct(cap.share)})`, `about ${Math.round(cap.per_day)} a day`),
      tile("Contracts offered", num(Math.round(cap.size.median)), `median at a time; mean ${num(Math.round(cap.size.mean))}`),
      tile("The favourite lost", `${cap.losses} of ${num(cap.bets)}`, `${cap.expected_losses.toFixed(1)} expected at the tape's ${pct(cap.tape_win_rate, 2)}; this many by luck ${pct(cap.chance_this_many, 1)} of the time`),
      tile(`With the ${cents(cap.rules.stop)} stop`, plusMinus(cap.stopped), `a contract; ${cap.stopped.per_day >= 0 ? "+" : "−"}$${num(Math.abs(Math.round(cap.stopped.per_day)))} a day buying everything`)),
    h("div", { class: `verdict ${lean ? "bad" : "warn"}`, style: { marginTop: "12px" } }, h("i", { class: "status-icon" }), h("div", {},
      h("b", {}, "What it says: "),
      `If the tape's win rate held, buying everything offered would make about $${num(Math.round(cap.if_tape))} a day. `,
      lean ? "But when the favourite is really offered at 99¢ this late, it has lost more often than the tape says, beyond what luck easily explains: someone offering thousands of contracts seconds before the end may see the price about to turn. Held to settlement it made "
        : "So far the losses are within what luck explains. Held to settlement it made ",
      `${plusMinus(cap.held)} a contract. A week of recording settles it.`))));
  }

  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Long shots, by time left"),
    h("span", { class: "hint" }, "Every trade where a side cost 5¢ or less: how often it won, against what it cost. Below zero, long shots were overpriced, and whoever sold them made that much (makers pay no fee).")),
  h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Window"), h("th", {}, "Time left"),
    h("th", { class: "num" }, "Contracts"), h("th", { class: "num" }, "Windows"), h("th", { class: "num" }, "Won"),
    h("th", { class: "num" }, "Avg price"), h("th", { class: "num" }, "Long-shot buyer made"))),
  h("tbody", {}, s.longshots.map((r) => h("tr", {}, h("td", {}, r.h), h("td", {}, r.bucket),
    h("td", { class: "num" }, num(Math.round(r.contracts))), h("td", { class: "num" }, num(r.windows)),
    h("td", { class: "num" }, pct(r.won, 2)), h("td", { class: "num" }, cents(r.price, 2)),
    h("td", { class: `num ${tone(r.mean)}` }, plusMinus(r)))))))));

  const sides = s.sides;
  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "The real makers, by time left"),
    h("span", { class: "hint" }, `What the resting side of every trade made per contract, held to settlement. Who was resting is guessed from the price moves${sides ? `, right for ${pct(sides.contracts_right)} of contracts on Polymarket's live stream` : ""}, so these lean toward zero.`)),
  h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Window"), h("th", {}, "Time left"),
    h("th", { class: "num" }, "Contracts"), h("th", { class: "num" }, "Windows"), h("th", { class: "num" }, "Maker made"))),
  h("tbody", {}, s.makers.map((r) => h("tr", {}, h("td", {}, r.h), h("td", {}, r.bucket),
    h("td", { class: "num" }, num(Math.round(r.contracts))), h("td", { class: "num" }, num(r.windows)),
    h("td", { class: `num ${tone(r.mean)}` }, plusMinus(r)))))))));
  return { nodes, charts: [chart] };
}

const INDICATOR_NAMES = {
  gap: "Distance to the line", mom_10s: "Momentum, 10 s", mom_1m: "Momentum, 1 min", mom_5m: "Momentum, 5 min",
  mom_15m: "Momentum, 15 min", mom_1h: "Momentum, 1 hour", rsi: "RSI (14)", macd: "MACD histogram",
  ema_cross: "EMA 9 vs 21", bollinger: "Bollinger position", stoch: "15-min range position",
  market_mom: "Market's own move", flow_1m: "Tape flow, 1 min", flow_all: "Tape flow, window",
  last: "Previous window", calm_x: "Calm or wild × market",
};

function indicatorsView(s) {
  const nodes = [];
  const d = s.days;
  if (!d.count) {
    nodes.push(h("section", { class: "card" }, empty("No history yet", "Download it with: uv run polybtc-history")));
    return { nodes, charts: [] };
  }
  const horizons = Object.entries(s.horizons);
  const all = horizons.flatMap(([horizon, hz]) => hz.single.map((r) => ({ ...r, horizon })));
  const helped = all.filter((r) => r.check_gain && r.check_gain.share - r.check_gain.se2 > 0);
  const traded = all.filter((r) => r.check_trades && r.check_trades.n >= s.enough)
    .sort((a, b) => b.check_trades.mean - a.check_trades.mean);
  const pctGain = (g) => (g ? `${g.share >= 0 ? "+" : "−"}${Math.abs(g.share * 100).toFixed(2)}% ± ${(g.se2 * 100).toFixed(2)}%` : "–");
  const checkMoments = horizons.reduce((n, [, hz]) => n + hz.check_moments, 0);
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("Days", d.count, `${d.first} to ${d.last}`),
    tile("Moments judged", num(checkMoments), "on check days, every whole minute of every window"),
    tile("Indicators that beat the market", `${helped.length} of ${all.length}`, "beyond the noise, on check days"),
    tile("Best traded on check days", traded.length ? plusMinus(traded[0].check_trades) : "–",
      traded.length ? `${INDICATOR_NAMES[traded[0].name] || traded[0].name}, ${traded[0].horizon}` : `none with ${s.enough}+ trades`)),
  h("div", { class: `verdict ${helped.length ? "warn" : "bad"}`, style: { marginTop: "12px" } }, h("i", { class: "status-icon" }),
    h("div", {}, h("b", {}, "What it says: "), helped.length
      ? `${helped.map((r) => `${INDICATOR_NAMES[r.name] || r.name} (${r.horizon})`).join(", ")} forecast a little better than the market on days they weren't fitted to. With ${all.length} tried, one or two would do that by luck: confirm on later days, and it still has to beat the fee.`
      : "no indicator, alone or together, forecast better than the market's own price on days it wasn't fitted to. The market already knows what the chart shows: Polymarket's price moves about a second before the exchanges' (Market making tab, “Who moves first”)."))));

  const charts = [];
  for (const [horizon, hz] of horizons) {
    const rows = [...hz.single].filter((r) => r.check_gain).sort((a, b) => b.check_gain.share - a.check_gain.share);
    const combined = hz.combined;
    const chartRows = rows.map((r) => ({
      label: INDICATOR_NAMES[r.name] || r.name, mean: r.check_gain.share * 100, se2: r.check_gain.se2 * 100,
      title: s.features[r.name] || r.name,
      lines: [{ value: pctGain(r.check_gain), label: "better than the market, check days" },
        { value: r.z === null ? "–" : r.z.toFixed(1), label: "z on explore days" },
        { value: r.check_trades ? plusMinus(r.check_trades) : "no trades", label: "traded, per contract" }],
    }));
    if (combined && combined.check_gain) {
      chartRows.push({ label: "All together", mean: combined.check_gain.share * 100, se2: combined.check_gain.se2 * 100,
        color: COLORS.model, title: "Every indicator in one model",
        lines: [{ value: pctGain(combined.check_gain), label: "better than the market, check days" },
          { value: combined.check_trades ? plusMinus(combined.check_trades) : "no trades", label: "traded, per contract" }] });
    }
    const table = () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Indicator"), h("th", {}, "What it measures"),
      h("th", { class: "num" }, "z, explore"), h("th", { class: "num" }, "Gain, explore"), h("th", { class: "num" }, "Gain, check"),
      h("th", { class: "num" }, "Threshold"), h("th", { class: "num" }, "Traded, check"))),
    h("tbody", {}, [...rows, ...(combined ? [{ ...combined, name: "all together", z: null }] : [])].map((r) => h("tr", {},
      h("td", {}, INDICATOR_NAMES[r.name] || r.name), h("td", { class: "wrap muted" }, s.features[r.name] || "every indicator in one model"),
      h("td", { class: "num" }, r.z === null || r.z === undefined ? "–" : r.z.toFixed(1)),
      h("td", { class: "num" }, pctGain(r.explore_gain)),
      h("td", { class: `num ${r.check_gain && r.check_gain.share - r.check_gain.se2 > 0 ? "pos" : ""}` }, pctGain(r.check_gain)),
      h("td", { class: "num" }, r.threshold === null || r.threshold === undefined ? "–" : cents(r.threshold)),
      h("td", { class: `num ${tone((r.check_trades || {}).mean)}` }, plusMinus(r.check_trades))))),
    h("caption", {}, "Gain: log loss saved against the market's own price (recalibrated on explore days), as a share. z: the indicator's weight over its error on explore days, overstated because a window's moments go together. Threshold: chosen on explore days among those with 100+ trades."));
    const card = chartCard(`${horizon === "5m" ? "5-minute" : "15-minute"} windows: what each indicator adds to the market's price`,
      `On check days (${d.check ? `${d.check[0]} to ${d.check[1]}` : "none yet"}), fitted on explore days. Right of zero by more than its line: it forecast better than the market. ${num(hz.check_moments)} moments.`,
      null, (box) => effectChart(box, chartRows, { format: (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(2)}%`, axis: "Better than the market's price (log loss saved, %)", label: `Indicators, ${horizon}` }), table);
    nodes.push(card);
    charts.push(card);
  }
  return { nodes, charts };
}

const SCALP_NAMES = {
  always: "No signal", follow: "Follow the market's move", fade: "Fade the market's move",
  fair: "Fair value against the price", btc_lag: "BTC moved, market didn't", kalshi: "Kalshi's price",
  drift: "Favourite's drift", tail: "Tail, 1-contract orders", spot: "Live BTC move",
  lean: "Order book lean", flow: "Burst of trades",
};

function scalpView(s) {
  const nodes = [];
  const sections = [];
  for (const [horizon, j] of Object.entries(s.minute || {})) sections.push({ title: `Minute scalps, ${horizon} windows (${s.days.count} days)`, j, signals: s.minute_signals });
  if (s.second && s.second.rules.length) sections.push({ title: `Second scalps, recorded days (${num(s.second.windows)} windows)`, j: s.second, signals: s.second_signals });
  if (!sections.length) {
    nodes.push(h("section", { class: "card" }, empty("No data yet", "Needs history (uv run polybtc-history) and the recorder's quotes.")));
    return { nodes, charts: [] };
  }
  const tested = sections.reduce((n, x) => n + x.j.rules.length, 0);
  const sureBoth = sections.reduce((n, x) => n + x.j.sure_both, 0);
  const sureEither = sections.reduce((n, x) => n + x.j.sure_explore + x.j.sure_check, 0);
  const mid = ((s.costs || {}).recorded || []).find((r) => r.lo === 0.3) || ((s.costs || {}).minutes || []).find((r) => r.lo === 0.3);
  const big = ((s.sweeps || {}).rows || []).find((r) => r.size === 2000);
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("Scalping rules tested", num(tested), `${sections.length} sets: minutes over ${s.days.count} days, seconds on recorded days`),
    tile("Surely profitable", `${sureBoth} on both halves`, `${sureEither} on either half alone`),
    tile("A round trip at 30–70¢", mid ? cents(mid.round_trip, 1) : "–", "the spread plus the taker fee twice, 10 contracts an order"),
    tile("Big sweeps come back", big && big.after["30"] ? `${cents(-big.after["30"].mean, 1)}` : "–", "2,000+ contracts, 30 s later (trade prices)")),
  h("div", { class: `verdict ${sureBoth ? "warn" : "bad"}`, style: { marginTop: "12px" } }, h("i", { class: "status-icon" }),
    h("div", {}, h("b", {}, "What it says: "), sureBoth
      ? "a rule held up on both halves; with this many tried, confirm it on later days before trusting it."
      : "no way of scalping these windows made money. A round trip costs 2–6¢ (mostly the fee, paid twice), and nothing tested predicts a move that big: not the market's own moves, the model, BTC's live price, Kalshi, the order book, bursts of trades, or sweeps."))));

  const costs = s.costs || {};
  const costRows = (rows, label) => rows.map((r) => h("tr", {}, h("td", {}, label), h("td", {}, `${Math.round(r.lo * 100)}–${Math.round(r.hi * 100)}¢`),
    h("td", { class: "num" }, cents(r.median_spread, 1)), h("td", { class: "num" }, cents(r.mean_spread, 1)),
    h("td", { class: "num" }, cents(r.round_trip, 1)), h("td", { class: "num" }, num(r.n))));
  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "What a round trip costs"),
    h("span", { class: "hint" }, "Buying at the ask and selling at the bid, paying the taker fee both ways (10 contracts an order). A scalp needs a bigger move than this, in its favour.")),
  h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "From"), h("th", {}, "Price"),
    h("th", { class: "num" }, "Spread, median"), h("th", { class: "num" }, "Spread, mean"), h("th", { class: "num" }, "Round trip"), h("th", { class: "num" }, "Readings"))),
  h("tbody", {}, [...costRows(costs.recorded || [], "recorded quotes"), ...costRows(costs.minutes || [], "minute prices")]))),
  costs.rounding ? h("div", { class: "table-wrap", style: { marginTop: "14px" } }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Price"),
    h("th", { class: "num" }, "Exact fee"), ...Object.keys(costs.rounding[0].per_contract).map((n) => h("th", { class: "num" }, `${n}-contract order`)))),
  h("tbody", {}, costs.rounding.map((r) => h("tr", {}, h("td", {}, cents(r.price)), h("td", { class: "num" }, cents(r.exact, 2)),
    ...Object.values(r.per_contract).map((v) => h("td", { class: "num" }, cents(v, 2)))))),
  h("caption", {}, "The fee a contract: rounded to the cent per order, so orders of up to 5 contracts at 99¢ (or 1¢), and single contracts at 95¢ (or 5¢), pay nothing."))) : null));

  const charts = [];
  for (const sec of sections) {
    const bySignal = {};
    for (const r of sec.j.rules) {
      const lower = (st) => (!st || st.n < s.enough ? -9 : st.mean - (st.se2 || 0));
      if (lower(r.explore) > -9 && (!bySignal[r.signal] || lower(r.explore) > lower(bySignal[r.signal].explore))) bySignal[r.signal] = r;
    }
    const best = Object.values(bySignal).filter((r) => r.check);
    const chartRows = best.map((r) => ({ label: SCALP_NAMES[r.signal] || r.signal, mean: r.check.mean * 100, se2: (r.check.se2 || 0) * 100,
      title: r.name, lines: [{ value: plusMinus(r.explore), label: "explore days" }, { value: plusMinus(r.check), label: "check days" },
        { value: num(r.check.n), label: "check-day trades" }] }));
    const table = () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Signal"), h("th", {}, "Best rule on explore days"),
      h("th", { class: "num" }, "Explore"), h("th", { class: "num" }, "Check"))),
    h("tbody", {}, Object.values(bySignal).map((r) => h("tr", {}, h("td", { class: "wrap" }, SCALP_NAMES[r.signal] || r.signal,
      h("div", { class: "muted small" }, sec.signals[r.signal] || "")), h("td", { class: "wrap" }, r.name),
      h("td", { class: `num ${tone(r.explore.mean)}` }, plusMinus(r.explore)),
      h("td", { class: `num ${tone((r.check || {}).mean)}` }, plusMinus(r.check))))),
    h("caption", {}, `${sec.j.rules.length} rules in all (each signal at several thresholds, holding times and exits). Surely positive, mean less two errors above zero with ${s.enough}+ trades: ${sec.j.sure_explore} on explore, ${sec.j.sure_check} on check.`));
    const card = chartCard(sec.title, "Each signal's best rule on explore days, and what it made per contract on check days, after the spread and fees. Right of zero by more than its line would be an edge.",
      null, (box) => effectChart(box, chartRows, { format: (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(1)}¢`, axis: "Per contract, check days", label: sec.title, min: 1 }), table);
    nodes.push(card);
    charts.push(card);
  }

  const stopSets = [];
  if (s.second_stops && s.second_stops.rules.length) stopSets.push({ name: `Second scalps (${num(s.second_stops.windows)} recorded windows), the fair test`, j: s.second_stops, unit: "s" });
  for (const [horizon, j] of Object.entries(s.minute_stops || {})) stopSets.push({ name: `Minute scalps, ${horizon} windows (stops checked once a minute)`, j, unit: "min" });
  if (stopSets.length) {
    const ratioRows = stopSets.flatMap((set) => set.j.by_ratio.map((r) => h("tr", {}, h("td", {}, set.name), h("td", {}, `1:${r.ratio}`),
      h("td", { class: "wrap" }, r.name), h("td", { class: `num ${tone(r.explore.mean)}` }, plusMinus(r.explore)),
      h("td", { class: `num ${tone((r.check || {}).mean)}` }, plusMinus(r.check)))));
    const fair = stopSets[0];
    const longest = Math.max(...fair.j.baseline.map((r) => r.hold));
    const base = fair.j.baseline.filter((r) => r.explore && r.hold === longest);
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Risk:reward and stop-losses on scalps"),
      h("span", { class: "hint" }, "Each scalp with a stop below its entry (sold as a taker at the bid) and a target 1, 2 or 3 times as far above (a resting sell). Prices here are already fair forecasts, so a stop and a target only trade a higher win rate for smaller wins, or the reverse: the average stays at minus the costs.")),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Scalps"), h("th", {}, "R:R"), h("th", {}, "Best rule on explore days"),
      h("th", { class: "num" }, "Explore"), h("th", { class: "num" }, "Check"))), h("tbody", {}, ratioRows),
    h("caption", {}, `Surely positive: ${stopSets.map((set) => `${set.j.sure_both} of ${set.j.rules.length}`).join(", ")} on both halves.`))),
    base.length ? h("div", { class: "table-wrap", style: { marginTop: "14px" } }, h("table", {}, h("thead", {}, h("tr", {},
      h("th", {}, "No signal at all"), h("th", { class: "num" }, "Won"), h("th", { class: "num" }, "Per contract"))),
    h("tbody", {}, base.map((r) => h("tr", {}, h("td", {}, `stop −${Math.round(r.stop * 100)}¢, target +${Math.round(r.target * 100)}¢ (1:${r.ratio})`),
      h("td", { class: "num" }, pct(r.explore.won)), h("td", { class: `num ${tone(r.explore.mean)}` }, plusMinus(r.explore))))),
    h("caption", {}, `${fair.name}, held up to ${longest} ${fair.unit}: the win rate moves with the stop and the target; the loss per contract doesn't.`))) : null));
  }

  const late = (s.late || {}).stops || [];
  if (late.length || s.model_stops) {
    const lateRows = late.map((r) => h("tr", {}, h("td", {}, r.stop === null ? "no stop" : `stop at ${Math.round(r.stop * 100)}¢`),
      ...["explore", "check"].flatMap((half) => {
        const x = r[half];
        return x ? [h("td", { class: `num ${tone(x.mean)}` }, plusMinus(x)), h("td", { class: "num" }, `${num(x.stopped)} (${num(x.stopped_winners)})`), h("td", { class: "num" }, num(x.losses))]
          : [h("td", { colspan: 3 }, "–")];
      })));
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Stop-losses on bets held to settlement"),
      h("span", { class: "hint" }, "The late favourite (bought at 99¢ in a window's last 30 s), sold if it trades at or below the stop. The sale reaches the market a second later and sells a cent under the trade then, paying the fee. A stop can't raise the average here, but it can take away the rare $1 loss.")),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Late favourite"),
      h("th", { class: "num" }, "Explore, per contract"), h("th", { class: "num" }, "Stopped (would have won)"), h("th", { class: "num" }, "Lost $1"),
      h("th", { class: "num" }, "Check, per contract"), h("th", { class: "num" }, "Stopped (would have won)"), h("th", { class: "num" }, "Lost $1"))),
    h("tbody", {}, lateRows))),
    s.model_stops ? h("div", { class: "table-wrap", style: { marginTop: "14px" } }, h("table", {}, h("thead", {}, h("tr", {},
      h("th", {}, "Fair-value bet (5¢ edge)"), h("th", { class: "num" }, "Explore, per contract"), h("th", { class: "num" }, "Check, per contract"))),
    h("tbody", {}, s.model_stops.map((r) => h("tr", {}, h("td", {}, r.stop === null ? "held to settlement" : `stop −${Math.round(r.stop * 100)}¢`),
      h("td", { class: `num ${tone((r.explore || {}).mean)}` }, plusMinus(r.explore)), h("td", { class: `num ${tone((r.check || {}).mean)}` }, plusMinus(r.check))))),
    h("caption", {}, "Checked at each minute's price. A stop on a losing bet adds a fee and cuts off the ones that would have come back."))) : null));
  }

  const sw = s.sweeps;
  if (sw && sw.rows.length) {
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "After a sweep"),
      h("span", { class: "hint" }, `A taker order that ate through several prices, moving the price 2¢ or more (10–90¢, 90 s+ left). What the trade price did afterwards, in the sweep's direction, over ${num(sw.trades)} trades on the tape. Negative: it came back, partly just because the next trade lands on the other side of the spread.`)),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Sweep size"),
      ...Object.keys(sw.rows[0].after).map((a) => h("th", { class: "num" }, `${a} s later`)))),
    h("tbody", {}, sw.rows.map((r) => h("tr", {}, h("td", {}, `${num(r.size)}+ contracts`),
      ...Object.values(r.after).map((v) => h("td", { class: "num" }, v ? `${plusMinus(v)} (${num(v.n)})` : "–")))))))));
  }
  return { nodes, charts };
}

// A grid of results: rows by one label, columns by another. Each cell shows its P&L a contract
// with a sign, on a tint (green up, red down) that deepens the further it is from zero in
// standard errors; cells with too little behind them are grey. "lead": held on both halves.
function heatGrid(cells, rowOrder, colOrder, opts = {}) {
  const at = {};
  for (const c of cells) at[`${c.labels[0]}|${c.labels[1]}`] = c;
  const tint = (st) => {
    if (!st || st.se2 === null || st.se2 === undefined || st.n < (opts.min || 100)) return "";
    const z = Math.abs(st.mean) / (st.se2 / 2);
    const alpha = Math.min(0.55, 0.06 + 0.12 * z);
    return st.mean >= 0 ? `rgba(47, 191, 85, ${alpha})` : `rgba(239, 111, 108, ${alpha})`;
  };
  const leadKeys = new Set((opts.leads || []).map((l) => `${l.labels[0]}|${l.labels[1]}`));
  return h("table", { class: "heat" }, h("thead", {}, h("tr", {}, h("th", {}, opts.corner || ""), colOrder.map((c) => h("th", {}, c)))),
    h("tbody", {}, rowOrder.map((r) => h("tr", {}, h("td", {}, r), colOrder.map((col) => {
      const c = at[`${r}|${col}`];
      const st = c && (opts.half ? c[opts.half] : c.all);
      if (!st) return h("td", { class: "cell thin" }, "");
      const thin = st.n < (opts.min || 100);
      const title = `${r}, ${col}: ${plusMinus(c.all)} over ${num(c.all.n)} (explore ${plusMinus(c.explore)}, check ${plusMinus(c.check)}); won ${pct(c.all.won)} at ${cents(c.all.price, 1)}`;
      return h("td", { class: `cell ${thin ? "thin" : ""} ${leadKeys.has(`${r}|${col}`) ? "lead" : ""}`, title, style: { background: tint(st) } },
        `${st.mean >= 0 ? "+" : "−"}${Math.abs(st.mean * 100).toFixed(1)}`);
    })))),
    h("caption", {}, opts.caption || ""));
}

function timingView(s) {
  const nodes = [];
  if (!s.tables) {
    nodes.push(h("section", { class: "card" }, empty("No history yet", "Download it with: uv run polybtc-history")));
    return { nodes, charts: [] };
  }
  const sr = s.search;
  const lead = sr.leads[0];
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("Purchases studied", num(s.bets), "every minute of every window, either side, after the fee"),
    tile("Slices judged", num(sr.slices), "by minute, price, hour, day and their mixes"),
    tile("Held up on both halves", `${sr.sure_both}`, `${sr.sure_explore} on explore, ${sr.sure_check} on check; about ${sr.by_chance} a half by luck`),
    tile("The one that held", lead ? `${lead.horizon}, ${lead.labels.join(", ")}` : "none", lead ? `explore ${plusMinus(lead.explore)}, check ${plusMinus(lead.check)}` : "")),
  h("div", { class: "verdict warn", style: { marginTop: "12px" } }, h("i", { class: "status-icon" }), h("div", {}, h("b", {}, "What it says: "),
    "no time of day, day of week, minute of the window or price makes ordinary buying pay. Fewer slices held up than luck alone would give. The one that did is the late favourite again: a side priced 95¢+ in the last minute. The trade tape below shows it's the 99¢ price, from about 45 seconds left, at every hour and on every day."))));

  const charts = [];
  for (const [horizon, t] of Object.entries(s.tables)) {
    const lefts = [...new Set(t.left_price.cells.map((c) => c.labels[0]))];
    const PRICE_ORDER = ["0-5c", "5-10c", "10-20c", "20-30c", "30-40c", "40-50c", "50-60c", "60-70c", "70-80c", "80-90c", "90-95c", "95-100c"];
    const present = new Set(t.left_price.cells.map((c) => c.labels[1]));
    const prices = PRICE_ORDER.filter((p) => present.has(p));
    const leads = sr.leads.filter((l) => l.horizon === horizon && l.table === "left_price");
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `${horizon === "5m" ? "5-minute" : "15-minute"} windows: when you buy and what you pay`),
      h("span", { class: "hint" }, "Per contract (¢), after the fee, held to settlement, all days. Green made money, red lost it; the deeper the colour, the surer. Hover a cell for each half. Outlined: held up on both halves.")),
    h("div", { class: "table-wrap" }, heatGrid(t.left_price.cells, lefts, prices, { leads, corner: "Time left \\ price", caption: `Grey: under 100 purchases. ${num(t.left_price.cells.reduce((n, c) => n + (c.all ? c.all.n : 0), 0))} purchases.` }))));

    const fav = t.hour_role.cells.filter((c) => c.labels[1] === "favourite" && c.all);
    const rows = (list) => list.map((c) => ({ label: c.labels[0], mean: c.all.mean * 100, se2: (c.all.se2 || 0) * 100,
      title: `${c.labels[0]} New York, buying the ${c.labels[1]}`,
      lines: [{ value: plusMinus(c.explore), label: "explore days" }, { value: plusMinus(c.check), label: "check days" }, { value: num(c.all.n), label: "purchases" }] }));
    const hourTable = () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Hour"), h("th", {}, "Side"), h("th", { class: "num" }, "Explore"), h("th", { class: "num" }, "Check"), h("th", { class: "num" }, "Won"))),
      h("tbody", {}, t.hour_role.cells.map((c) => h("tr", {}, h("td", {}, c.labels[0]), h("td", {}, c.labels[1]),
        h("td", { class: `num ${tone((c.explore || {}).mean)}` }, plusMinus(c.explore)), h("td", { class: `num ${tone((c.check || {}).mean)}` }, plusMinus(c.check)),
        h("td", { class: "num" }, c.all ? pct(c.all.won) : "–")))));
    const card = chartCard(`${horizon === "5m" ? "5-minute" : "15-minute"} windows: buying the favourite, by hour of day (New York)`,
      "Per contract, all days, any minute and price, with two standard errors. The table has the underdog too, and each half separately.",
      null, (box) => effectChart(box, rows(fav), { format: (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(1)}¢`, axis: "Per contract", label: "By hour", min: 2 }), hourTable);
    nodes.push(card);
    charts.push(card);

    const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    const groups = ["long shot (under 20c)", "middle (20-80c)", "favourite (80c+)"];
    const blocks = [...new Set(t.block_group.cells.map((c) => c.labels[0]))];
    nodes.push(h("div", { class: "grid-2" },
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `${horizon}: day of week × price`)),
        h("div", { class: "table-wrap" }, heatGrid(t.weekday_group.cells, days, groups, { min: 300, corner: "" }))),
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `${horizon}: time of day × price`)),
        h("div", { class: "table-wrap" }, heatGrid(t.block_group.cells, blocks, groups, { min: 300, corner: "New York" })))));
  }

  const lm = s.last_minute || {};
  if ((lm.grid || []).length) {
    for (const horizon of ["5m", "15m"]) {
      const cells = lm.grid.filter((c) => c.horizon === horizon);
      if (!cells.length) continue;
      const stretches = [...new Set(cells.map((c) => c.labels[0]))];
      const prices = [...new Set(cells.map((c) => c.labels[1]))].sort((a, b) => parseFloat(b) - parseFloat(a));
      const sureBoth = cells.filter((c) => c.explore && c.check && c.explore.n >= 100 && c.explore.se2 && c.check.se2 !== null && c.explore.mean - c.explore.se2 > 0 && c.check.mean - (c.check.se2 || 0) > 0);
      nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `${horizon === "5m" ? "5-minute" : "15-minute"} windows: the last minute, second by second`),
        h("span", { class: "hint" }, "From the trade tape: each window's first trade at that price in that stretch, bought there and held, per contract (¢) after the fee. An upper bound: the price may not have been on offer (late in a window, the favourite usually isn't). Outlined: held up on both halves.")),
      h("div", { class: "table-wrap" }, heatGrid(cells, stretches, prices, { leads: sureBoth, corner: "Time left \\ price" }))));
    }
    const late = (lm.late_block || []).concat(lm.late_weekday || []);
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "The 99¢ favourite in the last 30 s, by time of day and day of week"),
      h("span", { class: "hint" }, "Does the one edge depend on when? Per contract after the fee, all days.")),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Window"), h("th", {}, "When"),
      h("th", { class: "num" }, "Windows"), h("th", { class: "num" }, "Lost"), h("th", { class: "num" }, "Explore"), h("th", { class: "num" }, "Check"), h("th", { class: "num" }, "All"))),
    h("tbody", {}, late.map((c) => h("tr", {}, h("td", {}, c.horizon), h("td", {}, c.labels[0]), h("td", { class: "num" }, num(c.all.n)),
      h("td", { class: "num" }, num(Math.round((1 - c.all.won) * c.all.n))),
      h("td", { class: `num ${tone((c.explore || {}).mean)}` }, plusMinus(c.explore)), h("td", { class: `num ${tone((c.check || {}).mean)}` }, plusMinus(c.check)),
      h("td", { class: `num ${tone(c.all.mean)}` }, plusMinus(c.all)))))))));
  }
  return { nodes, charts };
}

// How often Up won in a group, against the half's overall rate: "52.3% (+2.1)" with its z
const upText = (st) => (!st ? "–" : `${pct(st.up, 1)} (z ${st.z >= 0 ? "+" : "−"}${Math.abs(st.z).toFixed(1)})`);

function btcView(s) {
  const nodes = [];
  const d = s.days;
  if (!d.count) {
    nodes.push(h("section", { class: "card" }, empty("No BTC candles yet", "Download two years of Coinbase's one-minute candles with: uv run polybtc-btc download (about 20 minutes)")));
    return { nodes, charts: [] };
  }
  const hs = Object.entries(s.horizons);
  const families = ["slots", "hour_day", "hours", "weekdays", "events", "moves", "patterns"];
  const names = { slots: "each slot of the day", hour_day: "hour × day of week", hours: "hour of day", weekdays: "day of week", events: "named moments", moves: "the last window's move", patterns: "candles and prices" };
  let groups = 0; let held = 0; let chance = 0;
  for (const [, r] of hs) for (const f of families) { groups += r[f].tally.groups; held += r[f].tally.both; chance += r[f].tally.chance_both; }
  const o = s.outcomes;
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("BTC history", `${num(d.count)} days`, `Coinbase one-minute candles, ${d.first} to ${d.last}`),
    tile("Windows studied", num(hs.reduce((n, [, r]) => n + r.windows, 0)), hs.map(([hz, r]) => `${num(r.windows)} × ${hz} min`).join(", ")),
    tile("Matches Polymarket's results", o ? pct(o.agree, 1) : "–", o ? `of ${num(o.windows)} windows both cover` : ""),
    tile("Patterns that held on both halves", `${held} of ${num(groups)}`, `luck alone: about ${chance.toFixed(1)}`)),
  h("p", { class: "hint", style: { marginTop: "10px" } }, `Explore days ${d.explore[0]} to ${d.explore[1]}; check days ${d.check ? `${d.check[0]} to ${d.check[1]}` : "–"}. Each window is Up if its last minute's average beat the minute before it opened, as Polymarket settles. z: how far Up's rate in a group is from the half's overall rate, in standard errors.`),
  verdictBox()));

  function verdictBox() {
    const r15 = s.horizons["15"] || {};
    const r5 = s.horizons["5"] || {};
    const row = (r, key) => (r.real || []).find((x) => x.key === key);
    const drop = row(r15, "last window under -2 sd");
    const rise = row(r15, "last window over 2 sd");
    const candle = row(r5, "big up candle, small wicks");
    const pm5 = r5.polymarket; const pm15 = r15.polymarket;
    const m5 = (r5.model || {}).check;
    const parts = [h("b", {}, "What it says: ")];
    if (candle && candle.check) parts.push(`Most of what stands out on 5-minute windows is the settlement rule, not BTC: after a big green candle Up wins ${pct(candle.check.settle, 0)} by minute averages but only ${pct(candle.check.close, 0)} on closing prices. `);
    if (drop && rise && drop.check && rise.check) parts.push(`What survives on plain prices is a snap-back after big moves, strongest on 15-minute windows: after a 2+ sd drop, the next window finished up ${pct(drop.check.close, 0)} of the time on check days; after a 2+ sd rise, ${pct(rise.check.close, 0)}. `);
    parts.push("No time of day or day of week leans reliably (no more slots stood out than luck makes). ");
    if (m5) parts.push(`Everything together calls the next 5-minute window right ${pct(m5.right, 1)} of the time, but Polymarket's price already knows it: bought a minute in after the fee, it made ${pm5 && pm5.n ? plusMinus(pm5) : "–"} a contract.`);
    else if (pm15 && pm15.n) parts.push(`Polymarket's price already knows what the combined model knows: bought a minute in after the fee, it made ${plusMinus(pm15)} a contract on 15-minute windows.`);
    return h("div", { class: "verdict warn", style: { marginTop: "12px" } }, h("i", { class: "status-icon" }), h("div", {}, ...parts));
  }

  const sn = s.snap;
  if (sn) {
    const a = sn.all;
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "The 15-minute snap-back, now paper trading"),
      h("span", { class: "hint" }, "The one lead from BTC's price action: after the 15 minutes before a 15-minute window moved 2+ standard deviations, buy the other way at the window's start, if the price is low enough. The Paper page's “15-min snap-back” account trades it live.")),
    h("div", { class: "kpis four" },
      tile("Windows after a big move", num(sn.signals), `on Polymarket, ${sn.days[0]} to ${sn.days[1]}`),
      tile("Cheap enough to buy", a ? num(a.n) : "0", "a minute in, at the price on offer"),
      tile("Won", a ? pct(a.won) : "–", "of those"),
      tile("Per contract", a ? plusMinus(a) : "–", "after the fee: noise on 30 days; it needs months"))));
  }

  const charts = [];
  for (const [horizon, r] of hs) {
    const label = horizon === "5" ? "5-minute" : "15-minute";
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `${label} windows: what stood out, and whether it held`),
      h("span", { class: "hint" }, `Up won ${pct(r.base.explore.up, 2)} on explore days and ${pct(r.base.check.up, 2)} on check days. A group "stands out" at |z| > 2; luck alone makes about 1 in 22 do that on each half.`)),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Looking at"), h("th", { class: "num" }, "Groups"),
      h("th", { class: "num" }, "Stood out, explore"), h("th", { class: "num" }, "Stood out, check"), h("th", { class: "num" }, "Luck, each half"),
      h("th", { class: "num" }, "Both, same way"), h("th", { class: "num" }, "Luck, both"), h("th", {}, "Which"))),
    h("tbody", {}, families.map((f) => { const t = r[f].tally; return h("tr", {}, h("td", {}, names[f]), h("td", { class: "num" }, num(t.groups)),
      h("td", { class: "num" }, num(t.explore)), h("td", { class: "num" }, num(t.check)), h("td", { class: "num" }, t.chance.toFixed(1)),
      h("td", { class: `num ${t.both > t.chance_both + 1 ? "pos" : ""}` }, num(t.both)), h("td", { class: "num" }, t.chance_both.toFixed(2)),
      h("td", { class: "wrap muted small" }, t.held.map((k) => (Array.isArray(k) ? k.join(" ") : k)).join("; ")));
    }))))));

    const hourRows = r.hours.rows.filter((x) => x.all).map((x) => ({ label: `${x.key}:00`, mean: (x.all.up - 0.5) * 100,
      se2: 200 * Math.sqrt(0.25 / x.all.n), title: `${x.key}:00 New York`,
      lines: [{ value: upText(x.explore), label: "explore days" }, { value: upText(x.check), label: "check days" }, { value: num(x.all.n), label: "windows" }] }));
    const hourTable = () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Hour (New York)"), h("th", { class: "num" }, "Explore"), h("th", { class: "num" }, "Check"))),
      h("tbody", {}, r.hours.rows.map((x) => h("tr", {}, h("td", {}, `${x.key}:00`), h("td", { class: "num" }, upText(x.explore)), h("td", { class: "num" }, upText(x.check))))));
    const hourCard = chartCard(`${label} windows: how often BTC finished up, by hour of day`, "Percentage points above or below 50%, all days, with two standard errors. To pay on Polymarket, a lean would need to clear about 3.5 points (the fee and spread at 50¢).",
      null, (box) => effectChart(box, hourRows, { format: (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(1)} pts`, axis: "Up's win rate minus 50%", label: "By hour", min: 4 }), hourTable);
    nodes.push(hourCard);
    charts.push(hourCard);

    const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    const hours = [...new Set(r.hour_day.rows.map((x) => x.key[1]))].sort();
    const at = {};
    for (const x of r.hour_day.rows) at[`${x.key[0]}|${x.key[1]}`] = x;
    const tint = (st) => {
      if (!st) return "";
      const z = Math.abs(st.z);
      const alpha = Math.min(0.55, 0.04 + 0.1 * z);
      return st.z >= 0 ? `rgba(47, 191, 85, ${alpha})` : `rgba(239, 111, 108, ${alpha})`;
    };
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `${label} windows: hour × day of week`),
      h("span", { class: "hint" }, "How often Up won, minus the overall rate, in percentage points, on all days. Deeper colour: further from the overall rate in standard errors. Hover for each half. With 168 cells, about 8 look strong by luck.")),
    h("div", { class: "table-wrap" }, h("table", { class: "heat" }, h("thead", {}, h("tr", {}, h("th", {}, ""), hours.map((x) => h("th", {}, x)))),
      h("tbody", {}, days.map((day) => h("tr", {}, h("td", {}, day), hours.map((hr) => {
        const x = at[`${day}|${hr}`];
        if (!x || !x.all) return h("td", { class: "cell thin" }, "");
        const base = (r.base.explore.up + r.base.check.up) / 2;
        const dev = (x.all.up - base) * 100;
        return h("td", { class: "cell", style: { background: tint(x.all) }, title: `${day} ${hr}:00: explore ${upText(x.explore)}, check ${upText(x.check)}, ${num(x.all.n)} windows` },
          `${dev >= 0 ? "+" : "−"}${Math.abs(dev).toFixed(0)}`);
      }))))))));

    const rowsTable = (title, hint, rows) => h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, title), h("span", { class: "hint" }, hint)),
      h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, ""), h("th", { class: "num" }, "Explore"), h("th", { class: "num" }, "Check"), h("th", { class: "num" }, "Average move"))),
        h("tbody", {}, rows.map((x) => {
          const both = x.explore && x.check && Math.abs(x.explore.z) > 2 && Math.abs(x.check.z) > 2 && (x.explore.z > 0) === (x.check.z > 0);
          return h("tr", {}, h("td", {}, x.key, both ? h("span", { class: "best-tag" }, "held on both") : null),
            h("td", { class: "num" }, `${upText(x.explore)} · ${x.explore ? num(x.explore.n) : 0}`),
            h("td", { class: "num" }, `${upText(x.check)} · ${x.check ? num(x.check.n) : 0}`),
            h("td", { class: `num ${tone((x.all || {}).bp)}` }, x.all ? `${x.all.bp >= 0 ? "+" : "−"}${Math.abs(x.all.bp).toFixed(2)} bp` : "–"));
        })))));
    nodes.push(rowsTable(`${label} windows: named moments`, "Windows that open at a market moment (New York time unless it says otherwise). bp: basis points, hundredths of a percent.", r.events.rows));
    nodes.push(rowsTable(`${label} windows: after a move`, "The previous window's move, in standard deviations of a window's typical move: does BTC keep going or come back?", [...r.moves.rows, ...r.moves.context]));
    const longer = (rows, span) => rows.map((x) => ({ ...x, key: `${span}: ${x.key}` }));
    nodes.push(rowsTable(`${label} windows: after the last hour, 4 hours or day`, "Longer trends, in standard deviations of a move that long: does BTC keep going over the next window?",
      [...longer(r.moves.hour, "last hour"), ...longer(r.moves.four_hours || [], "last 4 hours"), ...longer(r.moves.day || [], "last day")]));
    if (r.size_by_hour) {
      const sizeRows = r.size_by_hour.map((x) => ({ label: `${String(x.hour).padStart(2, "0")}:00`, mean: x.bp, se2: 0, title: `${String(x.hour).padStart(2, "0")}:00 New York`,
        lines: [{ value: `${x.bp.toFixed(1)} bp`, label: "average move in a window" }, { value: num(x.n), label: "windows" }] }));
      const sizeTable = () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Hour (New York)"), h("th", { class: "num" }, "Average move (bp)"))),
        h("tbody", {}, r.size_by_hour.map((x) => h("tr", {}, h("td", {}, `${String(x.hour).padStart(2, "0")}:00`), h("td", { class: "num" }, x.bp.toFixed(1))))));
      const sizeCard = chartCard(`${label} windows: how much BTC moves, by hour of day`, "The average size of a window's move, either way, in basis points (hundredths of a percent): when BTC is busy and when it's quiet. Not a direction, but bigger moves mean prices further from 50¢.",
        null, (box) => effectChart(box, sizeRows, { format: (v) => `${v.toFixed(0)} bp`, axis: "Average move in a window", label: "Move size by hour" }), sizeTable);
      nodes.push(sizeCard);
      charts.push(sizeCard);
    }
    nodes.push(rowsTable(`${label} windows: candles and round numbers`, "The previous window's candle, or where the price sits against the nearest $1,000 line.", r.patterns.rows));

    if ((r.real || []).length) {
      nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `${label} windows: BTC's own moves, or the settlement rule?`),
        h("span", { class: "hint" }, "Each group judged two ways: by the settlement rule (each window's last minute's average against the minute before it opened, as Polymarket settles) and by BTC's plain closing prices. An average trails a moving price, so after a rise the window starts from a price below where BTC already is, and Up gets a head start the market knows about. What holds on closing prices is BTC's own behaviour.")),
      h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "After"),
        h("th", { class: "num" }, "Settlement rule, explore"), h("th", { class: "num" }, "Closing prices, explore"),
        h("th", { class: "num" }, "Settlement rule, check"), h("th", { class: "num" }, "Closing prices, check"), h("th", { class: "num" }, "Windows"))),
      h("tbody", {}, r.real.map((x) => h("tr", {}, h("td", {}, x.key),
        ...["explore", "check"].flatMap((half) => (x[half] ? [h("td", { class: "num" }, pct(x[half].settle, 1)), h("td", { class: "num" }, pct(x[half].close, 1))] : [h("td", {}, "–"), h("td", {}, "–")])),
        h("td", { class: "num" }, num((x.explore ? x.explore.n : 0) + (x.check ? x.check.n : 0)))))),
      h("caption", {}, "How often Up won in each group. ± is about 1–2 points on these counts.")))));
    }
    if ((r.pricing || []).length) {
      nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `${label} windows: does Polymarket already price it?`),
        h("span", { class: "hint" }, "Polymarket's own windows (30 days), grouped by the move before them: what Up cost a minute in (the midpoint) against how often Up won. If the market prices a snap-back, the two match.")),
      h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "After"), h("th", { class: "num" }, "Windows"),
        h("th", { class: "num" }, "Polymarket priced Up at"), h("th", { class: "num" }, "Up won"), h("th", { class: "num" }, "±"))),
      h("tbody", {}, r.pricing.map((x) => h("tr", {}, h("td", {}, x.key), h("td", { class: "num" }, num(x.n)),
        h("td", { class: "num" }, pct(x.priced, 1)), h("td", { class: "num" }, pct(x.won, 1)), h("td", { class: "num" }, pct(x.se2, 1)))))))));
    }
    const trials = r.pattern_trials || [];
    if (trials.length) {
      nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `${label} windows: what held on Coinbase, tried on Polymarket`),
        h("span", { class: "hint" }, "Every pattern that stood out the same way on both halves of Coinbase's two years, traded on Polymarket's 30 days: buy the side it favours about a minute in, at the price on offer, after the fee, held to settlement.")),
      h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Pattern"), h("th", {}, "Buys"),
        h("th", { class: "num" }, "Trades"), h("th", { class: "num" }, "Won"), h("th", { class: "num" }, "Per contract"))),
      h("tbody", {}, trials.map((t) => h("tr", {}, h("td", {}, t.name), h("td", {}, side(t.side)), h("td", { class: "num" }, num(t.n)),
        h("td", { class: "num" }, t.n ? pct(t.won) : "–"), h("td", { class: `num ${tone(t.mean)}` }, t.n ? plusMinus(t) : "never seen"))))))));
    }
    const m = r.model || {};
    const pm = r.polymarket;
    if (m.check) {
      nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, `${label} windows: everything together`),
        h("span", { class: "hint" }, "One model (logistic) on all of it: the moves over several spans, the last candle, volume, the round-number line, how calm BTC is, the time of day and weekends. Fitted on explore days, judged on check days.")),
      h("div", { class: "kpis four" },
        tile("Right on check days", pct(m.check.right, 2), `± ${pct(m.check.se2, 2)}; a coin flip is 50%`),
        tile("Better than the base rate", `${m.check.loss_saved >= 0 ? "+" : "−"}${Math.abs(m.check.loss_saved * 100).toFixed(3)}%`, "log loss saved on check days"),
        tile("When it leaned 5+ points", m.check.confident_right === null ? "–" : pct(m.check.confident_right, 1), `right, in ${pct(m.check.confident, 1)} of windows`),
        tile("Traded on Polymarket", pm && pm.n ? plusMinus(pm) : "no trades", pm && pm.n ? `${num(pm.n)} trades a minute in, after the fee` : "it never beat the price by 2¢ after the fee"))));
    }
  }
  return { nodes, charts };
}

// Edges the other studies didn't look for: hourly windows, the opening seconds, sister windows,
// and the daily window's liquidity rewards
function edgesView(s) {
  const nodes = [];
  const pmCell = (st) => (st && st.n
    ? h("td", { class: `num ${tone(st.mean)}` }, `${plusMinus(st)} · ${num(st.n)}`)
    : h("td", { class: "num muted" }, "none"));
  const rw = s.rewards && !s.rewards.error ? s.rewards : null;
  const rec = s.rewards_recorded;
  const best = rw && rw.options.find((o) => o.ticks === 0 && o.size === 1000);
  const recBest = rec && rec.options.find((o) => o.ticks === 0 && o.size === 1000);
  const hr = s.hourly;
  const hz = s.horizon || "15m";
  const sis = (s.sisters || {})[hz];
  const op5 = (s.opening || {})[hz];
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("Daily rewards, 1,000 a side", recBest ? usd(recBest.per_day) : best ? usd(best.per_day) : "–",
      recBest ? `a day, averaged over ${num(rec.seconds)} recorded seconds, before fills` : best ? "a day, if the book stayed as it is now" : "couldn't read the program"),
    tile("Hourly windows", hr ? (hr.brier.check.market <= hr.brier.check.model ? "market wins" : "model wins") : "–",
      hr ? `Brier on check days: market ${hr.brier.check.market.toFixed(4)}, model ${hr.brier.check.model.toFixed(4)}` : ""),
    tile("The opening seconds", op5 ? "market wins" : "–", op5 ? `${hz}: first trade ${op5.brier.check["first trade"].toFixed(4)}, model ${op5.brier.check["model at the start"].toFixed(4)} (check)` : ""),
    tile(hz === "15m" ? "5m price inside the 15m" : "15m price inside the 5m", sis ? `${sis.check_gain >= 0 ? "+" : ""}${(sis.check_gain * 100).toFixed(2)}%` : "–",
      sis ? `less log loss on check days${sis.z === null ? "" : ` (z ${sis.z.toFixed(1)})`}; too small to trade` : "")),
  h("div", { class: "verdict neutral", style: { marginTop: "12px" } }, h("i", { class: "status-icon" }), h("div", {},
    h("b", {}, "What it says: "),
    "None of the three price studies found a trade that holds after the fee: the hourly market forecasts better than the model, the first trades of a window already know what the model knows, and the 5-minute price adds only a sliver to the 15-minute one. ",
    "The daily window's rewards are different: they're paid for resting orders, not for being right. Whether they're worth it depends on how much being filled costs, which the paper account measures from now on."))));

  if (rw || rec) {
    const rows = rw ? rw.options.map((o) => h("tr", {},
      h("td", {}, `${num(o.size)} a side`), h("td", {}, o.ticks ? `${o.ticks} tick behind` : "at the best"),
      h("td", { class: "num" }, pct(o.bid_share)), h("td", { class: "num" }, pct(o.ask_share)),
      h("td", { class: "num" }, usd(o.per_day)),
      h("td", { class: "num" }, (() => { const r = rec && rec.options.find((x) => x.ticks === o.ticks && x.size === o.size); return r ? usd(r.per_day) : "–"; })()),
      h("td", { class: "num" }, usd(o.capital)))) : [];
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Liquidity rewards on the BTC 1-day window"),
      h("span", { class: "hint" }, rw ? `${usd(rw.pool)} a day · ${rw.slug}` : "")),
    rw ? h("p", {}, `Each second, the orders nearest the best prices share the day's pool: walking out from the best price until ${num(rw.target)} contracts, each order scores its size × ${rw.discount} per tick behind the best. Nobody is paid for a second unless both sides reach ${num(rw.target)} within ${cents(rw.max_spread)} of the middle. `,
      `Book when the report was made: best bid ${cents(rw.best_bid[0])} × ${num(rw.best_bid[1])}, best ask ${cents(rw.best_ask[0])} × ${num(rw.best_ask[1])}; ${rw.qualifies ? "that second paid." : "that second paid nobody."}`) : "",
    rec ? h("p", {}, `Over ${num(rec.seconds)} recorded seconds, a second paid anyone ${pct(rec.paid)} of the time; the median size at the best price was ${num(rec.best_size_median)} and the spread averaged ${cents(rec.spread, 1)}.`) : "",
    rows.length ? h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {},
      h("th", {}, "Resting"), h("th", {}, "Where"), h("th", { class: "num" }, "Share of bid score"), h("th", { class: "num" }, "Share of ask score"),
      h("th", { class: "num" }, "A day, this book"), h("th", { class: "num" }, "A day, recorded books"), h("th", { class: "num" }, "Tied up"))), h("tbody", {}, rows))) : "",
    h("p", { class: "hint" }, "Before fills: these count only the rewards. Being filled just before the price moves is the cost, and the Paper page's \"Daily rewards\" account measures it on Polymarket's real trades. How a second's money is split between the bid and ask sides isn't published; this takes half each.")));
  }

  if (hr) {
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Hourly windows"),
      h("span", { class: "hint" }, `${num(hr.windows)} windows, ${hr.days[0]} to ${hr.days[1]}`)),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {},
      h("th", {}, "Test"), h("th", { class: "num" }, "Explore days"), h("th", { class: "num" }, "Check days"))),
    h("tbody", {},
      h("tr", {}, h("td", {}, "Brier, market (lower is better)"), h("td", { class: "num" }, hr.brier.explore.market.toFixed(4)), h("td", { class: "num" }, hr.brier.check.market.toFixed(4))),
      h("tr", {}, h("td", {}, "Brier, model"), h("td", { class: "num" }, hr.brier.explore.model.toFixed(4)), h("td", { class: "num" }, hr.brier.check.model.toFixed(4))),
      ...hr.trades.map((t) => h("tr", {}, h("td", {}, `The paper trader's rule, ${cents(t.threshold)} threshold`), pmCell(t.explore), pmCell(t.check))),
      h("tr", {}, h("td", {}, "Late favourite, 99¢ in the last 45 s (tape)"), pmCell((hr.late || {}).explore), pmCell((hr.late || {}).check))))),
    h("p", { class: "hint" }, "Per contract after the fee, ± two standard errors, then the number of trades. The late favourite's price is the first trade at 99¢, which may have been a sale into the bid.")));
  }

  if (s.opening) {
    const rows = [];
    for (const [hz, r] of Object.entries(s.opening)) {
      for (const half of ["explore", "check"]) {
        const b = r.brier[half];
        rows.push(h("tr", {}, h("td", {}, `${hz} · ${half} days`),
          ...["model at the start", "first trade", "a minute in", "no idea (50%)"].map((k) => h("td", { class: "num" }, b[k] === null || b[k] === undefined ? "–" : b[k].toFixed(4)))));
      }
    }
    const trades = [];
    for (const [hz, r] of Object.entries(s.opening)) {
      for (const t of r.trades) trades.push(h("tr", {}, h("td", {}, `${hz}, model beats the first trade by ${cents(t.threshold)}`), pmCell(t.explore), pmCell(t.check)));
    }
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "The opening seconds"),
      h("span", { class: "hint" }, "Each window's first trade in its first 15 s, against the model at the start")),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {},
      h("th", {}, "Brier (lower is better)"), h("th", { class: "num" }, "Model at the start"), h("th", { class: "num" }, "First trade"),
      h("th", { class: "num" }, "A minute in"), h("th", { class: "num" }, "No idea (50%)"))), h("tbody", {}, rows))),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {},
      h("th", {}, "Buy at the first trade when"), h("th", { class: "num" }, "Explore days"), h("th", { class: "num" }, "Check days"))), h("tbody", {}, trades))),
    h("p", { class: "hint" }, "The price to beat is an average that trails BTC, so the fair chance at the open isn't 50%. The first trades already know it. Buying at the first trade's price is optimistic: it may have been a sale into the bid.")));
  }

  if (s.sisters) {
    const rows = [];
    for (const [which, r] of Object.entries(s.sisters)) {
      rows.push(h("tr", {}, h("td", {}, which === "15m" ? "The 5m price, for the 15m window" : "The 15m price, for the 5m window"),
        h("td", { class: "num" }, `${r.check_gain >= 0 ? "+" : ""}${(r.check_gain * 100).toFixed(3)}%`),
        h("td", { class: "num" }, r.z === null ? "–" : r.z.toFixed(1)),
        ...r.trades.map((t) => pmCell(t.check))));
    }
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Sister windows"),
      h("span", { class: "hint" }, "The 5m and 15m windows that end together settle on the same price")),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {},
      h("th", {}, "Information"), h("th", { class: "num" }, "Less log loss, check days"), h("th", { class: "num" }, "z (explore)"),
      ...((Object.values(s.sisters)[0] || {}).trades || []).map((t) => h("th", { class: "num" }, `Traded at ${cents(t.threshold)}`)))),
    h("tbody", {}, rows))),
    h("p", { class: "hint" }, "In a 15-minute window's last 4 minutes, the 5-minute window's price, shifted by the gap between their prices to beat, said a little more than the 15-minute price itself. The gain is real but tiny, and the trades it makes are too few to judge.")));
  }
  return { nodes, charts: [] };
}

function aiView(s) {
  const nodes = [];
  const charts = [];
  const d = s.days;
  const o = s.overall;
  const gainText = (st) => (st ? `${st.gain.share >= 0 ? "+" : "−"}${Math.abs(st.gain.share * 100).toFixed(2)}% ± ${(st.gain.se2 * 100).toFixed(2)}%` : "–");
  const paperTrades = o && o.trades[String(s.threshold)];
  const m = s.model || {};
  nodes.push(h("section", { class: "card" }, h("div", { class: "kpis four" },
    tile("Days it hadn't seen", d.tested_count || 0, d.tested ? `${d.tested[0]} to ${d.tested[1]}, each forecast by a model trained only on earlier days` : `the first needs ${s.settings.min_train} days to learn from`),
    tile("Better than the market", o ? gainText(o) : "–", o ? `less log loss than the market's own price, over ${num(o.windows)} windows` : ""),
    tile(`Traded at ${cents(s.threshold)}`, paperTrades ? plusMinus(paperTrades) : "–", paperTrades ? `a contract after the fee, ${num(paperTrades.n)} trades, won ${pct(paperTrades.won)}` : "no trades"),
    tile("Model trading now", m.trees === null || m.trees === undefined ? "–" : `${m.trees} trees`, m.days ? `trained on ${m.days[0]} to ${m.days[1]}, ${num(s.moments)} moments` : "")),
  h("div", { class: `verdict ${s.verdict.tone}`, style: { marginTop: "12px" } }, h("i", { class: "status-icon" }),
    h("div", {}, h("b", {}, "What it says: "), s.verdict.text))));

  nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "How it learns")),
    h("p", {}, "At every whole minute of every settled 5- and 15-minute window, the AI notes what was known then (",
      h("b", {}, "what the market charged"), ", where BTC stood against the price to beat, how BTC and the market had just moved, how busy trading was) and how the window ended. ",
      "It starts from the market's own price, the best forecast found so far, and learns corrections with ", h("b", {}, "decision trees"),
      ": each tree asks a few yes-or-no questions about the moment and nudges the market's chance up or down by what similar moments went on to do. Many small trees, each fixing a little of what the ones before missed, is called gradient boosting."),
    h("ul", {},
      h("li", {}, "Judged walk-forward: each day is forecast by a model that never saw it, so these scores are what it would really have done."),
      h("li", {}, "Log loss scores a forecast by how surprised it was by what happened: lower is better, and a confident miss costs a lot. \"Better than the market\" is the share of the market's log loss it saved, ± two standard errors."),
      h("li", {}, `Its settings (trees ${s.settings.depth} questions deep, at most ${s.settings.max_trees}, each leaf ${num(s.settings.min_leaf)}+ moments) and the paper account's ${cents(s.threshold)} threshold were fixed before any result was seen. Only the number of trees is chosen, on the last ${s.settings.valid_days} days of what it trains on.`),
      h("li", {}, "The hourly history job retrains it whenever a new day of windows or trades is complete, and the recorder starts trading the new model within a minute. Press “Make this report again” to retrain now (a minute or two)."))));

  if (o) {
    const sliceRow = (label, st, color) => (st ? {
      label, mean: st.gain.share * 100, se2: st.gain.se2 * 100, color,
      title: label, lines: [{ value: gainText(st), label: "less log loss than the market" },
        { value: `${st.brier.ai.toFixed(4)} vs ${st.brier.market.toFixed(4)}`, label: "Brier, AI vs market" },
        { value: num(st.windows), label: "windows" }],
    } : null);
    const split = !s.horizon; // a report on one window length has no per-length rows
    const slices = [sliceRow("All windows", o, COLORS.model), split ? sliceRow("5-minute", s.horizons["5m"]) : null,
      split ? sliceRow("15-minute", s.horizons["15m"]) : null, sliceRow(`Last ${s.by_day.length < 7 ? s.by_day.length : 7} days`, s.recent)].filter(Boolean);
    const sliceTable = () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Windows"), h("th", { class: "num" }, "Better than the market"),
      h("th", { class: "num" }, "Brier, AI"), h("th", { class: "num" }, "Brier, market"), h("th", { class: "num" }, "Moments"), h("th", { class: "num" }, "Windows"))),
    h("tbody", {}, [["All windows", o], ["5-minute", split && s.horizons["5m"]], ["15-minute", split && s.horizons["15m"]], ["Last 7 days", s.recent]].filter(([, st]) => st).map(([label, st]) => h("tr", {},
      h("td", {}, label), h("td", { class: `num ${st.gain.share - st.gain.se2 > 0 ? "pos" : st.gain.share + st.gain.se2 < 0 ? "neg" : ""}` }, gainText(st)),
      h("td", { class: "num" }, st.brier.ai.toFixed(4)), h("td", { class: "num" }, st.brier.market.toFixed(4)),
      h("td", { class: "num" }, num(st.moments)), h("td", { class: "num" }, num(st.windows))))),
    h("caption", {}, "Brier score: the average squared miss, lower is better; always saying 50% scores 0.250."));
    const sliceCard = chartCard("Forecasts, on days it hadn't seen",
      "Right of zero by more than its line: it forecast better than the market's own price, beyond the noise. Left: worse.",
      null, (box) => effectChart(box, slices, { format: (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(2)}%`, axis: "Log loss saved against the market (%)", label: "AI against the market" }), sliceTable);

    const tradeRows = s.thresholds.map((t) => ({ t, st: o.trades[String(t)] })).filter((r) => r.st);
    const tradeCard = chartCard("Trades, on days it hadn't seen",
      "The paper trader's rule on the AI's chance: the first moment in a window that a side's chance beats its price plus fee by the threshold, held to settlement. Minute prices, so indicative only.",
      null, (box) => effectChart(box, tradeRows.map((r) => ({
        label: `${cents(r.t)} threshold${r.t === s.threshold ? " (the account)" : ""}`, mean: r.st.mean * 100, se2: r.st.se2 * 100,
        color: r.t === s.threshold ? COLORS.model : undefined, title: `${cents(r.t)} threshold`,
        lines: [{ value: plusMinus(r.st), label: "a contract after the fee" }, { value: num(r.st.n), label: "trades" }, { value: pct(r.st.won, 1), label: "won" }],
      })), { format: (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(1)}¢`, axis: "Per contract after the fee", label: "AI trades", min: 1 }),
      () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Threshold"), h("th", { class: "num" }, "Per contract"), h("th", { class: "num" }, "Trades"), h("th", { class: "num" }, "Won"))),
        h("tbody", {}, tradeRows.map((r) => h("tr", {}, h("td", {}, `${cents(r.t)}${r.t === s.threshold ? " · the paper account" : ""}`),
          h("td", { class: `num ${tone(r.st.mean)}` }, plusMinus(r.st)), h("td", { class: "num" }, num(r.st.n)), h("td", { class: "num" }, pct(r.st.won, 1)))))));

    const days = [...s.by_day].reverse();
    const dayCard = chartCard("Day by day",
      "Each day's log loss saved against the market (no error bars: one day is too few windows to have them). The record grows a day at a time.",
      null, (box) => effectChart(box, days.map((r) => ({
        label: r.day, mean: (r.market_loss - r.ai_loss) / r.market_loss * 100, title: r.day,
        lines: [{ value: `${r.ai_loss.toFixed(4)} vs ${r.market_loss.toFixed(4)}`, label: "log loss, AI vs market" },
          { value: r.trades ? plusMinus(r.trades) : "no trades", label: "traded, a contract" },
          { value: num(r.windows), label: "windows" }],
      })), { format: (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(1)}%`, axis: "Log loss saved against the market (%)", label: "AI by day" }),
      () => h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Day"), h("th", { class: "num" }, "Log loss, AI"), h("th", { class: "num" }, "Log loss, market"),
        h("th", { class: "num" }, `Traded at ${cents(s.threshold)}`), h("th", { class: "num" }, "Trades"), h("th", { class: "num" }, "Windows"))),
      h("tbody", {}, days.map((r) => h("tr", {}, h("td", {}, r.day),
        h("td", { class: `num ${r.ai_loss < r.market_loss ? "best" : ""}` }, r.ai_loss.toFixed(4)), h("td", { class: "num" }, r.market_loss.toFixed(4)),
        h("td", { class: `num ${tone((r.trades || {}).mean)}` }, r.trades ? plusMinus(r.trades) : "–"),
        h("td", { class: "num" }, r.trades ? num(r.trades.n) : "0"), h("td", { class: "num" }, num(r.windows)))))));
    nodes.push(sliceCard, tradeCard, dayCard);
    charts.push(sliceCard, tradeCard, dayCard);
  }

  if (m.importance && m.importance.length) {
    const top = Math.max(...m.importance.map((e) => e.share)) || 1;
    nodes.push(h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "What its trees ask about most"),
      h("span", { class: "hint" }, "The model trading now: each feature's share of how much its questions improved the fit")),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Feature"), h("th", {}, "What it measures"), h("th", { class: "num" }, "Share"), h("th", {}, ""))),
      h("tbody", {}, m.importance.map((e) => h("tr", {}, h("td", {}, e.name), h("td", { class: "wrap muted" }, s.features[e.name] || ""),
        h("td", { class: "num" }, pct(e.share, 1)),
        h("td", {}, h("span", { style: { display: "inline-block", height: "8px", borderRadius: "2px", background: COLORS.model, width: `${Math.round((e.share / top) * 120)}px` } }))))))),
    h("p", { class: "hint" }, "A feature it asks about a lot isn't necessarily useful: on noise, trees still find something to split on. What counts is the walk-forward record above.")));
  }
  return { nodes, charts };
}

export function research(root, app) {
  const horizon = app.horizon; // each window length has its own reports
  let tab = recall("research.tab", "strategies");
  let reports = null;
  const tabs = h("div", { class: "segmented", role: "tablist" });
  const status = h("span", { class: "hint" });
  const runButton = h("button", { class: "button", onclick: run }, "Make this report again");
  const body = h("div", { class: "stack" });
  let charts = [];

  for (const [value, label] of [["strategies", "Strategies"], ["ai", "AI"], ["edges", "More edges"], ["btc", "BTC price action"], ["timing", "Timing"], ["indicators", "Indicators"], ["scalp", "Scalping"], ["tape", "Trade tape"], ["making", "Market making"], ["history", "Model · 30 days"], ["recorded", "Recorded · live"]]) {
    tabs.append(h("button", { "data-value": value, onclick: () => { tab = value; remember("research.tab", value); render(); } }, label));
  }
  root.append(h("div", { class: "filter-row" }, tabs, h("div", { class: "spacer" }), status, runButton), body);

  async function run() {
    runButton.disabled = true;
    try { await post("/api/research/run", { kind: tab, h: horizon }); } catch (e) { /* shown by the poll */ }
    poll();
  }

  function render() {
    for (const b of tabs.children) b.classList.toggle("active", b.dataset.value === tab);
    const report = reports && reports[tab];
    const job = reports && reports.job;
    runButton.disabled = Boolean(job && job.running);
    status.textContent = job && job.running
      ? `Making the ${job.horizon || ""} ${job.running} report… (${Math.round(Date.now() / 1000 - job.started)} s)`
      : job && job.error ? `Last run failed: ${job.error}`
        : report ? `Made ${ago(Date.now() / 1000 - Date.parse(report.made) / 1000)}` : "";
    if (!report) {
      body.replaceChildren(h("section", { class: "card" }, empty(`No ${app.lengthName()} ${tab} report yet`,
        tab === "strategies" ? "Press “Make this report again”, or run uv run polybtc-research"
          : tab === "making" ? "Press “Make this report again”, or run uv run polybtc-making"
            : tab === "tape" ? "Download the tape (uv run polybtc-tape download), then press “Make this report again”"
              : tab === "indicators" ? "Press “Make this report again”, or run uv run polybtc-indicators (about a minute)"
                : tab === "scalp" ? "Press “Make this report again”, or run uv run polybtc-scalp (about 2 minutes)"
                  : tab === "timing" ? "Press “Make this report again”, or run uv run polybtc-timing (under a minute)"
                    : tab === "btc" ? "Download the candles (uv run polybtc-btc download), then run uv run polybtc-btc (about 10 minutes)"
                      : tab === "edges" ? "Press “Make this report again”, or run uv run polybtc-edges (about 2 minutes)"
                        : tab === "ai" ? "Press “Make this report again” to train the AI, or run uv run polybtc-ai (a minute or two)"
          : "Press “Make this report again”, or run uv run polybtc-calibrate" + (tab === "recorded" ? " --recorded" : "")) + ` (add --length ${horizon} for just this window length)`));
      charts = [];
      return;
    }
    const view = tab === "history" ? historyView(report) : tab === "recorded" ? recordedView(report)
      : tab === "making" ? makingView(report) : tab === "tape" ? tapeView(report)
        : tab === "indicators" ? indicatorsView(report) : tab === "scalp" ? scalpView(report)
          : tab === "timing" ? timingView(report) : tab === "btc" ? btcView(report)
            : tab === "edges" ? edgesView(report) : tab === "ai" ? aiView(report) : strategiesView(report);
    body.replaceChildren(...view.nodes);
    charts = view.charts;
  }

  let lastMade = null;
  async function poll() {
    try { reports = await api(`/api/research?h=${horizon}`); } catch (e) { return; }
    const made = ["history", "recorded", "strategies", "making", "tape", "indicators", "scalp", "timing", "btc", "edges", "ai"].map((k) => reports[k] && reports[k].made).join("|") + `|${reports.job.running}`;
    if (made !== lastMade) { lastMade = made; render(); } else {
      const job = reports.job;
      if (job.running) status.textContent = `Making the ${job.horizon || ""} ${job.running} report… (${Math.round(Date.now() / 1000 - job.started)} s)`;
    }
  }

  const onResize = () => { for (const c of charts) c.redraw(); };
  window.addEventListener("resize", onResize);
  poll();
  const timer = setInterval(poll, 3000);
  return { destroy() { clearInterval(timer); window.removeEventListener("resize", onResize); } };
}
