"""Windows startup item discovery and toggle (Registry + Startup folder)."""

import os
from pathlib import Path
import shutil
import struct
import time
from typing import Any, Dict, List
import winreg

from core.history import record_action

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
DISABLED_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\RunDisabled_PulsePC"
WOW_RUN_KEY_PATH = r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run"
# Where Windows (Task Manager and Settings) keeps what is on or off, without touching the Run keys
APPROVED_PATH = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"

# scope -> (hive, Run key, name of the StartupApproved subkey)
_REG_SCOPES = {
    "HKCU": (winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, "Run"),
    "HKLM": (winreg.HKEY_LOCAL_MACHINE, RUN_KEY_PATH, "Run"),
    "HKLM32": (winreg.HKEY_LOCAL_MACHINE, WOW_RUN_KEY_PATH, "Run32"),
}


def _is_approved(root_key, approved_name: str, name: str) -> bool:
    """False when the item is turned off in Windows. An odd first byte means off; no value, on."""
    try:
        with winreg.OpenKey(root_key, rf"{APPROVED_PATH}\{approved_name}", 0, winreg.KEY_READ) as k:
            data = winreg.QueryValueEx(k, name)[0]
        return not (isinstance(data, bytes) and data and data[0] & 1)
    except OSError:
        return True


def _set_approved(root_key, approved_name: str, name: str, enable: bool) -> None:
    """Turn an item on or off the way Task Manager does: a flag, plus when it was turned off."""
    filetime = 0 if enable else int((time.time() + 11644473600) * 10_000_000)
    data = struct.pack("<IQ", 2 if enable else 3, filetime)
    with winreg.CreateKeyEx(root_key, rf"{APPROVED_PATH}\{approved_name}", 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, name, 0, winreg.REG_BINARY, data)


def _startup_folders() -> Dict[str, Dict[str, Any]]:
    folders = {}
    for scope, env, root, label in (
        ("user", "APPDATA", winreg.HKEY_CURRENT_USER, "Usuário"),
        ("common", "PROGRAMDATA", winreg.HKEY_LOCAL_MACHINE, "Todos os usuários"),
    ):
        if os.environ.get(env):
            programs = Path(os.environ[env]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            folders[scope] = {
                "dir": programs / "Startup",
                "disabled_dir": programs / "StartupDisabled_PulsePC",  # used up to version 1.9
                "root": root,
                "label": f"Pasta Inicializar ({label})",
            }
    return folders


def _read_reg_startup(root_key, root_name: str, key_path: str, enabled: bool) -> List[Dict[str, Any]]:
    items = []
    approved_name = _REG_SCOPES[root_name][2]
    try:
        with winreg.OpenKey(root_key, key_path, 0, winreg.KEY_READ) as k:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(k, idx)
                    idx += 1
                    if not name:
                        continue
                    items.append(
                        {
                            "id": f"reg::{root_name}::{name}",
                            "name": name,
                            "command": str(val),
                            "location": f"Registro ({root_name.replace('32', ', 32 bits')})",
                            "source_type": "registry",
                            "hive": root_name,
                            "enabled": enabled and _is_approved(root_key, approved_name, name),
                            "requires_admin": root_name != "HKCU",
                        }
                    )
                except OSError:
                    break
    except Exception:
        pass
    return items


def get_startup_items() -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []

    items.extend(_read_reg_startup(winreg.HKEY_CURRENT_USER, "HKCU", RUN_KEY_PATH, True))
    items.extend(_read_reg_startup(winreg.HKEY_CURRENT_USER, "HKCU", DISABLED_KEY_PATH, False))
    items.extend(_read_reg_startup(winreg.HKEY_LOCAL_MACHINE, "HKLM", RUN_KEY_PATH, True))
    items.extend(_read_reg_startup(winreg.HKEY_LOCAL_MACHINE, "HKLM", DISABLED_KEY_PATH, False))
    items.extend(_read_reg_startup(winreg.HKEY_LOCAL_MACHINE, "HKLM32", WOW_RUN_KEY_PATH, True))

    for scope, folder in _startup_folders().items():
        for directory, listed in ((folder["dir"], True), (folder["disabled_dir"], False)):
            try:
                files = [p for p in directory.iterdir() if p.name.lower() != "desktop.ini"]
            except OSError:
                continue
            for p in files:
                items.append(
                    {
                        "id": f"folder::{scope}::{p.name}",
                        "name": p.stem,
                        "command": str(p),
                        "location": folder["label"],
                        "source_type": "folder",
                        "hive": f"{scope.upper()}_FOLDER",
                        "requires_admin": scope == "common",
                        "enabled": listed and _is_approved(folder["root"], "StartupFolder", p.name),
                    }
                )

    items.sort(key=lambda x: (not x["enabled"], x["name"].lower()))
    return items


def _restore_moved_reg_item(root_key, name: str) -> bool:
    """Versions up to 1.9 turned items off by moving them to another key: move it back."""
    try:
        with winreg.OpenKey(root_key, DISABLED_KEY_PATH, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as src:
            value, reg_type = winreg.QueryValueEx(src, name)
            with winreg.CreateKeyEx(root_key, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as dst:
                winreg.SetValueEx(dst, name, 0, reg_type, value)
            winreg.DeleteValue(src, name)
        return True
    except FileNotFoundError:
        return False


def _reg_value_exists(root_key, key_path: str, name: str) -> bool:
    try:
        with winreg.OpenKey(root_key, key_path, 0, winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, name)
        return True
    except OSError:
        return False


def toggle_startup_item(item_id: str, enable: bool) -> Dict[str, Any]:
    def answer(success: bool, message: str) -> Dict[str, Any]:
        return {"success": success, "message": message, "items": get_startup_items()}

    parts = item_id.split("::", 2)
    if len(parts) != 3:
        return {"success": False, "message": "Identificador de item inválido."}
    kind, scope, name = parts

    try:
        if kind == "reg" and scope in _REG_SCOPES:
            root_key, run_path, approved_name = _REG_SCOPES[scope]
            if enable and scope != "HKLM32":
                _restore_moved_reg_item(root_key, name)
            if not _reg_value_exists(root_key, run_path, name):
                return answer(False, "Esse item não está mais na inicialização.")
            where = f"Registro ({scope})"
        elif kind == "folder" and scope in _startup_folders() and Path(name).name == name:
            folder = _startup_folders()[scope]
            root_key, approved_name = folder["root"], "StartupFolder"
            target = folder["dir"] / name
            moved = folder["disabled_dir"] / name
            if enable and moved.exists() and not target.exists():
                shutil.move(str(moved), str(target))
            if not target.exists():
                return answer(False, "Arquivo de atalho não encontrado.")
            where = folder["label"]
        else:
            return {"success": False, "message": "Tipo de inicialização não suportado."}

        _set_approved(root_key, approved_name, name, enable)
    except PermissionError:
        return answer(False, "Este item vale para todos os usuários. Reabra o PulsePC como administrador para alterá-lo.")
    except Exception as e:
        return answer(False, str(e))

    record_action(
        action_type="startup",
        title=f"{'Ativado' if enable else 'Desativado'} na Inicialização: {name}",
        details=f"Local: {where}",
    )
    return answer(True, f"'{name}' foi {'ativado' if enable else 'desativado'} na inicialização do Windows.")
