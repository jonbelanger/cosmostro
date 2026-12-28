# Cosmostro Alpaca Server (`indi_cosmostro_alpaca`)

ASCOM Alpaca access to the equipment on your INDI server, as an ordinary INDI driver. Add it,
and Alpaca programs find your cameras, mount, focuser, filter wheel and rotator by themselves,
while Ekos, PHD2 and other INDI clients carry on using the same hardware.

Written from scratch for [cosmostro](../README.md) to run well on small computers such as a
Raspberry Pi.

## Features

- **Five device types:** telescope, camera, focuser, filter wheel and rotator.
- **Binary image transfer (`ImageBytes`)**, so a 16-bit frame goes over the network as 16-bit
  pixels and not as a wall of JSON text. JSON is still there for clients that want it.
- **Shared memory from indiserver**, so frames are not base64-encoded just to cross from one
  program to another on the same computer.
- **gzip when the client asks for it.**
- **Images the right way up.** Rows are flipped only when the frame says it is bottom-up.
- **Gain and offset on ZWO cameras too**, which keep them among their general controls.
- **Real electrons per ADU and full well** where the [patched camera drivers](../patches/README.md)
  provide them. Without them these two are placeholders.
- **Standard ASCOM error codes**, so a client can tell "not connected" from "not supported".
- **Discovery that answers where it was asked:** IPv4 and IPv6, replies leave by the interface the
  question arrived on, and IPv6 is joined again as hotspot, Wi-Fi and cable come and go.
- **HTTP over both IPv4 and IPv6**, matching what discovery advertises.
- **Local network and Tailscale only.** Alpaca has no login, so other addresses are not served.
- **One camera, one program at a time.** The first Alpaca program to take a picture holds the
  camera until it has been quiet for 15 seconds. A camera PHD2 is guiding with is refused.
- **Stays up.** The server runs in its own process and is restarted if it dies. A client
  disconnecting (Ekos does this when a profile stops) does not switch it off.

## Settings

In any INDI control panel, under **Cosmostro Alpaca Server**:

| Property | Meaning | Default |
|---|---|---|
| Server | On or off | On |
| Listening | HTTP port. A port already in use is refused, not silently lost | 11111 |
| Discovery | Answer Alpaca discovery on UDP 32227 | On |

Changes are saved at once, in `~/.indi/cosmostro_alpaca.json`. Device numbers and unique ids are
kept too, so clients find the same device again after a restart.

A program that asks for a device number instead of finding devices by itself needs the number of
that kind of device: camera 0, camera 1, telescope 0 and so on. cosmostro's **Devices** tab lists
them under **Alpaca devices** with the address and port, and so does the server's own page at
`http://<address>:11111/`. cosmostro also shows its addresses at the top of every page.

On Windows, give ASCOM the IP address, IPv4 or IPv6: it does not accept a Tailscale name. Over
Tailscale, discovery does not find the server, so enter the address.

## Install

`install.sh` in the folder above does it: the code goes to `/opt/cosmostro`, the launcher in this
folder to `/usr/bin`, and the driver list entry to `/usr/share/indi`. It needs Python 3 and, for
the pixel loop, `gcc`.

## Compared with `indi_alpaca_server`

Checked against the source of the server bundled with INDI, commit `3ad1167` (25 December 2026).

| | `indi_alpaca_server` | Cosmostro Alpaca Server |
|---|---|---|
| Device types | Telescope, camera, focuser | Also filter wheel and rotator |
| Image transfer | JSON only | `ImageBytes` or JSON |
| Vertical orientation | Every frame flipped | Flipped only if bottom-up |
| Camera error numbers | `1` | ASCOM codes |
| HTTP listens on | `0.0.0.0` (IPv4) | IPv4 and IPv6 |
| IPv6 discovery group | Joined at start, on one default interface | Every interface, rejoined as they change |
| Who may connect | Anyone who can reach the port | Local network and Tailscale |

## Status

Tested against a simulated INDI server, and tried with a ZWO ASI294MC Pro, a QHY5-M, CCDciel and
SharpCap (on Windows, over Tailscale, with the QHY5-M). Mounts, focusers, filter wheels and rotators
have not been tried on real hardware, and NINA has not been tried yet.
