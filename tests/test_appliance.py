import base64
import gzip
import http.client
import json
import os
import struct
import xml.etree.ElementTree as ET
from array import array
import sys
import subprocess
import shutil
import io
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock
import zlib

from cosmostro.controller import Controller
from cosmostro.fake import FakeBackend
from cosmostro import nm
from cosmostro.nm import split_terse
from cosmostro.state import State
from cosmostro.web import App, DualStackServer, client_allowed, make_handler
from cosmostro import indiproxy
from cosmostro.devices import Devices, load_catalog, number
from cosmostro.fakeindi import CATALOG, FakeIndi
from cosmostro.fakephd2 import STARS, FakePhd2, fits_frame
from cosmostro.tailscale import FakeTailscale
from cosmostro.phd2 import Guider, equipment_settings, merge_settings, read_fits, stretched_png
from cosmostro.phd2 import average, clipped_warning, write_dark_library
from cosmostro.netbase import NetError
from cosmostro import diagnostics
from cosmostro.health import Health, board, read_usb, read_usb_supply, reset_usb
from cosmostro.vendor import vendors_here
from cosmostro.nm import usb_boost_in, write_usb_boost
from cosmostro import access
from cosmostro.indiproxy import client_allowed
from cosmostro.netbase import our_name
from cosmostro.web import BadRequest
from cosmostro.skysite import SkySite


from cosmostro import phd2

class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = State(os.path.join(self.dir.name, "state.json"))
        self.net = FakeBackend()
        self.clock = Clock()
        self.c = Controller(self.net, self.state, clock=self.clock)

    def save(self, ssid="HomeWiFi", password="password123"):
        self.net.save_network(ssid, password, False)


class ControllerTests(Base):
    def test_wpa3_that_lets_nobody_in_goes_back_to_wpa2(self):
        self.c.state.update(hotspot_security="wpa3")
        self.c.boot()
        self.clock.now = 181
        self.c.tick()
        self.assertEqual("wpa2", self.net.security)
        self.assertIn("WPA3", self.c.error)

    def test_wpa3_is_kept_once_a_device_gets_in(self):
        self.c.state.update(hotspot_security="wpa3")
        self.c.boot()
        self.net.stations = 1
        self.c.tick()
        self.net.stations = 0
        self.clock.now = 1000
        self.c.tick()
        self.assertEqual("wpa3", self.net.security)

    def test_first_boot_is_hotspot(self):
        self.c.boot()
        self.assertEqual(("hotspot", "cosmostro"), (self.c.mode, self.c.ssid))

    def test_boot_joins_known_network(self):
        self.save()
        self.c.boot()
        self.assertEqual(("client", "HomeWiFi"), (self.c.mode, self.c.ssid))

    def test_wrong_password_falls_back_and_is_not_retried(self):
        self.save(password="wrong-password")
        self.c.boot()
        self.assertEqual("hotspot", self.c.mode)
        self.clock.now = 120
        self.c.tick()
        self.assertEqual(1, self.net.log.count(("connect", "HomeWiFi")))

    def test_joined_but_nothing_gets_through_falls_back(self):
        self.save()
        self.net.dead.add("HomeWiFi")
        self.c.boot()
        self.assertEqual("hotspot", self.c.mode)
        self.assertIn("0 of 200", self.c.error)
        self.clock.now = 120
        self.c.tick()
        self.assertEqual(1, self.net.log.count(("connect", "HomeWiFi")))

    def test_link_that_stops_working_falls_back(self):
        self.save()
        self.c.boot()
        self.net.dead.add("HomeWiFi")  # still joined, but silent
        for now in (61, 100, 155):
            self.clock.now = now
            self.c.tick()
        self.assertEqual("hotspot", self.c.mode)

    def test_lost_link_waits_then_falls_back(self):
        self.save()
        self.c.boot()
        del self.net.air["HomeWiFi"]
        self.c.tick()
        self.assertEqual("client", self.c.mode)
        self.clock.now = 91
        self.c.tick()
        self.assertEqual("hotspot", self.c.mode)

    def test_rejoins_only_when_hotspot_is_unused(self):
        self.c.boot()
        self.save()
        self.net.stations = 1
        self.clock.now = 61
        self.c.tick()
        self.assertEqual("hotspot", self.c.mode)
        self.net.stations = 0
        self.clock.now = 122
        self.c.tick()
        self.assertEqual("client", self.c.mode)

    def test_chosen_hotspot_survives_reboot(self):
        self.save()
        self.c.boot()
        self.c.switch("toggle")
        again = Controller(self.net, State(self.state.path), clock=self.clock)
        again.boot()
        self.assertEqual("hotspot", again.mode)

    def test_client_without_saved_network_is_an_error(self):
        self.c.boot()
        self.c.switch("client")
        self.assertEqual(("hotspot", "No saved networks"), (self.c.mode, self.c.error))


class WebTests(Base):
    def setUp(self):
        super().setUp()
        self.c.boot()
        self.app = App(self.c, self.net, self.state)
        self.server = DualStackServer(("::1", 0), make_handler(self.app))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.cookie = ""

    def call(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("::1", self.server.server_port, timeout=5)
        self.addCleanup(conn.close)
        sent = {"Cookie": self.cookie, "X-Cosmostro": "1"}
        sent.update(headers or {})
        conn.request(method, path, None if body is None else json.dumps(body), sent)
        response = conn.getresponse()
        data = response.read()
        if response.getheader("Set-Cookie"):
            self.cookie = response.getheader("Set-Cookie").split(";")[0]
        return response, data

    def login(self, password="admin"):
        return self.call("POST", "/api/login", {"username": "admin", "password": password})[0]

    def change_passwords(self):
        self.login()
        self.call("POST", "/api/passwords",
                  {"admin_password": "new-admin-pw", "hotspot_password": "new-wifi-pw"})
        self.cookie = ""
        self.assertEqual(200, self.login("new-admin-pw").status)

    def test_api_needs_login(self):
        self.assertEqual(401, self.call("GET", "/api/status")[0].status)

    def test_defaults_must_be_changed_first(self):
        self.login()
        self.assertEqual(403, self.call("GET", "/api/settings")[0].status)
        response, _ = self.call("POST", "/api/passwords",
                                {"admin_password": "new-admin-pw", "hotspot_password": "cosmostro"})
        self.assertEqual(400, response.status)
        self.call("POST", "/api/passwords",
                  {"admin_password": "new-admin-pw", "hotspot_password": "new-wifi-pw"})
        self.assertEqual("new-wifi-pw", self.net.hotspot_password)
        # changing passwords ends every session
        self.assertEqual(401, self.call("GET", "/api/settings")[0].status)

    def test_save_network_does_not_switch(self):
        self.change_passwords()
        response, _ = self.call("POST", "/api/networks",
                                {"ssid": "HomeWiFi", "password": "password123"})
        self.assertEqual(200, response.status)
        self.assertEqual("hotspot", self.c.mode)

    def test_post_without_header_is_refused(self):
        response, _ = self.call("POST", "/api/login", {}, {"X-Cosmostro": "0"})
        self.assertEqual(403, response.status)

    def test_admin_password_and_hotspot_choices(self):
        self.change_passwords()
        self.login("new-admin-pw")
        change = lambda current, new: self.call(
            "POST", "/api/admin_password", {"current": current, "new": new})[0].status
        self.assertEqual(400, change("wrong-one", "another-admin-pw"))
        self.assertEqual(400, change("new-admin-pw", "short"))
        self.assertEqual(200, change("new-admin-pw", "another-admin-pw"))
        self.assertEqual(200, self.call("GET", "/api/hotspot")[0].status)  # still logged in
        self.assertEqual(400, self.login("new-admin-pw").status)
        for body, status in (({"security": "open"}, 400), ({"radio": "a:52:80mhz"}, 400),
                             ({"radio": "bg:6:auto", "security": "wpa3"}, 200)):
            self.assertEqual(status, self.call("POST", "/api/hotspot",
                                               {"ssid": "cosmostro", "password": "", **body})[0].status)

    def test_captive_probe_is_redirected(self):
        response, _ = self.call("GET", "/generate_204", headers={"Host": "example.com"})
        self.assertEqual((302, "http://192.168.4.1/welcome"),
                         (response.status, response.getheader("Location")))
        response, body = self.call("GET", "/welcome")
        self.assertEqual(200, response.status)
        self.assertIn(b"192.168.4.1", body)

    def test_probe_succeeds_once_the_page_has_been_shown(self):
        phone = {"Host": "captive.apple.com"}
        self.assertEqual(302, self.call("GET", "/hotspot-detect.html", headers=phone)[0].status)
        self.call("GET", "/")  # loading the page must not end the sign-in window
        self.assertEqual(302, self.call("GET", "/generate_204", headers=phone)[0].status)
        self.call("POST", "/api/portal/done", {})
        response, body = self.call("GET", "/hotspot-detect.html", headers=phone)
        self.assertEqual(200, response.status)
        self.assertIn(b"Success", body if isinstance(body, bytes) else str(body).encode())
        self.assertEqual(204, self.call("GET", "/generate_204", headers=phone)[0].status)

    def test_only_a_signed_in_device_gets_internet(self):
        phone = "aa:bb:cc:dd:ee:ff"
        self.net.client_key = lambda address: phone
        online = lambda: [e for e in self.net.log if e[0] == "internet"]
        self.login()  # the default password opens nothing
        self.assertEqual(403, self.call("POST", "/api/portal/login",
                                        {"username": "admin", "password": "admin"})[0].status)
        self.assertEqual([], online())
        self.assertEqual(200, self.call("POST", "/api/passwords", {
            "admin_password": "new-admin-pw", "hotspot_password": "new-wifi-pw"})[0].status)
        self.assertEqual(("no internet", ""), [e for e in self.net.log if "internet" in e[0]][-1])
        self.assertEqual(400, self.call("POST", "/api/portal/login",
                                        {"username": "admin", "password": "wrong-pw"})[0].status)
        self.assertEqual([], online())
        self.app.https_port = 443  # the sign-in window has only plain http
        before = dict(self.app.sessions)
        self.assertEqual(200, self.call("POST", "/api/portal/login",
                                        {"username": "admin", "password": "new-admin-pw"})[0].status)
        self.assertEqual([("internet", phone)], online())
        self.assertEqual(before, self.app.sessions)  # it grants access, not control
        self.app.https_port = None
        self.assertEqual(200, self.login("new-admin-pw").status)
        self.assertEqual(2, len(online()))
        self.call("POST", "/api/logout", {})
        self.assertEqual(("no internet", phone), self.net.log[-1])

    def test_plain_http_only_leads_to_https_but_the_portal_still_works(self):
        self.app.https_port = 443
        response, _ = self.call("GET", "/?x=1", headers={"Host": "192.168.4.1"})
        self.assertEqual((302, "https://192.168.4.1/?x=1"), (response.status, response.getheader("Location")))
        response, _ = self.call("GET", "/", headers={"Host": "[::1]:80"})
        self.assertEqual("https://[::1]/", response.getheader("Location"))
        for path in ("/welcome", "/style.css", "/welcome.js"):
            self.assertEqual(200, self.call("GET", path)[0].status)
        self.assertEqual(403, self.login().status)
        self.assertEqual(302, self.call("GET", "/generate_204", headers={"Host": "other.example"})[0].status)
        self.assertEqual(200, self.call("POST", "/api/portal/done", {})[0].status)

    def test_remote_access_is_driven_from_the_page(self):
        from cosmostro.tailscale import FakeTailscale
        self.app.remote = FakeTailscale()
        self.assertEqual(401, self.call("GET", "/api/remote")[0].status)
        self.login()
        self.state.update(admin_password_changed=True, hotspot_password_changed=True)
        self.assertEqual(200, self.call("POST", "/api/remote", {"action": "connect"})[0].status)
        self.assertIn(b"login.tailscale.com", self.call("GET", "/api/remote")[1])
        self.assertEqual(400, self.call("POST", "/api/remote", {"action": "up --ssh"})[0].status)

    def test_camera_software_is_loaded_from_the_page(self):
        from cosmostro.vendor import FakeVendors
        self.app.vendors = FakeVendors()
        self.login()
        self.state.update(admin_password_changed=True, hotspot_password_changed=True)
        self.assertEqual(200, self.call("POST", "/api/vendor", {"vendor": "qhy"})[0].status)
        self.assertEqual(400, self.call("POST", "/api/vendor", {"vendor": "../x"})[0].status)

    def test_ssh_is_off_until_switched_on_with_the_password(self):
        self.login()
        self.state.update(admin_password_changed=True, hotspot_password_changed=True)
        self.assertIn(b"false", self.call("GET", "/api/ssh")[1])
        self.assertEqual(400, self.call("POST", "/api/ssh", {"enabled": True, "current": "wrong"})[0].status)
        self.assertFalse(self.net.ssh)
        self.assertEqual(200, self.call("POST", "/api/ssh", {"enabled": True, "current": "admin"})[0].status)
        self.assertEqual(("ssh", True, "admin"), self.net.log[-1])
        self.assertEqual(200, self.call("POST", "/api/ssh", {"enabled": False})[0].status)
        self.assertFalse(self.net.ssh)

    def test_page_loads(self):
        response, data = self.call("GET", "/")
        self.assertEqual(200, response.status)
        self.assertIn(b"cosmostro", data)


def dark_file(seconds, frame="Dark"):
    """The fake camera's frame with the header cards an INDI client writes."""
    data = fits_frame()
    cards = "%-8s= %20s" % ("EXPTIME", seconds), "%-8s= %-20s" % ("FRAME", "'%s'" % frame)
    end = data.index(b"END".ljust(80))
    header = data[:end] + "".join(c.ljust(80) for c in cards).encode() + b"END".ljust(80)
    return header.ljust(2880) + data[2880:]


def blob_message(data, form=b".fits"):
    """Shaped like INDI's own output: base64 in lines of 72."""
    text = base64.b64encode(data)
    lines = b"\n".join(text[i:i + 72] for i in range(0, len(text), 72))
    return (b"<setBLOBVector device='CCD' name='CCD1'>\n  <oneBLOB\n    name='CCD1'\n"
            b"    size='%d'\n    enclen='%d'\n    format='%s'>\n%s\n  </oneBLOB>\n"
            b"</setBLOBVector>\n" % (len(data), len(text), form, lines))


def unpack(message):
    """What an INDI client does with the first image in a message."""
    attributes, body = message.split(b"<oneBLOB")[1].split(b"</oneBLOB>")[0].split(b">", 1)
    data = base64.b64decode(body)
    if b".fz'" in attributes:
        data = zlib.decompress(data)  # undoes fake_fpack
    return data


def fake_fpack(raw):
    """Stands in for fpack where the tests are about the protocol, not the format."""
    return zlib.compress(raw, 1)


class OverviewTests(Base):
    """The top of the page, and what hangs off it."""
    call, login, change_passwords = WebTests.call, WebTests.login, WebTests.change_passwords

    def setUp(self):
        super().setUp()
        self.c.boot()
        self.app = App(self.c, self.net, self.state)
        self.server = DualStackServer(("::1", 0), make_handler(self.app))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.cookie = ""
        self.app.health = Health(lambda: 0x50005, lambda: 45.0, lambda: 100 * 1024 ** 3, lambda: {}, lambda: [])

    def test_name_and_health_show_before_signing_in(self):
        found = json.loads(self.call("GET", "/api/overview")[1])
        self.assertEqual("cosmostro", found["name"])
        self.assertEqual(["bad", "ok", "ok"],
                         [h["level"] for h in found["health"] if h["level"] != "unavailable"])
        self.assertIsNotNone(found["usb_budget"])  # shown with nothing plugged in, too
        self.assertNotIn("password", json.dumps(found))

    def test_the_mounts_own_time_and_place(self):
        self.app.devices = Devices(self.state, CATALOG, "", os.path.join(self.dir.name, "r.json"))
        self.app.site = SkySite(self.state, self.net, self.app.devices)
        self.assertIsNone(json.loads(self.call("GET", "/api/overview")[1])["mount"])
        for xml in ("<defNumberVector device='CGEM' name='EQUATORIAL_EOD_COORD'/>",
                    "<defSwitchVector device='CGEM' name='CONNECTION'><defSwitch name='CONNECT'>On</defSwitch>"
                    "</defSwitchVector>",
                    "<defTextVector device='CGEM' name='TIME_UTC'><defText name='UTC'>2026-12-27T03:00:00</defText>"
                    "</defTextVector>",
                    "<defNumberVector device='CGEM' name='GEOGRAPHIC_COORD'><defNumber name='LAT'>41.25</defNumber>"
                    "<defNumber name='LONG'>284.5</defNumber></defNumberVector>"):
            self.app.devices.handle(ET.fromstring(xml))
        mount = json.loads(self.call("GET", "/api/overview")[1])["mount"]
        self.assertEqual((41.25, -75.5), (mount["lat"], mount["lon"]))
        self.assertAlmostEqual(1798340400, mount["time"], delta=5)

    def test_addresses_to_give_a_client_program(self):
        self.assertEqual(200, self.call("GET", "/api/endpoints")[0].status)  # on the sign-in page
        self.assertEqual([], self.app.endpoints(stranger=True)["addresses"])
        self.change_passwords()
        self.app.remote = FakeTailscale()
        self.net.addresses = lambda: {"wlan0": ["2001:db8::5/64", "192.168.1.42/24"],
                                      "tailscale0": ["100.64.0.1/32"]}
        found = json.loads(self.call("GET", "/api/endpoints")[1])
        self.assertEqual((None, 7624), (found["alpaca"], found["indi"]))
        self.assertEqual([("Local", "192.168.1.42", True), ("Local", "2001:db8::5", False)],
                         [(a["network"], a["address"], a["allowed"]) for a in found["addresses"]])
        self.app.remote.state = "Running"
        found = json.loads(self.call("GET", "/api/endpoints")[1])["addresses"]
        self.assertEqual(["100.64.0.1", "fd7a:115c:a1e0::1"],
                         [a["address"] for a in found if a["network"] == "Tailscale"])
        self.assertNotIn("name", json.dumps(found))  # no host names: ASCOM does not take them

    def test_resetting_a_usb_port(self):
        sockets = [{"kind": "USB 3", "port": "USB 3 (1)", "devices": ["Camera"], "ids": ["2-1"], "drive": False},
                   {"kind": "USB 2", "port": "USB 2 (1)", "devices": ["Stick"], "ids": ["1-2"], "drive": True}]
        self.app.health = Health(lambda: None, lambda: None, lambda: 10 ** 11, lambda: {}, lambda: sockets)
        reset = []
        self.app.reset_usb = reset.extend
        self.assertEqual(401, self.call("POST", "/api/usb/reset", {"port": "USB 3 (1)"})[0].status)
        self.change_passwords()
        self.assertEqual(200, self.call("POST", "/api/usb/reset", {"port": "USB 3 (1)"})[0].status)
        for refused in ("USB 2 (1)", "USB 9", "2-1"):
            self.assertEqual(400, self.call("POST", "/api/usb/reset", {"port": refused})[0].status)
        with mock.patch.object(self.app, "guiding_camera", lambda: "Camera"):
            self.assertEqual(400, self.call("POST", "/api/usb/reset", {"port": "USB 3 (1)"})[0].status)
        self.assertEqual(["2-1"], reset)

    def test_the_focus_page_needs_a_login_and_checks_what_it_is_given(self):
        self.app.focus = focus = mock.Mock(preview="")
        focus.status.return_value = {"state": "idle"}
        self.assertEqual(401, self.call("GET", "/api/focus")[0].status)
        self.change_passwords()
        self.assertEqual(200, self.call("GET", "/api/focus")[0].status)
        good = {"camera": "Cam", "focuser": "Foc", "seconds": 3}
        self.assertEqual(200, self.call("POST", "/api/focus/auto", good)[0].status)
        focus.auto.assert_called_once_with("Cam", "Foc", 3)
        for body in ({**good, "seconds": 600}, {**good, "camera": ""}):
            self.assertEqual(400, self.call("POST", "/api/focus/auto", body)[0].status)
        self.assertEqual(404, self.call("POST", "/api/focus/nonsense", {})[0].status)

    def test_the_allow_list(self):
        self.assertEqual(401, self.call("GET", "/api/connections")[0].status)
        self.change_passwords()
        found = json.loads(self.call("GET", "/api/access")[1])
        self.assertEqual((access.DEFAULT, True), (found["entries"], found["default"]))
        self.assertEqual(200, self.call("POST", "/api/access", {"entries": ["192.168.4.7", "2001:db8::/64"]})[0].status)
        self.assertEqual(["192.168.4.7/32", "2001:db8::/64"], self.net.access)
        for bad in (["1.2.3.4; flush ruleset"], "10.0.0.0/8", ["fe80::1%eth0"]):
            self.assertEqual(400, self.call("POST", "/api/access", {"entries": bad})[0].status)
        self.assertEqual(200, self.call("POST", "/api/access", {})[0].status)
        self.assertEqual(access.DEFAULT, self.net.access)

    def test_our_own_programs_follow_the_list(self):
        path = os.path.join(self.dir.name, "allow.json")
        with open(path, "w") as f:
            json.dump(["192.168.4.7/32"], f)
        with mock.patch("cosmostro.indiproxy.ALLOW_FILE", path):
            self.assertEqual([True, False, True], [client_allowed(a, []) for a in
                                                   ("::ffff:192.168.4.7", "192.168.4.8", "::1")])
            self.assertTrue(client_allowed("192.168.4.8", [], listed=False))  # the web page

    def test_requests_from_other_sites_are_refused(self):
        for headers in ({"Host": "evil.example"}, {"Origin": "http://evil.example"}):
            connection = http.client.HTTPConnection("::1", self.server.server_address[1])
            connection.request("POST", "/api/login", json.dumps({}), {"X-Cosmostro": "1", **headers})
            self.assertEqual(403, connection.getresponse().status)
            connection.close()
        self.assertFalse(our_name("evil.example:80", "cosmostro"))
        self.assertTrue(our_name("cosmostro.local:443", "cosmostro"))

    def test_guessing_from_one_address_does_not_lock_out_another(self):
        for _ in range(5):
            self.assertRaises(BadRequest, self.app.login, {}, "192.168.4.9")
        with self.assertRaisesRegex(BadRequest, "Too many"):
            self.app.login({"username": "admin", "password": "admin"}, "192.168.4.9")
        self.assertTrue(self.app.login({"username": "admin", "password": "admin"}, "192.168.4.10"))

    def test_the_usb_current_setting(self):
        self.assertEqual(401, self.call("POST", "/api/usb/boost", {"enabled": True})[0].status)
        self.change_passwords()
        self.assertEqual(200, self.call("POST", "/api/usb/boost", {"enabled": True})[0].status)
        found = json.loads(self.call("GET", "/api/usb/boost")[1])
        self.assertEqual((True, True), (found["enabled"], found["restart_needed"]))

    def test_config_txt_keeps_everything_else(self):
        path = os.path.join(self.dir.name, "config.txt")
        before = "dtparam=audio=on\n[pi4]\narm_boost=1\n"
        with open(path, "w", newline="") as f:
            f.write(before)
        write_usb_boost(path, True)
        with open(path, newline="") as f:
            self.assertEqual(before + "[all]\nusb_max_current_enable=1\n", f.read())
        self.assertTrue(usb_boost_in(path))
        write_usb_boost(path, False)
        self.assertFalse(usb_boost_in(path))
        with open(path, newline="") as f:
            self.assertEqual(before + "[all]\n", f.read())

    def test_usb_power_budget(self):
        sockets = [{"kind": "USB 3", "port": "USB 3 (1)", "devices": ["Camera"], "overcurrent": 1,
                    "power": [{"id": "03c3:294a", "name": "Camera", "ma": 900}]}]
        self.app.health = Health(lambda: None, lambda: None, lambda: 10 ** 11, lambda: {}, lambda: sockets,
                                 lambda: {"limit_ma": 600, "volts": 5.0})
        found = json.loads(self.call("GET", "/api/overview")[1])
        self.assertEqual(900, found["usb_budget"]["used_ma"])
        self.assertEqual(2, len(found["warnings"]))  # over the limit, and cut once
        self.assertIn("over budget by 300 mA", found["warnings"][0])
        self.assertIn("Moving Camera to a powered hub", found["warnings"][0])
        self.assertEqual(("bad", "USB 900/600 mA"), tuple(found["health"][-1][k] for k in ("level", "text")))
        body = {"id": "03c3:294a", "ma": 250}
        self.assertEqual(401, self.call("POST", "/api/usb/measured", body)[0].status)
        self.change_passwords()
        self.assertEqual(200, self.call("POST", "/api/usb/measured", body)[0].status)
        found = json.loads(self.call("GET", "/api/overview")[1])
        self.assertEqual(250, found["usb_budget"]["used_ma"])
        self.assertTrue(found["usb"][0]["power"][0]["measured"])
        self.assertEqual(400, self.call("POST", "/api/usb/measured", {"id": "nonsense!", "ma": 1})[0].status)
        self.assertEqual(200, self.call("POST", "/api/usb/measured", {"id": "03c3:294a"})[0].status)
        self.assertEqual({}, self.state["usb_ma"])

    def test_one_name_for_heading_hostname_and_hotspot(self):
        self.change_passwords()
        self.assertEqual(200, self.call("POST", "/api/settings", {"name": "North  Rig"})[0].status)
        self.assertEqual("North Rig", json.loads(self.call("GET", "/api/overview")[1])["name"])
        self.assertEqual("north-rig", self.net.hostname())
        self.assertEqual("North Rig", self.state["hotspot_ssid"])
        self.assertEqual(400, self.call("POST", "/api/settings", {"name": "---"})[0].status)

    def test_diagnostics_need_a_login_and_leave_out_secrets(self):
        self.assertEqual(401, self.call("GET", "/api/diagnostics")[0].status)
        self.change_passwords()
        self.state.update(site={"lat": 41.2345, "lon": -75.5}, sites=[])
        with mock.patch.object(diagnostics, "COMMANDS", (("x", ["echo", "hello-log someone@example.com someone@ https://login.tailscale.com/a/abc123"]),
                                                        ("y", ["no-such-program"]))):
            response, data = self.call("GET", "/api/diagnostics")
        self.assertEqual(200, response.status)
        text = gzip.decompress(data).decode()
        self.assertIn("hello-log", text)
        self.assertIn("not available", text)
        for secret in (self.state["admin_hash"], "41.2345", "admin_hash", "someone", "abc123"):
            self.assertNotIn(secret, text)


class CollisionTests(Base):
    def test_a_second_exposure_on_top_of_the_first_is_noticed(self):
        devices = Devices(self.state, CATALOG, "", os.path.join(self.dir.name, "r.json"))
        said = []
        devices.notify = lambda text, kind="info": said.append(text)

        def tell(state, left):
            devices.handle(ET.fromstring(f"<setNumberVector device='Cam' name='CCD_EXPOSURE' state='{state}'>"
                                         f"<oneNumber name='CCD_EXPOSURE_VALUE'>{left}</oneNumber></setNumberVector>"))

        for state, left in (("Busy", 10), ("Busy", 9), ("Ok", 0), ("Busy", 30), ("Busy", 29)):
            tell(state, left)
        self.assertEqual([], devices.warnings())
        tell("Busy", 60)
        self.assertEqual(1, len(devices.warnings()))
        self.assertEqual(1, len(said))


class HealthTests(unittest.TestCase):
    def test_levels(self):
        def levels(flags, heat, free):
            return [h["level"] for h in Health(lambda: flags, lambda: heat, lambda: free * 1024 ** 3, lambda: {}).report()]
        self.assertEqual(["ok", "ok", "ok"], levels(0, 40, 50))
        self.assertEqual(["wait", "wait", "wait"], levels(0x50000, 75, 2))
        self.assertEqual(["bad", "bad", "bad"], levels(0x1, 85, 0.5))
        self.assertEqual(["ok", "ok"], [h["level"] for h in
                                        Health(lambda: None, lambda: 40, lambda: 50 * 1024 ** 3, lambda: {}).report()][:2])

    def test_the_board_and_what_it_gives_usb(self):
        with tempfile.TemporaryDirectory() as sys:
            self.assertEqual("other", board(sys))
        self.assertEqual({"limit_ma": 1200, "volts": None}, read_usb_supply("pi4"))
        self.assertEqual({"limit_ma": None, "volts": None}, read_usb_supply("other"))
        for found in vendors_here("x86_64").values():  # a PC's libraries, never the Pi's
            self.assertFalse([f for f in found["files"] if "aarch64" in f[1]])
        self.assertIn("zwo", vendors_here("aarch64"))

    def test_without_wifi_it_stays_wired(self):
        backend = FakeBackend()
        backend.wifi = False
        with tempfile.TemporaryDirectory() as folder:
            controller = Controller(backend, State(os.path.join(folder, "s.json")))
            controller.boot()
            controller.switch("hotspot")
            controller.tick()
        self.assertEqual(("wired", None), (controller.mode, backend.active))

    def test_network_links(self):
        report = Health(lambda: None, lambda: None, lambda: 50 * 1024 ** 3,
                        lambda: {"wlan0": True, "eth0": False}).report()
        self.assertEqual([("Wi-Fi", "ok"), ("No cable", "off")], [(h["text"], h["level"]) for h in report[1:]])

    def test_what_is_in_each_usb_socket(self):
        with tempfile.TemporaryDirectory() as sys:
            def put(path, text=""):
                os.makedirs(os.path.dirname(os.path.join(sys, path)), exist_ok=True)
                with open(os.path.join(sys, path), "w") as f:
                    f.write(text)

            def device(name, product, kind="00"):
                for key, value in (("idVendor", "1234"), ("product", product), ("bDeviceClass", kind)):
                    put(f"bus/usb/devices/{name}/{key}", value)

            usb = "bus/usb/devices"
            put("firmware/devicetree/base/model", "Raspberry Pi 5 Model B")
            for bus, speed in (("1", "480"), ("2", "5000")):
                put(f"{usb}/usb{bus}/speed", speed)
            put(f"{usb}/2-0:1.0/usb2-port1/x")
            put(f"{usb}/1-0:1.0/usb1-port2/x")
            os.makedirs(os.path.join(sys, usb, "1-0:1.0/usb1-port1"))
            os.symlink(os.path.join(sys, usb, "2-0:1.0/usb2-port1"), os.path.join(sys, usb, "1-0:1.0/usb1-port1/peer"))
            device("2-1", "Big Camera")  # USB 3, with a hub of its own on the USB 2 side
            device("1-1", "Hub", "09")
            device("1-1.2", "Serial")
            device("1-2", "Guide Camera")
            self.assertEqual([("USB 3 (1)", ["Big Camera", "Serial"]), ("USB 2 (1)", ["Guide Camera"])],
                             [(s["port"], s["devices"]) for s in read_usb(sys)])
            for name, ma, attributes in (("2-1", "896mA", "80"), ("1-1", "100mA", "c0"),
                                         ("1-1.2", "500mA", "80"), ("1-2", "500mA", "80")):
                put(f"{usb}/{name}/bMaxPower", ma)
                put(f"{usb}/{name}/bmAttributes", attributes)
            sockets = read_usb(sys)
            # what is behind the self-powered hub does not draw on the Pi
            self.assertEqual([[896, 100], [500]], [[d["ma"] for d in s["power"]] for s in sockets])
            self.assertEqual([["2-1", "1-1"], ["1-2"]], [s["ids"] for s in sockets])
            self.assertEqual([False, False], [s["drive"] for s in sockets])
            put(f"{usb}/1-2/1-2:1.0/bInterfaceClass", "08")
            self.assertEqual([False, True], [s["drive"] for s in read_usb(sys)])

            switch = "bus/usb/devices/2-0:1.0/usb2-port1/disable"
            put(switch)
            seen = []
            clock = mock.Mock(sleep=lambda wait: seen.append(open(os.path.join(sys, switch)).read()))
            with mock.patch("cosmostro.health.time", clock):  # not the time other threads use
                reset_usb(["2-1"], sys)
            with open(os.path.join(sys, switch)) as f:
                self.assertEqual((["1"], "0"), (seen, f.read()))  # off while waiting, then on
            # A Pi 4's own hub says it has its own supply: what is behind it still draws on the Pi.
            put("firmware/devicetree/base/model", "Raspberry Pi 4 Model B")
            for key, value in (("idVendor", "2109"), ("idProduct", "3431"), ("bmAttributes", "e0")):
                put(f"{usb}/1-1/{key}", value)
            self.assertEqual([[896, 500], [500]], [[d["ma"] for d in s["power"]] for s in read_usb(sys)])
            put("firmware/devicetree/base/model", "Some Mini PC")
            # any computer: each port with something in it, a blue pair counted once
            self.assertEqual([("USB", ["2-1", "1-1"]), ("USB", ["1-2"])],
                             [(s["kind"], s["ids"]) for s in read_usb(sys)])


class IndiProxyTests(unittest.TestCase):
    IMAGE = bytes(range(256)) * 4000

    def setUp(self):
        patcher = mock.patch.object(indiproxy, "fpack", fake_fpack)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_image_arrives_identical_and_smaller(self):
        stream = b"<defTextVector/>\n" + blob_message(self.IMAGE) + b"<setNumberVector/>\n"
        for chunk in (7, 4096, len(stream)):
            rewriter = indiproxy.Rewriter()
            out = b"".join(rewriter.feed(stream[i:i + chunk])
                           for i in range(0, len(stream), chunk))
            self.assertLess(len(out), len(stream) // 10)
            self.assertEqual(self.IMAGE, unpack(out))
            self.assertIn(b"format='.fits.fz'", out)
            self.assertIn(b"size='%d'" % len(self.IMAGE), out)
            self.assertTrue(out.startswith(b"<defTextVector/>"))
            self.assertTrue(out.endswith(b"<setNumberVector/>\n"))

    def test_short_size_is_only_on_request(self):
        out = indiproxy.rewrite(blob_message(self.IMAGE), short_size=True)
        self.assertIn(b"size='%d'" % len(fake_fpack(self.IMAGE)), out)
        self.assertEqual(self.IMAGE, unpack(out))

    def test_leaves_alone_what_is_already_compressed_or_random(self):
        for message in (blob_message(self.IMAGE, b".fits.fz"), blob_message(os.urandom(5000)),
                        blob_message(self.IMAGE, b".stream_jpg")):
            self.assertEqual(message, indiproxy.rewrite(message))

    def test_relay_over_ipv6(self):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        listener = indiproxy.listen("::1", 0)
        self.addCleanup(listener.close)
        threading.Thread(target=indiproxy.serve, daemon=True,
                         args=(listener, server.getsockname(), lambda: [])).start()
        client = socket.create_connection(("::1", listener.getsockname()[1]), timeout=5)
        self.addCleanup(client.close)
        upstream = server.accept()[0]
        self.addCleanup(upstream.close)
        client.sendall(b"<getProperties version='1.7'/>")
        self.assertEqual(b"<getProperties version='1.7'/>", upstream.recv(100))
        upstream.sendall(blob_message(self.IMAGE))
        received = b""
        while b"</setBLOBVector>" not in received:
            received += client.recv(65536)
        self.assertEqual(self.IMAGE, unpack(received))


def eventually(check, seconds=4):
    for _ in range(int(seconds / 0.02)):
        if check():
            return True
        time.sleep(0.02)
    return False


class DeviceTests(Base):
    def setUp(self):
        super().setUp()
        self.indi = FakeIndi()
        self.addCleanup(self.indi.server.close)
        self.running = os.path.join(self.dir.name, "running.json")

    def manager(self):
        d = Devices(self.state, CATALOG, "", self.running, self.indi.address)
        d.command = self.indi.command
        stop = threading.Event()
        threading.Thread(target=d.run, args=(stop,), daemon=True).start()
        self.addCleanup(stop.set)
        self.assertTrue(eventually(d.online))
        return d

    def test_add_connect_change_and_remove(self):
        d = self.manager()
        d.start_driver("indi_simulator_ccd")
        self.assertTrue(eventually(lambda: "CCD Simulator" in d.devices
                                   and "CCD_CONTROLS" in d.devices["CCD Simulator"]))
        d.connect("CCD Simulator", True)
        self.assertTrue(eventually(lambda: d.summary()["devices"][0]["connected"]))
        d.set_property("CCD Simulator", "CCD_CONTROLS", {"Gain": "200"})
        self.assertTrue(eventually(lambda: d.devices["CCD Simulator"]["CCD_CONTROLS"]
                                   ["elements"]["Gain"]["value"] == "200"))
        d.stop_driver("indi_simulator_ccd")
        self.assertTrue(eventually(lambda: not d.devices))
        self.assertNotIn("indi_simulator_ccd", self.state["indi_drivers"])

    def test_restores_drivers_and_connections_after_a_restart(self):
        self.state.update(indi_drivers=["indi_simulator_ccd"], indi_connect=["CCD Simulator"])
        d = self.manager()
        self.assertTrue(eventually(lambda: [x["connected"] for x in d.summary()["devices"]]
                                   == [True]))
        self.assertEqual(["indi_simulator_ccd"], self.indi.drivers)

    def test_refuses_bad_requests(self):
        d = self.manager()
        with self.assertRaises(NetError):
            d.start_driver("x\nstop indi_simulator_ccd")
        d.start_driver("indi_simulator_ccd")
        self.assertTrue(eventually(lambda: "CCD_CONTROLS" in d.devices.get("CCD Simulator", {})))
        with self.assertRaises(NetError):
            d.set_property("CCD Simulator", "CCD_CONTROLS", {"Gain": "lots"})

    def test_follows_the_cameras_exposures(self):
        d = Devices(self.state, CATALOG, "", self.running, self.indi.address)

        def send(state, left):
            d.handle(ET.fromstring(
                "<setNumberVector device='Cam' name='CCD_EXPOSURE' state='%s'><oneNumber"
                " name='CCD_EXPOSURE_VALUE'>%s</oneNumber></setNumberVector>" % (state, left)))
        self.assertIsNone(d.exposure("Cam"))
        send("Busy", 2)
        send("Busy", 1)  # the countdown does not restart it
        self.assertEqual((True, 2.0, None),
                         tuple(d.exposure("Cam")[k] for k in ("busy", "duration", "done_age")))
        send("Ok", 0)
        self.assertFalse(d.exposure("Cam")["busy"])
        self.assertLess(d.exposure("Cam")["done_age"], 5)
        send("Alert", 0)
        self.assertTrue(d.exposure("Cam")["failed"])

    def test_accepts_sexagesimal_numbers(self):
        self.assertEqual("5.5", number("5:30:00"))
        self.assertEqual("-0.5", number("-00:30"))
        self.assertEqual("120", number("120"))
        for bad in ("", "1:2:3:4", "north"):
            with self.assertRaises(ValueError):
                number(bad)

    def test_catalog_from_indi_xml(self):
        with open(os.path.join(self.dir.name, "a.xml"), "w") as f:
            f.write("<driversList><devGroup group='CCDs'><device label='ZWO CCD'>"
                    "<driver name='ZWO CCD'>indi_asi_ccd</driver></device></devGroup></driversList>")
        self.assertEqual([{"driver": "indi_asi_ccd", "label": "ZWO CCD", "group": "CCDs"}],
                         load_catalog(self.dir.name))


class GuiderTests(Base):
    def setUp(self):
        super().setUp()
        self.phd = FakePhd2(self.dir.name)
        self.addCleanup(self.phd.server.close)
        self.g = Guider(self.phd.address, self.phd.config, self.phd.restart)
        self.g.retry_delay = 0.1
        stop = threading.Event()
        threading.Thread(target=self.g.run, args=(stop,), daemon=True).start()
        self.addCleanup(stop.set)
        self.assertTrue(eventually(lambda: self.g.sock))

    def test_stopping_lasts_until_the_frame_in_progress_is_done(self):
        self.g.select(300, 200)
        self.g.action("guide")
        self.assertTrue(eventually(lambda: self.g.state == "Guiding"))
        self.phd.stop_delay = 0.5
        self.g.action("stop")
        self.assertTrue(self.g.activity()["stopping"])  # PHD2 has answered but not finished
        self.assertTrue(eventually(lambda: not self.g.summary()["stopping"]))
        self.assertEqual("Stopped", self.g.state)

    def test_select_guide_and_dither(self):
        self.g.select(300, 200)
        self.g.action("guide")
        self.assertTrue(eventually(lambda: len(self.g.summary()["steps"]) > 1))
        self.g.action("dither")
        self.g.action("stop")
        self.assertTrue(eventually(lambda: self.g.state == "Stopped"))
        methods = [m for m, _ in self.phd.requests]
        self.assertEqual(["set_lock_position", "guide", "dither", "stop_capture"], methods)

    def test_frame_becomes_a_small_png_and_the_file_is_removed(self):
        result = self.g.frame()
        self.assertEqual(2, result["step"])
        self.assertTrue(result["image"].startswith("data:image/png;base64,"))
        self.assertEqual([], [f for f in os.listdir(self.dir.name) if f.startswith("save_")])

    def test_stars_are_where_they_should_be(self):
        width, height, pixels = read_fits(fits_frame())
        x, y = STARS[0]
        self.assertGreater(pixels[y * width + x], 25000)
        self.assertLess(pixels[0], 1200)
        self.assertEqual(b"\x89PNG", stretched_png(width, height, pixels)[0][:4])

    def test_setup_stops_phd2_and_keeps_calibration(self):
        with open(self.phd.config, "w") as f:
            f.write("ConfigVersion=2001\n[profile/1/scope]\nCalStepDuration=750\n")
        self.g.setup("ZWO CCD ASI120", "EQMod Mount", 3.75, 240)
        with open(self.phd.config) as f:
            saved = f.read()
        self.assertEqual(["stop", "start"], self.phd.restarts)
        for line in ("CalStepDuration=750", "LastMenuChoice=INDI Camera [ZWO CCD ASI120]",
                     "focalLength=240", "INDIport=7624", "ServerMode=1"):
            self.assertIn(line, saved)
        self.assertEqual(saved, merge_settings(saved, equipment_settings(
            "ZWO CCD ASI120", "EQMod Mount", 3.75, 240)))

    def test_profiles_keep_their_own_equipment_and_calibration(self):
        with open(self.phd.config, "w") as f:
            f.write("ConfigVersion=2001\ncurrentProfile=1\n")
        self.g.setup("ASI120", "EQMod Mount", 3.75, 240, name="Guide scope")
        with open(self.phd.config, "a") as f:
            f.write("[profile/1/scope/calibration]\nxAngle=1.5\n[profile/1/guider]\nsearch=15\n")
        self.g.change_profile("copy", 1, "Off axis")
        self.g.setup("ASI120", "EQMod Mount", 3.75, 2032, binning=2)
        found = self.g.profiles()
        self.assertEqual(2, found["current"])
        self.assertEqual([("Guide scope", 240, 1), ("Off axis", 2032, 2)],
                         [(p["name"], p["focal_length"], p["binning"]) for p in found["profiles"]])
        with open(self.phd.config) as f:
            saved = f.read()
        self.assertIn("[profile/1/scope/calibration]", saved)
        self.assertNotIn("[profile/2/scope/calibration]", saved)
        self.assertIn("[profile/2/guider]", saved)
        self.g.change_profile("new", 2, "Spare")
        self.assertNotIn("[profile/3/guider]", open(self.phd.config).read())
        with self.assertRaises(NetError):
            self.g.change_profile("new", 3, "guide SCOPE")
        self.g.change_profile("select", 1)
        self.g.change_profile("delete", 1)
        self.assertEqual([2, 3], [p["id"] for p in self.g.profiles()["profiles"]])
        self.assertEqual(2, self.g.profiles()["current"])
        self.g.change_profile("delete", 2)
        with self.assertRaises(NetError):
            self.g.change_profile("delete", 3)

    def test_st4_setup_uses_the_camera_port_and_the_mount_only_for_pointing(self):
        st4 = equipment_settings("QHY5", "EQMod Mount", 5.2, 240, True)["profile/1/scope"]
        self.assertEqual({"LastMenuChoice": "On-camera",
                          "LastAuxMenuChoice": "INDI Mount [EQMod Mount]"}, st4)
        alone = equipment_settings("QHY5", "", 5.2, 240, True)["profile/1/scope"]
        self.assertEqual("None", alone["LastAuxMenuChoice"])
        pulse = equipment_settings("QHY5", "EQMod Mount", 5.2, 240)["profile/1/scope"]
        self.assertEqual("None", pulse["LastAuxMenuChoice"])  # a stale one is cleared

    def test_builds_a_dark_library(self):
        self.g.scratch = self.dir.name
        folder = os.path.join(self.dir.name, "darks_defects")
        self.g.build_darks(1000, 2000, 3)
        self.assertTrue(eventually(lambda: not self.g.darks["running"], 60))
        self.assertEqual(6, self.g.darks["done"], self.g.darks["message"])
        with open(os.path.join(folder, "PHD2_dark_lib_1.fit"), "rb") as f:
            saved = f.read()
        self.assertEqual(2, saved.count(b"EXPOSURE="))
        self.assertEqual(0, len(saved) % 2880)
        self.assertEqual(read_fits(fits_frame()), read_fits(saved))  # average of equals
        self.assertEqual([], [n for n in os.listdir(self.dir.name) if n.startswith("cosmostro-")])

    def test_failed_dark_build_keeps_the_old_library(self):
        folder = os.path.join(self.dir.name, "darks_defects")
        os.mkdir(folder)
        library = os.path.join(folder, "PHD2_dark_lib_1.fit")
        with open(library, "w") as f:
            f.write("old")
        self.g.scratch = self.dir.name
        self.g.build_darks(1000, 3000, 50)
        self.g.cancel_darks()
        self.assertTrue(eventually(lambda: not self.g.darks["running"], 60))
        with open(library) as f:
            self.assertEqual("old", f.read())

    def test_warns_about_darks_clipped_to_black(self):
        self.assertIn("Warning", clipped_warning([(1000, 4, 1, array("H", [0, 0, 0, 7]))]))
        self.assertEqual("", clipped_warning([(1000, 4, 1, array("H", [0, 0, 5, 7]))]))

    def test_averaging(self):
        self.assertEqual([2, 65535], list(average([[1, 65535], [2, 65535]])))

    def test_imports_darks_taken_elsewhere(self):
        self.g.scratch = self.dir.name
        for _ in range(2):
            self.g.add_dark(dark_file(1.5))
        self.g.add_dark(dark_file(3))
        self.assertIn("2 exposures", self.g.finish_import())
        with open(os.path.join(self.dir.name, "darks_defects", "PHD2_dark_lib_1.fit"), "rb") as f:
            saved = f.read()
        self.assertIn(b"1.5", saved[:2880])
        self.assertEqual(read_fits(fits_frame()), read_fits(saved))

    def test_refuses_lights_and_mismatched_darks(self):
        with self.assertRaises(NetError):
            self.g.add_dark(dark_file(1, frame="Light"))
        self.g.scratch = self.dir.name
        self.g.add_dark(write_dark_library([(1000, 4, 4, array("H", range(16)))], 1))
        with self.assertRaises(NetError):
            self.g.add_dark(dark_file(1))
        with self.assertRaises(NetError):  # not the guide camera's size
            self.g.finish_import()

    def lose_the_camera(self):
        self.phd._event("GuidingStopped")
        self.phd._event("Alert", Msg="INDI camera disconnected\nPlease re-connect the camera.")

    def test_reconnects_and_resumes_guiding_after_a_loss(self):
        self.g.action("guide")
        self.assertTrue(eventually(lambda: self.g.state == "Guiding"))
        self.phd.guiding = False
        self.lose_the_camera()
        self.assertTrue(eventually(lambda: len(self.phd.requests) >= 3, 15))
        self.assertEqual(["guide", "set_connected", "guide"], [m for m, _ in self.phd.requests])

    def test_stops_a_dead_capture_before_reconnecting_and_loops_again(self):
        self.g.action("loop")
        self.assertTrue(eventually(lambda: self.g.state == "Looping"))
        self.phd.looping, self.phd.busy_after_loss = False, True
        self.phd._event("Alert", Msg="INDI camera disconnected")
        self.assertTrue(eventually(lambda: len(self.phd.requests) >= 5, 15))
        self.assertEqual(["loop", "set_connected", "stop_capture", "set_connected", "loop"],
                         [m for m, _ in self.phd.requests])

    def test_keeps_the_steps_of_the_latest_calibration(self):
        for _ in range(2):  # a new calibration replaces the old one
            self.g.action("guide")
        self.assertTrue(eventually(lambda: self.g.state == "Guiding"))
        points = self.g.summary()["calibration"]
        self.assertEqual(20, len(points))
        self.assertEqual(["West", "East", "North", "South"],
                         list(dict.fromkeys(p["dir"] for p in points)))

    def test_log_counts_looping_frames_on_one_line(self):
        self.g.action("loop")
        self.assertTrue(eventually(lambda: self.g.summary()["frames"] > 3))
        loop = [e for e in self.g.summary()["log"] if e["text"].startswith("Looping: frame")]
        self.assertEqual(1, len(loop))

    def test_a_loss_while_idle_does_not_start_guiding(self):
        self.phd._event("Alert", Msg="INDI server disconnected")
        self.assertTrue(eventually(lambda: self.phd.requests, 15))
        self.assertTrue(eventually(lambda: not self.g.lost.is_set()))
        self.assertEqual(["set_connected"], [m for m, _ in self.phd.requests])

    def test_a_phd2_that_stops_answering_is_restarted(self):
        self.phd.stuck, self.g.connect_timeout = True, 0.3
        with self.assertRaises(NetError):
            self.g._connect()
        self.assertEqual(["stop", "start"], self.phd.restarts[:2])
        self.assertTrue(self.g.lost.is_set())

    def test_device_names_cannot_inject_settings(self):
        with self.assertRaises(NetError):
            self.g.setup("x\nServerMode=0", "m", 3.75, 240)


class Forward6Tests(unittest.TestCase):
    def test_ipv6_reaches_an_ipv4_only_service_on_the_same_port(self):
        service = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(service.close)
        port = service.getsockname()[1]
        listener = indiproxy.listen("::", port, False)
        self.addCleanup(listener.close)
        threading.Thread(target=indiproxy.serve, daemon=True,
                         args=(listener, ("127.0.0.1", port), lambda: [], False)).start()
        client = socket.create_connection(("::1", port), timeout=5)
        self.addCleanup(client.close)
        upstream = service.accept()[0]
        self.addCleanup(upstream.close)
        message = blob_message(IndiProxyTests.IMAGE)
        upstream.sendall(message)
        received = b""
        while len(received) < len(message):
            received += client.recv(65536)
        self.assertEqual(message, received)  # passed through, not rewritten


class DeadPeerTests(unittest.TestCase):
    def test_keepalive_is_switched_on(self):
        with socket.socket() as s:
            indiproxy.notice_dead_peers(s)
            self.assertTrue(s.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE))


class DriverTests(unittest.TestCase):
    def driver(self, port=0):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = os.path.join(folder.name, "relay.json")
        relay = indiproxy.Relay(("127.0.0.1", 1), lambda: [])
        self.addCleanup(relay.stop)
        return indiproxy.Driver(relay, self.config, port or self.free_port())

    def free_port(self):
        with socket.create_server(("::", 0), family=socket.AF_INET6) as s:
            return s.getsockname()[1]

    def send(self, driver, name, **values):
        kind = "Number" if name == "RELAY_PORT" else "Switch"
        xml = "<new%sVector device='Compression Relay' name='%s'>%s</new%sVector>" % (
            kind, name, "".join("<one%s name='%s'>%s</one%s>" % (kind, k, v, kind)
                                for k, v in values.items()), kind)
        return driver.handle(ET.fromstring(xml))

    def answers(self, port):
        time.sleep(0.7)
        return indiproxy.port_in_use(port)

    def test_answers_like_an_indi_driver_and_disconnect_does_not_stop_it(self):
        driver = self.driver()
        source = io.BufferedReader(io.BytesIO(
            b'<getProperties version="1.7"/>'
            b'<getProperties version="1.7" device="Another"/>'))
        sink = io.BytesIO()
        indiproxy.run_driver(source, sink, driver)
        replies = list(ET.fromstring(b"<r>%s</r>" % sink.getvalue()))
        self.assertEqual(list(indiproxy.Driver.NAMES), [r.get("name") for r in replies])
        self.send(driver, "CONNECTION", DISCONNECT="On")
        self.assertTrue(self.answers(driver.settings["port"]))

    def test_can_be_disabled_enabled_and_stays_that_way(self):
        driver = self.driver()
        port = driver.settings["port"]
        self.assertTrue(self.answers(port))
        self.send(driver, "RELAY_ENABLE", DISABLED="On")
        self.assertFalse(self.answers(port))
        again = indiproxy.Driver(driver.relay, self.config, 1)  # as after a restart
        self.assertEqual((False, port), (again.settings["enabled"], again.settings["port"]))
        self.send(again, "RELAY_ENABLE", ENABLED="On")
        self.assertTrue(self.answers(port))

    def test_port_can_move_but_not_onto_something_else(self):
        driver = self.driver()
        first, second = driver.settings["port"], self.free_port()
        self.send(driver, "RELAY_PORT", PORT=second)
        self.assertTrue(self.answers(second))
        self.assertFalse(self.answers(first))
        with socket.create_server(("0.0.0.0", 0)) as other:
            reply = self.send(driver, "RELAY_PORT", PORT=other.getsockname()[1])
            self.assertIn("already in use", reply)
            self.assertIn("Alert", reply)
        self.assertEqual(second, driver.settings["port"])
        self.assertTrue(self.answers(second))
        self.assertIn("not changed", self.send(driver, "RELAY_PORT", PORT=1))  # the server's own

    def test_taken_port_at_start_is_reported_not_fatal(self):
        with socket.create_server(("0.0.0.0", 0)) as other:
            driver = self.driver(other.getsockname()[1])
            out = driver.handle(ET.fromstring("<getProperties version='1.7'/>"))
        self.assertIn("[ERROR]", out)
        self.assertIsNone(driver.relay.listener)

    def test_installed_under_its_driver_name_it_relays_and_speaks_indi(self):
        with tempfile.TemporaryDirectory() as folder, \
                socket.create_server(("127.0.0.1", 0)) as server, \
                socket.create_server(("::", 0), family=socket.AF_INET6) as spare:
            path = os.path.join(folder, "indi_zrelay")
            shutil.copy(indiproxy.__file__, path)
            port = spare.getsockname()[1]
            spare.close()
            environment = dict(os.environ, ZRELAY_LISTEN=str(port),
                               ZRELAY_SERVER="127.0.0.1:%d" % server.getsockname()[1],
                               ZRELAY_CONFIG=os.path.join(folder, "relay.json"),
                               PATH=folder + os.pathsep + os.environ["PATH"])
            with open(os.path.join(folder, "fpack"), "w") as f:  # any FITS-looking output
                f.write("#!%s\nimport sys\nsys.stdin.buffer.read()\n"
                        "sys.stdout.write('SIMPLE')\n" % sys.executable)
            os.chmod(os.path.join(folder, "fpack"), 0o755)
            driver = subprocess.Popen([sys.executable, path], env=environment,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            try:
                driver.stdin.write(b'<getProperties version="1.7"/>')
                driver.stdin.flush()
                self.assertIn(b"defSwitchVector", driver.stdout.readline())
                with socket.create_connection(("::1", port), timeout=5) as client:
                    upstream = server.accept()[0]
                    with upstream:
                        upstream.sendall(blob_message(b"SIMPLE  =                    T".ljust(80)
                                                      + b"BITPIX  =                    8".ljust(80)
                                                      + IndiProxyTests.IMAGE))
                        received = b""
                        while b"</setBLOBVector>" not in received:
                            received += client.recv(65536)
                self.assertIn(b".fits.fz", received)
                driver.stdin.close()
                self.assertEqual(0, driver.wait(10))
            finally:
                driver.kill()
                driver.wait()
                driver.stdout.close()


@unittest.skipUnless(shutil.which("fpack") and shutil.which("funpack"), "needs CFITSIO's tools")
class FpackTests(unittest.TestCase):
    """The real tools: every pixel must come back, including floating point ones."""

    def test_pixels_survive(self):
        for bitpix, pixel in ((8, lambda n: bytes([12 + n % 5])),
                              (16, lambda n: (1200 + n % 17).to_bytes(2, "big")),
                              (-32, lambda n: struct.pack(">f", 1000.125 + n % 13 / 7))):
            cards = ["SIMPLE  =                    T", "BITPIX  = %20d" % bitpix,
                     "NAXIS   =                    2", "NAXIS1  =                  640",
                     "NAXIS2  =                  480", "END"]
            data = b"".join(pixel(n) for n in range(640 * 480))
            raw = "".join(c.ljust(80) for c in cards).ljust(2880).encode() + data \
                + bytes(-len(data) % 2880)
            packed = indiproxy.fpack(raw)
            self.assertLess(len(packed), len(raw), bitpix)
            back = subprocess.run(["funpack", "-S", "-"], input=packed, capture_output=True,
                                  check=True).stdout
            self.assertEqual(raw[2880:], back[2880:], bitpix)


class GuideViewTests(unittest.TestCase):
    def test_width_at_half_height(self):
        self.assertAlmostEqual(2.0, phd2.fwhm([10, 10, 60, 110, 60, 10, 10]))
        self.assertIsNone(phd2.fwhm([10, 10, 10]))
        self.assertIsNone(phd2.fwhm([110, 60, 10]))  # cut off by the edge

    def test_close_up_takes_the_row_through_the_star(self):
        view = phd2.star_view(3, 3, array("H", [0, 0, 0, 10, 200, 10, 0, 0, 0]), [1.0, 1.2])
        self.assertEqual([10, 200, 10], view["profile"])
        self.assertTrue(view["image"].startswith("data:image/png;base64,"))

    def test_only_other_computers_count_as_clients(self):
        def row(local, remote, state="01"):
            return "  0: %s:1130 %s:C000 %s 0\n" % (local, remote, state)
        v4 = "header\n" + row("0100007F", "0100007F") + row("0104A8C0", "1404A8C0") \
            + row("0104A8C0", "1504A8C0", "06") + row("00000000", "00000000", "0A")
        zero, mapped = "0" * 32, "0000000000000000FFFF00000100007F"
        v6 = "header\n" + row(zero, "00000000000000000000000001000000") + row(zero, mapped) \
            + row(zero, "736F63FD00006F6D0000000002000000")
        with tempfile.TemporaryDirectory() as folder:
            paths = [os.path.join(folder, n) for n in ("tcp", "tcp6")]
            for path, text in zip(paths, (v4, v6)):
                with open(path, "w") as f:
                    f.write(text)
            with mock.patch.object(phd2, "PROC_TCP", paths):
                self.assertEqual(["192.168.4.20", "fd63:6f73:6d6f::2"], phd2.remote_clients(4400))
                with open(paths[0], "a") as f:  # left the network: we keep resending
                    f.write("  9: 0104A8C0:1130 D004A8C0:C000 01 0:3BA2 01:00E8 00000059 0\n")
                self.assertEqual(["192.168.4.20", "fd63:6f73:6d6f::2"], phd2.remote_clients(4400))


class GateTests(unittest.TestCase):
    def test_only_signed_in_devices_are_routed(self):
        sent = []
        backend = nm.NMBackend.__new__(nm.NMBackend)
        backend.signed_in = {}
        backend._served_interfaces = lambda: [("wlan0", "x")]
        with mock.patch.object(nm, "run", lambda *a, **k: sent.append(a[1]) or ""):
            backend.grant_internet("aa:bb:cc:dd:ee:ff")
            self.assertIn("ether saddr aa:bb:cc:dd:ee:ff return", sent[-1])
            self.assertIn("reject", sent[-1])
            backend.revoke_internet()
            self.assertNotIn("ether saddr", sent[-1])
            backend._served_interfaces = lambda: []
            backend._gate()
            self.assertNotIn("reject", sent[-1])


class WipeTests(unittest.TestCase):
    def test_nothing_configured_survives(self):
        sent, folder = [], tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        data, settings = os.path.join(folder, "PHD2"), os.path.join(folder, "profile")
        os.makedirs(data)
        open(settings, "w").close()

        def fake(*args, **kwargs):
            sent.append(args)
            return "cosmo-hotspot:802-11-wireless\nFromImager:802-11-wireless\nnetplan-eth0:802-3-ethernet\n" \
                if args[:3] == ("nmcli", "-t", "-f") else ""
        backend = nm.NMBackend()
        backend.raspi_config = lambda: True
        with mock.patch.object(nm, "run", fake), mock.patch.object(nm, "WIPE", [data, settings, folder + "/no"]):
            backend.factory_reset()
        self.assertEqual([False, False], [os.path.exists(data), os.path.exists(settings)])
        self.assertEqual([("nmcli", "connection", "delete", "id", "FromImager")],
                         [a for a in sent if "delete" in a])
        self.assertEqual(("systemctl", "stop", "cosmostro-guider"), sent[0])
        self.assertIn(("raspi-config", "nonint", "do_wifi_country", "US"), sent)


class VendorTests(unittest.TestCase):
    def test_nothing_is_installed_unless_every_file_is_the_one_expected(self):
        import hashlib
        from cosmostro.vendor import Vendors
        with tempfile.TemporaryDirectory() as root:
            wanted = {"x": {"label": "X", "links": [("/lib/a.so", "a.so.1")], "files": [
                ("a", "/lib/a.so.1", hashlib.sha256(b"one").hexdigest(), None),
                ("r", "/lib/rules", hashlib.sha256(b"/lib/fw").hexdigest(), ("/lib/fw", "/usr/lib/fw"))]}}
            served = {"a": b"one", "r": b"tampered"}
            v = Vendors(root, served.__getitem__, lambda: True, lambda: None, wanted)
            job = {"running": True, "done": 0, "error": ""}
            v._load("x", job)
            self.assertIn("nothing was installed", job["error"])
            self.assertEqual([], os.listdir(root))
            served["r"] = b"/lib/fw"
            job = {"running": True, "done": 0, "error": ""}
            v._load("x", job)
            self.assertEqual("", job["error"])
            self.assertTrue(v.installed("x"))
            with open(root + "/lib/rules", "rb") as f:
                self.assertEqual(b"/usr/lib/fw", f.read())
            v.online_now = lambda: False
            with self.assertRaises(NetError):
                v.load("x")


class HelperTests(unittest.TestCase):
    def test_only_local_clients(self):
        nets = ["2001:db8:1::5/64"]
        self.assertTrue(client_allowed("fe80::1%wlan0", nets))
        self.assertTrue(client_allowed("::ffff:192.168.4.20", nets))
        self.assertTrue(client_allowed("2001:db8:1::99", nets))
        self.assertFalse(client_allowed("2606:4700::1111", nets))
        self.assertFalse(client_allowed("8.8.8.8", nets))

    def test_nmcli_escaping(self):
        self.assertEqual(["a:b", "70", "WPA2"], split_terse(r"a\:b:70:WPA2"))
        self.assertEqual(["", "5"], split_terse(":5"))


if __name__ == "__main__":
    unittest.main()
