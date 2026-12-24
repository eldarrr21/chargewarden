"""Local socket between the service and its clients: the CLI and the GNOME extension.

One connection carries one JSON request and one JSON reply:
{"status": {...}, "may_change": true} or {"error": "text", "code": "not-admin"}.
Clients that translate messages use the code. Any local user can
connect, so nothing in a request is trusted: who is asking comes from the kernel.
"""

import grp
import json
import logging
import os
import pwd
import socket
import struct
from pathlib import Path
from typing import TYPE_CHECKING, Any

from chargewarden.policy import Limits

if TYPE_CHECKING:
    from chargewarden.daemon import Daemon

log = logging.getLogger(__name__)

SOCKET_PATH = Path("/run/chargewarden/control.sock")
ADMIN_GROUP = "sudo"

_MAX_MESSAGE = 4096
_SERVER_TIMEOUT = 1.0  # a silent client must not hold up the service
_CLIENT_TIMEOUT = 15.0  # longer than two firmware calls waiting for the lock


class ControlError(Exception):
    """The service can't be reached or refused the request."""


class NotRunningError(ControlError):
    """There is no service to talk to."""


def listen(path: Path = SOCKET_PATH) -> socket.socket:
    path.parent.mkdir(exist_ok=True)
    path.unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    listener.bind(str(path))
    os.chmod(path, 0o666)  # permissions are checked per request
    listener.listen()
    listener.setblocking(False)
    return listener


def serve_one(listener: socket.socket, daemon: "Daemon") -> None:
    """Answer one waiting client. A bad client never raises an error here.

    The answer to a change comes before the firmware call, which can take a second.
    """
    changed = False
    try:
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(_SERVER_TIMEOUT)
            uid = _peer_uid(connection)
            reply, changed = _answer(connection.recv(_MAX_MESSAGE), uid, daemon)
            connection.send(json.dumps(reply).encode())
    except OSError as error:
        log.debug("client connection failed: %s", error)
    if changed:  # also if the client is gone
        daemon.check()


def request(command: str, path: Path = SOCKET_PATH, **arguments: Any) -> dict[str, Any]:
    """Send a command to the service and return its status afterwards."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
            sock.settimeout(_CLIENT_TIMEOUT)
            sock.connect(str(path))
            sock.send(json.dumps({"command": command, **arguments}).encode())
            data = sock.recv(_MAX_MESSAGE)
    except (FileNotFoundError, ConnectionRefusedError):
        raise NotRunningError(
            "the service is not running. Start it with: "
            "sudo systemctl start chargewarden"
        ) from None
    except OSError as error:
        raise ControlError(f"no answer from the service: {error}") from error
    if not data:
        raise ControlError("the service closed the connection without an answer")
    reply = json.loads(data)
    if "error" in reply:
        raise ControlError(reply["error"])
    return reply["status"]


def is_admin(uid: int) -> bool:
    """Whether this user may change settings."""
    if uid == 0:
        return True
    try:
        user = pwd.getpwuid(uid)
        admin_gid = grp.getgrnam(ADMIN_GROUP).gr_gid
    except KeyError:
        return False
    return admin_gid in os.getgrouplist(user.pw_name, user.pw_gid)


def _peer_uid(connection: socket.socket) -> int:
    size = struct.calcsize("3i")
    data = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size)
    _pid, uid, _gid = struct.unpack("3i", data)
    return uid


def _answer(data: bytes, uid: int, daemon: "Daemon") -> tuple[dict[str, Any], bool]:
    """Return the reply and whether check() has to follow."""
    try:
        message = json.loads(data)
    except (ValueError, RecursionError):
        message = None
    if not isinstance(message, dict):
        return _error("invalid-request", "invalid request")

    command = message.get("command")
    if command == "status":
        return {"status": daemon.status(), "may_change": is_admin(uid)}, False
    if command not in ("set", "on", "off", "full", "reset"):
        return _error("unknown-command", "unknown command")
    if not is_admin(uid):
        return _error(
            "not-admin", f"only members of the {ADMIN_GROUP!r} group can change this"
        )
    try:
        if command == "set":
            daemon.set_limits(Limits(min=message.get("min"), max=message.get("max")))
        elif command in ("on", "off"):
            daemon.set_enabled(command == "on")
        elif command == "full":
            daemon.start_full()
        else:
            daemon.reset()
    except ValueError as error:
        return _error("invalid-limits", str(error))
    except OSError as error:
        return _error("save-failed", f"could not save the settings: {error}")
    log.info("%s requested by user id %d", command, uid)
    return {"status": daemon.status(), "may_change": True}, True


def _error(code: str, text: str) -> tuple[dict[str, Any], bool]:
    return {"error": text, "code": code}, False
