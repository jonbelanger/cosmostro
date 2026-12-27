"""Time and place for the field, where only the phone knows them.

The phone's browser gives the Pi the time (and, over https, its position). Both are then
written to every connected mount through the standard INDI properties TIME_UTC and
GEOGRAPHIC_COORD, again each time a mount connects.
"""

import datetime
import logging
import re
import threading
import time
from zoneinfo import ZoneInfo

from .netbase import NetError

log = logging.getLogger("cosmostro")

SETTLE = 3.0      # after a mount connects, let its driver read the hand controller first
ANSWER = 15.0     # how long a driver may take to accept or refuse
CLOCK_STEP = 2.0  # a smaller difference from the phone is left alone
MOUNT_DRIFT = 90  # seconds a mount's clock may differ and still count as right
MAX_SITES = 20
BUSY = ("Guiding", "Calibrating", "Paused", "LostLock")

DEGREES = re.compile(
    r"([NSEW])?\s*([+-]?\d+(?:\.\d+)?)\s*[°º]?\s*(?:(\d+(?:\.\d+)?)\s*['′’]\s*)?"
    r"(?:(\d+(?:\.\d+)?)\s*(?:''|\"|″|”)\s*)?([NSEW])?")


def parse_coordinates(text: str) -> tuple:
    """(latitude, longitude east positive) from what map and compass apps let you copy:
    "40.1234, -75.5678", "40.1234° N 75.5678° W" or 40°26'46"N 79°58'56"W."""
    text = text.strip().upper().removeprefix("GEO:").strip("() ")
    before = text[:1] in "NSEW"  # "N 40 W 75" rather than "40 N 75 W"
    pattern = DEGREES.pattern
    pattern = pattern.removesuffix(r"([NSEW])?") if before else pattern.removeprefix(r"([NSEW])?\s*")
    found = list(re.finditer(pattern, text))
    if len(found) != 2 or re.sub(pattern, "", text).strip(" ,;/"):
        raise NetError("Enter latitude then longitude, such as 40.4461, -79.9822")
    values, letters = [], []
    for match in found:
        parts = match.groups()
        letter = parts[0] if before else parts[-1]
        degrees, minutes, seconds = parts[1:4] if before else parts[0:3]
        if float(minutes or 0) >= 60 or float(seconds or 0) >= 60:
            raise NetError("Minutes and seconds must be under 60")
        value = abs(float(degrees)) + float(minutes or 0) / 60 + float(seconds or 0) / 3600
        sign = -1 if degrees.startswith("-") or letter in ("S", "W") else 1
        values.append(sign * value)
        letters.append(letter)
    if letters[0] in ("E", "W") and letters[1] in ("N", "S"):
        values.reverse()
    elif letters[0] in ("E", "W") or letters[1] in ("N", "S"):
        raise NetError("One must be N or S and the other E or W")
    return check_position(*values)


def check_position(latitude: float, longitude: float) -> tuple:
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise NetError("Latitude runs from -90 to 90 and longitude from -180 to 180")
    if latitude == 0 and longitude == 0:
        raise NetError("0, 0 is not a real position here")  # INDI ignores it too
    return round(latitude, 6), round(longitude, 6)


class SkySite:
    def __init__(self, state, backend, devices, guider=None):
        self.state, self.backend, self.devices, self.guider = state, backend, devices, guider
        self.settle = SETTLE
        self.sent = {}  # mount -> what has been written to it on this connection
        self.lock = threading.RLock()
        self._synced = (-100.0, False)
        self.https_port = None

    # -- the Pi's clock -------------------------------------------------

    def _internet_time(self) -> bool:
        when, synced = self._synced
        if time.monotonic() - when > 10:
            synced = self.backend.clock_synced()
            self._synced = (time.monotonic(), synced)
        return synced

    def clock_source(self):
        """Where the time came from, or None if it cannot be trusted since power-on."""
        if self._internet_time():
            return "internet"
        clock = self.state["clock"]
        return "phone" if clock.get("boot") == self.backend.boot_id() else None

    def offset_seconds(self) -> int:
        """Total offset from UTC now, daylight saving included."""
        clock = self.state["clock"]
        try:
            zone = ZoneInfo(clock["zone"])
            return int(datetime.datetime.now(zone).utcoffset().total_seconds())
        except (KeyError, ValueError, OSError):
            if "offset" in clock:
                return clock["offset"] * 60
        time.tzset()
        return time.localtime().tm_gmtoff

    def set_clock(self, epoch: float, zone: str, offset_minutes: int, auto: bool) -> dict:
        """epoch and zone as the phone has them. auto: sent by the page unasked."""
        with self.lock:
            difference = epoch - time.time()
            trusted = self.clock_source()
            clock = dict(self.state["clock"])
            changed = (clock.get("zone"), clock.get("offset")) != (zone, offset_minutes)
            clock.update(zone=zone, offset=offset_minutes)
            stepped = False
            if self._internet_time():
                if abs(difference) > 60:
                    raise NetError("This device and the internet disagree by %d seconds. "
                                   "The internet time is kept." % abs(difference))
            elif abs(difference) > CLOCK_STEP or not auto:
                if auto and trusted and self.guider and self.guider.state in BUSY:
                    return {"set": False, "difference": difference}  # not while guiding
                self.backend.set_time(epoch)
                stepped = abs(difference) > CLOCK_STEP
                clock["boot"] = self.backend.boot_id()
            else:  # already right: now it is known to be
                clock["boot"] = self.backend.boot_id()
            if stepped or changed or not trusted:
                clock["rev"] = clock.get("rev", 0) + 1
            if clock != self.state["clock"]:
                self.state.update(clock=clock)
            if changed and zone:
                try:
                    ZoneInfo(zone)
                    self.backend.set_setting("timezone", zone)
                except (KeyError, ValueError, OSError, NetError) as e:
                    log.warning("time zone %s not set: %s", zone, e)
            return {"set": not self._internet_time(), "difference": difference}

    # -- where we are ---------------------------------------------------

    def place(self):
        """The current site, and whether it was chosen since power-on."""
        site = self.state["site"]
        return dict(site, confirmed=site.get("boot") == self.backend.boot_id()) if site else None

    def set_place(self, latitude: float, longitude: float, elevation: float = 0,
                  name: str = "", source: str = "entered", accuracy: float = None):
        latitude, longitude = check_position(latitude, longitude)
        with self.lock:
            self.state.update(site={
                "lat": latitude, "lon": longitude, "elev": round(elevation), "name": name,
                "source": source, "accuracy": accuracy, "at": int(time.time()),
                "boot": self.backend.boot_id(), "rev": time.time_ns()})

    def confirm_place(self):
        site = self.state["site"]
        if not site:
            raise NetError("No location yet")
        self.set_place(site["lat"], site["lon"], site["elev"], site["name"], site["source"],
                       site["accuracy"])

    def save_site(self, name: str):
        with self.lock:
            site = self.state["site"]
            if not site:
                raise NetError("No location to save yet")
            others = [s for s in self.state["sites"] if s["name"] != name]
            if len(others) >= MAX_SITES:
                raise NetError("That is %d sites already. Delete one first." % MAX_SITES)
            kept = {k: site[k] for k in ("lat", "lon", "elev")}
            self.state.update(sites=sorted(others + [dict(kept, name=name)],
                                           key=lambda s: s["name"].lower()),
                              site=dict(site, name=name))

    def use_site(self, name: str):
        for s in self.state["sites"]:
            if s["name"] == name:
                return self.set_place(s["lat"], s["lon"], s["elev"], name, "saved")
        raise NetError("No such site")

    def delete_site(self, name: str):
        self.state.update(sites=[s for s in self.state["sites"] if s["name"] != name])

    # -- the mount -----------------------------------------------------

    def _mounts(self) -> dict:
        """name -> (when it connected, or None; copies of the properties that matter)."""
        d = self.devices
        found = {}
        with d.lock:
            for name, props in d.devices.items():
                if "EQUATORIAL_EOD_COORD" not in props:  # only a mount has one
                    continue
                found[name] = (d.connected_at.get(name), {
                    key: {"state": p["state"], "perm": p["perm"], "seen": p["seen"],
                          "changed": p["changed"],
                          "values": {e: v["value"] for e, v in p["elements"].items()}}
                    for key, p in props.items()
                    if key in ("TIME_UTC", "GEOGRAPHIC_COORD", "DST_STATE")})
        return found

    def _time_values(self, props: dict) -> tuple:
        """What to write to TIME_UTC, and by how much its UTC is deliberately off."""
        offset = self.offset_seconds() / 3600
        shift = 0
        if "DST_STATE" in props:
            # The Celestron driver truncates part hours and cannot change the hand
            # controller's daylight saving flag. The moment in time must still be right.
            offset = int(offset // 1)
            if props["DST_STATE"]["values"].get("DST_ENABLED") == "On":
                offset, shift = offset - 1, 3600  # the flag adds the hour back
        utc = datetime.datetime.fromtimestamp(round(time.time()) + shift, datetime.timezone.utc)
        return {"UTC": utc.strftime("%Y-%m-%dT%H:%M:%S"), "OFFSET": "%g" % offset}, shift

    def _write(self, name: str, prop: str, values: dict):
        try:
            self.devices.set_property(name, prop, values)
            return True
        except NetError as e:
            log.warning("could not write %s of %s: %s", prop, name, e)
            return False

    def tick(self):
        """Write what is missing to each connected mount."""
        with self.lock:
            trusted = self.clock_source()
            clock_rev = (trusted, self.state["clock"].get("rev", 0))
            place = self.place()
            mounts = self._mounts()
            for name in list(self.sent):
                if name not in mounts or mounts[name][0] != self.sent[name]["since"]:
                    del self.sent[name]
            for name, (since, props) in mounts.items():
                if since is None or time.monotonic() - since < self.settle:
                    continue
                record = self.sent.setdefault(name, {"since": since})
                prop = props.get("TIME_UTC")
                # The daylight flag can arrive late, while the driver is still reading.
                dst = props.get("DST_STATE", {}).get("values", {}).get("DST_ENABLED")
                rev = clock_rev + (dst == "On",)
                if trusted and prop and prop["perm"] != "ro" and record.get("time_rev") != rev:
                    values, shift = self._time_values(props)
                    sent_at = time.monotonic()
                    if self._write(name, "TIME_UTC", values):
                        record.update(time_rev=rev, time_at=sent_at, shift=shift)
                prop = props.get("GEOGRAPHIC_COORD")
                if place and place["confirmed"] and prop and prop["perm"] != "ro" \
                        and record.get("place_rev") != place["rev"]:
                    sent_at = time.monotonic()
                    if self._write(name, "GEOGRAPHIC_COORD", {
                            "LAT": "%.6f" % place["lat"], "LONG": "%.6f" % (place["lon"] % 360),
                            "ELEV": "%d" % place["elev"]}):
                        record.update(place_rev=place["rev"], place_at=sent_at)

    def _time_state(self, prop, record) -> str:
        if not prop:
            return "unsupported"
        if not self.clock_source():
            return "waiting"
        sent_at = record.get("time_at")
        if sent_at is None:
            return "sending"
        answered = prop["seen"] > sent_at
        if not answered:
            return "sending" if time.monotonic() - sent_at < ANSWER else "silent"
        try:
            told = datetime.datetime.fromisoformat(prop["values"]["UTC"][:19]) \
                .replace(tzinfo=datetime.timezone.utc).timestamp()
        except (KeyError, ValueError):
            told = 0
        # When refused, the driver shows what it had: our earlier shifted value, or what
        # it read from the hand controller.
        offsets = {record["shift"], 0} if prop["state"] == "Alert" else {record["shift"]}
        passed = time.monotonic() - prop["changed"] - time.time()
        if any(abs(told - shift + passed) < MOUNT_DRIFT for shift in offsets):
            return "ok"
        return "refused" if prop["state"] == "Alert" else "changed"

    def _place_state(self, prop, record, place) -> str:
        if not prop:
            return "unsupported"
        if not place or not place["confirmed"]:
            return "waiting"
        sent_at = record.get("place_at")
        if sent_at is None:
            return "sending"
        if prop["seen"] <= sent_at:
            return "sending" if time.monotonic() - sent_at < ANSWER else "silent"
        try:
            lat, lon = float(prop["values"]["LAT"]), float(prop["values"]["LONG"])
        except (KeyError, ValueError):
            return "changed"
        same = abs(lat - place["lat"]) < 0.02 and \
            abs((lon - place["lon"] + 180) % 360 - 180) < 0.02
        if same and prop["state"] != "Alert":
            record["accepted"] = place["rev"]
        if same and record.get("accepted") == place["rev"]:
            return "ok"
        return "refused" if prop["state"] == "Alert" else "changed"

    def mount_reading(self):
        """The first connected mount's own time and position, for the top of the page.

        INDI reports a mount's time when it is set or read, not as it ticks: it is counted
        forward from then. None without a mount."""
        with self.lock:
            for name, (since, props) in sorted(self._mounts().items()):
                if since is None:
                    continue
                found = {"name": name, "time": None, "offset": self.offset_seconds(), "lat": None, "lon": None}
                clock = props.get("TIME_UTC")
                record = self.sent.get(name, {})
                try:
                    told = datetime.datetime.fromisoformat(clock["values"]["UTC"][:19]) \
                        .replace(tzinfo=datetime.timezone.utc).timestamp()
                    shift = record.get("shift", 0) if record.get("since") == since else 0
                    found["time"] = told - shift + (time.monotonic() - clock["changed"])
                except (KeyError, TypeError, ValueError):
                    pass  # it has not said
                try:
                    values = props["GEOGRAPHIC_COORD"]["values"]
                    lat, lon = float(values["LAT"]), (float(values["LONG"]) + 180) % 360 - 180
                    if (lat, float(values["LONG"])) != (0, 0):
                        found.update(lat=round(lat, 4), lon=round(lon, 4))
                except (KeyError, ValueError):
                    pass
                return found
            return None

    def resend(self):
        with self.lock:
            self.sent.clear()
        self.tick()

    def summary(self) -> dict:
        with self.lock:
            source, place = self.clock_source(), self.place()
            mounts = []
            for name, (since, props) in self._mounts().items():
                record = self.sent.get(name, {})
                if record.get("since") != since:
                    record = {}
                mounts.append({
                    "name": name, "connected": since is not None,
                    "time": self._time_state(props.get("TIME_UTC"), record) if since else None,
                    "place": self._place_state(props.get("GEOGRAPHIC_COORD"), record, place)
                    if since else None})
            return {"clock": {"source": source, "now": time.time(),
                              "zone": self.state["clock"].get("zone", "")},
                    "place": place, "sites": self.state["sites"], "mounts": mounts,
                    "https_port": self.https_port}

    def run(self, stop: threading.Event):
        while not stop.wait(1):
            try:
                self.tick()
            except Exception:
                log.exception("could not update the mount")
