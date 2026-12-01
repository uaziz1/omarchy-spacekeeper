import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Hyprland
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Spacekeeper bar widget: shows the name of the space on this monitor's
// active workspace; click opens the list of spaces.
Panel {
  id: root
  moduleName: "io.github.uaziz1.spacekeeper"
  ipcTarget: "spacekeeper.panel"

  readonly property string engine: String(Qt.resolvedUrl("bin/spacekeeper")).replace(/^file:\/\//, "")
  readonly property string configPath: (Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config")) + "/omarchy/spacekeeper.toml"

  property var spaces: []        // from `spacekeeper status`
  property bool configExists: false
  property int cursor: 0
  property bool cursorActive: false

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  // The monitor this bar sits on, as the workspaces widget finds it.
  readonly property var monitor: {
    var window = root.QsWindow.window
    var screen = window ? window.screen : null
    return screen ? Hyprland.monitorFor(screen) : Hyprland.focusedMonitor
  }
  readonly property int activeId: monitor && monitor.activeWorkspace ? monitor.activeWorkspace.id : -1
  readonly property string currentName: {
    for (var i = 0; i < spaces.length; i++) if (spaces[i].id === activeId) return String(spaces[i].name)
    return ""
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

  Component.onCompleted: refresh()
  onOpenedChanged: if (opened) { refresh(); cursorActive = false; cursor = Math.max(0, indexOfActive()) }

  // Window counts only matter while the panel is up.
  Connections {
    target: Hyprland
    function onRawEvent(event) {
      if (!root.opened || !event) return
      var name = String(event.name)
      if (name === "openwindow" || name === "closewindow" || name === "movewindowv2") refreshLater.restart()
    }
  }

  function indexOfActive() {
    for (var i = 0; i < spaces.length; i++) if (spaces[i].id === activeId) return i
    return -1
  }

  // ---------------------------------------------------------- actions

  // Actions go through the service so they queue and report in one place.
  function service(args) {
    Quickshell.execDetached(["omarchy-shell", "spacekeeper"].concat(args))
  }

  function openSpace(space) {
    root.close()
    Quickshell.execDetached(["hyprctl", "dispatch", "hl.dsp.focus({ workspace = \"" + Number(space.id) + "\" })"])
    if (space.open === 0) service(["up", String(space.name)])
  }

  function resetSpace(space) { root.close(); service(["reset", String(space.name)]) }
  function snapshotSpace(space) { service(["snapshot", String(space.name)]); refreshLater.restart() }
  function openAll() { root.close(); service(["upAll"]) }
  function snapshotAll() { service(["snapshotAll"]); refreshLater.restart() }
  function editConfig() { root.close(); Quickshell.execDetached(["omarchy-launch-editor", root.configPath]) }

  function moveCursor(delta) {
    if (spaces.length === 0) return
    if (!cursorActive) { cursorActive = true; return }
    cursor = Math.max(0, Math.min(spaces.length - 1, cursor + delta))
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
    font.family: root.bar ? root.bar.fontFamily : Style.font.family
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
    contentWidth: panel.fittedContentWidth(Style.space(380))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: PanelKeyCatcher {
      anchors.fill: parent
      implicitHeight: column.implicitHeight
      onMoveRequested: function(dx, dy) { if (dy !== 0) root.moveCursor(dy) }
      onActivateRequested: if (root.cursorActive && root.spaces[root.cursor]) root.openSpace(root.spaces[root.cursor])
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      Column {
        id: column
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Style.space(10)

        PanelSectionHeader {
          text: strings.t("panel.title", "Spaces")
          foreground: root.bar.foreground
          fontFamily: root.bar.fontFamily
        }

        PlainLabel {
          visible: root.spaces.length === 0
          width: parent.width
          wrapMode: Text.Wrap
          opacity: 0.7
          text: strings.t("panel.empty", "Nothing saved yet. Arrange your workspaces the way you like them, then press Snapshot all.")
        }

        Column {
          width: parent.width
          spacing: Style.space(4)

          Repeater {
            model: root.spaces

            Item {
              id: row
              required property var modelData
              required property int index
              readonly property bool here: modelData.id === root.activeId
              width: parent.width
              implicitHeight: openButton.implicitHeight

              Button {
                id: openButton
                anchors.left: parent.left
                anchors.right: actions.left
                anchors.rightMargin: Style.space(6)
                leftAlign: true
                text: row.modelData.workspace + "   " + row.modelData.name
                foreground: root.bar.foreground
                fontFamily: root.bar.fontFamily
                fontSize: Style.font.bodySmall
                active: row.here
                hasCursor: root.cursorActive && root.cursor === row.index
                tooltipText: row.modelData.open > 0
                  ? strings.t("row.goTo", "Go to this space")
                  : strings.t("row.open", "Open this space")
                onClicked: root.openSpace(row.modelData)
                onHovered: function(h) { if (h) { root.cursorActive = true; root.cursor = row.index } }
              }

              Row {
                id: actions
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                spacing: Style.space(4)

                PlainLabel {
                  anchors.verticalCenter: parent.verticalCenter
                  opacity: row.modelData.open > 0 ? 0.8 : 0.4
                  font.pixelSize: Style.font.caption
                  text: row.modelData.open > 0
                    ? strings.t("row.openCount", "%1 open").arg(Commons.I18n.formatNumber(row.modelData.open))
                    : strings.t("row.closed", "closed")
                  rightPadding: Style.space(4)
                }

                Button {
                  iconText: "󰑓"
                  tooltipText: strings.t("row.reset", "Reset: close its windows and open them again")
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  onClicked: root.resetSpace(row.modelData)
                }

                Button {
                  iconText: "󰄀"
                  tooltipText: strings.t("row.snapshot", "Snapshot: save what is open on it now")
                  foreground: root.bar.foreground
                  fontFamily: root.bar.fontFamily
                  onClicked: root.snapshotSpace(row.modelData)
                }
              }
            }
          }
        }

        PanelSeparator { foreground: root.bar.foreground }

        Row {
          id: footer
          width: parent.width
          spacing: Style.space(6)
          readonly property real cell: (width - spacing * 2) / 3

          Button {
            width: footer.cell
            enabled: root.spaces.length > 0
            iconText: "󰐊"
            text: strings.t("footer.openAll", "Open all")
            bordered: true
            foreground: root.bar.foreground
            fontFamily: root.bar.fontFamily
            fontSize: Style.font.bodySmall
            onClicked: root.openAll()
          }
          Button {
            width: footer.cell
            iconText: "󰄀"
            text: strings.t("footer.snapshotAll", "Snapshot all")
            bordered: true
            foreground: root.bar.foreground
            fontFamily: root.bar.fontFamily
            fontSize: Style.font.bodySmall
            onClicked: root.snapshotAll()
          }
          Button {
            width: footer.cell
            enabled: root.configExists
            iconText: "󰏫"
            text: strings.t("footer.edit", "Edit")
            bordered: true
            foreground: root.bar.foreground
            fontFamily: root.bar.fontFamily
            fontSize: Style.font.bodySmall
            onClicked: root.editConfig()
          }
        }
      }
    }
  }

  component PlainLabel: Text {
    textFormat: Text.PlainText
    color: root.bar ? root.bar.foreground : Commons.Color.foreground
    font.family: root.bar ? root.bar.fontFamily : Style.font.family
    font.pixelSize: Style.font.bodySmall
  }
}
