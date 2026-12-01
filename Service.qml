import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Hyprland
import qs.Commons
import qs.Commons as Commons

// Spacekeeper service: keeps pinned apps on their space, optionally opens
// every space once per login, and answers `omarchy-shell spacekeeper …`.
// The window work itself is done by bin/spacekeeper (Python, stdlib only).
Item {
  id: root

  property var shell: null
  property var manifest: null

  readonly property string engine: String(Qt.resolvedUrl("bin/spacekeeper")).replace(/^file:\/\//, "")
  readonly property string configPath: (Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config")) + "/omarchy/spacekeeper.toml"

  property var pins: []          // [{ regex, id, space }]
  property bool followPinned: true
  property bool openAtLogin: false
  property bool loginChecked: false
  property var queue: []         // pending engine runs: [{ args, notify }, ...]

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }
  property string lastOutput: ""

  // ------------------------------------------------------------ config

  FileView {
    path: root.configPath
    watchChanges: true
    printErrors: false
    onFileChanged: { reload(); root.loadPins() }
    onLoaded: root.loadPins()
    onLoadFailed: root.loadPins()
  }

  function loadPins() {
    if (pinsProc.running) { pinsReload.restart(); return }
    pinsProc.running = true
  }

  Timer { id: pinsReload; interval: 300; onTriggered: root.loadPins() }

  Process {
    id: pinsProc
    command: ["python3", root.engine, "pins"]
    stdout: StdioCollector {
      onStreamFinished: {
        var data = null
        try { data = JSON.parse(text) } catch (e) { return }
        var list = []
        var raw = data && data.pins instanceof Array ? data.pins : []
        for (var i = 0; i < raw.length; i++) {
          try {
            list.push({ regex: new RegExp(String(raw[i].pattern)), id: Number(raw[i].id), space: String(raw[i].space) })
          } catch (e) {
            console.warn("spacekeeper: ignoring pin with a bad pattern:", raw[i].pattern)
          }
        }
        root.pins = list
        var settings = data && data.settings ? data.settings : {}
        root.followPinned = settings.follow_pinned !== false
        root.openAtLogin = settings.open_at_login === true
        if (!root.loginChecked) {
          root.loginChecked = true
          if (root.openAtLogin) loginDelay.start()
        }
      }
    }
  }

  // Give Hyprland and the session a moment after the shell starts.
  Timer {
    id: loginDelay
    interval: 4000
    onTriggered: root.run(["up", "--once-per-session"], false)
  }

  // ----------------------------------------------------------- pinning

  Connections {
    target: Hyprland
    function onRawEvent(event) {
      if (!event || String(event.name) !== "openwindow" || root.pins.length === 0) return
      var parts = []
      try { parts = event.parse(4) } catch (e) { parts = String(event.data || "").split(",") }
      root.windowOpened("0x" + String(parts[0] || ""), String(parts[1] || ""), String(parts[2] || ""))
    }
  }

  function windowOpened(address, workspace, windowClass) {
    if (address === "0x" || workspace.indexOf("special") === 0) return
    for (var i = 0; i < root.pins.length; i++) {
      var pin = root.pins[i]
      if (!pin.regex.test(windowClass)) continue
      if (workspace === String(pin.id)) return
      var follow = root.followPinned ? "true" : "false"
      Quickshell.execDetached(["hyprctl", "dispatch",
        "hl.dsp.window.move({ workspace = \"" + pin.id + "\", follow = " + follow + ", window = \"address:" + address + "\" })"])
      return
    }
  }

  // ------------------------------------------------------------- panel

  FileView {
    id: viewRequest
    path: (Quickshell.env("XDG_RUNTIME_DIR") || "/tmp") + "/spacekeeper-view"
    printErrors: false
  }

  function summonPanel(view) {
    viewRequest.setText(view)
    Qt.callLater(function() {
      Quickshell.execDetached(["omarchy-shell", "shell", "toggle", String(root.manifest && root.manifest.id || "io.github.uaziz1.spacekeeper"), ""])
    })
  }

  // ------------------------------------------------------- engine runs

  // Runs one engine command at a time; notify = tell the user how it went.
  function run(args, notify) {
    // The same action asked for again (a double click) while it is still
    // waiting or running is not run twice.
    var key = JSON.stringify(args)
    if (runProc.running && JSON.stringify(runProc.args) === key) return "already running"
    for (var i = 0; i < root.queue.length; i++) if (JSON.stringify(root.queue[i].args) === key) return "already queued"
    root.queue = root.queue.concat([{ args: args, notify: notify !== false }])
    if (!runProc.running) next()
    return "started"
  }

  function next() {
    if (root.queue.length === 0) return
    var job = root.queue[0]
    root.queue = root.queue.slice(1)
    runProc.begin()
    runProc.notify = job.notify
    runProc.args = job.args
    runProc.command = ["python3", root.engine].concat(job.args)
    runProc.running = true
  }

  // A run is reported once it has exited AND both output streams have
  // finished: Quickshell gives no order between them.
  Process {
    id: runProc
    property bool notify: true
    property var args: []
    property int exitCode: -1
    property bool exited: false
    property bool outDone: false
    property bool errDone: false
    property string outText: ""
    property string errText: ""

    function begin() {
      exited = false; outDone = false; errDone = false
      outText = ""; errText = ""; exitCode = -1
    }

    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: { runProc.outText = String(text || ""); runProc.outDone = true; root.finishRun() }
    }
    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: { runProc.errText = String(text || ""); runProc.errDone = true; root.finishRun() }
    }
    onExited: function(code) { runProc.exitCode = code; runProc.exited = true; root.finishRun() }
  }

  // Safety net: a stream that never reports finishing doesn't stall the queue.
  Timer {
    id: runWatchdog
    interval: 3000
    onTriggered: if (runProc.exited) { runProc.outDone = true; runProc.errDone = true; root.finishRun() }
  }

  function finishRun() {
    if (runProc.exited && !(runProc.outDone && runProc.errDone)) { runWatchdog.restart(); return }
    if (!runProc.exited || !runProc.outDone || !runProc.errDone) return
    runWatchdog.stop()
    runProc.exited = false  // report once
    var out = runProc.outText.trim()
    var err = runProc.errText.trim()
    root.lastOutput = (out + (err ? "\n" + err : "")).trim()
    // Failures are always reported; quiet runs (rename) only stay quiet on success.
    var failed = runProc.exitCode !== 0
    if (!failed) root.loadPins()
    if ((runProc.notify || failed) && root.lastOutput !== "") {
      var lines = root.lastOutput.split("\n")
      var summary = failed
        ? (err || lines[lines.length - 1]).replace(/^spacekeeper: /, "")
        : lines.filter(function(l) { return l.indexOf("  ") !== 0 }).slice(0, 6).join("\n")
      Quickshell.execDetached(["omarchy-notification-send", "-g", "󰕰",
        failed ? strings.t("notify.failed", "Spacekeeper: couldn't do that") : strings.t("notify.title", "Spacekeeper"),
        summary || lines[0]])
    }
    Qt.callLater(root.next)
  }

  ShellIpc {
    target: "spacekeeper"

    // `omarchy-shell spacekeeper up Work` opens one space; upAll opens every space.
    function up(space: string): string { return root.run(["up", space]) }
    function upAll(): string { return root.run(["up"]) }
    function reset(space: string): string { return root.run(["reset", space]) }
    function snapshot(space: string): string { return root.run(["snapshot", space]) }
    function snapshotAll(): string { return root.run(["snapshot"]) }
    function rename(space: string, name: string): string { return root.run(["rename", space, name], false) }
    function swap(first: string, second: string): string { return root.run(["swap", first, second]) }
    function move(space: string, target: string): string { return root.run(["move", space, target]) }
    // Forget a space (its windows stay open). `delete` is a reserved word in QML/JS.
    function remove(space: string): string { return root.run(["delete", space]) }
    // Restore a saved version (id from `spacekeeper history`); the current one is saved first.
    function restore(version: string): string { return root.run(["restore", version]) }
    function restoreKeepWindows(version: string): string { return root.run(["restore", version, "--keep-windows"]) }
    function reloadPins(): string { root.loadPins(); return "ok" }
    function lastResult(): string { return root.lastOutput }
    // The panel, on the focused monitor (one copy per bar; the shell's router picks).
    function panel(): void { root.summonPanel("") }
    function history(): void { root.summonPanel("history") }
    function pinCount(): int { return root.pins.length }
  }
}
