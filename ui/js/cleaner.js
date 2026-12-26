// ================= CLEANER MODULE =================
const JUNK_PLACEHOLDER = emptyHtml("Nenhuma análise feita", "Clique em Procurar de novo para ver quanto espaço pode ser recuperado.");

async function scanJunkFiles(opts = {}) {
  const btnScan = document.getElementById("btn-scan-junk");
  const btnClean = document.getElementById("btn-clean-junk");
  const container = document.getElementById("cleaner-categories-container");

  if (!opts.keepResult) document.getElementById("cleaner-result").hidden = true;
  btnScan.disabled = true;
  btnClean.disabled = true;
  container.hidden = true;
  document.getElementById("cleaner-foot").hidden = true;

  try {
    const data = await runScanJob("/api/jobs/cleaner-scan", {}, "junk-progress",
      p => p.total ? `Etapa ${Math.min(p.done + 1, p.total)} de ${p.total}, ${fmtInt(p.scanned)} arquivos contados` : "");
    if (!data) {
      container.innerHTML = JUNK_PLACEHOLDER;
      showToast("Análise cancelada.", "info");
      return;
    }
    lastJunkScan = data;
    renderJunkScan(data);
  } catch (e) {
    container.innerHTML = JUNK_PLACEHOLDER;
    showToast(`Não foi possível analisar os arquivos: ${e.message}`, "error");
  } finally {
    btnScan.disabled = false;
    container.hidden = false;
  }
}

function renderJunkScan(data) {
  const blocked = data.categories.filter(c => c.blocked);
  setText("cleaner-summary-title", data.total_files
    ? `${data.total_formatted} podem sair, em ${fmtInt(data.total_files)} arquivos`
    : "Nada para limpar agora");
  setText("cleaner-summary-sub", "Temporários, caches e sobras de atualização. Senhas e logins dos navegadores ficam.");

  const note = document.getElementById("cleaner-admin-note");
  note.hidden = !blocked.length;
  if (blocked.length) {
    note.innerHTML = `
      <div class="t">${blocked.length === 1 ? "Só no modo administrador" : `${blocked.length} categorias só no modo administrador`}: ${escapeHtml(blocked.map(c => c.name.replace(/\s*\(.*\)$/, "")).join(", "))}.</div>
      <button class="btn" onclick="elevateToAdmin()">Reabrir como administrador</button>`;
  }

  document.getElementById("cleaner-categories-container").innerHTML = data.categories.map(cat => rowHtml({
    tag: "label",
    cls: cat.blocked ? "off" : "",
    left: `<input type="checkbox" class="junk-cat-check" value="${escapeHtml(cat.id)}" ${cat.default_checked && !cat.blocked ? "checked" : ""} ${cat.blocked ? "disabled" : ""} onchange="updateCleanButton()">`,
    title: escapeHtml(cat.name),
    desc: escapeHtml(cat.description),
    right: (cat.blocked ? '<span class="tag warn">Requer administrador</span>'
      : cat.safe === false ? '<span class="tag bad">Sem volta</span>' : "")
      + `<span class="v">${cat.blocked && cat.size_bytes === 0 ? "--" : escapeHtml(cat.size_formatted)}</span>`
  })).join("");
  document.getElementById("cleaner-foot").hidden = false;
  updateCleanButton();
}

function updateCleanButton() {
  const ids = Array.from(document.querySelectorAll(".junk-cat-check:checked")).map(el => el.value);
  const bytes = (lastJunkScan?.categories || []).filter(c => ids.includes(c.id)).reduce((sum, c) => sum + c.size_bytes, 0);
  setText("cleaner-selected", ids.length ? `${formatBytesJs(bytes)} selecionados` : "Nada selecionado");
  document.getElementById("btn-clean-junk").disabled = !ids.length;
}

async function cleanSelectedJunk() {
  const checked = Array.from(document.querySelectorAll(".junk-cat-check:checked")).map(el => el.value);
  if (!checked.length) {
    showToast("Selecione pelo menos uma categoria para limpar.", "error");
    return;
  }
  const cats = (lastJunkScan?.categories || []).filter(c => checked.includes(c.id));
  const totalBytes = cats.reduce((s, c) => s + c.size_bytes, 0);
  const ok = await confirmDialog({
    title: "Limpar os arquivos selecionados?",
    message: cats.length === 1 ? "Esta categoria será limpa:" : `Estas ${cats.length} categorias serão limpas:`,
    items: cats.map(c => ({ name: c.name, detail: c.size_formatted })),
    total: `Até ${formatBytesJs(totalBytes)} serão liberados`,
    note: checked.includes("recycle_bin")
      ? "Esvaziar a Lixeira é permanente. Arquivos em uso por outros programas são mantidos."
      : "Arquivos em uso por outros programas são mantidos automaticamente.",
    confirmLabel: "Limpar"
  });
  if (!ok) return;

  const btnClean = document.getElementById("btn-clean-junk");
  btnClean.disabled = true;
  btnClean.innerHTML = `<span class="spinner"></span> Limpando`;

  try {
    const res = await fetch("/api/cleaner/clean", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ categories: checked })
    });
    const data = await res.json();
    renderCleanResult(data);
    showToast(`Limpeza concluída: ${data.formatted_freed} liberados.`, "success");
    btnClean.textContent = "Limpar selecionados";
    await loadHistoryStats();
    await scanJunkFiles({ keepResult: true });
  } catch (e) {
    showToast("Não foi possível concluir a limpeza.", "error");
  } finally {
    btnClean.textContent = "Limpar selecionados";
    updateCleanButton();
  }
}

function renderCleanResult(data) {
  const el = document.getElementById("cleaner-result");
  const kept = data.skipped_in_use > 0
    ? ` ${fmtInt(data.skipped_in_use)} estavam em uso por outros programas e ficaram.` : "";
  const keptWhy = (c) => [
    c.skipped_in_use > 0 ? `${fmtInt(c.skipped_in_use)} em uso` : "",
    c.kept_recent > 0 ? `${fmtInt(c.kept_recent)} das últimas 24 horas` : ""
  ].filter(Boolean).join(" e ");
  el.innerHTML = `<div class="list">
    <div class="row result">
      <strong>${escapeHtml(data.formatted_freed)}</strong>
      <span class="t">liberados, com ${fmtInt(data.files_removed)} arquivos removidos.${kept}</span>
      <button class="btn" onclick="document.getElementById('cleaner-result').hidden = true">Fechar</button>
    </div>
    ${data.categories.map(c => rowHtml({
      title: escapeHtml(c.name),
      desc: c.skipped_no_admin ? "Pulada: requer administrador"
        : keptWhy(c) && `Ficaram ${keptWhy(c)}`,
      right: `<span class="v">${escapeHtml(c.formatted_freed)}</span>`
    })).join("")}
  </div>`;
  el.hidden = false;
}

function formatBytesJs(b) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (b >= 1024 && i < units.length - 1) { b /= 1024; i++; }
  return i === 0 ? `${Math.round(b)} B` : `${b.toFixed(1).replace(".", ",")} ${units[i]}`;
}
const formatBytes = formatBytesJs;

// ================= LARGE FILES SCANNER =================
let pendingLargePath = ""; // drive asked for by an alert before the list of drives arrived

async function loadScannerPresets() {
  try {
    const res = await fetch("/api/scanner/presets");
    const data = await res.json();
    const presets = data.presets || [];
    const drives = presets.filter(p => p.kind === "drive");
    const folders = presets.filter(p => p.kind !== "drive");

    const buildOptionsHtml = (includeDefault) => {
      let html = includeDefault ? `<option value="">Pastas principais do usuário</option>` : "";
      if (drives.length) {
        html += `<optgroup label="Discos">${drives.map(p => `<option value="${escapeHtml(p.path)}">${escapeHtml(p.name)}</option>`).join("")}</optgroup>`;
      }
      if (folders.length) {
        html += `<optgroup label="Pastas">${folders.map(p => `<option value="${escapeHtml(p.path)}">${escapeHtml(p.name)}</option>`).join("")}</optgroup>`;
      }
      return html;
    };

    const sel = document.getElementById("lf-preset-select");
    if (sel && presets.length) {
      sel.innerHTML = buildOptionsHtml(false);
      // Default to first quick user folder if present, otherwise first drive
      const defaultPreset = folders[0] || drives[0] || presets[0];
      sel.value = defaultPreset.path;
      const customInput = document.getElementById("lf-custom-path");
      if (customInput) customInput.value = defaultPreset.path;
    }

    const dupSel = document.getElementById("dup-preset-select");
    if (dupSel && presets.length) {
      dupSel.innerHTML = buildOptionsHtml(true);
    }

    const drivesEl = document.getElementById("lf-drive-pills");
    drivesEl.innerHTML = [
      ...drives.map(d => ({
        path: d.path,
        title: `Disco ${d.drive || d.path}`,
        sub: d.total_gb != null ? `${fmtNum(d.free_gb, 0)} GB livres de ${fmtNum(d.total_gb, 0)}` : ""
      })),
      ...(folders[0] ? [{ path: folders[0].path, title: folders[0].name, sub: folders[0].path }] : [])
    ].map(b => `<button type="button" data-path="${escapeHtml(b.path)}"><b>${escapeHtml(b.title)}</b>${escapeHtml(b.sub)}</button>`).join("");
    drivesEl.querySelectorAll("button").forEach(btn => btn.addEventListener("click", () => selectLargeFilesPath(btn.dataset.path)));
    if (pendingLargePath) selectLargeFilesPath(pendingLargePath);
    else syncDrivePillsFromInput();
  } catch (e) {}
}

function selectLargeFilesPath(path) {
  if (!path) return;
  pendingLargePath = path;
  const input = document.getElementById("lf-custom-path");
  const sel = document.getElementById("lf-preset-select");
  if (input) input.value = path;
  if (sel) {
    const match = Array.from(sel.options).find(o => o.value.toLowerCase() === path.toLowerCase());
    if (match) sel.value = match.value;
  }
  syncDrivePillsFromInput();
}

function syncDrivePillsFromInput() {
  const input = document.getElementById("lf-custom-path");
  const cur = (input ? input.value.trim() : "").toLowerCase();
  document.querySelectorAll("#lf-drive-pills button").forEach(btn => {
    btn.setAttribute("aria-pressed", String(Boolean(cur) && btn.dataset.path.toLowerCase() === cur));
  });
}

function onPresetChange() {
  const val = document.getElementById("lf-preset-select").value;
  if (val) {
    document.getElementById("lf-custom-path").value = val;
    syncDrivePillsFromInput();
  }
}

function onDupPresetChange() {
  const sel = document.getElementById("dup-preset-select");
  const input = document.getElementById("dup-custom-path");
  if (sel && input) {
    input.value = sel.value || "";
  }
}

let lfSafetyFilter = "all";

async function scanLargeFiles() {
  const targetPath = document.getElementById("lf-custom-path").value.trim();
  const minSizeMb = parseInt(document.getElementById("lf-min-size").value, 10) || 100;
  const catFilter = document.getElementById("lf-category").value;
  const btn = document.getElementById("btn-scan-large");
  const list = document.getElementById("lf-list");

  btn.disabled = true;
  lfSafetyFilter = "all";
  document.getElementById("lf-summary-grid").style.display = "none";
  document.getElementById("lf-safety-bar").style.display = "none";
  document.getElementById("lf-foot").hidden = true;
  list.hidden = true;

  try {
    const data = await runScanJob("/api/jobs/large-files",
      { target_path: targetPath || null, min_size_mb: minSizeMb, category_filter: catFilter },
      "lf-progress",
      p => `${fmtInt(p.scanned)} arquivos analisados, ${fmtInt(p.found)} grandes encontrados`);
    if (!data) {
      lastLargeFiles = [];
      list.innerHTML = emptyHtml("Busca cancelada", "Ajuste o local ou o tamanho mínimo e procure de novo.");
      showToast("Busca cancelada.", "info");
      return;
    }
    renderLargeFiles(data, minSizeMb);
  } catch (e) {
    list.innerHTML = emptyHtml("Não foi possível concluir a busca", "Confira se a pasta existe e tente de novo.");
    showToast(`Não foi possível procurar os arquivos: ${e.message}`, "error");
  } finally {
    btn.disabled = false;
    list.hidden = false;
  }
}

const lfLevel = (f) => f.safety_level || (f.protected ? "system" : "review");

function renderLargeFiles(data, minSizeMb) {
  lastLargeFiles = data.files || [];
  if (!lastLargeFiles.length) {
    document.getElementById("lf-list").innerHTML = emptyHtml(`Nenhum arquivo maior que ${minSizeMb} MB`, "Tente outro disco ou um tamanho menor.");
    return;
  }

  document.getElementById("lf-summary-grid").style.display = "";
  document.getElementById("lf-categories-bars").innerHTML = (data.categories || []).map(c => rowHtml({
    title: escapeHtml(c.category),
    desc: `${fmtInt(c.count)} arquivos, ${fmtNum(c.percent)}% do total`,
    right: `<span class="v">${escapeHtml(c.size_formatted)}</span>`
  })).join("");
  const top = (data.top_folders || []).slice(0, 5);
  const topEl = document.getElementById("lf-top-folders");
  topEl.innerHTML = top.map((f, idx) => rowHtml({
    title: escapeHtml(f.folder.split(/[\\/]/).filter(Boolean).pop() || f.folder),
    desc: escapeHtml(f.folder),
    right: `<span class="v">${escapeHtml(f.size_formatted)}</span><button class="btn" data-idx="${idx}">Abrir</button>`
  })).join("") || emptyHtml("", "Nenhuma pasta com vários arquivos grandes.");
  topEl.querySelectorAll("[data-idx]").forEach(btn =>
    btn.addEventListener("click", () => openPathInExplorer(top[Number(btn.dataset.idx)].folder)));

  renderLargeFilesSafetyBar();
  renderLargeFilesList();
}

function setLfSafetyFilter(level) {
  lfSafetyFilter = level;
  renderLargeFilesSafetyBar();
  renderLargeFilesList();
}

function renderLargeFilesSafetyBar() {
  const stats = {};
  lastLargeFiles.forEach(f => ["all", lfLevel(f)].forEach(k => {
    stats[k] = stats[k] || { count: 0, bytes: 0 };
    stats[k].count += 1;
    stats[k].bytes += f.size_bytes || 0;
  }));
  const labels = { all: "Todos", safe: "Pode apagar", review: "Conferir antes", avoid: "Não apagar", system: "Do Windows" };
  const bar = document.getElementById("lf-safety-bar");
  bar.style.display = "";
  bar.innerHTML = `<div class="seg" role="group" aria-label="Filtrar por segurança">${Object.keys(labels).filter(k => stats[k]).map(k =>
    `<button type="button" class="seg-btn ${lfSafetyFilter === k ? "active" : ""}" onclick="setLfSafetyFilter('${k}')" title="${formatBytesJs(stats[k].bytes)}">${labels[k]} (${stats[k].count})</button>`
  ).join("")}</div>`;
}

function renderLargeFilesList() {
  const tones = { safe: "ok", review: "", avoid: "bad", system: "warn" };
  document.getElementById("lf-list").innerHTML = lastLargeFiles
    .map((f, idx) => ({ f, idx }))
    .filter(({ f }) => lfSafetyFilter === "all" || lfLevel(f) === lfSafetyFilter)
    .map(({ f, idx }) => {
      const lvl = lfLevel(f);
      const reason = f.safety_reason || f.protection_reason || "";
      return rowHtml({
        left: `<input type="checkbox" class="lf-row-check" data-idx="${idx}" data-safety="${escapeHtml(lvl)}" aria-label="Marcar ${escapeHtml(f.name)}" ${f.protected ? "disabled" : ""} onchange="updateLargeFilesFoot()">`,
        title: escapeHtml(f.name),
        desc: `${escapeHtml(f.folder)}<br>${reason ? `${escapeHtml(reason)} ` : ""}Modificado em ${escapeHtml(f.modified)}.`,
        right: `<span class="tag ${tones[lvl] || ""}">${escapeHtml(f.safety_label || (f.protected ? "Do Windows" : "Conferir"))}</span>
          <span class="v">${escapeHtml(f.size_formatted)}</span>
          <button class="btn" onclick="openFileByIdx(${idx})">Abrir pasta</button>`
      });
    }).join("");
  document.getElementById("lf-check-all").checked = false;
  document.getElementById("lf-foot").hidden = false;
  updateLargeFilesFoot();
}

const checkedLargeFiles = () => Array.from(document.querySelectorAll(".lf-row-check:checked"))
  .map(cb => lastLargeFiles[Number(cb.dataset.idx)]).filter(Boolean);

function updateLargeFilesFoot() {
  const files = checkedLargeFiles();
  const bytes = files.reduce((sum, f) => sum + (f.size_bytes || 0), 0);
  setText("lf-selected", files.length
    ? `${files.length === 1 ? "1 arquivo selecionado" : `${files.length} arquivos selecionados`}, ${formatBytesJs(bytes)}` : "Marcar todos");
  document.querySelectorAll("#lf-foot .btn").forEach(b => { b.disabled = !files.length; });
}

function toggleAllLargeFiles(checked) {
  let skippedAvoid = 0;
  document.querySelectorAll(".lf-row-check:not(:disabled)").forEach(cb => {
    const lvl = cb.getAttribute("data-safety") || "review";
    if (checked && lvl === "avoid" && lfSafetyFilter !== "avoid") {
      cb.checked = false;
      skippedAvoid += 1;
      return;
    }
    cb.checked = checked;
  });
  updateLargeFilesFoot();
  if (checked && skippedAvoid > 0) {
    showToast(skippedAvoid === 1 ? "1 arquivo de jogo ou programa ficou de fora." : `${skippedAvoid} arquivos de jogos ou programas ficaram de fora.`, "info");
  }
}

async function openPathInExplorer(pathStr) {
  await fetch("/api/scanner/open-explorer", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path: pathStr })
  });
}

function openFileByIdx(idx) {
  const f = lastLargeFiles[idx];
  if (f) openPathInExplorer(f.path);
}

function trashConfirmOptions(files, permanent) {
  const totalBytes = files.reduce((s, f) => s + (f.size_bytes || 0), 0);
  const n = files.length;
  const avoidFiles = files.filter(f => f.safety_level === "avoid");
  const items = files.map(f => ({
    name: f.name,
    detail: f.safety_level === "avoid" ? `${f.size_formatted}, ${f.safety_label || "não apagar"}` : f.size_formatted,
  }));
  const avoidNote = avoidFiles.length
    ? `${avoidFiles.length === 1 ? "1 arquivo pertence" : `${avoidFiles.length} arquivos pertencem`} a jogos, máquinas virtuais ou programas instalados. Sem eles o programa pode parar de abrir. Para liberar espaço de um jogo, desinstale o jogo inteiro.`
    : "";
  if (permanent) {
    return {
      title: avoidFiles.length
        ? "Excluir de vez arquivos de jogos ou programas?"
        : (n === 1 ? "Excluir este arquivo de vez?" : `Excluir ${n} arquivos de vez?`),
      message: "Os arquivos abaixo serão apagados do disco:",
      items,
      total: `${formatBytesJs(totalBytes)} no total`,
      note: avoidNote ? `${avoidNote} Além disso, eles não passam pela Lixeira e não podem ser recuperados.` : "Eles não passam pela Lixeira e não podem ser recuperados.",
      confirmLabel: n === 1 ? "Excluir arquivo" : `Excluir ${n} arquivos`,
      tone: "danger"
    };
  }
  return {
    title: avoidFiles.length
      ? "Mover arquivos de jogos ou programas para a Lixeira?"
      : (n === 1 ? "Mover para a Lixeira?" : `Mover ${n} arquivos para a Lixeira?`),
    message: "Os arquivos abaixo vão para a Lixeira do Windows:",
    items,
    total: `${formatBytesJs(totalBytes)} no total`,
    note: avoidNote || "Você pode restaurá-los pela Lixeira enquanto ela não for esvaziada.",
    confirmLabel: avoidFiles.length ? "Mover mesmo assim" : "Mover para a Lixeira",
    tone: avoidFiles.length ? "danger" : "primary"
  };
}

async function removeSelectedLargeFiles(permanent) {
  const files = checkedLargeFiles();
  if (!files.length) {
    showToast("Marque pelo menos um arquivo.", "error");
    return;
  }
  if (!(await confirmDialog(trashConfirmOptions(files, permanent)))) return;

  await removeFilesApi(files.map(f => f.path), permanent);
  await scanLargeFiles();
}

async function removeFilesApi(paths, permanent) {
  try {
    const res = await fetch("/api/scanner/remove-files", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths, permanent })
    });
    const data = await res.json();
    if (data.removed_count > 0) {
      const what = data.removed_count === 1 ? "1 arquivo" : `${data.removed_count} arquivos`;
      const one = data.removed_count === 1;
      showToast(permanent
        ? `${what} ${one ? "excluído" : "excluídos"}, ${data.formatted_freed} liberados.`
        : `${what} (${data.formatted_freed}) na Lixeira. O espaço volta quando ela for esvaziada.`, "success");
      await loadHistoryStats();
    }
    if (data.errors && data.errors.length) {
      showToast(data.errors[0], "error");
    }
  } catch (e) {
    showToast("Não foi possível remover os arquivos.", "error");
  }
}

// ================= DUPLICATES SCANNER =================
const DUP_PLACEHOLDER = `<div class="list">${emptyHtml("", "Clique em Procurar para achar arquivos idênticos guardados em mais de um lugar.")}</div>`;
document.getElementById("dup-groups-container").innerHTML = DUP_PLACEHOLDER;

async function scanDuplicates() {
  const targetPath = document.getElementById("dup-custom-path").value.trim();
  const minKb = parseInt(document.getElementById("dup-min-kb").value, 10) || 100;
  const btn = document.getElementById("btn-scan-dup");
  const container = document.getElementById("dup-groups-container");

  btn.disabled = true;
  document.getElementById("dup-foot").hidden = true;
  container.innerHTML = "";

  try {
    const data = await runScanJob("/api/jobs/duplicates",
      { target_path: targetPath || null, min_size_kb: minKb },
      "dup-progress",
      p => p.total ? `${fmtInt(p.done)} de ${fmtInt(p.total)} arquivos` : `${fmtInt(p.scanned)} arquivos listados`);
    if (!data) {
      lastDupGroups = [];
      container.innerHTML = DUP_PLACEHOLDER;
      showToast("Busca cancelada.", "info");
      return;
    }
    renderDuplicates(data);
  } catch (e) {
    container.innerHTML = DUP_PLACEHOLDER;
    showToast(`Não foi possível procurar duplicados: ${e.message}`, "error");
  } finally {
    btn.disabled = false;
  }
}

function renderDuplicates(data) {
  const container = document.getElementById("dup-groups-container");
  lastDupGroups = data.groups || [];
  if (!lastDupGroups.length) {
    container.innerHTML = `<div class="list">${emptyHtml("Nenhum arquivo duplicado", "As pastas analisadas não têm cópias idênticas.")}</div>`;
    return;
  }

  container.innerHTML = lastDupGroups.map((g, gi) => `<div class="list dup-group">
    ${rowHtml({
      title: escapeHtml(g.name),
      desc: `${g.count} cópias de ${escapeHtml(g.size_formatted)}`,
      right: `<span class="v">${escapeHtml(g.wasted_formatted)}<small>a mais</small></span>`
    })}
    ${g.files.map((f, fi) => `<div class="row">
      <input type="checkbox" class="dup-file-check" data-group="${gi}" data-file="${fi}" aria-label="Marcar ${escapeHtml(f.path)}" ${isSafeExtraCopy(f) ? "checked" : ""}>
      <span class="t"><span>${escapeHtml(f.path)}</span><span class="d">Modificado em ${escapeHtml(f.modified)}${f.safety_level === "avoid" && f.safety_reason ? `. ${escapeHtml(f.safety_reason)}` : ""}</span></span>
      ${f.safety_level === "avoid" ? `<span class="tag bad">${escapeHtml(f.safety_label)}</span>` : ""}
      <span class="tag ${f.is_original ? "ok" : ""}">${f.is_original ? "Original" : "Cópia"}</span>
      <button class="btn dup-open-btn" data-group="${gi}" data-file="${fi}">Abrir pasta</button>
    </div>`).join("")}
  </div>`).join("");
  document.getElementById("dup-foot").hidden = false;
  updateDupFoot();
}

function updateDupFoot() {
  const checked = Array.from(document.querySelectorAll(".dup-file-check:checked"));
  const bytes = checked.reduce((sum, cb) => sum + (lastDupGroups[Number(cb.dataset.group)].size_bytes || 0), 0);
  setText("dup-summary-text", checked.length
    ? `${checked.length === 1 ? "1 cópia selecionada" : `${checked.length} cópias selecionadas`}, ${formatBytesJs(bytes)}` : "Nada selecionado");
  document.getElementById("btn-trash-dups").disabled = !checked.length;
}

document.getElementById("dup-groups-container").addEventListener("change", updateDupFoot);
document.getElementById("dup-groups-container").addEventListener("click", (e) => {
  const btn = e.target.closest(".dup-open-btn");
  if (btn) openPathInExplorer(lastDupGroups[Number(btn.dataset.group)].files[Number(btn.dataset.file)].path);
});

// Copies inside games, apps and virtual machines are needed where they are, even when identical
function isSafeExtraCopy(f) {
  return !f.is_original && f.safety_level !== "avoid";
}

function autoSelectDuplicateCopies() {
  let kept = 0;
  document.querySelectorAll(".dup-file-check").forEach(cb => {
    const f = lastDupGroups[Number(cb.getAttribute("data-group"))].files[Number(cb.getAttribute("data-file"))];
    cb.checked = isSafeExtraCopy(f);
    if (!f.is_original && !cb.checked) kept++;
  });
  updateDupFoot();
  showToast(`Uma cópia de cada arquivo fica.${kept ? ` ${kept} de jogos ou programas ficaram de fora.` : ""}`, "info");
}

async function trashSelectedDuplicates() {
  const files = Array.from(document.querySelectorAll(".dup-file-check:checked")).map(cb => {
    const g = lastDupGroups[Number(cb.getAttribute("data-group"))];
    const f = g && g.files[Number(cb.getAttribute("data-file"))];
    return f ? { name: f.path, path: f.path, size_bytes: g.size_bytes, size_formatted: g.size_formatted, is_original: f.is_original, safety_level: f.safety_level, safety_label: f.safety_label } : null;
  }).filter(Boolean);
  if (!files.length) {
    showToast("Nenhuma cópia duplicada selecionada.", "error");
    return;
  }
  const opts = trashConfirmOptions(files, false);
  const originals = files.filter(f => f.is_original).length;
  if (originals) {
    opts.note = `${originals === 1 ? "1 arquivo marcado é o original" : `${originals} arquivos marcados são originais`} do grupo. ${opts.note}`;
  }
  if (!(await confirmDialog(opts))) return;
  await removeFilesApi(files.map(f => f.path), false);
  await scanDuplicates();
}


// ================= INACTIVE NODE_MODULES CLEANER =================
let currentNodeModules = [];

async function scanNodeModulesNow() {
  const btn = document.getElementById("btn-scan-nodemodules");
  const list = document.getElementById("nodemodules-list");
  const foot = document.getElementById("nodemodules-foot");
  btn.disabled = true;
  foot.hidden = true;
  list.innerHTML = loadingHtml("Procurando projetos parados há mais de 30 dias");

  try {
    const res = await fetch("/api/cleaner/dev/node-modules?days_inactive=30");
    const data = await res.json();
    currentNodeModules = data.projects || [];
    if (!currentNodeModules.length) {
      setText("nodemodules-summary", "Pastas node_modules paradas");
      list.innerHTML = emptyHtml("Nenhum projeto parado", "Todas as pastas node_modules encontradas são de projetos mexidos nos últimos 30 dias.");
      return;
    }
    setText("nodemodules-summary", `${data.total_formatted} em ${data.total_projects === 1 ? "1 projeto parado" : `${data.total_projects} projetos parados`}`);
    list.innerHTML = currentNodeModules.map((p, idx) => rowHtml({
      tag: "label",
      left: `<input type="checkbox" class="nm-project-cb" data-idx="${idx}" onchange="updateNodeModulesFoot()">`,
      title: escapeHtml(p.project_name),
      desc: `${escapeHtml(p.path)}<br>Sem mudança há ${p.days_inactive} dias`,
      right: `<span class="v">${escapeHtml(p.size_formatted)}</span>`
    })).join("");
    foot.hidden = false;
    updateNodeModulesFoot();
  } catch (e) {
    list.innerHTML = emptyHtml("Não foi possível procurar os projetos", "Tente de novo em instantes.");
  } finally {
    btn.disabled = false;
  }
}

function updateNodeModulesFoot() {
  const picked = Array.from(document.querySelectorAll(".nm-project-cb:checked")).map(cb => currentNodeModules[Number(cb.dataset.idx)]);
  const bytes = picked.reduce((sum, p) => sum + (p.size_bytes || 0), 0);
  setText("nodemodules-selected", picked.length ? `${formatBytesJs(bytes)} selecionados` : "Nada selecionado");
  document.getElementById("btn-clean-nodemodules").disabled = !picked.length;
}

async function cleanSelectedNodeModules() {
  const cbs = document.querySelectorAll(".nm-project-cb:checked");
  if (cbs.length === 0) {
    showToast("Selecione pelo menos um projeto para limpar.", "info");
    return;
  }

  const paths = Array.from(cbs).map(cb => {
    const idx = parseInt(cb.getAttribute("data-idx"));
    return currentNodeModules[idx].path;
  });

  const ok = await confirmDialog({
    title: "Mover node_modules para a Lixeira?",
    message: paths.length === 1 ? "1 pasta de um projeto parado." : `${paths.length} pastas de projetos parados.`,
    note: "Para voltar a um desses projetos, rode npm install na pasta dele.",
    confirmLabel: "Mover para a Lixeira"
  });
  if (!ok) return;

  const btn = document.getElementById("btn-clean-nodemodules");
  if (btn) btn.disabled = true;

  try {
    const res = await fetch("/api/cleaner/dev/node-modules/clean", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths })
    });
    const data = await res.json();
    if (data.success) {
      showToast(`${data.cleaned_formatted} na Lixeira. O espaço volta quando ela for esvaziada.`, "success");
      if (data.errors && data.errors.length) showToast(data.errors[0], "error");
      await loadHistoryStats();
      await scanNodeModulesNow();
    } else {
      showToast(data.errors && data.errors[0] ? data.errors[0] : "Não foi possível mover as pastas.", "error");
    }
  } catch (e) {
    showToast("Não foi possível mover as pastas.", "error");
  } finally {
    updateNodeModulesFoot();
  }
}
