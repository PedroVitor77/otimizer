"""API, UI bundle, game booster, benchmark, and version-sync integration tests."""

from pathlib import Path
import re
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as pulse_app
from core import benchmark, game_booster, updater, version

ROOT = Path(__file__).resolve().parent.parent


def test_version_single_source_of_truth():
    assert pulse_app.app.version == version.APP_VERSION
    assert updater.CURRENT_VERSION == version.APP_VERSION

    iss_text = (ROOT / "installer.iss").read_text(encoding="utf-8")
    m = re.search(r'#define\s+MyAppVersion\s+"([^"]+)"', iss_text)
    assert m is not None
    assert m.group(1) == version.APP_VERSION


def test_local_ui_middleware_blocks_untrusted_host_and_origin():
    client = TestClient(pulse_app.app, base_url="http://127.0.0.1:8765")
    auth_hdr = {"X-PulsePC-Token": pulse_app.API_SESSION_TOKEN}

    # Unauthenticated local requests must be rejected (prevents local LPE)
    assert client.get("/").status_code == 403
    assert client.get("/api/history").status_code == 403

    ok = client.get("/api/history", headers=auth_hdr)
    assert ok.status_code == 200
    assert ok.headers.get("x-content-type-options") == "nosniff"
    assert ok.headers.get("x-frame-options") == "DENY"
    assert "default-src 'self'" in (ok.headers.get("content-security-policy") or "")

    bad_host = client.get("/api/history", headers={**auth_hdr, "Host": "evil.example:8765"})
    assert bad_host.status_code == 403

    bad_origin = client.post(
        "/api/settings/tray",
        json={"minimize_to_tray": True},
        headers={**auth_hdr, "Origin": "https://attacker.invalid"},
    )
    assert bad_origin.status_code == 403

    cross_site = client.post(
        "/api/settings/tray",
        json={"minimize_to_tray": True},
        headers={**auth_hdr, "Sec-Fetch-Site": "cross-site"},
    )
    assert cross_site.status_code == 403


def test_index_and_modular_js_served():
    client = TestClient(pulse_app.app, base_url="http://127.0.0.1:8765")
    resp = client.get(f"/?token={pulse_app.API_SESSION_TOKEN}")
    assert resp.status_code == 200
    assert 'name="pulsepc-token"' in resp.text
    assert "/static/app.js" not in resp.text

    # Cookie issued on authenticated bootstrap allows subsequent API calls cleanly
    assert client.get("/api/history").status_code == 200

    expected_modules = [
        "/static/js/core.js",
        "/static/js/dashboard.js",
        "/static/js/cleaner.js",
        "/static/js/games.js",
        "/static/js/aim_trainer.js",
        "/static/js/peripherals.js",
        "/static/js/optimizer.js",
        "/static/js/manager.js",
        "/static/js/software_updater.js",
        "/static/js/system.js",
        "/static/js/main.js",
    ]
    css_resp = client.get("/static/styles.css")
    assert css_resp.status_code == 200
    assert "--cyan: #38BDF8" in css_resp.text

    for expected_id in (
        "nav",
        "search-input",
        "home-lead",
        "health-alerts-list",
        "fpsFrametimeCanvas",
        "stripCanvas",
        "sub-periph-mouse",
        "mouse-test-pad",
        "mousePollingCanvas",
        "kb-visual-grid",
        "typing-stage",
        "typing-words",
        "gamepadStickLeft",
        "gp-controller-svg",
        "gp-device-select",
        "sub-aim-trainer",
        "aimTrainerCanvas",
        "aim-arena-shell",
        "aim-edpi-card",
        "edpi-source-game",
        "monitorGhostingCanvas",
        "pixel-test-overlay",
    ):
        assert expected_id in resp.text, f"Missing UI element ID {expected_id}"

    for mod in expected_modules:
        assert mod in resp.text
        js_resp = client.get(mod)
        assert js_resp.status_code == 200, f"Failed to load {mod}"


def test_game_booster_no_hardcoded_personal_paths_and_supports_custom_config(tmp_path):
    src = (ROOT / "core" / "game_booster.py").read_text(encoding="utf-8")
    for personal_token in ("TheWitcher3", "Zero to Apex", "ghost in the sql data.exe", "UFC3Native"):
        assert personal_token not in src

    custom_dir = tmp_path / "CustomGameFolder"
    game_dir = custom_dir / "My Indie Game"
    game_dir.mkdir(parents=True)
    (game_dir / "indie_hero.exe").write_bytes(b"")

    cfg_file = tmp_path / "custom_games.json"
    cfg_file.write_text(
        f'{{"folders": ["{str(custom_dir).replace(chr(92), chr(92)*2)}"], "games": {{"indie_hero.exe": "Indie Hero Custom"}}}}',
        encoding="utf-8",
    )

    with patch.object(game_booster, "CUSTOM_GAMES_FILE", cfg_file):
        discovered = game_booster.discover_installed_games()
        assert discovered.get("indie_hero.exe") == "Indie Hero Custom"


def test_benchmark_cpu_worker_runs_cleanly():
    ops = benchmark._cpu_worker(0.05)
    assert ops > 0


def _authed_client():
    return TestClient(pulse_app.app, base_url="http://127.0.0.1:8765", headers={"X-PulsePC-Token": pulse_app.API_SESSION_TOKEN})


def _ui_sources():
    html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    js = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / "ui" / "js").glob("*.js")}
    return html, js


def test_every_screen_and_element_used_by_the_scripts_exists():
    html, js = _ui_sources()
    all_js = "\n".join(js.values())
    ids = set(re.findall(r'\bid="([^"$]+)"', html))
    assert len(ids) == len(re.findall(r'\bid="([^"$]+)"', html)), "duplicated id in index.html"

    # Screens of the menu, and the other way around: no screen left without a way in
    screens = set(re.findall(r'\bel: "([^"]+)"', js["core.js"])) | set(re.findall(r'testPage\("[^"]+", "[^"]+", "([^"]+)"\)', js["core.js"]))
    in_html = set(re.findall(r'<(?:section|div) id="([^"]+)" class="page"', html))
    assert screens == in_html

    created = set(re.findall(r'\bid="([^"$]+)"', all_js)) | set(re.findall(r'\.id = "([^"]+)"', all_js))
    for name, text in js.items():
        used = set(re.findall(r'getElementById\("([^"]+)"\)', text)) | set(re.findall(r'\bset(?:Text|Bar)\("([^"]+)"', text))
        assert not used - ids - created, f"{name} uses missing ids: {used - ids - created}"

    # Destinations of the search, the buttons and the alerts
    pages = set(re.findall(r'\{ id: "([^"]+)"(?:, name: "[^"]+")?, el:', js["core.js"])) | set(re.findall(r'testPage\("([^"]+)"', js["core.js"]))
    targets = set(re.findall(r'goTo\([\'"]([^\'"]+)[\'"]\)', html + all_js)) | set(re.findall(r'^  \["([^"]+)", "', js["core.js"], re.M))
    assert targets <= pages, targets - pages


def test_health_alerts_say_which_screen_solves_them(monkeypatch):
    from core import health

    monkeypatch.setattr(health, "get_disks_info", lambda: [
        {"mountpoint": "F:\\", "percent": 95.0, "free_gb": 8.4, "total_gb": 200, "used_gb": 191.6}
    ])
    metrics = _authed_client().get("/api/metrics").json()
    _, js = _ui_sources()
    known = set(re.findall(r"^  (\w+): \[\"", js["dashboard.js"], re.M)) | {"uptime", "ok"}
    assert metrics["alerts"]
    for alert in metrics["alerts"]:
        assert alert["id"] in known
        if alert["id"] == "disk":
            assert alert["target"] == "F:\\"
            assert "8,4 GB" in alert["title"]
    assert "disk" in {a["id"] for a in metrics["alerts"]}


def test_power_plan_only_accepts_plans_windows_lists(monkeypatch):
    from core import game_booster, optimizer

    balanced, high = "381b4222-f694-41f0-9685-ff5bb260df2e", "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
    state = {"active": balanced, "calls": []}

    def fake_plans():
        return {"active_guid": state["active"], "plans": [
            {"guid": g, "name": n, "active": g == state["active"]} for g, n in ((balanced, "Equilibrado"), (high, "Alto desempenho"))
        ]}

    def fake_set(guid):
        state["calls"].append(guid)
        state["active"] = guid
        return True

    monkeypatch.setattr(optimizer, "get_power_plans", fake_plans)
    monkeypatch.setattr(game_booster, "_set_active_power_plan", fake_set)

    client = _authed_client()
    refused = client.post("/api/optimizer/power-plans", json={"guid": "/delete x"}).json()
    assert refused["success"] is False and state["calls"] == []

    changed = client.post("/api/optimizer/power-plans", json={"guid": high.upper()}).json()
    assert changed["success"] is True and changed["active_guid"] == high and state["calls"] == [high]
