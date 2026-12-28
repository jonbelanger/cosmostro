# Cosmostro simulators

Two INDI drivers for trying focusing with no telescope:

| Device | Driver |
|---|---|
| Cosmostro CCD Simulator | `indi_cosmostro_ccd` |
| Cosmostro Focuser Simulator | `indi_cosmostro_focus` |

`install.sh` installs both. They make their own stars, so no star catalog is needed.
The code is in [`cosmostro/simulator.py`](../cosmostro/simulator.py).

## Use

1. On **Devices**, add both simulators and connect them.
2. On **Focus**, choose them and press **Autofocus**.

The camera follows the focuser named under **Options → Snoop devices**. Best focus starts at
position 25000. Both also work from any other INDI client, such as KStars.

## Guiding

The stars move, so PHD2 can calibrate and guide, either way:

- **Through the mount's driver:** add the stock **Telescope Simulator**. The camera follows where
  that mount says it really points, guide pulses and periodic error included.
- **ST4:** the camera has a guide port of its own. Its rate is under Optics (0.5 x sidereal).

The Telescope Simulator starts at the celestial pole and not tracking, where guiding cannot be
calibrated. When the camera finds it there, it slews it to the equator, which also sets it
tracking. Give the slew half a minute before calibrating. The switch is **Mount** under
Simulation; this needs indiserver on its usual port, 7624.

On pier side West, east and west are mirrored, as a camera that has gone over with the tube would
see them, so that PHD2's turned calibration still fits.

Set the focal length under Optics to the one entered for the guide scope (400 mm at first).

## Settings

On the device screen, under **Simulation**. Press **Save** under Configuration to keep them.

### Camera effects

| Switch | On at first | What it does | Amount (under Optics) |
|---|---|---|---|
| Donuts | yes | Out-of-focus stars are rings, as with a reflector or SCT | Obstruction, part of the diameter (0.35) |
| Seeing jitter | yes | Star size changes from frame to frame, less on long exposures | Percent (6) |
| Coma | no | Stars away from the centre grow a tail | Pixels at the corners (3) |
| Sensor tilt | no | Best focus differs between left and right | Steps, edge to edge (600) |
| Field curvature | no | Best focus differs between centre and corners | Steps at the corners (800) |
| Lopsided curve | no | Stars grow faster above focus than below | Extra part (0.4) |

Also under Optics: best focus position, star size in focus, blur per step, number of stars and
read noise.

### Focuser

| Switch or setting | At first | What it does |
|---|---|---|
| Backlash | on | The optics lag the motor after it changes direction |
| Backlash (steps) | 150 | How much slack |
| Speed (steps a second) | 8000 | How fast it moves |

**Where the optics are** shows the position the camera sees.

## What it does not do

- Not a star map: the same stars wherever the mount points. A slew brings them back into place.
- No field rotation, and no backlash in the mount beyond what the mount simulator has.
- No filters, cooling or gain.
- The optics are simple shapes, not a ray trace: no spider vanes, pinched optics or
  collimation error.
- With a different focuser driver the camera follows its motor position, without backlash.
