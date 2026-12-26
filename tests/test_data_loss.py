"""Guards against losing user data: Recycle Bin, leftovers, safety labels, node_modules, duplicates."""

import os
import time
from unittest.mock import patch
import winreg

import pytest

from core import cleaner, scanner, trash, uninstaller


# ---------- Recycle Bin ----------
def test_trash_refuses_what_the_bin_cannot_hold(tmp_path):
    f = tmp_path / "video.mp4"
    f.write_bytes(b"x" * 100)
    with patch("core.trash.path_size", return_value=10**15), \
         patch("core.trash._volume_guid", return_value="{g}"), \
         patch("core.trash._read_dword", side_effect=lambda h, k, n: 1000 if n == "MaxCapacity" else None), \
         patch("core.trash._shell_recycle") as shell_op:
        with pytest.raises(trash.TrashError, match="não foi apagado"):
            trash.move_to_trash(str(f))
        shell_op.assert_not_called()
    assert f.exists()


@pytest.mark.parametrize("name", ["NukeOnDelete", "NoRecycleFiles"])
def test_trash_refuses_when_the_bin_is_turned_off(name):
    with patch("core.trash._volume_guid", return_value="{g}"), \
         patch("core.trash._read_dword", side_effect=lambda h, k, n: 1 if n == name else None):
        assert trash.why_not_recyclable(r"C:\a.txt", 1)


def test_trash_refuses_drives_without_a_bin():
    with patch("core.trash.ctypes") as c:
        c.windll.kernel32.GetDriveTypeW.return_value = 2  # removable
        assert "não tem Lixeira" in trash.why_not_recyclable(r"E:\a.txt", 1)


def test_trash_reports_an_item_that_was_erased_instead(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x")
    with patch("core.trash._shell_recycle", side_effect=lambda p: os.remove(p) or False):
        with pytest.raises(trash.TrashError, match="permanentemente"):
            trash.move_to_trash(str(f))


def test_recycle_bin_is_never_preselected():
    cats = {c["id"]: c for c in cleaner.get_junk_categories()}
    assert cats["recycle_bin"]["default_checked"] is False
    assert cats["recycle_bin"]["safe"] is False


# ---------- Leftovers ----------
def _entry(name, ghost=False, location=""):
    return {"name": name, "uninstall_string": "", "install_location": location, "icon": "", "is_ghost": ghost,
            "root_name": "HKCU", "subkey": f"Software\\X\\{name}", "display": f"HKCU\\Software\\X\\{name}"}


@pytest.fixture
def fake_pc(tmp_path, monkeypatch):
    """Isolated AppData / Program Files, no real registry and no running processes."""
    for var in ("APPDATA", "LOCALAPPDATA", "ProgramData", "ProgramFiles", "ProgramFiles(x86)", "PUBLIC"):
        d = tmp_path / "pc" / "u" / var.replace("(", "").replace(")", "")
        d.mkdir(parents=True)
        monkeypatch.setenv(var, str(d))
    monkeypatch.setattr(uninstaller.Path, "home", classmethod(lambda cls: tmp_path / "pc" / "u"))
    monkeypatch.setattr(uninstaller.psutil, "process_iter", lambda attrs=None: [])
    monkeypatch.setattr(uninstaller.winreg, "OpenKey", lambda *a, **k: (_ for _ in ()).throw(OSError()))

    def make(var, name):
        d = tmp_path / "pc" / "u" / var / name
        d.mkdir(parents=True)
        (d / "f.txt").write_text("data")
        return str(d)

    return make


def _scan(name, entries, publisher=""):
    with patch("core.uninstaller._iter_uninstall_entries", return_value=iter(entries)):
        return uninstaller.scan_app_leftovers(name, publisher)


def test_installed_program_has_no_leftovers(fake_pc):
    folder = fake_pc("APPDATA", "obsidian")
    res = _scan("Obsidian", [_entry("Obsidian")])
    assert res["still_installed"] is True and res["total_items"] == 0
    with patch("core.uninstaller._iter_uninstall_entries", side_effect=lambda: iter([_entry("Obsidian")])), \
         patch("core.uninstaller.move_to_trash") as mv:
        out = uninstaller.clean_app_leftovers([folder], [], [], "Obsidian")
        mv.assert_not_called()
    assert "ainda está instalado" in out["errors"][0]


def test_removed_program_leftovers_are_found(fake_pc):
    fake_pc("APPDATA", "obsidian")
    fake_pc("LOCALAPPDATA", "obsidian-updater")
    names = {f["name"] for f in _scan("Obsidian", [])["folders"]}
    assert names == {"obsidian", "obsidian-updater"}


def test_publisher_and_partial_words_never_match(fake_pc):
    fake_pc("LOCALAPPDATA", "Microsoft VS Code")
    fake_pc("LOCALAPPDATA", "ConnectedDevicesPlatform")
    fake_pc("LOCALAPPDATA", "Riot Games")
    assert _scan("AMD Software", [], "Advanced Micro Devices, Inc.")["total_items"] == 0
    assert _scan("VALORANT", [], "Riot Games, Inc")["total_items"] == 0


def test_all_words_of_the_name_are_required(fake_pc):
    fake_pc("LOCALAPPDATA", "Visual Studio 2022")
    assert _scan("Microsoft Visual Studio Code (User)", [])["total_items"] == 0


def test_folder_of_another_installed_program_is_left_out(fake_pc):
    fake_pc("APPDATA", "Acme Player")
    shared = fake_pc("LOCALAPPDATA", "Acme Studio Shared")
    others = [_entry("Acme Player"), _entry("Zeta", location=os.path.join(shared, "bin"))]
    assert _scan("Acme", others)["folders"] == []


def test_program_on_an_unplugged_drive_is_not_a_ghost():
    with patch("core.uninstaller.os.path.exists", return_value=False):
        assert uninstaller._is_ghost_program(r'"Q:\Jogos\App\unins000.exe"', r"Q:\Jogos\App") is False


def test_program_that_only_lost_its_uninstaller_is_not_a_ghost(tmp_path):
    steam = tmp_path / "Steam"
    (steam / "steamapps").mkdir(parents=True)
    (steam / "steam.exe").write_text("x")
    assert uninstaller._is_ghost_program(str(steam / "uninstall.exe")) is False
    portable = tmp_path / "ffmpeg"
    (portable / "build" / "bin").mkdir(parents=True)
    assert uninstaller._is_ghost_program("winget uninstall --product-code X", str(portable)) is False
    assert uninstaller._is_ghost_program(f'"{tmp_path / "Sumiu" / "uninstall.exe"}"') is True


def test_tool_that_only_mentions_the_program_is_left_out(fake_pc):
    fake_pc("LOCALAPPDATA", "OpenSteamTool")
    fake_pc("LOCALAPPDATA", "Steam")
    assert [f["name"] for f in _scan("Steam", [])["folders"]] == ["Steam"]


def test_registry_key_is_kept_when_it_cannot_be_backed_up():
    key = {"root_name": "HKCU", "subkey": r"Software\PulsePCTesteInexistente"}
    uninstaller._remember_leftover_scan("AppTesteReg", [], [], [key])
    with patch("core.uninstaller._backup_reg_key", return_value=None), \
         patch("core.uninstaller._delete_reg_key_recursive") as delete:
        res = uninstaller.clean_app_leftovers([], [], [key], "AppTesteReg")
        delete.assert_not_called()
    assert res["removed_keys"] == 0 and "mantida" in res["errors"][0]


def test_registry_key_round_trip_through_the_backup(tmp_path):
    sub = r"Software\PulsePCTesteBackup"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, sub + r"\Filho") as k:
        winreg.SetValueEx(k, "valor", 0, winreg.REG_SZ, "abc")
    key = {"root_name": "HKCU", "subkey": sub}
    uninstaller._remember_leftover_scan("AppTesteBackup", [], [], [key])
    try:
        with patch("core.uninstaller.get_data_dir", return_value=tmp_path), patch("core.uninstaller.record_action"):
            res = uninstaller.clean_app_leftovers([], [], [key], "AppTesteBackup")
        assert res["removed_keys"] == 1
        assert not uninstaller._reg_key_exists(winreg.HKEY_CURRENT_USER, sub)
        backup = next((tmp_path / "registry_backups").glob("*.reg")).read_text(encoding="utf-16")
        assert '"valor"="abc"' in backup
    finally:
        uninstaller._delete_reg_key_recursive(winreg.HKEY_CURRENT_USER, sub, allow_uac=False)


# ---------- "Safe to delete" label ----------
@pytest.mark.parametrize("path", [
    r"C:\Users\x\Documents\banco\producao_2026.bak",
    r"D:\SQL\vendas.log",
    r"C:\Users\x\Documents\tese.old",
    r"D:\backup\oracle.dmp",
    r"D:\temp\entrega.tmp",
    r"C:\Users\x\Downloads\cartao-sd.img",
])
def test_personal_data_is_never_labelled_safe(path):
    assert scanner.evaluate_file_safety(path)["level"] != "safe"


@pytest.mark.parametrize("path", [
    r"C:\Users\x\AppData\Local\Temp\abc.tmp",
    r"C:\Users\x\AppData\Local\CrashDumps\jogo.exe.123.dmp",
    r"C:\ProgramData\App\Logs\servico.log",
])
def test_real_junk_is_still_labelled_safe(path):
    assert scanner.evaluate_file_safety(path)["level"] == "safe"


# ---------- Trash is not freed space ----------
@pytest.mark.parametrize("permanent,counted", [(False, 0), (True, 4)])
def test_only_erased_bytes_count_as_freed(tmp_path, permanent, counted):
    f = tmp_path / "a.bin"
    f.write_bytes(b"data")
    scanner._remember_scanned_paths([str(f)])
    with patch("core.scanner.move_to_trash"), patch("core.scanner.record_action") as rec:
        scanner.remove_files_safe([str(f)], permanent=permanent)
    assert rec.call_args.kwargs["bytes_cleaned"] == counted


# ---------- node_modules ----------
def _project(tmp_path, package_json=True):
    proj = tmp_path / "loja"
    (proj / "node_modules" / "dep").mkdir(parents=True)
    (proj / "src").mkdir()
    (proj / "src" / "app.js").write_text("1")
    if package_json:
        (proj / "package.json").write_text("{}")
    old = time.time() - 90 * 86400
    for root, dirs, files in os.walk(proj, topdown=False):
        for n in files + dirs:
            os.utime(os.path.join(root, n), (old, old))
    return proj


def test_node_modules_of_an_old_project_is_listed(tmp_path):
    _project(tmp_path)
    assert cleaner.scan_inactive_node_modules([str(tmp_path)])["total_projects"] == 1


def test_node_modules_of_a_project_edited_today_is_not_listed(tmp_path):
    proj = _project(tmp_path)
    (proj / "src" / "app.js").write_text("2")
    assert cleaner.scan_inactive_node_modules([str(tmp_path)])["total_projects"] == 0


def test_node_modules_with_recent_git_activity_above_is_not_listed(tmp_path):
    _project(tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "index").write_text("x")
    assert cleaner.scan_inactive_node_modules([str(tmp_path)])["total_projects"] == 0


def test_node_modules_that_npm_cannot_restore_is_not_listed(tmp_path):
    _project(tmp_path, package_json=False)
    assert cleaner.scan_inactive_node_modules([str(tmp_path)])["total_projects"] == 0


# ---------- Duplicates ----------
def test_duplicates_carry_the_safety_level(tmp_path):
    for folder in ("fotos", "steamapps"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "x.bin").write_bytes(b"z" * 3000)
    # pytest runs inside Temp, where everything is "safe": judge the same folders on another drive
    judge = scanner.evaluate_file_safety
    with patch("core.scanner.evaluate_file_safety", side_effect=lambda p: judge(p.replace(str(tmp_path), "D:\\x"))):
        files = scanner.scan_duplicates(str(tmp_path), min_size_kb=1)["groups"][0]["files"]
    by_folder = {os.path.basename(f["folder"]): f["safety_level"] for f in files}
    assert by_folder["steamapps"] == "avoid"
