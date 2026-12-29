# Patches

Against INDI and its 3rd-party drivers v2.2.6.1, PHD2 v2.6.14 and KStars 3.8.6 (`stable-3.8.6`). Apply with `git apply`.
Free for anyone to use, including the projects they change, each under that project's license.
Some are backports of other people's upstream work, as marked: credit for those is theirs.
Several narrow a problem and do not remove it; the patch says so. Most have not been tried against
real equipment.

## INDI (LGPL-2.1-or-later)

| Patch | Fixes |
|---|---|
| 0001 | Camera drivers crash on the second exposure in native transfer format |
| 0002 | Crash in the video stream preview (backport; author Jasem Mutlaq) |
| 0004 | Local clients never used shared memory for images: the localhost test was always false |
| 0005 | `indiserver` refused or silently lost FIFO commands sent back to back, so a driver could fail to start. Linux only |

## INDI 3rd-party drivers (LGPL-2.1-or-later; parts of the DSLR driver GPL-2.0-or-later)

| Patch | Fixes or adds |
|---|---|
| 0001 | ZWO: electrons per ADU and full well (`CCD_GAIN_INFO`), and the `EGAIN` FITS keyword. Unknown when binned or in RGB24/Y8. Full well is where the ADC clips, not a measured well depth. On colour cameras, set white balance to 50/50 or the values hold for green only |
| 0002 | QHY: full well (`CCD_GAIN_INFO`), on cameras whose library has the curve. No electrons per ADU: the library does not say what an ADU is |
| 0003 | DSLR: no exposure was possible until a pixel size was set, which could not be set before an exposure |
| 0004 | DSLR: a picture that never arrived froze the driver for good, because the camera's own notices kept the wait alive |
| 0005 | DSLR: disconnecting during an exposure left it marked as running, and the next connection waited for it |
| 0006 | Canon bulb exposures closed about 20 to 50 ms early, so the raw file recorded a whole second less. Measured on an EOS 550D only |
| 0007 | DSLR: a camera unplugged or switched off still showed as connected, and every exposure failed. Linux only |

## PHD2 (BSD-3-Clause)

| Patch | Fixes |
|---|---|
| 0001 | A slow network client got half a message from the event server |
| 0002 | Crash if the camera driver restarts during a capture |
| 0003 | Waiting for ever on a guide pulse from a driver that stopped answering |
| 0004 | Crash if the mount goes away during a slew |
| 0005 | A removed INDI device was disconnected from the wrong thread |
| 0006 | A popup nobody can see hangs an unattended PHD2 (`PHD2_UNATTENDED`) |
| 0007 | Load `.fits.fz` frames from INDI (backport; author MichaelJEvan) |
| 0008 | Reading past the end of a compressed frame |
| 0009 | "Pixel size changed" repeated on every connect, clearing the calibration each time |
| 0010 | Settings were lost when PHD2 was stopped as a service or lost power |

## KStars/Ekos (GPL-2.0-or-later)

| Patch | Fixes |
|---|---|
| 0001 | Meridian flip deadlock after tracking loss (backport) |
| 0002 | Ekos gave up reconnecting to PHD2 after 30 seconds |
| 0003 | Crash loading a compressed frame: the unpacked length was used |
