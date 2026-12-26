"""Time and place from the phone to the mount, and restoring defaults."""

import datetime
import http.client
import os
import shutil
import ssl
import threading
import time
import unittest
import xml.etree.ElementTree as ET

from cosmostro.devices import Devices
from cosmostro.fakeindi import CATALOG
from cosmostro.netbase import NetError
from cosmostro.skysite import SkySite, parse_coordinates
from cosmostro.state import check_password
from cosmostro.web import App, DualStackServer, SecureServer, make_certificate, make_handler
from cosmostro.fakeindi import FakeIndi
from tests import test_appliance as appliance
from tests.test_appliance import Base, eventually

SCOPE = "Telescope Simulator"


class CoordinateTests(unittest.TestCase):
    def test_forms_that_apps_copy(self):
        for text in ("40.4461, -79.9822", "40.4461 -79.9822", "(40.4461, -79.9822)",
                     "40.4461° N, 79.9822° W", "N 40.4461 W 79.9822", "79.9822 W 40.4461 N",
                     "geo:40.4461,-79.9822"):
            self.assertEqual((40.4461, -79.9822), parse_coordinates(text), text)
        lat, lon = parse_coordinates("40°26'46.0\"N 79°58'56.0\"W")
        self.assertAlmostEqual(40.446111, lat, 5)
        self.assertAlmostEqual(-79.982222, lon, 5)

    def test_refuses_what_it_cannot_be_sure_of(self):
        for text in ("", "40.4", "40, -79, 3", "91, 0", "0, 0", "40 N 79 N", "Pittsburgh",
                     "40°75'N 79°W"):
            with self.assertRaises(NetError, msg=text):
                parse_coordinates(text)


class SiteTests(Base):
    def setUp(self):
        super().setUp()
        self.indi = FakeIndi()
        self.addCleanup(self.indi.server.close)
        self.running = os.path.join(self.dir.name, "running.json")

    def start(self):
        d = appliance.DeviceTests.manager(self)
        site = SkySite(self.state, self.net, d)
        site.settle = 0
        d.start_driver("indi_simulator_telescope")
        self.assertTrue(eventually(lambda: "GEOGRAPHIC_COORD" in d.devices.get(SCOPE, {})))
        return d, site

    def writes(self, name):
        return [values for _, prop, values in self.indi.received if prop == name]

    def phone(self, site, zone="America/New_York", offset=-300):
        return site.set_clock(time.time(), zone, offset, True)

    def mount(self, site, what):
        return site.summary()["mounts"][0][what]

    def connect(self, d, on=True):
        d.connect(SCOPE, on)
        self.assertTrue(eventually(lambda: d.summary()["devices"][0]["connected"] == on))

    def test_nothing_untrusted_reaches_the_mount(self):
        d, site = self.start()
        self.connect(d)
        site.tick()
        time.sleep(0.1)
        self.assertEqual([], self.writes("TIME_UTC") + self.writes("GEOGRAPHIC_COORD"))
        self.assertEqual("waiting", self.mount(site, "time"))
        self.assertEqual("waiting", self.mount(site, "place"))

    def test_written_on_connect_and_again_on_reconnect(self):
        d, site = self.start()
        self.phone(site)
        site.set_place(40.4461, -79.9822, 300)
        site.tick()
        self.assertEqual([], self.writes("TIME_UTC"))  # not connected yet
        self.connect(d)
        site.tick()
        self.assertTrue(eventually(lambda: self.mount(site, "time") == "ok"
                                   and self.mount(site, "place") == "ok"))
        place = self.writes("GEOGRAPHIC_COORD")[0]
        self.assertEqual(("40.446100", "280.017800", "300"),
                         (place["LAT"], place["LONG"], place["ELEV"]))
        sent = self.writes("TIME_UTC")[0]
        utc = datetime.datetime.fromisoformat(sent["UTC"] + "+00:00")
        self.assertLess(abs(utc.timestamp() - time.time()), 5)
        self.assertEqual(site.offset_seconds() / 3600, float(sent["OFFSET"]))
        site.tick()
        self.assertEqual(1, len(self.writes("TIME_UTC")))  # not over and over
        self.connect(d, False)
        site.tick()
        self.connect(d)
        site.tick()
        self.assertTrue(eventually(lambda: len(self.writes("TIME_UTC")) == 2
                                   and len(self.writes("GEOGRAPHIC_COORD")) == 2))

    def test_offset_follows_daylight_saving_from_the_zone(self):
        site = SkySite(self.state, self.net, None)
        self.phone(site, "America/New_York", -240)
        now = datetime.datetime.now(datetime.timezone.utc)
        from zoneinfo import ZoneInfo
        self.assertEqual(now.astimezone(ZoneInfo("America/New_York")).utcoffset().total_seconds(),
                         site.offset_seconds())
        self.assertEqual("America/New_York", self.net.values["timezone"])
        self.phone(site, "Nowhere/Unknown", 330)
        self.assertEqual(330 * 60, site.offset_seconds())

    def test_celestron_daylight_flag_and_part_hours_keep_the_moment_right(self):
        site = SkySite(self.state, self.net, None)
        self.phone(site, "Asia/Kolkata", 330)
        on = {"DST_STATE": {"values": {"DST_ENABLED": "On"}}}
        for props, shift, offset in (({"DST_STATE": {"values": {}}}, 0, "5"), (on, 3600, "4")):
            values, got = site._time_values(props)
            utc = datetime.datetime.fromisoformat(values["UTC"] + "+00:00").timestamp()
            self.assertEqual((shift, offset), (got, values["OFFSET"]))
            # what the hand controller works out: local time - zone - daylight flag
            local = utc + float(values["OFFSET"]) * 3600
            self.assertLess(abs(local - float(offset) * 3600 - shift - time.time()), 2)

    def test_a_daylight_flag_seen_late_is_written_again(self):
        d, site = self.start()
        self.phone(site)
        self.connect(d)
        site.tick()
        self.assertTrue(eventually(lambda: self.mount(site, "time") == "ok"))
        d.handle(ET.fromstring(
            "<defSwitchVector device='%s' name='DST_STATE' perm='rw'>"
            "<defSwitch name='DST_ENABLED'>On</defSwitch></defSwitchVector>" % SCOPE))
        site.tick()
        self.assertTrue(eventually(lambda: len(self.writes("TIME_UTC")) == 2
                                   and self.mount(site, "time") == "ok"))

    def test_refusal_by_an_aligned_mount_is_shown(self):
        d, site = self.start()
        self.indi.refuse = {"TIME_UTC", "GEOGRAPHIC_COORD"}
        self.phone(site)
        site.set_place(40, -75)
        self.connect(d)
        site.tick()
        self.assertTrue(eventually(lambda: self.mount(site, "time") == "refused"
                                   and self.mount(site, "place") == "refused"))
        self.indi.refuse = set()
        site.resend()
        self.assertTrue(eventually(lambda: self.mount(site, "time") == "ok"
                                   and self.mount(site, "place") == "ok"))

    def test_another_program_changing_the_place_is_noticed(self):
        d, site = self.start()
        site.set_place(40, -75)
        self.connect(d)
        site.tick()
        self.assertTrue(eventually(lambda: self.mount(site, "place") == "ok"))
        d.set_property(SCOPE, "GEOGRAPHIC_COORD", {"LAT": "51", "LONG": "0", "ELEV": "0"})
        self.assertTrue(eventually(lambda: self.mount(site, "place") == "changed"))

    def test_after_power_on_clock_and_place_need_the_phone_again(self):
        site = SkySite(self.state, self.net, None)
        self.phone(site)
        site.set_place(40, -75)
        self.assertEqual(("phone", True), (site.clock_source(), site.place()["confirmed"]))
        self.net.boot = "boot-2"
        self.assertEqual((None, False), (site.clock_source(), site.place()["confirmed"]))
        site.confirm_place()
        self.assertTrue(site.place()["confirmed"])

    def test_clock_left_alone_when_right_or_internet_kept(self):
        site = SkySite(self.state, self.net, None)
        self.assertFalse([e for e in self.net.log if e[0] == "time"])
        self.phone(site)
        self.assertEqual("phone", site.clock_source())
        self.assertFalse([e for e in self.net.log if e[0] == "time"])  # it agreed already
        site.set_clock(time.time() + 500, "Etc/UTC", 0, True)
        self.assertEqual(1, len([e for e in self.net.log if e[0] == "time"]))
        self.net.synced, site._synced = True, (-100.0, False)
        with self.assertRaises(NetError):
            site.set_clock(time.time() + 500, "Etc/UTC", 0, False)

    def test_saved_sites(self):
        site = SkySite(self.state, self.net, None)
        site.set_place(40, -75, 120)
        site.save_site("Back yard")
        site.set_place(41, -76)
        site.use_site("Back yard")
        self.assertEqual((40, -75, 120, True), tuple(site.place()[k] for k in
                                                     ("lat", "lon", "elev", "confirmed")))
        site.delete_site("Back yard")
        self.assertEqual([], self.state["sites"])


class WebSiteTests(Base):
    def setUp(self):
        super().setUp()
        self.c.boot()
        self.app = App(self.c, self.net, self.state)
        self.server = DualStackServer(("::1", 0), make_handler(self.app))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.cookie = ""
        self.app.site = SkySite(self.state, self.net, Devices(self.state, CATALOG, "", ""))

    call = appliance.WebTests.call
    login = appliance.WebTests.login
    change_passwords = appliance.WebTests.change_passwords

    def post(self, path, body):
        return self.call("POST", "/api/" + path, body)[0].status

    def test_clock_and_location_through_the_page(self):
        self.change_passwords()
        self.assertEqual(200, self.post("clock", {"epoch": time.time(), "zone": "Etc/UTC",
                                                  "offset_minutes": 0, "auto": True}))
        self.assertEqual(400, self.post("clock", {"epoch": "now", "offset_minutes": 0}))
        self.assertEqual(200, self.post("site/enter", {"coordinates": "40, -75", "elev": "12"}))
        self.assertEqual(200, self.post("site/gps", {"lat": 40.1, "lon": -75.1, "elev": None,
                                                     "accuracy": 8.4}))
        self.assertEqual(400, self.post("site/enter", {"coordinates": "somewhere"}))
        self.assertEqual(200, self.call("GET", "/api/site")[0].status)
        self.assertEqual("phone", self.state["site"]["source"])

    def test_restore_defaults(self):
        self.change_passwords()
        self.net.save_network("HomeWiFi", "password123", False)
        self.app.site.set_place(40, -75)
        self.state.update(hotspot_ssid="mine", forced_hotspot=True, lost_timeout=300)
        self.assertEqual(400, self.post("restore", {"current": "wrong-password"}))
        self.assertEqual("mine", self.state["hotspot_ssid"])
        self.assertEqual(200, self.post("restore", {"current": "new-admin-pw"}))
        self.assertEqual(401, self.call("GET", "/api/status")[0].status)
        self.assertTrue(check_password("admin", self.state["admin_hash"]))
        self.assertTrue(self.state.must_change_passwords)
        self.assertEqual(("cosmostro", "cosmostro", 90, False, None),
                         (self.net.hotspot_password, self.state["hotspot_ssid"],
                          self.state["lost_timeout"], self.state["forced_hotspot"],
                          self.state["site"]))
        while not self.c._requests.empty():  # what the manager thread does next
            self.c._requests.get_nowait()()
        self.assertEqual({}, self.net.saved)
        self.assertEqual(("hotspot", "cosmostro"), (self.c.mode, self.c.ssid))
        self.assertEqual(200, self.login("admin").status)

    def test_a_failed_password_reset_changes_nothing(self):
        self.change_passwords()

        def fail(password):
            raise NetError("nmcli reported an error")

        self.net.set_hotspot_password = fail
        self.assertEqual(400, self.post("restore", {"current": "new-admin-pw"}))
        self.assertFalse(self.state.must_change_passwords)


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class HttpsTests(Base):
    def test_serves_the_page_under_its_own_names_only(self):
        certificate, key = make_certificate(self.dir.name, "cosmostro")
        self.assertEqual(0o600, os.stat(key).st_mode & 0o777)
        self.c.boot()
        server = SecureServer(("::1", 0), make_handler(App(self.c, self.net, self.state)),
                              certificate, key, lambda: {"localhost"})
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        context = ssl.create_default_context(cafile=certificate)

        def get(host):
            connection = http.client.HTTPSConnection(host, server.server_port, context=context,
                                                     timeout=5)
            self.addCleanup(connection.close)
            connection.request("GET", "/")
            return connection.getresponse().read()

        self.assertIn(b"cosmostro", get("::1"))
        self.assertIn(b"cosmostro", get("localhost"))
        with self.assertRaises((ssl.SSLError, ConnectionError)):
            context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
            with context.wrap_socket(__import__("socket").create_connection(
                    ("::1", server.server_port), 5), server_hostname="www.google.com"):
                pass


if __name__ == "__main__":
    unittest.main()
