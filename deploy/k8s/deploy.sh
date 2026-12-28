#!/bin/sh
# Send the code in this checkout to the cluster and restart cosmostro. Run from Git Bash or Linux.
set -e
NODE=${NODE:-jon@192.168.1.191}
KEY=${KEY:-$HOME/.ssh/k3s_cluster}
cd "$(dirname "$0")/../.."
case ${1:-x86} in
    x86) manifest=deploy/k8s/manifest.yaml name=cosmostro port=30443 ;;
    pi) manifest=deploy/k8s/manifest-pi.yaml name=cosmostro-pi port=30444 ;;
    *) echo "usage: $0 [x86|pi]" >&2; exit 2 ;;
esac
remote() { ssh -i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes "$NODE" "$@"; }
kube='sudo -n k3s kubectl'

remote "$kube apply -f -" < "$manifest"
tar --exclude=__pycache__ -czf - cosmostro alpaca-driver simulator-drivers relay-package deploy/k8s/run.py |
    remote "set -e; d=\$(mktemp -d); cat > \$d/code.tar.gz
        $kube -n cosmostro create configmap cosmostro-code --from-file=code.tar.gz=\$d/code.tar.gz \
            --dry-run=client -o yaml | $kube apply --server-side --force-conflicts -f -
        rm -rf \$d"
remote "$kube -n cosmostro rollout restart deployment/$name &&
    $kube -n cosmostro rollout status deployment/$name --timeout=180s"
echo "https://${NODE#*@}:$port/"
