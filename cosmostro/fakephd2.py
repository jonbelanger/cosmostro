"""A stand-in PHD2 event server for simulate mode and tests."""

import base64
import json
import math
import os
import random
import socket
import struct
import tempfile
import threading
import time
from array import array
from functools import lru_cache

WIDTH, HEIGHT = 1280, 960
STARS = [(300, 200), (900, 340), (640, 700), (1100, 820), (150, 880)]


@lru_cache(maxsize=1)
def fits_frame() -> bytes:
    rng = random.Random(1)
    pixels = array("H", (rng.randrange(900, 1100) for _ in range(WIDTH * HEIGHT)))
    for x, y in STARS:
        for dy in range(-6, 7):
            for dx in range(-6, 7):
                pixels[(y + dy) * WIDTH + x + dx] += int(30000 * math.exp(-(dx * dx + dy * dy) / 8))
    data = array("H", (p ^ 0x8000 for p in pixels))  # stored as signed, with BZERO 32768
    data.byteswap()
    cards = ["SIMPLE  =                    T", "BITPIX  =                   16",
             "NAXIS   =                    2", "NAXIS1  = %20d" % WIDTH,
             "NAXIS2  = %20d" % HEIGHT, "BZERO   =                32768", "END"]
    header = "".join(c.ljust(80) for c in cards).ljust(2880).encode()
    body = data.tobytes()
    return header + body + b"\0" * (-len(body) % 2880)


class FakePhd2:
    def __init__(self, folder: str):
        self.stop_delay = 0  # seconds PHD2 takes to finish its frame
        self.folder = os.path.abspath(folder)
        os.makedirs(self.folder, exist_ok=True)
        self.config = os.path.join(self.folder, "PHDGuidingV2")
        self.requests = []
        self.restarts = []
        self.lock = threading.Lock()
        self.clients = []
        self.guiding = False
        self.stuck = False  # like PHD2 waiting on a popup
        self.looping = False
        self.equipment_connected = True
        self.busy_after_loss = False  # still "capturing" from a camera it lost
        self.step_time = 0.0  # seconds per calibration step
        self.on_exposure = lambda: None  # lets the simulator's camera look busy
        self.server = socket.create_server(("127.0.0.1", 0))
        self.address = self.server.getsockname()
        threading.Thread(target=self._accept, daemon=True).start()
        threading.Thread(target=self._steps, daemon=True).start()

    def restart(self, action: str):
        self.restarts.append(action)

    def _send(self, client, message: dict):
        with self.lock:
            try:
                client.sendall(json.dumps(message).encode() + b"\r\n")
            except OSError:
                if client in self.clients:
                    self.clients.remove(client)

    def _event(self, name: str, **values):
        for client in list(self.clients):
            self._send(client, dict(values, Event=name))

    def _accept(self):
        while True:
            try:
                client = self.server.accept()[0]
            except OSError:
                return
            self.clients.append(client)
            self._send(client, {"Event": "AppState", "State": "Stopped"})
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client):
        for line in self._lines(client):
            request = json.loads(line)
            method = request["method"]
            self.requests.append((method, request.get("params")))
            if self.stuck and method == "set_connected" and request["params"]["connected"]:
                continue
            result = 0
            if method == "set_connected" and self.busy_after_loss:
                self._send(client, {"jsonrpc": "2.0", "id": request["id"], "error": {
                    "code": 1, "message": "cannot connect equipment when capture is active"}})
                continue
            if method == "set_connected":
                self.equipment_connected = request["params"]["connected"]
            if method == "stop_capture":
                self.busy_after_loss = self.looping = False
            if method == "get_current_equipment":
                result = {k: {"name": n, "connected": self.equipment_connected} for k, n in
                          (("camera", "INDI Camera [ZWO CCD]"), ("mount", "INDI Mount [Telescope Simulator]"))}
            elif method == "get_exposure":
                result = 1000
            elif method == "get_pixel_scale":
                result = 3.9
            elif method == "save_image":
                handle, path = tempfile.mkstemp(prefix="save_image_", dir=self.folder)
                with os.fdopen(handle, "wb") as f:
                    f.write(fits_frame())
                result = {"filename": path}
            elif method == "get_star_image":
                side = 63
                stars = array("H", (int(20 + 180 * 2.718 ** -(((x - 31.4) ** 2 + (y - 30.7) ** 2) / 12))
                                    for y in range(side) for x in range(side)))
                result = {"frame": 1, "width": side, "height": side, "star_pos": [31.4, 30.7],
                          "pixels": base64.b64encode(stars.tobytes()).decode()}
            elif method == "get_exposure_durations":
                result = [500, 1000, 2000, 3000]
            elif method == "get_profile":
                result = {"id": 1, "name": "cosmostro"}
            elif method == "get_camera_binning":
                result = 1
            elif method == "get_algo_param_names":
                result = ["algorithmName", "minMove", "aggression"]
            elif method == "get_algo_param":
                result = 0.2 if request["params"]["name"] == "minMove" else 70
            self._send(client, {"jsonrpc": "2.0", "result": result, "id": request["id"]})
            if method == "capture_single_frame":
                with open(request["params"]["path"], "wb") as out:
                    out.write(fits_frame())
                self._event("SingleFrameComplete", Success=True, Path=request["params"]["path"])
            elif method == "loop":
                self.looping = True
                self._event("LoopingExposures", Frame=1)
            elif method == "set_lock_position":
                self._event("StarSelected", **{k: request["params"][k] for k in "xy"})
            elif method == "guide":
                self.looping = False
                self._calibrate()
                self._event("StartGuiding")
                self.guiding, self.looping = True, False
            elif method == "stop_capture":
                threading.Timer(self.stop_delay, self._finish_stop).start()

    def _finish_stop(self):
        """PHD2 ends the exposure it is on before it says capture has stopped."""
        self.guiding = self.looping = False
        self._event("GuidingStopped")
        self._event("LoopingExposuresStopped")

    def _calibrate(self):
        """West and back, then north and back, the star moving a little each step."""
        self._event("StartCalibration")
        for direction, unit, start in (("West", (4.0, 1.2), 0), ("East", (-4.0, -1.2), 5),
                                       ("North", (-1.2, 4.0), 0), ("South", (1.2, -4.0), 5)):
            for step in range(1, 6):
                base = (unit[0] * -start, unit[1] * -start)
                dx, dy = base[0] + unit[0] * step, base[1] + unit[1] * step
                self._event("Calibrating", dir=direction, step=step, dx=dx, dy=dy,
                            dist=math.hypot(dx, dy), pos=[300 + dx, 200 + dy])
                time.sleep(self.step_time)
        self._event("CalibrationComplete")

    def _lines(self, client):
        try:
            yield from client.makefile("rb")
        except OSError:
            return

    def _steps(self):
        frame = 1
        while True:
            time.sleep(0.2)
            if self.looping:
                frame += 1
                self.on_exposure()
                self._event("LoopingExposures", Frame=frame)
            if self.guiding:
                self._event("GuideStep", RADistanceRaw=random.uniform(-1, 1),
                            DECDistanceRaw=random.uniform(-0.6, 0.6), SNR=40)
