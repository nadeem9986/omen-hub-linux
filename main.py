#!/usr/bin/env python3
"""Entrypoint for OMEN Gaming Hub (Linux)."""

from __future__ import annotations

import sys

from omen_hub.ui import run

if __name__ == "__main__":
    raise SystemExit(run())
