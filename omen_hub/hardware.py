"""Hardware telemetry and HP WMI / ACPI / CPU / GPU control backend."""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

CTL_SCRIPT = Path(__file__).resolve().parent.parent / "omen_ctl.py"
POLKIT_RULE_PATH = Path("/etc/polkit-1/rules.d/50-omen-hub.rules")
POLKIT_POLICY_PATH = Path("/usr/share/polkit-1/actions/com.hp.omenhub.policy")


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    txt = _read_text(path)
    if txt is None or txt == "":
        return None
    try:
        return int(txt)
    except ValueError:
        return None


@dataclass
class CpuThreadInfo:
    cpu_id: int
    core_id: int
    usage_pct: float = 0.0
    freq_mhz: float | None = None
    pref_rank: int | None = None
    is_pref_top: bool = False
    online: bool = True
    active: bool = False


@dataclass
class HardwareSnapshot:
    timestamp: float = field(default_factory=time.time)
    product_name: str = "HP Gaming Laptop"
    board_name: str = ""
    cpu_model: str = ""
    cpu_topology_desc: str = ""
    cpu_usage_pct: float = 0.0
    cpu_peak_core_pct: float = 0.0
    cpu_temp_c: float | None = None
    cpu_freq_mhz: float | None = None
    cpu_peak_freq_mhz: float | None = None
    cpu_max_freq_mhz: float | None = None
    cpu_boost: bool | None = None
    cpu_governor: str = ""
    cpu_epp: str = ""
    cpu_epp_choices: list[str] = field(default_factory=list)
    cpu_threads: list[CpuThreadInfo] = field(default_factory=list)

    fan1_rpm: int | None = None
    fan2_rpm: int | None = None
    fan_mode: str = "auto"  # "auto" | "max" | "unknown"
    pwm1_enable: int | None = None

    platform_profile: str = "balanced"
    platform_profile_choices: list[str] = field(default_factory=list)
    power_profile_ctl: str = ""

    ram_total_gb: float = 0.0
    ram_used_gb: float = 0.0
    ram_cached_gb: float = 0.0
    ram_pct: float = 0.0

    igpu_temp_c: float | None = None
    igpu_freq_mhz: float | None = None
    igpu_power_w: float | None = None

    dgpu_name: str = ""
    dgpu_temp_c: float | None = None
    dgpu_util_pct: float | None = None
    dgpu_power_w: float | None = None
    dgpu_clock_mhz: float | None = None
    dgpu_mem_clock_mhz: float | None = None
    dgpu_vram_used_mb: float | None = None
    dgpu_vram_total_mb: float | None = None
    dgpu_pstate: str = ""

    nvme_temp_c: float | None = None
    wifi_temp_c: float | None = None

    ac_online: bool | None = None
    battery_pct: int | None = None
    battery_status: str = ""
    battery_power_w: float | None = None
    battery_cycles: int | None = None


class HardwareManager:
    """Reads live Linux hardware telemetry and applies HP OMEN/Victus controls."""

    def __init__(self) -> None:
        self._hwmon_cache: dict[str, Path] = {}
        self._prev_cpu_map: dict[str, tuple[int, int]] = {}
        self._product_name = _read_text(Path("/sys/class/dmi/id/product_name")) or "HP Gaming Laptop"
        self._board_name = _read_text(Path("/sys/class/dmi/id/product_family")) or ""
        self._cpu_model = self._detect_cpu_model()
        self._cpu_topology = self._detect_cpu_topology()
        self._last_dgpu_poll = 0.0
        self._cached_dgpu: dict[str, object] = {}
        self._refresh_hwmon_cache()
        self._read_cpu_usage()  # Seed baseline for accurate first delta

    @staticmethod
    def _detect_cpu_topology() -> dict[int, tuple[int, int | None]]:
        """Returns {cpu_id: (physical_core_id, prefcore_ranking)}."""
        topo: dict[int, tuple[int, int | None]] = {}
        for cpu_dir in glob.glob("/sys/devices/system/cpu/cpu[0-9]*"):
            name = Path(cpu_dir).name
            if not name[3:].isdigit():
                continue
            cid = int(name[3:])
            core_id = _read_int(Path(cpu_dir) / "topology/core_id")
            pref = _read_int(Path(cpu_dir) / "cpufreq/amd_pstate_prefcore_ranking")
            topo[cid] = (core_id if core_id is not None else cid, pref)
        return dict(sorted(topo.items()))

    @staticmethod
    def _detect_cpu_model() -> str:
        txt = _read_text(Path("/proc/cpuinfo")) or ""
        for line in txt.splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
        return "AMD / x86_64 CPU"

    def _refresh_hwmon_cache(self) -> None:
        mapping: dict[str, Path] = {}
        for name_file in glob.glob("/sys/class/hwmon/hwmon*/name"):
            p = Path(name_file)
            name = _read_text(p)
            if name:
                mapping[name] = p.parent
        self._hwmon_cache = mapping

    def _get_hwmon(self, *names: str) -> Path | None:
        for n in names:
            p = self._hwmon_cache.get(n)
            if p and p.exists():
                return p
        self._refresh_hwmon_cache()
        for n in names:
            p = self._hwmon_cache.get(n)
            if p and p.exists():
                return p
        return None

    def _read_cpu_usage(self) -> tuple[float, float, dict[int, float]]:
        stat_text = _read_text(Path("/proc/stat"))
        if not stat_text:
            return 0.0, 0.0, {}
        agg_pct = 0.0
        peak_pct = 0.0
        per_thread: dict[int, float] = {}
        new_map: dict[str, tuple[int, int]] = {}
        for line in stat_text.splitlines():
            parts = line.split()
            if not parts or not parts[0].startswith("cpu"):
                continue
            if len(parts) < 5:
                continue
            label = parts[0]
            # Sum first 8 standard fields (user, nice, system, idle, iowait, irq, softirq, steal)
            # so guest/guest_nice are not double-counted.
            nums = [int(x) for x in parts[1:9]]
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            total = sum(nums)
            new_map[label] = (total, idle)
            prev = self._prev_cpu_map.get(label)
            if prev is None:
                continue
            dt = total - prev[0]
            di = idle - prev[1]
            if dt <= 0:
                continue
            pct = max(0.0, min(100.0, 100.0 * (dt - di) / dt))
            if label == "cpu":
                agg_pct = pct
            elif label[3:].isdigit():
                per_thread[int(label[3:])] = pct
                if pct > peak_pct:
                    peak_pct = pct
        self._prev_cpu_map = new_map
        return agg_pct, peak_pct, per_thread

    def _read_cpu_threads(
        self, per_thread: dict[int, float]
    ) -> tuple[float | None, float | None, float | None, list[CpuThreadInfo]]:
        cur_vals: list[int] = []
        threads: list[CpuThreadInfo] = []
        ranks = [r for _, r in self._cpu_topology.values() if r is not None]
        top_rank = max(ranks) if ranks else None

        for cid, (core_id, pref_rank) in self._cpu_topology.items():
            base = Path(f"/sys/devices/system/cpu/cpu{cid}")
            online_val = _read_int(base / "online")
            is_online = True if online_val is None else bool(online_val)
            freq_khz = _read_int(base / "cpufreq/scaling_cur_freq") if is_online else None
            freq_mhz = (freq_khz / 1000.0) if freq_khz is not None else None
            if freq_khz is not None:
                cur_vals.append(freq_khz)
            usage = per_thread.get(cid, 0.0) if is_online else 0.0
            is_active = is_online and (usage >= 4.0 or (freq_mhz is not None and freq_mhz >= 2000.0))
            threads.append(
                CpuThreadInfo(
                    cpu_id=cid,
                    core_id=core_id,
                    usage_pct=usage,
                    freq_mhz=freq_mhz,
                    pref_rank=pref_rank,
                    is_pref_top=(top_rank is not None and pref_rank == top_rank),
                    online=is_online,
                    active=is_active,
                )
            )

        max_v = _read_int(Path("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq"))
        avg_mhz = (sum(cur_vals) / len(cur_vals) / 1000.0) if cur_vals else None
        peak_mhz = (max(cur_vals) / 1000.0) if cur_vals else None
        max_mhz = (max_v / 1000.0) if max_v else None
        return avg_mhz, peak_mhz, max_mhz, threads

    def _read_dgpu(self) -> dict[str, object]:
        now = time.monotonic()
        if now - self._last_dgpu_poll < 1.8 and self._cached_dgpu:
            return self._cached_dgpu
        self._last_dgpu_poll = now
        if not shutil.which("nvidia-smi"):
            return {}
        try:
            proc = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,temperature.gpu,utilization.gpu,power.draw,clocks.gr,clocks.mem,memory.used,memory.total,pstate",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=2.5,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return self._cached_dgpu
            parts = [x.strip() for x in proc.stdout.strip().splitlines()[0].split(",")]
            if len(parts) < 9:
                return self._cached_dgpu

            def _f(val: str) -> float | None:
                try:
                    return float(val)
                except ValueError:
                    return None

            self._cached_dgpu = {
                "name": parts[0],
                "temp": _f(parts[1]),
                "util": _f(parts[2]),
                "power": _f(parts[3]),
                "clk": _f(parts[4]),
                "mem_clk": _f(parts[5]),
                "vram_used": _f(parts[6]),
                "vram_total": _f(parts[7]),
                "pstate": parts[8],
            }
        except (OSError, subprocess.SubprocessError):
            pass
        return self._cached_dgpu

    @staticmethod
    def _platform_profile_paths() -> tuple[Path | None, Path | None]:
        hp_prof = Path("/sys/devices/platform/hp-wmi/platform-profile/platform-profile-0/profile")
        hp_choices = Path("/sys/devices/platform/hp-wmi/platform-profile/platform-profile-0/choices")
        if hp_prof.exists():
            return hp_prof, hp_choices
        acpi_prof = Path("/sys/firmware/acpi/platform_profile")
        acpi_choices = Path("/sys/firmware/acpi/platform_profile_choices")
        if acpi_prof.exists():
            return acpi_prof, acpi_choices
        return None, None

    def get_snapshot(self) -> HardwareSnapshot:
        snap = HardwareSnapshot(
            product_name=self._product_name,
            board_name=self._board_name,
            cpu_model=self._cpu_model,
        )

        # CPU
        snap.cpu_usage_pct, snap.cpu_peak_core_pct, per_thread = self._read_cpu_usage()
        snap.cpu_freq_mhz, snap.cpu_peak_freq_mhz, snap.cpu_max_freq_mhz, snap.cpu_threads = self._read_cpu_threads(
            per_thread
        )
        core_count = len({t.core_id for t in snap.cpu_threads})
        thread_count = len(snap.cpu_threads)
        if core_count and thread_count:
            snap.cpu_topology_desc = f"{core_count} Zen 3 Cores / {thread_count} SMT Threads"
        cpu_hwmon = self._get_hwmon("k10temp", "coretemp", "zenpower")
        if cpu_hwmon:
            t = _read_int(cpu_hwmon / "temp1_input")
            if t is not None:
                snap.cpu_temp_c = t / 1000.0
        else:
            acpi_hwmon = self._get_hwmon("acpitz_0", "acpitz")
            if acpi_hwmon:
                t = _read_int(acpi_hwmon / "temp1_input")
                if t is not None:
                    snap.cpu_temp_c = t / 1000.0

        boost_v = _read_int(Path("/sys/devices/system/cpu/cpufreq/boost"))
        snap.cpu_boost = None if boost_v is None else bool(boost_v)
        snap.cpu_governor = _read_text(Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")) or ""
        snap.cpu_epp = _read_text(Path("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_preference")) or ""
        epp_choices = _read_text(Path("/sys/devices/system/cpu/cpu0/cpufreq/energy_performance_available_preferences"))
        if epp_choices:
            snap.cpu_epp_choices = epp_choices.split()

        # HP WMI Fans
        hp_hwmon = self._get_hwmon("hp")
        if hp_hwmon:
            snap.fan1_rpm = _read_int(hp_hwmon / "fan1_input")
            snap.fan2_rpm = _read_int(hp_hwmon / "fan2_input")
            snap.pwm1_enable = _read_int(hp_hwmon / "pwm1_enable")
            if snap.pwm1_enable == 0:
                snap.fan_mode = "max"
            elif snap.pwm1_enable == 2:
                snap.fan_mode = "auto"
            else:
                snap.fan_mode = "unknown"

        # Platform profile
        prof_path, choices_path = self._platform_profile_paths()
        if prof_path:
            snap.platform_profile = _read_text(prof_path) or "balanced"
        if choices_path:
            c_txt = _read_text(choices_path)
            if c_txt:
                snap.platform_profile_choices = c_txt.split()

        # Memory
        meminfo = _read_text(Path("/proc/meminfo")) or ""
        mem_map: dict[str, int] = {}
        for line in meminfo.splitlines():
            if ":" in line:
                k, rest = line.split(":", 1)
                tok = rest.strip().split()
                if tok and tok[0].isdigit():
                    mem_map[k] = int(tok[0])  # kB
        total_kb = mem_map.get("MemTotal", 0)
        avail_kb = mem_map.get("MemAvailable", 0)
        cached_kb = mem_map.get("Cached", 0) + mem_map.get("Buffers", 0)
        if total_kb > 0:
            used_kb = max(0, total_kb - avail_kb)
            snap.ram_total_gb = total_kb / (1024 * 1024)
            snap.ram_used_gb = used_kb / (1024 * 1024)
            snap.ram_cached_gb = cached_kb / (1024 * 1024)
            snap.ram_pct = 100.0 * used_kb / total_kb

        # iGPU (amdgpu)
        igpu_hwmon = self._get_hwmon("amdgpu")
        if igpu_hwmon:
            t = _read_int(igpu_hwmon / "temp1_input")
            f = _read_int(igpu_hwmon / "freq1_input")
            pw = _read_int(igpu_hwmon / "power1_input")
            if t is not None:
                snap.igpu_temp_c = t / 1000.0
            if f is not None:
                snap.igpu_freq_mhz = f / 1_000_000.0
            if pw is not None:
                snap.igpu_power_w = pw / 1_000_000.0

        # dGPU (NVIDIA)
        dgpu = self._read_dgpu()
        if dgpu:
            snap.dgpu_name = str(dgpu.get("name", ""))
            snap.dgpu_temp_c = dgpu.get("temp")  # type: ignore[assignment]
            snap.dgpu_util_pct = dgpu.get("util")  # type: ignore[assignment]
            snap.dgpu_power_w = dgpu.get("power")  # type: ignore[assignment]
            snap.dgpu_clock_mhz = dgpu.get("clk")  # type: ignore[assignment]
            snap.dgpu_mem_clock_mhz = dgpu.get("mem_clk")  # type: ignore[assignment]
            snap.dgpu_vram_used_mb = dgpu.get("vram_used")  # type: ignore[assignment]
            snap.dgpu_vram_total_mb = dgpu.get("vram_total")  # type: ignore[assignment]
            snap.dgpu_pstate = str(dgpu.get("pstate", ""))

        # NVMe & Wi-Fi temps
        nvme_hwmon = self._get_hwmon("nvme")
        if nvme_hwmon:
            t = _read_int(nvme_hwmon / "temp1_input")
            if t is not None:
                snap.nvme_temp_c = t / 1000.0
        wifi_hwmon = self._get_hwmon("mt7921_phy0", "iwlwifi_1")
        if wifi_hwmon:
            t = _read_int(wifi_hwmon / "temp1_input")
            if t is not None:
                snap.wifi_temp_c = t / 1000.0

        # AC & Battery
        ac = _read_int(Path("/sys/class/power_supply/ACAD/online"))
        snap.ac_online = None if ac is None else bool(ac)
        bat_dir = Path("/sys/class/power_supply/BAT0")
        if bat_dir.exists():
            snap.battery_pct = _read_int(bat_dir / "capacity")
            snap.battery_status = _read_text(bat_dir / "status") or ""
            snap.battery_cycles = _read_int(bat_dir / "cycle_count")
            pw = _read_int(bat_dir / "power_now")
            if pw is not None:
                snap.battery_power_w = pw / 1_000_000.0

        return snap

    @staticmethod
    def has_passwordless_polkit() -> bool:
        if os.geteuid() == 0:
            return True
        if shutil.which("pkcheck"):
            try:
                proc = subprocess.run(
                    ["pkcheck", "--action-id", "com.hp.omenhub.ctl", "--process", str(os.getpid())],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                if proc.returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
        return POLKIT_POLICY_PATH.exists()

    def _run_ctl(self, *args: str) -> tuple[bool, str]:
        cmd = [str(CTL_SCRIPT), *args]
        if os.geteuid() != 0:
            pkexec = shutil.which("pkexec")
            if not pkexec:
                return False, "pkexec not found"
            cmd = [pkexec, *cmd]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
            if proc.returncode == 0:
                out = proc.stdout.strip()
                return True, out or f"Applied {' '.join(args)}"
            msg = proc.stderr.strip() or proc.stdout.strip() or f"Exited with code {proc.returncode}"
            return False, msg
        except (OSError, subprocess.SubprocessError) as exc:
            return False, str(exc)

    def set_fan_mode(self, mode: str) -> tuple[bool, str]:
        """Set fan mode to 'max' (0) or 'auto' (2)."""
        hp_hwmon = self._get_hwmon("hp")
        if hp_hwmon:
            pwm = hp_hwmon / "pwm1_enable"
            target = "0" if mode == "max" else "2"
            try:
                pwm.write_text(f"{target}\n", encoding="utf-8")
                return True, f"Fan mode set to {mode}"
            except PermissionError:
                pass
            except OSError as exc:
                return False, str(exc)
        return self._run_ctl("set-fan", mode)

    def set_platform_profile(self, profile: str) -> tuple[bool, str]:
        """Set HP thermal/platform profile: cool | quiet | balanced | performance."""
        prof_path, _ = self._platform_profile_paths()
        if prof_path:
            try:
                prof_path.write_text(f"{profile}\n", encoding="utf-8")
                return True, f"Profile set to {profile}"
            except PermissionError:
                pass
            except OSError as exc:
                return False, str(exc)
        ok, msg = self._run_ctl("set-profile", profile)
        if ok:
            return True, f"Profile set to {profile}"
        # Fallback for balanced / performance / quiet via powerprofilesctl if pkexec cancelled/unavailable
        pp_map = {"performance": "performance", "balanced": "balanced", "quiet": "power-saver"}
        if profile in pp_map and shutil.which("powerprofilesctl"):
            p2 = subprocess.run(["powerprofilesctl", "set", pp_map[profile]], capture_output=True, text=True, check=False)
            if p2.returncode == 0:
                return True, f"Profile set to {profile} (via powerprofilesctl)"
        return False, msg

    def set_cpu_boost(self, enabled: bool) -> tuple[bool, str]:
        boost_path = Path("/sys/devices/system/cpu/cpufreq/boost")
        try:
            boost_path.write_text("1\n" if enabled else "0\n", encoding="utf-8")
            return True, f"CPU boost {'enabled' if enabled else 'disabled'}"
        except PermissionError:
            return self._run_ctl("set-cpu-boost", "1" if enabled else "0")
        except OSError as exc:
            return False, str(exc)

    def set_epp(self, epp: str) -> tuple[bool, str]:
        paths = sorted(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference"))
        try:
            for p in paths:
                Path(p).write_text(f"{epp}\n", encoding="utf-8")
            return True, f"EPP set to {epp}"
        except PermissionError:
            return self._run_ctl("set-epp", epp)
        except OSError as exc:
            return False, str(exc)

    def set_governor(self, gov: str) -> tuple[bool, str]:
        paths = sorted(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor"))
        try:
            for p in paths:
                Path(p).write_text(f"{gov}\n", encoding="utf-8")
            return True, f"Governor set to {gov}"
        except PermissionError:
            return self._run_ctl("set-governor", gov)
        except OSError as exc:
            return False, str(exc)

    def optimize_ram(self) -> tuple[bool, str]:
        return self._run_ctl("optimize-ram")

    def apply_preset(
        self,
        profile: str | None = None,
        fan: str | None = None,
        boost: bool | None = None,
        epp: str | None = None,
        governor: str | None = None,
    ) -> tuple[bool, str]:
        args = ["apply-all"]
        if profile:
            args.extend(["--profile", profile])
        if fan:
            args.extend(["--fan", fan])
        if boost is not None:
            args.extend(["--boost", "1" if boost else "0"])
        if epp:
            args.extend(["--epp", epp])
        if governor:
            args.extend(["--governor", governor])
        return self._run_ctl(*args)
