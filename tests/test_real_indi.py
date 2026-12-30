"""Against a real indiserver and INDI's simulators. Skipped where INDI is not installed.

Run this on the Pi to accept or reject the versions in cosmostro/downloads.yaml.
"""

import base64
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest

from cosmostro import indiproxy
from cosmostro.devices import Devices, load_catalog
from cosmostro.state import State

DRIVER, DEVICE = "indi_simulator_ccd", "CCD Simulator"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("indiserver") and shutil.which(DRIVER), "INDI not installed")
class RealIndiTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        fifo = os.path.join(folder.name, "fifo")
        os.mkfifo(fifo)
        port = free_port()
        environment = dict(os.environ, HOME=folder.name)  # leave real driver settings alone
        # -u: the appliance's own server may hold the default local socket.
        server = subprocess.Popen(["indiserver", "-u", fifo + ".main", "-p", str(port),
                                   "-f", fifo], env=environment,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(server.wait)
        self.addCleanup(server.terminate)
        self.devices = Devices(State(os.path.join(folder.name, "state.json")), load_catalog(),
                               fifo, os.path.join(folder.name, "running.json"),
                               ("127.0.0.1", port))
        stop = threading.Event()
        threading.Thread(target=self.devices.run, args=(stop,), daemon=True).start()
        self.addCleanup(stop.set)
        self.wait(self.devices.online)

    def wait(self, check, seconds=30):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return
            time.sleep(0.2)
        self.fail("timed out")

    def test_image_through_the_relay(self):
        """The check to repeat for every new INDI release."""
        self.devices.start_driver(DRIVER)
        self.wait(lambda: "CONNECTION" in self.devices.devices.get(DEVICE, {}))
        self.devices.connect(DEVICE, True)
        self.wait(lambda: "CCD_EXPOSURE" in self.devices.devices[DEVICE])
        listener = indiproxy.listen("::1", 0)
        self.addCleanup(listener.close)
        threading.Thread(target=indiproxy.serve, daemon=True,
                         args=(listener, self.devices.server, lambda: [])).start()
        client = socket.create_connection(("::1", listener.getsockname()[1]), timeout=60)
        self.addCleanup(client.close)
        name = DEVICE.encode()
        client.sendall(b'<getProperties version="1.7"/><enableBLOB device="%s">Only</enableBLOB>'
                       % name)
        time.sleep(1)
        self.devices.set_property(DEVICE, "CCD_EXPOSURE", {"CCD_EXPOSURE_VALUE": "1"})
        received = bytearray()
        while b"</setBLOBVector>" not in received:
            received += client.recv(262144)
        attributes, body = bytes(received).split(b"<oneBLOB")[1].split(b"</oneBLOB>")[0] \
            .split(b">", 1)
        self.assertIn(b".fits.fz", attributes)
        back = subprocess.run(["funpack", "-S", "-"], input=base64.b64decode(body),
                              capture_output=True, check=True).stdout
        self.assertTrue(back.startswith(b"SIMPLE"))

    def test_relay_as_a_driver(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "indi_zrelay")
        shutil.copy(indiproxy.__file__, path)
        os.chmod(path, 0o755)
        port, relay = free_port(), free_port()
        environment = dict(os.environ, HOME=folder.name, ZRELAY_LISTEN=str(relay),
                           ZRELAY_SERVER="127.0.0.1:%d" % port)
        # -u: setUp already runs a server, and each needs its own local socket.
        server = subprocess.Popen(["indiserver", "-u", path + ".sock", "-p", str(port), path], env=environment,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(server.wait)
        self.addCleanup(server.terminate)
        received = bytearray()

        def seen():
            try:
                with socket.create_connection(("127.0.0.1", relay), timeout=2) as client:
                    client.sendall(b'<getProperties version="1.7"/>')
                    while b'name="DRIVER_INFO"' not in received:
                        received.extend(client.recv(65536))
                return True
            except OSError:
                return False
        self.wait(seen)

    def test_add_connect_and_remove_a_driver(self):
        self.devices.start_driver(DRIVER)
        self.wait(lambda: "CONNECTION" in self.devices.devices.get(DEVICE, {}))
        self.devices.connect(DEVICE, True)
        self.wait(lambda: self.devices.summary()["devices"][0]["connected"])
        self.wait(lambda: "CCD_EXPOSURE" in self.devices.devices[DEVICE])
        self.devices.stop_driver(DRIVER)
        self.wait(lambda: DEVICE not in self.devices.devices)


if __name__ == "__main__":
    unittest.main()
