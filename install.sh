#!/bin/sh
# Install onto Raspberry Pi OS Lite or Debian (Trixie, 64-bit Arm or x86). Run as root, from this
# folder. See INSTALL.md.
# Usage: ./install.sh [wifi-country-code]
# STACK_FILE=/path/to/cosmostro-stack-N.tar.gz uses a bundle you already have instead of downloading.
set -eu

[ "$(id -u)" = 0 ] || { echo "Run with sudo" >&2; exit 1; }
country="${1:-}"
# Running this again updates the software: it must not undo what has been set on the page.
fresh=1; [ -e /var/lib/cosmostro/state.json ] && fresh=
src="$(cd "$(dirname "$0")" && pwd)"
# Addresses and checksums: cosmostro/downloads.yaml, changed by /etc/cosmostro/downloads.yaml.
cfg() { python3 -B "$src/cosmostro/config.py" "$1"; }

pi=; if grep -qs "Raspberry Pi" /proc/device-tree/model; then pi=1; fi
case "$(uname -m)" in
    aarch64) arch=; cpu_name=arm64 ;;
    x86_64) arch=-amd64; cpu_name=amd64 ;;
    *) echo "Needs a 64-bit Arm or x86 system" >&2; exit 1 ;;
esac
. /etc/os-release
[ "$VERSION_CODENAME" = trixie ] || { echo "Needs Trixie, not $VERSION_CODENAME" >&2; exit 1; }
{ command -v curl && command -v python3; } >/dev/null || { apt-get update; apt-get install -y curl ca-certificates python3; }
version="$(cfg stack.version)"
sum="$(cfg "stack.sha256.$cpu_name")"

# INDI, the camera drivers and PHD2: the OS ones are too old. Fetched and checked before anything changes.
name="cosmostro-stack-$version$arch.tar.gz"
if [ -n "${STACK_FILE:-}" ]; then
    stack="$STACK_FILE"
else
    stack="/var/tmp/$name"
    url="$(cfg stack.url | sed "s/{version}/$version/g; s/{name}/$name/g")"
    curl -fL --retry 3 -o "$stack" "$url"
fi
echo "$sum  $stack" | sha256sum -c --quiet - \
    || { echo "$stack is not the bundle this version expects. Nothing was installed." >&2; exit 1; }

# Tailscale's own package source, for remote access.
key="$(cfg tailscale.key | sed "s/{codename}/$VERSION_CODENAME/g")"
list="$(cfg tailscale.list | sed "s/{codename}/$VERSION_CODENAME/g")"
curl -fsSL "$key" -o /usr/share/keyrings/tailscale-archive-keyring.gpg
curl -fsSL "$list" -o /etc/apt/sources.list.d/tailscale.list
apt-get update
apt-get install -y network-manager dnsmasq-base radvd nftables iw avahi-daemon libcfitsio-bin \
    openssl tailscale python3 \
    xvfb xauth gcc libc6-dev libcfitsio10t64
if [ -n "$pi" ]; then
    apt-get install -y python3-gpiozero python3-lgpio raspi-config
else  # what Raspberry Pi OS has already and a plain Debian may not
    apt-get install -y wpasupplicant wireless-regdb rfkill locales sudo openssh-server iproute2 \
        systemd-timesyncd
fi
# The bundle, and the OS libraries it was built against.
tar -xzf "$stack" -C / usr/share/doc/cosmostro-stack/packages.txt
apt-get install -y $(cat /usr/share/doc/cosmostro-stack/packages.txt)
tar -xzf "$stack" -C / --no-overwrite-dir
ldconfig
udevadm control --reload-rules

id astro >/dev/null 2>&1 || useradd --create-home --shell /bin/bash astro
usermod -aG plugdev,dialout astro  # cameras and serial mounts

install -d /opt/cosmostro/cosmostro/static
install -m 644 "$src"/cosmostro/*.py "$src"/cosmostro/*.yaml /opt/cosmostro/cosmostro/
install -m 644 "$src"/cosmostro/static/* /opt/cosmostro/cosmostro/static/
install -m 644 "$src"/cosmostro.service "$src"/cosmostro-guider.service \
    "$src"/cosmostro-indi.service /etc/systemd/system/

# Cosmostro Alpaca Server, an INDI driver. Its pixel loop is compiled here, for this processor.
install -d /opt/cosmostro/cosmostro/alpaca
install -m 644 "$src"/cosmostro/alpaca/*.py "$src"/cosmostro/alpaca/_pixels.c /opt/cosmostro/cosmostro/alpaca/
cpu=; if [ -n "$pi" ]; then cpu=-mcpu=cortex-a72; fi
gcc -O3 $cpu -shared -fPIC -o /opt/cosmostro/cosmostro/alpaca/_pixels.so \
    /opt/cosmostro/cosmostro/alpaca/_pixels.c
install -m 755 "$src"/alpaca-driver/indi_cosmostro_alpaca /usr/bin/
install -m 644 "$src"/alpaca-driver/indi_cosmostro_alpaca.xml /usr/share/indi/


# Camera and focuser simulators: in the list of drivers, to try focusing with no telescope.
install -m 755 "$src"/simulator-drivers/indi_cosmostro_ccd "$src"/simulator-drivers/indi_cosmostro_focus /usr/bin/
install -m 644 "$src"/simulator-drivers/indi_cosmostro_simulator.xml /usr/share/indi/

# The compression relay: in the list of drivers, but not running until it is added.
install -m 755 "$src"/cosmostro/indiproxy.py /usr/bin/indi_zrelay
install -m 644 "$src"/relay-package/indi_zrelay.xml /usr/share/indi/

# Logs that survive a restart, to find out why it happened.
install -D -m 644 "$src"/journald-cosmostro.conf /etc/systemd/journald.conf.d/90-cosmostro.conf
systemctl restart systemd-journald

# Cable and Wi-Fi may be on the same network: each must answer only for its own address.
printf 'net.ipv4.conf.all.arp_ignore=1\nnet.ipv4.conf.all.arp_announce=2\n' \
    > /etc/sysctl.d/90-cosmostro-arp.conf

if [ -n "$country" ] || [ -n "$fresh" ]; then
    if [ -n "$pi" ]; then
        raspi-config nonint do_wifi_country "${country:-US}"
    else
        echo "options cfg80211 ieee80211_regdom=${country:-US}" > /etc/modprobe.d/cosmostro-regdom.conf
    fi
fi
if [ -n "$fresh" ]; then
    if [ -n "$pi" ]; then
        raspi-config nonint do_hostname cosmostro
    else
        sed -i '/^127\.0\.1\.1/d' /etc/hosts
        printf '127.0.1.1\tcosmostro\n' >> /etc/hosts
    fi
    hostnamectl set-hostname cosmostro
fi
# Debian's installer sets the network up in a file that NetworkManager leaves alone.
if [ -z "$pi" ] && [ -n "$fresh" ] && [ -f /etc/network/interfaces ]; then
    cp -n /etc/network/interfaces /etc/network/interfaces.before-cosmostro
    printf 'auto lo\niface lo inet loopback\n' > /etc/network/interfaces
fi

# Only cosmostro decides which Wi-Fi to join. Existing profiles are kept, not auto-joined.
nmcli -t -f UUID,TYPE connection show | while IFS=: read -r uuid type; do
    if [ "$type" = 802-11-wireless ]; then
        nmcli connection modify "$uuid" connection.autoconnect no
    fi
done

# cosmostro starts radvd itself, only while it is serving clients.
systemctl disable --now radvd || true
[ -z "$fresh" ] || systemctl disable --now tailscaled  # until someone presses Connect on the page
# SSH is off on a new appliance; the page has the switch. Stops at the next boot, not now.
[ -z "$fresh" ] || systemctl disable ssh ssh.socket || true
systemctl daemon-reload
systemctl enable cosmostro cosmostro-guider cosmostro-indi

sync  # a power cut right after installing must not leave empty files

if [ -n "$fresh" ]; then
    echo "Installed. Now run: sudo reboot"
    if ls -d /sys/class/net/*/wireless >/dev/null 2>&1; then
        echo "Wi-Fi then becomes the hotspot 'cosmostro' (password 'cosmostro'), and SSH is switched off."
        echo "Join the hotspot and open https://192.168.4.1/ (admin/admin)."
    else
        echo "SSH is then switched off. There is no Wi-Fi adapter, so there is no hotspot:"
        echo "open https://cosmostro.local/ from the same network (admin/admin)."
    fi
else
    echo "Updated. Now run: sudo reboot"
fi
