"""Comprehensive unit and GUI integration tests for OMEN Gaming Hub (Linux)."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

import omen_ctl  # noqa: E402
from omen_hub import games, hardware, hotkey, optimizer  # noqa: E402


class TestOmenCtl(unittest.TestCase):
    def test_set_fan_max_and_auto_prints_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hwmon = Path(tmp)
            pwm = hwmon / "pwm1_enable"
            pwm.write_text("2\n", encoding="utf-8")
            with mock.patch.object(omen_ctl, "find_hp_hwmon", return_value=hwmon):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = omen_ctl.cmd_set_fan("max")
                self.assertEqual(rc, 0)
                self.assertEqual(pwm.read_text(encoding="utf-8").strip(), "0")
                self.assertIn("MAX", buf.getvalue())

                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = omen_ctl.cmd_set_fan("auto")
                self.assertEqual(rc, 0)
                self.assertEqual(pwm.read_text(encoding="utf-8").strip(), "2")
                self.assertIn("Auto", buf.getvalue())

    def test_set_fan_invalid(self) -> None:
        self.assertEqual(omen_ctl.cmd_set_fan("turbo"), 2)

    def test_set_profile_valid_and_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            prof = d / "profile"
            choices = d / "choices"
            prof.write_text("balanced\n", encoding="utf-8")
            choices.write_text("cool quiet balanced performance\n", encoding="utf-8")
            with mock.patch.object(omen_ctl, "find_platform_profile", return_value=prof):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = omen_ctl.cmd_set_profile("performance")
                self.assertEqual(rc, 0)
                self.assertEqual(prof.read_text(encoding="utf-8").strip(), "performance")
                self.assertIn("performance", buf.getvalue())

                choices.write_text("balanced\n", encoding="utf-8")
                self.assertEqual(omen_ctl.cmd_set_profile("cool"), 2)

    def test_set_cpu_boost_and_apply_all(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            prof = d / "profile"
            choices = d / "choices"
            hwmon = d / "hwmon"
            hwmon.mkdir()
            pwm = hwmon / "pwm1_enable"
            prof.write_text("balanced\n", encoding="utf-8")
            choices.write_text("cool quiet balanced performance\n", encoding="utf-8")
            pwm.write_text("2\n", encoding="utf-8")

            with (
                mock.patch.object(omen_ctl, "find_platform_profile", return_value=prof),
                mock.patch.object(omen_ctl, "find_hp_hwmon", return_value=hwmon),
            ):
                rc = omen_ctl.cmd_apply_all("cool", "max", None, None, None)
                self.assertEqual(rc, 0)
                self.assertEqual(prof.read_text(encoding="utf-8").strip(), "cool")
                self.assertEqual(pwm.read_text(encoding="utf-8").strip(), "0")


class TestHardware(unittest.TestCase):
    def test_cpu_usage_excludes_guest_double_count(self) -> None:
        stat1 = (
            "cpu  100 0 0 900 0 0 0 0 50 0\n"
            "cpu0 50 0 0 450 0 0 0 0 25 0\n"
            "cpu1 50 0 0 450 0 0 0 0 25 0\n"
        )
        stat2 = (
            "cpu  200 0 0 1800 0 0 0 0 150 0\n"
            "cpu0 130 0 0 870 0 0 0 0 75 0\n"
            "cpu1 70 0 0 930 0 0 0 0 75 0\n"
        )
        hw = hardware.HardwareManager()
        with mock.patch.object(hardware, "_read_text", side_effect=[stat1, stat2]):
            hw._prev_cpu_map.clear()
            hw._read_cpu_usage()
            agg, peak, per_t = hw._read_cpu_usage()
            # Aggregate delta: user+100, idle+900 => 10% (guest not added to total)
            # cpu0 delta: user+80, idle+420 => 16%
            self.assertAlmostEqual(agg, 10.0, places=2)
            self.assertAlmostEqual(peak, 16.0, places=2)
            self.assertAlmostEqual(per_t[0], 16.0, places=2)

    def test_run_ctl_never_returns_empty_string_on_success(self) -> None:
        hw = hardware.HardwareManager()
        fake_proc = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch("subprocess.run", return_value=fake_proc):
            ok, msg = hw._run_ctl("set-fan", "max")
            self.assertTrue(ok)
            self.assertTrue(len(msg) > 0)

    def test_has_passwordless_polkit_uses_pkcheck(self) -> None:
        fake_ok = mock.Mock(returncode=0)
        with (
            mock.patch("os.geteuid", return_value=1000),
            mock.patch("shutil.which", return_value="/usr/bin/pkcheck"),
            mock.patch("subprocess.run", return_value=fake_ok),
        ):
            self.assertTrue(hardware.HardwareManager.has_passwordless_polkit())

    def test_live_snapshot(self) -> None:
        hw = hardware.HardwareManager()
        snap = hw.get_snapshot()
        self.assertGreater(snap.ram_total_gb, 1.0)
        self.assertIn(snap.platform_profile, ("cool", "quiet", "balanced", "performance"))
        self.assertEqual(len(snap.cpu_threads), 12)
        self.assertEqual(len({t.core_id for t in snap.cpu_threads}), 6)
        self.assertTrue(any(t.is_pref_top for t in snap.cpu_threads))


class TestOptimizerAndNetwork(unittest.TestCase):
    def test_terminate_refuses_pid_1_and_self(self) -> None:
        ok1, _ = optimizer.OptimizerManager.terminate_process(1)
        ok2, _ = optimizer.OptimizerManager.terminate_process(os.getpid())
        self.assertFalse(ok1)
        self.assertFalse(ok2)

    def test_list_top_processes_parsing(self) -> None:
        sample = "  123 n                     14.5  2.3  -5 firefox\n"
        with mock.patch("subprocess.run", return_value=mock.Mock(stdout=sample, returncode=0)):
            procs = optimizer.OptimizerManager().list_top_processes()
            self.assertEqual(len(procs), 1)
            self.assertEqual(procs[0].pid, 123)
            self.assertEqual(procs[0].name, "firefox")
            self.assertEqual(procs[0].nice, -5)

    def test_network_connections_parsing(self) -> None:
        sample = (
            "Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n"
            'tcp ESTAB 0 0 192.168.1.5:44444 1.1.1.1:443 users:(("curl",pid=999,fd=3))\n'
        )
        with mock.patch("subprocess.run", return_value=mock.Mock(stdout=sample, returncode=0)):
            conns = optimizer.NetworkMonitor.get_active_connections()
            self.assertEqual(len(conns), 1)
            self.assertEqual(conns[0][0], "tcp")
            self.assertEqual(conns[0][3], "curl")


class TestGames(unittest.TestCase):
    def test_custom_games_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config"
            gfile = cfg / "games.json"
            with (
                mock.patch.object(games, "CONFIG_DIR", cfg),
                mock.patch.object(games, "CUSTOM_GAMES_FILE", gfile),
            ):
                games.add_custom_game("Hollow Knight", "/usr/bin/hollow", "/tmp")
                loaded = games.load_custom_games()
                self.assertEqual(len(loaded), 1)
                self.assertEqual(loaded[0].name, "Hollow Knight")
                games.remove_custom_game("Hollow Knight", "/usr/bin/hollow")
                self.assertEqual(games.load_custom_games(), [])


class TestHotkey(unittest.TestCase):
    def test_register_preserves_existing_custom_bindings(self) -> None:
        existing = "['/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom0/']"
        calls: list[tuple[str, ...]] = []

        def fake_gsettings(*args: str) -> tuple[bool, str]:
            calls.append(args)
            if args[0] == "get" and args[2] == "custom-keybindings":
                return True, existing
            return True, ""

        with (
            mock.patch.object(hotkey, "_has_gsettings", return_value=True),
            mock.patch.object(hotkey, "_run_gsettings", side_effect=fake_gsettings),
        ):
            ok, msg = hotkey.register_omen_hotkeys(command="/usr/bin/omen-gaming-hub")
            self.assertTrue(ok)
            self.assertIn("Launch2", msg)
            final_set = [c for c in calls if c[0] == "set" and c[2] == "custom-keybindings"][-1]
            self.assertIn("custom0", final_set[3])
            self.assertIn("omen-hub/", final_set[3])


class TestGUI(unittest.TestCase):
    def test_window_pages_theme_and_toast_guard(self) -> None:
        if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
            self.skipTest("No display server in environment")

        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, Gio, Gtk
        from omen_hub import ui

        app = ui.OmenHubApplication()
        app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)

        results: dict[str, object] = {}

        def on_activate(a: Adw.Application) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(ui, "SETTINGS_FILE", Path(tmp) / "settings.json"):
                    ui.OmenHubApplication.do_activate(a)
                    win = a.get_windows()[0]

                    # Traffic light window buttons: default left macOS placement (3 circles)
                    btn = win._left_tl_box.get_first_child()
                    tl_count = 0
                    while btn:
                        tl_count += 1
                        btn = btn.get_next_sibling()
                    results["tl_count"] = tl_count
                    results["left_visible_init"] = win._left_tl_box.get_visible()
                    results["right_hidden_init"] = not win._right_tl_box.get_visible()

                    # Toggle to right side and back to left side
                    win._apply_controls_side("right")
                    results["right_visible_after"] = win._right_tl_box.get_visible()
                    results["left_hidden_after"] = not win._left_tl_box.get_visible()
                    results["saved_side"] = ui._load_settings().get("window_controls_side")
                    win._apply_controls_side("left")

                    # Empty toast must be ignored (no blank pill with X)
                    with mock.patch.object(win._toast_overlay, "add_toast") as add_mock:
                        win._toast("")
                        win._toast("   ")
                        self.assertEqual(add_mock.call_count, 0)
                        win._toast("Fan mode set to MAX (100%)")
                        self.assertEqual(add_mock.call_count, 1)

                    # Cycle all 6 pages cleanly
                    for idx in range(6):
                        row = win._nav_list.get_row_at_index(idx)
                        win._nav_list.select_row(row)

                    # Apply snapshot without battery_power_w (-- W must not appear) + thread grid
                    snap = hardware.HardwareSnapshot(
                        product_name="Victus Test",
                        cpu_topology_desc="6 Zen 3 Cores / 12 SMT Threads",
                        cpu_usage_pct=15.0,
                        cpu_peak_core_pct=44.0,
                        cpu_temp_c=64.0,
                        cpu_freq_mhz=2100.0,
                        cpu_peak_freq_mhz=4100.0,
                        cpu_epp="balance_performance",
                        cpu_threads=[
                            hardware.CpuThreadInfo(0, 0, 22.0, 3500.0, 171, False, True, True),
                            hardware.CpuThreadInfo(1, 0, 1.0, 1100.0, 171, False, True, False),
                            hardware.CpuThreadInfo(2, 1, 35.0, 4100.0, 186, True, True, True),
                            hardware.CpuThreadInfo(3, 1, 0.5, 1100.0, 186, True, True, False),
                        ],
                        fan1_rpm=2800,
                        fan2_rpm=2650,
                        fan_mode="auto",
                        battery_pct=80,
                        battery_status="Charging",
                        battery_power_w=None,
                        battery_cycles=67,
                        ac_online=True,
                        nvme_temp_c=45.0,
                    )
                    win._apply_snapshot_ui(snap, "inactive")
                    results["cpu_big"] = win._cpu_big_lbl.get_text()
                    results["misc_sub"] = win._misc_sub_lbl.get_text()
                    results["thread_widgets"] = len(win._thread_widgets)
                    results["threads_summary"] = win._threads_summary_lbl.get_text()

                    # Gradual spin-down cancellation check
                    win._latest_snap = hardware.HardwareSnapshot(fan_mode="max")
                    with (
                        mock.patch.object(win.hw, "has_passwordless_polkit", return_value=True),
                        mock.patch.object(win.hw, "set_fan_mode", return_value=(True, "ok")),
                    ):
                        win._apply_fan_mode("auto")
                        results["ramping_started"] = win._fan_ramping
                        win._apply_fan_mode("max")
                        results["ramping_cancelled"] = not win._fan_ramping

                    # Light/Dark sync check
                    sm = Adw.StyleManager.get_default()
                    with mock.patch.object(sm, "get_dark", return_value=False):
                        a._sync_theme(sm)
                        results["has_light"] = win.has_css_class("omen-light")
                        results["no_dark"] = not win.has_css_class("omen-dark")
                    with mock.patch.object(sm, "get_dark", return_value=True):
                        a._sync_theme(sm)
                        results["has_dark"] = win.has_css_class("omen-dark")

            a.quit()

        app.connect("activate", on_activate)
        app.run(None)

        self.assertEqual(results["tl_count"], 3)
        self.assertTrue(results["left_visible_init"])
        self.assertTrue(results["right_hidden_init"])
        self.assertTrue(results["right_visible_after"])
        self.assertTrue(results["left_hidden_after"])
        self.assertEqual(results["saved_side"], "right")
        self.assertEqual(results["thread_widgets"], 4)
        self.assertIn("2/4 Active", str(results["threads_summary"]))
        self.assertTrue(results["ramping_started"])
        self.assertTrue(results["ramping_cancelled"])
        self.assertIn("64 °C", str(results["cpu_big"]))
        self.assertNotIn("-- W", str(results["misc_sub"]))
        self.assertTrue(results["has_light"])
        self.assertTrue(results["no_dark"])
        self.assertTrue(results["has_dark"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
