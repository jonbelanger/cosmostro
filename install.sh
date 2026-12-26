#!/bin/sh
# Install onto Raspberry Pi OS (Trixie, 64-bit). Run as root, from this folder.
# Usage: ./install.sh [wifi-country-code]
set -eu

[ "$(id -u)" = 0 ] || { echo "Run with sudo" >&2; exit 1; }
country="${1:-US}"
src="$(cd "$(dirname "$0")" && pwd)"

# Tailscale's own package source, for remote access.
. /etc/os-release
curl -fsSL "https://pkgs.tailscale.com/stable/debian/$VERSION_CODENAME.noarmor.gpg" \
    -o /usr/share/keyrings/tailscale-archive-keyring.gpg
curl -fsSL "https://pkgs.tailscale.com/stable/debian/$VERSION_CODENAME.tailscale-keyring.list" \
    -o /etc/apt/sources.list.d/tailscale.list
apt-get update
apt-get install -y network-manager dnsmasq-base radvd nftables iw avahi-daemon libcfitsio-bin \
    openssl tailscale python3 python3-gpiozero python3-lgpio raspi-config \
    xvfb xauth gcc libc6-dev libcfitsio10t64
# INDI, the camera driver and PHD2 are built by build-stack.sh: the OS ones are too old.

id astro >/dev/null 2>&1 || useradd --create-home --shell /bin/bash astro
usermod -aG plugdev,dialout astro  # cameras and serial mounts

install -d /opt/cosmostro/cosmostro/static
install -m 644 "$src"/cosmostro/*.py /opt/cosmostro/cosmostro/
install -m 644 "$src"/cosmostro/static/* /opt/cosmostro/cosmostro/static/
install -m 644 "$src"/cosmostro.service "$src"/cosmostro-guider.service \
    "$src"/cosmostro-indi.service /etc/systemd/system/

# Cosmostro Alpaca Server, an INDI driver. Its pixel loop is compiled here, for this processor.
install -d /opt/cosmostro/cosmostro/alpaca
install -m 644 "$src"/cosmostro/alpaca/*.py "$src"/cosmostro/alpaca/_pixels.c /opt/cosmostro/cosmostro/alpaca/
gcc -O3 -mcpu=cortex-a72 -shared -fPIC -o /opt/cosmostro/cosmostro/alpaca/_pixels.so \
    /opt/cosmostro/cosmostro/alpaca/_pixels.c
install -m 755 "$src"/alpaca-driver/indi_cosmostro_alpaca /usr/bin/
install -m 644 "$src"/alpaca-driver/indi_cosmostro_alpaca.xml /usr/share/indi/


# The compression relay: in the list of drivers, but not running until it is added.
install -m 755 "$src"/cosmostro/indiproxy.py /usr/bin/indi_zrelay
install -m 644 "$src"/relay-package/indi_zrelay.xml /usr/share/indi/

# Cable and Wi-Fi may be on the same network: each must answer only for its own address.
printf 'net.ipv4.conf.all.arp_ignore=1\nnet.ipv4.conf.all.arp_announce=2\n' \
    > /etc/sysctl.d/90-cosmostro-arp.conf

raspi-config nonint do_wifi_country "$country"
raspi-config nonint do_hostname cosmostro
hostnamectl set-hostname cosmostro

# Only cosmostro decides which Wi-Fi to join. Existing profiles are kept, not auto-joined.
nmcli -t -f UUID,TYPE connection show | while IFS=: read -r uuid type; do
    if [ "$type" = 802-11-wireless ]; then
        nmcli connection modify "$uuid" connection.autoconnect no
    fi
done

# cosmostro starts radvd itself, only while it is serving clients.
systemctl disable --now radvd || true
systemctl disable --now tailscaled  # until someone presses Connect on the page
# SSH is off on a new appliance; the page has the switch. Stops at the next boot, not now.
[ -e /var/lib/cosmostro/state.json ] || systemctl disable ssh ssh.socket || true
systemctl daemon-reload
systemctl enable cosmostro cosmostro-guider cosmostro-indi

sync  # a power cut right after installing must not leave empty files

echo "Installed. Run ./build-stack.sh next, then reboot. Wi-Fi will become the hotspot 'cosmostro',"
echo "so an SSH session over Wi-Fi will drop. Log in at http://192.168.4.1/ (admin/admin)."
