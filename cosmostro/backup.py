"""Files to take away: the night's guide logs, and a backup of every setting.

A backup is a zip of settings.json (the appliance's own settings and its networks, with their
passwords) and the files PHD2 and the INDI drivers keep. Restoring one trusts nothing in it: only
those names are written, and only under the home folder of the user the programs run as.
"""

import calendar
import glob
import io
import json
import os
import re
import stat
import time
import zipfile

from .netbase import NetError

FORMAT = 1
MAX_UNPACKED = 256 * 1024 * 1024
MAX_UPLOAD = 96 * 1024 * 1024
PHD2_CONFIG = "phd2.config"  # its name in the zip, wherever it lives
KEPT = re.compile(r"(\.phd2|PHD2|phd2)/darks_defects/PHD2_[A-Za-z0-9_]+\.(fit|txt)"
                  r"|\.indi/[^/\\\x00-\x1f]+\.(xml|json)")
PATTERNS = (".phd2/darks_defects/*", "PHD2/darks_defects/*", "phd2/darks_defects/*",
            ".indi/*.xml", ".indi/*.json")
LOG_NAME = re.compile(r"PHD2_GuideLog_(\d{4}-\d\d-\d\d_\d{6})\.txt")


def _plain(path: str) -> bool:
    """An ordinary file, not a link: we run as root, and the folder is not ours alone."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _read(path: str) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as f:
        return f.read()


# -- guide logs ---------------------------------------------------------

def _night(epoch: float, offset: int) -> str:
    """The date a night started: noon to noon, in local time."""
    return time.strftime("%Y-%m-%d", time.gmtime(epoch + offset - 12 * 3600))


def guide_logs(home: str, offset: int) -> tuple:
    """(night, [paths]) of the latest night with anything guided or calibrated; offset is the
    local time's distance from UTC in seconds."""
    logs = []
    for path in glob.glob(os.path.join(home, "PHD2", "*")) + \
            glob.glob(os.path.join(home, "Documents", "PHD2", "*")):
        found = LOG_NAME.fullmatch(os.path.basename(path))
        if not found or not _plain(path):
            continue
        data = _read(path)
        if b"Guiding Begins" not in data and b"Calibration Begins" not in data:
            continue  # PHD2 starts an empty log every time it starts
        written = os.path.getmtime(path)
        started = calendar.timegm(time.strptime(found.group(1), "%Y-%m-%d_%H%M%S")) - offset
        logs.append((min(started, written), written, path))
    if not logs:
        return "", []
    night = max(_night(written, offset) for _, written, _ in logs)
    return night, sorted(path for started, written, path in logs
                         if _night(started, offset) <= night <= _night(written, offset))


def zip_files(paths: list) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path in paths:
            z.writestr(os.path.basename(path), _read(path))
    return out.getvalue()


# -- backup ---------------------------------------------------------------

def make(state: dict, system: dict, config_path: str) -> bytes:
    """state: the appliance's settings; system: what the computer holds (networks and so on)."""
    home = os.path.dirname(config_path) or "."
    kept = {k: v for k, v in state.items() if k != "clock"}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("settings.json", json.dumps({"cosmostro_backup": FORMAT, "made": int(time.time()),
                                                "state": kept, "system": system}, indent=2))
        if _plain(config_path):
            z.writestr(PHD2_CONFIG, _read(config_path))
        for pattern in PATTERNS:
            for path in sorted(glob.glob(os.path.join(glob.escape(home), pattern))):
                name = os.path.relpath(path, home).replace(os.sep, "/")
                if KEPT.fullmatch(name) and _plain(path):
                    z.writestr(name, _read(path))
    if out.tell() > MAX_UPLOAD:
        raise NetError("The backup is too large to restore: delete dark libraries you do not need")
    return out.getvalue()


def _check_system(system) -> dict:
    """The parts a restore acts on, each of the kind it must be."""
    def texts(found, *keys):
        return isinstance(found, dict) and all(isinstance(found.get(k), str) for k in keys)

    if not isinstance(system, dict) or not isinstance(system.get("networks"), list) \
            or not all(texts(n, "ssid", "password") and 1 <= len(n["ssid"]) <= 32 for n in system["networks"]) \
            or not isinstance(system.get("settings"), dict) \
            or not all(isinstance(v, str) for v in system["settings"].values()):
        raise NetError("That backup is damaged")
    password = system.get("hotspot_password")
    if password is not None and not (isinstance(password, str) and 8 <= len(password) <= 63):
        raise NetError("That backup is damaged")
    wired = system.get("wired")
    if wired is not None and not (isinstance(wired, dict) and wired.get("method") in ("auto", "static", "share")
                                  and isinstance(wired.get("values"), dict)):
        raise NetError("That backup is damaged")
    return system


def read(data: bytes, defaults: dict) -> tuple:
    """(state, system, {name: bytes}) from a backup, checked as a whole before anything changes."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                raise NetError("That backup is too large")
            settings = json.loads(z.read("settings.json"))
            if settings.get("cosmostro_backup") != FORMAT:
                raise NetError("That backup is from a different version of Cosmostro")
            files = {name: z.read(name) for name in z.namelist()
                     if name == PHD2_CONFIG or KEPT.fullmatch(name)}
        saved, system = settings["state"], _check_system(settings["system"])
        state = {}
        for key, value in saved.items():
            if key not in defaults or key == "clock":
                continue
            expected = defaults[key]
            if expected is not None and value is not None and type(expected) is not type(value):
                raise NetError("That backup is damaged")
            state[key] = value
        if not re.fullmatch(r"[0-9a-f]{32}\$[0-9a-f]{64}", str(state.get("admin_hash"))):
            raise NetError("That backup is damaged")
    except (zipfile.BadZipFile, KeyError, ValueError, AttributeError, OSError, EOFError):
        raise NetError("That is not a Cosmostro backup")
    return state, system, files


def write_files(files: dict, config_path: str):
    """Put the programs' files back, owned by whoever owns the home folder."""
    home = os.path.realpath(os.path.dirname(config_path) or ".")
    owner = os.stat(home)
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    for name, data in files.items():
        path = os.path.join(home, os.path.basename(config_path)) if name == PHD2_CONFIG \
            else os.path.join(home, *name.split("/"))
        folder = os.path.dirname(path)
        missing, above = [], folder
        while not os.path.lexists(above):
            missing.append(above)
            above = os.path.dirname(above)
        if os.path.realpath(above) != above:  # a link leading who knows where
            raise NetError("Could not restore %s" % name)
        os.makedirs(folder, exist_ok=True)
        temporary = path + ".restoring"
        if os.path.lexists(temporary):
            os.remove(temporary)
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644), "wb") as f:
            f.write(data)
        if root:
            for made in missing + [temporary]:
                os.chown(made, owner.st_uid, owner.st_gid, follow_symlinks=False)
        os.replace(temporary, path)
