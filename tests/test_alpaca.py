"""Cosmostro Alpaca Server against a pretend INDI server (no hardware, no INDI install)."""

import base64
import gzip
import json
import socket
import struct
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from array import array
import xml.etree.ElementTree as ET

from cosmostro.alpaca import images
from cosmostro.alpaca.discovery import Discovery
from cosmostro.alpaca.indi import Indi
from cosmostro.alpaca.server import Registry, Server
from cosmostro.devices import Devices

WIDTH, HEIGHT = 300, 200
NUMBERS = {"CCD_INFO": {"CCD_MAX_X": WIDTH, "CCD_MAX_Y": HEIGHT, "CCD_PIXEL_SIZE": 5,
                        "CCD_PIXEL_SIZE_X": 5, "CCD_PIXEL_SIZE_Y": 5, "CCD_BITSPERPIXEL": 16},
           "CCD_EXPOSURE": {"CCD_EXPOSURE_VALUE": 0},
           "CCD_FRAME": {"X": 0, "Y": 0, "WIDTH": WIDTH, "HEIGHT": HEIGHT},
           "CCD_CONTROLS": {"Gain": 10}}


def pixel(x, y):
    return (x * 7 + y * 1000) % 65536


def fits(width, height, bottom_up=False):
    cards = [("SIMPLE", "T"), ("BITPIX", 16), ("NAXIS", 2), ("NAXIS1", width), ("NAXIS2", height),
             ("BZERO", 32768), ("BSCALE", 1)] + ([("ROWORDER", "'BOTTOM-UP'")] if bottom_up else [])
    head = "".join(f"{k:<8}= {v!s:>20}".ljust(80) for k, v in cards) + "END".ljust(80)
    head = head.ljust(2880).encode()
    data = b"".join(struct.pack(">h", pixel(x, y) - 32768) for y in range(height) for x in range(width))
    return head + data + bytes(-len(data) % 2880)


class PretendIndi:
    """One camera, enough of the protocol to connect and take a picture."""

    def __init__(self):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.address = "127.0.0.1:%d" % self.listener.getsockname()[1]
        self.sent, self.conn = [], None
        threading.Thread(target=self.serve, daemon=True).start()

    def vector(self, tag, kind, name, values, state="Ok", extra=""):
        items = "".join(f'<{tag[:3]}{kind} name="{k}" {extra}>{v}</{tag[:3]}{kind}>' if tag.startswith("def")
                        else f'<one{kind} name="{k}">{v}</one{kind}>' for k, v in values.items())
        self.conn.sendall(f'<{tag}{kind}Vector device="Cam" name="{name}" state="{state}" perm="rw">'
                          f'{items}</{tag}{kind}Vector>'.encode())

    def serve(self):
        self.conn, _ = self.listener.accept()
        parser = ET.XMLPullParser(("start", "end"))
        parser.feed("<s>")
        depth = 0
        while True:
            data = self.conn.recv(65536)
            if not data:
                return
            parser.feed(data)
            for event, element in parser.read_events():
                depth += 1 if event == "start" else -1
                if event == "end" and depth == 1:
                    self.answer(element)

    def answer(self, element):
        self.sent.append(element)
        name = element.get("name")
        if element.tag == "getProperties":
            self.vector("def", "Text", "DRIVER_INFO", {"DRIVER_INTERFACE": 2, "DRIVER_EXEC": "indi_pretend"})
            self.vector("def", "Switch", "CONNECTION", {"CONNECT": "Off", "DISCONNECT": "On"})
        elif name == "CONNECTION":
            self.vector("set", "Switch", "CONNECTION", {"CONNECT": "On", "DISCONNECT": "Off"})
            for prop, values in NUMBERS.items():
                self.vector("def", "Number", prop, values, extra='min="0" max="3600"')
        elif element.tag == "newNumberVector":
            values = {e.get("name"): e.text for e in element}
            if name == "CCD_EXPOSURE":
                self.vector("set", "Number", name, values, "Busy")
                time.sleep(0.2)
                frame = self.frame
                raw = fits(int(frame["WIDTH"]), int(frame["HEIGHT"]))
                self.conn.sendall(
                    f'<setBLOBVector device="Cam" name="CCD1" state="Ok"><oneBLOB name="CCD1" size="{len(raw)}" '
                    f'format=".fits">{base64.b64encode(raw).decode()}</oneBLOB></setBLOBVector>'.encode())
                self.vector("set", "Number", name, {"CCD_EXPOSURE_VALUE": 0})
            else:
                if name == "CCD_FRAME":
                    self.frame = {k: float(v) for k, v in values.items()}
                self.vector("set", "Number", name, values)


class AlpacaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pretend = PretendIndi()
        cls.indi = Indi(cls.pretend.address)
        cls.registry = Registry(cls.indi)
        cls.server = Server(cls.registry, 0)
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.indi.start()
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        assert cls.indi.wait(lambda: ("Cam", "CONNECTION") in cls.indi.props, 5)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.indi.stop()

    def call(self, path, put=None, headers=()):
        data = urllib.parse.urlencode(put).encode() if put is not None else None
        request = urllib.request.Request(self.base + path, data, dict(headers), method="PUT" if data is not None else "GET")
        with urllib.request.urlopen(request, timeout=10) as reply:
            return reply.read(), reply.headers

    def cam(self, member, put=None, client=1):
        if put is None:
            body, _ = self.call(f"/api/v1/camera/0/{member}?clientid={client}&clienttransactionid=7")
        else:
            body, _ = self.call(f"/api/v1/camera/0/{member}", {**put, "ClientID": client})
        return json.loads(body)

    def status(self, path, put=None):
        try:
            self.call(path, put)
            return 200
        except urllib.error.HTTPError as e:
            return e.code

    def test_1_listed_and_bad_requests(self):
        value = json.loads(self.call("/management/v1/configureddevices")[0])["Value"]
        self.assertEqual([(d["DeviceType"], d["DeviceNumber"], d["DeviceName"]) for d in value], [("Camera", 0, "Cam")])
        self.assertEqual(self.status("/api/v1/camera/1/name"), 400)
        self.assertEqual(self.status("/api/v1/camera/0/nonsense"), 400)
        self.assertEqual(self.status("/api/v1/camera/0/connected", {"connected": "True"}), 400)  # casing
        self.assertEqual(self.status("/api/v1/camera/0/connected", {"Connected": "yes"}), 400)
        self.assertEqual(self.cam("gain")["ErrorNumber"], 0x407)

    def test_the_web_page_lists_the_device_numbers(self):
        devices = Devices(None, [], "", "")
        self.assertEqual({"port": None, "devices": []}, devices.alpaca())  # the driver is not running
        port = self.server.server_address[1]
        for name, element, value in (("ALPACA_ENABLE", "ENABLED", "On"), ("ALPACA_PORT", "PORT", str(port))):
            devices.devices.setdefault("Cosmostro Alpaca Server", {})[name] = {"elements": {element: {"value": value}}}
        self.assertEqual({"port": port, "devices": [{"type": "Camera", "number": 0, "name": "Cam"}]}, devices.alpaca())

    def test_2_exposure(self):
        self.cam("connected", {"Connected": "True"})
        self.assertTrue(self.cam("connected")["Value"])
        self.assertFalse(self.cam("connected", client=2)["Value"])
        self.assertEqual(self.cam("imageready")["Value"], False)
        self.assertEqual(self.cam("startexposure", {"Duration": 1, "Light": "True"})["ErrorNumber"], 0)
        self.assertTrue(self.indi.wait(lambda: self.registry.devices[("camera", "Cam")].image, 5))
        body, _ = self.call("/api/v1/camera/0/imagearray?clientid=1", headers={"Accept": "application/imagebytes"})
        header = struct.unpack("<11i", body[:44])
        self.assertEqual(header[4:], (44, 2, 8, 2, WIDTH, HEIGHT, 0))
        values = array("H", body[44:])
        for x, y in ((0, 0), (1, 0), (0, 1), (299, 199), (123, 45)):
            self.assertEqual(values[x * HEIGHT + y], pixel(x, y))
        zipped, headers = self.call("/api/v1/camera/0/imagearray?clientid=1",
                                    headers={"Accept": "application/imagebytes", "Accept-Encoding": "gzip"})
        if headers.get("Content-Encoding") == "gzip":  # not for clients on the same machine
            self.assertEqual(gzip.decompress(zipped)[44:], body[44:])
        lists = json.loads(self.call("/api/v1/camera/0/imagearray?clientid=1")[0])["Value"]
        self.assertEqual(lists[123][45], pixel(123, 45))

    def until_state(self, wanted):
        deadline = time.monotonic() + 5
        while self.cam("camerastate")["Value"] != wanted:
            self.assertLess(time.monotonic(), deadline, "camera state")
            time.sleep(0.05)

    def test_2a_another_program_is_exposing(self):
        self.cam("connected", {"Connected": "True"})
        self.pretend.vector("set", "Number", "CCD_EXPOSURE", {"CCD_EXPOSURE_VALUE": 2}, "Busy")
        self.until_state(2)
        refused = self.cam("startexposure", {"Duration": 1, "Light": "True"})
        self.assertEqual(refused["ErrorNumber"], 0x40B)
        self.assertIn("in use", refused["ErrorMessage"])
        self.pretend.vector("set", "Number", "CCD_EXPOSURE", {"CCD_EXPOSURE_VALUE": 0})
        self.until_state(0)

    def until_gain_info(self, electrons_per_adu, full_well):
        deadline = time.monotonic() + 5
        wanted = [electrons_per_adu, full_well]
        while [self.cam(m)["Value"] for m in ("electronsperadu", "fullwellcapacity")] != wanted:
            self.assertLess(time.monotonic(), deadline, wanted)
            time.sleep(0.05)

    def test_2b_gain_info_from_the_driver(self):
        self.cam("connected", {"Connected": "True"})
        self.until_gain_info(1.0, 65535.0)  # a driver that does not say
        send = lambda tag, **values: self.pretend.vector(tag, "Number", "CCD_GAIN_INFO", values)
        send("def", ELECTRONS_PER_ADU=0.25, FULL_WELL=16420)
        self.until_gain_info(0.25, 16420.0)
        send("set", ELECTRONS_PER_ADU=0, FULL_WELL=0)  # unknown, as when binned
        self.until_gain_info(1.0, 65535.0)
        send("def", FULL_WELL=40000)  # QHY gives only this one
        self.until_gain_info(1.0, 40000.0)
        self.pretend.conn.sendall(b'<delProperty device="Cam" name="CCD_GAIN_INFO"/>')
        self.until_gain_info(1.0, 65535.0)

    def test_2c_the_first_to_take_a_picture_has_the_camera(self):
        camera = self.registry.find("camera", 0)
        self.cam("connected", {"Connected": "true"}, client=2)
        self.cam("startexposure", {"Duration": "0.1", "Light": "true"})
        self.until_state(0)
        for member, values in (("startexposure", {"Duration": "0.1", "Light": "true"}), ("binx", {"BinX": "1"}),
                               ("abortexposure", {})):
            reply = self.cam(member, values, client=2)
            self.assertEqual(0x40B, reply["ErrorNumber"], member)
        self.assertEqual(0, self.cam("binx", {"BinX": "1"})["ErrorNumber"])
        camera.held_until = 0  # quiet for long enough
        self.assertEqual(0, self.cam("binx", {"BinX": "1"}, client=2)["ErrorNumber"])

        camera.taken = lambda name: True
        self.addCleanup(setattr, camera, "taken", lambda name: False)
        reply = self.cam("startexposure", {"Duration": "0.1", "Light": "true"})
        self.assertEqual(0x40B, reply["ErrorNumber"])
        self.assertIn("PHD2", reply["ErrorMessage"])
        self.cam("connected", {"Connected": "false"}, client=2)

    def test_3_ranges_and_leaving(self):
        self.cam("connected", {"Connected": "True"})
        self.cam("numx", {"NumX": WIDTH + 1})
        self.assertEqual(self.cam("startexposure", {"Duration": 1, "Light": "True"})["ErrorNumber"], 0x401)
        self.assertEqual(self.cam("gain", {"Gain": 99999})["ErrorNumber"], 0x401)
        self.cam("connected", {"Connected": "False"})
        self.assertFalse(self.cam("connected")["Value"])
        leaving = [e for e in self.pretend.sent if e.get("name") == "CONNECTION" and "DISCONNECT" in
                   [c.get("name") for c in e if c.text == "On"]]
        self.assertEqual(leaving, [], "the hardware must stay connected for other programs")


class PixelTests(unittest.TestCase):
    def test_gzip_and_row_order(self):
        data = bytes(range(256)) * 20000
        self.assertEqual(gzip.decompress(b"".join(images.gzip_stream([data[:44], data[44:]]))), data)
        for bottom_up in (False, True):
            image = images.decode(fits(70, 90, bottom_up), ".fits", 0)
            values = array("H", bytes(image.pixels))
            self.assertEqual(values[3 * 90 + 5], pixel(3, 90 - 1 - 5 if bottom_up else 5))


class DiscoveryTests(unittest.TestCase):
    def test_answers(self):
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        discovery = Discovery(12345, port)
        discovery.start()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(3)
            client.sendto(b"alpacadiscovery1", ("127.0.0.1", port))
            self.assertEqual(json.loads(client.recv(100)), {"AlpacaPort": 12345})
        discovery.stop()


class LocalOnlyTests(unittest.TestCase):
    def test_only_local_peers_are_served(self):
        from cosmostro.alpaca.server import Server
        server = Server.__new__(Server)
        for address, allowed in (("192.168.4.10", True), ("fe80::1", True), ("::ffff:10.0.0.2", True),
                                 ("8.8.8.8", False), ("2001:4860:4860::8888", False)):
            self.assertEqual(allowed, server.verify_request(None, (address, 1)), address)


class DriverTests(unittest.TestCase):
    def test_the_indi_switches_and_port_control_the_server(self):
        import sys, tempfile, xml.etree.ElementTree as ET
        from cosmostro.alpaca.driver import Child, Driver
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        child = Child("127.0.0.1:1", "x", [sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(child.set, None)
        driver = Driver(child, folder.name + "/a.json")
        ask = lambda xml: driver.handle(ET.fromstring(xml))
        defined = ET.fromstring("<s>%s</s>" % ask('<getProperties version="1.7"/>'))
        self.assertIn("ALPACA_PORT", [v.get("name") for v in defined])
        self.assertTrue(child.running())
        new = '<newSwitchVector device="Cosmostro Alpaca Server" name="ALPACA_ENABLE"><oneSwitch name="%s">On</oneSwitch></newSwitchVector>'
        ask(new % "DISABLED")
        self.assertFalse(child.running())
        ask(new % "ENABLED")
        self.assertTrue(child.running())
        taken = socket.socket()
        self.addCleanup(taken.close)
        taken.bind(("0.0.0.0", 0))
        taken.listen()
        answer = ask('<newNumberVector device="Cosmostro Alpaca Server" name="ALPACA_PORT"><oneNumber name="PORT">%d</oneNumber></newNumberVector>' % taken.getsockname()[1])
        self.assertIn("Not changed", answer)
        self.assertEqual(11111, driver.settings["port"])
        self.assertTrue(child.running())


if __name__ == "__main__":
    unittest.main()
