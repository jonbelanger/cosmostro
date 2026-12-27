"""Shared by the real and simulated backends."""

import ipaddress

PORTAL_URL = "http://192.168.4.1/"
# Hotspot radio settings, "band:channel:width". Only channels that need no radar check:
# an access point may not start on those. Security: nothing older than WPA2 with AES.
RADIOS = [("a:36:80mhz", "5 GHz, channel 36, 80 MHz wide (fastest)"),
          ("a:149:80mhz", "5 GHz, channel 149, 80 MHz wide"),
          ("a:36:40mhz", "5 GHz, channel 36, 40 MHz wide"),
          ("a:36:20mhz", "5 GHz, channel 36, 20 MHz wide"),
          ("a:149:20mhz", "5 GHz, channel 149, 20 MHz wide"),
          ("bg:1:auto", "2.4 GHz, channel 1 (longer range, slower)"),
          ("bg:6:auto", "2.4 GHz, channel 6"),
          ("bg:11:auto", "2.4 GHz, channel 11")]
SECURITY = {"wpa2": "WPA2 Personal (AES)", "wpa3": "WPA3 Personal (SAE)"}

# What the hotspot's DNS answers to bring a device to the config page. It must not look
# private: Android reads a private answer as "no internet" and offers no sign-in. This is
# a documentation address (RFC 5737) that nothing real uses; the Pi takes traffic for it.
PORTAL_ADDRESS = "203.0.113.1"
# Where phones and laptops look to see whether a new Wi-Fi network has a sign-in page.
PROBE_HOSTS = ("captive.apple.com", "connectivitycheck.gstatic.com",
               "connectivitycheck.android.com", "clients3.google.com",
               "www.msftconnecttest.com", "www.msftncsi.com", "detectportal.firefox.com")
HOTSPOT_V4 = "192.168.4.1/24"
HOTSPOT_V6 = "fd63:6f73:6d6f::1/64"  # private (ULA) range advertised to hotspot clients
WIRED_V4 = "192.168.5.1/24"
WIRED_V6 = "fd63:6f73:6d6f:1::1/64"  # used when the wired port is in "share" mode


def countries(path: str = "/usr/share/zoneinfo/iso3166.tab") -> list:
    """[code, name] pairs from the system's own ISO 3166 table, sorted by name."""
    try:
        with open(path, encoding="utf-8") as f:
            rows = [line.rstrip("\n").split("\t") for line in f if not line.startswith("#")]
    except OSError:
        return [["US", "United States"]]
    return sorted((row[:2] for row in rows if len(row) > 1), key=lambda row: row[1])


def our_name(host: str, hostname: str) -> bool:
    """Is this Host header an address, or a name this appliance can go by? A page from elsewhere
    can point its own name at us, but not use one of these."""
    if host.startswith("["):
        return True
    host = host.rsplit(":", 1)[0].lower().rstrip(".")
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        name = hostname.lower()
        names = ("", "localhost", name) + tuple(name + s for s in (".local", ".lan", ".home", ".home.arpa"))
        return host in names or host.endswith(".ts.net")


class NetError(Exception):
    """A failure with a message that is safe to show the user."""
