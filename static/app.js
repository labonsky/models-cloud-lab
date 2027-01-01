"use strict";

const get = id => document.getElementById("mc-" + id);
const formats = new Map([["Basalt", "mc-basalt"], ["GGUF", "mc-gguf"], ["SafeTensors", "mc-safe"]]);
const collator = new Intl.Collator("en", {numeric: true, sensitivity: "base"});
const byName = (a, b) => collator.compare(a.name, b.name);
const bySize = (a, b) => b.size - a.size || byName(a, b);
const isLoaded = group => !stale && group.variants.some(m => m.loaded);
const order = {
  variants: (a, b) => b.variants.length - a.variants.length || bySize(a, b),
  fewest: (a, b) => a.variants.length - b.variants.length || bySize(a, b),
  size: bySize,
  small: (a, b) => a.size - b.size || byName(a, b),
  name: byName,
  reverse: (a, b) => byName(b, a),
  loaded: (a, b) => Number(isLoaded(b)) - Number(isLoaded(a)) || bySize(a, b)
};
const gib = n => (n / 2 ** 30).toFixed(2);
const count = (n, term) => n + " " + term + (n === 1 ? "" : "s");
const expanded = new Set();
const advanced = ["format", "quant", "load", "min", "max"];
const filters = ["search", "family", ...advanced];
const isFamilyFilter = value => value !== "*" && value !== "flat";
const storageKey = "model-library.view.v1";
const familyPrefixes = ["DeepSeek", "Qwen", "Mistral", "LFM", "HY-MT", "Inkling", "gpt-oss", "Llama"]
  .map(label => [label, new RegExp("^" + label + "(?=\\d|\\s|$)", "i")]);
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

// A family groups related models without losing sizes, fine-tunes or file identities.
function familyName(name) {
  if (/^(?:Translate|Code|Pali)?Gemma(?=\d|\s|$)/i.test(name)) return "Gemma";
  for (const [family, pattern] of familyPrefixes) {
    if (pattern.test(name)) return family;
  }
  return name;
}

function groupBy(models, key) {
  const catalog = new Map();
  for (const m of models) {
    const name = key(m);
    if (!catalog.has(name)) catalog.set(name, {name, variants: [], size: 0});
    const group = catalog.get(name);
    group.variants.push(m);
    group.size += m.size;
  }
  return [...catalog.values()].sort(order[get("sort").value]);
}

function setChoices(key, values, selected) {
  const select = get(key);
  const target = select.querySelector("optgroup") || select;
  const choices = [...new Set(values)].sort(collator.compare);
  // An absent choice stays removable while its files are temporarily missing.
  const options = choices.map(value => new Option(value, value));
  if (selected && !choices.includes(selected) && (key !== "family" || isFamilyFilter(selected))) {
    options.push(new Option(selected + " (unavailable)", selected));
  }
  if (target === select) options.unshift(select.options[0]);
  target.replaceChildren(...options);
  select.value = selected;
}

function preferences() {
  return Object.fromEntries([...filters, "sort"].map(key => [key, get(key).value]));
}

function restore() {
  let saved;
  try {
    saved = JSON.parse(localStorage.getItem(storageKey));
  } catch {
    return;
  }
  for (const key of [...filters, "sort"]) {
    const value = saved?.[key];
    if (typeof value !== "string" || !value || value.length > 180) continue;
    const control = get(key);
    if (control.options && ![...control.options].some(o => o.value === value)) {
      if (!["family", "format", "quant"].includes(key)) continue;
      (control.querySelector("optgroup") || control).append(new Option(value, value));
    }
    control.value = value;
  }
}

function setInventory(models) {
  const state = preferences();
  setChoices("family", models.map(m => familyName(m.name)), state.family);
  setChoices("format", models.map(m => m.format), state.format);
  setChoices("quant", models.map(m => m.quant || "Unknown"), state.quant);
  const totals = new Map();
  const names = new Set();
  let total = 0;
  for (const m of models) {
    names.add(m.name);
    totals.set(m.format, (totals.get(m.format) || 0) + m.size);
    total += m.size;
  }

  const large = total >= 2 ** 40;
  const amount = large ? (total / 2 ** 40).toFixed(2) : gib(total);
  get("total").replaceChildren(node("strong", "", amount), large ? "TiB" : "GiB");
  get("n").textContent = count(names.size, "model");
  get("variants").textContent = count(names.size, "model") + " · " + count(models.length, "variant");
  get("sort").disabled = names.size < 2;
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

// Missing means a finished scan did not find this copy. Unknown includes offline storage.
function locationCounts() {
  const box = get("copies");
  const rows = inventory.models;
  box.hidden = !rows.length;
  box.replaceChildren(node("span", "", "Available variants"));
  for (const tier of Object.keys(rows[0]?.locations || {})) {
    const known = !stale && !rows.some(row => row.locations?.[tier] == null);
    const value = known ? rows.filter(row => row.locations[tier]).length : "?";
    const cell = node("span", known ? "" : "mc-unknown", tier + " ");
    cell.append(node("strong", "", String(value)));
    if (!known) cell.setAttribute("aria-label", tier + " unknown");
    box.append(cell);
  }
}

function locations(item) {
  const list = node("span", "mc-locations");
  for (const [name, found] of Object.entries(item.locations || {})) {
    const present = stale ? null : found;
    const [style, sign, text] = present ? ["", "✓", "available"] :
      present === false ? ["mc-missing", "–", "missing"] : ["mc-unknown", "?", "unknown or offline"];
    const label = node("span", style);
    label.title = name + ": " + text;
    const mark = node("span", "", " " + sign);
    mark.setAttribute("aria-hidden", "true");
    label.append(name, mark, node("span", "mc-sr", " " + text));
    list.append(label);
  }
  return list;
}

function variant(item, id) {
  const status = stale ? null : item.loaded;
  // Copies with the same path but different sizes are separate variants.
  const key = JSON.stringify([item.format, item.files]);
  const box = node("div", "mc-v");
  const button = node("button", "mc-vbtn");
  const files = node("div", "mc-files");
  files.id = "mc-file-" + id;
  for (const file of item.files) {
    const row = node("div", "mc-file");
    row.append(node("code", "", file.path), node("span", "", gib(file.size) + " GiB"));
    files.append(row);
  }
  button.dataset.key = key;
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
  button.append(amount, arrow, locations(item));
  function open(visible) {
    button.setAttribute("aria-expanded", String(visible));
    files.hidden = !visible;
    if (visible) expanded.add(key);
    else expanded.delete(key);
  }
  open(expanded.has(key));
  button.onclick = () => open(files.hidden);
  box.append(button, files);
  return box;
}

function card(group, id) {
  group.variants.sort(bySize);
  const article = node("article", "mc-model-card");
  const head = node("div", "mc-card-top");
  const title = node("h3", "", group.name);
  title.id = "mc-heading-" + id;
  article.setAttribute("aria-labelledby", title.id);
  head.append(title);
  article.append(head);
  if (isLoaded(group)) article.classList.add("mc-live");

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

function familyBlock(family, id) {
  const block = node("section", "mc-family-block");
  const header = node("header", "mc-family-head");
  const title = node("h3", "", family.name);
  title.id = "mc-family-" + id;
  block.setAttribute("aria-labelledby", title.id);
  const models = groupBy(family.variants, m => m.name);
  const info = count(models.length, "model") + " · " + count(family.variants.length, "variant");
  header.append(title, node("span", "", info), node("strong", "", gib(family.size) + " GiB"));
  const grid = node("div", "mc-family-grid");
  models.forEach((model, i) => grid.append(card(model, id + "-" + i)));
  block.append(header, grid);
  return block;
}

function showLoaded() {
  const state = get("state");
  const loaded = get("cards").querySelectorAll(".mc-running");
  const total = stale ? 0 : inventory.models.filter(m => m.loaded).length;
  const unknown = stale || inventory.models.some(m => m.loaded == null);
  if (!total) {
    state.className = unknown ? "mc-unknown" : "mc-idle";
    state.textContent = unknown ? "Status unknown" : "None loaded";
    return;
  }
  state.className = "";
  const label = total + " loaded" + (loaded.length < total ? " · " + loaded.length + " shown" : "");
  if (!loaded.length) {
    state.textContent = label;
    return;
  }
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

function matching(state) {
  const query = state.search.trim().toLowerCase();
  return inventory.models.filter(m => {
    if (isFamilyFilter(state.family) && state.family !== familyName(m.name)) return false;
    if (state.format && state.format !== m.format) return false;
    if (state.quant && state.quant !== (m.quant || "Unknown")) return false;
    const load = stale || m.loaded == null ? "unknown" : m.loaded ? "loaded" : "unloaded";
    if (state.load && state.load !== load) return false;
    // Compare the displayed GiB values so an exact size typed from a row matches.
    const size = Number(gib(m.size));
    if (state.min && size < Number(state.min)) return false;
    if (state.max && size > Number(state.max)) return false;
    return !query || m.name.toLowerCase().includes(query) ||
      m.files.some(f => f.path.toLowerCase().includes(query));
  });
}

function showFilters(state, matches, groups) {
  const active = advanced.filter(key => state[key]);
  get("filter-count").hidden = !active.length;
  get("filter-count").textContent = active.length;
  get("results").hidden = !state.search && !active.length && !isFamilyFilter(state.family);
  const n = new Set(matches.map(m => m.name)).size;
  const families = state.family === "*" ? groups.length + (groups.length === 1 ? " family · " : " families · ") : "";
  const total = new Set(inventory.models.map(m => m.name)).size;
  get("matches").textContent = families + n + " of " + count(total, "model") +
    " · " + matches.length + " of " + count(inventory.models.length, "variant");
  get("chips").replaceChildren(...active.map(key => {
    const field = get(key);
    const label = field.options ? field.selectedOptions[0].textContent :
      (key === "min" ? "≥ " : "≤ ") + field.value + " GiB";
    const chip = node("button", "mc-chip", label + " ×");
    chip.type = "button";
    chip.setAttribute("aria-label", "Remove " + label);
    chip.onclick = () => {
      field.value = "";
      update();
      get("filters").focus({preventScroll: true});
    };
    return chip;
  }));
}

function draw() {
  const focusKey = document.activeElement.dataset.key;
  const state = preferences();
  const invalid = !get("min").validity.valid || !get("max").validity.valid ||
    (state.max !== "" && Number(state.min) > Number(state.max));
  const matches = invalid ? [] : matching(state);
  const grouped = state.family !== "flat";
  const groups = groupBy(matches, m => grouped ? familyName(m.name) : m.name);
  get("cards").replaceChildren(...groups.map(grouped ? familyBlock : card));
  get("empty").hidden = matches.length > 0;
  get("empty").textContent = invalid ? "Use a nonnegative minimum no larger than the maximum." :
    inventory.models.length ? "No variants match these filters." : "No models found";
  showFilters(state, matches, groups);
  showLoaded();
  locationCounts();
  if (focusKey) {
    const buttons = get("cards").querySelectorAll(".mc-vbtn");
    [...buttons].find(b => b.dataset.key === focusKey)?.focus({preventScroll: true});
  }
}

function update() {
  draw();
  try {
    localStorage.setItem(storageKey, JSON.stringify(preferences()));
  } catch {
    // Filtering still works when browser storage is disabled.
  }
}

restore();
for (const key of [...filters, "sort"]) get(key).oninput = update;
get("filters").onclick = () => {
  const panel = get("advanced");
  panel.hidden = !panel.hidden;
  get("filters").setAttribute("aria-expanded", String(!panel.hidden));
};
get("clear").onclick = () => {
  for (const key of ["search", ...advanced]) get(key).value = "";
  if (isFamilyFilter(get("family").value)) get("family").value = "*";
  update();
  get("search").focus({preventScroll: true});
};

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
      ? "Refresh failed. Showing the last inventory with load status and locations unknown. Retrying automatically."
      : "Inventory unavailable. Retrying automatically.");
  }
}

refresh();
setInterval(refresh, 10000);
