"""Appliance settings. Wi-Fi passwords are not kept here: NetworkManager owns them."""

import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
from typing import Optional

DEFAULT_ADMIN_PASSWORD = "admin"
DEFAULT_HOTSPOT_PASSWORD = "cosmostro"
ITERATIONS = 200_000


def hash_password(password: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ITERATIONS)
    return salt + "$" + digest.hex()


def check_password(password: str, stored: str) -> bool:
    salt = stored.split("$", 1)[0]
    return hmac.compare_digest(hash_password(password, salt), stored)


class State:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self.data = {
            "unit_name": "",  # what this appliance is called; empty: the hostname
            "forced_hotspot": False,
            "lost_timeout": 90,
            "hotspot_ssid": "cosmostro",
            "hotspot_password_changed": False,
            "hotspot_radio": "a:36:80mhz",
            "hotspot_security": "wpa2",
            "wpa3_proven": False,  # a device has got in with it
            "admin_hash": None,
            "admin_password_changed": False,
            "last_switch": None,
            "indi_drivers": ["indi_cosmostro_alpaca"],  # programs expect to find it running
            "alpaca_driver_added": True,
            "indi_connect": [],  # devices to reconnect automatically
            "clock": {},  # time zone from the phone, and the power-on it set the clock in
            "site": None,  # where the telescope is now
            "sites": [],  # places saved by name
            "allow": None,  # who may reach the services without a password; None: the default
            "usb_ma": {},  # "vendor:product" -> mA the owner measured, used instead of the declared
            "optics": {},  # main telescope: focal length in mm and reducer or Barlow factor
            "mount_guard": {},  # when to park by itself; see mount.DEFAULT_GUARD
            "alignment": None,  # stars the owner has accepted on the hand controller; see solver.py
        }
        self.defaults = dict(self.data)
        if os.path.exists(path):
            with open(path) as f:
                saved = json.load(f)
            self.data.update(saved)
            if not saved.get("alpaca_driver_added"):  # settings from before it was a driver
                self.data["indi_drivers"] = self.data["indi_drivers"] + ["indi_cosmostro_alpaca"]
        # cosmostro's own Alpaca server has replaced INDI's: both would want port 11111.
        for key, old in (("indi_drivers", "indi_alpaca_server"), ("indi_connect", "INDI Alpaca Server")):
            self.data[key] = [name for name in self.data[key] if name != old]
        if not self.data["admin_hash"]:
            self.update(admin_hash=hash_password(DEFAULT_ADMIN_PASSWORD))

    def reset(self):
        """Back to a new appliance, in one write."""
        with self._lock:
            self.data = dict(self.defaults)
            self.update(admin_hash=hash_password(DEFAULT_ADMIN_PASSWORD))

    def __getitem__(self, key):
        with self._lock:
            return self.data[key]

    def update(self, **changes):
        with self._lock:
            self.data.update(changes)
            directory = os.path.dirname(self.path) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=directory)  # created mode 0600
            with os.fdopen(fd, "w") as f:
                json.dump(self.data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)

    @property
    def must_change_passwords(self) -> bool:
        return not (self["admin_password_changed"] and self["hotspot_password_changed"])
