"""python3 -m cosmostro.alpaca"""

import argparse
import signal
import sys
import threading

from . import NAME, images
from .discovery import Discovery
from .indi import LOCAL, Indi
from .phd2use import phd2_using
from .server import Registry, Server


def main():
    parser = argparse.ArgumentParser(prog="cosmostro-alpaca", description=NAME)
    parser.add_argument("--port", type=int, default=11111)
    parser.add_argument("--indi", default=LOCAL, help="unix:PATH (images through shared memory) or host:port")
    parser.add_argument("--devices", help="file that keeps device numbers and ids")
    parser.add_argument("--no-discovery", action="store_true")
    args = parser.parse_args()

    indi = Indi(args.indi)
    registry = Registry(indi, args.devices, phd2_using)
    try:
        server = Server(registry, args.port)
    except OSError as e:
        sys.exit(f"Port {args.port} is not free ({e}). Is another Alpaca server running?")
    indi.start()
    if not args.no_discovery:
        Discovery(args.port).start()
    if not images._turn:
        print("_pixels.so is not built: images are converted more slowly", flush=True)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    print(f"{NAME} on port {args.port}", flush=True)
    server.serve_forever()
    indi.stop()


if __name__ == "__main__":
    main()
