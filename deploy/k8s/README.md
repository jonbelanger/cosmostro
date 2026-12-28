# cosmostro on k3s, for development

Runs on the x86-64 node `k3s-ctl`, in the namespace `cosmostro`. The page is at
https://192.168.1.191:30443/ (self-signed certificate).

This is not the appliance: there is no systemd, NetworkManager or firewall, and no equipment.
It is for working on the web app, the INDI drivers and focusing.

## After changing code

    sh deploy/k8s/deploy.sh

This sends `cosmostro/`, the drivers and `run.py` as a ConfigMap (1 MiB at most) and restarts the
pod. Settings, the password and PHD2 profiles are kept on the volume `cosmostro-data`.
`NODE=user@host` and `KEY=~/.ssh/file` change how the node is reached; the user needs
passwordless sudo there.

## First time, or a new stack bundle

    sh deploy/k8s/build-image.sh    # Git Bash on Windows; builds on E:, loads the node's containerd
    sh deploy/k8s/deploy.sh

A new install starts with `admin` / `admin`, reachable by anyone on the network: change it at once.
**Restore defaults** brings `admin` / `admin` back.

## INDI and logs

INDI has no password, so it is not published. On the node, or with a kubeconfig:

    kubectl -n cosmostro port-forward deploy/cosmostro 7624
    kubectl -n cosmostro logs -f deploy/cosmostro

## The Pi with the camera (pi-9468)

A second, separate copy at https://192.168.1.191:30444/, with USB access (a privileged pod with the
node's `/dev`, so it has in effect root on that Pi). Its `indiserver` runs as root, and `run.py` loads
camera firmware itself, because a container has no udev. For the same reason it raises the Pi's USB
buffer limit (`usbfs_memory_mb`), without which large frames fail. That stays set on the node until
it reboots.

    sh deploy/k8s/build-image-arm64.sh                        # on the PC, emulated, about 6 minutes
    sh deploy/k8s/build-image-arm64.sh load jon@192.168.50.151
    sh deploy/k8s/deploy.sh pi

It has its own settings volume, so it starts with `admin` / `admin`: change that at once.
### Tailscale

The arm64 image has Tailscale, so this copy can join your tailnet as a machine of its own,
`cosmostro-pi`: press **Connect** under Status and follow the sign-in link. Browse to the full
`.ts.net` name or the address shown there (the short name is refused). The sign-in is kept on the
volume. Everything the pod listens on, INDI included, is then open to your tailnet: the allow list is
not enforced in a container. The x86 copy has no Tailscale.

## What does not work here

- Hotspot, Wi-Fi, cable settings, SSH switch, power off, USB current setting and USB reset.
- The IP allow list is saved and shown but **not enforced**, and the list of connected addresses
  is empty.
- Cameras and mounts, in the x86 pod: it has no access to USB devices.
- Camera makers' drivers installed from the page are lost when the pod restarts.
- The **Local** address at the top of the page is the pod's own, which nothing outside the cluster
  reaches. An appliance shows its real ones.

The images hold whatever stack bundle they were built from. After a new one, rebuild them with
`build-image.sh` and `build-image-arm64.sh`; `deploy.sh` sends only the code.

## Removing it

    kubectl delete namespace cosmostro                      # deletes the settings too
    sudo k3s ctr images rm docker.io/library/cosmostro-base:1   # on the node
