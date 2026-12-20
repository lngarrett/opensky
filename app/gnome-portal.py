"""GNOME and KDE Plasma Wayland screen and input through xdg-desktop-portal.

Opensky starts this helper and talks to it over stdin and stdout. Each line is
one JSON message. A reply with "bytes" is followed by that many raw bytes.
The desktop asks the person before a session starts and shows an indicator
while it is open. Nothing here needs root, a uinput device or a shell extension.
"""

import ctypes
import json
import math
import os
import select
import sys
import time

import gi

gi.require_version("Gst", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import Gio, GLib, Gst, GstVideo  # noqa: E402

PORTAL = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
CAST = "org.freedesktop.portal.ScreenCast"
IDLE = "org.gnome.Mutter.IdleMonitor"
KEYBOARD, POINTER = 1, 2
MONITOR = 1
CURSOR_METADATA = 4
POINTER_TIMEOUT = 0.35
KEEP_UNTIL_REVOKED = 2
BUTTONS = {"left": 0x110, "right": 0x111}
CONTROL = {"\n": 0xFF0D, "\t": 0xFF09}
SHIFT, INSERT = 0xFFE1, 0xFF63
INPUT_SOURCES = "org.gnome.desktop.input-sources"
KDE_KEYBOARD = "org.kde.keyboard"
KDE_LAYOUTS_PATH = "/Layouts"
KDE_LAYOUTS_IFACE = "org.kde.KeyboardLayouts"
LAYOUT_ERROR = "Unknown keyboard layout"
TAKEOVER_ERROR = "Paused · You took control"
IDLE_SYNC_TIMEOUT = 0.08
# Coprime inter-character delays (~10 ms avg) prevent a human key press and
# release from phase-locking into consecutive KWin idle-detector ticks.
TYPE_PACE_MS = (7, 11, 13)
V = GLib.Variant


class Names(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_char_p)
        for name in ("rules", "model", "layout", "variant", "options")
    ]


def layout_keys(layout, variant=""):
    """Map each character a layout types, with or without Shift, to its key."""
    if not layout or not layout.strip():
        return {}
    xkb = ctypes.CDLL("libxkbcommon.so.0")
    pointer, number = ctypes.c_void_p, ctypes.c_uint32
    for name, result, *args in (
        ("xkb_context_new", pointer, ctypes.c_int),
        ("xkb_context_unref", None, pointer),
        ("xkb_keymap_new_from_names", pointer, pointer, pointer, ctypes.c_int),
        ("xkb_keymap_unref", None, pointer),
        ("xkb_keymap_min_keycode", number, pointer),
        ("xkb_keymap_max_keycode", number, pointer),
        (
            "xkb_keymap_key_get_syms_by_level",
            ctypes.c_int,
            pointer,
            number,
            number,
            number,
            ctypes.POINTER(ctypes.POINTER(number)),
        ),
        ("xkb_keysym_to_utf32", number, number),
    ):
        function = getattr(xkb, name)
        function.restype, function.argtypes = result, args
    context = xkb.xkb_context_new(0)
    names = Names(None, None, layout.encode(), variant.encode(), None)
    keymap = xkb.xkb_keymap_new_from_names(context, ctypes.byref(names), 0)
    found = {}
    if keymap:
        first = xkb.xkb_keymap_min_keycode(keymap)
        # Skip extended remote-control keycodes (> 255, e.g. KEY_EURO/KEY_NUMERIC_*).
        last = min(xkb.xkb_keymap_max_keycode(keymap), 255)
        symbols = ctypes.POINTER(number)()
        for level in (0, 1):
            for code in range(first, last + 1):
                count = xkb.xkb_keymap_key_get_syms_by_level(
                    keymap, code, 0, level, ctypes.byref(symbols)
                )
                if count == 1:
                    character = xkb.xkb_keysym_to_utf32(symbols[0])
                    # Keypad keys type the same characters. Skip them.
                    if character >= 0x20 and not 0xFF80 <= symbols[0] <= 0xFFBD:
                        # Linux keycodes are XKB keycodes minus 8.
                        found.setdefault(chr(character), (symbols[0], code - 8))
        xkb.xkb_keymap_unref(keymap)
    xkb.xkb_context_unref(context)
    return found


def is_plasma():
    return "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")


def read_kconfig_layout(path):
    """Read the [Layout] or [Layout][$i] section of KDE's kxkbrc."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except (OSError, UnicodeDecodeError):
        raise RuntimeError(LAYOUT_ERROR)
    sections = {}
    current = None
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            sections.setdefault(current, {})
            continue
        if current is None or "=" not in line:
            raise RuntimeError(LAYOUT_ERROR)
        key, value = line.split("=", 1)
        # Strip KConfig immutability markers such as [$i] from keys.
        key = key.split("[$", 1)[0].strip()
        sections[current][key] = value.strip()
    for name in ("Layout", "Layout][$i"):
        if name in sections:
            return sections[name]
    return None


def env_plasma_variant(layout):
    """Honor XKB_DEFAULT_VARIANT when kxkbrc is absent or disabled for a single layout."""
    variant = os.environ.get("XKB_DEFAULT_VARIANT", "").strip()
    if not variant:
        return ""
    if "," in variant:
        raise RuntimeError(LAYOUT_ERROR)
    env_layout = os.environ.get("XKB_DEFAULT_LAYOUT", "").strip()
    if env_layout and env_layout != layout:
        raise RuntimeError(LAYOUT_ERROR)
    return variant


def plasma_variant(layouts, index):
    """Read and reconcile the XKB variant for layouts[index] from KDE's kxkbrc."""
    layout = layouts[index]
    duplicate = layouts.count(layout) > 1
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    home = xdg if os.path.isabs(xdg) else os.path.expanduser("~/.config")
    path = os.path.join(home, "kxkbrc")
    if not os.path.exists(path):
        if duplicate:
            raise RuntimeError(LAYOUT_ERROR)
        return env_plasma_variant(layout)
    section = read_kconfig_layout(path)
    if section is None or section.get("Use", "").strip().lower() == "false":
        if duplicate:
            raise RuntimeError(LAYOUT_ERROR)
        return env_plasma_variant(layout)
    raw_names = section.get("LayoutList", "").strip()
    raw_variants = section.get("VariantList", "")
    if not raw_names:
        if raw_variants.strip() or duplicate:
            raise RuntimeError(LAYOUT_ERROR)
        return env_plasma_variant(layout)
    names = [item.strip() for item in raw_names.split(",")]
    if names != layouts:
        raise RuntimeError(LAYOUT_ERROR)
    if not raw_variants.strip():
        if duplicate:
            raise RuntimeError(LAYOUT_ERROR)
        return ""
    variants = [item.strip() for item in raw_variants.split(",")]
    if len(variants) != len(names):
        raise RuntimeError(LAYOUT_ERROR)
    return variants[index]


class Keyboard:
    """GNOME and Plasma ignore a key that the active layout doesn't have, without an error."""

    def __init__(self, bus=None):
        self.bus = bus
        self.plasma = is_plasma()
        # GSettings aborts the helper if the schema or a requested key is missing.
        self.settings = None
        if not self.plasma:
            source = Gio.SettingsSchemaSource.get_default()
            schema = source.lookup(INPUT_SOURCES, True) if source else None
            if schema and schema.has_key("sources") and schema.has_key("mru-sources"):
                self.settings = Gio.Settings.new(INPUT_SOURCES)
        self.layouts = {}

    def layout(self, name):
        if name not in self.layouts:
            self.layouts[name] = layout_keys(*name.split("+", 1))
        return self.layouts[name]

    def plasma_layout(self):
        if self.bus is None:
            raise RuntimeError(LAYOUT_ERROR)

        def call(method):
            return self.bus.call_sync(
                KDE_KEYBOARD,
                KDE_LAYOUTS_PATH,
                KDE_LAYOUTS_IFACE,
                method,
                None,
                None,
                0,
                1000,
                None,
            ).unpack()[0]

        try:
            index = call("getLayout")
            entries = call("getLayoutsList")
            if type(index) is not int or not (0 <= index < len(entries)):
                raise RuntimeError(LAYOUT_ERROR)
            layouts = [str(entry[0]).strip() if entry else "" for entry in entries]
        except (GLib.Error, TypeError, IndexError):
            raise RuntimeError(LAYOUT_ERROR)
        name = layouts[index]
        if not name:
            raise RuntimeError(LAYOUT_ERROR)
        variant = plasma_variant(layouts, index)
        return f"{name}+{variant}" if variant else name

    def active(self):
        if self.plasma:
            name = self.plasma_layout()
            keys = self.layout(name)
            if not keys:
                raise RuntimeError(LAYOUT_ERROR)
            return keys
        if self.settings is None:
            raise RuntimeError(LAYOUT_ERROR)
        recent = self.settings.get_value("mru-sources").unpack()
        available = self.settings.get_value("sources").unpack()
        # With several sources, only GNOME's most recent one identifies the layout.
        if len(available) == 1:
            kind, name = available[0]
        elif recent and recent[0] in available:
            kind, name = recent[0]
        else:
            raise RuntimeError(LAYOUT_ERROR)
        # An input method such as Pinyin turns letters into something else.
        if kind == "ibus" and name.strip():
            return {}
        # Empty XKB names select a default. A failed lookup must not turn into
        # a paste or a US key position for a shortcut.
        if kind != "xkb" or not all(part.strip() for part in name.split("+")):
            raise RuntimeError(LAYOUT_ERROR)
        keys = self.layout(name)
        if not keys:
            raise RuntimeError(LAYOUT_ERROR)
        return keys

    def text(self, value):
        """Return the keys for this text, or None if it has to be pasted."""
        keys = self.active()
        codes = []
        for char in value:
            if char in CONTROL:
                codes.append(CONTROL[char])
            elif char in keys:
                codes.append(keys[char][0])
            elif ord(char) < 0x20 or ord(char) == 0x7F:
                raise ValueError("Opensky can't type control characters.")
            else:
                return None
        return codes

    def shortcut(self, char):
        """Return a key symbol, or a keycode if the layout has no such letter."""
        keys = self.active()
        if char in keys:
            return keys[char][0], False
        # Apps match Ctrl + C by position when the layout has no Latin letters.
        return self.layout("us")[char][1], True


class Activity:
    """Tell the person's input apart from ours.

    GNOME reports how long ago any input arrived, including input we sent. If
    the newest input is later than our own, the person did it. Pointer movement
    is left to Opensky's distance check, so a bumped mouse doesn't count as a
    key press. The pointer position arrives with the next screen frame, so wait
    for it before deciding.
    """

    MARGIN = 0.03
    WAIT = 0.09
    RECENT = 0.5

    def __init__(self):
        self.sent = self.quiet = self.moved = 0.0
        self.touched = -1.0
        self.pending = None

    def settle(self, now, seconds):
        self.quiet = now + seconds
        self.pending = None
        self.touched = -1.0

    def pointer(self, now):
        self.moved = now

    def update(self, now, idle):
        latest = now - idle
        if latest > self.sent + self.MARGIN and latest > self.quiet:
            if self.pending is None and latest > self.touched + self.MARGIN:
                self.pending = latest
        if self.pending is not None and now - self.pending >= self.WAIT:
            if self.moved < self.pending - self.WAIT:
                self.touched = max(self.pending, latest)
            self.pending = None

    def note(self, now, latest):
        """Record an already-attributed external input timestamp (e.g. PlasmaIdle)."""
        if latest > 0 and latest > self.quiet:
            if self.pending is None and latest > self.touched + self.MARGIN:
                self.pending = latest
        if self.pending is not None and now - self.pending >= self.WAIT:
            if self.moved < self.pending - self.WAIT:
                self.touched = max(self.pending, latest)
            self.pending = None

    def active(self, now):
        return self.touched > 0 and now - self.touched < self.RECENT


class SeatTracker:
    """Credit-counted tracker for zero-ms ext_idle_notifier_v1 v2 seat events.

    Every portal Notify* event triggers one (resumed, idled) cycle on KWin.
    Tracking a single in-flight credit per synchronized send separates our
    injected input from any concurrent human keystroke during continuous
    typing and while media idle inhibitors are active.
    """

    def __init__(self):
        self.credits = 0
        self.idled = True
        self.quiet_until = 0.0
        self.last_seat_event = -1.0
        self.last_unexpected = -1.0
        self.watching_input = False
        self.took_over = False

    def settle(self, now, seconds):
        self.quiet_until = now + seconds
        self.last_unexpected = -1.0
        self.took_over = False

    def on_idled(self):
        self.idled = True

    def resumed(self, now):
        self.idled = False
        self.last_seat_event = now
        if now <= self.quiet_until:
            return
        if self.credits > 0:
            self.credits -= 1
            return
        self.last_unexpected = now
        if self.watching_input:
            self.took_over = True


class _WlMessage(ctypes.Structure):
    pass


class _WlInterface(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("version", ctypes.c_int),
        ("method_count", ctypes.c_int),
        ("methods", ctypes.POINTER(_WlMessage)),
        ("event_count", ctypes.c_int),
        ("events", ctypes.POINTER(_WlMessage)),
    ]


_WlMessage._fields_ = [
    ("name", ctypes.c_char_p),
    ("signature", ctypes.c_char_p),
    ("types", ctypes.POINTER(ctypes.POINTER(_WlInterface))),
]


class _WlArgument(ctypes.Union):
    _fields_ = [
        ("i", ctypes.c_int32),
        ("u", ctypes.c_uint32),
        ("f", ctypes.c_int32),
        ("s", ctypes.c_char_p),
        ("o", ctypes.c_void_p),
        ("n", ctypes.c_uint32),
        ("a", ctypes.c_void_p),
        ("h", ctypes.c_int32),
    ]


class PlasmaIdle:
    """Fail-closed Wayland ext_idle_notifier_v1 v2 seat input watcher for KDE Plasma."""

    def __init__(self, display_name=None):
        self.tracker = SeatTracker()
        self.wl = ctypes.CDLL("libwayland-client.so.0")
        ptr, u32, i32 = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
        for name, res, *args in (
            ("wl_display_connect", ptr, ctypes.c_char_p),
            ("wl_display_disconnect", None, ptr),
            ("wl_display_roundtrip", i32, ptr),
            ("wl_display_dispatch_pending", i32, ptr),
            ("wl_display_prepare_read", i32, ptr),
            ("wl_display_read_events", i32, ptr),
            ("wl_display_cancel_read", None, ptr),
            ("wl_display_flush", i32, ptr),
            ("wl_display_get_fd", i32, ptr),
            ("wl_display_get_error", i32, ptr),
            (
                "wl_proxy_marshal_array_flags",
                ptr,
                ptr,
                u32,
                ctypes.POINTER(_WlInterface),
                u32,
                u32,
                ctypes.POINTER(_WlArgument),
            ),
            ("wl_proxy_add_listener", i32, ptr, ptr, ptr),
            ("wl_proxy_destroy", None, ptr),
        ):
            fn = getattr(self.wl, name)
            fn.restype, fn.argtypes = res, args

        self.dpy = self.wl.wl_display_connect(
            display_name.encode() if display_name else None
        )
        if not self.dpy:
            raise RuntimeError(
                "Could not connect to the Wayland display for takeover detection."
            )
        self.closed = False
        self._proxies = []
        self._refs = []
        try:
            self._setup()
        except Exception:
            self.close()
            raise

    def _setup(self):
        wl = self.wl
        reg_iface = _WlInterface.in_dll(wl, "wl_registry_interface")
        seat_iface = _WlInterface.in_dll(wl, "wl_seat_interface")

        notif_events = (_WlMessage * 2)(
            _WlMessage(b"idled", b"", None),
            _WlMessage(b"resumed", b"", None),
        )
        notif_reqs = (_WlMessage * 1)(_WlMessage(b"destroy", b"", None))
        notif_iface = _WlInterface(
            b"ext_idle_notification_v1", 2, 1, notif_reqs, 2, notif_events
        )
        notif_types = (ctypes.POINTER(_WlInterface) * 3)(
            ctypes.pointer(notif_iface), None, ctypes.pointer(seat_iface)
        )
        mgr_reqs = (_WlMessage * 3)(
            _WlMessage(b"destroy", b"", None),
            _WlMessage(b"get_idle_notification", b"nuo", notif_types),
            _WlMessage(b"get_input_idle_notification", b"2nuo", notif_types),
        )
        mgr_iface = _WlInterface(b"ext_idle_notifier_v1", 2, 3, mgr_reqs, 0, None)
        self._refs.extend([notif_events, notif_reqs, notif_iface, notif_types, mgr_reqs, mgr_iface])

        a0 = (_WlArgument * 1)()
        a0[0].n = 0
        registry = wl.wl_proxy_marshal_array_flags(
            self.dpy, 1, ctypes.byref(reg_iface), 1, 0, a0
        )
        if not registry:
            raise RuntimeError("Could not query Wayland globals.")
        self._proxies.append(registry)

        found = {}
        global_cb = ctypes.CFUNCTYPE(
            None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32
        )
        remove_cb = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)

        @global_cb
        def on_global(_data, _reg, name, iface, version):
            key = iface.decode("utf-8", "ignore")
            if key not in found:
                found[key] = (name, version)

        @remove_cb
        def on_remove(_data, _reg, _name):
            pass

        class _RegListener(ctypes.Structure):
            _fields_ = [("global", global_cb), ("global_remove", remove_cb)]

        reg_listener = _RegListener(on_global, on_remove)
        self._refs.extend([on_global, on_remove, reg_listener])
        wl.wl_proxy_add_listener(registry, ctypes.byref(reg_listener), None)
        if wl.wl_display_roundtrip(self.dpy) < 0:
            raise RuntimeError("Wayland display disconnected during setup.")

        if "wl_seat" not in found:
            raise RuntimeError("Wayland seat is unavailable for takeover detection.")
        if "ext_idle_notifier_v1" not in found:
            raise RuntimeError(
                "KDE Plasma takeover detection requires ext_idle_notifier_v1 v2."
            )
        notifier_name, notifier_version = found["ext_idle_notifier_v1"]
        if notifier_version < 2:
            raise RuntimeError(
                "KDE Plasma takeover detection requires ext_idle_notifier_v1 v2 "
                "(input-only idle notifications)."
            )

        def bind(iface, name, version):
            args = (_WlArgument * 4)()
            args[0].u = name
            args[1].s = iface.name
            args[2].u = version
            args[3].n = 0
            proxy = wl.wl_proxy_marshal_array_flags(
                registry, 0, ctypes.byref(iface), version, 0, args
            )
            if not proxy:
                raise RuntimeError("Could not bind Wayland interface.")
            self._proxies.append(proxy)
            return proxy

        seat_name, seat_version = found["wl_seat"]
        seat = bind(seat_iface, seat_name, min(seat_version, 5))
        notifier = bind(mgr_iface, notifier_name, 2)

        idle_cb = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)

        @idle_cb
        def on_idled(_data, _obj):
            self.tracker.on_idled()

        @idle_cb
        def on_resumed(_data, _obj):
            self.tracker.resumed(time.monotonic())

        class _IdleListener(ctypes.Structure):
            _fields_ = [("idled", idle_cb), ("resumed", idle_cb)]

        idle_listener = _IdleListener(on_idled, on_resumed)
        self._refs.extend([on_idled, on_resumed, idle_listener])

        # Opcode 2 = get_input_idle_notification(timeout=0, seat): ignores media
        # idle inhibitors and emits one (resumed, idled) pair per seat input event.
        args = (_WlArgument * 3)()
        args[0].n = 0
        args[1].u = 0
        args[2].o = seat
        notif = wl.wl_proxy_marshal_array_flags(
            notifier, 2, ctypes.byref(notif_iface), 2, 0, args
        )
        if not notif:
            raise RuntimeError("Could not create Wayland input idle notification.")
        self._proxies.append(notif)
        wl.wl_proxy_add_listener(notif, ctypes.byref(idle_listener), None)
        if wl.wl_display_roundtrip(self.dpy) < 0 or wl.wl_display_get_error(self.dpy):
            raise RuntimeError("Wayland display error while arming takeover detection.")
        self._cb_iface = _WlInterface.in_dll(wl, "wl_callback_interface")
        self._fd = wl.wl_display_get_fd(self.dpy)

    def fd(self):
        return self._fd

    def dispatch(self, timeout=0.0):
        if self.closed or not self.dpy:
            raise RuntimeError("Wayland takeover watcher disconnected.")
        wl = self.wl
        if wl.wl_display_flush(self.dpy) < 0:
            raise RuntimeError("Wayland display flush failed.")
        while wl.wl_display_prepare_read(self.dpy) != 0:
            if wl.wl_display_dispatch_pending(self.dpy) < 0:
                raise RuntimeError("Wayland display dispatch failed.")
        try:
            poller = select.poll()
            poller.register(self._fd, select.POLLIN | select.POLLERR | select.POLLHUP)
            events = poller.poll(max(0, int(timeout * 1000)))
        except Exception:
            wl.wl_display_cancel_read(self.dpy)
            raise
        if events:
            _, mask = events[0]
            if mask & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
                wl.wl_display_cancel_read(self.dpy)
                raise RuntimeError("Wayland display socket error.")
            if wl.wl_display_read_events(self.dpy) < 0:
                raise RuntimeError("Wayland display read failed.")
            if wl.wl_display_dispatch_pending(self.dpy) < 0:
                raise RuntimeError("Wayland display dispatch failed.")
        else:
            wl.wl_display_cancel_read(self.dpy)
        if wl.wl_display_get_error(self.dpy) != 0:
            raise RuntimeError("Wayland display protocol error.")

    def _sync_bounded(self, deadline):
        """Bounded wl_display.sync barrier that never blocks past deadline."""
        wl = self.wl
        done = [False]
        cb_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)

        @cb_type
        def on_done(_data, _cb, _serial):
            done[0] = True

        class _CbListener(ctypes.Structure):
            _fields_ = [("done", cb_type)]

        listener = _CbListener(on_done)
        args = (_WlArgument * 1)()
        args[0].n = 0
        # wl_display opcode 0 = sync(new_id<wl_callback>)
        cb = wl.wl_proxy_marshal_array_flags(
            self.dpy, 0, ctypes.byref(self._cb_iface), 1, 0, args
        )
        if not cb:
            raise RuntimeError("Wayland sync failed.")
        try:
            wl.wl_proxy_add_listener(cb, ctypes.byref(listener), None)
            while not done[0]:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("Wayland display timed out.")
                self.dispatch(min(0.002, remaining))
        finally:
            wl.wl_proxy_destroy(cb)

    def send_sync(self, send_fn, check_takeover=True):
        """Send one portal input event and wait for KWin's (resumed, idled) cycle."""
        self.dispatch(0.0)
        if check_takeover and self.tracker.watching_input and self.tracker.took_over:
            raise RuntimeError(TAKEOVER_ERROR)
        self.tracker.credits += 1
        try:
            send_fn()
            deadline = time.monotonic() + IDLE_SYNC_TIMEOUT
            while self.tracker.credits > 0 or not self.tracker.idled:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.dispatch(min(0.002, remaining))
            self._sync_bounded(max(deadline, time.monotonic() + 0.02))
        finally:
            self.tracker.credits = 0
        if check_takeover and self.tracker.watching_input and self.tracker.took_over:
            raise RuntimeError(TAKEOVER_ERROR)

    def close(self):
        if self.closed:
            return
        self.closed = True
        for proxy in reversed(self._proxies):
            try:
                self.wl.wl_proxy_destroy(proxy)
            except Exception:
                pass
        self._proxies.clear()
        if self.dpy:
            try:
                self.wl.wl_display_disconnect(self.dpy)
            except Exception:
                pass
            self.dpy = None


class Desktop:
    def __init__(self, loop, emit):
        self.loop = loop
        self.emit = emit
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.plasma = is_plasma()
        self.desktop_name = "KDE Plasma" if self.plasma else "GNOME"
        self.activity = Activity()
        self.keyboard = Keyboard(self.bus)
        self.plasma_idle = None
        self.idle_watch = None
        self.session = self.pipeline = self.sample = None
        self.rec_pipeline = self.pending_record = None
        self.cursor = self.target = self.pending_move = self.pending_type = None
        self.observed = self.requested = 0
        self.scaled = False
        self.count = 0
        self.waiting = None
        self.stopping = False

    def call(self, interface, method, args, fds=False):
        if fds:
            return self.bus.call_with_unix_fd_list_sync(
                PORTAL, PATH, interface, method, args, None, 0, 5000, None, None
            )
        return self.bus.call_sync(
            PORTAL, PATH, interface, method, args, None, 0, 5000, None
        )

    def request(self, interface, method, signature, args, options, done, fail):
        """Send a portal request. The reply arrives later as a signal."""
        self.count += 1
        token = "opensky%d_%d" % (os.getpid(), self.count)
        sender = self.bus.get_unique_name()[1:].replace(".", "_")
        path = "%s/request/%s/%s" % (PATH, sender, token)

        def response(_bus, _sender, _path, _interface, _signal, params):
            self.bus.signal_unsubscribe(subscription)
            self.waiting = None
            code, results = params.unpack()
            # GNOME replaces the token each time, so keep it even when stopping.
            if results.get("restore_token"):
                self.emit({"event": "token", "token": results["restore_token"]})
            if self.stopping:
                self.session = results.get("session_handle", self.session)
                self.finish()
            elif code == 0:
                try:
                    done(results)
                except Exception as error:
                    fail(describe(error))
            elif code == 1:
                action = "Allow" if self.plasma else "Share"
                fail(f"Screen sharing was declined. Try again and choose {action}.")
            else:
                fail(f"{self.desktop_name} closed the sharing request. Try again.")

        subscription = self.bus.signal_subscribe(
            PORTAL,
            "org.freedesktop.portal.Request",
            "Response",
            path,
            None,
            0,
            response,
        )
        options = dict(options, handle_token=V("s", token))
        try:
            self.call(interface, method, V(signature, (*args, options)))
            self.waiting = path
        except GLib.Error:
            self.bus.signal_unsubscribe(subscription)
            raise

    def stop(self):
        """Close the session before exiting.

        Exiting while GNOME is still setting a session up can leave it open and
        use up the saved permission, so give it a moment to reply. No reply means
        GNOME is asking the person. Withdraw the question.
        """
        if self.stopping:
            return
        self.stopping = True
        if self.waiting:
            GLib.timeout_add(500, self.finish)
        else:
            self.finish()

    def finish(self):
        self.stop_record()
        for path, kind in ((self.waiting, "Request"), (self.session, "Session")):
            if path:
                try:
                    self.bus.call_sync(
                        PORTAL,
                        path,
                        "org.freedesktop.portal." + kind,
                        "Close",
                        None,
                        None,
                        0,
                        1000,
                        None,
                    )
                except GLib.Error:
                    pass  # It already ended.
        self.waiting = self.session = None
        if self.idle_watch is not None:
            try:
                GLib.source_remove(self.idle_watch)
            except Exception:
                pass
            self.idle_watch = None
        if self.plasma_idle is not None:
            self.plasma_idle.close()
            self.plasma_idle = None
        self.loop.quit()
        return False

    def start(self, restore, done, fail):
        def created(results):
            self.session = results["session_handle"]
            self.bus.signal_subscribe(
                PORTAL,
                "org.freedesktop.portal.Session",
                "Closed",
                self.session,
                None,
                0,
                lambda *_: self.closed(),
            )
            options = {
                "types": V("u", KEYBOARD | POINTER),
                "persist_mode": V("u", KEEP_UNTIL_REVOKED),
            }
            if restore:
                options["restore_token"] = V("s", restore)
            self.request(
                REMOTE,
                "SelectDevices",
                "(oa{sv})",
                (self.session,),
                options,
                devices,
                fail,
            )

        def devices(_results):
            self.request(
                CAST,
                "SelectSources",
                "(oa{sv})",
                (self.session,),
                {
                    "types": V("u", MONITOR),
                    "multiple": V("b", False),
                    "cursor_mode": V("u", CURSOR_METADATA),
                },
                sources,
                fail,
            )

        def sources(_results):
            self.request(
                REMOTE, "Start", "(osa{sv})", (self.session, ""), {}, started, fail
            )

        def started(results):
            if results.get("devices", 0) & 3 != 3 or not results.get("streams"):
                if self.plasma:
                    raise RuntimeError(
                        "Allow remote control and screen sharing when KDE Plasma asks."
                    )
                raise RuntimeError(
                    "Turn on “Allow Remote Interaction” and choose a display "
                    "when GNOME asks."
                )
            if self.plasma and self.plasma_idle is None:
                self.plasma_idle = PlasmaIdle()
                self.idle_watch = GLib.io_add_watch(
                    self.plasma_idle.fd(),
                    GLib.PRIORITY_DEFAULT,
                    GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                    self.on_wayland_idle,
                )
            self.node, properties = results["streams"][0]
            self.positioned = "position" in properties
            self.origin = properties.get("position", (0, 0))
            self.size = properties["size"]
            self.play()
            self.first_frame(
                time.monotonic() + 5,
                lambda: done({"monitor": self.monitor()}),
                fail,
            )
            GLib.timeout_add(40, self.poll)

        self.request(
            REMOTE,
            "CreateSession",
            "(a{sv})",
            (),
            {"session_handle_token": V("s", "opensky%d" % os.getpid())},
            created,
            fail,
        )

    def monitor(self):
        return {
            "positioned": self.positioned,
            "x": self.origin[0],
            "y": self.origin[1],
            "width": self.size[0],
            "height": self.size[1],
        }

    def play(self):
        reply, fds = self.call(
            CAST, "OpenPipeWireRemote", V("(oa{sv})", (self.session, {})), fds=True
        )
        fd = fds.get(reply.unpack()[0])
        self.pipeline = Gst.parse_launch(
            "pipewiresrc fd=%d path=%d always-copy=true ! "
            "video/x-raw,format=(string){BGRx,BGRA},max-framerate=30/1 ! "
            "appsink name=screen max-buffers=1 drop=true sync=false "
            "emit-signals=true" % (fd, self.node)
        )
        sink = self.pipeline.get_by_name("screen")
        sink.connect("new-sample", self.received)
        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", lambda *_: self.closed())
        self.pipeline.set_state(Gst.State.PLAYING)

    def received(self, sink):
        sample = sink.emit("pull-sample")
        GLib.idle_add(self.update, sample, time.monotonic())
        return Gst.FlowReturn.OK

    def update(self, sample, received):
        if received < self.observed:
            return False
        data = sample.get_buffer()
        # Cursor-only updates must not replace the last screen image.
        if data.get_size():
            self.sample = sample
        caps = sample.get_caps().get_structure(0)
        width, height = caps.get_value("width"), caps.get_value("height")
        self.scaled = (width, height) != tuple(self.size)
        self.observed = received
        meta = GstVideo.buffer_get_video_region_of_interest_meta_id(data, 0)
        # GNOME can drop the metadata when the pointer leaves this monitor.
        if not meta or not (0 <= meta.x < width and 0 <= meta.y < height):
            self.cursor = None
            return False
        # Frames use physical pixels. Input uses logical coordinates.
        point = (
            self.origin[0] + meta.x * self.size[0] / width,
            self.origin[1] + meta.y * self.size[1] / height,
        )
        if point != self.cursor:
            ours = self.target and all(
                abs(a - b) <= 2 for a, b in zip(point, self.target)
            )
            if not ours:
                self.activity.pointer(time.monotonic())
            self.cursor = point
        return False

    def first_frame(self, deadline, done, fail):
        def ready():
            if self.stopping:
                return False
            if self.sample:
                done()
            elif time.monotonic() > deadline:
                fail(f"{self.desktop_name} didn't send a screen image. Try again.")
            else:
                return True
            return False

        GLib.timeout_add(15, ready)

    def idle(self):
        reply = self.bus.call_sync(
            IDLE,
            "/org/gnome/Mutter/IdleMonitor/Core",
            IDLE,
            "GetIdletime",
            None,
            None,
            0,
            1000,
            None,
        )
        return reply.unpack()[0] / 1000

    def on_wayland_idle(self, _fd, condition):
        if self.stopping or self.plasma_idle is None:
            return False
        if condition & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
            self.closed()
            return False
        try:
            self.plasma_idle.dispatch(0.0)
        except Exception:
            self.closed()
            return False
        return True

    def poll(self):
        if self.stopping:
            return False
        now = time.monotonic()
        if self.plasma:
            if self.plasma_idle is None:
                self.closed()
                return False
            try:
                self.plasma_idle.dispatch(0.0)
            except Exception:
                self.closed()
                return False
            self.activity.note(now, self.plasma_idle.tracker.last_unexpected)
            return True
        idle = self.idle()
        self.activity.update(now, idle)
        return True

    def closed(self):
        if not self.stopping:
            self.emit({"event": "closed"})
            self.session = None
            self.stop()

    def notify(self, method, signature, *args):
        def send():
            self.call(REMOTE, method, V(signature, (self.session, {}, *args)))
            self.activity.sent = time.monotonic()

        if self.plasma_idle is not None:
            self.plasma_idle.send_sync(send, check_takeover=False)
        else:
            send()

    # Commands

    def frame(self, _message):
        caps = self.sample.get_caps().get_structure(0)
        width, height = caps.get_value("width"), caps.get_value("height")
        data = self.sample.get_buffer()
        payload = data.extract_dup(0, data.get_size())
        if len(payload) < width * height * 4 or len(payload) % height:
            raise RuntimeError(f"Invalid {self.desktop_name} screen frame.")
        stride = len(payload) // height
        if stride != width * 4:
            payload = b"".join(
                payload[y * stride : y * stride + width * 4] for y in range(height)
            )
        return {"width": width, "height": height, "format": "BGRA"}, payload

    def pointer(self, _message):
        now = time.monotonic()
        point = self.cursor or self.origin
        active = self.activity.active(now) or (
            self.plasma_idle is not None and self.plasma_idle.tracker.took_over
        )
        return {
            "x": round(point[0]),
            "y": round(point[1]),
            "active": active,
        }

    def settle(self, message):
        # After a review, only discard input up to the approval itself.
        now = time.monotonic()
        seconds = 0 if message.get("reviewed") else 0.3
        self.activity.settle(now, seconds)
        if self.plasma_idle is not None:
            self.plasma_idle.tracker.settle(now, seconds)
        self.pending_move = None

    def fresh_cursor(self):
        return (
            self.cursor is not None
            and self.observed > self.requested
            and 0 <= time.monotonic() - self.observed <= POINTER_TIMEOUT
        )

    def inside(self, target):
        return all(
            start <= value < start + size
            for value, start, size in zip(target, self.origin, self.size)
        )

    def move(self, target):
        x, y = target
        if self.scaled and not self.plasma:
            # GNOME 46 divides absolute positions by the monitor scale again.
            # Relative motion stays in logical units, including fractional pixels.
            self.notify(
                "NotifyPointerMotion",
                "(oa{sv}dd)",
                x - self.cursor[0],
                y - self.cursor[1],
            )
        else:
            # KWin maps NotifyPointerMotionAbsolute accurately in logical
            # coordinates across fractional scales and multi-monitor workspaces.
            self.notify(
                "NotifyPointerMotionAbsolute",
                "(oa{sv}udd)",
                self.node,
                float(x - self.origin[0]),
                float(y - self.origin[1]),
            )
        self.target = target
        self.requested = time.monotonic()

    def confirmed_static_plasma(self, target):
        """Confirm a stationary pointer on KWin without moving the cursor.

        KWin only emits PipeWire frames on damage, so moving to the cursor's
        current position emits no new frame. Because PlasmaIdle records every
        seat event in last_seat_event (never cleared by settle), zero seat
        events since the last observed cursor at target proves the pointer
        has not moved.
        """
        if not self.plasma or self.plasma_idle is None or self.stopping:
            return False
        try:
            self.plasma_idle.dispatch(0.0)
        except Exception:
            self.closed()
            return False
        tracker = self.plasma_idle.tracker
        return (
            self.cursor is not None
            and self.inside(target)
            and tuple(round(value) for value in self.cursor) == target
            and self.observed > 0
            and self.observed > self.requested
            and tracker.last_seat_event < self.observed
            and not tracker.took_over
            and (self.target is None or self.target == target)
        )

    def confirmed(self, target):
        if (
            not self.stopping
            and self.inside(target)
            and self.fresh_cursor()
            and tuple(round(value) for value in self.cursor) == target
        ):
            return True
        return self.confirmed_static_plasma(target)

    def after_move(self, message, done, fail):
        if self.stopping:
            return
        # Only a successful check can unlock this move for a click. A late
        # frame after failure or a superseded timer cannot do so.
        move = self.pending_move = object()
        target = (message["x"], message["y"])
        problem = f"Paused. {self.desktop_name} could not confirm the pointer position."
        if not self.inside(target) or (
            self.scaled and not self.plasma and not self.fresh_cursor()
        ):
            fail(problem)
            return
        if self.confirmed_static_plasma(target):
            self.target = target
            self.pending_move = None
            done()
            return
        self.move(target)
        deadline = self.requested + POINTER_TIMEOUT

        def check():
            if self.stopping:
                return False
            if self.pending_move is not move:
                fail(problem)
                return False
            if self.observed <= deadline and self.confirmed(target):
                self.pending_move = None
                done()
                return False
            if time.monotonic() >= deadline:
                fail(problem)
                return False
            return True

        # Keep the GLib loop free for Stop and incoming cursor metadata.
        GLib.timeout_add(8, check)

    def click(self, message):
        target = (message["x"], message["y"])
        if self.pending_move is not None or not self.confirmed(target):
            raise RuntimeError("Paused. The pointer moved off target.")
        button = BUTTONS[message["button"]]
        for _ in range(message["count"]):
            for state in (1, 0):
                self.notify("NotifyPointerButton", "(oa{sv}iu)", button, state)

    def scroll(self, message):
        self.notify(
            "NotifyPointerAxisDiscrete", "(oa{sv}ui)", 0, int(message["steps"])
        )

    def key(self, code, state, position=False):
        self.notify(
            "NotifyKeyboardKeycode" if position else "NotifyKeyboardKeysym",
            "(oa{sv}iu)",
            code,
            state,
        )

    def release_key(self, code, position=False):
        """Best-effort key release that still delivers key-up if Wayland failed."""
        method = "NotifyKeyboardKeycode" if position else "NotifyKeyboardKeysym"
        sent = [False]

        def raw_send():
            sent[0] = True
            self.call(REMOTE, method, V("(oa{sv}iu)", (self.session, {}, code, 0)))
            self.activity.sent = time.monotonic()

        try:
            if self.plasma_idle is not None and not self.plasma_idle.closed:
                self.plasma_idle.send_sync(raw_send, check_takeover=False)
            else:
                raw_send()
        except Exception:
            if not sent[0]:
                try:
                    raw_send()
                except Exception:
                    pass

    def plasma_took_over(self):
        """Return True if PlasmaIdle observed an unexplained external keystroke."""
        if self.plasma_idle is None:
            return False
        tracker = self.plasma_idle.tracker
        now = time.monotonic()
        if tracker.took_over or self.activity.active(now):
            return True
        # Catch external keystrokes in short gaps between chunks before Activity.WAIT.
        if (
            tracker.last_unexpected > 0
            and tracker.last_unexpected > self.activity.quiet
            and self.activity.moved < tracker.last_unexpected - 0.05
        ):
            tracker.took_over = True
            return True
        return False

    def press(self, message):
        self.chord(
            [
                self.keyboard.shortcut(key) if isinstance(key, str) else (key, False)
                for key in message["keys"]
            ]
        )

    def chord(self, keys):
        if self.plasma and self.plasma_idle is None:
            raise RuntimeError("Wayland takeover watcher disconnected.")
        held = []
        tracker = self.plasma_idle.tracker if self.plasma_idle is not None else None
        if tracker is not None:
            self.plasma_idle.dispatch(0.0)
            if self.plasma_took_over():
                raise RuntimeError(TAKEOVER_ERROR)
            tracker.watching_input = True
        try:
            for code, position in keys:
                if tracker is not None:
                    self.plasma_idle.dispatch(0.0)
                    if self.plasma_took_over():
                        raise RuntimeError(TAKEOVER_ERROR)
                held.insert(0, (code, position))
                self.key(code, 1, position)
                if tracker is not None and tracker.took_over:
                    raise RuntimeError(TAKEOVER_ERROR)
        finally:
            try:
                for code, position in held:
                    if self.plasma_idle is not None:
                        self.release_key(code, position)
                    else:
                        try:
                            self.key(code, 0, position)
                        except Exception:
                            pass
            finally:
                if tracker is not None:
                    tracker.watching_input = False

    def typable(self, message):
        return {"typable": self.keyboard.text(message["text"]) is not None}

    def type(self, message):
        if self.plasma and self.plasma_idle is None:
            raise RuntimeError("Wayland takeover watcher disconnected.")
        codes = self.keyboard.text(message["text"])
        if codes is None:
            raise ValueError("The active keyboard layout can't type this text.")
        for code in codes:
            self.key(code, 1)
            self.key(code, 0)

    def after_type(self, message, done, fail):
        """Non-blocking per-keystroke typing with continuous takeover detection on Plasma."""
        if self.stopping:
            return
        try:
            codes = self.keyboard.text(message["text"])
        except Exception as error:
            fail(describe(error))
            return
        if codes is None:
            fail("The active keyboard layout can't type this text.")
            return
        if self.plasma and self.plasma_idle is None:
            fail("Wayland takeover watcher disconnected.")
            return
        if self.plasma_idle is None:
            try:
                for code in codes:
                    self.key(code, 1)
                    self.key(code, 0)
            except Exception as error:
                fail(describe(error))
                return
            done()
            return
        if not codes:
            done()
            return
        job = self.pending_type = object()
        tracker = self.plasma_idle.tracker
        try:
            self.plasma_idle.dispatch(0.0)
            if self.plasma_took_over():
                self.pending_type = None
                fail(TAKEOVER_ERROR)
                return
        except Exception as error:
            self.pending_type = None
            fail(describe(error))
            return
        tracker.watching_input = True
        index = [0]

        def finish_ok():
            if self.pending_type is job:
                self.pending_type = None
                tracker.watching_input = False
            done()

        def finish_err(text):
            if self.pending_type is job:
                self.pending_type = None
                tracker.watching_input = False
            fail(text)

        def step():
            if self.stopping or self.pending_type is not job:
                if self.pending_type is job:
                    self.pending_type = None
                    tracker.watching_input = False
                return False
            code = codes[index[0]]
            down_attempted = False
            released = False
            try:
                self.plasma_idle.dispatch(0.0)
                if self.plasma_took_over():
                    finish_err(TAKEOVER_ERROR)
                    return False
                down_attempted = True
                self.key(code, 1)
                self.key(code, 0)
                released = True
                if tracker.took_over:
                    finish_err(TAKEOVER_ERROR)
                    return False
            except Exception as error:
                if down_attempted and not released:
                    self.release_key(code)
                finish_err(describe(error))
                return False
            index[0] += 1
            if index[0] >= len(codes):
                finish_ok()
                return False
            GLib.timeout_add(TYPE_PACE_MS[index[0] % len(TYPE_PACE_MS)], step)
            return False

        step()

    def stop_record(self, error=None):
        """Abort any active recording and release its GStreamer pipeline."""
        active = self.pending_record
        self.pending_record = None
        if active is not None:
            active["cleanup"]()
            if error:
                active["fail"](error)
        elif self.rec_pipeline is not None:
            try:
                self.rec_pipeline.set_state(Gst.State.NULL)
            except Exception:
                pass
            self.rec_pipeline = None

    def cancel(self, _message):
        self.pending_move = None
        self.pending_type = None
        if self.plasma_idle is not None:
            self.plasma_idle.tracker.watching_input = False
        self.stop_record("Recording stopped.")

    def after_record(self, message, done, fail):
        """Record the active PipeWire screen stream to WebM asynchronously."""
        if self.stopping:
            return
        if self.pending_record is not None:
            fail("A recording is already in progress.")
            return
        seconds = message.get("seconds", 0)
        if (
            type(seconds) not in (int, float)
            or not math.isfinite(seconds)
            or not (1 <= seconds <= 15)
        ):
            fail("Recording duration must be between 1 and 15 seconds.")
            return
        if not Gst.ElementFactory.find("vp8enc") or not Gst.ElementFactory.find(
            "webmmux"
        ):
            fail("Install gstreamer1.0-plugins-good to record on KDE Plasma.")
            return
        caps = self.sample.get_caps().get_structure(0)
        width, height = caps.get_value("width"), caps.get_value("height")
        fps = 15
        try:
            rec = Gst.parse_launch(
                "appsrc name=src format=time is-live=true do-timestamp=false "
                f"caps=video/x-raw,format=BGRx,width={width},height={height},framerate={fps}/1 ! "
                "videoconvert ! vp8enc deadline=1 cpu-used=6 ! webmmux ! "
                "appsink name=out sync=false emit-signals=false"
            )
        except Exception as error:
            fail(describe(error))
            return
        src = rec.get_by_name("src")
        out_sink = rec.get_by_name("out")
        bus = rec.get_bus()
        state_ret = rec.set_state(Gst.State.PLAYING)
        if state_ret == Gst.StateChangeReturn.FAILURE:
            rec.set_state(Gst.State.NULL)
            fail("Could not start recording pipeline.")
            return
        chunks = []
        started = time.monotonic()
        duration = float(seconds)
        frame_ns = int(1e9 // fps)
        pushed = [0]
        cleaned = [False]
        finishing = [False]
        handler_ids = []

        def drain_out():
            while True:
                sample = out_sink.emit("try-pull-sample", 0)
                if sample is None:
                    break
                buf = sample.get_buffer()
                if buf and buf.get_size():
                    chunks.append(buf.extract_dup(0, buf.get_size()))

        def cleanup():
            if cleaned[0]:
                return
            cleaned[0] = True
            for hid in handler_ids:
                try:
                    bus.disconnect(hid)
                except Exception:
                    pass
            handler_ids.clear()
            try:
                bus.remove_signal_watch()
            except Exception:
                pass
            try:
                rec.set_state(Gst.State.NULL)
            except Exception:
                pass
            if self.rec_pipeline is rec:
                self.rec_pipeline = None

        job = {"fail": fail, "cleanup": cleanup}
        self.rec_pipeline = rec
        self.pending_record = job

        def abort(reason):
            if self.pending_record is not job:
                return
            self.pending_record = None
            cleanup()
            if not self.stopping:
                fail(reason)

        def on_eos(_bus, _msg):
            if self.pending_record is not job:
                return
            drain_out()
            self.pending_record = None
            cleanup()
            if self.stopping:
                return
            payload = b"".join(chunks)
            if not payload:
                fail("Recording produced no video data.")
                return
            done({"format": "video/webm"}, payload)

        def on_error(_bus, _msg):
            abort("Recording failed.")

        def on_eos_timeout():
            if self.pending_record is job:
                abort("Recording timed out.")
            return False

        bus.add_signal_watch()
        handler_ids.append(bus.connect("message::eos", on_eos))
        handler_ids.append(bus.connect("message::error", on_error))

        def tick():
            if self.stopping or self.pending_record is not job:
                cleanup()
                return False
            drain_out()
            if finishing[0]:
                return False
            if time.monotonic() - started >= duration:
                finishing[0] = True
                src.emit("end-of-stream")
                GLib.timeout_add(5000, on_eos_timeout)
                return False
            try:
                _, raw = self.frame({})
                if len(raw) != width * height * 4:
                    abort("Display size changed during recording.")
                    return False
                buf = Gst.Buffer.new_allocate(None, len(raw), None)
                buf.fill(0, raw)
                buf.pts = pushed[0] * frame_ns
                buf.duration = frame_ns
                pushed[0] += 1
                flow = src.emit("push-buffer", buf)
                if flow != Gst.FlowReturn.OK:
                    abort("Recording pipeline rejected frame.")
                    return False
            except Exception as error:
                abort(describe(error))
                return False
            return True

        # Push first frame immediately, then sample at target fps on the GLib loop.
        if tick():
            GLib.timeout_add(int(1000 // fps), tick)

    def paste(self, _message):
        # The source may have disappeared while Opensky saved the clipboard.
        self.keyboard.active()
        # Terminals don't paste with Ctrl + V. This works in both.
        self.chord([(SHIFT, False), (INSERT, False)])


COMMANDS = (
    "frame",
    "pointer",
    "settle",
    "move",
    "click",
    "scroll",
    "press",
    "typable",
    "type",
    "paste",
    "record",
    "cancel",
)


def describe(error):
    if isinstance(error, GLib.Error):
        Gio.DBusError.strip_remote_error(error)
        return error.message
    return str(error)


def main():
    Gst.init(None)
    loop = GLib.MainLoop()
    out = sys.stdout.buffer

    def emit(message, payload=b""):
        if payload:
            message["bytes"] = len(payload)
        out.write(json.dumps(message).encode() + b"\n")
        out.write(payload)
        out.flush()

    desktop = Desktop(loop, emit)

    def handle(message):
        number, name = message["id"], message["op"]
        if desktop.stopping:
            return

        def fail(text):
            emit({"id": number, "error": text})

        try:
            if name == "start":
                desktop.start(
                    message.get("token"),
                    lambda result: emit({"id": number, **result}),
                    fail,
                )
                return
            if name not in COMMANDS or not desktop.sample:
                raise RuntimeError("Screen sharing has not started.")
            if name == "move":
                desktop.after_move(message, lambda: emit({"id": number}), fail)
                return
            if name == "type":
                desktop.after_type(message, lambda: emit({"id": number}), fail)
                return
            if name == "record":
                desktop.after_record(
                    message,
                    lambda meta, data: emit({"id": number, **meta}, data),
                    fail,
                )
                return
            result = getattr(desktop, name)(message)
            payload = b""
            if isinstance(result, tuple):
                result, payload = result
            emit({"id": number, **(result or {})}, payload)
        except Exception as error:
            fail(describe(error))

    pending = bytearray()

    def read(fd, _condition):
        data = os.read(fd, 65536)
        if not data:
            desktop.stop()
            return False
        pending.extend(data)
        while b"\n" in pending:
            line, _, rest = bytes(pending).partition(b"\n")
            pending[:] = rest
            handle(json.loads(line))
        return True

    GLib.io_add_watch(
        0, GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN | GLib.IOCondition.HUP, read
    )
    # Until this arrives, nothing has contacted GNOME and it's safe to kill us.
    emit({"event": "ready"})
    loop.run()
    desktop.stop_record()
    if desktop.pipeline:
        desktop.pipeline.set_state(Gst.State.NULL)


if __name__ == "__main__":
    main()
