// ================= LIVE GAMER HUB & TELEMETRY =================
let isGamerTelemetryPolling = false;
const fpsWaveHistory = [];

function drawGamerFrametimeWave(ftMs, active) {
  const canvas = document.getElementById("fpsFrametimeCanvas");
  if (!canvas) return;
  const c = setupCanvas(canvas);
  if (!c) return;
  const { ctx, w, h } = c;
  ctx.clearRect(0, 0, w, h);

  // Subtle flat guide line when waiting
  if (!active || fpsWaveHistory.length < 2) {
    ctx.strokeStyle = "rgba(56, 189, 248, 0.22)";
    ctx.lineWidth = 1.5;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(4, h * 0.65);
    ctx.lineTo(w - 4, h * 0.65);
    ctx.stroke();
    ctx.setLineDash([]);
    return;
  }

  const maxMs = Math.max(33, ...fpsWaveHistory) * 1.15;
  const pts = fpsWaveHistory.map((v, i) => ({
    x: (i / Math.max(1, fpsWaveHistory.length - 1)) * (w - 8) + 4,
    y: h - 5 - (Math.min(maxMs, Math.max(0, v)) / maxMs) * (h - 10)
  }));

  ctx.beginPath();
  ctx.moveTo(pts[0].x, pts[0].y);
  for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y);
  ctx.strokeStyle = cssVar("--lime") || "#9BE22D";
  ctx.lineWidth = 2;
  ctx.lineJoin = "round";
  ctx.stroke();

  ctx.lineTo(pts[pts.length - 1].x, h);
  ctx.lineTo(pts[0].x, h);
  ctx.closePath();
  const grad = ctx.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, "rgba(155, 226, 45, 0.25)");
  grad.addColorStop(1, "rgba(155, 226, 45, 0)");
  ctx.fillStyle = grad;
  ctx.fill();
}

async function pollGamerTelemetry() {
  if (isGamerTelemetryPolling) return;
  isGamerTelemetryPolling = true;
  try {
    const res = await fetch("/api/game-monitor/telemetry");
    if (!res.ok) return;
    const data = await res.json();

    // Real FPS of the running game, read with PresentMon (see core/fps_capture.py)
    const game = data.game || {};
    const fpsOk = game.active && game.fps_status === "running" && game.fps_current;
    const needsAdmin = Boolean(game.active && game.fps_status === "needs_admin");
    document.querySelector(".fps-now").classList.toggle("idle", !fpsOk);
    setText("gamer-fps-display", fpsOk ? game.fps_current : "--");
    setText("game-active-title", game.active ? `FPS em ${game.name}` : "Nenhum jogo aberto");
    setText("gamer-frametime-detail", fpsOk
      ? `Cada quadro leva ${fmtNum(game.frame_time_ms)} ms. Picos na linha são travadas curtas.`
      : game.active ? (game.fps_message || "Medindo o jogo.") : "O tempo de cada quadro aparece aqui.");
    setText("game-active-desc", !game.active
      ? "Abra um jogo e o PulsePC detecta sozinho."
      : [
          game.exe_name,
          game.game_cpu_percent != null ? `${game.game_cpu_percent}% do processador` : "",
          game.game_ram_mb != null ? `${fmtInt(game.game_ram_mb)} MB de memória` : ""
        ].filter(Boolean).join(", "));
    const low = fpsOk && game.fps_1pct_low;
    const lowTag = document.getElementById("gamer-stability-tag");
    lowTag.hidden = !low;
    lowTag.textContent = low ? `Nos piores momentos, ${game.fps_1pct_low} FPS` : "";
    lowTag.className = `tag ${low && game.fps_1pct_low >= 55 ? "ok" : "warn"}`;
    document.getElementById("btn-fps-admin").style.display = needsAdmin ? "" : "none";

    if (fpsOk && game.frame_time_ms) {
      fpsWaveHistory.push(Number(game.frame_time_ms) || 16.6);
      if (fpsWaveHistory.length > 42) fpsWaveHistory.shift();
    } else if (!game.active) {
      fpsWaveHistory.length = 0;
    }
    drawGamerFrametimeWave(game.frame_time_ms, Boolean(fpsOk));

    // Hardware
    const hw = data.hardware || {};
    const gb = (mb) => fmtNum((mb || 0) / 1024);
    setText("gamer-gpu-load-display", hw.gpu_load != null ? `${hw.gpu_load}%` : "--");
    setBar("gamer-gpu-bar", hw.gpu_load);
    setText("gamer-gpu-detail", hw.gpu_temp != null ? `${hw.gpu_temp} °C` : "Sem sensor de temperatura");
    document.getElementById("gamer-gpu-detail").title = hw.gpu_name || "";
    setText("gamer-vram-pct", hw.vram_total_mb ? `${Math.round(hw.vram_percent || 0)}%` : "--");
    setBar("gamer-vram-bar", hw.vram_percent, usageTone(hw.vram_percent || 0, 90, 97));
    setText("gamer-vram-detail", hw.vram_total_mb ? `${gb(hw.vram_used_mb)} de ${gb(hw.vram_total_mb)} GB` : "Sem leitura");
    setText("gamer-cpu-load-display", `${Math.round(hw.cpu_load || 0)}%`);
    setBar("gamer-cpu-bar", hw.cpu_load, usageTone(hw.cpu_load || 0, 75, 90));
    setText("gamer-cpu-detail", [
      hw.cpu_freq_mhz ? `${fmtNum(hw.cpu_freq_mhz, 0)} MHz` : "",
      hw.board_temp != null ? `placa-mãe a ${hw.board_temp} °C` : ""
    ].filter(Boolean).join(", ") || "Sem leitura");
    setText("gamer-ram-pct", `${Math.round(hw.ram_percent || 0)}%`);
    setBar("gamer-ram-bar", hw.ram_percent, usageTone(hw.ram_percent || 0, 78, 90));
    setText("gamer-ram-detail", `${fmtNum(hw.ram_used_gb || 0)} de ${fmtNum(hw.ram_total_gb || 0)} GB`);

    // Ping
    const ping = data.ping || {};
    [["valve", ping.valve_sp], ["aws", ping.aws_sp], ["cf", ping.cloudflare]].forEach(([id, ms]) => {
      setText(`ping-${id}-val`, ms ? `${ms} ms` : ping.checked ? "Sem resposta" : "Medindo");
      document.getElementById(`ping-${id}-dot`).className = ms ? (ms < 60 ? "ok" : ms < 100 ? "warn" : "bad") : ping.checked ? "bad" : "";
    });

    document.getElementById("toggle-hud").checked = Boolean(data.hud_active);
  } catch (e) {
    // Ignore transient polling errors
  } finally {
    isGamerTelemetryPolling = false;
  }
}

async function toggleFloatingGamerHUD() {
  const toggle = document.getElementById("toggle-hud");
  toggle.disabled = true;
  try {
    const res = await fetch("/api/game-monitor/overlay/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" }
    });
    const data = await res.json();
    toggle.checked = Boolean(data.hud_active);
    showToast(data.hud_active ? "Barra de FPS ligada. Arraste para onde preferir." : "Barra de FPS desligada.", data.hud_active ? "success" : "info");
  } catch (e) {
    toggle.checked = !toggle.checked;
    showToast("Não foi possível mudar a barra de FPS.", "error");
  } finally {
    toggle.disabled = false;
  }
}

async function optimizeActiveGameNow() {
  const btn = document.getElementById("btn-game-turbo-boost");
  if (btn) btn.disabled = true;
  try {
    const res = await fetch("/api/game-monitor/optimize", {
      method: "POST",
      headers: { "Content-Type": "application/json" }
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.message || "PC preparado para o jogo.", "success");
      await pollGamerTelemetry();
      await pollMetrics();
      await loadHistoryStats();
    } else {
      showToast(data.message || "Nenhum jogo aberto para preparar.", "info");
    }
  } catch (e) {
    showToast("Não foi possível preparar o jogo.", "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function loadGamerTweaks() {
  try {
    const res = await fetch("/api/game-monitor/tweaks");
    if (!res.ok) return;
    const data = await res.json();
    const chkMouse = document.getElementById("tweak-mouse-raw");
    if (chkMouse && data.mouse_raw_input !== undefined) {
      chkMouse.checked = data.mouse_raw_input;
    }
  } catch (e) {}
}

async function toggleMouseRawInput(checked) {
  try {
    const res = await fetch("/api/game-monitor/tweaks/mouse-raw", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enable: checked })
    });
    const data = await res.json();
    if (data.success) {
      showToast(checked ? "Aceleração do mouse desligada." : "Aceleração padrão do Windows restaurada.", "info");
    } else {
      showToast("Não foi possível alterar a aceleração do mouse.", "error");
    }
  } catch (e) {
    showToast("Erro ao configurar precisão do mouse.", "error");
  }
}

// ================= GAMES: ESTIMATED FPS =================
const gamesState = { loaded: false, data: null, resolution: "1080p", preset: "high", seq: 0 };

function fillHwSelect(select, items, detectedKey, detectedName) {
  const groups = {};
  items.forEach(it => (groups[it.group] = groups[it.group] || []).push(it));
  let html = detectedKey ? "" : `<option value="">Não reconhecido: ${escapeHtml(detectedName || "--")}</option>`;
  // Highest-scoring models first inside each vendor
  Object.keys(groups).forEach(g => {
    html += `<optgroup label="${escapeHtml(g)}">` +
      groups[g].slice().reverse().map(it => `<option value="${escapeHtml(it.key)}">${escapeHtml(it.label)}</option>`).join("") +
      `</optgroup>`;
  });
  select.innerHTML = html;
  select.value = detectedKey || "";
}

async function loadGames() {
  if (!gamesState.loaded) {
    document.getElementById("games-grid").innerHTML =
      loadingHtml("Lendo as peças do PC");
    try {
      const res = await fetch("/api/games/catalog");
      const cat = await res.json();
      const hw = cat.detected;
      fillHwSelect(document.getElementById("games-gpu"), cat.gpus, hw.gpu.key, hw.gpu.name);
      fillHwSelect(document.getElementById("games-cpu"), cat.cpus, hw.cpu.key, hw.cpu.name);
      document.getElementById("games-gpu-detected").textContent = `Detectada: ${hw.gpu.name || "--"}`;
      document.getElementById("games-cpu-detected").textContent = `Detectado: ${hw.cpu.name || "--"}`;
      const ramSel = document.getElementById("games-ram");
      const ramOpts = [...ramSel.options].map(o => Number(o.value));
      ramSel.value = String(ramOpts.reduce((best, v) => Math.abs(v - hw.ram_gb) < Math.abs(best - hw.ram_gb) ? v : best, ramOpts[0]));
      document.getElementById("games-ram-detected").textContent = `Detectada: ${hw.ram_gb} GB`;
      gamesState.loaded = true;
    } catch (e) {
      document.getElementById("games-grid").innerHTML = "";
      showToast("Não foi possível ler o hardware para estimar o FPS.", "error");
      return;
    }
  }
  await estimateGames();
}

async function estimateGames() {
  const seq = ++gamesState.seq;
  try {
    const res = await fetch("/api/games/estimate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        gpu: document.getElementById("games-gpu").value || null,
        cpu: document.getElementById("games-cpu").value || null,
        ram_gb: Number(document.getElementById("games-ram").value) || null,
        resolution: gamesState.resolution,
        preset: gamesState.preset
      })
    });
    const data = await res.json();
    if (seq !== gamesState.seq) return; // a newer choice already replaced this one
    gamesState.data = data;
    renderGames();
  } catch (e) {
    showToast("Erro ao estimar o FPS dos jogos.", "error");
  }
}

function renderGames() {
  const data = gamesState.data;
  const grid = document.getElementById("games-grid");
  const warn = document.getElementById("games-warning");
  if (!data) return;

  if (!data.ok) {
    warn.innerHTML = `<span>${escapeHtml(data.message)}</span>`;
    warn.hidden = false;
    grid.innerHTML = "";
    return;
  }
  if (data.cpu_unknown) {
    warn.innerHTML = `<span>Não reconhecemos o processador, então usamos um desempenho médio. Escolha o modelo mais próximo na lista para uma estimativa melhor.</span>`;
    warn.hidden = false;
  } else {
    warn.hidden = true;
  }

  const q = (document.getElementById("games-search").value || "").toLowerCase();
  const games = data.games.filter(g => !q || g.name.toLowerCase().includes(q) || g.genre.toLowerCase().includes(q));
  if (!games.length) {
    grid.innerHTML = emptyHtml("Nenhum jogo encontrado", `Nada na lista com "${escapeHtml(q)}".`);
    return;
  }

  const tones = { great: "ok", ok: "ok", warn: "warn", bad: "bad" };
  grid.innerHTML = games.map(g => {
    const range = g.fps_low === g.fps_high ? `Travado em ${g.fps} FPS` : `Entre ${g.fps_low} e ${g.fps_high} FPS`;
    const limit = g.bottleneck === "gpu" ? ", limitado pela placa de vídeo"
      : g.bottleneck === "cpu" ? ", limitado pelo processador" : "";
    return rowHtml({
      title: escapeHtml(g.name),
      desc: [`${range}${limit}`, ...g.notes.map(escapeHtml)].join(". "),
      right: `<span class="tag ${tones[g.tone] || ""}">${escapeHtml(g.label)}</span><span class="v">${g.fps} FPS</span>`
    });
  }).join("");
}

["games-res", "games-preset"].forEach(groupId => {
  document.getElementById(groupId).addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    document.querySelectorAll(`#${groupId} .seg-btn`).forEach(b => b.classList.toggle("active", b === btn));
    if (groupId === "games-res") gamesState.resolution = btn.dataset.v;
    else gamesState.preset = btn.dataset.v;
    estimateGames();
  });
});

