"""Plate solving: the field of view, the download, and moving or syncing the mount by what was seen."""

import hashlib
import io
import os
import subprocess
import time
import unittest
import zipfile
from array import array

from cosmostro import solver as s
from cosmostro.fakeindi import CAMERA
from cosmostro.focus import Focus
from cosmostro.netbase import NetError
from cosmostro.stars import STARS
from tests.test_appliance import eventually
from tests.test_mount import LONGITUDE, MountTests
from tests.test_site import SCOPE


class SkyTests(unittest.TestCase):
    def test_precession_there_and_back(self):
        now = 1.8e9  # early 2027
        ra, dec = s.precess(5.5, -5.25, now)
        self.assertAlmostEqual(0.37, s.separation((ra, dec), (5.5, -5.25)), 1)
        back = s.precess(ra, dec, now, to_now=False)
        self.assertLess(s.separation(back, (5.5, -5.25)), 1e-6)

    def test_field_and_database(self):
        self.assertAlmostEqual(0.443, s.field_height(3520, 4.63, 2105), 2)
        self.assertEqual("d20", s.database_for(0.44))
        self.assertEqual("d05", s.database_for(1.5))
        self.assertEqual("d50", s.database_for(1.5, ["d50"]))  # a finer one will do
        self.assertEqual("d20", s.database_for(0.44, ["d05"]))
        for wrong in (0.1, 7):
            with self.assertRaises(NetError):
                s.database_for(wrong)

    def test_picture_and_answer(self):
        data = s.fits(3, 2, array("H", range(6)))
        self.assertEqual(0, len(data) % 2880)
        self.assertIn(b"NAXIS1  =                    3", data)
        self.assertEqual(bytes([0x80, 0, 0x80, 1]), data[2880:2884])
        self.assertEqual(bytes([0x7F, 0xFF, 0, 0]), s.fits(2, 1, array("H", [65535, 32768]))[2880:2884])
        self.assertEqual(bytes([0x7F, 0]), s.fits(1, 1, array("B", [255]))[2880:2882])

    def test_the_stars(self):
        self.assertGreater(len(STARS), 40)
        self.assertEqual("Sirius", STARS[0][0])


class SolverTests(MountTests):
    def setUp(self):
        super().setUp()
        self.indi.command("start", "indi_simulator_ccd")
        self.focus = Focus("%s:%d" % self.indi.address)
        self.addCleanup(lambda: self.focus.indi and self.focus.indi.stop())
        self.at = time.time()
        self.solutions = []  # J2000 answers to give, in turn; None: no solution
        self.commands = []
        self.solver = s.Solver(os.path.join(self.dir.name, "astap"), self.state, self.mount, self.focus,
                               clock=lambda: self.at, run=self.run_astap, machine="x86_64")
        self.solver.settle = 0
        self.solver.set_optics(300, 1.0)  # the test camera's pictures are small
        os.makedirs(self.solver.folder)
        for name in ("astap_cli", "d20.done"):
            open(os.path.join(self.solver.folder, name), "w").close()

    def run_astap(self, command, **kwargs):
        self.commands.append(command)
        answer = self.solutions.pop(0) if self.solutions else None
        with open(command[command.index("-o") + 1] + ".ini", "w") as f:
            f.write("PLTSOLVD=F\n" if answer is None else
                    "PLTSOLVD=T\nCRVAL1=%.8f\nCRVAL2=%.8f\n" % (answer[0] * 15, answer[1]))
        return subprocess.CompletedProcess(command, 0 if answer else 1)

    def seen(self, ra, dec):
        """The solver's answer for a telescope really pointing here (of the date)."""
        return s.precess(ra, dec, self.at, to_now=False)

    def done(self):
        self.assertTrue(eventually(lambda: self.focus.state == "idle", 30), self.solver.message)

    def star_up(self):
        """A star and a moment at which it is well up."""
        for name, *_ in STARS:
            if self.solver._altitude(self.solver.star(name)) > 30:
                return name

    def test_centres_a_star_by_slewing(self):
        name = self.star_up()
        star = self.solver.star(name)
        # The mount says 5.5, -5.25. The picture shows a place short of the star, then the star.
        self.solutions = [self.seen(star[0] - 0.05, star[1] - 0.5), self.seen(*star)]
        self.solver.centre(CAMERA, 0.01, name)
        self.done()
        self.assertIn("Press Align", self.solver.message)
        sent = self.writes("EQUATORIAL_EOD_COORD")
        self.assertEqual(1, len(sent))
        self.assertAlmostEqual(5.55, float(sent[0]["RA"]), 4)
        self.assertAlmostEqual(-4.75, float(sent[0]["DEC"]), 3)
        first = self.commands[0]
        self.assertEqual("10", first[first.index("-r") + 1])  # never the whole sky
        self.assertEqual("d20", first[first.index("-D") + 1])

    def test_a_wild_answer_does_not_move_the_mount(self):
        name = self.star_up()
        star = self.solver.star(name)
        self.solutions = [self.seen((star[0] + 6) % 24, -star[1] / 2)]
        self.solver.centre(CAMERA, 0.01, name)
        self.done()
        self.assertIn("not moved", self.solver.message)
        self.assertEqual([], self.writes("EQUATORIAL_EOD_COORD"))

    def test_sync_only_after_the_mount_says_it_will_not_slew(self):
        self.solutions = [self.seen(5.6, -5.0)]
        self.solver.sync_here(CAMERA, 0.01)
        self.done()
        self.assertIn("Synced", self.solver.message, self.solver.message)
        order = [(prop, values) for device, prop, values in self.indi.received if device == SCOPE]
        coords = next(i for i, (n, _) in enumerate(order) if n == "EQUATORIAL_EOD_COORD")
        self.assertEqual("On", order[coords - 1][1].get("SYNC"))
        self.assertEqual("On", order[-1][1].get("TRACK"))
        self.assertGreater(self.solver.points[-1]["error"], 60)
        self.assertEqual({"name": SCOPE, "ra": 5.6, "dec": -5.0},
                         {k: round(v, 3) if k != "name" else v for k, v in self.solver.status()["telescope"].items()})

    def test_practice_only_with_both_simulators(self):
        self.assertFalse(self.solver.practising(CAMERA, SCOPE))
        self.assertFalse(self.solver.practising("Cosmostro CCD Simulator", "Celestron GPS"))
        saved = s.PRACTICE
        self.addCleanup(lambda: setattr(s, "PRACTICE", saved))
        s.PRACTICE = (CAMERA, SCOPE)
        name = self.star_up()
        self.solver.centre(CAMERA, 0.01, name)  # from wherever the mount is
        self.done()
        self.assertIn("Press Align", self.solver.message)
        self.assertEqual([], self.commands)  # the solver was never run
        self.assertEqual(1, len(self.writes("EQUATORIAL_EOD_COORD")))

    def test_no_solution_no_movement(self):
        self.solver.check(CAMERA, 0.01)
        self.done()
        self.assertIn("Could not solve", self.solver.message)
        self.assertEqual(["10", "30", "10"], [c[c.index("-r") + 1] for c in self.commands])
        self.assertEqual([], self.writes("EQUATORIAL_EOD_COORD"))

    def test_will_not_start_on_a_parked_mount_or_without_a_focal_length(self):
        self.state.update(optics={})
        self.solver.check(CAMERA, 0.01)
        self.done()
        self.assertIn("focal length", self.solver.message)
        self.mount.park()
        self.settle(lambda: self.reading()["parked"])
        with self.assertRaisesRegex(NetError, "parked"):
            self.solver.check(CAMERA, 0.01)

    def test_downloads_only_what_is_expected(self):
        def archive(name):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as z:
                z.writestr("../" + name, b"x")
            return out.getvalue()

        files = {"astap_cli": archive("astap_cli"), "d05": archive("d05_0101.1476")}
        good = {key: hashlib.sha256(data).hexdigest() for key, data in files.items()}

        def fetch(url, path, progress):
            data = files["astap_cli" if "command-line" in url else "d05"]
            with open(path, "wb") as f:
                f.write(data)
            return hashlib.sha256(data).hexdigest()

        folder = os.path.join(self.dir.name, "new")
        fresh = s.Solver(folder, self.state, self.mount, self.focus, fetch=fetch, machine="x86_64")
        fresh.install("d05")  # the real checksums do not match these files
        self.assertTrue(eventually(lambda: not fresh.job["running"]))
        self.assertIn("not the file expected", fresh.job["error"])
        self.assertEqual([], os.listdir(folder))

        saved = s.PROGRAMS, s.DATABASES
        self.addCleanup(lambda: (setattr(s, "PROGRAMS", saved[0]), setattr(s, "DATABASES", saved[1])))
        s.PROGRAMS = {"x86_64": ("command-line.zip", good["astap_cli"])}
        s.DATABASES = (("d05", 0.6, 1, good["d05"]),)
        fresh.install("d05")
        self.assertTrue(eventually(lambda: not fresh.job["running"]))
        self.assertEqual("", fresh.job["error"])
        self.assertEqual(["astap_cli", "d05.done", "d05_0101.1476"], sorted(os.listdir(folder)))


# MountTests' own tests have run already.
for name in [n for n in dir(MountTests) if n.startswith("test_")]:
    if name not in SolverTests.__dict__:
        setattr(SolverTests, name, None)
del MountTests
