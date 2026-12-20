const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { spawnSync } = require("node:child_process");
const path = require("node:path");
const {
  gnome,
  isGnomeWayland,
  isPlasmaWayland,
  isPortalWayland,
  portalDisplay,
  portalSingleDisplay,
  portalWorkspace,
  portalSource,
} = require("../app/gnome");
const { linux } = require("../app/linux");
const { permissions } = require("../app/permissions");

// A stand-in for gnome-portal.py. It answers each request with reply().
function helper(reply) {
  const started = [];
  const sent = [];
  const spawn = (file, args, options) => {
    const child = new EventEmitter();
    started.push({ file, args, options, child });
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();
    child.stdin = Object.assign(new EventEmitter(), {
      write(line) {
        const message = JSON.parse(line);
        sent.push(message);
        queueMicrotask(() => {
          if (message.op === "start" && !reply.start) {
            child.say({ event: "token", token: "next" });
            child.say({
              id: message.id,
              monitor: { x: 0, y: 0, width: 800, height: 600 },
            });
          } else (reply[message.op] || child.ack)(message, child);
        });
      },
      // Like the real helper, close the session and then exit.
      end() {
        child.ended = true;
        if (!reply.stuck) setImmediate(() => child.emit("close"));
      },
    });
    child.kill = (signal = "SIGTERM") => {
      child.killed = signal;
      setImmediate(() => child.emit("close"));
    };
    child.say = (message, bytes = Buffer.alloc(0)) =>
      child.stdout.emit(
        "data",
        Buffer.concat([Buffer.from(JSON.stringify(message) + "\n"), bytes]),
      );
    child.ack = ({ id }) => child.say({ id });
    if (reply.boot) reply.boot(child);
    else queueMicrotask(() => child.say({ event: "ready" }));
    return child;
  };
  return { spawn, started, sent };
}

test("use the portal on GNOME and KDE Plasma Wayland only", () => {
  const wayland = { WAYLAND_DISPLAY: "wayland-0" };
  assert(isGnomeWayland({ ...wayland, XDG_CURRENT_DESKTOP: "ubuntu:GNOME" }));
  assert(!isGnomeWayland({ ...wayland, XDG_CURRENT_DESKTOP: "KDE" }));
  assert(!isGnomeWayland({ XDG_CURRENT_DESKTOP: "GNOME" }));
  assert(
    !isGnomeWayland({
      ...wayland,
      XDG_CURRENT_DESKTOP: "GNOME",
      HYPRLAND_INSTANCE_SIGNATURE: "x",
    }),
  );
  assert(linux({ ...wayland, XDG_CURRENT_DESKTOP: "GNOME" }).gnome);
  assert(isPlasmaWayland({ ...wayland, XDG_CURRENT_DESKTOP: "KDE" }));
  assert(isPortalWayland({ ...wayland, XDG_CURRENT_DESKTOP: "KDE" }));
  assert(!isPlasmaWayland({ XDG_CURRENT_DESKTOP: "KDE" }));
  assert(
    !isPlasmaWayland({
      ...wayland,
      XDG_CURRENT_DESKTOP: "KDE",
      HYPRLAND_INSTANCE_SIGNATURE: "x",
    }),
  );
  const plasma = linux({ ...wayland, XDG_CURRENT_DESKTOP: "KDE" });
  assert(plasma.gnome && plasma.plasma);
  assert.equal(plasma.windowTypes, undefined);
});

test("only GNOME uses a movable utility bar and a toolbar overlay", () => {
  const env = { WAYLAND_DISPLAY: "wayland-0", XDG_CURRENT_DESKTOP: "GNOME" };
  assert.deepEqual(linux(env).windowTypes, {
    bar: "utility",
    overlay: "toolbar",
  });
  assert.equal(linux({ XDG_CURRENT_DESKTOP: "GNOME" }).windowTypes, undefined);
  assert.equal(
    linux({ ...env, HYPRLAND_INSTANCE_SIGNATURE: "x" }).windowTypes,
    undefined,
  );
});

test("recording on the secondary display never guesses a source", () => {
  const screens = [0, 1920].map((x, i) => ({
    id: i + 1,
    bounds: { x, y: 0, width: 1920, height: 1080 },
  }));
  const sources = [{ display_id: "1" }, { display_id: "2" }];
  const selected = { ...screens[1].bounds, positioned: true };
  assert.equal(portalDisplay(screens, selected), screens[1]);
  assert.equal(portalSource(sources, screens, selected), sources[1]);
  assert.equal(portalSource([sources[0]], screens, selected), null);
  assert.equal(portalSource([{ display_id: "" }], screens, selected), null);
  assert.equal(portalSource(sources, [screens[0]], selected), null);
  assert.equal(portalSource(sources, [...screens, screens[1]], selected), null);
  assert.equal(
    portalSource(sources, screens, { ...selected, positioned: false }),
    null,
  );
  assert.equal(portalSource(sources, screens, null), null);
});

test("single-display KDE Plasma matches exact, scaled, and unpositioned streams only", () => {
  const scaled = [
    {
      id: 1,
      scaleFactor: 1.5,
      bounds: { x: 0, y: 0, width: 1280, height: 720 },
    },
  ];
  const physical = [
    {
      id: 1,
      scaleFactor: 1,
      bounds: { x: 0, y: 0, width: 1920, height: 1080 },
    },
  ];
  const dual = [
    {
      id: 1,
      scaleFactor: 1,
      bounds: { x: 0, y: 0, width: 1920, height: 1080 },
    },
    {
      id: 2,
      scaleFactor: 1,
      bounds: { x: 1920, y: 0, width: 1920, height: 1080 },
    },
  ];
  assert.equal(
    portalSingleDisplay(scaled, {
      x: 0,
      y: 0,
      width: 1280,
      height: 720,
      positioned: true,
    }),
    scaled[0],
  );
  assert.equal(
    portalSingleDisplay(scaled, {
      x: 0,
      y: 0,
      width: 1280,
      height: 720,
      positioned: false,
    }),
    scaled[0],
  );
  // XWayland reports physical 1920x1080 while KWin portal reports logical 1280x720 at 1.5x.
  assert.equal(
    portalSingleDisplay(physical, {
      x: 0,
      y: 0,
      width: 1280,
      height: 720,
      positioned: false,
    }),
    physical[0],
  );
  // Wrong aspect ratio, absurdly small crop, or multi-display fallback must reject.
  assert.equal(
    portalSingleDisplay(physical, {
      x: 0,
      y: 0,
      width: 1280,
      height: 1024,
      positioned: false,
    }),
    null,
  );
  assert.equal(
    portalSingleDisplay(physical, {
      x: 0,
      y: 0,
      width: 160,
      height: 90,
      positioned: false,
    }),
    null,
  );
  assert.equal(
    portalSingleDisplay(dual, {
      x: 0,
      y: 0,
      width: 1920,
      height: 1080,
      positioned: false,
    }),
    null,
  );
});

test("KDE Plasma workspace matching handles scaled single displays and multi-monitor unions without guessing", () => {
  const scaledSingle = [
    {
      id: 1,
      bounds: { x: 0, y: 0, width: 1920, height: 1080 },
      workArea: { x: 0, y: 0, width: 1920, height: 1040 },
      scaleFactor: 1,
    },
  ];
  assert.equal(
    portalWorkspace(scaledSingle, {
      positioned: true,
      x: 0,
      y: 0,
      width: 1280,
      height: 720,
    }),
    scaledSingle[0],
  );
  // Reject mismatched aspect ratio on single monitor.
  assert.equal(
    portalWorkspace(scaledSingle, {
      positioned: true,
      x: 0,
      y: 0,
      width: 800,
      height: 800,
    }),
    null,
  );
  // Dual-monitor Plasma combined workspace (positioned=false).
  const dual = [
    {
      id: 1,
      bounds: { x: 0, y: 0, width: 1920, height: 1080 },
      workArea: { x: 0, y: 0, width: 1920, height: 1040 },
      scaleFactor: 1,
    },
    {
      id: 2,
      bounds: { x: 1920, y: 0, width: 1920, height: 1080 },
      workArea: { x: 1920, y: 0, width: 1920, height: 1080 },
      scaleFactor: 1,
    },
  ];
  const combined = portalWorkspace(
    dual,
    { positioned: false, x: 0, y: 0, width: 3840, height: 1080 },
    dual[0],
  );
  assert(combined && combined.workspace);
  assert.deepEqual(combined.bounds, { x: 0, y: 0, width: 3840, height: 1080 });
  assert.deepEqual(combined.workArea, dual[0].workArea);
  // Uniformly scaled 2x dual workspace (1920x540 for 3840x1080).
  const scaledCombined = portalWorkspace(
    dual,
    { positioned: false, x: 0, y: 0, width: 1920, height: 540 },
    dual[0],
  );
  assert(scaledCombined && scaledCombined.workspace);
  // Mixed-DPI horizontal workspace (1280x720 @ 1.5x + 1920x1080 @ 1.0x = 3200x1080).
  const mixedCombined = portalWorkspace(
    dual,
    { positioned: false, x: 0, y: 0, width: 3200, height: 1080 },
    dual[0],
  );
  assert(mixedCombined && mixedCombined.workspace);
  // Reject a single-display stream (1920x1080) or unrelated crop (800x600) on a dual setup.
  assert.equal(
    portalWorkspace(
      dual,
      { positioned: false, x: 0, y: 0, width: 1920, height: 1080 },
      dual[0],
    ),
    null,
  );
  assert.equal(
    portalWorkspace(
      dual,
      { positioned: false, x: 0, y: 0, width: 800, height: 600 },
      dual[0],
    ),
    null,
  );
  // Reject an impossible workspace bigger than all displays combined.
  assert.equal(
    portalWorkspace(
      dual,
      { positioned: false, x: 0, y: 0, width: 9999, height: 1080 },
      dual[0],
    ),
    null,
  );
});

test("KDE Plasma maps system apps to KDE equivalents", async () => {
  const { linux, plasmaApps } = require("../app/linux");
  assert.deepEqual(plasmaApps.calculator, ["kcalc"]);
  assert.deepEqual(plasmaApps.calendar, ["merkuro-calendar"]);
  assert.deepEqual(plasmaApps.settings, ["systemsettings"]);
  assert.deepEqual(plasmaApps.textedit, ["kwrite"]);
  assert.deepEqual(plasmaApps.notepad, ["kwrite"]);
  const plasma = linux({
    WAYLAND_DISPLAY: "wayland-0",
    XDG_CURRENT_DESKTOP: "KDE",
  });
  const prevPath = process.env.PATH;
  process.env.PATH = "";
  try {
    await assert.rejects(
      plasma.launch("settings"),
      /Could not open systemsettings\./,
    );
    await assert.rejects(
      async () => plasma.launch("nonexistent-app"),
      /Unknown Linux application/,
    );
  } finally {
    process.env.PATH = prevPath;
  }
});

test("KDE Plasma PipeWire recording transfers WebM bytes, supports cancel, and rejects invalid payloads", async (t) => {
  const webm = Buffer.from([0x1a, 0x45, 0xdf, 0xa3, 0x01, 0x02]);
  const fake = helper({
    record({ id }, child) {
      child.say({ id, format: "video/webm", bytes: webm.length }, webm);
    },
  });
  const driver = gnome({ spawn: fake.spawn, plasma: true });
  t.after(() => driver.close());
  await driver.open();
  const data = await driver.record(5);
  assert.deepEqual(data, webm);
  assert.deepEqual(fake.sent.at(-1), { id: 2, op: "record", seconds: 5 });

  // Cancel sends an explicit cancel op to abort an in-flight recording.
  driver.cancel();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(fake.sent.at(-1).op, "cancel");

  // Invalid WebM payloads (zero bytes, oversized, unknown format) fail closed.
  for (const bad of [
    { format: "video/webm", bytes: 0 },
    { format: "video/webm", bytes: 256 * 1024 * 1024 + 1 },
    { format: "video/mp4", bytes: 4 },
  ]) {
    const badFake = helper({
      record({ id }, child) {
        child.say({ id, ...bad });
      },
    });
    const d = gnome({ spawn: badFake.spawn, plasma: true });
    await d.open();
    await assert.rejects(d.record(2), /Invalid KDE Plasma screen frame/);
    d.close();
  }

  // Closing mid-recording rejects the pending record promise cleanly.
  const slowFake = helper({
    record() {},
  });
  const slow = gnome({ spawn: slowFake.spawn, plasma: true });
  await slow.open();
  const pending = slow.record(5);
  slow.close();
  await assert.rejects(pending, /KDE Plasma screen sharing ended/);
});

test("the portal checks pointer positions and keyboard layouts before input", (t) => {
  const result = spawnSync(
    process.platform === "win32" ? "python" : "python3",
    ["-I", "-B", path.join(__dirname, "gnome-pointer.py")],
    { timeout: 10000 },
  );
  if (result.error?.code === "ENOENT") return t.skip("Python 3 is unavailable");
  assert.equal(result.status, 0, String(result.stderr));
});

test("an unknown GNOME layout pauses typing before a paste is offered", async (t) => {
  const fake = helper({
    typable: ({ id }, child) =>
      child.say({ id, error: "Unknown keyboard layout" }),
  });
  const driver = gnome({ spawn: fake.spawn });
  t.after(() => driver.close());
  await driver.open();
  await assert.rejects(driver.typable("a"), {
    message: "Paused · GNOME couldn’t confirm your keyboard layout.",
  });
  assert.deepEqual(
    fake.sent.map(({ op }) => op),
    ["start", "typable"],
  );
});

test("share once, remember the permission and reuse the session", async () => {
  const fake = helper({});
  const driver = gnome({ spawn: fake.spawn });
  await assert.rejects(driver.move({ x: 1, y: 2 }), /sharing ended/);
  assert.equal(fake.started.length, 0, "only open() may start sharing");
  const saved = [];
  driver.portal.token = { load: () => "old", save: (t) => saved.push(t) };
  await Promise.all([driver.open(), driver.open()]);
  await Promise.all([driver.move({ x: 1, y: 2 }), driver.scroll(-250)]);
  assert.equal(fake.started.length, 1);
  assert.deepEqual(saved, ["next"]);
  assert.deepEqual(
    fake.sent.map(({ id, ...rest }) => rest),
    [
      { op: "start", token: "old" },
      { op: "move", x: 1, y: 2 },
      { op: "scroll", steps: -3 },
    ],
  );
  await assert.rejects(driver.move({ x: 1.5, y: 2 }), /coordinates/);
  driver.close();
  assert(fake.started[0].child.ended);
});

test("the GNOME helper only inherits desktop settings and a failed token save is recoverable", async (t) => {
  const key = "OPENAI_API_KEY";
  const previous = process.env[key];
  t.after(() => {
    if (previous == null) delete process.env[key];
    else process.env[key] = previous;
  });
  process.env[key] = "sample-provider-key";
  const fake = helper({});
  const driver = gnome({ spawn: fake.spawn });
  t.after(() => driver.close());
  driver.portal.token.save = () => {
    throw Error("Read-only settings directory");
  };
  await driver.open();
  const { env } = fake.started[0].options;
  assert.equal(env[key], undefined);
  assert.equal(env.HOME, process.env.HOME);
  assert.equal(env.LD_PRELOAD, undefined);
  assert(driver.ready());
});

test("approving an action clears the review click without pausing for new input", async () => {
  const fake = helper({});
  const driver = gnome({ spawn: fake.spawn });
  await driver.open();
  await driver.release();
  await driver.reviewed();
  assert.deepEqual(
    fake.sent.slice(1).map(({ id, ...rest }) => rest),
    [{ op: "settle" }, { op: "settle", reviewed: true }],
  );
  driver.close();
  await assert.rejects(driver.reviewed(), /sharing ended/);
  assert.equal(fake.started.length, 1);
});

test("invalid portal responses stop sharing and reject pending frames", async () => {
  for (const raw of ["bad json", "null", '{"width":2,"height":1,"bytes":7}']) {
    const fake = helper({
      frame(_, child) {
        child.stdout.emit("data", Buffer.from(raw + "\n"));
      },
    });
    const driver = gnome({ spawn: fake.spawn });
    await driver.open();
    await assert.rejects(driver.screenshot(), /Invalid GNOME/);
    assert(fake.started[0].child.ended);
    assert(!driver.ready());
    await assert.rejects(driver.cursor(), /sharing ended/);
  }
});

test("read a frame split across chunks, with a reply right behind it", async () => {
  const pixels = Buffer.from([10, 1, 2, 3, 10, 5, 6, 7]);
  const fake = helper({
    frame({ id }, child) {
      const all = Buffer.concat([
        Buffer.from(JSON.stringify({ id, width: 2, height: 1, bytes: 8 })),
        Buffer.from("\n"),
        pixels,
        Buffer.from(JSON.stringify({ id: id + 1, x: 4, y: 5, active: true })),
        Buffer.from("\n"),
      ]);
      for (let i = 0; i < all.length; i += 5)
        child.stdout.emit("data", all.subarray(i, i + 5));
    },
    pointer() {},
  });
  const driver = gnome({ spawn: fake.spawn });
  await driver.open();
  const [shot, point] = await Promise.all([
    driver.screenshot(),
    driver.cursor(),
  ]);
  assert.deepEqual(shot.image, pixels);
  assert.equal(shot.width, 2);
  assert.deepEqual(point, { x: 4, y: 5 });
  assert.equal(driver.typing(), true);
  driver.close();
  assert.equal(driver.typing(), false);
});

test("a declined request or a stopped share fails clearly and can be retried", async () => {
  let allow = false;
  const fake = helper({
    start({ id }, child) {
      if (allow) child.say({ id, monitor: {} });
      else child.say({ id, error: "Screen sharing was declined." });
    },
    click() {},
  });
  const driver = gnome({ spawn: fake.spawn });
  await assert.rejects(driver.open(), /declined/);
  allow = true;
  await driver.open();
  const click = driver.click({}, "left", 1);
  await new Promise(setImmediate);
  // The person pressed GNOME's own stop button.
  fake.started[1].child.say({ event: "closed" });
  await assert.rejects(click, /sharing ended/);
  await driver.open();
  assert.equal(fake.started.length, 3);
  driver.close();
});

test("missing system packages name what to install", async () => {
  const fake = helper({
    boot: (child) =>
      setImmediate(() => {
        child.stderr.emit(
          "data",
          "ValueError: Namespace GstVideo not available",
        );
        child.emit("close");
      }),
  });
  await assert.rejects(
    gnome({ spawn: fake.spawn }).open(),
    /Install python3-gi/,
  );
});

test("stop sharing after a quiet period, even if only the permission was tested", async () => {
  const fake = helper({});
  const driver = gnome({ spawn: fake.spawn, silent: 10 });
  const quiet = () => new Promise((resolve) => setTimeout(resolve, 60));
  await driver.open();
  await quiet();
  assert(fake.started[0].child.ended);
  // A voice session that is still listening can pick up where it left off.
  await driver.press(["ctrl", "enter", "a"]);
  assert.deepEqual(fake.sent.at(-1).keys, [0xffe3, 0xff0d, "a"]);
  await quiet();
  assert.equal(fake.started.length, 2);
  assert(fake.started[1].child.ended);
});

test("Stop ends sharing and late work can't bring it back", async () => {
  const fake = helper({});
  const driver = gnome({ spawn: fake.spawn });
  await driver.open();
  assert(driver.ready());
  driver.close();
  assert(fake.started[0].child.ended);
  assert(!driver.ready());
  for (const late of [
    () => driver.cursor(),
    () => driver.monitor(),
    () => driver.screenshot(),
    () => driver.move({ x: 1, y: 1 }),
    () => driver.click({}, "left", 1),
    () => driver.type("late"),
    () => driver.release(),
  ])
    await assert.rejects(late(), /sharing ended/);
  assert.equal(fake.started.length, 1);
  // The next command starts a fresh session.
  await driver.open();
  await driver.move({ x: 1, y: 1 });
  assert.equal(fake.started.length, 2);
  driver.close();
});

test("Stop before the helper reaches GNOME just ends it", async () => {
  const fake = helper({ boot() {} });
  const driver = gnome({ spawn: fake.spawn });
  const rejected = assert.rejects(driver.open(), /sharing ended/);
  await new Promise(setImmediate);
  const { child } = fake.started[0];
  driver.close();
  assert.equal(child.killed, "SIGTERM");
  child.say({ event: "ready" });
  await rejected;
  assert.deepEqual(fake.sent, []);
});

test("Stop while GNOME is opening ignores the late approval", async () => {
  const pending = [];
  const fake = helper({
    start: ({ id, token }, child) => pending.push({ id, token, child }),
  });
  const driver = gnome({ spawn: fake.spawn });
  let token = "first";
  driver.portal.token = { load: () => token, save: (next) => (token = next) };
  const rejected = assert.rejects(driver.open(), /sharing ended/);
  await new Promise(setImmediate);
  driver.close();
  assert(fake.started[0].child.ended);
  assert.equal(fake.started[0].child.killed, undefined);
  // A new command can arrive before the stopped helper has finished.
  const second = driver.open();
  await rejected;
  const { id, child } = pending[0];
  child.say({ event: "token", token: "second" });
  child.say({ id, monitor: { width: 1 } });
  child.say({ event: "closed" });
  assert(!driver.ready(), "the late approval belongs to a stopped session");
  assert.equal(fake.started.length, 1);
  while (!pending[1]) await new Promise(setImmediate);
  // GNOME had already used up the first token. Asking with it would prompt.
  assert.equal(pending[1].token, "second");
  pending[1].child.say({ id: pending[1].id, monitor: { width: 2 } });
  await second;
  assert.deepEqual(await driver.monitor(), { width: 2 });
  assert.equal(fake.started.length, 2);
  assert(!fake.started[1].child.ended);
  driver.close();
});

test("Stop cancels a session that is waiting for the last one to end", async () => {
  const fake = helper({});
  const driver = gnome({ spawn: fake.spawn });
  await driver.open();
  driver.close();
  const rejected = assert.rejects(driver.open(), /sharing ended/);
  driver.close();
  await rejected;
  await new Promise(setImmediate);
  assert.equal(fake.started.length, 1);
});

test("a helper that ignores Stop is killed", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const fake = helper({ stuck: true });
  const driver = gnome({ spawn: fake.spawn });
  await driver.open();
  driver.close();
  const { child } = fake.started[0];
  t.mock.timers.tick(2999);
  assert.equal(child.killed, undefined);
  t.mock.timers.tick(1);
  assert.equal(child.killed, "SIGKILL");
});

test("report sharing that ended elsewhere, but not our own Stop", async () => {
  const fake = helper({});
  const driver = gnome({ spawn: fake.spawn });
  const ended = [];
  driver.portal.ended = (message) => ended.push(message);
  await driver.open();
  driver.close();
  fake.started[0].child.emit("close");
  assert.deepEqual(ended, []);
  await driver.open();
  fake.started[1].child.say({ event: "closed" });
  fake.started[1].child.emit("close");
  assert.deepEqual(ended, ["GNOME screen sharing ended."]);
  await assert.rejects(driver.cursor(), /sharing ended/);
  assert.equal(fake.started.length, 2);
});

test("keep the reason when GNOME declines and disconnects at once", async () => {
  const fake = helper({
    start({ id }, child) {
      child.stdout.emit(
        "data",
        Buffer.from(
          JSON.stringify({ id, error: "Screen sharing was declined." }) +
            "\n" +
            JSON.stringify({ event: "closed" }) +
            "\n",
        ),
      );
    },
  });
  const driver = gnome({ spawn: fake.spawn });
  const ended = [];
  driver.portal.ended = (message) => ended.push(message);
  await assert.rejects(driver.open(), /declined/);
  assert.deepEqual(ended, ["Screen sharing was declined."]);
});

test("setup explains the GNOME and KDE Plasma permissions", () => {
  const state = (has, plasma = false) =>
    permissions("linux", {}, false, {}, () => has, true, plasma);
  assert.equal(state(true).input, "test");
  assert.match(state(true).detail, /Allow Remote Interaction/);
  assert.equal(state(false).input, "help");
  assert.equal(state(true, true).input, "test");
  assert.match(state(true, true).detail, /KDE Plasma/);
  assert.match(state(true, true).screenDetail, /KDE Plasma/);
});

test("KDE Plasma portal errors name KDE Plasma", async (t) => {
  const fake = helper({
    typable: ({ id }, child) =>
      child.say({ id, error: "Unknown keyboard layout" }),
  });
  const driver = gnome({ spawn: fake.spawn, plasma: true });
  t.after(() => driver.close());
  await assert.rejects(driver.cursor(), /KDE Plasma screen sharing ended/);
  await driver.open();
  await assert.rejects(driver.typable("a"), {
    message: "Paused · KDE Plasma couldn’t confirm your keyboard layout.",
  });
});

// These rules decide when Opensky hands control back.
test("tell the person's input apart from our own", (t) => {
  const code = `
import importlib.util, sys
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("portal", sys.argv[1])
portal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(portal)

def run(events, until=2.0):
    """Poll every 40 ms. Return when the person was first noticed."""
    a = portal.Activity()
    latest, now, queue = 0.0, 1.0, sorted(events)
    while now < until:
        while queue and queue[0][0] <= now:
            at, kind = queue.pop(0)
            if kind in ("settle", "reviewed"):
                a.settle(at, 0 if kind == "reviewed" else 0.3)
                continue
            if kind == "frame":
                a.pointer(at)
                continue
            latest = at
            if kind == "ours":
                a.sent = at
        a.update(now, now - latest)
        if a.active(now):
            return now
        now += 0.04
    return None

assert run([]) is None
assert run([(1.1, "ours"), (1.2, "ours")]) is None
assert 1.2 < run([(1.2, "key")]) < 1.4
assert 1.3 < run([(1.1, "ours"), (1.3, "key")]) < 1.5
assert run([(1.2, "mouse"), (1.23, "frame")]) is None
assert run([(1.1, "settle"), (1.15, "key")]) is None
assert run([(1.09, "key"), (1.1, "reviewed")]) is None
assert 1.15 < run([(1.1, "reviewed"), (1.15, "key")]) < 1.35
assert portal.layout_keys("us")["A"] == (65, 30)
assert portal.layout_keys("us")["$"] == (36, 5)
assert "€" not in portal.layout_keys("us")
assert portal.layout_keys("fr")["1"] == (49, 2)
assert "ß" in portal.layout_keys("de", "nodeadkeys")
assert "A" not in portal.layout_keys("ir") and "س" in portal.layout_keys("ir")
assert portal.layout_keys("") == {}
assert portal.layout_keys("zz_unknown") == {}
`;
  const file = path.join(__dirname, "../app/gnome-portal.py");
  const ready = spawnSync("/usr/bin/python3", [
    "-c",
    'import gi; gi.require_version("Gst", "1.0"); gi.require_version("GstVideo", "1.0"); from gi.repository import GstVideo; import ctypes; ctypes.CDLL("libxkbcommon.so.0")',
  ]);
  if (process.env.OPENSKY_TEST_XVFB === "1")
    assert.equal(
      ready.status,
      0,
      "The Linux VM must have the GNOME test libraries",
    );
  else if (ready.status !== 0) return t.skip("needs PyGObject and GStreamer");
  const result = spawnSync("/usr/bin/python3", ["-c", code, file]);
  assert.equal(result.status, 0, String(result.stderr));
});

// Real desktop schemas and XKB maps with a private, process-only input source.
// No GNOME portal or host settings are touched.
if (process.env.OPENSKY_TEST_XVFB === "1")
  test("GNOME reads active and ambiguous layouts from an in-memory settings store", () => {
    assert.equal(process.platform, "linux");
    const code = `
import runpy, sys
portal = runpy.run_path(sys.argv[1])
keyboard = portal["Keyboard"]()
assert keyboard.settings is not None
def set_sources(key, items):
    value = portal["GLib"].Variant("a(ss)", [("xkb", name) for name in items])
    assert keyboard.settings.set_value(key, value)
set_sources("sources", ["us"])
set_sources("mru-sources", [])
assert keyboard.text("aA") == [97, 65]
set_sources("sources", ["us", "de+nodeadkeys"])
try:
    keyboard.text("a")
except RuntimeError as error:
    assert str(error) == "Unknown keyboard layout"
else:
    raise AssertionError("typed despite ambiguous layouts")
set_sources("mru-sources", ["de+nodeadkeys", "us"])
assert keyboard.text("ß") == [0xDF]
set_sources("mru-sources", ["us", "de+nodeadkeys"])
assert keyboard.text("ß") is None
`;
    const file = path.join(__dirname, "../app/gnome-portal.py");
    const result = spawnSync(
      "/usr/bin/python3",
      ["-I", "-B", "-c", code, file],
      {
        env: { GSETTINGS_BACKEND: "memory", LANG: "C.UTF-8" },
        timeout: 10000,
      },
    );
    assert.equal(result.status, 0, String(result.stderr));
  });
