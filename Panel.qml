import QtQuick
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
  ipcTarget: "spacekeeper.panel"
  manageIpc: false  // our own handler below adds `history`

  readonly property string engine: String(Qt.resolvedUrl("bin/spacekeeper")).replace(/^file:\/\//, "")
  readonly property string configPath: (Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config")) + "/omarchy/spacekeeper.toml"

  property var spaces: []        // from `spacekeeper status`: saved spaces and unsaved workspaces
  property bool configExists: false
  property int cursor: 0
  property bool cursorActive: false
  property int editing: -1       // row whose name is being edited
  property real renamedAt: 0     // the Enter that saves a name must not also open the space
  property string view: "spaces" // "spaces" or "history"
  property var versions: []      // from `spacekeeper history --json`, newest first
  property bool putWindowsBack: true

  readonly property color fg: root.bar ? root.bar.foreground : Commons.Color.foreground
  readonly property string fontFamily: root.bar ? root.bar.fontFamily : Style.font.family

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  // The monitor this bar sits on, as the workspaces widget finds it.
  readonly property var monitor: {
    var window = root.QsWindow.window
    var screen = window ? window.screen : null
    return screen ? Hyprland.monitorFor(screen) : Hyprland.focusedMonitor
  }
  readonly property int activeId: monitor && monitor.activeWorkspace ? monitor.activeWorkspace.id : -1
  readonly property string currentName: {
    for (var i = 0; i < spaces.length; i++) if (spaces[i].saved && spaces[i].id === activeId) return String(spaces[i].name)
    return ""
  }

  ShellIpc {
    target: "spacekeeper.panel"
    function open(): void { root.open() }
    function close(): void { root.close() }
    function show(): void { root.open() }
    function hide(): void { root.close() }
    function toggle(): void { root.toggle() }
    // Open the panel on its History view.
    function history(): void { root.open(); Qt.callLater(root.showHistory) }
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
          root.spaces = data.spaces instanceof Array ? data.spaces : []
          root.configExists = data.exists === true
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
    if (opened) { refresh(); cursorActive = false; cursor = Math.max(0, indexOfActive()) }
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

  function resetSpace(space) { root.close(); service(["reset", keyOf(space)]) }
  function snapshotSpace(space) { service(["snapshot", keyOf(space)]); refreshLater.restart() }

  function startRename(index) { root.editing = root.editing === index ? -1 : index }
  function finishRename(space, name) {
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
    if (!root.cursorActive) { root.cursorActive = true; return }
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

  function showHistory() { root.view = "history"; root.editing = -1; root.loadHistory() }
  function showSpaces() { root.view = "spaces" }

  function restoreVersion(version) {
    service([root.putWindowsBack ? "restore" : "restoreKeepWindows", String(version.id)])
  }

  // "22:15" today, "Nov 29 22:15" before that.
  function whenText(iso) {
    var d = new Date(String(iso))
    if (isNaN(d.getTime())) return String(iso)
    var locale = Qt.locale(Commons.I18n.formatLocale)
    var today = new Date()
    var sameDay = d.toDateString() === today.toDateString()
    return sameDay ? d.toLocaleTimeString(locale, "HH:mm") : d.toLocaleString(locale, "MMM d HH:mm")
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

  function moveCursor(delta) {
    if (spaces.length === 0) return
    if (!cursorActive) { cursorActive = true; return }
    cursor = Math.max(0, Math.min(spaces.length - 1, cursor + delta))
  }

  function activateCursor() {
    if (root.editing >= 0 || Date.now() - root.renamedAt < 500) return
    if (root.cursorActive && root.spaces[root.cursor]) root.openSpace(root.spaces[root.cursor])
  }

  // -------------------------------------------------------------- bar

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "󰕰"
    labelText: vertical ? "" : root.currentName
    slotSize: root.currentName !== "" && !vertical
      ? Style.bar.iconSlot + Style.space(8) + labelMetrics.advanceWidth
      : Style.bar.iconSlot
    tooltipText: root.currentName !== "" ? "" : strings.t("bar.tooltip", "Spacekeeper")
    onPressed: function(b) {
      if (b === Qt.RightButton) root.snapshotAll()
      else root.toggle()
    }
  }

  TextMetrics {
    id: labelMetrics
    font.family: root.fontFamily
    font.pixelSize: Style.font.body
    text: root.currentName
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
      onMoveRequested: function(dx, dy) { if (dy !== 0 && root.view === "spaces") root.moveCursor(dy) }
      onReorderRequested: function(dy) { if (root.view === "spaces") root.swapWithNeighbour(dy) }
      onTextKey: function(text, modifiers) { if (text === "r" && root.cursorActive) root.startRename(root.cursor) }
      onActivateRequested: if (root.view === "spaces") root.activateCursor()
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
            text: strings.t("panel.title", "Spaces")
            foreground: root.fg
            fontFamily: root.fontFamily
          }

          PlainLabel {
            anchors.right: parent.right
            anchors.verticalCenter: header.verticalCenter
            visible: root.spaces.length > 1
            opacity: 0.5
            font.pixelSize: Style.font.caption
            text: strings.t("panel.dragHint", "drag 󰆾 to move · Shift+drag to swap")
          }
        }

        PlainLabel {
          visible: root.view === "spaces" && root.spaces.length === 0
          width: parent.width
          wrapMode: Text.Wrap
          opacity: 0.7
          text: strings.t("panel.empty", "Nothing saved yet. Arrange your workspaces the way you like them, then press Snapshot all.")
        }

        Column {
          visible: root.view === "spaces"
          width: parent.width
          spacing: Style.space(2)

          Repeater {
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
              readonly property bool hot: rowMouse.containsMouse || (root.cursorActive && root.cursor === index)
              width: parent.width
              implicitHeight: Style.space(36)
              z: grip.drag.active ? 10 : 0

              DropArea {
                id: drop
                anchors.fill: parent
                keys: ["spacekeeper-space"]
                onDropped: function(event) {
                  var source = event.source ? event.source.space : null
                  if (!source || source.id === row.modelData.id) return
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
                z: 20
                x: Style.space(4)
                width: parent.width - Style.space(8)
                height: Math.max(2, Style.space(3))
                radius: height / 2
                color: Commons.Color.accent
                y: below ? parent.height - height / 2 + Style.space(1) : -height / 2 - Style.space(1)
              }

              Item {
                id: tile
                property var space: row.modelData
                property bool swapOnly: false   // Shift held: swap instead of move
                property int rowIndex: row.index
                width: row.width
                height: row.height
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
                  // A swap target gets a box; a move shows the line instead.
                  border.width: drop.containsDrag && !grip.drag.active && drop.drag.source && drop.drag.source.swapOnly
                    ? Math.max(1, Style.space(2)) : 0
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
                  onEntered: { root.cursorActive = true; root.cursor = row.index }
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
                    onPositionChanged: function(mouse) { tile.swapOnly = (mouse.modifiers & Qt.ShiftModifier) !== 0 }
                    onReleased: function(mouse) {
                      tile.swapOnly = (mouse.modifiers & Qt.ShiftModifier) !== 0
                      tile.Drag.drop()
                      tile.y = 0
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
                  width: Math.min(implicitWidth, actions.x - x - pencil.width - Style.space(12))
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
                  tooltipText: row.saved ? strings.t("row.rename", "Rename (r)") : strings.t("row.name", "Name it and save it as a space")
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
                  Keys.onReturnPressed: function(event) { event.accepted = true; root.finishRename(row.modelData, text) }
                  Keys.onEnterPressed: function(event) { event.accepted = true; root.finishRename(row.modelData, text) }
                  Keys.onEscapePressed: function(event) { event.accepted = true; root.editing = -1 }
                  onActiveFocusChanged: if (!activeFocus && row.editing) root.editing = -1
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
                        ? strings.t("row.openCount", "%1 open").arg(Commons.I18n.formatNumber(row.modelData.open))
                        : strings.t("row.closed", "closed")
                    rightPadding: Style.space(4)
                  }

                  Button {
                    visible: row.saved
                    iconText: "󰑓"
                    tooltipText: strings.t("row.reset", "Reset: close its windows and open them again")
                    foreground: root.fg
                    fontFamily: root.fontFamily
                    onClicked: root.resetSpace(row.modelData)
                  }

                  Button {
                    iconText: "󰄀"
                    tooltipText: row.saved
                      ? strings.t("row.snapshot", "Snapshot: save what is open on it now")
                      : strings.t("row.save", "Save it as a space")
                    foreground: root.fg
                    fontFamily: root.fontFamily
                    onClicked: root.snapshotSpace(row.modelData)
                  }
                }
              }
            }
          }
        }

        // ------------------------------------------------------ history view

        Item {
          visible: root.view === "history"
          width: parent.width
          implicitHeight: Math.max(backButton.implicitHeight, windowsToggle.implicitHeight)

          Button {
            id: backButton
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            iconText: "󰁍"
            text: strings.t("history.back", "Spaces")
            foreground: root.fg
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            onClicked: root.showSpaces()
          }

          Row {
            id: windowsToggle
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            spacing: Style.space(8)

            PlainLabel {
              anchors.verticalCenter: parent.verticalCenter
              opacity: 0.8
              text: strings.t("history.putWindowsBack", "Put windows back")
            }

            ToggleSwitch {
              anchors.verticalCenter: parent.verticalCenter
              checked: root.putWindowsBack
              foreground: root.fg
              onToggled: root.putWindowsBack = !root.putWindowsBack
            }
          }
        }

        PlainLabel {
          visible: root.view === "history"
          width: parent.width
          wrapMode: Text.Wrap
          opacity: 0.55
          font.pixelSize: Style.font.caption
          text: root.putWindowsBack
            ? strings.t("history.hintWindows", "Restoring saves the current setup first, so you can undo it here. Open windows move back to their old workspaces.")
            : strings.t("history.hint", "Restoring saves the current setup first, so you can undo it here. Open windows stay where they are.")
        }

        Column {
          visible: root.view === "history"
          width: parent.width
          spacing: Style.space(2)

          PlainLabel {
            visible: root.versions.length <= 1
            width: parent.width
            wrapMode: Text.Wrap
            opacity: 0.7
            text: strings.t("history.empty", "No earlier versions yet. Every snapshot, rename, move and swap saves one (the last 10 are kept).")
          }

          Repeater {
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
              }

              MouseArea {
                id: versionMouse
                anchors.fill: parent
                hoverEnabled: true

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
                width: Style.space(84)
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
                  text: version.modelData.action
                }

                PlainLabel {
                  width: parent.width
                  elide: Text.ElideRight
                  opacity: 0.55
                  font.pixelSize: Style.font.caption
                  text: root.spacesLine(version.modelData)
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
                text: strings.t("history.current", "current")
              }

              Button {
                id: restoreButton
                visible: !version.current
                anchors.right: parent.right
                anchors.rightMargin: Style.space(4)
                anchors.verticalCenter: parent.verticalCenter
                iconText: "󰦛"
                text: strings.t("history.restore", "Restore")
                bordered: true
                foreground: root.fg
                fontFamily: root.fontFamily
                fontSize: Style.font.bodySmall
                onClicked: root.restoreVersion(version.modelData)
              }
            }
          }
        }

        PanelSeparator { visible: root.view === "spaces"; foreground: root.fg }

        Row {
          id: footer
          visible: root.view === "spaces"
          width: parent.width
          spacing: Style.space(6)
          readonly property real cell: (width - spacing * 3) / 4

          Button {
            width: footer.cell
            enabled: root.configExists
            iconText: "󰐊"
            text: strings.t("footer.openAll", "Open all")
            bordered: true
            foreground: root.fg
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            onClicked: root.openAll()
          }
          Button {
            width: footer.cell
            iconText: "󰄀"
            text: strings.t("footer.snapshotAll", "Snapshot all")
            bordered: true
            foreground: root.fg
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            onClicked: root.snapshotAll()
          }
          Button {
            width: footer.cell
            enabled: root.configExists
            iconText: "󰋚"
            text: strings.t("footer.history", "History")
            bordered: true
            foreground: root.fg
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            onClicked: root.showHistory()
          }
          Button {
            width: footer.cell
            enabled: root.configExists
            iconText: "󰈙"
            text: strings.t("footer.edit", "Edit file")
            bordered: true
            foreground: root.fg
            fontFamily: root.fontFamily
            fontSize: Style.font.bodySmall
            onClicked: root.editConfig()
          }
        }
      }
    }
  }

  component PlainLabel: Text {
    textFormat: Text.PlainText
    color: root.fg
    font.family: root.fontFamily
    font.pixelSize: Style.font.bodySmall
  }
}
