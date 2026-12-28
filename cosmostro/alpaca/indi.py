"""A small INDI client. Over the server's local socket, images arrive as shared memory."""

import base64
import collections
import mmap
import os
import socket
import threading
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

LOCAL = "unix:/tmp/indiserver"  # an abstract socket on Linux
KINDS = {"Number": "oneNumber", "Switch": "oneSwitch", "Text": "oneText"}


def number(text) -> float:
    """INDI numbers may be sexagesimal: "12:30:00"."""
    try:
        return float(text)
    except (TypeError, ValueError):
        parts = str(text or "0").replace(";", ":").replace(" ", ":").split(":")
        sign = -1 if parts[0].strip().startswith("-") else 1
        try:
            return sign * sum(abs(float(p or 0)) / 60 ** i for i, p in enumerate(parts))
        except ValueError:
            return 0.0


def convert(kind, text):
    if kind == "Number":
        return number(text)
    if kind == "Switch":
        return text == "On"
    return text


class Property:
    def __init__(self, kind, element):
        self.kind = kind
        self.state = element.get("state", "Idle")
        self.perm = element.get("perm", "rw")
        self.values, self.labels, self.ranges = {}, {}, {}
        for child in element:
            name = child.get("name")
            self.values[name] = convert(kind, (child.text or "").strip())
            self.labels[name] = child.get("label", name)
            if kind == "Number":
                self.ranges[name] = [number(child.get(k)) for k in ("min", "max", "step")]


class Indi:
    def __init__(self, address=LOCAL):
        self.address = address
        self.props = {}  # (device, name) -> Property
        self.changed = threading.Condition()
        self.listeners = []  # fn(device, name) after each change
        self.blob_listeners = []  # fn(device, name, data, format, size)
        self.blob_devices = set()
        self.connected = False
        self.sock = None
        self._send = threading.Lock()
        self._stop = False

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="indi").start()

    def stop(self):
        self._stop = True
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # ---- connection

    def _open(self):
        if self.address.startswith("unix:"):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            path = self.address[5:]
            sock.connect("\0" + path if os.uname().sysname == "Linux" else path)
        else:
            host, _, port = self.address.rpartition(":")
            sock = socket.create_connection((host.strip("[]"), int(port)), 10)
            sock.settimeout(None)
        return sock

    def _run(self):
        while not self._stop:
            try:
                self.sock = self._open()
            except OSError:
                time.sleep(1)
                continue
            try:
                self._session()
            except (OSError, ET.ParseError) as e:
                print("INDI connection lost:", e, flush=True)
            finally:
                self.connected = False
                self.sock.close()
                with self.changed:
                    self.props.clear()
                    self.changed.notify_all()
            time.sleep(1)

    def _session(self):
        fds = collections.deque()
        parser = ET.XMLPullParser(("start", "end"))
        parser.feed("<stream>")  # INDI sends one element after another, with no root
        root, depth = None, 0
        self.connected = True
        self.send('<getProperties version="1.7"/>')
        for device in list(self.blob_devices):
            self._enable(device)
        local = self.sock.family == getattr(socket, "AF_UNIX", None)  # absent on Windows
        try:
            while not self._stop:
                if local:
                    data, got, _, _ = socket.recv_fds(self.sock, 1 << 18, 16)
                    fds.extend(got)
                else:
                    data = self.sock.recv(1 << 18)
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
                            self._handle(element, fds)
                            root.clear()
        finally:
            for fd in fds:
                os.close(fd)

    def _handle(self, element, fds):
        tag, device, name = element.tag, element.get("device"), element.get("name")
        if tag == "setBLOBVector":
            return self._blob(element, fds)
        with self.changed:
            if tag.startswith("def"):
                kind = tag[3:-6]
                if kind in KINDS or kind == "Light":
                    self.props[(device, name)] = Property(kind, element)
            elif tag.startswith("set"):
                prop = self.props.get((device, name))
                if not prop:
                    return
                prop.state = element.get("state", prop.state)
                for child in element:
                    key = child.get("name")
                    prop.values[key] = convert(prop.kind, (child.text or "").strip())
                    if prop.kind == "Number" and key in prop.ranges:
                        for i, attribute in enumerate(("min", "max", "step")):
                            if child.get(attribute) is not None:
                                prop.ranges[key][i] = number(child.get(attribute))
            elif tag == "delProperty":
                for key in [k for k in self.props if k[0] == device and name in (None, k[1])]:
                    del self.props[key]
            else:
                return
            self.changed.notify_all()
        for listener in self.listeners:
            listener(device, name)

    def _blob(self, element, fds):
        device, name = element.get("device"), element.get("name")
        for child in element:
            size, form = int(child.get("size", 0)), child.get("format", "")
            if child.get("attached") == "true":
                if not fds:
                    raise OSError("an image was announced but not delivered")
                fd = fds.popleft()
                try:
                    with mmap.mmap(fd, os.fstat(fd).st_size, flags=mmap.MAP_PRIVATE,
                                   prot=mmap.PROT_READ | mmap.PROT_WRITE) as data:
                        self._deliver(device, name, data, form, size)
                finally:
                    os.close(fd)
            elif size:
                self._deliver(device, name, base64.b64decode(child.text or ""), form, size)

    def _deliver(self, device, name, data, form, size):
        for listener in self.blob_listeners:
            try:
                listener(device, name, data, form, size)
            except Exception as e:  # one bad image must not drop the connection
                print(f"image from {device}: {e!r}", flush=True)

    # ---- sending

    def send(self, text: str):
        with self._send:
            if self.sock and self.connected:
                self.sock.sendall(text.encode())

    def want_blobs(self, device):
        if device not in self.blob_devices:
            self.blob_devices.add(device)
            self._enable(device)

    def _enable(self, device):
        self.send(f"<enableBLOB device={quoteattr(device)}>Also</enableBLOB>")

    def set(self, device, name, values: dict) -> bool:
        """Change some elements of a property. False if the device has no such property."""
        with self.changed:
            prop = self.props.get((device, name))
            if not prop or prop.kind not in KINDS:
                return False
            if prop.kind == "Switch":
                send = {k: v for k, v in values.items() if k in prop.values}
            else:  # drivers expect the whole vector
                send = {**prop.values, **{k: v for k, v in values.items() if k in prop.values}}
            if not set(values) & set(prop.values):
                return False
            prop.state = "Busy"  # until the driver answers
            kind = prop.kind
        one = KINDS[kind]
        body = "".join(
            f"<{one} name={quoteattr(k)}>{('On' if v else 'Off') if kind == 'Switch' else escape(str(v))}</{one}>"
            for k, v in send.items())
        self.send(f"<new{kind}Vector device={quoteattr(device)} name={quoteattr(name)}>{body}</new{kind}Vector>")
        return True

    # ---- reading

    def prop(self, device, name):
        return self.props.get((device, name))

    def value(self, device, name, element, default=None):
        prop = self.props.get((device, name))
        return default if prop is None else prop.values.get(element, default)

    def on(self, device, name):
        """The first switch of a property that is on."""
        prop = self.props.get((device, name))
        return next((k for k, v in prop.values.items() if v), None) if prop else None

    def busy(self, device, name) -> bool:
        prop = self.props.get((device, name))
        return bool(prop) and prop.state == "Busy"

    def alert(self, device, name) -> bool:
        prop = self.props.get((device, name))
        return bool(prop) and prop.state == "Alert"

    def devices(self) -> list:
        with self.changed:
            return sorted({d for d, _ in self.props})

    def wait(self, ready, timeout: float) -> bool:
        with self.changed:
            return self.changed.wait_for(ready, timeout)
