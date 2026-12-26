# indi-zrelay

An INDI driver that compresses images for drivers that cannot do it themselves. It offers the
INDI server on a second port, over IPv6 as well as IPv4, and sends FITS images from that port as
`.fits.fz`, the format a driver with Compression turned on sends. Pixels arrive unchanged.

Most camera drivers have their own Compression switch: try that first.

The client must read `.fits.fz`. KStars 3.8.6 does. PHD2 needs a release newer than 2.6.14
(commit 84ef5e4), or point it straight at indiserver's own port.

**Unpatched KStars 3.8.6 or PHD2 will crash on these frames**, because they read `size` bytes (the
unpacked length) from the shorter compressed data. Fix the client (`bloblen` in PHD2's
`cam_indi.cpp`, `getBlobLen()` in KStars' `indicamera.cpp`), or start the relay with
`ZRELAY_SHORT_SIZE=1` (`--short-size`), which declares the compressed length as the size. That
departs from INDI, so it is off by default.

Needs Python 3 and `fpack` (Debian package `libcfitsio-bin`).

## Install

    sudo install -m 755 indi_zrelay /usr/bin/
    sudo install -m 644 indi_zrelay.xml /usr/share/indi/

## Use

    indiserver indi_simulator_ccd indi_zrelay

Point KStars or any INDI client at port **7626** instead of 7624. To keep clients on 7624, run
indiserver on another port:

    ZRELAY_LISTEN=7624 ZRELAY_SERVER=127.0.0.1:7625 indiserver -p 7625 indi_simulator_ccd indi_zrelay

Its properties, in any INDI client:

| Property | Does |
|---|---|
| Relay: Enabled / Disabled | Stops or starts listening. Disabling drops its clients |
| Listening port | Moves it. Refused, with an error in the log, if the port is taken |
| Unpatched clients | The `size` workaround described above |
| Configuration: Load / Save / Default | Changes are also saved as you make them |

Disconnecting the device does not stop the relay, because Ekos disconnects every device when a
profile stops and the relay may be its own link. Only clients on local networks are accepted
unless `ZRELAY_ALLOW_ANY=1`: INDI has no password.

It also runs without indiserver starting it (`indi_zrelay --help`), and `--forward6 4400` gives
IPv6 access to PHD2's IPv4-only server.

## Status

Version 0.5.0's compression is tested with generated images and `fpack` 4.6. It has not been
tried with KStars.

## Licence

Apache License 2.0. Copyright 2026 Jon Belanger. See LICENSE and NOTICE.
