"""The camera makers' own libraries and firmware are not shipped: each unit downloads them when asked.

They come from the INDI project's public indi-3rdparty repository, at the release our camera drivers
were built from, and nothing is installed unless every file is exactly the one expected.
"""

import hashlib
import logging
import os
import platform
import socket
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request

from . import config
from .netbase import NetError

log = logging.getLogger("cosmostro")
URL = config.load("downloads")["camera_makers"]["url"]
HOST = urllib.parse.urlsplit(URL).hostname


def vendor_list(name: str) -> tuple:
    """(tag, {maker: label, files as (source, target, sha256, rewrite), links}) from name.yaml."""
    listing = config.load(name)
    return listing["tag"], {key: {
        "label": v["label"],
        "files": [(f["source"], f["target"], f["sha256"],
                   (f["rewrite"]["from"], f["rewrite"]["to"]) if f.get("rewrite") else None) for f in v["files"]],
        "links": list((v.get("links") or {}).items()),
    } for key, v in listing["vendors"].items()}


TAG, VENDORS = vendor_list("vendorfiles")


def address(path: str) -> str:
    return URL.format(tag=TAG, path=urllib.parse.quote(path))


def download(path: str) -> bytes:
    with urllib.request.urlopen(address(path), timeout=60) as response:
        return response.read(256 * 1024 * 1024)  # the largest library is 70 MB today


def vendors_here(machine: str = "") -> dict:
    """The files for this processor. None for x86-64 until its bundle has been built, which
    writes their list."""
    if (machine or platform.machine()) != "x86_64":
        return VENDORS
    try:
        return vendor_list("vendorfiles_amd64")[1]
    except FileNotFoundError:
        return {}


def reachable() -> bool:
    try:
        socket.create_connection((HOST, 443), timeout=3).close()
        return True
    except OSError:
        return False


class Vendors:
    def __init__(self, root: str = "/", fetch=download, online=reachable, after=None, vendors=VENDORS):
        self.root, self.fetch, self.online_now, self.vendors = root, fetch, online, vendors
        self.after = self._activate if after is None else after
        self.lock = threading.Lock()
        self.jobs = {}  # vendor -> {"done", "total", "error", "running"}
        self.checked = (float("-inf"), False)

    def _path(self, dest: str) -> str:
        return os.path.join(self.root, dest.lstrip("/"))

    def installed(self, vendor: str) -> bool:
        return all(os.path.exists(self._path(f[1])) for f in self.vendors[vendor]["files"])

    def status(self) -> dict:
        when, online = self.checked
        if time.monotonic() - when > 20:
            online = self.online_now()
            self.checked = (time.monotonic(), online)
        return {"online": online, "vendors": [
            dict(self.jobs.get(key, {}), id=key, label=v["label"], installed=self.installed(key))
            for key, v in self.vendors.items()]}

    def load(self, vendor: str):
        if vendor not in self.vendors:
            raise NetError("Unknown camera maker")
        if not self.online_now():
            raise NetError("No internet connection to download from")
        with self.lock:
            if any(job["running"] for job in self.jobs.values()):
                raise NetError("A download is already running")
            job = self.jobs[vendor] = {"running": True, "done": 0, "error": "",
                                       "total": len(self.vendors[vendor]["files"])}
        threading.Thread(target=self._load, args=(vendor, job), daemon=True).start()

    def _load(self, vendor: str, job: dict):
        try:
            wanted = self.vendors[vendor]
            fetched = []
            for source, dest, digest, rewrite in wanted["files"]:
                data = self.fetch(source)
                got = hashlib.sha256(data).hexdigest()
                if got != digest:
                    log.warning("%s has sha256 %s, expected %s", address(source), got, digest)
                    raise NetError("%s is not the file expected: nothing was installed"
                                   % os.path.basename(source))
                if rewrite:
                    data = data.replace(rewrite[0].encode(), rewrite[1].encode())
                fetched.append((self._path(dest), data))
                job["done"] += 1
            for path, data in fetched:  # only now that all of them are right
                os.makedirs(os.path.dirname(path), exist_ok=True)
                fd, temporary = tempfile.mkstemp(dir=os.path.dirname(path))
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                os.chmod(temporary, 0o755 if ".so" in os.path.basename(path) else 0o644)
                os.replace(temporary, path)
            for link, target in wanted["links"]:
                path = self._path(link)
                if os.path.lexists(path):
                    os.remove(path)
                os.symlink(target, path)
            os.sync()
            self.after()
        except (OSError, ValueError, NetError, subprocess.SubprocessError) as e:
            job["error"] = str(e)
            log.warning("loading %s software: %s", vendor, e)
        finally:
            job["running"] = False

    def _activate(self):
        for command in (["ldconfig"], ["udevadm", "control", "--reload-rules"],
                        ["udevadm", "trigger", "--subsystem-match=usb"]):
            subprocess.run(command, check=True, timeout=60)


class FakeVendors(Vendors):
    """For --simulate: nothing is downloaded or written."""

    def __init__(self):
        super().__init__(online=lambda: True, after=lambda: None)
        self.loaded = set()

    def installed(self, vendor: str) -> bool:
        return vendor in self.loaded

    def _load(self, vendor: str, job: dict):
        for job["done"] in range(1, job["total"] + 1):
            time.sleep(0.01)
        self.loaded.add(vendor)
        job["running"] = False
