"""INDI device management: choose drivers, connect devices, edit their settings.

Drivers are started and stopped through indiserver's control FIFO. Devices and their
properties are read over an ordinary INDI connection (images are never requested).
"""

import glob
import http.client
import json
import logging
import os
import socket
import threading
import time
import xml.etree.ElementTree as ET

from .netbase import NetError

log = logging.getLogger("cosmostro")

KINDS = ("Text", "Number", "Switch", "Light", "BLOB")
ALPACA = "Cosmostro Alpaca Server"
SOFTWARE = ("Compression Relay", ALPACA)  # drivers that are not equipment
# What a camera PHD2 is using must not be told from the Devices page. Gain and offset may.
GUIDING_HOLDS = ("CCD_EXPOSURE", "CCD_ABORT_EXPOSURE", "CCD_BINNING", "CCD_FRAME", "CCD_CAPTURE_FORMAT",
                 "CCD_VIDEO_STREAM", "UPLOAD_MODE")


def load_catalog(folder: str = "/usr/share/indi") -> list:
    """[{driver, label, group}] from the XML files INDI and its drivers install."""
    found = {}
    for path in sorted(glob.glob(os.path.join(folder, "*.xml"))):
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError):
            continue
        for group in root.iter("devGroup"):
            for device in group.iter("device"):
                driver = (device.findtext("driver") or "").strip()
                label = device.get("label") or driver
                if driver and label not in found:
                    found[label] = {"driver": driver, "label": label,
                                    "group": group.get("group", "Other")}
    return sorted(found.values(), key=lambda d: (d["group"], d["label"]))

def number(text: str) -> str:
    """A decimal, or degrees/hours as 12:34:56 the way the INDI panel accepts them."""
    if ":" not in text:
        float(text)
        return text
    parts = text.strip().split(":")
    if len(parts) > 3:
        raise ValueError(text)
    sign = -1 if parts[0].startswith("-") else 1
    return "%.10g" % (sign * sum(abs(float(p)) / 60 ** i for i, p in enumerate(parts)))


class Devices:
    def __init__(self, state, catalog, fifo: str, running_file: str, server=("127.0.0.1", 7624)):
        self.state, self.catalog, self.fifo = state, catalog, fifo
        self.running_file, self.server = running_file, server
        self.lock = threading.RLock()
        self.devices = {}  # name -> property name -> property
        self.messages = []
        self.exposures = {}  # camera -> what its driver last said about exposing
        self.connected_at = {}  # device -> when it was last seen to connect
        self.conflicts = {}  # camera -> when two programs were last seen to fight over it
        self.sock = None
        self.tried = set()  # devices already auto-connected since they appeared
        self.notify = lambda text, kind="info": None  # told when a device comes or goes

    # -- drivers -------------------------------------------------------

    def command(self, action: str, driver: str):
        try:
            fd = os.open(self.fifo, os.O_WRONLY | os.O_NONBLOCK)  # never hang with no reader
            with os.fdopen(fd, "w") as f:
                f.write("%s %s\n" % (action, driver))
        except OSError:
            raise NetError("The INDI server is not running")

    def running(self) -> list:
        """The file lives with indiserver, so it vanishes when the server restarts."""
        try:
            with open(self.running_file) as f:
                return json.load(f)
        except (OSError, ValueError):
            return []

    def _set_running(self, drivers: list):
        with open(self.running_file, "w") as f:
            json.dump(drivers, f)

    def _known(self, driver: str):
        # Only catalog names reach the FIFO, so a request cannot inject commands.
        if driver not in {d["driver"] for d in self.catalog}:
            raise NetError("Unknown driver")

    def start_driver(self, driver: str):
        with self.lock:
            self._known(driver)
            if driver not in self.running():
                self.command("start", driver)
                self._set_running(self.running() + [driver])
            if driver not in self.state["indi_drivers"]:
                self.state.update(indi_drivers=self.state["indi_drivers"] + [driver])

    def stop_driver(self, driver: str):
        with self.lock:
            self._known(driver)
            if driver in self.running():
                self.command("stop", driver)
                self._set_running([d for d in self.running() if d != driver])
            self.state.update(indi_drivers=[d for d in self.state["indi_drivers"] if d != driver])

    def reconcile(self):
        """Start saved drivers that are not running (first boot, or server restarted)."""
        with self.lock:
            for driver in self.state["indi_drivers"]:
                if driver not in self.running():
                    try:
                        self.start_driver(driver)
                    except NetError as e:
                        log.debug("could not start %s: %s", driver, e)

    # -- INDI connection -----------------------------------------------

    def online(self) -> bool:
        return self.sock is not None

    def run(self, stop: threading.Event):
        while not stop.is_set():
            try:
                self.reconcile()
                self._session(stop)
            except (OSError, ET.ParseError) as e:
                log.debug("INDI connection: %s", e)
            except Exception:
                log.exception("INDI connection failed")
            with self.lock:
                self.sock = None
                self.devices.clear()
                self.exposures.clear()
                self.connected_at.clear()
                self.conflicts.clear()
                self.tried.clear()
            stop.wait(3)

    def _session(self, stop: threading.Event):
        with socket.create_connection(self.server, timeout=10) as sock:
            sock.settimeout(2)
            sock.sendall(b'<getProperties version="1.7"/>\n')
            parser = ET.XMLPullParser(events=("start", "end"))
            parser.feed(b"<stream>")
            self.sock = sock
            root, depth = None, 0
            while not stop.is_set():
                try:
                    data = sock.recv(65536)
                except socket.timeout:
                    self.reconcile()
                    continue
                if not data:
                    return
                parser.feed(data)
                for event, element in parser.read_events():
                    if event == "start":
                        depth += 1
                        root = element if root is None else root
                        continue
                    depth -= 1
                    if depth == 1:  # one whole message
                        self.handle(element)
                        root.clear()

    def handle(self, message):
        tag, device, name = message.tag, message.get("device"), message.get("name")
        with self.lock:
            if message.get("message"):
                self.messages = (self.messages + ["%s: %s" % (device or "INDI",
                                                             message.get("message"))])[-20:]
            kind = next((k for k in KINDS if tag in ("def%sVector" % k, "set%sVector" % k)), None)
            if tag == "delProperty" and device:
                if name:
                    self.devices.get(device, {}).pop(name, None)
                else:
                    if self.devices.pop(device, None) is not None:
                        self.notify("INDI removed %s" % device, "warn")
                    self.tried.discard(device)
                    self.connected_at.pop(device, None)
            elif kind and tag.startswith("def"):
                self.devices.setdefault(device, {})[name] = {
                    "kind": kind, "name": name, "label": message.get("label") or name,
                    "group": message.get("group") or "Other", "perm": message.get("perm", "ro"),
                    "rule": message.get("rule", ""), "state": message.get("state", "Idle"),
                    "seen": time.monotonic(), "changed": time.monotonic(),
                    "elements": {e.get("name"): {
                        "label": e.get("label") or e.get("name"), "value": (e.text or "").strip(),
                        "min": e.get("min"), "max": e.get("max"),
                        "format": e.get("format")} for e in message}}
            elif kind:
                prop = self.devices.get(device, {}).get(name)
                was = self._connected(device)
                if prop:
                    prop["state"] = message.get("state", prop["state"])
                    prop["seen"] = time.monotonic()
                    for e in message:
                        if e.get("name") in prop["elements"] and kind != "BLOB":
                            value = (e.text or "").strip()
                            if value != prop["elements"][e.get("name")]["value"]:
                                prop["elements"][e.get("name")]["value"] = value
                                prop["changed"] = prop["seen"]
            if kind == "Number" and name == "CCD_EXPOSURE" and tag.startswith("set"):
                self._track_exposure(device, message)
            if device in self.devices and name == "CONNECTION":
                if kind and tag.startswith("set") and was != self._connected(device):
                    self.notify("INDI: %s %s" % (device, "disconnected" if was else "connected"),
                                "warn" if was else "info")
                if self._connected(device):
                    self.connected_at.setdefault(device, time.monotonic())
                else:
                    self.connected_at.pop(device, None)
                self._auto_connect(device)

    def _track_exposure(self, device: str, message):
        """The driver reports Busy and counts down while exposing."""
        now = time.monotonic()
        seen = self.exposures.setdefault(device, {"busy": False, "started": now,
                                                  "duration": 0.0, "done": None,
                                                  "failed": False})
        if message.get("state") == "Busy":
            try:
                left = float(message[0].text)
            except (IndexError, TypeError, ValueError):
                return
            if not seen["busy"]:
                seen.update(busy=True, started=now, duration=left, failed=False)
            elif left > 0.5:
                # The countdown only runs down. If it jumps, another exposure was asked for
                # on top of this one: INDI lets any program do that.
                expected = seen["left"] - (now - seen["at"])
                if left > seen["left"] + 0.5 or left < expected - 3:
                    self._conflict(device, now)
                    seen.update(started=now, duration=left)
            seen.update(left=left, at=now)
        elif seen["busy"] or message.get("state") == "Alert":
            seen.update(busy=False, done=now, failed=message.get("state") == "Alert")

    def _conflict(self, device: str, now: float):
        if now - self.conflicts.get(device, float("-inf")) > 30:
            text = "%s: a second program asked for a picture during an exposure" % device
            log.warning(text)
            self.notify(text, "warn")
        self.conflicts[device] = now

    def lights(self) -> list:
        """Every piece of equipment with its state: on, off or bad."""
        with self.lock:
            return [{"name": name, "state": "bad" if props.get("CONNECTION", {}).get("state") == "Alert"
                     else "on" if self._connected(name) else "off"}
                    for name, props in sorted(self.devices.items()) if name not in SOFTWARE]

    def warnings(self) -> list:
        with self.lock:
            now = time.monotonic()
            return ["%s: two programs are asking it for pictures. Stop one of them." % name
                    for name, at in sorted(self.conflicts.items()) if now - at < 60]

    def exposure(self, device: str):
        """Ages in seconds rather than times, so the page's clock does not matter."""
        with self.lock:
            seen = self.exposures.get(device)
            if not seen:
                return None
            now = time.monotonic()
            return {"busy": seen["busy"], "duration": seen["duration"],
                    "age": now - seen["started"], "failed": seen["failed"],
                    "done_age": None if seen["done"] is None else now - seen["done"]}

    def _auto_connect(self, device: str):
        if device in self.state["indi_connect"] and device not in self.tried \
                and not self._connected(device):
            self.tried.add(device)
            self._send(device, "CONNECTION", "Switch", {"CONNECT": "On"})

    def _connected(self, device: str) -> bool:
        elements = self.devices.get(device, {}).get("CONNECTION", {}).get("elements", {})
        return elements.get("CONNECT", {}).get("value") == "On"

    def _send(self, device: str, name: str, kind: str, values: dict):
        message = ET.Element("new%sVector" % kind, device=device, name=name)
        for element, value in values.items():
            ET.SubElement(message, "one%s" % kind, name=element).text = value
        try:
            self.sock.sendall(ET.tostring(message) + b"\n")
        except (OSError, AttributeError):
            raise NetError("The INDI server is not running")

    # -- requests from the web page ------------------------------------

    def summary(self) -> dict:
        with self.lock:
            return {"online": self.online(), "running": self.running(),
                    "saved": self.state["indi_drivers"],
                    "devices": [{"name": n, "connected": self._connected(n)}
                                for n in sorted(self.devices)],
                    "messages": self.messages}

    def server_ports(self) -> set:
        """The ports the relay and Alpaca drivers say they listen on; both can be moved."""
        with self.lock:
            return {int(float(props[name]["elements"]["PORT"]["value"]))
                    for props in self.devices.values() for name in ("RELAY_PORT", "ALPACA_PORT")
                    if "PORT" in props.get(name, {}).get("elements", {})}

    def alpaca(self) -> dict:
        """What an Alpaca program asks for: the port, and each device's type and number."""
        with self.lock:
            props = self.devices.get(ALPACA, {})
            value = lambda name, element: props.get(name, {}).get("elements", {}).get(element, {}).get("value")
            port = value("ALPACA_PORT", "PORT") if value("ALPACA_ENABLE", "ENABLED") == "On" else None
        off = {"port": None, "devices": []}
        if not port:
            return off
        port = int(float(port))
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:  # the server's own list, so the numbers are the ones its clients are given
            connection.request("GET", "/management/v1/configureddevices")
            found = json.load(connection.getresponse())["Value"]
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            return off
        finally:
            connection.close()
        return {"port": port, "devices": [{"type": d["DeviceType"], "number": d["DeviceNumber"],
                                           "name": d["DeviceName"]} for d in found]}

    def properties(self, device: str) -> list:
        with self.lock:
            if device not in self.devices:
                raise NetError("No such device")
            return json.loads(json.dumps(list(self.devices[device].values())))

    def set_property(self, device: str, name: str, values: dict):
        with self.lock:
            prop = self.devices.get(device, {}).get(name)
            if not prop or prop["kind"] not in ("Text", "Number", "Switch"):
                raise NetError("That setting cannot be changed")
            if prop["perm"] == "ro":
                raise NetError("That setting is read only")
            if not values or not set(values) <= set(prop["elements"]):
                raise NetError("Unknown value name")
            clean = {}
            for element, value in values.items():
                value = str(value)
                if prop["kind"] == "Number":
                    try:
                        value = number(value)
                    except ValueError:
                        raise NetError("%s needs a number" % prop["elements"][element]["label"])
                if prop["kind"] == "Switch" and value not in ("On", "Off"):
                    raise NetError("A switch is On or Off")
                clean[element] = value
            self._send(device, name, prop["kind"], clean)

    def connect(self, device: str, connect: bool):
        self.set_property(device, "CONNECTION", {"CONNECT" if connect else "DISCONNECT": "On"})
        with self.lock:
            saved = [d for d in self.state["indi_connect"] if d != device]
            self.state.update(indi_connect=saved + [device] if connect else saved)

    def save(self, device: str):
        self.set_property(device, "CONFIG_PROCESS", {"CONFIG_SAVE": "On"})
