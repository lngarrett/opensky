"""Exercise the actual portal callbacks without a desktop session or physical input."""
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

gi = Mock()
class FakeGLibError(Exception):
    pass
gi.repository.GLib.Error = FakeGLibError
with patch.dict("sys.modules", {"gi": gi, "gi.repository": gi.repository}):
    portal = runpy.run_path(str(Path(__file__).parents[1] / "app/gnome-portal.py"))


class KeyboardTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.desktop = portal["Desktop"](Mock(), Mock())
        self.desktop.notify = Mock()
        self.settings = self.desktop.keyboard.settings = Mock()
        self.maps = {
            ("us", ""): {"a": (97, 30)},
            ("ir", ""): {"س": (0x5D3, 31)},
            ("de", "nodeadkeys"): {"ß": (0xDF, 12)},
        }
        layouts = patch.dict(
            portal["Keyboard"].layout.__globals__,
            {"layout_keys": lambda name, variant="": self.maps.get((name, variant), {})},
        )
        layouts.start()
        self.addCleanup(layouts.stop)

    def sources(self, available, recent=()):
        def value(key):
            return Mock(unpack=lambda: {"sources": available, "mru-sources": recent}[key])

        self.settings.get_value.side_effect = value

    def assert_paused(self):
        d = self.desktop
        for send, message in (
            (d.typable, {"text": "a"}),
            (d.type, {"text": "a"}),
            (d.press, {"keys": [0xFFE3, "a"]}),
        ):
            with self.subTest(operation=send.__name__):
                with self.assertRaisesRegex(RuntimeError, "^Unknown keyboard layout$"):
                    send(message)
                d.notify.assert_not_called()

    def test_settings_require_the_input_source_schema_and_both_keys(self):
        gio = portal["Gio"]
        source, schema = Mock(), Mock()
        schema.has_key.side_effect = lambda name: name == "sources"
        for registry, entry in ((None, None), (source, None), (source, schema)):
            source.lookup.return_value = entry
            with patch.object(
                gio.SettingsSchemaSource, "get_default", return_value=registry
            ):
                with patch.object(gio.Settings, "new") as new:
                    self.desktop.keyboard = portal["Keyboard"]()
                    new.assert_not_called()
            self.assert_paused()

    def test_empty_ambiguous_and_unknown_sources_do_not_send_keys(self):
        choices = [("xkb", "us"), ("xkb", "ir")]
        for available, recent in (
            ([], []),
            (choices, []),
            (choices, [("xkb", "removed")]),
            (choices, [("xkb", "removed"), choices[0]]),
            ([("xkb", "")], []),
            ([("xkb", "+intl")], []),
            ([("xkb", "unknown")], []),
            ([("unknown", "us")], []),
        ):
            with self.subTest(available=available, recent=recent):
                self.sources(available, recent)
                self.assert_paused()

    def test_recent_variant_and_non_latin_shortcut(self):
        us, de, ir = ("xkb", "us"), ("xkb", "de+nodeadkeys"), ("xkb", "ir")
        self.sources([us, de], [de, us])
        self.desktop.type({"text": "ß"})
        self.assertEqual(self.desktop.notify.call_args_list[0].args[2:], (0xDF, 1))
        self.sources([ir], [de])
        self.desktop.press({"keys": [0xFFE3, "a"]})
        self.desktop.notify.assert_any_call("NotifyKeyboardKeycode", "(oa{sv}iu)", 30, 1)

    def test_input_method_paste_rechecks_the_source_after_the_clipboard_wait(self):
        self.sources([("ibus", "pinyin")])
        self.assertEqual(self.desktop.typable({"text": "a"}), {"typable": False})
        self.desktop.paste({})
        self.assertEqual(self.desktop.notify.call_count, 4)
        self.desktop.notify.reset_mock()
        self.sources([])
        with self.assertRaisesRegex(RuntimeError, "keyboard layout"):
            self.desktop.paste({})
        self.desktop.notify.assert_not_called()


class PlasmaKeyboardTest(unittest.TestCase):
    def setUp(self):
        self.maps = {
            ("us", ""): {"a": (97, 30), "c": (99, 46)},
            ("us", "dvorak"): {"a": (97, 30), "o": (111, 31)},
            ("us", "intl"): {"a": (97, 30), "á": (0xE1, 30)},
            ("de", ""): {"a": (97, 30), "ß": (0xDF, 12)},
            ("de", "nodeadkeys"): {"ß": (0xDF, 12)},
            ("ir", ""): {"س": (0x5D3, 31)},
        }
        layouts = patch.dict(
            portal["Keyboard"].layout.__globals__,
            {"layout_keys": lambda name, variant="": self.maps.get((name, variant), {})},
        )
        layouts.start()
        self.addCleanup(layouts.stop)

    def make_bus(self, index=0, layouts=None, error=None):
        bus = Mock()
        entries = [("us", "us", "English (US)")] if layouts is None else layouts

        def call_sync(dest, path, iface, method, *_args):
            self.assertEqual((dest, path, iface), ("org.kde.keyboard", "/Layouts", "org.kde.KeyboardLayouts"))
            if error is not None:
                raise error
            if method == "getLayout":
                return Mock(unpack=lambda: (index,))
            if method == "getLayoutsList":
                return Mock(unpack=lambda: (entries,))
            raise AssertionError(method)

        bus.call_sync.side_effect = call_sync
        return bus

    def make_desktop(self, bus, config_home, extra_env=None):
        env = {
            "XDG_CURRENT_DESKTOP": "KDE",
            "XDG_CONFIG_HOME": config_home,
            "XKB_DEFAULT_LAYOUT": "",
            "XKB_DEFAULT_VARIANT": "",
        }
        if extra_env:
            env.update(extra_env)
        with patch.dict(os.environ, env, clear=False):
            desktop = portal["Desktop"](Mock(), Mock())
            desktop.notify = Mock()
            desktop.plasma_idle = FakePlasmaIdle(lambda: 10.0)
            desktop.keyboard = portal["Keyboard"](bus)
            return desktop

    def assert_paused(self, desktop, config_home, extra_env=None):
        env = {
            "XDG_CURRENT_DESKTOP": "KDE",
            "XDG_CONFIG_HOME": config_home,
            "XKB_DEFAULT_LAYOUT": "",
            "XKB_DEFAULT_VARIANT": "",
        }
        if extra_env:
            env.update(extra_env)
        with patch.dict(os.environ, env, clear=False):
            for send, message in (
                (desktop.typable, {"text": "a"}),
                (desktop.type, {"text": "a"}),
                (desktop.press, {"keys": [0xFFE3, "c"]}),
                (desktop.paste, {}),
            ):
                with self.subTest(operation=send.__name__):
                    with self.assertRaisesRegex(RuntimeError, "^Unknown keyboard layout$"):
                        send(message)
                    desktop.notify.assert_not_called()

    def test_plasma_skips_gnome_gsettings_even_when_installed(self):
        with tempfile.TemporaryDirectory() as home:
            gio = portal["Gio"]
            with patch.object(gio.Settings, "new") as new:
                desktop = self.make_desktop(self.make_bus(), home)
                new.assert_not_called()
            self.assertIsNone(desktop.keyboard.settings)
            self.assertTrue(desktop.keyboard.plasma)

    def test_plasma_reads_active_layout_and_kxkbrc_variants(self):
        with tempfile.TemporaryDirectory() as home:
            kxkbrc = Path(home) / "kxkbrc"
            kxkbrc.write_text("[Layout]\nUse=true\nLayoutList=us,de\nVariantList=,nodeadkeys\n", encoding="utf-8")
            bus = self.make_bus(index=1, layouts=[("us", "us", "US"), ("de", "de", "German")])
            desktop = self.make_desktop(bus, home)
            with patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE", "XDG_CONFIG_HOME": home}, clear=False):
                desktop.type({"text": "ß"})
                self.assertEqual(desktop.notify.call_args_list[0].args[2:], (0xDF, 1))
                # Duplicate layout names reconciled via VariantList
                kxkbrc.write_text("[Layout][$i]\nUse=true\nLayoutList=us,us\nVariantList=dvorak,intl\n", encoding="utf-8")
                desktop.keyboard = portal["Keyboard"](
                    self.make_bus(index=1, layouts=[("us", "dvorak", "US Dvorak"), ("us", "intl", "US Intl")])
                )
                desktop.notify.reset_mock()
                desktop.type({"text": "á"})
                self.assertEqual(desktop.notify.call_args_list[0].args[2:], (0xE1, 1))

    def test_plasma_use_false_ignores_stale_variants_for_unique_layout(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / "kxkbrc").write_text(
                "[Layout]\nUse=false\nLayoutList=de\nVariantList=nodeadkeys\n",
                encoding="utf-8",
            )
            bus = self.make_bus(index=0, layouts=[("de", "de", "German")])
            desktop = self.make_desktop(bus, home)
            with patch.dict(
                os.environ,
                {
                    "XDG_CURRENT_DESKTOP": "KDE",
                    "XDG_CONFIG_HOME": home,
                    "XKB_DEFAULT_LAYOUT": "",
                    "XKB_DEFAULT_VARIANT": "",
                },
                clear=False,
            ):
                self.assertEqual(desktop.keyboard.plasma_layout(), "de")
                desktop.type({"text": "a"})
                self.assertEqual(desktop.notify.call_args_list[0].args[2:], (97, 1))

    def test_plasma_honors_xkb_default_variant_when_kxkbrc_absent_and_rejects_conflicts(self):
        with tempfile.TemporaryDirectory() as home:
            bus = self.make_bus(index=0, layouts=[("us", "us", "US")])
            env = {
                "XDG_CURRENT_DESKTOP": "KDE",
                "XDG_CONFIG_HOME": home,
                "XKB_DEFAULT_LAYOUT": "us",
                "XKB_DEFAULT_VARIANT": "dvorak",
            }
            desktop = self.make_desktop(bus, home, env)
            with patch.dict(os.environ, env, clear=False):
                self.assertEqual(desktop.keyboard.plasma_layout(), "us+dvorak")
                desktop.type({"text": "o"})
                self.assertEqual(desktop.notify.call_args_list[0].args[2:], (111, 1))
            # Conflicting XKB_DEFAULT_LAYOUT or multi-variant list fails closed.
            for bad in (
                {"XKB_DEFAULT_LAYOUT": "de", "XKB_DEFAULT_VARIANT": "dvorak"},
                {"XKB_DEFAULT_LAYOUT": "us", "XKB_DEFAULT_VARIANT": "dvorak,intl"},
            ):
                desktop.notify.reset_mock()
                self.assert_paused(desktop, home, bad)

    def test_plasma_non_latin_shortcut_uses_us_keycode(self):
        with tempfile.TemporaryDirectory() as home:
            bus = self.make_bus(index=0, layouts=[("ir", "ir", "Persian")])
            desktop = self.make_desktop(bus, home)
            with patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE", "XDG_CONFIG_HOME": home}, clear=False):
                desktop.press({"keys": [0xFFE3, "c"]})
                desktop.notify.assert_any_call("NotifyKeyboardKeycode", "(oa{sv}iu)", 46, 1)

    def test_plasma_conflicting_ambiguous_or_unavailable_layouts_fail_closed(self):
        cases = [
            ("dbus error", self.make_bus(error=FakeGLibError("org.kde.keyboard unavailable")), None),
            ("bool index", self.make_bus(index=True, layouts=[("us", "us", "US"), ("de", "de", "DE")]), None),
            ("malformed entry", self.make_bus(index=0, layouts=[123]), None),
            ("empty list", self.make_bus(index=0, layouts=[]), None),
            ("out of range", self.make_bus(index=2, layouts=[("de", "de", "German")]), None),
            ("empty name", self.make_bus(index=0, layouts=[("", "", "")]), None),
            ("unknown xkb layout", self.make_bus(index=0, layouts=[("zz_unknown", "zz", "Unknown")]), None),
            ("conflicting order", self.make_bus(index=0, layouts=[("us", "us", "US"), ("de", "de", "DE")]),
             "[Layout]\nUse=true\nLayoutList=de,us\nVariantList=nodeadkeys,\n"),
            ("mismatched variant count", self.make_bus(index=0, layouts=[("us", "us", "US"), ("de", "de", "DE")]),
             "[Layout]\nUse=true\nLayoutList=us,de\nVariantList=nodeadkeys\n"),
            ("duplicate without kxkbrc", self.make_bus(index=0, layouts=[("us", "u1", "US 1"), ("us", "u2", "US 2")]), None),
            ("duplicate with Use=false", self.make_bus(index=0, layouts=[("us", "u1", "US 1"), ("us", "u2", "US 2")]),
             "[Layout]\nUse=false\nLayoutList=us,us\nVariantList=dvorak,intl\n"),
            ("corrupt kxkbrc", self.make_bus(index=0, layouts=[("us", "us", "US")]), b"\xff\xfeinvalid"),
        ]
        for label, bus, content in cases:
            with self.subTest(label), tempfile.TemporaryDirectory() as home:
                if isinstance(content, str):
                    (Path(home) / "kxkbrc").write_text(content, encoding="utf-8")
                elif isinstance(content, bytes):
                    (Path(home) / "kxkbrc").write_bytes(content)
                desktop = self.make_desktop(bus, home)
                self.assert_paused(desktop, home)


class FakePlasmaIdle:
    def __init__(self, clock):
        self.tracker = portal["SeatTracker"]()
        self.clock = clock
        self.closed = False
        self.fail_dispatch = False
        self.extra_events = {}  # call_index -> extra resumed count
        self.fail_after_send = set()  # call_indices that raise after send_fn()
        self.calls = 0

    def fd(self):
        return 99

    def dispatch(self, _timeout=0.0):
        if self.fail_dispatch:
            raise RuntimeError("Wayland display disconnected.")

    def send_sync(self, send_fn, check_takeover=True):
        self.dispatch(0.0)
        if check_takeover and self.tracker.watching_input and self.tracker.took_over:
            raise RuntimeError(portal["TAKEOVER_ERROR"])
        self.tracker.credits += 1
        idx = self.calls
        try:
            send_fn()
            # Simulate KWin emitting 1 (resumed, idled) cycle plus any concurrent human event.
            self.tracker.resumed(self.clock())
            self.tracker.on_idled()
            for _ in range(self.extra_events.pop(idx, 0)):
                self.tracker.resumed(self.clock())
                self.tracker.on_idled()
            self.calls += 1
            if idx in self.fail_after_send:
                self.fail_dispatch = True
                raise RuntimeError("Wayland display disconnected.")
        finally:
            self.tracker.credits = 0
        if check_takeover and self.tracker.watching_input and self.tracker.took_over:
            raise RuntimeError(portal["TAKEOVER_ERROR"])

    def close(self):
        self.closed = True


class PlasmaTakeoverTest(unittest.TestCase):
    def setUp(self):
        self.now = 10.0
        clock = patch("time.monotonic", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.emit = Mock()
        with patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}, clear=False):
            self.desktop = portal["Desktop"](Mock(), self.emit)
        self.desktop.call = Mock()
        self.desktop.session = "/org/freedesktop/portal/desktop/session/1/s"
        self.desktop.origin = (0, 0)
        self.desktop.size = (1280, 720)
        self.desktop.cursor = (100, 100)
        self.idle = FakePlasmaIdle(lambda: self.now)
        self.desktop.plasma_idle = self.idle
        self.desktop.keyboard.active = Mock(return_value={"a": (97, 30), "b": (98, 48)})
        portal["GLib"].timeout_add.reset_mock()

    def test_seat_tracker_credits_and_activity_mouse_bump_separation(self):
        self.assertEqual(portal["TAKEOVER_ERROR"], "Paused · You took control")
        t = portal["SeatTracker"]()
        t.watching_input = True
        t.credits = 1
        t.resumed(10.0)
        self.assertFalse(t.idled)
        t.on_idled()
        self.assertTrue(t.idled)
        self.assertFalse(t.took_over)
        self.assertEqual(t.credits, 0)
        self.assertEqual(t.last_seat_event, 10.0)
        # Uncredited event during typing trips takeover immediately.
        t.resumed(10.01)
        self.assertTrue(t.took_over)
        # Settle clears takeover and ignores events inside quiet window,
        # while preserving last_seat_event so static cursor checks stay fail-closed.
        t.settle(10.1, 0.3)
        self.assertFalse(t.took_over)
        t.resumed(10.2)
        self.assertFalse(t.took_over)
        self.assertEqual(t.last_seat_event, 10.2)
        # Activity.note catches external keystrokes even right after our own send,
        # while still ignoring small pointer bumps accompanied by cursor updates.
        a = portal["Activity"]()
        a.sent = 20.0
        a.note(20.01, 20.01)
        a.note(20.12, 20.01)
        self.assertTrue(a.active(20.12))
        b = portal["Activity"]()
        b.note(20.01, 20.01)
        b.pointer(20.03)
        b.note(20.12, 20.01)
        self.assertFalse(b.active(20.12))

    def test_continuous_typing_stops_on_human_keypress_with_zero_extra_chars(self):
        done, fail = Mock(), Mock()
        scheduled = []
        portal["GLib"].timeout_add.side_effect = lambda _ms, fn: scheduled.append(fn)
        self.desktop.after_type({"text": "ababababab"}, done, fail)
        # First 3 characters succeed while each advances activity.sent.
        for _ in range(2):
            self.now += 0.005
            fn = scheduled.pop(0)
            fn()
        self.assertEqual(self.desktop.call.call_count, 6)  # 3 chars * (down + up)
        # Human presses a key in the gap before character 4.
        self.now += 0.002
        self.idle.tracker.resumed(self.now)
        fn = scheduled.pop(0)
        fn()
        fail.assert_called_once_with(portal["TAKEOVER_ERROR"])
        done.assert_not_called()
        self.assertEqual(self.desktop.call.call_count, 6)  # 0 overrun chars
        self.assertTrue(self.desktop.pointer({})["active"])

    def test_mid_character_takeover_still_releases_key_and_stops_next_char(self):
        done, fail = Mock(), Mock()
        scheduled = []
        portal["GLib"].timeout_add.side_effect = lambda _ms, fn: scheduled.append(fn)
        # Inject an extra human resumed event during char 1's keydown (call 0).
        self.idle.extra_events[0] = 1
        self.desktop.after_type({"text": "ab"}, done, fail)
        fail.assert_called_once_with(portal["TAKEOVER_ERROR"])
        done.assert_not_called()
        # Char 1 got both down (1) and up (0), and char 2 never ran.
        self.assertEqual(self.desktop.call.call_count, 2)
        self.assertEqual(scheduled, [])

    def test_stop_mid_typing_cancels_remaining_characters(self):
        done, fail = Mock(), Mock()
        scheduled = []
        portal["GLib"].timeout_add.side_effect = lambda _ms, fn: scheduled.append(fn)
        self.desktop.after_type({"text": "ababab"}, done, fail)
        self.assertEqual(self.desktop.call.call_count, 2)
        self.desktop.stopping = True
        scheduled.pop(0)()
        self.assertEqual(self.desktop.call.call_count, 2)
        done.assert_not_called()
        fail.assert_not_called()

    def test_mid_chord_takeover_still_releases_held_modifier(self):
        # Extra human event during SHIFT down (call 0) causes chord to abort,
        # and SHIFT must still be released.
        self.idle.extra_events[0] = 1
        with self.assertRaisesRegex(RuntimeError, "took control"):
            self.desktop.chord([(portal["SHIFT"], False), (portal["INSERT"], False)])
        # SHIFT down (call 0) + SHIFT up in finally (call 1); INSERT never sent.
        self.assertEqual(self.desktop.call.call_count, 2)
        self.assertFalse(self.idle.tracker.watching_input)

    def test_wayland_disconnect_mid_keydown_and_chord_still_releases_all_keys(self):
        # Wayland disconnect right after keydown in after_type still releases key via raw call.
        self.idle.fail_after_send.add(0)
        done, fail = Mock(), Mock()
        self.desktop.after_type({"text": "ab"}, done, fail)
        fail.assert_called_once()
        done.assert_not_called()
        # Call 0 = keydown, call 1 = raw fallback keyup.
        self.assertEqual(self.desktop.call.call_count, 2)
        self.assertFalse(self.idle.tracker.watching_input)

        # In chord(), a failed release of one modifier never skips earlier modifiers (ACT-10).
        self.idle.fail_dispatch = False
        self.idle.fail_after_send.clear()
        self.idle.calls = 0
        self.desktop.call.reset_mock()
        self.idle.tracker.settle(self.now, 0)
        released_calls = []

        def flaky_call(iface, method, variant):
            released_calls.append(method)
            # Fail on the first release (call index 2: 2 downs + 1st up fails).
            if len(released_calls) == 3:
                raise RuntimeError("transient release error")

        self.desktop.call.side_effect = flaky_call
        self.desktop.chord([(portal["SHIFT"], False), (portal["INSERT"], False)])
        # Both downs plus both release attempts ran even though the first release failed.
        self.assertEqual(len(released_calls), 4)
        self.assertFalse(self.idle.tracker.watching_input)

    def test_inter_chunk_keypress_blocks_next_type_and_missing_idle_fails_closed(self):
        # Human presses a key 20ms before after_type starts (inside 90ms Activity.WAIT).
        self.idle.tracker.resumed(self.now - 0.02)
        done, fail = Mock(), Mock()
        self.desktop.after_type({"text": "ab"}, done, fail)
        fail.assert_called_once_with(portal["TAKEOVER_ERROR"])
        done.assert_not_called()
        self.desktop.call.assert_not_called()

        # Missing plasma_idle on Plasma fails closed on after_type and chord.
        self.desktop.plasma_idle = None
        fail.reset_mock()
        self.desktop.after_type({"text": "ab"}, done, fail)
        fail.assert_called_once()
        with self.assertRaises(RuntimeError):
            self.desktop.chord([(portal["SHIFT"], False)])
        self.desktop.call.assert_not_called()

    def test_wayland_disconnect_and_missing_idle_watcher_fail_closed(self):
        self.idle.fail_dispatch = True
        self.assertFalse(self.desktop.poll())
        self.emit.assert_any_call({"event": "closed"})
        self.assertTrue(self.desktop.stopping)
        self.assertTrue(self.idle.closed)

        # Missing plasma_idle on Plasma must also fail closed on poll.
        emit2 = Mock()
        with patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}, clear=False):
            d2 = portal["Desktop"](Mock(), emit2)
        d2.plasma_idle = None
        self.assertFalse(d2.poll())
        emit2.assert_any_call({"event": "closed"})
        self.assertTrue(d2.stopping)

    def test_scaled_plasma_uses_logical_absolute_motion(self):
        d = self.desktop
        d.node = 43
        d.origin, d.size = (0, 0), (1280, 720)
        d.scaled = True
        d.cursor = (640.0, 360.0)
        d.observed = self.now - 2.0  # Even stale cursor works with absolute move on KWin.
        done, fail = Mock(), Mock()
        d.after_move({"x": 300, "y": 200}, done, fail)
        fail.assert_not_called()
        d.call.assert_called_once()
        self.assertEqual(d.call.call_args.args[1], "NotifyPointerMotionAbsolute")

    def test_static_plasma_cursor_confirms_without_jiggle_and_fails_on_input(self):
        d = self.desktop
        d.node = 43
        d.origin, d.size = (0, 0), (1280, 720)
        d.cursor = (300.0, 200.0)
        d.observed = 5.0
        self.now = 10.0  # Older than POINTER_TIMEOUT, with zero seat input since observed.
        done, fail = Mock(), Mock()
        d.after_move({"x": 300, "y": 200}, done, fail)
        done.assert_called_once()
        fail.assert_not_called()
        d.call.assert_not_called()  # No redundant move or cursor jiggle.
        d.click({"x": 300, "y": 200, "button": "left", "count": 1})
        self.assertEqual(d.call.call_count, 2)

        # Even if settle() clears took_over after a seat event, last_seat_event
        # stays >= observed so static confirmation still fails closed.
        d.call.reset_mock()
        self.idle.tracker.resumed(6.0)
        self.idle.tracker.settle(6.1, 0.3)
        self.assertFalse(d.confirmed_static_plasma((300, 200)))
        self.assertFalse(d.confirmed((300, 200)))
        with self.assertRaises(RuntimeError):
            d.click({"x": 300, "y": 200, "button": "left", "count": 1})
        d.call.assert_not_called()

        # An unconfirmed prior move (requested >= observed) cannot use static confirmation.
        d.observed = 7.0
        d.requested = 7.0
        self.assertFalse(d.confirmed_static_plasma((300, 200)))
        d.observed = 8.0
        self.assertTrue(d.confirmed_static_plasma((300, 200)))

        # Wayland dispatch failure during static check closes the session fail-closed.
        self.idle.fail_dispatch = True
        self.assertFalse(d.confirmed_static_plasma((300, 200)))
        self.emit.assert_any_call({"event": "closed"})
        self.assertTrue(d.stopping)

    def _make_record_pipeline(self, webm_bytes=b"\x1a\x45\xdf\xa3webm"):
        rec = Mock()
        src = Mock()
        out_sink = Mock()
        bus = Mock()
        handlers = {}
        bus.connect.side_effect = lambda name, fn: (handlers.__setitem__(name, fn), len(handlers))[1]
        rec.get_bus.return_value = bus
        rec.get_by_name.side_effect = lambda name: {"src": src, "out": out_sink}[name]
        rec.set_state.return_value = portal["Gst"].StateChangeReturn.SUCCESS
        src.emit.return_value = portal["Gst"].FlowReturn.OK
        sample = Mock()
        buf = sample.get_buffer.return_value
        buf.get_size.return_value = len(webm_bytes)
        buf.extract_dup.return_value = webm_bytes
        pulled = [False]

        def pull(sig, _timeout):
            if sig == "try-pull-sample" and not pulled[0]:
                pulled[0] = True
                return sample
            return None

        out_sink.emit.side_effect = pull
        return rec, src, out_sink, bus, handlers

    def _setup_frame_sample(self, width=2, height=1):
        sample = Mock()
        sample.get_caps().get_structure().get_value.side_effect = {
            "width": width,
            "height": height,
        }.get
        raw = b"\x00" * (width * height * 4)
        buf = sample.get_buffer.return_value
        buf.get_size.return_value = len(raw)
        buf.extract_dup.return_value = raw
        self.desktop.sample = sample
        return raw

    def test_record_validates_duration_types_bounds_and_plugins(self):
        d = self.desktop
        done, fail = Mock(), Mock()
        for bad in (0, -1, 16, True, False, float("nan"), float("inf"), "3"):
            fail.reset_mock()
            d.after_record({"seconds": bad}, done, fail)
            fail.assert_called_once()
            self.assertIn("1 and 15", fail.call_args.args[0])
            done.assert_not_called()

        fail.reset_mock()
        with patch.object(portal["Gst"].ElementFactory, "find", return_value=None):
            d.after_record({"seconds": 3}, done, fail)
        fail.assert_called_once()
        self.assertIn("gstreamer1.0-plugins-good", fail.call_args.args[0])
        done.assert_not_called()

    def test_record_async_eos_success_cancel_error_resize_and_timeout(self):
        d = self.desktop
        self._setup_frame_sample(2, 1)
        scheduled = []
        portal["GLib"].timeout_add.side_effect = lambda _ms, fn: scheduled.append(fn)

        # Successful async recording: ticks until duration, sends EOS, finishes on bus EOS.
        rec, src, _out, bus, handlers = self._make_record_pipeline(b"\x1a\x45\xdf\xa3ok")
        done, fail = Mock(), Mock()
        with patch.object(portal["Gst"], "parse_launch", return_value=rec), patch.object(
            portal["Gst"].ElementFactory, "find", return_value=Mock()
        ):
            d.after_record({"seconds": 2}, done, fail)
        self.assertIs(d.rec_pipeline, rec)
        self.assertEqual(len(scheduled), 1)
        self.now += 2.1
        tick_fn = scheduled.pop(0)
        self.assertFalse(tick_fn())
        src.emit.assert_any_call("end-of-stream")
        handlers["message::eos"](bus, Mock())
        done.assert_called_once_with({"format": "video/webm"}, b"\x1a\x45\xdf\xa3ok")
        fail.assert_not_called()
        self.assertIsNone(d.rec_pipeline)
        rec.set_state.assert_any_call(portal["Gst"].State.NULL)

        # Cancel mid-recording fails cleanly and releases rec_pipeline.
        scheduled.clear()
        rec2, _src2, _out2, _bus2, _h2 = self._make_record_pipeline()
        done2, fail2 = Mock(), Mock()
        with patch.object(portal["Gst"], "parse_launch", return_value=rec2), patch.object(
            portal["Gst"].ElementFactory, "find", return_value=Mock()
        ):
            d.after_record({"seconds": 5}, done2, fail2)
        d.cancel({})
        fail2.assert_called_once_with("Recording stopped.")
        done2.assert_not_called()
        self.assertIsNone(d.rec_pipeline)
        rec2.set_state.assert_any_call(portal["Gst"].State.NULL)

        # GStreamer bus ERROR fails cleanly and cleans up.
        scheduled.clear()
        rec3, _src3, _out3, bus3, handlers3 = self._make_record_pipeline()
        done3, fail3 = Mock(), Mock()
        with patch.object(portal["Gst"], "parse_launch", return_value=rec3), patch.object(
            portal["Gst"].ElementFactory, "find", return_value=Mock()
        ):
            d.after_record({"seconds": 2}, done3, fail3)
        handlers3["message::error"](bus3, Mock())
        fail3.assert_called_once_with("Recording failed.")
        done3.assert_not_called()
        self.assertIsNone(d.rec_pipeline)

        # EOS timeout fails closed instead of emitting partial bytes.
        scheduled.clear()
        rec4, _src4, _out4, _bus4, _h4 = self._make_record_pipeline(b"\x1a\x45partial")
        done4, fail4 = Mock(), Mock()
        with patch.object(portal["Gst"], "parse_launch", return_value=rec4), patch.object(
            portal["Gst"].ElementFactory, "find", return_value=Mock()
        ):
            d.after_record({"seconds": 1}, done4, fail4)
        self.now += 1.5
        scheduled.pop(0)()
        eos_timeout_fn = scheduled.pop(0)
        eos_timeout_fn()
        fail4.assert_called_once_with("Recording timed out.")
        done4.assert_not_called()
        self.assertIsNone(d.rec_pipeline)

        # Display resize mid-recording aborts cleanly.
        scheduled.clear()
        rec5, _src5, _out5, _bus5, _h5 = self._make_record_pipeline()
        done5, fail5 = Mock(), Mock()
        with patch.object(portal["Gst"], "parse_launch", return_value=rec5), patch.object(
            portal["Gst"].ElementFactory, "find", return_value=Mock()
        ):
            d.after_record({"seconds": 2}, done5, fail5)
        self._setup_frame_sample(4, 2)
        self.assertFalse(scheduled.pop(0)())
        fail5.assert_called_once_with("Display size changed during recording.")
        done5.assert_not_called()
        self.assertIsNone(d.rec_pipeline)

        # PLAYING failure and push-buffer failure both fail cleanly.
        self._setup_frame_sample(2, 1)
        rec6, _src6, _out6, _bus6, _h6 = self._make_record_pipeline()
        rec6.set_state.return_value = portal["Gst"].StateChangeReturn.FAILURE
        done6, fail6 = Mock(), Mock()
        with patch.object(portal["Gst"], "parse_launch", return_value=rec6), patch.object(
            portal["Gst"].ElementFactory, "find", return_value=Mock()
        ):
            d.after_record({"seconds": 2}, done6, fail6)
        fail6.assert_called_once_with("Could not start recording pipeline.")
        self.assertIsNone(d.rec_pipeline)

        rec7, src7, _out7, _bus7, _h7 = self._make_record_pipeline()
        src7.emit.return_value = portal["Gst"].FlowReturn.ERROR
        done7, fail7 = Mock(), Mock()
        with patch.object(portal["Gst"], "parse_launch", return_value=rec7), patch.object(
            portal["Gst"].ElementFactory, "find", return_value=Mock()
        ):
            d.after_record({"seconds": 2}, done7, fail7)
        fail7.assert_called_once_with("Recording pipeline rejected frame.")
        self.assertIsNone(d.rec_pipeline)

        # finish() cleans up an active recording when stopping=True.
        scheduled.clear()
        rec8, _src8, _out8, _bus8, _h8 = self._make_record_pipeline()
        done8, fail8 = Mock(), Mock()
        with patch.object(portal["Gst"], "parse_launch", return_value=rec8), patch.object(
            portal["Gst"].ElementFactory, "find", return_value=Mock()
        ):
            d.after_record({"seconds": 5}, done8, fail8)
        d.stopping = True
        d.finish()
        self.assertIsNone(d.rec_pipeline)
        rec8.set_state.assert_any_call(portal["Gst"].State.NULL)
        done8.assert_not_called()
        fail8.assert_not_called()


class FrameTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.desktop = portal["Desktop"](Mock(), Mock())
        self.desktop.origin = (0, 0)
        self.desktop.size = (2, 1)
        self.desktop.cursor = (1, 0)

    def push(self, pixels, meta=None):
        sample = Mock()
        caps = sample.get_caps().get_structure()
        caps.get_value.side_effect = {"width": 2, "height": 1}.get
        data = sample.get_buffer()
        data.get_size.return_value = len(pixels)
        data.extract_dup.return_value = pixels
        portal["GstVideo"].buffer_get_video_region_of_interest_meta_id.return_value = meta
        self.desktop.update(sample, 3)

    def test_cursor_only_update_preserves_pixels(self):
        self.push(b"")
        self.assertIsNone(self.desktop.sample)
        self.push(b"abcdefgh")
        self.push(b"", Mock(x=1, y=0))
        self.assertEqual(self.desktop.observed, 3)
        self.assertEqual(self.desktop.cursor, (1, 0))
        self.assertEqual(self.desktop.frame({})[1], b"abcdefgh")
        self.push(b"12345678")
        self.assertEqual(self.desktop.frame({})[1], b"12345678")

    def test_incomplete_frame_is_rejected(self):
        self.push(b"abc")
        with self.assertRaises(RuntimeError):
            self.desktop.frame({})


class PointerCase(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "GNOME"}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.desktop = d = portal["Desktop"](Mock(), Mock())
        d.origin, d.size = (0, 0), (800, 600)
        self.pixels = d.size
        d.node = 1
        d.notify = Mock()
        self.done, self.fail = Mock(), Mock()
        self.request = dict(x=320, y=100, button="left", count=1)
        self.time = 2
        clock = patch("time.monotonic", side_effect=lambda: self.time)
        clock.start()
        self.addCleanup(clock.stop)
        portal["GLib"].timeout_add.reset_mock()

    def frame(self, point, received):
        self.time = max(self.time, received)
        sample = Mock()
        sample.get_caps().get_structure().get_value.side_effect = {
            "width": self.pixels[0],
            "height": self.pixels[1],
        }.get
        meta = Mock(x=point[0], y=point[1]) if point else None
        portal["GstVideo"].buffer_get_video_region_of_interest_meta_id.return_value = meta
        self.desktop.update(sample, received)

    def move(self):
        self.desktop.after_move(self.request, self.done, self.fail)
        return portal["GLib"].timeout_add.call_args.args[1]


class InitialPointerTest(PointerCase):
    def test_stream_without_cursor_metadata_cannot_authorize_a_click(self):
        self.frame(None, 1.9)
        check = self.move()
        self.frame(None, 2.1)
        self.time = 2.4
        self.assertFalse(check())
        self.fail.assert_called_once()
        self.done.assert_not_called()
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.desktop.notify.assert_called_once_with(
            "NotifyPointerMotionAbsolute", "(oa{sv}udd)", 1, 320.0, 100.0
        )

    def test_click_at_current_position_needs_no_prior_move(self):
        self.frame((320, 100), 1.9)
        self.desktop.click(self.request)
        self.assertEqual(self.desktop.notify.call_count, 2)


class PointerTest(PointerCase):
    def setUp(self):
        super().setUp()
        self.sample(320, 1)
        self.check = self.move()
        self.desktop.notify.assert_called_once_with(
            "NotifyPointerMotionAbsolute", "(oa{sv}udd)", 1, 320.0, 100.0
        )
        self.desktop.notify.reset_mock()

    def sample(self, x, when):
        self.frame(None if x is None else (x, 100), when)

    def test_delayed(self):
        self.sample(320, 1.99)
        self.assertTrue(self.check())
        self.done.assert_not_called()
        self.sample(320, 2.1)
        self.assertFalse(self.check())
        self.done.assert_called_once()
        self.desktop.click(self.request)
        self.assertEqual(self.desktop.notify.call_count, 2)

    def test_no_metadata(self):
        self.sample(None, 2.1)
        self.time = 2.4
        self.assertFalse(self.check())
        self.fail.assert_called_once()
        self.done.assert_not_called()
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.desktop.notify.assert_not_called()

    def test_moved_after_confirmation(self):
        self.sample(320, 2.1)
        self.assertFalse(self.check())
        self.sample(321, 2.2)
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.desktop.notify.assert_not_called()

    def test_cursor_leaves_the_shared_display_after_confirmation(self):
        self.sample(320, 2.1)
        self.assertFalse(self.check())
        self.sample(None, 2.2)
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.desktop.notify.assert_not_called()

    def test_timeout_cannot_be_reversed_by_a_late_matching_frame(self):
        self.time = 2.4
        self.assertFalse(self.check())
        self.fail.assert_called_once()
        self.sample(320, 2.4)
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.desktop.notify.assert_not_called()

    def test_superseded_timer_cannot_approve_a_new_move_to_the_same_point(self):
        check = self.move()
        self.sample(320, 2.1)
        self.assertFalse(self.check())
        self.fail.assert_called_once()
        self.done.assert_not_called()
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.assertFalse(check())
        self.done.assert_called_once()

    def test_stopped(self):
        self.desktop.stopping = True
        self.sample(320, 2.1)
        self.assertFalse(self.check())
        self.done.assert_not_called()
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.desktop.notify.assert_not_called()


class ScaledPointerTest(PointerCase):
    def setUp(self):
        super().setUp()
        self.desktop.size = (1648, 1030)
        self.pixels = (2884, 1802)
        self.request.update(x=710, y=460)

    def test_fractional_scale_uses_logical_delta_and_waits_for_cursor(self):
        # GNOME 46 interprets an absolute (710, 460) as stream pixels,
        # which would put the pointer at logical (406, 263).
        self.frame((1442, 901), 1.9)
        check = self.move()
        d = self.desktop
        d.notify.assert_called_once_with(
            "NotifyPointerMotion", "(oa{sv}dd)", -114.0, -55.0
        )
        self.frame((1243, 805), 1.99)
        self.assertTrue(check())
        with self.assertRaises(RuntimeError):
            d.click(self.request)
        self.frame((1243, 805), 2.1)
        self.assertFalse(check())
        self.done.assert_called_once()
        d.click(self.request)
        self.assertEqual(d.notify.call_count, 3)

    def test_scaled_secondary_screen_uses_the_fractional_cursor(self):
        d = self.desktop
        d.origin, d.size = (-1440, -100), (1440, 960)
        self.pixels = (2880, 1920)
        self.frame((201, 401), 1.9)
        self.request.update(x=-1, y=859)
        check = self.move()
        d.notify.assert_called_once_with(
            "NotifyPointerMotion", "(oa{sv}dd)", 1338.5, 758.5
        )
        self.frame((2878, 1918), 2.1)
        self.assertFalse(check())
        self.done.assert_called_once()

    def test_no_relative_move_from_unknown_old_or_outside_cursor(self):
        for point, received in [((35, 40), 1), (None, 1.8), ((2884, 0), 1.9)]:
            with self.subTest(point=point):
                self.frame(point, received)
                self.desktop.after_move(self.request, self.done, self.fail)
                self.fail.assert_called_once()
                self.fail.reset_mock()
                self.done.assert_not_called()
                self.desktop.notify.assert_not_called()

    def test_old_matching_frame_cannot_reverse_a_move_away(self):
        self.frame((1442, 901), 1.9)
        check = self.move()
        self.frame((1243, 805), 2.1)
        self.assertFalse(check())
        self.frame((1300, 820), 2.2)
        self.frame((1243, 805), 2.15)
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.assertEqual(self.desktop.notify.call_count, 1)

    def test_no_move_outside_the_shared_monitor(self):
        self.frame((1442, 901), 1.9)
        for x, y in [(-1, 0), (1648, 1), (0, -1), (1, 1030)]:
            self.request.update(x=x, y=y)
            self.desktop.after_move(self.request, self.done, self.fail)
            self.fail.assert_called_once()
            self.fail.reset_mock()
        self.desktop.notify.assert_not_called()

    def test_rounded_cursor_must_still_be_inside_the_shared_monitor(self):
        self.desktop.size = (1440, 960)
        self.pixels = (2880, 1920)
        self.frame((2879, 480), 1.9)
        self.request.update(x=1440, y=240)
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.desktop.notify.assert_not_called()

    def test_off_target_and_stop_prevent_input(self):
        self.frame((1442, 901), 1.9)
        check = self.move()
        self.frame((710, 460), 2.1)
        self.time = 2.4
        self.assertFalse(check())
        self.fail.assert_called_once()
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.desktop.stopping = True
        self.frame((1243, 805), 2.5)
        self.desktop.after_move(self.request, self.done, self.fail)
        with self.assertRaises(RuntimeError):
            self.desktop.click(self.request)
        self.assertEqual(self.desktop.notify.call_count, 1)
        self.done.assert_not_called()


if __name__ == "__main__":
    unittest.main()
