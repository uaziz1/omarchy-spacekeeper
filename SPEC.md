# Spacekeeper: spec (v0.1)

Spacekeeper gives each Hyprland workspace a name and a saved set of windows:
which apps, which browser profile with which tabs, how they are grouped
(Super+G), and which apps always belong there. One command or click opens all
of it after a reboot, and pinned apps always land on their own workspace.

Id `io.github.uaziz1.spacekeeper`, MIT, public on the Omarchy plugin marketplace.

## What it is not

- Not a tiling preset tool. Window sizes and split ratios are left to the
  workspace's own layout (dwindle / scrolling / floating). Compare *Workspace
  Presets* (ubruckhaus.simple-tile), which sets window limits and layouts and
  restores apps by geometry. Spacekeeper is about *what* is on a workspace:
  browser profiles and exact tabs, window groups, names, and pinning.
- Not a session manager for terminals: it can start a terminal, not bring back
  what was running in it.

## Parts

| Part | Kind | What it does |
|---|---|---|
| Engine | `bin/spacekeeper` (Python 3, standard library only) | `up`, `reset`, `snapshot`, `list`, `status --json`. Does all window work through `hyprctl`. |
| Service | `service` (`Service.qml`) | Runs the engine, watches Hyprland for new windows and moves pinned ones, optional open-at-login, IPC target `spacekeeper`. |
| Bar widget | `bar-widget` (`BarWidget.qml`) | Shows the current workspace's name (or all of them); click opens the panel. Separate from Omarchy's workspaces widget, which stays. |
| Panel | from the bar widget | List of spaces plus unsaved workspaces that have windows; open / rename / reset / snapshot / delete each; drag 󰆾 onto another row to move a space there (the rows in between shift along), Shift+drag to swap just the two, Ctrl+↑/↓ to move by one; snapshot all, open all, edit config. |
| Menu | user extension snippet | Omarchy menu → Spacekeeper entries (README gives the snippet; not written by the plugin). |

Python is always present on Omarchy (uwsm depends on it). No other
required dependencies (no PyYAML). Optional: `wtype`, to confirm browser
close dialogs during reset.

## Config: `~/.config/omarchy/spacekeeper.toml`

TOML: readable and easy to fix by hand, readable by Python's built-in
`tomllib`. Spacekeeper writes it (snapshot) with a small writer of its own and
keeps a backup `spacekeeper.toml.bak.<epoch>` (last 30 kept).

```toml
# Spacekeeper: written by "Snapshot"; safe to edit by hand.

[settings]
open_at_login = false        # open every space when the shell starts
follow_pinned = true         # launching a pinned app takes you to its space

[[space]]
name = "Work"
workspace = 3                # slot on the monitor (1-10)
monitor = ""                 # optional: connector or description; "" = first monitor
pin = ["slack"]              # window classes (regex) that always open here

  [[space.group]]            # one Super+G group; windows become its tabs, in order
  name = "Work"

    [[space.group.window]]
    browser = "brave"        # brave | chromium | chrome | edge | vivaldi
    profile = "Work"           # profile name as shown in the browser
    tabs = [
      "https://mail.google.com/",
      "https://calendar.google.com/",
    ]

    [[space.group.window]]
    app = "slack"            # command to start it
    class = "^Slack$"        # how to recognise its window (regex)
    new = false              # true = always start a fresh one (terminals)
    # cwd = "/path/to/dir"   # optional working directory for relative commands
```

## Behaviour

- **up [space…]**: for each space whose workspace has none of its windows:
  focus the workspace, start windows (launching non-conflicting entries in a
  group in parallel waves while keeping same-class and same-browser launches
  sequential), and group them (first window toggles a group, later ones join
  it) in file order. Launch failures (missing commands or non-zero exit) stop
  waiting immediately and print the error; commands whose process tree and
  systemd scope exit cleanly without opening a window stop after a short grace
  period (~2 s, leaving time for handoff launchers) instead of waiting the full
  timeout. Per-window and total elapsed times are printed. After cold-starting a
  browser, Spacekeeper waits for its `SingletonSocket` and a short settle
  window before launching the next window of the same browser. Broken saved
  commands (such as bare `sweeflow` or rewritten single-string Chromium PWA
  cmdlines) are repaired on the fly when possible. An app already open
  elsewhere is moved, not restarted (unless `new = true`). Skips spaces that
  are already open. Opening everything ends on the lowest workspace.
- **reset space**: close that space's windows on its workspace and open it
  again. Browser "close all tabs?" and "leave site?" dialogs are confirmed
  with Enter through `wtype` when it is installed (optional; Hyprland's own
  `send_key_state` did not reach Chromium's dialog reliably in testing);
  without it the user clicks Close. Never kills the browser
  process (it is shared by every profile and workspace). If a window still
  will not close, wait up to 90 s for the user, then skip.
- **snapshot [space…]**: write what is open back into the config. Groups
  from Hyprland, browser profile + tabs from the browser's own session file,
  matched to windows globally by best score (exact active title, normalized
  active title, fuzzy active title, background tab, then URL-like loading
  title; popups ignored and ambiguous `New Tab` windows left unmatched so
  one workspace cannot steal another's tabs). Warns if a browser window's
  tabs are an exact repetition (such as after a cold start with "Continue
  where you left off"). Transient dialogs (`hyprland-dialog`, portals,
  polkit, pinentry, parented floating dialogs) are ignored. A space whose
  workspace has none of its windows follows them to another workspace only
  when that workspace holds at least half of the windows that identify the
  space: browser windows of the same browser and profile with at least half
  the saved tabs, and apps without `new = true`. Terminals and other
  `new = true` apps never count (one terminal looks like any other), so a
  terminal-only space never follows; it is kept as it was. Occupied
  workspaces no space covers become new `Workspace N` spaces (snapshot-all
  only). Unknown apps are resolved in order of trust: known class patterns
  (Sweeflow, Chromium-family PWAs, web apps), matching `.desktop` entries,
  packaging/server hints (`APPIMAGE`, Flatpak, Snap, Steam, server-mode
  daemons), and a validated `/proc/<pid>/cmdline` fallback (adding `cwd` for
  relative commands); unrunnable commands are left out and reported.
  Multi-window single-process apps are deduplicated by window address rather
  than PID and only collapsed when the command reopens all windows at once
  (or `new = false`). Saved tab URLs that redirected to an SSO/login page
  keep their previous URL, and removed entries are listed in the snapshot
  output.
- **Unsaved workspaces**: `status` also lists occupied workspaces no space covers; `snapshot N` and `rename N name` save such a workspace as a new space, and `swap` accepts a bare workspace number.
- **rename space name**: names are unique (case-insensitive); the group
  that carried the old name is renamed with it.
- **delete space**: removes the space from the config; its windows stay
  open (its workspace then lists as not saved) and its pins go with it.
  Saved as its own version (`event` kind `delete`), never merged, so History
  can restore it. The panel's 󰆴 (or `d` / `Del`) takes a second press ("Delete?").
  IPC name `remove`, since `delete` is reserved in QML/JS; the engine accepts
  both.
- **swap space space**: the two spaces trade workspace numbers. Hyprland
  renumbers both workspaces whole (`hl.dsp.workspace.change_id`, parking one
  at 99999), so open windows and their arrangement go along; no other space
  moves. Same monitor only.
- **move space target**: the space takes the target's place in the list of spaces and occupied workspaces on its monitor; those in between shift one place toward its old number. Done as a chain of neighbour swaps in one locked run with one save. In the panel a plain drop moves, Shift+drop swaps.
- **Pinning**: the service listens for `openwindow` events; a window whose
  class matches a space's `pin` is moved to that space's workspace (and
  focused there when `follow_pinned`). Nothing is written to the user's
  Hyprland config. A pinned window may show for a moment where it was
  launched before it moves.
- **Multiple monitors**: workspace numbers are slots on the space's monitor,
  using Omarchy's per-monitor blocks of ten
  (`~/.local/state/omarchy/monitors/workspaces`, `monitor-workspaces` before Omarchy 4.6).

## IPC and CLI

`omarchy-shell spacekeeper up <name> | upAll | reset <name> | snapshot <name> | snapshotAll | rename <name> <new> | remove <name> | swap <a> <b> | move <a> <b>`; panel: `omarchy-shell spacekeeper panel | history` (the service has the shell's router open the copy on the focused monitor; the widget registers no IPC of its own because there is one copy per bar)

The engine also runs directly:
`~/.config/omarchy/plugins/io.github.uaziz1.spacekeeper/bin/spacekeeper …`;
README shows an optional alias.

## Browsers

Chromium-family only in v0.1 (same profile, command-line and session format):
Brave, Chromium, Google Chrome, Microsoft Edge, Vivaldi. Firefox later.

## Safety

- Window titles and tab titles are untrusted: shown with `Text.PlainText`,
  never put into shell commands; the engine is called with an argument list.
- Config `app` commands are the user's own; run without a shell
  (`shlex.split`).
- The live config (`spacekeeper.toml`), its history metadata
  (`spacekeeper.toml.history.json`), and every saved backup
  (`spacekeeper.toml.bak.*`) hold tab URLs and process commands, so they are
  created atomically with owner-only permissions (`0600`); existing files with
  looser permissions are migrated to owner-only on load and save.
- Never edits `~/.config/hypr/`, `shell.json` (except the bar placement the
  user does with `omarchy plugin enable`) or browser files; browser session
  files are only read.

## History

- `save(cfg, action)` copies the old config to `spacekeeper.toml.bak.<ns>` and records in `spacekeeper.toml.history.json` what produced that version (the previous save's action) and when; the new config's action becomes `current`. 30 versions kept; entries for pruned files are dropped.
- `history [--json]`: now + versions newest first, each with action, time, its spaces (name, workspace) and `changes` against now (moved / renamed / added / removed / windows; renames detected by identical contents). A save that changes nothing writes nothing; move/swap/rename (and rename right after saving a new workspace) within 60 s of the previous one (up to 8) merge into one version. Naming an unsaved workspace writes one version directly. Deleting a space removes its pins, but re-saving its workspace or renaming a space back to that name carries unclaimed pins over from recent history.
- `restore <id|n> [--keep-windows]`: saves the current config as a version (so restores undo the same way), then writes the old one. Without `--keep-windows`, workspaces are first renumbered so each space (matched by name) sits where that version had it: checked trades, undone on failure, nothing saved.
- Panel: lists scroll (capped to the screen height) with header and footer fixed; the cursor keeps its row in view; right-click on the bar opens History; the bar always has a tooltip.
- Panel: History view (footer button, right-click on the bar, or `omarchy-shell spacekeeper history`), "Move open windows too" option (on by default), Restore per version, Esc back to Spaces.

## Panel wording and feedback (round 2 of the UI review)

- User-facing words: Save / Save all (engine command stays `snapshot`), Reopen fresh (engine `reset`), "N windows" (plural), "not open", "now" for the current version.
- History entries carry a structured `event` ({kind: saveAll|save|saveNew|rename|delete|swap|move|restore|merged, …}) worded by the panel from i18n; `action` stays as English fallback for older entries and the terminal.
- Busy: the engine writes `$XDG_RUNTIME_DIR/spacekeeper-busy` ({cmd, args} while working, {} when idle); the bar shows an hourglass and the panel header says what is running. The service drops a job identical to one queued or running.
- Monitors: `status` rows carry `block` and `monitorLabel` ("Built-in display" or the monitor description); with more than one monitor the panel shows a heading per monitor and refuses drops across monitors.
- Rename: checked as you type (empty / number-like / taken), Enter only saves a valid name, clicking away saves a valid name.
- Times follow the locale's short time format.

## Robustness

- Saves are atomic: the old config is copied to a backup (nanosecond name, last 30 kept), the new one written beside it and renamed over, so the path never disappears.
- Panel actions rewrite the file from parsed data: unknown keys are kept, comments are not (the file header says so).
- Every workspace renumber is checked against `hyprctl workspaces`; a failed swap/move undoes the steps already done and saves nothing, and says so if undoing failed too.
- Names that look like workspace numbers (`3`, `#2`) are refused; names are checked before anything is saved.
- The engine touches `$XDG_RUNTIME_DIR/spacekeeper-changed` after every action; the panel watches it.
- The service reports a run only after it has exited and both output streams finished, and always reports failures.
- Engine tests (fake Hyprland): `python3 -m unittest discover tests`.

## Not in v0.1

Firefox; restoring split ratios; per-tab pinning; restoring terminal contents;
translations beyond English (strings are in `i18n/en.json`, ready for more).
