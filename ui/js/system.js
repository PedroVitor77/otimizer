// ================= REPAIR, HARDWARE SPECS & HISTORY =================
async function createSystemRestorePoint() {
  showToast("Criando o ponto de restauração. Pode levar um minuto.", "info");
  try {
    const res = await fetch("/api/repair/restore-point", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ description: "PulsePC Otimizador - Ponto de Seguranca" })
    });
    const data = await res.json();
    showToast(data.message, data.success ? "success" : "error");
    await loadHistoryStats();
  } catch (e) {
    showToast("Não foi possível criar o ponto de restauração.", "error");
  }
}

async function runRepairTool(toolId) {
  const outBox = document.getElementById("repair-output-box");
  outBox.style.display = "block";
  outBox.textContent = "A ferramenta do Windows está rodando. O resultado aparece aqui.";
  try {
    const res = await fetch("/api/repair/run-tool", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tool_id: toolId })
    });
    const data = await res.json();
    showToast(data.message, data.success ? "success" : "error");
    outBox.textContent = data.output ? `${data.message}\n\n${data.output}` : data.message;
    await loadHistoryStats();
  } catch (e) {
    outBox.textContent = "Não foi possível abrir a ferramenta do Windows.";
  }
}

async function loadHardwareSpecs() {
  try {
    const res = await fetch("/api/hardware");
    const d = await res.json();
    hardwareSpecsData = d;

    const spec = (title, value) => rowHtml({ title, right: `<span class="v">${escapeHtml(value || "Não informado")}</span>` });
    const join = (parts, sep = " ") => parts.map(p => String(p || "").trim()).filter(Boolean).join(sep);
    document.getElementById("hardware-specs-container").innerHTML = [
      spec("Processador", join([d.cpu?.Name, d.cpu?.NumberOfCores ? `${d.cpu.NumberOfCores} núcleos, ${d.cpu.NumberOfLogicalProcessors} threads` : ""], ", ")),
      spec("Placa de vídeo", (d.gpus || []).map(g => join([g.Name, g.AdapterRAM_GB ? `${g.AdapterRAM_GB} GB` : ""], ", ")).join(" e ")),
      spec("Memória", (d.rams || []).map(r => join([`${r.Capacity_GB} GB`, r.Speed ? `${r.Speed} MHz` : "", r.Manufacturer])).join(" + ")),
      spec("Placa-mãe", join([d.board?.Manufacturer, d.board?.Product])),
      spec("BIOS", d.bios?.SMBIOSBIOSVersion),
      spec("Windows", join([d.os?.Caption, d.os?.OSArchitecture, d.os?.BuildNumber ? `compilação ${d.os.BuildNumber}` : ""], ", ")),
      spec("Nome do computador", d.os?.CSName)
    ].join("");

    // HealthStatus comes from Windows (S.M.A.R.T.); without it there is no verdict to show
    document.getElementById("physical-disks-smart").innerHTML = (d.physical_disks || []).map(pd => {
      const status = String(pd.HealthStatus || "");
      const healthy = status.toLowerCase() === "healthy";
      return rowHtml({
        dot: !status ? "idle" : healthy ? "ok" : "bad",
        title: escapeHtml(pd.FriendlyName || "Disco"),
        desc: escapeHtml(join([pd.MediaType || pd.BusType, pd.Size_GB ? `${pd.Size_GB} GB` : ""], ", ")),
        right: `<span class="tag ${!status ? "" : healthy ? "ok" : "bad"}">${!status ? "Saúde não informada" : healthy ? "Saudável" : escapeHtml(status)}</span>`
      });
    }).join("") || emptyHtml("Discos não informados", "O Windows não respondeu com os dados dos discos.");
  } catch (e) {}
}

function copyHardwareReport() {
  if (!hardwareSpecsData) return;
  const d = hardwareSpecsData;
  const text = [
    "Ficha técnica do PC (PulsePC)",
    `SO: ${d.os?.Caption || ""} (Build ${d.os?.BuildNumber || ""})`,
    `CPU: ${d.cpu?.Name || ""} (${d.cpu?.NumberOfCores} núcleos / ${d.cpu?.NumberOfLogicalProcessors} threads)`,
    `Placa-Mãe: ${d.board?.Manufacturer || ""} ${d.board?.Product || ""}`,
    `GPU: ${(d.gpus || []).map(g => g.Name).join(", ")}`,
    `RAM: ${(d.rams || []).map(r => `${r.Capacity_GB}GB ${r.Speed || ""}MHz`).join(" + ")}`,
    `Discos: ${(d.physical_disks || []).map(p => `${p.FriendlyName} (${p.Size_GB}GB - S.M.A.R.T: ${p.HealthStatus})`).join(", ")}`
  ].join("\n");

  navigator.clipboard.writeText(text).then(() => {
    showToast("Resumo copiado.", "success");
  });
}

async function loadBatteryHealth(force = false) {
  const container = document.getElementById("battery-health-container");
  if (force || !container.children.length) container.innerHTML = `<div class="list">${loadingHtml("Lendo a bateria")}</div>`;
  try {
    const res = await fetch(`/api/battery/report?force=${force ? "true" : "false"}`);
    const bat = await res.json();
    if (!bat.is_laptop || !bat.has_battery) {
      container.innerHTML = `<div class="list">${emptyHtml("Este PC não tem bateria", escapeHtml(bat.message || ""))}</div>`;
      return;
    }

    // Health is null when Windows does not report the battery capacity
    const hasHealth = bat.health_percent !== null && bat.health_percent !== undefined;
    const tone = { great: "ok", ok: "ok", warn: "warn" }[bat.status_tone] || "bad";
    const wh = (mwh) => (mwh ? `${fmtNum(mwh / 1000)} Wh` : "Não informado");
    const line = (title, value, desc = "") => rowHtml({ title, desc, right: `<span class="v">${escapeHtml(String(value))}</span>` });
    container.innerHTML = `
      <div class="score">
        <div><strong>${hasHealth ? `${bat.health_percent}%` : "--"}</strong><span class="d">da capacidade original</span></div>
        <div class="t"><b>${escapeHtml(bat.manufacturer || "Bateria")}</b><span class="d">${escapeHtml(bat.chemistry || "")}</span></div>
        <span class="tag ${hasHealth ? tone : ""}">${escapeHtml(bat.status_label)}</span>
      </div>
      <div class="list">
        ${line("Capacidade de fábrica", wh(bat.design_capacity_mwh))}
        ${line("Capacidade hoje", wh(bat.full_charge_capacity_mwh), hasHealth ? `Desgaste de ${bat.wear_percent}%` : "")}
        ${line("Ciclos de carga", bat.cycle_count !== null ? bat.cycle_count : "Não informado")}
        ${line("Carga agora", `${bat.percent_remaining}%`, bat.power_plugged ? "Na tomada" : "Usando a bateria")}
        ${line("Autonomia estimada", bat.time_remaining_formatted || "--")}
      </div>`;
  } catch (err) {
    container.innerHTML = `<div class="list">${emptyHtml("Não foi possível ler a bateria", "Clique em Atualizar para tentar de novo.")}</div>`;
  }
}

async function openOfficialBatteryHtml() {
  try {
    showToast("Gerando o relatório do Windows.", "info");
    const res = await fetch("/api/battery/generate-html", { method: "POST" });
    const data = await res.json();
    if (data.success) {
      showToast("Relatório aberto no navegador.", "success");
    } else {
      showToast(data.error || "Não foi possível gerar o relatório de bateria.", "error");
    }
  } catch (err) {
    showToast("Não foi possível abrir o relatório de bateria.", "error");
  }
}

async function loadHistoryStats() {
  try {
    const res = await fetch("/api/history");
    const h = await res.json();

    setText("hist-total-bytes", h.total_bytes_formatted || "0 B");
    setText("hist-total-ram", formatBytesJs((h.total_ram_freed_mb || 0) * 1048576));
    setText("hist-total-files", fmtInt(h.total_files_removed || 0));
    document.getElementById("history-actions-list").innerHTML = (h.actions || []).map(a => rowHtml({
      title: escapeHtml(a.title),
      desc: escapeHtml(a.details),
      right: `<span class="d">${escapeHtml(a.timestamp)}</span>`
    })).join("") || emptyHtml("Nada registrado ainda", "Limpezas, reparos e ajustes aparecem aqui depois de feitos.");
  } catch (e) {}
}


// ================= UPDATER MODULE =================
let pendingUpdate = null;
let updatePollTimer = null;

async function checkUpdates(silent = true) {
  const btnCheck = document.getElementById("btn-check-update");
  if (!silent && btnCheck) {
    btnCheck.disabled = true;
    btnCheck.textContent = "Verificando";
  }

  try {
    const res = await fetch("/api/updater/check");
    const data = await res.json();

    if (data.current_version) setText("config-version", `Versão ${data.current_version}`);

    if (data.has_update) {
      pendingUpdate = data;
      const banner = document.getElementById("update-banner");
      if (banner) {
        banner.style.display = "flex";
        document.getElementById("update-title").textContent = `Nova versão ${data.tag_name || data.latest_version} disponível`;
        document.getElementById("update-desc").textContent = `Você usa a v${data.current_version}. O app fecha, instala e abre de novo.`;
      }
      if (!silent) {
        showToast(`Nova versão ${data.tag_name || data.latest_version} encontrada.`, "info");
      }
    } else {
      if (!silent) {
        showToast(`Você já usa a versão mais recente, v${data.current_version}.`, "success");
      }
    }
  } catch (e) {
    if (!silent) {
      showToast("Não foi possível verificar atualizações no momento.", "error");
    }
  } finally {
    if (!silent && btnCheck) {
      btnCheck.disabled = false;
      btnCheck.textContent = "Verificar";
    }
  }
}

function checkUpdatesManually() {
  checkUpdates(false);
}

function dismissUpdateBanner() {
  const banner = document.getElementById("update-banner");
  if (banner) banner.style.display = "none";
}

async function startUpdateProcess() {
  if (!pendingUpdate || !pendingUpdate.download_url) {
    showToast("Link de download não disponível.", "error");
    return;
  }

  const btn = document.getElementById("btn-start-update");
  btn.disabled = true;
  btn.textContent = "Baixando";

  const progressWrap = document.getElementById("update-progress-wrap");
  const progressBar = document.getElementById("update-progress-bar");
  const progressLabel = document.getElementById("update-progress-label");
  if (progressWrap) progressWrap.style.display = "block";

  try {
    const res = await fetch("/api/updater/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ download_url: pendingUpdate.download_url })
    });
    const d = await res.json();
    if (!d.success && d.message !== "Download já em andamento.") {
      showToast(d.message, "error");
      btn.disabled = false;
      btn.textContent = "Atualizar agora";
      return;
    }

    // Poll download status
    if (updatePollTimer) clearInterval(updatePollTimer);
    updatePollTimer = setInterval(async () => {
      try {
        const sRes = await fetch("/api/updater/status");
        const st = await sRes.json();

        if (st.status === "downloading") {
          const pct = st.percent || 0;
          if (progressBar) progressBar.style.width = `${pct}%`;
          if (progressLabel) progressLabel.textContent = `Baixando, ${pct}%`;
        } else if (st.status === "ready") {
          clearInterval(updatePollTimer);
          if (progressBar) progressBar.style.width = "100%";
          if (progressLabel) progressLabel.textContent = "Abrindo o instalador";
          showToast("Download concluído. Abrindo o instalador.", "success");

          // Apply update
          setTimeout(async () => {
            let message = "Não foi possível abrir o instalador.";
            try {
              const aRes = await fetch("/api/updater/apply", { method: "POST" });
              const applied = await aRes.json();
              if (applied.success) return;
              message = applied.message || message;
            } catch (e) {}
            showToast(message, "error");
            if (progressLabel) progressLabel.textContent = "A atualização não foi instalada.";
            btn.disabled = false;
            btn.textContent = "Tentar de novo";
          }, 800);
        } else if (st.status === "error") {
          clearInterval(updatePollTimer);
          showToast(`Erro ao baixar atualização: ${st.error_message || "Falha na conexão"}`, "error");
          btn.disabled = false;
          btn.textContent = "Tentar de novo";
        }
      } catch (e) {
        clearInterval(updatePollTimer);
      }
    }, 600);
  } catch (e) {
    showToast("Não foi possível baixar a atualização.", "error");
    btn.disabled = false;
    btn.textContent = "Atualizar agora";
  }
}


// ================= SYSTEM TRAY CONTROLS =================
async function loadTraySetting() {
  try {
    const res = await fetch("/api/settings/tray");
    if (res.ok) {
      const data = await res.json();
      const el = document.getElementById("setting-minimize-tray");
      if (el) el.checked = data.minimize_to_tray !== false;
    }
  } catch (e) {}
}

async function toggleMinimizeToTray(enabled) {
  try {
    await fetch("/api/settings/tray", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ minimize_to_tray: enabled })
    });
    showToast(enabled ? "O PulsePC continua na bandeja ao fechar a janela." : "Fechar a janela agora encerra o PulsePC.", "info");
  } catch (e) {
    showToast("Não foi possível salvar a configuração.", "error");
  }
}

async function minimizeWindowToTray() {
  try {
    await fetch("/api/window/minimize-to-tray", { method: "POST" });
  } catch (e) {}
}

async function quitPulsePCApp() {
  const ok = await confirmDialog({
    title: "Encerrar o PulsePC?",
    message: "O app sai da bandeja e para de detectar jogos.",
    confirmLabel: "Encerrar"
  });
  if (ok) {
    try {
      await fetch("/api/window/quit", { method: "POST" });
    } catch (e) {}
  }
}
