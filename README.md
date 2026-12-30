<p align="center"><img src="cosmostro/static/logo.jpg" alt="Cosmostro logo" width="260"></p>

# Cosmostro

**Website and documentation: <https://cosmostro.cosmostro.workers.dev>** (published from [docs/](docs/) with `npx wrangler deploy`)

**Primary author: Jon Belanger** ([@jonbelanger](https://github.com/jonbelanger))

A headless appliance for telescopes, on a Raspberry Pi or a 64-bit Intel or AMD mini PC. It serves
your equipment over INDI and ASCOM Alpaca to software on your laptop, guides with PHD2, and is set up
from a phone's browser. Free, forever.

## Supported platforms

| Computer | Operating system | Package |
|---|---|---|
| Raspberry Pi (64-bit) | Raspberry Pi OS Lite, Trixie | `cosmostro-stack-N.tar.gz` |
| Intel or AMD mini PC (64-bit) | Debian Trixie | `cosmostro-stack-N-amd64.tar.gz` |

The installer picks the right one. What each has been tried on is under
[Hardware and support](#hardware-and-support).

## Patches to INDI, KStars and PHD2

The fixes Cosmostro needs are published here, in [`patches/`](patches/README.md): crashes, lost
connections and transfer bugs found while building it. **The authors of those projects, and anyone
else, are welcome to use them.** I do not plan to submit them upstream myself. Each patch is under
the license of the project it changes.

## Credits

Cosmostro is a small layer over other people's work:

- [INDI](https://www.indilib.org/) and its [3rd-party drivers](https://github.com/indilib/indi-3rdparty),
  by Jasem Mutlaq and the INDI contributors
- [KStars and Ekos](https://kstars.kde.org/), by the KDE community and Jasem Mutlaq
- [PHD2 Guiding](https://openphdguiding.org/), by Craig Stark, the Open PHD Guiding team and contributors

Cosmostro is not part of, or endorsed by, any of them. Please report its problems here, not to them.

## What it does

The full list, including what needs patched software, is in **[FEATURES.md](FEATURES.md)**.

**Network**
- Hotspot out of the box, or joins your Wi-Fi; falls back to the hotspot in the field
- The Alpaca and INDI addresses and ports, local and Tailscale, at the top of every page, sign-in
  included, ready to copy into a client
- Sign-in before hotspot devices get internet; optional remote access through Tailscale
- An allow list for INDI, Alpaca, the relay, PHD2 and SSH, enforced by the firewall
- A list of the addresses that have connected, and those refused

**Equipment**
- INDI devices, added and run from the web page, with an optional compression relay
- DSLRs and Sky-Watcher/EQMod mounts built in; ZWO, QHY, Player One, SVBONY and ToupTek cameras
  with the maker's files downloaded on request
- [Cosmostro Alpaca Server](alpaca-driver/README.md), with discovery, for Windows software
- Guiding with a headless PHD2: profiles, calibration view, dark library
- A camera PHD2 is guiding with is protected from the web page and from Alpaca clients, and you are
  warned when two programs seem to be taking exposures on one camera. INDI itself has no notion of
  who owns a device, so INDI programs are warned about, not blocked
- Reset a stuck USB device from the page, without touching the cable
- USB power budget (Raspberry Pi 4 and 5): see whether your devices ask for more than the Pi gives,
  and which ones
- [Focusing](docs/focuser.md) (experimental): autofocus from the size of the stars
- [Camera and focuser simulators](simulator-drivers/README.md), to try focusing and guiding indoors

**In the field**
- A Mount tab: time, location, emergency stop, park, meridian flip, and, when no program is
  connected, parking by itself past the meridian or at a chosen time
- Plate solving with the main camera, to centre alignment stars and sync the mount (experimental)
- The night's PHD2 guide logs in one download
- Back up every setting, and restore it after a wipe
- Time and location from your phone to the Pi and the mount, and shown back from the mount
- Health at a glance: power, temperature, disk space, Wi-Fi, cable and USB sockets
- Name each unit, for when you run more than one
- Download diagnostics (passwords, locations and account names are left out); logs survive a restart
- Restore to the original state

The camera makers' own libraries are **not** included: the page downloads them from the INDI project
when you ask.

## USB power on a Raspberry Pi, and what it cannot do

On a Pi 5 all four USB ports share one limit: 1.6 A with a supply detected as 5 V 5 A, otherwise
600 mA; on a Pi 4 it is 1.2 A. The page adds up what your devices ask for, warns when that is over the limit, and names
the biggest ones. **System → USB current limit** forces 1.6 A (`usb_max_current_enable=1`); use it
only with a supply that can give 5 A, and restart the Pi afterwards.

Two things the Pi's hardware does not allow:

- **No measurement per port.** Neither the current nor the voltage of a port or a device can be
  read. The figures are what each device *declares* as its maximum, which may be far from what it
  draws. If you have a USB meter, press **Set** and enter its reading. The one voltage shown is what
  comes into the Pi.
- **No power control per port.** The ports share one power switch, so a single port cannot be turned
  off. **Reset** reconnects a device but leaves it powered. To switch one device off, or to take it
  off the Pi's budget, use a powered hub (for switching, one that supports power control per port).

A Pi 4 cannot tell its USB 2 ports apart: they show as one, and Reset switches them
off and on together.

12 V equipment is not seen or counted. On a mini PC the USB devices are listed and can be reset, but
there is no budget limit, current limit switch or input voltage.

## Hardware and support

Supported: **Raspberry Pi** (64-bit) and **64-bit Intel and AMD mini PCs** on Debian Trixie. What a
computer cannot do is greyed out on the page.

- Built on a Raspberry Pi 5.
- A Canon EOS 550D (T2i) has been driven by the camera driver on a Pi 4, in a container.
- A Pi 4 has run the web app, the drivers and simulated guiding, with a real QHY5-M attached, in a
  container. The installer has not been tried on one. No claims are made for earlier boards.
- On a mini PC the installer has been run in a virtual machine, and the app in containers. It has
  not been tried on a physical mini PC.

Updates are made as feasible and on request: open an issue. There is no warranty.

This is early software. Guiding and calibration with a real mount and sky are not yet proven.

## Install

On a Pi, flash Raspberry Pi OS Lite (64-bit); on a mini PC, install Debian Trixie. Then run one
command. The steps are in **[INSTALL.md](INSTALL.md)**. There is no ready-made card image.

## Try it on a computer

    python3 -m cosmostro --simulate

Open http://[::1]:8080/ and log in with `admin` / `admin`. Nothing on your computer is changed.
The USB devices and connections shown are made up, and start over the USB budget so that the warning
can be seen.

    python3 -m unittest discover -s tests -t .

## Cosmostro Alpaca Server

Mounts, cameras, focusers, filter wheels and rotators on the INDI server are also offered over
ASCOM Alpaca (port 11111, discovery over IPv4 and IPv6). It is an INDI driver,
`indi_cosmostro_alpaca`, and an ordinary INDI client, so PHD2 and KStars can use the same devices.

- Manual slew speeds that a mount driver only names are given nominal values (0.5x to 256x sidereal).
- Electrons per ADU and full well come from our [patched camera drivers](patches/README.md): both for
  ZWO, full well only for QHY cameras that have the data. Otherwise, and when binned, they are
  placeholders (1.0 and the maximum ADU). On colour ZWO cameras set white balance to 50/50, or they hold for green
  only. The values themselves have not been measured from flat frames.
- Not offered: dome, cover/calibrator, switches, weather and safety monitor.

SharpCap has been used with it over Tailscale. On Windows, give ASCOM the IP address: it does not
accept a Tailscale name.

Alpaca, INDI and PHD2 have no passwords. The appliance's firewall lets only the addresses on the allow
list (System tab) reach them, the relay and SSH: by default, private and Tailscale addresses. The
web page over https is open to any address once the default passwords are changed. See
[SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE). Use, copy, change and redistribute it; when you redistribute, keep
the license and the credit in [NOTICE](NOTICE). The patches are under their parent projects' licenses.
The software installed alongside is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
