"""Is the Pi itself in trouble, and what is plugged into it? For the top of the page."""

import glob
import os
import shutil
import subprocess
import time

GB = 1024 ** 3


def read_throttled():
    """The firmware's flags, or None where there are none (not a Pi)."""
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5).stdout
        return int(out.strip().split("=")[1], 16)
    except (OSError, subprocess.TimeoutExpired, IndexError, ValueError):
        return None


def read_temperature():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read()) / 1000
    except (OSError, ValueError):
        return None


def read_free():
    return shutil.disk_usage("/").free


def _line(path: str) -> str:
    try:
        with open(path) as f:
            return f.read().strip("\0\n ")
    except OSError:
        return ""


def read_links(sys="/sys") -> dict:
    """Which network interfaces have a link: a cable plugged in, or Wi-Fi up."""
    return {name: _line(f"{sys}/class/net/{name}/carrier") == "1"
            for name in ("wlan0", "eth0") if os.path.isdir(f"{sys}/class/net/{name}")}


def read_usb_supply() -> dict:
    """What the Pi 5 gives all its USB sockets together, and the voltage coming into the Pi.
    None where it cannot be told. No Pi measures the current or voltage of a single socket."""
    def ask(*args):
        try:
            return subprocess.run(["vcgencmd", *args], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""

    high = ask("get_config", "usb_max_current_enable").partition("=")[2]
    try:  # "EXT5V_V volt(24)=5.13000000V"
        volts = float(ask("pmic_read_adc", "EXT5V_V").split("=")[1].rstrip("V"))
    except (IndexError, ValueError):
        volts = None
    return {"limit_ma": {"0": 600, "1": 1600}.get(high), "volts": volts}


def usb_power(devices: str, sides: list) -> list:
    """What draws on the Pi through one socket: {id, name, ma}, ma being the most the device
    says it will take. What hangs off a hub with a supply of its own does not count."""
    def self_powered_hub(device):
        try:
            return (_line(f"{devices}/{device}/bDeviceClass") == "09"
                    and int(_line(f"{devices}/{device}/bmAttributes"), 16) & 0x40 != 0)
        except ValueError:
            return False

    others, hubs = [], []
    for side in sides:  # a blue socket's two speeds
        hubs.append([])
        for device in side:
            parts = device.split(".")
            if any(self_powered_hub(".".join(parts[:n])) for n in range(1, len(parts))):
                continue
            path = f"{devices}/{device}"
            ident = "%s:%s" % (_line(f"{path}/idVendor"), _line(f"{path}/idProduct"))
            declared = _line(f"{path}/bMaxPower").removesuffix("mA")
            found = {"id": ident, "name": _line(f"{path}/product") or ident,
                     "ma": int(declared) if declared.isdigit() else 0}
            (hubs[-1] if _line(f"{path}/bDeviceClass") == "09" else others).append(found)
    # A USB 3 hub shows up once on each side but is fed once.
    return others + max(hubs, key=lambda found: sum(d["ma"] for d in found), default=[])


def read_usb(sys="/sys") -> list:
    """The four sockets of a Pi 5, and what is in each. A blue one is a port of two buses at
    once, its USB 2 and its USB 3, which the kernel pairs as "peer". Other boards: none."""
    if "Raspberry Pi 5" not in _line(f"{sys}/firmware/devicetree/base/model"):
        return []
    devices = f"{sys}/bus/usb/devices"

    def below(port):  # "3-1": that device and whatever hangs off it
        found = [port] + sorted(os.path.basename(p) for p in glob.glob(f"{devices}/{port}.*") if ":" not in p)
        return [d for d in found if os.path.exists(f"{devices}/{d}/idVendor")]

    def plugged(port):  # their names, hubs left out
        return [_line(f"{devices}/{d}/product") or "%s:%s" % (_line(f"{devices}/{d}/idVendor"),
                                                              _line(f"{devices}/{d}/idProduct"))
                for d in below(port) if _line(f"{devices}/{d}/bDeviceClass") != "09"]

    def drive(port):  # a disk or card reader: the Pi may be running from it
        return any(_line(f"{path}/bInterfaceClass") == "08"
                   for d in below(port) for path in glob.glob(f"{devices}/{d}/{d}:*"))

    sockets, counted = [], {}
    for root in sorted(glob.glob(f"{devices}/usb*")):
        bus = os.path.basename(root)[3:]
        if _line(f"{root}/speed") != "480":
            continue  # the USB 3 side is reached through its peer
        for port in sorted(glob.glob(f"{devices}/{bus}-0:1.0/usb{bus}-port*")):
            number = port.rsplit("port", 1)[1]
            ids = [f"{bus}-{number}"]
            found = plugged(ids[0])
            ports = [port]
            kind = "USB 2"
            if os.path.exists(f"{port}/peer"):
                kind = "USB 3"
                other = os.path.basename(os.path.realpath(f"{port}/peer"))  # usb4-port1
                other_bus, other_number = other[3:].split("-port")
                ids.insert(0, f"{other_bus}-{other_number}")
                found = plugged(ids[0]) + found
                ports.append(os.path.realpath(f"{port}/peer"))
            tripped = [_line(f"{p}/over_current_count") for p in ports]
            counted[kind] = counted.get(kind, 0) + 1
            sockets.append({"kind": kind, "port": "%s (%d)" % (kind, counted[kind]), "devices": found,
                            "ids": [i for i in ids if below(i)], "drive": any(drive(i) for i in ids),
                            "power": usb_power(devices, [below(i) for i in ids]),
                            "overcurrent": max((int(n) for n in tripped if n.isdigit()), default=0)})
    return sorted(sockets, key=lambda s: (s["kind"] != "USB 3", s["port"]))


def reset_usb(ids: list, sys="/sys", wait: float = 2):
    """Switch a socket's hub ports off and on: what is in it is found again, as if it had
    been unplugged. A blue socket has two ports, one for each speed."""
    def switch(device, value):  # "3-1": port 1 of bus 3's own hub
        bus, port = device.split("-")
        with open(f"{sys}/bus/usb/devices/{bus}-0:1.0/usb{bus}-port{port}/disable", "w") as f:
            f.write(value)

    off = []
    try:
        for device in ids:
            switch(device, "1")
            off.append(device)
        time.sleep(wait)
    finally:  # whatever happens, do not leave one off
        for device in off:
            switch(device, "0")


class Health:
    def __init__(self, throttled=read_throttled, temperature=read_temperature, free=read_free,
                 links=read_links, usb=read_usb, supply=read_usb_supply):
        self._supply, self._supply_found, self._supply_at = supply, {}, float("-inf")
        self.throttled, self.temperature, self.free = throttled, temperature, free
        self.links, self.usb = links, usb
        self._found, self._at = [], float("-inf")

    def supply(self) -> dict:
        if time.monotonic() - self._supply_at >= 5:
            self._supply_found, self._supply_at = self._supply(), time.monotonic()
        return self._supply_found

    def report(self) -> list:
        """One {id, level, text} for each thing that can be told. level: ok, wait or bad."""
        if time.monotonic() - self._at < 5:
            return self._found
        found = []
        flags = self.throttled()
        if flags is not None:
            if flags & 0x1:
                found.append(("power", "bad", "Power supply too weak" +
                              (": the Pi has slowed down" if flags & 0x4 else "")))
            elif flags & 0x10000:
                found.append(("power", "wait", "Power dipped since start"))
            else:
                found.append(("power", "ok", "Power"))
        heat = self.temperature()
        if heat is not None:
            level = "bad" if heat >= 80 else "wait" if heat >= 70 else "ok"
            found.append(("heat", level, "%.0f °C%s" % (heat, "" if level == "ok" else
                                                        " and too hot" if level == "bad" else " and warm")))
        free = self.free()
        level = "bad" if free < GB else "wait" if free < 3 * GB else "ok"
        found.append(("disk", level, "%.0f GB free" % (free / GB) if level == "ok" else
                      "Card nearly full: %.1f GB free" % (free / GB)))
        for name, up in self.links().items():
            label = {"wlan0": ("Wi-Fi", "Wi-Fi off"), "eth0": ("Cable", "No cable")}[name]
            found.append((name, "ok" if up else "off", label[0 if up else 1]))
        self._found = [{"id": i, "level": level, "text": text} for i, level, text in found]
        self._at = time.monotonic()
        return self._found
