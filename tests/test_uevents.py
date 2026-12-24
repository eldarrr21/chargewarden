import errno
import unittest

from chargewarden.uevents import PowerEvents

KERNEL = (0, 1)


def message(subsystem, name="ACAD"):
    path = f"/devices/{subsystem}/{name}"
    return "\0".join(
        [f"change@{path}", "ACTION=change", f"DEVPATH={path}",
         f"SUBSYSTEM={subsystem}", f"POWER_SUPPLY_NAME={name}", ""]
    ).encode()


class FakeSocket:
    def __init__(self, *items):
        self.items = list(items)

    def recvfrom(self, _size):
        if not self.items:
            raise BlockingIOError
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class DrainTest(unittest.TestCase):
    def drain(self, *items):
        sock = FakeSocket(*items)
        result = PowerEvents(sock).drain()
        self.assertEqual(sock.items, [])  # everything was read
        return result

    def test_power_event_from_the_kernel(self):
        self.assertTrue(self.drain((message("power_supply"), KERNEL)))
        self.assertTrue(
            self.drain((message("power_supply"), KERNEL), (message("usb"), KERNEL))
        )

    def test_messages_from_programs_are_ignored(self):
        self.assertFalse(self.drain((message("power_supply"), (1234, 1))))

    def test_other_messages_are_ignored(self):
        self.assertFalse(self.drain())
        for data in (message("usb"), message("power_supply_x"), b"", b"\xff\0"):
            with self.subTest(data=data):
                self.assertFalse(self.drain((data, KERNEL)))

    def test_lost_messages_lead_to_a_check(self):
        self.assertTrue(self.drain(OSError(errno.ENOBUFS, "lost")))

    def test_broken_socket_raises(self):
        with self.assertRaises(OSError):
            self.drain(OSError(errno.EBADF, "closed"))
