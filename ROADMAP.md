# Roadmap

Plans, not promises.

## The aim

Remote access to your equipment without vendor lock-in, over open protocols and with open devices.

Cosmostro will **not** become an imaging suite. Sequencing, scheduling, mosaics and stacking are done
well elsewhere, and stay with the software on your computer. Plate solving is here only to align the
mount. Precise polar alignment is not something Cosmostro will build itself.

## Planned

| Item | Size | What it is |
|---|---|---|
| PHD2's own window in the browser | Small | A switch, off by default, to see and use PHD2 itself, including its drift and polar alignment tools |
| Check at startup | Small | Say so when Cosmostro's or the bundle's files are damaged, as on a failing SD card |
| Update from the web page | Medium | Install a tagged version without SSH, and go back by itself if the new one does not start |
| Focusing | Experimental | Built: star size, autofocus, manual moves. To be proven on an artificial star, then the sky |
| Mini PC on real hardware | Small | 64-bit Intel and AMD on Debian Trixie are supported, with their own package. To be tried on a physical mini PC |

### PHD2's window

- Likely x11vnc and noVNC on the screen PHD2 already draws on, so turning it on does not restart
  PHD2 or stop guiding. All are OS packages; the bundle need not change. Xpra is the alternative.
- The hidden screen has to be made larger.
- Needs a password of its own, and stays behind the allow list: the window can reach files.

### Focuser

To do: try it on real optics (donut-shaped stars, seeing, backlash), large sensors on a Pi,
colour cameras; then temperature compensation and filter offsets if wanted.

### Mini PC

The package is published and the installer has been run in a virtual machine. To do: try it on a
physical mini PC, including a hotspot on its Wi-Fi adapter and USB cameras.

## Before any of it

Try what is already built on real hardware, a Pi and a mini PC, and under a real sky.
