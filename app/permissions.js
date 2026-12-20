const { execFile } = require("node:child_process");
const { accessSync, constants, readFileSync } = require("node:fs");
const path = require("node:path");
function available(file) {
  return (process.env.PATH || "").split(path.delimiter).some((dir) => {
    if (!dir) return false;
    try {
      accessSync(path.join(dir, file), constants.X_OK);
      return true;
    } catch {
      return false;
    }
  });
}
function permissions(
  platform,
  system,
  hypr,
  env = process.env,
  has = available,
  gnome = false,
  plasma = false,
) {
  if (platform === "darwin") {
    const mic = system.getMediaAccessStatus("microphone");
    return {
      input: system.isTrustedAccessibilityClient(false) ? "ready" : "allow",
      screen:
        system.getMediaAccessStatus("screen") === "granted" ? "ready" : "allow",
      mic:
        mic === "granted"
          ? "ready"
          : mic === "denied"
            ? "settings"
            : mic === "restricted"
              ? "restricted"
              : "allow",
      detail: "Allow Accessibility to click and type.",
    };
  }
  if (platform === "win32")
    return {
      input: "ready",
      screen: "test",
      mic: "test",
      detail: "Standard apps only. Windows protects elevated windows.",
    };
  if (gnome) {
    const python = has("python3");
    return {
      input: python ? "test" : "help",
      screen: python ? "test" : "help",
      mic: "test",
      detail: python
        ? plasma
          ? "Allow remote control and screen sharing when KDE Plasma asks."
          : "Choose a display and turn on “Allow Remote Interaction”."
        : "Install python3 and recheck.",
      screenDetail: plasma
        ? "Uses the same KDE Plasma permission as desktop control."
        : "Uses the same GNOME permission as desktop control.",
    };
  }
  const missing = (hypr ? ["hyprctl", "wtype", "wlrctl"] : ["xdotool"]).filter(
    (bin) => !has(bin),
  );
  const unsupported = env.WAYLAND_DISPLAY && !hypr;
  return {
    input: unsupported || missing.length ? "help" : "ready",
    screen: hypr && !has("grim") ? "help" : "test",
    mic: "test",
    detail: unsupported
      ? "Use GNOME, KDE Plasma, Hyprland or an X11 session."
      : missing.length
        ? "Install " + missing.join(", ") + " and recheck."
        : hypr
          ? "Hyprland tools found. Use one display."
          : "X11 input via xdotool.",
    screenDetail:
      hypr && !has("grim") ? "Install grim to capture your display." : null,
  };
}
// macOS shows the native prompt once per app identity. After a denial
// only the user can change the switch in Privacy & Security.
async function requestMicrophone(system, openSettings) {
  const status = system.getMediaAccessStatus("microphone");
  if (status === "granted") return;
  if (status === "restricted")
    throw Error("Microphone access is restricted by this Mac’s policy.");
  if (status !== "denied" && (await system.askForMediaAccess("microphone")))
    return;
  if (status === "denied" && openSettings) await openSettings();
  throw Error(
    "Turn on Opensky in System Settings → Privacy & Security → Microphone. Then quit and reopen Opensky.",
  );
}
// macOS ties a permission to an app's ID and its signature. If another build
// with the same ID was allowed before, System Settings shows Opensky switched
// on, but macOS still refuses this one. Remove that old entry before asking.
const lists = {
  input: "Accessibility",
  screen: "ScreenCapture",
  mic: "Microphone",
};
class OldAccess {
  constructor(plist, run = execFile, read = readFileSync) {
    Object.assign(this, { plist, run, read, done: new Set() });
  }
  // At most once each time Opensky runs. macOS can report new screen access
  // only after a restart, so a second reset could remove a fresh permission.
  async clear(kind) {
    if (!Object.hasOwn(lists, kind) || this.done.has(kind)) return false;
    this.done.add(kind);
    try {
      const id =
        /<key>CFBundleIdentifier<\/key>\s*<string>([\w.-]+)<\/string>/.exec(
          this.read(this.plist, "utf8"),
        )?.[1];
      // Without an ID, tccutil would reset every app on the Mac.
      if (!id?.includes(".")) return false;
      return await new Promise((resolve) =>
        this.run(
          "/usr/bin/tccutil",
          ["reset", lists[kind], id],
          { timeout: 5000 },
          (error) => resolve(!error),
        ),
      );
    } catch {
      return false;
    }
  }
}
module.exports = { permissions, requestMicrophone, OldAccess };
