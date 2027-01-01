#!/bin/sh
# Run locally as root on Debian 13. Existing site policy and passwords survive upgrades.
set -eu
cd "$(dirname "$0")/.."
[ "$(id -u)" = 0 ] || { echo "Run with sudo" >&2; exit 1; }

export DEBIAN_FRONTEND=noninteractive
apt-get update
set --
for pkg in chromium-l10n papirus-icon-theme gnome-themes-extra thunar geany chromium-sandbox; do
  if apt-cache show "$pkg" >/dev/null 2>&1; then
    set -- "$@" "$pkg"
  fi
done
apt-get install -y --no-install-recommends \
  labwc wayvnc waybar wlr-randr foot fuzzel btop htop wl-clipboard dbus-daemon \
  chromium pcmanfm mousepad adwaita-icon-theme locales fonts-noto-cjk xdg-utils \
  libgl1-mesa-dri libegl-mesa0 swaybg fonts-font-awesome \
  python3 openssl openssh-client iproute2 nftables util-linux diffutils \
  "$@"

# Keep unrelated locales and comments, including on images with a minimal locale.gen.
python3 - /etc/locale.gen <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
wanted = ("zh_CN.UTF-8 UTF-8", "en_US.UTF-8 UTF-8")
lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
lines = [line for line in lines if " ".join(line.lstrip("# \t").split()) not in wanted]
path.write_bytes(("\n".join([*lines, *wanted]) + "\n").encode("utf-8"))
PY
locale-gen

if ! id linux >/dev/null 2>&1; then
  useradd -m -U -s /bin/bash linux
fi
getent group linux >/dev/null
nft -c -f /etc/nftables.conf
# Checking syntax does not guarantee filtering. Default to loopback on new installs.
if [ ! -e /etc/default/munch-desktop ]; then
  printf '%s\n' 'MUNCH_DESKTOP_ADDRESS=127.0.0.1' > /etc/default/munch-desktop
fi

install -d -m 0750 -o root -g linux /etc/munch-desktop
python3 scripts/inject_remote_desktop.py --inject-overlay /
systemctl daemon-reload
systemctl enable munch-desktop.service
systemctl restart munch-desktop.service
/usr/local/bin/munch-desktop-ctl status
