"""The YAML files of download addresses and checksums, and the owner's changes to them."""

import os
import re
import subprocess
import sys
import tempfile
import unittest

from cosmostro import config

try:
    import yaml
except ImportError:  # the appliance has none: this only checks our reader against it
    yaml = None

FILES = ("downloads", "vendorfiles", "vendorfiles_amd64")


def shipped(name: str) -> str:
    with open(os.path.join(config.SHIPPED, name + ".yaml"), encoding="utf-8") as f:
        return f.read()


def checksums(value, name=""):
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from checksums(inner, "sha256" if name == "sha256" else key)
    elif isinstance(value, list):
        for inner in value:
            yield from checksums(inner)
    elif name == "sha256":
        yield value


class ReaderTests(unittest.TestCase):
    @unittest.skipUnless(yaml, "needs PyYAML")
    def test_reads_the_shipped_files_as_yaml_does(self):
        for name in FILES:
            self.assertEqual(yaml.safe_load(shipped(name)), config.parse(shipped(name)), name)

    def test_every_checksum_is_one(self):
        for name in FILES:
            found = list(checksums(config.load(name)))
            self.assertTrue(found, name)
            for digest in found:
                self.assertRegex(digest, "^[0-9a-f]{64}$")

    def test_says_where_the_mistake_is(self):
        for text, line in (("a:\n\tb: 1", 2), ("a: 1\n   b: 2", 2), ("a: 1\na: 2", 2),
                           ('a: "open', 1), ("a: [1]", 1), ("just words", 1)):
            with self.assertRaisesRegex(ValueError, "^line %d:" % line):
                config.parse(text)


class OwnChangesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        saved, config.OWN = config.OWN, folder.name
        self.addCleanup(lambda: setattr(config, "OWN", saved))

    def own(self, text: str):
        with open(os.path.join(config.OWN, "downloads.yaml"), "w") as f:
            f.write(text)

    def test_changes_only_what_is_named(self):
        self.own('astap:\n  databases:\n    d05:\n      sha256: "%s"  # newer\n' % ("a" * 64))
        found = config.load("downloads")
        self.assertEqual("a" * 64, found["astap"]["databases"]["d05"]["sha256"])
        self.assertEqual(102, found["astap"]["databases"]["d05"]["megabytes"])
        self.assertEqual(["d05", "d20", "d50"], list(found["astap"]["databases"]))

    def test_a_mistake_is_ignored_by_the_page_and_stops_the_installer(self):
        normal = config.load("downloads")
        for wrong in ("stack:\n  sha265: x\n", "stack: 4\n", "stack:\n  version:\n", "\tstack:\n"):
            self.own(wrong)
            with self.assertLogs("cosmostro", "ERROR"):
                self.assertEqual(normal, config.load("downloads"))
            with self.assertRaisesRegex(ValueError, "downloads.yaml"):
                config.load("downloads", strict=True)


class CommandTests(unittest.TestCase):
    def run_it(self, key: str):
        return subprocess.run([sys.executable, "-B", config.__file__, key], capture_output=True)

    def test_prints_a_value_for_the_scripts(self):
        self.assertTrue(re.fullmatch(rb"[0-9a-f]{64}\n", self.run_it("stack.sha256.arm64").stdout))
        failed = self.run_it("stack.sha256.sparc")
        self.assertEqual((1, b""), (failed.returncode, failed.stdout))
