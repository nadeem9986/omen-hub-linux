#!/usr/bin/python3
"""Privileged hardware control helper for OMEN Gaming Hub (Linux).

Invoked directly as root or via pkexec to write HP WMI / ACPI / cpufreq sysfs
nodes that require root permissions.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
from pathlib import Path

VALID_PROFILES = ("cool", "quiet", "balanced", "performance")
VALID_FAN_MODES = ("auto", "max")
VALID_EPP = ("default", "performance", "balance_performance", "balance_power", "power")
VALID_GOVERNORS = ("performance", "powersave")


def find_hp_hwmon() -> Path | None:
    for name_file in glob.glob("/sys/class/hwmon/hwmon*/name"):
        try:
            if Path(name_file).read_text(encoding="utf-8").strip() == "hp":
                return Path(name_file).parent
        except OSError:
            continue
    return None


def find_platform_profile() -> Path | None:
    candidates = [
        Path("/sys/devices/platform/hp-wmi/platform-profile/platform-profile-0/profile"),
        Path("/sys/firmware/acpi/platform_profile"),
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


def write_sysfs(path: Path, value: str) -> None:
    path.write_text(f"{value}\n", encoding="utf-8")


def cmd_set_fan(mode: str) -> int:
    if mode not in VALID_FAN_MODES:
        print(f"Invalid fan mode: {mode}", file=sys.stderr)
        return 2
    hp_hwmon = find_hp_hwmon()
    if not hp_hwmon:
        print("HP WMI hwmon interface not found", file=sys.stderr)
        return 1
    pwm_enable = hp_hwmon / "pwm1_enable"
    if not pwm_enable.exists():
        print(f"Missing {pwm_enable}", file=sys.stderr)
        return 1
    # hp-wmi convention: 0 = max fan speed, 2 = automatic EC control
    target = "0" if mode == "max" else "2"
    write_sysfs(pwm_enable, target)
    print(f"Fan mode set to {'MAX (100%)' if mode == 'max' else 'Auto'}")
    return 0


def cmd_set_profile(profile: str) -> int:
    if profile not in VALID_PROFILES:
        print(f"Invalid profile: {profile}", file=sys.stderr)
        return 2
    profile_path = find_platform_profile()
    if not profile_path:
        print("platform_profile sysfs node not found", file=sys.stderr)
        return 1

    choices_path = profile_path.parent / "choices"
    if not choices_path.exists():
        choices_path = Path("/sys/firmware/acpi/platform_profile_choices")
    if choices_path.exists():
        choices = choices_path.read_text(encoding="utf-8").split()
        if profile not in choices:
            print(f"Profile '{profile}' not in supported choices: {choices}", file=sys.stderr)
            return 2

    write_sysfs(profile_path, profile)
    print(f"Thermal profile set to {profile}")
    return 0


def cmd_set_cpu_boost(enabled: int) -> int:
    boost_path = Path("/sys/devices/system/cpu/cpufreq/boost")
    if not boost_path.exists():
        print("CPU boost sysfs node not found", file=sys.stderr)
        return 1
    write_sysfs(boost_path, "1" if enabled else "0")
    print(f"CPU Turbo Boost {'enabled' if enabled else 'disabled'}")
    return 0


def cmd_set_epp(epp: str) -> int:
    if epp not in VALID_EPP:
        print(f"Invalid EPP: {epp}", file=sys.stderr)
        return 2
    paths = sorted(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference"))
    if not paths:
        print("No cpufreq EPP nodes found", file=sys.stderr)
        return 1
    for p in paths:
        write_sysfs(Path(p), epp)
    print(f"CPU EPP set to {epp}")
    return 0


def cmd_set_governor(gov: str) -> int:
    if gov not in VALID_GOVERNORS:
        print(f"Invalid governor: {gov}", file=sys.stderr)
        return 2
    paths = sorted(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor"))
    if not paths:
        print("No scaling_governor nodes found", file=sys.stderr)
        return 1
    for p in paths:
        write_sysfs(Path(p), gov)
    print(f"CPU governor set to {gov}")
    return 0


def cmd_optimize_ram() -> int:
    subprocess.run(["sync"], check=False)
    Path("/proc/sys/vm/drop_caches").write_text("1\n", encoding="utf-8")
    print("Page cache freed")
    return 0


def cmd_apply_all(
    profile: str | None,
    fan: str | None,
    boost: int | None,
    epp: str | None,
    governor: str | None,
) -> int:
    if profile:
        rc = cmd_set_profile(profile)
        if rc != 0:
            return rc
    if fan:
        rc = cmd_set_fan(fan)
        if rc != 0:
            return rc
    if boost is not None:
        rc = cmd_set_cpu_boost(boost)
        if rc != 0:
            return rc
    if governor:
        rc = cmd_set_governor(governor)
        if rc != 0:
            return rc
    if epp:
        rc = cmd_set_epp(epp)
        if rc != 0:
            return rc
    return 0


def cmd_status() -> int:
    hp_hwmon = find_hp_hwmon()
    prof_path = find_platform_profile()
    data = {
        "euid": os.geteuid(),
        "hp_hwmon": str(hp_hwmon) if hp_hwmon else None,
        "pwm1_enable": (hp_hwmon / "pwm1_enable").read_text().strip() if hp_hwmon and (hp_hwmon / "pwm1_enable").exists() else None,
        "platform_profile": prof_path.read_text().strip() if prof_path else None,
    }
    print(json.dumps(data, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="OMEN Gaming Hub Linux hardware control helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_fan = sub.add_parser("set-fan")
    p_fan.add_argument("mode", choices=VALID_FAN_MODES)

    p_prof = sub.add_parser("set-profile")
    p_prof.add_argument("profile", choices=VALID_PROFILES)

    p_boost = sub.add_parser("set-cpu-boost")
    p_boost.add_argument("enabled", type=int, choices=[0, 1])

    p_epp = sub.add_parser("set-epp")
    p_epp.add_argument("epp", choices=VALID_EPP)

    p_gov = sub.add_parser("set-governor")
    p_gov.add_argument("governor", choices=VALID_GOVERNORS)

    sub.add_parser("optimize-ram")
    sub.add_parser("status")

    p_all = sub.add_parser("apply-all")
    p_all.add_argument("--profile", choices=VALID_PROFILES)
    p_all.add_argument("--fan", choices=VALID_FAN_MODES)
    p_all.add_argument("--boost", type=int, choices=[0, 1])
    p_all.add_argument("--epp", choices=VALID_EPP)
    p_all.add_argument("--governor", choices=VALID_GOVERNORS)

    args = parser.parse_args()
    try:
        if args.cmd == "set-fan":
            return cmd_set_fan(args.mode)
        if args.cmd == "set-profile":
            return cmd_set_profile(args.profile)
        if args.cmd == "set-cpu-boost":
            return cmd_set_cpu_boost(args.enabled)
        if args.cmd == "set-epp":
            return cmd_set_epp(args.epp)
        if args.cmd == "set-governor":
            return cmd_set_governor(args.governor)
        if args.cmd == "optimize-ram":
            return cmd_optimize_ram()
        if args.cmd == "apply-all":
            return cmd_apply_all(args.profile, args.fan, args.boost, args.epp, args.governor)
        if args.cmd == "status":
            return cmd_status()
    except PermissionError as exc:
        print(f"Permission denied: {exc}", file=sys.stderr)
        return 13
    except OSError as exc:
        print(f"Hardware write failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
