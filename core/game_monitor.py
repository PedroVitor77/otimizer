from concurrent.futures import ThreadPoolExecutor
import ctypes
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional
import urllib.request
import winreg

import psutil

try:
    import clr
    clr.AddReference("System.Windows.Forms")
    clr.AddReference("System.Drawing")
except Exception:
    pass

from core.fps_capture import capture as fps_capture
from core.game_booster import KNOWN_GAMES, booster
from core.health import get_realtime_metrics, is_admin
from core.optimizer import optimize_ram

# WinForms Floating HUD instance
_hud_form = None
_hud_context = None
_hud_enabled = False
_hud_thread = None
_hud_lock = threading.Lock()
_hud_timer = None
_hud_ready_event = threading.Event()
_hud_snapshot_lock = threading.Lock()
_hud_cells: List[tuple] = [("FPS", "--", "off")]
_hud_bg_thread: Optional[threading.Thread] = None


# ================= PING =================
# Websites answer from a nearby cache (CDN), so their ping says nothing about the match. These are
# measured instead: the Valve relays that carry CS2 matches, and the Amazon data center in São Paulo,
# where many games host their Brazilian servers.
_SDR_CONFIG_URL = "https://api.steampowered.com/ISteamApps/GetSDRConfig/v1/?appid=730"
_AWS_SP_HOST = "dynamodb.sa-east-1.amazonaws.com"
_PING_TTL_S = 10.0
_RELAY_RETRY_S = 600.0

_ping_lock = threading.Lock()
_ping_cache: Dict[str, Any] = {"valve_sp": None, "aws_sp": None, "cloudflare": None, "checked": False}
_ping_last_start = 0.0
_ping_running = False
_valve_relays: List[str] = []
_valve_relays_last_try = 0.0


def _icmp_ping(ip: str, timeout_ms: int = 1000) -> Optional[int]:
    """One ICMP echo through the Windows API: no administrator and no ping.exe window."""

    class _Reply(ctypes.Structure):
        _fields_ = [
            ("Address", ctypes.c_uint32), ("Status", ctypes.c_uint32), ("RoundTripTime", ctypes.c_uint32),
            ("DataSize", ctypes.c_uint16), ("Reserved", ctypes.c_uint16), ("Data", ctypes.c_void_p),
            ("Options", ctypes.c_byte * 16),
        ]

    try:
        api = ctypes.WinDLL("iphlpapi")
        api.IcmpCreateFile.restype = ctypes.c_void_p
        api.IcmpCloseHandle.argtypes = [ctypes.c_void_p]
        api.IcmpSendEcho.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint16,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ]
        handle = api.IcmpCreateFile()
        if not handle or handle == ctypes.c_void_p(-1).value:
            return None
        try:
            data = b"PulsePC"
            buf = ctypes.create_string_buffer(ctypes.sizeof(_Reply) + len(data) + 16)
            addr = int.from_bytes(socket.inet_aton(ip), "little")
            if not api.IcmpSendEcho(handle, addr, data, len(data), None, buf, len(buf), timeout_ms):
                return None
            reply = _Reply.from_buffer(buf)
            return max(1, int(reply.RoundTripTime)) if reply.Status == 0 else None
        finally:
            api.IcmpCloseHandle(handle)
    except Exception:
        return None


def _tcp_ping(host: str, port: int) -> Optional[int]:
    """Best of two TCP connections. The name is resolved before, so DNS time is not counted."""
    try:
        ip = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    except OSError:
        return None
    best: Optional[float] = None
    for _ in range(2):
        t0 = time.perf_counter()
        try:
            with socket.create_connection((ip, port), timeout=1.2):
                took = (time.perf_counter() - t0) * 1000
        except OSError:
            continue
        best = took if best is None else min(best, took)
    return max(1, int(round(best))) if best is not None else None


def _valve_sp_relays() -> List[str]:
    """Addresses of Valve's São Paulo relays, from the public list the games themselves use."""
    global _valve_relays, _valve_relays_last_try
    now = time.monotonic()
    if _valve_relays or (_valve_relays_last_try and now - _valve_relays_last_try < _RELAY_RETRY_S):
        return _valve_relays
    _valve_relays_last_try = now
    try:
        with urllib.request.urlopen(_SDR_CONFIG_URL, timeout=5) as resp:
            pops = json.load(resp).get("pops", {})
        _valve_relays = [r["ipv4"] for r in pops.get("gru", {}).get("relays", []) if r.get("ipv4")]
    except Exception:
        pass
    return _valve_relays


def _ping_valve_sp() -> Optional[int]:
    for ip in _valve_sp_relays()[:3]:
        ms = _icmp_ping(ip)
        if ms is not None:
            return ms
    return None


def _refresh_pings() -> None:
    global _ping_running
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = {
                "valve_sp": pool.submit(_ping_valve_sp),
                "aws_sp": pool.submit(_tcp_ping, _AWS_SP_HOST, 443),
                "cloudflare": pool.submit(_tcp_ping, "1.1.1.1", 443),
            }
            result = {name: job.result() for name, job in jobs.items()}
        with _ping_lock:
            _ping_cache.update(result, checked=True)
    finally:
        _ping_running = False


def measure_game_ping() -> Dict[str, Any]:
    """Last measured latencies, refreshed in the background every 10 s so telemetry never waits.
    None means no answer, and "checked" is False until the first measurement ends."""
    global _ping_last_start, _ping_running
    with _ping_lock:
        now = time.monotonic()
        if not _ping_running and (not _ping_last_start or now - _ping_last_start >= _PING_TTL_S):
            _ping_running = True
            _ping_last_start = now
            threading.Thread(target=_refresh_pings, daemon=True, name="PingWorker").start()
        data = dict(_ping_cache)
    # The number on display is the one to São Paulo, never the lowest of the three
    data["main"] = data["valve_sp"] if data["valve_sp"] is not None else data["aws_sp"]
    return data


def _game_fps_fields(pid: int) -> Dict[str, Any]:
    """Real FPS, frame time and 1% low of the game process, read with PresentMon (see fps_capture)."""
    fps_capture.ensure(pid)
    return fps_capture.snapshot()


_usage_lock = threading.Lock()
_usage: Dict[str, Any] = {"proc": None, "last_read": 0.0, "cpu": None}


def _process_usage(pid: int) -> Dict[str, Any]:
    """Real CPU % (of the whole machine) and RAM of a process, or None when it cannot be read.

    psutil measures CPU between two calls on the same object, so the object is kept: a new one
    every time always answers 0%."""
    with _usage_lock:
        try:
            proc = _usage["proc"]
            now = time.monotonic()
            if proc is None or proc.pid != pid or not proc.is_running():
                proc = psutil.Process(pid)
                proc.cpu_percent()  # starts the count; the first value comes on the next call
                _usage.update(proc=proc, last_read=now, cpu=None)
            elif now - _usage["last_read"] >= 0.5:  # the HUD and the tab read at the same time
                _usage["cpu"] = round(proc.cpu_percent() / (psutil.cpu_count(logical=True) or 1), 1)
                _usage["last_read"] = now
            return {
                "game_cpu_percent": _usage["cpu"],
                "game_ram_mb": int(proc.memory_info().rss / (1024 * 1024)),
            }
        except Exception:
            _usage.update(proc=None, cpu=None)
            return {"game_cpu_percent": None, "game_ram_mb": None}


def get_gamer_telemetry() -> Dict[str, Any]:
    """Full real-time telemetry engine for the Gaming Hub."""
    # 1. Hardware stats
    rt = get_realtime_metrics()
    cpu_info = rt.get("cpu", {})
    mem_info = rt.get("ram", {})
    gpu_info = rt.get("gpu", {})

    # None means "this PC does not report it", which is different from zero
    gpu_load = int(gpu_info["load"]) if gpu_info.get("load") is not None else None
    gpu_temp = gpu_info.get("temp")
    vram_used = int(round(float(gpu_info.get("mem_used_mb") or gpu_info.get("vram_used_mb") or 0)))
    vram_total = int(round(float(gpu_info.get("mem_total_mb") or gpu_info.get("vram_total_mb") or 0)))
    vram_pct = int(round((vram_used / vram_total * 100))) if vram_total > 0 else 0

    cpu_load = float(cpu_info.get("percent") or 0)
    cpu_freq = cpu_info.get("freq_mhz")

    ram_used_gb = float(mem_info.get("used_gb", 0) or 0)
    ram_total_gb = float(mem_info.get("total_gb", 0) or 0)
    ram_pct = int(mem_info.get("percent", 0) or 0)

    # 2. Network ping
    ping_data = measure_game_ping()

    # 3. Game detection
    active_game = booster.active_game
    game_data = None

    if active_game and active_game.get("pid"):
        pid = active_game.get("pid")
        game_title = active_game.get("name", "Jogo")
        if psutil.pid_exists(pid):
            game_data = {
                "active": True,
                "pid": pid,
                "name": game_title,
                "exe_name": active_game.get("exe_name"),
                "started_at": active_game.get("started_at"),
                "elevated_priority": active_game.get("elevated_priority", False),
                **_process_usage(pid),
                **_game_fps_fields(pid),
            }

    if not game_data:
        # Check if there is any candidate running right now
        detected = booster.detect_running_game()
        if detected:
            game_data = {
                "active": True,
                "pid": detected["pid"],
                "name": detected["name"],
                "exe_name": detected["exe_name"],
                "started_at": "Agora",
                "elevated_priority": False,
                **_process_usage(detected["pid"]),
                **_game_fps_fields(detected["pid"]),
            }
        else:
            fps_capture.stop()
            game_data = {
                "active": False,
                "name": None,
                "fps_current": None,
                "fps_status": "idle",
            }

    return {
        "game": game_data,
        "booster_enabled": booster.enabled,
        "hardware": {
            "gpu_name": gpu_info.get("name") or "Placa de Vídeo",
            "gpu_load": gpu_load,
            "gpu_temp": gpu_temp,
            "vram_used_mb": vram_used,
            "vram_total_mb": vram_total,
            "vram_percent": vram_pct,
            "cpu_load": int(cpu_load),
            "cpu_freq_mhz": cpu_freq,
            "board_temp": cpu_info.get("board_temp"),
            "ram_used_gb": ram_used_gb,
            "ram_total_gb": ram_total_gb,
            "ram_percent": ram_pct,
        },
        "ping": ping_data,
        "hud_active": _hud_enabled,
    }


def optimize_game_session(pid: Optional[int] = None, title: Optional[str] = None) -> Dict[str, Any]:
    """Turbo for the active or chosen game: priority, power plan and background programs, plus
    the idle memory of the other programs. Everything is undone when the game closes."""
    if not pid:
        detected = booster.active_game or booster.detect_running_game()
        if not detected:
            return {"success": False, "message": "Nenhum jogo em execução. Abra o jogo e tente de novo."}
        pid, title = detected["pid"], detected["name"]

    active = booster.active_game
    if not active or active.get("pid") != pid:
        res = booster.boost_process(pid, title)
        if not res.get("success"):
            return {**res, "message": f"Não foi possível acelerar o jogo: {res.get('error')}"}
        active = res["game"]

    # The standby list is not emptied here: the game would read its files from disk again.
    freed_mb = optimize_ram(record_in_history=True, exclude_pids=[pid])["freed_mb"]

    done = []
    if active.get("elevated_priority"):
        done.append("prioridade alta")
    if active.get("switched_power"):
        done.append("plano de alto desempenho")
    if active.get("throttled_apps"):
        done.append(f"{len(active['throttled_apps'])} apps em 2º plano desacelerados")
    done.append(f"{freed_mb:.1f} MB de memória ociosa liberados")
    message = f"Turbo em {active['name']}: {', '.join(done)}."
    if not active.get("elevated_priority"):
        message += " O Windows não deixou mudar a prioridade deste jogo."

    return {
        "success": True,
        "message": message,
        "game": active,
        "freed_mb": freed_mb,
        "elevated": bool(active.get("elevated_priority")),
    }


# ================= FLOATING HUD (OVERLAY) =================

def _hud_ui_worker():
    """Dedicated STA WinForms thread with persistent message pump for the floating gaming HUD."""
    global _hud_form, _hud_context, _hud_enabled, _hud_timer

    try:
        import clr
        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        from System.Windows.Forms import (
            Application,
            ApplicationContext,
            Form,
            FormBorderStyle,
            FormStartPosition,
            MouseButtons,
            Screen,
            Timer,
        )
        from System import Single
        from System.Drawing import Color, Font, FontStyle, GraphicsUnit, Pen, Point, Size, SolidBrush, StringFormat
        from System.Drawing.Text import TextRenderingHint
        from System.Reflection import BindingFlags

        _hud_context = ApplicationContext()

        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = ctypes.c_bool

        user32.SendMessageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        user32.SendMessageW.restype = ctypes.c_void_p

        f = Form()
        f.TopMost = True
        f.FormBorderStyle = getattr(FormBorderStyle, "None")
        f.StartPosition = FormStartPosition.Manual
        f.ShowInTaskbar = False
        f.BackColor = Color.FromArgb(11, 14, 17)
        f.Opacity = 0.94
        # Drawn off screen first, so the numbers do not flicker
        f.GetType().GetProperty("DoubleBuffered", BindingFlags.NonPublic | BindingFlags.Instance).SetValue(f, True, None)

        scale = f.DeviceDpi / 96.0
        px = lambda n: int(round(n * scale))
        hud_h, pad, gap, close_w = px(38), px(16), px(18), px(34)
        make_font = lambda size, bold: Font(
            "Segoe UI", Single(size * scale), FontStyle.Bold if bold else FontStyle.Regular, GraphicsUnit.Pixel
        )
        big, value_font, label_font = make_font(23, True), make_font(15, True), make_font(13, False)
        tight = StringFormat.GenericTypographic
        colors = {
            "main": Color.FromArgb(155, 226, 45),
            "warn": Color.FromArgb(245, 184, 61),
            "off": Color.FromArgb(139, 146, 135),
            "": Color.FromArgb(242, 245, 239),
        }
        label_brush = SolidBrush(Color.FromArgb(179, 186, 174))
        brushes = {k: SolidBrush(c) for k, c in colors.items()}
        back_brush = SolidBrush(f.BackColor)
        line_pen = Pen(Color.FromArgb(57, 66, 74), Single(max(1, px(1))))
        close_pen = Pen(colors[""], Single(1.6 * scale))
        state = {"cells": list(_hud_cells), "hover": False}

        def draw_text(g, text, font, brush, x):
            """Draw on the common baseline and return where the text ends."""
            family = font.FontFamily
            ascent = font.Size * family.GetCellAscent(font.Style) / family.GetEmHeight(font.Style)
            g.DrawString(text, font, brush, Single(x), Single(px(27) - ascent), tight)
            return x + g.MeasureString(text, font, 10000, tight).Width

        def draw(g):
            g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit
            x = pad
            for i, (label, value, tone) in enumerate(state["cells"]):
                if i == 0:  # FPS: the number leads, then a divider
                    x = draw_text(g, value, big, brushes[tone], x) + px(5)
                    x = draw_text(g, label, label_font, label_brush, x) + gap
                    if len(state["cells"]) > 1:
                        g.DrawLine(line_pen, int(x), px(11), int(x), hud_h - px(11))
                        x += gap
                else:
                    x = draw_text(g, label, label_font, label_brush, x) + px(6)
                    x = draw_text(g, value, value_font, brushes[tone], x) + gap
            return int(x - gap + pad)

        def fit_width():
            g = f.CreateGraphics()
            try:
                width = max(draw(g), close_w * 3)
            finally:
                g.Dispose()
            if width == f.Width:
                return
            # Grow away from the side of the screen the bar was dragged to
            area = Screen.FromControl(f).Bounds
            middle = (f.Left + f.Width / 2.0 - area.Left) / area.Width
            shift = 0 if middle < 0.34 else (f.Width - width if middle > 0.66 else (f.Width - width) // 2)
            f.SetBounds(f.Left + shift, f.Top, width, hud_h)

        def on_paint(sender, e):
            draw(e.Graphics)
            if state["hover"]:  # the close button only shows under the mouse
                left = f.Width - close_w
                e.Graphics.FillRectangle(back_brush, left, 0, close_w, hud_h)
                cx, cy, r = left + close_w // 2, hud_h // 2, px(5)
                e.Graphics.DrawLine(close_pen, cx - r, cy - r, cx + r, cy + r)
                e.Graphics.DrawLine(close_pen, cx - r, cy + r, cx + r, cy - r)

        def set_hover(on):
            state["hover"] = on
            f.Invalidate()

        # Drag anywhere, close on the button
        def on_mouse_down(sender, e):
            if e.Button != MouseButtons.Left:
                return
            if e.X >= f.Width - close_w:
                toggle_floating_hud(False)
                return
            user32.ReleaseCapture()
            user32.SendMessageW(f.Handle.ToInt64(), 0xA1, 2, 0)

        f.Paint += on_paint
        f.MouseDown += on_mouse_down
        f.MouseEnter += lambda s, e: set_hover(True)
        f.MouseLeave += lambda s, e: set_hover(False)

        area = Screen.PrimaryScreen.Bounds
        f.MinimumSize = Size(1, 1)
        f.Size = Size(px(200), hud_h)
        f.Location = Point(area.Left + (area.Width - f.Width) // 2, area.Top + px(16))

        _hud_form = f
        f.Show()

        # Set Win32 styles: WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        handle = f.Handle.ToInt64()
        cur_ex = user32.GetWindowLongW(handle, -20)
        user32.SetWindowLongW(handle, -20, cur_ex | 0x00000008 | 0x00000080 | 0x08000000)
        user32.SetWindowPos(handle, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)

        # Rounded corners on Windows 11; Windows 10 ignores it
        corner = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(handle), 33, ctypes.byref(corner), 4)
        fit_width()

        # Internal lightweight timer reads cached snapshot prepared by background thread
        timer = Timer()
        timer.Interval = 500
        def on_timer_tick(s, e):
            try:
                if not _hud_enabled or not _hud_form or _hud_form.IsDisposed:
                    return
                with _hud_snapshot_lock:
                    cells = list(_hud_cells)
                if cells != state["cells"]:
                    state["cells"] = cells
                    fit_width()
                    f.Invalidate()

                # Re-assert topmost on each tick
                h = _hud_form.Handle.ToInt64()
                user32.SetWindowPos(h, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)
            except Exception:
                pass

        timer.Tick += on_timer_tick
        _hud_timer = timer
        timer.Start()

        _hud_enabled = True
        _start_hud_bg_worker()
        print("[GamerHUD] Overlay flutuante ativo e visível na tela!", flush=True)
        _hud_ready_event.set()

        Application.Run(_hud_context)

    except Exception as e:
        print(f"[GamerHUD] Falha ao criar HUD: {e}", flush=True)
        _hud_ready_event.set()


def _build_hud_cells(telem: Dict[str, Any]) -> List[tuple]:
    """What the bar shows, as (label, value, tone). The first one is always the FPS."""
    gm = telem.get("game") or {}
    hw = telem.get("hardware") or {}
    ping_ms = (telem.get("ping") or {}).get("main")

    fps = gm.get("fps_current")
    if fps:
        cells = [("FPS", str(fps), "main")]
    elif gm.get("fps_status") == "needs_admin":
        cells = [("FPS só como administrador", "--", "off")]
    else:
        cells = [("FPS", "--", "off")]
    if fps and gm.get("fps_1pct_low"):
        cells.append(("1% low", str(gm["fps_1pct_low"]), ""))

    load, temp = hw.get("gpu_load"), hw.get("gpu_temp")
    gpu = " ".join(([f"{load}%"] if load is not None else []) + ([f"{temp} °C"] if temp is not None else []))
    cells.append(("GPU", gpu or "--", "warn" if (temp or 0) >= 85 else "" if gpu else "off"))
    cells.append(("CPU", f"{hw.get('cpu_load') or 0:.0f}%", "warn" if (hw.get("cpu_load") or 0) >= 90 else ""))
    ram = f"{hw.get('ram_used_gb') or 0:.1f} GB".replace(".", ",")
    cells.append(("RAM", ram, "warn" if (hw.get("ram_percent") or 0) >= 90 else ""))
    if ping_ms:
        cells.append(("Ping", f"{ping_ms} ms", "warn" if ping_ms >= 100 else ""))
    return cells


def _hud_bg_loop() -> None:
    """Collect HUD telemetry off the WinForms STA thread so the overlay stays responsive."""
    global _hud_cells
    while _hud_enabled:
        try:
            telem = get_gamer_telemetry()
            cells = _build_hud_cells(telem)
            with _hud_snapshot_lock:
                _hud_cells = cells
        except Exception:
            pass
        for _ in range(10):
            if not _hud_enabled:
                return
            time.sleep(0.1)


def _start_hud_bg_worker() -> None:
    global _hud_bg_thread
    if _hud_bg_thread and _hud_bg_thread.is_alive():
        return
    _hud_bg_thread = threading.Thread(target=_hud_bg_loop, daemon=True, name="HudTelemetryWorker")
    _hud_bg_thread.start()


def toggle_floating_hud(enable: Optional[bool] = None) -> bool:
    """Toggle or set the floating HUD overlay."""
    global _hud_enabled, _hud_form, _hud_thread, _hud_ready_event, _hud_timer
    with _hud_lock:
        target_state = not _hud_enabled if enable is None else bool(enable)
        if target_state:
            if not _hud_form or _hud_form.IsDisposed:
                _hud_ready_event.clear()
                try:
                    from System.Threading import ApartmentState, Thread, ThreadStart
                    t = Thread(ThreadStart(_hud_ui_worker))
                    t.SetApartmentState(ApartmentState.STA)
                    t.IsBackground = True
                    t.Start()
                    _hud_ready_event.wait(2.5)
                except Exception as e:
                    print(f"[GamerHUD] Falha ao iniciar thread STA: {e}", flush=True)
            else:
                from System.Windows.Forms import MethodInvoker
                def _sh():
                    if _hud_form and not _hud_form.IsDisposed:
                        _hud_form.Show()
                        _hud_form.BringToFront()
                        h = _hud_form.Handle.ToInt64()
                        user32 = ctypes.windll.user32
                        cur_ex = user32.GetWindowLongW(h, -20)
                        user32.SetWindowLongW(h, -20, cur_ex | 0x00000008 | 0x00000080 | 0x08000000)
                        user32.SetWindowPos(h, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)
                        if _hud_timer:
                            _hud_timer.Start()
                if _hud_form.InvokeRequired:
                    _hud_form.Invoke(MethodInvoker(_sh))
                else:
                    _sh()
                _hud_enabled = True
                _start_hud_bg_worker()
        else:
            if _hud_form and not _hud_form.IsDisposed:
                from System.Windows.Forms import MethodInvoker
                def _hd():
                    if _hud_form and not _hud_form.IsDisposed:
                        if _hud_timer:
                            _hud_timer.Stop()
                        _hud_form.Hide()
                if _hud_form.InvokeRequired:
                    _hud_form.Invoke(MethodInvoker(_hd))
                else:
                    _hd()
            _hud_enabled = False

        return _hud_enabled

# ================= GAMING ANTI-LAG TWEAKS =================

def get_mouse_acceleration_status() -> bool:
    """Returns True if Windows mouse acceleration is enabled."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Mouse", 0, winreg.KEY_READ) as k:
            speed = str(winreg.QueryValueEx(k, "MouseSpeed")[0])
            return speed != "0"
    except Exception:
        return False


def set_mouse_raw_input_1to1(enable: bool) -> bool:
    """Disables Windows mouse acceleration for 1:1 true precision in FPS games."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Mouse", 0, winreg.KEY_SET_VALUE) as k:
            if enable:
                winreg.SetValueEx(k, "MouseSpeed", 0, winreg.REG_SZ, "0")
                winreg.SetValueEx(k, "MouseThreshold1", 0, winreg.REG_SZ, "0")
                winreg.SetValueEx(k, "MouseThreshold2", 0, winreg.REG_SZ, "0")
            else:
                winreg.SetValueEx(k, "MouseSpeed", 0, winreg.REG_SZ, "1")
                winreg.SetValueEx(k, "MouseThreshold1", 0, winreg.REG_SZ, "6")
                winreg.SetValueEx(k, "MouseThreshold2", 0, winreg.REG_SZ, "10")

        # The registry is only read at sign-in: this applies the same values right now
        SPI_SETMOUSE = 0x0004
        values = (ctypes.c_int * 3)(*((0, 0, 0) if enable else (6, 10, 1)))
        return bool(ctypes.windll.user32.SystemParametersInfoW(SPI_SETMOUSE, 0, values, 0x01 | 0x02))
    except Exception:
        return False
