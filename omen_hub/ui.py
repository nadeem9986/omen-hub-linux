"""GTK4 + Libadwaita UI for OMEN Gaming Hub (Linux)."""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gsk, Gtk, Pango  # noqa: E402

from omen_hub.games import (
    GameEntry,
    add_custom_game,
    discover_all_games,
    launch_game,
    remove_custom_game,
)
from omen_hub.hardware import HardwareManager, HardwareSnapshot
from omen_hub.hotkey import get_hotkey_status, register_omen_hotkeys, unregister_omen_hotkeys
from omen_hub.optimizer import NetworkMonitor, OptimizerManager

APP_DIR = Path(__file__).resolve().parent.parent
CSS_PATH = Path(__file__).resolve().parent / "style.css"
INSTALL_SCRIPT = APP_DIR / "install.sh"
SETTINGS_FILE = Path.home() / ".config/omen-hub-linux/settings.json"


def _load_settings() -> dict[str, object]:
    if not SETTINGS_FILE.exists():
        return {"window_controls_side": "left"}
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"window_controls_side": "left"}


def _save_settings(data: dict[str, object]) -> None:
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


class SparklineChart(Gtk.Widget):
    """GPU-accelerated GTK4 Gsk sparkline graph for live telemetry (no python3-gi-cairo needed)."""

    def __init__(
        self,
        max_points: int = 45,
        max_value: float = 100.0,
        color_rgb: tuple[float, float, float] = (0.894, 0.0, 0.169),
        auto_scale: bool = False,
    ) -> None:
        super().__init__()
        self._data: deque[float] = deque([0.0] * max_points, maxlen=max_points)
        self._max_value = max_value
        self._color = color_rgb
        self._auto_scale = auto_scale
        self.set_size_request(-1, 64)
        self.set_hexpand(True)

    def push(self, value: float) -> None:
        self._data.append(max(0.0, float(value)))
        self.queue_draw()

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:
        width = float(self.get_width())
        height = float(self.get_height())
        if width <= 2.0 or height <= 2.0:
            return

        # Subtle grid lines (adapts to dark/light system theme)
        is_dark = Adw.StyleManager.get_default().get_dark()
        grid_rgba = Gdk.RGBA()
        if is_dark:
            grid_rgba.red, grid_rgba.green, grid_rgba.blue, grid_rgba.alpha = 1.0, 1.0, 1.0, 0.06
        else:
            grid_rgba.red, grid_rgba.green, grid_rgba.blue, grid_rgba.alpha = 0.06, 0.09, 0.16, 0.08
        for frac in (0.25, 0.5, 0.75):
            rect = Graphene.Rect().init(0.0, height * frac, width, 1.0)
            snapshot.append_color(grid_rgba, rect)

        pts = list(self._data)
        if len(pts) < 2:
            return

        ymax = max(self._max_value, max(pts) * 1.2) if self._auto_scale else self._max_value
        ymax = max(ymax, 1.0)
        step_x = width / (len(pts) - 1)

        def to_xy(idx: int, val: float) -> tuple[float, float]:
            x = idx * step_x
            norm = min(1.0, max(0.0, val / ymax))
            y = height - 4.0 - norm * (height - 8.0)
            return x, y

        r, g, b = self._color

        fill_builder = Gsk.PathBuilder.new()
        fill_builder.move_to(0.0, height)
        for idx, val in enumerate(pts):
            x, y = to_xy(idx, val)
            fill_builder.line_to(x, y)
        fill_builder.line_to(width, height)
        fill_builder.close()

        fill_rgba = Gdk.RGBA()
        fill_rgba.red, fill_rgba.green, fill_rgba.blue, fill_rgba.alpha = r, g, b, 0.18
        snapshot.append_fill(fill_builder.to_path(), Gsk.FillRule.WINDING, fill_rgba)

        line_builder = Gsk.PathBuilder.new()
        for idx, val in enumerate(pts):
            x, y = to_xy(idx, val)
            if idx == 0:
                line_builder.move_to(x, y)
            else:
                line_builder.line_to(x, y)

        line_rgba = Gdk.RGBA()
        line_rgba.red, line_rgba.green, line_rgba.blue, line_rgba.alpha = r, g, b, 0.95
        stroke = Gsk.Stroke.new(2.0)
        snapshot.append_stroke(line_builder.to_path(), stroke, line_rgba)


class OmenHubWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="OMEN Gaming Hub")
        self.set_default_size(1160, 760)
        self.set_size_request(680, 500)
        self.add_css_class("omen-window")

        self.hw = HardwareManager()
        self.opt = OptimizerManager()
        self.net = NetworkMonitor()

        self._latest_snap: HardwareSnapshot | None = None
        self._max_fan_keepalive = True
        self._gradual_spindown = True
        self._fan_ramp_token = 0
        self._fan_ramping = False
        self._desired_fan_mode: str | None = None
        self._last_keepalive_ts = 0.0
        self._syncing_controls = False
        self._polling_busy = False
        self._net_busy = False
        self._proc_busy = False

        self._mode_buttons: dict[str, Gtk.Button] = {}
        self._epp_buttons: dict[str, Gtk.Button] = {}
        self._thread_widgets: dict[int, tuple[Gtk.Label, Gtk.Label]] = {}
        self._settings = _load_settings()
        self._controls_side = str(self._settings.get("window_controls_side", "left"))
        if self._controls_side not in ("left", "right"):
            self._controls_side = "left"

        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        root_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self._toast_overlay.set_child(root_box)

        # Sidebar
        sidebar = self._build_sidebar()
        root_box.append(sidebar)

        # Main Area
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
        root_box.append(right_box)

        self._topbar = self._build_topbar()
        right_box.append(self._topbar)

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_transition_duration(140)
        self._stack.set_hexpand(True)
        self._stack.set_vexpand(True)
        right_box.append(self._stack)

        self._stack.add_named(self._build_vitals_page(), "vitals")
        self._stack.add_named(self._build_performance_page(), "performance")
        self._stack.add_named(self._build_optimizer_page(), "optimizer")
        self._stack.add_named(self._build_network_page(), "network")
        self._stack.add_named(self._build_games_page(), "games")
        self._stack.add_named(self._build_setup_page(), "setup")

        self._apply_controls_side(self._controls_side, save=False)
        self._nav_list.select_row(self._nav_list.get_row_at_index(0))

        # Start live telemetry timers
        self._poll_hardware_async()
        self._refresh_games_list()
        self._refresh_processes_async()
        self._refresh_network_async()

        GLib.timeout_add(1200, self._on_hw_timer)
        GLib.timeout_add(2000, self._on_net_timer)
        GLib.timeout_add(3500, self._on_proc_timer)

    def _toast(self, message: str) -> None:
        text = (message or "").strip()
        if not text:
            return
        toast = Adw.Toast.new(text)
        toast.set_timeout(3)
        self._toast_overlay.add_toast(toast)

    # ------------------------------------------------------------------
    # Sidebar & Topbar
    # ------------------------------------------------------------------
    def _build_traffic_lights(self, order: tuple[str, ...]) -> Gtk.Box:
        tl_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)
        specs = {
            "minimize": ("window-minimize-symbolic", "omen-tl-min", "Minimize", lambda _b: self.minimize()),
            "maximize": (
                "window-maximize-symbolic",
                "omen-tl-max",
                "Maximize",
                lambda _b: self.unmaximize() if self.is_maximized() else self.maximize(),
            ),
            "close": ("window-close-symbolic", "omen-tl-close", "Close", lambda _b: self.close()),
        }
        for key in order:
            icon_name, css_cls, tooltip, cb = specs[key]
            btn = Gtk.Button(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
            btn.set_size_request(18, 18)
            btn.set_tooltip_text(tooltip)
            btn.add_css_class("omen-tl-btn")
            btn.add_css_class(css_cls)
            img = Gtk.Image.new_from_icon_name(icon_name)
            img.set_pixel_size(10)
            btn.set_child(img)
            btn.connect("clicked", cb)
            tl_box.append(btn)
        return tl_box

    def _apply_controls_side(self, side: str, save: bool = True) -> None:
        if side not in ("left", "right"):
            return
        self._controls_side = side
        is_left = side == "left"
        self._left_tl_box.set_visible(is_left)
        self._right_tl_box.set_visible(not is_left)
        if hasattr(self, "_ctrl_left_btn") and hasattr(self, "_ctrl_right_btn"):
            if is_left:
                self._ctrl_left_btn.add_css_class("active")
                self._ctrl_right_btn.remove_css_class("active")
            else:
                self._ctrl_right_btn.add_css_class("active")
                self._ctrl_left_btn.remove_css_class("active")
        if save:
            self._settings["window_controls_side"] = side
            _save_settings(self._settings)

    def _build_sidebar(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.set_size_request(214, -1)
        box.add_css_class("omen-sidebar")

        brand = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        brand.add_css_class("omen-brand-box")

        self._left_tl_box = self._build_traffic_lights(("close", "minimize", "maximize"))
        self._left_tl_box.set_margin_bottom(12)
        brand.append(self._left_tl_box)

        title = Gtk.Label(label="OMEN GAMING HUB", xalign=0)
        title.add_css_class("omen-brand-title")
        sub = Gtk.Label(label="Linux Native Edition", xalign=0)
        sub.add_css_class("omen-brand-sub")
        brand.append(title)
        brand.append(sub)
        brand_handle = Gtk.WindowHandle()
        brand_handle.set_child(brand)
        box.append(brand_handle)

        self._nav_list = Gtk.ListBox()
        self._nav_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._nav_list.add_css_class("omen-nav-list")
        self._nav_list.connect("row-selected", self._on_nav_selected)

        nav_items = [
            ("vitals", "System Vitals", "utilities-system-monitor-symbolic"),
            ("performance", "Performance & Fan", "speedometer-symbolic"),
            ("optimizer", "Optimizer", "applications-engineering-symbolic"),
            ("network", "Network Booster", "network-wired-symbolic"),
            ("games", "My Games", "input-gaming-symbolic"),
            ("setup", "Hardware & Setup", "emblem-system-symbolic"),
        ]
        for page_id, label_text, icon_name in nav_items:
            row = Gtk.ListBoxRow()
            row._page_id = page_id  # type: ignore[attr-defined]
            row._page_title = label_text  # type: ignore[attr-defined]
            rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            icon = Gtk.Image.new_from_icon_name(icon_name)
            lbl = Gtk.Label(label=label_text, xalign=0)
            rbox.append(icon)
            rbox.append(lbl)
            row.set_child(rbox)
            self._nav_list.append(row)

        box.append(self._nav_list)

        spacer = Gtk.Box(vexpand=True)
        box.append(spacer)

        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        footer.set_margin_start(14)
        footer.set_margin_end(14)
        footer.set_margin_bottom(14)
        hw_lbl = Gtk.Label(label=self.hw._product_name, xalign=0, wrap=True)
        hw_lbl.add_css_class("omen-metric-sub")
        footer.append(hw_lbl)
        box.append(footer)
        return box

    @staticmethod
    def _make_scroll() -> Gtk.ScrolledWindow:
        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        return scroll

    @staticmethod
    def _make_flowbox(min_cols: int, max_cols: int, col_gap: int = 12, row_gap: int = 12) -> Gtk.FlowBox:
        fb = Gtk.FlowBox()
        fb.set_selection_mode(Gtk.SelectionMode.NONE)
        fb.set_homogeneous(True)
        fb.set_min_children_per_line(min_cols)
        fb.set_max_children_per_line(max_cols)
        fb.set_column_spacing(col_gap)
        fb.set_row_spacing(row_gap)
        fb.set_valign(Gtk.Align.START)
        fb.set_hexpand(True)
        fb.add_css_class("omen-flowbox")
        return fb

    def _build_topbar(self) -> Gtk.Widget:
        handle = Gtk.WindowHandle()
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        bar.add_css_class("omen-topbar")

        self._page_title_lbl = Gtk.Label(label="System Vitals", xalign=0, hexpand=True)
        self._page_title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self._page_title_lbl.add_css_class("omen-page-title")
        bar.append(self._page_title_lbl)

        right_wrap = Adw.WrapBox(child_spacing=8, line_spacing=6, valign=Gtk.Align.CENTER)
        right_wrap.set_align(1.0)

        self._top_profile_badge = Gtk.Label(label="PROFILE: BALANCED")
        self._top_profile_badge.add_css_class("omen-badge")
        right_wrap.append(self._top_profile_badge)

        self._top_fan_badge = Gtk.Label(label="FANS: -- RPM")
        self._top_fan_badge.add_css_class("omen-badge")
        right_wrap.append(self._top_fan_badge)

        self._top_max_fan_btn = Gtk.Button(label="MAX FAN BOOST")
        self._top_max_fan_btn.add_css_class("omen-btn-primary")
        self._top_max_fan_btn.connect("clicked", self._on_toggle_max_fan_clicked)
        right_wrap.append(self._top_max_fan_btn)

        bar.append(right_wrap)

        self._right_tl_box = self._build_traffic_lights(("minimize", "maximize", "close"))
        self._right_tl_box.set_margin_start(6)
        bar.append(self._right_tl_box)

        handle.set_child(bar)
        return handle

    def _on_nav_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        page_id = getattr(row, "_page_id", "vitals")
        title = getattr(row, "_page_title", "System Vitals")
        self._stack.set_visible_child_name(page_id)
        self._page_title_lbl.set_text(title)

    # ------------------------------------------------------------------
    # Page 1: System Vitals
    # ------------------------------------------------------------------
    def _build_vitals_page(self) -> Gtk.Widget:
        scroll = self._make_scroll()
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(18)
        root.set_margin_bottom(18)
        root.set_margin_start(20)
        root.set_margin_end(20)
        scroll.set_child(root)

        cards_flow = self._make_flowbox(1, 2, col_gap=14, row_gap=14)
        root.append(cards_flow)

        # CPU Card
        cpu_card, self._cpu_big_lbl, self._cpu_sub_lbl = self._make_metric_card(
            "CPU", "-- °C  (--%)", "Load: --% | Clock: -- MHz"
        )
        self._cpu_chart = SparklineChart(max_value=100.0, color_rgb=(0.894, 0.0, 0.169))
        cpu_card.append(self._cpu_chart)
        cards_flow.append(cpu_card)

        # NVIDIA dGPU Card
        dgpu_card, self._dgpu_big_lbl, self._dgpu_sub_lbl = self._make_metric_card(
            "NVIDIA GPU", "-- °C  (--%)", "Util: --% | Power: -- W"
        )
        self._dgpu_chart = SparklineChart(max_value=100.0, color_rgb=(0.133, 0.773, 0.369))
        dgpu_card.append(self._dgpu_chart)
        cards_flow.append(dgpu_card)

        # AMD iGPU Card
        igpu_card, self._igpu_big_lbl, self._igpu_sub_lbl = self._make_metric_card(
            "AMD RADEON iGPU", "-- °C", "Clock: -- MHz | PPT: -- W"
        )
        self._igpu_bar = Gtk.ProgressBar()
        self._igpu_bar.add_css_class("omen-bar-cool")
        igpu_card.append(self._igpu_bar)
        cards_flow.append(igpu_card)

        # Cooling Fans Telemetry Card
        fan_card, self._fan_big_lbl, self._fan_sub_lbl = self._make_metric_card(
            "COOLING FANS", "-- / -- RPM", "Mode: Auto (EC Controlled)"
        )
        self._fan_bar = Gtk.ProgressBar()
        self._fan_bar.add_css_class("omen-bar-cool")
        fan_card.append(self._fan_bar)
        cards_flow.append(fan_card)

        # Memory Card
        ram_card, self._ram_big_lbl, self._ram_sub_lbl = self._make_metric_card(
            "MEMORY (RAM)", "-- / -- GB", "Cached: -- GB"
        )
        self._ram_bar = Gtk.ProgressBar()
        ram_card.append(self._ram_bar)
        cards_flow.append(ram_card)

        # Storage & Battery Card
        misc_card, self._misc_big_lbl, self._misc_sub_lbl = self._make_metric_card(
            "STORAGE & POWER", "NVMe: -- °C", "Battery: -- % | AC: --"
        )
        self._bat_bar = Gtk.ProgressBar()
        self._bat_bar.add_css_class("omen-bar-green")
        misc_card.append(self._bat_bar)
        cards_flow.append(misc_card)

        # CPU Cores & Threads Card
        threads_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        threads_card.add_css_class("omen-card")
        t_hdr = Adw.WrapBox(child_spacing=8, line_spacing=6)
        t_title = Gtk.Label(label="CPU CORES & THREADS", xalign=0, hexpand=True)
        t_title.add_css_class("omen-card-title")
        self._threads_summary_lbl = Gtk.Label(label="Detecting cores...", xalign=0)
        self._threads_summary_lbl.add_css_class("omen-badge")
        t_hdr.append(t_title)
        t_hdr.append(self._threads_summary_lbl)
        threads_card.append(t_hdr)

        self._threads_grid = self._make_flowbox(1, 3, col_gap=10, row_gap=10)
        threads_card.append(self._threads_grid)
        root.append(threads_card)

        return scroll

    @staticmethod
    def _make_metric_card(title: str, big: str, sub: str) -> tuple[Gtk.Box, Gtk.Label, Gtk.Label]:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.set_size_request(240, -1)
        card.set_hexpand(True)
        card.add_css_class("omen-card")
        t_lbl = Gtk.Label(label=title, xalign=0)
        t_lbl.add_css_class("omen-card-title")
        b_lbl = Gtk.Label(label=big, xalign=0, wrap=True)
        b_lbl.add_css_class("omen-metric-big")
        s_lbl = Gtk.Label(label=sub, xalign=0, wrap=True)
        s_lbl.add_css_class("omen-metric-sub")
        card.append(t_lbl)
        card.append(b_lbl)
        card.append(s_lbl)
        return card, b_lbl, s_lbl

    # ------------------------------------------------------------------
    # Page 2: Performance & Fan Control
    # ------------------------------------------------------------------
    def _build_performance_page(self) -> Gtk.Widget:
        scroll = self._make_scroll()
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        root.set_margin_top(18)
        root.set_margin_bottom(18)
        root.set_margin_start(20)
        root.set_margin_end(20)
        scroll.set_child(root)

        # Thermal / Performance Modes
        mode_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        mode_card.add_css_class("omen-card")
        m_title = Gtk.Label(label="PERFORMANCE CONTROL (HP WMI THERMAL PROFILE)", xalign=0, wrap=True)
        m_title.add_css_class("omen-card-title")
        mode_card.append(m_title)

        mode_grid = self._make_flowbox(1, 2, col_gap=10, row_gap=10)
        modes = [
            ("quiet", "Eco / Quiet", "Low noise & battery life"),
            ("cool", "Cool", "Lower surface temps & early fans"),
            ("balanced", "Balanced", "Smart dynamic CPU/GPU power"),
            ("performance", "Performance", "Maximum TDP & boost clocks"),
        ]
        for key, title, desc in modes:
            btn = Gtk.Button()
            btn.set_size_request(190, -1)
            btn.add_css_class("omen-mode-btn")
            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            lbl_t = Gtk.Label(label=title, xalign=0)
            lbl_t.set_markup(f"<b>{title}</b>")
            lbl_d = Gtk.Label(label=desc, xalign=0, wrap=True)
            lbl_d.add_css_class("omen-metric-sub")
            vbox.append(lbl_t)
            vbox.append(lbl_d)
            btn.set_child(vbox)
            btn.connect("clicked", lambda _b, k=key: self._apply_profile(k))
            self._mode_buttons[key] = btn
            mode_grid.append(btn)

        mode_card.append(mode_grid)
        root.append(mode_card)

        # Fan Control Card
        fan_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        fan_card.add_css_class("omen-card-accent")
        f_title = Gtk.Label(label="FAN CONTROL", xalign=0)
        f_title.add_css_class("omen-card-title")
        fan_card.append(f_title)

        self._perf_fan_status = Gtk.Label(
            label="Fan 1: -- RPM   |   Fan 2: -- RPM   |   Mode: AUTO",
            xalign=0,
            wrap=True,
        )
        self._perf_fan_status.add_css_class("omen-metric-sub")
        fan_card.append(self._perf_fan_status)

        btn_row = self._make_flowbox(1, 2, col_gap=12, row_gap=10)
        self._btn_fan_auto = Gtk.Button(label="AUTO (EC Fan Curve)")
        self._btn_fan_auto.set_size_request(190, -1)
        self._btn_fan_auto.add_css_class("omen-btn-secondary")
        self._btn_fan_auto.set_hexpand(True)
        self._btn_fan_auto.connect("clicked", lambda _b: self._apply_fan_mode("auto"))

        self._btn_fan_max = Gtk.Button(label="MAX FAN SPEED (100% BOOST)")
        self._btn_fan_max.set_size_request(190, -1)
        self._btn_fan_max.add_css_class("omen-btn-primary")
        self._btn_fan_max.set_hexpand(True)
        self._btn_fan_max.connect("clicked", lambda _b: self._apply_fan_mode("max"))

        btn_row.append(self._btn_fan_auto)
        btn_row.append(self._btn_fan_max)
        fan_card.append(btn_row)

        ka_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        ka_lbl = Gtk.Label(
            label="Keep Max Fan Active (re-applies pwm1_enable=0 every 45s so HP BIOS watchdog does not revert to Auto)",
            xalign=0,
            hexpand=True,
            wrap=True,
        )
        ka_lbl.add_css_class("omen-metric-sub")
        self._keepalive_switch = Gtk.Switch(active=True, valign=Gtk.Align.CENTER)
        self._keepalive_switch.connect("notify::active", self._on_keepalive_toggled)
        ka_row.append(ka_lbl)
        ka_row.append(self._keepalive_switch)
        fan_card.append(ka_row)

        sd_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        sd_lbl = Gtk.Label(
            label="Gradual Fan Spin-Down (gently steps down fan speed over ~9s instead of stopping abruptly when turning Max Fan off)",
            xalign=0,
            hexpand=True,
            wrap=True,
        )
        sd_lbl.add_css_class("omen-metric-sub")
        self._spindown_switch = Gtk.Switch(active=True, valign=Gtk.Align.CENTER)
        self._spindown_switch.connect("notify::active", self._on_spindown_toggled)
        sd_row.append(sd_lbl)
        sd_row.append(self._spindown_switch)
        fan_card.append(sd_row)
        root.append(fan_card)

        # CPU Tuning Card
        cpu_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        cpu_card.add_css_class("omen-card")
        c_title = Gtk.Label(label="CPU POWER & CLOCK TUNING (AMD P-STATE EPP)", xalign=0)
        c_title.add_css_class("omen-card-title")
        cpu_card.append(c_title)

        boost_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        boost_lbl = Gtk.Label(label="CPU Turbo Boost", xalign=0, hexpand=True)
        self._boost_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._boost_switch.connect("notify::active", self._on_boost_toggled)
        boost_row.append(boost_lbl)
        boost_row.append(self._boost_switch)
        cpu_card.append(boost_row)

        epp_lbl = Gtk.Label(label="Energy Performance Preference (EPP):", xalign=0)
        epp_lbl.add_css_class("omen-metric-sub")
        cpu_card.append(epp_lbl)

        epp_box = self._make_flowbox(2, 4, col_gap=8, row_gap=8)
        for key, text in [
            ("power", "Power Saver"),
            ("balance_power", "Balanced Power"),
            ("balance_performance", "Balanced Perf"),
            ("performance", "Max Perf"),
        ]:
            b = Gtk.Button(label=text, hexpand=True)
            b.set_size_request(115, -1)
            b.add_css_class("omen-mode-btn")
            b.connect("clicked", lambda _btn, k=key: self._apply_epp(k))
            self._epp_buttons[key] = b
            epp_box.append(b)
        cpu_card.append(epp_box)
        root.append(cpu_card)

        return scroll

    # ------------------------------------------------------------------
    # Page 3: Optimizer
    # ------------------------------------------------------------------
    def _build_optimizer_page(self) -> Gtk.Widget:
        scroll = self._make_scroll()
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(18)
        root.set_margin_bottom(18)
        root.set_margin_start(20)
        root.set_margin_end(20)
        scroll.set_child(root)

        top_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        top_card.add_css_class("omen-card-accent")
        t_lbl = Gtk.Label(label="SYSTEM OPTIMIZER & GAME BOOSTER", xalign=0, wrap=True)
        t_lbl.add_css_class("omen-card-title")
        top_card.append(t_lbl)

        desc = Gtk.Label(
            label="Boost FPS by switching to Performance profile, enabling CPU Boost & Max Performance EPP, and freeing cached page memory.",
            xalign=0,
            wrap=True,
        )
        desc.add_css_class("omen-metric-sub")
        top_card.append(desc)

        actions = Adw.WrapBox(child_spacing=10, line_spacing=8)
        boost_now_btn = Gtk.Button(label="ONE-CLICK GAME BOOST")
        boost_now_btn.add_css_class("omen-btn-primary")
        boost_now_btn.connect("clicked", self._on_one_click_boost)

        ram_btn = Gtk.Button(label="Free Page Cache (RAM)")
        ram_btn.add_css_class("omen-btn-secondary")
        ram_btn.connect("clicked", self._on_free_ram)

        self._gamemode_badge = Gtk.Label(label="GameMode: checking...")
        self._gamemode_badge.add_css_class("omen-badge")

        actions.append(boost_now_btn)
        actions.append(ram_btn)
        actions.append(self._gamemode_badge)
        top_card.append(actions)
        root.append(top_card)

        proc_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        proc_card.add_css_class("omen-card")
        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        p_lbl = Gtk.Label(label="ACTIVE PROCESSES (TOP CPU)", xalign=0, hexpand=True)
        p_lbl.add_css_class("omen-card-title")
        refresh_btn = Gtk.Button(label="Refresh")
        refresh_btn.add_css_class("omen-btn-secondary")
        refresh_btn.connect("clicked", lambda _b: self._refresh_processes_async())
        hdr.append(p_lbl)
        hdr.append(refresh_btn)
        proc_card.append(hdr)

        self._proc_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        proc_card.append(self._proc_list_box)
        root.append(proc_card)

        return scroll

    # ------------------------------------------------------------------
    # Page 4: Network Booster
    # ------------------------------------------------------------------
    def _build_network_page(self) -> Gtk.Widget:
        scroll = self._make_scroll()
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(18)
        root.set_margin_bottom(18)
        root.set_margin_start(20)
        root.set_margin_end(20)
        scroll.set_child(root)

        chart_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        chart_card.add_css_class("omen-card")
        c_title = Gtk.Label(label="LIVE NETWORK THROUGHPUT", xalign=0)
        c_title.add_css_class("omen-card-title")
        self._net_big_lbl = Gtk.Label(label="RX: 0.00 Mbps  |  TX: 0.00 Mbps", xalign=0, wrap=True)
        self._net_big_lbl.add_css_class("omen-metric-big")
        self._net_chart = SparklineChart(max_value=50.0, color_rgb=(0.0, 0.784, 1.0), auto_scale=True)

        ping_row = Adw.WrapBox(child_spacing=10, line_spacing=8)
        self._ping_entry = Gtk.Entry(text="1.1.1.1")
        self._ping_entry.set_width_chars(16)
        ping_btn = Gtk.Button(label="Test Ping")
        ping_btn.add_css_class("omen-btn-secondary")
        ping_btn.connect("clicked", self._on_ping_clicked)
        self._ping_result_lbl = Gtk.Label(label="Latency: -- ms", xalign=0)
        self._ping_result_lbl.add_css_class("omen-badge")
        ping_row.append(self._ping_entry)
        ping_row.append(ping_btn)
        ping_row.append(self._ping_result_lbl)

        chart_card.append(c_title)
        chart_card.append(self._net_big_lbl)
        chart_card.append(self._net_chart)
        chart_card.append(ping_row)
        root.append(chart_card)

        iface_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        iface_card.add_css_class("omen-card")
        i_title = Gtk.Label(label="NETWORK ADAPTERS", xalign=0)
        i_title.add_css_class("omen-card-title")
        iface_card.append(i_title)
        self._iface_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        iface_card.append(self._iface_list_box)
        root.append(iface_card)

        conn_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        conn_card.add_css_class("omen-card")
        s_title = Gtk.Label(label="ACTIVE CONNECTIONS", xalign=0)
        s_title.add_css_class("omen-card-title")
        conn_card.append(s_title)
        self._conn_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        conn_card.append(self._conn_list_box)
        root.append(conn_card)

        return scroll

    # ------------------------------------------------------------------
    # Page 5: My Games
    # ------------------------------------------------------------------
    def _build_games_page(self) -> Gtk.Widget:
        scroll = self._make_scroll()
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(18)
        root.set_margin_bottom(18)
        root.set_margin_start(20)
        root.set_margin_end(20)
        scroll.set_child(root)

        bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        bar.add_css_class("omen-card")

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        g_title = Gtk.Label(label="MY GAMES LAUNCHER", xalign=0, hexpand=True)
        g_title.add_css_class("omen-card-title")
        add_btn = Gtk.Button(label="+ Add Game")
        add_btn.add_css_class("omen-btn-primary")
        add_btn.connect("clicked", self._on_add_game_clicked)
        rescan_btn = Gtk.Button(label="Rescan")
        rescan_btn.add_css_class("omen-btn-secondary")
        rescan_btn.connect("clicked", lambda _b: self._refresh_games_list())
        top_row.append(g_title)
        top_row.append(rescan_btn)
        top_row.append(add_btn)
        bar.append(top_row)

        opts = Adw.WrapBox(child_spacing=16, line_spacing=6)
        self._chk_launch_perf = Gtk.CheckButton(label="Performance Mode on Launch", active=True)
        self._chk_launch_fan = Gtk.CheckButton(label="Max Fan on Launch", active=False)
        self._chk_launch_gamemode = Gtk.CheckButton(label="Wrap with gamemoderun", active=True)
        opts.append(self._chk_launch_perf)
        opts.append(self._chk_launch_fan)
        opts.append(self._chk_launch_gamemode)
        bar.append(opts)
        root.append(bar)

        self._games_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        root.append(self._games_list_box)

        return scroll

    # ------------------------------------------------------------------
    # Page 6: Hardware & Setup
    # ------------------------------------------------------------------
    def _build_setup_page(self) -> Gtk.Widget:
        scroll = self._make_scroll()
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(18)
        root.set_margin_bottom(18)
        root.set_margin_start(20)
        root.set_margin_end(20)
        scroll.set_child(root)

        polkit_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        polkit_card.add_css_class("omen-card-accent")
        pt = Gtk.Label(label="PASSWORDLESS HARDWARE CONTROL (POLKIT SETUP)", xalign=0, wrap=True)
        pt.add_css_class("omen-card-title")
        polkit_card.append(pt)

        self._polkit_status_lbl = Gtk.Label(xalign=0, wrap=True)
        self._polkit_status_lbl.add_css_class("omen-metric-sub")
        polkit_card.append(self._polkit_status_lbl)

        self._polkit_btn = Gtk.Button(label="Enable Passwordless Fan & Profile Controls")
        self._polkit_btn.add_css_class("omen-btn-primary")
        self._polkit_btn.set_halign(Gtk.Align.START)
        self._polkit_btn.connect("clicked", self._on_install_polkit_clicked)
        polkit_card.append(self._polkit_btn)
        root.append(polkit_card)

        hotkey_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        hotkey_card.add_css_class("omen-card")
        ht = Gtk.Label(label="KEYBOARD OMEN BUTTON SHORTCUT", xalign=0, wrap=True)
        ht.add_css_class("omen-card-title")
        hotkey_card.append(ht)

        self._hotkey_status_lbl = Gtk.Label(xalign=0, wrap=True)
        self._hotkey_status_lbl.add_css_class("omen-metric-sub")
        hotkey_card.append(self._hotkey_status_lbl)

        hk_btns = Adw.WrapBox(child_spacing=8, line_spacing=8)
        bind_btn = Gtk.Button(label="Bind OMEN Key (Launch2 / Launch1)")
        bind_btn.add_css_class("omen-btn-primary")
        bind_btn.connect("clicked", self._on_bind_omen_hotkey)

        detect_btn = Gtk.Button(label="Detect & Bind Key...")
        detect_btn.add_css_class("omen-btn-secondary")
        detect_btn.connect("clicked", self._on_detect_hotkey_clicked)

        clear_btn = Gtk.Button(label="Remove")
        clear_btn.add_css_class("omen-btn-secondary")
        clear_btn.connect("clicked", self._on_clear_omen_hotkey)

        hk_btns.append(bind_btn)
        hk_btns.append(detect_btn)
        hk_btns.append(clear_btn)
        hotkey_card.append(hk_btns)
        root.append(hotkey_card)

        ui_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        ui_card.add_css_class("omen-card")
        ut = Gtk.Label(label="WINDOW CONTROLS & APPEARANCE", xalign=0, wrap=True)
        ut.add_css_class("omen-card-title")
        ui_card.append(ut)

        u_desc = Gtk.Label(
            label="Choose where the circular Close / Minimize / Maximize buttons appear (theme Light/Dark syncs automatically with Ubuntu).",
            xalign=0,
            wrap=True,
        )
        u_desc.add_css_class("omen-metric-sub")
        ui_card.append(u_desc)

        ctrl_box = self._make_flowbox(1, 2, col_gap=10, row_gap=10)
        self._ctrl_left_btn = Gtk.Button(label="Left (macOS Style)", hexpand=True)
        self._ctrl_left_btn.set_size_request(160, -1)
        self._ctrl_left_btn.add_css_class("omen-mode-btn")
        self._ctrl_left_btn.connect("clicked", lambda _b: self._apply_controls_side("left"))

        self._ctrl_right_btn = Gtk.Button(label="Right (Standard)", hexpand=True)
        self._ctrl_right_btn.set_size_request(160, -1)
        self._ctrl_right_btn.add_css_class("omen-mode-btn")
        self._ctrl_right_btn.connect("clicked", lambda _b: self._apply_controls_side("right"))

        ctrl_box.append(self._ctrl_left_btn)
        ctrl_box.append(self._ctrl_right_btn)
        ui_card.append(ctrl_box)
        root.append(ui_card)

        info_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        info_card.add_css_class("omen-card")
        it = Gtk.Label(label="DETECTED HARDWARE", xalign=0)
        it.add_css_class("omen-card-title")
        info_card.append(it)
        self._hw_info_lbl = Gtk.Label(label="Loading hardware details...", xalign=0, wrap=True, selectable=True)
        self._hw_info_lbl.add_css_class("omen-metric-sub")
        info_card.append(self._hw_info_lbl)
        root.append(info_card)

        self._update_polkit_ui()
        self._update_hotkey_ui()
        return scroll

    def _update_polkit_ui(self) -> None:
        if self.hw.has_passwordless_polkit():
            self._polkit_status_lbl.set_text(
                "Active: /etc/polkit-1/rules.d/50-omen-hub.rules is installed. Fan boost and thermal profiles apply immediately without password prompts."
            )
            self._polkit_btn.set_sensitive(False)
            self._polkit_btn.set_label("Passwordless Control Enabled")
        else:
            self._polkit_status_lbl.set_text(
                "Optional: Click below (or run `sudo ./install.sh`) once so pushing Max Fan / Performance buttons never asks for your password."
            )
            self._polkit_btn.set_sensitive(True)

    def _update_hotkey_ui(self) -> None:
        info = get_hotkey_status()
        if not info.get("supported"):
            self._hotkey_status_lbl.set_text("GNOME gsettings not detected on this session.")
            return
        bindings = info.get("bindings", [])
        if bindings:
            names = ", ".join(b for _, b, _ in bindings)  # type: ignore[misc]
            self._hotkey_status_lbl.set_text(
                f"Active: Pressing {names} launches or focuses OMEN Gaming Hub."
            )
        else:
            self._hotkey_status_lbl.set_text(
                "Not bound yet. Click 'Bind OMEN Key' (binds HP WMI Launch2 & Launch1) or use 'Detect & Bind Key...' to press your laptop's OMEN button."
            )

    # ------------------------------------------------------------------
    # Timers & Async Refresh
    # ------------------------------------------------------------------
    def _on_hw_timer(self) -> bool:
        self._poll_hardware_async()
        # Keep Max Fan active if EC resets pwm1_enable after ~120s
        if (
            self._desired_fan_mode == "max"
            and self._max_fan_keepalive
            and self._latest_snap is not None
            and self._latest_snap.fan_mode != "max"
            and (time.monotonic() - self._last_keepalive_ts) > 15.0
        ):
            self._last_keepalive_ts = time.monotonic()
            threading.Thread(target=self.hw.set_fan_mode, args=("max",), daemon=True).start()
        return True

    def _poll_hardware_async(self) -> None:
        if self._polling_busy:
            return
        self._polling_busy = True

        def worker() -> None:
            snap = self.hw.get_snapshot()
            gm = self.opt.get_gamemode_status()
            GLib.idle_add(self._apply_snapshot_ui, snap, gm)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_snapshot_ui(self, snap: HardwareSnapshot, gm_status: str) -> bool:
        self._polling_busy = False
        self._latest_snap = snap

        # Topbar badges
        self._top_profile_badge.set_text(f"PROFILE: {snap.platform_profile.upper()}")
        f1 = f"{snap.fan1_rpm}" if snap.fan1_rpm is not None else "--"
        f2 = f"{snap.fan2_rpm}" if snap.fan2_rpm is not None else "--"
        self._top_fan_badge.set_text(f"FANS: {f1} / {f2} RPM")

        is_max = snap.fan_mode == "max"
        if self._fan_ramping:
            self._top_max_fan_btn.set_label("COOLING DOWN...")
            self._top_max_fan_btn.remove_css_class("omen-btn-primary")
            self._top_max_fan_btn.add_css_class("omen-btn-fan-active")
        elif is_max:
            self._top_max_fan_btn.set_label("MAX FAN: ON (Click for Auto)")
            self._top_max_fan_btn.remove_css_class("omen-btn-primary")
            self._top_max_fan_btn.add_css_class("omen-btn-fan-active")
        else:
            self._top_max_fan_btn.set_label("MAX FAN BOOST")
            self._top_max_fan_btn.remove_css_class("omen-btn-fan-active")
            self._top_max_fan_btn.add_css_class("omen-btn-primary")

        # Vitals cards
        c_temp = f"{snap.cpu_temp_c:.0f} °C" if snap.cpu_temp_c is not None else "-- °C"
        self._cpu_big_lbl.set_text(f"{c_temp}  ({snap.cpu_usage_pct:.0f}%)")
        c_avg = f"{snap.cpu_freq_mhz / 1000.0:.2f}" if snap.cpu_freq_mhz is not None else "--"
        c_peak = f"{snap.cpu_peak_freq_mhz / 1000.0:.2f}" if snap.cpu_peak_freq_mhz is not None else "--"
        epp_short = (snap.cpu_epp or "--").replace("balance_performance", "bal_perf").replace("balance_power", "bal_power")
        self._cpu_sub_lbl.set_text(
            f"Load: {snap.cpu_usage_pct:.0f}% (Peak: {snap.cpu_peak_core_pct:.0f}%)  |  "
            f"Clock: {c_avg}/{c_peak} GHz  |  EPP: {epp_short}"
        )
        self._cpu_chart.push(snap.cpu_usage_pct)

        if snap.dgpu_name:
            dt = f"{snap.dgpu_temp_c:.0f} °C" if snap.dgpu_temp_c is not None else "-- °C"
            du = f"{snap.dgpu_util_pct:.0f}%" if snap.dgpu_util_pct is not None else "--%"
            dp = f"{snap.dgpu_power_w:.1f} W" if snap.dgpu_power_w is not None else "-- W"
            dc = f"{snap.dgpu_clock_mhz:.0f} MHz" if snap.dgpu_clock_mhz is not None else "--"
            dv = (
                f"{snap.dgpu_vram_used_mb:.0f}/{snap.dgpu_vram_total_mb:.0f} MB"
                if snap.dgpu_vram_used_mb is not None and snap.dgpu_vram_total_mb is not None
                else "--"
            )
            self._dgpu_big_lbl.set_text(f"{dt}  ({du})")
            self._dgpu_sub_lbl.set_text(f"{snap.dgpu_name} | {dp} | Core: {dc} | VRAM: {dv}")
            self._dgpu_chart.push(snap.dgpu_util_pct or 0.0)
        else:
            self._dgpu_big_lbl.set_text("Idle / N/A")
            self._dgpu_sub_lbl.set_text("No active NVIDIA telemetry")

        # Fans
        self._fan_big_lbl.set_text(f"{f1} / {f2} RPM")
        mode_text = "MAX SPEED (100%)" if is_max else "Auto (EC Thermal Curve)"
        self._fan_sub_lbl.set_text(f"Fan 1 / Fan 2  |  Mode: {mode_text}")
        self._perf_fan_status.set_text(f"Fan 1: {f1} RPM   |   Fan 2: {f2} RPM   |   Mode: {mode_text}")
        max_rpm = max(snap.fan1_rpm or 0, snap.fan2_rpm or 0)
        self._fan_bar.set_fraction(min(1.0, max_rpm / 5800.0))

        # iGPU
        it = f"{snap.igpu_temp_c:.0f} °C" if snap.igpu_temp_c is not None else "-- °C"
        ifreq = f"{snap.igpu_freq_mhz:.0f} MHz" if snap.igpu_freq_mhz is not None else "-- MHz"
        ipw = f"{snap.igpu_power_w:.1f} W" if snap.igpu_power_w is not None else "-- W"
        self._igpu_big_lbl.set_text(it)
        self._igpu_sub_lbl.set_text(f"SCLK: {ifreq}  |  PPT Power: {ipw}")
        if snap.igpu_temp_c is not None:
            self._igpu_bar.set_fraction(min(1.0, snap.igpu_temp_c / 100.0))

        # Memory
        self._ram_big_lbl.set_text(f"{snap.ram_used_gb:.1f} / {snap.ram_total_gb:.1f} GB")
        self._ram_sub_lbl.set_text(f"Usage: {snap.ram_pct:.0f}%  |  Page Cache + Buffers: {snap.ram_cached_gb:.1f} GB")
        self._ram_bar.set_fraction(min(1.0, snap.ram_pct / 100.0))

        # Storage & Battery
        nvme_t = f"{snap.nvme_temp_c:.1f} °C" if snap.nvme_temp_c is not None else "-- °C"
        bat_p = f"{snap.battery_pct}%" if snap.battery_pct is not None else "--%"
        ac_s = "Plugged In" if snap.ac_online else "On Battery"
        bat_detail = f"{snap.battery_status or '--'}"
        if snap.battery_power_w is not None:
            bat_detail += f", {snap.battery_power_w:.1f} W"
        elif snap.battery_cycles is not None:
            bat_detail += f", {snap.battery_cycles} cycles"
        self._misc_big_lbl.set_text(f"NVMe: {nvme_t}")
        self._misc_sub_lbl.set_text(f"Battery: {bat_p} ({bat_detail}) | AC: {ac_s}")
        if snap.battery_pct is not None:
            self._bat_bar.set_fraction(min(1.0, snap.battery_pct / 100.0))

        # Performance page active states
        for key, btn in self._mode_buttons.items():
            if key == snap.platform_profile:
                btn.add_css_class("active")
            else:
                btn.remove_css_class("active")

        for key, btn in self._epp_buttons.items():
            if key == snap.cpu_epp:
                btn.add_css_class("active")
            else:
                btn.remove_css_class("active")

        self._syncing_controls = True
        if snap.cpu_boost is not None:
            self._boost_switch.set_active(snap.cpu_boost)
        self._syncing_controls = False

        # Optimizer badge & Setup info
        self._sync_cpu_threads_ui(snap)
        self._gamemode_badge.set_text(f"GameMode: {gm_status}")
        self._hw_info_lbl.set_text(
            f"Model: {snap.product_name} ({snap.board_name})\n"
            f"CPU: {snap.cpu_model} ({snap.cpu_topology_desc})\n"
            f"dGPU: {snap.dgpu_name or 'N/A'}\n"
            f"Available HP Thermal Profiles: {', '.join(snap.platform_profile_choices) or 'N/A'}\n"
            f"CPU Governor: {snap.cpu_governor} | EPP Choices: {', '.join(snap.cpu_epp_choices)}"
        )
        return False

    def _sync_cpu_threads_ui(self, snap: HardwareSnapshot) -> None:
        threads = snap.cpu_threads
        if not threads:
            return
        active_cnt = sum(1 for t in threads if t.active)
        topo = snap.cpu_topology_desc or f"{len(threads)} Threads"
        self._threads_summary_lbl.set_text(f"{topo}  •  {active_cnt}/{len(threads)} Active")

        if not self._thread_widgets:
            while child := self._threads_grid.get_first_child():
                self._threads_grid.remove(child)
            by_core: dict[int, list] = {}
            for t in threads:
                by_core.setdefault(t.core_id, []).append(t)

            for core_id, core_threads in sorted(by_core.items()):
                tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                tile.set_size_request(195, -1)
                tile.set_hexpand(True)
                tile.add_css_class("omen-core-tile")

                hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                c_lbl = Gtk.Label(label=f"Core {core_id}", xalign=0, hexpand=True)
                c_lbl.add_css_class("omen-card-title")
                hdr.append(c_lbl)
                if any(ct.is_pref_top for ct in core_threads):
                    pref = Gtk.Label(label="★ Pref")
                    pref.add_css_class("omen-pref-tag")
                    hdr.append(pref)
                tile.append(hdr)

                for t_idx, ct in enumerate(core_threads):
                    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                    name_lbl = Gtk.Label(label=f"T{t_idx} (cpu{ct.cpu_id})", xalign=0, hexpand=True)
                    name_lbl.add_css_class("omen-metric-sub")
                    state_lbl = Gtk.Label(label="IDLE")
                    state_lbl.add_css_class("omen-thread-idle")
                    val_lbl = Gtk.Label(label="0%  --", xalign=1)
                    val_lbl.add_css_class("omen-metric-sub")
                    row.append(name_lbl)
                    row.append(state_lbl)
                    row.append(val_lbl)
                    tile.append(row)
                    self._thread_widgets[ct.cpu_id] = (state_lbl, val_lbl)

                self._threads_grid.append(tile)

        for t in threads:
            pair = self._thread_widgets.get(t.cpu_id)
            if not pair:
                continue
            state_lbl, val_lbl = pair
            if not t.online:
                state_lbl.set_text("OFFLINE")
                state_lbl.remove_css_class("omen-thread-active")
                state_lbl.add_css_class("omen-thread-idle")
                val_lbl.set_text("--")
                continue
            if t.active:
                state_lbl.set_text("ACTIVE")
                state_lbl.remove_css_class("omen-thread-idle")
                state_lbl.add_css_class("omen-thread-active")
            else:
                state_lbl.set_text("IDLE")
                state_lbl.remove_css_class("omen-thread-active")
                state_lbl.add_css_class("omen-thread-idle")
            ghz = f"{t.freq_mhz / 1000.0:.2f}G" if t.freq_mhz is not None else "--"
            val_lbl.set_text(f"{t.usage_pct:.0f}%  {ghz}")

    # ------------------------------------------------------------------
    # Hardware Control Handlers
    # ------------------------------------------------------------------
    def _run_hw_action(self, fn, *args) -> None:
        def worker() -> None:
            ok, msg = fn(*args)
            GLib.idle_add(self._on_hw_action_done, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_hw_action_done(self, ok: bool, msg: str) -> bool:
        if ok:
            self._toast(msg)
        else:
            self._toast(f"Error: {msg}")
        self._poll_hardware_async()
        return False

    def _on_toggle_max_fan_clicked(self, _btn: Gtk.Button) -> None:
        cur_max = self._latest_snap is not None and self._latest_snap.fan_mode == "max"
        target = "auto" if (cur_max or self._fan_ramping) else "max"
        if self._fan_ramping:
            target = "max"
        self._apply_fan_mode(target)

    def _apply_fan_mode(self, mode: str) -> None:
        self._fan_ramp_token += 1
        token = self._fan_ramp_token
        self._desired_fan_mode = mode
        self._last_keepalive_ts = time.monotonic()

        was_max = self._latest_snap is not None and self._latest_snap.fan_mode == "max"
        if (
            mode == "auto"
            and was_max
            and self._gradual_spindown
            and self.hw.has_passwordless_polkit()
        ):
            self._fan_ramping = True
            self._top_max_fan_btn.set_label("COOLING DOWN...")
            self._toast("Gradually slowing fans down to Auto...")

            def ramp_worker() -> None:
                # Pulse Auto/Max in decreasing bursts over ~9s so fan inertia glides down smoothly
                steps = [(1.4, 1.4), (2.2, 0.9), (2.8, 0.5)]
                for auto_s, max_s in steps:
                    if self._fan_ramp_token != token:
                        return
                    self.hw.set_fan_mode("auto")
                    if self._sleep_unless_cancelled(auto_s, token):
                        return
                    self.hw.set_fan_mode("max")
                    if self._sleep_unless_cancelled(max_s, token):
                        return
                if self._fan_ramp_token != token:
                    return
                ok, msg = self.hw.set_fan_mode("auto")
                GLib.idle_add(self._on_fan_ramp_done, token, ok, msg)

            threading.Thread(target=ramp_worker, daemon=True).start()
            return

        self._fan_ramping = False
        self._run_hw_action(self.hw.set_fan_mode, mode)

    def _sleep_unless_cancelled(self, duration: float, token: int) -> bool:
        end = time.monotonic() + duration
        while time.monotonic() < end:
            if self._fan_ramp_token != token:
                return True
            time.sleep(0.1)
        return self._fan_ramp_token != token

    def _on_fan_ramp_done(self, token: int, ok: bool, msg: str) -> bool:
        if self._fan_ramp_token == token:
            self._fan_ramping = False
            self._on_hw_action_done(ok, msg)
        return False

    def _apply_profile(self, profile: str) -> None:
        self._run_hw_action(self.hw.set_platform_profile, profile)

    def _apply_epp(self, epp: str) -> None:
        self._run_hw_action(self.hw.set_epp, epp)

    def _on_boost_toggled(self, sw: Gtk.Switch, _pspec) -> None:
        if self._syncing_controls:
            return
        self._run_hw_action(self.hw.set_cpu_boost, sw.get_active())

    def _on_keepalive_toggled(self, sw: Gtk.Switch, _pspec) -> None:
        self._max_fan_keepalive = sw.get_active()

    def _on_spindown_toggled(self, sw: Gtk.Switch, _pspec) -> None:
        self._gradual_spindown = sw.get_active()

    # ------------------------------------------------------------------
    # Optimizer & Processes
    # ------------------------------------------------------------------
    def _on_one_click_boost(self, _btn: Gtk.Button) -> None:
        def worker() -> None:
            ok, msg = self.hw.apply_preset(
                profile="performance",
                boost=True,
                epp="performance",
            )
            if ok:
                self.hw.optimize_ram()
            GLib.idle_add(
                self._on_hw_action_done,
                ok,
                "System boosted: Performance profile + Boost ON + High EPP + Page Cache freed" if ok else msg,
            )

        threading.Thread(target=worker, daemon=True).start()

    def _on_free_ram(self, _btn: Gtk.Button) -> None:
        self._run_hw_action(self.hw.optimize_ram)

    def _on_proc_timer(self) -> bool:
        if self._stack.get_visible_child_name() == "optimizer":
            self._refresh_processes_async()
        return True

    def _refresh_processes_async(self) -> None:
        if self._proc_busy:
            return
        self._proc_busy = True

        def worker() -> None:
            procs = self.opt.list_top_processes(15)
            GLib.idle_add(self._render_processes, procs)

        threading.Thread(target=worker, daemon=True).start()

    def _render_processes(self, procs) -> bool:
        self._proc_busy = False
        while child := self._proc_list_box.get_first_child():
            self._proc_list_box.remove(child)

        for p in procs:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("omen-row-item")
            name_lbl = Gtk.Label(label=f"{p.name} (PID {p.pid})", xalign=0, hexpand=True)
            name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            stat_lbl = Gtk.Label(label=f"CPU {p.cpu_pct:.1f}%  |  MEM {p.mem_pct:.1f}%  |  Nice {p.nice}")
            stat_lbl.add_css_class("omen-metric-sub")
            row.append(name_lbl)
            row.append(stat_lbl)

            if p.is_mine:
                nice_btn = Gtk.Button(label="Boost (-5)")
                nice_btn.add_css_class("omen-btn-secondary")
                nice_btn.connect("clicked", lambda _b, pid=p.pid: self._renice_pid(pid, -5))
                end_btn = Gtk.Button(label="End")
                end_btn.add_css_class("omen-btn-secondary")
                end_btn.connect("clicked", lambda _b, pid=p.pid: self._kill_pid(pid))
                row.append(nice_btn)
                row.append(end_btn)

            self._proc_list_box.append(row)
        return False

    def _renice_pid(self, pid: int, prio: int) -> None:
        ok, msg = self.opt.renice_process(pid, prio)
        self._toast(msg if ok else f"Renice failed: {msg}")
        self._refresh_processes_async()

    def _kill_pid(self, pid: int) -> None:
        ok, msg = self.opt.terminate_process(pid)
        self._toast(msg if ok else f"Terminate failed: {msg}")
        self._refresh_processes_async()

    # ------------------------------------------------------------------
    # Network Booster
    # ------------------------------------------------------------------
    def _on_net_timer(self) -> bool:
        if self._stack.get_visible_child_name() == "network":
            self._refresh_network_async()
        return True

    def _refresh_network_async(self) -> None:
        if self._net_busy:
            return
        self._net_busy = True

        def worker() -> None:
            ifaces = self.net.get_interfaces()
            conns = self.net.get_active_connections(12)
            GLib.idle_add(self._render_network, ifaces, conns)

        threading.Thread(target=worker, daemon=True).start()

    def _render_network(self, ifaces, conns) -> bool:
        self._net_busy = False
        total_rx = sum(i.rx_mbps for i in ifaces)
        total_tx = sum(i.tx_mbps for i in ifaces)
        self._net_big_lbl.set_text(f"RX: {total_rx:.2f} Mbps   |   TX: {total_tx:.2f} Mbps")
        self._net_chart.push(total_rx + total_tx)

        while child := self._iface_list_box.get_first_child():
            self._iface_list_box.remove(child)

        for i in ifaces:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("omen-row-item")
            left = Gtk.Label(
                label=f"{i.name} ({i.kind.upper()}, {i.state})  {i.ip_addr or 'No IP'} {i.link_speed}",
                xalign=0,
                hexpand=True,
                wrap=True,
            )
            right = Gtk.Label(
                label=f"↓ {i.rx_mbps:.2f} Mbps  |  ↑ {i.tx_mbps:.2f} Mbps  |  Total: {i.rx_total_mb:.0f} MB",
                xalign=1,
                wrap=True,
            )
            right.add_css_class("omen-metric-sub")
            row.append(left)
            row.append(right)
            self._iface_list_box.append(row)

        while child := self._conn_list_box.get_first_child():
            self._conn_list_box.remove(child)
        if not conns:
            empty = Gtk.Label(label="No active established connections.", xalign=0)
            empty.add_css_class("omen-metric-sub")
            self._conn_list_box.append(empty)
        else:
            for proto, local_a, remote_a, pname in conns:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                row.add_css_class("omen-row-item")
                lbl = Gtk.Label(label=f"[{proto.upper()}] {pname}", xalign=0, hexpand=True)
                lbl.set_ellipsize(Pango.EllipsizeMode.END)
                addr = Gtk.Label(label=f"{local_a} -> {remote_a}", xalign=1)
                addr.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
                addr.add_css_class("omen-metric-sub")
                row.append(lbl)
                row.append(addr)
                self._conn_list_box.append(row)
        return False

    def _on_ping_clicked(self, _btn: Gtk.Button) -> None:
        host = self._ping_entry.get_text().strip() or "1.1.1.1"
        self._ping_result_lbl.set_text(f"Pinging {host}...")

        def worker() -> None:
            ms = self.net.ping_host(host)
            GLib.idle_add(
                self._ping_result_lbl.set_text,
                f"Latency ({host}): {ms:.1f} ms" if ms is not None else f"Ping timeout ({host})",
            )

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # My Games
    # ------------------------------------------------------------------
    def _refresh_games_list(self) -> None:
        while child := self._games_list_box.get_first_child():
            self._games_list_box.remove(child)

        games = discover_all_games()
        if not games:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            card.add_css_class("omen-card")
            lbl = Gtk.Label(
                label="No Steam, Heroic, or Desktop games detected yet. Click '+ Add Game' to add any Linux or Wine/Proton game.",
                xalign=0,
                wrap=True,
            )
            lbl.add_css_class("omen-metric-sub")
            card.append(lbl)
            self._games_list_box.append(card)
            return

        for g in games:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("omen-row-item")
            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            title = Gtk.Label(label=f"{g.name}  [{g.source}]", xalign=0)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            cmd_lbl = Gtk.Label(label=g.command, xalign=0)
            cmd_lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            cmd_lbl.add_css_class("omen-metric-sub")
            info.append(title)
            info.append(cmd_lbl)

            play_btn = Gtk.Button(label="Launch")
            play_btn.add_css_class("omen-btn-primary")
            play_btn.connect("clicked", lambda _b, entry=g: self._on_launch_game(entry))
            row.append(info)
            if g.source == "Custom":
                del_btn = Gtk.Button(label="Remove")
                del_btn.add_css_class("omen-btn-secondary")
                del_btn.connect("clicked", lambda _b, entry=g: self._on_remove_game(entry))
                row.append(del_btn)
            row.append(play_btn)
            self._games_list_box.append(row)

    def _on_launch_game(self, entry: GameEntry) -> None:
        use_perf = self._chk_launch_perf.get_active()
        use_fan = self._chk_launch_fan.get_active()
        use_gm = self._chk_launch_gamemode.get_active()

        def worker() -> None:
            if use_perf or use_fan:
                self.hw.apply_preset(
                    profile="performance" if use_perf else None,
                    fan="max" if use_fan else None,
                )
            ok, msg = launch_game(entry, use_gamemode=use_gm)
            GLib.idle_add(self._on_hw_action_done, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _on_remove_game(self, entry: GameEntry) -> None:
        remove_custom_game(entry.name, entry.command)
        self._refresh_games_list()
        self._toast(f"Removed {entry.name}")

    def _on_add_game_clicked(self, _btn: Gtk.Button) -> None:
        win = Gtk.Window(title="Add Custom Game", transient_for=self, modal=True)
        win.set_default_size(440, 220)
        win.add_css_class("omen-window")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)
        win.set_child(box)

        name_entry = Gtk.Entry(placeholder_text="Game Title (e.g. Cyberpunk 2077)")
        cmd_entry = Gtk.Entry(placeholder_text="Command or Executable (e.g. /path/to/game or steam steam://rungameid/1091500)")
        dir_entry = Gtk.Entry(placeholder_text="Working Directory (optional)")
        box.append(name_entry)
        box.append(cmd_entry)
        box.append(dir_entry)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.END)
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.add_css_class("omen-btn-secondary")
        cancel_btn.connect("clicked", lambda _b: win.close())
        save_btn = Gtk.Button(label="Save Game")
        save_btn.add_css_class("omen-btn-primary")

        def on_save(_b: Gtk.Button) -> None:
            n = name_entry.get_text().strip()
            c = cmd_entry.get_text().strip()
            d = dir_entry.get_text().strip()
            if not n or not c:
                return
            add_custom_game(n, c, d)
            win.close()
            self._refresh_games_list()
            self._toast(f"Added {n}")

        save_btn.connect("clicked", on_save)
        btn_row.append(cancel_btn)
        btn_row.append(save_btn)
        box.append(btn_row)
        win.present()

    # ------------------------------------------------------------------
    # Polkit Install Trigger
    # ------------------------------------------------------------------
    def _on_install_polkit_clicked(self, _btn: Gtk.Button) -> None:
        if not INSTALL_SCRIPT.exists():
            self._toast("install.sh not found")
            return

        def worker() -> None:
            import subprocess

            proc = subprocess.run(
                ["pkexec", "bash", str(INSTALL_SCRIPT), "--polkit-only"],
                capture_output=True,
                text=True,
                check=False,
            )
            ok = proc.returncode == 0
            msg = "Passwordless Polkit rule installed!" if ok else (proc.stderr.strip() or "Setup cancelled")
            GLib.idle_add(self._after_polkit_install, ok, msg)

        threading.Thread(target=worker, daemon=True).start()

    def _after_polkit_install(self, ok: bool, msg: str) -> bool:
        self._update_polkit_ui()
        self._toast(msg)
        return False

    def _on_bind_omen_hotkey(self, _btn: Gtk.Button) -> None:
        ok, msg = register_omen_hotkeys()
        self._update_hotkey_ui()
        self._toast(msg if ok else f"Error: {msg}")

    def _on_clear_omen_hotkey(self, _btn: Gtk.Button) -> None:
        ok, msg = unregister_omen_hotkeys()
        self._update_hotkey_ui()
        self._toast(msg if ok else f"Error: {msg}")

    def _on_detect_hotkey_clicked(self, _btn: Gtk.Button) -> None:
        win = Gtk.Window(title="Press OMEN Keyboard Key", transient_for=self, modal=True)
        win.set_default_size(400, 170)
        win.add_css_class("omen-window")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        box.set_margin_start(20)
        box.set_margin_end(20)
        win.set_child(box)

        lbl = Gtk.Label(
            label="Press the OMEN Hub button (or any shortcut key) on your keyboard now.\nPress Escape to cancel.",
            xalign=0.5,
            justify=Gtk.Justification.CENTER,
            wrap=True,
        )
        lbl.add_css_class("omen-metric-sub")
        box.append(lbl)

        ctrl = Gtk.EventControllerKey()

        def on_key_pressed(_c: Gtk.EventControllerKey, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
            if keyval == Gdk.KEY_Escape:
                win.close()
                return True
            if keyval in (
                Gdk.KEY_Shift_L,
                Gdk.KEY_Shift_R,
                Gdk.KEY_Control_L,
                Gdk.KEY_Control_R,
                Gdk.KEY_Alt_L,
                Gdk.KEY_Alt_R,
                Gdk.KEY_Super_L,
                Gdk.KEY_Super_R,
            ):
                return False
            mask = state & (
                Gdk.ModifierType.CONTROL_MASK
                | Gdk.ModifierType.ALT_MASK
                | Gdk.ModifierType.SHIFT_MASK
                | Gdk.ModifierType.SUPER_MASK
            )
            accel = Gtk.accelerator_name(keyval, mask)
            if accel:
                ok, msg = register_omen_hotkeys(extra_binding=accel)
                win.close()
                self._update_hotkey_ui()
                self._toast(f"Detected & bound '{accel}'" if ok else f"Error: {msg}")
                return True
            return False

        ctrl.connect("key-pressed", on_key_pressed)
        win.add_controller(ctrl)
        win.present()


class OmenHubApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id="com.hp.OmenGamingHubLinux",
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self._theme_connected = False

    def _sync_theme(self, style_mgr: Adw.StyleManager, *_args) -> None:
        is_dark = style_mgr.get_dark()
        for win in self.get_windows():
            if is_dark:
                win.remove_css_class("omen-light")
                win.add_css_class("omen-dark")
            else:
                win.remove_css_class("omen-dark")
                win.add_css_class("omen-light")
            if hasattr(win, "_cpu_chart"):
                win._cpu_chart.queue_draw()
                win._dgpu_chart.queue_draw()
                win._net_chart.queue_draw()

    def do_activate(self) -> None:
        style_mgr = Adw.StyleManager.get_default()
        style_mgr.set_color_scheme(Adw.ColorScheme.DEFAULT)
        if not self._theme_connected:
            style_mgr.connect("notify::dark", self._sync_theme)
            self._theme_connected = True

        provider = Gtk.CssProvider()
        provider.load_from_path(str(CSS_PATH))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        windows = self.get_windows()
        if windows:
            win = windows[0]
            if hasattr(win, "unminimize"):
                win.unminimize()
        else:
            win = OmenHubWindow(self)
        self._sync_theme(style_mgr)
        win.present()


def run() -> int:
    app = OmenHubApplication()
    return app.run(None)
