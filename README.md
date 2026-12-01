# OMEN Gaming Hub (Linux)

A native **GTK4 + Libadwaita** Linux port of HP OMEN Gaming Hub designed for HP OMEN and Victus laptops (verified on **HP Victus 15-fb0xxx** / Ubuntu 26.04), without ads, deals, or bloat.

## Features
- **One-Click Fan Boost**: Toggle `hp_wmi` fan control between **Auto (EC Curve)** and **Max Fan Speed (100%)** with an automatic BIOS watchdog keep-alive.
- **Performance Control**: Switch HP WMI thermal profiles (**Eco / Quiet**, **Cool**, **Balanced**, **Performance**), **CPU Turbo Boost**, and **AMD P-State EPP**.
- **System Vitals**: Live telemetry and sparkline charts for CPU load/temp/clock, NVIDIA dGPU (`nvidia-smi`), AMD iGPU (`amdgpu`), Fan 1 & Fan 2 RPM, RAM, NVMe temp, and Battery.
- **System Optimizer**: One-click Game Boost, Linux page-cache flush, GameMode integration, and process priority (`renice`) / termination controls.
- **Network Booster**: Live RX/TX Mbps throughput chart, adapter stats, active connections, and ping latency tester.
- **My Games**: Auto-detects Steam, Heroic, and `.desktop` games + custom games, with optional Performance Mode, Max Fan, and `gamemoderun` on launch.

## Quick Install

### Option 1: Ubuntu / Debian (`.deb` from Releases)
```bash
curl -fsSL https://github.com/nadeem9986/omen-hub-linux/releases/latest/download/omen-gaming-hub_1.0.0_all.deb -o /tmp/omen-hub.deb && sudo apt install -y /tmp/omen-hub.deb && rm -f /tmp/omen-hub.deb
```

### Option 2: Any Linux Distro (`git clone`)
Install GTK4 + Libadwaita Python bindings and `polkit`:
- **Ubuntu/Debian:** `sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 polkitd pkexec`
- **Fedora:** `sudo dnf install python3-gobject gtk4 libadwaita polkit`
- **Arch:** `sudo pacman -S python-gobject gtk4 libadwaita polkit`

Then install system-wide in one command:
```bash
git clone --depth 1 https://github.com/nadeem9986/omen-hub-linux.git /tmp/omen-hub && sudo /tmp/omen-hub/install.sh --system && rm -rf /tmp/omen-hub
```

## Launch
Open **OMEN Gaming Hub** from your desktop application menu or run:
```bash
omen-gaming-hub
```

## Build `.deb` Package Locally
```bash
./build_deb.sh
```
