#!/bin/sh
# Build the base image (INDI, PHD2 and their libraries) and load it into the node. Needed once,
# and again after a new stack bundle. Run from Git Bash on Windows, with Docker and WSL.
set -e
NODE=${NODE:-jon@192.168.1.191}
KEY=${KEY:-$HOME/.ssh/k3s_cluster}
BUNDLE=${BUNDLE:-}  # a bundle file to use instead of the published one
WORK=${WORK:-/e/cosmostro-k8s}
export MSYS_NO_PATHCONV=1
win() { cygpath -w "$1"; }
mkdir -p "$WORK"
if [ -n "$BUNDLE" ]; then
    cp "$BUNDLE" "$WORK/bundle.tar.gz"
else
    cd "$(dirname "$0")/../.."
    # Addresses and checksums: cosmostro/downloads.yaml.
    py=python3; "$py" -c '' >/dev/null 2>&1 || py="py -3"
    cfg() { $py -B cosmostro/config.py "$1"; }
    version=$(cfg stack.version)
    name=cosmostro-stack-$version-amd64.tar.gz
    url=$(cfg stack.url | sed "s/{version}/$version/g; s/{name}/$name/g")
    curl -fsSL -o "$(win "$WORK")\\bundle.tar.gz" \
        "$url"
    echo "$(cfg stack.sha256.amd64)  $WORK/bundle.tar.gz" | sha256sum -c -
fi

id=$(docker create --platform linux/amd64 debian:trixie-slim)
docker export -o "$(win "$WORK")\\rootfs.tar" "$id"
docker rm "$id" >/dev/null
wsl --import cosmostro-image "$(win "$WORK")\\distro" "$(win "$WORK")\\rootfs.tar" --version 2
rm "$WORK/rootfs.tar"

cat > "$WORK/inside.sh" <<'EOF'
set -e
export DEBIAN_FRONTEND=noninteractive
B=$1/bundle.tar.gz
apt-get update -q
tar -xzf $B -C / usr/share/doc/cosmostro-stack/packages.txt
apt-get install -y -q --no-install-recommends $(cat /usr/share/doc/cosmostro-stack/packages.txt) \
    python3 openssl gcc libc6-dev ca-certificates xvfb xauth libcfitsio-bin tini tzdata iproute2
tar -xzf $B -C / --no-overwrite-dir
ldconfig
useradd --create-home --shell /bin/bash astro
usermod -aG plugdev,dialout astro
apt-get clean
rm -rf /var/lib/apt/lists/* /etc/resolv.conf /etc/wsl.conf
touch /etc/resolv.conf
EOF
wsl -d cosmostro-image --cd / -- env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    HOME=/root sh "$(printf '%s' "$WORK" | sed -E 's#^/([a-z])/#/mnt/\1/#')/inside.sh" \
    "$(printf '%s' "$WORK" | sed -E 's#^/([a-z])/#/mnt/\1/#')"
wsl --terminate cosmostro-image
wsl --export cosmostro-image "$(win "$WORK")\\layer.tar"
wsl --unregister cosmostro-image

# One layer in the form `ctr images import` reads.
py -3 -I - "$(win "$WORK")" <<'EOF'
import hashlib, io, json, os, sys, tarfile
work = sys.argv[1]
layer = os.path.join(work, "layer.tar")
digest = hashlib.sha256()
with open(layer, "rb") as f:
    for block in iter(lambda: f.read(1 << 20), b""):
        digest.update(block)
config = {"architecture": "amd64", "os": "linux",
          "config": {"Env": ["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"]},
          "rootfs": {"type": "layers", "diff_ids": ["sha256:" + digest.hexdigest()]}}
manifest = [{"Config": "config.json", "RepoTags": ["docker.io/library/cosmostro-base:1"], "Layers": ["layer.tar"]}]
with tarfile.open(os.path.join(work, "image.tar"), "w") as image:
    for name, content in (("config.json", config), ("manifest.json", manifest)):
        data = json.dumps(content).encode()
        info = tarfile.TarInfo(name)
        info.size = len(data)
        image.addfile(info, io.BytesIO(data))
    image.add(layer, "layer.tar")
os.remove(layer)
EOF
gzip -1 -c "$WORK/image.tar" |
    ssh -i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes "$NODE" 'gunzip -c | sudo -n k3s ctr images import -'
rm "$WORK/image.tar" "$WORK/bundle.tar.gz" "$WORK/inside.sh"
