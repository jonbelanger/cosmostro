"""What every Alpaca device shares: errors, parameters, connecting, and finding its members."""

import datetime
import threading
import time

from . import NAME, VERSION

NOT_IMPLEMENTED, INVALID_VALUE, VALUE_NOT_SET, NOT_CONNECTED = 0x400, 0x401, 0x402, 0x407
PARKED, INVALID_OPERATION, ACTION_NOT_IMPLEMENTED, DRIVER_ERROR = 0x408, 0x40B, 0x40C, 0x500


class AlpacaError(Exception):
    def __init__(self, number, message):
        super().__init__(message)
        self.number = number


class BadRequest(Exception):
    """Not a request the standard allows: answered with HTTP 400."""


def unsupported(what="This device cannot do that"):
    raise AlpacaError(NOT_IMPLEMENTED, what)


def invalid(what):
    raise AlpacaError(INVALID_VALUE, what)


def refused(what):
    raise AlpacaError(INVALID_OPERATION, what)


def params(**kinds):
    """The parameters a member takes, with their exact names: bool, int, float or str."""
    def mark(function):
        function.params = kinds
        return function
    return mark


def anytime(function):
    """Answers even when not connected."""
    function.anytime = True
    return function


def constant(value):
    return lambda self: value


def parse(text: str, kind):
    if kind is bool:
        if text.lower() not in ("true", "false"):
            raise ValueError
        return text.lower() == "true"
    value = kind(text)
    if kind is float and value - value != 0:  # inf and nan
        raise ValueError
    return value


def utc_text(seconds=None) -> str:
    moment = datetime.datetime.fromtimestamp(time.time() if seconds is None else seconds, datetime.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Device:
    type = ""
    version = 1
    state_members = ()  # reported by DeviceState

    def __init__(self, indi, name: str, driver: str):
        self.indi, self.name, self.driver = indi, name, driver
        self.clients = set()  # Alpaca client ids that said Connect
        self.connecting = False
        self.lock = threading.RLock()

    # ---- INDI shorthands

    def get(self, prop, element, default=None):
        return self.indi.value(self.name, prop, element, default)

    def on(self, prop):
        return self.indi.on(self.name, prop)

    def has(self, prop) -> bool:
        return self.indi.prop(self.name, prop) is not None

    def busy(self, prop) -> bool:
        return self.indi.busy(self.name, prop)

    def writable(self, prop) -> bool:
        found = self.indi.prop(self.name, prop)
        return bool(found) and found.perm != "ro"

    def limits(self, prop, element):
        found = self.indi.prop(self.name, prop)
        if not found or element not in found.ranges:
            return 0.0, 0.0, 0.0
        return tuple(found.ranges[element])

    def set(self, prop, **values):
        if not self.indi.set(self.name, prop, values):
            unsupported(f"{self.name} has no {prop}")

    def press(self, prop, element):
        """Turn one switch on."""
        found = self.indi.prop(self.name, prop)
        if not found or element not in found.values:
            unsupported(f"{self.name} has no {prop}.{element}")
        self.set(prop, **{element: True})

    def wait(self, ready, timeout=30.0, what="The device did not finish in time"):
        if not self.indi.wait(ready, timeout):
            raise AlpacaError(DRIVER_ERROR, what)

    def check(self, prop, what):
        if self.indi.alert(self.name, prop):
            raise AlpacaError(DRIVER_ERROR, f"{what} failed: the driver reports an error")

    # ---- connecting

    def hardware(self) -> bool:
        return bool(self.get("CONNECTION", "CONNECT"))

    def connect_hardware(self):
        if not self.hardware():
            self.indi.set(self.name, "CONNECTION", {"CONNECT": True, "DISCONNECT": False})
            ok = self.indi.wait(lambda: self.hardware() and not self.busy("CONNECTION"), 30)
            if not ok:
                raise AlpacaError(NOT_CONNECTED, f"INDI could not connect {self.name}")
            self.indi.wait(lambda: False, 1.0)  # let the driver define its properties
        self.prepare()

    def prepare(self):
        """Called on each connect, once the hardware is up."""

    def forget(self):
        """Called when the last client leaves. The hardware stays connected for PHD2 and KStars."""

    def connected(self, client: int) -> bool:
        return client in self.clients and self.hardware()

    def set_connected(self, client: int, wanted: bool):
        with self.lock:
            if wanted:
                first = not self.clients
                if first:
                    self.forget()
                self.connect_hardware()
                self.clients.add(client)
            else:
                self.clients.discard(client)
                if not self.clients:
                    self.forget()

    def connect_later(self, client: int, wanted: bool):
        def work():
            try:
                self.set_connected(client, wanted)
            except AlpacaError as e:
                print(f"{self.name}: {e}", flush=True)
            finally:
                self.connecting = False
        self.connecting = True
        threading.Thread(target=work, daemon=True).start()

    # ---- members every device has

    @anytime
    def get_name(self):
        return self.name

    @anytime
    def get_description(self):
        return f"{self.name} ({NAME})"

    @anytime
    def get_driverinfo(self):
        return f"{NAME} {VERSION}, INDI driver {self.driver}"

    @anytime
    def get_driverversion(self):
        return "1.0"

    @anytime
    def get_interfaceversion(self):
        return self.version

    @anytime
    def get_supportedactions(self):
        return []

    @params(Action=str, Parameters=str)
    def put_action(self, Action, Parameters):
        raise AlpacaError(ACTION_NOT_IMPLEMENTED, f"No action named {Action}")

    @params(Command=str, Raw=bool)
    def put_commandblind(self, Command, Raw):
        unsupported()

    put_commandbool = put_commandstring = put_commandblind

    def get_devicestate(self):
        state = []
        for member in self.state_members:
            try:
                value = getattr(self, "get_" + member.lower())()
            except AlpacaError:
                continue
            state.append({"Name": member, "Value": value})
        state.append({"Name": "TimeStamp", "Value": utc_text()})
        return state
