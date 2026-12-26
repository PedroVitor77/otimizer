// Session auth bootstrap: strip ?token= from URL bar and attach X-PulsePC-Token to /api/* fetches
(function initSessionAuth() {
  try {
    if (window.location.search && window.location.search.includes("token=")) {
      window.history.replaceState(null, "", window.location.pathname || "/");
    }
  } catch (e) {}
  const meta = document.querySelector('meta[name="pulsepc-token"]');
  const sessionToken = meta ? (meta.getAttribute("content") || "") : "";
  if (!sessionToken || typeof window.fetch !== "function") return;
  const origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const url = typeof input === "string" ? input : (input && input.url ? input.url : "");
    if (url.startsWith("/api/") || url.startsWith(window.location.origin + "/api/")) {
      const nextInit = Object.assign({}, init || {});
      const headers = new Headers(nextInit.headers || (input && input.headers) || {});
      if (!headers.has("X-PulsePC-Token")) {
        headers.set("X-PulsePC-Token", sessionToken);
      }
      nextInit.headers = headers;
      nextInit.credentials = "same-origin";
      return origFetch(input, nextInit);
    }
    return origFetch(input, init);
  };
})();

// State
const HISTORY_LEN = 90;
const cpuHistory = [];
const ramHistory = [];
let currentProcesses = [];
let currentPrograms = [];
let hardwareSpecsData = null;
let lastLargeFiles = [];
let lastDupGroups = [];
let lastJunkScan = null;
let isAdmin = null; // null until the first metrics poll answers

// ================= NAVIGATION =================
const ICONS = {
  inicio: '<path d="M3 11l9-8 9 8M5 10v10h14V10"/>',
  jogos: '<path d="M6 11h4M8 9v4M15 12h.01M18 10h.01"/><path d="M17.3 5H6.7a4 4 0 00-4 3.4L2 14.6a2.5 2.5 0 004.4 1.9L8 14h8l1.6 2.5a2.5 2.5 0 004.4-1.9l-.7-6.2a4 4 0 00-4-3.4z"/>',
  testes: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3"/>',
  armazenamento: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
  desempenho: '<path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z"/>',
  programas: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M17.5 14v7M14 17.5h7"/>',
  sistema: '<path d="M14.7 6.3a1 1 0 000 1.4l1.6 1.6a1 1 0 001.4 0l3.8-3.8a6 6 0 01-8 8l-6.9 6.9a2.1 2.1 0 01-3-3l7-7a6 6 0 017.9-7.9z"/>',
  config: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1L7 17M17 7l2.1-2.1"/>'
};
const svgIcon = (paths) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;

const testPage = (id, name, el) => ({
  id, name, el, inner: true,
  enter() { onPeripheralsSubTabChange(el); onPeripheralsTabEnter(); },
  leave() { onPeripheralsTabLeave(); }
});

// Every screen of the app: `el` is the element shown, enter/leave run when it opens and closes.
// `inner` screens open from the area's own list and get a back button instead of tabs.
const AREAS = [
  { id: "inicio", name: "Início", pages: [
    { id: "inicio", el: "pg-inicio", enter() { requestAnimationFrame(pollMetrics); } }
  ] },
  { id: "jogos", name: "Jogos", pages: [
    { id: "ao-vivo", name: "Ao vivo", el: "sub-gamer-monitor", enter() { pollGamerTelemetry(); loadGamerTweaks(); pollGameBoosterStatus(); } },
    { id: "estimativa", name: "Estimativa de FPS", el: "sub-fps-estimator", enter() { loadGames(); } }
  ] },
  { id: "testes", name: "Testes e treino", pages: [
    { id: "testes", el: "pg-testes" },
    testPage("mouse", "Mouse", "sub-periph-mouse"),
    testPage("teclado", "Teclado", "sub-periph-keyboard"),
    testPage("controle", "Controle", "sub-periph-gamepad"),
    testPage("monitor", "Monitor e áudio", "sub-periph-display-audio"),
    { id: "mira", name: "Treino de mira", el: "sub-aim-trainer", inner: true, enter() { onAimTrainerEnter(); }, leave() { onAimTrainerLeave(); } },
    { id: "sensibilidade", name: "Conversor de sensibilidade", el: "pg-sensibilidade", inner: true, enter() { onSensitivityEnter(); } }
  ] },
  { id: "armazenamento", name: "Armazenamento", pages: [
    { id: "limpeza", name: "Limpeza", el: "pg-limpeza", enter() { if (!lastJunkScan) scanJunkFiles(); } },
    { id: "grandes", name: "Arquivos grandes", el: "pg-grandes" },
    { id: "duplicados", name: "Duplicados", el: "pg-duplicados" },
    { id: "projetos", name: "Projetos de programação", el: "pg-projetos" }
  ] },
  { id: "desempenho", name: "Desempenho", pages: [
    { id: "processos", name: "Processos", el: "pg-processos", enter() { loadProcesses(); } },
    { id: "inicializacao", name: "Inicialização", el: "pg-inicializacao", enter() { loadStartupItems(); } },
    { id: "ajustes", name: "Ajustes do Windows", el: "pg-ajustes", enter() { loadWindowsTweaks(); } },
    { id: "memoria", name: "Memória e energia", el: "pg-memoria", enter() { loadPowerPlans(); } },
    { id: "rede", name: "Rede", el: "pg-rede", enter() { testPingOnly(); } },
    { id: "benchmark", name: "Benchmark", el: "pg-benchmark", enter() { loadBenchmarkData(); } }
  ] },
  { id: "programas", name: "Programas", pages: [
    { id: "instalados", name: "Instalados", el: "pg-instalados", enter() { loadInstalledPrograms(); } },
    { id: "atualizacoes", name: "Atualizações", el: "pg-atualizacoes", enter() { loadSoftwareUpdates(); } },
    { id: "sobras", name: "Sobras", el: "pg-sobras", enter() { loadInstalledPrograms(); } }
  ] },
  { id: "sistema", name: "Sistema", pages: [
    { id: "reparo", name: "Reparo", el: "pg-reparo" },
    { id: "ficha", name: "Ficha técnica", el: "pg-ficha", enter() { loadHardwareSpecs(); } },
    { id: "historico", name: "Histórico", el: "pg-historico", enter() { loadHistoryStats(); } },
    { id: "bateria", name: "Bateria", el: "pg-bateria", hidden: true, enter() { loadBatteryHealth(); } } // shown on laptops
  ] },
  { id: "config", name: "Configurações", pages: [
    { id: "config", el: "pg-config", enter() { loadTraySetting(); } }
  ] }
];
const PAGES = {};
AREAS.forEach(area => area.pages.forEach(page => { page.area = area; PAGES[page.id] = page; }));

let currentPage = null;
const isPageOpen = (id) => Boolean(currentPage) && currentPage.id === id;

function renderNav() {
  const logo = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12h4l3-7 4 14 3-7h4"/></svg>';
  document.getElementById("nav").innerHTML = `<div class="brand">${logo}<span>PulsePC</span></div>` + AREAS.map(a =>
    `${a.id === "config" ? '<span class="gap"></span>' : ""}<button data-area="${a.id}" title="${a.name}">${svgIcon(ICONS[a.id])}<span>${a.name}</span>${a.id === "programas" ? '<span class="count" id="nav-updates-count" hidden></span>' : ""}</button>`
  ).join("");
}

function renderTabs() {
  const tabs = document.getElementById("tabs");
  const pages = currentPage.area.pages.filter(p => !p.hidden && !p.inner);
  tabs.hidden = currentPage.inner || pages.length < 2;
  tabs.innerHTML = pages.map(p => `<button data-page="${p.id}">${p.name}</button>`).join("");
}

function goTo(pageId) {
  const page = PAGES[pageId];
  if (!page || page === currentPage) return;
  const areaChanged = !currentPage || currentPage.area !== page.area || Boolean(currentPage.inner) !== Boolean(page.inner);
  if (currentPage && currentPage.leave) currentPage.leave();
  currentPage = page;

  document.querySelectorAll(".page").forEach(el => el.classList.toggle("active", el.id === page.el));
  document.querySelectorAll("#nav [data-area]").forEach(b => {
    if (b.dataset.area === page.area.id) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  if (areaChanged) renderTabs();
  document.querySelectorAll("#tabs button").forEach(b => {
    if (b.dataset.page === page.id) {
      b.setAttribute("aria-current", "page");
      b.scrollIntoView({ block: "nearest", inline: "nearest" });
    } else b.removeAttribute("aria-current");
  });
  document.getElementById("page-title").textContent = page.inner ? page.name : page.area.name;
  document.getElementById("page-back").hidden = !page.inner;
  document.getElementById("page-back-label").textContent = page.area.name;
  document.getElementById("view").scrollTop = 0;
  if (page.enter) page.enter();
}

function setPageHidden(pageId, hidden) {
  const page = PAGES[pageId];
  if (Boolean(page.hidden) === hidden) return;
  page.hidden = hidden;
  if (currentPage && currentPage.area === page.area) {
    const open = currentPage;
    renderTabs();
    const btn = document.querySelector(`#tabs [data-page="${open.id}"]`);
    if (btn) btn.setAttribute("aria-current", "page");
  }
}

function setUpdatesCount(n) {
  const el = document.getElementById("nav-updates-count");
  el.textContent = n;
  el.hidden = !n;
  el.setAttribute("aria-label", `${n} atualizações`);
  pendingProgramUpdates = n;
}
let pendingProgramUpdates = 0;

document.getElementById("nav").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-area]");
  if (btn) goTo(AREAS.find(a => a.id === btn.dataset.area).pages[0].id);
});
document.getElementById("tabs").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-page]");
  if (btn) goTo(btn.dataset.page);
});
document.getElementById("page-back").addEventListener("click", () => goTo(currentPage.area.pages[0].id));
renderNav();

// ================= LIST ROWS =================
// Builds one line of a .list. title, desc and right are HTML: callers escape what comes from the PC.
function rowHtml({ title, desc = "", right = "", dot = "", left = "", tag = "div", cls = "" }) {
  return `<${tag} class="row ${cls}">${left}${dot ? `<i class="${dot}"></i>` : ""}<span class="t"><b>${title}</b>${desc ? `<span class="d">${desc}</span>` : ""}</span>${right}</${tag}>`;
}
const emptyHtml = (title, text = "") => `<div class="empty">${title ? `<b>${title}</b>` : ""}${text}</div>`;
const loadingHtml = (text) => `<div class="empty"><span class="spinner"></span> ${text}</div>`;
const usageTone = (pct, warn, bad) => (pct >= bad ? "bad" : pct >= warn ? "warn" : "");
const fmtNum = (n, digits = 1) => Number(n).toLocaleString("pt-BR", { maximumFractionDigits: digits });

function setBar(id, pct, tone = "") {
  const el = document.getElementById(id);
  if (!el) return;
  el.style.width = `${Math.max(0, Math.min(100, Number(pct) || 0))}%`;
  el.className = tone;
}

// Toast Notification
function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  const toast = document.createElement("div");
  toast.className = `toast ${type}`;
  toast.innerHTML = `<span>${escapeHtml(message)}</span>`;
  container.appendChild(toast);
  setTimeout(() => {
    toast.style.opacity = "0";
    setTimeout(() => toast.remove(), 250);
  }, 4200);
}

function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

// Canvas Gauge & Sparklines
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// Sizes the canvas backing store to its on-screen size and the device pixel ratio.
// Returns null while the pane is hidden (zero size).
function setupCanvas(canvas) {
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  if (!w || !h) return null;
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, w, h };
}

// Live chart: CPU (lime, filled, with markers) and RAM (soft line) over the last ~2 minutes.
function drawStrip() {
  const canvas = document.getElementById("stripCanvas");
  if (!canvas) return;
  const c = setupCanvas(canvas);
  if (!c) return;
  const { ctx, w, h } = c;
  ctx.clearRect(0, 0, w, h);

  const padL = 34, padR = 10, padT = 10, padB = 8;
  const plotW = w - padL - padR;
  const yOf = (v) => padT + (1 - Math.min(100, Math.max(0, v)) / 100) * (h - padT - padB);

  // Grid and axis labels
  ctx.font = "600 12px Manrope, 'Segoe UI', sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  [0, 50, 100].forEach(v => {
    const y = yOf(v);
    ctx.strokeStyle = cssVar("--grid");
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(w - padR, y);
    ctx.stroke();
    ctx.fillStyle = cssVar("--ink-3");
    ctx.fillText(`${v}`, padL - 10, y);
  });

  const plot = (data, color, width, fill, markers) => {
    if (data.length < 2) return;
    // The line grows left to right until the window fills, then scrolls.
    const stepX = plotW / (HISTORY_LEN - 1);
    const pts = data.map((v, i) => ({ x: padL + i * stepX, y: yOf(v) }));
    const trace = () => {
      ctx.moveTo(pts[0].x, pts[0].y);
      for (let i = 1; i < pts.length - 1; i++) {
        const mx = (pts[i].x + pts[i + 1].x) / 2;
        const my = (pts[i].y + pts[i + 1].y) / 2;
        ctx.quadraticCurveTo(pts[i].x, pts[i].y, mx, my);
      }
      ctx.lineTo(pts[pts.length - 1].x, pts[pts.length - 1].y);
    };
    if (fill) {
      ctx.beginPath();
      trace();
      ctx.lineTo(pts[pts.length - 1].x, h - padB);
      ctx.lineTo(pts[0].x, h - padB);
      ctx.closePath();
      const g = ctx.createLinearGradient(0, padT, 0, h - padB);
      g.addColorStop(0, cssVar("--lime-fill"));
      g.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = g;
      ctx.fill();
    }
    ctx.beginPath();
    trace();
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.lineJoin = "round";
    ctx.stroke();

    if (markers) {
      const lp = pts[pts.length - 1];
      ctx.beginPath();
      ctx.arc(lp.x, lp.y, 4, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
    }
  };

  plot(ramHistory, cssVar("--cyan") || cssVar("--ram-line") || "#38BDF8", 2.0, false, false);
  plot(cpuHistory, cssVar("--lime"), 2.4, true, true);
}

let _metricsPollingInFlight = false;


// ================= BACKGROUND SCANS =================
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const fmtInt = (n) => (n || 0).toLocaleString("pt-BR");

// Starts a background scan on the server and mirrors its progress into a .job-progress panel.
// Resolves with the scan result, or null if the user cancelled it.
async function runScanJob(startUrl, body, panelId, describe) {
  const panel = document.getElementById(panelId);
  const cancelBtn = panel.querySelector(".job-cancel");
  cancelBtn.disabled = false;
  cancelBtn.textContent = "Cancelar";

  const res = await fetch(startUrl, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {})
  });
  if (!res.ok) throw new Error(`Falha ao iniciar a varredura (HTTP ${res.status}).`);
  let job = await res.json();

  panel.dataset.jobId = job.job_id;
  panel.hidden = false;
  try {
    while (job.status === "running") {
      renderJobProgress(panel, job, describe);
      await sleep(400);
      const poll = await fetch(`/api/jobs/${job.job_id}`);
      if (!poll.ok) throw new Error("A varredura foi perdida pelo servidor.");
      job = await poll.json();
    }
  } finally {
    panel.hidden = true;
    delete panel.dataset.jobId;
  }
  if (job.status === "cancelled") return null;
  if (job.status === "error") throw new Error(job.error || "Erro desconhecido na varredura.");
  return job.result;
}

function renderJobProgress(panel, job, describe) {
  const p = job.progress || {};
  const determinate = p.total > 0;
  panel.querySelector(".job-label").textContent = p.label || "Preparando";
  panel.querySelector(".job-count").textContent = describe(p);
  panel.querySelector(".job-path").textContent = p.current || "";
  panel.classList.toggle("indeterminate", !determinate);
  panel.querySelector(".job-fill").style.width = determinate ? `${Math.min(100, (p.done / p.total) * 100)}%` : "";
}

async function cancelJob(panelId) {
  const panel = document.getElementById(panelId);
  const jobId = panel.dataset.jobId;
  if (!jobId) return;
  const btn = panel.querySelector(".job-cancel");
  btn.disabled = true;
  btn.textContent = "Cancelando";
  try {
    await fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" });
  } catch (e) {}
}

// ================= ADMIN AWARENESS =================
function applyAdminState() {
  document.querySelectorAll("[data-requires-admin]").forEach(el => {
    el.disabled = isAdmin === false;
    el.title = isAdmin === false ? "Requer modo administrador" : "";
  });
  document.querySelectorAll(".admin-only-note").forEach(el => {
    el.hidden = isAdmin !== false;
  });
  document.getElementById("admin-status-text").textContent = isAdmin
    ? "Reparo e limpeza do sistema estão liberados."
    : "Desligado. É necessário para reparo, FPS ao vivo e limpeza do sistema.";
  document.getElementById("admin-status-tag").hidden = !isAdmin;
  document.getElementById("btn-elevate").style.display = isAdmin ? "none" : "";
}

// ================= CONFIRMATION DIALOG =================
let modalResolve = null;
let modalReturnFocus = null;

// Opens the in-app confirmation dialog. Resolves true when the user confirms.
// items: [{ name, detail }] shown as a list (first 6, then a count of the rest).
function confirmDialog({ title, message = "", items = [], total = "", note = "", confirmLabel = "Confirmar", tone = "primary" }) {
  if (modalResolve) closeModal(false);
  const root = document.getElementById("modal-backdrop");
  document.getElementById("modal-title").textContent = title;
  document.getElementById("modal-message").textContent = message;

  const list = document.getElementById("modal-list");
  const shown = items.slice(0, 6);
  list.innerHTML = shown.map(it => `
    <li><span class="modal-item-name" title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</span><span class="modal-item-detail">${escapeHtml(it.detail || "")}</span></li>
  `).join("") + (items.length > shown.length ? `<li class="modal-more">e mais ${fmtInt(items.length - shown.length)}</li>` : "");
  list.hidden = items.length === 0;

  const totalEl = document.getElementById("modal-total");
  totalEl.textContent = total;
  totalEl.hidden = !total;

  const noteEl = document.getElementById("modal-note");
  noteEl.textContent = note;
  noteEl.hidden = !note;
  noteEl.classList.toggle("danger", tone === "danger");

  const confirmBtn = document.getElementById("modal-confirm");
  confirmBtn.textContent = confirmLabel;
  confirmBtn.className = `btn ${tone === "danger" ? "btn-danger-solid" : "btn-primary"}`;

  modalReturnFocus = document.activeElement;
  root.hidden = false;
  // For destructive actions the safe choice gets focus, so Enter doesn't delete by accident.
  (tone === "danger" ? document.getElementById("modal-cancel") : confirmBtn).focus();
  return new Promise(resolve => { modalResolve = resolve; });
}

function closeModal(result) {
  document.getElementById("modal-backdrop").hidden = true;
  const resolve = modalResolve;
  modalResolve = null;
  if (modalReturnFocus && modalReturnFocus.focus) modalReturnFocus.focus();
  if (resolve) resolve(result);
}

document.getElementById("modal-cancel").addEventListener("click", () => closeModal(false));
document.getElementById("modal-confirm").addEventListener("click", () => closeModal(true));
document.getElementById("modal-backdrop").addEventListener("mousedown", (e) => {
  if (e.target.id === "modal-backdrop") closeModal(false);
});
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    if (isKeyboardTesterCapturing() || modalResolve) return;
    e.preventDefault();
    searchInput.focus();
    searchInput.select();
    return;
  }
  if (!modalResolve) {
    if (e.key === "Escape") {
      closeBoostProcessModal();
      closeLeftoversModal();
    }
    return;
  }
  if (e.key === "Escape") {
    e.preventDefault();
    closeModal(false);
  } else if (e.key === "Tab") {
    // Keep focus inside the dialog
    const a = document.getElementById("modal-cancel");
    const b = document.getElementById("modal-confirm");
    if (e.shiftKey && document.activeElement === a) { e.preventDefault(); b.focus(); }
    else if (!e.shiftKey && document.activeElement === b) { e.preventDefault(); a.focus(); }
    else if (document.activeElement !== a && document.activeElement !== b) { e.preventDefault(); a.focus(); }
  }
});

// ================= SEARCH (Ctrl+K) =================
const SEARCH_ITEMS = [
  ["inicio", "Início", "Saúde do PC e o que resolver", "painel alertas processador memória uso"],
  ["ao-vivo", "FPS ao vivo", "Quadros por segundo do jogo aberto", "frametime tempo de quadro jogos monitor"],
  ["ao-vivo", "Preparar o PC quando um jogo abrir", "Prioridade alta e plano de desempenho", "game booster turbo automático"],
  ["ao-vivo", "Mostrar FPS por cima do jogo", "Barra pequena no topo da tela", "overlay hud contador"],
  ["ao-vivo", "Mouse sem aceleração", "O cursor anda igual em qualquer velocidade", "precisão 1:1 raw input lag"],
  ["ao-vivo", "Ping até São Paulo", "Valve, Amazon e Cloudflare", "latência lag internet servidor"],
  ["estimativa", "Estimativa de FPS", "Quanto cada jogo deve rodar no seu PC", "calculadora upgrade placa de vídeo simular"],
  ["mouse", "Testar mouse", "Taxa de leitura, clique duplo, reação e cliques", "polling hz double click cps"],
  ["teclado", "Testar teclado", "Teclas que falham ou disparam duas vezes", "ghosting nkro chattering digitação wpm"],
  ["controle", "Testar controle", "Analógico que anda sozinho, gatilhos e vibração", "gamepad stick drift xbox playstation"],
  ["monitor", "Testar monitor", "Pixel morto, frequência e rastro", "dead pixel hz ghosting tela"],
  ["monitor", "Testar som e microfone", "Canal esquerdo e direito, volume de entrada", "áudio fone caixa"],
  ["mira", "Treino de mira", "Seis modos com recorde e mapa de cliques", "aim trainer grid flick track"],
  ["sensibilidade", "Conversor de sensibilidade", "Leva sua sensibilidade de um jogo para outro", "edpi dpi cm 360 valorant cs2"],
  ["limpeza", "Limpeza", "Temporários, caches e Lixeira", "lixo cache shaders navegador espaço"],
  ["grandes", "Arquivos grandes", "O que mais ocupa espaço em cada disco", "disco cheio pastas"],
  ["duplicados", "Duplicados", "Cópias idênticas do mesmo arquivo", "repetidos fotos"],
  ["projetos", "Projetos de programação", "Pastas node_modules paradas", "dev npm"],
  ["processos", "Processos", "O que está usando memória e processador", "encerrar travado lento gerenciador"],
  ["inicializacao", "Inicialização", "O que abre junto com o Windows", "boot iniciar ligar"],
  ["ajustes", "Ajustes do Windows", "Gravação de jogos, transparência, menus e sugestões", "tweaks game dvr efeitos visuais anúncios"],
  ["memoria", "Plano de energia", "Equilibrado ou alto desempenho", "bateria turbo cpu"],
  ["memoria", "Liberar memória parada", "Alívio quando a memória está cheia", "ram standby list purga"],
  ["rede", "Ping e cache DNS", "Mede a conexão e resolve sites que não abrem", "internet latência"],
  ["benchmark", "Benchmark", "PulseScore do processador, memória e disco", "teste nota desempenho"],
  ["instalados", "Desinstalar programa", "Lista do que está instalado", "remover aplicativo"],
  ["atualizacoes", "Atualizar programas", "Versões novas do que está instalado", "winget atualização"],
  ["sobras", "Sobras de programas", "Entradas do que já saiu do disco", "deep clean registro fantasma órfão"],
  ["reparo", "Reparar o Windows", "Arquivos corrompidos e erros de disco", "sfc dism chkdsk"],
  ["reparo", "Ponto de restauração", "Faça antes de mudar algo importante", "backup voltar"],
  ["ficha", "Ficha técnica", "Peças do PC e saúde dos discos", "hardware smart ssd placa-mãe bios"],
  ["historico", "Histórico", "O que o PulsePC já fez e liberou", "registro ações total"],
  ["bateria", "Bateria", "Desgaste, ciclos e autonomia", "notebook saúde"],
  ["config", "Continuar na bandeja", "Ao fechar a janela", "segundo plano minimizar fechar"],
  ["config", "Modo administrador", "Necessário para reparo e limpeza do sistema", "elevar permissão"],
  ["config", "Versão do PulsePC", "Procurar atualização do app", "atualizar update"]
];
const foldText = (s) => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
const searchInput = document.getElementById("search-input");
const searchBox = document.getElementById("search-hits");
let searchHits = [];
let searchIndex = 0;

function renderSearch() {
  const terms = foldText(searchInput.value.trim()).split(/\s+/).filter(Boolean);
  searchHits = SEARCH_ITEMS
    .filter(([page]) => !PAGES[page].hidden)
    .map(([page, name, desc, extra]) => ({ page, name, desc, title: foldText(name), all: foldText(`${name} ${desc} ${extra} ${PAGES[page].area.name}`) }))
    .filter(it => terms.every(t => it.all.includes(t)))
    .sort((a, b) => terms.every(t => b.title.includes(t)) - terms.every(t => a.title.includes(t)))
    .slice(0, 8);
  searchIndex = 0;
  searchBox.innerHTML = searchHits.length
    ? searchHits.map((it, i) => {
        const p = PAGES[it.page];
        const where = p.name && p.name !== it.name ? `${p.area.name}, ${p.name}` : p.area.name;
        return `<div role="option" id="hit-${i}" data-i="${i}" aria-selected="${i === 0}">${escapeHtml(it.name)}<small>${escapeHtml(it.desc)}. Em ${escapeHtml(where)}.</small></div>`;
      }).join("")
    : "<p>Nada encontrado. Tente \"ping\", \"memória\" ou \"mira\".</p>";
  setSearchOpen(true);
}

function setSearchOpen(open) {
  searchBox.hidden = !open;
  searchInput.setAttribute("aria-expanded", String(open));
  if (open && searchHits.length) searchInput.setAttribute("aria-activedescendant", `hit-${searchIndex}`);
  else searchInput.removeAttribute("aria-activedescendant");
}

function closeSearch() {
  searchInput.value = "";
  setSearchOpen(false);
  searchInput.blur();
}

function openSearchHit(i) {
  const hit = searchHits[i];
  if (!hit) return;
  closeSearch();
  goTo(hit.page);
}

searchInput.addEventListener("input", renderSearch);
searchInput.addEventListener("focus", renderSearch);
searchInput.addEventListener("blur", () => setSearchOpen(false));
searchInput.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    e.preventDefault();
    closeSearch();
  } else if (e.key === "Enter") {
    e.preventDefault();
    openSearchHit(searchIndex);
  } else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && searchHits.length) {
    e.preventDefault();
    searchIndex = (searchIndex + (e.key === "ArrowDown" ? 1 : -1) + searchHits.length) % searchHits.length;
    searchBox.querySelectorAll("[role=option]").forEach((el, i) => {
      el.setAttribute("aria-selected", String(i === searchIndex));
      if (i === searchIndex) el.scrollIntoView({ block: "nearest" });
    });
    searchInput.setAttribute("aria-activedescendant", `hit-${searchIndex}`);
  }
});
// mousedown, so the choice runs before the input loses focus and closes the list
searchBox.addEventListener("mousedown", (e) => {
  e.preventDefault();
  const el = e.target.closest("[data-i]");
  if (el) openSearchHit(Number(el.dataset.i));
});
