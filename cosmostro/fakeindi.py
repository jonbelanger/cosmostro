"""A stand-in indiserver for simulate mode and tests: two pretend devices."""

import base64
import math
import random
import socket
import sys
import threading
import xml.etree.ElementTree as ET
from array import array
from xml.sax.saxutils import quoteattr

CATALOG = [{"driver": "indi_asi_ccd", "label": "ZWO CCD", "group": "CCDs"},
           {"driver": "indi_simulator_ccd", "label": "CCD Simulator", "group": "CCDs"},
           {"driver": "indi_simulator_telescope", "label": "Telescope Simulator",
            "group": "Telescopes"},
           {"driver": "indi_simulator_focus", "label": "Focuser Simulator", "group": "Focusers"}]
NAMES = {d["driver"]: d["label"] for d in CATALOG}


CAMERA, FOCUSER = "CCD Simulator", "Focuser Simulator"
WIDTH, HEIGHT, BEST = 640, 480, 25000
# (x, y, brightness) of the pretend stars
STARS = [(90, 80, 1.0), (500, 100, .7), (320, 240, .9), (150, 370, .5), (540, 390, .8), (400, 300, .4)]


def star_size(position: int) -> float:
    """FWHM in pixels of the pretend stars with the focuser here."""
    return math.hypot(2.5, 0.004 * (position - BEST))


def star_field(position: int, stars=STARS, noise: float = 15) -> array:
    """16 bit pixels, row by row: soft round stars, each with the same light whatever its size."""
    chance = random.Random(position)
    back = [max(0, int(chance.gauss(1000, noise))) for _ in range(4096)]
    pixels = array("H", (back[chance.randrange(4096)] for _ in range(WIDTH * HEIGHT)))
    sigma = star_size(position) / 2.3548
    reach = int(4 * sigma) + 2
    for sx, sy, brightness in stars:
        peak = 40000 * brightness * (2.5 / 2.3548 / sigma) ** 2
        for y in range(max(0, int(sy) - reach), min(HEIGHT, int(sy) + reach)):
            for x in range(max(0, int(sx) - reach), min(WIDTH, int(sx) + reach)):
                light = peak * math.exp(-((x - sx) ** 2 + (y - sy) ** 2) / (2 * sigma ** 2))
                pixels[y * WIDTH + x] = min(65535, pixels[y * WIDTH + x] + int(light))
    return pixels


def fits(pixels: array) -> bytes:
    cards = [("SIMPLE", "T"), ("BITPIX", "16"), ("NAXIS", "2"), ("NAXIS1", str(WIDTH)),
             ("NAXIS2", str(HEIGHT)), ("BZERO", "32768"), ("BSCALE", "1")]
    header = "".join("%-8s= %20s%50s" % (key, value, "") for key, value in cards) + "%-80s" % "END"
    stored = array("H", (p ^ 0x8000 for p in pixels))
    if sys.byteorder == "little":
        stored.byteswap()
    data = stored.tobytes()
    return header.ljust(2880).encode() + data + bytes(-len(data) % 2880)


SCOPE_SWITCHES = (
    ("ON_COORD_SET", "OneOfMany", (("TRACK", "On"), ("SLEW", "Off"), ("SYNC", "Off"))),
    ("TELESCOPE_PARK", "OneOfMany", (("PARK", "Off"), ("UNPARK", "On"))),
    ("TELESCOPE_ABORT_MOTION", "AtMostOne", (("ABORT", "Off"),)),
    ("TELESCOPE_TRACK_STATE", "OneOfMany", (("TRACK_ON", "On"), ("TRACK_OFF", "Off"))),
    ("TELESCOPE_PIER_SIDE", "AtMostOne", (("PIER_WEST", "On"), ("PIER_EAST", "Off"))),
)


def definition(device: str) -> str:
    d = quoteattr(device)
    text = ("<defSwitchVector device=%s name='CONNECTION' label='Connection' group='Main Control'"
            " perm='rw' rule='OneOfMany' state='Idle'><defSwitch name='CONNECT' label='Connect'>Off"
            "</defSwitch><defSwitch name='DISCONNECT' label='Disconnect'>On</defSwitch>"
            "</defSwitchVector>"
            "<defSwitchVector device=%s name='CONFIG_PROCESS' label='Configuration' group='Options'"
            " perm='rw' rule='AtMostOne' state='Idle'><defSwitch name='CONFIG_SAVE' label='Save'>Off"
            "</defSwitch></defSwitchVector>") % (d, d)
    if "Telescope" in device:
        text += ("<defNumberVector device=%s name='EQUATORIAL_EOD_COORD' label='Eq. Coordinates'"
                 " group='Main Control' perm='rw' state='Idle'><defNumber name='RA' label='RA"
                 " (hh:mm:ss)' format='%%010.6m'>5.5</defNumber><defNumber name='DEC' label='DEC"
                 " (dd:mm:ss)' format='%%010.6m'>-5.25</defNumber></defNumberVector>") % d
        text += ("<defTextVector device=%s name='TIME_UTC' label='UTC' group='Site' perm='rw'"
                 " state='Idle'><defText name='UTC' label='UTC Time'/><defText name='OFFSET'"
                 " label='UTC Offset'/></defTextVector>"
                 "<defNumberVector device=%s name='GEOGRAPHIC_COORD' label='Scope Location'"
                 " group='Site' perm='rw' state='Idle'><defNumber name='LAT' label='Lat'>0"
                 "</defNumber><defNumber name='LONG' label='Lon'>0</defNumber><defNumber"
                 " name='ELEV' label='Elevation (m)'>0</defNumber></defNumberVector>") % (d, d)
        for name, rule, elements in SCOPE_SWITCHES:
            text += "<defSwitchVector device=%s name='%s' perm='rw' rule='%s' state='Idle'>%s</defSwitchVector>" % (
                d, name, rule, "".join("<defSwitch name='%s'>%s</defSwitch>" % e for e in elements))
    if device == FOCUSER:
        text += ("<defNumberVector device=%s name='ABS_FOCUS_POSITION' label='Position' group='Main Control'"
                 " perm='rw' state='Idle'><defNumber name='FOCUS_ABSOLUTE_POSITION' label='Ticks' min='0'"
                 " max='50000' step='1'>27000</defNumber></defNumberVector>") % d
    if device == CAMERA:
        text += ("<defNumberVector device=%s name='CCD_EXPOSURE' label='Expose' group='Main Control'"
                 " perm='rw' state='Idle'><defNumber name='CCD_EXPOSURE_VALUE' label='Seconds'>0"
                 "</defNumber></defNumberVector>") % d
    if "CCD" in device:
        text += ("<defNumberVector device=%s name='CCD_TEMPERATURE' label='Temperature'"
                 " group='Main Control' perm='ro' state='Busy'><defNumber name='VALUE'"
                 " label='Temperature (C)' format='%%5.2f'>-9.8765</defNumber></defNumberVector>"
                 "<defSwitchVector device=%s name='CCD_BINNING' label='Binning' group='Main Control'"
                 " perm='rw' rule='OneOfMany' state='Idle'><defSwitch name='B1' label='1x1'>On"
                 "</defSwitch><defSwitch name='B2' label='2x2'>Off</defSwitch></defSwitchVector>"
                 "<defLightVector device=%s name='STATUS' label='Status' group='Main Control'"
                 " state='Ok'><defLight name='COOLER' label='Cooler'>Ok</defLight></defLightVector>"
                 ) % (d, d, d)
        text += ("<defNumberVector device=%s name='CCD_INFO' label='Info' group='Image Info'"
                 " perm='ro' state='Idle'><defNumber name='CCD_PIXEL_SIZE' label='Pixel size'>4.63"
                 "</defNumber><defNumber name='CCD_MAX_Y' label='Height'>3520</defNumber>"
                 "</defNumberVector>") % d
        text += ("<defNumberVector device=%s name='CCD_CONTROLS' label='Controls' group='Controls'"
                 " perm='rw' state='Idle'><defNumber name='Gain' label='Gain' min='0' max='570'>120"
                 "</defNumber><defNumber name='Offset' label='Offset' min='0' max='80'>30"
                 "</defNumber></defNumberVector>") % d
    return text


class FakeIndi:
    def __init__(self):
        self.drivers = []
        self.clients = []
        self.received = []
        self.position = 27000
        self.wants_images = []
        self.refuse = set()  # properties answered with Alert, as an aligned mount does
        self.flips = True  # a goto ends on the side of the pier meant for past the meridian
        self.lock = threading.RLock()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.address = self.server.getsockname()
        threading.Thread(target=self._accept, daemon=True).start()

    def side(self, device: str, pier: str):
        with self.lock:
            self._broadcast("<setSwitchVector device=%s name='TELESCOPE_PIER_SIDE' state='Ok'>%s"
                            "</setSwitchVector>" % (quoteattr(device), "".join(
                                "<oneSwitch name='%s'>%s</oneSwitch>" % (e, "On" if e == pier else "Off")
                                for e in ("PIER_WEST", "PIER_EAST"))))

    def expose(self, device: str, state: str, seconds: float):
        with self.lock:
            self._broadcast("<setNumberVector device=%s name='CCD_EXPOSURE' state='%s'>"
                            "<oneNumber name='CCD_EXPOSURE_VALUE'>%s</oneNumber>"
                            "</setNumberVector>" % (quoteattr(device), state, seconds))

    def command(self, action: str, driver: str):
        with self.lock:
            device = NAMES[driver]
            if action == "start":
                self.drivers.append(driver)
                self._broadcast(definition(device))
            else:
                self.drivers.remove(driver)
                self._broadcast("<delProperty device=%s/>" % quoteattr(device))

    def _broadcast(self, text: str):
        for client in list(self.clients):
            try:
                client.sendall(text.encode())
            except OSError:
                self.clients.remove(client)

    def _accept(self):
        while True:
            try:
                client = self.server.accept()[0]
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client):
        parser = ET.XMLPullParser(events=("end",))
        parser.feed(b"<stream>")
        with client:
            while True:
                try:
                    data = client.recv(65536)
                except OSError:
                    return
                if not data:
                    return
                parser.feed(data)
                for _, element in parser.read_events():
                    self._handle(client, element)

    def _picture(self, seconds: str):
        data = fits(star_field(self.position))
        body = base64.b64encode(data).decode()
        with self.lock:
            for client in list(self.wants_images):
                try:
                    client.sendall(("<setBLOBVector device='%s' name='CCD1' state='Ok'><oneBLOB name='CCD1'"
                                    " size='%d' format='.fits'>%s</oneBLOB></setBLOBVector>"
                                    % (CAMERA, len(data), body)).encode())
                except OSError:
                    self.wants_images.remove(client)
            self.expose(CAMERA, "Ok", 0)

    def _handle(self, client, element):
        with self.lock:
            if element.tag == "enableBLOB":
                self.wants_images.append(client)
            elif element.tag == "getProperties":
                self.clients.append(client)
                client.sendall("".join(definition(NAMES[d]) for d in self.drivers).encode())
            elif element.tag.startswith("new"):
                values = {e.get("name"): e.text for e in element}
                device, name = element.get("device"), element.get("name")
                self.received.append((device, name, values))
                if name == "CONNECTION":
                    on = values.get("CONNECT") == "On"
                    values = {"CONNECT": "On" if on else "Off", "DISCONNECT": "Off" if on else "On"}
                kind = element.tag[3:-6]
                if device == CAMERA and name == "CCD_EXPOSURE":
                    seconds = values.get("CCD_EXPOSURE_VALUE")
                    self.expose(device, "Busy", seconds)
                    threading.Timer(0.05, self._picture, (seconds,)).start()
                    return
                if name == "ABS_FOCUS_POSITION" and name not in self.refuse:
                    self.position = int(float(values["FOCUS_ABSOLUTE_POSITION"]))
                for switch, rule, elements in SCOPE_SWITCHES:  # one on, the others off
                    if name == switch and rule == "OneOfMany":
                        values = {e: values.get(e, "Off") for e, _ in elements}
                if name in self.refuse:
                    self._broadcast("<set%sVector device=%s name=%s state='Alert'></set%sVector>"
                                    % (kind, quoteattr(device), quoteattr(name), kind))
                    return
                body = "".join("<one%s name=%s>%s</one%s>" % (kind, quoteattr(k), v, kind)
                               for k, v in values.items())
                self._broadcast("<set%sVector device=%s name=%s state='Ok'>%s</set%sVector>"
                                % (kind, quoteattr(device), quoteattr(name), body, kind))
                if name == "EQUATORIAL_EOD_COORD" and self.flips:  # a goto past the meridian
                    self.side(device, "PIER_EAST")
