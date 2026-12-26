import ctypes
from ctypes import wintypes
import glob
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

_node_modules_lock = threading.Lock()
_allowed_node_modules: Optional[Set[str]] = None

from core.health import format_bytes, is_admin, is_link_or_junction
from core.history import record_action
from core.jobs import NullReporter, ProgressReporter
from core.trash import move_to_trash, path_size


class SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("i64Size", ctypes.c_longlong),
        ("i64NumItems", ctypes.c_longlong),
    ]


# A program or installer may still be using what it put in the temporary folders today
RECENT_TEMP_SECONDS = 24 * 3600

SHERB_NOCONFIRMATION = 0x00000001
SHERB_NOPROGRESSUI = 0x00000002
SHERB_NOSOUND = 0x00000004


def query_recycle_bin() -> Tuple[int, int]:
    """Return (bytes, item_count) in the Windows Recycle Bin."""
    try:
        rbinfo = SHQUERYRBINFO()
        rbinfo.cbSize = ctypes.sizeof(SHQUERYRBINFO)
        res = ctypes.windll.shell32.SHQueryRecycleBinW(None, ctypes.byref(rbinfo))
        if res == 0:
            return max(0, int(rbinfo.i64Size)), max(0, int(rbinfo.i64NumItems))
    except Exception:
        pass
    return 0, 0


def empty_recycle_bin() -> Tuple[int, int]:
    """Empty the Windows Recycle Bin and return (bytes_freed, items_removed)."""
    size_before, count_before = query_recycle_bin()
    if count_before == 0 and size_before == 0:
        return 0, 0
    try:
        flags = SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND
        ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, flags)
        size_after, count_after = query_recycle_bin()
        return max(0, size_before - size_after), max(0, count_before - count_after)
    except Exception:
        return 0, 0


def _get_browser_cache_dirs() -> List[Path]:
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    roaming_app = Path(os.environ.get("APPDATA", ""))
    dirs: List[Path] = []

    # Chromium-based browsers (Chrome, Edge, Brave, Vivaldi, Opera)
    chromium_roots = [
        local_app / "Google" / "Chrome" / "User Data",
        local_app / "Microsoft" / "Edge" / "User Data",
        local_app / "BraveSoftware" / "Brave-Browser" / "User Data",
        local_app / "Vivaldi" / "User Data",
        local_app / "Opera Software" / "Opera Stable",
        local_app / "Opera Software" / "Opera GX Stable",
    ]
    # "Cache" already contains "Cache_Data"; listing both counted the same bytes twice.
    cache_subfolders = [
        Path("Cache"),
        Path("Code Cache"),
        Path("GPUCache"),
        Path("Service Worker") / "CacheStorage",
    ]

    for root in chromium_roots:
        if not root.exists():
            continue
        # Check Default and Profile * folders (or root itself for Opera)
        profiles = [root / "Default"] + list(root.glob("Profile *")) + [root]
        for prof in profiles:
            if not prof.exists():
                continue
            for sub in cache_subfolders:
                target = prof / sub
                if target.exists() and target not in dirs:
                    dirs.append(target)

    # Firefox cache2
    ff_profiles = local_app / "Mozilla" / "Firefox" / "Profiles"
    if ff_profiles.exists():
        for prof in ff_profiles.glob("*"):
            c2 = prof / "cache2"
            if c2.exists():
                dirs.append(c2)

    return dirs


def _get_app_cache_dirs() -> List[Path]:
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    roaming_app = Path(os.environ.get("APPDATA", ""))
    candidates = [
        roaming_app / "discord" / "Cache",
        roaming_app / "discord" / "Code Cache",
        roaming_app / "discord" / "GPUCache",
        roaming_app / "Code" / "Cache",
        roaming_app / "Code" / "CachedData",
        roaming_app / "Code" / "GPUCache",
        local_app / "Spotify" / "Storage",
        local_app / "Spotify" / "Data",
        local_app / "Packages" / "MSTeams_8wekyb3d8bbwe" / "LocalCache" / "Microsoft" / "MSTeams" / "EBWebView" / "Default" / "Cache",
        local_app / "NVIDIA" / "DXCache",
        local_app / "NVIDIA" / "GLCache",
        local_app / "AMD" / "DxCache",
        local_app / "D3DSCache",
    ]
    return [p for p in candidates if p.exists()]


def get_junk_categories() -> List[Dict[str, Any]]:
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    roaming_app = Path(os.environ.get("APPDATA", ""))
    user_temp = Path(os.environ.get("TEMP", str(local_app / "Temp")))
    win_dir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    prog_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    user_home = Path.home()

    return [
        {
            "id": "user_temp",
            "name": "Temporários da sua conta",
            "description": "Criados por programas e instaladores. Os das últimas 24 horas ficam.",
            "min_age_s": RECENT_TEMP_SECONDS,
            "safe": True,
            "requires_admin": False,
            "default_checked": True,
            "paths": [user_temp],
            "patterns": [],
        },
        {
            "id": "win_temp",
            "name": "Temporários do Windows",
            "description": "Criados por serviços do sistema. Os das últimas 24 horas ficam.",
            "min_age_s": RECENT_TEMP_SECONDS,
            "safe": True,
            "requires_admin": True,
            "default_checked": True,
            "paths": [win_dir / "Temp"],
            "patterns": [],
        },
        {
            "id": "prefetch",
            "name": "Pré-carregamento antigo (Prefetch)",
            "description": "Arquivos de pré-carregamento antigos do Windows (C:\\Windows\\Prefetch).",
            "safe": True,
            "requires_admin": True,
            "default_checked": True,
            "paths": [win_dir / "Prefetch"],
            "patterns": [],
        },
        {
            "id": "browser_cache",
            "name": "Cache dos navegadores",
            "description": "Imagens e páginas guardadas pelo Chrome, Edge, Brave, Opera e Firefox. Senhas, logins e histórico ficam.",
            "safe": True,
            "requires_admin": False,
            "default_checked": True,
            "paths": _get_browser_cache_dirs(),
            "patterns": [],
        },
        {
            "id": "app_cache",
            "name": "Cache de aplicativos e de vídeo",
            "description": "Discord, Spotify, VS Code e shaders da placa de vídeo. Os jogos recriam os shaders na próxima abertura.",
            "safe": True,
            "requires_admin": False,
            "default_checked": True,
            "paths": _get_app_cache_dirs(),
            "patterns": [],
        },
        {
            "id": "win_update",
            "name": "Downloads antigos do Windows Update",
            "description": "Pacotes de atualização já instalados armazenados em SoftwareDistribution\\Download.",
            "safe": True,
            "requires_admin": True,
            "default_checked": True,
            "paths": [win_dir / "SoftwareDistribution" / "Download"],
            "patterns": [],
        },
        {
            "id": "wer_logs",
            "name": "Relatórios de erro e logs",
            "description": "Registros de travamentos passados. Sem administrador, só os da sua conta são limpos.",
            "safe": True,
            "requires_admin": False,
            "default_checked": True,
            "paths": [
                local_app / "Microsoft" / "Windows" / "WER" / "ReportArchive",
                local_app / "Microsoft" / "Windows" / "WER" / "ReportQueue",
                prog_data / "Microsoft" / "Windows" / "WER" / "ReportArchive",
                prog_data / "Microsoft" / "Windows" / "WER" / "ReportQueue",
                local_app / "CrashDumps",
                win_dir / "Logs" / "CBS",
            ],
            "patterns": [],
        },
        {
            "id": "thumbnails",
            "name": "Miniaturas do Explorador de Arquivos",
            "description": "O Windows cria de novo ao abrir as pastas.",
            "safe": True,
            "requires_admin": False,
            "default_checked": True,
            "paths": [],
            "patterns": [str(local_app / "Microsoft" / "Windows" / "Explorer" / "thumbcache_*.db")],
        },
        {
            "id": "recycle_bin",
            "name": "Lixeira",
            "description": "Tudo o que você e o PulsePC mandaram para a Lixeira, em todos os discos. Esvaziar é permanente.",
            "safe": False,
            "requires_admin": False,
            # Never pre-selected: it is what lets the user undo the other clean-ups
            "default_checked": False,
            "paths": [],
            "patterns": [],
        },
        {
            "id": "dev_cache",
            "name": "Cache de ferramentas de programação",
            "description": "Pacotes já baixados pelo pip, npm, Yarn, NuGet, Cargo e Gradle. Eles baixam de novo quando precisar.",
            "safe": True,
            "requires_admin": False,
            "default_checked": True,
            "paths": [
                p for p in [
                    local_app / "pip" / "cache",
                    roaming_app / "npm-cache",
                    local_app / "Yarn" / "Cache",
                    user_home / ".nuget" / "packages",
                    local_app / "NuGet" / "v3-cache",
                    user_home / ".cargo" / "registry" / "cache",
                    user_home / ".gradle" / "caches",
                    local_app / "pypoetry" / "cache",
                ] if p.exists()
            ],
            "patterns": [],
        },
        {
            "id": "creator_cache",
            "name": "Cache de editores de vídeo",
            "description": "Prévias e renderizações temporárias do Adobe, CapCut, DaVinci e OBS.",
            "safe": True,
            "requires_admin": False,
            "default_checked": True,
            "paths": [
                p for p in [
                    roaming_app / "Adobe" / "Common" / "Media Cache Files",
                    roaming_app / "Adobe" / "Common" / "Media Cache",
                    local_app / "CapCut" / "User Data" / "Cache",
                    local_app / "CapCut" / "User Data" / "Logs",
                    roaming_app / "Blackmagic Design" / "DaVinci Resolve" / "Support" / "CrashReports",
                    roaming_app / "obs-studio" / "logs",
                    roaming_app / "obs-studio" / "crashes",
                ] if p.exists()
            ],
            "patterns": [],
        },
    ]


def _is_recent(st: os.stat_result, min_age_s: float) -> bool:
    """Created or changed less than min_age_s ago. The creation date matters because files
    extracted by an installer keep the old modification date they had in the package."""
    if not min_age_s:
        return False
    created = getattr(st, "st_birthtime", st.st_ctime)
    return max(st.st_mtime, created) > time.time() - min_age_s


def _scan_directory(
    dir_path: Path, max_samples: int = 8, reporter: Optional[ProgressReporter] = None, min_age_s: float = 0
) -> Tuple[int, int, List[str]]:
    total_size = 0
    file_count = 0
    samples: List[str] = []
    if not dir_path.exists():
        return 0, 0, []

    stack = [str(dir_path)]
    while stack:
        current = stack.pop()
        if reporter is not None:
            reporter.check()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if is_link_or_junction(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            if _is_recent(st, min_age_s):
                                continue
                            total_size += st.st_size
                            file_count += 1
                            if len(samples) < max_samples:
                                samples.append(entry.path)
                    except Exception:
                        continue
        except Exception:
            continue
    return total_size, file_count, samples


def scan_junk(reporter: Optional[ProgressReporter] = None) -> Dict[str, Any]:
    reporter = reporter or NullReporter()
    admin = is_admin()
    categories = get_junk_categories()
    results = []
    grand_total_bytes = 0
    grand_total_files = 0

    for step, cat in enumerate(categories, start=1):
        reporter.check()
        reporter.update(label=cat["name"], done=step - 1, total=len(categories), scanned=grand_total_files)
        cat_bytes = 0
        cat_files = 0
        cat_samples: List[str] = []

        if cat["id"] == "recycle_bin":
            rb_bytes, rb_items = query_recycle_bin()
            cat_bytes += rb_bytes
            cat_files += rb_items
            if rb_items > 0:
                cat_samples.append(f"Lixeira do Sistema ({rb_items} itens)")
        else:
            for p in cat["paths"]:
                sz, cnt, smp = _scan_directory(p, reporter=reporter, min_age_s=cat.get("min_age_s", 0))
                cat_bytes += sz
                cat_files += cnt
                for s in smp:
                    if len(cat_samples) < 8:
                        cat_samples.append(s)

            for pat in cat["patterns"]:
                for matched in glob.glob(pat):
                    try:
                        st = os.stat(matched)
                        cat_bytes += st.st_size
                        cat_files += 1
                        if len(cat_samples) < 8:
                            cat_samples.append(matched)
                    except Exception:
                        continue

        grand_total_bytes += cat_bytes
        grand_total_files += cat_files

        results.append(
            {
                "id": cat["id"],
                "name": cat["name"],
                "description": cat["description"],
                "safe": cat["safe"],
                "requires_admin": cat["requires_admin"],
                "blocked": cat["requires_admin"] and not admin,
                "default_checked": cat["default_checked"] and not (cat["requires_admin"] and not admin),
                "size_bytes": cat_bytes,
                "size_formatted": format_bytes(cat_bytes),
                "file_count": cat_files,
                "samples": cat_samples,
            }
        )

    return {
        "total_bytes": grand_total_bytes,
        "total_formatted": format_bytes(grand_total_bytes),
        "total_files": grand_total_files,
        "is_admin": admin,
        "categories": results,
    }


def _clean_directory_contents(dir_path: Path, min_age_s: float = 0) -> Tuple[int, int, int, int]:
    """Delete files and subdirectories inside dir_path without deleting dir_path itself.

    Returns (bytes freed, files removed, skipped because locked, kept because newer than min_age_s).
    """
    bytes_freed = 0
    files_removed = 0
    skipped_locked = 0
    kept_recent = 0

    if not dir_path.exists():
        return 0, 0, 0, 0

    # Manual walk instead of os.walk: os.walk descends into NTFS junctions, which would
    # delete files that live outside the folder being cleaned. Links are left untouched.
    subdirs: List[str] = []
    stack = [str(dir_path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except Exception:
            continue
        for entry in entries:
            try:
                if is_link_or_junction(entry):
                    skipped_locked += 1
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                    # Dated before its files go away, since deleting them changes the folder's date
                    if not _is_recent(entry.stat(follow_symlinks=False), min_age_s):
                        subdirs.append(entry.path)
                    continue
                st = entry.stat(follow_symlinks=False)
                if _is_recent(st, min_age_s):
                    kept_recent += 1
                    continue
                sz = st.st_size
                os.chmod(entry.path, 0o666)
                os.remove(entry.path)
                bytes_freed += sz
                files_removed += 1
            except Exception:
                skipped_locked += 1

    # Children were discovered after their parents, so reverse order removes the deepest first.
    for dpath in reversed(subdirs):
        try:
            os.rmdir(dpath)
        except Exception:
            pass

    return bytes_freed, files_removed, skipped_locked, kept_recent


def clean_junk(selected_ids: List[str], record_in_history: bool = True) -> Dict[str, Any]:
    categories = get_junk_categories()
    selected_set = set(selected_ids)
    admin = is_admin()

    total_freed = 0
    total_removed = 0
    total_skipped = 0
    total_recent = 0
    details_by_cat = []

    for cat in categories:
        if cat["id"] not in selected_set:
            continue
        if cat["requires_admin"] and not admin:
            details_by_cat.append(
                {
                    "id": cat["id"],
                    "name": cat["name"],
                    "bytes_freed": 0,
                    "formatted_freed": format_bytes(0),
                    "files_removed": 0,
                    "skipped_in_use": 0,
                    "kept_recent": 0,
                    "skipped_no_admin": True,
                }
            )
            continue

        cat_freed = 0
        cat_removed = 0
        cat_skipped = 0
        cat_recent = 0

        if cat["id"] == "recycle_bin":
            rb_freed, rb_removed = empty_recycle_bin()
            cat_freed += rb_freed
            cat_removed += rb_removed
        else:
            for p in cat["paths"]:
                b_freed, f_rem, f_skip, f_recent = _clean_directory_contents(p, cat.get("min_age_s", 0))
                cat_freed += b_freed
                cat_removed += f_rem
                cat_skipped += f_skip
                cat_recent += f_recent

            for pat in cat["patterns"]:
                for matched in glob.glob(pat):
                    try:
                        if _is_path_link_or_junction(Path(matched)):
                            cat_skipped += 1
                            continue
                        sz = os.path.getsize(matched)
                        os.remove(matched)
                        cat_freed += sz
                        cat_removed += 1
                    except Exception:
                        cat_skipped += 1

        total_freed += cat_freed
        total_removed += cat_removed
        total_skipped += cat_skipped
        total_recent += cat_recent
        details_by_cat.append(
            {
                "id": cat["id"],
                "name": cat["name"],
                "bytes_freed": cat_freed,
                "formatted_freed": format_bytes(cat_freed),
                "files_removed": cat_removed,
                "skipped_in_use": cat_skipped,
                "kept_recent": cat_recent,
                "skipped_no_admin": False,
            }
        )

    if record_in_history and (total_freed > 0 or total_removed > 0):
        record_action(
            action_type="cleaner",
            title="Limpeza",
            details=f"Liberados {format_bytes(total_freed)} ({total_removed} arquivos removidos)",
            bytes_cleaned=total_freed,
            files_removed=total_removed,
        )

    return {
        "bytes_freed": total_freed,
        "formatted_freed": format_bytes(total_freed),
        "files_removed": total_removed,
        "skipped_in_use": total_skipped,
        "kept_recent": total_recent,
        "skipped_no_admin": [d["name"] for d in details_by_cat if d["skipped_no_admin"]],
        "is_admin": admin,
        "categories": details_by_cat,
    }


def _last_project_activity(project: Path, nm_path: Path, stop_at: Path, cutoff: float) -> float:
    """Most recent sign of work on a project: any source file, or git activity in it or above it.
    Stops as soon as something newer than `cutoff` shows up."""
    newest = 0.0

    def _seen(path: str) -> bool:
        nonlocal newest
        try:
            newest = max(newest, os.stat(path).st_mtime)
        except OSError:
            pass
        return newest >= cutoff

    if _seen(str(nm_path)):
        return newest
    folder = project
    while True:
        git = folder / ".git"
        if git.exists():
            if any(_seen(str(git / n)) for n in ("index", "HEAD", "logs/HEAD", "FETCH_HEAD")):
                return newest
            break
        if folder == stop_at or folder.parent == folder:
            break
        folder = folder.parent
    for root, dirs, files in os.walk(str(project)):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git")]
        for name in files:
            if _seen(os.path.join(root, name)):
                return newest
    return newest


def scan_inactive_node_modules(
    search_roots: Optional[List[str]] = None,
    days_inactive: int = 30,
) -> Dict[str, Any]:
    """Find node_modules of projects nobody worked on in > X days and that npm install can restore."""
    user_home = Path.home()
    if not search_roots:
        roots = [
            user_home / "Desktop",
            user_home / "Documents",
            user_home / "projects",
            user_home / "source" / "repos",
            user_home / "workspace",
            user_home / "dev",
        ]
    else:
        roots = [Path(r) for r in search_roots]

    cutoff_time = time.time() - (days_inactive * 86400)
    found_projects: List[Dict[str, Any]] = []
    total_bytes = 0

    for r in roots:
        if not r.exists():
            continue
        base_depth = len(r.parts)
        for root, dirs, files in os.walk(str(r)):
            # Ignore VCS and cache dirs
            dirs[:] = [d for d in dirs if d not in (".git", ".svn", ".gemini", "AppData", "$RECYCLE.BIN", ".idea", ".vscode")]
            if "node_modules" in dirs:
                nm_path = Path(root) / "node_modules"
                dirs.remove("node_modules")  # Do not recurse into node_modules
                try:
                    # Without a package.json there is nothing to reinstall it from
                    if _is_path_link_or_junction(nm_path) or not (Path(root) / "package.json").exists():
                        continue
                    mtime = _last_project_activity(Path(root), nm_path, r, cutoff_time)

                    if mtime < cutoff_time:
                        sz = path_size(str(nm_path))
                        total_bytes += sz
                        days_old = round((time.time() - mtime) / 86400, 1)
                        found_projects.append({
                            "project_name": Path(root).name,
                            "project_dir": root,
                            "path": str(nm_path),
                            "days_inactive": days_old,
                            "size_bytes": sz,
                            "size_formatted": format_bytes(sz),
                        })
                except Exception:
                    pass

            cur_depth = len(Path(root).parts) - base_depth
            if cur_depth >= 4:
                dirs.clear()

    found_projects.sort(key=lambda x: x["size_bytes"], reverse=True)
    with _node_modules_lock:
        global _allowed_node_modules
        _allowed_node_modules = {os.path.normcase(os.path.abspath(p["path"])) for p in found_projects}
    return {
        "projects": found_projects,
        "total_projects": len(found_projects),
        "total_bytes": total_bytes,
        "total_formatted": format_bytes(total_bytes),
    }


def _is_path_link_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(os.path, "isjunction", None)
        if is_junction is not None and is_junction(str(path)):
            return True
    except OSError:
        return True
    return False


def clean_inactive_node_modules(paths: List[str]) -> Dict[str, Any]:
    """Move selected inactive node_modules folders from the last scan to the Recycle Bin safely."""
    cleaned_bytes = 0
    removed_count = 0
    errors: List[str] = []

    with _node_modules_lock:
        allowed = set(_allowed_node_modules) if _allowed_node_modules is not None else set()

    for p_str in paths:
        norm = os.path.normcase(os.path.abspath(p_str))
        p = Path(p_str)
        if norm not in allowed:
            errors.append(f"{p.parent.name}: caminho ignorado (execute o scan primeiro)")
            continue
        if not p.exists() or p.name.lower() != "node_modules" or _is_path_link_or_junction(p):
            continue
        try:
            cleaned_bytes += move_to_trash(str(p))
            removed_count += 1
        except Exception as e:
            errors.append(f"{p.parent.name}: {str(e)}")

    if removed_count > 0:
        record_action(
            action_type="cleaner",
            title="Projetos de programação parados",
            details=f"Removidas {removed_count} pastas node_modules inativas ({format_bytes(cleaned_bytes)} movidos para a Lixeira)",
            files_removed=removed_count,
        )

    return {
        "success": removed_count > 0 or not errors,
        "removed_count": removed_count,
        "cleaned_bytes": cleaned_bytes,
        "cleaned_formatted": format_bytes(cleaned_bytes),
        "errors": errors,
    }
