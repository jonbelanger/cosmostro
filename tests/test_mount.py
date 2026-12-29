"""The Mount tab: stop, park, meridian flip, parking by itself, guide logs and backups."""

import base64
import io
import json
import os
import time
import unittest
import zipfile

from cosmostro import backup
from cosmostro.fakephd2 import FakePhd2
from cosmostro.mount import MountControl, hour_angle
from cosmostro.netbase import NetError
from cosmostro.phd2 import Guider
from cosmostro.skysite import SkySite
from cosmostro.state import check_password
from tests import test_appliance as appliance
from tests.test_appliance import eventually
from tests.test_site import SCOPE, SiteTests

RA = 5.5  # where the pretend mount points
LONGITUDE = -75.0


def when(degrees: float) -> float:
    """A moment near now when RA is this far past the meridian."""
    now = time.time()
    return now + (degrees - hour_angle(RA, LONGITUDE, now)) / 360.98564736629 * 86400


class HourAngleTests(unittest.TestCase):
    def test_against_a_known_moment(self):
        # Greenwich sidereal time at 2000-01-01 12:00 UT is 18h 41m 50s.
        self.assertAlmostEqual(280.4606 - 360, hour_angle(0, 0, 946728000), 3)

    def test_grows_as_the_sky_turns_and_wraps(self):
        start = hour_angle(RA, 0, 1.8e9)
        self.assertAlmostEqual(15.04, (hour_angle(RA, 0, 1.8e9 + 3600) - start) % 360, 1)
        self.assertTrue(-180 <= start < 180)


class MountTests(SiteTests):
    def setUp(self):
        super().setUp()
        self.at = when(-10)
        self.d, self.site = self.start()
        self.connect(self.d)
        self.phone(self.site)
        self.site.set_place(40, LONGITUDE)
        self.mount = MountControl(self.state, self.d, self.site, clock=lambda: self.at)

    def sent(self, name):
        time.sleep(0.15)
        return self.writes(name)

    def settle(self, check):
        self.assertTrue(eventually(check))

    def reading(self):
        return self.mount.status()["mounts"][0]

    def test_park_unpark_and_emergency_stop(self):
        self.mount.park()
        self.settle(lambda: self.reading()["parked"])
        self.assertEqual({"PARK": "On"}, self.writes("TELESCOPE_PARK")[-1])
        self.mount.unpark()
        self.settle(lambda: not self.reading()["parked"])
        self.mount.stop()
        self.settle(lambda: not self.reading()["tracking"])
        self.assertEqual([{"ABORT": "On"}], self.writes("TELESCOPE_ABORT_MOTION"))

    def test_stop_says_when_there_is_nothing_to_stop(self):
        self.connect(self.d, False)
        with self.assertRaisesRegex(NetError, "Cut its power"):
            self.mount.stop()

    def test_parks_past_the_limit_only_when_it_has_not_flipped(self):
        for degrees, pier in ((-10, "PIER_WEST"), (4.5, "PIER_WEST"), (20, "PIER_EAST")):
            self.at = when(degrees)
            self.indi.side(SCOPE, pier)
            self.settle(lambda: self.reading()["pier"] == pier[5:].lower())
            self.mount.tick()
        self.assertEqual([], self.sent("TELESCOPE_PARK"))
        self.indi.side(SCOPE, "PIER_WEST")
        self.settle(lambda: self.reading()["pier"] == "west")
        self.at = when(5.1)
        self.mount.tick()
        self.settle(lambda: self.reading()["parked"])
        self.mount.tick()
        self.assertEqual(1, len(self.sent("TELESCOPE_PARK")))
        self.assertTrue(self.mount.warnings())

    def test_the_limit_is_set_and_switched_off_on_the_page(self):
        self.assertEqual((True, 5), (self.mount.guard()["limit_on"], self.mount.guard()["limit_deg"]))
        self.mount.set_guard({"limit_deg": 12})
        self.at = when(11)
        self.mount.tick()
        self.assertEqual([], self.sent("TELESCOPE_PARK"))
        self.mount.set_guard({"limit_on": False})
        self.at = when(20)
        self.mount.tick()
        self.assertEqual([], self.sent("TELESCOPE_PARK"))
        for bad in (-1, 46, "5", float("nan"), True):
            with self.assertRaises(NetError):
                self.mount.set_guard({"limit_deg": bad})

    def test_nothing_happens_without_a_location_or_while_not_tracking(self):
        self.at = when(20)
        self.state.update(site=None)
        self.mount.tick()
        self.assertEqual("the location is not set", self.mount.blocked())
        self.site.set_place(40, LONGITUDE)
        self.d.set_property(SCOPE, "TELESCOPE_TRACK_STATE", {"TRACK_OFF": "On"})
        self.settle(lambda: not self.reading()["tracking"])
        self.mount.tick()
        self.assertEqual([], self.sent("TELESCOPE_PARK"))

    def test_a_mount_that_will_not_park_is_stopped(self):
        self.indi.refuse.add("TELESCOPE_PARK")
        self.at = when(6)
        self.mount.tick()
        self.settle(lambda: self.d.devices[SCOPE]["TELESCOPE_PARK"]["state"] == "Alert")
        self.mount.tick()
        self.assertTrue(self.sent("TELESCOPE_ABORT_MOTION"))
        self.settle(lambda: not self.reading()["tracking"])

    def test_without_a_pier_side_only_a_crossing_seen_counts(self):
        with self.d.lock:
            del self.d.devices[SCOPE]["TELESCOPE_PIER_SIDE"]
        self.at = when(8)  # first seen already past: it may well have flipped
        self.mount.tick()
        self.assertEqual([], self.sent("TELESCOPE_PARK"))
        for degrees in (-1, 1, 6):
            self.at = when(degrees)
            self.mount.tick()
        self.assertEqual(1, len(self.sent("TELESCOPE_PARK")))

    def test_parks_at_the_chosen_time_once(self):
        self.at = time.time()
        self.mount.set_guard({"limit_on": False})  # the time of day would decide it
        self.mount.set_guard({"at_on": True})
        self.mount.tick()  # ticked, but no time chosen
        self.assertEqual([], self.sent("TELESCOPE_PARK"))
        for bad in (self.at - 3600, self.at + 90000):
            with self.assertRaises(NetError):
                self.mount.set_guard({"at": bad})
        chosen = self.at + 1800
        self.mount.set_guard({"at": chosen})
        self.mount.tick()
        self.assertEqual([], self.sent("TELESCOPE_PARK"))
        self.at = chosen
        self.mount.tick()
        self.assertEqual(1, len(self.sent("TELESCOPE_PARK")))
        self.assertEqual((False, None), (self.mount.guard()["at_on"], self.mount.guard()["at"]))

    def test_a_park_time_long_gone_is_dropped(self):
        self.at = time.time()
        self.mount.set_guard({"limit_on": False})  # the time of day would decide it
        self.mount.set_guard({"at": self.at + 1800})
        self.at += 8000
        self.mount.tick()
        self.assertEqual([], self.sent("TELESCOPE_PARK"))
        self.assertFalse(self.mount.guard()["at_on"])

    def test_does_not_park_by_itself_while_a_program_is_connected(self):
        programs = ["192.168.4.20"]
        self.mount.clients = lambda: list(programs)
        self.at = when(20)
        self.mount.set_guard({"at": self.at + 1800})
        self.at += 1800  # past the limit and at the chosen time
        self.mount.tick()
        self.mount.tick()
        self.assertEqual([], self.sent("TELESCOPE_PARK"))
        self.assertEqual(programs, self.mount.status()["clients"])
        self.assertTrue(self.mount.guard()["at_on"])
        self.assertEqual(1, sum("not parking" in e["text"] for e in self.mount.events))
        del programs[:]  # gone only a moment: it may be back
        self.mount.tick()
        self.assertEqual([], self.sent("TELESCOPE_PARK"))
        self.mount.client_grace = 0
        self.mount.tick()
        self.assertTrue(self.sent("TELESCOPE_PARK"))
        self.assertFalse(self.mount.guard()["at_on"])

    def test_a_park_time_spent_with_a_program_connected_is_dropped(self):
        self.mount.clients = lambda: ["192.168.4.20"]
        self.at = time.time()
        self.mount.set_guard({"limit_on": False})  # the time of day would decide it
        self.mount.set_guard({"at": self.at + 1800})
        for later in (1800, 3601):
            self.at += later
            self.mount.tick()
        self.assertEqual([], self.sent("TELESCOPE_PARK"))
        self.assertFalse(self.mount.guard()["at_on"])
        self.assertIn("program was connected", self.mount.events[-1]["text"])

    def test_meridian_flip(self):
        with self.assertRaisesRegex(NetError, "Not past the meridian"):
            self.mount.flip()
        self.at = when(3)
        self.mount.flip()
        self.assertTrue(eventually(lambda: not self.mount.flipping, 8))
        self.assertEqual({"RA": "5.5", "DEC": "-5.25"}, self.writes("EQUATORIAL_EOD_COORD")[-1])
        self.assertEqual("east", self.reading()["pier"])
        with self.assertRaisesRegex(NetError, "correct side"):
            self.mount.flip()

    def test_flip_that_does_not_flip_is_reported(self):
        self.indi.flips = False
        self.at = when(3)
        self.mount.flip()
        self.assertTrue(eventually(lambda: not self.mount.flipping, 8))
        self.assertIn("same side", self.mount.events[-1]["text"])

    def test_flip_stops_and_restarts_guiding(self):
        phd2 = FakePhd2(self.dir.name)
        self.addCleanup(phd2.server.close)
        guider = Guider(phd2.address, phd2.config, phd2.restart)
        stop = __import__("threading").Event()
        __import__("threading").Thread(target=guider.run, args=(stop,), daemon=True).start()
        self.addCleanup(stop.set)
        self.settle(lambda: guider.sock)
        guider.action("guide")
        self.settle(lambda: guider.state == "Guiding")
        self.mount.guider = guider
        self.at = when(3)
        del phd2.requests[:]
        self.mount.flip()
        self.assertTrue(eventually(lambda: not self.mount.flipping, 15), self.mount.events)
        methods = [m for m, _ in phd2.requests if m in ("stop_capture", "loop", "find_star", "guide",
                                                        "flip_calibration")]
        # PHD2 is told the side of the pier by the mount, so the calibration is left to it.
        self.assertEqual(["stop_capture", "loop", "find_star", "guide"], methods, self.mount.events)


# The tests SiteTests brings with it have run already, in test_site.
for name in [n for n in dir(SiteTests) if n.startswith("test_")]:
    if name not in MountTests.__dict__:
        setattr(MountTests, name, None)
del SiteTests


class FilesTests(appliance.WebTests):
    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.dir.name, "home")
        os.makedirs(os.path.join(self.home, "PHD2"))
        self.phd2 = FakePhd2(self.home)
        self.addCleanup(self.phd2.server.close)
        self.app.guider = Guider(self.phd2.address, self.phd2.config, self.phd2.restart)
        self.app.site = SkySite(self.state, self.net, None)

    def put(self, name, data, age=0):
        path = os.path.join(self.home, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        os.utime(path, (time.time() - age,) * 2)

    def contents(self, name):
        with open(os.path.join(self.home, *name.split("/")), "rb") as f:
            return f.read()

    def post(self, path, body):
        return self.call("POST", "/api/" + path, body)[0].status

    def fetch(self, method, path, body=None):
        response, data = self.call(method, path, body)
        return response.status, response.headers, data

    def test_guide_logs_of_the_latest_night_only(self):
        def log(age_days, text):
            stamp = time.strftime("%Y-%m-%d_%H%M%S", time.gmtime(time.time() - age_days * 86400))
            name = "PHD2/PHD2_GuideLog_%s.txt" % stamp
            self.put(name, text, age_days * 86400)
            return os.path.basename(name)

        self.change_passwords()
        self.assertEqual(404, self.fetch("GET", "/api/guidelogs.zip")[0])
        log(3, b"Guiding Begins at then")
        wanted = [log(1, b"Guiding Begins at dusk"), log(1.001, b"Calibration Begins at dusk")]
        log(0, b"an empty one, as PHD2 writes when it starts")
        self.put("PHD2/PHD2_DebugLog_2026-01-01_000000.txt", b"Guiding Begins")
        status, headers, data = self.fetch("GET", "/api/guidelogs.zip")
        self.assertEqual(200, status)
        self.assertIn("guide-logs-", headers["Content-Disposition"])
        self.assertEqual(sorted(wanted), sorted(zipfile.ZipFile(io.BytesIO(data)).namelist()))

    def test_guide_logs_need_a_login(self):
        self.cookie = ""
        self.assertEqual(401, self.fetch("GET", "/api/guidelogs.zip")[0])

    def test_back_up_wipe_and_restore(self):
        self.change_passwords()
        self.net.save_network("HomeWiFi", "password123", False)
        self.net.save_network("Observatory", "", True)
        self.state.update(sites=[{"name": "Dark field", "lat": 1, "lon": 2, "elev": 3}], unit_name="Rig",
                          mount_guard={"limit_deg": 8})
        self.put("PHDGuidingV2", b"calibration=kept")
        self.put("PHD2/darks_defects/PHD2_dark_lib_1.fit", b"darks")
        self.put(".indi/ZWO CCD_config.xml", b"<gain/>")
        self.assertEqual(400, self.post("backup", {"current": "wrong-password"}))
        status, _, data = self.fetch("POST", "/api/backup", {"current": "new-admin-pw"})
        self.assertEqual(200, status)

        self.assertEqual(200, self.post("restore", {"current": "new-admin-pw"}))
        self.run_queued()
        for name in ("PHDGuidingV2", "PHD2/darks_defects/PHD2_dark_lib_1.fit", ".indi/ZWO CCD_config.xml"):
            os.remove(os.path.join(self.home, *name.split("/")))
        self.assertEqual({}, self.net.saved)

        # On the wiped unit, with the default passwords still on it.
        self.assertEqual(200, self.login("admin").status)
        upload = {"current": "admin", "data": base64.b64encode(data).decode()}
        self.assertEqual(200, self.post("backup/restore", upload))
        self.run_queued()
        self.assertTrue(check_password("new-admin-pw", self.state["admin_hash"]))
        self.assertFalse(self.state.must_change_passwords)
        self.assertEqual(("Rig", "Dark field", {"limit_deg": 8}),
                         (self.state["unit_name"], self.state["sites"][0]["name"], self.state["mount_guard"]))
        self.assertEqual(["HomeWiFi", "Observatory"], list(self.net.saved))
        self.assertNotEqual("cosmostro", self.net.hotspot_password)
        self.assertEqual(b"calibration=kept", self.contents("PHDGuidingV2"))
        self.assertEqual(b"darks", self.contents("PHD2/darks_defects/PHD2_dark_lib_1.fit"))
        self.assertEqual(b"<gain/>", self.contents(".indi/ZWO CCD_config.xml"))
        self.assertIn(("reboot",), self.net.log)

    def test_a_backup_cannot_write_elsewhere_or_bring_rubbish(self):
        def made(state, extra=()):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as z:
                z.writestr("settings.json", json.dumps({"cosmostro_backup": 1, "state": state,
                                                        "system": {"networks": [], "settings": {}}}))
                for name in extra:
                    z.writestr(name, b"x")
            return out.getvalue()

        good = {"admin_hash": self.state["admin_hash"]}
        files = backup.read(made(good, ["../evil.xml", ".indi/../../evil.xml", "/etc/passwd", ".bashrc",
                                        ".indi/ok.xml"]), self.state.defaults)[2]
        self.assertEqual([".indi/ok.xml"], list(files))
        for data in (b"not a zip", made({}), made(dict(good, lost_timeout="soon")), made(dict(good, sites=7))):
            with self.assertRaises(NetError):
                backup.read(data, self.state.defaults)

    def run_queued(self):
        while not self.c._requests.empty():
            self.c._requests.get_nowait()()


for name in [n for n in dir(appliance.WebTests) if n.startswith("test_")]:
    if name not in FilesTests.__dict__:
        setattr(FilesTests, name, None)

if __name__ == "__main__":
    unittest.main()
