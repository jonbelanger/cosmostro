"""Real backend: NetworkManager, radvd and the usual system tools.

NOT YET TESTED ON HARDWARE.
"""

import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import time

from . import access, indiproxy
from .netbase import HOTSPOT_V4, HOTSPOT_V6, PORTAL_ADDRESS, PORTAL_URL, PROBE_HOSTS, RADIOS, WIRED_V4, WIRED_V6, NetError, countries
from .state import DEFAULT_HOTSPOT_PASSWORD

log = logging.getLogger("cosmostro")

HOTSPOT = "cosmo-hotspot"
WIRED = "cosmo-wired"
PREFIX = "cosmo-wifi-"
CAPTIVE = "/etc/NetworkManager/dnsmasq-shared.d/cosmostro-captive.conf"
RADVD = "/etc/radvd.conf"
SIGNED_IN_SECONDS = 12 * 3600
SSH_USER = "cosmostro"
# What a restore to defaults removes and sets. SERVICES own the files and are stopped first.
SERVICES = ("cosmostro-guider", "cosmostro-indi", "tailscaled")
WIPE = ["/home/astro/.PHDGuidingV2", "/home/astro/.phd2", "/home/astro/PHD2", "/home/astro/phd2.1",
        "/home/astro/.indi", "/home/astro/.cache", "/var/lib/tailscale",
        "/var/lib/cosmostro/tls.crt", "/var/lib/cosmostro/tls.key"]
FACTORY = (("hostname", "cosmostro"), ("timezone", "Etc/UTC"), ("locale", "en_GB.UTF-8"),
           ("country", "US"))


def run(*args, check=True, timeout=45) -> str:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        if not check:
            return ""
        raise NetError("%s did not run: %s" % (args[0], type(e).__name__))
    if result.returncode and check:
        # Never log the arguments: they can contain Wi-Fi passwords.
        log.error("%s failed: %s", args[0], result.stderr.strip())
        raise NetError("%s reported an error" % args[0])
    return result.stdout if not result.returncode else ""


def split_terse(line: str) -> list:
    """Split `nmcli -t` output, where ':' and '\\' inside values are escaped."""
    return [re.sub(r"\\(.)", r"\1", f) for f in re.findall(r"(?:^|:)((?:\\.|[^:\\])*)", line)]


BOOT_CONFIG = "/boot/firmware/config.txt"
USB_BOOST = "usb_max_current_enable"
USB_BOOST_AT_BOOT = "/run/cosmostro-usb-boost"  # in memory, so a restart of the Pi clears it


def usb_boost_in(path: str) -> bool:
    """Does config.txt ask for the higher USB limit?"""
    with open(path) as f:
        found = re.findall(r"^\s*%s\s*=\s*(\d+)" % USB_BOOST, f.read(), re.MULTILINE)
    return bool(found) and found[-1] != "0"


def write_usb_boost(path: str, on: bool):
    """Set or remove that one line, leaving the rest of config.txt alone."""
    with open(path, newline="") as f:
        lines = f.read().splitlines(keepends=True)
    kept = [line for line in lines if not re.match(r"\s*%s\s*=" % USB_BOOST, line)]
    if on:
        if kept and not kept[-1].endswith("\n"):
            kept[-1] += "\n"
        sections = [line.strip() for line in kept if line.strip().startswith("[")]
        if sections and sections[-1] != "[all]":  # or it would apply to some boards only
            kept.append("[all]\n")
        kept.append(USB_BOOST + "=1\n")
    if kept == lines:
        return
    with open(path + ".new", "w", newline="") as f:  # a half-written file would not boot
        f.write("".join(kept))
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".new", path)


HOSTS = "/etc/hosts"
REGDOM = "/etc/modprobe.d/cosmostro-regdom.conf"


def set_hosts_name(path: str, name: str):
    """Debian looks its own name up in this file; sudo complains when it is not there."""
    with open(path) as f:
        lines = [line for line in f.read().splitlines() if not line.startswith("127.0.1.1")]
    with open(path, "w") as f:
        f.write("\n".join(lines + ["127.0.1.1\t" + name]) + "\n")


class NMBackend:
    def __init__(self):
        self.signed_in = {}  # hardware address -> when access ends
        self._networks = (0.0, [])

    # -- interfaces ----------------------------------------------------

    def _devices(self, kind: str) -> list:
        lines = run("nmcli", "-t", "-f", "DEVICE,TYPE", "device").splitlines()
        return [f[0] for f in map(split_terse, lines) if len(f) > 1 and f[1] == kind]

    def has_wifi(self) -> bool:
        return bool(self._devices("wifi"))

    def wifi_device(self) -> str:
        """Prefer an add-on USB adapter over the onboard radio."""
        devices = self._devices("wifi")
        if not devices:
            raise NetError("No Wi-Fi adapter found")
        usb = [d for d in devices if "/usb" in os.path.realpath("/sys/class/net/%s/device" % d)]
        return (usb or devices)[0]

    def wired_device(self) -> str:
        devices = self._devices("ethernet")
        if not devices:
            raise NetError("No wired port found")
        return devices[0]

    # -- Wi-Fi ---------------------------------------------------------

    def scan(self) -> list:
        out = run("nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                  "ifname", self.wifi_device(), "--rescan", "yes", check=False)
        best = {}
        for fields in map(split_terse, out.splitlines()):
            if len(fields) < 3 or not fields[0]:
                continue
            signal = int(fields[1] or 0)
            if signal >= best.get(fields[0], {}).get("signal", -1):
                best[fields[0]] = {"ssid": fields[0], "signal": signal,
                                   "secured": fields[2] not in ("", "--")}
        return sorted(best.values(), key=lambda n: -n["signal"])

    def _profiles(self) -> list:
        out = run("nmcli", "-t", "-f", "NAME", "connection", "show")
        return [split_terse(line)[0] for line in out.splitlines()]

    def _get(self, profile: str, field: str) -> str:
        return run("nmcli", "-e", "no", "-g", field, "connection", "show", "id", profile).strip()

    def saved_networks(self) -> list:
        found = []
        for name in self._profiles():
            if name.startswith(PREFIX):
                found.append({
                    "ssid": self._get(name, "802-11-wireless.ssid"),
                    "hidden": self._get(name, "802-11-wireless.hidden") == "yes",
                    "priority": int(self._get(name, "connection.autoconnect-priority") or 0),
                })
        return sorted(found, key=lambda n: (-n["priority"], n["ssid"]))

    def save_network(self, ssid: str, password: str, hidden: bool):
        lowest = min([n["priority"] for n in self.saved_networks()] or [500])
        self.forget_network(ssid)
        # autoconnect stays off: the controller decides when to join.
        args = ["nmcli", "connection", "add", "type", "wifi", "con-name", PREFIX + ssid,
                "ifname", "*", "ssid", ssid, "connection.autoconnect", "no",
                "connection.autoconnect-priority", str(max(lowest - 1, -999)),
                "802-11-wireless.hidden", "yes" if hidden else "no",
                "ipv6.method", "auto"]
        if password:
            args += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
        run(*args)

    def forget_network(self, ssid: str):
        if PREFIX + ssid in self._profiles():
            run("nmcli", "connection", "delete", "id", PREFIX + ssid)

    def order_networks(self, ssids: list):
        saved = {n["ssid"] for n in self.saved_networks()}
        for index, ssid in enumerate(s for s in ssids if s in saved):
            run("nmcli", "connection", "modify", "id", PREFIX + ssid,
                "connection.autoconnect-priority", str(500 - index))

    def connect(self, ssid: str) -> bool:
        self._stop_radio()
        ok = bool(run("nmcli", "--wait", "30", "connection", "up", "id", PREFIX + ssid,
                      "ifname", self.wifi_device(), check=False))
        self._configure_sharing()
        return ok

    def _next_hop(self, device: str):
        """The first machine beyond the radio: the gateway, or on a network that leads
        nowhere (another field device's own access point) whoever gave us our address."""
        for family in (4, 6):
            for route in self._uplink(family):
                if route.get("dev") == device and route.get("gateway"):
                    hop = route["gateway"]
                    return hop + "%" + device if hop.startswith("fe80") else hop
        found = re.search(r"dhcp_server_identifier = ([0-9.]+)",
                          run("nmcli", "-g", "DHCP4.OPTION", "device", "show", device,
                              check=False))
        return found.group(1) if found else None

    def link_check(self, thorough: bool = True) -> dict:
        """Does traffic really flow? Joining a network and getting an address does not
        show it. Thorough is a burst of full-size packets; otherwise a quick sign of life."""
        device = self.wifi_device()
        hop = self._next_hop(device)
        sent, received, ms = 200 if thorough else 5, 0, None
        for attempt in range(2 if hop else 0):
            out = run("ping", "-q", "-I", device, "-c", str(sent), "-i", "0.02",
                      "-s", "1400" if thorough else "56", "-W", "1", hop, check=False)
            counted = re.search(r"(\d+) received", out)
            timing = re.search(r"= [\d.]+/([\d.]+)/", out)
            received = int(counted.group(1)) if counted else 0
            ms = float(timing.group(1)) if timing else None
            if received:
                break
            time.sleep(3)  # routes and address resolution can lag behind the join
        ok = received >= (sent * 0.95 if thorough else 1)
        return {"ok": ok, "hop": hop, "sent": sent, "received": received, "ms": ms}

    def client_connected(self) -> bool:
        state = run("nmcli", "-g", "GENERAL.STATE", "device", "show", self.wifi_device(),
                    check=False)
        return state.startswith("100")

    # -- hotspot -------------------------------------------------------

    def _ensure_hotspot(self):
        if HOTSPOT not in self._profiles():
            run("nmcli", "connection", "add", "type", "wifi", "con-name", HOTSPOT,
                "ifname", "*", "ssid", "cosmostro", "connection.autoconnect", "no",
                "802-11-wireless.mode", "ap", "wifi-sec.key-mgmt", "wpa-psk",
                "wifi-sec.proto", "rsn", "wifi-sec.pairwise", "ccmp", "wifi-sec.group", "ccmp",
                "wifi-sec.psk", DEFAULT_HOTSPOT_PASSWORD,
                # No protected management frames, or the Pi offers WPA3, which its radio
                # fails to complete when a Mac chooses it.
                "wifi-sec.pmf", "disable",
                "ipv4.method", "shared", "ipv4.addresses", HOTSPOT_V4,
                "ipv6.method", "manual", "ipv6.addresses", HOTSPOT_V6)

    def set_hotspot_password(self, password: str):
        self._ensure_hotspot()
        run("nmcli", "connection", "modify", "id", HOTSPOT, "wifi-sec.psk", password)

    def _stop_radio(self):
        if HOTSPOT in self._profiles():
            run("nmcli", "connection", "down", "id", HOTSPOT, check=False)

    def start_hotspot(self, ssid: str, radio: str = RADIOS[0][0], security: str = "wpa2"):
        self._ensure_hotspot()
        # DNS that brings phones to the config page when they join. With an uplink only the
        # addresses they test the connection with are taken over, so sharing still works.
        if self._uplink(4) or self._uplink(6):
            # local= stops the real IPv6 address being passed on beside our answer
            lines = [line % host for host in PROBE_HOSTS
                     for line in ("address=/%%s/%s" % PORTAL_ADDRESS, "local=/%s/")]
        else:
            lines = ["address=/#/%s" % PORTAL_ADDRESS]
        os.makedirs(os.path.dirname(CAPTIVE), exist_ok=True)
        with open(CAPTIVE, "w") as f:
            f.write("\n".join(lines) + "\n")
        # What was asked for, then settings known to work, so the Pi stays reachable.
        for wanted, secure in ((radio, security), (RADIOS[0][0], "wpa2"), ("bg:6:auto", "wpa2")):
            band, channel, width = wanted.split(":")
            # WPA2 with protected management frames off: with them on, NetworkManager
            # also advertises WPA3 beside it, which a Mac picks and then cannot complete.
            keys, frames = ("sae", "required") if secure == "wpa3" else ("wpa-psk", "disable")
            run("nmcli", "connection", "modify", "id", HOTSPOT, "802-11-wireless.ssid", ssid,
                "802-11-wireless.band", band, "802-11-wireless.channel", channel,
                "802-11-wireless.channel-width", width,
                "wifi-sec.key-mgmt", keys, "wifi-sec.pmf", frames)
            if run("nmcli", "--wait", "30", "connection", "up", "id", HOTSPOT,
                   "ifname", self.wifi_device(), check=False):
                self._configure_sharing()
                self._catch_portal_traffic()
                return wanted, secure
        raise NetError("The hotspot did not start. Check the Wi-Fi country.")

    def radio_options(self) -> list:
        """The settings this radio and country allow."""
        info = run("iw", "phy", check=False)
        usable = {m.group(1) for line in info.splitlines()
                  if "disabled" not in line and "radar" not in line
                  for m in [re.search(r"MHz \[(\d+)\]", line)] if m}
        return [(value, label) for value, label in RADIOS
                if not usable or value.split(":")[1] in usable]

    def authorized_count(self) -> int:
        """Devices that have got all the way in, password accepted."""
        out = run("iw", "dev", self.wifi_device(), "station", "dump", check=False)
        return len(re.findall(r"authorized:\s+yes", out))

    def _catch_portal_traffic(self):
        """Deliver to ourselves what hotspot clients send to the address our DNS gave."""
        run("nft", "delete", "table", "ip", "cosmostro_portal", check=False)
        run("nft", "add", "table", "ip", "cosmostro_portal")
        run("nft", "add", "chain", "ip", "cosmostro_portal", "pre",
            "{ type nat hook prerouting priority dstnat; }")
        run("nft", "add", "rule", "ip", "cosmostro_portal", "pre", "iifname",
            self.wifi_device(), "ip", "daddr", PORTAL_ADDRESS, "redirect")

    def station_count(self) -> int:
        out = run("iw", "dev", self.wifi_device(), "station", "dump", check=False)
        return sum(line.startswith("Station ") for line in out.splitlines())

    def portal_url(self) -> str:
        return PORTAL_URL

    def client_key(self, address: str) -> str:
        """The device's hardware address, the same whether it speaks IPv4 or IPv6."""
        found = re.search(r"lladdr (\S+)", run("ip", "neigh", "show", address, check=False))
        return found.group(1) if found else address

    # -- SSH -----------------------------------------------------------

    def usb_boost(self):
        """True or False, or None on a board that has no such setting."""
        try:
            with open("/proc/device-tree/model") as f:
                if "Raspberry Pi 5" not in f.read():
                    return None
            return usb_boost_in(BOOT_CONFIG)
        except OSError:
            return None

    def usb_boost_pending(self) -> bool:
        """Changed since the Pi started, so not yet in force."""
        try:
            with open(USB_BOOST_AT_BOOT) as f:
                return (f.read() == "1") != usb_boost_in(BOOT_CONFIG)
        except OSError:
            return False

    def set_usb_boost(self, on: bool):
        try:
            if not os.path.exists(USB_BOOST_AT_BOOT):
                with open(USB_BOOST_AT_BOOT, "w") as f:
                    f.write("1" if usb_boost_in(BOOT_CONFIG) else "0")
            write_usb_boost(BOOT_CONFIG, on)
        except OSError as e:
            log.warning("could not write %s: %s", BOOT_CONFIG, e)
            raise NetError("The boot settings could not be written")

    def set_access(self, entries: list):
        """Who may reach everything but the web page: the firewall, then our own programs."""
        run("nft", access.ruleset(entries))
        with open(indiproxy.ALLOW_FILE + ".new", "w") as f:
            json.dump(entries, f)
        os.chmod(indiproxy.ALLOW_FILE + ".new", 0o644)  # the drivers run as another user
        os.replace(indiproxy.ALLOW_FILE + ".new", indiproxy.ALLOW_FILE)

    def connections(self) -> list:
        return access.connections(run("nft", "-j", "list", "table", "inet", "cosmostro_access",
                                      check=False))

    def ssh_enabled(self) -> bool:
        return run("systemctl", "is-enabled", "ssh", check=False).strip() == "enabled"

    def set_ssh(self, on: bool, password: str = ""):
        """Off on a new appliance. On, it is one account of our own, with the admin password."""
        if not on:
            run("systemctl", "disable", "--now", "ssh", "ssh.socket", check=False)
            run("passwd", "-l", SSH_USER, check=False)
            return
        if not run("id", "-u", SSH_USER, check=False).strip():
            run("useradd", "--create-home", "--shell", "/bin/bash", SSH_USER)
        run("usermod", "-aG", "sudo", SSH_USER)
        self.set_ssh_password(password)
        run("ssh-keygen", "-A")  # an image carries no host keys
        run("systemctl", "enable", "--now", "ssh")

    def set_ssh_password(self, password: str):
        if not run("id", "-u", SSH_USER, check=False).strip():
            return  # SSH was enabled by other means: we have no account to keep in step
        if "\n" in password or "\r" in password:
            raise NetError("That password cannot be used")
        try:  # on standard input: an argument would be visible to every process
            subprocess.run(["chpasswd"], input="%s:%s\n" % (SSH_USER, password), text=True,
                           check=True, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            raise NetError("The SSH password could not be set")

    # -- internet access for attached devices --------------------------

    def grant_internet(self, hardware: str):
        """Let one device's traffic be passed on. Reaching the Pi itself never needs this."""
        self.signed_in[hardware] = time.monotonic() + SIGNED_IN_SECONDS
        self._gate()

    def revoke_internet(self, hardware: str = ""):
        """Forget one device, or all of them."""
        if hardware:
            self.signed_in.pop(hardware, None)
        else:
            self.signed_in.clear()
        self._gate()

    def _gate(self):
        """Refuse to route for devices that have not signed in. One transaction, so there is no
        moment with the door open."""
        served = [device for device, _ in self._served_interfaces()]
        now = time.monotonic()
        self.signed_in = {h: end for h, end in self.signed_in.items() if end > now}
        rules = ["add table inet cosmostro_gate", "delete table inet cosmostro_gate"]
        if served:
            names = ", ".join('"%s"' % d for d in served)
            allowed = "".join("ether saddr %s return\n" % h for h in self.signed_in)
            rules.append("table inet cosmostro_gate {\n"
                         "chain forward {\ntype filter hook forward priority -5; policy accept;\n"
                         "iifname != { %s } return\noifname { %s } return\n%s"
                         "reject with icmpx type admin-prohibited\n}\n}" % (names, names, allowed))
        run("nft", "\n".join(rules))

    # -- IPv6 for attached devices -------------------------------------

    def _uplink(self, family: int) -> list:
        out = run("ip", "-j", "-%d" % family, "route", "show", "default", check=False)
        return json.loads(out or "[]")

    def _served_interfaces(self) -> list:
        served = []
        active = run("nmcli", "-t", "-f", "NAME,DEVICE", "connection", "show", "--active")
        for fields in map(split_terse, active.splitlines()):
            if len(fields) < 2:
                continue
            if fields[0] == HOTSPOT:
                served.append((fields[1], HOTSPOT_V6))
            elif fields[0] == WIRED and self._get(WIRED, "ipv4.method") == "shared":
                served.append((fields[1], WIRED_V6))
        return served

    def _configure_sharing(self):
        """Advertise a private IPv6 prefix and, if there is an uplink, route to it."""
        served = self._served_interfaces()
        self._gate()
        run("nft", "delete", "table", "ip6", "cosmostro", check=False)
        if not served:
            run("systemctl", "stop", "radvd", check=False)
            return
        routes = self._uplink(6)
        uplink = routes[0].get("dev") if routes else None
        if uplink:
            run("sysctl", "-qw", "net.ipv6.conf.all.forwarding=1")
            run("nft", "add", "table", "ip6", "cosmostro")
            run("nft", "add", "chain", "ip6", "cosmostro", "post",
                "{ type nat hook postrouting priority srcnat ; }")
            run("nft", "add", "rule", "ip6", "cosmostro", "post", "ip6", "saddr",
                "fd63:6f73:6d6f::/48", "oifname", uplink, "masquerade")
        with open(RADVD, "w") as f:
            for device, address in served:
                prefix = ipaddress.ip_interface(address).network
                f.write("interface %s {\n  AdvSendAdvert on;\n  AdvDefaultLifetime %d;\n"
                        "  prefix %s { AdvOnLink on; AdvAutonomous on; };\n};\n"
                        % (device, 1800 if uplink and uplink != device else 0, prefix))
        run("systemctl", "restart", "radvd")

    # -- wired ---------------------------------------------------------

    def set_wired(self, method: str, values: dict):
        device = self.wired_device()
        if WIRED not in self._profiles():
            run("nmcli", "connection", "add", "type", "ethernet", "con-name", WIRED,
                "ifname", device, "connection.autoconnect-priority", "100")
        v4 = {"ipv4.method": "auto", "ipv4.addresses": "", "ipv4.gateway": "", "ipv4.dns": ""}
        v6 = {"ipv6.method": "auto", "ipv6.addresses": "", "ipv6.gateway": "", "ipv6.dns": ""}
        if method == "share":
            v4.update({"ipv4.method": "shared", "ipv4.addresses": WIRED_V4})
            v6.update({"ipv6.method": "manual", "ipv6.addresses": WIRED_V6})
        elif method == "static":
            for dns in values["dns"]:
                key = "ipv%d.dns" % ipaddress.ip_address(dns).version
                (v4 if key == "ipv4.dns" else v6)[key] += dns + " "
            if values["address"]:
                v4.update({"ipv4.method": "manual", "ipv4.addresses": values["address"],
                           "ipv4.gateway": values["gateway"]})
            if values["address6"]:
                v6.update({"ipv6.method": "manual", "ipv6.addresses": values["address6"],
                           "ipv6.gateway": values["gateway6"]})
        args = [item for pair in list(v4.items()) + list(v6.items()) for item in pair]
        run("nmcli", "connection", "modify", "id", WIRED, *args)
        run("nmcli", "--wait", "30", "connection", "up", "id", WIRED, check=False)
        self._configure_sharing()

    # -- backup --------------------------------------------------------

    def _secret(self, profile: str) -> str:
        return run("nmcli", "-s", "-e", "no", "-g", "802-11-wireless-security.psk",
                   "connection", "show", "id", profile).strip()

    def export_system(self) -> dict:
        """What this computer holds rather than our settings file, passwords included."""
        profiles = self._profiles()
        wired = None
        if WIRED in profiles:
            v4, v6 = self._get(WIRED, "ipv4.method"), self._get(WIRED, "ipv6.method")
            method = "share" if v4 == "shared" else "static" if "manual" in (v4, v6) else "auto"
            values = {}
            if method == "static":
                for key, field, wanted in (("address", "ipv4.addresses", v4), ("gateway", "ipv4.gateway", v4),
                                           ("address6", "ipv6.addresses", v6), ("gateway6", "ipv6.gateway", v6)):
                    values[key] = self._get(WIRED, field) if wanted == "manual" else ""
                values["dns"] = re.findall(r"[0-9a-fA-F.:]+", self._get(WIRED, "ipv4.dns") + " "
                                           + self._get(WIRED, "ipv6.dns"))
            wired = {"method": method, "values": values}
        settings = self.settings()
        return {"networks": [{"ssid": n["ssid"], "hidden": n["hidden"], "password": self._secret(PREFIX + n["ssid"])}
                             for n in self.saved_networks()],  # most preferred first
                "hotspot_password": self._secret(HOTSPOT) if HOTSPOT in profiles else None,
                "wired": wired, "usb_boost": self.usb_boost(),
                "settings": {k: settings[k] for k in ("hostname", "timezone", "locale", "country")}}

    def import_system(self, system: dict):
        """Put back what export_system took, but for the hotspot password, which is done first."""
        def attempt(work):
            try:
                work()
            except (NetError, OSError, KeyError, ValueError) as e:  # a part is better than nothing
                log.warning("restoring a backup: %s", e)

        for network in self.saved_networks():
            attempt(lambda: self.forget_network(network["ssid"]))
        for network in system["networks"]:  # each saved one comes after those before it
            attempt(lambda: self.save_network(network["ssid"], network["password"],
                                              network.get("hidden") is True))
        current = self.settings()
        for key in ("hostname", "timezone", "locale", "country"):
            value = system["settings"].get(key)
            if value and value != current.get(key):
                attempt(lambda: self.set_setting(key, value))
        if isinstance(system.get("usb_boost"), bool) and self.usb_boost() not in (None, system["usb_boost"]):
            attempt(lambda: self.set_usb_boost(system["usb_boost"]))
        if system.get("wired"):
            attempt(lambda: self.set_wired(system["wired"]["method"], system["wired"]["values"]))

    # -- addresses -----------------------------------------------------

    def _interfaces(self) -> list:
        out = run("ip", "-j", "address", check=False)
        return [i for i in json.loads(out or "[]") if i.get("ifname") != "lo"]

    def addresses(self) -> dict:
        result = {}
        for interface in self._interfaces():
            found = [a for a in interface.get("addr_info", []) if a.get("scope") == "global"]
            found.sort(key=lambda a: a["family"] != "inet6")  # IPv6 first
            if found:
                result[interface["ifname"]] = ["%s/%d" % (a["local"], a["prefixlen"])
                                               for a in found]
        return result

    def local_networks(self) -> list:
        when, networks = self._networks
        if time.monotonic() - when > 10:
            networks = [a for group in self.addresses().values() for a in group]
            if any(i.get("ifname") == "tailscale0" for i in self._interfaces()):
                networks.append("100.64.0.0/10")  # the other members of our Tailscale network
            self._networks = (time.monotonic(), networks)
        return networks

    def connectivity(self) -> list:
        routes = self._uplink(6) + self._uplink(4)
        gateway = next((r for r in routes if r.get("gateway")), None)
        router = bool(gateway and run("ping", "-c1", "-W2", "-I", gateway["dev"],
                                      gateway["gateway"], check=False))
        try:
            socket.getaddrinfo("www.raspberrypi.com", 443)
            dns = True
        except OSError:
            dns = False
        try:
            socket.create_connection(("www.raspberrypi.com", 443), timeout=5).close()
            internet = True
        except OSError:
            internet = False
        return [{"name": "Router answers", "ok": router}, {"name": "DNS works", "ok": dns},
                {"name": "Internet reachable", "ok": internet}]

    # -- device settings -----------------------------------------------

    def hostname(self) -> str:
        return socket.gethostname()

    def settings(self) -> dict:
        locales = []
        if os.path.exists("/usr/share/i18n/SUPPORTED"):
            with open("/usr/share/i18n/SUPPORTED") as f:
                locales = [l.split()[0] for l in f if "UTF-8" in l]
        language = ""
        if os.path.exists("/etc/default/locale"):
            with open("/etc/default/locale") as f:
                language = dict(l.strip().split("=", 1) for l in f if "=" in l).get("LANG", "")
        country = re.search(r"country (\w\w):", run("iw", "reg", "get", check=False))
        return {"hostname": self.hostname(),
                "timezone": run("timedatectl", "show", "-p", "Timezone", "--value",
                                check=False).strip(),
                "timezones": run("timedatectl", "list-timezones", check=False).split(),
                "locale": language, "locales": locales, "countries": countries(),
                "country": country.group(1) if country and country.group(1) != "00" else ""}

    def raspi_config(self) -> bool:
        return shutil.which("raspi-config") is not None

    def set_setting(self, key: str, value: str):
        patterns = {"hostname": r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?",
                    "timezone": r"[A-Za-z][A-Za-z0-9_+/-]*",
                    "locale": r"[a-z]{2,3}_[A-Z]{2}[A-Za-z0-9.@-]*",
                    "country": r"[A-Z]{2}"}
        if not re.fullmatch(patterns[key], value):
            raise NetError("That %s is not valid" % key)
        raspi = self.raspi_config()
        if key == "hostname":
            if raspi:
                run("raspi-config", "nonint", "do_hostname", value)
            else:
                set_hosts_name(HOSTS, value)
            run("hostnamectl", "set-hostname", value)
            run("systemctl", "restart", "avahi-daemon", check=False)
        elif key == "timezone":
            run("timedatectl", "set-timezone", value)
        elif key == "locale" and raspi:
            run("raspi-config", "nonint", "do_change_locale", value, timeout=300)
        elif key == "locale":
            run("sed", "-i", r"s/^# *\(%s \)/\1/" % value.replace(".", r"\."), "/etc/locale.gen")
            run("locale-gen", timeout=300)
            run("update-locale", "LANG=" + value)
        elif raspi:
            run("raspi-config", "nonint", "do_wifi_country", value)
        else:
            run("iw", "reg", "set", value)
            with open(REGDOM, "w") as f:  # and again after a restart
                f.write("options cfg80211 ieee80211_regdom=%s\n" % value)

    def clock_synced(self) -> bool:
        """Is the clock being kept right from the internet?"""
        return run("timedatectl", "show", "-p", "NTPSynchronized", "--value",
                   check=False).strip() == "yes"

    def boot_id(self) -> str:
        """Changes at every power-on."""
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()

    def set_time(self, epoch: float):
        run("date", "-s", "@%.3f" % epoch)
        # The Pi 5's clock chip keeps this without power only if a battery is fitted.
        run("hwclock", "--systohc", check=False)

    def factory_reset(self):
        """Remove every trace of configuration, ours or anyone's. The caller restarts the Pi."""
        def attempt(work):
            try:
                work()
            except (NetError, OSError) as e:  # carry on: a part wipe is worse than one gap
                log.warning("restoring defaults: %s", e)

        for service in SERVICES:  # or they would write their settings back
            run("systemctl", "stop", service, check=False)
        run("systemctl", "disable", "tailscaled", check=False)  # as shipped: installed but off
        self.set_ssh(False)
        run("userdel", "--remove", SSH_USER, check=False)
        for path in WIPE:
            attempt(lambda: shutil.rmtree(path) if os.path.isdir(path) else
                    os.path.exists(path) and os.remove(path))
        # Every Wi-Fi network, however it was added. The hotspot was reset beforehand and stays.
        listed = run("nmcli", "-t", "-f", "NAME,TYPE", "connection", "show", check=False)
        for fields in map(split_terse, listed.splitlines()):
            if len(fields) == 2 and fields[0] != HOTSPOT and (fields[1] == "802-11-wireless"
                                                              or fields[0] == WIRED):
                attempt(lambda: run("nmcli", "connection", "delete", "id", fields[0]))
        run("journalctl", "--rotate", check=False)  # the logs name networks and devices
        run("journalctl", "--vacuum-time=1s", check=False)
        for key, value in FACTORY:
            attempt(lambda: self.set_setting(key, value))

    def reboot(self):
        run("systemctl", "reboot")

    def poweroff(self):
        run("systemctl", "poweroff")
