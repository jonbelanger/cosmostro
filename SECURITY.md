# Security

## What protects the appliance

- The web page needs a login, and the default passwords must be replaced before anything can be done.
- Passwords are stored hashed. Guessing is limited to 5 tries a minute from one address.
- The session cookie is HttpOnly, SameSite=Strict and, over https, Secure. Changes also need a
  custom header and a matching Origin.
- A strict Content-Security-Policy, no framing, and only this appliance's own names are answered
  (against DNS rebinding).
- INDI, Alpaca, the relay, PHD2 and SSH are limited by the firewall to the allow list on the System
  tab. SSH is off until switched on.

## What it does not protect against

- The sign-in page shows, without a login, the unit's name, its devices and health, the mount's time
  and place, and its Alpaca and INDI addresses, to anyone on a local network or your tailnet. A
  visitor from the internet sees the name only.
- INDI, Alpaca and PHD2 have no passwords: every listed address, and every program on such a
  computer, has full control of the equipment. A web page open in a browser on a listed computer
  may be able to send commands to INDI.
- The https certificate is the appliance's own, so the browser cannot vouch for it on first use.
- The phone's sign-in window sends the admin password over plain http, inside the Wi-Fi's encryption.
- The cosmostro service runs as root.
- The firewall is put in place when cosmostro starts, a moment after the network is up.
- Anyone holding the SD card or disk can read and change everything on it.

## What to do

- Do not forward ports to the appliance from your router. To reach it from away, use Tailscale.
- Keep the allow list as short as your equipment needs.
- Keep SSH off when not in use.
- Update the operating system now and then (`sudo apt update && sudo apt full-upgrade`).

To report a problem, open an issue.
