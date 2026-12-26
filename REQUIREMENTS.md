# cosmostro: Appliance Requirements

Revised 2026-12-25. Replaces the "AstroAP WiFi Mode Manager" handoff, kept in `REQUIREMENTS.v1.md`.

Items marked **(proposed)** are suggestions not yet confirmed.

## 1. Purpose

A Raspberry Pi 5, bolted to a telescope, serving its equipment as INDI devices. KStars/Ekos runs on a
laptop and orchestrates the telescope. The appliance manages the devices; Ekos just connects to them.

It must be fully usable headless: image the card, power it on, and configure it in the field with only the appliance and a phone. No keyboard or monitor is ever assumed.

## 2. Phases

1. **Appliance configuration** (now): networking, hotspot, web config page, device settings, image.
2. **Astronomy**: INDI device management and PHD2.

## 3. Target environment

- Hardware: Raspberry Pi 5, onboard Wi-Fi (one radio) and Ethernet.
- OS: Raspberry Pi OS 64-bit (Trixie), NetworkManager **(proposed)**.
- No internet is required for any function.
- Physical button and status LED are optional. Everything works without them.

## 4. Networking

### 4.1 Hotspot (default)
- **N1.** With no known network, including first boot, the Pi starts a WPA2 hotspot.
- **N2.** Name `cosmostro`, password `cosmostro`. Addresses `fd63:6f73:6d6f::1/64` (advertised to clients) and `192.168.4.1/24` (DHCP). The name is also the default hostname.
- **N3.** Hotspot name and password can be changed on the config page.
- **N4.** Joining the hotspot opens the config page automatically (captive portal), where the phone or laptop supports it. It is also reachable at the fixed address.
- **N5.** The captive portal must not interfere with INDI or PHD2 traffic.

### 4.2 Wi-Fi client
- **N6.** Scan for networks and connect, including hidden and open networks.
- **N7.** Remember several networks. List, reorder and forget them.
- **N8.** At boot, join a known network if one is in range, otherwise start the hotspot. No button is needed for this or for recovery.
- **N9.** A failed connection, or a link lost for 60 to 120 s (configurable), falls back to the hotspot.
- **N10.** While in hotspot mode, look for known networks only when no client is connected.
- **N11.** Saving a network does not switch to it. Switching can be requested from the config page. A manually chosen hotspot mode persists across reboots.
- **N12.** Set the Wi-Fi country. The image ships with a preset so the hotspot starts on first boot.

### 4.3 Wired and IP
- **N13.** The Pi may be wired to the internet. It shares that connection with hotspot clients.
- **N14.** IPv6 is the default, with IPv4 alongside. Clients autoconfigure from a private prefix; IPv6 internet is reached by NAT through the uplink, so no prefix delegation is needed.
- **N15.** Wired port: automatic, static, or share (serve addresses to a directly connected device) **(proposed)**.
- **N17.** A separately powered add-on Wi-Fi adapter is preferred over the onboard radio when fitted.
- **N16.** Reachable by name (`cosmostro.local`) **(proposed)**.

## 5. Web config page

- **W1.** https, with the Pi's own certificate; port 80 redirects to it. Works on a phone, dark theme, loads with no internet (no external fonts or scripts).
- **W2.** Status: mode, IP addresses, connected network, last switch.
- **W3.** Wi-Fi and IP settings from section 4.
- **W4.** Set hostname, timezone and locale.
- **W5.** Reboot and shut down.
- **W6.** The phone is the authority on time and place in the field. Opening the page on it sets the
  Pi's clock and time zone when there is no internet time. Location comes from the phone's GPS (over
  https, with the Pi's own certificate), pasted coordinates or a saved site. Both are written to each
  mount when it connects (INDI `TIME_UTC`, `GEOGRAPHIC_COORD`), and the page shows whether the Pi and
  the mount have them.
- **W10.** Restore defaults, confirmed with the admin password: a complete configuration wipe, back to
  the original image, including every Wi-Fi network, guiding profiles, calibration, darks and driver
  settings. The Pi restarts as hotspot `cosmostro` / `cosmostro`.
- **W13.** QHY's and ZWO's libraries and firmware are not shipped. The page downloads them on request,
  checked file by file; the buttons are grey without internet.
- **W12.** Remote access through Tailscale: installed but off; connect, sign in, disconnect and sign out
  from the page. Restore defaults forgets the sign-in.
- **W11.** Devices on the hotspot (or a shared wired port) get internet only after signing in to
  cosmostro. Reaching the Pi itself needs no sign-in.
- **W7.** Login `admin` / `admin`. Both this and the hotspot password must be changed before anything else. The page suggests saving them in a password manager.
- **W8.** Only local addresses are served, so the page is not open to the internet over IPv6.
- **W9.** Connectivity test: router, DNS and internet in turn.

## 6. Optional button and LED

- **B1.** Holding the button (default BCM 17) for 2 s toggles hotspot and client mode. Short presses are ignored.
- **B2.** LED (default BCM 27): 3 slow blinks hotspot, 6 fast client, rapid switching, 2 long error or fallback.
- **B3.** Neither needs to be detected. An unfitted button reads the same as an unpressed one.
- Mode changes never require a reboot.

## 7. Astronomy (phase 2)

- **A1.** The Pi runs the INDI server (port 7624). Ekos on the laptop connects in remote mode.
  KStars does not run on the Pi.
- **A2.** The web page adds and removes drivers, connects devices, edits and saves their settings, and
  restores them after a reboot.
- **A3.** Camera: ASI294MC Pro. The ZWO driver is built from `indi-3rdparty` (`build-stack.sh`); ZWO's
  library licence permits redistribution with its notice.
- **A3a.** Guide camera: an older QHY5 (USB 1856:0011 before firmware load), `indi-qhy` driver.
  The Pi needs a 5 V 5 A supply: on 2 A and 3.1 A adapters this camera dropped off USB.
- **A4.** PHD2 runs on the Pi on a hidden display and is set up and driven from the web page's Guide
  tab. No remote desktop. Ekos uses it as its external guider, including for dithering.
- **A5.** Image data must reach the laptop, at **bin 1**. Transfer speed is the main thing to test and
  fix: camera drivers compress losslessly themselves (their Compression setting), and a better link
  (cable or add-on Wi-Fi adapter) is the other half. See `KSTARS_TRANSFER.md`.
- **A6.** Sequence images are not kept on the Pi: its disk would fill.
- **A7.** Changes to PHD2, INDI or KStars are patch files applied to a pinned upstream release and
  compiled by us. No forks.
- **A8.** INDI and PHD2 must work over IPv6. PHD2 does (port 4400). **INDI does not at present:**
  clients connect straight to `indiserver` on 7624, which is IPv4 only.
- **A13.** The compression relay is kept for drivers that cannot compress. It sends `.fits.fz`, the
  format native compression sends. It is not installed on the appliance; it is a standalone download
  (`package-relay.sh`), an INDI driver (`indi_zrelay`), licensed Apache 2.0.
- **A14.** The Guide tab builds PHD2 dark libraries on the Pi, or imports darks shot in Ekos.
- **A10.** Interoperate with every INDI client. The appliance must not depend on the laptop to keep
  devices and guiding running; a sequence stopping when the laptop fails is acceptable.
- **A11.** No remote desktop or tunnels (audit rule 8).
- **A12.** Pin the most stable releases (`versions.env`), accepted only after tests pass on the Pi.
- **A15.** The appliance's servers must be extremely stable for remote clients. INDI, Ekos and
  PHD2 are audited (`AUDIT.md`); fixes stay in this project as `patches/`.
- **A9.** All features must work. Versions may trail the latest. Needs a written test list and real
  equipment.

## 8. Out of scope

Proxy settings, and VPNs other than Tailscale (W12).

## 9. Open questions

- **Decided:** SSH is off by default, with a switch under System.
- Which add-on Wi-Fi adapter? It must support access point mode on Linux.
- PHD2 Guiding Assistant and bad-pixel maps have no remote API: needed?
- Which INDI and PHD2 versions are the baseline, and which KStars version does the laptop run?
- Which mount, focuser, filter wheel and guide camera?

## 10. Acceptance tests (real hardware)

1. Fresh image, no configuration: hotspot `cosmostro` appears, a phone joins, the config page opens.
2. Add a home network and switch: the Pi joins in under 30 s and is reachable by name.
3. Power cycle away from that network: the hotspot returns with no button press.
4. Wrong password: falls back to the hotspot.
5. Router powered off while connected: falls back to the hotspot.
6. Ethernet connected to internet: hotspot clients can reach the internet.
7. Button and LED absent: tests 1 to 6 still pass.
8. Everything except test 6 works with no internet.
