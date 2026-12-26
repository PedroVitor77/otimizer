// ================= MANAGER: PROCESSES, STARTUP & PROGRAMS =================
async function loadProcesses() {
  const sortBy = document.getElementById("proc-sort")?.value || "ram";
  try {
    const res = await fetch(`/api/manager/processes?sort_by=${encodeURIComponent(sortBy)}`);
    const data = await res.json();
    currentProcesses = data.processes || [];
    renderProcesses();
  } catch (e) {
    document.getElementById("proc-list").innerHTML = emptyHtml("Não foi possível ler os processos", "Clique em Atualizar para tentar de novo.");
  }
}

function renderProcesses() {
  const q = document.getElementById("proc-search").value.toLowerCase();
  const list = currentProcesses.filter(p => !q || p.name.toLowerCase().includes(q) || String(p.pid).includes(q));
  document.getElementById("proc-list").innerHTML = list.map(p => rowHtml({
    dot: p.is_hog ? "warn" : "idle",
    title: escapeHtml(p.name),
    desc: `${fmtNum(p.cpu_percent)}% do processador, PID ${p.pid}${!p.is_hog ? "" : p.cpu_percent >= 15 ? ". Usando muito o processador" : ". Usando muita memória"}`,
    right: `<span class="v">${escapeHtml(p.ram_formatted)}</span>` + (p.protected
      ? '<span class="tag">Do Windows</span>'
      : `<button class="btn btn-danger" data-kill="${p.pid}">Encerrar</button>`)
  })).join("") || emptyHtml("Nenhum processo encontrado", `Nada aberto com "${escapeHtml(q)}".`);
}

document.getElementById("proc-list").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-kill]");
  if (!btn) return;
  const p = currentProcesses.find(x => x.pid === Number(btn.dataset.kill));
  if (p) killProcessById(p.pid, p.name);
});

async function killProcessById(pid, name) {
  const proc = currentProcesses.find(p => p.pid === pid);
  const ok = await confirmDialog({
    title: `Encerrar ${name}?`,
    message: "O programa será fechado imediatamente:",
    items: [{ name: `${name} (PID ${pid})`, detail: proc ? `${proc.ram_formatted} de RAM` : "" }],
    note: "Qualquer trabalho não salvo neste programa será perdido.",
    confirmLabel: "Encerrar processo",
    tone: "danger"
  });
  if (!ok) return;
  try {
    const res = await fetch("/api/manager/kill-process", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pid })
    });
    const data = await res.json();
    showToast(data.message, data.success ? "success" : "error");
    await loadProcesses();
    await loadHistoryStats();
  } catch (e) {
    showToast("Erro ao encerrar processo.", "error");
  }
}

async function loadStartupItems() {
  const container = document.getElementById("startup-list-container");
  if (!container) return;
  if (!container.children.length) container.innerHTML = loadingHtml("Lendo o que abre com o Windows");
  try {
    const res = await fetch("/api/manager/startup");
    const data = await res.json();
    if (typeof data.is_admin === "boolean") {
      isAdmin = data.is_admin;
      applyAdminState();
    }
    renderStartupItems(data.items || []);
  } catch (e) {}
}

function renderStartupItems(items) {
  document.getElementById("startup-list-container").innerHTML = items.map(item => {
    const locked = item.requires_admin && isAdmin === false;
    return rowHtml({
      tag: "label",
      cls: locked ? "off" : "",
      title: escapeHtml(item.name),
      desc: `${escapeHtml(item.command)}${locked ? "<br>Só muda no modo administrador" : ""}`,
      right: `<span class="tag">${escapeHtml(item.location)}</span><input type="checkbox" class="sw" role="switch" data-startup="${escapeHtml(item.id)}" ${item.enabled ? "checked" : ""} ${locked ? "disabled" : ""}>`
    });
  }).join("") || emptyHtml("Nada abre junto com o Windows");
}

document.getElementById("startup-list-container").addEventListener("change", (e) => {
  if (e.target.dataset.startup) toggleStartup(e.target.dataset.startup, e.target.checked);
});

async function toggleStartup(itemId, enable) {
  try {
    const res = await fetch("/api/manager/startup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_id: itemId, enable })
    });
    const data = await res.json();
    showToast(data.message, data.success ? "success" : "error");
    if (data.items) renderStartupItems(data.items);
    await loadHistoryStats();
  } catch (e) {
    showToast("Erro ao alterar item de inicialização.", "error");
  }
}

async function loadInstalledPrograms() {
  if (!currentPrograms.length) {
    document.getElementById("prog-list").innerHTML = loadingHtml("Lendo os programas instalados");
    document.getElementById("ghost-list").innerHTML = loadingHtml("Procurando entradas sem programa");
  }
  try {
    const res = await fetch("/api/manager/programs");
    const data = await res.json();
    currentPrograms = data.programs || [];
    renderPrograms();
  } catch (e) {
    const failed = emptyHtml("Não foi possível ler os programas", "Saia desta tela e volte para tentar de novo.");
    document.getElementById("prog-list").innerHTML = failed;
    document.getElementById("ghost-list").innerHTML = failed;
  }
}

// Installed programs in one screen; entries whose folder is already gone in the other
function renderPrograms() {
  const q = document.getElementById("prog-search").value.toLowerCase();
  const installed = currentPrograms.filter(p => !p.is_ghost);
  const shown = installed.filter(p => !q || p.name.toLowerCase().includes(q) || p.publisher.toLowerCase().includes(q));
  setText("prog-count", `${installed.length} programas`);
  const row = (p, label) => rowHtml({
    title: escapeHtml(p.name),
    desc: escapeHtml([p.version ? `Versão ${p.version}` : "", p.publisher, label === "Desinstalar" && p.install_date && p.install_date !== "--" ? `instalado em ${p.install_date}` : ""].filter(Boolean).join(", ")),
    right: `${label === "Desinstalar" && p.size_bytes > 0 ? `<span class="v">${escapeHtml(p.size_formatted)}</span>` : ""}<button class="btn" data-prog="${currentPrograms.indexOf(p)}">${label}</button>`
  });
  document.getElementById("prog-list").innerHTML = shown.map(p => row(p, "Desinstalar")).join("")
    || emptyHtml("Nenhum programa encontrado", `Nada instalado com "${escapeHtml(q)}".`);
  document.getElementById("ghost-list").innerHTML = currentPrograms.filter(p => p.is_ghost).map(p => row(p, "Remover")).join("")
    || emptyHtml("Nenhuma sobra", "Todo programa da lista do Windows ainda está no disco.");
}

["prog-list", "ghost-list"].forEach(id => document.getElementById(id).addEventListener("click", (e) => {
  const btn = e.target.closest("[data-prog]");
  const p = btn && currentPrograms[Number(btn.dataset.prog)];
  if (p) uninstallProgram(p.uninstall_string, p.name);
}));

async function uninstallProgram(uninstallString, appName) {
  const prog = currentPrograms.find(p => p.uninstall_string === uninstallString);
  if (prog && prog.is_ghost) {
    const cleanGhost = await confirmDialog({
      title: `Remover a sobra de ${appName}?`,
      message: "O programa já saiu do disco, mas continua na lista de programas do Windows.",
      items: [{ name: appName, detail: "Não ocupa espaço" }],
      note: "Na próxima janela você confere cada item antes de remover.",
      confirmLabel: "Ver o que ficou"
    });
    if (cleanGhost) {
      scanLeftoversForApp(appName, prog.publisher || "");
    }
    return;
  }

  const ok = await confirmDialog({
    title: `Desinstalar ${appName}?`,
    message: "Vamos abrir o desinstalador oficial do programa:",
    items: [{ name: appName, detail: prog && prog.size_bytes > 0 ? prog.size_formatted : "" }],
    note: "Nada é removido até você confirmar na janela do desinstalador.",
    confirmLabel: "Abrir desinstalador"
  });
  if (!ok) return;
  try {
    const res = await fetch("/api/manager/uninstall", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ uninstall_string: uninstallString, app_name: appName })
    });
    const data = await res.json();
    showToast(data.message, data.success ? "success" : "error");

    if (data.ghost_entry) {
      scanLeftoversForApp(appName, prog ? prog.publisher : "");
      return;
    }

    if (data.success) {
      setTimeout(async () => {
        const wantDeepClean = await confirmDialog({
          title: "Procurar o que ficou?",
          message: `O desinstalador de ${appName} foi aberto. Termine a desinstalação nele antes de continuar.`,
          note: "O PulsePC procura pastas, atalhos e chaves que o programa deixou, e você escolhe o que remover.",
          confirmLabel: "Já terminou, procurar"
        });
        if (wantDeepClean) {
          scanLeftoversForApp(appName, prog ? prog.publisher : "");
        }
      }, 1800);
    }
  } catch (e) {
    showToast("Erro ao iniciar desinstalador.", "error");
  }
}



// ================= DEEP CLEAN / LEFTOVER SCANNER MODULE =================
let currentLeftovers = null;

async function scanLeftoversForApp(appName, publisher = "") {
  const modal = document.getElementById("leftovers-modal-backdrop");
  const list = document.getElementById("leftovers-list");
  const desc = document.getElementById("leftovers-modal-desc");
  const sizeEl = document.getElementById("leftovers-total-size");
  const btnClean = document.getElementById("btn-confirm-clean-leftovers");

  setText("leftovers-modal-title", `Sobras de ${appName}`);
  desc.textContent = "Procurando nas pastas de dados, nos atalhos e no Registro.";
  sizeEl.textContent = "";
  btnClean.disabled = true;
  list.innerHTML = `<div class="list">${loadingHtml("Procurando")}</div>`;
  modal.hidden = false;

  try {
    const res = await fetch("/api/manager/leftovers/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ app_name: appName, publisher: publisher })
    });
    const data = await res.json();
    currentLeftovers = data;

    if (data.still_installed) {
      desc.textContent = "Enquanto o programa existe, os arquivos dele estão em uso e não são sobras.";
      list.innerHTML = `<div class="list">${rowHtml({
        dot: "warn",
        title: `${escapeHtml(appName)} ainda está instalado`,
        desc: "Termine a desinstalação na janela do Windows e procure de novo.",
        right: '<button class="btn" id="btn-leftovers-retry">Procurar de novo</button>'
      })}</div>`;
      document.getElementById("btn-leftovers-retry").addEventListener("click", () => scanLeftoversForApp(appName, publisher));
      return;
    }
    if (data.total_items === 0) {
      desc.textContent = "";
      list.innerHTML = `<div class="list">${emptyHtml("Nada ficou para trás", "Nenhuma pasta, atalho ou chave com o nome do programa.")}</div>`;
      return;
    }

    desc.textContent = "Encontradas pelo nome do programa. Confira cada item antes de marcar. Pastas e arquivos vão para a Lixeira, e as chaves são salvas em um arquivo .reg antes.";
    // Nothing starts selected, except the orphan entry the user asked to remove
    const group = (title, items, kind, toRow) => !items || !items.length ? "" :
      `<h3>${title}</h3><div class="list">${items.map((it, idx) => {
        const r = toRow(it);
        return rowHtml({
          tag: "label",
          left: `<input type="checkbox" class="leftover-${kind}-cb" data-idx="${idx}" ${r.checked ? "checked" : ""} onchange="updateLeftoversSelectedTotal()">`,
          title: escapeHtml(r.title), desc: escapeHtml(r.desc),
          right: r.size ? `<span class="v">${escapeHtml(r.size)}</span>` : ""
        });
      }).join("")}</div>`;
    const asFile = (f) => ({ title: f.name, desc: f.path, size: f.size_formatted });
    list.innerHTML =
      group("Pastas", data.folders, "folder", asFile) +
      group("Atalhos e arquivos", data.files, "file", asFile) +
      group("Registro do Windows", data.registry_keys, "reg", rk => ({
        title: rk.display,
        desc: rk.is_uninstall_entry ? "Entrada na lista de programas instalados" : "Configuração do programa",
        checked: rk.is_uninstall_entry
      }));
    updateLeftoversSelectedTotal();
  } catch (e) {
    list.innerHTML = `<div class="list">${emptyHtml("Não foi possível procurar", escapeHtml(e && e.message ? e.message : String(e)))}</div>`;
  }
}

function updateLeftoversSelectedTotal() {
  if (!currentLeftovers) return;
  const folderCbs = document.querySelectorAll(".leftover-folder-cb");
  const fileCbs = document.querySelectorAll(".leftover-file-cb");
  const regCbs = document.querySelectorAll(".leftover-reg-cb");

  let totalBytes = 0;
  let count = 0;

  folderCbs.forEach(cb => {
    if (cb.checked) {
      const idx = parseInt(cb.getAttribute("data-idx"));
      totalBytes += (currentLeftovers.folders[idx]?.size_bytes || 0);
      count++;
    }
  });

  fileCbs.forEach(cb => {
    if (cb.checked) {
      const idx = parseInt(cb.getAttribute("data-idx"));
      totalBytes += (currentLeftovers.files[idx]?.size_bytes || 0);
      count++;
    }
  });

  regCbs.forEach(cb => {
    if (cb.checked) count++;
  });

  const sizeEl = document.getElementById("leftovers-total-size");
  if (sizeEl) {
    sizeEl.textContent = count ? `${count === 1 ? "1 item" : `${count} itens`}${totalBytes ? `, ${formatBytesJs(totalBytes)}` : ""}` : "Nada selecionado";
  }

  const btnClean = document.getElementById("btn-confirm-clean-leftovers");
  if (btnClean) btnClean.disabled = count === 0;
}

function closeLeftoversModal() {
  const modal = document.getElementById("leftovers-modal-backdrop");
  if (modal) modal.hidden = true;
}

async function cleanSelectedLeftovers() {
  if (!currentLeftovers) return;

  const folderCbs = document.querySelectorAll(".leftover-folder-cb:checked");
  const fileCbs = document.querySelectorAll(".leftover-file-cb:checked");
  const regCbs = document.querySelectorAll(".leftover-reg-cb:checked");

  const foldersToClean = Array.from(folderCbs).map(cb => {
    const idx = parseInt(cb.getAttribute("data-idx"));
    return currentLeftovers.folders[idx].path;
  });

  const filesToClean = Array.from(fileCbs).map(cb => {
    const idx = parseInt(cb.getAttribute("data-idx"));
    return currentLeftovers.files[idx].path;
  });

  const regToClean = Array.from(regCbs).map(cb => {
    const idx = parseInt(cb.getAttribute("data-idx"));
    return currentLeftovers.registry_keys[idx];
  });

  const btnClean = document.getElementById("btn-confirm-clean-leftovers");
  if (btnClean) {
    btnClean.disabled = true;
    btnClean.textContent = "Removendo";
  }

  try {
    const res = await fetch("/api/manager/leftovers/clean", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        folders: foldersToClean,
        files: filesToClean,
        registry_keys: regToClean,
        app_name: currentLeftovers.app_name
      })
    });
    const data = await res.json();
    closeLeftoversModal();

    if (!res.ok) {
      const errDetail = data && data.detail ? (Array.isArray(data.detail) ? (data.detail[0]?.msg || JSON.stringify(data.detail[0])) : data.detail) : "Erro na resposta do servidor.";
      showToast(`Erro ao limpar sobras: ${errDetail}`, "error");
      return;
    }

    const totalRemoved = (data.removed_folders || 0) + (data.removed_files || 0) + (data.removed_keys || 0);
    if (data.success && totalRemoved > 0) {
      const moved = data.removed_folders + data.removed_files;
      showToast([
        moved ? `${moved} item(ns) na Lixeira (${data.cleaned_formatted})` : "",
        data.removed_keys ? `${data.removed_keys} chave(s) removida(s), com cópia em ${data.registry_backup_dir}` : ""
      ].filter(Boolean).join(". ") + ".", "success");
      if (data.errors && data.errors.length) showToast(data.errors[0], "error");
      await loadHistoryStats();
      await loadInstalledPrograms();
    } else if (data.errors && data.errors.length > 0) {
      showToast(data.errors[0], "error");
    } else {
      showToast("As sobras selecionadas já foram removidas do sistema.", "info");
      await loadInstalledPrograms();
    }
  } catch (e) {
    showToast("Não foi possível remover as sobras.", "error");
  } finally {
    if (btnClean) {
      btnClean.disabled = false;
      btnClean.textContent = "Remover selecionados";
    }
  }
}


