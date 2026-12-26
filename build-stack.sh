#!/bin/sh
# Build INDI, the ZWO and QHY drivers and PHD2 at the releases in versions.env, with our patches.
# Run as root on the Pi after install.sh. Builds in a Debian Trixie arm64 container; not yet run on a Pi.
set -eu
[ "$(id -u)" = 0 ] || { echo "Run with sudo" >&2; exit 1; }
src="$(cd "$(dirname "$0")" && pwd)"
. "$src/versions.env"

apt-get install -y git cmake build-essential pkg-config gettext zlib1g-dev libev-dev \
    libcfitsio-dev libnova-dev libusb-1.0-0-dev libcurl4-openssl-dev libgsl-dev libjpeg-dev \
    libfftw3-dev librtlsdr-dev libtheora-dev libogg-dev libeigen3-dev libopencv-dev \
    libwxgtk3.2-dev wx-common libx11-dev libgtk-3-dev libudev-dev nlohmann-json3-dev fxload

work="${WORK:-/var/tmp/cosmostro-build}"
rm -rf "$work"
mkdir -p "$work"

fetch() {  # name url tag
    git clone --depth 1 --branch "$3" "$2" "$work/$1"
    for patch in "$src/patches/$1"/*.patch; do
        [ -e "$patch" ] || continue
        git -C "$work/$1" apply "$patch"  # a patch that no longer fits stops the build
    done
}

build() {  # source-dir build-name [cmake options]
    dir="$1"; name="$2"; shift 2
    cmake -S "$dir" -B "$work/build-$name" -DCMAKE_INSTALL_PREFIX=/usr \
        -DCMAKE_BUILD_TYPE=Release "$@"
    cmake --build "$work/build-$name" -j"${JOBS:-$(nproc)}"
    cmake --install "$work/build-$name"
}

fetch indi https://github.com/indilib/indi.git "$INDI_TAG"
build "$work/indi" indi

fetch indi-3rdparty https://github.com/indilib/indi-3rdparty.git "$THIRDPARTY_TAG"
build "$work/indi-3rdparty/libasi" libasi
build "$work/indi-3rdparty/indi-asi" indi-asi
install -D -m 644 "$work/indi-3rdparty/libasi/license.txt" /usr/share/doc/libasi/license.txt

# QHY (guide camera). Its library is QHY's closed binary; it also installs firmware and udev rules.
build "$work/indi-3rdparty/libqhy" libqhy
build "$work/indi-3rdparty/indi-qhy" indi-qhy

fetch phd2 https://github.com/OpenPHDGuiding/phd2.git "$PHD2_TAG"
build "$work/phd2" phd2 -DUSE_SYSTEM_LIBINDI=ON -DOPENSOURCE_ONLY=ON

sync
udevadm control --reload-rules
systemctl restart cosmostro-indi cosmostro-guider cosmostro
echo "Built. Now run: python3 -m unittest tests.test_real_indi"
