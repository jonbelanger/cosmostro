#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""INDI image compression relay. One file; needs Python 3 and CFITSIO's "fpack" tool.

For drivers that cannot compress their own images. It sits in front of any indiserver,
listens on IPv6 and IPv4, and sends FITS images on as ".fits.fz", the same format a
driver with compression turned on sends. Pixels arrive unchanged. Images that are
already compressed, and everything else, pass through untouched. It can also give IPv6
access to an IPv4-only service (--forward6).

Installed as "indi_zrelay" it is an INDI driver, started like any other:

    indiserver indi_simulator_ccd indi_zrelay        # relay on port 7626

Any INDI client can switch the relay off and on, move it to another port, and save that
(~/.indi/indi_zrelay.json). A port something else is using is refused.

Defaults come from the environment: ZRELAY_LISTEN (7626), ZRELAY_SERVER (127.0.0.1:7624),
ZRELAY_ALLOW_ANY, ZRELAY_SHORT_SIZE and ZRELAY_CONFIG.

KStars 3.8.6 and PHD2 builds with .fits.fz support up to now crash on compressed frames,
reading "size" bytes (the unpacked length) from the shorter compressed data.
ZRELAY_SHORT_SIZE=1 (--short-size) works around that for unpatched copies by declaring the
compressed length as the size. It is off by default, as it departs from INDI. It can also be run on its own:

    indi_zrelay --listen 7626 --server 127.0.0.1:7624 --forward6 4400
"""

import argparse
import base64
import functools
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr

VERSION = "0.5.0"
DEVICE = "Compression Relay"
log = logging.getLogger("indi-zrelay")

START, END = b"<setBLOBVector", b"</setBLOBVector>"
MAX_MESSAGE = 400 * 1024 * 1024
BLOB = re.compile(rb"<oneBLOB\b([^>]*)>")


def _attribute(attributes: bytes, name: bytes):
    match = re.search(rb"\b" + name + rb"""\s*=\s*(['"])(.*?)\1""", attributes, re.S)
    return match.group(2) if match else None


def _set_attribute(attributes: bytes, name: bytes, value: bytes) -> bytes:
    pattern = rb"(\b" + name + rb"""\s*=\s*)(['"])(.*?)\2"""
    return re.sub(pattern, lambda m: m.group(1) + m.group(2) + value + m.group(2),
                  attributes, count=1, flags=re.S)


def fpack(raw: bytes):
    """Tile-compress one FITS file without losing anything, or None if that fails."""
    bitpix = re.search(rb"BITPIX  = *(-?\d+)", raw[:2880])
    if not bitpix:
        return None
    # fpack rounds floating point pixels unless told not to; integers are always exact.
    options = ["-g", "-q", "0"] if bitpix.group(1).startswith(b"-") else []
    try:
        done = subprocess.run(["fpack", *options, "-S", "-"], input=raw,
                              capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("could not run fpack: %s", e)
        return None
    if done.returncode or not done.stdout.startswith(b"SIMPLE"):
        log.warning("fpack failed: %s", done.stderr.decode(errors="replace").strip())
        return None
    return done.stdout


def compress_blob(attributes: bytes, body: bytes, short_size=False):
    """Return (attributes, body) for one image, compressed if that makes it smaller."""
    form = _attribute(attributes, b"format")
    size = _attribute(attributes, b"size")
    if not size or form not in (b".fits", b".fit", b".fts"):
        return attributes, body
    try:
        raw = base64.b64decode(body)
    except ValueError:
        return attributes, body
    if not raw or len(raw) != int(size):
        return attributes, body
    packed = fpack(raw)
    if packed is None or len(packed) >= len(raw) * 0.95:
        return attributes, body
    encoded = base64.b64encode(packed)
    attributes = _set_attribute(attributes, b"format", form + b".fz")
    if short_size:  # for unpatched clients; size otherwise stays the unpacked length
        attributes = _set_attribute(attributes, b"size", b"%d" % len(packed))
    attributes = _set_attribute(attributes, b"len", b"%d" % len(packed))
    attributes = _set_attribute(attributes, b"enclen", b"%d" % len(encoded))
    return attributes, encoded


def rewrite(message: bytes, short_size=False) -> bytes:
    """Compress every image inside one setBLOBVector message."""
    out, position = [], 0
    for match in BLOB.finditer(message):
        end = message.find(b"</oneBLOB>", match.end())
        if end < 0:
            break
        attributes, body = compress_blob(match.group(1), message[match.end():end], short_size)
        out += [message[position:match.start()], b"<oneBLOB", attributes, b">", body]
        position = end
    out.append(message[position:])
    return b"".join(out)


class Rewriter:
    """Feed it the server's byte stream in any chunks; it returns what to send on."""

    def __init__(self, transform=rewrite):
        self.transform = transform
        self.buffer = bytearray()
        self.inside = False
        self.searched = 0

    def feed(self, data: bytes) -> bytes:
        self.buffer += data
        out = bytearray()
        while True:
            if not self.inside:
                start = self.buffer.find(START)
                if start < 0:
                    # Hold back only what could be the beginning of the tag.
                    keep = next((n for n in range(len(START) - 1, 0, -1)
                                 if self.buffer.endswith(START[:n])), 0)
                    cut = len(self.buffer) - keep
                    out += self.buffer[:cut]
                    del self.buffer[:cut]
                    break
                out += self.buffer[:start]
                del self.buffer[:start]
                self.inside, self.searched = True, 0
            end = self.buffer.find(END, self.searched)
            if end < 0:
                self.searched = max(0, len(self.buffer) - len(END))
                if len(self.buffer) > MAX_MESSAGE:  # give up rather than run out of memory
                    out += self.buffer
                    self.buffer.clear()
                    self.inside = False
                break
            end += len(END)
            out += self.transform(bytes(self.buffer[:end]))
            del self.buffer[:end]
            self.inside = False
        return bytes(out)


ALLOW_FILE = "/etc/cosmostro-allow.json"  # the list from the page, where there is one


def client_allowed(address: str, local_networks: list, listed: bool = True) -> bool:
    """Only the allow list, if the appliance has written one and listed is True. Otherwise only
    local peers: a global IPv6 address must share a subnet with this machine."""
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if listed:
        try:
            with open(ALLOW_FILE) as f:
                allowed = json.load(f)
            return ip.is_loopback or any(ip in ipaddress.ip_network(n) for n in allowed)
        except (OSError, ValueError, TypeError):
            pass
    if ip.is_loopback or ip.is_link_local or ip.is_private:
        return True
    return any(ip in ipaddress.ip_network(n, strict=False) for n in local_networks)


def interface_networks() -> list:
    """This machine's global addresses with prefix lengths (Linux)."""
    try:
        out = subprocess.run(["ip", "-o", "address", "show", "scope", "global"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = re.findall(r"inet6? (\S+/\d+)", out)
    # Tailscale gives each machine a single address from this range: its other members are ours.
    return found + (["100.64.0.0/10"] if re.search(r"^\d+: tailscale0\s", out, re.M) else [])


def _pipe(source, sink, convert=None):
    try:
        while True:
            data = source.recv(262144)
            if not data:
                break
            if convert:
                data = convert(data)
            if data:
                sink.sendall(data)
    except OSError:
        pass
    finally:
        for sock in (source, sink):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def notice_dead_peers(sock: socket.socket):
    """A laptop that walks out of range never says goodbye; drop it within about 90 seconds
    instead of queueing images for it."""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for name, value in (("TCP_KEEPIDLE", 30), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 6),
                        ("TCP_USER_TIMEOUT", 90000)):
        if hasattr(socket, name):
            sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)


def serve(listener: socket.socket, upstream: tuple, local_networks, compress=True, short_size=False,
          connected=None):
    """Accept clients until the listener is closed. INDI has no login, so only local peers are
    let in. connected, if given, is a set kept of the clients' sockets."""
    def handle(client):
        if connected is not None:
            connected.add(client)
        try:
            relay(client)
        finally:
            if connected is not None:
                connected.discard(client)

    def relay(client):
        with client:
            try:
                notice_dead_peers(client)
                server = socket.create_connection(upstream, timeout=10)
            except OSError:
                log.warning("nothing is listening on port %d", upstream[1])
                return
            with server:
                server.settimeout(None)
                back = threading.Thread(target=_pipe, args=(client, server), daemon=True)
                back.start()
                _pipe(server, client, Rewriter(functools.partial(rewrite, short_size=short_size)).feed
                      if compress else None)
                back.join()

    listener.settimeout(0.5)  # closing a socket does not wake a thread waiting in accept
    while listener.fileno() >= 0:
        try:
            client, address = listener.accept()
        except socket.timeout:
            continue
        except OSError:
            return
        if client_allowed(address[0], local_networks()):
            threading.Thread(target=handle, args=(client,), daemon=True).start()
        else:
            client.close()


def listen(host: str, port: int, dualstack: bool = True) -> socket.socket:
    """dualstack=False takes IPv6 only, leaving IPv4 on that port to its owner."""
    return socket.create_server((host, port), family=socket.AF_INET6, dualstack_ipv6=dualstack)


# -- INDI driver -------------------------------------------------------

def port_in_use(port: int) -> bool:
    """Is something answering on this port? Binding alone does not always say."""
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            pass
    return False


class Relay:
    """The listening side, which can be stopped and moved while the driver runs."""

    def __init__(self, upstream: tuple, local_networks):
        self.upstream, self.local_networks = upstream, local_networks
        self.listener = self.port = None
        self.clients = set()
        self.short_size = False

    def listen_on(self, port: int):
        """Move to port. Raises OSError, leaving things as they were, if it is taken."""
        if self.listener and port == self.port:
            return
        if port == self.upstream[1]:
            raise OSError("port %d is the INDI server's own" % port)
        if port_in_use(port):
            raise OSError("port %d is already in use" % port)
        try:
            listener = listen("::", port)
        except OSError as e:
            raise OSError("cannot listen on port %d: %s" % (port, e.strerror or e))
        self._close()  # clients already connected stay connected
        self.listener, self.port = listener, port
        threading.Thread(target=serve, daemon=True, args=(
            listener, self.upstream, self.local_networks, True, self.short_size, self.clients)).start()

    def _close(self):
        if self.listener:
            self.listener.close()
            self.listener = None

    def stop(self):
        self._close()
        for client in list(self.clients):
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def set_short_size(self, wanted: bool):
        """Applies to clients that connect from now on."""
        if wanted != self.short_size:
            self.short_size = wanted
            if self.listener:
                port = self.port
                self._close()
                time.sleep(0.6)  # let the old accept loop let go of the port
                self.listen_on(port)


def vector(tag: str, name: str, label: str, members: list, **attributes) -> str:
    """A def/set message such as defSwitchVector. members is [(name, value)]."""
    kind = tag[3:-6]
    child = ("def" if tag.startswith("def") else "one") + kind
    extra = " format='%.0f' min='1' max='65535' step='1'" if child == "defNumber" else ""
    head = "".join(" %s=%s" % (k, quoteattr(v)) for k, v in attributes.items())
    body = "".join("<%s name=%s%s>%s</%s>" % (child, quoteattr(n), extra, v, child)
                   for n, v in members)
    return "<%s device=%s name=%s label=%s%s>%s</%s>\n" % (
        tag, quoteattr(DEVICE), quoteattr(name), quoteattr(label), head, body, tag)


def on_off(state: bool) -> str:
    return "On" if state else "Off"


class Driver:
    """The INDI side: what the relay shows to clients and what they may change."""

    def __init__(self, relay: Relay, config: str, port: int, short_size: bool = False):
        self.relay, self.config = relay, config
        self.defaults = {"port": port, "enabled": True, "short_size": short_size}
        self.settings = dict(self.defaults)
        self.error = ""
        self._load()
        self._apply()

    def _load(self):
        try:
            with open(self.config) as f:
                saved = json.load(f)
            self.settings.update({k: type(v)(saved[k]) for k, v in self.defaults.items() if k in saved})
        except (OSError, ValueError, TypeError):
            pass  # nothing saved yet

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.config) or ".", exist_ok=True)
            with open(self.config, "w") as f:
                json.dump(self.settings, f)
        except OSError as e:
            log.warning("could not save %s: %s", self.config, e)

    def _apply(self):
        """Make the relay match the settings. A port conflict is reported, not fatal."""
        self.error = ""
        try:
            self.relay.set_short_size(self.settings["short_size"])
            if self.settings["enabled"]:
                self.relay.listen_on(self.settings["port"])
            else:
                self.relay.stop()
        except OSError as e:
            self.error = "[ERROR] Relay is not running: %s" % e
            log.error(self.error)

    def _state(self) -> str:
        return "Alert" if self.error else "Ok" if self.relay.listener else "Idle"

    def property(self, kind: str, name: str, **extra) -> str:
        """One property, as kind "def" or "set"."""
        tag, label, members, attributes = {
            "CONNECTION": ("Switch", "Connection", [("CONNECT", "On"), ("DISCONNECT", "Off")],
                           {"perm": "rw", "rule": "OneOfMany"}),
            "RELAY_ENABLE": ("Switch", "Relay", [("ENABLED", on_off(self.settings["enabled"])),
                                                 ("DISABLED", on_off(not self.settings["enabled"]))],
                             {"perm": "rw", "rule": "OneOfMany"}),
            "RELAY_PORT": ("Number", "Listening", [("PORT", "%d" % self.settings["port"])],
                           {"perm": "rw"}),
            "RELAY_WORKAROUND": ("Switch", "Unpatched clients",
                                 [("SHORT_SIZE", on_off(self.settings["short_size"]))],
                                 {"perm": "rw", "rule": "AnyOfMany"}),
            "RELAY_SERVER": ("Text", "Relays", [("SERVER", "%s:%d" % self.relay.upstream)],
                             {"perm": "ro"}),
            "DRIVER_INFO": ("Text", "Driver Info",
                            [("DRIVER_NAME", DEVICE), ("DRIVER_EXEC", "indi_zrelay"),
                             ("DRIVER_VERSION", VERSION), ("DRIVER_INTERFACE", "32768")],
                            {"perm": "ro"}),
            "CONFIG_PROCESS": ("Switch", "Configuration",
                               [("CONFIG_LOAD", "Off"), ("CONFIG_SAVE", "Off"),
                                ("CONFIG_DEFAULT", "Off")], {"perm": "rw", "rule": "AtMostOne"}),
        }[name]
        state = self._state() if name in ("RELAY_ENABLE", "RELAY_PORT") else "Ok"
        attributes.update(group="Options" if name == "CONFIG_PROCESS" else "Main Control",
                          state=state, timeout="0", **extra)
        return vector(kind + tag + "Vector", name, label, members, **attributes)

    NAMES = ("CONNECTION", "DRIVER_INFO", "RELAY_ENABLE", "RELAY_PORT", "RELAY_SERVER",
             "RELAY_WORKAROUND", "CONFIG_PROCESS")

    def message(self, text: str) -> str:
        return "<message device=%s timestamp=%s message=%s/>\n" % (
            quoteattr(DEVICE), quoteattr(time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())),
            quoteattr(text))

    def handle(self, element) -> str:
        """What to answer to one message from indiserver."""
        if element.tag == "getProperties":
            if element.get("device", DEVICE) != DEVICE:
                return ""
            wanted = element.get("name")
            out = "".join(self.property("def", n) for n in self.NAMES if wanted in (None, n))
            return out + (self.message(self.error) if self.error else "")
        if element.get("device") != DEVICE or not element.tag.startswith("new"):
            return ""
        name = element.get("name")
        values = {child.get("name"): (child.text or "").strip() for child in element}
        if name == "CONNECTION":
            # Ekos disconnects every device when a profile stops, which would cut the link it
            # may be using. RELAY_ENABLE is the switch.
            return self.property("set", name, message="Use Relay: Disabled to switch it off")
        if name == "RELAY_ENABLE":
            enabled = values.get("ENABLED") == "On" or values.get("DISABLED") == "Off"
            return self._change("enabled", enabled, name,
                                "Relay enabled" if enabled else "Relay disabled")
        if name == "RELAY_PORT":
            return self._change_port(values.get("PORT", ""))
        if name == "RELAY_WORKAROUND":
            on = values.get("SHORT_SIZE") == "On"
            return self._change("short_size", on, name,
                                "Workaround %s for new connections" % ("on" if on else "off"))
        if name == "CONFIG_PROCESS":
            return self._configure(values)
        return ""

    def _change(self, key: str, value, name: str, done: str) -> str:
        self.settings[key] = value
        self._apply()
        self._save()
        return self.property("set", name) + self.message(self.error or done)

    def _change_port(self, text: str) -> str:
        try:
            port = int(float(text))
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            return self._refuse("That is not a port number")
        try:
            if self.settings["enabled"]:
                self.relay.listen_on(port)
            elif port == self.relay.upstream[1] or port_in_use(port):
                raise OSError("port %d is already in use" % port)
        except OSError as e:
            return self._refuse(str(e))
        self.error = ""
        self.settings["port"] = port
        self._save()
        return (self.property("set", "RELAY_PORT") + self.property("set", "RELAY_ENABLE")
                + self.message("Relay port is now %d" % port))

    def _refuse(self, why: str) -> str:
        text = "[ERROR] Port not changed: %s" % why
        log.error(text)
        previous = self.property("set", "RELAY_PORT").replace("state='Ok'", "state='Alert'") \
            .replace('state="Ok"', 'state="Alert"')
        return previous + self.message(text)

    def _configure(self, values: dict) -> str:
        if values.get("CONFIG_SAVE") == "On":
            self._save()
            done = "Configuration saved"
        elif values.get("CONFIG_LOAD") == "On":
            self._load()
            self._apply()
            done = "Configuration loaded"
        elif values.get("CONFIG_DEFAULT") == "On":
            self.settings = dict(self.defaults)
            self._apply()
            done = "Default settings restored"
        else:
            return ""
        return "".join(self.property("set", n) for n in
                       ("CONFIG_PROCESS", "RELAY_ENABLE", "RELAY_PORT", "RELAY_WORKAROUND")) \
            + self.message(self.error or done)


def run_driver(source, sink, driver: Driver):
    """Talk INDI on stdin and stdout until indiserver closes them."""
    parser = ET.XMLPullParser(["start", "end"])
    parser.feed(b"<stream>")
    depth, root = 0, None
    while True:
        data = source.read1(65536)
        if not data:
            return
        parser.feed(data)
        for event, element in parser.read_events():
            if event == "start":
                root = element if root is None else root
                depth += 1
                continue
            depth -= 1
            if depth == 1:
                reply = driver.handle(element)
                if reply:
                    sink.write(reply.encode())
                    sink.flush()
                root.clear()


def driver_main():
    networks = (lambda: ["0.0.0.0/0", "::/0"]) if os.environ.get("ZRELAY_ALLOW_ANY") \
        else interface_networks
    host, port = os.environ.get("ZRELAY_SERVER", "127.0.0.1:7624").rsplit(":", 1)
    if not shutil.which("fpack"):
        log.warning("fpack is not installed: images will not be compressed")
    driver = Driver(Relay((host.strip("[]"), int(port)), networks),
                    os.environ.get("ZRELAY_CONFIG")
                    or os.path.expanduser("~/.indi/indi_zrelay.json"),
                    int(os.environ.get("ZRELAY_LISTEN", "7626")),
                    os.environ.get("ZRELAY_SHORT_SIZE") == "1")
    run_driver(sys.stdin.buffer, sys.stdout.buffer, driver)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")  # to stderr
    if len(sys.argv) == 1 and os.path.basename(sys.argv[0]) == "indi_zrelay":
        return driver_main()  # indiserver starts drivers without arguments
    parser = argparse.ArgumentParser(description="INDI image compression relay")
    parser.add_argument("--listen", type=int, default=7624, help="port clients connect to")
    parser.add_argument("--server", default="127.0.0.1:7625", help="where indiserver is")
    parser.add_argument("--forward6", type=int, action="append", default=[],
                        help="also relay IPv6 on this port to the same IPv4 port (e.g. PHD2)")
    parser.add_argument("--short-size", action="store_true",
                        help="declare the compressed length as the image size, for unpatched"
                             " KStars 3.8.6 and PHD2, which crash otherwise")
    parser.add_argument("--allow-any", action="store_true",
                        help="accept clients from any network (INDI has no password)")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args()
    networks = (lambda: ["0.0.0.0/0", "::/0"]) if args.allow_any else interface_networks
    for port in args.forward6:
        threading.Thread(target=serve, daemon=True,
                         args=(listen("::", port, False), ("127.0.0.1", port), networks,
                               False)).start()
    host, port = args.server.rsplit(":", 1)
    log.info("relaying port %d to %s", args.listen, args.server)
    serve(listen("::", args.listen), (host.strip("[]"), int(port)), networks, True,
          args.short_size)


if __name__ == "__main__":
    main()
