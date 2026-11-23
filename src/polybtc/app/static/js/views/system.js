// System: are the background jobs running, what's on disk, what happened, and the logs.

import { ago, api, bytes, clock, dayLabel, empty, h, post, setText, usd } from "../util.js";
import { EXCHANGE_NAMES } from "./live.js";

export function system(root) {
  const jobs = h("div", { class: "grid-2" });
  const exchanges = h("div");
  const coverage = h("div");
  const events = h("div", { class: "events" });
  const log = h("pre", { class: "log" });
  const historyLog = h("pre", { class: "log short" });
  const message = h("span", { class: "hint" });

  root.append(
    jobs,
    h("div", { class: "grid-2" },
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Data on disk")), coverage),
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Exchange connections")), exchanges)),
    h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Recent events"),
      h("span", { class: "hint" }, "Errors, restarts and paper trades from the last two days")), events),
    h("div", { class: "grid-2" },
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "Recorder log"),
        h("span", { class: "hint" }, "data/logs/record.log")), log),
      h("section", { class: "card" }, h("div", { class: "card-head" }, h("h2", {}, "History download log"),
        h("span", { class: "hint" }, "data/logs/history.log")), historyLog)),
    h("p", { class: "hint credits" }, "Charts by TradingView Lightweight Charts™ (Apache License 2.0), ",
      h("a", { href: "https://www.tradingview.com/", target: "_blank", rel: "noopener" }, "tradingview.com"),
      ". Prices from Polymarket US, Coinbase, Kraken, Crypto.com and Bitstamp."),
  );

  async function act(action, button) {
    button.disabled = true;
    message.textContent = "";
    try {
      await post(`/api/system/${action}`);
      message.textContent = action === "restart" ? "Restarting the recorder…" : "Downloading history…";
    } catch (e) {
      message.textContent = e.message;
    }
    setTimeout(() => { button.disabled = false; refresh(); }, 2500);
  }

  function jobCard(title, job, what, action, actionLabel, extra) {
    const running = job.state.startsWith("running");
    const tone = !job.installed ? "bad" : running || job.state.startsWith("waiting (last run exited: 0)") || job.state === "waiting" ? "ok" : "warn";
    const button = h("button", { class: "button", onclick: (e) => act(action, e.target) }, actionLabel);
    return h("section", { class: "card job" },
      h("div", { class: "card-head" }, h("h2", {}, title),
        h("span", { class: `status ${tone}` }, h("i", { class: "status-icon" }), job.installed ? job.state : "Not installed")),
      h("p", { class: "hint" }, what), extra,
      job.installed ? h("div", { class: "actions" }, button, message)
        : h("p", { class: "hint" }, "Set it up in Terminal: ", h("code", {}, "uv run polybtc-service install")));
  }

  async function refresh() {
    let s;
    try { s = await api("/api/system"); } catch (e) { return; }
    jobs.replaceChildren(
      jobCard("Recorder", s.jobs.recorder, "Saves the markets, BTC's feed and live exchange prices every second, and runs the paper accounts. Starts at login, and restarts if it stops.",
        "restart", "Restart",
        [h("div", { class: "kv" }, h("span", {}, "Live data written"), h("b", {}, s.live_age === null ? "never" : ago(s.live_age))),
          h("div", { class: "kv" }, h("span", {}, "Polymarket live stream"),
            s.stream
              ? h("span", { class: `status ${s.stream.connected ? "ok" : "warn"}` }, h("i", { class: "status-icon" }),
                s.stream.connected ? `connected, ${s.stream.messages.toLocaleString()} messages` : `reconnecting${s.stream.problem ? `: ${s.stream.problem.slice(0, 60)}` : ""}`)
              : h("span", { class: "status neutral" }, h("i", { class: "status-icon" }), "not set up (no API keys in .env)"))]),
      jobCard("History download", s.jobs.history, "Keeps our own copy of Polymarket's history (30 days of the feed, ~4 weeks of windows) before it's deleted. Every hour at 20 past.",
        "history", "Download now",
        h("div", { class: "kv" }, h("span", {}, "History held"), h("b", {}, s.coverage.history.days ? `${s.coverage.history.days} days, ${s.coverage.history.first} to ${s.coverage.history.last}` : "none"))));

    coverage.replaceChildren(
      h("div", { class: "kv" }, h("span", {}, "Everything in data/"), h("b", {}, bytes(s.coverage.total_bytes))),
      h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Day (UTC)"), h("th", { class: "num" }, "Size"),
        h("th", { class: "num" }, "Live prices"), h("th", { class: "num" }, "Quotes"), h("th", { class: "num" }, "Order books"))),
      h("tbody", {}, s.coverage.recorded.map((d) => h("tr", {}, h("td", {}, d.day), h("td", { class: "num" }, bytes(d.bytes)),
        h("td", { class: "num" }, bytes(d.files.spot)), h("td", { class: "num" }, bytes(d.files.quotes)), h("td", { class: "num" }, bytes(d.files.books))))))));
    if (!s.coverage.recorded.length) coverage.append(empty("Nothing recorded yet"));

    const names = new Set([...Object.keys(s.exchanges), ...Object.keys(s.problems)]);
    exchanges.replaceChildren(...[...names].sort().map((name) => {
      const e = s.exchanges[name];
      const problem = s.problems[name];
      const ok = e && e.used;
      return h("div", { class: "exchange-row" },
        h("span", { class: `status ${ok ? "ok" : problem ? "bad" : "warn"}` }, h("i", { class: "status-icon" }), EXCHANGE_NAMES[name] || name),
        h("span", { class: "muted" }, e ? `${usd((e.bid + e.ask) / 2)} · ${e.age.toFixed(1)} s old` : "no quote"),
        problem ? h("span", { class: "muted small" }, problem.slice(0, 100)) : null);
    }));
    if (!names.size) exchanges.append(empty("No exchange data", "The recorder reads them while it runs."));

    events.replaceChildren(...s.events.slice(0, 40).map((e) => {
      const kind = e.event === "error" ? "bad" : e.event.startsWith("paper") ? "neutral" : e.event === "start" || e.event === "stop" ? "ok" : "warn";
      const detail = e.error || e.slug || (e.horizons ? e.horizons.join(", ") : "") || "";
      return h("div", { class: "event" }, h("span", { class: "event-time" }, `${dayLabel(e.t)} ${clock(e.t)}`),
        h("span", { class: `status ${kind}` }, h("i", { class: "status-icon" }), e.event),
        h("span", { class: "muted" }, e.part ? `${e.part}: ` : "", String(detail).slice(0, 160),
          e.pnl !== undefined ? ` (${e.pnl >= 0 ? "+" : "−"}${usd(Math.abs(e.pnl))})` : ""));
    }));
    if (!s.events.length) events.append(empty("Nothing yet"));
    setText(log, s.logs.record.join("\n") || "No log yet.");
    setText(historyLog, s.logs.history.join("\n") || "No log yet.");
  }

  refresh();
  const timer = setInterval(refresh, 5000);
  return { destroy() { clearInterval(timer); } };
}
