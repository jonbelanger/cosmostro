"""Start cosmostro in a container, for development: indiserver, PHD2 and the web app, with the
parts that belong to a whole computer (systemd, NetworkManager, the firewall) stood in for."""

import glob
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid

SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
APP = "/opt/cosmostro"
AS_ASTRO = ["setpriv", "--reuid=astro", "--regid=astro", "--init-groups"]
FIFO = "/run/cosmostro-indi/fifo"


def copy(source: str, target: str, mode: int = 0o644):
    """As install.sh does, and with Linux line endings whatever the checkout had."""
    with open(source, "rb") as f:
        data = f.read().replace(b"\r\n", b"\n")
    with open(target, "wb") as f:
        f.write(data)
    os.chmod(target, mode)


def install():
    shutil.rmtree(APP, ignore_errors=True)
    shutil.copytree(os.path.join(SRC, "cosmostro"), os.path.join(APP, "cosmostro"))
    subprocess.run(["gcc", "-O3", "-shared", "-fPIC", "-o", APP + "/cosmostro/alpaca/_pixels.so",
                    APP + "/cosmostro/alpaca/_pixels.c"], check=True)
    for folder in ("alpaca-driver", "simulator-drivers", "relay-package"):
        for path in glob.glob(os.path.join(SRC, folder, "indi_*")):
            if path.endswith(".xml"):
                copy(path, "/usr/share/indi/" + os.path.basename(path))
            elif folder != "relay-package":
                copy(path, "/usr/bin/" + os.path.basename(path), 0o755)
    copy(os.path.join(SRC, "cosmostro", "indiproxy.py"), "/usr/bin/indi_zrelay", 0o755)


def firmware_rules() -> dict:
    """{(vendor, product): fxload options}, from the camera makers' udev rules. A container has
    no udev to run them."""
    found = {}
    for path in glob.glob("/usr/lib/udev/rules.d/*.rules"):
        with open(path, errors="replace") as f:
            for line in f:
                ids = re.findall(r'id(?:Vendor|Product)\}=="([0-9a-fA-F]{4})"', line)
                options = re.search(r'fxload +(.*?)"', line)
                if len(ids) == 2 and options and not line.lstrip().startswith("#"):
                    found[tuple(i.lower() for i in ids)] = options.group(1).split()
    return found


def read(path: str) -> str:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def load_firmware(rules: dict):
    """Cameras that arrive blank get their firmware, as they are plugged in."""
    done = set()
    while True:
        for device in glob.glob("/sys/bus/usb/devices/*"):
            options = rules.get((read(device + "/idVendor"), read(device + "/idProduct")))
            number = read(device + "/devnum")
            if not options or not number or (device, number) in done:
                continue
            done.add((device, number))
            node = "/dev/bus/usb/%03d/%03d" % (int(read(device + "/busnum")), int(number))
            command = ["fxload"] + [node if o == "$env{DEVNAME}" else o for o in options]
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
            print("firmware:", " ".join(command), "->", result.returncode, result.stderr.strip(), flush=True)
        time.sleep(2)


def raise_usb_memory():  # as 99-asi.rules does
    """A large frame does not fit the kernel's usual 16 MB of USB buffers. The camera makers'
    udev rules raise the limit, and a container has no udev. It is the node's setting."""
    path = "/sys/module/usbcore/parameters/usbfs_memory_mb"
    value = read(path)
    if value.isdigit() and 0 < int(value) < 1024:  # 0 means no limit
        try:
            with open(path, "w") as f:
                f.write("1024")
        except OSError as error:
            print("USB buffer limit left at %s MB: %s" % (value, error), flush=True)


class Service:
    """A program kept running, as systemd would."""

    def __init__(self, command: list, root: bool = False, start: bool = True, **env):
        self.command, self.env = command, env
        self.user = [] if root else AS_ASTRO
        self.process, self.wanted = None, threading.Event()
        if start:
            self.wanted.set()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            self.wanted.wait()
            self.process = subprocess.Popen(self.user + self.command, cwd="/home/astro", start_new_session=True,
                                            env={**os.environ, "HOME": "/home/astro", "USER": "astro", **self.env})
            self.process.wait()
            print("stopped:", self.command[0], flush=True)
            time.sleep(5 if self.wanted.is_set() else 0)

    def stop(self):
        self.wanted.clear()
        if self.process and self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(20)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)


def stand_in_for_tailscaled():
    """The page's Connect and Sign out turn tailscaled on and off with systemctl."""
    from cosmostro import tailscale
    folder = "/var/lib/tailscale"  # on the data volume, so a new pod is still signed in
    enabled, socket_path = folder + "/enabled", "/var/run/tailscale/tailscaled.sock"
    os.makedirs(folder, exist_ok=True)
    daemon = Service(["tailscaled", "--state=" + folder + "/tailscaled.state"], root=True,
                     start=os.path.exists(enabled))
    run = tailscale.Tailscale._run

    def systemctl_or_run(self, *args, **kwargs):
        if args[0] != "systemctl":
            return run(self, *args, **kwargs)
        if args[1] == "enable":
            open(enabled, "w").close()
            daemon.wanted.set()
            end = time.monotonic() + 20  # systemctl returns once the service is ready
            while not os.path.exists(socket_path) and time.monotonic() < end:
                time.sleep(0.2)
        else:
            if os.path.exists(enabled):
                os.remove(enabled)
            daemon.stop()
        return ""

    tailscale.Tailscale._run = systemctl_or_run


def pod_address() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # sends nothing: only picks the outgoing address
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def main():
    install()
    for folder in ("/home/astro", "/run/cosmostro-indi"):
        os.makedirs(folder, exist_ok=True)
        shutil.chown(folder, "astro", "astro")
    if not os.path.exists(FIFO):
        os.mkfifo(FIFO, 0o600)
    shutil.chown(FIFO, "astro", "astro")
    # With equipment, indiserver runs as root: nothing here gives the astro user the USB devices,
    # and the node's own device permissions are left alone.
    usb = os.path.isdir("/dev/bus/usb")
    if usb:
        raise_usb_memory()
        threading.Thread(target=load_firmware, args=(firmware_rules(),), daemon=True).start()
    Service(["indiserver", "-p", "7624", "-m", "512", "-r", "10", "-f", FIFO], root=usb)
    phd2 = Service(["xvfb-run", "--auto-servernum", "/usr/bin/phd2"], PHD2_UNATTENDED="1")

    sys.path.insert(0, APP)
    from cosmostro import __main__ as app, fake, nm
    from cosmostro.netbase import NetError

    class ContainerBackend(fake.FakeBackend):
        """The network and the computer belong to the cluster, not to us."""
        wifi = False
        synced = True
        boot = str(uuid.uuid4())

        def scan(self):
            return []

        def addresses(self):
            return {"eth0": [pod_address() + "/24"]}

        def local_networks(self):  # as on the appliance, the tailnet counts as local
            tailnet = ["100.64.0.0/10"] if os.path.exists("/sys/class/net/tailscale0") else []
            return super().local_networks() + tailnet

        def connections(self):
            return []

        def connectivity(self):
            return []

        def set_ssh(self, on, password=""):
            if on:
                raise NetError("There is no SSH in a container. Use kubectl exec.")

        def set_usb_boost(self, on):
            raise NetError("Not available in a container")

        def set_time(self, epoch):
            pass

        def factory_reset(self):
            shutil.rmtree("/home/astro/.PHDGuidingV2", ignore_errors=True)
            shutil.rmtree("/home/astro/.indi", ignore_errors=True)
            shutil.rmtree("/var/lib/tailscale", ignore_errors=True)

        def reboot(self):  # Kubernetes starts the pod again
            os.kill(os.getpid(), signal.SIGTERM)

        def poweroff(self):
            print("power off is not possible in a container", flush=True)

    def restart_phd2(action: str):
        phd2.stop() if action == "stop" else phd2.wanted.set()

    nm.NMBackend = ContainerBackend
    if shutil.which("tailscaled") and os.path.exists("/dev/net/tun"):
        stand_in_for_tailscaled()
    app.restart_phd2 = restart_phd2
    sys.argv = ["cosmostro"]
    app.main()


if __name__ == "__main__":
    main()
