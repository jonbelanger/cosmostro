"""Is PHD2 taking pictures with a camera? Asked before an Alpaca program may take one."""

import json
import socket


def phd2_using(camera: str, address=("127.0.0.1", 4400)) -> bool:
    """False too when PHD2 cannot be asked: it then cannot be guiding."""
    wanted = {1: "get_app_state", 2: "get_current_equipment"}
    found = {}
    try:
        with socket.create_connection(address, timeout=1) as sock:
            sock.sendall("".join(json.dumps({"method": m, "id": i}) + "\r\n" for i, m in wanted.items()).encode())
            with sock.makefile("r") as lines:
                for line in lines:
                    message = json.loads(line)
                    if message.get("id") in wanted and "jsonrpc" in message:
                        found[message["id"]] = message.get("result")
                    if len(found) == len(wanted):
                        break
        used = (found[2] or {}).get("camera", {}).get("name", "")
        return found[1] not in (None, "Stopped", "Paused") and f"[{camera}]" in used
    except (OSError, ValueError, KeyError, AttributeError):
        return False
