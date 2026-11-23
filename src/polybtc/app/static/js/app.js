// The app shell: sidebar, top bar, the once-a-second refresh, and switching pages.

import { ago, api, clockSeconds, countdown, h, recall, remember, s, setText, utcClock } from "./util.js";
import { live } from "./views/live.js";
import { paper } from "./views/paper.js";
import { research } from "./views/research.js";
import { system } from "./views/system.js";
import { windows } from "./views/windows.js";

const icon = (d) => s("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
  "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" },
s("path", { d }));

const PAGES = {
  live: { title: "Live", sub: "The open window, second by second", view: live,
    icon: "M3 12h4l3-8 4 16 3-8h4" },
  paper: { title: "Paper trading", sub: "Simulated accounts trading on Polymarket. No real orders", view: paper,
    icon: "M4 7a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2zM4 10h16M15 14h2" },
  windows: { title: "Windows", sub: "Every window the recorder saw settle", view: windows,
    icon: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2" },
  research: { title: "Research", sub: "Which ways of trading these markets would have made money?", view: research,
    icon: "M4 19V10M10 19V5M16 19v-7M3 19h18" },
  system: { title: "System", sub: "Background jobs, data, events and logs", view: system, shared: true,
    icon: "M4 5h16v6H4zM4 13h16v6H4zM8 8h.01M8 16h.01" },
};

const root = document.getElementById("view");
const nav = document.getElementById("nav");
const title = document.getElementById("title");
const subtitle = document.getElementById("subtitle");
const liveStatus = document.getElementById("live-status");
const liveDetail = document.getElementById("live-detail");
const clocks = document.getElementById("clocks");
const timers = document.getElementById("timers");
const lengthSwitch = document.getElementById("length");

// The window length the whole app shows: the 5-minute windows or the 15-minute ones, never both
const LENGTHS = { "5m": "5-minute", "15m": "15-minute" };
let horizon = recall("horizon", "15m");
if (!LENGTHS[horizon]) horizon = "15m";

let page = recall("page", "live");
if (!PAGES[page]) page = "live";
let current = null;
let lastSnapshot = null;

const app = { go, get horizon() { return horizon; }, lengthName: (h) => LENGTHS[h || horizon] };

for (const [value, label] of Object.entries(LENGTHS)) {
  lengthSwitch.append(h("button", { "data-value": value, title: `Show the ${label} windows`, onclick: () => setHorizon(value) }, label));
}

function setHorizon(value) {
  if (!LENGTHS[value] || value === horizon) return;
  horizon = value;
  remember("horizon", value);
  showLength();
  go(page);
  showClocks(lastSnapshot);
}

function showLength() {
  for (const b of lengthSwitch.children) b.classList.toggle("active", b.dataset.value === horizon);
}
showLength();

function go(name) {
  if (!PAGES[name]) return;
  if (current && current.destroy) current.destroy();
  page = name;
  remember("page", name);
  for (const button of nav.children) button.classList.toggle("active", button.dataset.page === name);
  setText(title, PAGES[name].title);
  setText(subtitle, PAGES[name].shared ? PAGES[name].sub : `${PAGES[name].sub} · ${LENGTHS[horizon]} windows`);
  document.title = `${PAGES[name].title} · Poly BTC`;
  root.replaceChildren();
  root.scrollTop = 0;
  document.querySelector("main").scrollTop = 0;
  current = PAGES[name].view(root, app);
  if (lastSnapshot && current.update) current.update(lastSnapshot);
}

Object.entries(PAGES).forEach(([name, p], i) => {
  nav.append(h("button", { "data-page": name, onclick: () => go(name), title: `${p.title} (⌘${i + 1})` },
    icon(p.icon), h("span", {}, p.title), h("kbd", {}, `⌘${i + 1}`)));
});

document.addEventListener("keydown", (event) => {
  if (!(event.metaKey || event.ctrlKey)) return;
  const index = Number(event.key) - 1;
  const names = Object.keys(PAGES);
  if (index >= 0 && index < names.length) { event.preventDefault(); go(names[index]); }
});

function showStatus(snap, failed) {
  let kind = "ok";
  let label = "Recording";
  let detail = "";
  if (failed) { kind = "bad"; label = "App server stopped"; detail = "Close and reopen the app"; }
  else if (snap.missing) { kind = "bad"; label = "No live data"; detail = "The recorder isn't running"; }
  else if (snap.stale) { kind = "warn"; label = "Stale"; detail = `Last update ${ago(snap.age)}`; }
  else {
    const used = Object.values(snap.exchanges || {}).filter((e) => e.used).length;
    detail = `${used} exchange${used === 1 ? "" : "s"} · updated ${ago(snap.age)}`;
  }
  liveStatus.className = `status ${kind}`;
  setText(liveStatus.querySelector("span"), label);
  setText(liveDetail, detail);
}

function showClocks(snap) {
  const now = Date.now() / 1000;
  setText(clocks.querySelector(".local"), clockSeconds(now));
  setText(clocks.querySelector(".utc"), `${utcClock(now)} UTC`);
  const ws = (snap && snap.windows) || {};
  timers.replaceChildren(...[horizon].filter((k) => ws[k]).map((k) =>
    h("span", { class: "timer" }, h("span", { class: "muted" }, k), countdown(ws[k].end - now))));
}

async function tick() {
  let snap = null;
  let failed = false;
  try { snap = await api("/api/live"); } catch (e) { failed = true; }
  if (snap) lastSnapshot = snap;
  showStatus(snap || {}, failed);
  showClocks(snap || lastSnapshot);
  if (snap && current && current.update) {
    try { current.update(snap); } catch (e) { console.error(e); }
  }
}

go(page);
tick();
setInterval(tick, 1000);
