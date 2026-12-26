// What each kind of alert offers to fix it
const ALERT_ACTIONS = {
  ram: ["Ver o que usa memória", () => { document.getElementById("proc-sort").value = "ram"; goTo("processos"); }],
  cpu: ["Ver o que usa o processador", () => { document.getElementById("proc-sort").value = "cpu"; goTo("processos"); }],
  disk: ["Ver o que ocupa", (target) => { goTo("grandes"); selectLargeFilesPath(target); }],
  smart: ["Ver os discos", () => goTo("ficha")],
  updates: ["Ver atualizações", () => goTo("atualizacoes")]
};
const ALERT_DOTS = { critical: "bad", warning: "warn", info: "", healthy: "ok" };
let alertsHtml = "";

function homeLead(label, count) {
  const points = count === 1 ? "1 ponto para resolver" : `${count} pontos para resolver`;
  if (label === "Crítico") return `Seu PC está sobrecarregado, com ${points}`;
  if (label === "Atenção") return `Seu PC precisa de atenção, com ${points}`;
  return count ? `Seu PC está bem, com ${points}` : "Seu PC está bem, sem nada para resolver";
}

function renderHomeAlerts(d) {
  const alerts = d.alerts.filter(a => a.level !== "healthy");
  if (pendingProgramUpdates) {
    alerts.push({
      level: "healthy", id: "updates",
      title: pendingProgramUpdates === 1 ? "1 programa tem atualização" : `${pendingProgramUpdates} programas têm atualização`,
      message: "Versões novas costumam corrigir falhas de segurança."
    });
  }
  document.getElementById("home-lead").textContent = homeLead(d.health_label, alerts.length);
  const html = alerts.map(a => {
    const action = ALERT_ACTIONS[a.id];
    return rowHtml({
      dot: ALERT_DOTS[a.level] || "idle",
      title: escapeHtml(a.title),
      desc: escapeHtml(a.message),
      right: action ? `<button class="btn" data-alert="${escapeHtml(a.id)}" data-target="${escapeHtml(a.target || "")}">${action[0]}</button>` : ""
    });
  }).join("") || rowHtml({ dot: "ok", title: "Tudo em ordem", desc: "Processador, memória e discos estão com folga agora." });
  // Redrawn only when something changed, so a click or the keyboard focus is not lost every second
  if (html !== alertsHtml) {
    alertsHtml = html;
    document.getElementById("health-alerts-list").innerHTML = html;
  }
}

document.getElementById("health-alerts-list").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-alert]");
  if (btn) ALERT_ACTIONS[btn.dataset.alert][1](btn.dataset.target);
});

const fmtRate = (kbps) => (kbps >= 1024 ? `${fmtNum(kbps / 1024)} MB/s` : `${fmtNum(kbps, 0)} KB/s`);
const setText = (id, text) => { document.getElementById(id).textContent = text; };

// Real-time metrics polling
async function pollMetrics() {
  if (_metricsPollingInFlight) return;
  _metricsPollingInFlight = true;
  try {
    const res = await fetch("/api/metrics");
    if (!res.ok) return;
    const d = await res.json();

    isAdmin = !!d.is_admin;
    applyAdminState();
    renderHomeAlerts(d);

    // Processor
    const cpuPct = d.cpu.percent;
    setText("cpu-percent-val", `${Math.round(cpuPct)}%`);
    setText("cpu-detail", d.cpu.freq_mhz ? `${fmtNum(d.cpu.freq_mhz, 0)} MHz` : `${d.cpu.cores_physical} núcleos`);
    setBar("cpu-bar", cpuPct, usageTone(cpuPct, 75, 90));
    setText("cpu-cores-detail", `${d.cpu.cores_physical} núcleos, ${d.cpu.cores_logical} threads`);
    document.getElementById("cpu-cores-grid").innerHTML = (d.cpu.per_core || []).map((c, i) =>
      `<div title="Thread ${i}: ${Math.round(c)}%"><u class="${c > 85 ? "bad" : ""}" style="height:${Math.max(4, Math.min(100, c))}%"></u></div>`
    ).join("");
    cpuHistory.push(cpuPct);
    if (cpuHistory.length > HISTORY_LEN) cpuHistory.shift();

    // Memory
    const ramPct = d.ram.percent;
    setText("ram-percent-val", `${Math.round(ramPct)}%`);
    setText("ram-detail", `${fmtNum(d.ram.used_gb)} de ${fmtNum(d.ram.total_gb)} GB`);
    setBar("ram-bar", ramPct, usageTone(ramPct, 78, 90));
    ramHistory.push(ramPct);
    if (ramHistory.length > HISTORY_LEN) ramHistory.shift();
    drawStrip();

    // Graphics card
    const gpu = d.gpu || {};
    const hasGpu = gpu.load !== null && gpu.load !== undefined;
    setText("gpu-percent-val", hasGpu ? `${Math.round(gpu.load)}%` : "--");
    setBar("gpu-bar", hasGpu ? gpu.load : 0);
    const gpuBits = [];
    if (gpu.temp !== null && gpu.temp !== undefined) gpuBits.push(`${gpu.temp} °C`);
    if (gpu.mem_used_mb && gpu.mem_total_mb) gpuBits.push(`${fmtNum(gpu.mem_used_mb / 1024)} de ${fmtNum(gpu.mem_total_mb / 1024, 0)} GB`);
    setText("gpu-detail", hasGpu ? gpuBits.join(", ") || gpu.name || "" : "Sem leitura");
    document.getElementById("gpu-detail").title = gpu.name || "";

    // Fullest disk
    const disk = (d.disks || []).slice().sort((a, b) => b.percent - a.percent)[0];
    if (disk) {
      setText("disk-label", `Disco ${disk.mountpoint.replace(/\\$/, "")}`);
      setText("disk-percent-val", `${Math.round(disk.percent)}%`);
      setText("disk-detail", `${fmtNum(disk.free_gb, 0)} GB livres`);
      setBar("disk-bar", disk.percent, usageTone(disk.percent, 82, 92));
    }

    // Battery, only on laptops
    const bat = d.battery;
    const hasBattery = Boolean(bat && bat.is_laptop && bat.has_battery);
    document.getElementById("battery-meter").hidden = !hasBattery;
    setPageHidden("bateria", !hasBattery);
    if (hasBattery) {
      const left = bat.percent_remaining;
      setText("battery-percent-val", `${left}%`);
      setText("battery-detail", bat.power_plugged ? "Na tomada" : (bat.time_remaining_formatted || "Em uso"));
      setBar("battery-bar", left, left < 20 ? "bad" : left < 40 ? "warn" : "");
    }

    setText("disk-io-detail", `${fmtNum(d.io.disk_read_mbps)} e ${fmtNum(d.io.disk_write_mbps)} MB/s`);
    setText("net-io-detail", `${fmtRate(d.io.net_down_kbps)} e ${fmtRate(d.io.net_up_kbps)}`);
    setText("uptime-display", d.uptime.formatted);
  } catch (err) {
    // Ignore transient polling errors
  } finally {
    _metricsPollingInFlight = false;
  }
}

// Elevate to Admin
async function elevateToAdmin() {
  try {
    const res = await fetch("/api/elevate", { method: "POST" });
    const data = await res.json();
    showToast(data.message, data.success ? "success" : "error");
  } catch (e) {
    showToast("Não foi possível pedir a permissão de administrador.", "error");
  }
}

// Quick maintenance: temporary files, DNS cache and idle memory
async function runQuickBoost() {
  const btn = document.getElementById("btn-quick-boost");
  const origHtml = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> Executando`;

  try {
    const res = await fetch("/api/quick-boost", { method: "POST" });
    const data = await res.json();
    const ramMb = data.ram.freed_mb;
    const diskFreed = data.cleaner.formatted_freed;
    const filesRem = data.cleaner.files_removed;

    const kept = data.cleaner.skipped_in_use > 0 ? ` ${fmtInt(data.cleaner.skipped_in_use)} arquivos em uso foram mantidos.` : "";
    const dns = data.network.dns_flushed ? "cache DNS limpo" : "o cache DNS não pôde ser limpo";
    showToast(
      `Manutenção concluída: ${diskFreed} apagados em ${fmtInt(filesRem)} arquivos, ${ramMb} MB de memória liberados e ${dns}.${kept}`,
      "success"
    );
    await loadHistoryStats();
    await pollMetrics();
  } catch (e) {
    showToast("Não foi possível concluir a manutenção.", "error");
  } finally {
    btn.disabled = false;
    btn.innerHTML = origHtml;
  }
}

