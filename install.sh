#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYS_DIR="/opt/omen-gaming-hub"
RULE_PATH="/etc/polkit-1/rules.d/50-omen-hub.rules"

write_polkit_rule() {
    local ctl_path="$1"
    cat > "$RULE_PATH" <<EOF
polkit.addRule(function(action, subject) {
    if (action.id == "org.freedesktop.policykit.exec" &&
        action.lookup("program") == "/usr/bin/python3" &&
        action.lookup("command_line").indexOf("$ctl_path") !== -1 &&
        subject.local && subject.active &&
        (subject.isInGroup("sudo") || subject.isInGroup("wheel") || subject.isInGroup("adm"))) {
        return polkit.Result.YES;
    }
});
EOF
    chmod 0644 "$RULE_PATH"
    echo "Installed Polkit rule at $RULE_PATH (target: $ctl_path)"
}

install_system() {
    if [[ "$(id -u)" -ne 0 ]]; then
        echo "System install requires root: sudo $0 --system" >&2
        exit 1
    fi

    rm -rf "$SYS_DIR"
    mkdir -p "$SYS_DIR/omen_hub" /usr/share/icons/hicolor/scalable/apps
    cp "$APP_DIR/main.py" "$APP_DIR/omen_ctl.py" "$APP_DIR/omen-icon.svg" "$APP_DIR/install.sh" "$SYS_DIR/"
    cp -r "$APP_DIR/omen_hub/." "$SYS_DIR/omen_hub/"
    find "$SYS_DIR" -name "__pycache__" -type d -exec rm -rf {} +
    chmod +x "$SYS_DIR/main.py" "$SYS_DIR/omen_ctl.py" "$SYS_DIR/install.sh"

    cat > /usr/bin/omen-gaming-hub <<EOF
#!/usr/bin/env bash
exec /usr/bin/python3 "$SYS_DIR/main.py" "\$@"
EOF
    chmod 0755 /usr/bin/omen-gaming-hub

    cp "$APP_DIR/omen-icon.svg" /usr/share/icons/hicolor/scalable/apps/omen-gaming-hub.svg

    cat > /usr/share/applications/omen-gaming-hub.desktop <<EOF
[Desktop Entry]
Type=Application
Name=OMEN Gaming Hub
Comment=HP OMEN / Victus Performance, Fan Control, Vitals & Game Booster
Exec=/usr/bin/omen-gaming-hub
Icon=omen-gaming-hub
Terminal=false
Categories=System;Utility;Game;
StartupWMClass=com.hp.OmenGamingHubLinux
EOF
    chmod 0644 /usr/share/applications/omen-gaming-hub.desktop
    write_polkit_rule "$SYS_DIR/omen_ctl.py"
    echo "Installed system-wide to $SYS_DIR. Launch with: omen-gaming-hub"
}

uninstall_system() {
    if [[ "$(id -u)" -ne 0 ]]; then
        echo "Uninstall requires root: sudo $0 --uninstall" >&2
        exit 1
    fi
    rm -rf "$SYS_DIR" /usr/bin/omen-gaming-hub /usr/share/applications/omen-gaming-hub.desktop \
        /usr/share/icons/hicolor/scalable/apps/omen-gaming-hub.svg "$RULE_PATH"
    echo "Uninstalled system-wide OMEN Gaming Hub."
}

case "${1:-}" in
    --system)
        install_system
        exit 0
        ;;
    --uninstall)
        uninstall_system
        exit 0
        ;;
    --polkit-only)
        if [[ "$(id -u)" -ne 0 ]]; then
            echo "Polkit installation requires root: sudo $0 --polkit-only" >&2
            exit 1
        fi
        write_polkit_rule "$APP_DIR/omen_ctl.py"
        exit 0
        ;;
esac

TARGET_HOME="${HOME}"
if [[ -n "${SUDO_USER:-}" ]]; then
    TARGET_HOME="$(getent passwd "$SUDO_USER" | cut -d: -f6)"
fi

mkdir -p "$TARGET_HOME/.local/share/applications" "$TARGET_HOME/.local/bin"

cat > "$TARGET_HOME/.local/bin/omen-gaming-hub" <<EOF
#!/usr/bin/env bash
exec /usr/bin/python3 "$APP_DIR/main.py" "\$@"
EOF
chmod +x "$TARGET_HOME/.local/bin/omen-gaming-hub" "$APP_DIR/main.py" "$APP_DIR/omen_ctl.py"

cat > "$TARGET_HOME/.local/share/applications/omen-gaming-hub.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=OMEN Gaming Hub
Comment=HP OMEN / Victus Performance, Fan Control, Vitals & Game Booster
Exec=$TARGET_HOME/.local/bin/omen-gaming-hub
Icon=$APP_DIR/omen-icon.svg
Terminal=false
Categories=System;Utility;Game;
StartupWMClass=com.hp.OmenGamingHubLinux
EOF

if [[ -n "${SUDO_USER:-}" ]]; then
    chown "$SUDO_USER:$SUDO_USER" "$TARGET_HOME/.local/bin/omen-gaming-hub" "$TARGET_HOME/.local/share/applications/omen-gaming-hub.desktop"
fi

if [[ "$(id -u)" -eq 0 ]]; then
    write_polkit_rule "$APP_DIR/omen_ctl.py"
else
    echo "User launcher installed to $TARGET_HOME/.local/share/applications/omen-gaming-hub.desktop"
    echo "Tip: Run 'sudo $0 --system' for system-wide install, or 'sudo $0 --polkit-only' for passwordless controls."
fi
