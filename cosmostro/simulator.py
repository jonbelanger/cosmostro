"""Cosmostro CCD Simulator and Cosmostro Focuser Simulator: two INDI drivers to try focusing
with no telescope. The camera makes its own stars, so it needs no star catalog.

indiserver runs one process for each driver. Standard library only."""

import base64
import json
import math
import os
import random
import socket
import sys
import threading
import time
import xml.etree.ElementTree as ET
from array import array
from xml.sax.saxutils import escape, quoteattr

CAMERA, FOCUSER = "Cosmostro CCD Simulator", "Cosmostro Focuser Simulator"
WIDTH, HEIGHT, PIXEL = 1280, 960, 3.75
TRAVEL = 50000
MOUNT = "Telescope Simulator"
SIDEREAL = 15.041  # arcseconds a second
SLEW = 100  # pixels: a bigger jump between two frames is a slew, to a new field
BACKGROUND = 1000
FLUX = 120000.0  # light per second from the brightest star

EFFECTS = {"DONUTS": "Donuts (central obstruction)", "SEEING": "Seeing jitter", "COMA": "Coma",
           "TILT": "Sensor tilt", "CURVATURE": "Field curvature", "LOPSIDED": "Lopsided curve"}
# name: (label, default, least, most)
OPTICS = {"BEST": ("Best focus position", 25000, 0, TRAVEL),
          "FWHM": ("FWHM in focus (px)", 2.5, 1, 10),
          "DEFOCUS": ("Blur per step out of focus (px)", 0.004, 0.0005, 0.05),
          "OBSTRUCTION": ("Obstruction (part of diameter)", 0.35, 0.1, 0.7),
          "JITTER": ("Seeing jitter (%)", 6, 0, 30),
          "COMA_PX": ("Coma at the corners (px)", 3, 0, 20),
          "TILT_STEPS": ("Tilt, left to right (steps)", 600, 0, 5000),
          "CURVATURE_STEPS": ("Curvature at the corners (steps)", 800, 0, 5000),
          "LOPSIDED_PART": ("Faster blur above focus (part)", 0.4, 0, 2),
          "STARS": ("Stars", 12, 1, 60),
          "NOISE": ("Read noise", 15, 0, 500),
          "FOCAL": ("Focal length (mm)", 400, 50, 5000),
          "ST4_RATE": ("ST4 guide rate (x sidereal)", 0.5, 0.05, 1)}
DEFAULTS = {**{name: o[1] for name, o in OPTICS.items()}, **{e: e in ("DONUTS", "SEEING") for e in EFFECTS}}


# -- optics ------------------------------------------------------------

def stars_of(count: int) -> list:
    """(x, y, brightness): always the same field for the same count."""
    chance = random.Random(7)
    found = []
    while len(found) < count:
        x, y = chance.uniform(100, WIDTH - 100), chance.uniform(100, HEIGHT - 100)
        if all(math.hypot(x - a, y - b) > 130 for a, b, _ in found) or chance.random() < 0.02:
            found.append((x, y, chance.uniform(0.25, 1.0)))
    return found


def profile(blur: float, sigma: float, obstruction: float) -> list:
    """Brightness every half pixel out from the centre of a star of total light 1: a disk
    `blur` pixels across, with a hole if there is an obstruction, blurred by the seeing."""
    outer = blur / 2
    inner = outer * obstruction
    area = math.pi * (outer ** 2 - inner ** 2)
    count = max(64, min(1500, int(area / max(0.3, sigma ** 2 / 2))))
    points = []  # spread evenly over the ring (sunflower)
    for i in range(count):
        r = math.sqrt(inner ** 2 + (outer ** 2 - inner ** 2) * (i + 0.5) / count)
        angle = i * 2.399963
        points.append((r * math.cos(angle), r * math.sin(angle)))
    two = 2 * sigma ** 2
    scale = 1 / (count * math.pi * two)
    return [scale * sum(math.exp(-((step / 2 - px) ** 2 + py ** 2) / two) for px, py in points)
            for step in range(int(2 * (outer + 4 * sigma)) + 3)]


def defocus(settings: dict, x: float, y: float, position: float) -> float:
    """Diameter in pixels of the out-of-focus disk of the star at x, y."""
    across = (x - WIDTH / 2) / (WIDTH / 2)
    corner = math.hypot(x - WIDTH / 2, y - HEIGHT / 2) / math.hypot(WIDTH / 2, HEIGHT / 2)
    best = settings["BEST"]
    if settings["TILT"]:
        best += settings["TILT_STEPS"] / 2 * across
    if settings["CURVATURE"]:
        best += settings["CURVATURE_STEPS"] * corner ** 2
    slope = settings["DEFOCUS"]
    if settings["LOPSIDED"] and position > best:
        slope *= 1 + settings["LOPSIDED_PART"]
    return slope * abs(position - best)


def render(settings: dict, position: float, seconds: float = 2.0, light: bool = True,
           frame=(0, 0, WIDTH, HEIGHT), binning: int = 1, seed=None, shift=(0.0, 0.0)) -> tuple:
    """(width, height, 16 bit pixels row by row)."""
    chance = random.Random(seed)
    width, height = frame[2] // binning, frame[3] // binning
    back = array("H", (max(0, int(chance.gauss(BACKGROUND, settings["NOISE"]))) for _ in range(8192)))
    pixels = array("H")
    while len(pixels) < width * height:
        start = chance.randrange(4096)
        pixels += back[start:start + chance.randrange(1000, 4096)]
    del pixels[width * height:]
    if not light:
        return width, height, pixels

    sigma = settings["FWHM"] / 2.3548
    if settings["SEEING"]:  # longer exposures average the air out
        sigma *= max(0.6, chance.gauss(1, settings["JITTER"] / 100 * math.sqrt(2 / max(0.2, seconds))))
    hole = settings["OBSTRUCTION"] if settings["DONUTS"] else 0.0
    made = {}
    wander = (chance.gauss(0, 0.15), chance.gauss(0, 0.15)) if settings["SEEING"] else (0, 0)
    for sx, sy, brightness in stars_of(int(settings["STARS"])):
        blur = round(defocus(settings, sx, sy, position), 1)
        key = (blur, hole)
        if key not in made:
            made[key] = profile(blur, sigma, hole)
        shape = made[key]
        flux = FLUX * brightness * max(0.001, seconds) * binning ** 2
        x = (sx + shift[0] + wander[0] - frame[0]) / binning
        y = (sy + shift[1] + wander[1] - frame[1]) / binning
        copies = [(x, y, 1.0)]
        if settings["COMA"]:  # a tail that points away from the middle of the sensor
            dx, dy = sx - WIDTH / 2, sy - HEIGHT / 2
            corner = math.hypot(WIDTH / 2, HEIGHT / 2)
            tail = settings["COMA_PX"] / binning
            weights = (0.45, 0.25, 0.15, 0.10, 0.05)
            copies = [(x + dx / corner * tail * i / 2, y + dy / corner * tail * i / 2, w)
                      for i, w in enumerate(weights)]
        for cx, cy, weight in copies:
            _stamp(pixels, width, height, cx, cy, shape, flux * weight / binning ** 2, binning)
    return width, height, pixels


def _stamp(pixels, width, height, cx, cy, shape, flux, binning):
    last = len(shape) - 1
    reach = int(last / 2 / binning) + 1
    for y in range(max(0, int(cy) - reach), min(height, int(cy) + reach + 1)):
        for x in range(max(0, int(cx) - reach), min(width, int(cx) + reach + 1)):
            at = math.hypot(x - cx, y - cy) * binning * 2
            if at >= last:
                continue
            i = int(at)
            value = shape[i] + (shape[i + 1] - shape[i]) * (at - i)
            offset = y * width + x
            pixels[offset] = min(65535, pixels[offset] + int(flux * value))


def fits(width: int, height: int, pixels) -> bytes:
    cards = [("SIMPLE", "T"), ("BITPIX", "16"), ("NAXIS", "2"), ("NAXIS1", str(width)),
             ("NAXIS2", str(height)), ("BZERO", "32768"), ("BSCALE", "1"),
             ("XPIXSZ", str(PIXEL)), ("YPIXSZ", str(PIXEL))]
    header = "".join("%-8s= %20s%50s" % (key, value, "") for key, value in cards) + "%-80s" % "END"
    stored = array("H", (p ^ 0x8000 for p in pixels))
    if sys.byteorder == "little":
        stored.byteswap()
    data = stored.tobytes()
    return header.ljust(2880).encode() + data + bytes(-len(data) % 2880)


# -- INDI --------------------------------------------------------------

class Driver:
    interface = 0

    def __init__(self, device: str, out=None, folder: str = ""):
        self.device, self.out = device, out or sys.stdout
        self.lock = threading.RLock()
        self.props = {}  # name -> {kind, label, group, perm, rule, state, items: {name: [label, value, range]}}
        self.connected = False
        folder = folder or os.path.join(os.path.expanduser("~"), ".indi")
        self.config = os.path.join(folder, device.replace(" ", "_") + ".json")
        self.define("CONNECTION", "Switch", "Connection", "Main Control",
                    {"CONNECT": ("Connect", False), "DISCONNECT": ("Disconnect", True)})
        self.define("DRIVER_INFO", "Text", "Driver Info", "General Info",
                    {"DRIVER_NAME": ("Name", device), "DRIVER_EXEC": ("Exec", self.executable),
                     "DRIVER_VERSION": ("Version", "1.0"),
                     "DRIVER_INTERFACE": ("Interface", str(self.interface))}, perm="ro")
        self.define("CONFIG_PROCESS", "Switch", "Configuration", "Options",
                    {"CONFIG_LOAD": ("Load", False), "CONFIG_SAVE": ("Save", False),
                     "CONFIG_DEFAULT": ("Default", False)}, rule="AtMostOne")

    # -- properties ----------------------------------------------------

    def define(self, name, kind, label, group, items, perm="rw", rule="OneOfMany", when_connected=False):
        """items: {element: (label, value)} and, for numbers, (label, value, least, most)."""
        self.props[name] = {"kind": kind, "label": label, "group": group, "perm": perm, "rule": rule,
                            "state": "Idle", "connected": when_connected,
                            "items": {k: [v[0], v[1], v[2:]] for k, v in items.items()}}

    def value(self, name, element):
        return self.props[name]["items"][element][1]

    def write(self, text: str):
        with self.lock:
            self.out.write(text + "\n")
            self.out.flush()

    def _text(self, kind, value):
        if kind == "Switch":
            return "On" if value else "Off"
        return escape(str(value))

    def definition(self, name) -> str:
        p = self.props[name]
        kind = p["kind"]
        extra = " rule=%s" % quoteattr(p["rule"]) if kind == "Switch" else ""
        body = ""
        for key, (label, value, limits) in p["items"].items():
            more = ""
            if kind == "Number":
                least, most = limits if limits else (0, 0)
                more = " format='%%g' min='%s' max='%s' step='0'" % (least, most)
            body += "<def%s name=%s label=%s%s>%s</def%s>" % (
                kind, quoteattr(key), quoteattr(label), more, self._text(kind, value), kind)
        return "<def%sVector device=%s name=%s label=%s group=%s perm=%s state=%s%s>%s</def%sVector>" % (
            kind, quoteattr(self.device), quoteattr(name), quoteattr(p["label"]), quoteattr(p["group"]),
            quoteattr(p["perm"]), quoteattr(p["state"]), extra, body, kind)

    def update(self, name, state="Ok", values=()):
        with self.lock:
            p = self.props[name]
            for key, value in dict(values).items():
                p["items"][key][1] = value
            p["state"] = state
            if p["connected"] and not self.connected:
                return
            body = "".join("<one%s name=%s>%s</one%s>" % (p["kind"], quoteattr(k), self._text(p["kind"], v[1]),
                                                        p["kind"]) for k, v in p["items"].items())
            self.write("<set%sVector device=%s name=%s state=%s>%s</set%sVector>" % (
                p["kind"], quoteattr(self.device), quoteattr(name), quoteattr(state), body, p["kind"]))

    # -- what comes in -------------------------------------------------

    def handle(self, element):
        tag, device, name = element.tag, element.get("device"), element.get("name")
        if tag == "getProperties":
            if device in (None, self.device):
                for key, p in self.props.items():
                    if self.connected or not p["connected"]:
                        self.write(self.definition(key))
                self.started()
        elif tag.startswith("new") and device == self.device and name in self.props:
            p = self.props[name]
            if p["perm"] == "ro":
                return
            values = {}
            for child in element:
                key, text = child.get("name"), (child.text or "").strip()
                if key not in p["items"]:
                    continue
                if p["kind"] == "Switch":
                    values[key] = text == "On"
                elif p["kind"] == "Number":
                    try:
                        number = float(text)
                    except ValueError:
                        return self.update(name, "Alert")
                    limits = p["items"][key][2]
                    if limits and limits[1] > limits[0]:
                        number = max(limits[0], min(limits[1], number))
                    values[key] = int(number) if number == int(number) else number
                else:
                    values[key] = text
            if p["kind"] == "Switch" and p["rule"] != "AnyOfMany" and any(values.values()):
                values = {**{k: False for k in p["items"]}, **values}
            if name == "CONNECTION":
                self.connect(bool(values.get("CONNECT")))
            elif name == "CONFIG_PROCESS":
                self.configure(values)
            elif self.connected or not p["connected"]:
                self.changed(name, values)
        elif device != self.device:
            self.snooped(element)

    def connect(self, on: bool):
        was, self.connected = self.connected, on
        self.update("CONNECTION", "Ok", {"CONNECT": on, "DISCONNECT": not on})
        for name, p in self.props.items():
            if p["connected"] and on != was:
                self.write(self.definition(name) if on else
                           "<delProperty device=%s name=%s/>" % (quoteattr(self.device), quoteattr(name)))

    def saved(self) -> list:
        return []  # names of the properties kept in the configuration file

    def configure(self, values: dict):
        state = "Ok"
        try:
            if values.get("CONFIG_SAVE"):
                os.makedirs(os.path.dirname(self.config), exist_ok=True)
                with open(self.config, "w", encoding="utf-8") as f:
                    json.dump({n: {k: v[1] for k, v in self.props[n]["items"].items()}
                               for n in self.saved()}, f)
            elif values.get("CONFIG_LOAD") or values.get("CONFIG_DEFAULT"):
                self.load(values.get("CONFIG_DEFAULT"))
                for name in self.saved():
                    self.update(name)
        except OSError:
            state = "Alert"
        self.update("CONFIG_PROCESS", state, {k: False for k in self.props["CONFIG_PROCESS"]["items"]})

    def load(self, defaults: bool = False):
        if not hasattr(self, "_defaults"):
            self._defaults = {n: {k: v[1] for k, v in self.props[n]["items"].items()} for n in self.saved()}
        found = self._defaults
        if not defaults:
            try:
                with open(self.config, encoding="utf-8") as f:
                    found = json.load(f)
            except (OSError, ValueError):
                return
        for name, values in found.items():
            for key, value in values.items():
                if name in self.saved() and key in self.props[name]["items"]:
                    self.props[name]["items"][key][1] = value

    def changed(self, name, values):
        self.update(name, "Ok", values)

    def started(self):
        pass

    def snooped(self, element):
        pass

    def run(self, stream=None):
        stream = stream or sys.stdin.buffer
        parser = ET.XMLPullParser(("start", "end"))
        parser.feed("<stream>")
        root, depth = None, 0
        while True:
            data = stream.read1(65536)
            if not data:
                return
            parser.feed(data)
            for event, element in parser.read_events():
                if event == "start":
                    depth += 1
                    if depth == 1:
                        root = element
                else:
                    depth -= 1
                    if depth == 1:
                        self.handle(element)
                        root.clear()


class Focuser(Driver):
    interface = 8
    executable = "indi_cosmostro_focus"

    def __init__(self, out=None, folder=""):
        super().__init__(FOCUSER, out, folder)
        here = {"when_connected": True}
        self.define("ABS_FOCUS_POSITION", "Number", "Position", "Main Control",
                    {"FOCUS_ABSOLUTE_POSITION": ("Steps", 27000, 0, TRAVEL)}, **here)
        self.define("FOCUS_MOTION", "Switch", "Direction", "Main Control",
                    {"FOCUS_INWARD": ("In", True), "FOCUS_OUTWARD": ("Out", False)}, **here)
        self.define("REL_FOCUS_POSITION", "Number", "Move by", "Main Control",
                    {"FOCUS_RELATIVE_POSITION": ("Steps", 0, 0, TRAVEL)}, **here)
        self.define("FOCUS_ABORT_MOTION", "Switch", "Abort", "Main Control", {"ABORT": ("Abort", False)},
                    rule="AtMostOne", **here)
        self.define("SIM_OPTICAL_POSITION", "Number", "Where the optics are", "Simulation",
                    {"STEPS": ("Steps", 27000, 0, TRAVEL)}, perm="ro", **here)
        self.define("SIM_EFFECTS", "Switch", "Simulate", "Simulation", {"BACKLASH": ("Backlash", True)},
                    rule="AnyOfMany")
        self.define("SIM_MOTOR", "Number", "Motor", "Simulation",
                    {"BACKLASH_STEPS": ("Backlash (steps)", 150, 0, 2000),
                     "SPEED": ("Speed (steps a second)", 8000, 100, 100000)})
        self.load()
        self.load(defaults=False)
        self.moving = threading.Event()
        self.stop = threading.Event()

    def saved(self):
        return ["SIM_EFFECTS", "SIM_MOTOR", "ABS_FOCUS_POSITION"]

    def changed(self, name, values):
        if name == "FOCUS_ABORT_MOTION":
            self.stop.set()
            self.update(name, "Ok", {"ABORT": False})
        elif name == "ABS_FOCUS_POSITION":
            self.go(values.get("FOCUS_ABSOLUTE_POSITION", self.position))
        elif name == "REL_FOCUS_POSITION":
            steps = values.get("FOCUS_RELATIVE_POSITION", 0)
            sign = -1 if self.value("FOCUS_MOTION", "FOCUS_INWARD") else 1
            self.update(name, "Ok", values)
            self.go(self.position + sign * steps)
        else:
            self.update(name, "Ok", values)

    @property
    def position(self):
        return self.value("ABS_FOCUS_POSITION", "FOCUS_ABSOLUTE_POSITION")

    def settle(self, position: int):
        """The gears have slack: the optics only follow once the motor has taken it up."""
        slack = self.value("SIM_MOTOR", "BACKLASH_STEPS") if self.value("SIM_EFFECTS", "BACKLASH") else 0
        optics = self.value("SIM_OPTICAL_POSITION", "STEPS")
        optics = min(max(optics, position), position + slack)
        self.update("SIM_OPTICAL_POSITION", "Ok", {"STEPS": int(optics)})

    def go(self, target: int):
        target = int(max(0, min(TRAVEL, target)))
        self.stop.set()  # any move still going
        self.stop = stop = threading.Event()

        def move():
            step = max(1, int(self.value("SIM_MOTOR", "SPEED") * 0.1))
            while not stop.is_set():
                here = self.position
                if here == target:
                    break
                here += max(-step, min(step, target - here))
                stop.wait(0.1)
                if stop.is_set():
                    break
                self.settle(here)
                self.update("ABS_FOCUS_POSITION", "Ok" if here == target else "Busy",
                            {"FOCUS_ABSOLUTE_POSITION": here})
            if not stop.is_set():
                self.update("ABS_FOCUS_POSITION", "Ok")

        self.update("ABS_FOCUS_POSITION", "Busy")
        threading.Thread(target=move, daemon=True).start()


class Camera(Driver):
    interface = 2 | 4  # a camera with a guide (ST4) port
    executable = "indi_cosmostro_ccd"

    def __init__(self, out=None, folder=""):
        super().__init__(CAMERA, out, folder)
        here = {"when_connected": True}
        self.define("CCD_EXPOSURE", "Number", "Expose", "Main Control",
                    {"CCD_EXPOSURE_VALUE": ("Seconds", 0, 0, 3600)}, **here)
        self.define("CCD_ABORT_EXPOSURE", "Switch", "Abort", "Main Control", {"ABORT": ("Abort", False)},
                    rule="AtMostOne", **here)
        self.define("CCD1", "BLOB", "Image", "Image Info", {"CCD1": ("Image", "")}, perm="ro", **here)
        self.define("CCD_INFO", "Number", "CCD information", "Image Info",
                    {"CCD_MAX_X": ("Width", WIDTH), "CCD_MAX_Y": ("Height", HEIGHT),
                     "CCD_PIXEL_SIZE": ("Pixel size (um)", PIXEL), "CCD_PIXEL_SIZE_X": ("Pixel width", PIXEL),
                     "CCD_PIXEL_SIZE_Y": ("Pixel height", PIXEL), "CCD_BITSPERPIXEL": ("Bits", 16)},
                    perm="ro", **here)
        self.define("CCD_FRAME", "Number", "Frame", "Image Settings",
                    {"X": ("Left", 0, 0, WIDTH - 1), "Y": ("Top", 0, 0, HEIGHT - 1),
                     "WIDTH": ("Width", WIDTH, 1, WIDTH), "HEIGHT": ("Height", HEIGHT, 1, HEIGHT)}, **here)
        self.define("CCD_FRAME_RESET", "Switch", "Reset frame", "Image Settings", {"RESET": ("Reset", False)},
                    rule="AtMostOne", **here)
        self.define("CCD_BINNING", "Number", "Binning", "Image Settings",
                    {"HOR_BIN": ("Across", 1, 1, 4), "VER_BIN": ("Down", 1, 1, 4)}, **here)
        self.define("CCD_FRAME_TYPE", "Switch", "Frame type", "Image Settings",
                    {"FRAME_LIGHT": ("Light", True), "FRAME_BIAS": ("Bias", False),
                     "FRAME_DARK": ("Dark", False), "FRAME_FLAT": ("Flat", False)}, **here)
        self.define("CCD_TRANSFER_FORMAT", "Switch", "Format", "Image Settings",
                    {"FORMAT_FITS": ("FITS", True)}, **here)
        for name, label, ends in (("NS", "Guide N/S", ("N", "S")), ("WE", "Guide E/W", ("W", "E"))):
            self.define("TELESCOPE_TIMED_GUIDE_" + name, "Number", label, "Guider Control",
                        {"TIMED_GUIDE_" + e: (e + " (ms)", 0, 0, 60000) for e in ends}, **here)
        self.define("ACTIVE_DEVICES", "Text", "Snoop devices", "Options",
                    {"ACTIVE_TELESCOPE": ("Mount", MOUNT), "ACTIVE_FOCUSER": ("Focuser", FOCUSER)})
        self.define("SIM_EFFECTS", "Switch", "Simulate", "Simulation",
                    {e: (label, DEFAULTS[e]) for e, label in EFFECTS.items()}, rule="AnyOfMany")
        self.define("SIM_AIM", "Switch", "Mount", "Simulation",
                    {"AIM": ("Point the Telescope Simulator away from the pole", True)}, rule="AnyOfMany")
        self.define("SIM_OPTICS", "Number", "Optics", "Simulation",
                    {n: (o[0], o[1], o[2], o[3]) for n, o in OPTICS.items()})
        self.load()
        self.load(defaults=False)
        self.focuser_at = {}  # property of the focuser -> position
        self.mount_at = {}  # property of the mount -> (RA hours, Dec degrees)
        self.st4 = [0.0, 0.0]  # arcseconds east and north, from the guide port
        self.anchor = self.last = None  # where the mount pointed when the stars were in place
        self.pier_west = self.aimed = False
        self.server = ("127.0.0.1", 7624)  # indiserver's usual address
        self.cancel = threading.Event()

    def saved(self):
        return ["ACTIVE_DEVICES", "SIM_EFFECTS", "SIM_AIM", "SIM_OPTICS"]

    def started(self):
        self.snoop()

    def snoop(self):
        focuser = self.value("ACTIVE_DEVICES", "ACTIVE_FOCUSER")
        mount = self.value("ACTIVE_DEVICES", "ACTIVE_TELESCOPE")
        for device, name in ((focuser, "SIM_OPTICAL_POSITION"), (focuser, "ABS_FOCUS_POSITION"),
                             (mount, "EQUATORIAL_PE"), (mount, "EQUATORIAL_EOD_COORD"),
                             (mount, "TELESCOPE_PIER_SIDE")):
            self.write('<getProperties version="1.7" device=%s name=%s/>' % (quoteattr(device), quoteattr(name)))

    def snooped(self, element):
        name, device = element.get("name"), element.get("device")
        if element.tag[:3] not in ("def", "set"):
            return
        values = {}
        for child in element:
            try:
                values[child.get("name")] = float((child.text or "").strip())
            except ValueError:
                pass
        if device == self.value("ACTIVE_DEVICES", "ACTIVE_FOCUSER"):
            if name in ("SIM_OPTICAL_POSITION", "ABS_FOCUS_POSITION"):
                for value in values.values():
                    self.focuser_at[name] = value
        elif device == self.value("ACTIVE_DEVICES", "ACTIVE_TELESCOPE"):
            ra, dec = ("RA_PE", "DEC_PE") if name == "EQUATORIAL_PE" else ("RA", "DEC")
            if name in ("EQUATORIAL_PE", "EQUATORIAL_EOD_COORD") and ra in values and dec in values:
                self.mount_at[name] = (values[ra], values[dec])
                # A meridian flip passes by the pole: only a mount that has stopped there is aimed.
                if name == "EQUATORIAL_EOD_COORD" and element.get("state") != "Busy":
                    self.aim()
            elif name == "TELESCOPE_PIER_SIDE":
                for child in element:
                    if child.get("name") == "PIER_WEST":
                        self.pier_west = (child.text or "").strip() == "On"

    def connect(self, on: bool):
        super().connect(on)
        if on:
            self.aim()

    def aim(self):
        """The Telescope Simulator starts at the pole and not tracking, where guiding cannot be
        calibrated: a slew to the equator also sets it tracking. Only ever that simulator."""
        here = self.mount_at.get("EQUATORIAL_EOD_COORD")
        if not here or self.value("ACTIVE_DEVICES", "ACTIVE_TELESCOPE") != MOUNT:
            return
        if abs(here[1]) < 89:
            self.aimed = False
        elif not self.aimed and self.connected and self.value("SIM_AIM", "AIM"):
            self.aimed = True  # asked once: a parked mount would refuse every time
            self.write('<message device=%s message="Pointing the %s at the equator, away from the pole"/>'
                       % (quoteattr(self.device), MOUNT))
            threading.Thread(target=self.command, daemon=True, args=(
                "<newSwitchVector device='%s' name='ON_COORD_SET'><oneSwitch name='TRACK'>On</oneSwitch>"
                "</newSwitchVector><newNumberVector device='%s' name='EQUATORIAL_EOD_COORD'>"
                "<oneNumber name='RA'>%.6f</oneNumber><oneNumber name='DEC'>0</oneNumber></newNumberVector>"
                % (MOUNT, MOUNT, here[0]),)).start()

    def command(self, what: str):
        """A driver cannot set another's properties, so ask indiserver as any client would."""
        try:
            with socket.create_connection(self.server, timeout=5) as connection:
                connection.sendall(what.encode())
                time.sleep(1)  # let it be read before the connection goes
        except OSError as e:
            print("could not point the mount: %s" % e, file=sys.stderr)

    def sky(self) -> tuple:
        """How far in pixels the stars have moved: with the mount, and with the guide port."""
        scale = 206.265 * PIXEL / self.value("SIM_OPTICS", "FOCAL")  # arcseconds a pixel
        east, north = self.st4
        # where a simulator says it really points, or else what any mount reports
        here = self.mount_at.get("EQUATORIAL_PE") or self.mount_at.get("EQUATORIAL_EOD_COORD")
        if here:
            def apart(a, b):
                ra = ((a[0] - b[0] + 12) % 24 - 12) * 15 * 3600 * math.cos(math.radians(a[1]))
                return ra, (a[1] - b[1]) * 3600
            if not self.anchor or math.hypot(*apart(here, self.last)) > SLEW * scale:
                self.anchor = here
            self.last = here
            moved = apart(here, self.anchor)
            east, north = east + moved[0], north + moved[1]
        if self.pier_west:  # the camera has gone over with the tube: PHD2 turns its RA calibration
            east = -east
        # pointing east or north moves the stars right and down in the frame
        return east / scale, north / scale

    def guide(self, name: str, values: dict):
        """A pulse on the ST4 port: it moves the sky when it ends."""
        ms = {k[-1]: v for k, v in values.items()}
        seconds = max(ms.values(), default=0) / 1000
        axis, sign = (1, {"N": 1, "S": -1}) if name.endswith("NS") else (0, {"E": 1, "W": -1})
        arcsec = sum(sign[k] * v / 1000 for k, v in ms.items()) * SIDEREAL * self.value("SIM_OPTICS", "ST4_RATE")
        self.update(name, "Busy", values)

        def done():
            with self.lock:
                self.st4[axis] += arcsec
            self.update(name, "Idle", {k: 0 for k in self.props[name]["items"]})

        threading.Timer(seconds, done).start()

    def settings(self) -> dict:
        found = {n: self.value("SIM_OPTICS", n) for n in OPTICS}
        found.update({e: self.value("SIM_EFFECTS", e) for e in EFFECTS})
        return found

    def position(self) -> float:
        """Where the optics are. Another simulator only says where its motor is."""
        for name in ("SIM_OPTICAL_POSITION", "ABS_FOCUS_POSITION"):
            if name in self.focuser_at:
                return self.focuser_at[name]
        return self.value("SIM_OPTICS", "BEST")

    def changed(self, name, values):
        if name == "CCD_EXPOSURE":
            self.expose(values.get("CCD_EXPOSURE_VALUE", 0))
        elif name.startswith("TELESCOPE_TIMED_GUIDE_"):
            self.guide(name, values)
        elif name == "CCD_ABORT_EXPOSURE":
            self.cancel.set()
            self.update("CCD_EXPOSURE", "Idle", {"CCD_EXPOSURE_VALUE": 0})
            self.update(name, "Ok", {"ABORT": False})
        elif name == "CCD_FRAME_RESET":
            self.update("CCD_FRAME", "Ok", {"X": 0, "Y": 0, "WIDTH": WIDTH, "HEIGHT": HEIGHT})
            self.update(name, "Ok", {"RESET": False})
        else:
            self.update(name, "Ok", values)
            if name == "ACTIVE_DEVICES":
                self.focuser_at, self.mount_at, self.anchor = {}, {}, None
                self.pier_west = self.aimed = False
                self.snoop()

    def expose(self, seconds: float):
        self.cancel.set()
        self.cancel = cancel = threading.Event()
        self.update("CCD_EXPOSURE", "Busy", {"CCD_EXPOSURE_VALUE": seconds})

        def work():
            if cancel.wait(seconds):
                return
            x, y = int(self.value("CCD_FRAME", "X")), int(self.value("CCD_FRAME", "Y"))
            frame = (x, y, min(int(self.value("CCD_FRAME", "WIDTH")), WIDTH - x),
                     min(int(self.value("CCD_FRAME", "HEIGHT")), HEIGHT - y))
            light = self.value("CCD_FRAME_TYPE", "FRAME_LIGHT") or self.value("CCD_FRAME_TYPE", "FRAME_FLAT")
            data = fits(*render(self.settings(), self.position(), seconds, light, frame,
                                int(self.value("CCD_BINNING", "HOR_BIN")), shift=self.sky()))
            if cancel.is_set():
                return
            self.write("<setBLOBVector device=%s name='CCD1' state='Ok'><oneBLOB name='CCD1' size='%d'"
                       " format='.fits'>%s</oneBLOB></setBLOBVector>"
                       % (quoteattr(self.device), len(data), base64.b64encode(data).decode()))
            self.update("CCD_EXPOSURE", "Ok", {"CCD_EXPOSURE_VALUE": 0})

        threading.Thread(target=work, daemon=True).start()


def main(kind: str):
    (Camera if kind == "ccd" else Focuser)().run()
