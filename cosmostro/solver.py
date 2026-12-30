"""Plate solving with ASTAP: where the telescope really points, from a picture by the main camera.

The mount keeps the only pointing model. The unit solves a picture and then either moves the mount
(to centre a star the hand controller asked for, before the owner accepts it there) or syncs it.
A solve is never blind: it starts from the chosen star, or from where the mount says it points.

ASTAP (Han Kleijn, Mozilla Public License 2.0, https://www.hnsky.org/astap.htm) and its star
databases are not shipped: the unit downloads them when asked, and installs nothing unless the
file is exactly the one expected.
"""

import hashlib
import logging
import math
import os
import platform
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from array import array
import sys

from .alpaca.indi import number
from .mount import COORD, hour_angle
from .netbase import NetError
from .stars import STARS

log = logging.getLogger("cosmostro")

SOURCE = "https://sourceforge.net/projects/astap-program/files/%s/download"
PROGRAMS = {  # processor -> (file, sha256)
    "aarch64": ("linux_installer/astap_command-line_version_Linux_aarch64.zip",
                "ef477acb0d1423df9a4846e3e4dfc3e5ee526081948ce00444ed9f689475af7b"),
    "x86_64": ("linux_installer/astap_command-line_version_Linux_amd64.zip",
               "55d319df0ae60248af8f4e0cbc41fee20b6cb9247ec9f7ed5f07cbc7aa7a5f86"),
}
# Coarsest first: (name, smallest field height in degrees, download in MB, sha256)
DATABASES = (
    ("d05", 0.6, 102, "39d59b73cb960fa0956c35162e70b09a8af10ef20a1e8f5cae7b77d48be5ce31"),
    ("d20", 0.3, 400, "c1cb092cb47563ebf095988358746e0c905a16f6a9b860152bc1caf10b788252"),
    ("d50", 0.2, 901, "ca89a958ca0808185f0e546541b4ac73addc40fee4ad8bdd8bb79981c1dd8b43"),
)
WIDEST = 6.0              # degrees: the D databases go no wider
# (degrees searched around the starting point, extra options). Never the whole sky. The last try
# matches stars more loosely, which solved a crowded field the usual tolerance did not.
PASSES = ((10, []), (30, []), (10, ["-t", "0.01"]))
LOWEST = 10               # degrees above the horizon a star must be to be sent to
FARTHEST = 30             # degrees: a larger correction than this is not believed
ATTEMPTS = 4
# The unit cannot see the hand controller, and the mount only says whether it is aligned at all,
# which a Quick Align already is. So a star counts when it was centred here and the owner then says
# Align was pressed, until the mount is disconnected, the unit is power cycled or they start over.
STARS_NEEDED = 2
APART = 20             # degrees between the two: any closer and the second replaces the first
TAKEN = 30             # arc minutes: after Align the mount should read this close to the picture
# Practice, to try the steps indoors: with the simulator camera chosen, whose stars are invented so
# that no solver can place them, the answer is made up. The mount "really" points this far (RA
# hours, Dec degrees) from where it says, and is moved and synced by that answer as usual. As with a
# real mount, a sync takes the error away where it was made: it grows back over PRACTICE_REACH.
PRACTICE_REACH = 10.0  # degrees from the last sync at which the whole error is there again
PRACTICE_CAMERA = "Cosmostro CCD"
PRACTICE_ERROR = (0.08, 1.5)
SIMULATOR_MOUNT = "Telescope Simulator"


# -- where things are ---------------------------------------------------

def precess(ra: float, dec: float, epoch: float, to_now: bool = True) -> tuple:
    """Between J2000 (catalogues, ASTAP) and the date (what a mount is told). RA in hours."""
    t = (epoch / 86400.0 + 2440587.5 - 2451545.0) / 36525
    second = math.pi / 648000
    zeta = (2306.2181 * t + 0.30188 * t * t + 0.017998 * t ** 3) * second
    z = (2306.2181 * t + 1.09468 * t * t + 0.018203 * t ** 3) * second
    theta = (2004.3109 * t - 0.42665 * t * t - 0.041833 * t ** 3) * second
    first, last, tilt = (zeta, z, theta) if to_now else (-z, -zeta, -theta)
    a, d = math.radians(ra * 15) + first, math.radians(dec)
    x = math.cos(d) * math.sin(a)
    y = math.cos(tilt) * math.cos(d) * math.cos(a) - math.sin(tilt) * math.sin(d)
    w = math.sin(tilt) * math.cos(d) * math.cos(a) + math.cos(tilt) * math.sin(d)
    return (math.degrees(math.atan2(x, y) + last) / 15) % 24, math.degrees(math.asin(max(-1, min(1, w))))


def separation(a: tuple, b: tuple) -> float:
    """Degrees between two (RA hours, Dec degrees)."""
    r1, d1, r2, d2 = math.radians(a[0] * 15), math.radians(a[1]), math.radians(b[0] * 15), math.radians(b[1])
    h = math.sin((d2 - d1) / 2) ** 2 + math.cos(d1) * math.cos(d2) * math.sin((r2 - r1) / 2) ** 2
    return math.degrees(2 * math.asin(min(1, math.sqrt(h))))


def altitude(ra: float, dec: float, latitude: float, longitude: float, epoch: float) -> float:
    angle = math.radians(hour_angle(ra, longitude, epoch))
    d, p = math.radians(dec), math.radians(latitude)
    return math.degrees(math.asin(math.sin(p) * math.sin(d) + math.cos(p) * math.cos(d) * math.cos(angle)))


def field_height(pixels: int, size_um: float, focal_mm: float) -> float:
    """Degrees of sky from top to bottom of the picture."""
    return math.degrees(2 * math.atan(pixels * size_um / 1000 / 2 / focal_mm))


def database_for(fov: float, installed=()) -> str:
    """The one to use: an installed one that is fine enough, else the smallest to download."""
    if fov > WIDEST:
        raise NetError("A field %.1f° tall is too wide for the solver (6° at most)" % fov)
    fine = [name for name, least, _, _ in DATABASES if fov >= least]
    if not fine:
        raise NetError("A field %.2f° tall is too narrow to solve (0.2° at least). "
                       "Use a reducer or a bigger sensor." % fov)
    return next((name for name in fine if name in installed), fine[0])


FLIP = bytes(v ^ 0x80 for v in range(256))


def fits(width: int, height: int, rows) -> bytes:
    """A 16-bit FITS picture from rows of 8 or 16 bit values."""
    cards = [("SIMPLE", "T"), ("BITPIX", "16"), ("NAXIS", "2"), ("NAXIS1", width), ("NAXIS2", height),
             ("BZERO", "32768"), ("BSCALE", "1")]
    header = "".join("%-8s= %20s%50s" % (key, value, "") for key, value in cards) + "%-80s" % "END"
    # FITS stores the high byte first, signed: flip its top bit. All without a loop in Python,
    # which would take many seconds for a large camera.
    if rows.typecode == "B":
        stored = bytearray(2 * len(rows))
        stored[0::2] = rows.tobytes().translate(FLIP)
    else:
        copy = array("H", rows)
        if sys.byteorder == "little":
            copy.byteswap()
        stored = bytearray(copy.tobytes())
        stored[0::2] = stored[0::2].translate(FLIP)
    data = bytes(stored)
    return header.ljust(2880).encode() + data + bytes(-len(data) % 2880)


def read_solution(path: str):
    """(RA hours, Dec degrees), J2000, of the middle of the picture; None if it was not solved."""
    values = {}
    try:
        with open(path, errors="replace") as f:
            for line in f:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
        if values.get("PLTSOLVD") != "T":
            return None
        return float(values["CRVAL1"]) / 15 % 24, float(values["CRVAL2"])
    except (OSError, KeyError, ValueError):
        return None


def download(url: str, path: str, progress) -> str:
    """To a file, returning its sha256."""
    digest, done = hashlib.sha256(), 0
    with urllib.request.urlopen(url, timeout=60) as response, open(path, "wb") as f:
        while True:
            part = response.read(1 << 20)
            if not part:
                return digest.hexdigest()
            f.write(part)
            digest.update(part)
            done += len(part)
            progress(done)


# -- the solver ----------------------------------------------------------

class Solver:
    def __init__(self, folder: str, state, mount, focus, clock=time.time, fetch=download,
                 run=subprocess.run, machine: str = ""):
        self.folder, self.state, self.mount, self.focus = folder, state, mount, focus
        self.clock, self.fetch, self.run_program = clock, fetch, run
        self.machine = machine or platform.machine()
        self.settle = 2.0  # seconds after a slew before the picture
        self.message, self.bad = "", False
        self.points = []   # newest last: what was solved, and how far off the mount was
        self.job = {"running": False, "done": 0, "total": 0, "error": "", "database": ""}
        self.lock = threading.Lock()
        self.busy, self.moving = False, False
        self.practice_synced = None  # where the last practice sync was made, (RA hours, Dec)
        self.centred = None  # a star centred and not yet accepted
        mount.lost = self.lost
        self.doing, self.using = "", ""  # the job under way or last done, and the mount it is on

    # -- the software ---------------------------------------------------

    def _program(self) -> str:
        return os.path.join(self.folder, "astap_cli")

    def installed(self) -> list:
        return [name for name, _, _, _ in DATABASES
                if os.path.exists(os.path.join(self.folder, name + ".done"))]

    def install(self, database: str):
        found = next((d for d in DATABASES if d[0] == database), None)
        if not found:
            raise NetError("Unknown star database")
        if self.machine not in PROGRAMS:
            raise NetError("There is no solver for this processor")
        with self.lock:
            if self.job["running"]:
                raise NetError("A download is already running")
            os.makedirs(self.folder, exist_ok=True)
            if shutil.disk_usage(self.folder).free < found[2] * 3.5 * 1e6:
                raise NetError("Not enough free space: about %d MB is needed" % (found[2] * 3.5))
            self.job = {"running": True, "done": 0, "total": found[2], "error": "", "database": database}
        threading.Thread(target=self._install, args=(found,), daemon=True).start()

    def _install(self, database: tuple):
        name, _, _, digest = database
        try:
            if not os.path.exists(self._program()):
                source, expected = PROGRAMS[self.machine]
                self._unpack(source, expected, program=True)
            self._unpack("star_databases/%s_star_database.zip" % name, digest)
            with open(os.path.join(self.folder, name + ".done"), "w"):
                pass
        except (OSError, ValueError, NetError, zipfile.BadZipFile) as e:
            self.job["error"] = str(e)
            log.warning("installing the plate solver: %s", e)
        finally:
            self.job["running"] = False

    def _unpack(self, source: str, expected: str, program: bool = False):
        with tempfile.TemporaryDirectory(dir=self.folder) as scratch:
            archive = os.path.join(scratch, "download.zip")
            got = self.fetch(SOURCE % source, archive,
                             lambda done: None if program else self.job.update(done=done // 10 ** 6))
            if got != expected:
                raise NetError("The download is not the file expected, so nothing was installed. "
                               "A newer version may have been published.")
            with zipfile.ZipFile(archive) as z:
                for entry in z.infolist():
                    base = os.path.basename(entry.filename)  # never a path from the archive
                    if not base:
                        continue
                    target = os.path.join(scratch, base)
                    with z.open(entry) as read, open(target, "wb") as f:
                        shutil.copyfileobj(read, f)
                    if program:
                        os.chmod(target, 0o755)
                    os.replace(target, os.path.join(self.folder, base))

    # -- the telescope --------------------------------------------------

    def optics(self) -> dict:
        return dict({"focal": 0, "factor": 1.0}, **self.state["optics"])

    def set_optics(self, focal: float, factor: float):
        self.state.update(optics={"focal": focal, "factor": factor})

    def camera_field(self, camera: str):
        """Height of the picture in degrees, or None while the focal length or camera is unknown."""
        indi, optics = self.focus._client(), self.optics()
        pixels = indi.value(camera, "CCD_INFO", "CCD_MAX_Y", 0)
        size = indi.value(camera, "CCD_INFO", "CCD_PIXEL_SIZE_Y", 0) \
            or indi.value(camera, "CCD_INFO", "CCD_PIXEL_SIZE", 0)
        if not (pixels and size and optics["focal"]):
            return None
        return field_height(pixels, size, optics["focal"] * optics["factor"])

    def practising(self, camera: str) -> bool:
        return camera.startswith(PRACTICE_CAMERA)

    # -- which stars the hand controller has ------------------------------

    def _boot(self) -> str:
        return self.mount.site.backend.boot_id()

    def accepted(self) -> list:
        """The stars accepted since this power-on, on the mount that is connected."""
        saved = self.state["alignment"]
        if not saved or saved["boot"] != self._boot() or saved["mount"] not in self.mount.mounts():
            return []
        return saved["stars"]

    def alignment(self) -> dict:
        return {"stars": [s["name"] for s in self.accepted()], "needed": STARS_NEEDED,
                "centred": self.centred["name"] if self.centred else ""}

    def forget(self):
        self.centred = None
        self.state.update(alignment=None)

    def lost(self, mount: str):
        """It may come back having been switched off, with nothing of its alignment."""
        if self.centred and self.centred["mount"] == mount:
            self.centred = None
        if (self.state["alignment"] or {}).get("mount") == mount:
            self.forget()

    def _count(self, star: dict) -> str:
        """Add the accepted star, and say how far the alignment has got."""
        kept = self.accepted() if (self.state["alignment"] or {}).get("mount") == star["mount"] else []
        near = [s for s in kept if s["name"] == star["name"]
                or separation((s["ra"], s["dec"]), (star["ra"], star["dec"])) < APART]
        stars = [s for s in kept if s not in near] + [{k: star[k] for k in ("name", "ra", "dec")}]
        self.state.update(alignment={"boot": self._boot(), "mount": star["mount"],
                                     "stars": stars[-STARS_NEEDED:]})
        if len(stars) >= STARS_NEEDED:
            return "%s accepted. Both stars are done." % star["name"]
        if near and near[0]["name"] != star["name"]:
            return "%s is too close to %s, so it replaces it. Choose a star well away." % (star["name"],
                                                                                          near[0]["name"])
        return "%s accepted: 1 of %d. Now one well away from it." % (star["name"], STARS_NEEDED)

    def accept(self, camera: str):
        """The owner says they accepted the star just centred on the hand controller."""
        star = self.centred
        if not star:
            raise NetError("Centre a star first")
        name, props = self.mount._one(star["mount"])
        if self.practising(camera) and name == SIMULATOR_MOUNT:  # no hand controller: sync stands in
            def work(mount, generation):
                self.mount.sync(mount, star["ra"], star["dec"], generation)
                self.practice_synced = (star["ra"], star["dec"])
                self.centred = None
                self.say(self._count(star))
            self._start(work, "accept", name)
            return
        off = separation((star["ra"], star["dec"]), self._reported(name)) * 60
        self.centred, self.doing = None, "accept"
        words = self._count(star)
        if off > TAKEN:
            self.say("%s But the mount reads %.0f′ from where the picture put it: if Align did not go "
                     "through, press Start over." % (words, off), True)
        else:
            self.say(words)

    # -- solving ----------------------------------------------------------

    def _reported(self, name: str) -> tuple:
        """Where the mount says it points: (RA hours, Dec), of the date."""
        _, props = self.mount._one(name)
        values = props[COORD][1]
        return number(values["RA"]), number(values["DEC"])

    def _check(self, generation: int):
        if self.mount.generation != generation or self.focus.stop_asked.is_set():
            raise NetError("Stopped")

    def solve(self, camera: str, seconds: float, hint: tuple, generation: int) -> tuple:
        """Take a picture and solve it, starting at hint. Both (RA hours, Dec) of the date."""
        optics = self.optics()
        if not optics["focal"]:
            raise NetError("Enter the telescope's focal length first")
        self._check(generation)
        self.say("Taking a picture")
        self.focus.expose(camera, seconds, measured=False)
        if self.practising(camera):
            ra, dec = self._reported(self.using)
            share = 1.0 if self.practice_synced is None \
                else min(1.0, separation((ra, dec), self.practice_synced) / PRACTICE_REACH)
            return (ra + PRACTICE_ERROR[0] * share) % 24, max(-90, min(90, dec + PRACTICE_ERROR[1] * share))
        width, height, rows, colour = self.focus.frame
        indi = self.focus._client()
        size = indi.value(camera, "CCD_INFO", "CCD_PIXEL_SIZE_Y", 0) \
            or indi.value(camera, "CCD_INFO", "CCD_PIXEL_SIZE", 0)
        if not size:
            raise NetError("The camera does not say how big its pixels are")
        binning = indi.value(camera, "CCD_BINNING", "VER_BIN", 1) or 1
        fov = field_height(height, size * binning, optics["focal"] * optics["factor"])
        database = database_for(fov, self.installed())
        if database not in self.installed() or not os.path.exists(self._program()):
            raise NetError("Download the solver first (%s)" % database.upper())
        start = precess(*hint, self.clock(), to_now=False)
        with tempfile.TemporaryDirectory(dir=self.folder) as scratch:
            picture, base = os.path.join(scratch, "picture.fits"), os.path.join(scratch, "solution")
            with open(picture, "wb") as f:
                f.write(fits(width, height, rows))
            for radius, extra in PASSES:
                self._check(generation)
                self.say("Solving, within %d° of the starting point" % radius)
                command = [self._program(), "-f", picture, "-o", base, "-d", self.folder, "-D", database,
                           "-ra", "%.6f" % start[0], "-spd", "%.5f" % (start[1] + 90),
                           "-r", str(radius), "-fov", "%.4f" % fov] + (["-z", "2"] if colour else []) + extra
                try:
                    done = self.run_program(command, capture_output=True, timeout=150)
                except subprocess.TimeoutExpired:
                    raise NetError("The solver took too long")
                solution = read_solution(base + ".ini")
                if solution:
                    self._check(generation)
                    return precess(*solution, self.clock())
                if done.returncode == 2:
                    raise NetError("Too few stars in the picture. Check focus, cloud, the cap and the exposure.")
                if done.returncode in (32, 33):
                    raise NetError("The star database is damaged: download it again")
        raise NetError("Could not solve the picture. Check focus and cloud, the focal length (field "
                       "%.2f° tall), and that the telescope is within %d° of the starting point."
                       % (fov, PASSES[1][0]))

    # -- jobs -------------------------------------------------------------

    def say(self, text: str, bad: bool = False):
        self.message, self.bad = text, bad

    def _start(self, work, doing: str, name: str = ""):
        name, _ = self.mount._one(name)
        if self.mount.flipping:
            raise NetError("A meridian flip is under way")
        seen = self.mount.reading(self.mount.mounts()[name])
        if seen["parked"] or seen["parking"]:
            raise NetError("%s is parked" % name)
        if seen["slewing"]:
            raise NetError("%s is slewing. Wait for it to arrive." % name)
        generation = self.mount.generation

        def run():
            self.busy, self.doing, self.using = True, doing, name
            try:
                work(name, generation)
            except NetError as e:
                self.say("Stopped" if str(e) == "stopped" else str(e), str(e).lower() != "stopped")
                log.info("plate solve: %s", e)
            except Exception:
                self.say("Plate solving failed", True)
                log.exception("plate solving failed")
            finally:
                self.busy = self.moving = False
            return ""
        self.say("Starting")
        try:
            self.focus._start("plate solving", run)  # one user of the camera at a time
        except NetError:
            raise NetError("The camera is busy: wait for focusing or solving to finish")

    def stop(self):
        self.focus.stop()
        if self.moving:
            self.mount.stop()

    def _slew(self, name: str, target: tuple, generation: int):
        self.moving = True
        self.mount.slew(name, target[0], target[1], generation)
        self.moving = False
        time.sleep(self.settle)

    def _record(self, kind: str, solved: tuple, mount: tuple, label: str = ""):
        """error: arc minutes between the picture and where it should have been."""
        entry = {"time": self.clock(), "kind": kind, "label": label, "ra": solved[0], "dec": solved[1],
                 "error": round(separation(solved, mount) * 60, 2)}
        self.points = (self.points + [entry])[-30:]
        log.info("plate solve %s %s: RA %.5f h Dec %.4f, off by %.2f'",
                 kind, label, solved[0], solved[1], entry["error"])
        return entry

    def star(self, name: str) -> tuple:
        """A named star, of the date."""
        found = next((s for s in STARS if s[0] == name), None)
        if not found:
            raise NetError("Unknown star")
        _, ra, dec, pm_ra, pm_dec = found
        years = (self.clock() - 946728000) / 31557600
        dec += pm_dec * years / 3.6e6
        ra += pm_ra * years / 3.6e6 / 15 / max(0.01, math.cos(math.radians(dec)))
        return precess(ra, dec, self.clock())

    def _altitude(self, where: tuple):
        place = self.mount.site.place()
        if not (place and place["confirmed"] and self.mount.site.clock_source()):
            return None
        return altitude(where[0], where[1], place["lat"], place["lon"], self.clock())

    def centre(self, camera: str, seconds: float, star: str):
        """Put a star in the middle of the picture, for the owner to accept on the hand controller."""
        target = self.star(star)
        height = self._altitude(target)
        if height is None:
            raise NetError("Set the time and location first")
        if height < LOWEST:
            raise NetError("%s is too low: %.0f° above the horizon" % (star, height))

        def work(name, generation):
            self.centred = None
            fov = self.camera_field(camera) or 1.0
            close = max(1.0, fov * 60 * 0.03)  # arc minutes: 3% of the picture
            for attempt in range(ATTEMPTS):
                solved = self.solve(camera, seconds, target, generation)
                reported = self._reported(name)
                apart = separation(solved, target) * 60
                self._record("centre", solved, target, star)  # how far the picture is from the star
                if apart <= close:
                    self.centred = {"name": star, "mount": name, "ra": solved[0], "dec": solved[1]}
                    self.say("%s is centred, %.1f′ from the middle. Accept it on the hand controller."
                             % (star, apart))
                    return
                if attempt == ATTEMPTS - 1:
                    raise NetError("Still %.1f′ from %s after %d moves" % (apart, star, attempt))
                # The simulator mount has no hand controller to slew it near the star first.
                if apart > FARTHEST * 60 and not (self.practising(camera) and name == SIMULATOR_MOUNT):
                    raise NetError("The picture is %.0f° from %s, so the mount was not moved"
                                   % (apart / 60, star))
                self.say("%.1f′ from %s: moving" % (apart, star))
                # Ask for what the mount calls the place that is this far from where it thinks it is.
                ra = (reported[0] + (target[0] - solved[0] + 12) % 24 - 12) % 24
                dec = max(-90, min(90, reported[1] + target[1] - solved[1]))
                self._slew(name, (ra, dec), generation)
        self._start(work, "centre")

    def _hint(self, name: str, star: str) -> tuple:
        return self.star(star) if star else self._reported(name)

    def sync_here(self, camera: str, seconds: float, star: str = ""):
        def work(name, generation):
            solved = self.solve(camera, seconds, self._hint(name, star), generation)
            entry = self._record("sync", solved, self._reported(name), star)
            self.mount.sync(name, solved[0], solved[1], generation)
            if self.practising(camera):
                self.practice_synced = solved
            self.say("Synced. The mount was %.1f′ off." % entry["error"])
        self._start(work, "sync")

    def check(self, camera: str, seconds: float, star: str = ""):
        def work(name, generation):
            solved = self.solve(camera, seconds, self._hint(name, star), generation)
            entry = self._record("check", solved, self._reported(name), star)
            self.say("The mount is %.1f′ off here." % entry["error"])
        self._start(work, "check")

    def go_back(self, camera: str, seconds: float, stamp: float):
        """Send the mount to a place solved before, and see how far from it it really ends up."""
        entry = next((p for p in self.points if p["time"] == stamp), None)
        if not entry:
            raise NetError("That point is gone")
        target = (entry["ra"], entry["dec"])
        height = self._altitude(target)
        if height is None or height < LOWEST:
            raise NetError("That place is too low now, or the time and location are not set")

        def work(name, generation):
            self.say("Going back")
            self._slew(name, target, generation)
            solved = self.solve(camera, seconds, target, generation)
            found = self._record("return", solved, target)
            self.say("Sent back to that place, the mount is %.1f′ off." % found["error"])
        self._start(work, "return")

    # -- the page ---------------------------------------------------------

    def telescope(self):
        """Where the mount says it points now, or None."""
        for name, props in self.mount.mounts().items():
            values = props[COORD][1]
            if "RA" in values and "DEC" in values:
                return {"name": name, "ra": number(values["RA"]), "dec": number(values["DEC"])}
        return None

    def status(self) -> dict:
        installed = self.installed()
        cameras = []
        for name in self.focus.equipment()["cameras"]:
            entry = {"name": name, "field": self.camera_field(name), "database": None, "problem": "",
                     "missing": False,  # its database has to be downloaded
                     "practice": self.practising(name)}
            if entry["field"]:
                try:
                    entry["database"] = database_for(entry["field"], installed)
                    entry["missing"] = entry["database"] not in installed
                except NetError as e:
                    entry["problem"] = str(e)
            cameras.append(entry)
        stars = []
        for star in STARS:
            height = self._altitude(self.star(star[0]))
            if height is None or height >= LOWEST:
                stars.append({"name": star[0], "altitude": None if height is None else round(height)})
        sizes = {name: size for name, _, size, _ in DATABASES}
        return {"telescope": self.telescope(), "cameras": cameras, "optics": self.optics(), "installed": installed, "sizes": sizes,
                "download": dict(self.job), "stars": stars, "busy": self.busy,
                "doing": self.doing if self.busy else "", "moving": self.moving,
                "job": self.doing, "message": self.message, "bad": self.bad, "points": list(self.points),
                "alignment": self.alignment()}
