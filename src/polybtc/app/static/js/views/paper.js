// Paper trading: the simulated accounts, their equity, their rules, and every trade.

import { equityChart } from "../charts.js";
import {
  api, cents, clock, clockSeconds, dayLabel, empty, h, pct, recall, remember, setText, side,
  signedCents, signedUsd, tile, tone, usd,
} from "../util.js";

const ACCOUNTS = {
  model: { label: "Live model", name: "Paper account: the live model" },
  kalshi: { label: "Kalshi's price", name: "Paper account: Kalshi's price" },
  maker: { label: "Market maker", name: "Paper account: the market maker" },
  late: { label: "Late favourite", name: "Paper account: the late favourite, bought" },
  makerlate: { label: "Late 99¢ bid", name: "Paper account: the late favourite, bid for" },
  snap: { label: "15-min snap-back", name: "Paper account: the 15-minute snap-back" },
  ai: { label: "AI", name: "Paper account: the AI" },
  rewards: { label: "Daily rewards", name: "Paper account: the daily window's liquidity rewards" },
};
// Accounts that trade only some window lengths (each length is its own account, with its own
// balance); the daily rewards account trades the 1-day window, so it shows under both.
const LENGTHS_OF = { kalshi: ["15m"], snap: ["15m"] };
const trades = (account, horizon) => !LENGTHS_OF[account] || LENGTHS_OF[account].includes(horizon);
const MAKER_ACCOUNTS = new Set(["maker", "makerlate", "rewards"]);

function statusChip(status) {
  if (status === "open") return h("span", { class: "status neutral" }, h("i", { class: "status-icon" }), "Open");
  if (status === "won") return h("span", { class: "status ok" }, h("i", { class: "status-icon" }), "Made money");
  if (status === "flat") return h("span", { class: "status neutral" }, h("i", { class: "status-icon" }), "Even");
  if (status === "stopped") return h("span", { class: "status warn" }, h("i", { class: "status-icon" }), "Stopped");
  return h("span", { class: "status bad" }, h("i", { class: "status-icon" }), "Lost");
}

function held(position) {
  if (position === undefined || position === null || Math.abs(position) < 1e-9) return "nothing";
  return position > 0 ? [`${Math.round(position)} `, side("up")] : [`${Math.round(-position)} `, side("down")];
}

// The two accounts that buy at the market's price (taker accounts)
// Verdicts reached on an account's record, by window length
const VERDICTS = {
  kalshi: { "15m": ["bad", "Judged on 23 November 2026: a race it can't win. ",
    "Its first 393 trades made +$73 on paper (+2.2¢ ± 2.3¢ a contract), but they bought Polymarket prices in the instant before they moved: other traders were already buying at worse prices within a quarter of a second in at least half of them. A second later the price was still there in 17% of trades, and paying what was there instead lost 0.8¢ a contract. Kalshi does lead: Polymarket moved 3.1¢ its way within 5 seconds, but most of that within the first second, faster than a bot checking once a second can act. It keeps running, with orders that arrive a second late."] },
  late: {
    "5m": ["bad", "Judged on the 5-minute windows, 23 November 2026: it loses. ",
      "In its first 283 trades the 99¢ favourite lost 9 times (3.2%), where a month of the tape said 0.34%: a 99¢ price you can actually buy this late turns up in windows that aren't settled. The 80¢ stop sold all 9 before the end, so the account lost about 1.3¢ a contract instead of 2.2¢. It keeps running, with orders that arrive a second late."],
    "15m": ["warn", "Too few to judge on the 15-minute windows yet (23 November 2026). ",
      "The favourite lost 2 of its first 85 trades (2.4%), the same pattern as the 5-minute windows, where it was judged a loser. With the stop it made about +0.6¢ a contract."] },
};

function takerPage(account, horizon) {
  const tiles = {
    realized: tile("Settled P&L", "–"), unrealized: tile("Open P&L", "–"),
    trades: tile("Trades settled", "–"), winRate: tile("Won", "–"),
    edge: tile("Average edge at entry", "–"), fees: tile("Fees paid", "–"),
  };
  const rules = h("div", { class: "rules" });
  const rows = h("tbody");
  const table = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Trades"),
    h("span", { class: "hint" }, "Newest first. Each order fills a second after the rule chose it, at the price then (never worse than the one it saw), plus Polymarket's taker fee.")),
  h("div", { class: "table-wrap tall" }, h("table", {}, h("thead", {}, h("tr", {},
    h("th", {}, "Bought"), h("th", {}, "Window"), h("th", {}, "Side"), h("th", { class: "num" }, "Price"),
    h("th", { class: "num" }, "Contracts"), h("th", { class: "num" }, "Fee"), h("th", { class: "num" }, account === "kalshi" ? "Kalshi's price" : account === "late" ? "Chance (tape)" : account === "snap" ? "Chance (2 years)" : account === "ai" ? "AI's chance" : "Model's chance"),
    h("th", { class: "num" }, "Edge"), h("th", {}, "Result"), h("th", { class: "num" }, "P&L"))), rows)));

  function fill(view) {
    const s = view.summary;
    setText(tiles.realized.value, signedUsd(s.realized));
    tiles.realized.value.className = `value ${tone(s.realized)}`;
    setText(tiles.unrealized.value, signedUsd(s.unrealized));
    setText(tiles.unrealized.note, `${s.open} open`);
    setText(tiles.trades.value, s.trades.toLocaleString());
    setText(tiles.trades.note, s.missed ? `${s.missed.toLocaleString()} more missed: the price had gone` : "");
    setText(tiles.winRate.value, s.win_rate === null ? "–" : pct(s.win_rate));
    setText(tiles.winRate.note, s.trades ? `${s.wins} of ${s.trades}${s.stopped ? `, ${s.stopped} stopped` : ""}` : "");
    setText(tiles.edge.value, s.avg_edge === null ? "–" : signedCents(s.avg_edge));
    setText(tiles.edge.note, account === "kalshi" ? "per contract, by Kalshi's price" : account === "late" ? "per contract, by a month of the tape" : account === "snap" ? "per contract, by two years of BTC" : account === "ai" ? "per contract, by the AI" : "per contract, by the model");
    setText(tiles.fees.value, usd(s.fees));
    const r = s.rules;
    const m = view.model;
    const intro = account === "ai"
      ? [h("p", {}, "The AI is a model that learns from every settled window: what the market charged, where BTC stood against the price to beat, how BTC and the market had just moved, and how busy trading was, against how each window ended. ",
        "It starts from the market's own price and learns small corrections to it with decision trees. Each second, if its chance makes one side worth more than ",
        h("b", {}, cents(r.threshold)), " a contract after the fee, this account buys ", h("b", {}, `${r.contracts} contracts`), ", at most once per window, and holds them to settlement."),
      h("ul", {},
        h("li", {}, m && m.trained
          ? `The model trading now was trained on ${m.days[0]} to ${m.days[1]} (${(m.moments || 0).toLocaleString()} moments). The history job retrains it each night when a new day is complete, and the recorder picks it up within a minute.`
          : "No model is trained yet. Run uv run polybtc-ai, or wait for tonight's history job."),
        h("li", {}, `Only from a minute into a window to ${r.min_left} seconds before its end: the moments it learned from.`),
        h("li", {}, "It reads the live stream's trades, so it needs the API keys, and it skips a window the recorder didn't see open."),
        h("li", {}, "How it does on days it hadn't seen is on the Research page, under \"AI\". Trust this account only as far as that record does: until the AI beats the market there, its trades here are noise."))]
      : account === "snap"
      ? [h("p", {}, "BTC tends to come back after a big move. At the start of each 15-minute window, if BTC's official price moved ",
        h("b", {}, `${r.min_move} standard deviations or more`), " over the 15 minutes before it (twice a normal 15-minute move, by the last day's), this account buys the other way: ",
        h("b", {}, "Up after a drop"), ", ", h("b", {}, "Down after a rise"), `, ${r.contracts} contracts, held to settlement.`),
      h("ul", {},
        h("li", {}, `On two years of BTC, settled the way these windows are, the next window went the other way ${pct(r.chance_up, 1)} of the time after a drop and ${pct(r.chance_down, 2)} after a rise, on both halves of the two years.`),
        h("li", {}, `It buys only if that beats the price plus the fee by ${cents(r.threshold, 1)}: about 52¢ or less for Up, 50¢ or less for Down. If Polymarket has already priced the bounce, it doesn't buy.`),
        h("li", {}, `Only in the first ${r.max_elapsed} seconds of a 15-minute window, once a window.`),
        h("li", {}, "About 10 windows a day follow a move that big, so this needs a few months to say anything. On Polymarket's last 30 days the same rule was noise (−0.7¢ ± 8.5¢ a contract over 132 trades)."))]
      : account === "late"
      ? [h("p", {}, "Prices stop at 99¢, so a side that's nearly sure to win can't cost more, even when its real chance is higher. ",
        "In a window's last ", h("b", {}, `${r.max_left} seconds`), ", when the side the market favours is offered at ", h("b", {}, cents(r.min_price)),
        ", this account buys ", h("b", {}, `${r.contracts} contracts`), " of it, at most once per window, and holds them to settlement."),
      h("ul", {},
        h("li", {}, `On a month of Polymarket's trade tape, a 99¢ favourite in the last 30 s won ${pct(r.chance, 2)} of the time; buying at 99¢ breaks even at 99%. It paid from about 45 seconds left, at every hour and on every day.`),
        h("li", {}, r.order_size ? `Bought in orders of ${r.order_size} contracts: fees are rounded to the cent per order, so these pay nothing at 99¢.` : "Pays the taker fee, about 0.1¢ a contract at 99¢."),
        h("li", {}, r.stop ? `A stop-loss: if the favourite's bid falls to ${cents(r.stop)} before the end, it sells at the bid a second later. On the month's tape that took away every $1 loss and kept the average.` : "No stop-loss: held to settlement."),
        h("li", {}, "It needs no model: only the market's own prices. The other side of the book must agree which side is the favourite."),
        h("li", {}, "The catch is that the favourite is rarely offered at 99¢ so late. This account counts how often it can buy, and what comes of it."),
        h("li", {}, `Not in the last ${r.min_left} seconds: an order couldn't arrive in time.`))]
      : account === "kalshi"
      ? [h("p", {}, "Kalshi lists the exact same 15-minute bet and trades far more. Each second this account compares what Kalshi's buyers pay for each side with what that side costs on Polymarket. ",
        "If Polymarket is cheaper by more than ", h("b", {}, cents(r.threshold, 1)), " after its fee, it buys ",
        h("b", {}, `${r.contracts} contracts`), " on Polymarket, at most once per window, and holds them to settlement."),
      h("ul", {},
        h("li", {}, `No new trade in a window's last ${r.min_left} seconds.`),
        h("li", {}, "Only the 15-minute window (Kalshi has no 5-minute twin)."),
        h("li", {}, "An ordinary bet, not an arbitrage: nothing is bought on Kalshi. On 30 days of history it made about +0.6c a contract, within the noise."))]
      : [h("p", {}, "Each second, for each open window, the live model's chance of Up is compared with what each side costs. ",
        "If buying one side is worth more than ", h("b", {}, cents(r.threshold)), " a contract after the fee, it buys ",
        h("b", {}, `${r.contracts} contracts`), ", at most once per window, and holds them to settlement."),
      h("ul", {},
        h("li", {}, `No new trade in a window's last ${r.min_left} seconds.`),
        h("li", {}, "Only once the live estimate has been checked against BRTI for two minutes."),
        h("li", {}, "The same rule the backtests use (strategy.py), so results compare."))];
    const verdict = (VERDICTS[account] || {})[horizon];
    const before = view.before;
    rules.replaceChildren(
      ...(verdict ? [h("div", { class: `verdict ${verdict[0]}`, style: { marginBottom: "12px" } }, h("i", { class: "status-icon" }), h("div", {}, h("b", {}, verdict[1]), verdict[2]))] : []),
      ...intro,
      h("p", {}, "Its orders arrive a second after it decides, the shortest delay the recorder can check: an order fills only if the price is still there or better, and is missed otherwise (the rule may try again)."),
      ...(before && before.trades ? [h("p", { class: "hint" }, `Before 23 November 2026 it filled at the price it saw, that same second: ${before.trades.toLocaleString()} trades, ${signedUsd(before.realized)} settled. Those fills are kept apart (trades-instant.jsonl), since that price was often gone a second later.`)] : []),
      h("p", { class: "hint" }, "Simulated orders only. No order is ever sent. The size waiting at the price isn't checked."));
    rows.replaceChildren(...view.trades.map((t) => h("tr", {},
      h("td", {}, `${dayLabel(t.t)} ${clock(t.t)}`),
      h("td", {}, `${t.h} · ends ${clock(t.end)}`),
      h("td", {}, side(t.side)),
      h("td", { class: "num" }, cents(t.price)),
      h("td", { class: "num" }, t.contracts),
      h("td", { class: "num" }, usd(t.fee)),
      h("td", { class: "num" }, pct(t.chance)),
      h("td", { class: "num" }, signedCents(t.edge)),
      h("td", {}, statusChip(t.status)),
      h("td", { class: `num ${tone(t.pnl)}` }, t.pnl === undefined ? "–" : signedUsd(t.pnl)))));
    if (!view.trades.length) {
      rows.append(h("tr", {}, h("td", { colspan: 10 }, empty("No trades yet", "The paper trader runs inside the recorder. It needs the recorder running with live exchange prices."))));
    }
  }
  return { tiles: Object.values(tiles), rules, sections: [table], fill,
    emptyNote: account === "late"
      ? "The line appears after the first trade settles. It only buys in a window's last 45 seconds, when the favourite is offered at 99¢, which is rare."
      : "The line appears after the first trade settles. The rule only buys when its price disagrees with the market by more than the fee plus its threshold." };
}

// The market maker: resting quotes on both sides, filled by real trades
function makerPage(account) {
  const tiles = {
    realized: tile("Settled P&L", "–"), unrealized: tile("Open P&L", "–"),
    windows: tile("Windows settled", "–"), fills: tile("Fills", "–"),
    volume: tile("Contracts traded", "–"),
    edge: account === "rewards" ? tile("Rewards earned", "–") : tile("Edge at fill", "–"),
  };
  const rules = h("div", { class: "rules" });
  const working = h("tbody");
  const windowRows = h("tbody");
  const fillRows = h("tbody");
  const sections = [
    h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Resting now"),
      h("span", { class: "hint" }, "Its simulated orders this second. \"Ahead\" is how many contracts were already waiting at that price.")),
    h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {},
      h("th", {}, "Window"), h("th", { class: "num" }, "Bid (buy Up)"), h("th", { class: "num" }, "Ahead"),
      h("th", { class: "num" }, "Ask (sell Up)"), h("th", { class: "num" }, "Ahead"), h("th", {}, "Holds"),
      h("th", { class: "num" }, "Fills"))), working))),
    h("div", { class: "grid-2" },
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Windows"),
        h("span", { class: "hint" }, "Newest first. P&L is the cash from its fills plus $1 a contract held on the winning side.")),
      h("div", { class: "table-wrap tall" }, h("table", {}, h("thead", {}, h("tr", {},
        h("th", {}, "Window"), h("th", { class: "num" }, "Fills"), h("th", { class: "num" }, "Contracts"),
        h("th", {}, "Held"), h("th", {}, "Result"), h("th", { class: "num" }, "P&L"))), windowRows))),
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Recent fills"),
        h("span", { class: "hint" }, "Edge: the fill price against the fair value when the order went in")),
      h("div", { class: "table-wrap tall" }, h("table", {}, h("thead", {}, h("tr", {},
        h("th", {}, "Time"), h("th", {}, "Window"), h("th", {}, "Did"), h("th", { class: "num" }, "Price"),
        h("th", { class: "num" }, "Qty"), h("th", { class: "num" }, "Edge"))), fillRows)))),
  ];

  function fill(view) {
    const s = view.summary;
    setText(tiles.realized.value, signedUsd(s.realized));
    tiles.realized.value.className = `value ${tone(s.realized)}`;
    setText(tiles.unrealized.value, signedUsd(s.unrealized));
    setText(tiles.unrealized.note, `${s.open} window${s.open === 1 ? "" : "s"} open`);
    setText(tiles.windows.value, s.windows.toLocaleString());
    setText(tiles.windows.note, s.windows ? `made money in ${s.wins} (${pct(s.win_rate)})` : "");
    setText(tiles.fills.value, s.fills.toLocaleString());
    setText(tiles.volume.value, Math.round(s.volume).toLocaleString());
    setText(tiles.volume.note, s.per_contract === null ? "" : `${signedCents(s.per_contract, 2)} a contract settled`);
    if (account === "rewards") {
      const earned = (s.rewards || 0) + (s.rewards_accruing || 0);
      setText(tiles.edge.value, signedUsd(earned));
      setText(tiles.edge.note, s.per_day === null ? "none yet" : `${usd(s.per_day)} a day so far · trading ${signedUsd(s.trading)}`);
      setText(tiles.realized.note, "fills held to settlement, plus rewards paid");
    } else {
      setText(tiles.edge.value, s.avg_edge === null ? "–" : signedCents(s.avg_edge, 2));
      setText(tiles.edge.note, "per contract, by the fair value");
    }
    const r = s.rules;
    if (r.mode === "reward") {
      const p = view.program;
      const now = s.now;
      rules.replaceChildren(
        h("div", { class: "verdict bad", style: { marginBottom: "12px" } }, h("i", { class: "status-icon" }), h("div", {},
          h("b", {}, "Stopped on 22 November 2026. "),
          "Its first three days lost $5,676, $1,986 and $2,716 to being filled, against $33 of rewards: resting at the best prices of a market open for a whole day costs far more than the rewards pay. It places no orders now and only settles the day it still holds; its record stays here.")),
        h("p", {}, "Polymarket US pays ", h("b", {}, p ? `${usd(p.pool)} a day` : "a daily pool"),
          " to the orders resting near the best prices of the BTC 1-day window (5 pm to 5 pm New York time). This account rests ",
          h("b", {}, `${r.size.toLocaleString()} contracts at the best bid and the best ask`),
          ", joining the line already there, and is credited each second with the share its orders would have scored."),
        h("ul", {},
          h("li", {}, p ? `How the pool is shared: each side's orders, walking out from the best price until ${p.target.toLocaleString()} contracts, score their size × ${p.discount} for each tick behind the best. A second pays nobody unless both sides reach ${p.target.toLocaleString()} within ${cents(p.max_spread)} of the middle. Under $1 a day isn't paid.` : "Waiting for the reward program."),
          h("li", {}, "The cost is being filled: the first seller to reach a bid at the best price may know the price is falling. Fills are simulated from Polymarket's live trades, behind everyone already waiting at the price."),
          h("li", {}, `Holds at most ${r.max_position.toLocaleString()} contracts either way. Stops quoting ${Math.round(r.stop_before_end / 60)} minutes before the end, and when the price is outside ${cents(r.band[0])}–${cents(r.band[1])}.`),
          h("li", {}, now ? [`This second: ${pct(now.bid)} of the bid side's score and ${pct(now.ask)} of the ask's, `, now.qualifies ? "a second that pays." : h("b", {}, "a second that pays nobody (the book is too thin or too wide).")] : "Not scoring this second (no live book).")),
        h("p", { class: "hint" }, "Simulated fills only. No order is ever sent. The page doesn't say how a second's money is split between the two sides; this takes half each."));
    } else if (r.mode === "late") {
      rules.replaceChildren(
        h("p", {}, "The late favourite, waited for instead of bought. In a window's last ", h("b", {}, `${r.late_left} seconds`),
          ", when the market already bids ", h("b", {}, `${cents(r.late_trigger)} or more`), " for one side, this account rests a bid of ",
          h("b", {}, cents(r.late_price)), ` for ${r.size} contracts of that side, and holds whatever it gets to settlement. Makers pay no fee.`),
        h("ul", {},
          h("li", {}, "Most trades this late are people selling the favourite into 99¢ bids. Those sellers are who could fill it."),
          h("li", {}, "It joins the back of the line already waiting at 99¢, and is filled only by real trades from Polymarket's live stream that get through everyone ahead of it."),
          h("li", {}, "It never takes an offer: if the favourite is offered at 99¢, the \"Late favourite\" account is the one that buys."),
          h("li", {}, `At most ${r.max_position} contracts a window. A favourite that loses costs about $1 a contract held.`)),
        h("p", { class: "hint" }, "Simulated fills only. No order is ever sent. The danger: the seller who gets through a long line late in a window may be the one who knows the price is about to turn."));
    } else rules.replaceChildren(
      h("p", {}, "Instead of buying at the market's price and paying the taker fee, this account rests its own orders and waits for others to trade with them. Makers pay no fee on Polymarket US. ",
        "Each second, for each open window, it keeps a bid ", h("b", {}, `at least ${cents(r.edge)} below`), " the fair value and an ask ", h("b", {}, `at least ${cents(r.edge)} above`), ", ",
        h("b", {}, `${r.size} contracts`), " each, never crossing the market's own best prices."),
      h("ul", {},
        h("li", {}, "Fair value: Kalshi's midpoint for the 15-minute window (the same bet, far busier), the live model for the 5-minute one."),
        h("li", {}, `Holds at most ${r.max_position} contracts either way, and leans its prices ${cents(r.skew, 2)} per contract held, to shed what it holds.`),
        h("li", {}, `No quotes in a window's last ${r.stop_before_end} seconds, or when the fair value is outside ${cents(r.band[0])}–${cents(r.band[1])}.`),
        h("li", {}, "Filled only by real trades from Polymarket's live stream that would have reached it: it waits behind everyone already at its price, and its orders and cancels take " + `${r.latency} s to arrive.`)),
      h("p", { class: "hint" }, "Simulated fills only. No order is ever sent. The danger for a maker is the trader who knows more: the research page's markouts show whether prices moved against its fills."));
    const open = Object.entries(view.working || {});
    working.replaceChildren(...open.map(([, w]) => h("tr", {},
      h("td", {}, `${w.h} · ends ${clock(w.end)}`),
      h("td", { class: "num" }, w.bid === null ? "–" : `${cents(w.bid)} × ${Math.round(w.bid_size)}`),
      h("td", { class: "num" }, w.bid === null ? "" : Math.round(w.bid_queue).toLocaleString()),
      h("td", { class: "num" }, w.ask === null ? "–" : `${cents(w.ask)} × ${Math.round(w.ask_size)}`),
      h("td", { class: "num" }, w.ask === null ? "" : Math.round(w.ask_queue).toLocaleString()),
      h("td", {}, held(w.position)),
      h("td", { class: "num" }, w.fills))));
    if (!open.length) working.append(h("tr", {}, h("td", { colspan: 7 }, empty("Not quoting", "The maker needs the recorder running with the live stream (API keys in .env)."))));
    windowRows.replaceChildren(...view.windows.map((w) => h("tr", {},
      h("td", {}, `${w.h} · ${dayLabel(w.end)} ends ${clock(w.end)}`),
      h("td", { class: "num" }, w.fills),
      h("td", { class: "num" }, Math.round(w.volume).toLocaleString()),
      h("td", {}, held(w.position)),
      h("td", {}, statusChip(w.status)),
      h("td", { class: `num ${tone(w.pnl)}` }, w.pnl === undefined ? "–" : signedUsd(w.pnl)))));
    if (!view.windows.length) windowRows.append(h("tr", {}, h("td", { colspan: 6 }, empty("No fills yet", "A window appears here once one of its orders is filled."))));
    fillRows.replaceChildren(...view.fills.map((f) => h("tr", {},
      h("td", {}, clockSeconds(f.t)),
      h("td", {}, `${f.h} ${clock(f.end)}`),
      h("td", {}, f.side === "buy" ? ["Bought ", side("up")] : ["Sold ", side("up")], f.how === "crossed" ? h("span", { class: "muted small", title: "The market moved through the order" }, " · crossed") : ""),
      h("td", { class: "num" }, cents(f.price)),
      h("td", { class: "num" }, Math.round(f.qty * 100) / 100),
      h("td", { class: `num ${tone(f.fair === null ? null : (f.side === "buy" ? f.fair - f.price : f.price - f.fair))}` },
        f.fair === null ? "–" : signedCents(f.side === "buy" ? f.fair - f.price : f.price - f.fair)))));
  }
  return { tiles: Object.values(tiles), rules, sections, fill,
    emptyNote: "The line appears after the first window it traded settles." };
}

export function paper(root, app) {
  const horizon = app.horizon;
  let account = recall("paper.account", "model");
  if (!ACCOUNTS[account] || !trades(account, horizon)) account = "model";
  let page = null;
  let chart = null;
  const switcher = h("div", { class: "segmented", role: "tablist" });
  for (const [value, a] of Object.entries(ACCOUNTS).filter(([value]) => trades(value, horizon))) {
    switcher.append(h("button", { "data-value": value, onclick: () => { account = value; remember("paper.account", value); build(); } }, a.label));
  }
  const heroLabel = h("div", { class: "label" }, "Paper account");
  const hero = h("div", { class: "hero-value" }, "–");
  const heroNote = h("div", { class: "hero-note" });
  const tileBox = h("div", { class: "hero-tiles six" });
  const chartBox = h("div", { class: "chart chart-equity" });
  const chartEmpty = h("div", { class: "chart-empty" });
  const rulesBox = h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "The rule")));
  const rest = h("div", { class: "stack" });

  root.append(
    h("div", { class: "filter-row" }, switcher, h("span", { class: "hint" },
      `The ${app.lengthName()} accounts, each with its own rule and balance; the other length's are separate. All of them trade only on Polymarket.`)),
    h("section", { class: "card hero-card" }, h("div", { class: "hero" }, heroLabel, hero, heroNote), tileBox),
    h("div", { class: "grid-wide" },
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Equity"),
        h("span", { class: "hint" }, "After each settled window")), chartBox, chartEmpty),
      rulesBox),
    rest);

  function build() {
    for (const b of switcher.children) b.classList.toggle("active", b.dataset.value === account);
    setText(heroLabel, account === "rewards" ? `${ACCOUNTS[account].name} (1-day window)` : `${ACCOUNTS[account].name}, ${app.lengthName()} windows`);
    page = MAKER_ACCOUNTS.has(account) ? makerPage(account) : takerPage(account, horizon);
    tileBox.replaceChildren(...page.tiles);
    rulesBox.replaceChildren(rulesBox.firstChild, page.rules);
    rest.replaceChildren(...page.sections);
    refresh();
  }

  async function refresh() {
    const asked = account;
    let view;
    try { view = await api(`/api/paper?account=${asked}&h=${horizon}`); } catch (e) { return; }
    if (asked !== account) return; // switched meanwhile
    const s = view.summary;
    setText(hero, usd(s.equity));
    setText(heroNote, `Started with ${usd(s.start)} · ${signedUsd(s.equity - s.start)} so far`);
    heroNote.className = `hero-note ${tone(s.equity - s.start)}`;
    page.fill(view);
    if (chart) { chart.remove(); chart = null; }
    if (view.equity.length > 1) {
      chartBox.style.display = "block";
      chartEmpty.replaceChildren();
      chart = equityChart(chartBox, view.equity, s.start);
    } else {
      chartBox.style.display = "none";
      chartEmpty.replaceChildren(empty("Nothing settled yet", page.emptyNote));
    }
  }

  build();
  const timer = setInterval(refresh, 5_000);
  return { destroy() { clearInterval(timer); if (chart) chart.remove(); } };
}
