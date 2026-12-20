// GNOME Wayland only lets an app see the screen or send input through the
// desktop portal. One helper holds that session, so the person approves once.
const { spawn: start } = require("node:child_process");
const path = require("node:path");

const SILENT = 90000;
const ENDED = "GNOME screen sharing ended.";
const symbols = {
  enter: 0xff0d,
  tab: 0xff09,
  backspace: 0xff08,
  space: 0x20,
  escape: 0xff1b,
  delete: 0xffff,
  home: 0xff50,
  end: 0xff57,
  left: 0xff51,
  up: 0xff52,
  right: 0xff53,
  down: 0xff54,
  pageup: 0xff55,
  pagedown: 0xff56,
  ctrl: 0xffe3,
  primary: 0xffe3,
  shift: 0xffe1,
  alt: 0xffe9,
  meta: 0xffeb,
};

function isGnomeWayland(env) {
  return Boolean(
    env.WAYLAND_DISPLAY &&
    !env.HYPRLAND_INSTANCE_SIGNATURE &&
    (env.XDG_CURRENT_DESKTOP || "").split(":").includes("GNOME"),
  );
}

function isPlasmaWayland(env) {
  return Boolean(
    env.WAYLAND_DISPLAY &&
    !env.HYPRLAND_INSTANCE_SIGNATURE &&
    (env.XDG_CURRENT_DESKTOP || "").split(":").includes("KDE"),
  );
}

function isPortalWayland(env) {
  return isGnomeWayland(env) || isPlasmaWayland(env);
}

// Match the portal's logical monitor rectangle exactly. Electron can expose
// only one screen even if the user selected another in the system dialog.
function portalDisplay(displays, selected) {
  if (!selected || selected.positioned === false) return null;
  const matches = displays.filter(({ bounds }) =>
    ["x", "y", "width", "height"].every(
      (key) => Number.isFinite(selected[key]) && bounds[key] === selected[key],
    ),
  );
  return matches.length === 1 ? matches[0] : null;
}

// On a single KDE Plasma display, XWayland may report physical pixels while
// the portal reports logical coordinates (or omit position when only one
// output exists). Verify aspect ratio and bounds without guessing across
// multiple displays.
function portalSingleDisplay(displays, selected) {
  const exact = portalDisplay(displays, selected);
  if (exact) return exact;
  if (
    displays.length !== 1 ||
    !selected ||
    !Number.isFinite(selected.width) ||
    !Number.isFinite(selected.height) ||
    selected.width <= 0 ||
    selected.height <= 0
  )
    return null;
  const only = displays[0];
  const scale =
    Number.isFinite(only.scaleFactor) && only.scaleFactor > 0
      ? only.scaleFactor
      : 1;
  const { width: w, height: h } = only.bounds;
  const ratio = w / selected.width;
  if (
    (Math.abs(selected.width - w) <= 1 && Math.abs(selected.height - h) <= 1) ||
    (ratio >= 1 &&
      ratio <= 4 &&
      Math.abs(ratio - h / selected.height) < 0.05) ||
    (Math.abs(selected.width * scale - w) <= 2 &&
      Math.abs(selected.height * scale - h) <= 2)
  )
    return only;
  return null;
}

// On KDE Plasma, XWayland can report physical pixels for a scaled single
// monitor, and multi-monitor RemoteDesktop shares the combined workspace with
// positioned=false. Verify the exact single display or full display union
// without ever guessing a different screen.
function portalWorkspace(displays, selected, primary = displays[0]) {
  const single = portalSingleDisplay(displays, selected);
  if (single) return single;
  if (
    !selected ||
    displays.length <= 1 ||
    selected.positioned !== false ||
    !Number.isFinite(selected.width) ||
    !Number.isFinite(selected.height) ||
    selected.width <= 0 ||
    selected.height <= 0
  )
    return null;
  const minX = Math.min(...displays.map((d) => d.bounds.x));
  const minY = Math.min(...displays.map((d) => d.bounds.y));
  const maxX = Math.max(...displays.map((d) => d.bounds.x + d.bounds.width));
  const maxY = Math.max(...displays.map((d) => d.bounds.y + d.bounds.height));
  const unionW = maxX - minX;
  const unionH = maxY - minY;
  const exactUnion =
    Math.abs(selected.width - unionW) <= 2 &&
    Math.abs(selected.height - unionH) <= 2;
  const ratioW = unionW / selected.width;
  const ratioH = unionH / selected.height;
  // Uniformly scaled workspace union (e.g. 2x scaling on all monitors).
  const uniformScaledUnion =
    ratioW >= 1 &&
    ratioW <= 4 &&
    ratioH >= 1 &&
    ratioH <= 4 &&
    Math.abs(ratioW - ratioH) < 0.08;
  // Mixed-DPI horizontal or vertical union where XWayland reports physical
  // bounds and KWin reports logical workspace bounds larger than any one display.
  const maxSingleW = Math.max(...displays.map((d) => d.bounds.width));
  const maxSingleH = Math.max(...displays.map((d) => d.bounds.height));
  const mixedHorizontal =
    unionW > maxSingleW &&
    selected.width > maxSingleW &&
    selected.width <= unionW &&
    selected.height <= unionH &&
    selected.height >= unionH / 4;
  const mixedVertical =
    unionH > maxSingleH &&
    selected.height > maxSingleH &&
    selected.height <= unionH &&
    selected.width <= unionW &&
    selected.width >= unionW / 4;
  if (exactUnion || uniformScaledUnion || mixedHorizontal || mixedVertical) {
    const anchor = primary || displays[0];
    return {
      ...anchor,
      bounds: { x: minX, y: minY, width: unionW, height: unionH },
      workArea: anchor.workArea || anchor.bounds,
      workspace: true,
    };
  }
  return null;
}

function portalSource(sources, displays, selected) {
  const display = portalDisplay(displays, selected);
  if (!display || !Number.isSafeInteger(display.id) || display.id < 0)
    return null;
  const matches = sources.filter((s) => s.display_id === String(display.id));
  return matches.length === 1 ? matches[0] : null;
}

class Portal {
  constructor({ spawn = start, silent = SILENT, plasma = false } = {}) {
    this.spawn = spawn;
    this.silent = silent;
    this.plasma = Boolean(plasma);
    this.desktop = this.plasma ? "KDE Plasma" : "GNOME";
    this.endedMessage = this.plasma
      ? "KDE Plasma screen sharing ended."
      : ENDED;
    this.layoutError = this.plasma
      ? "Paused · KDE Plasma couldn’t confirm your keyboard layout."
      : "Paused · GNOME couldn’t confirm your keyboard layout.";
    this.requests = new Map();
    this.id = 0;
    this.touched = false;
    // Only open() turns this on. After Stop, a late reply or pointer check
    // must not start sharing again.
    this.allowed = false;
    // Replaced by the app so a later launch can skip the portal dialog.
    this.token = { load: () => null, save: () => {} };
    // Called if sharing ends without Opensky asking for it.
    this.ended = () => {};
  }
  open() {
    this.allowed = true;
    return this.resume();
  }
  resume() {
    if (!this.allowed) return Promise.reject(Error(this.endedMessage));
    if (this.opening) return this.opening;
    const opening = (this.opening = this.connect().catch((e) => {
      // Stop and a new command can come first. Leave that session alone.
      if (this.opening === opening) this.close();
      throw e;
    }));
    return opening;
  }
  async connect() {
    const turn = (this.turn = {});
    const current = () => this.turn === turn;
    // The portal replaces the saved permission each time. Let a stopped session
    // hand back the new one before asking again.
    await this.gone;
    if (!current()) throw Error(this.endedMessage);
    // Use the system libraries and desktop session. Provider keys and the
    // AppImage's library overrides have no place in the Python helper.
    const env = { PATH: "/usr/bin:/bin" };
    for (const [name, value] of Object.entries(process.env)) {
      if (
        /^(HOME|USER|LANG|LANGUAGE|DISPLAY|WAYLAND_DISPLAY|XAUTHORITY|DBUS_SESSION_BUS_ADDRESS|XDG_\w+|LC_\w+|PIPEWIRE_REMOTE|XKB_DEFAULT_\w+)$/.test(
          name,
        )
      )
        env[name] = value;
    }
    const file = path
      .join(__dirname, "gnome-portal.py")
      .replace("app.asar" + path.sep, "app.asar.unpacked" + path.sep);
    const child = (this.child = this.spawn("/usr/bin/python3", ["-I", file], {
      env,
      stdio: ["pipe", "pipe", "pipe"],
    }));
    this.gone = new Promise((resolve) => {
      child.once("close", resolve);
      child.once("error", resolve);
    });
    let connected;
    const ready = new Promise((resolve) => (connected = resolve));
    let problem = "",
      data = Buffer.alloc(0),
      chunks = [],
      size = 0,
      header,
      failure;
    const ended = (message) => {
      if (!current()) return;
      // The reason usually arrives together with the disconnect.
      message = failure ||= message;
      this.close(message);
      this.ended(message);
    };
    child.stderr.on("data", (text) => {
      problem = (problem + text).slice(-2000);
    });
    child.stdin.on("error", () => {});
    child.on("error", () =>
      ended("Install python3 to control " + this.desktop + " on Wayland."),
    );
    child.on("close", () =>
      ended(
        /No module named|Namespace .* not available|no element/.test(problem)
          ? "Install python3-gi, gir1.2-gst-plugins-base-1.0 and gstreamer1.0-pipewire."
          : this.endedMessage,
      ),
    );
    child.stdout.on("data", (chunk) => {
      // Frames are several megabytes. Join them once, when they are complete.
      chunks.push(chunk);
      size += chunk.length;
      for (;;) {
        if (header) {
          if (size < header.bytes) return;
          data = Buffer.concat(chunks);
          const image = data.subarray(0, header.bytes);
          chunks = [data.subarray(header.bytes)];
          size -= header.bytes;
          this.settle(header, image);
          header = null;
        } else {
          data = Buffer.concat(chunks);
          const end = data.indexOf(10);
          if (end < 0) {
            chunks = [data];
            return;
          }
          let message;
          try {
            message = JSON.parse(data.subarray(0, end));
          } catch {
            return ended("Invalid " + this.desktop + " desktop response.");
          }
          if (!message || typeof message !== "object" || Array.isArray(message))
            return ended("Invalid " + this.desktop + " desktop response.");
          chunks = [data.subarray(end + 1)];
          size = chunks[0].length;
          if ("bytes" in message) {
            const { width, height, bytes, format } = message;
            const validVideo =
              format === "video/webm" &&
              Number.isSafeInteger(bytes) &&
              bytes >= 1 &&
              bytes <= 256 * 1024 * 1024;
            const validFrame =
              [width, height, bytes].every(Number.isSafeInteger) &&
              width >= 1 &&
              height >= 1 &&
              bytes === width * height * 4 &&
              bytes <= 256 * 1024 * 1024;
            if (!validVideo && !validFrame)
              return ended("Invalid " + this.desktop + " screen frame.");
            header = message;
          } else if (message.event === "ready") connected();
          else if (message.event === "token") {
            try {
              this.token.save(message.token);
            } catch {
              // Sharing can continue. The desktop will ask again next time.
            }
          } else if (message.event === "closed") ended(this.endedMessage);
          else {
            if (current() && !this.bounds) failure = message.error;
            this.settle(message);
          }
        }
      }
    });
    // Until now the helper hasn't contacted the portal, so Stop can just kill it.
    await Promise.race([ready, this.gone]);
    if (!current()) throw Error(failure || this.endedMessage);
    this.contacted = true;
    const { monitor } = await this.send("start", { token: this.token.load() });
    if (!current()) throw Error(this.endedMessage);
    this.bounds = monitor;
    this.rest();
  }
  // Stop sharing when Opensky has nothing to do. A voice session that is still
  // listening can resume with its next request.
  rest() {
    clearTimeout(this.timer);
    this.timer = setTimeout(
      () => this.disconnect(this.endedMessage),
      this.silent,
    );
    this.timer.unref?.();
  }
  settle(message, image) {
    const request = this.requests.get(message.id);
    if (!request) return;
    this.requests.delete(message.id);
    if (message.error === "Unknown keyboard layout")
      request.reject(Error(this.layoutError));
    else if (message.error) request.reject(Error(message.error));
    else request.resolve(image ? { ...message, image } : message);
  }
  send(op, values) {
    return new Promise((resolve, reject) => {
      if (!this.child) throw Error(this.endedMessage);
      const id = ++this.id;
      this.requests.set(id, { resolve, reject });
      this.child.stdin.write(JSON.stringify({ ...values, id, op }) + "\n");
    });
  }
  async call(op, values) {
    const opening = this.resume();
    await opening;
    if (!this.allowed || opening !== this.opening)
      throw Error(this.endedMessage);
    this.rest();
    return this.send(op, values);
  }
  close(message = this.endedMessage) {
    this.allowed = false;
    this.disconnect(message);
  }
  disconnect(message) {
    clearTimeout(this.timer);
    const child = this.child;
    const contacted = this.contacted;
    this.child = this.opening = this.bounds = this.turn = null;
    this.touched = this.contacted = false;
    if (child && contacted) {
      // The helper closes the session and exits. Don't wait for a stuck one.
      child.stdin.end();
      const kill = setTimeout(() => child.kill("SIGKILL"), 3000);
      kill.unref?.();
      child.once("close", () => clearTimeout(kill));
    } else child?.kill();
    for (const request of this.requests.values())
      request.reject(Error(message));
    this.requests.clear();
  }
}

function gnome(options) {
  const portal = new Portal(options);
  return {
    gnome: true,
    plasma: portal.plasma,
    // GNOME can forget skipTaskbar when a window hides. Keep both windows
    // out of the taskbar, but only the bar needs to be movable.
    windowTypes: portal.plasma
      ? undefined
      : { bar: "utility", overlay: "toolbar" },
    portal,
    // Updated by cursor(), which Opensky reads right before this.
    typing: () => portal.touched,
    open: () => portal.open(),
    ready: () => Boolean(portal.bounds),
    close: () => portal.close(),
    cancel() {
      if (portal.child && portal.bounds) portal.send("cancel").catch(() => {});
    },
    // Ignore the key or click that started the command.
    async release() {
      portal.touched = false;
      await portal.call("settle");
    },
    reviewed: () => portal.call("settle", { reviewed: true }),
    async cursor() {
      const { x, y, active } = await portal.call("pointer");
      portal.touched = active;
      return { x, y };
    },
    async monitor() {
      await portal.resume();
      return portal.bounds;
    },
    // Raw BGRA pixels. There is no image to compress or decode on the way.
    screenshot: () => portal.call("frame"),
    record: async (seconds) => (await portal.call("record", { seconds })).image,
    async move({ x, y }) {
      if (!Number.isSafeInteger(x) || !Number.isSafeInteger(y))
        throw Error("Invalid pointer coordinates.");
      await portal.call("move", { x, y });
    },
    click: ({ x, y }, button, count) =>
      portal.call("click", {
        x,
        y,
        button: button === "right" ? "right" : "left",
        count,
      }),
    async scroll(dy) {
      if (!dy) return;
      const steps = Math.sign(dy) * Math.max(1, Math.round(Math.abs(dy) / 100));
      await portal.call("scroll", { steps });
    },
    press: (names) =>
      portal.call("press", {
        // The helper finds letters on the active keyboard layout.
        keys: names.map((name) => symbols[name] ?? name),
      }),
    // GNOME can only press keys that the active layout has.
    typable: async (text) => (await portal.call("typable", { text })).typable,
    type: (text) => portal.call("type", { text }),
    paste: () => portal.call("paste"),
  };
}
module.exports = {
  gnome,
  isGnomeWayland,
  isPlasmaWayland,
  isPortalWayland,
  portalDisplay,
  portalSingleDisplay,
  portalWorkspace,
  portalSource,
  Portal,
};
