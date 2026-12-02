# OMEN Gaming Hub (Linux)

A native **GTK4 + Libadwaita** Linux port of HP OMEN Gaming Hub designed for HP OMEN and Victus laptops (verified on **HP Victus 15-fb0xxx** / Ubuntu 26.04), without ads, deals, or bloat.

## Features
- **One-Click Fan Boost & Gradual Spin-Down**: Toggle `hp_wmi` fan control between **Auto (EC Curve)** and **Max Fan Speed (100%)** with BIOS watchdog keep-alive and smooth ~9s spin-down.
- **Performance Control**: Switch HP WMI thermal profiles (**Eco / Quiet**, **Cool**, **Balanced**, **Performance**), **CPU Turbo Boost**, and **AMD P-State EPP**.
- **System Vitals**: Live telemetry and sparkline charts for CPU temp/load/clocks, **per-core & SMT thread Active/Idle monitor** (`★ PrefCore`), NVIDIA dGPU (`nvidia-smi`), AMD iGPU (`amdgpu`), Fan 1 & Fan 2 RPM, RAM, NVMe temp, and Battery.
- **OMEN Keyboard Shortcut**: Auto-binds HP WMI `Launch2` / `Launch1` (plus interactive key detector in **Hardware & Setup**) to launch or focus the app.
- **System-Synced Theme & Responsive UI**: Automatically syncs Light/Dark mode with Ubuntu, supports Left (macOS traffic-light) or Right window controls, and reflows cleanly across window sizes.
- **System Optimizer, Network Booster & My Games**: One-click Game Boost, GameMode integration, process priority controls, live RX/TX Mbps & ping tester, and boosted Steam/Heroic/Custom game launcher.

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

## Build `.deb` Package & Run Tests
```bash
./build_deb.sh
python3 -m unittest discover -s tests -v
```
