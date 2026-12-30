# Cosmostro features

## How to read this

| Mark | Meaning |
|---|---|
| 🔧 **INDI** / **PHD2** | Does not work without our patch to that project. Already applied in the bundle `install.sh` installs |
| 🔧 **KStars** | Does not work without our patch to KStars/Ekos. **Not** installed by Cosmostro: you apply it to KStars on your own computer |
| 🛡️ | Works without a patch, but the patch named fixes a crash, hang or other fault in it |
| 🧪 | Built, but not yet tried on real equipment |

Everything with neither 🔧 nor 🛡️ works with unpatched INDI, PHD2 and KStars. Patch numbers refer
to [`patches/`](patches/README.md). Cosmostro is early software: guiding with a real mount and sky
is not yet proven, whatever the marks say.

It runs on a Raspberry Pi or a 64-bit Intel or AMD mini PC. What only a Pi has is marked, and is
greyed out on the page elsewhere.

## Summary: what needs a patch

| Feature | Patch | Where it goes |
|---|---|---|
| Camera **native transfer format** (without it the second exposure crashes the driver) | 🔧 INDI 0001 | In the bundle |
| Shared-memory image transfer to C++ programs on the appliance, such as PHD2 | 🔧 INDI 0004 | In the bundle |
| Electrons per ADU and full well, ZWO cameras | 🔧 INDI 3rd-party 0001 | In the bundle |
| Full well, QHY cameras 🧪 | 🔧 INDI 3rd-party 0002 | In the bundle |
| First exposure with a DSLR, before its pixel size is known | 🔧 INDI 3rd-party 0003 | In the bundle |
| Changing the guide camera of a profile on a PHD2 with no screen | 🔧 PHD2 0006 | In the bundle |
| Guiding with a camera that sends compressed frames | 🔧 PHD2 0007, 0008 | In the bundle |
| Calibration kept when the camera reconnects | 🔧 PHD2 0009 | In the bundle |
| Guiding settings kept through a stop or power cut | 🔧 PHD2 0010 | In the bundle |
| Ekos keeps trying to reconnect to PHD2 beyond 30 seconds | 🔧 KStars 0002 🧪 | Your computer |
| Meridian flip that recovers after tracking is lost | 🔧 KStars 0001 🧪 | Your computer |
| Looping compressed frames into KStars without it crashing | 🔧 KStars 0003 | Your computer |

## Network

- Its own Wi-Fi hotspot out of the box (`cosmostro` / `cosmostro`, changed at first sign-in)
- Hotspot choice of radio (5 GHz or 2.4 GHz, channel and width) and WPA2 or WPA3, limited to what
  the radio and country allow; settings that will not start are undone. WPA3 goes back to WPA2 if
  no device gets in within 3 minutes
- Joins saved Wi-Fi networks, in an order you choose, including hidden ones; scan and pick from a
  paged list
- Checks that traffic really gets through a joined network, and shows the result
- Falls back to the hotspot when a network is lost or not there, after a delay you set; from the
  hotspot it rejoins a known network when nobody is connected to the hotspot
- Switch between hotspot and Wi-Fi from the page, or by holding an optional button (GPIO 17); an
  optional LED (GPIO 27) shows the state (Raspberry Pi) 🧪
- Wired port: automatic, share (the appliance gives out addresses) or static
- IPv6 and IPv4
- Captive portal: a phone joining the hotspot is shown a welcome page with the address, and can
  stay on the network without internet
- Hotspot and shared-cable devices get internet through the appliance only after signing in
- Connectivity test: router, name lookup, internet
- Reachable by name (`cosmostro.local`) and over HTTPS, with a certificate it makes itself
- Remote access through Tailscale: connect, sign-in link, disconnect, sign out, peers and whether
  each is direct or relayed, sign-in expiry

## The web page

- Made for a phone, red on black, in tabs
- Before signing in: the unit's name, connected devices, health, the mount's time and place, and
  warnings. Nothing can be changed there
- Buttons acknowledge a tap at once and show whether it worked
- Under the name, on the sign-in page too: the Alpaca and INDI addresses and ports to give a client
  program, local and Tailscale, IPv4 and IPv6, ready to copy. Numbers only: ASCOM on Windows does not
  take a Tailscale name. A visitor from the internet who has not signed in does not see them
- Status chips for time, location, mount and guider

## Time, location and mount

- The phone sets the clock and time zone just by opening the page; internet time wins when
  there is any. The clock is not stepped by itself while guiding
- Location from the phone's GPS, from pasted coordinates, or from saved sites (up to 20)
- A location must be confirmed after each power-on before it is sent to the mount
- Time and location written to the mount, with the result shown, and **Send again** 🧪
- The mount's own time and position shown at the top of the page 🧪

## Mount 🧪

The **Mount** tab: time, location and the mount, with these controls for a mount on INDI. The controls
have been tried with INDI's Telescope Simulator only.

- **Emergency stop:** ends slewing, tracking and guiding. It cannot stop another program from sending
  the mount off again
- **Park** and **unpark**, to the position the mount or its driver has
- **Meridian flip:** slews again to the same spot from the other side of the pier, once the target is
  past the meridian; guiding starts again if it was running
- **Parks by itself**, with no phone needed, unless a program on another computer is connected:
  - past the meridian without having flipped (on by default, 5°, settable from 0 to 45). Needs the
    time and location; a mount that does not say which side of the pier it is on is only parked if it
    was seen crossing the meridian while tracking. A mount that will not park is told to stop
  - at a chosen time within the next 24 hours, in half hours, once (off by default)
- **Plate solving** (experimental, not yet tried on a sky or a real mount): solves a picture from the
  main camera with ASTAP, never blind, using your focal length and reducer or Barlow. **Centre star**
  puts a chosen star in the middle so you can accept it on a hand controller with multi-star alignment; **Sync here**
  and **Check error** show whether syncs add up. The solver is downloaded on first use.
  The mount's tick at the top waits for two centred stars you confirmed with **I accepted it**
  (**Start over** clears them, as do a mount disconnect and a unit restart)
- **Guide logs** (Guide tab, under Log): one button downloads the night's PHD2 guide logs, noon to noon, as a zip

## Equipment (INDI)

- INDI server on port 7624 for Ekos, KStars and any other INDI client
- Add and remove drivers from the page; they start again after a restart 🛡️ INDI 0005
- Camera and focuser [simulators](simulator-drivers/README.md), included: stars that defocus and can
  be guided on, by ST4 or through the Telescope Simulator, to try things with no telescope
- Connect devices; connected ones reconnect by themselves
- View and change device settings, grouped as in other INDI control panels, and save them in the
  driver
- Driver messages
- Camera native transfer format 🔧 **INDI** 0001
- Camera video stream preview 🛡️ INDI 0002
- Shared-memory transfer between programs on the appliance 🔧 **INDI** 0004
- ZWO electrons per ADU and full well, as `CCD_GAIN_INFO` and the FITS `EGAIN` keyword
  🔧 **INDI** 3rd-party 0001. Full well is where the converter clips, not a measured well depth
- QHY full well, where the camera's library has it 🔧 **INDI** 3rd-party 0002 🧪
- **DSLRs** through libgphoto2, with no download. Tried on a Canon EOS 550D (T2i) only: exposures from
  1/100 s to 90 s in FITS and native raw, abort, disconnect and unplugging. Plate solving, focusing
  and guiding with its frames 🧪
  - A first exposure without setting the pixel size 🔧 **INDI** 3rd-party 0003; set it afterwards
  - A lost picture or a disconnect during an exposure does not freeze the camera 🛡️ INDI 3rd-party
    0004, 0005
  - Canon bulb exposures recorded at the length asked for 🛡️ INDI 3rd-party 0006
  - A camera unplugged or switched off shows as disconnected; press Connect once it is back
    🛡️ INDI 3rd-party 0007
- **Sky-Watcher and EQMod mounts** (indi-eqmod), with no download 🧪
- **ZWO, QHY, Player One, SVBONY and ToupTek** cameras (ToupTek's driver covers Altair, Bresser,
  Mallincam, Meade, Ogma, Omegon, Orion StarShoot and others it makes): the maker's libraries and
  firmware are downloaded on request and checked before installing. Player One, SVBONY and ToupTek 🧪
- A camera PHD2 is using cannot be exposed, reconfigured or disconnected from the page 🧪
- Warning when two programs seem to be taking exposures on one camera 🧪. INDI has no notion of
  who owns a device, so other INDI programs are warned about, not blocked

### Compression relay (`indi_zrelay`)

For camera drivers that cannot compress images themselves. Try the driver's own Compression switch
first.

- An optional INDI driver offering a second port (7626) that sends FITS images compressed, pixels
  unchanged
- Enable, disable and move its port from any INDI client; a port in use is refused
- Also available on its own for other INDI servers ([relay-package](relay-package/README.md))
- KStars receiving these frames 🔧 **KStars** 0003 🧪, or the relay's **Unpatched clients** switch
- PHD2 receiving these frames 🔧 **PHD2** 0007, 0008, or point it at port 7624

## Alpaca (Windows and other ASCOM programs)

Cosmostro Alpaca Server, an INDI driver that is on by default. No patches needed, except for the
real gain values. Details in [its README](alpaca-driver/README.md). Used with SharpCap over
Tailscale; NINA 🧪.

- Telescope 🧪, camera, focuser 🧪, filter wheel 🧪 and rotator 🧪
- Discovery over IPv4 and IPv6
- Device numbers, address and port listed on the Devices tab, for programs that ask for them
- `ImageBytes` or JSON, with gzip when asked
- **Camera:** exposure and abort, binning, subframe, gain, offset, sensor and Bayer information,
  cooler and temperature 🧪, pulse guiding through the camera's guide port 🧪
- **Telescope:** slewing to coordinates and alt-az, sync, abort, park and unpark, find home,
  tracking and tracking rates, manual axis movement, pulse guiding, guide rates, side of pier,
  site and date
- **Focuser:** move, halt, position, temperature. **Filter wheel:** position and names.
  **Rotator:** move, sync, reverse, halt
- Real electrons per ADU and full well 🔧 **INDI** 3rd-party 0001 and 0002 (placeholders without)
- One Alpaca program holds a camera at a time; a camera PHD2 is guiding with is refused 🧪
- On, off, port and discovery settable from any INDI client
- Not offered: dome, cover/calibrator, switches, weather, safety monitor

## Focusing (experimental) 🧪

A **Focus** tab, for a camera and an absolute focuser on INDI. Tried only on simulated stars.
[How it works](docs/focuser.md). The included [simulator drivers](simulator-drivers/README.md)
make their own stars, with donuts, seeing and backlash, to try it with no telescope.

- Star size as multi-star FWHM; works with a single star
- Autofocus with a hyperbola fit: finds its own step size and direction, one exposure at each
  position, points off the curve taken again, backlash handled by always arriving from the same side
- The focuser goes back where it was if the run is stopped or fails
- Frame view, live figure, curve plot and manual in/out
- Not for relative-only focusers. Not for the camera PHD2 is guiding with

## Guiding (PHD2)

PHD2 runs on the appliance with no screen and is driven from the page. Ekos and other programs can also
connect to it on port 4400, over IPv4 or IPv6. Calibration, guiding and dithering on a real sky 🧪.

- Profiles: new, copy, delete, select. Calibration and darks belong to the profile
- **Guide** reuses the saved calibration. It is discarded when the camera, focal length, pixel size,
  binning or ST4/pulse guiding changes. Changing only the mount keeps it: clear it yourself
- Equipment: guide camera, pulse guiding or ST4, mount, pixel size (read from the camera),
  focal length, binning
- Connect, disconnect, loop, find a star, guide, dither, stop
- Changing the guide camera without PHD2 hanging on a question nobody can see 🔧 **PHD2** 0006
- Frame view with tap to select a star, exposure and gain
- Zoomed guide star and its brightness profile while guiding
- Error figures (RMS), SNR and star size, running log
- Calibration plot, clear calibration, flip after meridian
- Guiding algorithm settings
- Dark library built from the page, or imported from darks shot in Ekos
- Shows which clients are connected, and asks before stopping under them
- Activity bar showing exposures in progress, and a warning when frames stop arriving
- Reconnects equipment PHD2 lost and resumes looping or guiding 🧪 🛡️ PHD2 0002, 0005
- A stuck guide pulse does not hang guiding 🔧 **PHD2** 0003 🧪
- Mount or driver restarts do not crash PHD2 🛡️ PHD2 0002, 0004, 0005
- A slow network client receives whole messages 🛡️ PHD2 0001
- Compressed frames from the camera driver 🔧 **PHD2** 0007, 0008
- Calibration not cleared by a repeated "pixel size changed" 🔧 **PHD2** 0009
- Settings saved while running 🔧 **PHD2** 0010

## KStars and Ekos on your computer

Stock KStars works as an INDI client and can use the appliance's PHD2. These fixes are optional, are
**not** part of Cosmostro's install, and need KStars 3.8.6 built from source with the patch:

- Meridian flip no longer deadlocks after tracking loss 🔧 **KStars** 0001 🧪
- Ekos keeps reconnecting to PHD2 🔧 **KStars** 0002 🧪
- No crash loading compressed frames 🔧 **KStars** 0003

## Looking after the unit

- Name the unit: page heading, hostname and hotspot name together
- Health: power supply, temperature, card space, Wi-Fi, cable, USB sockets, USB power budget
- List of what is in each USB port. On a Pi 4 the USB 2 ports are not told apart: they show as one,
  and Reset switches them off and on together
- USB power budget (Raspberry Pi 4 and 5) 🧪: what the devices declare, or what you measured, against
  the Pi's shared limit (Pi 5: 1.6 A or 600 mA; Pi 4: 1.2 A); every device listed biggest first; a warning, shown even before signing
  in, that says how far over and which to move to a powered hub
- On a Pi 5, the voltage coming into it, and a warning when USB power was cut for drawing too much 🧪
- Switch to force the higher USB current limit (`usb_max_current_enable`, Pi 5) 🧪; needs a restart,
  and the page says so until then
- **Reset** a USB port without unplugging: refused while PHD2 is working, or for a port holding a
  drive. The port stays powered
- **Not possible on the Pi:** reading the current or voltage of one port, or switching off the power
  of one port. The budget uses declared figures, not measurements
- 12 V equipment is not seen or counted
- Download diagnostics, with passwords, locations and account names left out 🧪
- Logs kept across restarts
- Time zone, language and Wi-Fi country
- Reboot, shut down, log out
- Restore defaults: erases all configuration, as if new 🧪
- **Backup and restore** 🧪: one file with the settings, saved sites and networks (with their
  passwords, readable), guiding profiles, calibration, darks and driver settings. It can be restored
  from the first-password screen of a new or wiped unit. Not included: Tailscale sign-in, the SSH
  switch, camera makers' software and logs

## Security

- Default passwords must be changed before anything else works
- Admin password change; sessions end after 12 hours; 5 wrong passwords a minute from one address
- Allow list for INDI, Alpaca, the relay, PHD2 and SSH, enforced by the firewall 🧪; private and
  Tailscale addresses by default, edited under **System**
- **Status → Connections:** the addresses that connected, and those refused, for up to 7 days or
  since it started 🧪
- Web page over https open to any address once the default passwords are changed; to strangers who
  have not signed in it shows only the unit's name. Plain http is for local addresses only
- Protection against cross-site requests, DNS rebinding and framing; a strict content policy
- SSH off by default, switched on from the page with the admin password
- **INDI, Alpaca and PHD2 have no passwords.** Do not forward ports to the appliance from your router.
  What is and is not protected: [SECURITY.md](SECURITY.md)

## Installing and trying it

- One installer on stock Raspberry Pi OS Lite or Debian Trixie ([INSTALL.md](INSTALL.md)) 🧪;
  updating keeps your settings 🧪
- Raspberry Pi: built on a Pi 5. On a Pi 4 the web app, drivers and simulated guiding have run in a
  container; its installer 🧪
- 64-bit Intel and AMD mini PCs on Debian Trixie, with their own package 🧪. Wired-only when there is
  no Wi-Fi adapter; no USB budget limit, current limit switch, input voltage or power warning
  (greyed out on the page)
- Runs on any computer with simulated hardware: `python3 -m cosmostro --simulate`
