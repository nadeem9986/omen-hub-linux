#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="1.0.0"
PKG_NAME="omen-gaming-hub"
BUILD_ROOT="$APP_DIR/.deb_build/${PKG_NAME}_${VERSION}_all"
OUT_DIR="$APP_DIR/dist"
OUT_DEB="$OUT_DIR/${PKG_NAME}_${VERSION}_all.deb"

rm -rf "$APP_DIR/.deb_build"
mkdir -p \
    "$BUILD_ROOT/DEBIAN" \
    "$BUILD_ROOT/opt/omen-gaming-hub/omen_hub" \
    "$BUILD_ROOT/usr/bin" \
    "$BUILD_ROOT/usr/share/applications" \
    "$BUILD_ROOT/usr/share/icons/hicolor/scalable/apps" \
    "$BUILD_ROOT/etc/polkit-1/rules.d" \
    "$OUT_DIR"

cp "$APP_DIR/main.py" "$APP_DIR/omen_ctl.py" "$APP_DIR/omen-icon.svg" "$APP_DIR/install.sh" "$BUILD_ROOT/opt/omen-gaming-hub/"
cp -r "$APP_DIR/omen_hub/." "$BUILD_ROOT/opt/omen-gaming-hub/omen_hub/"
find "$BUILD_ROOT" -name "__pycache__" -type d -exec rm -rf {} +
chmod 0755 "$BUILD_ROOT/opt/omen-gaming-hub/main.py" "$BUILD_ROOT/opt/omen-gaming-hub/omen_ctl.py" "$BUILD_ROOT/opt/omen-gaming-hub/install.sh"

cat > "$BUILD_ROOT/usr/bin/omen-gaming-hub" <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 /opt/omen-gaming-hub/main.py "$@"
EOF
chmod 0755 "$BUILD_ROOT/usr/bin/omen-gaming-hub"

cp "$APP_DIR/omen-icon.svg" "$BUILD_ROOT/usr/share/icons/hicolor/scalable/apps/omen-gaming-hub.svg"

cat > "$BUILD_ROOT/usr/share/applications/omen-gaming-hub.desktop" <<'EOF'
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
chmod 0644 "$BUILD_ROOT/usr/share/applications/omen-gaming-hub.desktop"

cat > "$BUILD_ROOT/etc/polkit-1/rules.d/50-omen-hub.rules" <<'EOF'
polkit.addRule(function(action, subject) {
    if (action.id == "org.freedesktop.policykit.exec" &&
        action.lookup("program") == "/usr/bin/python3" &&
        action.lookup("command_line").indexOf("/opt/omen-gaming-hub/omen_ctl.py") !== -1 &&
        subject.local && subject.active &&
        (subject.isInGroup("sudo") || subject.isInGroup("wheel") || subject.isInGroup("adm"))) {
        return polkit.Result.YES;
    }
});
EOF
chmod 0644 "$BUILD_ROOT/etc/polkit-1/rules.d/50-omen-hub.rules"

cat > "$BUILD_ROOT/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: all
Maintainer: HP Victus/OMEN Linux Port <noreply@localhost>
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1, polkitd | policykit-1, pkexec
Recommends: gamemode, power-profiles-daemon
Description: Native Linux GTK4 port of HP OMEN Gaming Hub
 Provides HP WMI thermal profile switching (Quiet, Cool, Balanced, Performance),
 one-click Max Fan Boost, live CPU/GPU/RAM/Fan/NVMe vitals, system optimizer,
 network throughput & ping monitor, and boosted game launcher.
EOF

dpkg-deb --build --root-owner-group "$BUILD_ROOT" "$OUT_DEB"
rm -rf "$APP_DIR/.deb_build"
echo "Built: $OUT_DEB"
