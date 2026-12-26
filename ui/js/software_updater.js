// ================= SOFTWARE UPDATER (WINGET) =================
let softwareUpdatesList = [];
let softwareUpdatesSelected = new Set();
let softwareUpgradePollTimer = null;

async function loadSoftwareUpdates(force = false) {
  const list = document.getElementById("upgrade-list");
  const btnScan = document.getElementById("btn-scan-upgrades");
  if (force || !softwareUpdatesList.length) {
    list.innerHTML = loadingHtml("Procurando versões novas. Leva alguns segundos.");
    document.getElementById("upgrade-foot").hidden = true;
  }
  btnScan.disabled = true;
  setText("upgrade-status", "");

  try {
    const res = await fetch(`/api/software-updater/scan?force=${force}`);
    const data = await res.json();
    if (!data.available && data.error) {
      list.innerHTML = emptyHtml("Não foi possível procurar atualizações", escapeHtml(data.error));
      return;
    }
    softwareUpdatesList = data.items || [];
    softwareUpdatesSelected = new Set(softwareUpdatesList.map(it => it.id));
    setUpdatesCount(softwareUpdatesList.length);
    renderSoftwareUpdates();
    checkUpgradeRunningStatus();
  } catch (e) {
    list.innerHTML = emptyHtml("Não foi possível procurar atualizações", "Clique em Procurar de novo.");
  } finally {
    btnScan.disabled = false;
  }
}

function renderSoftwareUpdates() {
  const list = document.getElementById("upgrade-list");
  const total = softwareUpdatesList.length;
  document.getElementById("upgrade-foot").hidden = !total;
  updateSelectedCountUI();
  if (!total) {
    list.innerHTML = emptyHtml("Todos os programas estão atualizados", "O gerenciador de pacotes do Windows não encontrou versão nova.");
    return;
  }
  setText("upgrade-status", total === 1 ? "1 atualização" : `${total} atualizações`);

  const search = document.getElementById("upgrade-search").value.toLowerCase().trim();
  list.innerHTML = softwareUpdatesList
    .filter(it => it.name.toLowerCase().includes(search) || it.id.toLowerCase().includes(search))
    .map(item => rowHtml({
      left: `<input type="checkbox" class="upgrade-check-item" data-id="${escapeHtml(item.id)}" aria-label="Marcar ${escapeHtml(item.name)}" ${softwareUpdatesSelected.has(item.id) ? "checked" : ""}>`,
      title: escapeHtml(item.name),
      desc: `Da versão ${escapeHtml(item.installed_version || "desconhecida")} para a ${escapeHtml(item.available_version || "mais nova")}`,
      right: `<button class="btn btn-upgrade-single" data-id="${escapeHtml(item.id)}" data-name="${escapeHtml(item.name)}">Atualizar</button>`
    })).join("") || emptyHtml("Nenhum programa encontrado", `Nenhuma atualização com "${escapeHtml(search)}".`);
}

document.getElementById("upgrade-list").addEventListener("change", (e) => {
  if (e.target.matches(".upgrade-check-item")) toggleSingleUpgradeCheck(e.target.dataset.id, e.target.checked);
});
document.getElementById("upgrade-list").addEventListener("click", (e) => {
  const btn = e.target.closest(".btn-upgrade-single");
  if (btn) upgradeSingleSoftware(btn.dataset.id, btn.dataset.name);
});

function toggleAllUpgradesCheck(checked) {
  if (checked) {
    softwareUpdatesSelected = new Set(softwareUpdatesList.map(it => it.id));
  } else {
    softwareUpdatesSelected.clear();
  }
  document.querySelectorAll(".upgrade-check-item").forEach(cb => { cb.checked = checked; });
  updateSelectedCountUI();
}

function toggleSingleUpgradeCheck(pkgId, checked) {
  if (checked) softwareUpdatesSelected.add(pkgId);
  else softwareUpdatesSelected.delete(pkgId);
  updateSelectedCountUI();
}

function updateSelectedCountUI() {
  const n = softwareUpdatesSelected.size;
  setText("upgrade-selected-count", n === 0 ? "Marcar todos" : n === 1 ? "1 selecionado" : `${n} selecionados`);
  document.getElementById("upgrade-check-all").checked = n > 0 && n === softwareUpdatesList.length;
  document.getElementById("btn-upgrade-all").disabled = n === 0;
}

async function upgradeAllSelectedSoftware() {
  const ids = Array.from(softwareUpdatesSelected);
  if (!ids.length) {
    showToast("Selecione pelo menos um programa para atualizar.", "info");
    return;
  }

  const ok = await confirmDialog({
    title: ids.length === 1 ? "Atualizar 1 programa?" : `Atualizar ${ids.length} programas?`,
    message: "As versões novas são baixadas e instaladas pelo gerenciador de pacotes do Windows.",
    note: "Um programa aberto pode fechar durante a atualização. Salve o que estiver fazendo.",
    confirmLabel: "Atualizar"
  });
  if (!ok) return;

  try {
    const res = await fetch("/api/software-updater/upgrade", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ package_ids: ids })
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.message || "Atualização iniciada.", "info");
      startUpgradePolling();
    } else {
      showToast(data.message || "Não foi possível iniciar a atualização.", "error");
    }
  } catch (e) {
    showToast("Erro ao iniciar atualização.", "error");
  }
}

async function upgradeSingleSoftware(pkgId, pkgName) {
  try {
    const res = await fetch("/api/software-updater/upgrade", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ package_ids: [pkgId] })
    });
    const data = await res.json();
    if (data.success) {
      showToast(`Atualizando ${pkgName}.`, "info");
      startUpgradePolling();
    } else {
      showToast(data.message || "Falha ao iniciar.", "error");
    }
  } catch (e) {
    showToast("Erro ao iniciar atualização.", "error");
  }
}

function startUpgradePolling() {
  const banner = document.getElementById("upgrade-progress-banner");
  if (banner) banner.style.display = "block";

  if (softwareUpgradePollTimer) clearInterval(softwareUpgradePollTimer);
  softwareUpgradePollTimer = setInterval(pollUpgradeProgress, 1000);
  pollUpgradeProgress();
}

async function checkUpgradeRunningStatus() {
  try {
    const res = await fetch("/api/software-updater/status");
    const st = await res.json();
    if (st.status === "upgrading") {
      startUpgradePolling();
    }
  } catch (e) {}
}

async function pollUpgradeProgress() {
  try {
    const res = await fetch("/api/software-updater/status");
    const st = await res.json();

    const banner = document.getElementById("upgrade-progress-banner");
    const title = document.getElementById("upgrade-current-title");
    const sub = document.getElementById("upgrade-current-subtitle");
    const bar = document.getElementById("upgrade-progress-bar");
    const countLbl = document.getElementById("upgrade-count-label");

    if (st.status === "upgrading") {
      if (banner) banner.style.display = "block";
      if (title) title.textContent = `Atualizando ${st.current_package || "programas"}`;
      if (sub) {
        const lastLog = (st.logs && st.logs.length) ? st.logs[st.logs.length - 1] : "Instalando";
        sub.textContent = lastLog;
      }
      if (bar) bar.style.width = `${st.percent || 0}%`;
      if (countLbl) countLbl.textContent = `${st.current_index || 0} de ${st.total || 0}`;
    } else if (st.status === "finished" || st.status === "cancelled") {
      clearInterval(softwareUpgradePollTimer);
      softwareUpgradePollTimer = null;
      if (bar) bar.style.width = "100%";

      const completedCount = (st.completed || []).length;
      const failedCount = (st.failed || []).length;

      if (title) {
        title.textContent = st.status === "cancelled" ? "Atualizações canceladas" : "Atualizações concluídas";
      }
      if (sub) {
        sub.textContent = `${completedCount} atualizados${failedCount ? `, ${failedCount} com falha` : ""}.`;
      }

      showToast(`${st.status === "cancelled" ? "Atualizações canceladas" : "Atualizações concluídas"}: ${completedCount} feitas${failedCount ? `, ${failedCount} com falha` : ""}.`, failedCount ? "error" : "success");
      setTimeout(() => {
        if (banner) banner.style.display = "none";
        loadSoftwareUpdates(true);
        loadHistoryStats();
      }, 3000);
    }
  } catch (e) {}
}

async function cancelSoftwareUpgradeJob() {
  try {
    await fetch("/api/software-updater/cancel", { method: "POST" });
    showToast("Cancelando depois do programa atual.", "info");
  } catch (e) {}
}
