"""One file to send or read after something went wrong. No passwords, no location, no accounts."""

import gzip
import json
import re
import subprocess
import time

COMMANDS = (
    ("system", ["uname", "-a"]),
    ("uptime", ["uptime"]),
    ("power and heat", ["sh", "-c", "vcgencmd get_throttled; vcgencmd measure_temp; vcgencmd measure_volts"]),
    ("restarts", ["journalctl", "--list-boots", "--no-pager"]),
    ("log, this start", ["journalctl", "-b", "0", "-n", "4000", "--no-pager"]),
    ("log, the start before", ["journalctl", "-b", "-1", "-n", "2000", "--no-pager"]),
    ("kernel", ["dmesg"]),
    ("memory", ["free", "-h"]),
    ("disk", ["df", "-h"]),
    ("usb", ["lsusb"]),
    ("network devices", ["nmcli", "device"]),
    ("INDI connections", ["indi_getprop", "-t", "2", "*.CONNECTION.CONNECT", "*.DRIVER_INFO.*"]),
)
# Left out of the settings: the password hash, and where the telescope is.
PRIVATE = ("admin_hash", "site", "sites", "clock")
# Tailscale writes these to the log: who signed in, and links that would let someone else in.
REDACT = ((re.compile(r"https://login\.tailscale\.com/\S+"), "[sign-in link]"),
          (re.compile(r"[\w.+-]+@(?:[\w-]+\.[\w.-]+|github|passkey)\b|\b[\w.+-]+@(?=[\s,)\]]|$)", re.M), "[account]"))


def run(command: list) -> str:
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return "not available: %s\n" % type(e).__name__
    return result.stdout + result.stderr


def collect(state: dict, health: list, run=run) -> bytes:
    """Gzipped text."""
    parts = ["Cosmostro diagnostics, %s\n" % time.strftime("%Y-%m-%d %H:%M:%S %Z"),
             "Contains logs, device names and network names. Read it before sharing it.\n",
             "\n===== health =====\n%s\n" % "\n".join("%s: %s" % (h["level"], h["text"]) for h in health),
             "\n===== settings =====\n%s\n" % json.dumps(
                 {k: v for k, v in state.items() if k not in PRIVATE}, indent=2)]
    for title, command in COMMANDS:
        parts.append("\n===== %s =====\n%s" % (title, run(command)))
    text = "".join(parts)
    for pattern, stand_in in REDACT:
        text = pattern.sub(stand_in, text)
    return gzip.compress(text.encode())
