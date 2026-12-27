"""The HTTP side: the management API, the device API, and the list of devices."""

import html
import itertools
import json
import os
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from ..indiproxy import client_allowed, interface_networks
from ..netbase import our_name
from . import MAKER, NAME, VERSION, base, images
from .base import AlpacaError, BadRequest, DRIVER_ERROR, NOT_CONNECTED, NOT_IMPLEMENTED
from .camera import Camera
from .others import FilterWheel, Focuser, Rotator
from .telescope import Telescope

# Bits of DRIVER_INFO.DRIVER_INTERFACE
CLASSES = ((1, Telescope), (2, Camera), (8, Focuser), (16, FilterWheel), (4096, Rotator))
TYPES = {cls.type: cls for _, cls in CLASSES}
COMPRESS_ABOVE = 64 * 1024


class Registry:
    """The INDI devices as Alpaca devices. Numbers and unique ids are kept, so clients find them again."""

    def __init__(self, indi, path=None, taken=lambda name: False):
        self.indi, self.path = indi, path
        self.taken = taken  # is this camera in use by the guider?
        self.devices = {}  # (type, INDI name) -> Device
        self.known = {}  # "type/name" -> {"number": n, "id": uuid}
        self.lock = threading.RLock()
        if path:
            try:
                with open(path) as f:
                    self.known = json.load(f)
            except (OSError, ValueError):
                pass
        indi.listeners.append(self._changed)
        indi.blob_listeners.append(self._blob)

    def _entry(self, kind, name):
        key = f"{kind}/{name}"
        if key not in self.known:
            taken = {v["number"] for k, v in self.known.items() if k.startswith(kind + "/")}
            number = next(n for n in itertools.count() if n not in taken)
            self.known[key] = {"number": number, "id": str(uuid.uuid4())}
            self._save()
        return self.known[key]

    def _save(self):
        if not self.path:
            return
        try:
            with open(self.path + ".new", "w") as f:
                json.dump(self.known, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(self.path + ".new", self.path)
        except OSError as e:
            print("cannot keep the device list:", e, flush=True)

    def refresh(self):
        with self.lock:
            present = set()
            for name in self.indi.devices():
                bits = int(base.parse(self.indi.value(name, "DRIVER_INFO", "DRIVER_INTERFACE", "0") or "0", int))
                driver = self.indi.value(name, "DRIVER_INFO", "DRIVER_EXEC", "")
                for bit, cls in CLASSES:
                    if bits & bit:
                        present.add((cls.type, name))
                        if (cls.type, name) not in self.devices:
                            device = cls(self.indi, name, driver)
                            if cls is Camera:
                                device.taken = self.taken
                            self.devices[(cls.type, name)] = device
                            self._entry(cls.type, name)
            for key in list(self.devices):
                if key not in present:
                    del self.devices[key]

    def listed(self):
        self.refresh()
        with self.lock:
            return sorted(((self._entry(k, n)["number"], k, n, self._entry(k, n)["id"]) for k, n in self.devices),
                          key=lambda d: (d[1], d[0]))

    def find(self, kind, number):
        for wanted, found, name, _ in self.listed():
            if found == kind and wanted == number:
                return self.devices[(kind, name)]
        return None

    def _changed(self, name, prop):
        device = self.devices.get(("camera", name))
        if device:
            device.changed(prop)

    def _blob(self, name, prop, data, form, size):
        device = self.devices.get(("camera", name))
        if device and prop == "CCD1":
            device.blob(prop, data, form, size)


class Server(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, registry, port, web_port=80):
        self.registry, self.web_port = registry, web_port
        self.transactions = itertools.count(1)
        super().__init__(("::", port), Handler)

    def verify_request(self, request, client_address) -> bool:
        """Alpaca has no login, so as with the web page only local peers are let in."""
        now = time.monotonic()
        if now - self._looked > 10:
            self._looked, self._networks = now, interface_networks()
        return client_allowed(client_address[0], self._networks)

    _looked, _networks = float("-inf"), []

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)  # IPv4 too
        super().server_bind()

    def handle_error(self, request, client_address):
        pass  # a client that hangs up is not worth a traceback


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "cosmostro-alpaca/" + VERSION
    disable_nagle_algorithm = True
    timeout = 120

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.serve("GET")

    def do_PUT(self):
        self.serve("PUT")

    def send(self, code, data, content_type="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve(self, verb):
        if not our_name(self.headers.get("Host", ""), socket.gethostname()):
            self.close_connection = True  # DNS rebinding: a web page elsewhere must not move a mount
            return self.send(403, b"use this appliance's own name or address", "text/plain")
        url = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        if length > 65536:
            self.close_connection = True
            return self.send(400, b"request too large", "text/plain")
        body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        given = parse_qsl(body if verb == "PUT" else url.query, keep_blank_values=True)
        # Query names are read whatever their case; names in a PUT body must be exact.
        exact = dict(given)
        loose = {k.lower(): v for k, v in given}
        ids = exact if verb == "PUT" else loose
        self.client_id = unsigned(ids.get("ClientID" if verb == "PUT" else "clientid"))
        self.reply_to = {"ClientTransactionID": unsigned(ids.get("ClientTransactionID" if verb == "PUT"
                                                                 else "clienttransactionid")),
                         "ServerTransactionID": next(self.server.transactions) & 0xFFFFFFFF}
        parts = [p for p in url.path.split("/") if p]
        try:
            if parts[:1] == ["api"]:
                self.device(verb, parts[1:], exact, loose)
            elif parts[:1] == ["management"] and verb == "GET":
                self.management(parts[1:])
            elif not parts or parts[0] == "setup":
                self.setup_page()
            else:
                self.send(404, b"not found", "text/plain")
        except BadRequest as e:
            self.send(400, str(e).encode(), "text/plain; charset=utf-8")
        except AlpacaError as e:
            self.value(None, e.number, str(e))
        except (BrokenPipeError, ConnectionError, socket.timeout):
            self.close_connection = True
        except Exception as e:  # a fault here must reach the client as an error, not a dead socket
            print(f"{verb} {url.path}: {e!r}", flush=True)
            self.value(None, DRIVER_ERROR, f"Internal error: {e}")

    def value(self, value, number=0, message=""):
        reply = {**self.reply_to, "ErrorNumber": number, "ErrorMessage": message}
        if value is not None:
            reply["Value"] = value
        self.send(200, json.dumps(reply).encode())

    def management(self, parts):
        if parts == ["apiversions"]:
            return self.value([1])
        if parts == ["v1", "description"]:
            return self.value({"ServerName": NAME, "Manufacturer": MAKER, "ManufacturerVersion": VERSION,
                               "Location": socket.gethostname()})
        if parts == ["v1", "configureddevices"]:
            return self.value([{"DeviceName": name, "DeviceType": TYPES[kind].__name__,
                                "DeviceNumber": number, "UniqueID": unique}
                               for number, kind, name, unique in self.server.registry.listed()])
        raise BadRequest("no such management call")

    def setup_page(self):
        host = self.headers.get("Host", "").rsplit(":", 1)[0] or socket.gethostname()
        link = f"http://{host}/" if self.server.web_port == 80 else f"http://{host}:{self.server.web_port}/"
        rows = "".join(f"<li>{html.escape(kind)} {number}: {html.escape(name)}</li>"
                       for number, kind, name, _ in self.server.registry.listed())
        page = (f"<!doctype html><meta charset=utf-8><title>{NAME}</title><h1>{NAME}</h1><ul>{rows}</ul>"
                f"<p>Devices are set up in <a href=\"{html.escape(link)}\">cosmostro</a>.</p>")
        self.send(200, page.encode(), "text/html; charset=utf-8")

    def device(self, verb, parts, exact, loose):
        if len(parts) != 4 or parts[0] != "v1" or parts[1] not in TYPES or not parts[2].isdigit():
            raise BadRequest("not a device call")
        kind, member = parts[1], parts[3]
        device = self.server.registry.find(kind, int(parts[2]))
        if device is None:
            raise BadRequest(f"there is no {kind} number {parts[2]}")
        if member != member.lower():
            raise BadRequest("method names are lower case")

        if member == "connected":
            if verb == "PUT":
                device.set_connected(self.client_id, argument(exact, "Connected", bool))
                return self.value(None)
            return self.value(device.connected(self.client_id))
        if member in ("connect", "disconnect") and verb == "PUT":
            device.connect_later(self.client_id, member == "connect")
            return self.value(None)
        if member == "connecting" and verb == "GET":
            return self.value(device.connecting)

        if kind == "camera" and verb == "PUT":
            device.allow(member, self.client_id)
        image = kind == "camera" and member in ("imagearray", "imagearrayvariant") and verb == "GET"
        function = device.current_image if image else getattr(device, f"{verb.lower()}_{member}", None)
        if function is None:
            if any(hasattr(cls, f"{v}_{member}") for cls in TYPES.values() for v in ("get", "put")):
                raise BadRequest(f"{verb} {member} is not part of {kind}")
            raise BadRequest(f"no such method: {member}")
        values = {}
        for name, wanted in getattr(function, "params", {}).items():
            values[name] = argument(exact if verb == "PUT" else loose,
                                    name if verb == "PUT" else name.lower(), wanted)
        if not getattr(function, "anytime", False) and not device.connected(self.client_id):
            raise AlpacaError(NOT_CONNECTED, f"{device.name} is not connected")
        if image:
            return self.image(function())
        result = function(**values)
        self.value(result)

    # ---- images

    def image(self, image):
        accept = self.headers.get("Accept", "").lower()
        binary = "application/imagebytes" in accept
        if binary:
            parts = [image.header(self.reply_to["ClientTransactionID"], self.reply_to["ServerTransactionID"]),
                     image.pixels]
        else:
            parts = [json.dumps({**self.reply_to, "ErrorNumber": 0, "ErrorMessage": "", "Type": 2,
                                 "Rank": 3 if image.planes > 1 else 2, "Value": image.as_lists()}).encode()]
        size = sum(len(p) for p in parts)
        # Compression only for clients that ask, and not for ones on the Pi itself.
        zipped = ("gzip" in self.headers.get("Accept-Encoding", "").lower() and size > COMPRESS_ABOVE
                  and self.client_address[0] not in ("::1", "::ffff:127.0.0.1"))
        self.send_response(200)
        self.send_header("Content-Type", "application/imagebytes" if binary else "application/json")
        if zipped:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.send_header("Content-Length", str(size))
        self.end_headers()
        if not zipped:
            for part in parts:
                self.wfile.write(part)
            return
        for chunk in images.gzip_stream(parts):
            if chunk:
                self.wfile.write(b"%x\r\n" % len(chunk))
                self.wfile.write(chunk)
                self.wfile.write(b"\r\n")
        self.wfile.write(b"0\r\n\r\n")


def unsigned(text) -> int:
    try:
        return max(0, int(text)) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return 0


def argument(given, name, kind):
    if name not in given:
        raise BadRequest(f"missing parameter {name}")
    try:
        return base.parse(given[name].strip(), kind)
    except ValueError:
        raise BadRequest(f"parameter {name} is not a valid {kind.__name__}") from None


NOT_IMPLEMENTED  # reported by the devices themselves
