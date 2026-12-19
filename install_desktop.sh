#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
DESKTOP_FILE="${DESKTOP_DIR}/ssh-tunnel-manager.desktop"

mkdir -p "${DESKTOP_DIR}"
chmod +x "${APP_DIR}/run.py"

cat > "${DESKTOP_FILE}" <<EOF
[Desktop Entry]
Type=Application
Name=SSH Tunnel Manager
Name[zh_CN]=SSH 隧道管理器
GenericName=SSH Tunnel Manager
Comment=MobaXterm-style SSH port forwarding and SOCKS5 tunnel manager
Comment[zh_CN]=MobaXterm 风格 SSH 端口转发与 SOCKS5 隧道管理器
Exec=/usr/bin/python3 ${APP_DIR}/run.py
Icon=${APP_DIR}/assets/ssh-tunnel-manager.svg
Terminal=false
Categories=Network;Utility;
Keywords=ssh;tunnel;port;forward;socks5;
StartupNotify=true
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "${DESKTOP_DIR}" || true
fi

echo "Installed: ${DESKTOP_FILE}"
