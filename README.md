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
the license of the project it changes.

## Credits

cosmostro is a small layer over other people's work:

- [INDI](https://www.indilib.org/) and its [3rd-party drivers](https://github.com/indilib/indi-3rdparty),
  by Jasem Mutlaq and the INDI contributors
- [KStars and Ekos](https://kstars.kde.org/), by the KDE community and Jasem Mutlaq
- [PHD2 Guiding](https://openphdguiding.org/), by Craig Stark, the Open PHD Guiding team and contributors

cosmostro is not part of, or endorsed by, any of them. Please report its problems here, not to them.

## What it does

The full list, including what needs patched software, is in **[FEATURES.md](FEATURES.md)**.

**Network**
- Hotspot out of the box, or joins your Wi-Fi; falls back to the hotspot in the field
- Sign-in before hotspot devices get internet; optional remote access through Tailscale
- An allow list for INDI, Alpaca, the relay, PHD2 and SSH, enforced by the firewall
- A list of the addresses that have connected, and those refused

**Equipment**
- INDI devices, added and run from the web page, with an optional compression relay
- [Cosmostro Alpaca Server](alpaca-driver/README.md), with discovery, for Windows software
- Guiding with a headless PHD2: profiles, calibration view, dark library
- A camera PHD2 is guiding with is protected from the web page and from Alpaca clients, and you are
  warned when two programs seem to be taking exposures on one camera. INDI itself has no notion of
  who owns a device, so INDI programs are warned about, not blocked
- Reset a stuck USB device from the page, without touching the cable
- USB power budget (Pi 5): see whether your devices ask for more than the Pi gives, and which ones

**In the field**
- Time and location from your phone to the Pi and the mount, and shown back from the mount
- Health at a glance: power, temperature, disk space, Wi-Fi, cable and USB sockets
- Name each unit, for when you run more than one
- Download diagnostics (passwords, locations and account names are left out); logs survive a restart
- Restore to the original state

QHY's and ZWO's libraries are **not** included: the page downloads them from the INDI project when
you ask.

## USB power, and what the Pi cannot do

On a Pi 5 all four USB ports share one limit: 1.6 A with a supply detected as 5 V 5 A, otherwise
600 mA. The page adds up what your devices ask for, warns when that is over the limit, and names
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

12 V equipment is not seen or counted.

## Hardware and support

Built on a **Raspberry Pi 5**. It should work on a Raspberry Pi 4. No claims are made for earlier
boards. Updates are made as feasible and on request: open an issue. There is no warranty.

This is early software. Guiding and calibration with a real mount and sky are not yet proven.

## Install

Flash Raspberry Pi OS Lite (64-bit), then run one command on the Pi. The steps are in
**[INSTALL.md](INSTALL.md)**. There is no ready-made card image.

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

Alpaca, INDI and PHD2 have no passwords. The Pi's firewall lets only the addresses on the allow
list (System tab) reach them, the relay and SSH: by default, private and Tailscale addresses. The
web page over https is open to any address once the default passwords are changed. See
[SECURITY.md](SECURITY.md).

## License

[Apache License 2.0](LICENSE). Use, copy, change and redistribute it; when you redistribute, keep
the license and the credit in [NOTICE](NOTICE). The patches are under their parent projects' licenses.
The software installed alongside is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
