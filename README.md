<p align="center"><img src="cosmostro/static/logo.jpg" alt="Cosmostro logo" width="260"></p>

# cosmostro

**Primary author: Jon Belanger** ([@jonbelanger](https://github.com/jonbelanger))

A headless Raspberry Pi appliance for telescopes. It serves your equipment over INDI and ASCOM
Alpaca to software on your laptop, guides with PHD2, and is set up from a phone's browser. Free,
forever.

## Patches to INDI, KStars and PHD2

The fixes cosmostro needs are published here, in [`patches/`](patches/README.md): crashes, lost
connections and transfer bugs found while building it. **The authors of those projects, and anyone
else, are welcome to use them.** I do not plan to submit them upstream myself. Each patch is under
the licence of the project it changes.

## Credits

cosmostro is a small layer over other people's work:

- [INDI](https://www.indilib.org/) and its [3rd-party drivers](https://github.com/indilib/indi-3rdparty),
  by Jasem Mutlaq and the INDI contributors
- [KStars and Ekos](https://kstars.kde.org/), by the KDE community and Jasem Mutlaq
- [PHD2 Guiding](https://openphdguiding.org/), by Craig Stark, the Open PHD Guiding team and contributors

cosmostro is not part of, or endorsed by, any of them. Please report its problems here, not to them.

## What it does

- Hotspot out of the box, or joins your Wi-Fi; falls back to the hotspot in the field
- INDI devices, run from the web page, plus Cosmostro Alpaca Server (with discovery) for Windows software
- Guiding with a headless PHD2: profiles, calibration view, dark library
- Time and location from your phone to the Pi and the mount
- Sign-in before hotspot devices get internet; optional remote access through Tailscale
- QHY and ZWO libraries are **not** included: the page downloads them from the INDI project on request

## Hardware and support

Built on a **Raspberry Pi 5**. It should work on a Raspberry Pi 4. No claims are made for earlier
boards. Updates are made as feasible and on request: open an issue. There is no warranty.

This is early software. Guiding and calibration with a real mount and sky are not yet proven.

## Install

There is no ready-made image yet. On Raspberry Pi OS Lite (Trixie, 64-bit), from this folder:

    sudo ./install.sh US        # your Wi-Fi country code
    sudo ./build-stack.sh       # builds INDI, the drivers and PHD2 (versions.env); takes a while
    sudo reboot

`build-stack.sh` has not yet been run from start to finish on a Pi.

The Pi then starts the hotspot **`cosmostro`**, password **`cosmostro`**. Join it and open
https://192.168.4.1/ (accept the certificate warning: the Pi made its own). Log in as **`admin`** /
**`admin`**; you must change both passwords before anything else.

**SSH is off** unless you switch it on under System. The login is then `cosmostro` with your admin
password.

## Try it on a computer

    python3 -m cosmostro --simulate

Open http://[::1]:8080/ and log in with `admin` / `admin`. Nothing on your computer is changed.

    python3 -m unittest discover -s tests -t .

## Cosmostro Alpaca Server

Mounts, cameras, focusers, filter wheels and rotators on the INDI server are also offered over
ASCOM Alpaca (port 11111, discovery over IPv4 and IPv6). It is an INDI driver,
`indi_cosmostro_alpaca`, and an ordinary INDI client, so PHD2 and KStars can use the same devices.

- Manual slew speeds that a mount driver only names are given nominal values (0.5x to 256x sidereal).
- Electrons per ADU and full well are placeholders: INDI has neither.
- Not offered: dome, cover/calibrator, switches, weather and safety monitor.

Alpaca and INDI have no passwords. Only local and Tailscale addresses are served Alpaca; INDI is
open to anything that can reach the Pi. Do not expose the Pi to the internet.

## Licence

[Apache License 2.0](LICENSE). Use, copy, change and redistribute it; when you redistribute, keep
the licence and the credit in [NOTICE](NOTICE). The patches are under their parent projects' licences.
