"""ITelescopeV4 on an INDI mount."""

import datetime
import math
import re
import time

from . import base
from .base import (AlpacaError, DRIVER_ERROR, PARKED, VALUE_NOT_SET, constant, invalid, params, refused,
                   unsupported, utc_text)
from .camera import pulse

SIDEREAL = 15.041068  # arcseconds of sky per second of time
EQ, HOR, SITE = "EQUATORIAL_EOD_COORD", "HORIZONTAL_COORD", "GEOGRAPHIC_COORD"
TRACK_MODES = ("TRACK_SIDEREAL", "TRACK_LUNAR", "TRACK_SOLAR")  # Alpaca DriveRates 0, 1, 2
# INDI names manual slew speeds without giving their size. These are nominal, in multiples of sidereal.
NAMED_RATES = {"SLEW_GUIDE": 0.5, "SLEW_CENTERING": 8, "SLEW_FIND": 64, "SLEW_MAX": 256}
AXES = (("TELESCOPE_MOTION_WE", "MOTION_EAST", "MOTION_WEST"),
        ("TELESCOPE_MOTION_NS", "MOTION_NORTH", "MOTION_SOUTH"))


def julian(seconds: float) -> float:
    return seconds / 86400.0 + 2440587.5


def sidereal_hours(longitude: float, seconds=None) -> float:
    days = julian(time.time() if seconds is None else seconds) - 2451545.0
    gmst = 18.697374558 + 24.06570982441908 * days
    return (gmst + longitude / 15.0) % 24


class Telescope(base.Device):
    type = "telescope"
    version = 4
    state_members = ("Altitude", "AtHome", "AtPark", "Azimuth", "Declination", "IsPulseGuiding",
                     "RightAscension", "SideOfPier", "SiderealTime", "Slewing", "Tracking", "UTCDate")

    def __init__(self, indi, name, driver):
        super().__init__(indi, name, driver)
        self.settle = 0
        self.forget()

    def forget(self):
        self.target_ra = self.target_dec = None
        self.pulse_until = 0.0
        self.slew_until = 0.0  # a slew just asked for, not yet acknowledged
        self.moving = [0.0, 0.0]

    def prepare(self):
        self.wait(lambda: self.has(EQ) or self.has(HOR), 15, f"{self.name} did not report a mount")

    # ---- where it is

    def _ra(self):
        return float(self.get(EQ, "RA", 0.0))

    def _dec(self):
        return float(self.get(EQ, "DEC", 0.0))

    def get_rightascension(self):
        return self._ra() % 24

    def get_declination(self):
        return self._dec()

    get_equatorialsystem = constant(1)  # of the date (JNow)

    def get_sitelatitude(self):
        return self.get(SITE, "LAT", 0.0)

    def get_sitelongitude(self):
        value = self.get(SITE, "LONG", 0.0)  # INDI counts 0 to 360 eastwards
        return value - 360 if value > 180 else value

    def get_siteelevation(self):
        return self.get(SITE, "ELEV", 0.0)

    def _site(self, element, value, low, high):
        if not low <= value <= high:
            invalid(f"The value must lie between {low} and {high}")
        wanted = value % 360 if element == "LONG" else value
        self.set(SITE, **{element: wanted})
        kept = self.indi.wait(lambda: abs(float(self.get(SITE, element, 0.0)) - wanted) < 1e-4, 5)
        self.check(SITE, "Setting the site")
        if not kept:
            refused("The mount did not keep this value; set latitude and longitude first")

    @params(SiteLatitude=float)
    def put_sitelatitude(self, SiteLatitude):
        self._site("LAT", SiteLatitude, -90, 90)

    @params(SiteLongitude=float)
    def put_sitelongitude(self, SiteLongitude):
        self._site("LONG", SiteLongitude, -180, 180)

    @params(SiteElevation=float)
    def put_siteelevation(self, SiteElevation):
        self._site("ELEV", SiteElevation, -300, 10000)

    def get_siderealtime(self):
        return sidereal_hours(self.get_sitelongitude())

    def _altaz(self):
        if self.has(HOR):
            return self.get(HOR, "ALT", 0.0), self.get(HOR, "AZ", 0.0)
        hour = math.radians((self.get_siderealtime() - self._ra()) * 15)
        dec, lat = math.radians(self._dec()), math.radians(self.get_sitelatitude())
        alt = math.asin(max(-1.0, min(1.0, math.sin(dec) * math.sin(lat) + math.cos(dec) * math.cos(lat) * math.cos(hour))))
        az = math.atan2(-math.cos(dec) * math.sin(hour),
                        math.sin(dec) * math.cos(lat) - math.cos(dec) * math.sin(lat) * math.cos(hour))
        return math.degrees(alt), math.degrees(az) % 360

    def get_altitude(self):
        return self._altaz()[0]

    def get_azimuth(self):
        return self._altaz()[1]

    def get_utcdate(self):
        return utc_text()

    @params(UTCDate=str)
    def put_utcdate(self, UTCDate):
        text = UTCDate.strip().rstrip("Zz")
        try:
            moment = datetime.datetime.fromisoformat(text).replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            invalid("UTCDate must be an ISO 8601 time")
        offset = self.get("TIME_UTC", "OFFSET", "0")
        self.set("TIME_UTC", UTC=moment.strftime("%Y-%m-%dT%H:%M:%S"), OFFSET=offset)

    # ---- what it is

    def get_alignmentmode(self):
        return 2 if self.has("TELESCOPE_PIER_SIDE") else 1  # German equatorial, else polar

    def _optics(self, element):
        value = self.get("TELESCOPE_INFO", element, 0.0)
        if not value:
            unsupported("The telescope's optics have not been entered")
        return value / 1000.0

    def get_aperturediameter(self):
        return self._optics("TELESCOPE_APERTURE")

    def get_aperturearea(self):
        return math.pi * (self.get_aperturediameter() / 2) ** 2

    def get_focallength(self):
        return self._optics("TELESCOPE_FOCAL_LENGTH")

    def get_doesrefraction(self):
        unsupported()

    @params(DoesRefraction=bool)
    def put_doesrefraction(self, DoesRefraction):
        unsupported()

    # ---- park and home

    def get_canpark(self):
        return self.has("TELESCOPE_PARK")

    def get_canunpark(self):
        return self.has("TELESCOPE_PARK")

    def get_atpark(self):
        return bool(self.get("TELESCOPE_PARK", "PARK")) and not self.busy("TELESCOPE_PARK")

    def get_cansetpark(self):
        return self.has("TELESCOPE_PARK_OPTION")

    def get_canfindhome(self):
        return self.has("TELESCOPE_HOME")

    def get_athome(self):
        return bool(getattr(self, "homed", False))

    def _unparked(self):
        if self.has("TELESCOPE_PARK") and self.get("TELESCOPE_PARK", "PARK"):
            raise AlpacaError(PARKED, "The mount is parked")

    @params()
    def put_park(self):
        if not self.get_atpark():
            self.homed = False
            self.press("TELESCOPE_PARK", "PARK")

    @params()
    def put_unpark(self):
        if self.get("TELESCOPE_PARK", "PARK"):
            self.press("TELESCOPE_PARK", "UNPARK")
            self.wait(lambda: not self.get("TELESCOPE_PARK", "PARK"), 30, "The mount did not unpark")

    @params()
    def put_setpark(self):
        self.press("TELESCOPE_PARK_OPTION", "PARK_CURRENT")

    @params()
    def put_findhome(self):
        self._unparked()
        if not self.get_canfindhome():
            unsupported("This mount has no home command")
        found = self.indi.prop(self.name, "TELESCOPE_HOME")
        self.press("TELESCOPE_HOME", "GO" if "GO" in found.values else next(iter(found.values)))
        self.homed = True

    # ---- tracking

    def get_cansettracking(self):
        return self.has("TELESCOPE_TRACK_STATE")

    def get_tracking(self):
        if not self.has("TELESCOPE_TRACK_STATE"):
            return True
        return bool(self.get("TELESCOPE_TRACK_STATE", "TRACK_ON"))

    @params(Tracking=bool)
    def put_tracking(self, Tracking):
        if Tracking:
            self._unparked()
        wanted = "TRACK_ON" if Tracking else "TRACK_OFF"
        self.press("TELESCOPE_TRACK_STATE", wanted)
        self.wait(lambda: self.get("TELESCOPE_TRACK_STATE", wanted), 10, "Tracking did not change")

    def get_trackingrates(self):
        found = self.indi.prop(self.name, "TELESCOPE_TRACK_MODE")
        return [i for i, mode in enumerate(TRACK_MODES) if found and mode in found.values] or [0]

    def get_trackingrate(self):
        mode = self.on("TELESCOPE_TRACK_MODE")
        return TRACK_MODES.index(mode) if mode in TRACK_MODES else 0

    @params(TrackingRate=int)
    def put_trackingrate(self, TrackingRate):
        if TrackingRate not in self.get_trackingrates():
            invalid("This mount has no such tracking rate")
        if self.has("TELESCOPE_TRACK_MODE"):
            self.press("TELESCOPE_TRACK_MODE", TRACK_MODES[TrackingRate])

    get_cansetrightascensionrate = constant(False)
    get_cansetdeclinationrate = constant(False)
    get_rightascensionrate = constant(0.0)
    get_declinationrate = constant(0.0)

    @params(RightAscensionRate=float)
    def put_rightascensionrate(self, RightAscensionRate):
        unsupported("Offset tracking rates are not available")

    @params(DeclinationRate=float)
    def put_declinationrate(self, DeclinationRate):
        unsupported("Offset tracking rates are not available")

    # ---- guiding

    def get_canpulseguide(self):
        return self.has("TELESCOPE_TIMED_GUIDE_NS")

    def get_ispulseguiding(self):
        return time.monotonic() < self.pulse_until

    @params(Direction=int, Duration=int)
    def put_pulseguide(self, Direction, Duration):
        self._unparked()
        pulse(self, Direction, Duration)

    def get_cansetguiderates(self):
        return self.writable("GUIDE_RATE")

    def _guiderate(self, element):
        if not self.has("GUIDE_RATE"):
            unsupported("This mount does not report its guide rate")
        return self.get("GUIDE_RATE", element, 0.0) * SIDEREAL / 3600

    def get_guideraterightascension(self):
        return self._guiderate("GUIDE_RATE_WE")

    def get_guideratedeclination(self):
        return self._guiderate("GUIDE_RATE_NS")

    def _set_guiderate(self, element, value):
        if not self.get_cansetguiderates():
            unsupported()
        rate = value * 3600 / SIDEREAL
        low, high, _ = self.limits("GUIDE_RATE", element)
        if not low <= rate <= high:
            invalid("Guide rate is out of range")
        self.set("GUIDE_RATE", **{element: rate})

    @params(GuideRateRightAscension=float)
    def put_guideraterightascension(self, GuideRateRightAscension):
        self._set_guiderate("GUIDE_RATE_WE", GuideRateRightAscension)

    @params(GuideRateDeclination=float)
    def put_guideratedeclination(self, GuideRateDeclination):
        self._set_guiderate("GUIDE_RATE_NS", GuideRateDeclination)

    # ---- which side of the pier

    def get_sideofpier(self):
        if not self.has("TELESCOPE_PIER_SIDE"):
            unsupported()
        return {"PIER_EAST": 0, "PIER_WEST": 1}.get(self.on("TELESCOPE_PIER_SIDE"), -1)

    get_cansetpierside = constant(False)

    @params(SideOfPier=int)
    def put_sideofpier(self, SideOfPier):
        unsupported()

    @params(RightAscension=float, Declination=float)
    def get_destinationsideofpier(self, RightAscension, Declination):
        """By the usual German equatorial rule; the mount's own flip limit may differ near the meridian."""
        if not self.has("TELESCOPE_PIER_SIDE"):
            unsupported()
        if not 0 <= RightAscension < 24 or not -90 <= Declination <= 90:
            invalid("Coordinates are out of range")
        hour_angle = (self.get_siderealtime() - RightAscension + 12) % 24 - 12
        return 0 if hour_angle >= 0 else 1  # west of the meridian: telescope on the east side

    # ---- gotos and syncs

    get_canslew = constant(True)
    get_canslewasync = constant(True)

    def get_cansync(self):
        found = self.indi.prop(self.name, "ON_COORD_SET")
        return bool(found) and "SYNC" in found.values

    def get_canslewaltaz(self):
        return self.writable(HOR)

    get_canslewaltazasync = get_canslewaltaz
    get_cansyncaltaz = constant(False)

    def get_slewing(self):
        if time.monotonic() < self.slew_until:
            return True
        return self.busy(EQ) or (self.has(HOR) and self.busy(HOR)) or any(self.moving) \
            or self.busy("TELESCOPE_PARK") or self.busy("TELESCOPE_HOME")

    def get_slewsettletime(self):
        return self.settle

    @params(SlewSettleTime=int)
    def put_slewsettletime(self, SlewSettleTime):
        if SlewSettleTime < 0:
            invalid("Settle time must not be negative")
        self.settle = SlewSettleTime

    def _target(self, value, what):
        if value is None:
            raise AlpacaError(VALUE_NOT_SET, f"{what} has not been set")
        return value

    def get_targetrightascension(self):
        return self._target(self.target_ra, "TargetRightAscension")

    def get_targetdeclination(self):
        return self._target(self.target_dec, "TargetDeclination")

    @params(TargetRightAscension=float)
    def put_targetrightascension(self, TargetRightAscension):
        if not 0 <= TargetRightAscension < 24:
            invalid("Right ascension must lie between 0 and 24 hours")
        self.target_ra = TargetRightAscension

    @params(TargetDeclination=float)
    def put_targetdeclination(self, TargetDeclination):
        if not -90 <= TargetDeclination <= 90:
            invalid("Declination must lie between -90 and 90 degrees")
        self.target_dec = TargetDeclination

    def _ready_to_move(self, ra, dec):
        if not 0 <= ra < 24 or not -90 <= dec <= 90:
            invalid("Coordinates are out of range")
        self._unparked()
        if not self.get_tracking():
            refused("Tracking is off")

    def _send_coordinates(self, how, ra, dec):
        found = self.indi.prop(self.name, "ON_COORD_SET")
        if found:
            wanted = how if how in found.values else "TRACK" if how == "SLEW" else how
            if how == "SLEW" and "TRACK" in found.values:
                wanted = "TRACK"  # arrive tracking
            self.press("ON_COORD_SET", wanted)
        self.homed = False
        self.set(EQ, RA=ra, DEC=dec)

    def _goto(self, ra, dec, block):
        self._ready_to_move(ra, dec)
        self.target_ra, self.target_dec = ra, dec
        self._send_coordinates("SLEW", ra, dec)
        self.slew_until = time.monotonic() + 1.0
        if block:
            self._await_slew()

    def _await_slew(self):
        time.sleep(1.0)
        self.wait(lambda: not self.get_slewing(), 300, "The slew did not finish")
        self.check(EQ, "The slew")
        time.sleep(self.settle)

    def _sync(self, ra, dec):
        if not self.get_cansync():
            unsupported("This mount cannot sync")
        self._ready_to_move(ra, dec)
        self.target_ra, self.target_dec = ra, dec
        self._send_coordinates("SYNC", ra, dec)
        def arrived():
            apart = abs(self._ra() - ra) % 24
            return min(apart, 24 - apart) * 15 < 0.02 and abs(self._dec() - dec) < 0.02  # degrees

        done = self.indi.wait(arrived, 5)
        self.check(EQ, "The sync")
        if not done:
            raise AlpacaError(DRIVER_ERROR, "The mount did not take the sync position")

    @params(RightAscension=float, Declination=float)
    def put_slewtocoordinates(self, RightAscension, Declination):
        self._goto(RightAscension, Declination, True)

    @params(RightAscension=float, Declination=float)
    def put_slewtocoordinatesasync(self, RightAscension, Declination):
        self._goto(RightAscension, Declination, False)

    @params()
    def put_slewtotarget(self):
        self._goto(self.get_targetrightascension(), self.get_targetdeclination(), True)

    @params()
    def put_slewtotargetasync(self):
        self._goto(self.get_targetrightascension(), self.get_targetdeclination(), False)

    @params(RightAscension=float, Declination=float)
    def put_synctocoordinates(self, RightAscension, Declination):
        self._sync(RightAscension, Declination)

    @params()
    def put_synctotarget(self):
        self._sync(self.get_targetrightascension(), self.get_targetdeclination())

    def _altaz_goto(self, azimuth, altitude, block):
        if not self.get_canslewaltaz():
            unsupported("This mount cannot slew to altitude and azimuth")
        if not 0 <= azimuth <= 360 or not -90 <= altitude <= 90:
            invalid("Coordinates are out of range")
        self._unparked()
        if self.has("TELESCOPE_TRACK_STATE") and self.get_tracking():
            refused("Tracking must be off for an altitude-azimuth slew")
        self.set(HOR, AZ=azimuth, ALT=altitude)
        self.slew_until = time.monotonic() + 1.0
        if block:
            self._await_slew()

    @params(Azimuth=float, Altitude=float)
    def put_slewtoaltaz(self, Azimuth, Altitude):
        self._altaz_goto(Azimuth, Altitude, True)

    @params(Azimuth=float, Altitude=float)
    def put_slewtoaltazasync(self, Azimuth, Altitude):
        self._altaz_goto(Azimuth, Altitude, False)

    @params(Azimuth=float, Altitude=float)
    def put_synctoaltaz(self, Azimuth, Altitude):
        unsupported()

    @params()
    def put_abortslew(self):
        self._unparked()
        if self.has("TELESCOPE_ABORT_MOTION"):
            self.press("TELESCOPE_ABORT_MOTION", "ABORT")
        self.slew_until, self.moving = 0.0, [0.0, 0.0]

    # ---- moving by hand

    def _rates(self):
        """(degrees per second, INDI switch) for each manual slew speed, slowest first."""
        found = self.indi.prop(self.name, "TELESCOPE_SLEW_RATE")
        rates = {}
        for name, label in (found.labels.items() if found else ()):
            match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[xX]\s*", label)
            times = float(match.group(1)) if match else NAMED_RATES.get(name)
            if times:
                rates[round(times * SIDEREAL / 3600, 6)] = name
        return sorted(rates.items())

    @params(Axis=int)
    def get_canmoveaxis(self, Axis):
        if Axis not in (0, 1, 2):
            invalid("Axis must be 0, 1 or 2")
        return Axis < 2 and self.has(AXES[Axis][0]) and bool(self._rates())

    @params(Axis=int)
    def get_axisrates(self, Axis):
        if not self.get_canmoveaxis(Axis):
            return []
        return [{"Minimum": rate, "Maximum": rate} for rate, _ in self._rates()]

    @params(Axis=int, Rate=float)
    def put_moveaxis(self, Axis, Rate):
        if not self.get_canmoveaxis(Axis):
            invalid("This axis cannot be moved")
        rates = self._rates()
        speed = abs(Rate)
        if speed and not any(abs(speed - rate) < 1e-4 for rate, _ in rates):
            invalid("The rate is not one of AxisRates")
        self._unparked()
        prop, positive, negative = AXES[Axis]
        if speed:
            switch = min(rates, key=lambda r: abs(r[0] - speed))[1]
            self.press("TELESCOPE_SLEW_RATE", switch)
            self.set(prop, **{positive: Rate > 0, negative: Rate < 0})
        else:
            self.set(prop, **{positive: False, negative: False})
        self.moving[Axis] = Rate

