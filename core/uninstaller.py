"""Installed programs, official uninstaller launcher, and Revo-style Deep Clean leftover scanner."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import winreg

import psutil

from core.health import format_bytes, is_admin, is_link_or_junction
from core.history import get_data_dir, record_action
from core.trash import move_to_trash, path_size

_UNSAFE_UNINSTALL_CHARS = set("&|;<>^\r\n`")
_BLOCKED_UNINSTALL_BINS = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe", "mshta.exe",
}

UNINSTALL_REGISTRY_ROOTS = [
    (
        winreg.HKEY_LOCAL_MACHINE,
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
        "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
    ),
    (
        winreg.HKEY_LOCAL_MACHINE,
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        "HKLM\\SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
    ),
    (
        winreg.HKEY_CURRENT_USER,
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
        "HKCU\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall",
    ),
]


def _extract_uninstaller_exe(uninstall_str: str) -> Optional[str]:
    s = os.path.expandvars((uninstall_str or "").strip())
    if not s:
        return None
    m = re.match(r'^"([^"]+)"', s)
    if m:
        cand = m.group(1).strip()
    else:
        m2 = re.match(r'^([a-zA-Z]:\\[^"]*?\.(?:exe|bat|cmd|msi))\b', s, re.IGNORECASE)
        cand = m2.group(1).strip() if m2 else s.split()[0]
    if ":" in cand or cand.startswith("\\\\"):
        return cand
    return None


def _has_executable(folder: str, depth: int = 3) -> bool:
    """True when the folder still has a program in it, looking a few levels down."""
    try:
        with os.scandir(folder) as it:
            entries = list(it)
    except OSError:
        return False
    if any(e.name.lower().endswith(".exe") for e in entries):
        return True
    return depth > 0 and any(
        e.is_dir(follow_symlinks=False) and _has_executable(e.path, depth - 1) for e in entries
    )


def _is_ghost_program(uninstall_str: str, install_location: str = "") -> bool:
    """True when only the registry entry is left. A missing uninstaller alone is not enough: Steam
    without its uninstall.exe still works and still holds the user's games."""
    exe_path = _extract_uninstaller_exe(uninstall_str)
    if exe_path and Path(exe_path).name.lower() in ("msiexec.exe", "rundll32.exe", "cmd.exe", "powershell.exe"):
        exe_path = None
    loc = os.path.expandvars((install_location or "").strip().strip('"'))
    known = [p for p in (exe_path, loc) if p and (":" in p or p.startswith("\\\\"))]
    if not known:
        return False
    for p in known:
        # A program on a drive that is unplugged right now is not gone.
        drive = os.path.splitdrive(p)[0]
        if drive and not os.path.exists(drive + "\\"):
            return False
    if exe_path and os.path.exists(exe_path):
        return False
    if loc in known and os.path.isdir(loc) and os.listdir(loc):
        return False
    return not (exe_path and _has_executable(os.path.dirname(exe_path)))


def get_installed_programs() -> List[Dict[str, Any]]:
    seen_names = set()
    programs: List[Dict[str, Any]] = []

    for root, subkey, prefix in UNINSTALL_REGISTRY_ROOTS:
        try:
            with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as k:
                num_subkeys, _, _ = winreg.QueryInfoKey(k)
                for i in range(num_subkeys):
                    try:
                        sk_name = winreg.EnumKey(k, i)
                        with winreg.OpenKey(k, sk_name, 0, winreg.KEY_READ) as sk:
                            def _q(val_name, default=""):
                                try:
                                    v, _ = winreg.QueryValueEx(sk, val_name)
                                    return v
                                except Exception:
                                    return default

                            name = str(_q("DisplayName", "")).strip()
                            if not name or name in seen_names:
                                continue
                            system_comp = _q("SystemComponent", 0)
                            if system_comp == 1:
                                continue

                            uninstall_str = str(_q("UninstallString", "")).strip()
                            if not uninstall_str:
                                continue

                            seen_names.add(name)
                            publisher = str(_q("Publisher", "Desconhecido")).strip()
                            version = str(_q("DisplayVersion", "")).strip()
                            install_loc = str(_q("InstallLocation", "")).strip()
                            size_kb = _q("EstimatedSize", 0)
                            try:
                                size_bytes = int(size_kb) * 1024
                            except Exception:
                                size_bytes = 0

                            install_date = str(_q("InstallDate", "")).strip()
                            if len(install_date) == 8 and install_date.isdigit():
                                install_date = f"{install_date[6:8]}/{install_date[4:6]}/{install_date[0:4]}"

                            is_ghost = _is_ghost_program(uninstall_str, install_loc)

                            programs.append(
                                {
                                    "name": name,
                                    "publisher": publisher,
                                    "version": version,
                                    "size_bytes": size_bytes,
                                    "size_formatted": format_bytes(size_bytes) if size_bytes > 0 else "N/D",
                                    "install_date": install_date or "--",
                                    "uninstall_string": uninstall_str,
                                    "install_location": install_loc,
                                    "is_ghost": is_ghost,
                                    "registry_root": prefix.split("\\")[0],
                                    "registry_subkey": f"{subkey}\\{sk_name}",
                                }
                            )
                    except Exception:
                        continue
        except Exception:
            continue

    programs.sort(key=lambda x: (x["size_bytes"], x["name"].lower()), reverse=True)
    return programs


def _parse_uninstall_command(uninstall_string: str) -> Optional[List[str]]:
    """Parse a Windows registry UninstallString into an argv list without shell=True."""
    raw = os.path.expandvars((uninstall_string or "").strip())
    if not raw or (_UNSAFE_UNINSTALL_CHARS & set(raw)):
        return None

    exe_cand = _extract_uninstaller_exe(raw)
    if exe_cand and Path(exe_cand).exists():
        # Preserve unquoted paths containing spaces by slicing after the matched executable
        idx = raw.lower().find(exe_cand.lower())
        if idx != -1:
            end_idx = idx + len(exe_cand)
            if end_idx < len(raw) and raw[end_idx] == '"':
                end_idx += 1
            rest = raw[end_idx:].strip()
            try:
                args = [a.strip('"') for a in shlex.split(rest, posix=False)] if rest else []
            except ValueError:
                return None
            argv = [exe_cand] + args
        else:
            argv = [exe_cand]
    else:
        try:
            argv = [a.strip('"') for a in shlex.split(raw, posix=False)]
        except ValueError:
            return None

    if not argv or not argv[0]:
        return None

    exe_name = Path(argv[0]).name.lower()
    if exe_name in _BLOCKED_UNINSTALL_BINS:
        return None

    resolved_exe = argv[0] if Path(argv[0]).exists() else shutil.which(argv[0])
    if not resolved_exe:
        return None
    if Path(resolved_exe).suffix.lower() not in (".exe", ".msi"):
        return None

    argv[0] = resolved_exe
    return argv


def launch_uninstaller(uninstall_string: str, app_name: str = "") -> Dict[str, Any]:
    if not uninstall_string:
        return {"success": False, "message": "Comando de desinstalação vazio."}
    # Only run commands that the Windows registry actually lists as an uninstaller,
    # never an arbitrary string sent by the client.
    programs = get_installed_programs()
    matched = next((p for p in programs if p["uninstall_string"] == uninstall_string), None)
    if not matched:
        return {"success": False, "message": "Desinstalador não encontrado no registro do Windows. Atualize a lista e tente de novo."}

    if matched.get("is_ghost"):
        return {
            "success": False,
            "ghost_entry": True,
            "message": (
                f"Os arquivos de '{app_name or matched['name']}' já foram apagados do disco "
                f"(desinstalador inexistente). Use o Deep Clean para remover esse registro fantasma!"
            ),
        }

    exe = _extract_uninstaller_exe(uninstall_string)
    if exe and not os.path.exists(exe):
        return {
            "success": False,
            "message": (
                f"O desinstalador de '{app_name or matched['name']}' sumiu do disco, mas o programa ainda está lá. "
                "Instale-o de novo por cima e depois desinstale."
            ),
        }

    argv = _parse_uninstall_command(uninstall_string)
    if not argv:
        return {
            "success": False,
            "message": "O comando de desinstalação contém sintaxe não suportada ou bloqueada por segurança.",
        }

    try:
        subprocess.Popen(argv, shell=False)
        record_action(
            action_type="uninstall",
            title=f"Desinstalador Iniciado: {app_name}",
            details="O assistente oficial de desinstalação foi aberto.",
        )
        return {
            "success": True,
            "message": f"O desinstalador de '{app_name}' foi iniciado! Siga as instruções na janela que se abriu.",
        }
    except Exception as e:
        return {"success": False, "message": f"Erro ao abrir desinstalador: {str(e)}"}


# --- DEEP CLEAN / LEFTOVER SCANNER (Revo Uninstaller style) ---
STOPWORDS_LEFTOVERS = {
    "corporation", "corp", "inc", "ltd", "gmbh", "software", "system",
    "installer", "uninstaller", "edition", "x64", "x86", "win64", "win32",
    "setup", "client", "desktop", "application", "app", "community",
    "professional", "release", "update", "updater", "service", "services",
    "microsoft", "windows", "for", "the", "and", "version", "portable",
    "desconhecido", "unknown",
}

GENERIC_WORDS_LEFTOVERS = {
    "user", "data", "free", "tool", "tools", "player", "game", "games",
    "pro", "home", "main", "live", "view", "web", "net", "core", "code",
    "beta", "alpha", "pack", "plus", "launcher", "manager", "installer", "install",
    "setup", "update", "updater", "service", "client", "helper", "engine",
    "runtime", "driver", "suite", "software", "desktop", "assistant", "studio",
    "community",
}

PROTECTED_NAMES_LEFTOVERS = {
    "windows", "system32", "syswow64", "winsxs", "system", "users",
    "all users", "default", "public", "program files", "program files (x86)",
    "programdata", "appdata", "localappdata", "temp", "tmp", "microsoft",
    "desktop", "documents", "downloads", "music", "pictures", "videos",
    "start menu", "startup", "common files", "pulsepc", "google", "edge",
    "nvidia", "amd", "intel", "realtek",
}


# Words that say nothing about which program it is. Unlike STOPWORDS/GENERIC, the remaining words of
# the name are all required to match ("Visual Studio Code" must not match a "Visual Studio 2022" folder).
_NOISE_WORDS_LEFTOVERS = {
    "x64", "x86", "win64", "win32", "64", "32", "bit", "bits", "user", "machine", "inc", "ltd", "llc",
    "corp", "gmbh", "corporation", "edition", "version", "app", "the", "for", "and", "de", "do", "da",
}


def _name_words(name: str) -> List[str]:
    """Words of a program or folder name: "obsidian-updater" and "ObsidianUpdater" give the same."""
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name or "")
    return re.findall(r"[^\W_]+", spaced.lower())


def _extract_leftover_keywords(app_name: str) -> List[str]:
    """Words that identify the program, or [] when its name is too generic to search by.

    The publisher is not used: "Riot Games" or "Advanced Micro Devices" would match the folders of
    every other program of the same company (and "micro" even matched "Microsoft VS Code")."""
    clean = re.sub(r"\([^)]*\)|\bv?\d+(\.\d+)+\b", " ", app_name or "")
    words = [w for w in dict.fromkeys(_name_words(clean)) if w not in _NOISE_WORDS_LEFTOVERS and not w.isdigit()]
    generic = STOPWORDS_LEFTOVERS | GENERIC_WORDS_LEFTOVERS | PROTECTED_NAMES_LEFTOVERS
    if not any(len(w) >= 4 and w not in generic for w in words):
        return []
    return words


def _name_mentions(name: str, words: List[str]) -> bool:
    """True when every identifying word is a whole word of `name`, or both names are the same.
    Loose on purpose: used to leave out whatever may belong to an installed program."""
    found = _name_words(name)
    return bool(words) and (set(words) <= set(found) or "".join(found) == "".join(words))


def _name_matches(name: str, words: List[str]) -> bool:
    """Strict: `name` is the program's name, alone or followed by something ("obsidian-updater").
    "OpenSteamTool" is not a leftover of Steam."""
    found = _name_words(name)
    return bool(words) and (found[: len(words)] == words or "".join(found) == "".join(words))


def _iter_uninstall_entries():
    """Every program registered in Windows, including the ones hidden from the user's list."""
    for root, subkey, prefix in UNINSTALL_REGISTRY_ROOTS:
        try:
            with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as k:
                names = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
        except OSError:
            continue
        for sname in names:
            values = {}
            try:
                with winreg.OpenKey(root, f"{subkey}\\{sname}", 0, winreg.KEY_READ) as sk:
                    for field in ("DisplayName", "UninstallString", "InstallLocation", "DisplayIcon"):
                        try:
                            values[field] = str(winreg.QueryValueEx(sk, field)[0]).strip()
                        except OSError:
                            values[field] = ""
            except OSError:
                continue
            if not values["DisplayName"]:
                continue
            yield {
                "name": values["DisplayName"],
                "uninstall_string": values["UninstallString"],
                "install_location": os.path.expandvars(values["InstallLocation"].strip('"')),
                "icon": os.path.expandvars(values["DisplayIcon"].strip('"').rsplit(",", 1)[0].strip('"')),
                "is_ghost": _is_ghost_program(values["UninstallString"], values["InstallLocation"])
                if values["UninstallString"] else False,
                "root_name": prefix.split("\\")[0],
                "subkey": f"{subkey}\\{sname}",
                "display": f"{prefix}\\{sname}",
            }


def is_still_installed(app_name: str) -> bool:
    target = (app_name or "").strip().lower()
    return any(e["name"].lower() == target and not e["is_ghost"] for e in _iter_uninstall_entries())


def _paths_in_use(entries: List[Dict[str, Any]]) -> List[str]:
    """Folders that belong to installed programs, plus the folders of everything running now."""
    used = []
    for e in entries:
        exe = _extract_uninstaller_exe(e["uninstall_string"])
        for p in (e["install_location"], os.path.dirname(exe or ""), os.path.dirname(e["icon"])):
            if p and os.path.splitdrive(p)[0]:
                used.append(_norm_path(p))
    for proc in psutil.process_iter(["exe"]):
        exe = proc.info.get("exe")
        if exe:
            used.append(_norm_path(os.path.dirname(exe)))
    return used


def _holds_used_path(folder: str, used: List[str]) -> bool:
    folder = _norm_path(folder)
    return any(u == folder or u.startswith(folder + os.sep) for u in used)


def _shortcut_is_broken(lnk: Path) -> bool:
    """True only when the shortcut points to a file that no longer exists."""
    try:
        import pythoncom
        from win32com.shell import shell

        pythoncom.CoInitialize()
        try:
            link = pythoncom.CoCreateInstance(
                shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink
            )
            link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(lnk))
            target = link.GetPath(shell.SLGP_RAWPATH)[0]
        finally:
            pythoncom.CoUninitialize()
    except Exception:
        return False
    target = os.path.expandvars(target or "")
    drive = os.path.splitdrive(target)[0]
    return bool(target and drive and os.path.exists(drive + "\\") and not os.path.exists(target))


# What the last scan of each app found. clean_app_leftovers only touches items listed here, so a
# client can never ask for an arbitrary folder, file or registry key to be removed.
_LEFTOVER_TTL_S = 30 * 60
_leftover_lock = threading.Lock()
_leftover_allowed: Dict[str, Dict[str, Any]] = {}

# Characters that would break out of the quoted registry path in the elevated batch / reg.exe call.
_UNSAFE_REG_CHARS = set('"%\r\n\0')


def _norm_path(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _norm_reg(root_name: str, subkey: str) -> Tuple[str, str]:
    return (str(root_name).upper(), str(subkey).strip("\\").lower())


def _remember_leftover_scan(
    app_name: str,
    folders: List[Dict[str, Any]],
    files: List[Dict[str, Any]],
    keys: List[Dict[str, Any]],
) -> None:
    now = time.time()
    with _leftover_lock:
        for k in [k for k, v in _leftover_allowed.items() if now - v["ts"] > _LEFTOVER_TTL_S]:
            del _leftover_allowed[k]
        _leftover_allowed[(app_name or "").strip().lower()] = {
            "ts": now,
            "folders": {_norm_path(f["path"]) for f in folders},
            "files": {_norm_path(f["path"]) for f in files},
            "registry": {_norm_reg(k["root_name"], k["subkey"]) for k in keys},
        }


def _allowed_leftovers(app_name: str) -> Dict[str, Any]:
    with _leftover_lock:
        entry = _leftover_allowed.get((app_name or "").strip().lower())
        if entry and time.time() - entry["ts"] <= _LEFTOVER_TTL_S:
            return entry
    return {"folders": set(), "files": set(), "registry": set()}


def _is_safe_leftover_target(path: Path) -> bool:
    name = path.name.lower()
    if name in PROTECTED_NAMES_LEFTOVERS:
        return False
    if len(path.parts) < 4:
        return False
    if path in (
        Path(os.environ.get("SystemRoot", r"C:\Windows")),
        Path(os.environ.get("ProgramData", r"C:\ProgramData")),
        Path(r"C:\Program Files"),
        Path(r"C:\Program Files (x86)"),
        Path.home(),
        Path(os.environ.get("APPDATA", "")),
        Path(os.environ.get("LOCALAPPDATA", "")),
    ):
        return False
    return True


def _empty_leftovers(app_name: str, still_installed: bool = False) -> Dict[str, Any]:
    return {
        "app_name": app_name,
        "still_installed": still_installed,
        "keywords": [],
        "folders": [],
        "files": [],
        "registry_keys": [],
        "total_bytes": 0,
        "total_formatted": "0 B",
        "total_items": 0,
    }


def scan_app_leftovers(app_name: str, publisher: Optional[str] = None) -> Dict[str, Any]:
    """Find what a program that was already removed left behind.

    A program that is still installed has no leftovers, only files in use, so nothing is listed for
    it. Anything that belongs to another installed or running program is left out as well.
    `publisher` is accepted for older callers and ignored (see _extract_leftover_keywords)."""
    entries = list(_iter_uninstall_entries())
    target = (app_name or "").strip().lower()
    if any(e["name"].lower() == target and not e["is_ghost"] for e in entries):
        _remember_leftover_scan(app_name, [], [], [])
        return _empty_leftovers(app_name, still_installed=True)

    keywords = _extract_leftover_keywords(app_name)
    installed = [e for e in entries if not e["is_ghost"]]
    installed_words = [w for w in (_extract_leftover_keywords(e["name"]) for e in installed) if w]
    used_paths = _paths_in_use(installed) if keywords else []

    def _is_leftover_name(name: str) -> bool:
        return _name_matches(name, keywords) and not any(_name_mentions(name, w) for w in installed_words)

    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    roaming_app = Path(os.environ.get("APPDATA", ""))
    prog_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    search_dirs = [
        roaming_app,
        local_app,
        local_app / "Programs",
        prog_data,
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    ]
    start_menu = Path("Microsoft") / "Windows" / "Start Menu" / "Programs"
    shortcut_dirs = [
        Path.home() / "Desktop",
        Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop",
        roaming_app / start_menu,
        prog_data / start_menu,
    ]

    found_folders: List[Dict[str, Any]] = []
    found_files: List[Dict[str, Any]] = []
    found_keys: List[Dict[str, Any]] = []
    seen_paths = set()

    def _add(target_list: List[Dict[str, Any]], path: Path) -> None:
        if _norm_path(str(path)) in seen_paths:
            return
        seen_paths.add(_norm_path(str(path)))
        try:
            size = path_size(str(path))
        except OSError:
            size = 0
        target_list.append(
            {"path": str(path), "name": path.name, "size_bytes": size, "size_formatted": format_bytes(size)}
        )

    if keywords:
        # 1. Folders and files directly inside the usual program locations
        for base in search_dirs:
            try:
                candidates = list(os.scandir(str(base)))
            except OSError:
                continue
            for entry in candidates:
                if not _is_leftover_name(os.path.splitext(entry.name)[0] if entry.is_file() else entry.name):
                    continue
                p = Path(entry.path)
                if is_link_or_junction(entry) or not _is_safe_leftover_target(p):
                    continue
                if entry.is_dir():
                    if not _holds_used_path(entry.path, used_paths):
                        _add(found_folders, p)
                else:
                    _add(found_files, p)

        # 2. Shortcuts whose program is gone
        for s_dir in shortcut_dirs:
            try:
                for lnk in s_dir.rglob("*.lnk"):
                    if _is_leftover_name(lnk.stem) and _shortcut_is_broken(lnk):
                        _add(found_files, lnk)
            except OSError:
                continue

        # 3. The program's own settings key
        for root, subkey, prefix in (
            (winreg.HKEY_CURRENT_USER, r"Software", "HKCU\\Software"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software", "HKLM\\Software"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node", "HKLM\\Software\\WOW6432Node"),
        ):
            try:
                with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as k:
                    names = [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
            except OSError:
                continue
            for sname in names:
                if sname.lower() in PROTECTED_NAMES_LEFTOVERS or not _is_leftover_name(sname):
                    continue
                found_keys.append({
                    "display": f"{prefix}\\{sname}",
                    "root_name": prefix.split("\\")[0],
                    "subkey": f"{subkey}\\{sname}",
                })

    # 4. Its orphan entry in the list of installed programs (exact name only)
    for e in entries:
        if e["is_ghost"] and e["name"].lower() == target:
            found_keys.append({
                "display": e["display"],
                "root_name": e["root_name"],
                "subkey": e["subkey"],
                "is_uninstall_entry": True,
                "is_ghost": True,
            })

    found_folders.sort(key=lambda x: x["size_bytes"], reverse=True)
    _remember_leftover_scan(app_name, found_folders, found_files, found_keys)
    total_bytes = sum(x["size_bytes"] for x in found_folders + found_files)
    result = _empty_leftovers(app_name)
    result.update(
        keywords=keywords,
        folders=found_folders,
        files=found_files,
        registry_keys=found_keys,
        total_bytes=total_bytes,
        total_formatted=format_bytes(total_bytes),
        total_items=len(found_folders) + len(found_files) + len(found_keys),
    )
    return result


def _backup_reg_key(display: str) -> Optional[Path]:
    """Export the key to a .reg file (double-click restores it). None when it could not be saved."""
    folder = get_data_dir() / "registry_backups"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        leaf = re.sub(r"[^\w.-]+", "_", display.split("\\")[-1])[:60]
        target = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{leaf}-{time.time_ns() % 1000000:06d}.reg"
        res = subprocess.run(
            ["reg.exe", "export", display, str(target), "/y"],
            capture_output=True,
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return target if res.returncode == 0 and target.exists() and target.stat().st_size > 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _reg_key_exists(root_key, subkey_path: str) -> bool:
    subkey_clean = subkey_path.strip("\\")
    for flags in (winreg.KEY_READ, winreg.KEY_READ | winreg.KEY_WOW64_64KEY, winreg.KEY_READ | winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(root_key, subkey_clean, 0, flags):
                return True
        except OSError:
            pass
    return False


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", ctypes.c_ulong),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def _run_elevated_and_wait(exe: str, params: str, timeout_ms: int = 120000) -> bool:
    """Launch an elevated command via ShellExecuteExW and wait for process completion."""
    if os.name != "nt":
        return False
    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = exe
    sei.lpParameters = params
    sei.nShow = 0  # SW_HIDE

    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
        return False
    if sei.hProcess:
        try:
            ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, int(timeout_ms))
        finally:
            ctypes.windll.kernel32.CloseHandle(sei.hProcess)
    return True


def _delete_reg_key_recursive(root_key, subkey_path: str, full_display_path: str = "", allow_uac: bool = True) -> bool:
    """Recursively delete a Windows Registry key, with fallback to reg.exe and optional UAC elevation."""
    subkey_clean = subkey_path.strip("\\")
    if not _reg_key_exists(root_key, subkey_clean):
        return True

    def _py_del(hkey, sub: str) -> bool:
        for flag in (winreg.KEY_ALL_ACCESS, winreg.KEY_ALL_ACCESS | winreg.KEY_WOW64_64KEY, winreg.KEY_ALL_ACCESS | winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hkey, sub, 0, flag) as k:
                    while True:
                        try:
                            child = winreg.EnumKey(k, 0)
                            if not _py_del(hkey, f"{sub}\\{child}"):
                                break
                        except OSError:
                            break
                for del_flag in (0, winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                    try:
                        if del_flag == 0:
                            winreg.DeleteKey(hkey, sub)
                        else:
                            winreg.DeleteKeyEx(hkey, sub, del_flag, 0)
                        return True
                    except OSError:
                        pass
            except OSError:
                pass
        return False

    try:
        if _py_del(root_key, subkey_clean) and not _reg_key_exists(root_key, subkey_clean):
            return True
    except Exception:
        pass

    target_path = full_display_path.strip()
    if not target_path:
        root_prefix = "HKCU" if root_key == winreg.HKEY_CURRENT_USER else "HKLM"
        target_path = f"{root_prefix}\\{subkey_clean}"

    CREATE_NO_WINDOW = 0x08000000
    try:
        res = subprocess.run(
            ["reg.exe", "delete", target_path, "/f"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode == 0 or not _reg_key_exists(root_key, subkey_clean):
            return True
    except Exception:
        pass

    if not allow_uac:
        return False

    try:
        _run_elevated_and_wait("reg.exe", f'delete "{target_path}" /f', timeout_ms=60000)
    except Exception:
        pass

    return not _reg_key_exists(root_key, subkey_clean)


def clean_app_leftovers(
    folders: List[str],
    files: List[str],
    registry_keys: List[Dict[str, Any]],
    app_name: str = "",
) -> Dict[str, Any]:
    """Move leftover folders/files to Recycle Bin and delete leftover registry keys."""
    cleaned_bytes = 0
    removed_folders = 0
    removed_files = 0
    removed_keys = 0
    errors: List[str] = []

    if is_still_installed(app_name):
        errors.append(f"'{app_name}' ainda está instalado. Desinstale antes de remover as sobras.")
        folders, files, registry_keys = [], [], []

    allowed = _allowed_leftovers(app_name)

    for f_str in folders:
        p = Path(f_str)
        if _norm_path(f_str) not in allowed["folders"]:
            errors.append(f"Pasta ignorada (não estava no último scan): {p.name}")
            continue
        if not p.exists() or not _is_safe_leftover_target(p):
            continue
        try:
            cleaned_bytes += move_to_trash(str(p))
            removed_folders += 1
        except Exception as e:
            errors.append(f"Pasta {p.name}: {e}")

    for f_str in files:
        p = Path(f_str)
        if _norm_path(f_str) not in allowed["files"]:
            errors.append(f"Arquivo ignorado (não estava no último scan): {p.name}")
            continue
        if not p.exists() or not _is_safe_leftover_target(p):
            continue
        try:
            cleaned_bytes += move_to_trash(str(p))
            removed_files += 1
        except Exception as e:
            errors.append(f"Arquivo {p.name}: {e}")

    reg_backups: List[str] = []
    pending_reg: List[Dict[str, Any]] = []
    for rk in registry_keys:
        root_name = str(rk.get("root_name", "")).upper()
        subkey = str(rk.get("subkey", "")).strip("\\")
        if root_name not in ("HKCU", "HKLM") or not subkey:
            continue
        leaf = subkey.split("\\")[-1]
        if _norm_reg(root_name, subkey) not in allowed["registry"]:
            errors.append(f"Chave ignorada (não estava no último scan): {leaf}")
            continue
        if _UNSAFE_REG_CHARS & set(subkey):
            errors.append(f"Chave com caracteres inválidos ignorada: {leaf}")
            continue
        disp = f"{root_name}\\{subkey}"
        sub_low = subkey.lower().strip("\\")
        is_uninstall_subkey = (
            sub_low.startswith("software\\microsoft\\windows\\currentversion\\uninstall\\")
            or sub_low.startswith("software\\wow6432node\\microsoft\\windows\\currentversion\\uninstall\\")
        ) and sub_low.count("\\") >= 5
        if not is_uninstall_subkey and ("microsoft" in sub_low or "windows" in sub_low):
            continue
        root = winreg.HKEY_CURRENT_USER if root_name == "HKCU" else winreg.HKEY_LOCAL_MACHINE
        backup = _backup_reg_key(disp)
        if backup is None:
            errors.append(f"Chave {leaf} mantida: não foi possível salvar uma cópia antes de remover")
            continue
        reg_backups.append(str(backup))

        if _delete_reg_key_recursive(root, subkey, full_display_path=disp, allow_uac=False):
            removed_keys += 1
        else:
            pending_reg.append({
                "root": root,
                "subkey": subkey,
                "display": disp,
                "root_name": root_name,
            })

    if pending_reg:
        # Delete remaining keys via reg.exe directly (no temp .bat file in %TEMP%, no cmd.exe)
        already_admin = is_admin()
        for item in pending_reg:
            try:
                if already_admin:
                    subprocess.run(
                        ["reg.exe", "delete", item["display"], "/f"],
                        capture_output=True,
                        timeout=15,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                else:
                    _run_elevated_and_wait("reg.exe", f'delete "{item["display"]}" /f', timeout_ms=30000)
            except Exception:
                pass

        for item in pending_reg:
            if not _reg_key_exists(item["root"], item["subkey"]):
                removed_keys += 1
            else:
                errors.append(f"Chave {item['display']}: Permissão negada no Registro do Windows (execute como Administrador)")

    total_removed = removed_folders + removed_files + removed_keys
    if total_removed > 0:
        record_action(
            action_type="leftovers_clean",
            title=f"Caçador de Sobras: {app_name or 'Aplicativo'}",
            details=(
                f"Removidas {removed_folders} pastas, {removed_files} arquivos e {removed_keys} chaves de registro "
                f"({format_bytes(cleaned_bytes)} movidos para a Lixeira)"
            ),
            # Space is only freed, and counted, when the Recycle Bin is emptied
            files_removed=removed_folders + removed_files,
        )

    return {
        "success": total_removed > 0 or len(errors) == 0,
        "removed_folders": removed_folders,
        "removed_files": removed_files,
        "removed_keys": removed_keys,
        "cleaned_bytes": cleaned_bytes,
        "cleaned_formatted": format_bytes(cleaned_bytes),
        "registry_backup_dir": os.path.dirname(reg_backups[0]) if reg_backups else None,
        "errors": errors,
    }
