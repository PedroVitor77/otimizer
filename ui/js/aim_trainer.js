// ================= PULSEPC AIM TRAINER =================
// 6 modos (Grid, Precisão, Flick, Spider, Track, Sobrevivência),
// tela cheia, mapa de cliques, patentes, recordes e conquistas locais.

const AIM_STORAGE_KEY = "pulsepc_aim_stats_v1";

const AIM_MODES = {
  grid: {
    name: "Gridshot",
    desc: "Vários alvos ao mesmo tempo. Acerte o mais rápido que puder; cada erro anula um acerto.",
    timed: true,
    ranks: [25, 45, 65, 85],
  },
  precision: {
    name: "Precisão",
    desc: "Alvos menores focados em precisão cirúrgica. Acerto no centro (bullseye) vale +2 pts.",
    timed: true,
    ranks: [25, 45, 65, 85],
  },
  flick: {
    name: "Flick (20 alvos)",
    desc: "Clique no ponto central e reaja o mais rápido possível ao alvo que surgir na arena.",
    timed: false,
    totalFlicks: 20,
    ranks: [30, 50, 70, 90],
  },
  spider: {
    name: "Spidershot",
    desc: "Alterna entre o centro e alvos externos aleatórios para treinar memória muscular de retorno.",
    timed: true,
    ranks: [25, 45, 65, 85],
  },
  track: {
    name: "Tracking",
    desc: "Mantenha a mira travada sobre o alvo em movimento contínuo (strafe) para pontuar.",
    timed: true,
    ranks: [35, 55, 75, 90],
  },
  survival: {
    name: "Sobrevivência",
    desc: "Acerte os alvos antes do anel fechar. A velocidade acelera e você tem apenas 3 vidas.",
    timed: false,
    ranks: [20, 40, 65, 90],
  },
};

const AIM_RANK_NAMES = ["Sem classificação", "Iniciante", "Habilidoso", "Perito", "Mestre"];
const AIM_SIZE_RADIUS = { small: 18, medium: 28, large: 38 };

let aimActive = false;
let aimInitialized = false;
let aimRafId = null;
let aimLastTs = 0;

const AIM_PREFS_KEY = "pulsepc_aim_prefs_v1";
const AIM_SPEED_MULT = { slow: 0.65, normal: 1.0, fast: 1.48 };

const aimSettings = {
  mode: "grid",
  size: "medium",
  duration: 30,
  gridCount: 3,
  moving: false,
  speed: "normal",
  targetStyle: "bullseye",
  color: "#9BE22D",
  crosshair: "cross",
  crosshairSize: "medium",
  crosshairColor: "#ffffff",
  arenaBg: "grid",
  soundMode: "tick",
};

let aimState = {
  phase: "idle", // idle | running | finished | heatmap
  score: 0,
  hits: 0,
  misses: 0,
  lives: 3,
  flickDone: 0,
  flickWaitingAnchor: true,
  spiderExpectCenter: true,
  startedAt: 0,
  elapsedSec: 0,
  targets: [],
  effects: [], // ripples & floating popups
  shots: [], // normalized { nx, ny, hit }
  vectorSamples: [],
  lastOriginX: null,
  lastOriginY: null,
  reactionTimes: [],
  cursorX: -100,
  cursorY: -100,
  cursorInside: false,
  trackHitTime: 0,
  trackTotalTime: 0,
  trackScoreAccum: 0,
  survivalSpawnCooldown: 0,
  survivalElapsed: 0,
};

let aimAudioCtx = null;

// ---------------- PERSISTENCE ----------------
function loadAimStats() {
  try {
    const raw = localStorage.getItem(AIM_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      return {
        best: parsed.best || {},
        recent: Array.isArray(parsed.recent) ? parsed.recent : [],
        unlocked: parsed.unlocked || {},
      };
    }
  } catch (e) {}
  return { best: {}, recent: [], unlocked: {} };
}

function saveAimStats(stats) {
  try {
    localStorage.setItem(AIM_STORAGE_KEY, JSON.stringify(stats));
  } catch (e) {}
}

function isAimRankedConfig() {
  const m = aimSettings.mode;
  if (aimSettings.size !== "medium") return false;
  if (m === "grid") return aimSettings.duration === 30 && aimSettings.gridCount === 3 && !aimSettings.moving;
  if (m === "precision" || m === "spider") return aimSettings.duration === 30 && !aimSettings.moving;
  if (m === "track") return aimSettings.duration === 30;
  if (m === "flick" || m === "survival") return true;
  return false;
}

function computeAimRank(mode, score, durationSec) {
  const cfg = AIM_MODES[mode] || AIM_MODES.grid;
  // Normalize timed scores to 30s baseline so 15s / 60s feel fair
  const normScore = cfg.timed ? score * (30 / Math.max(15, durationSec || 30)) : score;
  const [r1, r2, r3, r4] = cfg.ranks;
  if (normScore >= r4) return { tier: 4, name: "Mestre", cls: "badge-green" };
  if (normScore >= r3) return { tier: 3, name: "Perito", cls: "badge-green" };
  if (normScore >= r2) return { tier: 2, name: "Habilidoso", cls: "badge-cyan" };
  if (normScore >= r1) return { tier: 1, name: "Iniciante", cls: "badge-amber" };
  return { tier: 0, name: "Sem classificação", cls: "badge-cyan" };
}

function loadAimPrefs() {
  try {
    const raw = localStorage.getItem(AIM_PREFS_KEY);
    if (!raw) return;
    const saved = JSON.parse(raw);
    ["targetStyle", "color", "crosshair", "crosshairSize", "crosshairColor", "arenaBg", "speed", "soundMode"].forEach(k => {
      if (saved[k] !== undefined) aimSettings[k] = saved[k];
    });
  } catch (e) {}
}

function saveAimPrefs() {
  try {
    localStorage.setItem(AIM_PREFS_KEY, JSON.stringify({
      targetStyle: aimSettings.targetStyle,
      color: aimSettings.color,
      crosshair: aimSettings.crosshair,
      crosshairSize: aimSettings.crosshairSize,
      crosshairColor: aimSettings.crosshairColor,
      arenaBg: aimSettings.arenaBg,
      speed: aimSettings.speed,
      soundMode: aimSettings.soundMode,
    }));
  } catch (e) {}
}

function syncAimPrefsUi() {
  const map = [
    ["aim-style-seg", aimSettings.targetStyle],
    ["aim-color-swatches", aimSettings.color],
    ["aim-crosshair-seg", aimSettings.crosshair],
    ["aim-chsize-seg", aimSettings.crosshairSize],
    ["aim-chcolor-swatches", aimSettings.crosshairColor],
    ["aim-bg-seg", aimSettings.arenaBg],
    ["aim-speed-seg", aimSettings.speed],
    ["aim-sound-seg", aimSettings.soundMode],
  ];
  map.forEach(([id, val]) => {
    const container = document.getElementById(id);
    if (!container) return;
    container.querySelectorAll("button").forEach(btn => {
      btn.classList.toggle("active", String(btn.getAttribute("data-val")) === String(val));
    });
  });
}

// ---------------- SOUND (WEB AUDIO) ----------------
function playAimSound(kind) {
  if (aimSettings.soundMode === "off") return;
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    if (!aimAudioCtx) aimAudioCtx = new AudioCtx();
    if (aimAudioCtx.state === "suspended") aimAudioCtx.resume();
    const now = aimAudioCtx.currentTime;

    const useHeadshotTone = kind === "bullseye" || (kind === "hit" && aimSettings.soundMode === "headshot");

    if (useHeadshotTone) {
      // Crisp CS2/Valorant metallic headshot dink (dual-harmonic ping)
      const o1 = aimAudioCtx.createOscillator();
      const o2 = aimAudioCtx.createOscillator();
      const g = aimAudioCtx.createGain();
      o1.type = "triangle";
      o2.type = "sine";
      o1.frequency.setValueAtTime(1480, now);
      o1.frequency.exponentialRampToValueAtTime(920, now + 0.08);
      o2.frequency.setValueAtTime(2960, now);
      o2.frequency.exponentialRampToValueAtTime(2200, now + 0.09);
      g.gain.setValueAtTime(0.16, now);
      g.gain.exponentialRampToValueAtTime(0.001, now + 0.11);
      o1.connect(g);
      o2.connect(g);
      g.connect(aimAudioCtx.destination);
      o1.start(now); o2.start(now);
      o1.stop(now + 0.12); o2.stop(now + 0.12);
      return;
    }

    const osc = aimAudioCtx.createOscillator();
    const gain = aimAudioCtx.createGain();
    if (kind === "hit") {
      osc.type = "triangle";
      osc.frequency.setValueAtTime(760, now);
      osc.frequency.exponentialRampToValueAtTime(1180, now + 0.045);
      gain.gain.setValueAtTime(0.14, now);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.06);
      osc.connect(gain).connect(aimAudioCtx.destination);
      osc.start(now);
      osc.stop(now + 0.065);
    } else if (kind === "miss") {
      osc.type = "sawtooth";
      osc.frequency.setValueAtTime(185, now);
      osc.frequency.exponentialRampToValueAtTime(110, now + 0.09);
      gain.gain.setValueAtTime(0.1, now);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.1);
      osc.connect(gain).connect(aimAudioCtx.destination);
      osc.start(now);
      osc.stop(now + 0.11);
    } else if (kind === "finish") {
      osc.type = "sine";
      osc.frequency.setValueAtTime(523.25, now);
      osc.frequency.setValueAtTime(659.25, now + 0.08);
      osc.frequency.setValueAtTime(783.99, now + 0.16);
      gain.gain.setValueAtTime(0.14, now);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.34);
      osc.connect(gain).connect(aimAudioCtx.destination);
      osc.start(now);
      osc.stop(now + 0.36);
    }
  } catch (e) {}
}

// ---------------- LIFECYCLE ----------------
let aimPrefsLoaded = false;
function ensureAimPrefs() {
  if (aimPrefsLoaded) return;
  aimPrefsLoaded = true;
  loadAimPrefs();
}

function onSensitivityEnter() {
  ensureAimPrefs();
  syncAimPrefsUi();
  recalcEdpiConverter();
}

function onAimTrainerEnter() {
  aimActive = true;
  if (!aimInitialized) {
    aimInitialized = true;
    bindAimCanvas();
  }
  ensureAimPrefs();
  syncAimPrefsUi();
  updateAimSettingsVisibility();
  resetAimTrainer();
  renderAimProgressionUi();
  recalcEdpiConverter();
  startAimLoop();
}

function onAimTrainerLeave() {
  aimActive = false;
  stopAimLoop();
  if (document.fullscreenElement && document.fullscreenElement.id === "aim-arena-shell") {
    document.exitFullscreen().catch(() => {});
  }
}

function startAimLoop() {
  if (aimRafId) return;
  aimLastTs = 0;
  aimRafId = requestAnimationFrame(aimFrameLoop);
}

function stopAimLoop() {
  if (aimRafId) {
    cancelAnimationFrame(aimRafId);
    aimRafId = null;
  }
}

function bindAimCanvas() {
  const canvas = document.getElementById("aimTrainerCanvas");
  if (!canvas) return;
  canvas.addEventListener("contextmenu", (e) => e.preventDefault());

  canvas.addEventListener("pointermove", (e) => {
    const rect = canvas.getBoundingClientRect();
    aimState.cursorX = e.clientX - rect.left;
    aimState.cursorY = e.clientY - rect.top;
    aimState.cursorInside = true;

    // In Track mode, hovering onto the target starts the round automatically
    if (aimSettings.mode === "track" && aimState.phase === "idle" && aimState.targets.length) {
      const t = aimState.targets[0];
      if (Math.hypot(aimState.cursorX - t.x, aimState.cursorY - t.y) <= t.r) {
        beginAimRound();
      }
    }
  });

  canvas.addEventListener("pointerleave", () => {
    aimState.cursorInside = false;
  });

  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    aimState.cursorX = x;
    aimState.cursorY = y;
    aimState.cursorInside = true;

    if (aimState.phase === "heatmap") {
      const overlay = document.getElementById("aim-result-overlay");
      if (overlay) overlay.hidden = false;
      aimState.phase = "finished";
      return;
    }
    if (aimState.phase === "finished") return;

    handleAimShot(x, y, rect.width, rect.height);
  });

  document.addEventListener("fullscreenchange", () => {
    const btn = document.getElementById("btn-aim-fullscreen");
    const isFs = document.fullscreenElement && document.fullscreenElement.id === "aim-arena-shell";
    if (btn) btn.textContent = isFs ? "Sair da tela cheia" : "Tela cheia";
    if (aimActive && aimState.phase === "idle") {
      setTimeout(() => spawnInitialAimTargets(), 60);
    }
  });
}

// ---------------- SETTINGS & MODE SWITCH ----------------
function setAimMode(mode, btnEl) {
  if (!AIM_MODES[mode]) return;
  aimSettings.mode = mode;
  document.querySelectorAll("#aim-mode-pills .aim-mode-btn").forEach(b => b.classList.remove("active"));
  if (btnEl) btnEl.classList.add("active");
  updateAimSettingsVisibility();
  resetAimTrainer();
  renderAimProgressionUi();
}

function setAimSetting(key, val, btnEl) {
  aimSettings[key] = val;
  if (btnEl && btnEl.parentElement) {
    btnEl.parentElement.querySelectorAll("button").forEach(b => b.classList.remove("active"));
    btnEl.classList.add("active");
  }
  saveAimPrefs();
  updateAimSettingsVisibility();
  const nonResetKeys = new Set(["soundMode", "color", "targetStyle", "crosshair", "crosshairSize", "crosshairColor", "arenaBg"]);
  if (!nonResetKeys.has(key)) {
    resetAimTrainer();
  }
  renderAimProgressionUi();
}

function updateAimSettingsVisibility() {
  const m = aimSettings.mode;
  const cfg = AIM_MODES[m];
  const descEl = document.getElementById("aim-mode-desc");
  if (descEl) descEl.textContent = cfg.desc;

  const durGrp = document.getElementById("aim-dur-group");
  const gridGrp = document.getElementById("aim-gridcount-group");
  const moveGrp = document.getElementById("aim-move-group");
  const speedGrp = document.getElementById("aim-speed-group");
  if (durGrp) durGrp.style.display = cfg.timed ? "flex" : "none";
  if (gridGrp) gridGrp.style.display = m === "grid" ? "flex" : "none";
  if (moveGrp) moveGrp.style.display = (m === "grid" || m === "precision" || m === "spider") ? "flex" : "none";
  if (speedGrp) speedGrp.style.display = (m === "track" || m === "survival" || aimSettings.moving) ? "flex" : "none";

  const rankedBadge = document.getElementById("aim-ranked-badge");
  if (rankedBadge) {
    const ranked = isAimRankedConfig();
    rankedBadge.textContent = ranked ? "Ranqueado" : "Personalizado";
    rankedBadge.className = ranked ? "badge badge-green" : "badge badge-cyan";
  }

  const hitsLbl = document.getElementById("aim-hud-hits-lbl");
  if (hitsLbl) {
    hitsLbl.textContent = m === "survival" ? "Vidas" : (m === "flick" ? "Progresso" : "Acertos");
  }
}

function toggleAimFullscreen() {
  const shell = document.getElementById("aim-arena-shell");
  if (!shell) return;
  if (document.fullscreenElement === shell) {
    document.exitFullscreen().catch(() => {});
  } else if (shell.requestFullscreen) {
    shell.requestFullscreen().catch(() => {
      showToast("Tela cheia indisponível neste ambiente.", "info");
    });
  }
}

// ---------------- TARGET SPAWNING & MECHANICS ----------------
function getArenaSize() {
  const canvas = document.getElementById("aimTrainerCanvas");
  if (!canvas) return { w: 800, h: 430 };
  return { w: canvas.clientWidth || 800, h: canvas.clientHeight || 430 };
}

function getBaseTargetRadius() {
  const base = AIM_SIZE_RADIUS[aimSettings.size] || 28;
  if (aimSettings.mode === "precision") return Math.max(11, Math.round(base * 0.62));
  if (aimSettings.mode === "track") return Math.round(base * 1.12);
  return base;
}

function makeTarget(x, y, r, opts = {}) {
  const mult = AIM_SPEED_MULT[aimSettings.speed] || 1.0;
  const baseSpeed = opts.speed !== undefined ? opts.speed : (aimSettings.moving ? 145 : 0);
  const speed = baseSpeed * mult;
  const angle = Math.random() * Math.PI * 2;
  return {
    x,
    y,
    r,
    vx: speed ? Math.cos(angle) * speed : 0,
    vy: speed ? Math.sin(angle) * speed : 0,
    spawnAt: performance.now(),
    anchor: Boolean(opts.anchor),
    maxLife: opts.maxLife || 0,
    life: opts.maxLife || 0,
    strafeTimer: 0.4 + Math.random() * 0.8,
  };
}

function findFreePosition(w, h, r, existing, minGap = 16) {
  const padX = r + 26;
  const padY = r + 26;
  const spanX = Math.max(20, w - padX * 2);
  const spanY = Math.max(20, h - padY * 2);
  for (let tries = 0; tries < 40; tries++) {
    const x = padX + Math.random() * spanX;
    const y = padY + Math.random() * spanY;
    let overlaps = false;
    for (let i = 0; i < existing.length; i++) {
      const t = existing[i];
      if (Math.hypot(x - t.x, y - t.y) < r + t.r + minGap) {
        overlaps = true;
        break;
      }
    }
    if (!overlaps) return { x, y };
  }
  return { x: padX + Math.random() * spanX, y: padY + Math.random() * spanY };
}

function spawnInitialAimTargets() {
  const { w, h } = getArenaSize();
  const r = getBaseTargetRadius();
  aimState.targets = [];

  if (aimSettings.mode === "grid") {
    for (let i = 0; i < aimSettings.gridCount; i++) {
      const pos = findFreePosition(w, h, r, aimState.targets, 20);
      aimState.targets.push(makeTarget(pos.x, pos.y, r));
    }
  } else if (aimSettings.mode === "precision") {
    aimState.targets.push(makeTarget(w / 2, h / 2, r));
  } else if (aimSettings.mode === "flick") {
    aimState.flickWaitingAnchor = true;
    aimState.targets.push(makeTarget(w / 2, h / 2, Math.max(16, r * 0.72), { anchor: true, speed: 0 }));
  } else if (aimSettings.mode === "spider") {
    aimState.spiderExpectCenter = true;
    aimState.targets.push(makeTarget(w / 2, h / 2, r, { speed: 0 }));
  } else if (aimSettings.mode === "track") {
    aimState.targets.push(makeTarget(w / 2, h / 2, r, { speed: 225 }));
  } else if (aimSettings.mode === "survival") {
    aimState.targets.push(makeTarget(w / 2, h / 2, r, { maxLife: 2.4, speed: 55 }));
  }
}

function resetAimTrainer() {
  aimState = {
    phase: "idle",
    score: 0,
    hits: 0,
    misses: 0,
    lives: 3,
    flickDone: 0,
    flickWaitingAnchor: true,
    spiderExpectCenter: true,
    startedAt: 0,
    elapsedSec: 0,
    targets: [],
    effects: [],
    shots: [],
    vectorSamples: [],
    lastOriginX: null,
    lastOriginY: null,
    reactionTimes: [],
    cursorX: aimState.cursorX,
    cursorY: aimState.cursorY,
    cursorInside: aimState.cursorInside,
    trackHitTime: 0,
    trackTotalTime: 0,
    trackScoreAccum: 0,
    survivalSpawnCooldown: 0.75,
    survivalElapsed: 0,
  };

  const overlay = document.getElementById("aim-result-overlay");
  if (overlay) overlay.hidden = true;
  const hint = document.getElementById("aim-banner-hint");
  if (hint) {
    hint.style.display = "block";
    hint.textContent = aimSettings.mode === "track"
      ? "Posicione o cursor sobre o alvo para iniciar o Tracking"
      : aimSettings.mode === "flick"
        ? "Clique no ponto central para disparar o 1º alvo de Flick"
        : "Clique em qualquer alvo para começar";
  }

  spawnInitialAimTargets();
  updateAimHud();
}

function beginAimRound() {
  if (aimState.phase === "running") return;
  aimState.phase = "running";
  aimState.startedAt = performance.now();
  const hint = document.getElementById("aim-banner-hint");
  if (hint) hint.style.display = "none";
}

function addAimEffect(x, y, text, color, isRipple = true) {
  aimState.effects.push({
    x,
    y,
    text,
    color,
    isRipple,
    age: 0,
    maxAge: 0.42,
  });
}

function recordAimVectorSample(clickX, clickY, hitIdx, w, h) {
  let ref = null;
  if (hitIdx !== -1 && aimState.targets[hitIdx] && !aimState.targets[hitIdx].anchor) {
    ref = aimState.targets[hitIdx];
  } else {
    let bestD = Infinity;
    for (let i = 0; i < aimState.targets.length; i++) {
      const t = aimState.targets[i];
      if (t.anchor) continue;
      const d = Math.hypot(clickX - t.x, clickY - t.y);
      if (d < bestD) {
        bestD = d;
        ref = t;
      }
    }
  }
  const ox = aimState.lastOriginX !== null ? aimState.lastOriginX : w / 2;
  const oy = aimState.lastOriginY !== null ? aimState.lastOriginY : h / 2;
  if (ref) {
    const dx = ref.x - ox;
    const dy = ref.y - oy;
    const dist = Math.hypot(dx, dy);
    if (dist >= 45) {
      const ux = dx / dist;
      const uy = dy / dist;
      const sx = clickX - ox;
      const sy = clickY - oy;
      const proj = sx * ux + sy * uy;
      const alongErrPx = proj - dist; // > 0 overshoot (passou do alvo), < 0 undershoot (parou antes)
      const latErrPx = Math.abs(sx * (-uy) + sy * ux);
      aimState.vectorSamples.push({
        hit: hitIdx !== -1,
        ratio: proj / dist,
        alongErrPx,
        latErrPx,
        r: ref.r,
      });
    }
  }
  aimState.lastOriginX = clickX;
  aimState.lastOriginY = clickY;
}

function handleAimShot(x, y, w, h) {
  const m = aimSettings.mode;

  // In Track mode, clicking starts if idle; otherwise tracking is continuous
  if (m === "track") {
    if (aimState.phase === "idle") beginAimRound();
    return;
  }

  // Check if any target was hit (topmost first)
  let hitIdx = -1;
  let hitDist = 0;
  for (let i = aimState.targets.length - 1; i >= 0; i--) {
    const t = aimState.targets[i];
    const d = Math.hypot(x - t.x, y - t.y);
    if (d <= t.r + 2) {
      hitIdx = i;
      hitDist = d;
      break;
    }
  }

  if (aimState.phase === "idle") {
    if (hitIdx === -1) return; // require clicking a target to start
    beginAimRound();
  }

  const r = getBaseTargetRadius();
  const now = performance.now();

  // ---- FLICK MODE ----
  if (m === "flick") {
    if (hitIdx !== -1 && aimState.targets[hitIdx].anchor) {
      // Clicked center anchor -> spawn sudden flick target away from center
      aimState.lastOriginX = x;
      aimState.lastOriginY = y;
      playAimSound("hit");
      aimState.flickWaitingAnchor = false;
      const minDist = Math.min(w, h) * 0.24;
      const maxDist = Math.min(w * 0.44, h * 0.42);
      const ang = Math.random() * Math.PI * 2;
      const dist = minDist + Math.random() * Math.max(30, maxDist - minDist);
      const tx = Math.max(r + 24, Math.min(w - r - 24, w / 2 + Math.cos(ang) * dist));
      const ty = Math.max(r + 24, Math.min(h - r - 24, h / 2 + Math.sin(ang) * dist));
      aimState.targets = [makeTarget(tx, ty, r, { speed: 0 })];
      updateAimHud();
      return;
    }

    if (aimState.flickWaitingAnchor) {
      // Missed center anchor lightly without burning flick count
      playAimSound("miss");
      aimState.misses += 1;
      aimState.shots.push({ nx: x / w, ny: y / h, hit: false });
      addAimEffect(x, y, "Centro", "#f25f5c", false);
      updateAimHud();
      return;
    }

    if (hitIdx !== -1) {
      recordAimVectorSample(x, y, hitIdx, w, h);
      const t = aimState.targets[hitIdx];
      const rt = Math.round(now - t.spawnAt);
      aimState.reactionTimes.push(rt);
      aimState.hits += 1;
      aimState.flickDone += 1;
      aimState.shots.push({ nx: x / w, ny: y / h, hit: true });
      playAimSound(rt < 320 ? "bullseye" : "hit");
      addAimEffect(t.x, t.y, `${rt}ms`, aimSettings.color, true);
      // Score per flick: faster = more points (up to ~5 pts per flick -> 100 max)
      const pts = Math.max(1, Math.min(5, Math.round(1450 / Math.max(220, rt))));
      aimState.score += pts;

      if (aimState.flickDone >= AIM_MODES.flick.totalFlicks) {
        finishAimRound();
        return;
      }
      aimState.flickWaitingAnchor = true;
      aimState.targets = [makeTarget(w / 2, h / 2, Math.max(16, r * 0.72), { anchor: true, speed: 0 })];
    } else {
      recordAimVectorSample(x, y, -1, w, h);
      playAimSound("miss");
      aimState.misses += 1;
      aimState.score = Math.max(0, aimState.score - 2);
      aimState.shots.push({ nx: x / w, ny: y / h, hit: false });
      addAimEffect(x, y, "-2", "#f25f5c", false);
    }
    updateAimHud();
    return;
  }

  // ---- OTHER CLICK MODES (Grid, Precision, Spider, Survival) ----
  recordAimVectorSample(x, y, hitIdx, w, h);
  if (hitIdx !== -1) {
    const t = aimState.targets[hitIdx];
    const rt = Math.round(now - t.spawnAt);
    if (aimState.hits > 0 || m !== "grid") {
      aimState.reactionTimes.push(rt);
    }
    aimState.hits += 1;
    aimState.shots.push({ nx: x / w, ny: y / h, hit: true });

    let pts = 1;
    const isSilhouetteHead = aimSettings.targetStyle === "silhouette" &&
      Math.hypot(x - t.x, y - (t.y - t.r * 0.44)) <= t.r * 0.42;

    if (isSilhouetteHead) {
      pts = 2;
      playAimSound("bullseye");
      addAimEffect(t.x, t.y - t.r * 0.45, "HEADSHOT +2", "#f5b83d", true);
    } else if (m === "precision" && hitDist <= t.r * 0.48) {
      pts = 2;
      playAimSound("bullseye");
      addAimEffect(t.x, t.y, "+2", "#9BE22D", true);
    } else {
      playAimSound("hit");
      addAimEffect(t.x, t.y, "+1", aimSettings.color, true);
    }
    aimState.score += pts;

    // Remove hit target & spawn replacement
    aimState.targets.splice(hitIdx, 1);

    if (m === "grid") {
      const pos = findFreePosition(w, h, r, aimState.targets, 20);
      aimState.targets.push(makeTarget(pos.x, pos.y, r));
    } else if (m === "precision") {
      const pos = findFreePosition(w, h, r, [], 20);
      aimState.targets.push(makeTarget(pos.x, pos.y, r));
    } else if (m === "spider") {
      aimState.spiderExpectCenter = !aimState.spiderExpectCenter;
      if (aimState.spiderExpectCenter) {
        aimState.targets.push(makeTarget(w / 2, h / 2, r, { speed: 0 }));
      } else {
        const pos = findFreePosition(w, h, r, [{ x: w / 2, y: h / 2, r: r * 2.2 }], 24);
        aimState.targets.push(makeTarget(pos.x, pos.y, r));
      }
    } else if (m === "survival") {
      if (aimState.targets.length === 0) {
        const life = Math.max(0.95, 2.35 - aimState.hits * 0.025);
        const pos = findFreePosition(w, h, r, [], 20);
        aimState.targets.push(makeTarget(pos.x, pos.y, r, { maxLife: life, speed: 60 + Math.min(130, aimState.hits * 2.5) }));
      }
    }
  } else {
    // Miss
    playAimSound("miss");
    aimState.misses += 1;
    aimState.shots.push({ nx: x / w, ny: y / h, hit: false });
    if (m === "survival") {
      aimState.lives -= 1;
      addAimEffect(x, y, "-1 vida", "#f25f5c", false);
      if (aimState.lives <= 0) {
        finishAimRound();
        return;
      }
    } else {
      aimState.score = Math.max(0, aimState.score - 1);
      addAimEffect(x, y, "-1", "#f25f5c", false);
    }
  }
  updateAimHud();
}

// ---------------- GAME LOOP & RENDER ----------------
function aimFrameLoop(ts) {
  if (!aimActive) {
    aimRafId = null;
    return;
  }
  const dt = aimLastTs ? Math.min(0.05, (ts - aimLastTs) / 1000) : 0.016;
  aimLastTs = ts;

  const canvas = document.getElementById("aimTrainerCanvas");
  const c = canvas ? setupCanvas(canvas) : null;
  if (c) {
    const { ctx, w, h } = c;
    updateAimSimulation(dt, w, h);
    renderAimCanvas(ctx, w, h);
  }

  aimRafId = requestAnimationFrame(aimFrameLoop);
}

function updateAimSimulation(dt, w, h) {
  // Update visual effects always
  for (let i = aimState.effects.length - 1; i >= 0; i--) {
    aimState.effects[i].age += dt;
    if (aimState.effects[i].age >= aimState.effects[i].maxAge) {
      aimState.effects.splice(i, 1);
    }
  }

  if (aimState.phase !== "running") return;

  const m = aimSettings.mode;
  const cfg = AIM_MODES[m];
  aimState.elapsedSec = (performance.now() - aimState.startedAt) / 1000;

  if (cfg.timed && aimState.elapsedSec >= aimSettings.duration) {
    finishAimRound();
    return;
  }

  // Move targets
  for (let i = 0; i < aimState.targets.length; i++) {
    const t = aimState.targets[i];
    if (m === "track") {
      t.strafeTimer -= dt;
      if (t.strafeTimer <= 0) {
        const mult = AIM_SPEED_MULT[aimSettings.speed] || 1.0;
        t.strafeTimer = (0.45 + Math.random() * 0.85) / Math.max(0.75, mult * 0.85);
        const spd = (210 + Math.random() * 95) * mult;
        const ang = Math.atan2(t.vy, t.vx) + (Math.random() - 0.5) * 2.2;
        t.vx = Math.cos(ang) * spd;
        t.vy = Math.sin(ang) * spd;
      }
    }
    if (t.vx || t.vy) {
      t.x += t.vx * dt;
      t.y += t.vy * dt;
      const pad = t.r + 16;
      if (t.x < pad) { t.x = pad; t.vx = Math.abs(t.vx); }
      if (t.x > w - pad) { t.x = w - pad; t.vx = -Math.abs(t.vx); }
      if (t.y < pad) { t.y = pad; t.vy = Math.abs(t.vy); }
      if (t.y > h - pad) { t.y = h - pad; t.vy = -Math.abs(t.vy); }
    }
  }

  // Track scoring
  if (m === "track" && aimState.targets.length) {
    const t = aimState.targets[0];
    aimState.trackTotalTime += dt;
    const onTarget = aimState.cursorInside && Math.hypot(aimState.cursorX - t.x, aimState.cursorY - t.y) <= t.r + 3;
    if (onTarget) {
      aimState.trackHitTime += dt;
      aimState.trackScoreAccum += dt * 3.3;
      const newScore = Math.floor(aimState.trackScoreAccum);
      if (newScore > aimState.score) {
        aimState.score = newScore;
        aimState.hits = newScore;
      }
    }
  }

  // Survival lifetime & progressive spawning
  if (m === "survival") {
    aimState.survivalElapsed += dt;
    aimState.survivalSpawnCooldown -= dt;
    const maxActive = Math.min(4, 1 + Math.floor(aimState.hits / 10));
    if (aimState.survivalSpawnCooldown <= 0 && aimState.targets.length < maxActive) {
      const r = getBaseTargetRadius();
      const life = Math.max(0.95, 2.35 - aimState.hits * 0.025);
      const pos = findFreePosition(w, h, r, aimState.targets, 22);
      aimState.targets.push(makeTarget(pos.x, pos.y, r, { maxLife: life, speed: 65 + Math.min(140, aimState.hits * 2.5) }));
      aimState.survivalSpawnCooldown = Math.max(0.35, 1.05 - aimState.hits * 0.014);
    }

    for (let i = aimState.targets.length - 1; i >= 0; i--) {
      const t = aimState.targets[i];
      t.life -= dt;
      if (t.life <= 0) {
        aimState.targets.splice(i, 1);
        aimState.misses += 1;
        aimState.lives -= 1;
        playAimSound("miss");
        addAimEffect(t.x, t.y, "Expirou!", "#f25f5c", false);
        if (aimState.lives <= 0) {
          finishAimRound();
          return;
        }
      }
    }
  }

  updateAimHud();
}

function drawHexPath(ctx, cx, cy, r) {
  ctx.beginPath();
  for (let s = 0; s < 6; s++) {
    const a = -Math.PI / 2 + (s * Math.PI) / 3;
    const px = cx + Math.cos(a) * r;
    const py = cy + Math.sin(a) * r;
    if (s === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.closePath();
}

function drawAimCrosshair(ctx) {
  if (!aimState.cursorInside) return;
  if (aimSettings.crosshair === "system") return;
  if (aimState.phase === "finished" || aimState.phase === "heatmap") return;

  const x = aimState.cursorX;
  const y = aimState.cursorY;
  const col = aimSettings.crosshairColor || "#ffffff";
  const szMap = { small: 0.75, medium: 1.0, large: 1.35 };
  const s = szMap[aimSettings.crosshairSize] || 1.0;

  ctx.save();
  if (aimSettings.crosshair === "dot") {
    const rad = Math.max(2, 3.2 * s);
    ctx.beginPath();
    ctx.arc(x, y, rad + 1.2, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(0, 0, 0, 0.85)";
    ctx.fill();
    ctx.beginPath();
    ctx.arc(x, y, rad, 0, Math.PI * 2);
    ctx.fillStyle = col;
    ctx.fill();
  } else if (aimSettings.crosshair === "circle") {
    const rad = 10 * s;
    ctx.beginPath();
    ctx.arc(x, y, rad, 0, Math.PI * 2);
    ctx.lineWidth = 3.2;
    ctx.strokeStyle = "rgba(0, 0, 0, 0.75)";
    ctx.stroke();
    ctx.lineWidth = 1.8;
    ctx.strokeStyle = col;
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(x, y, Math.max(1.8, 2.2 * s), 0, Math.PI * 2);
    ctx.fillStyle = col;
    ctx.fill();
  } else {
    // Classic FPS Cross + with center gap & crisp dark outline
    const gap = 3.5 * s;
    const len = 8.5 * s;
    const drawLines = (stroke, width) => {
      ctx.beginPath();
      ctx.moveTo(x - gap - len, y); ctx.lineTo(x - gap, y);
      ctx.moveTo(x + gap, y);       ctx.lineTo(x + gap + len, y);
      ctx.moveTo(x, y - gap - len); ctx.lineTo(x, y - gap);
      ctx.moveTo(x, y + gap);       ctx.lineTo(x, y + gap + len);
      ctx.strokeStyle = stroke;
      ctx.lineWidth = width;
      ctx.lineCap = "butt";
      ctx.stroke();
    };
    drawLines("rgba(0, 0, 0, 0.85)", 3.8);
    drawLines(col, 2.0);
  }
  ctx.restore();
}

function renderAimCanvas(ctx, w, h) {
  const canvas = document.getElementById("aimTrainerCanvas");
  if (canvas) {
    const useCustomCursor = aimSettings.crosshair !== "system" && (aimState.phase === "idle" || aimState.phase === "running");
    canvas.style.cursor = useCustomCursor ? "none" : "crosshair";
  }

  // Arena Background Theme
  if (aimSettings.arenaBg === "pure") {
    ctx.fillStyle = "#050608";
    ctx.fillRect(0, 0, w, h);
  } else if (aimSettings.arenaBg === "gray") {
    ctx.fillStyle = "#1d232b";
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = "rgba(0, 0, 0, 0.14)";
    ctx.lineWidth = 1;
    const gridStep = 44;
    ctx.beginPath();
    for (let gx = gridStep; gx < w; gx += gridStep) { ctx.moveTo(gx, 0); ctx.lineTo(gx, h); }
    for (let gy = gridStep; gy < h; gy += gridStep) { ctx.moveTo(0, gy); ctx.lineTo(w, gy); }
    ctx.stroke();
  } else {
    ctx.clearRect(0, 0, w, h);
    // Subtle Obsidian tactical grid
    ctx.strokeStyle = "rgba(255, 255, 255, 0.035)";
    ctx.lineWidth = 1;
    const gridStep = 44;
    ctx.beginPath();
    for (let gx = gridStep; gx < w; gx += gridStep) { ctx.moveTo(gx, 0); ctx.lineTo(gx, h); }
    for (let gy = gridStep; gy < h; gy += gridStep) { ctx.moveTo(0, gy); ctx.lineTo(w, gy); }
    ctx.stroke();
  }

  // Subtle center marker (hidden in Pure mode)
  if (aimSettings.arenaBg !== "pure") {
    ctx.strokeStyle = "rgba(56, 189, 248, 0.14)";
    ctx.beginPath();
    ctx.moveTo(w / 2 - 10, h / 2);
    ctx.lineTo(w / 2 + 10, h / 2);
    ctx.moveTo(w / 2, h / 2 - 10);
    ctx.lineTo(w / 2, h / 2 + 10);
    ctx.stroke();
  }

  // If viewing post-round heatmap, draw click impact dots
  if (aimState.phase === "heatmap" || aimState.phase === "finished") {
    aimState.shots.forEach(s => {
      const sx = s.nx * w;
      const sy = s.ny * h;
      ctx.beginPath();
      ctx.arc(sx, sy, s.hit ? 4.5 : 5, 0, Math.PI * 2);
      ctx.fillStyle = s.hit ? "rgba(155, 226, 45, 0.72)" : "rgba(242, 95, 92, 0.85)";
      ctx.fill();
      if (!s.hit) {
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1;
        ctx.stroke();
      }
    });
  } else {
    // Draw live targets (6 crisp esports styles)
    const nowTs = performance.now();
    for (let i = 0; i < aimState.targets.length; i++) {
      const t = aimState.targets[i];
      const baseColor = t.anchor ? "#38BDF8" : aimSettings.color;
      const isTracked = aimSettings.mode === "track" && aimState.cursorInside && Math.hypot(aimState.cursorX - t.x, aimState.cursorY - t.y) <= t.r + 3;
      const color = isTracked ? "#9BE22D" : baseColor;

      // Snappy pop-in animation (75ms)
      const ageMs = Math.max(0, nowTs - t.spawnAt);
      const popScale = ageMs < 75 ? 0.72 + 0.28 * (ageMs / 75) : 1;
      const r = t.r * popScale;

      ctx.save();
      if (t.anchor) {
        ctx.beginPath();
        ctx.arc(t.x, t.y, r, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(56, 189, 248, 0.16)";
        ctx.fill();
        ctx.lineWidth = 2.4;
        ctx.strokeStyle = "#38BDF8";
        ctx.stroke();

        ctx.fillStyle = "#e0f2fe";
        ctx.font = "800 10.5px Manrope, 'Segoe UI', sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("GO", t.x, t.y);
      } else if (aimSettings.targetStyle === "dot") {
        // Pure flat minimalist pro dot — zero borders, zero glare
        ctx.beginPath();
        ctx.arc(t.x, t.y, r, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
      } else if (aimSettings.targetStyle === "clean") {
        // Clean flat matte esports sphere (Aimlabs / KovaaK's style)
        ctx.shadowColor = color;
        ctx.shadowBlur = isTracked ? 18 : 8;
        ctx.beginPath();
        ctx.arc(t.x, t.y, r, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        ctx.shadowBlur = 0;

        ctx.lineWidth = 2;
        ctx.strokeStyle = "rgba(255, 255, 255, 0.35)";
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(t.x, t.y, Math.max(2.2, r * 0.12), 0, Math.PI * 2);
        ctx.fillStyle = "rgba(7, 10, 14, 0.65)";
        ctx.fill();
      } else if (aimSettings.targetStyle === "tactical") {
        // Hollow precision tactical reticle ring
        ctx.beginPath();
        ctx.arc(t.x, t.y, r, 0, Math.PI * 2);
        ctx.fillStyle = `${color}18`;
        ctx.fill();
        ctx.lineWidth = 2.6;
        ctx.strokeStyle = color;
        ctx.stroke();

        const tickIn = r * 0.52;
        const tickOut = r * 0.92;
        ctx.beginPath();
        ctx.moveTo(t.x - tickOut, t.y); ctx.lineTo(t.x - tickIn, t.y);
        ctx.moveTo(t.x + tickIn, t.y);  ctx.lineTo(t.x + tickOut, t.y);
        ctx.moveTo(t.x, t.y - tickOut); ctx.lineTo(t.x, t.y - tickIn);
        ctx.moveTo(t.x, t.y + tickIn);  ctx.lineTo(t.x, t.y + tickOut);
        ctx.lineWidth = 2;
        ctx.strokeStyle = color;
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(t.x, t.y, Math.max(3, r * 0.17), 0, Math.PI * 2);
        ctx.fillStyle = "#ffffff";
        ctx.fill();
      } else if (aimSettings.targetStyle === "hex") {
        // Geometric neon tactical hexagon
        ctx.shadowColor = color;
        ctx.shadowBlur = isTracked ? 16 : 7;
        drawHexPath(ctx, t.x, t.y, r);
        ctx.fillStyle = `${color}28`;
        ctx.fill();
        ctx.lineWidth = 2.6;
        ctx.strokeStyle = color;
        ctx.stroke();
        ctx.shadowBlur = 0;

        drawHexPath(ctx, t.x, t.y, r * 0.54);
        ctx.fillStyle = color;
        ctx.fill();

        ctx.beginPath();
        ctx.arc(t.x, t.y, Math.max(2, r * 0.12), 0, Math.PI * 2);
        ctx.fillStyle = "#080a0c";
        ctx.fill();
      } else if (aimSettings.targetStyle === "silhouette") {
        // FPS Tactical Dummy (Headshot zone +2 / Torso +1)
        const headY = t.y - r * 0.44;
        const headR = r * 0.36;

        // Subtle bounding ring so hitbox is fair & readable
        ctx.beginPath();
        ctx.arc(t.x, t.y, r, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(255, 255, 255, 0.03)";
        ctx.fill();
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = `${color}55`;
        ctx.stroke();

        // Torso / Shoulders
        ctx.beginPath();
        ctx.moveTo(t.x - r * 0.7, t.y + r * 0.72);
        ctx.quadraticCurveTo(t.x - r * 0.76, t.y - r * 0.04, t.x - r * 0.24, t.y - r * 0.08);
        ctx.lineTo(t.x + r * 0.24, t.y - r * 0.08);
        ctx.quadraticCurveTo(t.x + r * 0.76, t.y - r * 0.04, t.x + r * 0.7, t.y + r * 0.72);
        ctx.closePath();
        ctx.fillStyle = `${color}99`;
        ctx.fill();
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = color;
        ctx.stroke();

        // Headshot Target Zone (highlighted bright core)
        ctx.shadowColor = color;
        ctx.shadowBlur = 10;
        ctx.beginPath();
        ctx.arc(t.x, headY, headR, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        ctx.shadowBlur = 0;
        ctx.lineWidth = 1.6;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();

        // Pinpoint on head center
        ctx.beginPath();
        ctx.arc(t.x, headY, Math.max(1.8, r * 0.08), 0, Math.PI * 2);
        ctx.fillStyle = "#080a0c";
        ctx.fill();
      } else {
        // Default "bullseye" — razor-sharp esports concentric target
        ctx.shadowColor = color;
        ctx.shadowBlur = isTracked ? 16 : 6;
        ctx.beginPath();
        ctx.arc(t.x, t.y, r, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        ctx.shadowBlur = 0;

        ctx.lineWidth = 1.6;
        ctx.strokeStyle = "rgba(255, 255, 255, 0.45)";
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(t.x, t.y, r * 0.64, 0, Math.PI * 2);
        ctx.fillStyle = "#0b0f14";
        ctx.fill();

        ctx.beginPath();
        ctx.arc(t.x, t.y, r * 0.4, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();

        ctx.beginPath();
        ctx.arc(t.x, t.y, Math.max(2, r * 0.11), 0, Math.PI * 2);
        ctx.fillStyle = "#ffffff";
        ctx.fill();
      }
      ctx.restore();

      // Survival shrinking ring
      if (t.maxLife > 0) {
        const frac = Math.max(0, t.life / t.maxLife);
        ctx.beginPath();
        ctx.arc(t.x, t.y, r + 5, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * frac);
        ctx.strokeStyle = frac < 0.35 ? "#f25f5c" : "#38BDF8";
        ctx.lineWidth = 3;
        ctx.stroke();
      }
    }
  }

  // Draw hit ripples & floating feedback text
  for (let i = 0; i < aimState.effects.length; i++) {
    const ef = aimState.effects[i];
    const p = ef.age / ef.maxAge;
    const alpha = Math.max(0, 1 - p);
    if (ef.isRipple) {
      ctx.beginPath();
      ctx.arc(ef.x, ef.y, 14 + p * 28, 0, Math.PI * 2);
      ctx.strokeStyle = ef.color;
      ctx.globalAlpha = alpha * 0.65;
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
    if (ef.text) {
      ctx.globalAlpha = alpha;
      ctx.fillStyle = ef.color;
      ctx.font = "800 12.5px Manrope, 'Segoe UI', sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(ef.text, ef.x, ef.y - 10 - p * 22);
      ctx.globalAlpha = 1;
    }
  }

  // Custom zero-latency crosshair drawn on top of everything
  drawAimCrosshair(ctx);
}

function updateAimHud() {
  const m = aimSettings.mode;
  const cfg = AIM_MODES[m];
  const scoreEl = document.getElementById("aim-hud-score");
  const hitsEl = document.getElementById("aim-hud-hits");
  const accEl = document.getElementById("aim-hud-acc");
  const rtEl = document.getElementById("aim-hud-rt");
  const timeEl = document.getElementById("aim-hud-time");

  if (scoreEl) scoreEl.textContent = String(aimState.score);
  if (hitsEl) {
    if (m === "survival") hitsEl.textContent = aimState.lives === 1 ? "1 vida" : `${Math.max(0, aimState.lives)} vidas`;
    else if (m === "flick") hitsEl.textContent = `${aimState.flickDone}/${cfg.totalFlicks}`;
    else hitsEl.textContent = String(aimState.hits);
  }

  let accPct = null;
  if (m === "track") {
    accPct = aimState.trackTotalTime > 0.05 ? Math.round((aimState.trackHitTime / aimState.trackTotalTime) * 100) : null;
  } else {
    const total = aimState.hits + aimState.misses;
    accPct = total > 0 ? Math.round((aimState.hits / total) * 100) : null;
  }
  if (accEl) accEl.textContent = accPct === null ? "--" : `${accPct}%`;

  const avgRt = aimState.reactionTimes.length
    ? Math.round(aimState.reactionTimes.reduce((a, b) => a + b, 0) / aimState.reactionTimes.length)
    : null;
  if (rtEl) rtEl.textContent = avgRt === null ? "-- ms" : `${avgRt} ms`;

  if (timeEl) {
    if (cfg.timed) {
      const rem = aimState.phase === "running" ? Math.max(0, aimSettings.duration - aimState.elapsedSec) : aimSettings.duration;
      timeEl.textContent = `${Math.ceil(rem)}s`;
    } else {
      timeEl.textContent = aimState.phase === "running" ? `${aimState.elapsedSec.toFixed(1)}s` : "Livre";
    }
  }
}

function finishAimRound() {
  aimState.phase = "finished";
  playAimSound("finish");

  const m = aimSettings.mode;
  const cfg = AIM_MODES[m];
  const durKey = cfg.timed ? String(aimSettings.duration) : "30";

  let accPct = 0;
  if (m === "track") {
    accPct = aimState.trackTotalTime > 0 ? Math.round((aimState.trackHitTime / aimState.trackTotalTime) * 100) : 0;
  } else {
    const total = aimState.hits + aimState.misses;
    accPct = total > 0 ? Math.round((aimState.hits / total) * 100) : 0;
  }
  const avgRt = aimState.reactionTimes.length
    ? Math.round(aimState.reactionTimes.reduce((a, b) => a + b, 0) / aimState.reactionTimes.length)
    : null;

  const rank = computeAimRank(m, aimState.score, aimSettings.duration);

  // Persist stats & achievements
  const stats = loadAimStats();
  if (!stats.best[m]) stats.best[m] = {};
  const prevBest = stats.best[m][durKey] || 0;
  const isNewRecord = aimState.score > prevBest && aimState.score > 0;
  if (isNewRecord) stats.best[m][durKey] = aimState.score;

  // Unlock all ranks up to achieved tier
  for (let t = 1; t <= rank.tier; t++) {
    stats.unlocked[`${m}:${t}`] = true;
  }

  stats.recent.unshift({
    mode: m,
    modeName: cfg.name,
    score: aimState.score,
    hits: aimState.hits,
    acc: accPct,
    rt: avgRt,
    rankName: rank.name,
    ranked: isAimRankedConfig(),
    duration: cfg.timed ? `${aimSettings.duration}s` : (m === "flick" ? "20 alvos" : `${Math.round(aimState.elapsedSec)}s`),
    ts: new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" }),
  });
  if (stats.recent.length > 20) stats.recent.length = 20;
  saveAimStats(stats);

  // Fill result overlay
  const resMode = document.getElementById("aim-res-mode-badge");
  const resRank = document.getElementById("aim-res-rank-badge");
  const resRec = document.getElementById("aim-res-record-badge");
  const resScore = document.getElementById("aim-res-score");
  const resSub = document.getElementById("aim-res-sub");
  const resHits = document.getElementById("aim-res-hits");
  const resAcc = document.getElementById("aim-res-acc");
  const resRt = document.getElementById("aim-res-rt");

  if (resMode) resMode.textContent = cfg.name;
  if (resRank) {
    resRank.textContent = rank.name;
    resRank.className = `badge ${rank.cls}`;
  }
  if (resRec) resRec.style.display = isNewRecord ? "inline-flex" : "none";
  if (resScore) resScore.textContent = `${aimState.score} pts`;
  if (resSub) resSub.textContent = isAimRankedConfig() ? "Partida ranqueada salva nos recordes" : "Partida personalizada salva no histórico";
  if (resHits) resHits.textContent = String(aimState.hits);
  if (resAcc) resAcc.textContent = `${accPct}%`;
  if (resRt) resRt.textContent = avgRt === null ? "-- ms" : `${avgRt} ms`;

  // Compute and display Sensitivity Recommendation based on overshoot/undershoot telemetry
  const rec = computeSensitivityRecommendation(m, accPct, avgRt);
  renderSensitivityRecommendation(rec);

  const overlay = document.getElementById("aim-result-overlay");
  if (overlay) overlay.hidden = false;

  updateAimHud();
  renderAimProgressionUi();
}

let lastSensRecommendation = null;

function computeSensitivityRecommendation(mode, accPct, avgRt) {
  const srcGameEl = document.getElementById("edpi-source-game");
  const sensEl = document.getElementById("edpi-sens-input");
  const dpiEl = document.getElementById("edpi-dpi-input");
  const srcId = (srcGameEl && srcGameEl.value) || "valorant";
  const srcGame = EDPI_GAMES.find(g => g.id === srcId) || EDPI_GAMES[1];
  const curSens = Math.max(0.001, parseFloat(sensEl && sensEl.value) || 0.35);
  const dpi = Math.max(50, parseFloat(dpiEl && dpiEl.value) || 800);

  const samples = aimState.vectorSamples || [];
  let deltaPct = 0;
  let title = "Sensibilidade bem calibrada";
  let desc = "";
  let badgeCls = "badge-green";

  if (mode === "track") {
    if (accPct >= 72) {
      deltaPct = 0;
      title = "Rastreio muito estável";
      desc = `Acompanhamento de ${accPct}%. Sua sensibilidade atual está bem equilibrada para rastrear alvos em movimento.`;
    } else if (accPct >= 50) {
      deltaPct = -6;
      title = "Leve ajuste sugerido para Tracking";
      desc = `Tracking em ${accPct}%. Reduzir cerca de 6% costuma suavizar a mira ao acompanhar alvos que trocam de direção.`;
      badgeCls = "badge-cyan";
    } else {
      deltaPct = -12;
      title = "Sensibilidade provavelmente alta para Tracking";
      desc = `Tracking em ${accPct}%. Reduzir ~12% dá mais controle fino em movimentos contínuos.`;
      badgeCls = "badge-amber";
    }
  } else if (samples.length < 5) {
    return null;
  } else {
    let overCnt = 0;
    let underCnt = 0;
    let sumRatio = 0;
    let sumAlong = 0;
    let sumLat = 0;

    samples.forEach(s => {
      sumRatio += s.ratio;
      sumAlong += s.alongErrPx;
      sumLat += s.latErrPx;
      const deadband = s.hit ? Math.max(4, s.r * 0.2) : 2;
      if (s.alongErrPx > deadband) overCnt += 1;
      else if (s.alongErrPx < -deadband) underCnt += 1;
    });

    const n = samples.length;
    const avgRatio = sumRatio / n;
    const meanAlong = sumAlong / n;
    const meanLat = sumLat / n;
    const dirTotal = overCnt + underCnt;
    const overPct = dirTotal > 0 ? Math.round((overCnt / dirTotal) * 100) : 50;
    const underPct = dirTotal > 0 ? 100 - overPct : 50;

    if ((dirTotal >= 3 && overPct >= 58 && meanAlong > 2.5) || avgRatio > 1.035) {
      const mag = Math.min(18, Math.max(5, Math.round(Math.abs(avgRatio - 1.0) * 140) || 7));
      deltaPct = -mag;
      title = "Passando do alvo (Overshoot)";
      desc = `${overPct}% dos desvios passaram do centro (${accPct}% de precisão). Reduzir ~${mag}% ajuda a frear a mira com mais firmeza.`;
      badgeCls = "badge-amber";
    } else if ((dirTotal >= 3 && underPct >= 58 && meanAlong < -2.5) || avgRatio < 0.965) {
      const mag = Math.min(18, Math.max(5, Math.round(Math.abs(1.0 - avgRatio) * 140) || 7));
      deltaPct = mag;
      title = "Parando antes do alvo (Undershoot)";
      desc = `${underPct}% dos desvios pararam antes do centro (${accPct}% de precisão). Aumentar ~${mag}% facilita alcançar o alvo sem arrastar demais.`;
      badgeCls = "badge-cyan";
    } else if (accPct < 80 || meanLat > 15) {
      deltaPct = -7;
      title = "Micro-ajuste instável";
      desc = `Precisão de ${accPct}% com dispersão lateral média de ${Math.round(meanLat)} px (Overshoot ${overPct}% / Undershoot ${underPct}%). Reduzir ~7% aumenta a estabilidade.`;
      badgeCls = "badge-amber";
    } else {
      deltaPct = 0;
      title = "Sensibilidade bem calibrada";
      desc = `Excelente equilíbrio (Overshoot ${overPct}% · Undershoot ${underPct}% · ${accPct}% de precisão${avgRt ? ` · ${avgRt} ms` : ""}). Mantenha como está.`;
      badgeCls = "badge-green";
    }
  }

  const rawSuggested = Math.max(0.01, curSens * (1 + deltaPct / 100));
  const suggestedStr = rawSuggested.toFixed(srcGame.decimals);
  const curStr = curSens.toFixed(srcGame.decimals);
  const newCm360 = (360 / Math.max(0.0001, dpi * rawSuggested * srcGame.yaw)) * 2.54;

  return {
    gameId: srcGame.id,
    gameName: srcGame.name,
    suffix: srcGame.suffix,
    curStr,
    suggestedStr,
    deltaPct,
    newCm360,
    title,
    desc,
    badgeCls,
    modeName: (AIM_MODES[mode] || AIM_MODES.precision).name,
  };
}

function renderSensitivityRecommendation(rec) {
  lastSensRecommendation = rec;
  const ovBox = document.getElementById("aim-res-sens-box");
  const cardBar = document.getElementById("edpi-suggestion-bar");

  if (!rec) {
    if (ovBox) ovBox.hidden = true;
    return;
  }

  const deltaLabel = rec.deltaPct === 0 ? "Ideal (0%)" : `${rec.deltaPct > 0 ? "+" : ""}${rec.deltaPct}%`;
  const valSummary = rec.deltaPct === 0
    ? `${rec.gameName}: manter ${rec.curStr}${rec.suffix} (${rec.newCm360.toFixed(1)} cm/360°)`
    : `${rec.gameName}: ${rec.curStr}${rec.suffix} → ${rec.suggestedStr}${rec.suffix} (${rec.newCm360.toFixed(1)} cm/360°)`;

  if (ovBox) {
    ovBox.hidden = false;
    const tEl = document.getElementById("aim-res-sens-title");
    const dEl = document.getElementById("aim-res-sens-delta");
    const descEl = document.getElementById("aim-res-sens-desc");
    const vEl = document.getElementById("aim-res-sens-val");
    const btnEl = document.getElementById("btn-apply-sens-overlay");
    if (tEl) tEl.textContent = rec.title;
    if (dEl) {
      dEl.textContent = deltaLabel;
      dEl.className = `badge ${rec.badgeCls}`;
    }
    if (descEl) descEl.textContent = rec.desc;
    if (vEl) vEl.textContent = valSummary;
    if (btnEl) btnEl.style.display = rec.deltaPct === 0 ? "none" : "inline-flex";
  }

  if (cardBar) {
    cardBar.hidden = false;
    const ct = document.getElementById("edpi-sug-title");
    const cd = document.getElementById("edpi-sug-desc");
    const cv = document.getElementById("edpi-sug-val");
    const cbtn = document.getElementById("btn-apply-sens-card");
    if (ct) ct.textContent = `Sugestão (${rec.modeName}): ${rec.title}`;
    if (cd) cd.textContent = rec.desc;
    if (cv) cv.textContent = valSummary;
    if (cbtn) cbtn.style.display = rec.deltaPct === 0 ? "none" : "inline-flex";
  }
}

function applyRecommendedSens() {
  if (!lastSensRecommendation) return;
  const sensEl = document.getElementById("edpi-sens-input");
  const gameEl = document.getElementById("edpi-source-game");
  if (gameEl) gameEl.value = lastSensRecommendation.gameId;
  if (sensEl) sensEl.value = lastSensRecommendation.suggestedStr;
  recalcEdpiConverter();
  goTo("sensibilidade");
  showToast(
    `Sensibilidade ${lastSensRecommendation.suggestedStr} aplicada no conversor.`,
    "success"
  );
}

function peekAimHeatmap() {
  aimState.phase = "heatmap";
  const overlay = document.getElementById("aim-result-overlay");
  if (overlay) overlay.hidden = true;
  const hint = document.getElementById("aim-banner-hint");
  if (hint) {
    hint.style.display = "block";
    hint.textContent = "Mapa de cliques: verde é acerto e vermelho é erro. Clique na arena para voltar.";
  }
}

// ---------------- PROGRESSION UI (RECORDS, RECENT, ACHIEVEMENTS) ----------------
function renderAimProgressionUi() {
  const stats = loadAimStats();
  const m = aimSettings.mode;
  const cfg = AIM_MODES[m];
  const modeBest = stats.best[m] || {};

  const pbTitle = document.getElementById("aim-pb-mode-title");
  if (pbTitle) pbTitle.textContent = `${cfg.name}`;

  const best15 = modeBest["15"] || 0;
  const best30 = modeBest["30"] || 0;
  const best60 = modeBest["60"] || 0;

  const pb15 = document.getElementById("aim-pb-15");
  const pb30 = document.getElementById("aim-pb-30");
  const pb60 = document.getElementById("aim-pb-60");
  if (pb15) pb15.textContent = cfg.timed ? (best15 ? `${best15} pts` : "--") : "N/A";
  if (pb30) pb30.textContent = best30 ? `${best30} pts` : "--";
  if (pb60) pb60.textContent = cfg.timed ? (best60 ? `${best60} pts` : "--") : "N/A";

  const bestRankScore = Math.max(best30, cfg.timed ? Math.round(best15 * 2) : 0, cfg.timed ? Math.round(best60 * 0.5) : 0);
  const rank = computeAimRank(m, bestRankScore, 30);
  const pbRank = document.getElementById("aim-pb-rank");
  if (pbRank) {
    pbRank.textContent = rank.name;
    pbRank.className = `badge ${rank.cls}`;
  }

  const thEl = document.getElementById("aim-rank-thresholds");
  if (thEl) {
    const [r1, r2, r3, r4] = cfg.ranks;
    thEl.textContent = `Patentes (30s): Iniciante ${r1}+, Habilidoso ${r2}+, Perito ${r3}+, Mestre ${r4}+`;
  }

  // Recent 20 list
  const recentEl = document.getElementById("aim-recent-list");
  if (recentEl) {
    if (!stats.recent.length) {
      recentEl.innerHTML = `<div style="font-size:12px; color:var(--ink-3); text-align:center; padding:18px 0;">Nenhum teste recente ainda.</div>`;
    } else {
      recentEl.innerHTML = stats.recent.map(r => `
        <div class="aim-recent-row">
          <div>
            <strong>${escapeHtml(r.modeName)}</strong>
            <span style="color:var(--ink-3); font-size:11px; margin-left:6px;">${escapeHtml(r.duration)} · ${escapeHtml(r.ts)}</span>
          </div>
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="color:var(--cyan); font-weight:700;">${r.acc}%</span>
            <strong style="color:var(--lime);">${r.score} pts</strong>
          </div>
        </div>
      `).join("");
    }
  }

  // Achievements matrix (6 modes x 4 tiers = 24)
  const achGrid = document.getElementById("aim-ach-grid");
  const achSum = document.getElementById("aim-ach-summary");
  const modeKeys = Object.keys(AIM_MODES);
  let unlockedCount = 0;
  const totalAch = modeKeys.length * 4;
  const pills = [];

  modeKeys.forEach(mk => {
    const label = AIM_MODES[mk].name.split(" ")[0];
    for (let t = 1; t <= 4; t++) {
      const ok = Boolean(stats.unlocked[`${mk}:${t}`]);
      if (ok) unlockedCount += 1;
      pills.push(`
        <div class="aim-ach-pill ${ok ? "unlocked" : ""}">
          <span>${escapeHtml(label)} · <b>${escapeHtml(AIM_RANK_NAMES[t])}</b></span>
          <span>${ok ? "Feita" : "Falta"}</span>
        </div>
      `);
    }
  });
  if (achSum) achSum.textContent = `${unlockedCount} / ${totalAch} desbloqueadas`;
  if (achGrid) achGrid.innerHTML = pills.join("");
}

function clearAimModeRecords() {
  const stats = loadAimStats();
  delete stats.best[aimSettings.mode];
  saveAimStats(stats);
  renderAimProgressionUi();
  showToast(`Recordes de ${AIM_MODES[aimSettings.mode].name} limpos.`, "info");
}

// ---------------- eDPI CALCULATOR & FPS SENSITIVITY CONVERTER ----------------
// Yaw (degrees per count) for hipfire parity across FPS titles
const EDPI_GAMES = [
  { id: "cs2", name: "Counter-Strike 2", yaw: 0.022, decimals: 2, suffix: "" },
  { id: "valorant", name: "Valorant", yaw: 0.07, decimals: 3, suffix: "" },
  { id: "apex", name: "Apex Legends", yaw: 0.022, decimals: 2, suffix: "" },
  { id: "fortnite", name: "Fortnite (%)", yaw: 0.005555, decimals: 1, suffix: "%" },
  { id: "r6", name: "Rainbow Six Siege", yaw: 0.005729578, decimals: 1, suffix: "" },
];

function recalcEdpiConverter() {
  const srcGameEl = document.getElementById("edpi-source-game");
  const sensEl = document.getElementById("edpi-sens-input");
  const dpiEl = document.getElementById("edpi-dpi-input");
  const targetDpiEl = document.getElementById("edpi-target-dpi");
  const listEl = document.getElementById("edpi-games-list");
  if (!srcGameEl || !sensEl || !dpiEl || !listEl) return;

  const srcId = srcGameEl.value || "valorant";
  const srcGame = EDPI_GAMES.find(g => g.id === srcId) || EDPI_GAMES[1];
  const sens = Math.max(0.001, parseFloat(sensEl.value) || 0.35);
  const dpi = Math.max(50, parseFloat(dpiEl.value) || 800);
  const targetDpiRaw = targetDpiEl ? parseFloat(targetDpiEl.value) : NaN;
  const targetDpi = Number.isFinite(targetDpiRaw) && targetDpiRaw >= 50 ? targetDpiRaw : dpi;

  const edpi = Math.round(dpi * sens);
  const degPerInch = dpi * sens * srcGame.yaw;
  const in360 = 360 / Math.max(0.0001, degPerInch);
  const cm360 = in360 * 2.54;

  const edpiOut = document.getElementById("edpi-val-out");
  const cmOut = document.getElementById("edpi-cm360-out");
  const inOut = document.getElementById("edpi-in360-out");
  const profBadge = document.getElementById("edpi-profile-badge");

  if (edpiOut) edpiOut.textContent = String(edpi);
  if (cmOut) cmOut.textContent = `${cm360.toFixed(1)} cm`;
  if (inOut) inOut.textContent = `${in360.toFixed(1)}"`;

  if (profBadge) {
    if (cm360 > 45) {
      profBadge.textContent = "Baixa (Precisão)";
      profBadge.className = "badge badge-cyan";
    } else if (cm360 >= 25) {
      profBadge.textContent = "Equilibrada (Pro)";
      profBadge.className = "badge badge-green";
    } else {
      profBadge.textContent = "Alta (Ágil)";
      profBadge.className = "badge badge-amber";
    }
  }

  listEl.innerHTML = EDPI_GAMES.map(g => {
    const convSens = (sens * (srcGame.yaw / g.yaw)) * (dpi / targetDpi);
    const formatted = convSens.toFixed(g.decimals);
    const isSrc = g.id === srcId && targetDpi === dpi;
    return `
      <div class="edpi-game-chip ${isSrc ? "source-game" : ""}" data-copy-sens="${escapeHtml(formatted)}" data-copy-game="${escapeHtml(g.name)}" title="Clique para copiar">
        <div>
          <div class="edpi-game-name">${escapeHtml(g.name)}</div>
          <div class="edpi-game-val">${escapeHtml(formatted)}${escapeHtml(g.suffix)}</div>
        </div>
        <span style="font-size:11px; color:var(--ink-3);">Copiar</span>
      </div>
    `;
  }).join("");

  listEl.querySelectorAll(".edpi-game-chip").forEach(chip => {
    chip.addEventListener("click", () => {
      const val = chip.getAttribute("data-copy-sens") || "";
      const game = chip.getAttribute("data-copy-game") || "";
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(val).then(() => {
          showToast(`Sensibilidade de ${game} (${val}) copiada.`, "success");
        }).catch(() => {
          showToast(`Sensibilidade de ${game}: ${val}`, "info");
        });
      } else {
        showToast(`Sensibilidade de ${game}: ${val}`, "info");
      }
    });
  });
}
