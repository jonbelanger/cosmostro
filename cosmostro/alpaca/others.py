"""Focusers, filter wheels and rotators."""

from . import base
from .base import constant, invalid, params, refused, unsupported

FOCUS, STEP = "ABS_FOCUS_POSITION", "REL_FOCUS_POSITION"
ANGLE = "ABS_ROTATOR_ANGLE"


class Focuser(base.Device):
    type = "focuser"
    version = 4
    state_members = ("IsMoving", "Position", "Temperature")

    def prepare(self):
        self.wait(lambda: self.has(FOCUS) or self.has(STEP), 15, f"{self.name} did not report a focuser")

    def get_absolute(self):
        return self.has(FOCUS)

    def get_position(self):
        if not self.has(FOCUS):
            unsupported("This focuser does not know its position")
        return int(self.get(FOCUS, "FOCUS_ABSOLUTE_POSITION", 0))

    def get_maxstep(self):
        if self.has("FOCUS_MAX"):
            return int(self.get("FOCUS_MAX", "FOCUS_MAX_VALUE", 0))
        if self.has(FOCUS):
            return int(self.limits(FOCUS, "FOCUS_ABSOLUTE_POSITION")[1])
        return int(self.limits(STEP, "FOCUS_RELATIVE_POSITION")[1])

    def get_maxincrement(self):
        if self.has(STEP):
            return int(self.limits(STEP, "FOCUS_RELATIVE_POSITION")[1]) or self.get_maxstep()
        return self.get_maxstep()

    def get_stepsize(self):
        unsupported("The step size is not known")

    def get_ismoving(self):
        return self.busy(FOCUS) or self.busy(STEP)

    get_tempcompavailable = constant(False)
    get_tempcomp = constant(False)

    @params(TempComp=bool)
    def put_tempcomp(self, TempComp):
        unsupported("Temperature compensation is not available")

    def get_temperature(self):
        if not self.has("FOCUS_TEMPERATURE"):
            unsupported("This focuser has no temperature sensor")
        return self.get("FOCUS_TEMPERATURE", "TEMPERATURE", 0.0)

    @params(Position=int)
    def put_move(self, Position):
        if self.has(FOCUS):
            self.set(FOCUS, FOCUS_ABSOLUTE_POSITION=max(0, min(Position, self.get_maxstep())))
        else:
            self.press("FOCUS_MOTION", "FOCUS_INWARD" if Position < 0 else "FOCUS_OUTWARD")
            self.set(STEP, FOCUS_RELATIVE_POSITION=min(abs(Position), self.get_maxincrement()))

    @params()
    def put_halt(self):
        self.press("FOCUS_ABORT_MOTION", "ABORT")


class FilterWheel(base.Device):
    type = "filterwheel"
    version = 3
    state_members = ("Position",)

    def prepare(self):
        self.wait(lambda: self.has("FILTER_SLOT"), 15, f"{self.name} did not report a filter wheel")

    def _count(self):
        return int(self.limits("FILTER_SLOT", "FILTER_SLOT_VALUE")[1]) or 1

    def get_names(self):
        found = self.indi.prop(self.name, "FILTER_NAME")
        names = list(found.values.values()) if found else []
        return (names + [f"Filter {i + 1}" for i in range(len(names), self._count())])[:self._count()]

    def get_focusoffsets(self):
        return [0] * self._count()

    def get_position(self):
        if self.busy("FILTER_SLOT"):
            return -1
        return int(self.get("FILTER_SLOT", "FILTER_SLOT_VALUE", 1)) - 1

    @params(Position=int)
    def put_position(self, Position):
        if not 0 <= Position < self._count():
            invalid("There is no such filter slot")
        self.set("FILTER_SLOT", FILTER_SLOT_VALUE=Position + 1)


class Rotator(base.Device):
    type = "rotator"
    version = 4
    state_members = ("IsMoving", "MechanicalPosition", "Position")

    def __init__(self, indi, name, driver):
        super().__init__(indi, name, driver)
        self.offset = 0.0  # sky angle minus mechanical angle, set by Sync
        self.target = None

    def prepare(self):
        self.wait(lambda: self.has(ANGLE), 15, f"{self.name} did not report a rotator")

    def get_mechanicalposition(self):
        return self.get(ANGLE, "ANGLE", 0.0) % 360

    def get_position(self):
        return (self.get_mechanicalposition() + self.offset) % 360

    def get_targetposition(self):
        return self.get_position() if self.target is None else self.target

    def get_ismoving(self):
        return self.busy(ANGLE)

    def get_stepsize(self):
        unsupported("The step size is not known")

    def get_canreverse(self):
        return self.has("ROTATOR_REVERSE")

    def get_reverse(self):
        if not self.get_canreverse():
            unsupported()
        return bool(self.get("ROTATOR_REVERSE", "INDI_ENABLED"))

    @params(Reverse=bool)
    def put_reverse(self, Reverse):
        if not self.get_canreverse():
            unsupported()
        self.press("ROTATOR_REVERSE", "INDI_ENABLED" if Reverse else "INDI_DISABLED")

    def _go(self, mechanical):
        if self.get_ismoving():
            refused("The rotator is already moving")
        self.set(ANGLE, ANGLE=mechanical % 360)

    @params(Position=float)
    def put_movemechanical(self, Position):
        if not 0 <= Position < 360:
            invalid("The angle must lie between 0 and 360")
        self.target = (Position + self.offset) % 360
        self._go(Position)

    @params(Position=float)
    def put_moveabsolute(self, Position):
        if not 0 <= Position < 360:
            invalid("The angle must lie between 0 and 360")
        self.target = Position
        self._go(Position - self.offset)

    @params(Position=float)
    def put_move(self, Position):
        self.target = (self.get_position() + Position) % 360
        self._go(self.get_mechanicalposition() + Position)

    @params(Position=float)
    def put_sync(self, Position):
        if not 0 <= Position < 360:
            invalid("The angle must lie between 0 and 360")
        self.offset = (Position - self.get_mechanicalposition()) % 360
        self.target = Position

    @params()
    def put_halt(self):
        self.press("ROTATOR_ABORT_MOTION", "ABORT")
