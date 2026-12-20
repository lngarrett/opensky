# Linux and Omarchy

The 0.9.7 Linux x64 downloads support **X11** and **Omarchy with Hyprland** on one active display. You can also use the desktop portal on [GNOME with Wayland](#gnome-on-wayland) or [KDE Plasma on Wayland](#kde-plasma-on-wayland), or try a limited local mode on [niri and Sway](#niri-and-sway). Run it as your regular user.

## 1. Install the desktop tools

**On Omarchy**, check the [wlrctl AUR package](https://aur.archlinux.org/packages/wlrctl) before installing it. You may already have some of these tools.

```sh
sudo pacman -S --needed grim wtype xorg-xwayland
yay -S --needed wlrctl
```

**On X11**, install `xdotool` instead.

**On GNOME or KDE Plasma with Wayland**, install the portal dependencies if your installation lacks them.

```sh
sudo apt install python3-gi gir1.2-gst-plugins-base-1.0 gstreamer1.0-pipewire
```

For the tray icon, your desktop needs a status notifier host. To save an API key, unlock Secret Service or KWallet.

## 2. Install Opensky

Download the Linux x64 AppImage or tar.gz archive and `SHA256SUMS` from [Opensky 0.9.7](https://github.com/saadkamal/opensky/releases/tag/v0.9.7). From your downloads folder, verify the file you downloaded.

```sh
sha256sum --check --ignore-missing SHA256SUMS
```

Check that the exact filename you downloaded shows `OK`. Choose one installation method below.

### AppImage with in-app updates

Keep the AppImage in a writable directory. Run these commands from that directory.

```sh
chmod +x Opensky-0.9.7-linux-x64.AppImage
./Opensky-0.9.7-linux-x64.AppImage
```

The AppImage keeps itself up to date if it’s in a folder you can write to. Once a day, it gets new versions from GitHub and installs them when you quit. A message tells you before the first check. You can turn it off under **Settings → More → Updates**, or choose **Check for updates** there or in the tray. For the Omarchy bindings below, use the full path to the AppImage in place of `opensky`.

### tar.gz with manual updates

If your distribution can’t run AppImages, unpack the archive and link the executable. For each update, download the new archive and repeat the verification step. If `~/.local/bin/opensky` already exists, check where it points before updating it.

```sh
mkdir -p ~/.local/opt ~/.local/bin
tar -xzf Opensky-0.9.7-linux-x64.tar.gz -C ~/.local/opt
ln -s ~/.local/opt/Opensky-0.9.7-linux-x64/opensky ~/.local/bin/opensky
~/.local/bin/opensky
```

Keep the executable and its resources together. Add `~/.local/bin` to your desktop session’s `PATH` if needed. To build from source, run `npm ci && npm run dist:linux` in the repository.

## 3. Set up shortcuts on Omarchy

Hyprland can intercept Ctrl + Space and Esc. Run `omarchy menu keybindings --print` to check for conflicts, then copy the [Opensky shortcuts and window rules](../packaging/omarchy/opensky.lua) into `~/.config/hypr/bindings.lua`. These rules use Omarchy’s Lua configuration and keep the bar floating.

| Shortcut | Terminal command | What it does |
| --- | --- | --- |
| Super + Alt + O | `opensky` | Open Opensky or bring the bar back. |
| Super + Alt + Esc | `opensky --stop` | End the session and hide the bar. |

If Opensky is outside your `PATH`, use the absolute path in both bindings. Try the stop shortcut before asking a model to control your desktop.

## GNOME on Wayland

Open the AppImage or run `opensky` from the extracted archive. Install the portal dependencies listed above first.

Opensky asks GNOME for permission through the desktop portal. It doesn’t need root, a shell extension or access to raw input devices.

1. When setup reaches **Let Opensky help on screen**, press **Choose a screen**. Later, use **Settings → Access → Test everything** or run a command.
2. In GNOME’s dialog, choose a display and turn on **Allow Remote Interaction**. Keep **Remember This Selection** checked to skip the dialog next time.
3. Click **Share**. GNOME shows an orange indicator in the top bar while Opensky can see and control your desktop. Click it to stop sharing. Stop in Opensky ends sharing too, and so does finishing the permission check. Otherwise it ends after 90 seconds without a command. GNOME keeps the indicator up for at least 5 seconds, even if sharing ended sooner.

**Set a shortcut.** GNOME doesn’t let Opensky register Ctrl + Space. In GNOME **Settings → Keyboard → View and Customize Shortcuts → Custom Shortcuts**, add one that runs `opensky`, and another that runs `opensky --stop`. Use the full path if it isn’t in your `PATH`.

**Take back control.** Move the mouse, click or press any key while Opensky works.

Opensky waits for GNOME to confirm the pointer position before clicking. Recording requires an exact match between the selected display and the source Electron offers. If the match is missing or ambiguous, recording stops.

**Typing in other languages.** GNOME can only press keys on your active keyboard layout. For other characters, Opensky pastes the text and then puts your clipboard back. If you copy something in the meantime, it keeps your new copy. If it can’t save what’s on the clipboard first, it doesn’t paste.

**If Electron reports a sandbox error**, keep the sandbox enabled. Ask your system administrator to check the sandbox policy for your installation.

## KDE Plasma on Wayland

Opensky uses KDE’s desktop portal (`xdg-desktop-portal-kde`) and PipeWire, with no root access, `uinput`, or KWin script extensions. Install the same PyGObject and GStreamer PipeWire packages as GNOME Wayland, plus `libwayland-client` and `libxkbcommon`.

1. When setup reaches **Let Opensky help on screen**, press **Choose a screen**, or run any command.
2. In KDE Plasma’s **Remote Control Requested** dialog, click **Allow**. Check **Allow the application to do this without asking next time** to save a restore token and skip the prompt on later launches.
3. Plasma shows a system indicator while sharing is active. Stop in Opensky or closing the Plasma indicator ends sharing immediately; otherwise it ends after 90 seconds of inactivity.

**Set a shortcut.** In KDE **System Settings → Keyboard → Shortcuts → Add New → Command**, add one shortcut that runs `opensky` and another that runs `opensky --stop`.

**Take back control.** Move the mouse, click or press any key while Opensky works. Opensky uses KWin’s `ext_idle_notifier_v1` v2 input-only idle notifications (ignoring video idle inhibitors) and synchronizes each keystroke so manual typing pauses immediately even during long continuous text entry. If `ext_idle_notifier_v1` v2 or your active keyboard layout (`org.kde.keyboard` / `kxkbrc`) cannot be verified, Opensky fails closed and pauses rather than guessing.

**Clipboard and recording.** When pasting characters outside your active keyboard layout, Opensky marks the temporary clipboard entry with `x-kde-passwordManagerHint` so Klipper does not keep it in clipboard history, then restores your previous clipboard. Screen recording (`record 5`) reuses the already-approved PipeWire stream (requiring `gstreamer1.0-plugins-good` for WebM encoding) without opening a second portal prompt.

## niri and Sway

This experimental mode accepts `scroll`, `screenshot`, `open` and `label` in the bar on **one active display**. It skips connection setup, automatic listening and model requests. Quit any running copy of Opensky first.

Use the full path to the AppImage in place of `opensky` if you installed that version. Check that `XDG_CURRENT_DESKTOP` includes `niri` or `sway` and that `niri msg` or `swaymsg` works in the current session. Install `wlrctl` for scrolling and `grim` and `wl-clipboard` for screenshots.

```sh
OPENSKY_WAYLAND_LOCAL=1 opensky --ozone-platform=wayland
```

1. From the tray, choose **Ask Opensky**. Try `label Hello` or `open calculator`. Esc hides the focused bar. Use **Stop** in the tray or run `opensky --ozone-platform=wayland --stop`. Global Esc is unavailable.
2. Focus a scrollable page and summon the bar again from the tray or a compositor shortcut bound to the launch command. Type `scroll down` and place the pointer on the visible part of the page outside the bar before pressing Enter. Opensky waits for focus to return to the original window. **Scrolling goes to the pointer**, which can be over a different window.
3. Hide private content before trying `screenshot`. It copies the whole display to the clipboard without a portal prompt. Clipboard history may keep the image. At fractional scales, the image from `grim` can differ from the display mode by a pixel.

Opensky exits if you request this mode without an identifiable niri or Sway Wayland session. Check `WAYLAND_DISPLAY`, the compositor socket and any stale Hyprland environment variables. Quit and relaunch without `OPENSKY_WAYLAND_LOCAL` to return to normal setup.

Keyboard commands including `type` and `press` are disabled because a focus change could send a key to another window. The helpers cannot verify the global pointer position or detect all physical input. Clicks, pointer movement, recording and numbered controls are unavailable.

## 4. Open Opensky from a launcher

In a regular session, **Settings → Open at login** is optional. It writes `~/.config/autostart/opensky.desktop`, or uses `$XDG_CONFIG_HOME` if you set it. The entry runs the AppImage when Opensky is an AppImage, otherwise the installed executable, and adds `--login`. A login start waits in the tray without the bar, microphone or screen sharing. Press the shortcut or choose **Ask Opensky** to begin. Turning the setting off removes the file.

Each entry Opensky writes carries `X-Opensky-Managed=true`. Opensky only changes or removes a regular file with that marker. A file you or another program created, and any symlink at that path, is left alone: Opensky reports the setting as off and asks you to move the file before it will write its own. An entry you disabled with `Hidden=true` or `X-GNOME-Autostart-enabled=false` counts as off, and turning the setting off removes it.

If the entry cannot be read, for example because something that is not a folder sits at `~/.config/autostart`, Settings still opens. The toggle is disabled and shows the path to fix, and turning the setting on or off never replaces what is in the way.

**Quit Opensky** from the tray ends the process, so the shortcut stops working until the next login. An `autostart` entry starts it again at login; the Omarchy binding below starts it at any time.

For a desktop launcher that works while Opensky is closed, save `~/.local/share/applications/opensky.desktop` and point `Exec` at your AppImage or `opensky` binary:

```ini
[Desktop Entry]
Type=Application
Name=Opensky
Comment=Control your desktop by voice or text
Exec=/home/you/Applications/Opensky-0.9.7-linux-x64.AppImage
Icon=opensky
Terminal=false
```

Most desktops then list **Opensky** in their launcher and let you pin it. With the Omarchy bindings from step 3, **Super + Alt + O** already runs `opensky`, which launches it when it isn’t running and shows the bar when it is.

The experimental niri and Sway mode skips login settings. If you use that mode, disable regular autostart first and bind the command [above](#niri-and-sway) in your compositor. A second launch in a different mode will leave the running session alone.

## 5. Check your setup

For niri or Sway, use the four commands [above](#niri-and-sway). On other supported desktops, close private windows and open a blank document. Try these commands in the Opensky bar.

| Type in the bar | What to check |
| --- | --- |
| `label Hello` | A temporary label appears on the desktop. |
| `screenshot` | Paste the captured image into a local image editor. |
| `type Hello` | The word “Hello” appears in the document when focus returns. |
| `scroll down` | Point at a scrollable page and check that it moves. |

If you use display scaling, check that the pointer lands where you expect. **Stop if a click is off target.** On X11, Hyprland, and GNOME Wayland, Opensky can detect pointer movement during a task but can’t reliably detect when you start typing. On KDE Plasma Wayland, Opensky pauses immediately when you press a key, even during continuous typing.

## If something doesn’t work

- **The bar or pointer is misplaced.** The bar uses XWayland for positioning. On Hyprland, Opensky reads the display size and cursor position with `hyprctl` and moves the pointer with the Lua dispatcher. See [Omarchy bindings](https://github.com/basecamp/omarchy/blob/master/config/hypr/bindings.lua) and [Hyprland dispatchers](https://wiki.hypr.land/configuring/core/dispatchers/).
- **Typing, clicking or capture fails.** On Hyprland, `wtype` sends keystrokes, `wlrctl` handles clicks and scrolling, and `grim` captures screenshots. Screen recording uses Electron and may require desktop portal support.
- **An app won’t open.** Check the [app mappings](../app/linux.js). For example, `open files` uses `xdg-open`, `open calculator` needs `gnome-calculator` and `open notes` needs Obsidian.
