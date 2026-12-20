"""GNOME Wayland screen and input through xdg-desktop-portal.

Opensky starts this helper and talks to it over stdin and stdout. Each line is
one JSON message. A reply with "bytes" is followed by that many raw bytes.
GNOME asks the person before a session starts and shows an indicator while it is
open. Nothing here needs root, a uinput device or a shell extension.
"""

import ctypes
import json
import os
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

    def active(self, now):
        return self.touched > 0 and now - self.touched < self.RECENT


class Desktop:
    def __init__(self, loop, emit):
        self.loop = loop
        self.emit = emit
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.activity = Activity()
        self.keyboard = Keyboard(self.bus)
        self.session = self.pipeline = self.sample = None
        self.cursor = self.target = self.pending_move = None
        self.observed = self.requested = 0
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
                fail("Screen sharing was declined. Try again and choose Share.")
            else:
                fail("GNOME closed the sharing request. Try again.")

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
                raise RuntimeError(
                    "Turn on “Allow Remote Interaction” and choose a display "
                    "when GNOME asks."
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
                fail("GNOME didn't send a screen image. Try again.")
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

    def poll(self):
        idle = self.idle()
        self.activity.update(time.monotonic(), idle)
        return True

    def closed(self):
        if not self.stopping:
            self.emit({"event": "closed"})
            self.session = None
            self.stop()

    def notify(self, method, signature, *args):
        self.call(REMOTE, method, V(signature, (self.session, {}, *args)))
        self.activity.sent = time.monotonic()

    # Commands

    def frame(self, _message):
        caps = self.sample.get_caps().get_structure(0)
        width, height = caps.get_value("width"), caps.get_value("height")
        data = self.sample.get_buffer()
        payload = data.extract_dup(0, data.get_size())
        if len(payload) < width * height * 4 or len(payload) % height:
            raise RuntimeError("Invalid GNOME screen frame.")
        stride = len(payload) // height
        if stride != width * 4:
            payload = b"".join(
                payload[y * stride : y * stride + width * 4] for y in range(height)
            )
        return {"width": width, "height": height, "format": "BGRA"}, payload

    def pointer(self, _message):
        now = time.monotonic()
        point = self.cursor or self.origin
        return {
            "x": round(point[0]),
            "y": round(point[1]),
            "active": self.activity.active(now),
        }

    def settle(self, message):
        # After a review, only discard input up to the approval itself.
        self.activity.settle(time.monotonic(), 0 if message.get("reviewed") else 0.3)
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
        if self.scaled:
            # GNOME 46 divides absolute positions by the monitor scale again.
            # Relative motion stays in logical units, including fractional pixels.
            self.notify(
                "NotifyPointerMotion",
                "(oa{sv}dd)",
                x - self.cursor[0],
                y - self.cursor[1],
            )
        else:
            self.notify(
                "NotifyPointerMotionAbsolute",
                "(oa{sv}udd)",
                self.node,
                float(x - self.origin[0]),
                float(y - self.origin[1]),
            )
        self.target = target
        self.requested = time.monotonic()

    def confirmed(self, target):
        return (
            not self.stopping
            and self.inside(target)
            and self.fresh_cursor()
            and tuple(round(value) for value in self.cursor) == target
        )

    def after_move(self, message, done, fail):
        if self.stopping:
            return
        # Only a successful check can unlock this move for a click. A late
        # frame after failure or a superseded timer cannot do so.
        move = self.pending_move = object()
        target = (message["x"], message["y"])
        problem = "Paused. GNOME could not confirm the pointer position."
        if not self.inside(target) or (self.scaled and not self.fresh_cursor()):
            fail(problem)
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

    def press(self, message):
        self.chord(
            [
                self.keyboard.shortcut(key) if isinstance(key, str) else (key, False)
                for key in message["keys"]
            ]
        )

    def chord(self, keys):
        held = []
        try:
            for code, position in keys:
                self.key(code, 1, position)
                held.insert(0, (code, position))
        finally:
            for code, position in held:
                self.key(code, 0, position)

    def typable(self, message):
        return {"typable": self.keyboard.text(message["text"]) is not None}

    def type(self, message):
        codes = self.keyboard.text(message["text"])
        if codes is None:
            raise ValueError("The active keyboard layout can't type this text.")
        for code in codes:
            self.key(code, 1)
            self.key(code, 0)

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
    if desktop.pipeline:
        desktop.pipeline.set_state(Gst.State.NULL)


if __name__ == "__main__":
    main()
