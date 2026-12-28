#!/bin/sh
# Make the bundle install.sh downloads: INDI, the ZWO and QHY drivers and PHD2, at the releases in
# versions.env, with our patches. For whoever publishes a release; users do not need this.
#
#   ./build-stack.sh             for 64-bit Arm (Raspberry Pi), on any computer with Docker
#   ARCH=amd64 ./build-stack.sh  for 64-bit Intel and AMD; also writes cosmostro/vendorfiles_amd64.py
#
# Writes to dist/:
#   cosmostro-stack-N.tar.gz          the programs, their licenses and the list of OS packages they need
#   cosmostro-stack-N-source.tar.gz   the source they were built from, patches applied
# and records the bundle's checksum in versions.env.
# QHY's and ZWO's libraries and firmware are left out of both: each appliance downloads them when asked.
set -eu
src="$(cd "$(dirname "$0")" && pwd)"
. "$src/versions.env"
arch="${ARCH:-arm64}"
case "$arch" in
    arm64) name="cosmostro-stack-$STACK_VERSION"; checksum=STACK_SHA256 ;;
    amd64) name="cosmostro-stack-$STACK_VERSION-amd64"; checksum=STACK_SHA256_AMD64 ;;
    *) echo "ARCH is arm64 or amd64" >&2; exit 1 ;;
esac

if [ "${1:-}" != --inside ]; then
    mkdir -p "$src/dist"
    docker run --rm --platform "linux/$arch" -e "ARCH=$arch" -v "$src:/src:ro" -v "$src/dist:/out" \
        debian:trixie /src/build-stack.sh --inside
    sum="$( (cd "$src/dist" && shasum -a 256 "$name.tar.gz" 2>/dev/null || sha256sum "$name.tar.gz") | cut -d' ' -f1)"
    sed "s/^$checksum=.*/$checksum=$sum/" "$src/versions.env" > "$src/dist/versions.env.new"
    cat "$src/dist/versions.env.new" > "$src/versions.env"
    rm "$src/dist/versions.env.new"
    if [ "$arch" = amd64 ]; then cp "$src/dist/vendorfiles_amd64.py" "$src/cosmostro/"; fi
    echo "dist/$name.tar.gz  $sum"
    echo "dist/$name-source.tar.gz"
    exit 0
fi

# ---- in the container ----------------------------------------------------------------------------
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q ca-certificates git cmake build-essential pkg-config gettext zlib1g-dev \
    libev-dev libcfitsio-dev libnova-dev libusb-1.0-0-dev libcurl4-openssl-dev libgsl-dev libjpeg-dev \
    libfftw3-dev librtlsdr-dev libtheora-dev libogg-dev libeigen3-dev libopencv-dev \
    libwxgtk3.2-dev wx-common libx11-dev libgtk-3-dev libudev-dev nlohmann-json3-dev fxload python3

work=/var/tmp/cosmostro-build
mkdir -p "$work"

fetch() {  # name url tag
    git clone -q --depth 1 --branch "$3" "$2" "$work/$1"
    for patch in "$src/patches/$1"/*.patch; do
        [ -e "$patch" ] || continue
        echo "patch $1: $(basename "$patch")"
        git -C "$work/$1" apply "$patch"  # a patch that no longer fits stops the build
    done
}

# INDI makes every warning an error, and on x86 GCC 14 warns wrongly about one of its drivers.
relax=; if [ "$arch" = amd64 ]; then relax=-DFIX_WARNINGS=OFF; fi

build() {  # source-dir build-name [cmake options]
    dir="$1"; build_name="$2"; shift 2
    cmake -S "$dir" -B "$work/build-$build_name" -DCMAKE_INSTALL_PREFIX=/usr \
        -DCMAKE_BUILD_TYPE=Release $relax "$@"
    cmake --build "$work/build-$build_name" -j"$(nproc)"
    cmake --install "$work/build-$build_name"
}

fetch indi https://github.com/indilib/indi.git "$INDI_TAG"
build "$work/indi" indi
fetch indi-3rdparty https://github.com/indilib/indi-3rdparty.git "$THIRDPARTY_TAG"
third="$work/indi-3rdparty"
build "$third/libasi" libasi    # needed to build against; not put in the bundle
build "$third/indi-asi" indi-asi
build "$third/libqhy" libqhy    # likewise
build "$third/indi-qhy" indi-qhy
if [ "$arch" = amd64 ]; then  # which of the makers' files a PC downloads
    python3 "$src/make-vendor-list.py" "$third" "$work" "$THIRDPARTY_TAG" /out/vendorfiles_amd64.py
fi
fetch phd2 https://github.com/OpenPHDGuiding/phd2.git "$PHD2_TAG"
build "$work/phd2" phd2 -DUSE_SYSTEM_LIBINDI=ON -DOPENSOURCE_ONLY=ON

cd "$work"
# What to ship: everything installed, less the makers' own files, what only compiling needs and test programs.
for f in build-indi build-indi-asi build-indi-qhy build-phd2; do
    cat "$f/install_manifest.txt"; echo
done | grep . | grep -vE '/include/|\.a$|/qhy_[a-z_]*(test|bench)$' | sort -u > installed
cat build-libasi/install_manifest.txt build-libqhy/install_manifest.txt | sed '/^$/d' | sort -u > vendor
comm -23 installed vendor > files

# Licenses, what was built, and the patches: they travel with the programs.
doc=/usr/share/doc/cosmostro-stack
mkdir -p "$doc"
for tree in indi indi-3rdparty indi-3rdparty/indi-asi indi-3rdparty/indi-qhy phd2; do
    mkdir -p "$doc/licences/$tree"
    find "$tree" -maxdepth 1 -type f \( -iname 'COPYING*' -o -iname 'LICENSE*' -o -iname 'COPYRIGHT*' \
        -o -iname 'AUTHORS*' \) -exec cp {} "$doc/licences/$tree/" \;
done
cp "$src/THIRD_PARTY_NOTICES.md" "$src/NOTICE" "$doc/"
mkdir -p "$doc/patches"
cp -r "$src/patches/indi" "$src/patches/indi-3rdparty" "$src/patches/phd2" "$src/patches/README.md" "$doc/patches/"
{
    echo "cosmostro stack $STACK_VERSION"
    for tree in indi indi-3rdparty phd2; do
        echo "$tree $(git -C "$tree" describe --tags --always) $(git -C "$tree" rev-parse HEAD)"
    done
    echo "Source, with the patches applied: $name-source.tar.gz, beside this bundle in the same release."
} > "$doc/MANIFEST"

# The OS packages whose libraries these programs load.
while read -r f; do
    if [ -f "$f" ] && [ "$(head -c4 "$f" | tail -c3)" = ELF ]; then ldd "$f" | awk '/=> \//{print $3}'; fi
done < files | sort -u > libs
: > packages
while read -r lib; do
    real="$(readlink -f "$lib")"
    if grep -qxF -e "$lib" -e "$real" -e "/usr$lib" files vendor; then continue; fi
    owner="$(dpkg -S "$real" 2>/dev/null || dpkg -S "${real#/usr}" 2>/dev/null || dpkg -S "$lib")"
    echo "$owner" | sed 's/: .*//; s/:arm64//g; s/:amd64//g' | tr ', ' '\n\n' >> packages
done < libs
echo fxload >> packages
grep . packages | sort -u > "$doc/packages.txt"

find "$doc" -type f >> files
tar -czf "/out/$name.tar.gz" --owner=root --group=root -P --transform 's,^/,,' -T files

# The source. Only the two driver folders of indi-3rdparty: the rest is not built, and the libraries
# beside them are the makers' closed files.
mkdir -p source
cp -r indi phd2 source/
mkdir source/indi-3rdparty
cp -r "$third/indi-asi" "$third/indi-qhy" "$third/cmake_modules" source/indi-3rdparty/
find "$third" -maxdepth 1 -type f -exec cp {} source/indi-3rdparty/ \;
# PHD2's tree carries camera makers' closed libraries. We build without them and do not pass them on.
find source \( -name '*.so' -o -name '*.so.*' -o -name '*.a' -o -name '*.dylib' -o -name '*.dll' \
    -o -name '*.lib' -o -name '*.exe' \) \( -type f -o -type l \) -delete
find source -type d -name '*.framework' -prune -exec rm -rf {} +
cp "$src/versions.env" "$src/build-stack.sh" "$doc/MANIFEST" source/
cp -r "$doc/patches" source/
tar -czf "/out/$name-source.tar.gz" --owner=root --group=root --exclude=.git \
    --transform "s,^source,$name-source," source
echo "$(wc -l < files) files, $(wc -l < "$doc/packages.txt") OS packages"
