import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import Quickshell.Hyprland
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Spacekeeper bar widget: shows the name of the space on this monitor's
// active workspace; click opens the list of spaces. The list also shows
// workspaces with windows that aren't saved as a space yet.
Panel {
  id: root
  moduleName: "io.github.uaziz1.spacekeeper"
  // There is one copy of this widget per monitor's bar, so it registers no
  // IPC of its own (only one copy could own a name). Open it through the
  // shell's router, which picks the copy on the focused monitor:
  //   omarchy-shell shell toggle io.github.uaziz1.spacekeeper
  // or through the service: omarchy-shell spacekeeper panel | history
  ipcTarget: ""
  manageIpc: false

  readonly property string engine: String(Qt.resolvedUrl("bin/spacekeeper")).replace(/^file:\/\//, "")
  readonly property string configPath: (Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config")) + "/omarchy/spacekeeper.toml"

  property var spaces: []        // from `spacekeeper status`: saved spaces and unsaved workspaces
  property bool configExists: false
  // Keyboard cursor. Spaces view: rows first, then the four footer buttons;
  // `part` is the action within a row. History view: -1 is the option, then
  // the versions. A destructive action waits for a second press (confirmKey).
  property int cursor: 0
  property bool cursorActive: false
  property int part: 0           // 0 open, 1 rename, 2 reset, 3 snapshot, 4 delete
  property bool cursorPlaced: false  // moved by the user since the panel opened
  property int hCursor: -1
  property string confirmKey: ""
  readonly property int footerCount: 4
  readonly property bool inFooter: cursor >= spaces.length
  readonly property int footerIndex: cursor - spaces.length
  property int editing: -1       // row whose name is being edited
  property real renamedAt: 0     // the Enter that saves a name must not also open the space
  property string view: "spaces" // "spaces" or "history"
  property var versions: []      // from `spacekeeper history --json`, newest first
  property bool putWindowsBack: true

  readonly property color fg: root.bar ? root.bar.foreground : Commons.Color.foreground

  // How tall the scrolling lists may get on this screen (the rest of the
  // panel and the bar need the remaining height).
  readonly property real screenHeight: {
    var window = root.QsWindow.window
    return window && window.screen ? window.screen.height : 900
  }
  readonly property real listMaxHeight: Math.max(Style.space(180), screenHeight - Style.space(330))
  readonly property real historyMaxHeight: Math.max(Style.space(180), screenHeight - Style.space(470))

  function ensureVisible(flick, y, h) {
    if (y < flick.contentY) flick.contentY = y
    else if (y + h > flick.contentY + flick.height) flick.contentY = y + h - flick.height
  }
  readonly property string fontFamily: root.bar ? root.bar.fontFamily : Style.font.family

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  // The monitor this bar sits on, as the workspaces widget finds it.
  readonly property var monitor: {
    var window = root.QsWindow.window
    var screen = window ? window.screen : null
    return screen ? Hyprland.monitorFor(screen) : Hyprland.focusedMonitor
  }
  readonly property int activeId: monitor && monitor.activeWorkspace ? monitor.activeWorkspace.id : -1
  // What the engine is doing right now ({cmd, args} or {}), from its busy file.
  property var busy: ({})
  readonly property bool isBusy: busy && busy.cmd !== undefined && String(busy.cmd) !== ""
  readonly property bool multiMonitor: {
    for (var i = 1; i < spaces.length; i++) if (spaces[i].block !== spaces[0].block) return true
    return false
  }
  readonly property bool hasSavedSpaces: {
    for (var i = 0; i < spaces.length; i++) if (spaces[i].saved) return true
    return false
  }
  // On the bar a long name is shortened; the tooltip has it in full.
  readonly property string barName: currentName.length > 18 ? currentName.slice(0, 17) + "…" : currentName

  readonly property string currentName: {
    for (var i = 0; i < spaces.length; i++) if (spaces[i].saved && spaces[i].id === activeId) return String(spaces[i].name)
    return ""
  }

  // The service asks for the History view by writing "history" here just
  // before it has the router open the panel; the copy that opens reads and
  // clears it.
  FileView {
    id: viewRequest
    path: (Quickshell.env("XDG_RUNTIME_DIR") || "/tmp") + "/spacekeeper-view"
    printErrors: false
    blockLoading: true
  }

  function takeViewRequest() {
    viewRequest.reload()
    var wanted = String(viewRequest.text() || "").trim()
    if (wanted === "") return
    viewRequest.setText("")
    if (wanted === "history") Qt.callLater(root.showHistory)
  }

  // ------------------------------------------------------------- data

  function refresh() {
    if (statusProc.running) { refreshLater.restart(); return }
    statusProc.running = true
  }

  Timer { id: refreshLater; interval: 400; onTriggered: root.refresh() }

  Process {
    id: statusProc
    command: ["python3", root.engine, "status"]
    stdout: StdioCollector {
      onStreamFinished: {
        try {
          var data = JSON.parse(text)
          var wasInFooter = root.inFooter
          var oldFooterIndex = root.footerIndex
          root.spaces = data.spaces instanceof Array ? data.spaces : []
          root.configExists = data.exists === true
          // The list can arrive just after the panel opens: start the cursor
          // on the current space unless the user has already moved it.
          if (root.opened && !root.cursorPlaced) {
            var active = root.indexOfActive()
            root.cursor = active >= 0 ? active : (root.spaces.length > 0 ? 0 : 1)
            root.part = 0
          } else if (wasInFooter) {
            root.cursor = root.spaces.length + Math.max(0, Math.min(root.footerCount - 1, oldFooterIndex))
          } else if (root.spaces.length === 0) {
            root.cursor = 1  // Save all (Open all is disabled when nothing is saved)
            root.part = 0
          } else {
            if (root.cursor >= root.spaces.length) root.cursor = root.spaces.length - 1
            var parts = root.rowParts(root.spaces[root.cursor])
            if (parts.indexOf(root.part) < 0) root.part = 0
          }
        } catch (e) {}
      }
    }
  }

  FileView {
    path: root.configPath
    watchChanges: true
    printErrors: false
    onFileChanged: { reload(); root.refresh() }
  }

  FileView {
    id: busyFile
    path: (Quickshell.env("XDG_RUNTIME_DIR") || "/tmp") + "/spacekeeper-busy"
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: { try { root.busy = JSON.parse(text() || "{}") || {} } catch (e) { root.busy = {} } }
  }

  function busyText() {
    if (!root.isBusy) return ""
    var what = (busy.args || []).join(" ")
    var labels = {
      up: strings.t("busy.up", "Opening %1"), reset: strings.t("busy.reset", "Reopening %1"),
      snapshot: strings.t("busy.save", "Saving %1"), rename: strings.t("busy.rename", "Renaming %1"),
      swap: strings.t("busy.swap", "Swapping %1"), move: strings.t("busy.move", "Moving %1"),
      "delete": strings.t("busy.delete", "Deleting %1"), remove: strings.t("busy.delete", "Deleting %1"),
      restore: strings.t("busy.restore", "Restoring a version")
    }
    var label = labels[busy.cmd] || strings.t("busy.working", "Working %1")
    return label.arg(what === "" ? strings.t("busy.all", "everything") : what).trim() + "…"
  }

  // The engine touches this after every action, saved or not (a swap of
  // unsaved workspaces changes Hyprland but not the config).
  FileView {
    path: (Quickshell.env("XDG_RUNTIME_DIR") || "/tmp") + "/spacekeeper-changed"
    watchChanges: true
    printErrors: false
    onFileChanged: { reload(); refreshLater.restart(); if (root.view === "history") root.loadHistory() }
  }

  function loadHistory() {
    if (historyProc.running) { historyLater.restart(); return }
    historyProc.running = true
  }

  Timer { id: historyLater; interval: 400; onTriggered: root.loadHistory() }

  Process {
    id: historyProc
    command: ["python3", root.engine, "history", "--json"]
    stdout: StdioCollector {
      onStreamFinished: {
        try {
          var list = JSON.parse(text)
          root.versions = list instanceof Array ? list : []
        } catch (e) {}
      }
    }
  }

  Component.onCompleted: refresh()
  onOpenedChanged: {
    editing = -1
    view = "spaces"
    confirmKey = ""
    if (opened) {
      refresh(); cursorActive = true; cursorPlaced = false; part = 0
      var active = indexOfActive()
      cursor = active >= 0 ? active : (spaces.length > 0 ? 0 : 1)
      takeViewRequest()
    }
  }

  // Keys go to the panel's key catcher; after a rename or a view change, or a
  // click on a control, focus is handed back to it so the keyboard keeps working.
  function refocus() {
    Qt.callLater(function() { if (panel.loadedContent) panel.loadedContent.forceActiveFocus() })
  }
  onEditingChanged: if (editing < 0) refocus()
  onViewChanged: { confirmKey = ""; refocus() }

  Timer { id: confirmTimer; interval: 4000; onTriggered: root.confirmKey = "" }

  // First press arms, second press within 4 s does it.
  function confirmed(key) {
    if (root.confirmKey === key) { root.confirmKey = ""; confirmTimer.stop(); return true }
    root.confirmKey = key
    confirmTimer.restart()
    return false
  }

  // Window counts and unsaved workspaces follow Hyprland while the panel is up.
  Connections {
    target: Hyprland
    function onRawEvent(event) {
      if (!root.opened || !event) return
      var name = String(event.name)
      if (name === "openwindow" || name === "closewindow" || name === "movewindowv2"
          || name === "createworkspacev2" || name === "destroyworkspacev2") refreshLater.restart()
    }
  }

  function indexOfActive() {
    for (var i = 0; i < spaces.length; i++) if (spaces[i].id === activeId) return i
    return -1
  }

  // How the engine finds a row: a space by name, an unsaved workspace by its id.
  function keyOf(space) { return space.saved ? String(space.name) : "#" + Number(space.id) }
  function titleOf(space) {
    return space.saved ? String(space.name) : strings.t("row.workspace", "Workspace %1").arg(space.workspace)
  }

  // ---------------------------------------------------------- actions

  // Actions go through the service so they queue and report in one place.
  function service(args) {
    Quickshell.execDetached(["omarchy-shell", "spacekeeper"].concat(args))
  }

  function openSpace(space) {
    root.close()
    Quickshell.execDetached(["hyprctl", "dispatch", "hl.dsp.focus({ workspace = \"" + Number(space.id) + "\" })"])
    if (space.saved && space.open === 0) service(["up", keyOf(space)])
  }

  function resetSpace(space) {
    if (!confirmed("reset:" + keyOf(space))) return
    root.close()
    service(["reset", keyOf(space)])
  }
  function snapshotSpace(space) { service(["snapshot", keyOf(space)]); refreshLater.restart() }

  // Forgets the space; its windows stay open and its row turns into a "not
  // saved" workspace. History keeps the version before, so it can come back.
  function deleteSpace(space) {
    if (!space.saved || !confirmed("delete:" + keyOf(space))) return
    root.part = 0
    service(["remove", keyOf(space)])
  }

  function startRename(index) { root.editing = root.editing === index ? -1 : index }
  function finishRename(space, name) {
    if (root.nameProblem(space, name) !== "" && String(name || "").trim() !== "") return  // keep editing
    root.editing = -1
    root.renamedAt = Date.now()
    var clean = String(name || "").trim()
    if (clean === "" || (space.saved && clean === String(space.name))) return
    service(["rename", keyOf(space), clean])
  }

  // Dropping a row on another puts it in that place; the rows in between
  // shift along one each (a chain of swaps). Shift+drop swaps just the two.
  function moveSpace(dragged, target) {
    service(["move", keyOf(dragged), keyOf(target)])
  }

  function swapSpaces(dragged, target) {
    service(["swap", keyOf(dragged), keyOf(target)])
  }

  // Ctrl+Up/Down: swap the selected row with the one above or below, on the
  // same monitor. The list is updated at once, so pressing again before the
  // engine reports back acts on the right rows.
  function swapWithNeighbour(dy) {
    root.cursorActive = true
    var other = root.cursor + dy
    if (other < 0 || other >= root.spaces.length) return
    var a = root.spaces[root.cursor], b = root.spaces[other]
    if (Math.floor((a.id - 1) / 10) !== Math.floor((b.id - 1) / 10)) return
    root.swapSpaces(a, b)
    var list = root.spaces.slice()
    list[other] = Object.assign({}, a, { id: b.id, workspace: b.workspace })
    list[root.cursor] = Object.assign({}, b, { id: a.id, workspace: a.workspace })
    root.spaces = list
    root.cursor = other
  }

  function showHistory() { root.view = "history"; root.editing = -1; root.hCursor = -1; root.loadHistory() }
  function showSpaces() { root.view = "spaces" }

  function restoreVersion(version) {
    if (!confirmed("restore:" + version.id)) return
    service([root.putWindowsBack ? "restore" : "restoreKeepWindows", String(version.id)])
  }

  // "22:15" today, "Nov 29 22:15" before that.
  function whenText(iso) {
    var d = new Date(String(iso))
    if (isNaN(d.getTime())) return String(iso)
    var locale = Qt.locale(Commons.I18n.formatLocale)
    var today = new Date()
    var sameDay = d.toDateString() === today.toDateString()
    var time = d.toLocaleTimeString(locale, Locale.ShortFormat)
    return sameDay ? time : d.toLocaleDateString(locale, "MMM d") + " " + time
  }

  // What produced a version, worded here (the engine records it as data;
  // older versions only have English text).
  function eventText(ev, fallback) {
    if (!ev || !ev.kind) return String(fallback || strings.t("event.earlier", "Earlier version"))
    switch (ev.kind) {
    case "saveAll": return strings.t("event.saveAll", "Saved all")
    case "save": return strings.t("event.save", "Saved %1").arg((ev.names || []).join(", "))
    case "saveNew": return strings.t("event.saveNew", "Saved %1 as a space").arg((ev.names || []).join(", "))
    case "rename": return strings.t("event.rename", "Renamed %1 → %2").arg(ev.from).arg(ev.to)
    case "swap": return strings.t("event.swap", "Swapped %1 and %2").arg(ev.a).arg(ev.b)
    case "move": return strings.t("event.move", "Moved %1 to %2").arg(ev.name).arg(ev.to)
    case "delete": return strings.t("event.delete", "Deleted %1").arg(ev.name)
    case "restore": return strings.t("event.restore", "Restored: %1").arg(eventText(ev.of, ev.action))
    case "merged": return strings.tn("event.merged", ev.count).arg(Commons.I18n.formatNumber(ev.count))
      .arg(eventText(ev.first, "")).arg(eventText(ev.last, ""))
    }
    return String(fallback || "")
  }

  // Is this name usable for that space? "" when it is, else why not.
  function nameProblem(space, name) {
    var clean = String(name || "").trim().replace(/\s+/g, " ")
    if (clean === "") return strings.t("rename.empty", "Type a name")
    if (/^#?\d+$/.test(clean)) return strings.t("rename.number", "A name needs letters; numbers mean workspaces")
    for (var i = 0; i < root.spaces.length; i++) {
      var other = root.spaces[i]
      if (other.saved && other.id !== space.id && String(other.name).toLowerCase() === clean.toLowerCase())
        return strings.t("rename.taken", "There is already a space called %1").arg(other.name)
    }
    return ""
  }

  // What restoring a version would change, compared with now.
  function changesLine(version) {
    if (version.id === "now") return spacesLine(version)
    var list = version.changes || []
    if (list.length === 0) return strings.t("history.same", "Same as now")
    var parts = []
    for (var i = 0; i < list.length; i++) {
      var c = list[i]
      if (c.kind === "moved") parts.push(strings.t("change.moved", "%1 %2→%3").arg(c.name).arg(c.from).arg(c.to))
      else if (c.kind === "renamed") parts.push(strings.t("change.renamed", "%1 → %2").arg(c.from).arg(c.to))
      else if (c.kind === "added") parts.push(strings.t("change.added", "+%1").arg(c.name))
      else if (c.kind === "removed") parts.push(strings.t("change.removed", "−%1").arg(c.name))
      else parts.push(strings.t("change.windows", "%1: other windows").arg(c.name))
    }
    return strings.t("history.restoring", "Restoring: %1").arg(parts.join(" · "))
  }

  function spacesLine(version) {
    var parts = []
    var list = version.spaces || []
    for (var i = 0; i < list.length; i++) parts.push(list[i].workspace + " " + list[i].name)
    return parts.join(" · ")
  }

  function openAll() { root.close(); service(["upAll"]) }
  function snapshotAll() { service(["snapshotAll"]); refreshLater.restart() }
  function editConfig() { root.close(); Quickshell.execDetached(["omarchy-launch-editor", root.configPath]) }

  // ---------------------------------------------------------- keyboard

  function moveCursor(dx, dy) {
    root.cursorActive = true
    root.cursorPlaced = true
    root.confirmKey = ""
    if (root.view === "history") {
      if (dy !== 0) root.hCursor = Math.max(-1, Math.min(root.versions.length - 1, root.hCursor + dy))
      return
    }
    if (dy !== 0) {
      root.part = 0
      if (root.inFooter) {
        if (dy < 0 && root.spaces.length > 0) root.cursor = root.spaces.length - 1
      } else {
        root.cursor = Math.max(0, Math.min(root.spaces.length, root.cursor + dy))
      }
    } else if (dx !== 0) {
      if (root.inFooter) {
        root.cursor = root.spaces.length + Math.max(0, Math.min(root.footerCount - 1, root.footerIndex + dx))
      } else {
        var parts = rowParts(root.spaces[root.cursor])
        var at = Math.max(0, parts.indexOf(root.part))
        root.part = parts[Math.max(0, Math.min(parts.length - 1, at + dx))]
      }
    }
  }

  function rowParts(space) { return space && space.saved ? [0, 1, 2, 3, 4] : [0, 1, 3] }

  function activateCursor() {
    if (root.editing >= 0 || Date.now() - root.renamedAt < 500) return
    if (root.view === "history") {
      if (root.hCursor < 0) root.putWindowsBack = !root.putWindowsBack
      else if (root.versions[root.hCursor] && root.versions[root.hCursor].id !== "now") root.restoreVersion(root.versions[root.hCursor])
      return
    }
    if (root.inFooter) {
      var i = root.footerIndex
      if (i === 0 && root.hasSavedSpaces) root.openAll()
      else if (i === 1) root.snapshotAll()
      else if (i === 2 && root.configExists) root.showHistory()
      else if (i === 3 && root.configExists) root.editConfig()
      return
    }
    var space = root.spaces[root.cursor]
    if (!space) return
    if (root.part === 1) root.startRename(root.cursor)
    else if (root.part === 2) root.resetSpace(space)
    else if (root.part === 3) root.snapshotSpace(space)
    else if (root.part === 4) root.deleteSpace(space)
    else root.openSpace(space)
  }

  function rowKey(text, modifiers) {
    if (root.view !== "spaces" || root.inFooter) return
    if (modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)) return
    var space = root.spaces[root.cursor]
    if (!space) return
    var k = String(text || "").toLowerCase()
    if (k === "r") { root.confirmKey = ""; root.startRename(root.cursor) }
    else if (k === "s") { root.confirmKey = ""; root.snapshotSpace(space) }
    else if (k === "f") root.resetKey()
    else if (k === "d") root.deleteKey()
  }

  function resetKey() {
    if (root.view !== "spaces" || root.inFooter) return
    var space = root.spaces[root.cursor]
    if (space && space.saved) { root.cursorActive = true; root.cursorPlaced = true; root.part = 2; root.resetSpace(space) }
  }

  function deleteKey() {
    if (root.view !== "spaces" || root.inFooter) return
    var space = root.spaces[root.cursor]
    if (space && space.saved) { root.cursorActive = true; root.cursorPlaced = true; root.part = 4; root.deleteSpace(space) }
  }

  function hasRowCursor(index, part) {
    return root.view === "spaces" && root.cursorActive && root.editing < 0 && root.cursor === index && root.part === part
  }

  // -------------------------------------------------------------- bar

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.isBusy ? "󰔟" : "󰕰"
    labelText: vertical ? "" : root.barName
    slotSize: root.currentName !== "" && !vertical
      ? Style.bar.iconSlot + Style.space(8) + labelMetrics.advanceWidth
      : Style.bar.iconSlot
    tooltipText: root.isBusy ? root.busyText()
      : strings.t("bar.tooltip", "%1 · click: spaces · right-click: history")
        .arg(root.currentName !== "" ? root.currentName : "Spacekeeper")
    onPressed: function(b) {
      if (b === Qt.RightButton) { root.open(); Qt.callLater(root.showHistory) }
      else root.toggle()
    }
  }

  // The widest time a history row can show, so the column fits it.
  TextMetrics {
    id: timeMetrics
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
    text: root.whenText("2026-12-30T23:59:00")
  }

  TextMetrics {
    id: labelMetrics
    font.family: root.fontFamily
    font.pixelSize: Style.font.body
    text: root.barName
  }

  // ------------------------------------------------------------ panel

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(430))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: PanelKeyCatcher {
      anchors.fill: parent
      implicitHeight: column.implicitHeight
      // While a name is being typed every key goes to the text field.
      blocked: root.editing >= 0
      reorderable: true
      onMoveRequested: function(dx, dy) { root.moveCursor(dx, dy) }
      onReorderRequested: function(dy) { if (root.view === "spaces" && !root.inFooter) root.swapWithNeighbour(dy) }
      onTextKey: function(text, modifiers) { root.rowKey(text, modifiers) }
      onDeleteRequested: root.deleteKey()
      onActivateRequested: root.activateCursor()
      onCloseRequested: {
        if (root.editing >= 0) root.editing = -1
        else if (root.view === "history") root.showSpaces()
        else root.close()
      }
      onTabRequested: function(direction) { root.switchPanel(direction) }

      Column {
        id: column
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Style.space(10)

        Item {
          visible: root.view === "spaces"
          width: parent.width
          implicitHeight: header.implicitHeight

          PanelSectionHeader {
            id: header
            anchors.left: parent.left
            text: strings.t("panel.title", "Spacekeeper")
            foreground: root.fg
            fontFamily: root.fontFamily
          }

          PlainLabel {
            anchors.right: parent.right
            anchors.verticalCenter: header.verticalCenter
            visible: root.isBusy || root.spaces.length > 1
            opacity: root.isBusy ? 0.9 : 0.5
            font.pixelSize: Style.font.caption
            text: root.isBusy ? root.busyText() : strings.t("panel.dragHint", "drag 󰆾 to reorder")
          }
        }

        PlainLabel {
          visible: root.view === "spaces" && root.spaces.length === 0
          width: parent.width
          wrapMode: Text.Wrap
          opacity: 0.7
          text: strings.t("panel.empty", "Nothing saved yet. Arrange your workspaces the way you like them, then press Save all.")
        }

        // Rows scroll when there are more than fit; header and footer stay put.
        Flickable {
          id: spacesScroll
          visible: root.view === "spaces"
          width: parent.width
          height: Math.min(spacesColumn.implicitHeight, root.listMaxHeight)
          contentHeight: spacesColumn.implicitHeight
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          interactive: contentHeight > height
          ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

          // Keep the keyboard cursor's row in view.
          Connections {
            target: root
            function onCursorChanged() {
              var item = spacesRepeater.itemAt(root.cursor)
              if (item) root.ensureVisible(spacesScroll, item.y, item.height)
            }
          }

        Column {
          id: spacesColumn
          width: spacesScroll.width

          spacing: Style.space(2)

          Repeater {
            id: spacesRepeater
            model: root.spaces

            // A row is a drop target; its tile is dragged by the handle onto
            // another row, and the two swap workspaces.
            Item {
              id: row
              required property var modelData
              required property int index
              readonly property bool saved: modelData.saved === true
              readonly property bool here: modelData.id === root.activeId
              readonly property bool editing: root.editing === index
              readonly property bool hot: rowMouse.containsMouse || (root.cursorActive && root.view === "spaces" && root.cursor === index)
              // With several monitors, each monitor's spaces get a heading.
              readonly property bool firstOfMonitor: root.multiMonitor
                && (index === 0 || root.spaces[index - 1].block !== modelData.block)
              readonly property real headerHeight: firstOfMonitor ? Style.space(26) : 0
              width: parent.width
              implicitHeight: Style.space(36) + headerHeight
              z: grip.drag.active ? 10 : 0

              PlainLabel {
                visible: row.firstOfMonitor
                x: Style.space(6)
                y: Style.space(6)
                opacity: 0.6
                font.pixelSize: Style.font.caption
                font.bold: true
                text: String(row.modelData.monitorLabel || "").toUpperCase()
              }

              DropArea {
                id: drop
                anchors.fill: parent
                keys: ["spacekeeper-space"]
                onDropped: function(event) {
                  var source = event.source ? event.source.space : null
                  if (!source || source.id === row.modelData.id) return
                  if (source.block !== row.modelData.block) return  // spaces stay on their monitor
                  if (event.source.swapOnly) root.swapSpaces(source, row.modelData)
                  else root.moveSpace(source, row.modelData)
                }
              }

              // Where a move will land: a line under this row when the dragged
              // space comes from above, over it when it comes from below.
              Rectangle {
                readonly property var source: drop.containsDrag && drop.drag.source ? drop.drag.source : null
                readonly property bool below: source !== null && source.rowIndex < row.index
                visible: source !== null && source.rowIndex !== row.index && !source.swapOnly
                  && source.space.block === row.modelData.block
                z: 20
                x: Style.space(4)
                width: parent.width - Style.space(8)
                height: Math.max(2, Style.space(3))
                radius: height / 2
                color: Commons.Color.accent
                y: below ? parent.height - height / 2 + Style.space(1) : row.headerHeight - height / 2 - Style.space(1)
              }

              Item {
                id: tile
                property var space: row.modelData
                property bool swapOnly: false   // Shift held: swap instead of move
                property int rowIndex: row.index
                y: row.headerHeight
                width: row.width
                height: row.height - row.headerHeight
                Drag.active: grip.drag.active
                Drag.source: tile
                Drag.keys: ["spacekeeper-space"]
                Drag.hotSpot.x: width / 2
                Drag.hotSpot.y: height / 2

                Rectangle {
                  anchors.fill: parent
                  radius: Style.cornerRadius
                  color: grip.drag.active ? Commons.Color.popups.background
                    : row.here ? Style.selectedFillFor(root.fg, Commons.Color.accent)
                    : row.hot ? Style.hoverFillFor(root.fg, Commons.Color.accent) : "transparent"
                  // A swap target gets a box; a move shows the line instead. The
                  // keyboard cursor is a ring, visible on the current row too.
                  border.width: (drop.containsDrag && !grip.drag.active && drop.drag.source && drop.drag.source.swapOnly)
                    || root.hasRowCursor(row.index, 0) ? Math.max(1, Style.space(2)) : 0
                  border.color: Commons.Color.accent
                }

                // The whole row opens the space; controls on top take their own clicks.
                MouseArea {
                  id: rowMouse
                  anchors.fill: parent
                  hoverEnabled: true
                  enabled: !row.editing
                  cursorShape: Qt.PointingHandCursor
                  onClicked: root.openSpace(row.modelData)
                  onEntered: { root.cursorPlaced = true; root.cursor = row.index; root.part = 0 }
                }

                PlainLabel {
                  id: handle
                  anchors.left: parent.left
                  anchors.leftMargin: Style.space(4)
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.space(22)
                  horizontalAlignment: Text.AlignHCenter
                  text: "󰆾"
                  font.pixelSize: Style.font.body
                  opacity: grip.containsMouse || grip.drag.active ? 1 : 0.55

                  MouseArea {
                    id: grip
                    anchors.fill: parent
                    anchors.margins: -Style.space(4)
                    hoverEnabled: true
                    cursorShape: drag.active ? Qt.ClosedHandCursor : Qt.OpenHandCursor
                    drag.target: tile
                    drag.axis: Drag.YAxis
                    preventStealing: true
                    onPositionChanged: function(mouse) { tile.swapOnly = (mouse.modifiers & Qt.ShiftModifier) !== 0 }
                    onReleased: function(mouse) {
                      tile.swapOnly = (mouse.modifiers & Qt.ShiftModifier) !== 0
                      tile.Drag.drop()
                      tile.y = row.headerHeight
                    }
                  }

                  PanelToolTip {
                    visible: grip.containsMouse && !grip.drag.active
                    text: strings.t("row.drag", "Drag to move this space there; the ones in between shift along. Hold Shift when dropping to swap just the two. Ctrl+↑/↓ moves by one.")
                  }
                }

                PlainLabel {
                  id: number
                  anchors.left: handle.right
                  anchors.verticalCenter: parent.verticalCenter
                  width: Style.space(22)
                  horizontalAlignment: Text.AlignHCenter
                  opacity: 0.7
                  text: String(row.modelData.workspace)
                }

                // Name, with the rename button right after it.
                PlainLabel {
                  id: nameLabel
                  visible: !row.editing
                  anchors.left: number.right
                  anchors.leftMargin: Style.space(8)
                  anchors.verticalCenter: parent.verticalCenter
                  width: Math.max(0, Math.min(implicitWidth, actions.x - x - pencil.width - Style.space(12)))
                  elide: Text.ElideRight
                  font.pixelSize: Style.font.body
                  font.italic: !row.saved
                  opacity: row.saved ? 1 : 0.65
                  text: root.titleOf(row.modelData)
                }

                Button {
                  id: pencil
                  visible: !row.editing
                  anchors.left: nameLabel.right
                  anchors.leftMargin: Style.space(2)
                  anchors.verticalCenter: parent.verticalCenter
                  iconText: "󰏫"
                  iconSize: Style.font.bodySmall
                  opacity: row.hot ? 0.9 : 0.4
                  hasCursor: root.hasRowCursor(row.index, 1)
                  tooltipText: row.saved ? strings.t("row.rename", "Rename (r)") : strings.t("row.name", "Name it and save it as a space (r)")
                  foreground: root.fg
                  fontFamily: root.fontFamily
                  onClicked: root.startRename(row.index)
                }

                TextField {
                  id: nameField
                  visible: row.editing
                  anchors.left: number.right
                  anchors.leftMargin: Style.space(4)
                  anchors.right: actions.left
                  anchors.rightMargin: Style.space(6)
                  anchors.verticalCenter: parent.verticalCenter
                  foreground: root.fg
                  font.pixelSize: Style.font.bodySmall
                  verticalPadding: Style.space(3)
                  maximumLength: 40
                  placeholderText: strings.t("row.namePlaceholder", "Name")
                  onVisibleChanged: if (visible) {
                    text = row.saved ? String(row.modelData.name) : ""
                    selectAll()
                    forceActiveFocus()
                  }
                  // Enter saves the name and stops here, so it doesn't open the space.
                  readonly property string problem: root.nameProblem(row.modelData, text)
                  Keys.onReturnPressed: function(event) { event.accepted = true; root.finishRename(row.modelData, text) }
                  Keys.onEnterPressed: function(event) { event.accepted = true; root.finishRename(row.modelData, text) }

                  PanelToolTip {
                    visible: nameField.visible && nameField.problem !== "" && nameField.text !== ""
                    text: nameField.problem
                  }
                  Keys.onEscapePressed: function(event) { event.accepted = true; root.editing = -1 }
                  // Clicking away keeps a usable name; anything else is dropped.
                  onActiveFocusChanged: if (!activeFocus && row.editing) {
                    if (problem === "") root.finishRename(row.modelData, text)
                    else root.editing = -1
                  }
                }

                Row {
                  id: actions
                  anchors.right: parent.right
                  anchors.rightMargin: Style.space(2)
                  anchors.verticalCenter: parent.verticalCenter
                  spacing: Style.space(2)

                  PlainLabel {
                    anchors.verticalCenter: parent.verticalCenter
                    opacity: row.saved ? (row.modelData.open > 0 ? 0.8 : 0.4) : 0.65
                    font.pixelSize: Style.font.caption
                    font.italic: !row.saved
                    text: !row.saved ? strings.t("row.notSaved", "not saved")
                      : row.modelData.open > 0
                        ? strings.tn("row.windows", row.modelData.open).arg(Commons.I18n.formatNumber(row.modelData.open))
                        : strings.t("row.closed", "not open")
                    rightPadding: Style.space(4)
                  }

                  Button {
                    readonly property bool arming: root.confirmKey === "reset:" + root.keyOf(row.modelData)
                    visible: row.saved
                    iconText: "󰑓"
                    text: arming ? strings.t("row.resetConfirm", "Close & reopen?") : ""
                    bordered: arming
                    accent: arming ? Commons.Color.urgent : Commons.Color.accent
                    hasCursor: root.hasRowCursor(row.index, 2)
                    tooltipText: arming ? "" : strings.t("row.reset", "Reopen fresh (f): close its windows and open them again as saved")
                    foreground: root.fg
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    onClicked: root.resetSpace(row.modelData)
                  }

                  Button {
                    iconText: "󰆓"
                    hasCursor: root.hasRowCursor(row.index, 3)
                    tooltipText: row.saved
                      ? strings.t("row.snapshot", "Save (s): remember what is open on it now")
                      : strings.t("row.save", "Save it as a space (s)")
                    foreground: root.fg
                    fontFamily: root.fontFamily
                    onClicked: root.snapshotSpace(row.modelData)
                  }

                  Button {
                    readonly property bool arming: root.confirmKey === "delete:" + root.keyOf(row.modelData)
                    visible: row.saved
                    iconText: "󰆴"
                    text: arming ? strings.t("row.deleteConfirm", "Delete?") : ""
                    bordered: arming
                    accent: arming ? Commons.Color.urgent : Commons.Color.accent
                    hasCursor: root.hasRowCursor(row.index, 4)
                    tooltipText: arming ? "" : strings.t("row.delete", "Delete (d): forget this space. Its windows stay open, and History can bring it back")
                    foreground: root.fg
                    fontFamily: root.fontFamily
                    fontSize: Style.font.caption
                    onClicked: root.deleteSpace(row.modelData)
                  }
                }
              }
            }
          }
        }
        }

        // ------------------------------------------------------ history view

        Button {
          id: backButton
          visible: root.view === "history"
          iconText: "󰁍"
          text: strings.t("history.back", "Spacekeeper")
          foreground: root.fg
          fontFamily: root.fontFamily
          fontSize: Style.font.bodySmall
          onClicked: root.showSpaces()
        }

        // What a restore does with the windows that are open now.
        Toggle {
          visible: root.view === "history"
          width: parent.width
          checked: root.putWindowsBack
          label: strings.t("history.moveWindows", "Move open windows too")
          description: root.putWindowsBack
            ? strings.t("history.moveWindowsOn", "Restoring also moves your open windows to the workspaces they had in that version.")
            : strings.t("history.moveWindowsOff", "Restoring only changes the saved setup; open windows stay where they are.")
          foreground: root.fg
          fontFamily: root.fontFamily
          titleSize: Style.font.body
          hasCursor: root.view === "history" && root.cursorActive && root.hCursor === -1
          onClicked: { root.hCursor = -1; root.putWindowsBack = !root.putWindowsBack; root.refocus() }
        }

        PlainLabel {
          visible: root.view === "history"
          width: parent.width
          wrapMode: Text.Wrap
          opacity: 0.7
          font.pixelSize: Style.font.caption
          text: strings.t("history.undoHint", "Restoring saves the current setup first, so you can undo it from this list.")
        }

        Flickable {
          id: historyScroll
          visible: root.view === "history"
          width: parent.width
          height: Math.min(historyColumn.implicitHeight, root.historyMaxHeight)
          contentHeight: historyColumn.implicitHeight
          clip: true
          boundsBehavior: Flickable.StopAtBounds
          interactive: contentHeight > height
          ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

          Connections {
            target: root
            function onHCursorChanged() {
              var item = historyRepeater.itemAt(root.hCursor)
              if (item) root.ensureVisible(historyScroll, item.y, item.height)
              else if (root.hCursor < 0) historyScroll.contentY = 0
            }
          }

        Column {
          id: historyColumn
          width: historyScroll.width

          spacing: Style.space(2)

          PlainLabel {
            visible: root.versions.length <= 1
            width: parent.width
            wrapMode: Text.Wrap
            opacity: 0.7
            text: strings.t("history.empty", "No earlier versions yet. Every save, rename, move, swap and delete keeps one (the last 10 are kept).")
          }

          Repeater {
            id: historyRepeater
            model: root.view === "history" ? root.versions : []

            Item {
              id: version
              required property var modelData
              required property int index
              readonly property bool current: modelData.id === "now"
              width: parent.width
              implicitHeight: versionText.implicitHeight + Style.space(12)

              Rectangle {
                anchors.fill: parent
                radius: Style.cornerRadius
                color: version.current ? Style.selectedFillFor(root.fg, Commons.Color.accent)
                  : versionMouse.containsMouse ? Style.hoverFillFor(root.fg, Commons.Color.accent) : "transparent"
                border.width: root.cursorActive && root.hCursor === version.index ? Math.max(1, Style.space(2)) : 0
                border.color: Commons.Color.accent
              }

              MouseArea {
                id: versionMouse
                anchors.fill: parent
                hoverEnabled: true
                onEntered: root.hCursor = version.index

                PanelToolTip {
                  visible: versionMouse.containsMouse
                  text: root.spacesLine(version.modelData)
                }
              }

              PlainLabel {
                id: when
                anchors.left: parent.left
                anchors.leftMargin: Style.space(8)
                anchors.top: parent.top
                anchors.topMargin: Style.space(6)
                width: timeMetrics.advanceWidth + Style.space(12)
                opacity: 0.7
                text: root.whenText(version.modelData.time)
              }

              Column {
                id: versionText
                anchors.left: when.right
                anchors.right: restoreButton.left
                anchors.rightMargin: Style.space(6)
                anchors.top: parent.top
                anchors.topMargin: Style.space(6)
                spacing: Style.space(2)

                PlainLabel {
                  width: parent.width
                  elide: Text.ElideRight
                  font.pixelSize: Style.font.body
                  text: root.eventText(version.modelData.event, version.modelData.action)
                }

                PlainLabel {
                  width: parent.width
                  elide: Text.ElideRight
                  opacity: 0.55
                  font.pixelSize: Style.font.caption
                  text: root.changesLine(version.modelData)
                }
              }

              PlainLabel {
                visible: version.current
                anchors.right: parent.right
                anchors.rightMargin: Style.space(10)
                anchors.verticalCenter: parent.verticalCenter
                opacity: 0.6
                font.pixelSize: Style.font.caption
                font.italic: true
                text: strings.t("history.current", "now")
              }

              Button {
                id: restoreButton
                readonly property bool arming: root.confirmKey === "restore:" + version.modelData.id
                visible: !version.current
                anchors.right: parent.right
                anchors.rightMargin: Style.space(4)
                anchors.verticalCenter: parent.verticalCenter
                iconText: "󰦛"
                text: arming ? strings.t("history.restoreConfirm", "Restore?") : strings.t("history.restore", "Restore")
                bordered: true
                accent: arming ? Commons.Color.urgent : Commons.Color.accent
                hasCursor: root.cursorActive && root.hCursor === version.index
                foreground: root.fg
                fontFamily: root.fontFamily
                fontSize: Style.font.bodySmall
                onClicked: root.restoreVersion(version.modelData)
              }
            }
          }
        }
        }

        PanelSeparator { visible: root.view === "spaces"; foreground: root.fg }

        Item {
          id: footer
          visible: root.view === "spaces"
          width: parent.width
          implicitHeight: footerButtons.implicitHeight

          Row {
            id: footerButtons
            anchors.left: parent.left
            spacing: Style.space(6)

            Button {
              enabled: root.hasSavedSpaces
              hasCursor: root.cursorActive && root.view === "spaces" && root.cursor === root.spaces.length
              CursorRing { shown: parent.hasCursor }
              iconText: "󰐊"
              text: strings.t("footer.openAll", "Open all")
              bordered: true
              foreground: root.fg
              fontFamily: root.fontFamily
              fontSize: Style.font.bodySmall
              onClicked: root.openAll()
            }
            Button {
              hasCursor: root.cursorActive && root.view === "spaces" && root.cursor === root.spaces.length + 1
              CursorRing { shown: parent.hasCursor }
              iconText: "󰆓"
              text: strings.t("footer.snapshotAll", "Save all")
              bordered: true
              foreground: root.fg
              fontFamily: root.fontFamily
              fontSize: Style.font.bodySmall
              onClicked: root.snapshotAll()
            }
            Button {
              enabled: root.configExists
              hasCursor: root.cursorActive && root.view === "spaces" && root.cursor === root.spaces.length + 2
              CursorRing { shown: parent.hasCursor }
              iconText: "󰋚"
              text: strings.t("footer.history", "History")
              bordered: true
              foreground: root.fg
              fontFamily: root.fontFamily
              fontSize: Style.font.bodySmall
              onClicked: root.showHistory()
            }
          }

          Button {
            anchors.right: parent.right
            anchors.verticalCenter: footerButtons.verticalCenter
            enabled: root.configExists
            hasCursor: root.cursorActive && root.view === "spaces" && root.cursor === root.spaces.length + 3
            CursorRing { shown: parent.hasCursor }
            iconText: "󰈙"
            tooltipText: strings.t("footer.edit", "Edit the config file")
            foreground: root.fg
            fontFamily: root.fontFamily
            onClicked: root.editConfig()
          }
        }
      }
    }
  }

  // The keyboard cursor on a button: an accent ring just outside it (a
  // bordered button's own hover fill is too faint to follow).
  component CursorRing: Rectangle {
    property bool shown: false
    visible: shown
    anchors.fill: parent
    anchors.margins: -Style.space(3)
    radius: Style.cornerRadius + Style.space(3)
    color: "transparent"
    border.width: Math.max(1, Style.space(2))
    border.color: Commons.Color.accent
  }

  component PlainLabel: Text {
    textFormat: Text.PlainText
    color: root.fg
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
  }
}
