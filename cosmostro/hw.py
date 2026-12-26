"""Optional button (BCM 17) and LED (BCM 27). The appliance works without either."""

import logging

log = logging.getLogger("cosmostro")

# pattern -> (on seconds, off seconds, times; None repeats until replaced)
PATTERNS = {"hotspot": (0.6, 0.6, 3), "client": (0.12, 0.12, 6),
            "switching": (0.07, 0.07, None), "error": (1.5, 0.5, 2)}


class Led:
    def __init__(self, pin: int = 27):
        from gpiozero import LED
        self._led = LED(pin)

    def show(self, pattern: str):
        on, off, times = PATTERNS[pattern]
        self._led.blink(on, off, times, background=True)


def setup(on_hold, button_pin: int = 17):
    """Return (led, button), with None for whatever the system cannot provide."""
    led = button = None
    try:
        from gpiozero import Button
        led = Led()
        button = Button(button_pin, pull_up=True, hold_time=2, bounce_time=0.05)
        button.when_held = on_hold
    except Exception as e:
        log.warning("GPIO not available: %s", e)
    return led, button
