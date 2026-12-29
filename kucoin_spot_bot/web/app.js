const S = {
  markets: [],
  selected: new Set(),
  auto: null,
  busy: false,
  amountTouched: false,
};

const $ = (sel) => document.querySelector(sel);

function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2), value);
    } else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
  if (!res.ok) {
    const detail = data && (data.detail ?? data.message);
    throw new Error(Array.isArray(detail) ? detail.map((d) => d.msg || d).join("; ") : detail || `HTTP ${res.status}`);
  }
  return data;
}

const parseAmount = (value) => Number(String(value ?? "").replace(",", "."));

const fmt = {
  usd: (v) => `US$ ${Number(v || 0).toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`,
  price: (v) => {
    const n = Number(v || 0);
    if (!n) return "—";
    if (n >= 1000) return n.toLocaleString("pt-BR", { maximumFractionDigits: 2 });
    if (n >= 1) return n.toLocaleString("pt-BR", { maximumFractionDigits: 4 });
    return n.toLocaleString("pt-BR", { maximumFractionDigits: 8 });
  },
  pct: (v) => `${Number(v || 0) >= 0 ? "+" : ""}${Number(v || 0).toFixed(2)}%`,
  qty: (v) => Number(v || 0).toLocaleString("pt-BR", { maximumFractionDigits: 8 }),
  when: (iso) => {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? iso : d.toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  },
};

let toastTimer = null;
function toast(message, kind = "info") {
  const node = $("#toast");
  node.textContent = message;
  node.className = `toast show ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.className = "toast"; }, 5000);
}

function iconFor(market) {
  if (market.image) {
    const img = h("img", { src: market.image, alt: "", loading: "lazy" });
    img.addEventListener("error", () => img.replaceWith(h("span", { class: "ph", text: String(market.symbol || "?").slice(0, 2) })));
    return img;
  }
  return h("span", { class: "ph", text: String(market.symbol || "?").slice(0, 2) });
}

function renderMarkets() {
  const list = $("#assetList");
  list.replaceChildren();
  if (!S.markets.length) {
    list.append(h("p", { class: "muted small", text: "Nenhum ativo disponível." }));
    return;
  }
  for (const m of S.markets) {
    const change = Number(m.change_24h) || 0;
    const chip = h("div", { class: `asset${S.selected.has(m.pair) ? " selected" : ""}`, dataset: { sym: m.pair } },
      iconFor(m),
      h("div", { class: "info" },
        h("b", { text: m.symbol }),
        h("small", { text: m.name || "" }),
      ),
      h("div", { class: "nums" },
        h("b", { text: fmt.price(m.price) }),
        h("span", { class: change >= 0 ? "up" : "down", text: fmt.pct(change) }),
        h("small", { class: "muted", text: m.min_usd ? `mín. ${fmt.usd(m.min_usd)}` : "" }),
      ),
      h("span", { class: "chk", text: "✓" }),
    );
    chip.addEventListener("click", () => toggle(m.pair));
    list.append(chip);
  }
}

function suggestedAmount() {
  const mins = S.markets
    .filter((m) => S.selected.has(m.pair))
    .map((m) => Number(m.min_usd) || 0);
  if (!mins.length) return 0;
  // piso: o menor mínimo entre os selecionados. Cada ativo compra o maior
  // valor entre este piso e o próprio mínimo, então o total fica no mínimo.
  return Math.floor(Math.min(...mins) * 100) / 100;
}

function maybeFillAmount() {
  const input = $("#amount");
  // só recalcula se o usuário não editou o valor nesta sessão
  if (!input || S.amountTouched || !S.selected.size) return;
  const value = suggestedAmount();
  if (value > 0) input.value = value.toFixed(2);
}

function toggle(pair) {
  if (S.selected.has(pair)) S.selected.delete(pair);
  else S.selected.add(pair);
  savePrefs();
  renderMarkets();
  maybeFillAmount();
  savePrefs();
  updateSummary();
}

function selectPairs(pairs) {
  S.selected = new Set(pairs);
  savePrefs();
  renderMarkets();
  maybeFillAmount();
  savePrefs();
  updateSummary();
}

function updateSummary() {
  const amount = parseAmount($("#amount").value) || 0;
  const count = S.selected.size;
  const selected = S.markets.filter((m) => S.selected.has(m.pair));
  const total = amount > 0
    ? selected.reduce((sum, m) => sum + Math.max(amount, Number(m.min_usd) || 0), 0)
    : 0;
  $("#selectedCount").textContent = `${count} selecionado${count === 1 ? "" : "s"}`;
  $("#sumCount").textContent = String(count);
  $("#sumTotal").textContent = fmt.usd(total);
  $("#btnBuy").disabled = S.busy || count === 0 || amount <= 0;
}

async function buy() {
  if (S.busy) return;
  const symbols = Array.from(S.selected);
  const amount = parseAmount($("#amount").value);
  if (!symbols.length) return toast("Selecione pelo menos um ativo.", "warn");
  if (!(amount > 0)) return toast("Informe um valor por ativo maior que zero.", "warn");
  const button = $("#btnBuy");
  S.busy = true;
  button.disabled = true;
  button.textContent = "Comprando…";
  try {
    const res = await api("/api/buy", {
      method: "POST",
      body: JSON.stringify({ symbols, amount_usd: amount }),
    });
    const ok = (res.orders || []).length;
    const fail = (res.errors || []).length;
    toast(`${ok} ordem(ns) enviada(s)${fail ? ` · ${fail} falha(s)` : ""}`, fail ? "warn" : "success");
    if (fail) toast(`${res.errors[0].symbol}: ${res.errors[0].error}`, "error");
    await Promise.all([loadBalances(), loadHistory()]);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    S.busy = false;
    button.textContent = "Comprar agora";
    updateSummary();
  }
}

async function loadMarkets(force = false) {
  try {
    const res = await api(`/api/markets${force ? "?force=true" : ""}`);
    S.markets = res.markets || [];
    // remove da seleção ativos que saíram do top 20
    const available = new Set(S.markets.map((m) => m.pair));
    S.selected = new Set([...S.selected].filter((pair) => available.has(pair)));
    savePrefs();
    renderMarkets();
    maybeFillAmount();
    savePrefs();
    updateSummary();
  } catch (err) {
    toast(`Mercados: ${err.message}`, "error");
  }
}

async function loadBalances() {
  try {
    const res = await api("/api/balances");
    const badge = $("#connBadge");
    if (res.connected) {
      badge.textContent = "conectado";
      badge.className = "badge ok";
    } else {
      badge.textContent = "sem chaves";
      badge.className = "badge warn";
    }
    $("#equityValue").textContent = res.connected ? fmt.usd(res.equity) : "—";
    $("#usdtValue").textContent = `USDT ${res.connected ? fmt.price(res.usdt) : "—"}`;
    const box = $("#positionsList");
    box.replaceChildren();
    if (!res.positions?.length) {
      box.append(h("p", { class: "muted small", text: "Sem posições." }));
      return;
    }
    for (const p of res.positions) {
      box.append(h("div", { class: "position" },
        h("span", { text: p.symbol }),
        h("span", { text: `${fmt.qty(p.size)} · ${fmt.usd((p.size || 0) * (p.mark_price || 0))}` }),
      ));
    }
  } catch (err) {
    $("#connBadge").textContent = "erro";
    $("#connBadge").className = "badge warn";
    toast(`Carteira: ${err.message}`, "error");
  }
}

function renderAuto() {
  const a = S.auto;
  if (!a) return;
  $("#autoEnabled").checked = Boolean(a.enabled);
  $("#autoDay").value = a.day || 1;
  $("#autoAmount").value = a.amount_usd || 10;
  const summary = $("#autoSummary");
  if (!a.enabled) {
    summary.textContent = "Desativada.";
    return;
  }
  const names = (a.symbols || []).join(", ") || "nenhum ativo";
  summary.textContent = `Ativa: todo dia ${a.day}, ${fmt.usd(a.amount_usd)} por ativo em ${names}. Última execução: ${a.last_run || "nunca"}.`;
}

async function loadAuto() {
  try {
    S.auto = await api("/api/auto");
    renderAuto();
  } catch (err) {
    toast(`Compra automática: ${err.message}`, "error");
  }
}

async function saveAuto() {
  const enabled = $("#autoEnabled").checked;
  const day = Number($("#autoDay").value) || 1;
  const amount = parseAmount($("#autoAmount").value);
  const symbols = Array.from(S.selected);
  if (enabled && !symbols.length) return toast("Selecione os ativos da compra mensal.", "warn");
  if (enabled && !(amount > 0)) return toast("Informe o valor mensal por ativo.", "warn");
  try {
    S.auto = await api("/api/auto", {
      method: "PUT",
      body: JSON.stringify({ enabled, day, amount_usd: amount, symbols }),
    });
    renderAuto();
    toast("Compra mensal salva.", "success");
  } catch (err) {
    toast(err.message, "error");
  }
}

async function loadHistory() {
  try {
    const res = await api("/api/history?limit=50");
    const body = $("#historyBody");
    body.replaceChildren();
    if (!res.history?.length) {
      body.append(h("tr", {}, h("td", { colspan: "5", class: "muted", text: "Nenhuma compra ainda." })));
      return;
    }
    for (const row of res.history) {
      const ok = (row.orders || []).length;
      const fail = (row.errors || []).length;
      body.append(h("tr", {},
        h("td", { text: fmt.when(row.ts) }),
        h("td", { text: row.origin === "auto" ? "Automática" : "Manual" }),
        h("td", { text: (row.symbols || []).join(", ") }),
        h("td", { text: fmt.usd(row.amount_usd) }),
        h("td", { class: fail ? "err-text" : "ok-text", text: `${ok} ok${fail ? ` · ${fail} falha(s)` : ""}` }),
      ));
    }
  } catch (err) {
    toast(`Histórico: ${err.message}`, "error");
  }
}

function bind() {
  $("#btnTop5").addEventListener("click", () => selectPairs(S.markets.slice(0, 5).map((m) => m.pair)));
  $("#btnAll").addEventListener("click", () => selectPairs(S.markets.map((m) => m.pair)));
  $("#btnNone").addEventListener("click", () => selectPairs([]));
  $("#amount").addEventListener("input", () => {
    S.amountTouched = true;
    savePrefs();
    updateSummary();
  });
  $("#btnBuy").addEventListener("click", buy);
  $("#btnSaveAuto").addEventListener("click", saveAuto);
  $("#btnRefreshHistory").addEventListener("click", loadHistory);
}

function loadPrefs() {
  try {
    const saved = JSON.parse(localStorage.getItem("spot.selected") || "[]");
    if (Array.isArray(saved)) S.selected = new Set(saved);
    const amount = localStorage.getItem("spot.amount");
    if (amount) $("#amount").value = amount;
  } catch { /* ignore */ }
}

function savePrefs() {
  try {
    localStorage.setItem("spot.selected", JSON.stringify([...S.selected]));
    localStorage.setItem("spot.amount", $("#amount").value);
  } catch { /* ignore */ }
}

async function boot() {
  loadPrefs();
  bind();
  updateSummary();
  await Promise.all([loadMarkets(), loadBalances(), loadAuto(), loadHistory()]);
  setInterval(loadBalances, 30000);
  // a lista top 20 é recalculada pelo backend (cache de 5 min)
  setInterval(() => loadMarkets(), 300000);
}

boot();
