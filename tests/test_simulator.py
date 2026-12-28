import io
import tempfile
import socket
import time
import unittest
import xml.etree.ElementTree as ET

from cosmostro import focus, simulator
from cosmostro.devices import load_catalog


def optics(*effects):
    return {**simulator.DEFAULTS, **{e: e in effects for e in simulator.EFFECTS}}


def told(driver, text):
    driver.handle(ET.fromstring(text))


class OpticsTests(unittest.TestCase):
    def test_a_donut_is_dark_in_the_middle_and_a_disk_is_not(self):
        ring, disk = simulator.profile(30, 1.0, 0.35), simulator.profile(30, 1.0, 0.0)
        self.assertLess(ring[0], 0.2 * ring[20])  # 10 px out
        self.assertGreater(disk[0], 0.7 * disk[20])

    def test_each_effect_changes_the_defocus_where_it_should(self):
        best, left, right = simulator.DEFAULTS["BEST"], 100, 1180
        self.assertEqual(0, simulator.defocus(optics(), left, 480, best))
        tilted = optics("TILT")
        self.assertGreater(simulator.defocus(tilted, right, 480, best - 300),
                           simulator.defocus(tilted, left, 480, best - 300))
        curved = optics("CURVATURE")
        self.assertGreater(simulator.defocus(curved, left, 100, best), simulator.defocus(curved, 640, 480, best))
        lopsided = optics("LOPSIDED")
        self.assertGreater(simulator.defocus(lopsided, 640, 480, best + 1000),
                           simulator.defocus(lopsided, 640, 480, best - 1000))

    def test_autofocus_finds_focus_with_every_effect_on(self):
        for settings in (optics(), optics("DONUTS", "SEEING"), optics(*simulator.EFFECTS)):
            frames = []

            def sample(position):
                frames.append(position)
                return focus.measure(*simulator.render(settings, position, seed=len(frames)))["fwhm"]

            best = focus.autofocus(27000, 0, simulator.TRAVEL, sample)[0]
            self.assertAlmostEqual(simulator.DEFAULTS["BEST"], best, delta=300)


class DriverTests(unittest.TestCase):
    def driver(self, kind):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return kind(io.StringIO(), folder.name), folder.name

    def connect(self, driver):
        told(driver, "<newSwitchVector device='%s' name='CONNECTION'><oneSwitch name='CONNECT'>On"
                     "</oneSwitch></newSwitchVector>" % driver.device)

    def test_effects_are_switches_that_save(self):
        camera, folder = self.driver(simulator.Camera)
        told(camera, "<getProperties version='1.7'/>")
        sent = camera.out.getvalue()
        self.assertIn('rule="AnyOfMany"', sent)
        for effect in simulator.EFFECTS:
            self.assertIn('name="%s"' % effect, sent)
        self.assertNotIn("CCD_EXPOSURE", sent)  # not before connecting
        told(camera, "<newSwitchVector device='%s' name='SIM_EFFECTS'><oneSwitch name='COMA'>On"
                     "</oneSwitch></newSwitchVector>" % camera.device)
        told(camera, "<newSwitchVector device='%s' name='CONFIG_PROCESS'><oneSwitch name='CONFIG_SAVE'>On"
                     "</oneSwitch></newSwitchVector>" % camera.device)
        again = simulator.Camera(io.StringIO(), folder).settings()
        self.assertTrue(again["COMA"] and again["DONUTS"])

    def test_the_camera_follows_the_focuser_and_the_focuser_has_backlash(self):
        camera, _ = self.driver(simulator.Camera)
        focuser, _ = self.driver(simulator.Focuser)
        self.connect(focuser)

        def move(position):
            told(focuser, "<newNumberVector device='%s' name='ABS_FOCUS_POSITION'><oneNumber"
                          " name='FOCUS_ABSOLUTE_POSITION'>%d</oneNumber></newNumberVector>"
                          % (focuser.device, position))
            end = time.monotonic() + 10
            while focuser.props["ABS_FOCUS_POSITION"]["state"] != "Ok" and time.monotonic() < end:
                time.sleep(0.05)
            return focuser.value("SIM_OPTICAL_POSITION", "STEPS")

        self.assertEqual(28000, move(28000))  # going up, the gears are engaged
        focuser.out.seek(0)
        focuser.out.truncate()
        self.assertEqual(27150, move(27000))  # coming back, the optics lag
        for line in focuser.out.getvalue().splitlines():
            told(camera, line)
        self.assertEqual(27150, camera.position())

    def test_the_telescope_simulator_is_pointed_away_from_the_pole(self):
        camera, _ = self.driver(simulator.Camera)
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        listener.settimeout(5)
        camera.server = listener.getsockname()

        def at(dec, mount="Telescope Simulator"):
            told(camera, "<setNumberVector device='%s' name='EQUATORIAL_EOD_COORD'><oneNumber name='RA'>5</oneNumber>"
                         "<oneNumber name='DEC'>%s</oneNumber></setNumberVector>" % (mount, dec))

        at(90)
        self.assertFalse(camera.aimed)  # not while the camera is not in use
        self.connect(camera)
        connection, _ = listener.accept()
        with connection, connection.makefile() as asked:
            sent = asked.read()
        self.assertIn("name='TRACK'>On<", sent)
        self.assertIn("name='DEC'>0<", sent)
        at(90)  # still on its way: not asked twice
        at(10)
        self.assertFalse(camera.aimed)
        camera.props["SIM_AIM"]["items"]["AIM"][1] = False
        at(90)
        self.assertFalse(camera.aimed)

    def test_the_stars_move_with_the_mount_and_with_the_guide_port(self):
        camera, _ = self.driver(simulator.Camera)
        self.connect(camera)

        def mount(ra, dec):
            told(camera, "<setNumberVector device='Telescope Simulator' name='EQUATORIAL_PE'><oneNumber"
                         " name='RA_PE'>%.8f</oneNumber><oneNumber name='DEC_PE'>%.8f</oneNumber>"
                         "</setNumberVector>" % (ra, dec))
            return camera.sky()

        scale = 206.265 * simulator.PIXEL / 400
        self.assertEqual((0, 0), mount(5.0, 0.0))
        east, north = mount(5.0, 20 / 3600)  # 20 arcseconds north
        self.assertAlmostEqual(20 / scale, north, 2)
        self.assertEqual((0, 0), mount(8.0, 30.0))  # a slew: a new field, stars in place

        told(camera, "<newNumberVector device='%s' name='TELESCOPE_TIMED_GUIDE_WE'><oneNumber"
                     " name='TIMED_GUIDE_W'>200</oneNumber><oneNumber name='TIMED_GUIDE_E'>0</oneNumber>"
                     "</newNumberVector>" % camera.device)
        time.sleep(0.5)
        self.assertAlmostEqual(-0.2 * 0.5 * simulator.SIDEREAL / scale, camera.sky()[0], 2)
        told(camera, "<setSwitchVector device='Telescope Simulator' name='TELESCOPE_PIER_SIDE'>"
                     "<oneSwitch name='PIER_WEST'>On</oneSwitch></setSwitchVector>")
        self.assertAlmostEqual(0.2 * 0.5 * simulator.SIDEREAL / scale, camera.sky()[0], 2)  # turned over
        self.assertEqual("Idle", camera.props["TELESCOPE_TIMED_GUIDE_WE"]["state"])

    def test_the_drivers_are_listed_for_the_devices_page(self):
        names = {d["driver"] for d in load_catalog("simulator-drivers")}
        self.assertEqual({"indi_cosmostro_ccd", "indi_cosmostro_focus"}, names)


if __name__ == "__main__":
    unittest.main()
