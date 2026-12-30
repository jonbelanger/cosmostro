#!/bin/sh
# Build the arm64 image on this PC, under emulation, from the published Pi bundle and with the camera
# makers' files. Nothing heavy runs on a Pi. Run from Git Bash on Windows, with Docker and WSL.
#   build-image-arm64.sh            build $WORK/cosmostro-arm64.tar
#   build-image-arm64.sh load HOST  load it into that Pi (through the controller)
set -e
NODE=${NODE:-jon@192.168.1.191}
KEY=${KEY:-$HOME/.ssh/k3s_cluster}
WORK=${WORK:-/e/cosmostro-k8s}
image=$WORK/cosmostro-arm64.tar
if [ "$1" = load ]; then
    opts="-i $KEY -o IdentitiesOnly=yes -o BatchMode=yes"
    gzip -1 -c "$image" | ssh $opts -o "ProxyCommand=ssh $opts -W %h:%p $NODE" "${2:?host of the Pi}" \
        'gunzip -c | sudo -n nice ionice -c3 k3s ctr images import -'
    exit
fi
cd "$(dirname "$0")/../.."
export MSYS_NO_PATHCONV=1
win() { cygpath -w "$1"; }
mnt() { printf '%s' "$1" | sed -E 's#^/([a-z])/#/mnt/\1/#'; }
# Addresses and checksums: cosmostro/downloads.yaml.
py=python3; "$py" -c '' >/dev/null 2>&1 || py="py -3"
cfg() { $py -B cosmostro/config.py "$1"; }
version=$(cfg stack.version)
name=cosmostro-stack-$version.tar.gz
url=$(cfg stack.url | sed "s/{version}/$version/g; s/{name}/$name/g")
d=$WORK/arm64
mkdir -p "$d"
curl -fsSL -o "$(win "$d")\\bundle.tar.gz" \
    "$url"
echo "$(cfg stack.sha256.arm64)  $d/bundle.tar.gz" | sha256sum -c -
tar --exclude=__pycache__ -cf "$d/code.tar" cosmostro
printf 'key %s\nlist %s\n' "$(cfg tailscale.key)" "$(cfg tailscale.list)" > "$d/tailscale.urls"
for arch in amd64 arm64; do
    id=$(docker create --platform linux/$arch debian:trixie-slim)
    docker export -o "$(win "$d")\\$arch.tar" "$id"
    docker rm "$id" >/dev/null
done
wsl --import cosmostro-arm64 "$(win "$d")\\distro" "$(win "$d")\\amd64.tar" --version 2

# Runs on the arm64 system being built.
cat > "$d/inside.sh" <<'IN'
set -e
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends ca-certificates curl
# Tailscale's own package source, as install.sh adds it.
. /etc/os-release
for f in key:/usr/share/keyrings/tailscale-archive-keyring.gpg list:/etc/apt/sources.list.d/tailscale.list; do
    url=$(grep "^${f%%:*} " /tmp/tailscale.urls | cut -d' ' -f2 | sed "s/{codename}/$VERSION_CODENAME/g")
    curl -fsSL "$url" -o "${f#*:}"
done
apt-get update -q
tar -xzf /tmp/bundle.tar.gz -C / usr/share/doc/cosmostro-stack/packages.txt
apt-get install -y -q --no-install-recommends ca-certificates $(cat /usr/share/doc/cosmostro-stack/packages.txt) \
    python3 openssl gcc libc6-dev xvfb xauth libcfitsio-bin tini tzdata iproute2 fxload tailscale iptables
tar -xzf /tmp/bundle.tar.gz -C / --no-overwrite-dir
ldconfig
useradd --create-home --shell /bin/bash astro
usermod -aG plugdev,dialout astro
mkdir /tmp/src && tar -xf /tmp/code.tar -C /tmp/src && cd /tmp/src
python3 -B - <<'PY'
from cosmostro.vendor import Vendors, vendors_here
found = vendors_here()
v = Vendors(vendors=found, after=lambda: None)
for key in found:
    job = {"running": True, "done": 0, "error": "", "total": len(found[key]["files"])}
    v._load(key, job)
    if job["error"]:
        raise SystemExit(key + ": " + job["error"])
    print(key, "installed", job["done"], "files")
PY
ldconfig
apt-get clean
cd / && rm -rf /var/lib/apt/lists/* /tmp/src /tmp/code.tar /tmp/bundle.tar.gz /tmp/inside.sh
IN

# Runs on the PC's side: sets up the emulator, then works inside the arm64 system.
cat > "$d/outside.sh" <<'IN'
set -e
W=$1
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends qemu-user qemu-user-binfmt python3
reg=/proc/sys/fs/binfmt_misc
[ -e $reg/register ] || mount -t binfmt_misc binfmt_misc $reg
[ -e $reg/qemu-aarch64 ] && echo -1 > $reg/qemu-aarch64
sed 's/:[A-Z]*$/:POCF/' /usr/lib/binfmt.d/qemu-aarch64.conf > $reg/register
trap 'echo -1 > $reg/qemu-aarch64' EXIT   # the registration is shared by all of WSL
mkdir /arm64 && tar -xf $W/arm64.tar -C /arm64
cp $W/bundle.tar.gz $W/code.tar $W/inside.sh $W/tailscale.urls /arm64/tmp/
mount -t proc proc /arm64/proc
mount --rbind /dev /arm64/dev
cp /etc/resolv.conf /arm64/etc/resolv.conf
chroot /arm64 /usr/bin/env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root sh /tmp/inside.sh
umount -R -l /arm64/dev
umount /arm64/proc
: > /arm64/etc/resolv.conf
tar -C /arm64 -cf /layer.tar .
python3 -I - $W <<'PY'
import hashlib, io, json, sys, tarfile
digest = hashlib.sha256()
with open("/layer.tar", "rb") as f:
    for block in iter(lambda: f.read(1 << 20), b""):
        digest.update(block)
config = {"architecture": "arm64", "os": "linux",
          "config": {"Env": ["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"]},
          "rootfs": {"type": "layers", "diff_ids": ["sha256:" + digest.hexdigest()]}}
manifest = [{"Config": "config.json", "RepoTags": ["docker.io/library/cosmostro-base:1-arm64"], "Layers": ["layer.tar"]}]
with tarfile.open(sys.argv[1] + "/../cosmostro-arm64.tar", "w") as image:
    for name, content in (("config.json", config), ("manifest.json", manifest)):
        data = json.dumps(content).encode()
        info = tarfile.TarInfo(name)
        info.size = len(data)
        image.addfile(info, io.BytesIO(data))
    image.add("/layer.tar", "layer.tar")
PY
IN
wsl -d cosmostro-arm64 --cd / -- env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root \
    sh "$(mnt "$d")/outside.sh" "$(mnt "$d")"
wsl --unregister cosmostro-arm64
rm -rf "$d"
ls -lh "$image"
