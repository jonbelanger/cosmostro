# Installing cosmostro

You flash the standard Raspberry Pi OS, then run cosmostro's installer on the Pi.

## You need

- A **Raspberry Pi 5** (a Pi 4 should work, but is not tested)
- The official **5 V 5 A** power supply, or one as good. Weak power causes faults that look like
  software bugs
- A microSD card, 16 GB or larger
- A computer to write the card, and internet access for the Pi (Wi-Fi or cable) while installing

## 1. Write the card

1. Install [Raspberry Pi Imager](https://www.raspberrypi.com/software/).
2. Choose your Pi, then **Raspberry Pi OS (other) → Raspberry Pi OS Lite (64-bit)**. It must be the
   **Trixie** release.
3. In the settings Imager offers, set a **user name and password**, your **Wi-Fi** (unless you use a
   cable), and turn **SSH on**.
4. Write the card, put it in the Pi and power it. The first start takes a few minutes.

## 2. Sign in to the Pi

From a terminal on your computer, using the user name and host name you gave Imager:

    ssh YOUR_USER@YOUR_HOSTNAME.local

## 3. Install

On the Pi:

    sudo apt-get update && sudo apt-get install -y git
    git clone https://github.com/jonbelanger/cosmostro.git
    cd cosmostro
    sudo ./install.sh US

Replace `US` with your two-letter country code: it sets which Wi-Fi channels are legal where you
are.

The installer downloads INDI, the camera drivers and PHD2 (compiled, with our patches) from this
project's releases, checks them against the checksum in `versions.env`, and installs them with the
OS packages they need. Nothing changes if the download is wrong.

Then:

    sudo reboot

## 4. First sign-in

1. Join the Wi-Fi network **`cosmostro`**, password **`cosmostro`**.
2. Open **https://192.168.4.1/**. Your browser warns about the certificate, because the Pi made its
   own: accept it.
3. Log in as **`admin`** / **`admin`**. You must change both passwords before anything else.
4. If you have a QHY or ZWO camera, give the Pi internet once, then use **Devices → Camera
   software** to download the maker's files.
5. Under **Devices**, add the drivers for your equipment and connect them.
6. With your equipment plugged in, look at **Status → USB ports** (Pi 5): it shows whether the devices
   ask for more power than the ports give. See [the README](README.md#usb-power-and-what-the-pi-cannot-do).

INDI, Alpaca, PHD2 and SSH answer only private and Tailscale addresses. If your computer is refused
(for instance it has a public IPv6 address; **Status → Connections** shows it), add it under
**System → Network access**.

To have the Pi join your home Wi-Fi again, add the network under **Wi-Fi**. It falls back to the
hotspot wherever that network cannot be found.

SSH is now **off**. The switch is under **System**; the login is then `cosmostro` with your admin
password.

## Updating

With SSH on and the Pi online:

    cd cosmostro && git pull && sudo ./install.sh && sudo reboot

Your settings are kept.

## Installing without downloading the bundle

If you already have the file, for instance copied over from another computer:

    sudo STACK_FILE=/path/to/cosmostro-stack-1.tar.gz ./install.sh US

It must match the checksum in `versions.env`. The installer still needs internet for the OS
packages.

## If something goes wrong

| What you see | What to do |
|---|---|
| `Needs Raspberry Pi OS Trixie` or `64-bit` | Write the card again with the image in step 1 |
| `curl: ... 404` | That release of the bundle is not published; open an issue |
| `is not the bundle this version expects` | Delete the file in `/var/tmp` and run the installer again |
| No `cosmostro` network after the reboot | Wait two minutes, then power off and on once |
| Anything else | **System → Diagnostics** downloads the logs to attach to an issue |

To start over, **System → Restore** returns the appliance to its original state.

## For whoever publishes a release

`build-stack.sh` makes the bundle on any computer with Docker:

1. Change the tags in `versions.env` or the files in `patches/`, and raise `STACK_VERSION`.
2. Run `./build-stack.sh`. It writes the bundle and its source to `dist/`, and records the checksum
   in `versions.env`.
3. Commit `versions.env`, then publish **both** files, under the tag `stack-N`:

       gh release create stack-N dist/cosmostro-stack-N.tar.gz dist/cosmostro-stack-N-source.tar.gz

   The source archive must go out with the bundle: the GPL and LGPL parts require it.

If `THIRDPARTY_TAG` changes, also regenerate the list of maker files with `make-vendor-list.py`.
