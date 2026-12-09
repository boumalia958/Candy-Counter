// Candy Counter — UI statique, sans framework ni build.
// Tout texte venant du modèle ou de l'API est inséré via textContent (jamais innerHTML).
"use strict";

const $ = (sel) => document.querySelector(sel);
const log = $("#log");
let sessionId = localStorage.getItem("candy_session") || newSession();
let busy = false;
let pendingProposalId = null;

function newSession() {
  const id = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2))
    .replace(/[^A-Za-z0-9_-]/g, "").slice(0, 40);
  localStorage.setItem("candy_session", id);
  return id;
}

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null) node.append(c);
  return node;
}

const eur = (cents) => (cents / 100).toFixed(2).replace(".", ",") + " €";


// ------------------------------------------------------------------ langue de l'interface (FR / EN)

const I18N = {
  fr: {
    mode_aria: "Mode de l'assistant", mode_legend: "Mode",
    mode_workflow_title: "Le code enchaîne les étapes ; le modèle extrait et rédige",
    mode_agentic_title: "Le modèle choisit lui-même les outils à appeler",
    reset: "Nouvelle conversation", chat_aria: "Conversation",
    placeholder: "Ex. : un truc fruité sans arachides, retrait vendredi", send: "Envoyer",
    cart: "Panier", total: "Total", pickup: "Retrait en boutique", pickup_date: "Date de retrait",
    prepare: "Préparer", hint: "Jusqu'à 14 jours. Les produits sont retirables le jour de leur lot ou le lendemain.",
    recap: "Récapitulatif", recap_on: "Retrait le", recap_total: "total", confirm: "Confirmer la réservation",
    trace: "Trace du dernier tour", th_event: "Événement", th_detail: "Détail", th_latency: "Latence",
    welcome: "Bienvenue chez Candy Counter ! Dites-moi ce qui vous ferait plaisir.",
    mode_changed: (m) => `Mode « ${m} » : même boutique, mêmes règles, même historique.`,
    thinking: "L'assistant réfléchit…", refused_badge: "Refusé par le garde-fou d'entrée",
    shop_down: "Oups, la boutique ne répond pas. Réessayez dans un instant.",
    action_failed: "Action impossible pour le moment.", pick_date_first: "Choisissez d'abord une date de retrait.",
    order_confirmed: (id) => `Réservation confirmée — commande ${id}`,
    empty_cart: "Votre panier est vide.", remove: "Retirer", remove_title: "Retirer du panier", add: "Ajouter",
    allergens: "Allergènes", contains: "Contient", no_allergen: "Aucun allergène déclaré",
    traces: "Traces", unknown_allergens: "information non disponible", out_of_stock: "Rupture de stock",
    stock: "Stock", aisle: "Allée", pickup_ok: "Retrait possible", pickup_ko: "Retrait indisponible",
    trace_summary: (mode, llm, tools, guards) => `— mode ${mode} · ${llm} appel(s) LLM · ${tools} outil(s) · ${guards} garde-fou(s) déclenché(s)`,
    labels: {
      input_guard: "Garde-fou entrée", llm_call: "Appel LLM", tool_call: "Outil", action_guard: "Garde-fou action (refus)",
      output_guard: "Garde-fou sortie", final_response: "Réponse finale", ui_action: "Action bouton",
      error: "Erreur", limit_reached: "Limite d'itérations",
    },
  },
  en: {
    mode_aria: "Assistant mode", mode_legend: "Mode",
    mode_workflow_title: "The code chains the steps; the model extracts and writes",
    mode_agentic_title: "The model chooses which tools to call",
    reset: "New conversation", chat_aria: "Conversation",
    placeholder: "e.g. something fruity without peanuts, pickup Friday", send: "Send",
    cart: "Cart", total: "Total", pickup: "Store pickup", pickup_date: "Pickup date",
    prepare: "Prepare", hint: "Up to 14 days. Products can be picked up on their batch day or the day after.",
    recap: "Summary", recap_on: "Pickup on", recap_total: "total", confirm: "Confirm booking",
    trace: "Last turn trace", th_event: "Event", th_detail: "Detail", th_latency: "Latency",
    welcome: "Welcome to Candy Counter! Tell me what you fancy.",
    mode_changed: (m) => `Mode "${m}": same shop, same rules, same history.`,
    thinking: "The assistant is thinking…", refused_badge: "Refused by the input guardrail",
    shop_down: "Oops, the shop isn't answering. Please try again in a moment.",
    action_failed: "Action not possible right now.", pick_date_first: "Please choose a pickup date first.",
    order_confirmed: (id) => `Booking confirmed — order ${id}`,
    empty_cart: "Your cart is empty.", remove: "Remove", remove_title: "Remove from cart", add: "Add",
    allergens: "Allergens", contains: "Contains", no_allergen: "No allergen declared",
    traces: "Traces", unknown_allergens: "information not available", out_of_stock: "Out of stock",
    stock: "Stock", aisle: "Aisle", pickup_ok: "Pickup available", pickup_ko: "Pickup unavailable",
    trace_summary: (mode, llm, tools, guards) => `— ${mode} mode · ${llm} LLM call(s) · ${tools} tool(s) · ${guards} guardrail(s) triggered`,
    labels: {
      input_guard: "Input guardrail", llm_call: "LLM call", tool_call: "Tool", action_guard: "Action guardrail (refusal)",
      output_guard: "Output guardrail", final_response: "Final response", ui_action: "Button action",
      error: "Error", limit_reached: "Iteration limit",
    },
  },
};

const langInputs = [...document.querySelectorAll('input[name="lang"]')];
let lang = localStorage.getItem("candy_lang") || ((navigator.language || "fr").toLowerCase().startsWith("en") ? "en" : "fr");
const T = () => I18N[lang];
let lastCart = null;
let lastPending = null;
let lastTrace = [];

function applyStaticTexts() {
  document.documentElement.lang = lang;
  langInputs.forEach((i) => (i.checked = i.value === lang));
  document.querySelectorAll("[data-i18n]").forEach((n) => (n.textContent = T()[n.dataset.i18n]));
  document.querySelectorAll("[data-i18n-title]").forEach((n) => n.setAttribute("title", T()[n.dataset.i18nTitle]));
  document.querySelectorAll("[data-i18n-aria]").forEach((n) => n.setAttribute("aria-label", T()[n.dataset.i18nAria]));
  document.querySelectorAll("[data-i18n-placeholder]").forEach((n) => n.setAttribute("placeholder", T()[n.dataset.i18nPlaceholder]));
}

// ------------------------------------------------------------------ mode

const modeInputs = [...document.querySelectorAll('input[name="mode"]')];
const savedMode = localStorage.getItem("candy_mode");
if (savedMode) modeInputs.forEach((i) => (i.checked = i.value === savedMode));
const currentMode = () => modeInputs.find((i) => i.checked).value;
modeInputs.forEach((i) => i.addEventListener("change", () => {
  localStorage.setItem("candy_mode", currentMode());
  addSystem(T().mode_changed(currentMode()));
}));

langInputs.forEach((i) => i.addEventListener("change", () => {
  lang = i.value;
  localStorage.setItem("candy_lang", lang);
  applyStaticTexts();
  renderCart(lastCart);
  renderPending(lastPending);
  renderTrace(lastTrace);
  document.querySelectorAll(".welcome").forEach((n) => (n.textContent = T().welcome));
}));

// ------------------------------------------------------------------ API

async function api(path, body) {
  const res = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify({ lang, ...body }) : undefined,
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

// ------------------------------------------------------------------ conversation

function scrollDown() { log.scrollTop = log.scrollHeight; }

function addBubble(kind, text, badge) {
  const b = el("div", { class: `bubble ${kind}` });
  if (badge) b.append(el("div", { class: "badge", text: badge }), el("div", { text }));
  else b.textContent = text;
  log.append(b);
  scrollDown();
  return b;
}
const addSystem = (t) => addBubble("system", t);

function allergenText(p) {
  const t = T();
  if (typeof p.allergens === "string") return { text: `${t.allergens} : ${t.unknown_allergens}`, unknown: true };
  const parts = [];
  parts.push(p.allergens.length ? `${t.contains} : ${p.allergens.join(", ")}` : t.no_allergen);
  if (p.traces && p.traces.length) parts.push(`${t.traces} : ${p.traces.join(", ")}`);
  return { text: parts.join(" · "), unknown: false };
}

function productCard(p) {
  const out = p.stock <= 0;
  const blocked = out || !p.pickup_available;
  const a = allergenText(p);
  const t = T();
  return el("article", { class: "product" },
    el("div", { class: "name", text: p.name }),
    p.brand ? el("div", { class: "brand", text: p.brand }) : null,
    el("div", { class: "price", text: p.price }),
    el("div", { class: "meta" },
      el("span", { class: out ? "stock-out" : "", text: out ? t.out_of_stock : `${t.stock} : ${p.stock}` }),
      el("span", { text: `${t.aisle} ${p.aisle ?? "?"}` }),
      el("span", { text: p.pickup_available ? t.pickup_ok : t.pickup_ko })),
    el("div", { class: "allergens" + (a.unknown ? " unknown" : ""), text: a.text }),
    el("button", { class: "add small", type: "button", disabled: blocked,
      onclick: () => doAction("/cart/add", { product_id: p.product_id, quantity: 1 }) }, t.add),
  );
}

function addCards(cards) {
  if (!cards || !cards.length) return;
  log.append(el("div", { class: "cards" }, cards.map(productCard)));
  scrollDown();
}

async function send(message) {
  if (busy) return;
  setBusy(true);
  addBubble("user", message);
  const waiting = addBubble("bot thinking", T().thinking);
  try {
    const r = await api("/chat", { session_id: sessionId, mode: currentMode(), message });
    waiting.remove();
    addBubble(r.refused ? "bot refused" : "bot", r.reply, r.refused ? T().refused_badge : null);
    addCards(r.cards);
    renderCart(r.cart);
    renderPending(r.pending);
    renderTrace(r.trace);
  } catch (e) {
    waiting.remove();
    addBubble("bot refused", T().shop_down);
  } finally {
    setBusy(false);
  }
}

$("#composer").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const input = $("#message");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  send(text);
});

function setBusy(v) {
  busy = v;
  $("#send").disabled = v;
  $("#confirm").disabled = v;
}

// ------------------------------------------------------------------ boutons (mêmes outils, même garde-fou)

async function doAction(path, body) {
  if (busy) return;
  setBusy(true);
  try {
    const r = await api(path, { session_id: sessionId, ...body });
    addBubble(r.ok ? "bot" : "bot refused", r.message);
    renderCart(r.cart);
    renderPending(r.pending);
    renderTrace(r.trace);
    if (r.order_id && !r.already_confirmed) showOrder(r.order_id);
  } catch (e) {
    addBubble("bot refused", T().action_failed);
  } finally {
    setBusy(false);
  }
}

$("#propose").addEventListener("click", () => {
  const date = $("#pickup-date").value;
  if (!date) { addSystem(T().pick_date_first); return; }
  doAction("/pickup/propose", { date });
});

$("#confirm").addEventListener("click", () => {
  if (pendingProposalId) doAction("/confirm", { proposal_id: pendingProposalId });
});

function showOrder(orderId) {
  const o = $("#order");
  o.textContent = T().order_confirmed(orderId);
  o.hidden = false;
}

// ------------------------------------------------------------------ panier & récapitulatif

function renderCart(cart) {
  lastCart = cart;
  const ul = $("#cart-lines");
  ul.replaceChildren();
  if (!cart || cart.empty) {
    ul.append(el("li", { class: "empty", text: T().empty_cart }));
  } else {
    for (const l of cart.lines) {
      ul.append(el("li", {},
        el("span", {}, el("span", { class: "qty", text: `${l.quantity} × ` }), l.name),
        el("span", {}, l.line_total, " ",
          el("button", { class: "link", type: "button", title: T().remove_title,
            onclick: () => doAction("/cart/remove", { product_id: l.product_id }) }, T().remove))));
    }
  }
  $("#cart-total").textContent = cart ? cart.total : "0,00 €";
}

function renderPending(p) {
  lastPending = p;
  const box = $("#recap");
  pendingProposalId = p ? p.id : null;
  box.hidden = !p;
  if (!p) return;
  $("#order").hidden = true;
  const ul = $("#recap-lines");
  ul.replaceChildren(...p.items.map((i) => el("li", { text: `${i.quantity} × ${i.name} — ${i.line_total}` })));
  $("#recap-date").textContent = p.date;
  $("#recap-total").textContent = p.total;
}

// ------------------------------------------------------------------ trace du dernier tour

function detail(e) {
  const parts = [];
  if (e.args) parts.push(JSON.stringify(e.args));
  if (e.result) parts.push("→ " + JSON.stringify(e.result));
  return parts.join(" ");
}

function renderTrace(events) {
  lastTrace = events || [];
  const rows = $("#trace-rows");
  rows.replaceChildren();
  if (!events || !events.length) { $("#trace-summary").textContent = ""; return; }
  events.forEach((e, i) => {
    const tokens = e.tokens ? `${e.tokens.input} → ${e.tokens.output}` + (e.tokens.cache_read ? ` (cache ${e.tokens.cache_read})` : "") : "";
    rows.append(el("tr", {},
      el("td", { text: String(i + 1) }),
      el("td", {}, el("span", { class: `tag ${e.type}`, text: T().labels[e.type] || e.type })),
      el("td", { class: "detail", text: detail(e) }),
      el("td", { text: e.latency_ms != null ? `${e.latency_ms} ms` : "" }),
      el("td", { text: tokens })));
  });
  const llm = events.filter((e) => e.type === "llm_call").length;
  const tools = events.filter((e) => e.type === "tool_call").length;
  const guards = events.filter((e) => e.type.endsWith("_guard") && e.result && (e.result.ok === false || e.type === "action_guard")).length;
  $("#trace-summary").textContent = T().trace_summary(events[0].mode, llm, tools, guards);
}

// ------------------------------------------------------------------ démarrage

function resetConversation() {
  sessionId = newSession();
  log.replaceChildren();
  renderCart(null);
  renderPending(null);
  renderTrace([]);
  $("#order").hidden = true;
  addSystem(T().welcome).classList.add("welcome");
}
$("#reset").addEventListener("click", resetConversation);

(function init() {
  const today = new Date();
  const iso = (d) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  const max = new Date(today.getTime() + 14 * 86400000);
  $("#pickup-date").min = iso(today);
  $("#pickup-date").max = iso(max);
  renderCart(null);
  api(`/state?session_id=${encodeURIComponent(sessionId)}`).then((s) => {
    renderCart(s.cart);
    renderPending(s.pending);
  }).catch(() => {});
  applyStaticTexts();
  addSystem(T().welcome).classList.add("welcome");
})();
