"""What PulsePC shows and claims must match what was measured or done."""

import subprocess
import sys
import time
from unittest.mock import patch
import winreg

import psutil
import pytest

from core import battery, benchmark, game_booster, game_monitor, health, optimizer, repair, startup

USER_PLAN = "381b4222-f694-41f0-9685-ff5bb260df2e"
FAST_PLAN = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
OTHER_PLAN = "a1841308-3541-4fab-bc81-f71556f20b4a"


# ---------------------------------------------------------------- Game Booster

@pytest.fixture
def child():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], creationflags=subprocess.CREATE_NO_WINDOW)
    yield proc
    proc.kill()
    proc.wait()


@pytest.fixture
def power(tmp_path):
    """A booster with its own config file, and a fake Windows power plan."""
    state = {"active": USER_PLAN, "refuse": False}

    def set_plan(guid):
        if state["refuse"]:
            return False
        state["active"] = guid
        return True

    with patch.object(game_booster, "DATA_DIR", tmp_path), \
         patch.object(game_booster, "BOOSTER_CONFIG_FILE", tmp_path / "booster.json"), \
         patch.object(game_booster, "BACKGROUND_APPS_TO_THROTTLE", set()), \
         patch.object(game_booster, "discover_installed_games", return_value={}), \
         patch.object(game_booster, "record_action"), \
         patch.object(game_booster, "_get_active_power_plan", side_effect=lambda: state["active"]), \
         patch.object(game_booster, "_find_best_performance_plan", return_value=FAST_PLAN), \
         patch.object(game_booster, "_set_active_power_plan", side_effect=set_plan):
        yield state


def test_boosting_twice_still_gives_the_users_plan_and_priority_back(power, child):
    booster = game_booster.GameBooster()
    assert booster.boost_process(child.pid, "Jogo")["success"]
    assert booster.boost_process(child.pid, "Jogo")["success"]
    assert power["active"] == FAST_PLAN
    assert booster.active_game["elevated_priority"] is True
    booster.stop()
    assert power["active"] == USER_PLAN
    assert psutil.Process(child.pid).nice() == psutil.NORMAL_PRIORITY_CLASS


def test_plan_is_restored_after_a_crash_and_kept_if_windows_refuses(power, child):
    game_booster.GameBooster().boost_process(child.pid)  # and PulsePC dies here
    power["refuse"] = True
    game_booster.GameBooster()
    assert power["active"] == FAST_PLAN
    power["refuse"] = False
    game_booster.GameBooster()
    assert power["active"] == USER_PLAN


def test_plan_chosen_by_the_user_during_the_game_is_kept(power, child):
    booster = game_booster.GameBooster()
    booster.boost_process(child.pid)
    power["active"] = OTHER_PLAN
    booster.stop()
    assert power["active"] == OTHER_PLAN


def test_game_with_access_denied_is_still_running(power, child):
    booster = game_booster.GameBooster()
    booster.boost_process(child.pid)
    with patch.object(game_booster.psutil, "Process", side_effect=psutil.AccessDenied(child.pid)):
        assert booster._game_is_running() is True
    child.kill()
    child.wait()
    assert booster._game_is_running() is False


@pytest.mark.parametrize("name, path", [
    ("upc.exe", r"c:\program files (x86)\ubisoft\ubisoft game launcher\upc.exe"),
    ("UplayWebCore.exe", r"c:\program files (x86)\ubisoft\ubisoft game launcher\uplaywebcore.exe"),
    ("iRacingUI.exe", r"f:\steamlibrary\steamapps\common\iracing\ui\iracingui.exe"),
    ("iRacingService64.exe", r"f:\steamlibrary\steamapps\common\iracing\iracingservice64.exe"),
    ("RiotClientUx.exe", r"c:\riot games\riot client\ux\riotclientux.exe"),
    ("EpicOnlineServicesUserHelper.exe", r"c:\program files\epic games\launcher\x\epiconlineservicesuserhelper.exe"),
    ("REDprelauncher.exe", r"d:\games\the witcher 3\redprelauncher.exe"),
])
def test_launchers_and_helpers_are_not_games(power, name, path):
    assert game_booster.GameBooster()._match_process_as_game(1, name, path) is None


@pytest.mark.parametrize("name, path", [
    ("iRacingSim64DX11.exe", r"f:\steamlibrary\steamapps\common\iracing\iracingsim64dx11.exe"),
    ("ACValhalla.exe", r"c:\program files (x86)\ubisoft\ubisoft game launcher\games\ac\acvalhalla.exe"),
    ("VALORANT-Win64-Shipping.exe", r"c:\riot games\valorant\live\valorant-win64-shipping.exe"),
    ("cs2.exe", r"d:\steamlibrary\steamapps\common\cs\game\bin\win64\cs2.exe"),
    ("indie.exe", r"d:\games\indie\binaries\windows\indie.exe"),
])
def test_games_are_still_detected(power, name, path):
    assert game_booster.GameBooster()._match_process_as_game(1, name, path)


def test_turbo_without_a_game_does_not_claim_success():
    with patch.object(game_monitor.booster, "active_game", None), \
         patch.object(game_monitor.booster, "detect_running_game", return_value=None), \
         patch("core.game_monitor.optimize_ram") as ram:
        res = game_monitor.optimize_game_session()
    assert res["success"] is False
    ram.assert_not_called()


# ---------------------------------------------------------------- Memory, turbo and tray

def test_privilege_is_really_enabled():
    # Every Windows process holds this one; before the fix even this answered False
    assert optimizer.enable_windows_privilege("SeChangeNotifyPrivilege") is True
    assert optimizer.enable_windows_privilege("SeNaoExistePrivilege") is False


def test_standby_without_admin_says_it_was_not_cleaned():
    ram = {"trimmed_processes": 4, "freed_bytes": 50 * 1024 * 1024}
    with patch("core.optimizer.enable_windows_privilege", return_value=False), \
         patch("core.optimizer.optimize_ram", return_value=ram), \
         patch("core.optimizer.ctypes.windll") as windll:
        windll.ntdll.NtSetSystemInformation.return_value = -1073741727  # STATUS_PRIVILEGE_NOT_HELD
        res = optimizer.purge_standby_list(record_in_history=False)
    assert res["purged_kernel_standby"] is False
    assert "não foi limpa" in res["message"]
    assert res["freed_mb"] == 50.0


def test_standby_purge_reports_the_size_of_the_list():
    gb = 1024 ** 3
    with patch("core.optimizer.enable_windows_privilege", return_value=True), \
         patch("core.optimizer._standby_bytes", side_effect=[3 * gb, 1 * gb]), \
         patch("core.optimizer.record_action") as record, \
         patch("core.optimizer.ctypes.windll") as windll:
        windll.ntdll.NtSetSystemInformation.return_value = 0
        res = optimizer.purge_standby_list()
    assert res["freed_formatted"] == "2.0 GB"
    assert record.call_args.kwargs["ram_freed_mb"] == 0


def test_turbo_does_not_claim_a_plan_windows_refused():
    ram = {"freed_mb": 1.0, "percent_after": 40}
    with patch("core.game_booster._find_best_performance_plan", return_value=FAST_PLAN), \
         patch("core.game_booster._get_active_power_plan", return_value=USER_PLAN), \
         patch("core.game_booster._set_active_power_plan", return_value=False), \
         patch("core.optimizer.optimize_ram", return_value=ram), \
         patch("core.optimizer.psutil.process_iter", return_value=[]), \
         patch("core.optimizer.record_action") as record:
        res = optimizer.activate_turbo_mode()
    assert res["power_plan"] is None
    assert "não mudou" in record.call_args.kwargs["details"]


def test_tray_boost_reads_the_fields_quick_boost_returns():
    import inspect

    from core import tray

    ram, clean = {"freed_mb": 5.0}, {"formatted_freed": "1 MB", "files_removed": 1, "bytes_freed": 1}
    with patch("core.optimizer.optimize_ram", return_value=ram), \
         patch("core.optimizer.clean_junk", return_value=clean), \
         patch("core.optimizer.optimize_network", return_value={"dns_flushed": True}), \
         patch("core.optimizer.record_action"):
        res = optimizer.quick_boost()
    assert res["cleaner"]["formatted_freed"] == "1 MB" and res["ram"]["freed_mb"] == 5.0
    src = inspect.getsource(tray._action_quick_boost)
    assert 'res["cleaner"]["formatted_freed"]' in src and 'res["ram"]["freed_mb"]' in src


# ---------------------------------------------------------------- Telemetry

def test_game_cpu_is_measured_between_two_reads():
    busy = subprocess.Popen([sys.executable, "-c", "while True: pass"], creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        time.sleep(0.3)
        assert game_monitor._process_usage(busy.pid)["game_cpu_percent"] is None  # nothing to compare yet
        time.sleep(0.8)
        assert game_monitor._process_usage(busy.pid)["game_cpu_percent"] > 0
    finally:
        busy.kill()
        busy.wait()


def test_cpu_clock_reads_the_live_counter():
    clock = health._CpuClock()
    base = psutil.cpu_freq().max
    mhz = clock.read(base)
    assert mhz is None or 0.05 * base < mhz < 3 * base


def test_ping_main_is_sao_paulo_never_the_lowest():
    cache = {"valve_sp": None, "aws_sp": 40, "cloudflare": 3, "checked": True}
    with patch.object(game_monitor, "_ping_cache", cache), patch.object(game_monitor, "_ping_running", True):
        assert game_monitor.measure_game_ping()["main"] == 40
        cache["valve_sp"] = 35
        assert game_monitor.measure_game_ping()["main"] == 35


def test_telemetry_without_sensors_says_none_instead_of_zero():
    metrics = {"cpu": {"percent": 5}, "ram": {}, "gpu": {"load": None, "temp": None, "name": "GPU"}}
    with patch("core.game_monitor.get_realtime_metrics", return_value=metrics), \
         patch("core.game_monitor.measure_game_ping", return_value={"main": None}), \
         patch.object(game_monitor.booster, "active_game", None), \
         patch.object(game_monitor.booster, "detect_running_game", return_value=None):
        telemetry = game_monitor.get_gamer_telemetry()
    assert telemetry["hardware"]["gpu_load"] is None and telemetry["hardware"]["gpu_temp"] is None
    assert ("GPU", "--", "off") in game_monitor._build_hud_cells(telemetry)


def test_desktop_has_no_battery_health():
    with patch("core.battery.psutil.sensors_battery", return_value=None):
        report = battery.get_battery_report(force_refresh=True)
    assert report["health_percent"] is None and report["wear_percent"] is None


# ---------------------------------------------------------------- Benchmark

def _runs(*scores):
    return [{"pulse_score": s} for s in scores]


def test_benchmark_noise_is_not_a_gain():
    # Real runs of one PC, with nothing changed between them
    noise = benchmark.compare_with_history(2937, _runs(2778, 2980, 2797, 3061, 2911))
    assert noise["is_significant"] is False
    assert benchmark.compare_with_history(3600, _runs(2778, 2980, 2797, 3061, 2911))["is_significant"] is True
    assert benchmark.compare_with_history(3600, _runs(2900))["is_significant"] is False
    assert benchmark.compare_with_history(3000, []) is None


# ---------------------------------------------------------------- Restore point

def test_restore_point_skipped_by_windows_is_not_success():
    class Skipped:
        returncode, stdout, stderr = 0, "PULSEPC_RP_SKIPPED", ""

    with patch("core.repair.is_admin", return_value=True), \
         patch("core.repair.subprocess.run", return_value=Skipped), \
         patch("core.repair.record_action") as record:
        res = repair.create_restore_point("x")
    assert res["success"] is False and "24 horas" in res["message"]
    record.assert_not_called()


# ---------------------------------------------------------------- Startup

@pytest.fixture
def fake_startup(tmp_path, monkeypatch):
    """Startup keys and folders of our own, so the real ones are never touched."""
    base = r"Software\PulsePC_Tests"
    monkeypatch.setattr(startup, "APPROVED_PATH", base + r"\Approved")
    monkeypatch.setattr(startup, "RUN_KEY_PATH", base + r"\Run")
    monkeypatch.setattr(startup, "WOW_RUN_KEY_PATH", base + r"\Wow")
    monkeypatch.setattr(startup, "DISABLED_KEY_PATH", base + r"\Moved")
    monkeypatch.setattr(startup, "_REG_SCOPES", {
        "HKCU": (winreg.HKEY_CURRENT_USER, base + r"\Run", "Run"),
        "HKLM": (winreg.HKEY_LOCAL_MACHINE, base + r"\Run", "Run"),
        "HKLM32": (winreg.HKEY_LOCAL_MACHINE, base + r"\Wow", "Run32"),
    })
    monkeypatch.setattr(startup, "record_action", lambda **k: None)
    monkeypatch.setenv("APPDATA", str(tmp_path / "user"))
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "all"))

    def put(key, name, value, kind=winreg.REG_SZ):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, rf"{base}\{key}", 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, name, 0, kind, value)

    yield put
    for key in (r"\Approved\Run", r"\Approved\StartupFolder", r"\Approved", r"\Run", r"\Moved", ""):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, base + key)
        except OSError:
            pass


def _state():
    return {i["name"]: i["enabled"] for i in startup.get_startup_items()}


def test_startup_shows_what_windows_turned_off(fake_startup):
    for name in ("Ligado", "Desligado", "Religado", "SemRegistro"):
        fake_startup("Run", name, "x.exe")
    fake_startup(r"Approved\Run", "Ligado", bytes([2] + [0] * 11), winreg.REG_BINARY)
    fake_startup(r"Approved\Run", "Desligado", bytes([3] + [0] * 11), winreg.REG_BINARY)
    fake_startup(r"Approved\Run", "Religado", bytes([6] + [0] * 11), winreg.REG_BINARY)
    assert _state() == {"Ligado": True, "Desligado": False, "Religado": True, "SemRegistro": True}


def test_startup_toggle_works_like_task_manager(fake_startup):
    fake_startup("Run", "App", "app.exe")
    assert startup.toggle_startup_item("reg::HKCU::App", False)["success"]
    assert _state() == {"App": False}
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.RUN_KEY_PATH) as k:
        assert winreg.QueryValueEx(k, "App")[0] == "app.exe"  # the entry itself stays
    assert startup.toggle_startup_item("reg::HKCU::App", True)["success"]
    assert _state() == {"App": True}


def test_startup_item_moved_by_an_older_version_can_be_turned_on(fake_startup):
    fake_startup("Moved", "Antigo", "antigo.exe")
    fake_startup(r"Approved\Run", "Antigo", bytes([3] + [0] * 11), winreg.REG_BINARY)
    assert _state() == {"Antigo": False}
    assert startup.toggle_startup_item("reg::HKCU::Antigo", True)["success"]
    assert _state() == {"Antigo": True}


def test_startup_folder_item(fake_startup, tmp_path):
    folder = tmp_path / "user" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    folder.mkdir(parents=True)
    (folder / "Atalho.lnk").write_text("x")
    assert startup.toggle_startup_item("folder::user::Atalho.lnk", False)["success"]
    assert _state() == {"Atalho": False}
    assert (folder / "Atalho.lnk").exists()
    assert startup.toggle_startup_item(r"folder::user::..\Atalho.lnk", False)["success"] is False
