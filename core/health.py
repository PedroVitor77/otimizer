import ctypes
import ctypes.wintypes as wintypes
import json
import os
import platform
import shutil
import subprocess
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import psutil

# State for calculating real-time I/O rates
_last_io_time: float = 0.0
_last_net_io = None
_last_disk_io = None

# Cache for hardware specs & SMART status (expensive WMI calls)
_hw_cache: Optional[Dict[str, Any]] = None
_hw_cache_lock = threading.Lock()
_gpu_live_cache: Dict[str, Any] = {"load": None, "temp": None, "mem_used_mb": None, "mem_total_mb": None, "name": None, "vendor": None, "last_check": 0.0}
_gpu_static_info: Optional[Dict[str, Any]] = None
_thermal_cache: Dict[str, Any] = {"temp": None, "last_check": 0.0, "unsupported": False}


class _PdhGpuSampler:
    """Zero-subprocess GPU & thermal counter sampler using Windows pdh.dll."""

    def __init__(self):
        self._lock = threading.Lock()
        self._initialized = False
        self._failed = False
        self._query = None
        self._c_3d = None
        self._c_mem = None
        self._c_therm = None

    def _init_locked(self) -> bool:
        if self._initialized:
            return True
        if self._failed or os.name != "nt":
            return False
        try:
            pdh = ctypes.windll.pdh
            q = wintypes.HANDLE()
            if pdh.PdhOpenQueryW(None, 0, ctypes.byref(q)) != 0:
                self._failed = True
                return False

            c3d = wintypes.HANDLE()
            cmem = wintypes.HANDLE()
            cth = wintypes.HANDLE()
            ok_3d = pdh.PdhAddEnglishCounterW(q, r"\GPU Engine(*engtype_3D)\Utilization Percentage", 0, ctypes.byref(c3d)) == 0
            ok_mem = pdh.PdhAddEnglishCounterW(q, r"\GPU Adapter Memory(*)\Dedicated Usage", 0, ctypes.byref(cmem)) == 0
            ok_th = pdh.PdhAddEnglishCounterW(q, r"\Thermal Zone Information(*)\Temperature", 0, ctypes.byref(cth)) == 0

            if not (ok_3d or ok_mem or ok_th):
                pdh.PdhCloseQuery(q)
                self._failed = True
                return False

            pdh.PdhCollectQueryData(q)
            time.sleep(0.08)
            pdh.PdhCollectQueryData(q)

            self._query = q
            self._c_3d = c3d if ok_3d else None
            self._c_mem = cmem if ok_mem else None
            self._c_therm = cth if ok_th else None
            self._initialized = True
            return True
        except Exception:
            self._failed = True
            return False

    @staticmethod
    def _read_double_array(counter_handle) -> List[float]:
        if not counter_handle:
            return []
        pdh = ctypes.windll.pdh
        PDH_FMT_DOUBLE = 0x00000200

        class _PDH_FMT_COUNTERVALUE(ctypes.Structure):
            _fields_ = [("CStatus", wintypes.DWORD), ("_pad", wintypes.DWORD), ("doubleValue", ctypes.c_double)]

        class _PDH_FMT_COUNTERVALUE_ITEM_W(ctypes.Structure):
            _fields_ = [("szName", wintypes.LPWSTR), ("FmtValue", _PDH_FMT_COUNTERVALUE)]

        buf_sz = wintypes.DWORD(0)
        count = wintypes.DWORD(0)
        pdh.PdhGetFormattedCounterArrayW(counter_handle, PDH_FMT_DOUBLE, ctypes.byref(buf_sz), ctypes.byref(count), None)
        if buf_sz.value == 0:
            return []
        buf = ctypes.create_string_buffer(buf_sz.value)
        if pdh.PdhGetFormattedCounterArrayW(counter_handle, PDH_FMT_DOUBLE, ctypes.byref(buf_sz), ctypes.byref(count), buf) != 0:
            return []
        arr = ctypes.cast(buf, ctypes.POINTER(_PDH_FMT_COUNTERVALUE_ITEM_W))
        return [float(arr[i].FmtValue.doubleValue) for i in range(count.value) if arr[i].FmtValue.CStatus == 0]

    def sample(self) -> Optional[Tuple[Optional[float], Optional[int], Optional[float]]]:
        """Return (gpu_3d_load_pct, gpu_dedicated_bytes, thermal_celsius) via PDH."""
        with self._lock:
            if not self._init_locked():
                return None
            try:
                if ctypes.windll.pdh.PdhCollectQueryData(self._query) != 0:
                    return None
                loads = self._read_double_array(self._c_3d)
                mems = self._read_double_array(self._c_mem)
                therms = self._read_double_array(self._c_therm)

                load_pct = min(100.0, max(0.0, sum(loads))) if loads else None
                ded_bytes = int(max(mems)) if mems else None
                temp_c: Optional[float] = None
                if therms:
                    # Windows Thermal Zone Temperature counter reports Kelvin
                    k_val = therms[0]
                    c_val = round(k_val - 273.15, 1) if k_val > 200 else round(k_val, 1)
                    if 0 < c_val < 130:
                        temp_c = c_val
                return (load_pct, ded_bytes, temp_c)
            except Exception:
                return None


_pdh_sampler = _PdhGpuSampler()


class _CpuClock:
    """Current CPU clock. psutil.cpu_freq() only gives the base clock on Windows, so it never
    changes; the real one is the base clock times the "% Processor Performance" counter."""

    def __init__(self):
        self._lock = threading.Lock()
        self._query = None
        self._counter = None
        self._failed = False
        self._last_read = 0.0
        self._mhz: Optional[int] = None

    def read(self, base_mhz: float) -> Optional[int]:
        with self._lock:
            now = time.monotonic()
            if self._failed or not base_mhz or now - self._last_read < 0.5:
                return self._mhz
            self._last_read = now
            try:
                import win32pdh

                if self._query is None:
                    self._query = win32pdh.OpenQuery()
                    self._counter = win32pdh.AddEnglishCounter(
                        self._query, r"\Processor Information(_Total)\% Processor Performance"
                    )
                    win32pdh.CollectQueryData(self._query)  # the counter needs two samples
                    time.sleep(0.05)
                win32pdh.CollectQueryData(self._query)
            except Exception:
                self._failed = True
                return None
            try:
                # NOCAP100: above the base clock (turbo) the counter goes past 100
                pct = win32pdh.GetFormattedCounterValue(
                    self._counter, win32pdh.PDH_FMT_DOUBLE | win32pdh.PDH_FMT_NOCAP100
                )[1]
                self._mhz = int(round(base_mhz * pct / 100.0)) if pct > 0 else None
            except Exception:
                self._mhz = None
            return self._mhz


_cpu_clock = _CpuClock()


def _get_registry_gpu_vram_map() -> Dict[str, int]:
    """Read true 64-bit GPU VRAM sizes (bytes) from the Windows Display Class registry.

    Win32_VideoController.AdapterRAM is a 32-bit uint32 capped at ~4 GB, whereas
    HardwareInformation.qwMemorySize holds the accurate 64-bit dedicated VRAM size.
    """
    result: Dict[str, int] = {}
    try:
        import winreg
        base_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as k:
            num_subkeys = winreg.QueryInfoKey(k)[0]
            for i in range(num_subkeys):
                subkey_name = winreg.EnumKey(k, i)
                if not subkey_name.isdigit():
                    continue
                try:
                    with winreg.OpenKey(k, subkey_name) as sk:
                        desc, _ = winreg.QueryValueEx(sk, "DriverDesc")
                        vram_bytes = 0
                        try:
                            qw, _ = winreg.QueryValueEx(sk, "HardwareInformation.qwMemorySize")
                            vram_bytes = int(qw)
                        except Exception:
                            try:
                                mem, _ = winreg.QueryValueEx(sk, "HardwareInformation.MemorySize")
                                vram_bytes = int.from_bytes(mem, "little") if isinstance(mem, bytes) else int(mem)
                            except Exception:
                                pass
                        if desc and vram_bytes > 0:
                            key = str(desc).strip().lower()
                            result[key] = max(result.get(key, 0), vram_bytes)
                except Exception:
                    continue
    except Exception:
        pass
    return result


def _get_gpu_static_info() -> Dict[str, Any]:
    global _gpu_static_info
    if _gpu_static_info is not None:
        return _gpu_static_info
    info = {"name": "Placa de Vídeo", "vram_mb": None, "vendor": "Windows DirectX"}
    try:
        import winreg
        base_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as k:
            num_subkeys = winreg.QueryInfoKey(k)[0]
            for i in range(num_subkeys):
                subkey_name = winreg.EnumKey(k, i)
                if not subkey_name.isdigit():
                    continue
                try:
                    with winreg.OpenKey(k, subkey_name) as sk:
                        desc, _ = winreg.QueryValueEx(sk, "DriverDesc")
                        vram_bytes = 0
                        try:
                            qw, _ = winreg.QueryValueEx(sk, "HardwareInformation.qwMemorySize")
                            vram_bytes = int(qw)
                        except Exception:
                            try:
                                mem, _ = winreg.QueryValueEx(sk, "HardwareInformation.MemorySize")
                                vram_bytes = int.from_bytes(mem, "little") if isinstance(mem, bytes) else int(mem)
                            except Exception:
                                pass
                        if desc and not ("Basic Display" in desc or "Remote" in desc):
                            vendor = "AMD" if ("amd" in desc.lower() or "radeon" in desc.lower()) else (
                                "NVIDIA" if ("nvidia" in desc.lower() or "geforce" in desc.lower()) else (
                                    "Intel" if ("intel" in desc.lower() or "arc" in desc.lower() or "iris" in desc.lower()) else "Windows DirectX"
                                )
                            )
                            info["name"] = desc
                            info["vendor"] = vendor
                            if vram_bytes > 0:
                                info["vram_mb"] = round(vram_bytes / (1024 * 1024), 1)
                            break
                except Exception:
                    continue
    except Exception:
        pass
    _gpu_static_info = info
    return info


def _query_acpi_thermal() -> Optional[float]:
    global _thermal_cache
    now = time.time()
    ttl = 120.0 if _thermal_cache.get("unsupported") else 12.0
    if now - _thermal_cache["last_check"] < ttl:
        return _thermal_cache["temp"]
    _thermal_cache["last_check"] = now

    # 1. Zero-subprocess PDH Thermal Zone lookup
    pdh_res = _pdh_sampler.sample()
    if pdh_res is not None and pdh_res[2] is not None:
        _thermal_cache["temp"] = pdh_res[2]
        _thermal_cache["unsupported"] = False
        return pdh_res[2]

    # 2. Fallback to ACPI thermal zone via PowerShell with long cooldown if absent
    try:
        ps_cmd = (
            "$t = Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction SilentlyContinue | Select-Object -First 1 CurrentTemperature; "
            "if ($t -and $t.CurrentTemperature) { [Math]::Round(($t.CurrentTemperature - 2732) / 10.0, 1) }"
        )
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=1.5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if r.returncode == 0 and r.stdout.strip():
            val = float(r.stdout.strip().replace(",", "."))
            if 0 < val < 130:
                _thermal_cache["temp"] = val
                _thermal_cache["unsupported"] = False
                return val
        _thermal_cache["unsupported"] = True
    except Exception:
        pass
    return _thermal_cache["temp"]


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_link_or_junction(entry: "os.DirEntry") -> bool:
    """True for symlinks and NTFS junctions. DirEntry.is_dir(follow_symlinks=False) is True for
    junctions, so walking or deleting through one would reach files outside the folder."""
    try:
        if entry.is_symlink():
            return True
        is_junction = getattr(entry, "is_junction", None)
        if is_junction is not None:
            return bool(is_junction())
        return os.path.isjunction(entry.path) if hasattr(os.path, "isjunction") else False
    except OSError:
        return True


def format_bytes(size: float) -> str:
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(size) < 1024.0:
            return f"{size:.1f} {unit}".replace(".", ",") if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} PB".replace(".", ",")


def get_uptime_info() -> Dict[str, Any]:
    boot_ts = psutil.boot_time()
    uptime_sec = int(time.time() - boot_ts)
    days = uptime_sec // 86400
    hours = (uptime_sec % 86400) // 3600
    minutes = (uptime_sec % 3600) // 60
    if days > 0:
        formatted = f"{days}d {hours}h {minutes}m"
    elif hours > 0:
        formatted = f"{hours}h {minutes}m"
    else:
        formatted = f"{minutes}m"
    return {
        "seconds": uptime_sec,
        "days": days,
        "hours": hours,
        "minutes": minutes,
        "formatted": formatted,
        "boot_time": datetime.fromtimestamp(boot_ts).strftime("%d/%m/%Y %H:%M"),
    }


def _query_gpu_metrics() -> Dict[str, Any]:
    global _gpu_live_cache, _hw_cache
    if _gpu_live_cache.get("name") is None:
        st = _get_gpu_static_info()
        _gpu_live_cache["name"] = st.get("name")
        _gpu_live_cache["vendor"] = st.get("vendor")
        _gpu_live_cache["mem_total_mb"] = st.get("vram_mb")

    now = time.time()
    if now - _gpu_live_cache.get("last_check", 0.0) < 2.5 and _gpu_live_cache.get("load") is not None:
        return _gpu_live_cache
    _gpu_live_cache["last_check"] = now

    # 1. Try nvidia-smi first (NVIDIA GeForce/RTX)
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            res = subprocess.run(
                [
                    nvidia_smi,
                    "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total,name",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                encoding="oem",
                errors="replace",
                timeout=1.5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and res.stdout.strip():
                line = res.stdout.strip().splitlines()[0]
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 5:
                    _gpu_live_cache["load"] = float(parts[0]) if parts[0].replace(".", "").isdigit() else None
                    _gpu_live_cache["temp"] = float(parts[1]) if parts[1].replace(".", "").isdigit() else None
                    _gpu_live_cache["mem_used_mb"] = float(parts[2]) if parts[2].replace(".", "").isdigit() else None
                    _gpu_live_cache["mem_total_mb"] = float(parts[3]) if parts[3].replace(".", "").isdigit() else None
                    _gpu_live_cache["name"] = parts[4]
                    _gpu_live_cache["vendor"] = "NVIDIA"
                    return _gpu_live_cache
        except Exception:
            pass

    # 2. Native Windows Performance Counters via PDH (AMD Radeon, Intel Arc/Iris, Qualcomm - zero subprocess)
    ded_bytes: Optional[int] = None
    load_pct: Optional[float] = None
    pdh_res = _pdh_sampler.sample()
    if pdh_res is not None:
        if pdh_res[0] is not None:
            load_pct = round(pdh_res[0], 1)
        if pdh_res[1] is not None:
            ded_bytes = pdh_res[1]

    # 3. Fallback to PowerShell CIM only if PDH failed to return anything
    if load_pct is None and ded_bytes is None:
        try:
            ps_cmd = (
                "$m = Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUAdapterMemory -ErrorAction SilentlyContinue; "
                "$maxD = 0; "
                "foreach ($x in $m) { if ($x.DedicatedUsage -gt $maxD) { $maxD = $x.DedicatedUsage } }; "
                "$e = Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine -ErrorAction SilentlyContinue; "
                "$s3d = 0; "
                "foreach ($y in $e) { if ($y.Name -like '*3D*') { $s3d += $y.UtilizationPercentage } }; "
                'Write-Output "$maxD,$([Math]::Min(100, $s3d))"'
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=2,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and res.stdout.strip() and "," in res.stdout.strip():
                parts = res.stdout.strip().split(",")
                ded_bytes = int(parts[0]) if parts[0].isdigit() else 0
                load_pct = float(int(parts[1]) if parts[1].isdigit() else 0)
        except Exception:
            pass

    if load_pct is not None or ded_bytes is not None:
        static_info = _get_gpu_static_info()
        gpu_name = static_info.get("name") or "Placa de Vídeo"
        vram_mb = static_info.get("vram_mb")
        vendor = static_info.get("vendor") or "Windows DirectX"

        if (not vram_mb or gpu_name == "Placa de Vídeo") and _hw_cache:
            gpus = _hw_cache.get("gpus", [])
            if gpus:
                gpu_name = gpus[0].get("Name", gpu_name)
                if not vram_mb and gpus[0].get("AdapterRAM"):
                    vram_mb = round(int(gpus[0]["AdapterRAM"]) / (1024 * 1024), 1)

        if load_pct is not None:
            _gpu_live_cache["load"] = float(load_pct)
        if ded_bytes is not None:
            _gpu_live_cache["mem_used_mb"] = round(ded_bytes / (1024 * 1024), 1)
        _gpu_live_cache["mem_total_mb"] = vram_mb
        _gpu_live_cache["name"] = gpu_name
        _gpu_live_cache["vendor"] = vendor
        # Do not copy CPU/motherboard ACPI thermal zone onto gpu["temp"]; keep None when no real GPU temp sensor exists
        _gpu_live_cache["temp"] = None

    return _gpu_live_cache


def get_disks_info() -> List[Dict[str, Any]]:
    disks = []
    seen_mounts = set()
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts or not part.fstype:
            continue
        if part.mountpoint in seen_mounts:
            continue
        seen_mounts.add(part.mountpoint)
        try:
            usage = psutil.disk_usage(part.mountpoint)
            disks.append(
                {
                    "device": part.device,
                    "mountpoint": part.mountpoint,
                    "fstype": part.fstype,
                    "total_bytes": usage.total,
                    "used_bytes": usage.used,
                    "free_bytes": usage.free,
                    "total_gb": round(usage.total / (1024**3), 1),
                    "used_gb": round(usage.used / (1024**3), 1),
                    "free_gb": round(usage.free / (1024**3), 1),
                    "percent": usage.percent,
                }
            )
        except Exception:
            continue
    return disks


def get_realtime_metrics() -> Dict[str, Any]:
    global _last_io_time, _last_net_io, _last_disk_io

    # CPU
    cpu_percent = psutil.cpu_percent(interval=None)
    cpu_per_core = psutil.cpu_percent(interval=None, percpu=True)
    cpu_freq = psutil.cpu_freq()
    freq_max_mhz = round(cpu_freq.max or cpu_freq.current, 0) if cpu_freq else 0
    freq_mhz = _cpu_clock.read(freq_max_mhz)

    # Memory
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()

    # I/O Rates (Network & Disk)
    now = time.time()
    net_io = psutil.net_io_counters()
    try:
        disk_io = psutil.disk_io_counters()
    except Exception:
        disk_io = None

    dt = now - _last_io_time if _last_io_time > 0 else 1.0
    if dt <= 0:
        dt = 1.0

    if _last_net_io is not None:
        net_down_bps = max(0.0, (net_io.bytes_recv - _last_net_io.bytes_recv) / dt)
        net_up_bps = max(0.0, (net_io.bytes_sent - _last_net_io.bytes_sent) / dt)
    else:
        net_down_bps = 0.0
        net_up_bps = 0.0

    if _last_disk_io is not None and disk_io is not None:
        disk_read_bps = max(0.0, (disk_io.read_bytes - _last_disk_io.read_bytes) / dt)
        disk_write_bps = max(0.0, (disk_io.write_bytes - _last_disk_io.write_bytes) / dt)
    else:
        disk_read_bps = 0.0
        disk_write_bps = 0.0

    _last_io_time = now
    _last_net_io = net_io
    _last_disk_io = disk_io

    # Disks & Uptime
    disks = get_disks_info()
    uptime = get_uptime_info()

    # Battery Health Diagnostics
    try:
        from core.battery import get_battery_report
        battery_info = get_battery_report()
    except Exception:
        battery_info = None

    # GPU live metrics (NVIDIA, AMD Radeon, Intel Arc)
    gpu_live = _query_gpu_metrics()

    # Calculate Health Score & Alerts
    alerts: List[Dict[str, str]] = []
    score = 100

    # Check RAM
    if vm.percent >= 90:
        score -= 22
        alerts.append({
            "id": "ram",
            "level": "critical",
            "title": "Memória quase cheia",
            "message": f"{vm.percent:.0f}% em uso. Fechar o que mais ocupa resolve na hora."
        })
    elif vm.percent >= 78:
        score -= 10
        alerts.append({
            "id": "ram",
            "level": "warning",
            "title": "Memória bastante ocupada",
            "message": f"{vm.percent:.0f}% em uso. Um jogo pesado pode travar com pouca folga."
        })

    # Check CPU
    if cpu_percent >= 90:
        score -= 18
        alerts.append({
            "id": "cpu",
            "level": "critical",
            "title": "Processador no limite",
            "message": "Algum programa está usando quase todo o processador agora."
        })
    elif cpu_percent >= 75:
        score -= 8
        alerts.append({
            "id": "cpu",
            "level": "warning",
            "title": "Processador bastante ocupado",
            "message": "Pode ser passageiro. Se continuar, veja qual programa está usando."
        })

    # Check Disks
    for d in disks:
        drive = d["mountpoint"].rstrip("\\")
        free = f"{d['free_gb']:.0f}" if d["free_gb"] >= 10 else f"{d['free_gb']:.1f}".replace(".", ",")
        if d["percent"] >= 92:
            score -= 20
            alerts.append({
                "id": "disk",
                "target": d["mountpoint"],
                "level": "critical",
                "title": f"Disco {drive} com só {free} GB livres",
                "message": f"{d['percent']:.0f}% ocupado. O Windows e os jogos ficam lentos sem espaço."
            })
        elif d["percent"] >= 82:
            score -= 10
            alerts.append({
                "id": "disk",
                "target": d["mountpoint"],
                "level": "warning",
                "title": f"Disco {drive} com {free} GB livres",
                "message": f"{d['percent']:.0f}% ocupado."
            })

    # Check Uptime
    if uptime["days"] >= 7:
        score -= 8
        alerts.append({
            "id": "uptime",
            "level": "info",
            "title": f"PC ligado há {uptime['days']} dias",
            "message": "Reiniciar libera memória e termina atualizações do Windows que estão esperando."
        })

    # Check SMART from cached hardware specs if available
    if _hw_cache and _hw_cache.get("physical_disks"):
        for pd in _hw_cache["physical_disks"]:
            health_st = str(pd.get("HealthStatus", "Healthy")).lower()
            if health_st not in ("healthy", "saudável", "ok", ""):
                score -= 25
                alerts.append({
                    "id": "smart",
                    "level": "critical",
                    "title": f"O disco {pd.get('FriendlyName', '')} pode estar falhando",
                    "message": f"O próprio disco informa o estado '{pd.get('HealthStatus')}'. Copie seus arquivos importantes para outro lugar."
                })

    if not alerts:
        alerts.append({
            "id": "ok",
            "level": "healthy",
            "title": "Tudo em ordem",
            "message": "Processador, memória e discos estão com folga agora."
        })

    score = max(15, min(100, score))
    if score >= 85:
        health_label = "Excelente"
    elif score >= 70:
        health_label = "Bom"
    elif score >= 50:
        health_label = "Atenção"
    else:
        health_label = "Crítico"

    return {
        "timestamp": datetime.now().strftime("%H:%M:%S"),
        "is_admin": is_admin(),
        "health_score": score,
        "health_label": health_label,
        "alerts": alerts,
        "cpu": {
            "percent": round(cpu_percent, 1),
            "per_core": [round(x, 1) for x in cpu_per_core],
            "cores_physical": psutil.cpu_count(logical=False) or 1,
            "cores_logical": psutil.cpu_count(logical=True) or 1,
            "freq_mhz": freq_mhz,
            "freq_max_mhz": freq_max_mhz,
            # Motherboard thermal zone, not the CPU's own sensor (Windows does not expose that one)
            "board_temp": _query_acpi_thermal(),
        },
        "ram": {
            "total_gb": round(vm.total / (1024**3), 1),
            "used_gb": round(vm.used / (1024**3), 1),
            "available_gb": round(vm.available / (1024**3), 1),
            "percent": round(vm.percent, 1),
            "swap_percent": round(swap.percent, 1),
            "swap_used_gb": round(swap.used / (1024**3), 1),
        },
        "io": {
            "disk_read_mbps": round(disk_read_bps / (1024 * 1024), 2),
            "disk_write_mbps": round(disk_write_bps / (1024 * 1024), 2),
            "net_down_kbps": round(net_down_bps / 1024, 1),
            "net_up_kbps": round(net_up_bps / 1024, 1),
            "net_total_recv_gb": round(net_io.bytes_recv / (1024**3), 2),
            "net_total_sent_gb": round(net_io.bytes_sent / (1024**3), 2),
        },
        "gpu": gpu_live,
        "disks": disks,
        "uptime": uptime,
        "battery": battery_info,
    }


def get_hardware_specs(force_refresh: bool = False) -> Dict[str, Any]:
    global _hw_cache
    with _hw_cache_lock:
        if _hw_cache is not None and not force_refresh:
            return _hw_cache

    ps_script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1 Name, Manufacturer, NumberOfCores, NumberOfLogicalProcessors, MaxClockSpeed, L2CacheSize, L3CacheSize
$board = Get-CimInstance Win32_BaseBoard | Select-Object -First 1 Manufacturer, Product, SerialNumber
$bios = Get-CimInstance Win32_BIOS | Select-Object -First 1 SMBIOSBIOSVersion, Manufacturer, ReleaseDate
$os = Get-CimInstance Win32_OperatingSystem | Select-Object -First 1 Caption, Version, BuildNumber, OSArchitecture, CSName, InstallDate
$gpus = @(Get-CimInstance Win32_VideoController | Select-Object Name, DriverVersion, AdapterRAM, VideoProcessor, CurrentHorizontalResolution, CurrentVerticalResolution)
$rams = @(Get-CimInstance Win32_PhysicalMemory | Select-Object BankLabel, Capacity, Speed, Manufacturer, PartNumber)
$pdisks = @(Get-PhysicalDisk | Select-Object FriendlyName, MediaType, BusType, HealthStatus, OperationalStatus, Size)

[PSCustomObject]@{
    cpu = $cpu
    board = $board
    bios = $bios
    os = $os
    gpus = $gpus
    rams = $rams
    physical_disks = $pdisks
} | ConvertTo-Json -Depth 4 -Compress
"""
    specs: Dict[str, Any] = {
        "cpu": {
            "Name": platform.processor() or "Processador x64",
            "NumberOfCores": psutil.cpu_count(logical=False) or 1,
            "NumberOfLogicalProcessors": psutil.cpu_count(logical=True) or 1,
            "MaxClockSpeed": 0,
        },
        "board": {"Manufacturer": "N/A", "Product": "N/A"},
        "bios": {"SMBIOSBIOSVersion": "N/A"},
        "os": {
            "Caption": f"Windows {platform.release()}",
            "Version": platform.version(),
            "OSArchitecture": platform.machine(),
            "CSName": platform.node(),
        },
        "gpus": [],
        "rams": [],
        "physical_disks": [],
    }

    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="oem",
            errors="replace",
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if res.returncode == 0 and res.stdout.strip():
            raw = json.loads(res.stdout.strip())
            if raw.get("cpu"):
                specs["cpu"] = raw["cpu"]
            if raw.get("board"):
                specs["board"] = raw["board"]
            if raw.get("bios"):
                specs["bios"] = raw["bios"]
            if raw.get("os"):
                specs["os"] = raw["os"]
            if raw.get("gpus"):
                gpus = raw["gpus"] if isinstance(raw["gpus"], list) else [raw["gpus"]]
                reg_vram = _get_registry_gpu_vram_map()
                for g in gpus:
                    ram_b = int(g.get("AdapterRAM") or 0)
                    gname = str(g.get("Name") or "").strip().lower()
                    reg_b = reg_vram.get(gname, 0)
                    if not reg_b and gname:
                        for rdesc, rbytes in reg_vram.items():
                            if gname in rdesc or rdesc in gname:
                                reg_b = max(reg_b, rbytes)
                    if reg_b > ram_b:
                        ram_b = reg_b
                        g["AdapterRAM"] = ram_b
                    g["AdapterRAM_GB"] = round(ram_b / (1024**3), 1) if ram_b else None
                specs["gpus"] = gpus
            if raw.get("rams"):
                rams = raw["rams"] if isinstance(raw["rams"], list) else [raw["rams"]]
                for r in rams:
                    cap = r.get("Capacity") or 0
                    r["Capacity_GB"] = round(int(cap) / (1024**3), 1) if cap else 0
                specs["rams"] = rams
            if raw.get("physical_disks"):
                pdisks = raw["physical_disks"] if isinstance(raw["physical_disks"], list) else [raw["physical_disks"]]
                for pd in pdisks:
                    sz = pd.get("Size") or 0
                    pd["Size_GB"] = round(int(sz) / (1024**3), 1) if sz else 0
                specs["physical_disks"] = pdisks
    except Exception:
        pass

    with _hw_cache_lock:
        _hw_cache = specs
    return specs
