const { spawn } = require("node:child_process");
const { isPortalWayland } = require("../app/gnome");
const env = { ...process.env };
delete env.ELECTRON_RUN_AS_NODE;
const child = spawn(
  require("electron"),
  [
    // Pass this here so the app doesn't have to relaunch and leave the terminal.
    ...(process.platform === "linux" && isPortalWayland(env)
      ? ["--ozone-platform=x11"]
      : []),
    process.argv[2] || ".",
    ...process.argv.slice(3),
  ],
  {
    env,
    stdio: "inherit",
  },
);
child.on("exit", (code) => (process.exitCode = code ?? 1));
