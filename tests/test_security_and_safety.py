"""Security and safety-lock tests for PulsePC deletion and process modules."""

import os
from pathlib import Path
from unittest.mock import patch

from core import cleaner, manager, processes, repair, scanner, software_updater, uninstaller


def test_scanner_protects_system_paths_and_executables():
    protected_sys, _ = scanner.is_protected_file(r"C:\Users\Test\Downloads\driver.sys")
    assert protected_sys is True

    protected_boot, _ = scanner.is_protected_file(r"C:\Users\Test\Downloads\bootmgr")
    assert protected_boot is True

    protected_win, _ = scanner.is_protected_file(r"C:\Windows\System32\drivers\etc\hosts")
    assert protected_win is True

    allowed_installer, _ = scanner.is_protected_file(r"C:\Users\Test\Downloads\setup.exe")
    assert allowed_installer is False

    allowed, reason = scanner.is_protected_file(r"C:\Users\Test\Downloads\video_backup.mp4")
    assert allowed is False
    assert reason == ""


def test_leftover_target_safety_guards():
    assert uninstaller._is_safe_leftover_target(Path(r"C:\Windows")) is False
    assert uninstaller._is_safe_leftover_target(Path(r"C:\Program Files")) is False
    assert uninstaller._is_safe_leftover_target(Path(r"C:\Users\Test\AppData\Roaming\Microsoft")) is False
    assert uninstaller._is_safe_leftover_target(Path(r"C:\Users\Test\AppData\Roaming\SomeOldApp")) is True


def test_clean_app_leftovers_enforces_scan_allowlist(tmp_path):
    rogue_dir = tmp_path / "RogueApp"
    rogue_dir.mkdir()
    rogue_file = rogue_dir / "keep.txt"
    rogue_file.write_text("important", encoding="utf-8")

    # Never scanned -> clean_app_leftovers must refuse to touch it
    with patch("core.uninstaller.move_to_trash") as mock_trash:
        res = uninstaller.clean_app_leftovers(
            folders=[str(rogue_dir)],
            files=[str(rogue_file)],
            registry_keys=[{"root_name": "HKCU", "subkey": r"Software\RogueApp"}],
            app_name="NonExistentAppTest",
        )
        mock_trash.assert_not_called()
        assert res["removed_folders"] == 0
        assert res["removed_files"] == 0
        assert res["removed_keys"] == 0
        assert len(res["errors"]) == 3


def test_clean_app_leftovers_blocks_unsafe_reg_chars():
    app_name = "TestAppUnsafeChars"
    uninstaller._remember_leftover_scan(
        app_name,
        folders=[],
        files=[],
        keys=[{"root_name": "HKCU", "subkey": 'Software\\Bad"Key'}],
    )
    res = uninstaller.clean_app_leftovers(
        folders=[],
        files=[],
        registry_keys=[{"root_name": "HKCU", "subkey": 'Software\\Bad"Key'}],
        app_name=app_name,
    )
    assert res["removed_keys"] == 0
    assert any("caracteres inválidos" in e for e in res["errors"])


def test_node_modules_cleaner_requires_scan_and_rejects_links(tmp_path):
    nm_dir = tmp_path / "proj" / "node_modules"
    nm_dir.mkdir(parents=True)
    (nm_dir / "dep.js").write_text("console.log(1);", encoding="utf-8")

    with cleaner._node_modules_lock:
        cleaner._allowed_node_modules = None

    with patch("core.cleaner.move_to_trash") as mock_trash:
        res = cleaner.clean_inactive_node_modules([str(nm_dir)])
        mock_trash.assert_not_called()
        assert res["removed_count"] == 0
        assert len(res["errors"]) == 1

    # Simulate an allowlisted path that turns out to be a symlink/junction
    with cleaner._node_modules_lock:
        cleaner._allowed_node_modules = {os.path.normcase(os.path.abspath(str(nm_dir)))}
    with patch("core.cleaner._is_path_link_or_junction", return_value=True), \
         patch("core.cleaner.move_to_trash") as mock_trash:
        res2 = cleaner.clean_inactive_node_modules([str(nm_dir)])
        mock_trash.assert_not_called()
        assert res2["removed_count"] == 0


def test_manager_facade_exports_and_process_protection():
    assert manager.kill_process is processes.kill_process
    assert manager.clean_app_leftovers is uninstaller.clean_app_leftovers

    self_res = processes.kill_process(os.getpid())
    assert self_res["success"] is False

    sys_res = processes.kill_process(4)
    assert sys_res["success"] is False


def test_uninstaller_command_parser_blocks_shell_injection_and_interpreters():
    assert uninstaller._parse_uninstall_command('cmd.exe /c whoami') is None
    assert uninstaller._parse_uninstall_command('powershell.exe -Command "Get-Process"') is None
    assert uninstaller._parse_uninstall_command('"C:\\Windows\\System32\\msiexec.exe" /X{1234} & calc.exe') is None
    assert uninstaller._parse_uninstall_command('"C:\\Windows\\System32\\msiexec.exe" /X{1234} | more') is None

    # Valid msiexec command parses cleanly to argv list without shell
    parsed = uninstaller._parse_uninstall_command('MsiExec.exe /X{11111111-1111-1111-1111-111111111111}')
    assert parsed is not None
    assert Path(parsed[0]).name.lower() == "msiexec.exe"
    assert parsed[1] == "/X{11111111-1111-1111-1111-111111111111}"


def test_create_restore_point_uses_env_var_not_string_interpolation():
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env", {})

        class Dummy:
            returncode = 0
            stdout = "PULSEPC_RP_CREATED"
            stderr = ""

        return Dummy()

    with patch("core.repair.is_admin", return_value=True), \
         patch("core.repair.subprocess.run", side_effect=fake_run), \
         patch("core.repair.record_action"):
        res = repair.create_restore_point("Teste; $(calc) `whoami`\nSafe-1")
        assert res["success"] is True
        assert "$env:PULSEPC_RP_DESC" in captured["cmd"][-1]
        assert "calc" in captured["env"]["PULSEPC_RP_DESC"]  # plain alphanumeric data only
        assert ";" not in captured["env"]["PULSEPC_RP_DESC"]
        assert "$" not in captured["env"]["PULSEPC_RP_DESC"]
        assert "`" not in captured["env"]["PULSEPC_RP_DESC"]
        assert "\n" not in captured["env"]["PULSEPC_RP_DESC"]


def test_scanner_blocks_unc_links_and_enforces_scan_allowlist(tmp_path):
    assert scanner.is_protected_file(r"\\attacker.local\share\file.txt")[0] is True
    assert scanner.open_in_explorer(r"\\attacker.local\share")["success"] is False

    target = tmp_path / "unscanned.bin"
    target.write_bytes(b"data")

    with scanner._scanner_lock:
        scanner._allowed_scanner_paths.clear()

    with patch("core.scanner.move_to_trash") as mock_trash:
        res = scanner.remove_files_safe([str(target)], permanent=False)
        mock_trash.assert_not_called()
        assert res["removed_count"] == 0
        assert any("última varredura" in e for e in res["errors"])

    # Even if allowlisted, a symlink/junction must be blocked
    scanner._remember_scanned_paths([str(target)])
    with patch("core.scanner._is_path_reparse_or_link", return_value=True), \
         patch("core.scanner.move_to_trash") as mock_trash:
        res2 = scanner.remove_files_safe([str(target)], permanent=False)
        mock_trash.assert_not_called()
        assert res2["removed_count"] == 0


def test_software_updater_rejects_unscanned_package_ids():
    fake_scan = {"available": True, "items": [{"id": "Mozilla.Firefox", "name": "Firefox", "installed_version": "1", "available_version": "2", "source": "winget"}]}
    with patch("core.software_updater.scan_software_updates", return_value=fake_scan):
        res = software_updater.start_software_upgrade(["Arbitrary.UnscannedPkg"])
        assert res["success"] is False


def test_scanner_safety_advisor_and_classification():
    # Game engine packages must be marked as avoid (do not delete)
    val_pak = scanner.evaluate_file_safety(r"F:\Riot Games\VALORANT\live\ShooterGame\Content\Paks\pakchunk10-WindowsClient.ucas")
    assert val_pak["level"] == "avoid"

    elden_bdt = scanner.evaluate_file_safety(r"F:\ELDEN RING NIGHTREIGN\ELDEN RING NIGHTREIGN\data2.bdt")
    assert elden_bdt["level"] == "avoid"
    assert scanner.classify_file(r"F:\ELDEN RING NIGHTREIGN\data2.bdt") == "Jogos, IA & Dados"

    # Virtual disks & compressed virtual disks must be marked as avoid and VM category
    claude_vhdx = scanner.evaluate_file_safety(r"C:\Users\pedro\AppData\Local\Claude-Data\claude\rootfs.vhdx.zst")
    assert claude_vhdx["level"] == "avoid"
    assert scanner.classify_file(r"C:\Users\pedro\AppData\Local\Claude-Data\claude\rootfs.vhdx.zst") == "Discos Virtuais / VMs"

    # GPU shader cache & standalone installer in Downloads -> safe
    shader = scanner.evaluate_file_safety(r"C:\Users\pedro\AppData\Local\AMD\DxCache\shader_123.bin")
    assert shader["level"] == "safe"

    dl_installer = scanner.evaluate_file_safety(r"C:\Users\pedro\Downloads\DiscordSetup.exe")
    assert dl_installer["level"] == "safe"

    # ROM / archive in Downloads -> review (not blindly safe)
    rom = scanner.evaluate_file_safety(r"F:\zelda\The Legend of Zelda [0400486024dec000].nup")
    assert rom["level"] == "review"
    assert scanner.classify_file(r"F:\zelda\The Legend of Zelda.nup") == "Jogos, IA & Dados"

    zip_dl = scanner.evaluate_file_safety(r"C:\Users\pedro\Downloads\Pure 3.21 Highres.zip")
    assert zip_dl["level"] == "review"

    # Protected system file -> system
    pagefile = scanner.evaluate_file_safety(r"F:\pagefile.sys", protected=True, protection_reason="Memória virtual")
    assert pagefile["level"] == "system"
