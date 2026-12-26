#!/bin/sh
# Build the standalone download of the compression relay into dist/.
set -eu
cd "$(dirname "$0")"
version="$(python3 cosmostro/indiproxy.py --version)"
name="indi-zrelay-$version"
stage="$(mktemp -d)"
mkdir -p "$stage/$name" dist
cp cosmostro/indiproxy.py "$stage/$name/indi_zrelay"
chmod 755 "$stage/$name/indi_zrelay"
cp relay-package/* "$stage/$name/"
COPYFILE_DISABLE=1 tar --uid 0 --gid 0 --uname root --gname root -czf "dist/$name.tar.gz" -C "$stage" "$name"
rm -rf "$stage"
echo "dist/$name.tar.gz"
