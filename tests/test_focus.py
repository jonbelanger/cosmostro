import math
import random
import time
import unittest

from cosmostro.fakeindi import BEST, CAMERA, FOCUSER, HEIGHT, WIDTH, FakeIndi, star_field, star_size
from cosmostro.focus import Focus, autofocus, curve, fit, measure
from cosmostro.netbase import NetError


def hyperbola(position, best=4321.0):
    return math.hypot(3.0, 0.01 * (position - best))


class Measuring(unittest.TestCase):
    def test_fwhm_of_many_stars_and_of_one(self):
        for position in (BEST, BEST + 1000, BEST - 3000):
            for stars in ([(320.4, 240.6, 1.0)], None):
                pixels = star_field(position, *([stars] if stars else []))
                found = measure(WIDTH, HEIGHT, pixels)
                self.assertAlmostEqual(star_size(position), found["fwhm"], delta=0.07 * star_size(position) + 0.2,
                                       msg=(position, stars, found))
                if not stars:
                    self.assertGreaterEqual(found["stars"], 4)

    def test_a_donut_measures_as_its_outer_size(self):
        pixels = star_field(BEST, [])
        for y in range(200, 281):
            for x in range(280, 361):
                if 10 <= math.hypot(x - 320, y - 240) <= 25:
                    pixels[y * WIDTH + x] = 9000
        self.assertAlmostEqual(50, measure(WIDTH, HEIGHT, pixels)["fwhm"], delta=3)

    def test_hot_pixels_and_empty_sky_are_not_stars(self):
        pixels = star_field(BEST, [])
        for spot in (1000, 70000, 200000):
            pixels[spot] = 40000
        self.assertEqual(0, measure(WIDTH, HEIGHT, pixels)["stars"])

    def test_a_saturated_star_is_reported_not_measured(self):
        pixels = star_field(BEST, [(100, 100, 5.0)])
        found = measure(WIDTH, HEIGHT, pixels)
        self.assertEqual((None, 1), (found["fwhm"], found["saturated"]))


class Curve(unittest.TestCase):
    def test_the_fit_finds_the_bottom(self):
        found = fit([(p, hyperbola(p)) for p in range(3000, 6001, 500)])
        self.assertAlmostEqual(4321, found["best"], delta=1)
        self.assertAlmostEqual(3.0, found["fwhm"], delta=0.01)
        self.assertAlmostEqual(hyperbola(5000), curve(found, 5000), delta=0.01)

    def test_finds_focus_from_near_or_far_with_noise(self):
        for start in (4300, 4700, 2500, 9000, 100):
            chance = random.Random(start)
            best, found, points = autofocus(start, 0, 50000, lambda p: hyperbola(p) * chance.gauss(1, 0.04))
            self.assertAlmostEqual(4321, best, delta=90, msg=(start, sorted(points)))
            self.assertLessEqual(len(points), 20)

    def test_a_focuser_that_changes_nothing_is_said_so(self):
        with self.assertRaisesRegex(NetError, "does not change"):
            autofocus(1000, 0, 50000, lambda p: 4.0)
        with self.assertRaisesRegex(NetError, "No stars"):
            autofocus(1000, 0, 50000, lambda p: None)


class WithEquipment(unittest.TestCase):
    def setUp(self):
        self.indi = FakeIndi()
        for driver in ("indi_simulator_ccd", "indi_simulator_focus"):
            self.indi.command("start", driver)
        self.focus = Focus("127.0.0.1:%d" % self.indi.address[1])
        self.addCleanup(lambda: self.focus.indi and self.focus.indi.stop())

    def finish(self, seconds=90):
        end = time.monotonic() + seconds
        while self.focus.state != "idle":
            self.assertLess(time.monotonic(), end, self.focus.message)
            time.sleep(0.05)

    def test_autofocus_from_end_to_end(self):
        self.focus.auto(CAMERA, FOCUSER, 1)
        self.finish()
        self.assertIn("Focused at position", self.focus.message)
        self.assertAlmostEqual(BEST, self.indi.position, delta=150)
        status = self.focus.status()
        self.assertTrue(status["curve"] and status["points"] and self.focus.preview)

    def test_stopping_puts_the_focuser_back(self):
        self.focus.auto(CAMERA, FOCUSER, 1)
        time.sleep(0.5)
        self.focus.stop()
        self.finish()
        self.assertEqual(("Stopped", 27000), (self.focus.message, self.indi.position))

    def test_the_guiding_camera_is_left_alone(self):
        self.focus.guiding_camera = lambda: CAMERA
        self.focus.take_frame(CAMERA, 1)
        self.finish()
        self.assertIn("PHD2 is using", self.focus.message)


if __name__ == "__main__":
    unittest.main()
