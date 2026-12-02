"""GNOME / Wayland OMEN keyboard hotkey registration."""

from __future__ import annotations

import ast
import shutil
import subprocess
import sys
from pathlib import Path

MEDIA_KEYS_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
CUSTOM_KEY_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"
OMEN_BASE_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings"

DEFAULT_BINDINGS = (
    ("omen-hub", "OMEN Gaming Hub", "Launch2"),
    ("omen-hub-prog1", "OMEN Gaming Hub (Alt)", "Launch1"),
)


def _has_gsettings() -> bool:
    return shutil.which("gsettings") is not None


def _run_gsettings(*args: str) -> tuple[bool, str]:
    if not _has_gsettings():
        return False, "gsettings not installed"
    try:
        proc = subprocess.run(
            ["gsettings", *args],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        return proc.returncode == 0, (proc.stdout or proc.stderr).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def _get_custom_paths() -> list[str]:
    ok, out = _run_gsettings("get", MEDIA_KEYS_SCHEMA, "custom-keybindings")
    if not ok:
        return []
    cleaned = out.strip()
    if cleaned.startswith("@as "):
        cleaned = cleaned[4:].strip()
    try:
        val = ast.literal_eval(cleaned)
        if isinstance(val, list):
            return [str(x) for x in val]
    except (SyntaxError, ValueError):
        pass
    return []


def _format_gvariant_str_list(items: list[str]) -> str:
    escaped = [x.replace("'", "\\'") for x in items]
    return "[" + ", ".join(f"'{x}'" for x in escaped) + "]"


def get_hotkey_status() -> dict[str, object]:
    """Returns status of registered OMEN hotkey bindings in GNOME."""
    if not _has_gsettings():
        return {"supported": False, "bindings": []}
    paths = _get_custom_paths()
    active: list[tuple[str, str, str]] = []
    for p in paths:
        if not p.endswith(("/omen-hub/", "/omen-hub-prog1/", "/omen-hub-custom/")):
            continue
        spec = f"{CUSTOM_KEY_SCHEMA}:{p}"
        ok_b, b = _run_gsettings("get", spec, "binding")
        ok_c, c = _run_gsettings("get", spec, "command")
        if ok_b and ok_c:
            active.append((p, b.strip("'"), c.strip("'")))
    return {"supported": True, "bindings": active}


def resolve_default_command() -> str:
    exe = shutil.which("omen-gaming-hub")
    if exe:
        return exe
    main_py = Path(__file__).resolve().parent.parent / "main.py"
    return f"{sys.executable} {main_py}"


def register_omen_hotkeys(
    command: str | None = None,
    extra_binding: str | None = None,
) -> tuple[bool, str]:
    """Registers Launch2 (HP WMI OMEN key 0x21a5/0x21a8) and Launch1 (0x20e6) in GNOME."""
    if not _has_gsettings():
        return False, "gsettings not available (non-GNOME desktop)"

    cmd = command or resolve_default_command()
    paths = _get_custom_paths()
    targets = list(DEFAULT_BINDINGS)
    if extra_binding:
        targets.append(("omen-hub-custom", "OMEN Gaming Hub (Custom Key)", extra_binding))

    for slug, label, binding in targets:
        path = f"{OMEN_BASE_PATH}/{slug}/"
        if path not in paths:
            paths.append(path)
        spec = f"{CUSTOM_KEY_SCHEMA}:{path}"
        for key, val in (("name", label), ("command", cmd), ("binding", binding)):
            ok, err = _run_gsettings("set", spec, key, val)
            if not ok:
                return False, f"Failed setting {key}: {err}"

    ok, err = _run_gsettings("set", MEDIA_KEYS_SCHEMA, "custom-keybindings", _format_gvariant_str_list(paths))
    if not ok:
        return False, f"Failed updating custom-keybindings: {err}"

    bound_names = ", ".join(b for _, _, b in targets)
    return True, f"OMEN keyboard shortcut bound ({bound_names})"


def unregister_omen_hotkeys() -> tuple[bool, str]:
    if not _has_gsettings():
        return False, "gsettings not available"
    paths = [
        p
        for p in _get_custom_paths()
        if not p.endswith(("/omen-hub/", "/omen-hub-prog1/", "/omen-hub-custom/"))
    ]
    ok, err = _run_gsettings("set", MEDIA_KEYS_SCHEMA, "custom-keybindings", _format_gvariant_str_list(paths))
    if not ok:
        return False, err
    return True, "Removed OMEN keyboard shortcuts"
