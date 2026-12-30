# Installing Cosmostro

You install the standard operating system, then run Cosmostro's installer on it. It works on a
Raspberry Pi and on a 64-bit Intel or AMD mini PC.

## The two packages

INDI, its camera, DSLR and EQMod drivers and PHD2 come compiled, with [our patches](patches/README.md), as a
package on this project's releases. There is one for each kind of processor. The installer picks
and downloads the right one and checks it against [`cosmostro/downloads.yaml`](cosmostro/downloads.yaml) before changing anything.

| | arm64 | x86-64 (amd64) |
|---|---|---|
| For | Raspberry Pi | Intel and AMD mini PCs |
| System | Raspberry Pi OS Lite (64-bit), Trixie | Debian Trixie, 64-bit |
| Package | `cosmostro-stack-3.tar.gz` | `cosmostro-stack-3-amd64.tar.gz` |
| Its source | `cosmostro-stack-3-source.tar.gz` | `cosmostro-stack-3-amd64-source.tar.gz` |
| Checksum in `downloads.yaml` | `stack.sha256.arm64` | `stack.sha256.amd64` |

Both hold the same releases: INDI and its 3rd-party drivers v2.2.6.1, and PHD2 v2.6.14. The drivers
are those for ZWO, QHY, Player One, SVBONY and ToupTek cameras, DSLRs and EQMod mounts. Neither
holds the camera makers' own libraries and firmware: the page downloads those when you ask.

`stack-3` adds the DSLR, EQMod, Player One, SVBONY and ToupTek drivers, and fixes to the DSLR driver
(INDI 3rd-party patches 0003 to 0007).

### Notes on the arm64 package (Raspberry Pi)

- On a Pi the installer also adds what the optional button and LED need, and `raspi-config`.
- The Alpaca server's image code is compiled for the Pi during installation.
- The USB power budget works on a Pi 4 and 5. The input voltage and the 1.6 A switch need a Pi 5.
- **Tried:** built on a Pi 4. In a clean Trixie container on a Pi 4 its OS packages install, nothing
  is missing but the camera makers' libraries, `indiserver` received 5000 of 5000 back-to-back
  commands, and each maker's download passed its checksums. The DSLR fixes were tried with one
  camera, a Canon T2i. No Player One, SVBONY or ToupTek camera has been tried. The installer has not
  been run with this package.

### Notes on the x86-64 package (mini PC)

- Built with INDI's "warnings are errors" turned off: on x86, the compiler warns wrongly about one
  driver.
- The camera makers' files a mini PC downloads are their x86-64 ones
  (`cosmostro/vendorfiles_amd64.yaml`).
- The installer hands the network to NetworkManager. Your old `/etc/network/interfaces` is kept as
  `interfaces.before-cosmostro`.
- Without a Wi-Fi adapter there is no hotspot. There is no USB budget limit, current limit switch,
  input voltage or power warning: the page greys them out.
- **Tried:** in a clean Trixie container its OS packages install, nothing is missing but the camera
  makers' libraries, `indiserver` received 5000 of 5000 back-to-back commands, and each maker's
  download passed its checksums. No camera has been tried on x86-64. The installer has been run in a
  virtual machine with an earlier build, not on a physical mini PC.

## You need

- A **Raspberry Pi 5** (a Pi 4 should work, but its installation is not tested), with the official
  **5 V 5 A** power supply or one as good, and a microSD card of 16 GB or more. Weak power causes
  faults that look like software bugs
- **or** a 64-bit Intel or AMD mini PC, and a USB stick to install Debian from
- Internet access for it (Wi-Fi or cable) while installing

## 1. Install the operating system

**Raspberry Pi:**

1. Install [Raspberry Pi Imager](https://www.raspberrypi.com/software/) on your computer.
2. Choose your Pi, then **Raspberry Pi OS (other) → Raspberry Pi OS Lite (64-bit)**. It must be the
   **Trixie** release.
3. In the settings Imager offers, set a **user name and password**, your **Wi-Fi** (unless you use a
   cable), and turn **SSH on**.
4. Write the card, put it in the Pi and power it. The first start takes a few minutes.

**Mini PC:** install [Debian Trixie](https://www.debian.org/releases/trixie/) (64-bit), with no
desktop, and with the **SSH server**.

## 2. Sign in to it

From a terminal on your computer, using the user name and host name you chose:

    ssh YOUR_USER@YOUR_HOSTNAME.local

## 3. Install

On the Pi or mini PC:

    sudo apt-get update && sudo apt-get install -y git
    git clone https://github.com/jonbelanger/cosmostro.git
    cd cosmostro
    sudo ./install.sh US

Replace `US` with your two-letter country code: it sets which Wi-Fi channels are legal where you
are. A Debian without `sudo`: run `su -`, then the same commands without it.

Nothing changes if the download is wrong. Then:

    sudo reboot

## 4. First sign-in

1. **With Wi-Fi:** join the network **`cosmostro`**, password **`cosmostro`**, and open
   **https://192.168.4.1/**.
   **Without (a mini PC with no adapter):** open **https://cosmostro.local/** from the same network.
2. Your browser warns about the certificate, because the appliance made its own: accept it.
3. Log in as **`admin`** / **`admin`**. You must change the passwords before anything else.
4. If you have a ZWO, QHY, Player One, SVBONY or ToupTek camera, give it internet once, then use **Devices → Camera software** to
   download the maker's files.
5. Under **Devices**, add the drivers for your equipment and connect them.
6. With your equipment plugged in, on a Pi look at **Status → USB ports**: it shows whether the
   devices ask for more power than the ports give. See
   [the README](README.md#usb-power-on-a-raspberry-pi-and-what-it-cannot-do).

The addresses to give your computer's software, for Alpaca and INDI, are at the top of every page.

INDI, Alpaca, PHD2 and SSH answer only private and Tailscale addresses. If your computer is refused
(for instance it has a public IPv6 address; **Status → Connections** shows it), add it under
**System → Network access**.

To have it join your home Wi-Fi again, add the network under **Wi-Fi**. It falls back to the hotspot
wherever that network cannot be found.

SSH is now **off**. The switch is under **System**; the login is then `cosmostro` with your admin
password.

## Updating

With SSH on and the appliance online:

    cd cosmostro && git pull && sudo ./install.sh && sudo reboot

Your settings are kept.

## Installing without downloading the package

If you already have the file, for instance copied over from another computer:

    sudo STACK_FILE=/path/to/cosmostro-stack-3.tar.gz ./install.sh US          # Raspberry Pi
    sudo STACK_FILE=/path/to/cosmostro-stack-3-amd64.tar.gz ./install.sh US    # mini PC

It must match the checksum in `downloads.yaml`. The installer still needs internet for the OS
packages.

## Download addresses and checksums

Everything cosmostro downloads is listed in YAML files, with the checksum each file must have:

| File | What it lists |
|---|---|
| `cosmostro/downloads.yaml` | The package above, the sources it is built from, Tailscale, the camera makers' address, ASTAP and its star databases |
| `cosmostro/vendorfiles.yaml`, `vendorfiles_amd64.yaml` | Each camera maker's files, Raspberry Pi and mini PC |

To change one on your unit, for example when a publisher has replaced a file, put **only what
differs** in a file of the same name in `/etc/cosmostro/`. Updating cosmostro keeps it. For a new
ASTAP star database:

    # /etc/cosmostro/downloads.yaml
    astap:
      databases:
        d05:
          sha256: "the new checksum"

Then `sudo systemctl restart cosmostro`. A checksum that does not match is logged with the one the
file actually had (**System → Diagnostics**): check that the file is what you expect before using
it, because the checksum is what stops a damaged or altered file being installed. If your file has a
mistake, the page ignores it and says so in the log, and the installer stops.

## If something goes wrong

| What you see | What to do |
|---|---|
| `Needs Trixie` or `Needs a 64-bit Arm or x86 system` | Install the system named in step 1 |
| `curl: ... 404` | That release of the package is not published; open an issue |
| `is not the bundle this version expects` | Delete the file in `/var/tmp` and run the installer again |
| No `cosmostro` network after the reboot | Wait two minutes, then power off and on once. A mini PC needs a Wi-Fi adapter for a hotspot |
| Anything else | **System → Diagnostics** downloads the logs to attach to an issue |

To start over, **System → Restore** returns the appliance to its original state.

## For whoever publishes a release

`build-stack.sh` makes the packages:

1. Change the tags under `sources` in `cosmostro/downloads.yaml` or the files in `patches/`, and raise
   `stack.version`.
2. Build both, on a computer with Docker. Each writes its package and source to `dist/` and records
   the checksum in `downloads.yaml`:

       ./build-stack.sh               # arm64, emulated on a PC
       ARCH=amd64 ./build-stack.sh    # x86-64; also writes cosmostro/vendorfiles_amd64.yaml

   Without Docker, run it inside any Debian Trixie system of the right kind (a Raspberry Pi for
   arm64), with this folder at `/src`: `mkdir /out && ARCH=arm64 sh /src/build-stack.sh --inside`.
   It writes to `/out`; put the package's `sha256sum` in `downloads.yaml` yourself, and copy the
   `/out/vendorfiles*.yaml` it wrote to `cosmostro/`.
3. Commit `downloads.yaml`, then publish all **four** files under the tag `stack-N`:

       gh release create stack-N dist/cosmostro-stack-N.tar.gz dist/cosmostro-stack-N-source.tar.gz \
           dist/cosmostro-stack-N-amd64.tar.gz dist/cosmostro-stack-N-amd64-source.tar.gz

   The source archives must go out with the packages: the GPL and LGPL parts require it.

If `sources.indi_3rdparty.tag` changes, also regenerate the Pi's list of maker files with `make-vendor-list.py`.
