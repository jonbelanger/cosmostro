"""Simulated backend, for trying the appliance on a computer and for tests."""

from zoneinfo import available_timezones

from .netbase import HOTSPOT_V4, HOTSPOT_V6, PORTAL_URL, RADIOS, countries


class FakeBackend:
    def __init__(self):
        # ssid -> password of the networks "in range"
        self.air = {"HomeWiFi": "password123", "Observatory": ""}
        self.saved = {}  # ssid -> {password, hidden}, in priority order
        self.active = None  # ("hotspot"|"client", ssid)
        self.stations = 0
        self.dead = set()  # networks that can be joined but carry no traffic
        self.log = []
        self.hotspot_password = "cosmostro"
        self.values = {"hostname": "cosmostro", "timezone": "Etc/UTC",
                       "locale": "en_US.UTF-8", "country": "US"}

    def scan(self):
        return [{"ssid": s, "signal": 70, "secured": bool(p)} for s, p in self.air.items()]

    def saved_networks(self):
        return [{"ssid": s, "hidden": n["hidden"]} for s, n in self.saved.items()]

    def save_network(self, ssid, password, hidden):
        self.saved[ssid] = {"password": password, "hidden": hidden}

    def forget_network(self, ssid):
        self.saved.pop(ssid, None)

    def order_networks(self, ssids):
        first = [s for s in ssids if s in self.saved]
        rest = [s for s in self.saved if s not in first]
        self.saved = {s: self.saved[s] for s in first + rest}

    def connect(self, ssid):
        self.log.append(("connect", ssid))
        ok = self.air.get(ssid) == self.saved[ssid]["password"]
        self.active = ("client", ssid) if ok else None
        return ok

    def link_check(self, thorough=True):
        sent = 200 if thorough else 5
        ok = bool(self.active) and self.active[1] not in self.dead
        return {"ok": ok, "hop": "192.168.1.1", "sent": sent,
                "received": sent if ok else 0, "ms": 2.0 if ok else None}

    def client_connected(self):
        return bool(self.active and self.active[0] == "client" and self.active[1] in self.air)

    ssh = False

    boost = False
    wifi = True

    def has_wifi(self):
        return self.wifi
    access = None

    def set_access(self, entries):
        self.access = entries

    def connections(self):
        return [{"address": "192.168.4.20", "port": 7624, "blocked": False, "ago": 12},
                {"address": "192.168.4.20", "port": 443, "blocked": False, "ago": 40},
                {"address": "203.0.113.50", "port": 22, "blocked": True, "ago": 300}]

    def usb_boost(self):
        return self.boost

    def usb_boost_pending(self):
        return self.boost  # it was off when this started

    def set_usb_boost(self, on):
        self.boost = on
        self.log.append(("usb boost", on))

    def ssh_enabled(self):
        return self.ssh

    def set_ssh(self, on, password=""):
        self.ssh = on
        self.log.append(("ssh", on, password))

    def set_ssh_password(self, password):
        self.log.append(("ssh password", password))

    def grant_internet(self, hardware):
        self.log.append(("internet", hardware))

    def revoke_internet(self, hardware=""):
        self.log.append(("no internet", hardware))

    def start_hotspot(self, ssid, radio=RADIOS[0][0], security="wpa2"):
        self.log.append(("hotspot", ssid))
        self.active = ("hotspot", ssid)
        self.radio, self.security = radio, security
        return radio, security

    def radio_options(self):
        return RADIOS

    def authorized_count(self):
        return self.stations

    def set_hotspot_password(self, password):
        self.hotspot_password = password

    def station_count(self):
        return self.stations

    def client_key(self, address):
        return address

    def portal_url(self):
        return PORTAL_URL

    def addresses(self):
        if self.active and self.active[0] == "client":
            return {"wlan0": ["fd00::42/64", "192.168.1.42/24"]}
        return {"wlan0": [HOTSPOT_V6, HOTSPOT_V4]}

    def local_networks(self):
        return [a for group in self.addresses().values() for a in group]

    wired = None

    def set_wired(self, method, values):
        self.wired = {"method": method, "values": values}
        self.log.append(("wired", method, values))

    def export_system(self):
        return {"networks": [{"ssid": s, "password": n["password"], "hidden": n["hidden"]}
                             for s, n in self.saved.items()],
                "hotspot_password": self.hotspot_password, "wired": self.wired, "usb_boost": self.boost,
                "settings": dict(self.values)}

    def import_system(self, system):
        self.saved = {n["ssid"]: {"password": n["password"], "hidden": n["hidden"]} for n in system["networks"]}
        self.values.update(system["settings"])
        if system["wired"]:
            self.set_wired(system["wired"]["method"], system["wired"]["values"])
        if system["usb_boost"] is not None and self.boost is not None:
            self.boost = system["usb_boost"]

    def connectivity(self):
        return [{"name": "Router answers", "ok": True}, {"name": "DNS works", "ok": True},
                {"name": "Internet reachable", "ok": False}]

    def hostname(self):
        return self.values["hostname"]

    def settings(self):
        return dict(self.values, timezones=sorted(available_timezones()), countries=countries(),
                    locales=["de_DE.UTF-8", "en_GB.UTF-8", "en_US.UTF-8", "es_ES.UTF-8",
                             "fr_FR.UTF-8"])

    def set_setting(self, key, value):
        self.values[key] = value

    synced = False
    boot = "boot-1"

    def clock_synced(self):
        return self.synced

    def boot_id(self):
        return self.boot

    def set_time(self, epoch):
        self.log.append(("time", epoch))

    def factory_reset(self):
        self.saved.clear()
        self.log.append(("factory_reset",))

    def reboot(self):
        self.log.append(("reboot",))

    def poweroff(self):
        self.log.append(("poweroff",))


def fake_usb() -> list:
    """Made-up sockets for --simulate, so the USB panel has something to show."""
    def socket_(kind, n, *power):
        return {"kind": kind, "port": "%s (%d)" % (kind, n), "ids": ["1-%d" % n] if power else [],
                "devices": [name for _, name, _ in power], "drive": False, "overcurrent": 0,
                "power": [{"id": i, "name": name, "ma": ma} for i, name, ma in power]}

    return [socket_("USB 3", 1, ("03c3:294a", "ASI294MC Pro", 500)),
            socket_("USB 3", 2, ("03c3:120c", "ASI120MM Mini", 500)),
            socket_("USB 2", 1, ("067b:2303", "Mount serial cable", 100)),
            socket_("USB 2", 2, ("03c3:1f10", "ZWO EAF", 100))]


def fake_usb_supply(boost: bool = False, board: str = "pi5") -> dict:
    """A supply not detected as 5 A, so that going over budget can be seen."""
    if board != "pi5":
        return {"limit_ma": 1200 if board == "pi4" else None, "volts": None}
    return {"limit_ma": 1600 if boost else 600, "volts": 5.08}
