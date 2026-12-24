"""Listen for battery and charger events from the kernel."""

import errno
import socket

_NETLINK_KOBJECT_UEVENT = 15  # missing from the socket module
_KERNEL_GROUP = 1  # group 2 carries udev's own messages
_MAX_MESSAGE = 16384


class PowerEvents:
    """A netlink socket that becomes readable on every kernel device event."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock

    @classmethod
    def open(cls) -> "PowerEvents":
        """Raises OSError if the kernel does not allow it."""
        sock = socket.socket(
            socket.AF_NETLINK, socket.SOCK_DGRAM, _NETLINK_KOBJECT_UEVENT
        )
        try:
            sock.setblocking(False)
            sock.bind((0, _KERNEL_GROUP))
        except OSError:
            sock.close()
            raise
        return cls(sock)

    def fileno(self) -> int:
        return self._sock.fileno()

    def close(self) -> None:
        self._sock.close()

    def drain(self) -> bool:
        """Read all waiting messages. True if a battery or charger changed.

        Raises OSError if the socket no longer works.
        """
        relevant = False
        while True:
            try:
                data, (sender, _groups) = self._sock.recvfrom(_MAX_MESSAGE)
            except BlockingIOError:
                return relevant
            except OSError as error:
                if error.errno != errno.ENOBUFS:
                    raise
                relevant = True  # messages were lost: better check
                continue
            # Only the kernel sends as 0. Other programs can't fake that.
            if sender == 0 and b"SUBSYSTEM=power_supply" in data.split(b"\0"):
                relevant = True
