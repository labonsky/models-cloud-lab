"use strict";

const get = id => document.getElementById("mc-" + id);
const formats = new Map([["Basalt", "mc-basalt"], ["GGUF", "mc-gguf"], ["SafeTensors", "mc-safe"]]);
const collator = new Intl.Collator("en", {numeric: true, sensitivity: "base"});
const byName = (a, b) => collator.compare(a.name, b.name);
const bySize = (a, b) => b.size - a.size || byName(a, b);
const order = {
  variants: (a, b) => b.variants.length - a.variants.length || bySize(a, b),
  size: bySize,
  name: byName
};
const gib = n => (n / 2 ** 30).toFixed(2);
const count = (n, term) => n + " " + term + (n === 1 ? "" : "s");
const expanded = new Set();
let groups = [];
let inventory;
let stale = false;

// Only create text nodes for data from the host, including filenames and warnings.
function node(tag, className = "", text = "") {
  const el = document.createElement(tag);
  el.className = className;
  el.textContent = text;
  return el;
}

function segment(item, total) {
  const bar = node("span", formats.get(item.format));
  bar.style.flexGrow = item.size / total;
  return bar;
}

function setInventory(models) {
  const catalog = new Map();
  const totals = new Map();
  let total = 0;
  for (const m of models) {
    if (!catalog.has(m.name)) catalog.set(m.name, {name: m.name, variants: [], size: 0});
    const group = catalog.get(m.name);
    group.variants.push(m);
    group.size += m.size;
    totals.set(m.format, (totals.get(m.format) || 0) + m.size);
    total += m.size;
  }
  groups = [...catalog.values()];
  for (const group of groups) group.variants.sort(bySize);

  const large = total >= 2 ** 40;
  const amount = large ? (total / 2 ** 40).toFixed(2) : gib(total);
  get("total").replaceChildren(node("strong", "", amount), large ? "TiB" : "GiB");
  get("n").textContent = count(groups.length, "model");
  get("variants").textContent = count(groups.length, "model") + " · " + count(models.length, "variant");
  get("key").replaceChildren();
  get("meter").replaceChildren();
  const descriptions = [];
  for (const [format, style] of formats) {
    const size = totals.get(format);
    if (!size) continue;
    const label = gib(size) + " GiB";
    const key = node("span", "mc-key-item");
    key.append(node("span", "mc-legend " + style, format), node("span", "", label));
    get("key").append(key);
    get("meter").append(segment({format, size}, total));
    descriptions.push(format + " " + label);
  }
  get("meter").setAttribute("aria-label", descriptions.join(", ") || "No model weights");
}

function variant(item, id) {
  const status = stale ? null : item.loaded;
  const path = item.files[0].path;
  const box = node("div", "mc-v");
  const button = node("button", "mc-vbtn");
  const files = node("div", "mc-files");
  files.id = "mc-file-" + id;
  for (const file of item.files) {
    const row = node("div", "mc-file");
    row.append(node("code", "", file.path), node("span", "", gib(file.size) + " GiB"));
    files.append(row);
  }
  button.dataset.path = path;
  button.setAttribute("aria-controls", files.id);
  button.append(node("span", "mc-kind " + formats.get(item.format), item.format),
                node("span", "mc-tag", item.quant || "Unknown"));
  if (status === true) {
    button.classList.add("mc-running");
    button.append(node("span", "mc-badge", "Loaded"));
  } else if (status !== false) {
    const badge = node("span", "mc-badge mc-unknown", "Unknown");
    badge.setAttribute("aria-label", "Load status unknown");
    button.append(badge);
  }
  const amount = node("span", "mc-amount", gib(item.size));
  amount.append(node("span", "", " GiB"));
  const arrow = node("i", "", "›");
  arrow.setAttribute("aria-hidden", "true");
  button.append(amount, arrow);
  function open(visible) {
    button.setAttribute("aria-expanded", String(visible));
    files.hidden = !visible;
    if (visible) expanded.add(path);
    else expanded.delete(path);
  }
  open(expanded.has(path));
  button.onclick = () => open(files.hidden);
  box.append(button, files);
  return box;
}

function card(group, id) {
  const article = node("article", "mc-model-card");
  const head = node("div", "mc-card-top");
  const title = node("h3", "", group.name);
  title.id = "mc-heading-" + id;
  article.setAttribute("aria-labelledby", title.id);
  head.append(title);
  article.append(head);
  if (!stale && group.variants.some(m => m.loaded)) article.classList.add("mc-live");

  if (group.variants.length > 1) {
    const sum = node("span", "mc-sum");
    sum.append(node("b", "", gib(group.size)), " GiB total");
    head.append(sum);
    const bar = node("div", "mc-split");
    bar.setAttribute("aria-hidden", "true");
    for (const item of group.variants) bar.append(segment(item, group.size));
    article.append(bar);
  } else {
    article.classList.add("mc-one");
  }
  const list = node("div", "mc-variants");
  group.variants.forEach((m, i) => list.append(variant(m, id + "-" + i)));
  article.append(list);
  return article;
}

function showLoaded() {
  const state = get("state");
  const loaded = get("cards").querySelectorAll(".mc-running");
  const unknown = stale || inventory.models.some(m => m.loaded == null);
  if (!loaded.length) {
    state.className = unknown ? "mc-unknown" : "mc-idle";
    state.textContent = unknown ? "Status unknown" : "None loaded";
    return;
  }
  state.className = "";
  const label = loaded.length + " loaded";
  const jump = node("button", "", label + " ›");
  jump.setAttribute("aria-label", label + (loaded.length > 1 ? ". Jump to next loaded variant" : ". Jump to loaded variant"));
  let next = 0;
  jump.onclick = () => {
    const target = loaded[next];
    target.focus({preventScroll: true});
    target.scrollIntoView({block: "center"});
    next = (next + 1) % loaded.length;
  };
  state.replaceChildren(jump);
}

function draw() {
  const focusPath = document.activeElement.dataset.path;
  groups.sort(order[get("sort").value]);
  get("cards").replaceChildren(...groups.map(card));
  get("empty").hidden = groups.length > 0;
  get("sort").disabled = groups.length < 2;
  showLoaded();
  if (focusPath) {
    const buttons = get("cards").querySelectorAll(".mc-vbtn");
    [...buttons].find(b => b.dataset.path === focusPath)?.focus({preventScroll: true});
  }
}

get("sort").onchange = draw;

function status(label, message) {
  get("status").className = "mc-status " + (stale ? "mc-stale" : "mc-fresh");
  get("status").textContent = label;
  get("warning").hidden = !message;
  get("warning").textContent = message || "";
}

async function refresh() {
  try {
    const response = await fetch("/api/models", {cache: "no-store", signal: AbortSignal.timeout(9000)});
    if (!response.ok) throw new Error("Inventory unavailable");
    const data = await response.json();
    const time = new Date(data.scanned_at);
    if (!Array.isArray(data.models) || !Number.isFinite(time.getTime())) throw new Error("Invalid inventory");
    const changed = stale || JSON.stringify(data.models) !== JSON.stringify(inventory?.models);
    stale = false;
    inventory = data;
    get("host").textContent = data.host;
    get("time").dateTime = data.scanned_at;
    get("time").textContent = time.toLocaleString("en-GB", {dateStyle: "medium", timeStyle: "medium"});
    if (changed) {
      setInventory(data.models);
      draw();
    }
    document.querySelector(".mc-capacity").hidden = false;
    document.querySelector(".mc-list").hidden = false;
    status("Live", data.warning);
  } catch {
    stale = true;
    if (inventory) draw();
    status(inventory ? "Stale" : "Offline", inventory
      ? "Refresh failed. Showing the last inventory with load status unavailable. Retrying automatically."
      : "Inventory unavailable. Retrying automatically.");
  }
}

refresh();
setInterval(refresh, 10000);
