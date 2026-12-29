"""Config page and JSON API, served on port 80 over IPv6 and IPv4."""

import base64
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import socket
import ssl
import subprocess
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import access, backup, diagnostics
from .devices import GUIDING_HOLDS
from .health import Health, reset_usb
from .indiproxy import client_allowed
from .netbase import NetError, SECURITY, our_name
from .skysite import parse_coordinates
from .state import (DEFAULT_ADMIN_PASSWORD, DEFAULT_HOTSPOT_PASSWORD, check_password,
                    hash_password)

log = logging.getLogger("cosmostro")

STATIC = os.path.join(os.path.dirname(__file__), "static")
FILES = {"/": ("index.html", "text/html; charset=utf-8"),
         "/app.js": ("app.js", "text/javascript; charset=utf-8"),
         "/devices.js": ("devices.js", "text/javascript; charset=utf-8"),
         "/focus.js": ("focus.js", "text/javascript; charset=utf-8"),
         "/site.js": ("site.js", "text/javascript; charset=utf-8"),
         "/mount.js": ("mount.js", "text/javascript; charset=utf-8"),
         "/solve.js": ("solve.js", "text/javascript; charset=utf-8"),
         "/guide.js": ("guide.js", "text/javascript; charset=utf-8"),
         "/style.css": ("style.css", "text/css; charset=utf-8"),
         "/logo.jpg": ("logo.jpg", "image/jpeg"),
         "/favicon.png": ("favicon.png", "image/png"),
         "/favicon.ico": ("favicon.png", "image/png"),
         "/icon-192.png": ("icon-192.png", "image/png"),
         "/welcome": ("welcome.html", "text/html; charset=utf-8"),
         "/welcome.js": ("welcome.js", "text/javascript; charset=utf-8")}
SESSION_SECONDS = 12 * 3600
MAX_BODY = 16 * 1024
MAX_FRAME = 48 * 1024 * 1024  # one uploaded dark frame, base64
# Allowed before the default passwords have been replaced.
# Restoring a backup brings its passwords, so it is allowed too.
ALWAYS = {"/api/status", "/api/passwords", "/api/logout", "/api/backup/restore"}


class BadRequest(Exception):
    pass


def text(body: dict, key: str, minimum: int = 0, maximum: int = 255) -> str:
    value = body.get(key, "")
    if not isinstance(value, str) or not minimum <= len(value) <= maximum \
            or any(ord(c) < 32 for c in value):
        raise BadRequest("%s must be %d to %d characters" % (key, minimum, maximum))
    return value


def wifi_password(value: str) -> str:
    if not 8 <= len(value) <= 63 or not all(32 <= ord(c) < 127 for c in value):
        raise BadRequest("A Wi-Fi password needs 8 to 63 plain characters")
    return value


def number(body: dict, key: str, low: float, high: float) -> float:
    value = body.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or not low <= value <= high:
        raise BadRequest("%s must be %s to %s" % (key, low, high))
    return value


# What each system expects to hear when a network needs no sign-in.
SUCCESS = b"<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>"
# The phone's sign-in window cannot accept our own certificate, so its page stays on plain http.
# The sign-in form there sends the password over plain http, inside the Wi-Fi's own encryption.
PORTAL_POSTS = {"/api/portal/login", "/api/portal/done"}
PORTAL_FILES = {"/welcome", "/welcome.js", "/style.css", "/logo.jpg", "/favicon.png", "/icon-192.png"}
PROBES = {
    "/hotspot-detect.html": (200, SUCCESS, "text/html"),
    "/library/test/success.html": (200, SUCCESS, "text/html"),
    "/generate_204": (204, b"", "text/plain"),
    "/gen_204": (204, b"", "text/plain"),
    "/connecttest.txt": (200, b"Microsoft Connect Test", "text/plain"),
    "/ncsi.txt": (200, b"Microsoft NCSI", "text/plain"),
    "/success.txt": (200, b"success\n", "text/plain"),
}
SEEN_SECONDS = 3600  # a device that stays away this long is shown the page again


class App:
    def __init__(self, controller, backend, state):
        self.controller, self.backend, self.state = controller, backend, state
        self.sessions = {}
        self.guider = None
        self.https_port = None  # set once https is up: plain http then only leads there
        self.devices = None
        self.remote = None  # Tailscale
        self.vendors = None  # camera makers' software
        self.site = None
        self.focus = None
        self.mount = None
        self.solver = None
        self.health = Health()
        self.reset_usb = reset_usb
        self.failures = []  # (when, from where, was it local)
        self.seen = {}  # devices that have had the page: hardware address -> when last heard

    def has_seen_page(self, address: str, now_seeing: bool = False) -> bool:
        key = self.backend.client_key(address)
        now = time.monotonic()
        known = now - self.seen.get(key, -SEEN_SECONDS) < SEEN_SECONDS
        if known or now_seeing:
            self.seen[key] = now
        return known

    def hardware(self, address: str) -> str:
        """The hardware address of a device on one of our networks, or "" if it cannot be told."""
        key = self.backend.client_key(address.removeprefix("::ffff:"))
        return key if re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", key) else ""

    def let_online(self, address: str):
        """Signing in is what gets a device routed to the internet. Not with the default password."""
        if not self.state.must_change_passwords and self.hardware(address):
            try:
                self.backend.grant_internet(self.hardware(address))
            except NetError as e:
                log.warning("could not open internet access: %s", e)

    def login(self, body: dict, address: str = "") -> str:
        now = time.monotonic()
        local = not address or client_allowed(address, self.backend.local_networks(), listed=False)
        self.failures = [f for f in self.failures if now - f[0] < 60]
        # Per address, so a stranger cannot lock the owner out; and a ceiling on strangers
        # together, who may have many addresses.
        if sum(f[1] == address for f in self.failures) >= 5 \
                or not local and sum(not f[2] for f in self.failures) >= 20:
            raise BadRequest("Too many attempts. Wait a minute.")
        if body.get("username") != "admin" or \
                not check_password(str(body.get("password", "")), self.state["admin_hash"]):
            self.failures.append((now, address, local))
            raise BadRequest("Wrong user name or password")
        token = secrets.token_urlsafe(32)
        self.sessions = {t: e for t, e in self.sessions.items() if e > now}
        self.sessions[token] = now + SESSION_SECONDS
        return token

    def logged_in(self, token: str) -> bool:
        return self.sessions.get(token, 0) > time.monotonic()

    # -- the top of the page -------------------------------------------

    def unit_name(self) -> str:
        return self.state["unit_name"] or self.backend.hostname()

    def overview(self, stranger: bool = False) -> dict:
        """Shown before signing in: a name, lamps and warnings. No settings, nothing to change."""
        if stranger:  # from the internet and not signed in: only the name
            return {"name": self.unit_name(), "health": [], "usb": [], "usb_budget": None,
                    "devices": [], "warnings": [], "mount": None}
        health = [dict(item) for item in self.health.report()]
        for item in health:  # what the radio is doing, without saying which network
            if item["id"] == "wlan0" and item["level"] == "ok":
                item["text"] = {"hotspot": "Hotspot", "client": "Wi-Fi"}.get(self.controller.mode, item["text"])
        sockets, budget, warnings = self.usb_budget()
        if budget and budget.get("limit_ma"):  # the lamp beside power and temperature
            used, limit = budget["used_ma"], budget["limit_ma"]
            health.append({"id": "usb", "level": "bad" if used > limit else "wait" if used > 0.8 * limit else "ok",
                           "text": "USB %d/%d mA" % (used, limit)})
        unavailable = []  # shown greyed out, so people see what another computer offers
        if not any(item["id"] == "power" for item in health):
            health.insert(0, {"id": "power", "level": "unavailable", "text": "Power"})
        if budget and not budget.get("limit_ma"):
            unavailable.append("usb_limit")
            health.append({"id": "usb", "level": "unavailable", "text": "USB budget"})
        if budget and budget.get("volts") is None:
            unavailable.append("usb_volts")
        if self.controller.mode == "wired":
            unavailable.append("wifi")
        found = {"name": self.unit_name(), "health": health, "usb": sockets, "usb_budget": budget,
                 "unavailable": unavailable,
                 "devices": [], "warnings": warnings}
        if self.devices:
            found["devices"] = self.devices.lights()
            found["warnings"] = warnings + self.devices.warnings()
            holder = self.guiding_camera()
            for device in found["devices"]:
                if device["name"] == holder:
                    device["use"] = "PHD2"
        found["mount"] = self.site.mount_reading() if self.site else None
        if self.mount:
            found["warnings"] = found["warnings"] + self.mount.warnings()
        return found

    def usb_budget(self) -> tuple:
        """The sockets, the total they could draw against what the Pi gives, and warnings."""
        measured, sockets, tripped = self.state["usb_ma"], [], []
        for socket_ in self.health.usb():
            power = [{**d, "measured": d["id"] in measured, "ma": measured.get(d["id"], d["ma"])}
                     for d in socket_.get("power", [])]
            sockets.append({**{k: socket_[k] for k in ("kind", "port", "devices")}, "power": power})
            if socket_.get("overcurrent"):
                tripped.append(socket_["port"])
        budget = {**self.health.supply(), "used_ma": sum(d["ma"] for s in sockets for d in s["power"])}
        warnings = []
        if budget.get("limit_ma") and budget["used_ma"] > budget["limit_ma"]:
            over = budget["used_ma"] - budget["limit_ma"]
            draws = sorted((d for s in sockets for d in s["power"] if d["ma"]), key=lambda d: -d["ma"])
            enough = [d for d in draws if d["ma"] >= over]
            warnings.append("USB power is over budget by %d mA (%d of %d). Biggest draws: %s. %s" % (
                over, budget["used_ma"], budget["limit_ma"],
                ", ".join("%s %d mA" % (d["name"], d["ma"]) for d in draws[:3]),
                "Moving %s to a powered hub would fix it." % enough[-1]["name"] if enough
                else "Move more than one device to a powered hub."))
        if tripped:
            warnings.append("USB power was cut for drawing too much since start: " + ", ".join(tripped))
        return sockets, budget, warnings

    def reset_socket(self, port: str):
        socket_ = next((s for s in self.health.usb() if s["port"] == port), None)
        if not socket_ or not socket_["ids"]:
            raise BadRequest("Nothing is plugged into that port")
        if socket_["drive"]:
            raise BadRequest("That port holds a drive, which must not be pulled from under the system")
        if self.guiding_camera():  # a camera or the mount's cable: either would end it
            raise BadRequest("PHD2 is working. Press Stop on the Guide page first.")
        try:
            self.reset_usb(socket_["ids"])
        except OSError as e:
            log.warning("could not reset %s: %s", port, e)
            raise BadRequest("That port could not be reset")
        log.info("reset %s: %s", port, ", ".join(socket_["devices"]))

    def guiding_camera(self) -> str:
        """The camera PHD2 is taking pictures with now, or ""."""
        if not self.guider:
            return ""
        seen = self.guider.activity()
        return seen["camera"] if seen["online"] and seen["state"] not in ("Stopped", "Paused") else ""

    # -- API -----------------------------------------------------------

    def status(self) -> dict:
        c = self.controller
        return {"mode": c.mode, "ssid": c.ssid, "error": c.error,
                "unit_name": self.unit_name(),
                "addresses": self.backend.addresses(),
                "hostname": self.backend.hostname(),
                "hotspot_ssid": self.state["hotspot_ssid"],
                "last_switch": self.state["last_switch"],
                "lost_timeout": self.state["lost_timeout"],
                "link": c.link if c.mode == "client" else None,
                "must_change_passwords": self.state.must_change_passwords}

    def endpoints(self, stranger: bool = False) -> dict:
        """What to give a client program to reach Alpaca and INDI. Addresses only: ASCOM on
        Windows does not take a Tailscale name."""
        if stranger:  # from the internet and not signed in: as for the overview
            return {"alpaca": None, "indi": None, "addresses": []}
        entries = self.state["allow"]
        allowed = [ipaddress.ip_network(n) for n in (access.DEFAULT if entries is None else entries)]
        found = [("Local", a.split("/")[0]) for name, group in self.backend.addresses().items()
                 if not name.startswith("tailscale") for a in group]
        tailscale = self.remote.status() if self.remote else {}
        if tailscale.get("state") == "Running":
            found += [("Tailscale", a) for a in tailscale.get("addresses", [])]
        found.sort(key=lambda f: (f[0] != "Local", ":" in f[1]))  # IPv4 first in each
        return {"alpaca": self.devices.alpaca()["port"] if self.devices else None,
                "indi": self.devices.server[1] if self.devices else 7624,
                "addresses": [{"network": network, "address": address,
                               "allowed": any(ipaddress.ip_address(address) in n for n in allowed)}
                              for network, address in found]}

    # -- files to take away, and bring back ----------------------------

    def guide_logs(self) -> tuple:
        home = os.path.dirname(self.guider.config_path) or "."
        return backup.guide_logs(home, self.site.offset_seconds())

    def make_backup(self, current: str) -> bytes:
        if not check_password(current, self.state["admin_hash"]):
            raise BadRequest("The current password is wrong")
        with self.state._lock:
            state = dict(self.state.data)
        return backup.make(state, self.backend.export_system(), self.guider.config_path)

    def restore_backup(self, body: dict):
        if not check_password(text(body, "current", 1, 128), self.state["admin_hash"]):
            raise BadRequest("The current password is wrong")
        try:
            data = base64.b64decode(body["data"], validate=True)
        except (KeyError, TypeError, ValueError):
            raise BadRequest("That file could not be read")
        state, system, files = backup.read(data, self.state.defaults)
        # First the one thing that can fail and leave nothing changed.
        if system.get("hotspot_password"):
            self.backend.set_hotspot_password(system["hotspot_password"])
        self.sessions.clear()
        self.controller.post(lambda: self.finish_backup_restore(state, system, files))

    def finish_backup_restore(self, state: dict, system: dict, files: dict):
        """Each step on its own, then a restart, which makes everything read its settings again."""
        def settings():
            self.state.reset()
            self.state.update(**state)

        def networks():
            self.backend.import_system(system)

        def programs():
            self.guider.restart("stop")  # it writes its settings back as it exits
            backup.write_files(files, self.guider.config_path)

        for step in (programs, networks, settings, self.backend.reboot):
            try:
                step()
            except Exception:
                log.exception("part of restoring a backup failed")

    def get(self, path: str) -> dict:
        if path == "/api/solve":
            return self.solver.status()
        if path == "/api/mount":
            return self.mount.status()
        if path == "/api/guidelogs":
            night, paths = self.guide_logs()
            return {"night": night, "files": [os.path.basename(p) for p in paths]}
        if path == "/api/ssh":
            return {"enabled": self.backend.ssh_enabled()}
        if path == "/api/focus":
            return self.focus.status()
        if path == "/api/focus/frame":
            return {"image": self.focus.preview}
        if path == "/api/access":
            entries = self.state["allow"]
            return {"entries": access.DEFAULT if entries is None else entries, "default": entries is None}
        if path == "/api/connections":
            return {"connections": self.backend.connections()}
        if path == "/api/usb/boost":
            return {"enabled": self.backend.usb_boost(), "restart_needed": self.backend.usb_boost_pending()}
        if path == "/api/remote":
            return self.remote.status()
        if path == "/api/vendor":
            return self.vendors.status()
        if path == "/api/status":
            return self.status()
        if path == "/api/site":
            found = self.site.summary()
            if self.solver:  # for the mount's tick at the top
                found["alignment"] = self.solver.alignment()
            return found
        if path == "/api/networks":
            return {"saved": self.backend.saved_networks(), "nearby": self.controller.scan_cache}
        if path == "/api/settings":
            return self.backend.settings()
        if path == "/api/hotspot":
            return {"radios": self.backend.radio_options(),
                    "security_options": list(SECURITY.items()),
                    "radio": self.state["hotspot_radio"],
                    "security": self.state["hotspot_security"]}
        if path == "/api/guide/activity":
            found = self.guider.activity()
            found["exposure"] = self.devices.exposure(found["camera"])
            return found
        if path == "/api/guide/profiles":
            return self.guider.profiles()
        if path == "/api/guide":
            return self.guider.summary()
        if path.startswith("/api/guide/since/"):
            since = path[len("/api/guide/since/"):]
            return self.guider.summary(int(since) if since.isdigit() else 0)
        if path == "/api/indi":
            return self.devices.summary()
        if path == "/api/alpaca":
            return self.devices.alpaca()
        if path == "/api/indi/catalog":
            return {"drivers": self.devices.catalog}
        raise KeyError(path)

    def solve_post(self, path: str, body: dict):
        what = path[len("/api/solve/"):]
        if what == "stop":
            self.solver.stop()
        elif what == "accept":
            self.solver.accept(text(body, "camera", 1, 100))
        elif what == "forget":
            self.solver.forget()
        elif what == "optics":
            self.solver.set_optics(number(body, "focal", 30, 20000), number(body, "factor", 0.1, 10))
        elif what == "install":
            self.solver.install(text(body, "database", 1, 10))
        elif what in ("centre", "sync", "check", "return"):
            camera, seconds = text(body, "camera", 1, 100), number(body, "seconds", 0.01, 60)
            if what == "centre":
                self.solver.centre(camera, seconds, text(body, "star", 1, 40))
            elif what == "return":
                self.solver.go_back(camera, seconds, number(body, "point", 0, 1e11))
            else:
                method = self.solver.sync_here if what == "sync" else self.solver.check
                method(camera, seconds, text(body, "star", 0, 40))
        else:
            raise KeyError(path)

    def post(self, path: str, body: dict, token: str = "") -> dict:
        c, b = self.controller, self.backend
        if path == "/api/backup/restore":
            self.restore_backup(body)
            return {"ok": True}
        if path.startswith("/api/mount/"):
            what = path[len("/api/mount/"):]
            if what == "guard":
                self.mount.set_guard(body)
            elif what == "stop":
                self.mount.stop()
            elif what in ("park", "unpark", "flip"):
                getattr(self.mount, what)(text(body, "mount", 0, 100))
            else:
                raise KeyError(path)
            return {"ok": True}
        if path.startswith("/api/solve/"):
            self.solve_post(path, body)
            return {"ok": True}
        if path.startswith("/api/focus/"):
            what = path[len("/api/focus/"):]
            if what == "stop":
                self.focus.stop()
            elif what == "move":
                self.focus.move_to(text(body, "focuser", 1, 100), int(number(body, "position", 0, 10 ** 7)))
            elif what in ("frame", "auto"):
                camera, seconds = text(body, "camera", 1, 100), number(body, "seconds", 0.01, 60)
                if what == "frame":
                    self.focus.take_frame(camera, seconds)
                else:
                    self.focus.auto(camera, text(body, "focuser", 1, 100), seconds)
            else:
                raise KeyError(path)
            return {"ok": True}
        if path == "/api/usb/reset":
            self.reset_socket(text(body, "port", 1, 20))
            return {"ok": True}
        if path == "/api/access":  # no "entries": back to the default
            entries = body.get("entries")
            if entries is not None:
                try:
                    entries = access.normalize(entries)
                except ValueError as e:
                    raise BadRequest(str(e))
            b.set_access(access.DEFAULT if entries is None else entries)
            self.state.update(allow=entries)
            return {"ok": True}
        if path == "/api/usb/boost":
            if b.usb_boost() is None:
                raise BadRequest("This board has no such setting")
            b.set_usb_boost(body.get("enabled") is True)
            return {"ok": True}
        if path == "/api/usb/measured":  # no "ma": back to what the device declares
            ident = text(body, "id", 9, 9)
            if not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", ident):
                raise BadRequest("Unknown device")
            measured = {k: v for k, v in self.state["usb_ma"].items() if k != ident}
            if body.get("ma") is not None:
                measured[ident] = int(number(body, "ma", 0, 5000))
            self.state.update(usb_ma=measured)
            return {"ok": True}
        if path == "/api/remote":
            actions = {"connect": self.remote.connect, "disconnect": self.remote.disconnect,
                       "sign_out": self.remote.sign_out}
            action = text(body, "action", 1, 20)
            if action not in actions:
                raise BadRequest("Unknown action")
            actions[action]()
            return {"ok": True}
        if path == "/api/vendor":
            self.vendors.load(text(body, "vendor", 1, 10))
            return {"ok": True}
        if path == "/api/ssh":
            enabled = body.get("enabled") is True
            password = ""
            if enabled:
                password = text(body, "current", 1, 128)
                if not check_password(password, self.state["admin_hash"]):
                    raise BadRequest("The current password is wrong")
            b.set_ssh(enabled, password)
            return {"ok": True}
        if path == "/api/passwords":
            admin = text(body, "admin_password", 8, 128)
            hotspot = wifi_password(text(body, "hotspot_password", 1, 63))
            if admin == DEFAULT_ADMIN_PASSWORD or hotspot == DEFAULT_HOTSPOT_PASSWORD:
                raise BadRequest("Choose passwords that differ from the defaults")
            b.set_hotspot_password(hotspot)
            if b.ssh_enabled():
                b.set_ssh_password(admin)
            self.state.update(admin_hash=hash_password(admin), admin_password_changed=True,
                              hotspot_password_changed=True)
            self.sessions.clear()
            b.revoke_internet()
            if c.mode == "hotspot":
                c.post(c.start_hotspot)
        elif path == "/api/admin_password":
            if not check_password(text(body, "current", 1, 128), self.state["admin_hash"]):
                raise BadRequest("The current password is wrong")
            new = text(body, "new", 8, 128)
            if new == DEFAULT_ADMIN_PASSWORD:
                raise BadRequest("Choose a password that differs from the default")
            if b.ssh_enabled():  # the SSH login is this password
                b.set_ssh_password(new)
            self.state.update(admin_hash=hash_password(new))
            self.sessions = {t: e for t, e in self.sessions.items() if t == token}
        elif path == "/api/scan":
            c.post(c.refresh_scan)
        elif path == "/api/networks":
            ssid = text(body, "ssid", 1, 32)
            password = text(body, "password", 0, 63)
            if password:
                wifi_password(password)
            b.save_network(ssid, password, bool(body.get("hidden")))
            c.network_saved(ssid)
        elif path == "/api/networks/forget":
            b.forget_network(text(body, "ssid", 1, 32))
        elif path == "/api/networks/order":
            order = body.get("order")
            if not isinstance(order, list) or not all(isinstance(s, str) for s in order):
                raise BadRequest("order must be a list of network names")
            b.order_networks(order)
        elif path == "/api/switch":
            action = body.get("mode")
            if action not in ("hotspot", "client", "toggle"):
                raise BadRequest("mode must be hotspot, client or toggle")
            if action != "hotspot" and not b.saved_networks():
                raise BadRequest("Save a network first")
            c.post(lambda: c.switch(action))
        elif path == "/api/hotspot":
            ssid = text(body, "ssid", 1, 32)
            password = text(body, "password", 0, 63)
            radio = body.get("radio", self.state["hotspot_radio"])
            security = body.get("security", self.state["hotspot_security"])
            if radio not in [value for value, _ in b.radio_options()]:
                raise BadRequest("This radio cannot do that")
            if security not in SECURITY:
                raise BadRequest("Unknown security type")
            if password or security != self.state["hotspot_security"]:
                self.state.update(wpa3_proven=False)  # to be proven again
            self.state.update(hotspot_radio=radio, hotspot_security=security)
            if password:
                if wifi_password(password) == DEFAULT_HOTSPOT_PASSWORD:
                    raise BadRequest("Choose a password that differs from the default")
                b.set_hotspot_password(password)
            self.state.update(hotspot_ssid=ssid)
            if c.mode == "hotspot":
                c.post(c.start_hotspot)
        elif path == "/api/settings":
            self.apply_settings(body)
        elif path == "/api/wired":
            self.apply_wired(body)
        elif path == "/api/clock":
            offset = int(number(body, "offset_minutes", -16 * 60, 16 * 60))
            return self.site.set_clock(number(body, "epoch", 1.7e9, 4.0e9),
                                       text(body, "zone", 0, 64), offset,
                                       body.get("auto") is True)
        elif path.startswith("/api/site/"):
            self.place(path[len("/api/site/"):], body)
        elif path == "/api/restore":
            self.restore(text(body, "current", 1, 128))
        elif path.startswith("/api/guide/"):
            return self.guide(path[len("/api/guide/"):], body)
        elif path.startswith("/api/indi/"):
            return self.indi(path, body)
        elif path == "/api/check":
            return {"checks": b.connectivity()}
        elif path in ("/api/reboot", "/api/poweroff"):
            c.post(b.reboot if path == "/api/reboot" else b.poweroff)
        else:
            raise KeyError(path)
        return {"ok": True}

    def guide(self, what: str, body: dict) -> dict:
        g = self.guider

        if what == "action":
            action = text(body, "action", 1, 30)
            if action in ("loop", "auto_star", "guide"):
                if self.focus and self.focus.state != "idle":
                    raise BadRequest("Focusing is running. Stop it on the Focus page first.")
                self.camera_free_for_guiding()
            g.action(action)
        elif what == "select":
            g.select(number(body, "x", 0, 20000), number(body, "y", 0, 20000))
        elif what == "exposure":
            g.set_exposure(int(number(body, "ms", 10, 60000)))
        elif what == "frame":
            return g.frame()
        elif what == "star":
            return g.star_image()
        elif what == "darks":
            if body.get("cancel") is True:
                g.cancel_darks()
            else:
                low, high = int(number(body, "min_ms", 10, 60000)), int(number(body, "max_ms", 10, 60000))
                if low > high:
                    raise BadRequest("The shortest exposure is longer than the longest")
                g.build_darks(low, high, int(number(body, "frames", 1, 50)))
        elif what == "dark_clear":
            g.clear_import()
        elif what == "dark_file":
            try:
                data = base64.b64decode(body["data"], validate=True)
            except (KeyError, TypeError, ValueError):
                raise BadRequest("That file could not be read")
            g.add_dark(data)
        elif what == "dark_import":
            return {"message": g.finish_import()}
        elif what == "settings":
            return {"settings": g.settings()}
        elif what == "setting":
            g.set_setting(text(body, "axis", 1, 10), text(body, "name", 1, 60),
                          number(body, "value", -100000, 100000))
        elif what == "profile":
            action = text(body, "action", 1, 10)
            if action not in ("select", "new", "copy", "delete"):
                raise BadRequest("Unknown action")
            g.change_profile(action, int(number(body, "id", 0, 1000)), text(body, "name", 0, 40).strip())
        elif what == "setup":
            link = body.get("link", "pulse")
            if link not in ("pulse", "st4"):
                raise BadRequest("link must be pulse or st4")
            st4 = link == "st4"
            g.setup(text(body, "camera", 1, 100), text(body, "mount", 0 if st4 else 1, 100),
                    number(body, "pixel_size", 0.5, 50), int(number(body, "focal_length", 20, 20000)), st4,
                    text(body, "name", 0, 40).strip() if "name" in body else "",
                    int(number(body, "binning", 1, 8)) if "binning" in body else 1)
        else:
            raise KeyError(what)
        return {"ok": True}

    def camera_free_for_guiding(self):
        seen = self.guider.activity()
        exposure = self.devices.exposure(seen["camera"]) if self.devices else None
        if seen["state"] in ("Stopped", "Paused") and exposure and exposure["busy"]:
            raise BadRequest("%s is taking a picture for another program. Stop that one first." % seen["camera"])

    def not_guiding_with(self, device: str):
        if device and device == self.guiding_camera():
            raise BadRequest("PHD2 is using %s. Press Stop on the Guide page first." % device)

    def indi(self, path: str, body: dict) -> dict:
        d = self.devices
        if path == "/api/indi/driver":
            actions = {"start": d.start_driver, "stop": d.stop_driver}
            action = body.get("action")
            if action not in actions:
                raise BadRequest("action must be start or stop")
            actions[action](text(body, "driver", 1, 100))
            return {"ok": True}
        device = text(body, "device", 1, 100)
        if path == "/api/indi/properties":
            return {"properties": d.properties(device)}
        if path == "/api/indi/connect":
            if body.get("connect") is not True:
                self.not_guiding_with(device)
            d.connect(device, body.get("connect") is True)
        elif path == "/api/indi/set":
            values = body.get("values")
            if not isinstance(values, dict):
                raise BadRequest("values must be an object")
            if body.get("property") in GUIDING_HOLDS:
                self.not_guiding_with(device)
            d.set_property(device, text(body, "property", 1, 100),
                           {k: text(values, k, 0, 1024) for k in values})
        elif path == "/api/indi/save":
            d.save(device)
        else:
            raise KeyError(path)
        return {"ok": True}

    def place(self, what: str, body: dict):
        site = self.site
        if what == "gps":
            site.set_place(number(body, "lat", -90, 90), number(body, "lon", -180, 180),
                           0 if body.get("elev") is None else number(body, "elev", -500, 9000),
                           source="phone",
                           accuracy=round(number(body, "accuracy", 0, 1e7)))
        elif what == "enter":
            elevation = 0
            if body.get("elev") not in (None, ""):
                try:
                    elevation = float(text(body, "elev", 0, 10))
                except ValueError:
                    raise BadRequest("Elevation is a number of meters")
                if not -500 <= elevation <= 9000:
                    raise BadRequest("Elevation runs from -500 to 9000 meters")
            site.set_place(*parse_coordinates(text(body, "coordinates", 1, 100)), elevation)
        elif what == "confirm":
            site.confirm_place()
        elif what in ("save", "use", "delete"):
            getattr(site, what + "_site")(text(body, "name", 1, 40))
        elif what == "resend":
            site.resend()
        else:
            raise KeyError(what)

    def restore(self, current: str):
        """A complete wipe: nothing anyone has configured survives, as on a new appliance."""
        if not check_password(current, self.state["admin_hash"]):
            raise BadRequest("The current password is wrong")
        # The hotspot password first: if that fails, nothing has changed and no one is
        # left with a hotspot password they were not told.
        self.backend.set_hotspot_password(DEFAULT_HOTSPOT_PASSWORD)
        self.state.reset()
        self.sessions.clear()
        self.backend.revoke_internet()
        self.controller.post(self.finish_restore)

    def finish_restore(self):
        """Each step on its own: whatever fails, the Pi must still restart into its hotspot."""
        steps = [self.backend.factory_reset,
                 lambda: self.backend.usb_boost() and self.backend.set_usb_boost(False),
                 lambda: self.state.reset(),  # again: something may have written meanwhile
                 self.backend.reboot]
        for step in steps:
            try:
                step()
            except Exception:
                log.exception("part of restoring defaults failed")
                if step == self.backend.reboot:
                    self.controller.start_hotspot()

    def rename(self, name: str):
        """One name for the unit: page heading, hostname and hotspot."""
        name = " ".join(name.split())
        host = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
        if not host or not name.isascii() or len(name) > 32:
            raise BadRequest("A name is up to 32 plain characters, with at least one letter or digit")
        self.backend.set_setting("hostname", host)
        self.state.update(unit_name=name, hotspot_ssid=name)
        if self.controller.mode == "hotspot":
            self.controller.post(self.controller.start_hotspot)

    def apply_settings(self, body: dict):
        current = self.backend.settings()
        name = text(body, "name", 0, 32)
        if name and name != self.unit_name():
            self.rename(name)
            current = self.backend.settings()
            body = dict(body, hostname="")
        for key in ("hostname", "timezone", "locale", "country"):
            value = text(body, key, 0, 64)
            if value and value != current.get(key):
                self.backend.set_setting(key, value)
        timeout = body.get("lost_timeout")
        if timeout is not None:
            if not isinstance(timeout, int) or not 30 <= timeout <= 600:
                raise BadRequest("Fallback delay must be 30 to 600 seconds")
            self.state.update(lost_timeout=timeout)

    def apply_wired(self, body: dict):
        method = body.get("method")
        if method not in ("auto", "static", "share"):
            raise BadRequest("method must be auto, static or share")
        values = {}
        if method == "static":
            try:
                for key in ("address", "address6"):
                    values[key] = text(body, key, 0, 64)
                    if values[key]:
                        ipaddress.ip_interface(values[key])
                for key in ("gateway", "gateway6"):
                    values[key] = text(body, key, 0, 64)
                    if values[key]:
                        ipaddress.ip_address(values[key])
                values["dns"] = [str(ipaddress.ip_address(d))
                                 for d in text(body, "dns", 0, 200).replace(",", " ").split()]
            except ValueError as e:
                raise BadRequest(str(e))
            if not values["address"] and not values["address6"]:
                raise BadRequest("Enter an IPv6 or IPv4 address, such as fd00::10/64")
        self.controller.post(lambda: self.backend.set_wired(method, values))


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "cosmostro"
        sys_version = ""
        timeout = 20

        def log_message(self, fmt, *args):
            log.debug("%s " + fmt, self.client_address[0], *args)

        def reply(self, code: int, data: bytes, content_type: str, headers=()):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "max-age=86400" if content_type.startswith("image/") else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                             "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def json(self, code: int, obj: dict, headers=()):
            self.reply(code, json.dumps(obj).encode(), "application/json", headers)

        def token(self) -> str:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            return cookie["session"].value if "session" in cookie else ""

        def foreign_host(self) -> bool:
            return not our_name(self.headers.get("Host", ""), app.backend.hostname())

        def plain(self) -> bool:
            """True for plain http while there is https to send the browser to."""
            return app.https_port is not None and not isinstance(self.server, SecureServer)

        def secure_address(self) -> str:
            host = self.headers.get("Host", "")
            host = host[:host.find("]") + 1] if host.startswith("[") else host.split(":")[0]
            if not re.fullmatch(r"[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\]", host):
                host = app.backend.hostname() + ".local"
            port = "" if app.https_port == 443 else ":%d" % app.https_port
            path = self.path if re.fullmatch(r"/[!-~]*", self.path) else "/"
            return "https://" + host + port + path

        def local(self) -> bool:
            return client_allowed(self.client_address[0], app.backend.local_networks(), listed=False)

        def refused(self) -> bool:
            # https is open to all, once the passwords are no longer the ones everybody knows.
            if isinstance(self.server, SecureServer) and not app.state.must_change_passwords:
                return False
            if self.local():
                return False
            self.json(403, {"error": "Local network access only"})
            return True

        def do_GET(self):
            if self.refused():
                return
            path = self.path.split("?", 1)[0]
            # Captive portal: send phones' connectivity probes to the config page.
            hotspot = app.controller.mode == "hotspot"
            address = self.client_address[0].removeprefix("::ffff:")
            if hotspot and self.foreign_host():
                # Once a device has had the page, tell it the network is fine, or a phone
                # would keep showing the sign-in sheet or leave the hotspot.
                if path in PROBES and app.has_seen_page(address):
                    self.reply(*PROBES[path])
                else:
                    self.reply(302, b"", "text/plain", [("Location", app.backend.portal_url() + "welcome")])
            elif self.plain() and path not in PORTAL_FILES:
                # Temporary, so that a browser does not remember it if https is ever off.
                self.reply(302, b"", "text/plain", [("Location", self.secure_address())])
            elif path == "/api/diagnostics":
                self.diagnostics()
            elif path == "/api/guidelogs.zip":
                self.guide_logs()
            elif path in FILES:
                name, content_type = FILES[path]
                with open(os.path.join(STATIC, name), "rb") as f:
                    self.reply(200, f.read(), content_type)
            elif path.startswith("/api/"):
                self.api(path, None)
            else:
                self.reply(302, b"", "text/plain", [("Location", "/")])

        def diagnostics(self):
            if not app.logged_in(self.token()) or app.state.must_change_passwords:
                return self.json(401, {"error": "Log in first"})
            name = "%s-diagnostics-%s.txt.gz" % (app.backend.hostname(), time.strftime("%Y%m%d-%H%M"))
            self.reply(200, diagnostics.collect(app.state.data, app.health.report()), "application/gzip",
                       [("Content-Disposition", 'attachment; filename="%s"' % name)])

        def attachment(self, data: bytes, content_type: str, name: str):
            self.reply(200, data, content_type, [("Content-Disposition", 'attachment; filename="%s"' % name)])

        def guide_logs(self):
            if not app.logged_in(self.token()) or app.state.must_change_passwords:
                return self.json(401, {"error": "Log in first"})
            night, paths = app.guide_logs()
            if not paths:
                return self.json(404, {"error": "No guide logs yet"})
            self.attachment(backup.zip_files(paths), "application/zip",
                            "%s-guide-logs-%s.zip" % (app.backend.hostname(), night))

        def do_POST(self):
            if self.refused():
                return
            # A custom header cannot be sent cross-site without permission we never give.
            if self.headers.get("X-Cosmostro") != "1":
                return self.json(403, {"error": "Missing request header"})
            origin = self.headers.get("Origin")
            if origin and origin.split("//", 1)[-1].lower() != self.headers.get("Host", "").lower():
                return self.json(403, {"error": "Request from another site"})
            if self.plain() and self.path not in PORTAL_POSTS:
                return self.json(403, {"error": "Reload the page to use the secure address"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                limit = MAX_BODY
                if self.path == "/api/guide/dark_file" and app.logged_in(self.token()):
                    limit = MAX_FRAME
                if self.path == "/api/backup/restore" and app.logged_in(self.token()):
                    limit = backup.MAX_UPLOAD * 4 // 3 + MAX_BODY
                if not 0 <= length <= limit:
                    raise ValueError
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self.json(400, {"error": "Invalid request"})
            self.api(self.path, body)

        def api(self, path: str, body):
            try:
                # A page from elsewhere whose name was pointed at us (DNS rebinding).
                if self.foreign_host():
                    return self.json(403, {"error": "Use this appliance's own name or address"})
                if path == "/api/portal/done" and body is not None:
                    # From here this device is told it is online, which closes the phone's
                    # sign-in window. So only the user asks for it, never a page load.
                    app.has_seen_page(self.client_address[0].removeprefix("::ffff:"),
                                      now_seeing=True)
                    return self.json(200, {"ok": True})
                if path == "/api/login" and body is not None:
                    cookie = "session=%s; HttpOnly; SameSite=Strict; Path=/" % app.login(body, self.client_address[0])
                    app.let_online(self.client_address[0])
                    if isinstance(self.server, SecureServer):
                        cookie += "; Secure"
                    return self.json(200, {"ok": True}, [("Set-Cookie", cookie)])
                if path == "/api/portal/login" and body is not None:
                    # The phone's sign-in window: it gets internet access, not a session.
                    token = app.login(body, self.client_address[0])  # first: it replaces the table of sessions
                    app.sessions.pop(token, None)
                    if app.state.must_change_passwords:
                        return self.json(403, {"error": "First change the default passwords: "
                                                        "open https://192.168.4.1 in your browser"})
                    app.let_online(self.client_address[0])
                    return self.json(200, {"ok": True})
                if path == "/api/overview" and body is None:
                    return self.json(200, app.overview(not self.local() and not app.logged_in(self.token())))
                if path == "/api/endpoints" and body is None:  # shown on the sign-in page too
                    stranger = not self.local() and not app.logged_in(self.token())
                    return self.json(200, app.endpoints(stranger))
                if not app.logged_in(self.token()):
                    return self.json(401, {"error": "Log in first"})
                if app.state.must_change_passwords and path not in ALWAYS:
                    return self.json(403, {"error": "Change the default passwords first"})
                if body is None:
                    return self.json(200, app.get(path))
                if path == "/api/backup":  # a POST, so that the password is not in an address
                    data = app.make_backup(text(body, "current", 1, 128))
                    return self.attachment(data, "application/zip", "%s-backup-%s.zip"
                                           % (app.backend.hostname(), time.strftime("%Y%m%d-%H%M")))
                if path == "/api/logout":
                    app.sessions.pop(self.token(), None)
                    hardware = app.hardware(self.client_address[0])
                    if hardware:
                        app.backend.revoke_internet(hardware)
                    return self.json(200, {"ok": True})
                self.json(200, app.post(path, body, self.token()))
            except (BadRequest, NetError) as e:
                self.json(400, {"error": str(e)})
            except KeyError:
                self.json(404, {"error": "Not found"})
            except Exception:
                log.exception("request failed")
                self.json(500, {"error": "The appliance could not do that"})

    return Handler


class DualStackServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def make_certificate(folder: str, hostname: str) -> tuple:
    """A certificate of our own, made once. Browsers only give the phone's position to an
    https page; they will warn that nobody else vouches for this one."""
    certificate, key = os.path.join(folder, "tls.crt"), os.path.join(folder, "tls.key")
    if not (os.path.exists(certificate) and os.path.exists(key)):
        os.makedirs(folder, exist_ok=True)
        names = {"cosmostro", "cosmostro.local", hostname, hostname + ".local", "localhost"}
        alternates = ["DNS:" + n for n in sorted(names)] + ["IP:192.168.4.1", "IP:192.168.5.1",
                                                            "IP:::1"]
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
             "ec_paramgen_curve:prime256v1", "-nodes", "-days", "7300",
             "-subj", "/CN=cosmostro",
             "-addext", "subjectAltName=" + ",".join(alternates),
             "-addext", "extendedKeyUsage=serverAuth",
             "-keyout", key, "-out", certificate],
            check=True, capture_output=True, timeout=60)
        os.chmod(key, 0o600)
    return certificate, key


class SecureServer(DualStackServer):
    def __init__(self, address, handler, certificate: str, key: str, names):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(certificate, key)

        def only_our_names(connection, name, context):
            # The hotspot's DNS brings every name here. Do not answer for other sites.
            if name and name.lower() not in names() and not name.lower().endswith(".ts.net"):
                return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME

        self.context.sni_callback = only_our_names
        super().__init__(address, handler)

    def finish_request(self, request, client_address):
        # The handshake happens here, on the connection's own thread.
        request.settimeout(20)
        try:
            with self.context.wrap_socket(request, server_side=True) as secure:
                super().finish_request(secure, client_address)
        except OSError as e:  # a browser that has not accepted the certificate yet
            log.debug("https from %s: %s", client_address[0], e)
