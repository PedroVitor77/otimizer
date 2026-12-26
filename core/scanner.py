from collections import defaultdict
from datetime import datetime
import hashlib
import os
from pathlib import Path
import subprocess
import threading
from typing import Any, Dict, List, Optional, Set, Tuple

import psutil

from core.health import format_bytes, is_link_or_junction
from core.history import record_action
from core.jobs import NullReporter, ProgressReporter
from core.trash import move_to_trash

CATEGORY_EXTENSIONS: Dict[str, set] = {
    "Vídeos & Mídia": {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".mpg", ".mpeg", ".wav", ".flac", ".mp3"},
    "ISOs & Instaladores": {".iso", ".exe", ".msi", ".img", ".cab", ".msix"},
    "Discos Virtuais / VMs": {".vhd", ".vhdx", ".ova", ".vmdk"},
    "Compactados & Backups": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".bak", ".old", ".dmp"},
    "Jogos, IA & Dados": {
        ".pak", ".bin", ".dat", ".ucas", ".utoc", ".upk", ".vpk", ".rpf", ".bundle",
        ".bdt", ".bhd", ".bsa", ".ba2", ".forge", ".cas", ".pck", ".wad", ".assets",
        ".psdb", ".nup", ".nsp", ".xci", ".chd", ".rvz", ".wbfs",
        ".gguf", ".safetensors", ".onnx", ".pt", ".pth", ".ckpt",
    },
    "Projetos & Bancos de Dados": {".pdf", ".psd", ".ai", ".prproj", ".aep", ".blend", ".db", ".sqlite", ".sqlite3", ".mdf", ".ldf", ".parquet", ".duckdb", ".csv", ".xlsx"},
}

PROTECTED_DIRS = [
    os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows")),
    os.path.normcase(os.environ.get("ProgramFiles", r"C:\Program Files")),
    os.path.normcase(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    os.path.normcase(r"C:\System Volume Information"),
    os.path.normcase(r"C:\$Recycle.Bin"),
]

PROTECTED_FILENAMES = {
    "pagefile.sys",
    "hiberfil.sys",
    "swapfile.sys",
    "bootmgr",
    "ntldr",
}

PROTECTED_EXTENSIONS = {".sys", ".dll", ".drv", ".ocx", ".efi"}

_scanner_lock = threading.Lock()
_allowed_scanner_paths: Set[str] = set()


def _norm_scan_path(filepath: str) -> str:
    return os.path.normcase(os.path.abspath(filepath))


def _remember_scanned_paths(paths: List[str]) -> None:
    with _scanner_lock:
        for p in paths:
            if p:
                _allowed_scanner_paths.add(_norm_scan_path(p))


def _is_unc_path(filepath: str) -> bool:
    s = (filepath or "").strip()
    return s.startswith("\\\\") or s.startswith("//")


def _is_path_reparse_or_link(filepath: str) -> bool:
    try:
        if os.path.islink(filepath):
            return True
        st = os.lstat(filepath)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def classify_file(filepath: str) -> str:
    lower = filepath.lower()
    if lower.endswith((".vhdx.zst", ".vhd.zst", ".vmdk.zst")):
        return "Discos Virtuais / VMs"
    ext = os.path.splitext(lower)[1]
    for cat, exts in CATEGORY_EXTENSIONS.items():
        if ext in exts:
            return cat
    return "Outros Arquivos"


_SHADER_CACHE_DIRS = {
    "dxcache", "d3dscache", "glcache", "nv_cache", "shadercache",
    "shader_cache", "pipelinecache", "vkcache",
}
_SAFE_TEMP_DIRS = {"temp", "tmp", "crashdumps", "minidump", "crashes"}
_LOG_DIRS = {"logs", "log", "wer", "reportarchive", "reportqueue"}
_SAFE_DISPOSABLE_EXTS = {".dmp", ".mdmp", ".hdmp", ".tmp", ".temp", ".etl", ".log"}
_VM_DISK_EXTS = {".vhdx", ".vhd", ".vmdk", ".ova", ".vdi", ".qcow2"}
_GAME_DIR_MARKERS = {
    "steamlibrary", "steamapps", "riot games", "epic games", "ubisoft",
    "ea games", "origin games", "battle.net", "gog galaxy", "xboxgames",
    "rockstar games", "blizzard", "shootergame", "fortnitegame",
    "elden ring", "elden ring nightreign", "counter-strike", "valorant",
    "league of legends", "genshin impact", "hoyogame",
}
_GAME_ASSET_EXTS = {
    ".ucas", ".utoc", ".pak", ".upk", ".vpk", ".rpf", ".bdt", ".bhd",
    ".bsa", ".ba2", ".forge", ".cas", ".vdf", ".wad", ".assets", ".ress", ".psdb",
}
_ROM_EXTS = {
    ".nup", ".nsp", ".xci", ".wbfs", ".rvz", ".chd", ".cso", ".gcz",
    ".cia", ".3ds", ".nds", ".z64", ".n64", ".gcm", ".rom",
}
_AI_MODEL_EXTS = {".gguf", ".safetensors", ".onnx", ".pt", ".pth", ".ckpt"}
_ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".zst"}
_MEDIA_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".mpg", ".mpeg", ".wav", ".flac", ".mp3"}
_PROJECT_EXTS = {".pdf", ".psd", ".ai", ".prproj", ".aep", ".blend", ".db", ".sqlite", ".sqlite3", ".mdf", ".ldf", ".parquet", ".duckdb", ".csv", ".xlsx"}


def evaluate_file_safety(
    filepath: str,
    protected: bool = False,
    protection_reason: str = "",
) -> Dict[str, str]:
    """Classify how safe it is for the user to delete a large file."""
    if protected:
        return {
            "level": "system",
            "label": "Sistema (Bloqueado)",
            "reason": protection_reason or "Protegido pelo sistema Windows.",
        }

    norm = os.path.normcase(os.path.abspath(filepath))
    lower_path = norm.lower().replace("/", "\\")
    parts = [p for p in lower_path.split("\\") if p]
    dir_parts = set(parts[:-1])
    parent_dir = parts[-2] if len(parts) >= 2 else ""
    fname = parts[-1] if parts else ""
    ext = os.path.splitext(fname)[1]

    # 1. Clearly safe caches, dumps, temp and Windows Update leftovers
    if dir_parts & _SHADER_CACHE_DIRS:
        return {
            "level": "safe",
            "label": "Seguro apagar",
            "reason": "Cache de shaders da GPU — é recriado automaticamente quando necessário.",
        }

    if "\\softwaredistribution\\download\\" in lower_path or "\\$windows.~bt\\" in lower_path or "\\$windows.~ws\\" in lower_path:
        return {
            "level": "safe",
            "label": "Seguro apagar",
            "reason": "Resíduo de atualização do Windows — seguro apagar.",
        }

    # The extension alone proves nothing: "vendas.log" or "banco.dmp" in a personal folder is the user's data
    in_system_area = bool({"appdata", "programdata", "windows"} & dir_parts)
    if (ext in _SAFE_DISPOSABLE_EXTS and in_system_area and dir_parts & (_SAFE_TEMP_DIRS | _LOG_DIRS)) or (dir_parts & _SAFE_TEMP_DIRS and (in_system_area or "\\saved\\crashes\\" in lower_path or "\\saved\\logs\\" in lower_path)):
        return {
            "level": "safe",
            "label": "Seguro apagar",
            "reason": "Arquivo temporário, log ou relatório de erro — seguro apagar.",
        }

    if "downloads" in dir_parts:
        if ext in {".msi", ".msix"}:
            return {
                "level": "safe",
                "label": "Seguro apagar",
                "reason": "Instalador em Downloads — seguro apagar se já instalou.",
            }
        if ext == ".exe" and (parent_dir == "downloads" or any(tok in fname for tok in ("setup", "install", "installer"))):
            return {
                "level": "safe",
                "label": "Seguro apagar",
                "reason": "Instalador em Downloads — seguro apagar se o programa já foi instalado.",
            }

    # 2. Virtual machines / WSL / container virtual disks
    if ext in _VM_DISK_EXTS or fname.endswith((".vhdx.zst", ".vhd.zst", ".vmdk.zst")):
        return {
            "level": "avoid",
            "label": "Não apagar (VM/App)",
            "reason": "Disco virtual de VM, WSL ou app (como Docker/Claude). Apagar pode perder dados ou quebrar o app.",
        }

    # 3. Replays / demos (even if inside game or AppData folders)
    if ext in {".replay", ".dem"}:
        return {
            "level": "review",
            "label": "Revisar (Replay)",
            "reason": "Replay ou gravação de partida — pode apagar se não quiser guardar.",
        }

    # 4. Installed games & game engine containers
    in_game_dir = (
        bool(dir_parts & _GAME_DIR_MARKERS)
        or "\\content\\paks\\" in lower_path
        or any(marker in lower_path for marker in ("\\elden ring", "\\riot games\\", "\\steamapps\\", "\\epic games\\"))
    )
    if in_game_dir:
        if "appdata" in dir_parts and ("cache" in fname or any("cache" in p for p in dir_parts)):
            return {
                "level": "review",
                "label": "Revisar (Cache)",
                "reason": "Cache local de jogo — pode liberar espaço, mas o jogo pode baixar/recriar depois.",
            }
        return {
            "level": "avoid",
            "label": "Não apagar (Jogo)",
            "reason": "Arquivo essencial de jogo instalado — para liberar espaço, desinstale o jogo completo.",
        }

    if fname.startswith("pakchunk") or ext in _GAME_ASSET_EXTS:
        return {
            "level": "avoid",
            "label": "Não apagar (Jogo)",
            "reason": "Pacote de dados de jogo (Unreal/Steam/FromSoft) — apagar vai corromper o jogo.",
        }

    # 5. Backups .bak / .old outside game & system folders
    if ext in {".bak", ".old"}:
        return {
            "level": "review",
            "label": "Revisar (Backup)",
            "reason": "Cópia de segurança (.bak/.old) — pode ser a única cópia do original. Confirme antes de apagar.",
        }

    # 6. Internal app data folders
    if "appdata" in dir_parts or "programdata" in dir_parts:
        if "cache" in fname or any("cache" in p for p in dir_parts):
            return {
                "level": "review",
                "label": "Revisar (Cache)",
                "reason": "Cache interno de aplicativo — geralmente recriado se apagado, confirme antes.",
            }
        return {
            "level": "avoid",
            "label": "Não apagar (App)",
            "reason": "Dados internos de aplicativo instalado — apagar manualmente pode quebrar o programa.",
        }

    # 7. Personal / reviewable files with clear hints
    if ext in _ROM_EXTS:
        return {
            "level": "review",
            "label": "Revisar (ROM)",
            "reason": "ROM ou pacote de emulador — seguro apagar apenas se não for mais jogar.",
        }
    if ext in _AI_MODEL_EXTS:
        return {
            "level": "review",
            "label": "Revisar (IA)",
            "reason": "Modelo local de IA — seguro apagar se não usa mais (pode baixar novamente depois).",
        }
    if ext in _ARCHIVE_EXTS:
        loc_hint = " em Downloads" if "downloads" in dir_parts else ""
        return {
            "level": "review",
            "label": "Revisar",
            "reason": f"Arquivo compactado{loc_hint} — seguro apagar se já extraiu ou não precisa mais.",
        }
    if ext in _MEDIA_EXTS:
        return {
            "level": "review",
            "label": "Revisar (Mídia)",
            "reason": "Vídeo ou áudio pessoal — apague apenas se não quiser guardar.",
        }
    if ext in {".exe", ".msi", ".msix", ".iso", ".img"}:
        return {
            "level": "review",
            "label": "Revisar",
            "reason": "Executável ou imagem ISO — confirme se é um instalador avulso antes de apagar.",
        }
    if ext in _SAFE_DISPOSABLE_EXTS:
        return {
            "level": "review",
            "label": "Revisar",
            "reason": "Log, despejo ou temporário fora das pastas do sistema — pode ser dado seu ou de um programa.",
        }
    if ext in _PROJECT_EXTS:
        return {
            "level": "review",
            "label": "Revisar (Projeto)",
            "reason": "Documento, projeto ou banco de dados pessoal — confirme antes de apagar.",
        }

    return {
        "level": "review",
        "label": "Revisar",
        "reason": "Verifique na pasta de origem se este arquivo ainda é necessário antes de apagar.",
    }


def _check_single_path_protected(norm_path: str) -> Tuple[bool, str]:
    fname = os.path.basename(norm_path)
    ext = os.path.splitext(norm_path)[1].lower()

    if fname in PROTECTED_FILENAMES:
        return True, "Arquivo vital de memória/boot do sistema Windows"

    for pdir in PROTECTED_DIRS:
        if pdir and (norm_path == pdir or norm_path.startswith(pdir + os.sep)):
            return True, "Localizado em pasta protegida do Windows / Programas Instalados"

    if ext in PROTECTED_EXTENSIONS:
        return True, f"Biblioteca ou driver de sistema ({ext})"

    local_app = os.path.normcase(os.environ.get("LOCALAPPDATA", ""))
    if local_app:
        if norm_path.startswith(os.path.normcase(os.path.join(local_app, "Microsoft", "WindowsApps"))):
            return True, "Executável de aplicativo da Microsoft Store"
        if norm_path.startswith(os.path.normcase(os.path.join(local_app, "wsl") + os.sep)) or norm_path.startswith(
            os.path.normcase(os.path.join(local_app, "Docker", "wsl") + os.sep)
        ):
            return True, "Disco virtual do WSL / Docker protegido contra exclusão acidental"

    return False, ""


def is_protected_file(filepath: str) -> Tuple[bool, str]:
    if not filepath or "\x00" in filepath:
        return True, "Caminho inválido"
    if _is_unc_path(filepath):
        return True, "Caminhos de rede (UNC) são bloqueados por segurança"
    if _is_path_reparse_or_link(filepath):
        return True, "Link simbólico ou junction bloqueado por segurança"

    abs_norm = os.path.normcase(os.path.abspath(filepath))
    prot, reason = _check_single_path_protected(abs_norm)
    if prot:
        return True, reason

    try:
        real_norm = os.path.normcase(os.path.realpath(filepath))
        if real_norm != abs_norm:
            prot_r, reason_r = _check_single_path_protected(real_norm)
            if prot_r:
                return True, reason_r
    except OSError:
        return True, "Não foi possível resolver o caminho real do arquivo"

    return False, ""


def get_scan_presets() -> List[Dict[str, Any]]:
    user_home = Path.home()
    presets: List[Dict[str, Any]] = []

    # 1. Dynamically detect all mounted local drives (C:\, D:\, E:\, etc.)
    seen_mounts: Set[str] = set()
    try:
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in (part.opts or "").lower() or not part.fstype:
                continue
            mp = part.mountpoint
            mp_norm = os.path.normcase(mp)
            if not mp or mp_norm in seen_mounts or not os.path.exists(mp):
                continue
            seen_mounts.add(mp_norm)
            drive_letter = mp.rstrip("\\/")
            total_gb = None
            free_gb = None
            percent = None
            try:
                usage = psutil.disk_usage(mp)
                total_gb = round(usage.total / (1024**3), 1)
                free_gb = round(usage.free / (1024**3), 1)
                percent = round(usage.percent, 1)
            except Exception:
                pass
            size_hint = f" ({total_gb} GB · {free_gb} GB livres)" if total_gb is not None else ""
            presets.append(
                {
                    "id": f"drive_{drive_letter.rstrip(':').lower()}",
                    "kind": "drive",
                    "drive": drive_letter,
                    "name": f"Disco {drive_letter}{size_hint}",
                    "path": mp,
                    "total_gb": total_gb,
                    "free_gb": free_gb,
                    "percent": percent,
                }
            )
    except Exception:
        if os.path.exists("C:\\"):
            presets.append({"id": "drive_c", "kind": "drive", "drive": "C:", "name": "Disco Local (C:\\)", "path": "C:\\"})

    # 2. Quick user folders
    folder_presets = [
        {"id": "user_home", "kind": "folder", "name": f"Pasta do Usuário ({user_home.name})", "path": str(user_home)},
        {"id": "downloads", "kind": "folder", "name": "Pasta Downloads", "path": str(user_home / "Downloads")},
        {"id": "documents", "kind": "folder", "name": "Pasta Documentos", "path": str(user_home / "Documents")},
        {"id": "videos", "kind": "folder", "name": "Pasta Vídeos", "path": str(user_home / "Videos")},
        {"id": "desktop", "kind": "folder", "name": "Área de Trabalho", "path": str(user_home / "Desktop")},
    ]
    for fp in folder_presets:
        if os.path.exists(fp["path"]):
            presets.append(fp)

    return presets


def scan_large_files(
    target_path: Optional[str] = None,
    min_size_mb: int = 100,
    category_filter: Optional[str] = None,
    limit: int = 250,
    reporter: Optional[ProgressReporter] = None,
) -> Dict[str, Any]:
    reporter = reporter or NullReporter()
    if not target_path or not os.path.exists(target_path):
        target_path = str(Path.home())

    min_bytes = max(1, int(min_size_mb)) * 1024 * 1024
    found_files: List[Dict[str, Any]] = []
    category_totals: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"size_bytes": 0, "count": 0})
    folder_totals: Dict[str, int] = defaultdict(int)
    total_scanned_files = 0
    total_large_bytes = 0

    base_skip = {
        "$recycle.bin",
        "system volume information",
        "node_modules",
        ".git",
        "__pycache__",
        ".venv",
        "venv",
        "cache",
        "code cache",
        "gpucache",
        "cache_data",
    }
    if os.path.normcase(target_path) == "c:\\":
        skip_dirs = base_skip | {"windows"}
    else:
        skip_dirs = base_skip

    reporter.update(label="Procurando arquivos grandes", scanned=0, found=0, current=target_path)
    stack = [target_path]
    while stack:
        current_dir = stack.pop()
        reporter.check()
        reporter.update(scanned=total_scanned_files, found=len(found_files), current=current_dir)
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    try:
                        if is_link_or_junction(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name.lower() not in skip_dirs:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total_scanned_files += 1
                            st = entry.stat(follow_symlinks=False)
                            fsize = st.st_size
                            if fsize < min_bytes:
                                continue

                            fpath = entry.path
                            fname = entry.name
                            cat = classify_file(fpath)
                            if category_filter and category_filter != "all" and cat != category_filter:
                                continue

                            protected, reason = is_protected_file(fpath)
                            safety = evaluate_file_safety(fpath, protected=protected, protection_reason=reason)
                            mtime_str = datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%Y %H:%M")

                            category_totals[cat]["size_bytes"] += fsize
                            category_totals[cat]["count"] += 1
                            folder_totals[current_dir] += fsize
                            total_large_bytes += fsize

                            found_files.append(
                                {
                                    "name": fname,
                                    "path": fpath,
                                    "folder": current_dir,
                                    "extension": os.path.splitext(fname)[1].lower() or "sem ext",
                                    "category": cat,
                                    "size_bytes": fsize,
                                    "size_formatted": format_bytes(fsize),
                                    "modified": mtime_str,
                                    "protected": protected,
                                    "protection_reason": reason,
                                    "safety_level": safety["level"],
                                    "safety_label": safety["label"],
                                    "safety_reason": safety["reason"],
                                }
                            )
                    except Exception:
                        continue
        except Exception:
            continue

    found_files.sort(key=lambda x: x["size_bytes"], reverse=True)
    top_files = found_files[:limit]

    # Build category breakdown
    categories_breakdown = []
    for cat_name, data in sorted(category_totals.items(), key=lambda item: item[1]["size_bytes"], reverse=True):
        pct = round((data["size_bytes"] / total_large_bytes) * 100, 1) if total_large_bytes > 0 else 0.0
        categories_breakdown.append(
            {
                "category": cat_name,
                "size_bytes": data["size_bytes"],
                "size_formatted": format_bytes(data["size_bytes"]),
                "count": data["count"],
                "percent": pct,
            }
        )

    # Top 8 folders with large files
    top_folders = [
        {"folder": fld, "size_bytes": sz, "size_formatted": format_bytes(sz)}
        for fld, sz in sorted(folder_totals.items(), key=lambda x: x[1], reverse=True)[:8]
    ]

    _remember_scanned_paths([f["path"] for f in top_files if not f.get("protected")])

    return {
        "target_path": target_path,
        "min_size_mb": min_size_mb,
        "total_scanned_files": total_scanned_files,
        "total_matching_count": len(found_files),
        "total_large_bytes": total_large_bytes,
        "total_large_formatted": format_bytes(total_large_bytes),
        "categories": categories_breakdown,
        "top_folders": top_folders,
        "files": top_files,
    }


def open_in_explorer(filepath: str) -> Dict[str, Any]:
    if not filepath or _is_unc_path(filepath) or any(ch in filepath for ch in ("\r", "\n", "\x00")):
        return {"success": False, "message": "Caminho inválido ou bloqueado por segurança."}
    norm_path = os.path.abspath(filepath)
    if not os.path.exists(norm_path):
        return {"success": False, "message": "Arquivo ou pasta não encontrado."}
    try:
        if os.path.isfile(norm_path):
            subprocess.Popen(["explorer.exe", f'/select,{norm_path}'])
        else:
            subprocess.Popen(["explorer.exe", norm_path])
        return {"success": True, "message": "Local aberto no Windows Explorer."}
    except Exception as e:
        return {"success": False, "message": str(e)}


def remove_files_safe(filepaths: List[str], permanent: bool = False) -> Dict[str, Any]:
    removed_count = 0
    bytes_freed = 0
    errors: List[str] = []

    with _scanner_lock:
        allowed_snapshot = set(_allowed_scanner_paths)

    for fp in filepaths:
        if not fp or _is_unc_path(fp):
            errors.append("Caminho inválido ou de rede ignorado por segurança.")
            continue
        norm_fp = os.path.abspath(fp)
        if os.path.normcase(norm_fp) not in allowed_snapshot:
            errors.append(f"Bloqueado ({os.path.basename(norm_fp)}): arquivo não pertence à última varredura.")
            continue
        if not os.path.exists(norm_fp):
            continue
        protected, reason = is_protected_file(norm_fp)
        if protected:
            errors.append(f"Bloqueado pela trava de segurança ({os.path.basename(norm_fp)}): {reason}")
            continue
        try:
            fsize = os.lstat(norm_fp).st_size
            if permanent:
                os.chmod(norm_fp, 0o666)
                os.remove(norm_fp)
            else:
                move_to_trash(norm_fp)
            removed_count += 1
            bytes_freed += fsize
        except Exception as e:
            errors.append(f"{os.path.basename(norm_fp)}: {str(e)}")

    if removed_count > 0:
        mode_str = "Exclusão permanente" if permanent else "Enviado para a Lixeira"
        record_action(
            action_type="large_files",
            title=f"Remoção de Arquivos ({mode_str})",
            details=f"{removed_count} arquivo(s) removido(s) ({format_bytes(bytes_freed)})",
            # Space is only freed, and counted, when the Recycle Bin is emptied
            bytes_cleaned=bytes_freed if permanent else 0,
            files_removed=removed_count,
        )

    return {
        "success": removed_count > 0 or len(errors) == 0,
        "removed_count": removed_count,
        "bytes_freed": bytes_freed,
        "formatted_freed": format_bytes(bytes_freed),
        "errors": errors,
    }


def _partial_hash(filepath: str, chunk_size: int = 4096) -> Optional[str]:
    try:
        fsize = os.path.getsize(filepath)
        h = hashlib.md5()
        with open(filepath, "rb") as f:
            h.update(f.read(chunk_size))
            if fsize > chunk_size * 2:
                f.seek(fsize - chunk_size)
                h.update(f.read(chunk_size))
        return h.hexdigest()
    except Exception:
        return None


def _full_hash(filepath: str, reporter: Optional[ProgressReporter] = None) -> Optional[str]:
    try:
        h = hashlib.sha256()
        with open(filepath, "rb") as f:
            while True:
                if reporter is not None:
                    reporter.check()
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def scan_duplicates(
    target_path: Optional[str] = None,
    min_size_kb: int = 100,
    reporter: Optional[ProgressReporter] = None,
) -> Dict[str, Any]:
    reporter = reporter or NullReporter()
    user_home = Path.home()
    if not target_path or not os.path.exists(target_path):
        # Scan common user folders by default so it's super fast and safe
        scan_roots = [
            str(user_home / "Downloads"),
            str(user_home / "Documents"),
            str(user_home / "Pictures"),
            str(user_home / "Videos"),
            str(user_home / "Desktop"),
        ]
        scan_roots = [r for r in scan_roots if os.path.exists(r)]
    else:
        scan_roots = [target_path]

    min_bytes = max(1, int(min_size_kb)) * 1024
    skip_dirs = {
        "node_modules",
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "appdata",
        "$recycle.bin",
        "system volume information",
        ".gemini",
    }

    size_groups: Dict[int, List[str]] = defaultdict(list)
    total_scanned = 0

    reporter.update(label="Listando arquivos", scanned=0, current="")
    stack = list(scan_roots)
    while stack:
        current_dir = stack.pop()
        reporter.check()
        reporter.update(scanned=total_scanned, current=current_dir)
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    try:
                        if is_link_or_junction(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name.lower() not in skip_dirs:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total_scanned += 1
                            st = entry.stat(follow_symlinks=False)
                            if st.st_size >= min_bytes:
                                protected, _ = is_protected_file(entry.path)
                                if not protected:
                                    size_groups[st.st_size].append(entry.path)
                    except Exception:
                        continue
        except Exception:
            continue

    # Stage 2: Partial hash for same-size files
    partial_groups: Dict[Tuple[int, str], List[str]] = defaultdict(list)
    same_size = [(fsize, p) for fsize, paths in size_groups.items() if len(paths) >= 2 for p in paths]
    reporter.update(label="Comparando arquivos do mesmo tamanho", done=0, total=len(same_size))
    for i, (fsize, p) in enumerate(same_size):
        if i % 25 == 0:
            reporter.check()
            reporter.update(done=i, current=p)
        ph = _partial_hash(p)
        if ph:
            partial_groups[(fsize, ph)].append(p)

    # Stage 3: Full SHA-256 hash for partial matches
    duplicate_groups = []
    total_wasted_bytes = 0
    total_extra_copies = 0

    to_confirm = sum(len(paths) for paths in partial_groups.values() if len(paths) >= 2)
    confirmed = 0
    reporter.update(label="Confirmando cópias idênticas (SHA-256)", done=0, total=to_confirm)
    for (fsize, _), paths in partial_groups.items():
        if len(paths) < 2:
            continue
        full_map: Dict[str, List[str]] = defaultdict(list)
        for p in paths:
            reporter.update(done=confirmed, current=p)
            confirmed += 1
            fh = _full_hash(p, reporter)
            if fh:
                full_map[fh].append(p)

        for fh, identical_paths in full_map.items():
            if len(identical_paths) < 2:
                continue
            # Sort by modification time (keep oldest/original first)
            try:
                identical_paths.sort(key=lambda x: os.path.getmtime(x))
            except Exception:
                pass

            wasted = fsize * (len(identical_paths) - 1)
            total_wasted_bytes += wasted
            total_extra_copies += len(identical_paths) - 1

            files_info = []
            for idx, ipath in enumerate(identical_paths):
                try:
                    mtime = datetime.fromtimestamp(os.path.getmtime(ipath)).strftime("%d/%m/%Y %H:%M")
                except Exception:
                    mtime = ""
                safety = evaluate_file_safety(ipath)
                files_info.append(
                    {
                        "path": ipath,
                        "name": os.path.basename(ipath),
                        "folder": os.path.dirname(ipath),
                        "modified": mtime,
                        "is_original": idx == 0,
                        "safety_level": safety["level"],
                        "safety_label": safety["label"],
                        "safety_reason": safety["reason"],
                    }
                )

            duplicate_groups.append(
                {
                    "hash": fh[:12],
                    "name": os.path.basename(identical_paths[0]),
                    "size_bytes": fsize,
                    "size_formatted": format_bytes(fsize),
                    "wasted_bytes": wasted,
                    "wasted_formatted": format_bytes(wasted),
                    "count": len(identical_paths),
                    "files": files_info,
                }
            )

    duplicate_groups.sort(key=lambda g: g["wasted_bytes"], reverse=True)
    top_groups = duplicate_groups[:100]
    _remember_scanned_paths([f["path"] for g in top_groups for f in g["files"]])

    return {
        "scan_roots": scan_roots,
        "total_scanned": total_scanned,
        "groups_count": len(duplicate_groups),
        "total_extra_copies": total_extra_copies,
        "total_wasted_bytes": total_wasted_bytes,
        "total_wasted_formatted": format_bytes(total_wasted_bytes),
        "groups": top_groups,
    }
