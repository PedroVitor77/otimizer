// ================= OPTIMIZER & TURBO MODULE =================
async function optimizeRamNow() {
  const btn = document.getElementById("btn-opt-ram");
  if (btn) btn.disabled = true;
  try {
    const res = await fetch("/api/optimizer/ram", { method: "POST" });
    const data = await res.json();
    const resEl = document.getElementById("opt-ram-result");
    if (resEl) {
      resEl.textContent = `${data.freed_formatted} liberados. O uso foi de ${data.percent_before}% para ${data.percent_after}%.`;
    }
    showToast(`${data.freed_formatted} de memória liberados.`, "success");
    await pollMetrics();
    await loadHistoryStats();
  } catch (e) {
    showToast("Erro ao otimizar Memória RAM.", "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function purgeStandbyNow() {
  const btn = document.getElementById("btn-opt-standby");
  if (btn) btn.disabled = true;
  try {
    const res = await fetch("/api/optimizer/standby", { method: "POST" });
    const data = await res.json();
    const resEl = document.getElementById("opt-ram-result");
    if (resEl) resEl.textContent = data.message;
    showToast(data.message, data.purged_kernel_standby ? "success" : "info");
    await pollMetrics();
    await loadHistoryStats();
  } catch (e) {
    showToast("Erro ao limpar Standby List.", "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

let _boosterPollingInFlight = false;

// ================= GAME BOOSTER MODULE =================
async function pollGameBoosterStatus() {
  if (_boosterPollingInFlight) return;
  _boosterPollingInFlight = true;
  try {
    const res = await fetch("/api/game-booster/status");
    const data = await res.json();

    document.getElementById("toggle-game-booster").checked = data.enabled;
    const details = document.getElementById("booster-active-details");
    const g = data.active_game;
    details.classList.toggle("ok", Boolean(g));
    if (g) {
      details.textContent = [
        `${g.name} em jogo`,
        g.elevated_priority ? "prioridade alta" : "prioridade não alterada, o Windows recusou",
        g.switched_power ? "plano de alto desempenho" : "plano de energia mantido",
        `${data.throttled_apps_count || 0} apps desacelerados`
      ].join(", ") + ".";
    } else {
      details.textContent = data.enabled && data.last_session
        ? `Último jogo: ${data.last_session.name}, fechado às ${data.last_session.ended_at}.` : "";
    }
  } catch (e) {}
  finally {
    _boosterPollingInFlight = false;
  }
}

async function toggleGameBooster(enabled) {
  try {
    const res = await fetch("/api/game-booster/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled })
    });
    const data = await res.json();
    showToast(enabled ? "O PulsePC vai preparar o PC quando um jogo abrir." : "O PC não muda mais quando um jogo abre.", "info");
    await pollGameBoosterStatus();
  } catch (e) {
    showToast("Erro ao alterar modo do Game Booster.", "error");
  }
}

async function openBoostProcessModal() {
  const modal = document.getElementById("boost-modal-backdrop");
  const list = document.getElementById("boost-candidates-list");
  if (!modal || !list) return;

  list.innerHTML = loadingHtml("Vendo o que está aberto");
  modal.hidden = false;

  try {
    const res = await fetch("/api/game-booster/running-candidates");
    const data = await res.json();
    const candidates = data.candidates || [];
    if (candidates.length === 0) {
      list.innerHTML = emptyHtml("Nenhum jogo ou programa pesado aberto", "Abra o jogo e volte aqui.");
      return;
    }
    list.innerHTML = candidates.map(c => rowHtml({
      title: escapeHtml(c.name),
      desc: `${escapeHtml(c.exe_name)}, ${fmtInt(c.ram_mb)} MB de memória`,
      right: `${c.is_known_game ? '<span class="tag ok">Jogo</span>' : ""}<button class="btn btn-boost-candidate" data-pid="${Number(c.pid)}" data-name="${escapeHtml(c.name)}">Preparar</button>`
    })).join("");
    list.querySelectorAll(".btn-boost-candidate").forEach(btn => {
      btn.addEventListener("click", () => {
        boostProcessNow(Number(btn.dataset.pid), btn.dataset.name || "");
      });
    });
  } catch (e) {
    list.innerHTML = emptyHtml("Não foi possível ler os programas abertos", "Feche esta janela e tente de novo.");
  }
}

function closeBoostProcessModal() {
  const modal = document.getElementById("boost-modal-backdrop");
  if (modal) modal.hidden = true;
}

async function boostProcessNow(pid, title) {
  closeBoostProcessModal();
  try {
    const res = await fetch("/api/game-booster/boost-now", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pid, title })
    });
    const data = await res.json();
    if (data.success) {
      const ok = data.game && data.game.elevated_priority;
      showToast(ok ? `Modo Turbo ativado para '${title}'.` : `Modo Turbo ativado para '${title}', mas o Windows não deixou mudar a prioridade dele.`, ok ? "success" : "info");
      await pollGameBoosterStatus();
      await pollMetrics();
      await loadHistoryStats();
      if (typeof pollGamerTelemetry === "function") {
        await pollGamerTelemetry();
      }
    } else {
      showToast(`Não foi possível otimizar: ${data.error || 'Erro'}`, "error");
    }
  } catch (e) {
    showToast("Erro ao otimizar processo.", "error");
  }
}

// ================= BENCHMARK MODULE (PulseScore 10s) =================
let benchmarkPollTimer = null;

async function loadBenchmarkData() {
  try {
    const res = await fetch("/api/benchmark/history");
    const data = await res.json();
    if (data.latest) {
      renderBenchmarkResults(data.latest, data.gain);
    }
  } catch (e) {}
}

function renderBenchmarkResults(result, gain) {
  if (!result) return;
  const pts = (n) => `${fmtInt(n)}<small>pontos</small>`;
  setText("bench-main-score", result.pulse_score ? fmtInt(result.pulse_score) : "--");
  if (result.timestamp) setText("bench-timestamp", `Último teste: ${result.timestamp}`);
  document.getElementById("bench-cpu-score").innerHTML = pts(result.cpu_score);
  setText("bench-cpu-sub", `${fmtNum((result.cpu_mbs || (result.cpu_ops_sec || 0) / 4) / 1024)} GB/s em SHA-256`);
  document.getElementById("bench-ram-score").innerHTML = pts(result.ram_score);
  setText("bench-ram-sub", `${fmtNum((result.ram_mbs || 0) / 1024)} GB/s de cópia`);
  document.getElementById("bench-disk-score").innerHTML = pts(result.disk_score);
  setText("bench-disk-sub", `Gravação a ${fmtNum(result.disk_write_mbs || 0, 0)} MB/s, leitura a ${fmtNum(result.disk_read_mbs || 0, 0)} MB/s`);

  const signed = gain ? `${gain.percent >= 0 ? "+" : ""}${fmtNum(gain.percent)}%` : "";
  setText("bench-gain", gain && gain.is_significant
    ? `${signed} em relação aos últimos ${gain.runs_compared} testes`
    : gain && gain.runs_compared >= 3
      ? `Variação de ${signed}: dentro do normal, sem mudança real`
      : "Teste salvo. São precisos 3 testes anteriores para comparar");
}

async function startPulseBenchmark() {
  const btn = document.getElementById("btn-start-benchmark");
  const progressWrap = document.getElementById("bench-progress-wrap");
  const progressBar = document.getElementById("bench-progress-bar");
  const stageTxt = document.getElementById("bench-stage-txt");
  const pctTxt = document.getElementById("bench-pct-txt");

  if (btn) btn.disabled = true;
  if (progressWrap) progressWrap.style.display = "block";
  if (progressBar) progressBar.style.width = "5%";
  if (pctTxt) pctTxt.textContent = "5%";
  if (stageTxt) stageTxt.textContent = "Iniciando teste de desempenho...";

  try {
    const res = await fetch("/api/benchmark/start", { method: "POST" });
    const startData = await res.json();
    if (!startData.success) {
      showToast(startData.message || "Erro ao iniciar benchmark.", "error");
      if (btn) btn.disabled = false;
      if (progressWrap) progressWrap.style.display = "none";
      return;
    }

    if (benchmarkPollTimer) clearInterval(benchmarkPollTimer);
    benchmarkPollTimer = setInterval(async () => {
      try {
        const sRes = await fetch("/api/benchmark/status");
        const st = await sRes.json();

        if (progressBar) progressBar.style.width = `${st.progress || 0}%`;
        if (pctTxt) pctTxt.textContent = `${st.progress || 0}%`;
        if (stageTxt) stageTxt.textContent = st.stage || "Executando teste...";

        if (st.status === "completed") {
          clearInterval(benchmarkPollTimer);
          renderBenchmarkResults(st.latest_result, st.gain);
          if (btn) btn.disabled = false;
          showToast(`Teste concluído: ${fmtInt(st.latest_result?.pulse_score)} pontos.`, "success");
          await loadHistoryStats();
          setTimeout(() => {
            if (progressWrap) progressWrap.style.display = "none";
          }, 3000);
        } else if (st.status === "error") {
          clearInterval(benchmarkPollTimer);
          if (btn) btn.disabled = false;
          showToast(`Erro no benchmark: ${st.error || 'Falha'}`, "error");
          if (progressWrap) progressWrap.style.display = "none";
        }
      } catch (err) {}
    }, 600);

  } catch (e) {
    showToast("Erro ao conectar com o serviço de benchmark.", "error");
    if (btn) btn.disabled = false;
    if (progressWrap) progressWrap.style.display = "none";
  }
}

async function activateTurboMode() {
  const btn = document.getElementById("btn-opt-turbo");
  if (btn) btn.disabled = true;
  try {
    const res = await fetch("/api/optimizer/turbo", { method: "POST" });
    const data = await res.json();
    const resEl = document.getElementById("opt-turbo-result");
    if (resEl) {
      resEl.textContent = `${data.power_plan ? `Plano ativo: ${data.power_plan}` : "O plano de energia não mudou"} | ${data.ram_freed_mb} MB de RAM liberados`;
    }
    showToast(data.power_plan
      ? `Plano '${data.power_plan}' ativo até você trocar, e ${data.ram_freed_mb} MB de RAM liberados.`
      : `${data.ram_freed_mb} MB de RAM liberados, mas o Windows não aceitou o plano de alto desempenho.`, data.power_plan ? "success" : "info");
    await loadPowerPlans();
    await pollMetrics();
    await loadHistoryStats();
  } catch (e) {
    showToast("Erro ao ativar Modo Turbo.", "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function optimizeNetworkNow() {
  const btn = document.getElementById("btn-opt-net");
  if (btn) btn.disabled = true;
  try {
    const res = await fetch("/api/optimizer/network", { method: "POST" });
    const data = await res.json();
    if (data.pings) {
      renderPings(data.pings);
    }
    showToast(data.dns_flushed ? "Cache DNS limpo e latência medida." : "O Windows não conseguiu limpar o cache DNS.", data.dns_flushed ? "success" : "error");
    await loadHistoryStats();
  } catch (e) {
    showToast("Erro ao otimizar rede.", "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderPings(pings) {
  [["ping-cf", pings.cloudflare_ms], ["ping-gg", pings.google_ms]].forEach(([id, ms]) => {
    const ok = ms !== null && ms !== undefined;
    setText(id, ok ? `${ms} ms` : "Sem resposta");
    document.getElementById(`${id}-net-dot`).className = !ok ? "bad" : ms < 60 ? "ok" : "warn";
  });
}

async function testPingOnly() {
  const btn = document.getElementById("btn-ping");
  btn.disabled = true;
  try {
    const res = await fetch("/api/optimizer/ping");
    renderPings(await res.json());
  } catch (e) {
  } finally {
    btn.disabled = false;
  }
}

async function loadPowerPlans() {
  try {
    const res = await fetch("/api/optimizer/power-plans");
    renderPowerPlans(await res.json());
  } catch (e) {}
}

function renderPowerPlans(data) {
  const sel = document.getElementById("power-plan-select");
  sel.innerHTML = (data.plans || []).map(p => `<option value="${escapeHtml(p.guid)}" ${p.active ? "selected" : ""}>${escapeHtml(p.name)}</option>`).join("")
    || "<option>O Windows não informou</option>";
  sel.disabled = !(data.plans || []).length;
}

async function setPowerPlan(guid) {
  try {
    const res = await fetch("/api/optimizer/power-plans", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ guid })
    });
    const data = await res.json();
    renderPowerPlans(data);
    showToast(data.message, data.success ? "success" : "error");
  } catch (e) {
    showToast("Não foi possível mudar o plano de energia.", "error");
    loadPowerPlans();
  }
}

async function loadWindowsTweaks() {
  try {
    const res = await fetch("/api/optimizer/tweaks");
    const data = await res.json();
    renderWindowsTweaks(data.tweaks || []);
  } catch (e) {}
}

function renderWindowsTweaks(tweaks) {
  document.getElementById("tweaks-list-container").innerHTML = tweaks.map(t => rowHtml({
    tag: "label",
    title: escapeHtml(t.title),
    desc: escapeHtml(t.description),
    right: `<input type="checkbox" class="sw" role="switch" ${t.optimized ? "checked" : ""} onchange="toggleTweak('${escapeHtml(t.id)}', this.checked)">`
  })).join("");
  const on = tweaks.filter(t => t.optimized).length;
  setText("tweaks-count", on === 0 ? "Tudo no padrão do Windows"
    : on === 1 ? "1 ajuste diferente do padrão do Windows" : `${on} ajustes diferentes do padrão do Windows`);
}

async function toggleTweak(tweakId, enable) {
  try {
    const res = await fetch("/api/optimizer/tweaks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tweak_id: tweakId, enable })
    });
    const data = await res.json();
    if (data.tweaks) renderWindowsTweaks(data.tweaks);
    showToast(enable ? "Ajuste ligado." : "Padrão do Windows restaurado.", "success");
    await loadHistoryStats();
  } catch (e) {
    showToast("Erro ao aplicar ajuste do Windows.", "error");
  }
}

