"""Drive PHD2 through its event server, so its own window is never needed.

PHD2 speaks one JSON object per line on port 4400: requests with an id, their
replies, and unsolicited events. It has no request for choosing equipment, so that
is written into its settings file while it is stopped.
"""

import base64
import ipaddress
import glob
import json
import logging
import os
import re
import secrets
import socket
import struct
import subprocess
import tempfile
import threading
import time
import zlib
from array import array

from .netbase import NetError

log = logging.getLogger("cosmostro")

SERVICE = "cosmostro-guider"
PROC_TCP = ("/proc/net/tcp", "/proc/net/tcp6")
NO_ANSWER = "PHD2 did not answer"
# PHD2 never reconnects after these, so we do.
LOSS = re.compile(r"INDI (server|camera|mount)( was)? disconnected")
SETTLE = {"pixels": 1.5, "time": 10, "timeout": 60}
ACTIONS = {
    "connect": ("set_connected", {"connected": True}),
    "disconnect": ("set_connected", {"connected": False}),
    "loop": ("loop", None),
    "auto_star": ("find_star", None),
    "guide": ("guide", {"settle": SETTLE, "recalibrate": False}),
    "stop": ("stop_capture", None),
    "dither": ("dither", {"amount": 3, "raOnly": False, "settle": SETTLE}),
    "clear_calibration": ("clear_calibration", {"which": "both"}),
    "flip_calibration": ("flip_calibration", None),
}


def restart_phd2(action: str):
    """action: "stop" or "start"."""
    try:
        subprocess.run(["systemctl", action, SERVICE], check=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        raise NetError("Could not %s PHD2" % action)


# -- settings file -----------------------------------------------------

def merge_settings(text: str, changes: dict) -> str:
    """Set keys in a wxFileConfig file, keeping everything else (calibration and so on).

    changes is {group: {key: value}}; the group "" is the top of the file.
    """
    groups = {"": []}
    current = ""
    for line in text.splitlines():
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            groups.setdefault(current, [])
        elif line:
            groups[current].append(line)
    for group, values in changes.items():
        lines = [l for l in groups.get(group, []) if l.split("=", 1)[0] not in values]
        groups[group] = lines + ["%s=%s" % (k, v) for k, v in values.items()]
    out = list(groups.pop(""))
    for group, lines in groups.items():
        out += ["[%s]" % group] + lines
    return "\n".join(out) + "\n"


def parse_settings(text: str) -> dict:
    """A wxFileConfig file as {group: {key: value}}; the group "" is the top of the file."""
    groups = {"": {}}
    current = ""
    for line in text.splitlines():
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            groups.setdefault(current, {})
        elif "=" in line:
            key, value = line.split("=", 1)
            groups[current][key] = value
    return groups


def write_settings(groups: dict) -> str:
    out = []
    for group, values in groups.items():
        if group:
            out.append("[%s]" % group)
        out += ["%s=%s" % pair for pair in values.items()]
    return "\n".join(out) + "\n"


def profile_groups(groups: dict, number: int) -> list:
    root = "profile/%d" % number
    return [g for g in groups if g == root or g.startswith(root + "/")]


def forget_calibration(groups: dict, number: int):
    """A calibration only holds for the image scale and equipment it was made with."""
    for group in profile_groups(groups, number):
        if "calibration" in group:
            del groups[group]
        else:
            groups[group] = {k: v for k, v in groups[group].items() if "calibration" not in k.lower()
                             or k == "AutoLoadCalibration"}


def profile_list(text: str) -> dict:
    groups = parse_settings(text)
    profiles = []
    for group, values in groups.items():
        found = re.fullmatch(r"profile/(\d+)", group)
        if not found or "name" not in values:
            continue
        get = lambda part, key, default="": groups.get(group + "/" + part, {}).get(key, default)
        inner = lambda label: label[label.find("[") + 1:-1] if "[" in label else ""
        mount = get("scope", "LastMenuChoice")
        st4 = mount == "On-camera"
        profiles.append({
            "id": int(found.group(1)), "name": values["name"],
            "camera": get("indi", "INDIcam") or inner(get("camera", "LastMenuChoice")),
            "mount": inner(get("scope", "LastAuxMenuChoice") if st4 else mount), "st4": st4,
            "pixel_size": float(get("camera", "pixelsize", "0") or 0),
            "focal_length": int(float(get("frame", "focalLength", "0") or 0)),
            "binning": int(get("camera", "binning", "1") or 1)})
    current = int(groups[""].get("currentProfile", 1))
    return {"current": current, "profiles": sorted(profiles, key=lambda p: p["id"])}


def check_name(name: str):
    if any(c in name for c in "\r\n[]=\\/"):
        raise NetError("That name cannot be used")


def change_profiles(text: str, action: str, number: int = 0, name: str = "") -> str:
    """action: select, new (equipment only), copy (all but the calibration) or delete."""
    groups = parse_settings(text)
    found = {p["id"]: p for p in profile_list(text)["profiles"]}
    current = int(groups[""].get("currentProfile", 1))
    source = number or current
    if source not in found:
        raise NetError("There is no such profile")
    if action == "select":
        groups[""]["currentProfile"] = source
    elif action in ("new", "copy"):
        check_name(name)
        if not name:
            raise NetError("Give the profile a name")
        if any(p["name"].lower() == name.lower() for p in found.values()):
            raise NetError("There is already a profile with that name")
        target = max(found) + 1
        equipment = ("", "/camera", "/scope", "/indi", "/frame")
        for group in profile_groups(groups, source):
            part = group[len("profile/%d" % source):]
            if action == "copy" or part in equipment:
                groups["profile/%d%s" % (target, part)] = dict(groups[group])
        forget_calibration(groups, target)
        groups["profile/%d" % target]["name"] = name
        groups[""]["currentProfile"] = target
    elif action == "delete":
        if len(found) < 2:
            raise NetError("The only profile cannot be deleted")
        for group in profile_groups(groups, source):
            del groups[group]
        if current == source:
            groups[""]["currentProfile"] = min(i for i in found if i != source)
    else:
        raise NetError("Unknown action")
    return write_settings(groups)


def equipment_settings(camera: str, mount: str, pixel_size: float, focal_length: int,
                       st4: bool = False, number: int = 1, name: str = "", binning: int = 1) -> dict:
    """st4: the camera's guide port moves the mount, so its driver only says where it points."""
    for device in (camera, mount):
        if any(c in device for c in "\r\n[]=\\"):
            raise NetError("That device name cannot be used")
    check_name(name)
    root = "profile/%d" % number
    return {
        "": {"ConfigVersion": 2001, "currentProfile": number, "ServerMode": 1},
        root: {"name": name or "cosmostro"},
        root + "/camera": {"LastMenuChoice": "INDI Camera [%s]" % camera,
                           "pixelsize": pixel_size, "binning": binning},
        root + "/scope": {
            "LastMenuChoice": "On-camera" if st4 else "INDI Mount [%s]" % mount,
            "LastAuxMenuChoice": "INDI Mount [%s]" % mount if st4 and mount else "None"},
        root + "/indi": {"INDIhost": "localhost", "INDIport": 7624, "INDIcam": camera,
                         "INDImount": mount},
        root + "/frame": {"focalLength": focal_length},
    }


# -- images ------------------------------------------------------------

def fits_header(data: bytes):
    """Return (cards, offset of the pixels)."""
    header, offset = {}, 0
    while "END" not in header:
        block = data[offset:offset + 2880]
        if len(block) < 2880:
            raise NetError("The guide frame is not a FITS image")
        offset += 2880
        for i in range(0, 2880, 80):
            card = block[i:i + 80].decode("ascii", "replace")
            key = card[:8].strip()
            header[key] = card[10:].split("/")[0].strip()
            if key == "END":
                break
    return header, offset


def read_fits(data: bytes):
    """Return (width, height, pixels) of a plain 16-bit FITS image."""
    header, offset = fits_header(data)
    if header.get("BITPIX") != "16" or header.get("NAXIS") != "2":
        raise NetError("Unsupported guide frame format")
    width, height = int(header["NAXIS1"]), int(header["NAXIS2"])
    zero = int(float(header.get("BZERO", "0")))
    pixels = array("H", data[offset:offset + 2 * width * height])
    if len(pixels) != width * height:
        raise NetError("The FITS image is cut short")
    if array("H", [1]).tobytes()[0] == 1:  # FITS is big endian
        pixels.byteswap()
    if zero == 32768:
        pixels = array("H", (p ^ 0x8000 for p in pixels))
    return width, height, pixels


def stretched_png(width: int, height: int, pixels, limit: int = 1024):
    """Return (png, step): an 8-bit grey view that brings out faint stars."""
    step = max(1, (width + limit - 1) // limit)
    sample = sorted(pixels[::97])
    low = sample[len(sample) // 2]
    noise = sample[int(len(sample) * 0.84)] - low  # about one standard deviation
    span = max(noise * 20, 64)
    table = bytes(int(255 * min(1.0, max(0.0, (v - low) / span)) ** 0.5)
                  for v in range(65536))
    rows = bytearray()
    for y in range(0, height - height % step, step):
        rows.append(0)  # PNG filter: none
        row = pixels[y * width:y * width + width - width % step:step]
        rows.extend(map(table.__getitem__, row))

    return grey_png(width // step, height // step, bytes(rows)), step


def grey_png(width: int, height: int, rows: bytes) -> bytes:
    """rows is each line of 8-bit pixels preceded by a zero byte (PNG filter: none)."""
    def chunk(kind, body):
        return struct.pack("!I", len(body)) + kind + body \
            + struct.pack("!I", zlib.crc32(kind + body))

    head = struct.pack("!IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) \
        + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b"")


# -- star close-up -----------------------------------------------------

def fwhm(profile: list):
    """Width of the peak at half its height above the background, as PHD2 draws it."""
    base, peak = min(profile), max(profile)
    if peak <= base:
        return None
    half, top = base + (peak - base) / 2, profile.index(peak)
    edges = []
    for step in (-1, 1):
        i = top
        while 0 <= i + step < len(profile) and profile[i + step] > half:
            i += step
        if not 0 <= i + step < len(profile):
            return None  # the peak runs off the edge
        edges.append(i + step * (profile[i] - half) / (profile[i] - profile[i + step]))
    return edges[1] - edges[0]


def star_view(width: int, height: int, pixels, star: list) -> dict:
    """The close-up (black to the brightest pixel) and the row of pixels through the star."""
    low = min(pixels)
    span = max(max(pixels) - low, 16)
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        rows.extend(int(255 * (v - low) / span) for v in pixels[y * width:(y + 1) * width])
    y = min(height - 1, max(0, round(star[1])))
    profile = list(pixels[y * width:(y + 1) * width])
    return {"image": "data:image/png;base64,"
                     + base64.b64encode(grey_png(width, height, bytes(rows))).decode(),
            "width": width, "height": height, "star": star, "profile": profile,
            "fwhm": fwhm(profile)}


# -- clients -----------------------------------------------------------

GONE_AFTER = 3  # unanswered resends


def remote_clients(port: int) -> list:
    """Addresses of other computers connected to PHD2, directly or through our IPv6 relay.
    Connections from this machine (the web app itself) are not counted, nor are dead ones:
    a computer that left the network stays "established" while we keep resending to it."""
    found = set()
    for path in PROC_TCP:
        try:
            with open(path) as f:
                lines = f.readlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) < 4 or fields[3] != "01" \
                    or int(fields[1].rsplit(":", 1)[1], 16) != port \
                    or len(fields) > 6 and int(fields[6], 16) >= GONE_AFTER:
                continue
            raw = bytes.fromhex(fields[2].rsplit(":", 1)[0])
            packed = b"".join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4))
            address = ipaddress.ip_address(packed)
            if address.version == 6 and address.ipv4_mapped:
                address = address.ipv4_mapped
            if not address.is_loopback:
                found.add(str(address))
    return sorted(found)


# -- dark library ------------------------------------------------------

def write_dark_library(darks: list, binning: int) -> bytes:
    """PHD2's format: one FITS image per exposure. darks is [(ms, width, height, pixels)]."""
    out = bytearray()
    for index, (ms, width, height, pixels) in enumerate(darks):
        first = [("SIMPLE", "T")] if index == 0 else [("XTENSION", "'IMAGE   '")]
        cards = first + [("BITPIX", 16), ("NAXIS", 2), ("NAXIS1", width), ("NAXIS2", height)]
        if index:
            cards += [("PCOUNT", 0), ("GCOUNT", 1)]
        else:
            cards += [("EXTEND", "T")]
        cards += [("BZERO", 32768), ("BSCALE", 1), ("EXPOSURE", ms / 1000.0),
                  ("XBINNING", binning), ("YBINNING", binning), ("SATURATE", 65535)]
        header = "".join("%-8s= %20s" % (k, v) + " " * 50 for k, v in cards) + "END".ljust(80)
        out += header.ljust((len(header) + 2879) // 2880 * 2880).encode()
        data = array("H", (p ^ 0x8000 for p in pixels))
        if array("H", [1]).tobytes()[0] == 1:
            data.byteswap()
        out += data.tobytes()
        out += b"\0" * (-len(out) % 2880)
    return bytes(out)


def average(frames: list):
    total = array("L", frames[0])
    for frame in frames[1:]:
        total = array("L", map(int.__add__, total, frame))
    n, half = len(frames), len(frames) // 2
    return array("H", ((v + half) // n for v in total))


def clipped_warning(darks: list) -> str:
    """A dark that is mostly zero has lost its noise, so subtracting it does little."""
    if any(2 * pixels.count(0) > len(pixels) for _, _, _, pixels in darks):
        return " Warning: the darks are mostly pure black. Raise the camera's gain or offset" \
               " and build again."
    return ""


# -- connection --------------------------------------------------------

class Guider:
    def __init__(self, address: tuple, config_path: str, restart):
        self.address, self.config_path, self.restart = address, config_path, restart
        self.lock = threading.RLock()
        self.sock = None
        self.next_id = 0
        self.waiting = {}  # id -> [event, reply]
        self.state, self.message = "Stopped", ""
        self.steps = []
        self.darks = {"running": False, "done": 0, "total": 0, "message": ""}
        self.cancel = threading.Event()
        self.frame_done = threading.Event()
        self.frame_result = {}
        self.scratch = tempfile.gettempdir()
        self.imported = {}  # exposure ms -> [size, binning, pixel sums, count]
        self.lost = threading.Event()
        self.resume = False  # start guiding again once reconnected
        self.stopped_at = None  # when guiding last stopped by itself
        self.resume_loop = False  # or just looping
        self.stopping_at = None  # Stop was pressed and the frame in progress is not done
        self.retry_delay = 5
        self.connect_timeout = 120
        self.entries = []  # the running log shown on the page
        self.entry_number = 0
        self.frames, self.frame_at = 0, None
        self.interval = None  # seconds between the last two frames
        self.star = {}  # snr, hfd of the latest guide frame
        self.lock_position = None
        self.calibration = []  # one point per step of the latest calibration
        self.equipment = {}  # what PHD2 reports, refreshed while someone is looking
        self.wanted_at = 0.0
        self.poll_delay = 2

    def run(self, stop: threading.Event):
        threading.Thread(target=self._recover, args=(stop,), daemon=True).start()
        threading.Thread(target=self._poll, args=(stop,), daemon=True).start()
        while not stop.is_set():
            try:
                with socket.create_connection(self.address, timeout=10) as sock:
                    sock.settimeout(1)
                    self.sock = sock
                    self.note("Connected to PHD2")
                    self._read(sock, stop)
                    self.note("PHD2 closed the connection", "warn")
            except OSError as e:
                log.debug("PHD2 connection: %s", e)
            except Exception:
                log.exception("PHD2 connection failed")
            self.sock = None
            self.state = "Stopped"
            self.equipment = {}
            stop.wait(2)

    def _recover(self, stop):
        """Reconnect equipment PHD2 lost, for as long as it takes."""
        delay = self.retry_delay
        while not stop.wait(delay):
            if not self.lost.is_set() or not self.sock:
                delay = self.retry_delay
                continue
            try:
                self.note("Reconnecting the equipment")
                try:
                    self._connect()
                except NetError as e:
                    if "capture is active" not in str(e):
                        raise
                    # PHD2 goes on "capturing" from a camera it no longer has.
                    self.call("stop_capture")
                    stop.wait(self.retry_delay)
                    self._connect()
                if self.lost.is_set():  # the user may have pressed Stop
                    if self.resume:
                        self.call(*ACTIONS["guide"])
                    elif self.resume_loop:
                        self.call(*ACTIONS["loop"])
                self.lost.clear()
                self.resume = self.resume_loop = False
                self.message = "Reconnected after losing INDI"
                self.note(self.message)
            except NetError as e:
                log.info("PHD2 reconnect: %s", e)
                self.note("Could not reconnect: %s" % e, "warn")
                delay = min(delay * 2, max(30, self.retry_delay))

    def _poll(self, stop):
        """Ask what is plugged in, only while the Guide page is open."""
        while not stop.wait(self.poll_delay):
            if self.sock and time.monotonic() - self.wanted_at < 10:
                try:
                    self.refresh_equipment()
                except NetError as e:
                    log.debug("PHD2 status: %s", e)

    def refresh_equipment(self):
        found = {}
        current = self.call("get_current_equipment", timeout=5)
        if isinstance(current, dict):
            for key in ("camera", "mount", "aux_mount"):
                if isinstance(current.get(key), dict):
                    found[key] = current[key]
        for key, method in (("exposure", "get_exposure"), ("scale", "get_pixel_scale"),
                            ("exposures", "get_exposure_durations")):
            try:
                found[key] = self.call(method, timeout=5)
            except NetError:
                pass  # not known until a camera is connected
        self.equipment = found

    def note(self, text: str, kind: str = "info", counter: str = None):
        """Add to the log. Lines with the same counter replace each other."""
        with self.lock:
            last = self.entries[-1] if self.entries else None
            if last and ((counter and last.get("counter") == counter) or last["text"] == text):
                self.entries.pop()
            self.entry_number += 1
            self.entries.append({"n": self.entry_number, "time": time.time(), "kind": kind,
                                 "text": text, "counter": counter})
            del self.entries[:-300]

    def _read(self, sock, stop):
        buffer = b""
        while not stop.is_set() and self.sock is sock:
            try:
                data = sock.recv(65536)
            except socket.timeout:
                continue
            if not data:
                return
            *lines, buffer = (buffer + data).split(b"\n")
            for line in lines:
                try:
                    self._handle(json.loads(line))
                except ValueError:
                    continue

    def _handle(self, message: dict):
        if "id" in message:
            waiter = self.waiting.get(message["id"])
            if waiter:
                waiter[1] = message
                waiter[0].set()
            return
        event = message.get("Event")
        if event == "SingleFrameComplete":
            self.frame_result = message
            self.frame_done.set()
        with self.lock:
            if event == "AppState":
                self.state = message.get("State", self.state)
            elif event == "GuideStep":
                self.state = "Guiding"
                self._got_frame()
                ra, dec = message.get("RADistanceRaw", 0), message.get("DECDistanceRaw", 0)
                self.star = {"snr": message.get("SNR"), "hfd": message.get("HFD")}
                self.steps = (self.steps + [{"ra": ra, "dec": dec,
                                             "snr": message.get("SNR", 0)}])[-100:]
                self.note("Guide frame %s: RA %+.2f px, Dec %+.2f px, SNR %.0f"
                          % (message.get("Frame", self.frames), ra, dec, message.get("SNR", 0)))
            elif event == "LoopingExposures":
                self.state = "Looping"
                self._got_frame()
                self.note("Looping: frame %s" % message.get("Frame", self.frames), counter="loop")
            elif event == "StartCalibration":
                self.state, self.frame_at = "Calibrating", time.monotonic()
                self.calibration = []
                self.note("Calibration started")
            elif event == "Calibrating":
                self.state = "Calibrating"
                self._got_frame()
                point = {"dir": message.get("dir", ""), "step": message.get("step", 0),
                         "dist": message.get("dist", 0), "dx": message.get("dx", 0),
                         "dy": message.get("dy", 0), "note": message.get("State", "")}
                self.calibration = (self.calibration + [point])[-500:]
                self.note("Calibrating %s: step %s, %.1f px" % (point["dir"], point["step"],
                                                              point["dist"]))
            elif event == "CalibrationComplete":
                self.note("Calibration complete")
            elif event in ("LoopingExposuresStopped", "GuidingStopped"):
                if event == "LoopingExposuresStopped":  # capture has really ended
                    self.stopping_at = None
                if self.state in ("Guiding", "LostLock"):
                    self.stopped_at = time.monotonic()
                if self.state != "Stopped":
                    self.note("Guiding stopped" if event == "GuidingStopped" else "Looping stopped")
                self.state, self.frame_at = "Stopped", None
            elif event == "StartGuiding":
                self.state, self.steps = "Guiding", []
                self.frame_at = time.monotonic()
                self.note("Guiding started")
            elif event in ("StarSelected", "LockPositionSet"):
                if "X" in message or "x" in message:
                    self.lock_position = [message.get("X", message.get("x")),
                                          message.get("Y", message.get("y"))]
                if event == "StarSelected":
                    self.state = "Selected"
                    self.note("Star selected")
            elif event == "StarLost":
                self.state, self.message = "LostLock", message.get("Status", "Star lost")
                self._got_frame()
                self.note("Star lost: %s" % self.message, "warn")
            elif event == "Paused":
                self.note("Paused")
            elif event == "Alert":
                self.message = message.get("Msg", "")
                self.note("PHD2: %s" % self.message, "error")
                if LOSS.search(self.message):
                    # Guiding may have stopped moments before the reason arrived.
                    self.resume = self.resume or self.state in ("Guiding", "LostLock") \
                        or (self.stopped_at is not None
                            and time.monotonic() - self.stopped_at < 15)
                    self.resume_loop = self.resume_loop or self.state in ("Looping", "Selected")
                    self.lost.set()
            elif event == "CalibrationFailed":
                self.message = "Calibration failed: %s" % message.get("Reason", "")
                self.note(self.message, "error")
            elif event == "SettleDone":
                self.message = message.get("Error", "Settled") if message.get("Status") \
                    else "Settled"
                self.note(self.message, "warn" if message.get("Status") else "info")

    def _got_frame(self):
        now = time.monotonic()
        self.interval = now - self.frame_at if self.frame_at else None
        self.frames += 1
        self.frame_at = now

    def _stopping(self) -> bool:
        """PHD2 answers Stop at once, then finishes the exposure it is on."""
        if self.stopping_at is None or self.sock is None:
            return False
        # Give up if PHD2 never says it stopped, so the button cannot stick.
        limit = (self.equipment.get("exposure") or 1000) / 1000 + 20
        return time.monotonic() - self.stopping_at < limit

    def activity(self) -> dict:
        """Small enough to ask for twice a second."""
        with self.lock:
            self.wanted_at = time.monotonic()
            busy = self.state in ("Looping", "Calibrating", "Guiding", "LostLock")
            camera = self.equipment.get("camera", {}).get("name", "")
            found = re.search(r"\[(.*)\]", camera)
            return {"online": self.sock is not None, "state": self.state,
                    "frames": self.frames, "interval": self.interval if busy else None,
                    "frame_age": time.monotonic() - self.frame_at
                    if busy and self.frame_at else None,
                    "camera": found.group(1) if found else camera,
                    "stopping": self._stopping(),
                    "clients": remote_clients(self.address[1])}

    def call(self, method: str, params=None, timeout: float = 30):
        waiter = [threading.Event(), None]
        with self.lock:
            sock = self.sock
            if not sock:
                raise NetError("PHD2 is not running")
            self.next_id += 1
            number = self.next_id
            self.waiting[number] = waiter
            request = {"method": method, "id": number}
            if params is not None:
                request["params"] = params
        try:
            with self.lock:
                sock.sendall(json.dumps(request).encode() + b"\r\n")
            if not waiter[0].wait(timeout):
                raise NetError(NO_ANSWER)
        except OSError:
            raise NetError("PHD2 is not running")
        finally:
            self.waiting.pop(number, None)
        reply = waiter[1]
        if "error" in reply:
            raise NetError("PHD2: %s" % reply["error"].get("message", "request failed"))
        return reply.get("result")

    # -- requests from the web page ------------------------------------

    def summary(self, since: int = 0) -> dict:
        """since: the last log line the page already has."""
        with self.lock:
            self.wanted_at = time.monotonic()
            busy = self.state in ("Looping", "Calibrating", "Guiding", "LostLock")
            age = time.monotonic() - self.frame_at if busy and self.frame_at else None
            return {"online": self.sock is not None, "state": self.state,
                    "message": self.message, "steps": self.steps,
                    "darks": dict(self.darks), "equipment": self.equipment,
                    "frames": self.frames, "frame_age": age, "star": self.star,
                    "lock_position": self.lock_position, "calibration": self.calibration,
                    "newest": self.entry_number, "stopping": self._stopping(),
                    "clients": remote_clients(self.address[1]),
                    "log": [{k: e[k] for k in ("n", "time", "kind", "text")}
                            for e in self.entries if e["n"] > since]}

    def action(self, name: str):
        if name not in ACTIONS:
            raise NetError("Unknown guiding action")
        self.message = ""
        if name in ("stop", "disconnect"):
            self.resume, self.resume_loop, self.stopped_at = False, False, None
        if name == "disconnect":
            self.lost.clear()
        label = name.replace("_", " ").capitalize()
        self.note("You pressed %s" % label)
        if name == "stop" and self.state not in ("Stopped", "Paused"):
            self.stopping_at = time.monotonic()  # before asking: the answer can beat us
        try:
            self.call(*ACTIONS[name])
        except NetError as e:
            self.stopping_at = None
            self.note("%s failed: %s" % (label, e), "error")
            raise
        if name in ("stop", "disconnect"):
            self.stopped_at = None

    def select(self, x: float, y: float):
        self.call("set_lock_position", {"x": x, "y": y, "exact": False})

    def set_exposure(self, ms: int):
        self.call("set_exposure", {"exposure": ms})

    def star_image(self) -> dict:
        found = self.call("get_star_image", {"size": 63}, timeout=10)
        width, height = found["width"], found["height"]
        pixels = array("H", base64.b64decode(found["pixels"]))  # in PHD2's own byte order
        if not width or len(pixels) != width * height:
            raise NetError("PHD2 sent a damaged star image")
        view = star_view(width, height, pixels, found["star_pos"])
        with self.lock:
            view.update(self.star)
        return view

    def frame(self) -> dict:
        path = self.call("save_image")["filename"]
        if not os.path.basename(path).startswith("save_image_"):
            raise NetError("PHD2 named an unexpected file")
        try:
            with open(path, "rb") as f:
                data = f.read(64 * 1024 * 1024)
        finally:
            if os.path.exists(path):
                os.remove(path)
        png, step = stretched_png(*read_fits(data))
        return {"image": "data:image/png;base64," + base64.b64encode(png).decode(),
                "step": step}

    def settings(self) -> list:
        found = []
        for axis in ("ra", "dec"):
            for name in self.call("get_algo_param_names", {"axis": axis}):
                if name != "algorithmName":
                    value = self.call("get_algo_param", {"axis": axis, "name": name})
                    found.append({"axis": axis, "name": name, "value": value})
        return found

    def set_setting(self, axis: str, name: str, value: float):
        if axis not in ("ra", "dec", "x", "y"):
            raise NetError("Unknown axis")
        self.call("set_algo_param", {"axis": axis, "name": name, "value": value})

    def _settings_text(self) -> str:
        if not os.path.exists(self.config_path):
            return ""
        with open(self.config_path, encoding="utf-8") as f:
            return f.read()

    def profiles(self) -> dict:
        return profile_list(self._settings_text())

    def _rewrite(self, change):
        """PHD2 keeps its settings in memory, so change the file while it is stopped."""
        if self.state in ("Guiding", "Calibrating", "Paused", "LostLock", "Looping"):
            raise NetError("Stop guiding or looping first")
        if self.darks["running"]:
            raise NetError("A dark library is being built")
        self.restart("stop")
        try:
            temporary = self.config_path + ".new"
            with open(temporary, "w", encoding="utf-8") as f:
                f.write(change(self._settings_text()))
            folder = os.stat(os.path.dirname(self.config_path) or ".")
            if os.geteuid() == 0:  # the file belongs to the user PHD2 runs as
                os.chown(temporary, folder.st_uid, folder.st_gid)
            os.replace(temporary, self.config_path)
        finally:
            self.restart("start")

    def setup(self, camera: str, mount: str, pixel_size: float, focal_length: int,
              st4: bool = False, name: str = "", binning: int = 1):
        """Set the equipment of the current profile."""
        def change(old):
            found = profile_list(old)
            number = found["current"]
            before = next((p for p in found["profiles"] if p["id"] == number), None)
            title = name or (before["name"] if before else "")
            if any(p["id"] != number and p["name"].lower() == title.lower() for p in found["profiles"]):
                raise NetError("There is already a profile with that name")
            new = merge_settings(old, equipment_settings(camera, mount, pixel_size, focal_length,
                                                         st4, number, title, binning))
            if before and before["camera"] and (
                    (before["camera"], before["focal_length"], before["binning"], before["st4"])
                    != (camera, focal_length, binning, st4)
                    or abs(before["pixel_size"] - pixel_size) > 0.01):
                groups = parse_settings(new)
                forget_calibration(groups, number)
                new = write_settings(groups)
            return new
        self._rewrite(change)

    def change_profile(self, action: str, number: int = 0, name: str = ""):
        before = {p["id"] for p in self.profiles()["profiles"]}
        self._rewrite(lambda old: change_profiles(old, action, number, name))
        if action == "delete":  # its darks must not turn up under a later profile
            gone = before - {p["id"] for p in self.profiles()["profiles"]}
            home = os.path.dirname(self.config_path)
            for i in gone:
                for pattern in ("PHD2_dark_lib_%d.fit", "PHD2_defect_map_%d.fit", "PHD2_defect_map_%d.txt"):
                    for folder in glob.glob(os.path.join(home, "*", "darks_defects")) + \
                            glob.glob(os.path.join(home, ".phd2", "darks_defects")):
                        path = os.path.join(folder, pattern % i)
                        if os.path.exists(path):
                            os.remove(path)

    # -- dark library --------------------------------------------------

    def cancel_darks(self):
        self.cancel.set()

    def build_darks(self, min_ms: int, max_ms: int, frames: int):
        """Start building in the background. The guide scope must be covered."""
        self._claim_darks("Building")
        try:
            exposures = [e for e in self.call("get_exposure_durations") if min_ms <= e <= max_ms]
            if not exposures:
                raise NetError("PHD2 has no exposure in that range")
        except NetError:
            self.darks.update(running=False, message="")
            raise
        self.darks["total"] = len(exposures) * frames
        threading.Thread(target=self._build_darks, args=(exposures, frames), daemon=True).start()

    def _claim_darks(self, message: str):
        """Only one job may work on the library at a time."""
        with self.lock:
            if self.darks["running"]:
                raise NetError("A dark library is being built")
            self.cancel.clear()
            self.darks = {"running": True, "done": 0, "total": 0, "message": message}

    def _capture(self, ms: int):
        path = os.path.join(self.scratch, "cosmostro-dark-%s.fit" % secrets.token_hex(8))
        self.frame_done.clear()
        self.call("capture_single_frame", {"exposure": ms, "save": True, "path": path})
        try:
            if not self.frame_done.wait(ms / 1000 + 60):
                raise NetError("PHD2 did not deliver a frame")
            if not self.frame_result.get("Success"):
                raise NetError("Capture failed: %s" % self.frame_result.get("Error", ""))
            with open(path, "rb") as f:
                return read_fits(f.read())
        finally:
            if os.path.exists(path):
                os.remove(path)

    def _reconnect(self):
        """PHD2 loads the dark library when equipment connects."""
        self.call("set_connected", {"connected": False}, timeout=60)
        self._connect()

    def _connect(self):
        """A PHD2 that stops answering is usually stuck on a popup nobody can see: restart it."""
        try:
            self.call("set_connected", {"connected": True}, timeout=self.connect_timeout)
        except NetError as e:
            if str(e) == NO_ANSWER:
                log.warning("restarting PHD2: it stopped answering")
                self.restart("stop")
                self.restart("start")
                self.lost.set()  # connect again once it is back
            raise

    def _locate_library(self, ms: int):
        """Take one frame to learn the camera's frame size and where PHD2 keeps its files."""
        width, height, _ = self._capture(ms)
        profile = self.call("get_profile")["id"]
        sample = self.call("save_image")["filename"]
        folder = os.path.join(os.path.dirname(sample), "darks_defects")
        if os.path.exists(sample):
            os.remove(sample)
        return (width, height), os.path.join(folder, "PHD2_dark_lib_%d.fit" % profile)

    def _write_library(self, library: str, darks: list, binning: int):
        folder = os.path.dirname(library)
        os.makedirs(folder, exist_ok=True)
        with open(library + ".new", "wb") as f:
            f.write(write_dark_library(darks, binning))
        if os.geteuid() == 0:  # PHD2's user must be able to replace it later
            owner = os.stat(os.path.dirname(folder))
            for path in (folder, library + ".new"):
                os.chown(path, owner.st_uid, owner.st_gid)
        os.replace(library + ".new", library)

    def _build_darks(self, exposures: list, frames: int):
        library = previous = None
        try:
            self.call("stop_capture")
            binning = self.call("get_camera_binning")
            _, library = self._locate_library(exposures[0])
            if os.path.exists(library):  # it would be subtracted from the new darks
                previous = library + ".old"
                os.replace(library, previous)
            self._reconnect()
            darks = []
            for ms in exposures:
                taken = []
                for _ in range(frames):
                    if self.cancel.is_set():
                        raise NetError("Cancelled")
                    width, height, pixels = self._capture(ms)
                    taken.append(pixels)
                    self.darks["done"] += 1
                darks.append((ms, width, height, average(taken)))
            self._write_library(library, darks, binning)
            previous = None
            self._reconnect()
            self.darks["message"] = "Dark library saved. Uncover the guide scope." \
                + clipped_warning(darks)
        except (NetError, OSError, KeyError, TypeError) as e:
            self.darks["message"] = str(e) or "Dark library failed"
            log.warning("dark library: %s", e)
        finally:
            if previous and os.path.exists(previous):  # put the old one back
                os.replace(previous, library)
                try:
                    self._reconnect()
                except NetError:
                    pass
            self.darks["running"] = False

    # Darks shot with another program, such as Ekos using the guide camera.

    def clear_import(self):
        with self.lock:
            self.imported = {}

    def add_dark(self, data: bytes):
        header, _ = fits_header(data)
        try:
            ms = int(round(float(header.get("EXPTIME") or header["EXPOSURE"]) * 1000))
            binning = int(float(header.get("XBINNING", "1")))
            width, height, pixels = read_fits(data)
        except (KeyError, ValueError):
            raise NetError("Not a dark frame: the exposure time or size is missing")
        if header.get("FRAME", "'Dark'").strip("' ").lower() != "dark":
            raise NetError("That file is not marked as a dark frame")
        with self.lock:
            if any(g[:2] != [(width, height), binning] for g in self.imported.values()):
                raise NetError("All darks must have the same size and binning")
            group = self.imported.setdefault(ms, [(width, height), binning, None, 0])
            group[2] = array("L", pixels) if group[2] is None \
                else array("L", map(int.__add__, group[2], pixels))
            group[3] += 1

    def finish_import(self) -> str:
        self._claim_darks("Importing")
        message = ""
        try:
            with self.lock:
                imported = sorted(self.imported.items())
            if not imported:
                raise NetError("No darks were received")
            darks = []
            for ms, (size, binning, total, count) in imported:
                pixels = array("H", ((v + count // 2) // count for v in total))
                darks.append((ms, size[0], size[1], pixels))
            size, library = self._locate_library(darks[0][0])
            if size != darks[0][1:3] or self.call("get_camera_binning") != binning:
                raise NetError("These darks do not match the guide camera's size or binning")
            self._write_library(library, darks, binning)
            self.clear_import()
            self._reconnect()
            message = "Dark library saved with %d exposures." % len(darks) + clipped_warning(darks)
            return message
        finally:
            self.darks.update(running=False, message=message)
