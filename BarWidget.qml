import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Bar: click opens the panel, scroll wheel changes speed by one step.
// Everything shown comes from the status file the treadctl daemon writes.
Panel {
  id: root
  moduleName: "lukaszkw.treadmill"
  ipcTarget: "lukaszkw.treadmill"

  readonly property string home: Quickshell.env("HOME")
  readonly property string stateHome: Quickshell.env("XDG_STATE_HOME") || (home + "/.local/state")
  readonly property string statusFile: stateHome + "/treadctl/status.json"
  readonly property string cli: home + "/.local/bin/treadctl"

  property var st: null
  readonly property bool fresh: st !== null && (Date.now() / 1000 - (st.updated || 0)) < 20
  readonly property bool connected: fresh && st.connected === true
  readonly property bool moving: connected && st.moving === true
  readonly property var session: connected && st.session ? st.session : null
  readonly property var today: st && st.today ? st.today : ({ distance_m: 0, elapsed_s: 0, steps: 0, kcal: 0, sessions: 0 })
  readonly property var caps: st && st.caps ? st.caps : null
  readonly property bool canControl: caps !== null && caps.control === true
  readonly property var speedLimits: canControl && caps.speed ? caps.speed : null
  readonly property var inclineLimits: canControl && caps.incline ? caps.incline : null
  readonly property real speedStep: caps && caps.speed_step > 0 ? caps.speed_step : 0.5
  readonly property bool hasIncline: st && st.incline !== null && st.incline !== undefined
  readonly property real incline: hasIncline ? st.incline : 0
  readonly property real speed: st && st.speed ? st.speed : 0

  readonly property color fg: root.bar ? root.bar.foreground : "white"
  readonly property color dim: Qt.darker(fg, 1.5)
  readonly property string font: root.bar ? root.bar.fontFamily : Style.font.family

  // ---------- language ----------
  // Follows the Omarchy language. `[ui] language = "pl"` in treadctl's config
  // pins this widget to one language without changing the rest of the shell.
  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }
  readonly property string pinnedLanguage: {
    var code = st && st.ui && typeof st.ui.language === "string" ? st.ui.language : ""
    return /^[a-z]{2,3}(-[A-Za-z]{2})?$/.test(code) ? code : ""
  }
  FileView {
    id: pinnedFile
    path: root.pinnedLanguage !== "" ? String(Qt.resolvedUrl("i18n/" + root.pinnedLanguage + ".json")).replace(/^file:\/\//, "") : ""
    printErrors: false
    blockLoading: true
    watchChanges: true
    onFileChanged: reload()
  }
  readonly property var pinnedStrings: {
    if (root.pinnedLanguage === "") return ({})
    try {
      var parsed = JSON.parse(pinnedFile.text() || "{}")
      return parsed && typeof parsed === "object" ? parsed : ({})
    } catch (e) { return ({}) }
  }
  function t(key) {
    var pinned = root.pinnedStrings[key]
    return typeof pinned === "string" && pinned.length > 0 ? pinned : strings.t(key)
  }
  readonly property var numberLocale: Qt.locale(pinnedLanguage !== "" ? pinnedLanguage : Commons.I18n.formatLocale)

  function num(value, decimals) {
    if (root.pinnedLanguage === "") return Commons.I18n.formatNumber(value, decimals)
    return Number(value).toFixed(decimals).replace(".", root.numberLocale.decimalPoint)
  }
  function count(n) { return Number(n || 0).toLocaleString(root.numberLocale, "f", 0) }
  function km(m) { return num((m || 0) / 1000, 2) + " km" }
  function clock(s) {
    s = Math.max(0, Math.round(s || 0))
    var h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60
    return (h > 0 ? h + ":" + (m < 10 ? "0" : "") : "") + m + ":" + (x < 10 ? "0" : "") + x
  }
  function duration(s) {
    s = Math.max(0, s || 0)
    var total = Math.round(s / 60), h = Math.floor(total / 60), m = total % 60
    return h > 0 ? root.t("label.hoursMinutes").arg(h).arg(m) : root.t("label.minutes").arg(m)
  }
  // Round preset values spread across a range, e.g. 2 3 4 5 6 km/h or 0 3 6 9 %.
  function presets(limits, howMany, skipLowest) {
    if (!limits) return []
    var lo = Math.ceil(limits.min), hi = Math.floor(limits.max), out = []
    if (skipLowest && hi - lo >= howMany) lo += 1
    if (hi <= lo) return [lo]
    if (hi - lo + 1 <= howMany) {
      for (var v = lo; v <= hi; v++) out.push(v)
      return out
    }
    for (var i = 0; i < howMany; i++) {
      var value = Math.round(lo + (hi - lo) * i / (howMany - 1))
      if (out.indexOf(value) < 0) out.push(value)
    }
    return out
  }

  property string label: {
    if (!st) return ""
    var steps = today.steps > 0 ? "  " + root.t("label.stepsShort").arg(count(today.steps)) : ""
    if (session)
      return (moving ? "" : "󰏤 ") + num(speed, 1) + " km/h"
        + (hasIncline && incline > 0 ? "  ⟋" + incline.toFixed(0) + "%" : "")
        + "  " + km(today.distance_m) + "  " + clock(today.elapsed_s) + steps
    if (today.distance_m > 0)
      return km(today.distance_m) + (today.elapsed_s > 0 ? "  " + duration(today.elapsed_s) : "") + steps
    return ""
  }

  implicitWidth: figure.width + figure.anchors.leftMargin + (label !== "" ? button.implicitWidth : figure.anchors.leftMargin)
  implicitHeight: button.implicitHeight

  // ---------- the little walker, drawn with strokes ----------
  property real phase: 0
  Timer {
    interval: 33; repeat: true
    running: root.moving && root.visible
    onTriggered: {
      // cadence: about 1.3 steps/s at 1 km/h and 2.1 at 4 km/h; one cycle is two steps
      var cadence = 1.05 + 0.27 * root.speed
      root.phase = (root.phase + 2 * Math.PI * cadence / 2 * 0.033) % (2 * Math.PI)
    }
  }
  onPhaseChanged: figure.requestPaint()
  onMovingChanged: { if (!moving) phase = 0; figure.requestPaint() }

  Canvas {
    id: figure
    anchors.left: parent.left
    anchors.leftMargin: 12
    anchors.verticalCenter: parent.verticalCenter
    height: Math.round((root.bar ? Style.font.body : 14) * 1.65)
    width: Math.round(height * 0.9)
    property color ink: root.opened && root.bar ? root.bar.urgent : (root.bar ? root.bar.barForeground : "white")
    onInkChanged: requestPaint()
    onPaint: {
      var c = getContext("2d")
      c.reset()
      var s = height / 20, cx = width / 2
      c.strokeStyle = ink; c.fillStyle = ink
      c.lineCap = "round"; c.lineJoin = "round"
      var walking = root.moving, p = root.phase
      var beltY = 19.1 * s

      // the belt under the feet: this is a person on a treadmill, not a stray mark
      c.globalAlpha = 0.55
      c.lineWidth = Math.max(1.2, 1.3 * s)
      c.beginPath(); c.moveTo(cx - 7 * s, beltY); c.lineTo(cx + 7 * s, beltY); c.stroke()

      c.lineWidth = Math.max(1.4, 1.7 * s)
      var bob = walking ? Math.abs(Math.cos(p)) * 0.7 * s : 0
      var lean = walking ? 0.08 : 0
      var hipX = cx, hipY = 10.2 * s - bob
      var shoulderX = cx + 5 * s * Math.sin(lean), shoulderY = hipY - 5 * s
      var limb = 4.1 * s
      function point(x, y, angle, length) { return [x + length * Math.sin(angle), y + length * Math.cos(angle)] }
      function chain(x, y, a) { c.beginPath(); c.moveTo(x, y); c.lineTo(a[0], a[1]); c.lineTo(a[2], a[3]); c.stroke() }
      function leg(thigh, bend) {
        var knee = point(hipX, hipY, thigh, limb)
        var foot = point(knee[0], knee[1], thigh - bend, limb)
        chain(hipX, hipY, [knee[0], knee[1], foot[0], foot[1]])
      }
      function arm(upper, bend) {
        var elbow = point(shoulderX, shoulderY + 0.5 * s, upper, 3 * s)
        var hand = point(elbow[0], elbow[1], upper + bend, 2.8 * s)
        chain(shoulderX, shoulderY + 0.5 * s, [elbow[0], elbow[1], hand[0], hand[1]])
      }

      if (walking) {
        var swing = 0.5
        function walkingLeg(q) { leg(swing * Math.sin(q), 0.9 * Math.max(0, Math.cos(q))) }   // knee bends as the leg comes through
        function walkingArm(q) { arm(-swing * 0.9 * Math.sin(q), 0.6) }
        c.globalAlpha = 0.55; walkingLeg(p + Math.PI); walkingArm(p)       // far leg and arm, dimmed
        c.globalAlpha = 1
        c.beginPath(); c.moveTo(hipX, hipY); c.lineTo(shoulderX, shoulderY); c.stroke()
        walkingLeg(p); walkingArm(p + Math.PI)
      } else {
        // standing: feet apart, arms away from the body, so it reads as a person at a glance
        c.globalAlpha = 1
        leg(0.3, 0); leg(-0.3, 0)
        c.beginPath(); c.moveTo(hipX, hipY); c.lineTo(shoulderX, shoulderY); c.stroke()
        arm(0.85, -0.2); arm(-0.85, 0.2)
      }
      c.globalAlpha = 1
      c.beginPath(); c.arc(shoulderX + (walking ? 0.4 * s : 0), shoulderY - 2.6 * s, 2.1 * s, 0, 2 * Math.PI); c.fill()
    }
    MouseArea {
      anchors.fill: parent
      anchors.margins: -6
      onClicked: root.toggle()
      onWheel: (w) => root.send(["speed", w.angleDelta.y > 0 ? "+" : "-"])
    }
  }

  Process {
    id: reader
    command: ["cat", root.statusFile]
    stdout: StdioCollector {
      onStreamFinished: { try { root.st = JSON.parse(this.text) } catch (e) {} }
    }
  }
  Process { id: sender }
  function send(words) {
    sender.command = [root.cli].concat(words)
    sender.running = true
  }
  Timer {
    interval: 1000; running: true; repeat: true; triggeredOnStart: true
    onTriggered: if (!reader.running) reader.running = true
  }

  WidgetButton {
    id: button
    visible: root.label !== ""
    anchors.left: figure.right
    anchors.top: parent.top
    anchors.bottom: parent.bottom
    bar: root.bar
    text: root.label
    horizontalMargin: 8
    active: root.opened
    onPressed: root.toggle()
    onWheelMoved: function(delta) { root.send(["speed", delta > 0 ? "+" : "-"]) }
  }

  // ---------- small building blocks ----------
  component Plain: Text {
    textFormat: Text.PlainText
    color: root.fg
    font.family: root.font
    font.pixelSize: Style.font.body
  }
  component Tile: Column {
    property string value: ""
    property string caption: ""
    spacing: Style.space(2)
    Plain { text: parent.value; font.pixelSize: Style.font.title; font.bold: true }
    Plain { text: parent.caption; color: root.dim; font.pixelSize: Style.font.caption; font.letterSpacing: 1.1 }
  }
  component Action: Button {
    foreground: root.fg
    fontFamily: root.font
    bordered: true
  }
  component Heading: Item {
    property string title: ""
    property string aside: ""
    width: parent.width
    implicitHeight: header.implicitHeight
    PanelSectionHeader { id: header; text: parent.title; foreground: root.fg }
    Plain {
      anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
      text: parent.aside; font.bold: true
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(400))
    contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(760))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      ScrollView {
        id: scroller
        anchors.fill: parent
        clip: true
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

        Column {
          id: column
          width: scroller.availableWidth
          spacing: Style.space(14)

          // ---------- header ----------
          Row {
            spacing: Style.space(14)
            Plain { text: "󰖃"; font.pixelSize: Style.font.display; anchors.verticalCenter: parent.verticalCenter }
            Column {
              anchors.verticalCenter: parent.verticalCenter
              spacing: Style.space(2)
              Plain { text: root.t("title"); font.pixelSize: Style.font.title; font.bold: true }
              Plain {
                text: !root.fresh ? root.t("state.serviceDown")
                      : root.st.state === "setup-needed" ? root.t("state.setupNeeded")
                      : !root.connected ? root.t("state.disconnected")
                      : root.moving ? (root.hasIncline
                          ? root.t("state.walkingIncline").arg(root.num(root.speed, 1)).arg(root.incline.toFixed(0))
                          : root.t("state.walking").arg(root.num(root.speed, 1)))
                      : root.session ? root.t("state.paused") : root.t("state.ready")
                color: root.dim; font.pixelSize: Style.font.caption; font.bold: true; font.letterSpacing: 1.2
              }
            }
          }

          // ---------- the walk in progress ----------
          PanelSeparator { foreground: root.fg; visible: root.session !== null }
          Grid {
            id: live
            visible: root.session !== null
            width: parent.width
            columns: 4
            columnSpacing: Style.space(10)
            readonly property real cell: (column.width - 30) / 4
            Tile { width: live.cell; value: root.session ? root.km(root.session.distance_m) : ""; caption: root.t("tile.distance") }
            Tile { width: live.cell; value: root.session ? root.clock(root.session.elapsed_s) : ""; caption: root.t("tile.time") }
            Tile { width: live.cell; value: root.session ? root.count(root.session.steps) : ""; caption: root.t("tile.steps"); visible: root.caps !== null && root.caps.steps === true }
            Tile { width: live.cell; value: root.session ? root.count(root.session.kcal) : ""; caption: root.t("tile.kcal") }
          }

          // ---------- start / pause / stop ----------
          PanelSeparator { foreground: root.fg }
          Plain {
            visible: root.connected && !root.canControl
            width: parent.width
            wrapMode: Text.WordWrap
            color: root.dim
            text: root.t("note.readOnly")
          }
          Row {
            visible: root.canControl || !root.connected
            width: parent.width
            spacing: Style.space(8)
            enabled: root.connected && root.canControl
            opacity: enabled ? 1 : 0.4
            Action { width: (column.width - 16) / 3; iconText: "▶"; text: root.t("button.start"); onClicked: root.send(["start"]) }
            Action { width: (column.width - 16) / 3; iconText: "⏸"; text: root.t("button.pause"); onClicked: root.send(["pause"]) }
            Action { width: (column.width - 16) / 3; iconText: "■"; text: root.t("button.stop"); onClicked: root.send(["stop"]) }
          }

          // ---------- speed ----------
          Column {
            visible: root.speedLimits !== null
            width: parent.width
            spacing: Style.space(8)
            enabled: root.connected
            opacity: enabled ? 1 : 0.4
            Heading {
              title: root.t("section.speed")
              aside: root.num(speedSlider.dragging ? speedSlider.liveValue : root.speed, 1) + " km/h"
            }
            Row {
              width: parent.width
              spacing: Style.space(8)
              Action { id: slower; text: "−"; onClicked: root.send(["speed", "-"]) }
              PanelSlider {
                id: speedSlider
                bar: root.bar
                width: parent.width - slower.width - faster.width - Style.space(16)
                anchors.verticalCenter: parent.verticalCenter
                minimum: root.speedLimits ? root.speedLimits.min : 1
                maximum: root.speedLimits ? root.speedLimits.max : 6
                step: root.speedStep
                value: Math.max(minimum, root.speed)
                onReleased: function(v) { root.send(["speed", v.toFixed(1)]) }
              }
              Action { id: faster; text: "+"; onClicked: root.send(["speed", "+"]) }
            }
            Row {
              id: speedPresets
              width: parent.width
              spacing: Style.space(8)
              readonly property var values: root.presets(root.speedLimits, 5, true)
              Repeater {
                model: speedPresets.values
                Action {
                  required property var modelData
                  width: (column.width - speedPresets.spacing * (speedPresets.values.length - 1)) / speedPresets.values.length
                  text: modelData + " km/h"
                  selected: root.moving && Math.abs(root.speed - modelData) < 0.05
                  onClicked: root.send(["speed", modelData + ""])
                }
              }
            }
          }

          // ---------- incline ----------
          Column {
            visible: root.inclineLimits !== null
            width: parent.width
            spacing: Style.space(8)
            enabled: root.connected
            opacity: enabled ? 1 : 0.4
            Heading {
              title: root.t("section.incline")
              aside: (inclineSlider.dragging ? inclineSlider.liveValue : root.incline).toFixed(0) + "%"
            }
            Row {
              width: parent.width
              spacing: Style.space(8)
              Action { id: lower; text: "−"; onClicked: root.send(["incline", "-"]) }
              PanelSlider {
                id: inclineSlider
                bar: root.bar
                width: parent.width - lower.width - higher.width - Style.space(16)
                anchors.verticalCenter: parent.verticalCenter
                minimum: root.inclineLimits ? root.inclineLimits.min : 0
                maximum: root.inclineLimits ? root.inclineLimits.max : 9
                step: root.inclineLimits ? root.inclineLimits.step : 1
                integer: step >= 1
                tickCount: step >= 1 ? Math.min(16, Math.round(maximum - minimum) + 1) : 0
                value: root.incline
                onReleased: function(v) { root.send(["incline", v.toFixed(1)]) }
              }
              Action { id: higher; text: "+"; onClicked: root.send(["incline", "+"]) }
            }
            Row {
              id: inclinePresets
              width: parent.width
              spacing: Style.space(8)
              readonly property var values: root.presets(root.inclineLimits, 4, false)
              Repeater {
                model: inclinePresets.values
                Action {
                  required property var modelData
                  width: (column.width - inclinePresets.spacing * (inclinePresets.values.length - 1)) / inclinePresets.values.length
                  text: modelData + "%"
                  selected: root.connected && Math.round(root.incline) === modelData
                  onClicked: root.send(["incline", modelData + ""])
                }
              }
            }
          }

          // ---------- today ----------
          PanelSeparator { foreground: root.fg }
          Heading { title: root.t("section.today"); aside: root.t("today.sessions").arg(root.today.sessions || 0) }
          Grid {
            id: day
            width: parent.width
            columns: 4
            columnSpacing: Style.space(10)
            readonly property real cell: (column.width - 30) / 4
            Tile { width: day.cell; value: root.km(root.today.distance_m); caption: root.t("tile.distance") }
            Tile { width: day.cell; value: root.duration(root.today.elapsed_s); caption: root.t("tile.time") }
            Tile { width: day.cell; value: root.count(root.today.steps); caption: root.t("tile.steps"); visible: root.today.steps > 0 || (root.caps !== null && root.caps.steps === true) }
            Tile { width: day.cell; value: root.count(root.today.kcal); caption: root.t("tile.kcal") }
          }

          // ---------- week ----------
          PanelSeparator { foreground: root.fg }
          Heading {
            title: root.t("section.week")
            aside: {
              if (!root.st || !root.st.week) return ""
              var sum = 0
              for (var i = 0; i < root.st.week.length; i++) sum += root.st.week[i].distance_m
              return root.km(sum)
            }
          }
          Row {
            id: chart
            width: parent.width
            height: Style.space(110)
            spacing: Style.space(6)
            readonly property var days: root.st && root.st.week ? root.st.week : []
            readonly property real peak: {
              var m = 1
              for (var i = 0; i < days.length; i++) m = Math.max(m, days[i].distance_m)
              return m
            }
            Repeater {
              model: chart.days
              Item {
                required property var modelData
                required property int index
                readonly property bool isToday: index === chart.days.length - 1
                width: (chart.width - 6 * chart.spacing) / 7
                height: chart.height
                Plain {
                  anchors.horizontalCenter: parent.horizontalCenter
                  y: bar.y - height - 2
                  text: modelData.distance_m > 0 ? root.num(modelData.distance_m / 1000, 1) : ""
                  font.pixelSize: Style.font.caption
                }
                Rectangle {
                  id: bar
                  anchors.horizontalCenter: parent.horizontalCenter
                  anchors.bottom: dayName.top; anchors.bottomMargin: 4
                  width: parent.width * 0.6
                  radius: 3
                  height: Math.max(2, (parent.height - 40) * modelData.distance_m / chart.peak)
                  color: parent.isToday ? root.fg : root.dim
                }
                Plain {
                  id: dayName
                  anchors.bottom: parent.bottom
                  anchors.horizontalCenter: parent.horizontalCenter
                  text: parent.isToday ? root.t("week.today")
                        : root.t("day." + new Date(String(modelData.day).substring(0, 10) + "T12:00:00").getDay())
                  color: parent.isToday ? root.fg : root.dim
                  font.pixelSize: Style.font.caption; font.bold: parent.isToday
                }
              }
            }
          }

          // ---------- recent walks ----------
          PanelSeparator { foreground: root.fg }
          PanelSectionHeader { text: root.t("section.recent"); foreground: root.fg }
          Column {
            width: parent.width
            spacing: Style.space(6)
            Repeater {
              model: root.st && root.st.recent ? root.st.recent : []
              Item {
                required property var modelData
                width: column.width
                implicitHeight: when.implicitHeight
                Plain {
                  id: when
                  text: {
                    var start = String(modelData.start)
                    return start.substring(8, 10) + "." + start.substring(5, 7) + "  "
                      + (modelData.source === "manual" ? root.t("recent.manual") : start.substring(11, 16))
                  }
                  color: root.dim
                }
                Plain {
                  anchors.right: parent.right
                  width: parent.width - when.implicitWidth - Style.space(10)
                  horizontalAlignment: Text.AlignRight
                  elide: Text.ElideRight
                  text: root.km(modelData.distance_m)
                        + (modelData.elapsed_s > 0 ? " · " + root.duration(modelData.elapsed_s) : "")
                        + (modelData.steps > 0 ? " · " + root.t("label.steps").arg(root.count(modelData.steps))
                           : modelData.kcal > 0 ? " · " + root.t("label.kcal").arg(root.count(modelData.kcal)) : "")
                }
              }
            }
          }

          Action {
            visible: root.st !== null && typeof root.st.data_dir === "string" && root.st.data_dir !== ""
            width: parent.width
            iconText: "󰉋"
            text: root.t("button.openFolder")
            onClicked: { opener.running = true; root.close() }
          }
          Process { id: opener; command: ["xdg-open", root.st && root.st.data_dir ? root.st.data_dir : root.home] }
        }
      }
    }
  }
}
