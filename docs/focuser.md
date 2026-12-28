# Focusing in Cosmostro (experimental)

Autofocus on the **Focus** tab works with any INDI camera and absolute focuser. So far it has
been run only against simulators, not on a telescope.

## How it works

1. **Measure.** Each frame gives the median full width at half maximum (FWHM) of up to 25
   stars. A donut's hole is filled in first, so a star far from focus measures as its outer size.
2. **Find a step size.** It moves a little, and doubles the move until the stars change by 15%.
3. **Sample.** It takes points on both sides until the stars are clearly larger than at the
   smallest. Each position gets one exposure.
4. **Fit.** Defocus follows a hyperbola: FWHM² is a parabola in focuser position, so the
   fit is solved directly. Points that miss the curve by more than 12% are taken again.
5. **Check.** It moves to the best position and takes one more frame.

It always arrives from below, so backlash is the same every time. If you stop it, or it fails,
the focuser goes back to where it started.

One exposure per position is enough when it is long enough to average out the seeing: a few
seconds. Very short exposures make the points scatter.

## Out of focus

One star from the [simulators](../simulator-drivers/README.md), enlarged four times. Best focus
is at 25000.

| 25000 | 26000 | 28000 | 30000 | 33000 |
|---|---|---|---|---|
| ![in focus](images/star-25000.png) | ![26000](images/star-26000.png) | ![28000](images/star-28000.png) | ![30000](images/star-30000.png) | ![33000](images/star-33000.png) |
| 2.6 px | 4.3 px | 11.3 px | 19.8 px | 31.4 px |

A whole frame at 29000:

![Donuts across the frame](images/frame-donuts.png)

The same field in focus:

![The field in focus](images/frame-focus.png)

A corner star in focus, without and with coma:

| Without | With |
|---|---|
| ![round](images/corner-plain.png) | ![with a tail](images/corner-coma.png) |

## Two runs

Both under a real `indiserver` (INDI 2.2.6.1) with 2 second exposures.

| | Donuts, seeing, backlash | Every effect on |
|---|---|---|
| Start position | 30000 | 21000 |
| Points | 14 | 14 |
| Result | 24979 | 24866 |
| Distance from 25000 | 21 steps | 134 steps |
| FWHM at the end | 2.7 px | 3.0 px |
| Time | 42 s | 46 s |

![Curve with donuts, seeing and backlash](images/curve-default.svg)

![Curve with every effect on](images/curve-all.svg)

With tilt and curvature on, no single position is sharp across the whole sensor, and 25000 is
only the focus of the centre. The 134 steps are not all error.

## What this does not show

The simulated optics are kinder than real ones. There are no diffraction spikes, no
collimation error, no mirror shift, no passing cloud and no tracking error. A run on a real
telescope or artificial star is the test that is still missing.
