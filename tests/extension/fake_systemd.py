"""Answers the one question that the extension asks systemd."""

import sys

from gi.repository import Gio, GLib

XML = """<node><interface name="org.freedesktop.systemd1.Service">
<property name="ExecCondition" type="a(sasbttttuii)" access="read"/></interface></node>"""


def on_bus(connection, _name):
    connection.register_object(
        "/org/freedesktop/systemd1/unit/chargewarden_2eservice",
        Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0],
        None,
        lambda *_: GLib.Variant("a(sasbttttuii)", [
            ("/usr/bin/python3", ["python3"], False, 1, 1, 1, 1, 100, 1, int(sys.argv[1]))
        ]),
        None,
    )


Gio.bus_own_name(Gio.BusType.SYSTEM, "org.freedesktop.systemd1",
                 Gio.BusNameOwnerFlags.NONE, on_bus, None, None)
GLib.MainLoop().run()
