// Small helpers shared by every page: building elements, formatting numbers, fetching.

// h("div", {class: "card"}, child, "text", ...): an element. Strings become text nodes
// (never HTML), so data from files can't inject markup.
export function h(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "style" && typeof value === "object") Object.assign(node.style, value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key === "text") node.textContent = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  append(node, children);
  return node;
}

export function append(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

// An SVG element (for icons and the hand-drawn charts)
const SVG = "http://www.w3.org/2000/svg";
export function s(tag, attrs, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "text") node.textContent = value;
    else node.setAttribute(key, value);
  }
  for (const child of children.flat(Infinity)) if (child) node.append(child);
  return node;
}

export function setText(node, text) {
  const value = text === null || text === undefined ? "–" : String(text);
  if (node.textContent !== value) node.textContent = value;
}

// Numbers

const usdFormat = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2,
});
export const usd = (x) => (x === null || x === undefined ? "–" : usdFormat.format(x));
export const signedUsd = (x) =>
  x === null || x === undefined ? "–" : `${x >= 0 ? "+" : "−"}${usdFormat.format(Math.abs(x))}`;
export const pct = (x, digits = 0) =>
  x === null || x === undefined ? "–" : `${(x * 100).toFixed(digits)}%`;
export const cents = (x, digits = 0) =>
  x === null || x === undefined ? "–" : `${(x * 100).toFixed(digits)}¢`;
export const signedCents = (x, digits = 1) =>
  x === null || x === undefined ? "–" : `${x >= 0 ? "+" : "−"}${Math.abs(x * 100).toFixed(digits)}¢`;
export const num = (x, digits = 0) =>
  x === null || x === undefined
    ? "–"
    : x.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
export const bytes = (n) => {
  if (n === null || n === undefined) return "–";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
  return `${n.toFixed(n >= 100 || i === 0 ? 0 : 1)} ${units[i]}`;
};

// "+" good / "−" bad colouring for money and edges (the sign carries it too)
export const tone = (x) => (x === null || x === undefined || Math.abs(x) < 1e-9 ? "" : x > 0 ? "pos" : "neg");

// Times: the Mac's own time zone

const clockFormat = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
const clockSecondsFormat = new Intl.DateTimeFormat(undefined, {
  hour: "numeric", minute: "2-digit", second: "2-digit",
});
const dayFormat = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" });
export const clock = (t) => clockFormat.format(new Date(t * 1000));
export const clockSeconds = (t) => clockSecondsFormat.format(new Date(t * 1000));
export const dayLabel = (t) => dayFormat.format(new Date(t * 1000));
export const utcClock = (t) => new Date(t * 1000).toISOString().slice(11, 19);
export function countdown(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
export function ago(seconds) {
  if (seconds === null || seconds === undefined) return "–";
  if (seconds < 2) return "just now";
  if (seconds < 90) return `${Math.round(seconds)} s ago`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 172800) return `${(seconds / 3600).toFixed(1)} h ago`;
  return `${Math.round(seconds / 86400)} days ago`;
}

// Fetching

export async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    let detail = response.statusText;
    try { detail = (await response.json()).detail || detail; } catch (e) { /* not JSON */ }
    throw new Error(detail);
  }
  return response.json();
}

export const post = (path, body) =>
  api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });

// Remembered choices (per viewer, harmless if unavailable)
export function remember(key, value) {
  try { localStorage.setItem(`polybtc.${key}`, JSON.stringify(value)); } catch (e) { /* ok */ }
}
export function recall(key, fallback) {
  try {
    const value = localStorage.getItem(`polybtc.${key}`);
    return value === null ? fallback : JSON.parse(value);
  } catch (e) {
    return fallback;
  }
}

// Up / Down as a mark plus a word, never colour alone
export function side(sideName, extra) {
  const up = sideName === "up";
  return h("span", { class: `side ${up ? "up" : "down"}` },
    h("i", { class: "tri", "aria-hidden": "true" }), up ? "Up" : "Down", extra ? ` ${extra}` : "");
}

// A labelled figure: label on top, value below (with an optional note)
export function tile(label, value, note, className) {
  const valueNode = h("div", { class: "value" }, value);
  const noteNode = h("div", { class: "note" }, note || "");
  const node = h("div", { class: `tile ${className || ""}` }, h("div", { class: "label" }, label),
    valueNode, noteNode);
  node.value = valueNode;
  node.note = noteNode;
  return node;
}

export function empty(message, detail) {
  return h("div", { class: "empty" }, h("div", { class: "empty-title" }, message),
    detail ? h("div", { class: "empty-detail" }, detail) : null);
}
