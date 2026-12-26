"""Answering Alpaca discovery on every network the Pi is on, IPv4 and IPv6.

The answer leaves by the interface the question came in on, so it works with cable and Wi-Fi on one
network, and the IPv6 group is joined again as interfaces come and go (hotspot, client, cable)."""

import json
import socket
import struct
import sys
import threading

PORT = 32227
GROUP = "ff12::a1:9aca"
LINUX = sys.platform.startswith("linux")
IP_PKTINFO = 8  # not named by every Python build


class Discovery:
    def __init__(self, alpaca_port: int, port: int = PORT):
        self.reply = json.dumps({"AlpacaPort": alpaca_port}).encode()
        self.port = port
        self.sockets = []
        self.joined = set()
        self._stop = threading.Event()

    def start(self):
        for family in (socket.AF_INET, socket.AF_INET6):
            try:
                sock = socket.socket(family, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    if LINUX:
                        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_RECVPKTINFO, 1)
                    sock.bind(("::", self.port))
                else:
                    if LINUX:
                        sock.setsockopt(socket.IPPROTO_IP, IP_PKTINFO, 1)
                    sock.bind(("0.0.0.0", self.port))
            except OSError as e:
                print(f"discovery over {family.name} is off: {e}", flush=True)
                continue
            self.sockets.append(sock)
            threading.Thread(target=self._answer, args=(sock,), daemon=True).start()
            if family == socket.AF_INET6:
                threading.Thread(target=self._join, args=(sock,), daemon=True).start()

    def stop(self):
        self._stop.set()
        for sock in self.sockets:
            sock.close()

    def _join(self, sock):
        group = socket.inet_pton(socket.AF_INET6, GROUP)
        while not self._stop.is_set():
            present = {index for index, _ in socket.if_nameindex()}
            self.joined &= present  # an interface that left and returned must be joined anew
            for index in present - self.joined:
                try:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, group + struct.pack("@I", index))
                    self.joined.add(index)
                except OSError:
                    pass  # not up yet, or cannot multicast: try again later
            self._stop.wait(3)

    def _answer(self, sock):
        while not self._stop.is_set():
            try:
                data, control, _, sender = sock.recvmsg(1024, socket.CMSG_SPACE(64))
                if not data.startswith(b"alpacadiscovery"):
                    continue
                back = []
                for level, kind, value in control:
                    if level == socket.IPPROTO_IP and kind == IP_PKTINFO:
                        index, local = struct.unpack("@I4s", value[:8])
                        back = [(level, kind, struct.pack("@I4s4s", index, local, b"\0" * 4))]
                    elif level == socket.IPPROTO_IPV6 and kind == socket.IPV6_PKTINFO:
                        index = struct.unpack("@I", value[16:20])[0]
                        back = [(level, kind, b"\0" * 16 + struct.pack("@I", index))]
                try:
                    sock.sendmsg([self.reply], back, 0, sender)
                except OSError:
                    sock.sendto(self.reply, sender)
            except OSError as e:
                if self._stop.is_set():
                    return
                print("discovery:", e, flush=True)
                self._stop.wait(1)
