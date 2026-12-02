#!/usr/bin/env python3
"""Entrypoint for OMEN Gaming Hub (Linux)."""

from __future__ import annotations

import sys

from omen_hub.hotkey import register_omen_hotkeys
from omen_hub.ui import run

if __name__ == "__main__":
    if "--setup-hotkey" in sys.argv:
        ok, msg = register_omen_hotkeys()
        print(msg)
        raise SystemExit(0 if ok else 1)
    raise SystemExit(run())
