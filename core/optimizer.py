import ctypes
from ctypes import wintypes
import os
import re
import subprocess
import time
import winreg
from typing import Any, Dict, Iterable, List, Optional, Set

import psutil

from core.cleaner import clean_junk
from core.health import format_bytes, is_admin
from core.history import record_action

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_SET_QUOTA = 0x0100


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Luid", _LUID), ("Attributes", wintypes.DWORD)]


def enable_windows_privilege(privilege_name: str) -> bool:
    """Turn on a privilege this process already holds. False when it does not hold it."""
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi32.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(_LUID)]
        advapi32.AdjustTokenPrivileges.argtypes = [
            wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_TOKEN_PRIVILEGES),
            wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
        ]
        TOKEN_ADJUST_PRIVILEGES = 0x0020
        TOKEN_QUERY = 0x0008
        SE_PRIVILEGE_ENABLED = 0x00000002

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, ctypes.byref(token)
        ):
            return False
        try:
            tp = _TOKEN_PRIVILEGES(PrivilegeCount=1, Attributes=SE_PRIVILEGE_ENABLED)
            if not advapi32.LookupPrivilegeValueW(None, privilege_name, ctypes.byref(tp.Luid)):
                return False
            ctypes.set_last_error(0)
            ok = advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(tp), 0, None, None)
            # It returns success even when nothing was granted: only the error code tells
            return bool(ok) and ctypes.get_last_error() == 0
        finally:
            kernel32.CloseHandle(token)
    except Exception:
        return False


def _standby_bytes() -> Optional[int]:
    """Size of the standby list (file cache Windows keeps in unused RAM), or None if unreadable."""
    try:
        import win32pdh

        query = win32pdh.OpenQuery()
        try:
            counters = [
                win32pdh.AddEnglishCounter(query, f"\\Memory\\Standby Cache {part} Bytes")
                for part in ("Normal Priority", "Reserve", "Core")
            ]
            win32pdh.CollectQueryData(query)
            return sum(int(win32pdh.GetFormattedCounterValue(c, win32pdh.PDH_FMT_LARGE)[1]) for c in counters)
        finally:
            win32pdh.CloseQuery(query)
    except Exception:
        return None


def _format_mb(mb: float) -> str:
    return f"{mb} MB" if mb < 1024 else f"{round(mb / 1024, 2)} GB"


def _default_excluded_pids() -> Set[int]:
    """PIDs whose working set must never be stripped (self, active game, audio/compositor)."""
    excluded: Set[int] = {os.getpid()}
    try:
        from core.game_booster import booster
        if booster.active_game and booster.active_game.get("pid"):
            excluded.add(int(booster.active_game["pid"]))
    except Exception:
        pass
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if hwnd:
            fg_pid = ctypes.c_ulong(0)
            ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
            if fg_pid.value:
                excluded.add(int(fg_pid.value))
    except Exception:
        pass
    return excluded


def purge_standby_list(
    record_in_history: bool = True,
    exclude_pids: Optional[Iterable[int]] = None,
) -> Dict[str, Any]:
    """Empty the Windows standby list (administrator only). Without the permission, frees the idle
    memory of background programs instead, and says so."""
    vm_before = psutil.virtual_memory()
    standby_before = _standby_bytes()

    enable_windows_privilege("SeProfileSingleProcessPrivilege")

    purged_kernel = False
    try:
        cmd = ctypes.c_int(4)  # MemoryPurgeStandbyList = 4
        purged_kernel = ctypes.windll.ntdll.NtSetSystemInformation(80, ctypes.byref(cmd), ctypes.sizeof(cmd)) == 0
    except Exception:
        pass

    trimmed_processes = 0
    if purged_kernel:
        # Standby memory already counts as available, so "RAM in use" does not move: measure the list.
        time.sleep(0.3)
        standby_after = _standby_bytes()
        freed_bytes = max(0, standby_before - standby_after) if None not in (standby_before, standby_after) else 0
        vm_after = psutil.virtual_memory()
    else:
        ram_res = optimize_ram(record_in_history=False, exclude_pids=exclude_pids)
        trimmed_processes = ram_res["trimmed_processes"]
        freed_bytes = ram_res["freed_bytes"]
        vm_after = psutil.virtual_memory()

    freed_mb = round(freed_bytes / (1024 * 1024), 1)
    freed_formatted = _format_mb(freed_mb)
    if purged_kernel:
        message = f"Standby List esvaziada: {freed_formatted} de cache de arquivos descartados."
    else:
        message = (
            f"A Standby List não foi limpa: o Windows exige administrador. "
            f"No lugar, {freed_formatted} ociosos foram liberados de {trimmed_processes} programas."
        )

    if record_in_history:
        record_action(
            action_type="standby_purge",
            title="Limpeza da Standby List" if purged_kernel else "Memória ociosa liberada",
            details=message,
            # Cache that was already available is not RAM recovered
            ram_freed_mb=0 if purged_kernel else freed_mb,
        )

    return {
        "success": True,
        "purged_kernel_standby": purged_kernel,
        "message": message,
        "freed_bytes": freed_bytes,
        "freed_mb": freed_mb,
        "freed_formatted": freed_formatted,
        "percent_before": round(vm_before.percent, 1),
        "percent_after": round(vm_after.percent, 1),
        "trimmed_processes": trimmed_processes,
    }


def optimize_ram(
    record_in_history: bool = True,
    exclude_pids: Optional[Iterable[int]] = None,
) -> Dict[str, Any]:
    """Release the idle memory of background programs. The standby list is left alone: it is the
    disk cache, and emptying it makes games and programs read everything from disk again."""
    vm_before = psutil.virtual_memory()
    used_before = vm_before.used
    pct_before = vm_before.percent

    protected_pids = _default_excluded_pids()
    if exclude_pids:
        protected_pids.update(int(p) for p in exclude_pids if p)
    protected_names = {"dwm.exe", "audiodg.exe", "csrss.exe", "wininit.exe"}

    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi

    trimmed_count = 0
    for proc in psutil.process_iter(["pid", "name"]):
        pid = proc.info.get("pid")
        pname = (proc.info.get("name") or "").lower()
        if not pid or pid <= 4 or pid in protected_pids or pname in protected_names:
            continue
        handle = None
        try:
            handle = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA, False, int(pid))
            if handle:
                done = psapi.EmptyWorkingSet(handle)
                if not done:
                    done = kernel32.SetProcessWorkingSetSize(handle, ctypes.c_size_t(-1), ctypes.c_size_t(-1))
                if done:
                    trimmed_count += 1
        except Exception:
            pass
        finally:
            if handle:
                kernel32.CloseHandle(handle)

    time.sleep(0.35)
    vm_after = psutil.virtual_memory()
    used_after = vm_after.used
    pct_after = vm_after.percent

    freed_bytes = max(0, used_before - used_after)
    freed_mb = round(freed_bytes / (1024 * 1024), 1)

    if record_in_history:
        record_action(
            action_type="ram_boost",
            title="Memória liberada",
            details=f"Liberados {freed_mb} MB de RAM ({pct_before:.1f}% → {pct_after:.1f}%) em {trimmed_count} processos",
            ram_freed_mb=freed_mb,
        )

    return {
        "freed_bytes": freed_bytes,
        "freed_mb": freed_mb,
        "freed_formatted": _format_mb(freed_mb),
        "percent_before": round(pct_before, 1),
        "percent_after": round(pct_after, 1),
        "used_before_gb": round(used_before / (1024**3), 2),
        "used_after_gb": round(used_after / (1024**3), 2),
        "trimmed_processes": trimmed_count,
    }


def optimize_network(record_in_history: bool = True) -> Dict[str, Any]:
    steps = []
    # 1. Flush DNS
    try:
        r1 = subprocess.run(
            ["ipconfig", "/flushdns"],
            capture_output=True,
            text=True,
            encoding="oem",
            errors="replace",
            timeout=6,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        steps.append({"step": "Limpeza de Cache DNS (ipconfig /flushdns)", "success": r1.returncode == 0})
    except Exception:
        steps.append({"step": "Limpeza de Cache DNS (ipconfig /flushdns)", "success": False})

    # 2. NetBIOS cache purge
    try:
        r2 = subprocess.run(
            ["nbtstat", "-R"],
            capture_output=True,
            text=True,
            encoding="oem",
            errors="replace",
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        steps.append({"step": "Recarga de Cache de Nomes NetBIOS", "success": r2.returncode == 0})
    except Exception:
        pass

    pings = run_ping_test()
    dns_flushed = steps[0]["success"]

    if record_in_history:
        cf = pings.get("cloudflare_ms")
        record_action(
            action_type="network",
            title="Rede e cache DNS",
            details=(
                f"{'Cache DNS limpo' if dns_flushed else 'O cache DNS não pôde ser limpo'}. "
                f"Latência até a Cloudflare: {f'{cf} ms' if cf is not None else 'sem resposta'}"
            ),
        )

    return {
        "success": dns_flushed,
        "dns_flushed": dns_flushed,
        "steps": steps,
        "pings": pings,
    }


def run_ping_test() -> Dict[str, Any]:
    targets = {
        "cloudflare": ("1.1.1.1", "Cloudflare DNS (1.1.1.1)"),
        "google": ("8.8.8.8", "Google DNS (8.8.8.8)"),
    }
    results: Dict[str, Any] = {"cloudflare_ms": None, "google_ms": None, "details": []}

    for key, (ip, label) in targets.items():
        latency_ms = None
        try:
            res = subprocess.run(
                ["ping", "-n", "2", "-w", "1500", ip],
                capture_output=True,
                text=True,
                encoding="oem",
                errors="replace",
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            out = res.stdout
            # Match time=12ms or tempo=12ms or time<1ms
            matches = re.findall(r"(?:time|tempo)[=<]\s*(\d+)\s*ms", out, re.IGNORECASE)
            if matches:
                vals = [int(m) for m in matches]
                latency_ms = round(sum(vals) / len(vals), 1)
        except Exception:
            pass

        results[f"{key}_ms"] = latency_ms
        status = "Excelente" if (latency_ms is not None and latency_ms < 30) else ("Bom" if (latency_ms is not None and latency_ms < 75) else ("Alto" if latency_ms is not None else "Sem resposta"))
        results["details"].append(
            {
                "label": label,
                "ip": ip,
                "latency_ms": latency_ms,
                "status": status,
            }
        )

    return results


def get_power_plans() -> Dict[str, Any]:
    plans = []
    active_guid = None
    try:
        res = subprocess.run(
            ["powercfg", "/list"],
            capture_output=True,
            text=True,
            encoding="oem",
            errors="replace",
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        for line in res.stdout.splitlines():
            m = re.search(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\s+\((.+?)\)(\s*\*)?", line)
            if m:
                guid = m.group(1).lower()
                name = m.group(2).strip()
                is_active = bool(m.group(3))
                if is_active:
                    active_guid = guid
                plans.append({"guid": guid, "name": name, "active": is_active})
    except Exception:
        pass
    return {"active_guid": active_guid, "plans": plans}


def set_power_plan(guid: str) -> Dict[str, Any]:
    """Switch to one of the plans Windows lists. Anything else is refused."""
    from core.game_booster import _set_active_power_plan

    names = {p["guid"]: p["name"] for p in get_power_plans()["plans"]}
    guid = str(guid).strip().lower()
    if guid not in names:
        return {"success": False, "message": "Este plano de energia não existe neste PC.", **get_power_plans()}
    _set_active_power_plan(guid)
    after = get_power_plans()
    ok = after["active_guid"] == guid
    return {
        "success": ok,
        "message": f"Plano de energia: {names[guid]}." if ok else "O Windows não aceitou a troca do plano de energia.",
        **after,
    }


def activate_turbo_mode() -> Dict[str, Any]:
    from core.game_booster import _find_best_performance_plan, _get_active_power_plan, _set_active_power_plan

    # 1. Turn on the High or Ultimate Performance plan, and check that Windows accepted it
    target_guid = _find_best_performance_plan()
    plan_active = bool(target_guid) and (
        _get_active_power_plan() == target_guid
        or (_set_active_power_plan(target_guid) and _get_active_power_plan() == target_guid)
    )
    plan_label = None
    if plan_active:
        names = {p["guid"]: p["name"] for p in get_power_plans().get("plans", [])}
        plan_label = names.get(target_guid) or "Alto desempenho"

    # 2. Optimize RAM
    ram_res = optimize_ram(record_in_history=False)

    # 3. Lower priority of background updaters / non-essential hogs
    throttled_procs = []
    bg_candidates = {
        "onedrive.exe",
        "searchindexer.exe",
        "compattelrunner.exe",
        "msedgewebview2.exe",
        "widgets.exe",
        "yourphone.exe",
        "phoneexperiencehost.exe",
    }
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            if pname in bg_candidates:
                p = psutil.Process(proc.info["pid"])
                p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
                throttled_procs.append(proc.info["name"])
        except Exception:
            continue

    record_action(
        action_type="turbo",
        title="Modo turbo ativado",
        details=f"{f'Plano {plan_label} ativo' if plan_label else 'O plano de energia não mudou'} + {ram_res['freed_mb']} MB de RAM liberados + {len(throttled_procs)} processos em 2º plano contidos",
        ram_freed_mb=ram_res["freed_mb"],
    )

    return {
        "success": True,
        "power_plan": plan_label,
        "ram_freed_mb": ram_res["freed_mb"],
        "ram_percent_after": ram_res["percent_after"],
        "throttled_processes": list(set(throttled_procs)),
    }


def quick_boost() -> Dict[str, Any]:
    """Quick maintenance from the home screen: RAM + Safe Temps + DNS."""
    ram_res = optimize_ram(record_in_history=False)
    clean_res = clean_junk(["user_temp", "win_temp", "thumbnails"], record_in_history=False)
    net_res = optimize_network(record_in_history=False)

    record_action(
        action_type="quick_boost",
        title="Manutenção rápida",
        details=(
            f"RAM liberada: {ram_res['freed_mb']} MB | "
            f"Lixo removido: {clean_res['formatted_freed']} ({clean_res['files_removed']} arquivos) | "
            f"{'Cache DNS limpo' if net_res['dns_flushed'] else 'O cache DNS não pôde ser limpo'}"
        ),
        bytes_cleaned=clean_res["bytes_freed"],
        ram_freed_mb=ram_res["freed_mb"],
        files_removed=clean_res["files_removed"],
    )

    return {
        "success": True,
        "ram": ram_res,
        "cleaner": clean_res,
        "network": net_res,
    }


def _read_reg_dword(root, subkey: str, name: str, default: int = 0) -> int:
    try:
        with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, name)
            return int(val)
    except Exception:
        return default


def _read_reg_str(root, subkey: str, name: str, default: str = "") -> str:
    try:
        with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, name)
            return str(val)
    except Exception:
        return default


def _write_reg_value(root, subkey: str, name: str, value: Any, reg_type=winreg.REG_DWORD) -> bool:
    try:
        with winreg.CreateKeyEx(root, subkey, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, name, 0, reg_type, value)
        return True
    except Exception:
        return False


def get_windows_tweaks() -> List[Dict[str, Any]]:
    # 1. Game DVR background recording disabled
    dvr_enabled = _read_reg_dword(
        winreg.HKEY_CURRENT_USER,
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\GameDVR",
        "AppCaptureEnabled",
        default=1,
    )
    # 2. Menu Show Delay
    menu_delay = _read_reg_str(
        winreg.HKEY_CURRENT_USER,
        r"Control Panel\Desktop",
        "MenuShowDelay",
        default="400",
    )
    # 3. Visual FX Setting (2 = Best Performance, 3 = Custom, 1 = Best Appearance)
    vfx = _read_reg_dword(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects",
        "VisualFXSetting",
        default=0,
    )
    # 4. Suggestions / Ads in Windows Start & Settings
    ads_enabled = _read_reg_dword(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager",
        "SystemPaneSuggestionsEnabled",
        default=1,
    )
    # 5. Window Transparency Effects
    transparency = _read_reg_dword(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        "EnableTransparency",
        default=1,
    )

    return [
        {
            "id": "disable_game_dvr",
            "title": "Parar a gravação de jogos em segundo plano",
            "description": "O Xbox Game Bar deixa de gravar a tela o tempo todo. Gravar pelo OBS ou pela placa de vídeo continua funcionando.",
            "optimized": dvr_enabled == 0,
            "requires_admin": False,
        },
        {
            "id": "fast_menus",
            "title": "Abrir menus sem espera",
            "description": "A espera antes de um menu abrir cai de 400 para 20 ms.",
            "optimized": menu_delay.strip() in ("0", "10", "20"),
            "requires_admin": False,
        },
        {
            "id": "disable_transparency",
            "title": "Tirar a transparência das janelas",
            "description": "A barra de tarefas e as janelas ficam com fundo sólido, o que alivia placas de vídeo fracas.",
            "optimized": transparency == 0,
            "requires_admin": False,
        },
        {
            "id": "visual_fx_perf",
            "title": "Reduzir os efeitos visuais do Windows",
            "description": "Menos animações e sombras, dando preferência à velocidade.",
            "optimized": vfx == 2,
            "requires_admin": False,
        },
        {
            "id": "disable_suggestions",
            "title": "Parar sugestões e anúncios do Windows",
            "description": "Some com as sugestões de aplicativos no menu Iniciar.",
            "optimized": ads_enabled == 0,
            "requires_admin": False,
        },
    ]


def toggle_windows_tweak(tweak_id: str, enable_optimization: bool) -> Dict[str, Any]:
    ok = False
    label = tweak_id

    if tweak_id == "disable_game_dvr":
        label = "Otimização Xbox Game DVR"
        val = 0 if enable_optimization else 1
        ok1 = _write_reg_value(
            winreg.HKEY_CURRENT_USER,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\GameDVR",
            "AppCaptureEnabled",
            val,
            winreg.REG_DWORD,
        )
        ok2 = _write_reg_value(
            winreg.HKEY_CURRENT_USER,
            r"System\GameConfigStore",
            "GameDVR_Enabled",
            val,
            winreg.REG_DWORD,
        )
        ok = ok1 or ok2

    elif tweak_id == "fast_menus":
        label = "Resposta Instantânea de Menus"
        val_str = "20" if enable_optimization else "400"
        ok = _write_reg_value(
            winreg.HKEY_CURRENT_USER,
            r"Control Panel\Desktop",
            "MenuShowDelay",
            val_str,
            winreg.REG_SZ,
        )

    elif tweak_id == "disable_transparency":
        label = "Economia de Transparência Visual"
        val = 0 if enable_optimization else 1
        ok = _write_reg_value(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            "EnableTransparency",
            val,
            winreg.REG_DWORD,
        )

    elif tweak_id == "visual_fx_perf":
        label = "Efeitos Visuais para Desempenho"
        val = 2 if enable_optimization else 0
        ok = _write_reg_value(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\VisualEffects",
            "VisualFXSetting",
            val,
            winreg.REG_DWORD,
        )

    elif tweak_id == "disable_suggestions":
        label = "Bloqueio de Sugestões e Propaganda no Iniciar"
        val = 0 if enable_optimization else 1
        ok1 = _write_reg_value(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager",
            "SystemPaneSuggestionsEnabled",
            val,
            winreg.REG_DWORD,
        )
        ok2 = _write_reg_value(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\ContentDeliveryManager",
            "SubscribedContent-338389Enabled",
            val,
            winreg.REG_DWORD,
        )
        ok = ok1 or ok2

    if ok:
        state_str = "Ativado" if enable_optimization else "Restaurado ao padrão"
        record_action(
            action_type="tweak",
            title=f"Ajuste do Windows: {label}",
            details=f"Status: {state_str}",
        )

    return {
        "success": ok,
        "tweak_id": tweak_id,
        "optimized": enable_optimization,
        "tweaks": get_windows_tweaks(),
    }
