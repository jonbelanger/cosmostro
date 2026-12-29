"""Start the appliance: `python3 -m cosmostro [--simulate]`."""

import argparse
import logging
import os
import signal
import threading

from . import access, hw, indiproxy
from .alpaca.indi import LOCAL
from .controller import Controller
from .devices import Devices, load_catalog
from .focus import Focus
from .health import Health
from .mount import MountControl
from .phd2 import Guider, remote_clients, restart_phd2
from .skysite import SkySite
from .solver import Solver
from .state import State
from .tailscale import FakeTailscale, Tailscale
from .vendor import FakeVendors, Vendors, vendors_here
from .web import App, DualStackServer, SecureServer, make_certificate, make_handler


def main():
    parser = argparse.ArgumentParser(prog="cosmostro")
    parser.add_argument("--simulate", action="store_true", help="fake the network, touch nothing")
    parser.add_argument("--board", choices=("pi5", "pi4", "other"), default="pi5",
                        help="with --simulate: what to pretend to be; other has no Wi-Fi either")
    parser.add_argument("--port", type=int)
    parser.add_argument("--https-port", type=int)
    parser.add_argument("--state")
    parser.add_argument("--phd2-port", type=int, default=4400)
    parser.add_argument("--indi-port", type=int)
    parser.add_argument("--indi-server", type=int, default=7624, help="port indiserver is on")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    state = State(args.state or (".sim/state.json" if args.simulate
                                 else "/var/lib/cosmostro/state.json"))
    if args.simulate:
        from .fake import FakeBackend
        backend = FakeBackend()
        backend.wifi = args.board != "other"
        if args.board != "pi5":
            backend.boost = None
    else:
        from .nm import NMBackend
        backend = NMBackend()

    controller = Controller(backend, state)
    if not args.simulate:
        controller.led, _button = hw.setup(
            lambda: controller.post(lambda: controller.switch("toggle")))

    port = args.port or (8080 if args.simulate else 80)
    host = "::1" if args.simulate else "::"
    app = App(controller, backend, state)
    server = DualStackServer((host, port), make_handler(app))
    if args.simulate:
        from .fake import fake_usb, fake_usb_supply
        app.health = Health(throttled=lambda: None if args.board == "other" else 0, usb=fake_usb,
                            supply=lambda: fake_usb_supply(backend.boost, args.board))
        app.reset_usb = lambda ids: None
        from .fakeindi import CATALOG, FakeIndi
        indi = FakeIndi()
        running = os.path.join(os.path.dirname(state.path) or ".", "indi-running.json")
        if os.path.exists(running):
            os.remove(running)
        app.devices = Devices(state, CATALOG, "", running, indi.address)
        app.devices.command = indi.command
        indi_address = indi.address
    else:
        app.devices = Devices(state, load_catalog(), "/run/cosmostro-indi/fifo",
                              "/run/cosmostro-indi/running.json",
                              ("127.0.0.1", args.indi_server))
        indi_address = app.devices.server
    if args.simulate:
        from .fakephd2 import FakePhd2
        fake = FakePhd2(os.path.dirname(state.path) or ".")
        fake.step_time = 0.4  # slow enough to watch calibration happen

        def expose():
            indi.expose("ZWO CCD", "Busy", 0.15)
            threading.Timer(0.15, indi.expose, ("ZWO CCD", "Ok", 0)).start()
        fake.on_exposure = expose
        app.guider = Guider(fake.address, fake.config, fake.restart)
    else:
        app.guider = Guider(("127.0.0.1", args.phd2_port), "/home/astro/.PHDGuidingV2",
                            restart_phd2)
    if args.simulate:  # on the Pi the relay is an INDI driver, started by indiserver
        listener = indiproxy.listen(host, args.indi_port or 17624)
        threading.Thread(target=indiproxy.serve, daemon=True,
                         args=(listener, indi_address, backend.local_networks)).start()
    # PHD2 and indiserver listen on IPv4 only; take the same ports on IPv6 and pass them through.
    forwarded = [(14400 if args.simulate else args.phd2_port, app.guider.address)]
    if not args.simulate:  # in simulation the relay above already serves INDI on IPv6
        forwarded.append((args.indi_server, indi_address))
    for number, upstream in forwarded:
        try:
            listener = indiproxy.listen(host, number, False)
        except OSError as e:
            logging.error("no IPv6 on port %d: %s", number, e)
            continue
        threading.Thread(target=indiproxy.serve, daemon=True,
                         args=(listener, upstream, backend.local_networks, False)).start()
    try:  # the firewall, before anything else is served
        backend.set_access(access.DEFAULT if state["allow"] is None else state["allow"])
    except Exception as e:
        logging.error("the allow list is not in force: %s", e)
    app.focus = Focus("%s:%d" % indi_address if args.simulate else
                      (LOCAL if args.indi_server == 7624 else "127.0.0.1:%d" % args.indi_server),
                      app.guiding_camera)
    stop = threading.Event()
    manager = threading.Thread(target=controller.run, args=(stop,), daemon=True)
    manager.start()
    app.devices.notify = app.guider.note
    app.remote = FakeTailscale() if args.simulate else Tailscale()
    app.vendors = FakeVendors() if args.simulate else Vendors(vendors=vendors_here())
    app.site = SkySite(state, backend, app.devices, app.guider)
    threading.Thread(target=app.site.run, args=(stop,), daemon=True).start()
    # Where a program on another computer can be connected: INDI, its relay, Alpaca and PHD2.
    fixed = [args.indi_server, args.phd2_port] + ([args.indi_port or 17624, 14400] if args.simulate else [])

    def clients():
        ports = set(fixed) | app.devices.server_ports()
        return sorted({address for port in ports for address in remote_clients(port)})
    app.mount = MountControl(state, app.devices, app.site, app.guider, clients=clients)
    threading.Thread(target=app.mount.run, args=(stop,), daemon=True).start()
    app.solver = Solver(os.path.join(os.path.dirname(state.path) or ".", "astap"), state, app.mount,
                        app.focus)
    secure_port = args.https_port or (8443 if args.simulate else 443)
    try:  # the page works without it; only "use the phone's GPS" needs it
        certificate, key = make_certificate(os.path.dirname(state.path) or ".", backend.hostname())
        secure = SecureServer((host, secure_port), make_handler(app), certificate, key,
                              lambda: {"localhost", backend.hostname().lower(),
                                       backend.hostname().lower() + ".local"})
        threading.Thread(target=secure.serve_forever, daemon=True).start()
        app.site.https_port = secure_port
        if not args.simulate:  # on a desktop the plain address is the convenient one
            app.https_port = secure_port
    except Exception as e:
        logging.error("https is not available: %s", e)
    threading.Thread(target=app.guider.run, args=(stop,), daemon=True).start()
    threading.Thread(target=app.devices.run, args=(stop,), daemon=True).start()
    signal.signal(signal.SIGTERM,
                  lambda *_: threading.Thread(target=server.shutdown).start())
    logging.info("config page on http://%s:%d/", "[::1]" if args.simulate else "cosmostro.local",
                 port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


if __name__ == "__main__":
    main()
