"""ICameraV4 on an INDI camera."""

import time

from . import base, images
from .base import AlpacaError, DRIVER_ERROR, constant, invalid, params, refused, unsupported

IDLE, WAITING, EXPOSING, READING, DOWNLOAD, ERROR = range(6)
CFA_OFFSETS = {"RGGB": (0, 0), "GRBG": (1, 0), "GBRG": (0, 1), "BGGR": (1, 1)}
EXPOSURE = "CCD_EXPOSURE"
HOLD = 15  # seconds after its picture that the program which took it still has the camera
# What another program may not do to a camera that is held.
HELD = ("startexposure", "abortexposure", "stopexposure", "binx", "biny", "startx", "starty", "numx",
        "numy", "gain", "offset", "readoutmode", "setccdtemperature", "cooleron")


class Camera(base.Device):
    type = "camera"
    version = 4
    state_members = ("CameraState", "CCDTemperature", "CoolerPower", "HeatSinkTemperature",
                     "ImageReady", "IsPulseGuiding", "PercentCompleted")

    def __init__(self, indi, name, driver):
        super().__init__(indi, name, driver)
        self.taken = lambda name: False  # set by the server: is PHD2 using it?
        self.holder, self.held_until = None, 0.0
        self.forget()

    def allow(self, member, client):
        """First to take a picture has the camera, until it has been quiet for a while."""
        if member not in HELD:
            return
        with self.lock:
            now = time.time()
            if self.holder is not None and self.holder != client and self.holder in self.clients \
                    and (self.awaiting or now < self.held_until):
                refused("The camera is in use by another Alpaca program")
            if member == "startexposure":
                if self.taken(self.name):
                    refused("The camera is in use by PHD2 for guiding")
                self.holder = client

    def forget(self):
        """A new session starts with a full frame, no binning and no image."""
        self.binx = self.biny = 1
        self.startx = self.starty = 0
        self.numx = self.numy = None  # None: whatever fills the sensor
        self.image = None
        self.awaiting = False
        self.failed = ""
        self.duration = None
        self.started = 0.0
        self.started_text = ""
        self.pulse_until = 0.0
        self.restore_upload = None

    def prepare(self):
        self.indi.want_blobs(self.name)
        self.wait(lambda: self.has("CCD_INFO") and self.has(EXPOSURE), 15, f"{self.name} did not report a camera")

    # ---- what arrives from INDI

    def blob(self, prop, data, form, size):
        if not self.awaiting:  # another client's exposure
            return
        with self.lock:
            if not self.awaiting:
                return
            try:
                self.image = images.decode(data, form, size)
            except (ValueError, KeyError, OSError) as e:
                self.failed = str(e)
                print(f"{self.name}: {e}", flush=True)
            self.awaiting = False
            self.held_until = time.time() + HOLD
            self._restore()

    def changed(self, prop):
        if prop == EXPOSURE and self.awaiting and self.indi.alert(self.name, EXPOSURE):
            self.failed, self.awaiting = "The exposure failed", False
            self._restore()

    def _restore(self):
        if self.restore_upload:
            self.indi.set(self.name, "UPLOAD_MODE", {self.restore_upload: True})
            self.restore_upload = None

    # ---- the sensor

    def info(self, element):
        return self.get("CCD_INFO", element, 0)

    def get_cameraxsize(self):
        return int(self.info("CCD_MAX_X"))

    def get_cameraysize(self):
        return int(self.info("CCD_MAX_Y"))

    def get_pixelsizex(self):
        return self.info("CCD_PIXEL_SIZE_X") or self.info("CCD_PIXEL_SIZE")

    def get_pixelsizey(self):
        return self.info("CCD_PIXEL_SIZE_Y") or self.info("CCD_PIXEL_SIZE")

    def get_maxadu(self):
        return (1 << int(self.info("CCD_BITSPERPIXEL") or 16)) - 1

    # Our patched ZWO and QHY drivers report these in CCD_GAIN_INFO; 0 or absent means unknown,
    # and then these two are placeholders, not measurements.
    def get_electronsperadu(self):
        return self.get("CCD_GAIN_INFO", "ELECTRONS_PER_ADU", 0) or 1.0

    def get_fullwellcapacity(self):
        return self.get("CCD_GAIN_INFO", "FULL_WELL", 0) or float(self.get_maxadu())

    def get_sensorname(self):
        return ""

    def _cfa(self):
        return str(self.get("CCD_CFA", "CFA_TYPE", "") or "").upper()

    def get_sensortype(self):
        return 2 if self._cfa() in CFA_OFFSETS else 0

    def _bayer(self, axis):
        if not self.get_sensortype():
            unsupported("A monochrome sensor has no Bayer offset")
        extra = int(base.parse(self.get("CCD_CFA", "CFA_OFFSET_" + "XY"[axis], "0") or "0", float))
        return (CFA_OFFSETS[self._cfa()][axis] + extra) % 2

    def get_bayeroffsetx(self):
        return self._bayer(0)

    def get_bayeroffsety(self):
        return self._bayer(1)

    get_hasshutter = constant(False)

    # ---- binning and subframe: held here, and given to the camera when an exposure starts

    def get_maxbinx(self):
        if not self.writable("CCD_BINNING"):
            return 1
        return max(1, int(self.limits("CCD_BINNING", "HOR_BIN")[1]))

    def get_maxbiny(self):
        if not self.writable("CCD_BINNING"):
            return 1
        return max(1, int(self.limits("CCD_BINNING", "VER_BIN")[1]))

    get_canasymmetricbin = constant(False)

    def get_binx(self):
        return self.binx

    def get_biny(self):
        return self.biny

    def _bin(self, value):
        if not 1 <= value <= min(self.get_maxbinx(), self.get_maxbiny()):
            invalid("Binning is out of range")
        self.binx = self.biny = value

    @params(BinX=int)
    def put_binx(self, BinX):
        self._bin(BinX)

    @params(BinY=int)
    def put_biny(self, BinY):
        self._bin(BinY)

    def get_startx(self):
        return self.startx

    def get_starty(self):
        return self.starty

    def get_numx(self):
        return self.numx if self.numx is not None else self.get_cameraxsize() // self.binx

    def get_numy(self):
        return self.numy if self.numy is not None else self.get_cameraysize() // self.biny

    @params(StartX=int)
    def put_startx(self, StartX):
        self.startx = StartX

    @params(StartY=int)
    def put_starty(self, StartY):
        self.starty = StartY

    @params(NumX=int)
    def put_numx(self, NumX):
        self.numx = NumX

    @params(NumY=int)
    def put_numy(self, NumY):
        self.numy = NumY

    # ---- exposing

    def _range(self):
        low, high, step = self.limits(EXPOSURE, "CCD_EXPOSURE_VALUE")
        return low, high or 3600.0, step

    def get_exposuremin(self):
        return self._range()[0]

    def get_exposuremax(self):
        return self._range()[1]

    def get_exposureresolution(self):
        return 0.0

    @params(Duration=float, Light=bool)
    def put_startexposure(self, Duration, Light):
        with self.lock:
            low, high, _ = self._range()
            width, height = self.get_numx(), self.get_numy()
            if Duration < 0 or Duration > high:
                invalid("Duration is out of range")
            if (self.startx < 0 or self.starty < 0 or width < 1 or height < 1
                    or (self.startx + width) * self.binx > self.get_cameraxsize()
                    or (self.starty + height) * self.biny > self.get_cameraysize()):
                invalid("The subframe does not fit the sensor")
            if self.awaiting:
                refused("An exposure is already running")
            if self.busy(EXPOSURE):  # starting over it would mix up whose picture is whose
                refused("The camera is in use by another program, such as PHD2 while it loops or guides")
            # Another program may have left the camera saving locally or sending its own format.
            if self.on("UPLOAD_MODE") == "UPLOAD_LOCAL":
                self.restore_upload = "UPLOAD_LOCAL"
                self.press("UPLOAD_MODE", "UPLOAD_BOTH")
            if self.has("CCD_TRANSFER_FORMAT") and self.on("CCD_TRANSFER_FORMAT") != "FORMAT_FITS":
                self.press("CCD_TRANSFER_FORMAT", "FORMAT_FITS")
            self._shape(width, height)
            if self.has("CCD_FRAME_TYPE"):
                self.press("CCD_FRAME_TYPE", "FRAME_LIGHT" if Light else "FRAME_DARK")
            self.image, self.failed, self.awaiting = None, "", True
            self.duration, self.started = Duration, time.time()
            self.started_text = base.utc_text(self.started)[:-1]
            self.held_until = time.time() + Duration + HOLD
            self.set(EXPOSURE, CCD_EXPOSURE_VALUE=max(Duration, low))

    def _shape(self, width, height):
        """Give the camera the subframe and binning. INDI counts unbinned pixels, and refuses a binning
        that the subframe in force does not divide by: so the subframe goes first, and again after."""
        def frame():
            if self.has("CCD_FRAME"):
                self.set("CCD_FRAME", X=self.startx * self.binx, Y=self.starty * self.biny,
                         WIDTH=width * self.binx, HEIGHT=height * self.biny)

        frame()
        if not self.writable("CCD_BINNING"):
            return
        self.set("CCD_BINNING", HOR_BIN=self.binx, VER_BIN=self.biny)
        self.wait(lambda: not self.busy("CCD_BINNING"), 5, "The camera did not answer about binning")
        if int(self.get("CCD_BINNING", "HOR_BIN", 1)) != self.binx:
            invalid(f"The camera cannot bin {self.binx}x{self.biny} with this subframe")
        frame()

    get_canabortexposure = constant(True)
    get_canstopexposure = constant(False)

    @params()
    def put_abortexposure(self):
        with self.lock:
            if self.awaiting and self.has("CCD_ABORT_EXPOSURE"):
                self.press("CCD_ABORT_EXPOSURE", "ABORT")
            self.awaiting = False
            self._restore()

    @params()
    def put_stopexposure(self):
        unsupported("This camera can abort, but not stop and keep the image")

    def get_camerastate(self):
        if self.failed:
            return ERROR
        if self.awaiting:
            return EXPOSING if time.time() - self.started < self.duration or self.busy(EXPOSURE) else DOWNLOAD
        return EXPOSING if self.busy(EXPOSURE) else IDLE  # another client may be exposing

    def get_imageready(self):
        return self.image is not None

    def get_percentcompleted(self):
        if self.image is not None:
            return 100
        if not self.awaiting or not self.duration:
            return 0
        return max(0, min(99, int(100 * (time.time() - self.started) / self.duration)))

    def get_lastexposureduration(self):
        if self.duration is None:
            refused("No exposure has been taken")
        return self.duration

    def get_lastexposurestarttime(self):
        if self.duration is None:
            refused("No exposure has been taken")
        return self.started_text

    def current_image(self):
        if self.failed:
            raise AlpacaError(DRIVER_ERROR, self.failed)
        if self.image is None:
            refused("No image is ready")
        return self.image

    # ---- gain and offset: ZWO and QHY keep them among their controls

    def _control(self, standard, element):
        if self.has(standard):
            found = self.indi.prop(self.name, standard)
            return standard, next(iter(found.values))
        controls = self.indi.prop(self.name, "CCD_CONTROLS")
        if controls and element in controls.values:
            return "CCD_CONTROLS", element
        unsupported(f"This camera has no {element.lower()}")

    def _read_control(self, standard, element, which=None):
        prop, key = self._control(standard, element)
        if which is None:
            return int(self.get(prop, key, 0))
        return int(self.limits(prop, key)[which])

    def _write_control(self, standard, element, value):
        prop, key = self._control(standard, element)
        low, high, _ = self.limits(prop, key)
        if not low <= value <= high:
            invalid(f"{element} is out of range")
        self.set(prop, **{key: value})

    def get_gain(self):
        return self._read_control("CCD_GAIN", "Gain")

    def get_gainmin(self):
        return self._read_control("CCD_GAIN", "Gain", 0)

    def get_gainmax(self):
        return self._read_control("CCD_GAIN", "Gain", 1)

    @params(Gain=int)
    def put_gain(self, Gain):
        self._write_control("CCD_GAIN", "Gain", Gain)

    def get_offset(self):
        return self._read_control("CCD_OFFSET", "Offset")

    def get_offsetmin(self):
        return self._read_control("CCD_OFFSET", "Offset", 0)

    def get_offsetmax(self):
        return self._read_control("CCD_OFFSET", "Offset", 1)

    @params(Offset=int)
    def put_offset(self, Offset):
        self._write_control("CCD_OFFSET", "Offset", Offset)

    def get_gains(self):
        unsupported("Gain is a value here, not a list")

    def get_offsets(self):
        unsupported("Offset is a value here, not a list")

    # ---- cooling

    def get_cansetccdtemperature(self):
        return self.writable("CCD_TEMPERATURE")

    def get_cangetcoolerpower(self):
        return self.has("CCD_COOLER_POWER")

    def get_ccdtemperature(self):
        if not self.has("CCD_TEMPERATURE"):
            unsupported("This camera has no temperature sensor")
        return self.get("CCD_TEMPERATURE", "CCD_TEMPERATURE_VALUE", 0.0)

    def get_setccdtemperature(self):
        if not self.get_cansetccdtemperature():
            unsupported("This camera cannot be cooled")
        target = getattr(self, "target_temperature", None)
        return self.get_ccdtemperature() if target is None else target

    @params(SetCCDTemperature=float)
    def put_setccdtemperature(self, SetCCDTemperature):
        if not self.get_cansetccdtemperature():
            unsupported("This camera cannot be cooled")
        low, high, _ = self.limits("CCD_TEMPERATURE", "CCD_TEMPERATURE_VALUE")
        if low == high:
            low, high = -100.0, 60.0
        if not max(low, -100.0) <= SetCCDTemperature <= min(high, 99.0):
            invalid("Temperature is out of range")
        self.target_temperature = SetCCDTemperature
        self.set("CCD_TEMPERATURE", CCD_TEMPERATURE_VALUE=SetCCDTemperature)

    def get_cooleron(self):
        if not self.has("CCD_COOLER"):
            unsupported("This camera has no cooler")
        return bool(self.get("CCD_COOLER", "COOLER_ON"))

    @params(CoolerOn=bool)
    def put_cooleron(self, CoolerOn):
        self.press("CCD_COOLER", "COOLER_ON" if CoolerOn else "COOLER_OFF")

    def get_coolerpower(self):
        if not self.has("CCD_COOLER_POWER"):
            unsupported("This camera does not report cooler power")
        found = self.indi.prop(self.name, "CCD_COOLER_POWER")
        return next(iter(found.values.values()))

    def get_heatsinktemperature(self):
        unsupported()

    # ---- the rest

    get_canfastreadout = constant(False)

    def get_fastreadout(self):
        unsupported()

    @params(FastReadout=bool)
    def put_fastreadout(self, FastReadout):
        unsupported()

    get_readoutmodes = constant(["Normal"])
    get_readoutmode = constant(0)

    @params(ReadoutMode=int)
    def put_readoutmode(self, ReadoutMode):
        if ReadoutMode != 0:
            invalid("There is one readout mode")

    def get_subexposureduration(self):
        unsupported()

    @params(SubExposureDuration=float)
    def put_subexposureduration(self, SubExposureDuration):
        unsupported()

    def get_canpulseguide(self):
        return self.has("TELESCOPE_TIMED_GUIDE_NS")

    def get_ispulseguiding(self):
        if not self.get_canpulseguide():
            unsupported("This camera has no guide port")
        return time.monotonic() < self.pulse_until

    @params(Direction=int, Duration=int)
    def put_pulseguide(self, Direction, Duration):
        if not self.get_canpulseguide():
            unsupported("This camera has no guide port")
        pulse(self, Direction, Duration)


def pulse(device, direction, duration):
    """North 0, south 1, east 2, west 3; the duration is in milliseconds."""
    if direction not in (0, 1, 2, 3) or duration < 0:
        invalid("Direction must be 0 to 3 and Duration not negative")
    axis, element = (("NS", "N"), ("NS", "S"), ("WE", "E"), ("WE", "W"))[direction]
    device.pulse_until = time.monotonic() + duration / 1000
    device.set("TELESCOPE_TIMED_GUIDE_" + axis,
               **{f"TIMED_GUIDE_{n}": duration if n == element else 0 for n in axis})

