"""Cosmostro Alpaca Server as an INDI driver, "indi_cosmostro_alpaca".

It is listed, started and stopped like any driver, and its settings are INDI properties. The server
itself runs as a child process, so that what is slow or goes wrong there cannot stall the driver.
"""

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from xml.sax.saxutils import quoteattr

from ..indiproxy import on_off, port_in_use, run_driver
from . import NAME, VERSION

log = logging.getLogger("cosmostro-alpaca")
HOME = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def die_with_parent():
    """The server must not outlive its driver and keep the port."""
    try:
        import ctypes
        ctypes.CDLL(None).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass  # not Linux


class Child:
    """The server process, kept running while it is wanted."""

    def __init__(self, indi: str, devices: str, command=None):
        self.indi, self.devices = indi, devices
        self.command = command or [sys.executable, "-u", "-m", "cosmostro.alpaca"]
        self.lock = threading.RLock()
        self.process, self.wanted = None, None  # wanted: (port, discovery)

    def set(self, wanted):
        """(port, discovery) to run, or None to stop. Raises OSError if the port is taken."""
        with self.lock:
            if wanted == self.wanted and self.running():
                return
            if wanted and (not self.wanted or not self.running() or wanted[0] != self.wanted[0]) \
                    and port_in_use(wanted[0]):
                raise OSError("port %d is already in use" % wanted[0])
            self._stop()
            self.wanted = wanted
            if wanted:
                self._start()

    def running(self) -> bool:
        return bool(self.process and self.process.poll() is None)

    def _start(self):
        port, discovery = self.wanted
        args = ["--port", str(port), "--indi", self.indi, "--devices", self.devices]
        if not discovery:
            args.append("--no-discovery")
        # Its output goes to our error log: our standard output is the INDI protocol.
        self.process = subprocess.Popen(self.command + args, cwd=HOME, stdin=subprocess.DEVNULL,
                                        stdout=sys.stderr, preexec_fn=die_with_parent)

    def _stop(self):
        if self.running():
            self.process.terminate()
            try:
                self.process.wait(5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None

    def watch(self, every: float = 5):
        """Restart a server that died."""
        while True:
            time.sleep(every)
            with self.lock:
                if self.wanted and not self.running():
                    log.warning("the Alpaca server stopped; starting it again")
                    try:
                        self._start()
                    except OSError as e:
                        log.error("could not start it: %s", e)


class Driver:
    NAMES = ("CONNECTION", "DRIVER_INFO", "ALPACA_ENABLE", "ALPACA_PORT", "ALPACA_DISCOVERY",
             "CONFIG_PROCESS")
    DEFAULTS = {"enabled": True, "port": 11111, "discovery": True}

    def __init__(self, child: Child, config: str):
        self.child, self.config = child, config
        self.settings = dict(self.DEFAULTS)
        self.error = ""
        try:
            with open(config) as f:
                saved = json.load(f)
            self.settings.update({k: type(v)(saved[k]) for k, v in self.DEFAULTS.items() if k in saved})
        except (OSError, ValueError, TypeError):
            pass  # nothing saved yet
        try:
            self._apply(self.settings)
        except OSError as e:
            self.error = "[ERROR] The server is not running: %s" % e
            log.error(self.error)

    def _apply(self, settings: dict):
        self.child.set((settings["port"], settings["discovery"]) if settings["enabled"] else None)

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.config) or ".", exist_ok=True)
            with open(self.config, "w") as f:
                json.dump(self.settings, f)
        except OSError as e:
            log.warning("could not save %s: %s", self.config, e)

    def property(self, kind: str, name: str, state: str = "") -> str:
        s = self.settings
        pair = lambda on, a, b: [(a, on_off(on)), (b, on_off(not on))]
        switch = ("Switch", " perm='rw' rule='OneOfMany'")
        (type_, extra), label, members = {
            "CONNECTION": (switch, "Connection", pair(True, "CONNECT", "DISCONNECT")),
            "ALPACA_ENABLE": (switch, "Server", pair(s["enabled"], "ENABLED", "DISABLED")),
            "ALPACA_DISCOVERY": (switch, "Discovery", pair(s["discovery"], "ENABLED", "DISABLED")),
            "ALPACA_PORT": (("Number", " perm='rw'"), "Listening", [("PORT", "%d" % s["port"])]),
            "DRIVER_INFO": (("Text", " perm='ro'"), "Driver Info",
                            [("DRIVER_NAME", NAME), ("DRIVER_EXEC", "indi_cosmostro_alpaca"),
                             ("DRIVER_VERSION", VERSION), ("DRIVER_INTERFACE", "32768")]),
            "CONFIG_PROCESS": (("Switch", " perm='rw' rule='AtMostOne'"), "Configuration",
                               [("CONFIG_LOAD", "Off"), ("CONFIG_SAVE", "Off"), ("CONFIG_DEFAULT", "Off")]),
        }[name]
        child = ("def" if kind == "def" else "one") + type_
        number = " format='%.0f' min='1' max='65535' step='1'" if child == "defNumber" else ""
        if not state:
            state = "Ok"
            if name in ("ALPACA_ENABLE", "ALPACA_PORT"):
                state = "Alert" if self.error else "Ok" if s["enabled"] else "Idle"
        body = "".join("<%s name='%s'%s>%s</%s>" % (child, n, number, v, child) for n, v in members)
        return "<%s%sVector device=%s name='%s' label=%s group='%s' state='%s' timeout='0'%s>%s</%s%sVector>\n" % (
            kind, type_, quoteattr(NAME), name, quoteattr(label),
            "Options" if name == "CONFIG_PROCESS" else "Main Control", state,
            extra if kind == "def" else "", body, kind, type_)

    def message(self, text: str) -> str:
        return "<message device=%s timestamp=%s message=%s/>\n" % (
            quoteattr(NAME), quoteattr(time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())), quoteattr(text))

    def handle(self, element) -> str:
        """What to answer to one message from indiserver."""
        if element.tag == "getProperties":
            if element.get("device", NAME) != NAME:
                return ""
            wanted = element.get("name")
            out = "".join(self.property("def", n) for n in self.NAMES if wanted in (None, n))
            return out + (self.message(self.error) if self.error else "")
        if element.get("device") != NAME or not element.tag.startswith("new"):
            return ""
        name = element.get("name")
        values = {child.get("name"): (child.text or "").strip() for child in element}
        if name == "CONNECTION":
            # Ekos disconnects every device when a profile stops; other programs may be using us.
            return self.property("set", name) + self.message("Use Server: Disabled to switch it off")
        if name in ("ALPACA_ENABLE", "ALPACA_DISCOVERY"):
            on = values.get("ENABLED") == "On" or values.get("DISABLED") == "Off"
            key = "enabled" if name == "ALPACA_ENABLE" else "discovery"
            return self._change({key: on}, name, "%s %s" % (
                "Server" if key == "enabled" else "Discovery", "on" if on else "off"))
        if name == "ALPACA_PORT":
            try:
                port = int(float(values.get("PORT", "")))
                if not 1 <= port <= 65535:
                    raise ValueError
            except ValueError:
                return self._refuse(name, "that is not a port number")
            return self._change({"port": port}, name, "The server is now on port %d" % port)
        if name == "CONFIG_PROCESS":
            if values.get("CONFIG_DEFAULT") == "On":
                answer = self._change(dict(self.DEFAULTS), "ALPACA_PORT", "Defaults restored")
                return answer + self.property("set", "ALPACA_DISCOVERY") + self.property("set", name)
            self._save()  # every change is saved already
            return self.property("set", name)
        return ""

    def _change(self, changes: dict, name: str, done: str) -> str:
        wanted = dict(self.settings, **changes)
        try:
            self._apply(wanted)
        except OSError as e:
            return self._refuse(name, str(e))
        self.settings, self.error = wanted, ""
        self._save()
        others = "ALPACA_PORT" if name == "ALPACA_ENABLE" else "ALPACA_ENABLE"
        return self.property("set", name) + self.property("set", others) + self.message(done)

    def _refuse(self, name: str, why: str) -> str:
        text = "[ERROR] Not changed: %s" % why
        log.error(text)
        return self.property("set", name, "Alert") + self.message(text)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    from .indi import LOCAL
    child = Child(os.environ.get("ALPACA_INDI", LOCAL),
                  os.path.expanduser("~/.indi/cosmostro_alpaca_devices.json"))
    driver = Driver(child, os.path.expanduser("~/.indi/cosmostro_alpaca.json"))
    threading.Thread(target=child.watch, daemon=True).start()
    try:
        run_driver(sys.stdin.buffer, sys.stdout.buffer, driver)
    finally:
        child.set(None)
