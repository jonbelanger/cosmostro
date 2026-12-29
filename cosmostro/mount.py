"""The Mount tab: park, unpark, emergency stop, meridian flip, and parking by itself.

Park and flip are on the Mount tab. Everything goes through the standard INDI telescope properties. The appliance parks on its own,
with no phone or laptop connected, when a German equatorial mount tracks too far past the
meridian without having flipped, or at a time chosen on the page. Not while a program on another
computer is connected: the mount is then that program's to look after.
"""

import logging
import threading
import time

from .netbase import NetError

log = logging.getLogger("cosmostro")

COORD, PARK, ABORT = "EQUATORIAL_EOD_COORD", "TELESCOPE_PARK", "TELESCOPE_ABORT_MOTION"
TRACK, PIER, ON_SET = "TELESCOPE_TRACK_STATE", "TELESCOPE_PIER_SIDE", "ON_COORD_SET"
DEFAULT_GUARD = {"limit_on": True, "limit_deg": 5, "at_on": False, "at": None}
MAX_LIMIT = 45          # degrees past the meridian
PARK_TAKES = 20         # seconds a driver has to start parking
RETRY = 60              # before acting again on the same mount
LATE = 3600             # a chosen time this long gone is dropped, not acted on
SLEW_TIMEOUT = 300
CLIENT_GRACE = 60       # a program not seen for this long is gone; some connect only now and then
GUIDING = ("Guiding", "LostLock", "Paused")


def hour_angle(ra_hours: float, longitude: float, epoch: float) -> float:
    """Degrees past the meridian, -180 to 180: negative before it. longitude is east positive."""
    days = epoch / 86400.0 + 2440587.5 - 2451545.0
    sidereal = 280.46061837 + 360.98564736629 * days
    return (sidereal + longitude - ra_hours * 15 + 180) % 360 - 180


class MountControl:
    def __init__(self, state, devices, site, guider=None, clock=time.time, clients=lambda: []):
        """clients returns the addresses of other computers connected to the unit now."""
        self.state, self.devices, self.site, self.guider = state, devices, site, guider
        self.clock = clock
        self.lock = threading.RLock()
        self.generation = 0  # goes up with every Stop or Park, which ends a flip in progress
        self.flipping = ""   # the mount a meridian flip is under way on
        self.watch = {}      # mount -> what was last seen, and what we did about it
        self.events = []     # newest last
        self.park_takes, self.retry = PARK_TAKES, RETRY
        self.clients, self.client_grace = clients, CLIENT_GRACE
        self.seen_clients, self.seen_at = [], 0.0
        self.held_time = None  # a chosen park time that found a program connected
        self.lost = lambda name: None  # told when a mount that was connected no longer is

    # -- what the mounts say --------------------------------------------

    def mounts(self) -> dict:
        """Connected mounts, name -> properties as {name: (state, {element: value}, perm)}."""
        d = self.devices
        with d.lock:
            return {name: {key: (p["state"], {e: v["value"] for e, v in p["elements"].items()}, p["perm"])
                           for key, p in props.items()}
                    for name, props in sorted(d.devices.items())
                    if COORD in props and name in d.connected_at}

    @staticmethod
    def on(props: dict, prop: str, element: str) -> bool:
        return props.get(prop, ("", {}, ""))[1].get(element) == "On"

    def longitude(self, props: dict):
        place = self.site.place()
        if place and place["confirmed"]:
            return place["lon"]
        values = props.get("GEOGRAPHIC_COORD", ("", {}, ""))[1]
        try:
            lat, lon = float(values["LAT"]), float(values["LONG"])
        except (KeyError, ValueError):
            return None
        return None if (lat, lon) == (0, 0) else (lon + 180) % 360 - 180

    def reading(self, props: dict) -> dict:
        state, values, _ = props[COORD]
        longitude = self.longitude(props)
        angle = None
        if longitude is not None and self.site.clock_source():
            try:
                angle = hour_angle(float(values["RA"]), longitude, self.clock())
            except (KeyError, ValueError):
                pass
        parked = self.on(props, PARK, "PARK")
        parking = parked and props[PARK][0] == "Busy"
        unparking = self.on(props, PARK, "UNPARK") and props[PARK][0] == "Busy"
        return {"parked": parked and not parking, "parking": parking, "unparking": unparking,
                "slewing": state == "Busy",
                # A driver with no tracking switch is taken to be tracking unless parked.
                "tracking": self.on(props, TRACK, "TRACK_ON") if TRACK in props else not parked,
                # East is the side a mount looks west from: right for a target past the meridian.
                "pier": "east" if self.on(props, PIER, "PIER_EAST")
                else "west" if self.on(props, PIER, "PIER_WEST") else None,
                "hour_angle": angle, "can_park": PARK in props, "can_abort": ABORT in props}

    def connected_programs(self) -> list:
        """Addresses of the programs connected now or a moment ago."""
        found = self.clients()
        with self.lock:
            if found:
                self.seen_clients, self.seen_at = found, time.monotonic()
            elif time.monotonic() - self.seen_at >= self.client_grace:
                self.seen_clients = []
            return list(self.seen_clients)

    # -- what we tell it ------------------------------------------------

    def note(self, text: str, bad: bool = False):
        log.log(logging.WARNING if bad else logging.INFO, "mount: %s", text)
        with self.lock:
            self.events = (self.events + [{"time": self.clock(), "text": text, "bad": bad}])[-20:]
        if self.guider:
            self.guider.note(text, "warn" if bad else "info")

    def _send(self, name: str, prop: str, values: dict) -> bool:
        try:
            self.devices.set_property(name, prop, values)
            return True
        except NetError as e:
            log.warning("could not write %s of %s: %s", prop, name, e)
            return False

    def _stop_guiding(self):
        """In the background: the mount must not wait for PHD2 to answer."""
        guider = self.guider
        if not guider or guider.state == "Stopped":
            return

        def stop():
            try:
                guider.action("stop")
            except NetError as e:
                log.warning("could not stop PHD2: %s", e)
        threading.Thread(target=stop, daemon=True).start()

    def _one(self, name: str) -> tuple:
        mounts = self.mounts()
        if not mounts:
            raise NetError("No mount is connected. Connect it on the Devices tab.")
        name = name or next(iter(mounts))
        if name not in mounts:
            raise NetError("%s is not connected" % name)
        return name, mounts[name]

    def _halt(self, name: str, props: dict) -> bool:
        """Stop all motion, tracking included. False if the driver offers no way to."""
        done = ABORT in props and self._send(name, ABORT, {"ABORT": "On"})
        if TRACK in props:
            done = self._send(name, TRACK, {"TRACK_OFF": "On"}) or done
        return bool(done)

    def stop(self):
        """Emergency stop: every connected mount, and the guiding that would move it."""
        with self.lock:
            self.generation += 1
            mounts = self.mounts()
            failed = [name for name, props in mounts.items() if not self._halt(name, props)]
        self._stop_guiding()
        if not mounts:
            raise NetError("No mount is connected, so nothing could be told to stop. Cut its power.")
        if failed:
            self.note("Could not stop %s: cut its power" % ", ".join(failed), True)
            raise NetError("Could not stop %s. Cut its power." % ", ".join(failed))
        self.note("Emergency stop: %s told to stop moving and tracking" % ", ".join(mounts))

    def park(self, name: str = ""):
        name, props = self._one(name)
        if PARK not in props:
            raise NetError("%s's driver cannot park it" % name)
        with self.lock:
            self.generation += 1
            self._stop_guiding()
            if not self._send(name, PARK, {"PARK": "On"}):
                raise NetError("%s did not take the park command" % name)
        self.note("Parking %s" % name)

    def unpark(self, name: str = ""):
        name, props = self._one(name)
        if PARK not in props:
            raise NetError("%s's driver cannot park it" % name)
        if not self._send(name, PARK, {"UNPARK": "On"}):
            raise NetError("%s did not take the unpark command" % name)
        self.note("Unparking %s" % name)

    # -- meridian flip ---------------------------------------------------

    def flip(self, name: str = ""):
        """Send the mount to where it already points, so that it goes round to the other side."""
        name, props = self._one(name)
        seen = self.reading(props)
        if self.flipping:
            raise NetError("A meridian flip is already under way")
        if seen["parked"] or seen["parking"]:
            raise NetError("%s is parked" % name)
        if seen["slewing"]:
            raise NetError("%s is slewing. Wait for it to arrive." % name)
        if seen["hour_angle"] is None:
            raise NetError("Set the time and location first")
        if seen["hour_angle"] <= 0:
            raise NetError("Not past the meridian yet: %d minutes to go. It would not flip."
                           % round(-seen["hour_angle"] * 4 + 0.5))
        if seen["pier"] == "east":
            raise NetError("The mount is already on the correct side")
        if props.get(COORD, ("", {}, "ro"))[2] == "ro":
            raise NetError("%s's driver cannot slew" % name)
        with self.lock:
            self.flipping, generation = name, self.generation
        threading.Thread(target=self._flip, args=(name, generation), daemon=True).start()

    def _wait(self, test, seconds: float, generation: int) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.generation != generation:
                raise NetError("stopped")
            if test():
                return True
            time.sleep(0.2)
        return False

    def _goto(self, name: str, target: dict, generation: int, mode: str = "TRACK",
              seconds: float = SLEW_TIMEOUT):
        """Send coordinates, to be slewed to or synced on, and wait until the mount is done."""
        with self.lock:  # Stop cannot slip in between the check and the slew
            if self.generation != generation:
                raise NetError("stopped")
            _, props = self._one(name)
            if ON_SET in props:
                self._send(name, ON_SET, {mode: "On"})
            before = self.devices.devices[name][COORD]["seen"]
            if not self._send(name, COORD, target):
                raise NetError("the mount did not take the command")

        def arrived():
            with self.devices.lock:
                found = self.devices.devices.get(name, {}).get(COORD)
                if not found or found["seen"] <= before:
                    return False
                if found["state"] == "Alert":
                    raise NetError("the mount refused")
                return found["state"] != "Busy"
        time.sleep(1)  # for the driver to say it is on its way
        if not self._wait(arrived, seconds, generation):
            raise NetError("the mount did not finish")

    def slew(self, name: str, ra: float, dec: float, generation: int):
        """Go to RA (hours) and Dec of the date, and track there."""
        self._goto(name, {"RA": "%.7f" % ra, "DEC": "%.6f" % dec}, generation)

    def sync(self, name: str, ra: float, dec: float, generation: int):
        """Tell the mount it is pointing at RA (hours) and Dec of the date."""
        _, props = self._one(name)
        if "SYNC" not in props.get(ON_SET, ("", {}, ""))[1]:
            raise NetError("%s's driver cannot sync (a Celestron hand controller needs version 4.10)" % name)
        self._send(name, ON_SET, {"SYNC": "On"})
        try:  # never send coordinates until the mount has said they will not be slewed to
            if not self._wait(lambda: self.on(self.mounts().get(name, {}), ON_SET, "SYNC"), 10, generation):
                raise NetError("%s did not switch to sync, so nothing was sent" % name)
            self._goto(name, {"RA": "%.7f" % ra, "DEC": "%.6f" % dec}, generation, "SYNC", 30)
        finally:
            self._send(name, ON_SET, {"TRACK": "On"})

    def _flip(self, name: str, generation: int):
        guider = self.guider
        try:
            guiding = bool(guider) and guider.state in GUIDING
            if guider and guider.state != "Stopped":
                guider.action("stop")
                if not self._wait(lambda: guider.state == "Stopped", 90, generation):
                    raise NetError("PHD2 did not stop, so the mount was not moved")
            _, props = self._one(name)
            target = {k: props[COORD][1][k] for k in ("RA", "DEC")}
            self.note("Meridian flip: slewing %s" % name)
            self._goto(name, target, generation)
            after = self.reading(self.mounts()[name])
            if after["pier"] == "west":
                raise NetError("the mount slewed but stayed on the same side")
            self.watch.setdefault(name, {})["crossed"] = False
            self.note("Meridian flip done" + ("" if after["pier"] else
                                              ". This mount does not say which side it is on: check it."))
            if guiding:
                self._guide_again(after["pier"] is None, generation)
        except (NetError, KeyError) as e:
            if str(e) != "stopped":
                self.note("Meridian flip failed: %s" % e, True)
        finally:
            self.flipping = ""

    def _guide_again(self, turn_calibration: bool, generation: int):
        guider = self.guider
        # Told the side of the pier, PHD2 turns the calibration round itself.
        if turn_calibration:
            guider.action("flip_calibration")
        frames = guider.frames
        guider.action("loop")
        if not self._wait(lambda: guider.frames > frames, 90, generation):
            raise NetError("flipped, but the guide camera sent no frame")
        guider.action("auto_star")
        with self.lock:
            if self.generation != generation:
                raise NetError("stopped")
        guider.action("guide")
        self.note("Guiding again")

    # -- parking by itself ------------------------------------------------

    def guard(self) -> dict:
        return dict(DEFAULT_GUARD, **self.state["mount_guard"])

    def set_guard(self, changes: dict):
        with self.lock:
            guard = self.guard()
            if "limit_on" in changes:
                guard["limit_on"] = changes["limit_on"] is True
            if "limit_deg" in changes:
                value = changes["limit_deg"]
                if isinstance(value, bool) or not isinstance(value, (int, float)) \
                        or not 0 <= value <= MAX_LIMIT:
                    raise NetError("The limit is 0 to %d degrees past the meridian" % MAX_LIMIT)
                guard["limit_deg"] = value
            if "at_on" in changes:
                guard["at_on"] = changes["at_on"] is True
                if not guard["at_on"]:
                    guard["at"] = None
            if changes.get("at") is not None:
                at = changes["at"]
                if isinstance(at, bool) or not isinstance(at, (int, float)):
                    raise NetError("That is not a time")
                if not self.site.clock_source():
                    raise NetError("Set the time first")
                if not -60 < at - self.clock() <= 86400 + 60:
                    raise NetError("Choose a time within the next 24 hours")
                guard.update(at=at, at_on=True)
            self.state.update(mount_guard=guard)

    def blocked(self):
        """Why the meridian limit cannot be watched now, or None."""
        if not self.site.clock_source():
            return "the time is not set"
        mounts = self.mounts()
        if not mounts:
            return "no mount is connected"
        if any(self.longitude(props) is None for props in mounts.values()):
            return "the location is not set"
        return None

    def _park_alone(self, name: str, props: dict, why: str):
        """Park with nobody watching: if the mount will not, at least stop it."""
        record = self.watch.setdefault(name, {})
        record["acted"] = time.monotonic()
        with self.lock:
            self.generation += 1
        self._stop_guiding()
        if PARK in props and self._send(name, PARK, {"PARK": "On"}):
            record["parking"] = time.monotonic()
            self.note("%s: parking %s" % (why, name), True)
        elif self._halt(name, props):
            self.note("%s: %s cannot park, so tracking was stopped" % (why, name), True)
        else:
            self.note("%s: could not park or stop %s. Check the mount now." % (why, name), True)

    def tick(self):
        now = self.clock()
        mounts = self.mounts()
        guard = self.guard()
        held = self.connected_programs()
        for name in list(self.watch):
            if name not in mounts:
                del self.watch[name]
                self.lost(name)
        for name, props in mounts.items():
            seen = self.reading(props)
            record = self.watch.setdefault(name, {})
            since = record.get("parking")
            if since:
                if seen["parked"]:
                    del record["parking"]
                    self.note("%s is parked" % name)
                elif not seen["parking"] and (props[PARK][0] == "Alert"
                                              or time.monotonic() - since > self.park_takes):
                    del record["parking"]
                    self._halt(name, props)
                    self.note("%s did not park, so it was told to stop. Check the mount now." % name, True)

            angle, before = seen["hour_angle"], record.get("angle")
            record["angle"] = None if seen["slewing"] else angle
            # Without a pier side, only a crossing seen while tracking shows it has not flipped.
            if seen["slewing"] or angle is None or angle < 0:
                record["crossed"] = False
            elif before is not None and before < 0 and angle < 30:
                record["crossed"] = True
            if held or not guard["limit_on"] or angle is None or seen["slewing"] or not seen["tracking"] \
                    or seen["parked"] or seen["parking"] or self.flipping == name:
                continue
            wrong_side = seen["pier"] == "west" if seen["pier"] else record.get("crossed", False)
            if wrong_side and angle >= guard["limit_deg"] \
                    and time.monotonic() - record.get("acted", -self.retry) >= self.retry:
                self._park_alone(name, props, "%.1f° past the meridian" % angle)

        if guard["at_on"] and guard["at"] and self.site.clock_source() and now >= guard["at"]:
            if now - guard["at"] > LATE:
                self.set_guard({"at_on": False})
                self.note("The chosen park time passed %s" % (
                    "while a program was connected, so the mount was not parked"
                    if self.held_time == guard["at"] else "with no mount to park"), True)
            elif held:
                if self.held_time != guard["at"]:
                    self.held_time = guard["at"]
                    self.note("Park time reached, but a program is connected (%s): not parking" % ", ".join(held))
            elif mounts:
                for name, props in mounts.items():
                    if not self.reading(props)["parked"]:
                        self._park_alone(name, props, "Park time reached")
                self.set_guard({"at_on": False})

    # -- the page ---------------------------------------------------------

    def status(self) -> dict:
        mounts = [dict(self.reading(props), name=name) for name, props in self.mounts().items()]
        clients = self.connected_programs()
        with self.lock:
            return {"mounts": mounts, "clients": clients, "guard": self.guard(), "blocked": self.blocked(),
                    "flipping": self.flipping, "events": list(self.events), "max_limit": MAX_LIMIT}

    def warnings(self) -> list:
        """For the top of the page: what went wrong or was done unasked, in the last hour."""
        with self.lock:
            return ["Mount: " + e["text"] for e in self.events[-3:]
                    if e["bad"] and self.clock() - e["time"] < 3600]

    def run(self, stop: threading.Event):
        while not stop.wait(1):
            try:
                self.tick()
            except Exception:
                log.exception("could not watch the mount")
