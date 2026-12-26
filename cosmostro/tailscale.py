"""Remote access through Tailscale, driven from the page so that no terminal is needed.

It is installed with the appliance but switched off until someone presses Connect.
"""

import json
import shutil
import subprocess
import tempfile

from .netbase import NetError

SERVICE = "tailscaled"


class Tailscale:
    def __init__(self):
        self.joining = None  # the "tailscale up" that waits for the sign-in
        self.errors = None

    def _run(self, *args, timeout=30) -> str:
        try:
            done = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            raise NetError("Tailscale did not answer")
        if done.returncode:
            raise NetError((done.stderr.strip().splitlines() or ["Tailscale reported an error"])[-1])
        return done.stdout

    def status(self) -> dict:
        if not shutil.which("tailscale"):
            return {"installed": False}
        found = {"installed": True, "state": "Off"}
        try:
            data = json.loads(self._run("tailscale", "status", "--json", timeout=10))
        except (NetError, ValueError):
            return found  # the service is not running
        me = data.get("Self") or {}
        found["state"] = data.get("BackendState") or "Off"
        if found["state"] == "NeedsLogin":
            found["url"] = data.get("AuthURL") or ""
        if found["state"] == "Running":
            found["name"] = (me.get("DNSName") or "").rstrip(".")
            found["addresses"] = me.get("TailscaleIPs") or []
            found["expires"] = me.get("KeyExpiry") or ""
            found["peers"] = [{"name": p.get("HostName", "?"), "direct": bool(p.get("CurAddr"))}
                              for p in (data.get("Peer") or {}).values() if p.get("Active")]
        failed = self.joining and self.joining.poll() not in (None, 0)
        if failed and found["state"] != "Running":
            self.errors.seek(0)
            lines = self.errors.read().strip().splitlines()
            found["error"] = lines[-1] if lines else "Could not connect"
        return found

    def connect(self):
        if not shutil.which("tailscale"):
            raise NetError("Tailscale is not installed")
        self._run("systemctl", "enable", "--now", SERVICE)
        if self.joining and self.joining.poll() is None:
            return
        self.errors = tempfile.TemporaryFile("w+")
        # The Pi keeps its own name lookups and routes: only access to it is wanted.
        self.joining = subprocess.Popen(["tailscale", "up", "--accept-dns=false", "--accept-routes=false",
                                         "--timeout=10m"], stdout=self.errors, stderr=self.errors)

    def disconnect(self):
        """Off, but still signed in."""
        self._stop_joining()
        self._run("tailscale", "down")

    def sign_out(self):
        self._stop_joining()
        self._run("tailscale", "logout", timeout=60)
        self._run("systemctl", "disable", "--now", SERVICE)

    def _stop_joining(self):
        if self.joining and self.joining.poll() is None:
            self.joining.terminate()
        self.joining = None


class FakeTailscale(Tailscale):
    """For --simulate: signs in as soon as it has shown the link."""

    def __init__(self):
        super().__init__()
        self.state = "Off"

    def status(self) -> dict:
        found = {"installed": True, "state": self.state}
        if self.state == "NeedsLogin":
            found["url"] = "https://login.tailscale.com/a/example"
        if self.state == "Running":
            found.update(name="cosmostro.example.ts.net", addresses=["100.64.0.1", "fd7a:115c:a1e0::1"],
                         expires="2027-06-01T00:00:00Z", peers=[{"name": "laptop", "direct": True}])
        return found

    def connect(self):
        self.state = "Running" if self.state == "NeedsLogin" else "NeedsLogin"

    def disconnect(self):
        self.state = "Stopped"

    def sign_out(self):
        self.state = "Off"
