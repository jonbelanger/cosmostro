"""Who may reach the services that have no password of their own, or only SSH's: INDI, Alpaca,
the compression relay, PHD2 and SSH. Enforced by the Pi's firewall, so it holds for programs
that are not ours. The web page is not affected: it has a login."""

import ipaddress
import json

# Addresses that cannot be routed over the internet. 100.64/10 is what Tailscale uses.
DEFAULT = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16",
           "fc00::/7", "fe80::/10"]
MOST = 64
# Open to all: the web page, and what a hotspot needs to serve its clients.
OPEN_TCP = (53, 80, 443)
ALPACA_DISCOVERY = 32227
SEEN = "7d"  # how long a connection is remembered
SEEN_SECONDS = 7 * 24 * 3600


def normalize(entries) -> list:
    """Addresses or ranges as written by a person -> ranges, or ValueError."""
    if not isinstance(entries, list) or len(entries) > MOST:
        raise ValueError("Give at most %d addresses or ranges" % MOST)
    found = []
    for entry in entries:
        try:
            network = str(ipaddress.ip_network(str(entry).strip(), strict=False))
        except ValueError:
            raise ValueError("Not an address or range: %.60s" % entry)
        if "%" in network:
            raise ValueError("Leave out the %% part: %.60s" % entry)
        if network not in found:
            found.append(network)
    return found


def ruleset(entries: list) -> str:
    """One nft transaction. Every TCP port but the open ones is for listed addresses only, so a
    relay or Alpaca server moved to another port is still covered. The sets of who has connected
    are kept when the rules are replaced."""
    open_ports = ", ".join(map(str, OPEN_TCP))
    lines = ["add table inet cosmostro_access"]
    for version in (4, 6):
        for name in ("seen", "blocked"):
            lines.append("add set inet cosmostro_access %s%d { type ipv%d_addr . inet_service; size 1024; "
                         "flags dynamic,timeout; timeout %s; }" % (name, version, version, SEEN))
    lines += ["add chain inet cosmostro_access input { type filter hook input priority -5; policy accept; }",
              "flush chain inet cosmostro_access input"]

    def rule(text):
        lines.append("add rule inet cosmostro_access input " + text)

    rule('iifname "lo" accept')
    for version, family in ((4, "ip"), (6, "ip6")):
        source = "%s saddr . tcp dport" % family
        listed = [e for e in entries if ipaddress.ip_network(e).version == version]
        rule("ct state new tcp dport { %s } update @seen%d { %s } accept" % (open_ports, version, source))
        if listed:
            allow = "%s saddr { %s }" % (family, ", ".join(listed))
            rule("%s ct state new meta l4proto tcp update @seen%d { %s }" % (allow, version, source))
            rule("%s meta l4proto tcp accept" % allow)
            rule("%s udp dport %d accept" % (allow, ALPACA_DISCOVERY))
        rule("ct state new meta nfproto ipv%d meta l4proto tcp tcp dport != { %s } "
             "update @blocked%d { %s }" % (version, open_ports, version, source))
    rule("tcp dport != { %s } ct state new drop" % open_ports)
    rule("udp dport %d drop" % ALPACA_DISCOVERY)
    return "\n".join(lines) + "\n"


def connections(listing: str) -> list:
    """What `nft -j list table inet cosmostro_access` says -> [{address, port, blocked, ago}],
    newest first. ago is in seconds."""
    found = []
    for item in json.loads(listing or "{}").get("nftables", []):
        found_set = item.get("set") or {}
        name = found_set.get("name", "")
        for element in found_set.get("elem", []):
            element = element.get("elem", {})
            address, port = element["val"]["concat"]
            found.append({"address": address, "port": port, "blocked": name.startswith("blocked"),
                          "ago": max(0, SEEN_SECONDS - element.get("expires", SEEN_SECONDS))})
    return sorted(found, key=lambda c: (c["ago"], c["address"], c["port"]))
