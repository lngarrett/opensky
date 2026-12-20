// Run the real app on KDE Plasma Wayland and verify sharing, Stop, and
// restore-token reconnect. Plasma asks for permission once; check
// “Allow the application to do this without asking next time” to test restore.
// It only draws a label on the screen. It makes no model calls.
const { app, BrowserWindow } = require("electron");
const { setTimeout: wait } = require("node:timers/promises");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { isPlasmaWayland } = require("../app/gnome");
const { language, translate } = require("../app/i18n");

const fail = (error) => {
  console.error(error);
  app.exit(1);
};
process.on("uncaughtException", fail);
process.on("unhandledRejection", fail);
if (!isPlasmaWayland(process.env))
  fail(Error("Run this in a KDE Plasma session on Wayland."));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "opensky-kde-"));
app.setPath("userData", dir);
process.on("exit", () => fs.rmSync(dir, { recursive: true, force: true }));
setTimeout(() => fail(Error("KDE Plasma check timed out.")), 120000).unref();
require("../app/codex").Server = class {
  async account() {
    return false;
  }
  close() {}
};

// KDE Plasma holds the portal session open as long as our gnome-portal.py
// child process is running. Inspect /proc to verify it starts only when
// needed and exits promptly on Stop or permission check completion.
function portalChildren() {
  const pids = [];
  for (const entry of fs.readdirSync("/proc")) {
    if (!/^\d+$/.test(entry)) continue;
    try {
      const stat = fs.readFileSync(`/proc/${entry}/stat`, "utf8");
      const ppid = Number(stat.slice(stat.lastIndexOf(")") + 2).split(" ")[1]);
      if (ppid !== process.pid) continue;
      const cmdline = fs.readFileSync(`/proc/${entry}/cmdline`, "utf8");
      if (cmdline.includes("gnome-portal.py")) pids.push(Number(entry));
    } catch {}
  }
  return pids;
}
const sharing = () => portalChildren().length > 0;

async function until(check, what, limit = 2000) {
  const started = performance.now();
  while (!(await check())) {
    if (performance.now() - started > limit) throw Error("Expected " + what);
    await wait(20);
  }
  return Math.round(performance.now() - started);
}

require("../app/main");
app.whenReady().then(async () => {
  let bar;
  await until(
    () =>
      (bar = BrowserWindow.getAllWindows().find(
        (w) => w.webContents.getURL().endsWith("bar.html") && w.isVisible(),
      )),
    "the command bar",
    10000,
  );
  const run = (code) => bar.webContents.executeJavaScript(code);
  const answer = () => run('document.getElementById("answer").textContent');
  const label = () => run('sky.send("command", "label Hello")');
  const stop = () => run('sky.send("stop")');

  // Numbering needs a local control map, which Wayland doesn't provide.
  const locale = language(
    app.getPreferredSystemLanguages()[0] || app.getLocale(),
  );
  const unavailable = translate(
    locale,
    "No supported controls found in the active window.",
  );
  await run('sky.send("command", "show numbers")');
  await until(async () => (await answer()) === unavailable, "a local response");
  assert(!sharing(), "Numbering started a screen-sharing session");

  console.log("Allow remote control and screen sharing when KDE Plasma asks.");
  await run('sky.invoke("permissions", "input")');
  await until(() => !sharing(), "no sharing after the permission check");
  console.log("Permission check passed and sharing ended");

  for (const round of ["first", "restored"]) {
    await label();
    await until(
      async () => (await answer()) === "Done",
      "a label in the " + round + " session",
      30000,
    );
    assert(sharing(), "Expected sharing during the " + round + " session");
    await stop();
    const ms = await until(() => !sharing(), "no sharing after Stop");
    console.log("Stop ended the " + round + " session within", ms, "ms");
  }

  for (let delay = 0; delay <= 200; delay += 40) {
    await label();
    await wait(delay);
    await stop();
    await until(() => !sharing(), "no sharing after an early Stop");
    await wait(300);
    assert(!sharing(), "Sharing came back after Stop at " + delay + " ms");
  }
  console.log("Stop while KDE Plasma was opening stayed stopped");

  await label();
  await until(
    async () => (await answer()) === "Done",
    "a working session after early Stop",
    30000,
  );
  assert(sharing(), "Expected sharing in the final session");
  await stop();
  await until(() => !sharing(), "no sharing at the end");
  const tokenFile = path.join(dir, "gnome-session");
  if (fs.existsSync(tokenFile)) {
    assert(
      fs.readFileSync(tokenFile, "utf8").trim().length > 0,
      "Expected non-empty restore token in gnome-session",
    );
    console.log("Restore token saved in gnome-session");
  }
  console.log("KDE Plasma portal check passed");
  app.quit();
});
