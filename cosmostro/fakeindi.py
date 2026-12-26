"""A stand-in indiserver for simulate mode and tests: two pretend devices."""

import socket
import threading
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr

CATALOG = [{"driver": "indi_asi_ccd", "label": "ZWO CCD", "group": "CCDs"},
           {"driver": "indi_simulator_ccd", "label": "CCD Simulator", "group": "CCDs"},
           {"driver": "indi_simulator_telescope", "label": "Telescope Simulator",
            "group": "Telescopes"}]
NAMES = {d["driver"]: d["label"] for d in CATALOG}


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
                 "</defNumber></defNumberVector>") % d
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
        self.refuse = set()  # properties answered with Alert, as an aligned mount does
        self.lock = threading.RLock()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.address = self.server.getsockname()
        threading.Thread(target=self._accept, daemon=True).start()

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

    def _handle(self, client, element):
        with self.lock:
            if element.tag == "getProperties":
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
                if name in self.refuse:
                    self._broadcast("<set%sVector device=%s name=%s state='Alert'></set%sVector>"
                                    % (kind, quoteattr(device), quoteattr(name), kind))
                    return
                body = "".join("<one%s name=%s>%s</one%s>" % (kind, quoteattr(k), v, kind)
                               for k, v in values.items())
                self._broadcast("<set%sVector device=%s name=%s state='Ok'>%s</set%sVector>"
                                % (kind, quoteattr(device), quoteattr(name), body, kind))
