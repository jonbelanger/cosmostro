"""Decides whether the radio is a hotspot or a Wi-Fi client."""

import logging
import queue
import threading
import time
from typing import Callable, Optional

log = logging.getLogger("cosmostro")

PROBE_INTERVAL = 60  # seconds between looks for a known network from hotspot mode
WPA3_TRIAL = 180  # seconds for a first device to get in before going back to WPA2


class Controller:
    def __init__(self, backend, state, led=None, clock: Callable[[], float] = time.monotonic):
        self.backend = backend
        self.state = state
        self.led = led
        self.clock = clock
        self.mode = None  # "hotspot" | "client"
        self.ssid = None
        self.error = None
        self.scan_cache = []
        self._failed = set()  # networks not retried until re-saved or reboot
        self._lost_since = None
        self._last_probe = clock()
        self._last_check = clock()
        self.link = None  # result of the last thorough test of a joined network
        self._requests = queue.Queue()
        self._lock = threading.RLock()

    # -- transitions ---------------------------------------------------

    def _signal(self, pattern: str):
        if self.led:
            self.led.show(pattern)

    def _record(self, mode: str, ssid: str):
        self.mode, self.ssid, self._lost_since = mode, ssid, None
        self._last_probe = self._last_check = self.clock()
        self.state.update(last_switch=int(time.time()))

    def start_hotspot(self, error: Optional[str] = None):
        with self._lock:
            self._signal("switching")
            self.refresh_scan()  # a single radio scans far better before the AP is up
            wanted = self.state["hotspot_radio"], self.state["hotspot_security"]
            used = self.backend.start_hotspot(self.state["hotspot_ssid"], *wanted)
            self._record("hotspot", self.state["hotspot_ssid"])
            self._hotspot_since = self.clock()
            if used != wanted:
                self.state.update(hotspot_radio=used[0], hotspot_security=used[1])
                error = "The chosen radio settings did not start, so they were changed back"
            self.error = error
            self._signal("error" if error else "hotspot")

    def join_known(self) -> bool:
        """Try saved networks that are in range, in priority order."""
        with self._lock:
            saved = self.backend.saved_networks()
            visible = {n["ssid"] for n in self.refresh_scan()}
            for net in saved:
                ssid = net["ssid"]
                if ssid in self._failed or not (net["hidden"] or ssid in visible):
                    continue
                self._signal("switching")
                if not self.backend.connect(ssid):
                    self.error = "Could not join %s" % ssid
                else:
                    self.link = self.backend.link_check()
                    if self.link["ok"]:
                        self._record("client", ssid)
                        self.error = None
                        self._signal("client")
                        return True
                    self.error = "Joined %s, but traffic does not get through (%s)" % (
                        ssid, "%d of %d test packets answered by %s"
                        % (self.link["received"], self.link["sent"], self.link["hop"])
                        if self.link["hop"] else "no next hop to test")
                self._failed.add(ssid)
                log.warning(self.error)
            return False

    def boot(self):
        with self._lock:
            if not self.backend.has_wifi():  # wired only: nothing for this to decide
                self.mode = "wired"
                return
            if self.state["forced_hotspot"] or not self.join_known():
                self.start_hotspot(self.error)

    def switch(self, action: str):
        """action: "hotspot", "client" or "toggle". Blocks while the radio changes."""
        with self._lock:
            if self.mode == "wired":
                return
            if action == "toggle":
                action = "client" if self.mode == "hotspot" else "hotspot"
            if action == "hotspot":
                self.state.update(forced_hotspot=True)
                self.start_hotspot()
                return
            if not self.backend.saved_networks():
                self.error = "No saved networks"
                self._signal("error")
                return
            self.state.update(forced_hotspot=False)
            self._failed.clear()  # an explicit request deserves a fresh attempt
            if not self.join_known():
                self.start_hotspot(self.error or "No saved network in range")

    def network_saved(self, ssid: str):
        with self._lock:
            self._failed.discard(ssid)

    def refresh_scan(self) -> list:
        with self._lock:
            result = self.backend.scan()
            if result:  # keep the old list if the radio could not scan
                self.scan_cache = result
            return self.scan_cache

    # -- periodic work -------------------------------------------------

    def tick(self):
        with self._lock:
            now = self.clock()
            if self.mode is None:  # an earlier attempt failed outright
                self.start_hotspot(self.error)
            elif self.mode == "client":
                alive = self.backend.client_connected()
                # Still joined is not the same as still working. One quiet check a
                # minute, repeated every tick while it is failing.
                if alive and (self._lost_since is not None
                              or now - self._last_check >= PROBE_INTERVAL):
                    self._last_check = now
                    alive = self.backend.link_check(thorough=False)["ok"]
                elif self._lost_since is not None:
                    alive = False
                if alive:
                    self._lost_since = None
                elif self._lost_since is None:
                    self._lost_since = now
                elif now - self._lost_since >= self.state["lost_timeout"]:
                    lost = self.ssid
                    if not self.join_known():
                        self.start_hotspot("Lost connection to %s" % lost)
            elif self.mode == "hotspot":
                # WPA3 may start yet let nobody in, on a box with no other way to reach it.
                if self.state["hotspot_security"] == "wpa3" and not self.state["wpa3_proven"]:
                    if self.backend.authorized_count():
                        self.state.update(wpa3_proven=True)
                    elif now - self._hotspot_since >= WPA3_TRIAL:
                        self.state.update(hotspot_security="wpa2")
                        self.start_hotspot("No device got in with WPA3, so it is back to WPA2")
                        return
                if self.state["forced_hotspot"] or now - self._last_probe < PROBE_INTERVAL:
                    return
                self._last_probe = now
                # Never pull the hotspot out from under someone using it.
                if self.backend.station_count() or not self.backend.saved_networks():
                    return
                known = {n["ssid"] for n in self.backend.saved_networks()} - self._failed
                if known & {n["ssid"] for n in self.refresh_scan()}:
                    if not self.join_known():
                        self.start_hotspot(self.error)

    # -- threading -----------------------------------------------------

    def post(self, job: Callable[[], None]):
        """Run job later on the manager thread, so an HTTP reply can leave first."""
        self._requests.put(job)

    def run(self, stop: threading.Event):
        self._safely(self.boot)
        while not stop.is_set():
            try:
                job = self._requests.get(timeout=5)
            except queue.Empty:
                self._safely(self.tick)
                continue
            time.sleep(1)
            self._safely(job)

    def _safely(self, job):
        try:
            job()
        except Exception:
            log.exception("network operation failed")
            self.error = "Network operation failed, see the log"
            if self.mode != "hotspot":
                try:
                    self.start_hotspot(self.error)  # never leave the Pi unreachable
                except Exception:
                    log.exception("could not start the hotspot")
                    self.mode = None
