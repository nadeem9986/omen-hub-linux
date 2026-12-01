"""Game discovery and boosted launcher for OMEN Gaming Hub (Linux)."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path


CONFIG_DIR = Path.home() / ".config/omen-hub-linux"
CUSTOM_GAMES_FILE = CONFIG_DIR / "games.json"


@dataclass
class GameEntry:
    name: str
    source: str  # "Steam" | "Lutris" | "Heroic" | "Desktop" | "Custom"
    command: str
    workdir: str = ""
    game_id: str = ""


def _scan_steam() -> list[GameEntry]:
    games: list[GameEntry] = []
    steam_roots = [
        Path.home() / ".local/share/Steam/steamapps",
        Path.home() / ".steam/steam/steamapps",
        Path.home() / ".var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps",
    ]
    seen_ids: set[str] = set()
    for root in steam_roots:
        if not root.exists():
            continue
        for acf in sorted(root.glob("appmanifest_*.acf")):
            try:
                txt = acf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            appid_m = re.search(r'"appid"\s+"(\d+)"', txt)
            name_m = re.search(r'"name"\s+"([^"]+)"', txt)
            if not appid_m or not name_m:
                continue
            appid = appid_m.group(1)
            name = name_m.group(1)
            if appid in seen_ids or "Proton" in name or "Steam Linux Runtime" in name or "Steamworks" in name:
                continue
            seen_ids.add(appid)
            games.append(
                GameEntry(
                    name=name,
                    source="Steam",
                    command=f"steam steam://rungameid/{appid}",
                    game_id=appid,
                )
            )
    return games


def _scan_heroic() -> list[GameEntry]:
    games: list[GameEntry] = []
    installed_files = [
        Path.home() / ".config/heroic/legendaryConfig/legendary/installed.json",
        Path.home() / ".config/heroic/gog_store/installed.json",
    ]
    for path in installed_files:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            for app_name, info in data.items():
                if not isinstance(info, dict):
                    continue
                title = info.get("title") or info.get("app_name") or app_name
                games.append(
                    GameEntry(
                        name=str(title),
                        source="Heroic",
                        command=f"xdg-open heroic://launch/{app_name}",
                        game_id=str(app_name),
                    )
                )
    return games


def _scan_desktop_games() -> list[GameEntry]:
    games: list[GameEntry] = []
    dirs = [
        Path.home() / ".local/share/applications",
        Path("/usr/share/applications"),
    ]
    seen: set[str] = set()
    skip_names = {"steam", "lutris", "heroic", "omen gaming hub"}
    for d in dirs:
        if not d.exists():
            continue
        for desktop in sorted(d.glob("*.desktop")):
            try:
                txt = desktop.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "NoDisplay=true" in txt or "Hidden=true" in txt:
                continue
            cat_m = re.search(r"^Categories=(.+)$", txt, re.MULTILINE)
            if not cat_m or "Game" not in cat_m.group(1).split(";"):
                continue
            name_m = re.search(r"^Name=(.+)$", txt, re.MULTILINE)
            exec_m = re.search(r"^Exec=(.+)$", txt, re.MULTILINE)
            if not name_m or not exec_m:
                continue
            name = name_m.group(1).strip()
            if name.lower() in skip_names or name.lower() in seen:
                continue
            seen.add(name.lower())
            cmd = re.sub(r"\s+%[fFuUdDnNickvm]", "", exec_m.group(1).strip())
            games.append(GameEntry(name=name, source="Desktop", command=cmd))
    return games


def load_custom_games() -> list[GameEntry]:
    if not CUSTOM_GAMES_FILE.exists():
        return []
    try:
        raw = json.loads(CUSTOM_GAMES_FILE.read_text(encoding="utf-8"))
        return [GameEntry(**item) for item in raw if isinstance(item, dict) and "name" in item and "command" in item]
    except (OSError, json.JSONDecodeError, TypeError):
        return []


def save_custom_games(items: list[GameEntry]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CUSTOM_GAMES_FILE.write_text(
        json.dumps([asdict(x) for x in items], indent=2),
        encoding="utf-8",
    )


def add_custom_game(name: str, command: str, workdir: str = "") -> GameEntry:
    items = load_custom_games()
    entry = GameEntry(name=name.strip(), source="Custom", command=command.strip(), workdir=workdir.strip())
    items.append(entry)
    save_custom_games(items)
    return entry


def remove_custom_game(name: str, command: str) -> None:
    items = [g for g in load_custom_games() if not (g.name == name and g.command == command)]
    save_custom_games(items)


def discover_all_games() -> list[GameEntry]:
    all_games: list[GameEntry] = []
    all_games.extend(load_custom_games())
    all_games.extend(_scan_steam())
    all_games.extend(_scan_heroic())
    all_games.extend(_scan_desktop_games())
    return all_games


def launch_game(entry: GameEntry, use_gamemode: bool = True) -> tuple[bool, str]:
    try:
        argv = shlex.split(entry.command)
        if not argv:
            return False, "Empty launch command"
        if use_gamemode and shutil.which("gamemoderun") and argv[0] not in ("steam", "xdg-open"):
            argv = ["gamemoderun", *argv]
        cwd = entry.workdir if entry.workdir and Path(entry.workdir).exists() else None
        subprocess.Popen(
            argv,
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=os.environ.copy(),
        )
        return True, f"Launched {entry.name}"
    except (OSError, ValueError) as exc:
        return False, str(exc)
