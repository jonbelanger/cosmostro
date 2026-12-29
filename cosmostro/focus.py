"""Focusing from multi-star FWHM and a curve fit. Experimental.

One exposure at each focuser position, long enough to average out the seeing (a few seconds);
a point that does not fit the curve is taken again. Standard library only."""

import base64
import logging
import math
import statistics
import threading
import time
from array import array

from .alpaca import images
from .alpaca.indi import Indi
from .netbase import NetError
from .phd2 import stretched_png

log = logging.getLogger("cosmostro")

TILE = 32
BOX = 48            # half the side of the box first cut around a star; grows for big donuts
MOST_BOX = 192
MOST_STARS = 25
EXPOSURE, POSITION = "CCD_EXPOSURE", "ABS_FOCUS_POSITION"
ARM = 1.6           # the curve must rise this far above its lowest, on both sides
CHANGE = 0.15       # a probe must change the star size this much to say anything
MOST_POINTS = 20
OUTLIER = 0.12      # a point this far off the curve, as a fraction, is taken again


class Aborted(NetError):
    pass


# -- measuring ---------------------------------------------------------

def _cut(width, height, pixels, x, y, half):
    x0, y0 = max(0, x - half), max(0, y - half)
    x1, y1 = min(width, x + half + 1), min(height, y + half + 1)
    return x0, y0, [pixels[row * width + x0:row * width + x1] for row in range(y0, y1)]


def _star(width, height, pixels, x, y, background, noise, bin2):
    """(x, y, fwhm, peak) of the star around x, y, or None if there is no whole star there."""
    half = BOX
    while True:
        x0, y0, rows = _cut(width, height, pixels, x, y, half)
        if bin2:  # a colour camera: average each 2x2 cell of the colour filter
            rows = [[(a[i] + a[i + 1] + b[i] + b[i + 1]) / 4 for i in range(0, len(a) - 1, 2)]
                    for a, b in zip(rows[0::2], rows[1::2])]
        top = sorted((v for row in rows for v in row), reverse=True)[:2]
        peak = sum(top) / len(top) - background
        if peak < 6 * noise:
            return None
        level = background + peak / 2
        h, w = len(rows), len(rows[0])
        start = max((rows[j][i], i, j) for j in range(h) for i in range(w))
        # The pixels above half the peak that hang together with the brightest one. A donut's
        # hole is filled in below, so a star far from focus measures as its outer size.
        seen, todo = {(start[1], start[2])}, [(start[1], start[2])]
        while todo:
            i, j = todo.pop()
            for n in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                if n not in seen and 0 <= n[0] < w and 0 <= n[1] < h and rows[n[1]][n[0]] > level:
                    seen.add(n)
                    todo.append(n)
        if not any(i in (0, w - 1) or j in (0, h - 1) for i, j in seen):
            break
        if half >= MOST_BOX:
            return None  # runs off the frame, or too big to be a star
        half *= 2
    if len(seen) < 3:
        return None  # a hot pixel or a cosmic ray
    lines = {}
    for i, j in seen:
        lo, hi = lines.get(j, (i, i))
        lines[j] = (min(lo, i), max(hi, i))
    filled = [(i, j) for j, (lo, hi) in lines.items() for i in range(lo, hi + 1)]
    total = cx = cy = 0.0
    for i, j in filled:
        value = max(0.0, rows[j][i] - background)
        total, cx, cy = total + value, cx + value * i, cy + value * j
    cx, cy = cx / total, cy / total
    area = len(filled)
    if area < 200:  # count quarter pixels of the interpolated edge: small stars need the precision
        inside = set(filled)
        edge = {(i + a, j + b) for i, j in inside for a in (-1, 0, 1) for b in (-1, 0, 1)}
        count = 0
        for i, j in edge:
            if not (0 < i < w - 1 and 0 < j < h - 1):
                continue
            for dy in (-0.375, -0.125, 0.125, 0.375):
                top_y, fy = (j - 1, 1 + dy) if dy < 0 else (j, dy)
                for dx in (-0.375, -0.125, 0.125, 0.375):
                    left, fx = (i - 1, 1 + dx) if dx < 0 else (i, dx)
                    upper = rows[top_y][left] * (1 - fx) + rows[top_y][left + 1] * fx
                    lower = rows[top_y + 1][left] * (1 - fx) + rows[top_y + 1][left + 1] * fx
                    count += upper * (1 - fy) + lower * fy > level
        area = count / 16
    scale = 2 if bin2 else 1
    return (x0 + cx * scale, y0 + cy * scale, 2 * math.sqrt(area / math.pi) * scale,
            peak + background)


def measure(width: int, height: int, pixels, full: int = 65535, bayer: bool = False) -> dict:
    """{fwhm, stars, saturated}: the median FWHM in pixels of the stars found, or None."""
    sample = sorted(pixels[::97])
    background = sample[len(sample) // 2]
    noise = max(1, sample[int(len(sample) * 0.84)] - background)
    peaks = []
    for ty in range(0, height - TILE + 1, TILE):
        lines = [pixels[y * width:(y + 1) * width] for y in range(ty, ty + TILE)]
        for tx in range(0, width - TILE + 1, TILE):
            top = [max(line[tx:tx + TILE]) for line in lines]
            best = max(top)
            if best > background + 8 * noise:
                row = top.index(best)
                peaks.append((best, tx + lines[row][tx:tx + TILE].index(best), ty + row))
    found, saturated = [], 0
    for best, x, y in sorted(peaks, reverse=True):
        if len(found) >= MOST_STARS:
            break
        if any(abs(x - sx) <= max(TILE, 2 * f) and abs(y - sy) <= max(TILE, 2 * f) for sx, sy, f, _ in found):
            continue  # part of a star already measured
        if best >= full * 0.97:
            saturated += 1
            continue
        star = _star(width, height, pixels, x, y, background, noise, bayer)
        if star:
            found.append(star)
    if not found:
        return {"fwhm": None, "stars": 0, "saturated": saturated}
    sizes = [s[2] for s in found]
    middle = statistics.median(sizes)
    spread = statistics.median(abs(s - middle) for s in sizes) * 1.48
    kept = [s for s in sizes if abs(s - middle) <= max(3 * spread, 0.25 * middle)]
    return {"fwhm": statistics.median(kept), "stars": len(kept), "saturated": saturated}


# -- the curve ---------------------------------------------------------

def _solve(matrix, vector):
    n = len(vector)
    rows = [list(row) + [v] for row, v in zip(matrix, vector)]
    for c in range(n):
        pivot = max(range(c, n), key=lambda r: abs(rows[r][c]))
        rows[c], rows[pivot] = rows[pivot], rows[c]
        if abs(rows[c][c]) < 1e-12:
            return None
        for r in range(c + 1, n):
            factor = rows[r][c] / rows[c][c]
            rows[r] = [a - factor * b for a, b in zip(rows[r], rows[c])]
    out = [0.0] * n
    for r in range(n - 1, -1, -1):
        out[r] = (rows[r][n] - sum(rows[r][c] * out[c] for c in range(r + 1, n))) / rows[r][r]
    return out


def fit(points) -> dict:
    """points is [(position, fwhm)]. Defocus gives a hyperbola, fwhm² = c + b·x + a·x², which is
    a parabola in fwhm², so it is solved directly. {best, fwhm, a, b, c, centre, scale} or None."""
    if len({p for p, _ in points}) < 3:
        return None
    centre = statistics.mean(p for p, _ in points)
    scale = max(abs(p - centre) for p, _ in points) or 1
    sums = [0.0] * 5
    right = [0.0] * 3
    for position, size in points:
        x, weight = (position - centre) / scale, 1 / size ** 4  # even weight for relative errors
        for k in range(5):
            sums[k] += weight * x ** k
        for k in range(3):
            right[k] += weight * size ** 2 * x ** k
    solved = _solve([[sums[i + j] for j in range(3)] for i in range(3)], right)
    if not solved or solved[2] <= 0:
        return None
    c, b, a = solved
    x = -b / (2 * a)
    lowest = c + b * x + a * x * x
    if lowest <= 0:  # noise can take the floor below nothing
        lowest = min(size for _, size in points) ** 2 / 4
    return {"best": centre + x * scale, "fwhm": math.sqrt(lowest), "a": a, "b": b, "c": c,
            "centre": centre, "scale": scale}


def curve(found: dict, position: float) -> float:
    x = (position - found["centre"]) / found["scale"]
    return math.sqrt(max(0.0, found["c"] + found["b"] * x + found["a"] * x * x))


def autofocus(start: int, low: int, high: int, sample, note=lambda text: None) -> tuple:
    """sample(position) moves there and returns the FWHM, or None for no stars.
    Returns (best position, fit, points). The step size is found by probing."""
    points = {}

    def take(position):
        position = max(low, min(high, int(round(position))))
        if position not in points:
            size = sample(position)
            if size is not None:
                points[position] = size
            return size
        return points[position]

    first = take(start)
    if first is None:
        raise NetError("No stars found. Start nearer to focus, or lengthen the exposure.")
    step = max(2, (high - low) // 500)
    note("Finding the step size")
    while True:
        probe = start + step if start + step <= high else start - step
        size = take(probe)
        if size is None:  # went so far that the stars faded away
            step //= 2
        elif abs(size - first) >= CHANGE * min(size, first):
            break
        else:
            step *= 2
        if step < 2 or step > (high - low) // 2:
            raise NetError("Moving the focuser does not change the stars enough to focus")

    edges = {-1: False, 1: False}  # no more to be had on that side
    while len(points) < MOST_POINTS:
        order = sorted(points)
        best = min(order, key=points.get)
        lowest = points[best]
        need = {side: not edges[side] and (
            sum(1 for p in order if (p - best) * side > 0) < 3
            or points[order[0 if side < 0 else -1]] < ARM * lowest) for side in (-1, 1)}
        if not need[-1] and not need[1]:
            break
        side = -1 if need[-1] else 1
        end = order[0] if side < 0 else order[-1]
        position = max(low, min(high, end + side * step))
        note("Sampling the curve")
        if position == end or take(position) is None:
            edges[side] = True

    found = fit(list(points.items()))
    if not found:
        raise NetError("No curve fits these points. Lengthen the exposure and try again.")
    off = [p for p, size in points.items() if abs(size - curve(found, p)) > OUTLIER * curve(found, p)]
    for position in off[:4]:
        note("Checking a point again")
        again = sample(position)
        if again is not None:
            points[position] = (points[position] + again) / 2
    found = fit(list(points.items())) or found
    if not min(points) <= found["best"] <= max(points):
        raise NetError("Best focus is outside the positions tried. Check the focuser's travel.")
    return int(round(found["best"])), found, points


# -- the equipment -----------------------------------------------------

class Focus:
    def __init__(self, address: str, guiding_camera=lambda: ""):
        self.address, self.guiding_camera = address, guiding_camera
        self.indi = None
        self.lock = threading.Lock()  # one job at a time
        self.stop_asked = threading.Event()
        self.state, self.message = "idle", ""
        self.points, self.fit, self.last = [], None, None
        self.frame_count, self.preview = 0, ""
        self.blob = None
        self.got = threading.Event()

    # -- INDI ----------------------------------------------------------

    def _client(self):
        if not self.indi:
            self.indi = Indi(self.address)
            self.indi.blob_listeners.append(self._blob)
            self.indi.start()
            self.indi.wait(lambda: self.indi.props, 5)
            time.sleep(0.5)  # the rest of the definitions
        return self.indi

    def _blob(self, device, name, data, form, size):
        if device == self.camera and name == "CCD1" and not self.got.is_set():
            try:
                self.blob = images.decode(data, form, size)
            except (ValueError, KeyError, OSError) as e:
                self.blob = str(e)
            self.got.set()

    camera = ""
    frame = None

    def equipment(self) -> dict:
        indi = self._client()
        cameras = [d for d in indi.devices() if indi.prop(d, EXPOSURE)]
        focusers = []
        for device in indi.devices():
            prop = indi.prop(device, POSITION)
            if prop:
                name = next(iter(prop.values))
                low, high = prop.ranges.get(name, [0, 0])[:2]
                focusers.append({"name": device, "position": int(prop.values[name]),
                                 "min": int(low), "max": int(high) or 100000})
        return {"cameras": cameras, "focusers": focusers}

    def status(self) -> dict:
        found = self.equipment()
        return {**found, "state": self.state, "message": self.message, "frame": self.frame_count,
                "last": self.last, "points": sorted(self.points),
                "curve": self._drawn(), "best": self.fit and self.fit["best"]}

    def _drawn(self):
        if not self.fit or not self.points:
            return []
        low, high = min(self.points)[0], max(self.points)[0]
        return [[p, curve(self.fit, p)] for p in (low + (high - low) * i / 60 for i in range(61))]

    def _check(self):
        if self.stop_asked.is_set():
            raise Aborted("Stopped")

    def expose(self, camera: str, seconds: float, measured: bool = True):
        """Take a frame, kept in self.frame. measured: also find the stars and make the preview,
        which takes a while for a large picture."""
        indi = self._client()
        if camera == self.guiding_camera():
            raise NetError("PHD2 is using that camera. Press Stop on the Guide page first.")
        if not indi.prop(camera, EXPOSURE):
            raise NetError("The camera is not connected")
        if indi.busy(camera, EXPOSURE):
            raise NetError("The camera is in use by another program")
        self.camera = camera
        indi.want_blobs(camera)
        restore = indi.on(camera, "UPLOAD_MODE")
        if restore == "UPLOAD_LOCAL":
            indi.set(camera, "UPLOAD_MODE", {"UPLOAD_BOTH": True})
        indi.set(camera, "CCD_TRANSFER_FORMAT", {"FORMAT_FITS": True})
        indi.set(camera, "CCD_FRAME_TYPE", {"FRAME_LIGHT": True})
        self.blob = None
        self.got.clear()
        try:
            indi.set(camera, EXPOSURE, {"CCD_EXPOSURE_VALUE": seconds})
            end = time.monotonic() + seconds + 60
            while not self.got.wait(0.2):
                if self.stop_asked.is_set():
                    indi.set(camera, "CCD_ABORT_EXPOSURE", {"ABORT": True})
                    raise Aborted("Stopped")
                if indi.alert(camera, EXPOSURE) or time.monotonic() > end:
                    raise NetError("The exposure failed")
        finally:
            if restore == "UPLOAD_LOCAL":
                indi.set(camera, "UPLOAD_MODE", {restore: True})
        image = self.blob
        if isinstance(image, str):
            raise NetError(image)
        # decode() gives columns first; turn it back into rows for measuring and showing.
        values = array("H" if image.depth == 2 else "B", bytes(image.pixels))[::image.planes]
        width, height = image.width, image.height
        rows = array(values.typecode)
        for y in range(height):
            rows += values[y::height]
        full = int(indi.value(camera, "CCD_INFO", "CCD_BITSPERPIXEL", 0) or 8 * image.depth)
        # The picture as taken, for plate solving.
        self.frame = (width, height, rows, bool(indi.prop(camera, "CCD_CFA")) and image.planes == 1)
        if not measured:
            return None
        found = measure(width, height, rows, (1 << full) - 1 if image.depth == 1 else 65535,
                        bool(indi.prop(camera, "CCD_CFA")) and image.planes == 1)
        png, _ = stretched_png(width, height, rows if image.depth == 2 else array("H", (v << 8 for v in rows)))
        self.preview = "data:image/png;base64," + base64.b64encode(png).decode()
        self.last = found
        self.frame_count += 1
        return found

    def move(self, focuser: str, position: int):
        indi = self._client()
        prop = indi.prop(focuser, POSITION)
        if not prop:
            raise NetError("The focuser is not connected")
        name = next(iter(prop.values))
        indi.set(focuser, POSITION, {name: position})
        end = time.monotonic() + 120
        while indi.busy(focuser, POSITION) or abs(indi.value(focuser, POSITION, name, position) - position) > 1:
            if self.stop_asked.is_set():
                indi.set(focuser, "FOCUS_ABORT_MOTION", {"ABORT": True})
                raise Aborted("Stopped")
            if indi.alert(focuser, POSITION) or time.monotonic() > end:
                raise NetError("The focuser did not get there")
            time.sleep(0.1)

    # -- jobs ----------------------------------------------------------

    def _start(self, state: str, work):
        if not self.lock.acquire(blocking=False):
            raise NetError("Focusing is already running")
        self.state, self.message = state, ""
        self.stop_asked.clear()

        def run():
            try:
                self.message = work() or ""
            except NetError as e:
                self.message = str(e)
            except Exception:
                log.exception("focusing failed")
                self.message = "Focusing failed"
            finally:
                self.state = "idle"
                self.lock.release()
        threading.Thread(target=run, daemon=True).start()

    def stop(self):
        self.stop_asked.set()

    def take_frame(self, camera: str, seconds: float):
        def work():
            found = self.expose(camera, seconds)
            if not found["stars"]:
                return "No stars found" + (": they are saturated, so shorten the exposure"
                                           if found["saturated"] else "")
        self._start("exposing", work)

    def move_to(self, focuser: str, position: int):
        self._start("moving", lambda: self.move(focuser, position))

    def auto(self, camera: str, focuser: str, seconds: float):
        equipment = self.equipment()
        chosen = next((f for f in equipment["focusers"] if f["name"] == focuser), None)
        if not chosen or camera not in equipment["cameras"]:
            raise NetError("Choose a connected camera and focuser")
        start, low, high = chosen["position"], chosen["min"], chosen["max"]

        def work():
            self.points, self.fit = [], None
            overshoot = [max(1, (high - low) // 200)]
            here = [start]

            def approach(position):
                # Always from below, so that the focuser's backlash is the same every time.
                if position < here[0]:
                    self.move(focuser, max(low, position - overshoot[0]))
                self.move(focuser, position)
                here[0] = position

            def sample(position):
                self._check()
                approach(position)
                size = self.expose(camera, seconds)["fwhm"]
                if size is not None:
                    self.points = [p for p in self.points if p[0] != position] + [[position, size]]
                    if len(self.points) > 1:
                        overshoot[0] = max(overshoot[0], abs(self.points[-1][0] - self.points[-2][0]))
                        self.fit = fit([tuple(p) for p in self.points])
                return size

            def note(text):
                self.message = text

            try:
                best, self.fit, points = autofocus(start, low, high, sample, note)
                self.points = [[p, f] for p, f in points.items()]
                approach(best)
                size = self.expose(camera, seconds)["fwhm"]
            except Exception:
                self.stop_asked.clear()
                try:  # leave the telescope as it was found
                    approach(start)
                except NetError:
                    pass
                raise
            if size is None or size > 1.2 * self.fit["fwhm"]:
                return "At position %d, but the check frame is worse than the curve says. Run it again." % best
            return "Focused at position %d, FWHM %.1f px" % (best, size)

        self._start("focusing", work)
