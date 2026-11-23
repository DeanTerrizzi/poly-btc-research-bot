// Live: BTC now, the two open windows (with their charts), the exchanges, the paper account.

import { COLORS, legend, priceChart, probabilityChart } from "../charts.js";
import {
  api, cents, clock, countdown, h, pct, post, setText, side, signedCents, signedUsd, tile,
  tone, usd,
} from "../util.js";

const NAMES = { "5m": "5-minute window", "15m": "15-minute window" };
const LOOKBACK = { "5m": 60, "15m": 120 };
const PAPER_THRESHOLD = 0.05; // the paper trader's rule (paper.py RULES), shown beside edges
export const EXCHANGE_NAMES = { coinbase: "Coinbase", kraken: "Kraken", cryptocom: "Crypto.com", bitstamp: "Bitstamp" };
const exchangeName = (name) => EXCHANGE_NAMES[name] || name;
const whole = (p) => Math.round(p * 100);
// The market's quote in words, including when one side has no orders
function quoteText(bid, ask) {
  const has = (x) => x !== null && x !== undefined;
  if (has(bid) && has(ask)) return `market ${whole(bid)}–${whole(ask)}¢`;
  if (has(bid)) return `market bid ${whole(bid)}¢, no ask`;
  if (has(ask)) return `market ask ${whole(ask)}¢, no bid`;
  return "no market quote";
}

// The simulated market maker's resting quotes and holding in one window, in words
function makerLine(m) {
  if (!m) return [h("span", { class: "badge quiet" }, "Maker"), " Not quoting (needs the live stream)."];
  const order = (price, size, queue) => (price === null || price === undefined ? "none"
    : `${cents(price)} × ${Math.round(size)}${queue ? ` (${Math.round(queue).toLocaleString()} ahead)` : " (first in line)"}`);
  const resting = m.bid !== null || m.ask !== null;
  const held = Math.abs(m.position) < 1e-9 ? "holds nothing"
    : m.position > 0 ? `holds ${Math.round(m.position)} Up` : `holds ${Math.round(-m.position)} Down`;
  return [h("span", { class: resting ? "badge" : "badge quiet" }, "Maker"),
    resting ? ` Bid ${order(m.bid, m.bid_size, m.bid_queue)} · ask ${order(m.ask, m.ask_size, m.ask_queue)} · ${held}`
      : ` Not quoting now · ${held}`,
    m.fills ? ` · ${m.fills} fill${m.fills === 1 ? "" : "s"}` : ""];
}

// The late favourite (last 30 s): what the taker bought and what the 99c bid is doing
function lateLine(bought, bid, left) {
  const parts = [];
  if (bought) parts.push([`Bought ${bought.contracts} `, side(bought.side), ` at ${cents(bought.price)}`]);
  if (bid && (bid.bid !== null || bid.ask !== null)) {
    const price = bid.bid !== null ? bid.bid : 1 - bid.ask;
    const ahead = bid.bid !== null ? bid.bid_queue : bid.ask_queue;
    parts.push([`bidding ${cents(price)} for `, side(bid.bid !== null ? "up" : "down"), ` (${Math.round(ahead).toLocaleString()} ahead)`]);
  }
  if (bid && Math.abs(bid.position) > 1e-9) {
    parts.push([`holds ${Math.round(Math.abs(bid.position))} `, side(bid.position > 0 ? "up" : "down")]);
  }
  const active = parts.length > 0;
  const text = active ? parts.flatMap((p, i) => (i ? [" · ", ...p] : p))
    : [left > 30 ? ` Waits for the last 30 s (${countdown(left - 30)}).` : " Nothing offered at 99¢ yet."];
  return [h("span", { class: active ? "badge" : "badge quiet" }, "Late 99¢"), active ? " " : "", ...text];
}

class WindowCard {
  constructor(horizon) {
    this.horizon = horizon;
    this.slug = null;
    this.loading = null;
    this.lastPush = 0;
    this.title = h("h2", {}, NAMES[horizon]);
    this.span = h("span", { class: "muted" });
    this.left = h("div", { class: "countdown" });
    this.bar = h("div", { class: "progress-fill" });
    this.toBeat = tile("Price to beat", "–", "BTC at the start");
    this.now = tile("BTC now", "–", "");
    this.chance = tile("Chance of Up", "–", "");
    this.band = h("div", { class: "meter-band" });
    this.marker = h("div", { class: "meter-marker" });
    this.meterNote = h("div", { class: "meter-note" });
    this.priceBox = h("div", { class: "chart chart-price" });
    this.probBox = h("div", { class: "chart chart-prob" });
    this.edgeUp = h("div", { class: "edge" });
    this.edgeDown = h("div", { class: "edge" });
    this.paper = h("div", { class: "paper-line" });
    this.paperKalshi = h("div", { class: "paper-line", style: { display: horizon === "15m" ? "flex" : "none" } });
    this.maker = h("div", { class: "paper-line" });
    this.late = h("div", { class: "paper-line" });
    this.waiting = h("div", { class: "card-overlay" }, "Waiting for the window's start price…");
    this.node = h("section", { class: "card window-card" },
      h("header", { class: "window-head" },
        h("div", {}, this.title, h("div", { class: "window-span" }, this.span)),
        h("div", { class: "countdown-box" }, this.left, h("span", { class: "muted small" }, "left"))),
      h("div", { class: "progress" }, this.bar),
      h("div", { class: "figures" }, this.toBeat, this.now, this.chance),
      h("div", { class: "meter", "aria-label": "Chance of Up: market range and model" },
        h("div", { class: "meter-track" }, h("div", { class: "meter-half" }), this.band, this.marker),
        h("div", { class: "meter-scale" }, h("span", {}, "0%"), h("span", {}, "50%"), h("span", {}, "100%")),
        this.meterNote),
      h("div", { class: "chart-head" }, h("span", { class: "chart-title" }, "BTC against the price to beat"),
        legend([{ name: "BTC above (Up winning)", color: COLORS.up }, { name: "below (Down winning)", color: COLORS.down },
          { name: "1-min average", color: COLORS.feed }, { name: "price to beat", color: COLORS.ink2, dashed: true }])),
      this.priceBox,
      h("div", { class: "chart-head" }, h("span", { class: "chart-title" }, "Chance of Up"),
        legend([{ name: "model", color: COLORS.model }, { name: "market", color: COLORS.market }])),
      this.probBox,
      h("div", { class: "edges" }, this.edgeUp, this.edgeDown),
      this.paper,
      this.paperKalshi,
      this.maker,
      this.late,
      this.waiting);
    this.price = priceChart(this.priceBox);
    this.prob = probabilityChart(this.probBox);
  }

  async load(window) {
    this.slug = window.slug;
    const from = window.start - LOOKBACK[this.horizon];
    this.price.setWindow(from, window.end, window.to_beat, window.start);
    this.prob.setWindow(window.start, window.end);
    this.loading = api(`/api/series?slug=${encodeURIComponent(window.slug)}`)
      .then((series) => {
        if (series.slug !== this.slug) return;
        this.price.setData(series.price, series.feed);
        this.prob.setData(series.prob);
        this.lastPush = Date.now() / 1000;
      })
      .catch(() => {})
      .finally(() => { this.loading = null; });
  }

  update(snap) {
    const w = (snap.windows || {})[this.horizon];
    if (!w) return;
    if (w.slug !== this.slug || (w.to_beat !== null && this.strike === null)) {
      this.strike = w.to_beat;
      this.load(w);
    } else if (snap.t - this.lastPush > 6 && !this.loading) {
      this.load(w); // the app was asleep or hidden: catch up
    }
    this.strike = w.to_beat;
    const now = snap.t;
    setText(this.span, `${clock(w.start)} – ${clock(w.end)}`);
    setText(this.left, countdown(w.end - now));
    const length = w.end - w.start;
    this.bar.style.width = `${Math.min(100, Math.max(0, ((now - w.start) / length) * 100))}%`;
    this.waiting.style.display = w.to_beat === null ? "flex" : "none";

    const btc = snap.btc || {};
    const price = btc.live ?? btc.feed;
    setText(this.toBeat.value, usd(w.to_beat));
    setText(this.now.value, usd(price));
    if (price !== null && price !== undefined && w.to_beat !== null) {
      const diff = price - w.to_beat;
      this.now.note.replaceChildren(side(diff >= 0 ? "up" : "down"),
        ` ${usd(Math.abs(diff))} ${diff >= 0 ? "above" : "below"}`);
    }
    const model = w.live ?? w.feed;
    const mid = w.bid !== null && w.ask !== null ? (w.bid + w.ask) / 2 : null;
    setText(this.chance.value, model === null || model === undefined ? "–" : pct(model));
    setText(this.chance.note, `model (${w.live !== null && w.live !== undefined ? "live" : "feed only"}) · ${mid === null ? quoteText(w.bid, w.ask) : `market ${pct(mid)}`}${w.ai !== null && w.ai !== undefined ? ` · AI ${pct(w.ai, 1)}` : ""}`);

    if (w.bid !== null && w.ask !== null) {
      this.band.style.left = `${w.bid * 100}%`;
      this.band.style.width = `${Math.max(0.6, (w.ask - w.bid) * 100)}%`;
      this.band.style.display = "block";
    } else this.band.style.display = "none";
    if (model !== null && model !== undefined) {
      this.marker.style.left = `${model * 100}%`;
      this.marker.style.display = "block";
    } else this.marker.style.display = "none";
    this.meterNote.replaceChildren(
      h("span", {}, h("i", { class: "key band" }), quoteText(w.bid, w.ask)),
      h("span", {}, h("i", { class: "key dot", style: { background: COLORS.model } }), `model ${model === null || model === undefined ? "–" : pct(model, 1)}`));

    for (const [node, name] of [[this.edgeUp, "up"], [this.edgeDown, "down"]]) {
      const e = (w.edges || []).find((x) => x.side === name);
      if (!e) {
        node.replaceChildren(h("div", { class: "edge-label" }, "Buy ", side(name)), h("div", { class: "edge-value" }, "no price"));
        node.className = "edge";
        continue;
      }
      const meets = e.edge > PAPER_THRESHOLD;
      node.className = `edge ${meets ? "meets" : ""}`;
      node.replaceChildren(
        h("div", { class: "edge-label" }, "Buy ", side(name), ` at ${cents(e.price)}`),
        h("div", { class: `edge-value ${tone(e.edge)}` }, signedCents(e.edge)),
        h("div", { class: "edge-note" }, meets ? "beats the paper rule (5¢)" : `after a ${cents(e.fee, 1)} fee`));
    }

    if (w.paper) {
      const p = w.paper;
      this.paper.replaceChildren(h("span", { class: "badge" }, "Paper"),
        ` Bought ${p.contracts} `, side(p.side), ` at ${cents(p.price)} · fee ${usd(p.fee)} · edge ${signedCents(p.edge)} at entry`);
    } else {
      this.paper.replaceChildren(h("span", { class: "badge quiet" }, "Paper"), " No trade in this window yet.");
    }
    if (this.horizon === "15m") {
      const k = w.paper_kalshi;
      this.paperKalshi.replaceChildren(h("span", { class: k ? "badge" : "badge quiet" }, "Kalshi-priced"),
        ...(k ? [` Bought ${k.contracts} `, side(k.side), ` at ${cents(k.price)} · Kalshi's buyers paid ${cents(k.chance, 1)}`]
          : [" No trade in this window yet."]));
    }

    this.maker.replaceChildren(...makerLine(w.maker));
    this.late.replaceChildren(...lateLine(w.paper_late, w.maker_late, w.end - now));

    if (!this.loading && w.slug === this.slug) {
      this.price.push(btc.live_t ?? now, btc.live, btc.feed_t, btc.feed);
      this.prob.push(now, w.live, w.feed, w.bid, w.ask);
      this.lastPush = now;
    }
  }

  remove() {
    this.price.remove();
    this.prob.remove();
  }
}

export function live(root, app) {
  const heroValue = h("div", { class: "hero-value" }, "–");
  const heroNote = h("div", { class: "hero-note" });
  const feedTile = tile("1-minute average", "–", "what settles; trails BTC by ~30 s");
  const volTile = tile("Volatility", "–", "");
  const nowcastTile = tile("Live estimate", "–", "");
  const modelTile = tile("Model", "–", "");
  const banner = h("div", { class: "banner", style: { display: "none" } });
  const horizon = app.horizon;
  const cards = { [horizon]: new WindowCard(horizon) };
  const exchangeRows = h("tbody");
  const nowcastBody = h("div", { class: "nowcast-body" });
  const paperBody = h("div", { class: "paper-mini" });
  const pairQuotes = h("div", { class: "pair-quotes" });
  const pairRows = h("div", { class: "pair-rows" });
  const pairVerdict = h("div", { class: "verdict" });

  root.append(
    banner,
    h("section", { class: "card hero-card" },
      h("div", { class: "hero" }, h("div", { class: "label" }, "BTC right now"), heroValue, heroNote),
      h("div", { class: "hero-tiles" }, feedTile, volTile, nowcastTile, modelTile)),
    cards[horizon].node,
    h("div", { class: "grid-3" },
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Exchanges"),
        h("span", { class: "hint" }, "Best bid and ask for BTC/USD; the median midpoint of the streamed ones is the live price")),
      h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {},
        h("th", {}, "Exchange"), h("th", { class: "num" }, "Bid"), h("th", { class: "num" }, "Ask"),
        h("th", { class: "num" }, "vs median"), h("th", { class: "num" }, "Age"),
        h("th", {}, "Status"))), exchangeRows))),
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Live estimate check"),
        h("span", { class: "hint" }, "The feed shows BRTI's exact average over each past minute, so every second our estimate is checked against it")),
      nowcastBody),
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Paper trading"),
        h("button", { class: "link", onclick: () => app.go("paper") }, "Open")), paperBody)),
    horizon === "15m" ? h("section", { class: "card" },
      h("div", { class: "card-head" }, h("h2", {}, "Kalshi against Polymarket, 15-minute window"),
        h("span", { class: "hint" }, "The same bet on two exchanges: same index, same minute averages, same starting price. Up on one plus Down on the other pays exactly $1.")),
      h("div", { class: "pair-grid" }, pairQuotes, h("div", {}, pairRows, pairVerdict))) : null,
  );

  function showBanner(snap) {
    if (snap.missing) {
      banner.style.display = "flex";
      banner.replaceChildren(h("div", {}, h("b", {}, "No live data yet. "),
        "The recorder writes it every second while it runs."), startButton());
      return;
    }
    if (snap.stale) {
      banner.style.display = "flex";
      banner.replaceChildren(h("div", {}, h("b", {}, `Live data is ${Math.round(snap.age)} s old. `),
        "Is the recorder running? The Mac may have been asleep."), startButton());
      return;
    }
    banner.style.display = "none";
  }

  function startButton() {
    return h("button", { class: "button", onclick: async (event) => {
      event.target.disabled = true;
      event.target.textContent = "Starting…";
      try { await post("/api/system/restart"); event.target.textContent = "Started"; } catch (e) { event.target.textContent = e.message.slice(0, 80); }
    } }, "Start the recorder");
  }

  function update(snap) {
    showBanner(snap);
    if (snap.missing) return;
    const btc = snap.btc || {};
    const nowcast = snap.nowcast || {};
    setText(heroValue, usd(btc.live ?? btc.feed));
    const used = Object.entries(snap.exchanges || {}).filter(([, e]) => e.used).map(([name]) => name);
    setText(heroNote, btc.live !== null && btc.live !== undefined
      ? `From ${used.length} exchange${used.length === 1 ? "" : "s"}, give or take ${usd(nowcast.error)}`
      : "No live exchange prices: showing the 1-minute average");
    setText(feedTile.value, usd(btc.feed));
    setText(volTile.value, btc.sigma ? `$${btc.sigma.toFixed(1)}/√s` : "–");
    setText(volTile.note, btc.sigma ? `BTC typically moves ±${usd(btc.sigma * Math.sqrt(60))} a minute` : "measuring");
    setText(nowcastTile.value, nowcast.ready ? `±${usd(nowcast.error)}` : "Checking…");
    setText(nowcastTile.note, nowcast.ready ? `corrected by ${signedUsd(nowcast.bias)} against BRTI` : "needs ~3 minutes of checks");
    setText(modelTile.value, snap.model || "–");
    setText(modelTile.note, btc.live !== null && btc.live !== undefined ? "using live prices" : "using the feed only");

    for (const card of Object.values(cards)) card.update(snap);

    const median = btc.live !== null && btc.live !== undefined ? btc.live - (nowcast.bias || 0) : null;
    exchangeRows.replaceChildren(...Object.entries(snap.exchanges || {}).map(([name, e]) => {
      const mid = (e.bid + e.ask) / 2;
      const wide = e.ask - e.bid > 0.0005 * mid;
      // a fresh, tight quote left out is the polled backup (streamed quotes are used first)
      const status = e.used ? ["ok", "Used"] : e.age > 10 ? ["warn", "Stale"] : wide ? ["warn", "Wide spread"] : ["neutral", "Backup"];
      return h("tr", {},
        h("td", {}, exchangeName(name)),
        h("td", { class: "num" }, usd(e.bid)), h("td", { class: "num" }, usd(e.ask)),
        h("td", { class: "num" }, median === null ? "–" : signedUsd(mid - median)),
        h("td", { class: "num" }, `${e.age.toFixed(1)} s`),
        h("td", {}, h("span", { class: `status ${status[0]}` }, h("i", { class: "status-icon", "aria-hidden": "true" }), status[1])));
    }));
    const problems = Object.entries(snap.problems || {});
    if (problems.length) {
      exchangeRows.append(...problems.filter(([name]) => !(snap.exchanges || {})[name]).map(([name, problem]) =>
        h("tr", {}, h("td", {}, exchangeName(name)), h("td", { colspan: 4, class: "muted small" }, problem.slice(0, 90)),
          h("td", {}, h("span", { class: "status bad" }, h("i", { class: "status-icon" }), "Down")))));
    }

    nowcastBody.replaceChildren(
      h("div", { class: "kv" }, h("span", {}, "Steady offset from BRTI"), h("b", {}, nowcast.ready ? signedUsd(nowcast.bias) : "–")),
      h("div", { class: "kv" }, h("span", {}, "Typical miss after correcting"), h("b", {}, nowcast.ready ? `±${usd(nowcast.error)}` : "–")),
      h("div", { class: "kv" }, h("span", {}, "Checks in the last hour"), h("b", {}, (nowcast.checks || 0).toLocaleString())),
      h("p", { class: "hint" }, nowcast.ready
        ? "The live model adds the offset back to every estimate and widens its forecasts by the miss."
        : "Until there are 2 minutes of checks the live model assumes a $5 miss."));

    if (horizon === "15m") showPairs(snap);

    // each account's own figures for this window length (the daily rewards account is one)
    const mine = (a) => a && a[horizon];
    const accounts = [["Live model", mine(snap.paper), "trades"], ["Kalshi's price", mine(snap.paper_kalshi), "trades"],
      ["Market maker", mine(snap.maker), "windows"], ["Late favourite", mine(snap.paper_late), "trades"],
      ["Late 99¢ bid", mine(snap.maker_late), "windows"], ["15-min snap-back", mine(snap.paper_snap), "trades"],
      ["AI", mine(snap.paper_ai), "trades"], ["Daily rewards (1-day window)", snap.rewards && snap.rewards.summary, "windows"]].filter(([, a]) => a);
    if (accounts.length) {
      paperBody.replaceChildren(
        h("div", { class: "table-wrap" }, h("table", { class: "compact" }, h("thead", {}, h("tr", {},
          h("th", {}, "Account"), h("th", { class: "num" }, "P&L"))),
        h("tbody", {}, accounts.map(([name, a, unit]) => h("tr", {},
          h("td", { class: "wrap" }, name, h("div", { class: "muted small" }, `${usd(a.equity)} · ${a[unit]} ${unit === "trades" ? "trades" : "windows"} settled`)),
          h("td", { class: `num ${tone(a.equity - a.start)}` }, signedUsd(a.equity - a.start))))))),
        h("p", { class: "hint" }, "Simulated fills only. No order is ever sent."));
    }
  }

  function showPairs(snap) {
    const k = snap.kalshi;
    const w = (snap.windows || {})["15m"];
    const size = (x) => (x === null || x === undefined ? "" : ` · ${Math.round(x).toLocaleString()} contracts`);
    pairQuotes.replaceChildren(
      h("div", { class: "kv" }, h("span", {}, "Kalshi, Yes (Up)"),
        h("b", {}, k ? `${cents(k.bid, 1)} / ${cents(k.ask, 1)}` : "–")),
      h("div", { class: "kv small-kv" }, h("span", {}, "sizes at the best prices"),
        h("span", {}, k ? `${Math.round(k.bid_size || 0).toLocaleString()} / ${Math.round(k.ask_size || 0).toLocaleString()}` : "–")),
      h("div", { class: "kv" }, h("span", {}, "Polymarket, Up"),
        h("b", {}, w ? `${cents(w.bid, 1)} / ${cents(w.ask, 1)}` : "–")),
      h("div", { class: "kv small-kv" }, h("span", {}, "starting prices"),
        h("span", {}, k && w ? (Math.abs(k.strike - w.to_beat) < 0.005 ? `both ${usd(k.strike)}` : `differ: ${usd(k.strike)} vs ${usd(w.to_beat)}`) : "–")));
    const pairs = snap.pairs || [];
    pairRows.replaceChildren(...pairs.map((p) => h("div", { class: `pair-row ${p.profit > 0 ? "meets" : ""}` },
      h("div", { class: "pair-legs" }, p.legs.startsWith("Polymarket Up")
        ? ["Polymarket ", side("up"), ` ${cents(p.pm, 1)} + Kalshi `, side("down"), ` ${cents(p.kalshi, 1)}`]
        : ["Kalshi ", side("up"), ` ${cents(p.kalshi, 1)} + Polymarket `, side("down"), ` ${cents(p.pm, 1)}`]),
      h("div", { class: "pair-cost" }, `costs ${usd(p.cost)} with fees`),
      h("div", { class: `pair-profit ${tone(p.profit)}` }, signedCents(p.profit, 2)))));
    if (!pairs.length) pairRows.replaceChildren(h("div", { class: "muted" }, "Waiting for both exchanges' quotes on the same window…"));
    const best = snap.arbitrage;
    pairVerdict.className = `verdict ${best && best.profit > 0 ? "ok" : "neutral"}`;
    pairVerdict.replaceChildren(h("i", { class: "status-icon" }), h("div", {},
      best && best.profit > 0
        ? [h("b", {}, `Sure profit: ${signedCents(best.profit, 2)} per $1 pair. `),
          `Kalshi offers ${Math.round(best.size || 0).toLocaleString()} contracts at that price; Polymarket's size isn't known. Nothing is bought: this only watches.`]
        : [h("b", {}, "No sure profit right now. "), "The research found gaps like this in minute-by-minute history; the recorder now times them to the second."]));
  }

  return {
    update,
    destroy() { for (const card of Object.values(cards)) card.remove(); },
  };
}
