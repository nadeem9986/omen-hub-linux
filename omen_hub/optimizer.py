"""System Optimizer & Network Booster backend for OMEN Gaming Hub (Linux)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ProcessItem:
    pid: int
    user: str
    cpu_pct: float
    mem_pct: float
    nice: int
    name: str
    is_mine: bool


@dataclass
class NetInterfaceStats:
    name: str
    state: str
    kind: str  # "ethernet" | "wifi" | "virtual"
    rx_mbps: float
    tx_mbps: float
    rx_total_mb: float
    tx_total_mb: float
    ip_addr: str = ""
    link_speed: str = ""


class OptimizerManager:
    """Process priority, GameMode status, and RAM/CPU optimization."""

    def __init__(self) -> None:
        self._uid_user = os.environ.get("USER", "")

    @staticmethod
    def is_gamemode_available() -> bool:
        return shutil.which("gamemoderun") is not None

    @staticmethod
    def get_gamemode_status() -> str:
        if not shutil.which("gamemoded"):
            return "not installed"
        try:
            proc = subprocess.run(
                ["gamemoded", "-s"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            out = (proc.stdout or proc.stderr).strip()
            return out or ("active" if proc.returncode == 0 else "inactive")
        except (OSError, subprocess.SubprocessError):
            return "unknown"

    def list_top_processes(self, limit: int = 18) -> list[ProcessItem]:
        try:
            proc = subprocess.run(
                ["ps", "-eo", "pid=,user:20=,pcpu=,pmem=,ni=,comm=", "--sort=-pcpu"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []

        items: list[ProcessItem] = []
        for line in proc.stdout.splitlines():
            parts = line.split(None, 5)
            if len(parts) < 6:
                continue
            try:
                pid = int(parts[0])
                user = parts[1]
                cpu = float(parts[2])
                mem = float(parts[3])
                nice = int(parts[4]) if parts[4].lstrip("-").isdigit() else 0
                name = parts[5].strip()
            except ValueError:
                continue
            if name in ("ps", "omen-hub", "python3"):
                continue
            items.append(
                ProcessItem(
                    pid=pid,
                    user=user,
                    cpu_pct=cpu,
                    mem_pct=mem,
                    nice=nice,
                    name=name,
                    is_mine=(user == self._uid_user),
                )
            )
            if len(items) >= limit:
                break
        return items

    @staticmethod
    def renice_process(pid: int, priority: int) -> tuple[bool, str]:
        try:
            os.setpriority(os.PRIO_PROCESS, pid, priority)
            return True, f"Process {pid} priority set to {priority}"
        except PermissionError:
            pkexec = shutil.which("pkexec")
            if not pkexec:
                return False, "Permission denied"
            proc = subprocess.run(
                [pkexec, "renice", "-n", str(priority), "-p", str(pid)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                return True, f"Process {pid} priority set to {priority}"
            return False, proc.stderr.strip() or "Failed to renice"
        except OSError as exc:
            return False, str(exc)

    @staticmethod
    def terminate_process(pid: int) -> tuple[bool, str]:
        if pid <= 1 or pid == os.getpid():
            return False, "Refused to terminate protected PID"
        try:
            os.kill(pid, 15)
            return True, f"Sent SIGTERM to PID {pid}"
        except OSError as exc:
            return False, str(exc)


class NetworkMonitor:
    """Monitors active interfaces, live Mbps throughput, sockets, and ping latency."""

    def __init__(self) -> None:
        self._prev_bytes: dict[str, tuple[float, int, int]] = {}
        self._ip_cache_ts = 0.0
        self._ip_cache: dict[str, str] = {}

    def _get_ips(self) -> dict[str, str]:
        now = time.monotonic()
        if now - self._ip_cache_ts < 5.0 and self._ip_cache:
            return self._ip_cache
        self._ip_cache_ts = now
        ips: dict[str, str] = {}
        try:
            proc = subprocess.run(
                ["ip", "-o", "-4", "addr", "show"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            for line in proc.stdout.splitlines():
                m = re.match(r"^\d+:\s+(\S+)\s+inet\s+(\S+)", line.strip())
                if m:
                    ips[m.group(1)] = m.group(2).split("/")[0]
        except (OSError, subprocess.SubprocessError):
            pass
        self._ip_cache = ips
        return ips

    def get_interfaces(self) -> list[NetInterfaceStats]:
        now = time.monotonic()
        ips = self._get_ips()
        results: list[NetInterfaceStats] = []
        net_root = Path("/sys/class/net")
        if not net_root.exists():
            return results

        for iface_dir in sorted(net_root.iterdir()):
            name = iface_dir.name
            if name == "lo":
                continue
            if name.startswith(("docker", "br-", "veth", "virbr")):
                continue

            operstate = "unknown"
            try:
                operstate = (iface_dir / "operstate").read_text(encoding="utf-8").strip()
            except OSError:
                pass

            if (iface_dir / "wireless").exists():
                kind = "wifi"
            elif (iface_dir / "device").exists():
                kind = "ethernet"
            else:
                kind = "virtual"

            try:
                rx_bytes = int((iface_dir / "statistics/rx_bytes").read_text(encoding="utf-8").strip())
                tx_bytes = int((iface_dir / "statistics/tx_bytes").read_text(encoding="utf-8").strip())
            except OSError:
                continue

            rx_mbps = 0.0
            tx_mbps = 0.0
            prev = self._prev_bytes.get(name)
            self._prev_bytes[name] = (now, rx_bytes, tx_bytes)
            if prev is not None:
                dt = now - prev[0]
                if dt > 0.05:
                    rx_mbps = max(0.0, (rx_bytes - prev[1]) * 8.0 / dt / 1_000_000.0)
                    tx_mbps = max(0.0, (tx_bytes - prev[2]) * 8.0 / dt / 1_000_000.0)

            link_speed = ""
            try:
                spd = int((iface_dir / "speed").read_text(encoding="utf-8").strip())
                if spd > 0:
                    link_speed = f"{spd} Mbps"
            except (OSError, ValueError):
                pass

            results.append(
                NetInterfaceStats(
                    name=name,
                    state=operstate,
                    kind=kind,
                    rx_mbps=rx_mbps,
                    tx_mbps=tx_mbps,
                    rx_total_mb=rx_bytes / (1024 * 1024),
                    tx_total_mb=tx_bytes / (1024 * 1024),
                    ip_addr=ips.get(name, ""),
                    link_speed=link_speed,
                )
            )
        return results

    @staticmethod
    def ping_host(host: str = "1.1.1.1") -> float | None:
        try:
            proc = subprocess.run(
                ["ping", "-c", "1", "-W", "1", host],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if proc.returncode != 0:
                return None
            m = re.search(r"time=([0-9.]+)\s*ms", proc.stdout)
            return float(m.group(1)) if m else None
        except (OSError, subprocess.SubprocessError, ValueError):
            return None

    @staticmethod
    def get_active_connections(limit: int = 15) -> list[tuple[str, str, str, str]]:
        """Returns list of (proto, state, remote, process)."""
        try:
            proc = subprocess.run(
                ["ss", "-tunp", "state", "established"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []

        rows: list[tuple[str, str, str, str]] = []
        for line in proc.stdout.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 5:
                continue
            proto = parts[0]
            local_addr = parts[3]
            remote_addr = parts[4]
            proc_info = " ".join(parts[5:]) if len(parts) > 5 else ""
            m = re.search(r'"([^"]+)"', proc_info)
            proc_name = m.group(1) if m else "-"
            rows.append((proto, local_addr, remote_addr, proc_name))
            if len(rows) >= limit:
                break
        return rows
