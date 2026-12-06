# Working on Spacekeeper

Spacekeeper is an Omarchy shell plugin (Quickshell/QML) with a Python engine. It gives Hyprland workspaces names and remembers their windows: browser profile + tabs, apps, Super+G groups, pins, and a version history. `README.md` is the user guide, `SPEC.md` the design; read both before changing behaviour.

## Layout

| Path | What |
|---|---|
| `manifest.json` | Plugin id `io.github.uaziz1.spacekeeper` (permanent, never change), kinds `service` + `bar-widget` |
| `bin/spacekeeper` | Engine, Python 3 standard library only (no PyYAML, no pip). All window and config work happens here |
| `Service.qml` | Runs the engine (one job at a time, duplicates dropped), pins windows on `openwindow`, open-at-login, IPC target `spacekeeper` |
| `Panel.qml` | Bar widget + popup panel (Spaces and History views). One copy per monitor's bar |
| `i18n/en.json` | Every user-facing string; plurals are objects (`{"one": …, "other": …}`) |
| `tests/test_engine.py` | Engine tests against a fake Hyprland |

## Run, test, reload

```bash
python3 -m unittest discover tests            # engine tests; must pass before every commit
omarchy plugin validate .                     # manifest/structure check the marketplace also runs
SPACEKEEPER_CONFIG=/tmp/sk.toml bin/spacekeeper list   # try the engine on a scratch config
bin/spacekeeper snapshot --print              # dry run, writes nothing
omarchy restart shell                         # reload QML: the plugin watcher does not follow the symlink this plugin is installed through
quickshell log -p /usr/share/omarchy/shell | grep -i spacekeeper   # QML errors and warnings
omarchy-shell spacekeeper panel | history     # open the panel (on the focused monitor)
omarchy-shell spacekeeper lastResult          # output of the last engine run the service did
```

On this machine the plugin is installed as a link: `~/.config/omarchy/plugins/io.github.uaziz1.spacekeeper -> ~/Dev/omarchy-spacekeeper`. Over SSH, `omarchy`/`hyprctl`/`grim` need the session environment from `systemctl --user show-environment` (WAYLAND_DISPLAY, HYPRLAND_INSTANCE_SIGNATURE, XDG_RUNTIME_DIR, DBUS_SESSION_BUS_ADDRESS).

Check every visual change with a screenshot (`grim -o <monitor>`), and keyboard changes by driving the panel with `wtype -k Down` etc. Never confirm a Reopen fresh or Restore on the user's real windows to test it; use a scratch config and empty workspaces, or the engine tests.

## Rules

- Never edit `/usr/share/omarchy/` (read it freely: `shell/Ui/`, `shell/plugins/panels/*` are the reference for components and house style).
- Hyprland is configured in Lua: dispatch with `hyprctl dispatch 'hl.dsp.focus({ workspace = "3" })'`, target windows with `window = "address:0x…"`.
- Spacekeeper never edits the user's Hyprland config, `shell.json` or browser files. It writes only `~/.config/omarchy/spacekeeper.toml` (+ `.bak.<ns>` versions, `.history.json`) and `$XDG_RUNTIME_DIR/spacekeeper-*`.
- Never kill a browser process: one process serves every profile and workspace.
- Engine: call it with argument lists, never through a shell; `app` commands from the config run via `shlex.split`.
- QML text from windows, tabs or config is untrusted: `textFormat: Text.PlainText` everywhere (the `PlainLabel` component does this).
- Strings: add them to `i18n/en.json` and use `strings.t()` / `strings.tn()`; keep sentences whole with `%1` placeholders, never glue translated fragments. The engine's English `action` text is only a fallback; history wording comes from its structured `event`.
- Motion: durations through `Style.duration()`, ease-out, under 300 ms (see the Omarchy skill's plugins guide).
- Destructive actions (Reopen fresh, Restore) take a second press; keep it that way for mouse and keyboard.
- Keep `README.md` and `SPEC.md` in step with behaviour changes.
- No personal data in the repo: example names stay generic (Work, Personal, Notes); screenshots use a demo config.

## Things that bit us

- `PanelKeyCatcher` gets keys before its children (Keys.BeforeItem). Set `blocked: true` while a TextField is being edited, or Enter, Space, j/k/h/l and x get taken over. Hand focus back to the catcher (`panel.loadedContent.forceActiveFocus()`) after editing or a view change, or the keyboard goes dead.
- There is one panel widget per monitor. Don't register a `ShellIpc` in `Panel.qml`: only one copy can own a name. Open it through `omarchy-shell shell toggle io.github.uaziz1.spacekeeper` (the router picks the focused monitor).
- A Quickshell `Process` can report `exited` before its `StdioCollector`s finish; wait for all three (see `finishRun` in `Service.qml`).
- Save atomically (copy to backup, write a temp file, rename over). Renaming the live file away made watchers read an empty config.
- Hyprland window rules match the whole class; Spacekeeper pins in the service instead, from `openwindow` events (address comes without `0x`).
- `hl.dsp.send_key_state` does not reliably reach Chromium's "close all tabs?" dialog; `wtype -k Return` with the window focused, about a second after re-requesting close, does. wtype is optional.
- Workspace reorders use `hl.dsp.workspace.change_id` with a parking id (99999+). Check every renumber against `hyprctl workspaces`, undo completed steps on failure, and save nothing.
- Omarchy numbers workspaces in blocks of ten per monitor (`~/.local/state/omarchy/monitors/workspaces`, `monitor-workspaces` before Omarchy 4.6); a space's `workspace` is the slot on its monitor.
- Browser session files are Chromium SNSS command logs (`<profile>/Sessions/Session_*`); see `session_windows()`. Windows are matched to Hyprland by active-tab title, then fuzzily, then by a title that is part of a tab URL (pages still loading).
- Hyprland window addresses are reused quickly; don't trust an address across a close in tests.
- `git commit` after `python3 -m unittest … | tail -1` won't stop on failures; check the result, not the pipe.

## Releasing

1. Tests pass, `omarchy plugin validate .` passes, README/SPEC updated; bump `version` in `manifest.json` for user-visible changes.
2. Push to `main` on GitHub.
3. Marketplace: use the **Plugin verification** issue form in omacom/omarchy-plugin-marketplace ("Verify and publish a newer upstream commit") with the plugin id, repo URL and the full 40-character commit SHA. Don't open a new submission. Avoid package-install commands in docs (the security baseline flags them as package management).
