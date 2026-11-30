import QtQuick
import QtQuick.Layouts

Rectangle {
    id: bar
    objectName: "vtolPlaybackBar"
    readonly property var playback: vtolAnalysis.playback
    readonly property var display: vtolAnalysis.flowDisplay
    readonly property bool flow: playback.kind === "flow"
    readonly property bool canPlay: !flow || display.hasStreamlines
    visible: playback.active
    width: Math.min(600, parent.width - 24)
    height: controls.implicitHeight + 18
    radius: 10
    color: Theme.cBgCard
    border.color: Theme.cDivider

    component Caption: Text {
        color: Theme.cTextSec
        font.family: Theme.font
        font.pixelSize: Theme.smallSize
        elide: Text.ElideRight
    }

    MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons; onWheel: wheel => wheel.accepted = true }
    ColumnLayout {
        id: controls
        anchors.fill: parent
        anchors.margins: 9
        spacing: 3
        RowLayout {
            Layout.fillWidth: true
            Icon { name: "motion"; size: 18; color: Theme.cAccent }
            Caption { text: bar.playback.title; Layout.fillWidth: true; font.bold: true; color: Theme.cText }
            Caption { visible: bar.playback.warning; text: qsTr("见报告说明"); color: Theme.cError; font.pixelSize: 11 }
            IconBtn { icon: "close"; implicitHeight: 24; tip: qsTr("退出三维回放"); onClicked: vtolAnalysis.closePlayback() }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: bar.flow
            spacing: 4
            Repeater {
                model: bar.display.views
                delegate: ToolBtn {
                    required property var modelData
                    objectName: "vtolFlowView_" + modelData.key
                    compact: true
                    text: qsTr(modelData.label)
                    primary: bar.display.selection === modelData.key
                    tip: modelData.key === "volume" ? qsTr("沿三维速度场看气流轨迹") : qsTr("转到正对切片的视角")
                    onClicked: vtolAnalysis.setFlowSection(modelData.key)
                }
            }
            Item { Layout.fillWidth: true }
            ToolBtn {
                objectName: "vtolFlowOverlay"
                compact: true
                text: qsTr("速度云图")
                visible: bar.display.canOverlay
                primary: bar.display.overlay
                tip: qsTr("只给当前切片叠加速度颜色")
                onClicked: vtolAnalysis.setFlowOverlay(!bar.display.overlay)
            }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: bar.canPlay
            IconBtn {
                objectName: "vtolTogglePlayback"
                icon: bar.playback.playing ? "pause" : "play"
                tip: bar.playback.playing ? qsTr("暂停") : qsTr("播放")
                active: true
                onClicked: vtolAnalysis.togglePlayback()
            }
            ValueSlider {
                objectName: "vtolPlaybackSlider"
                Layout.fillWidth: true
                Layout.minimumWidth: 66
                from: 0; to: 1; value: bar.playback.position
                onMoved: value => vtolAnalysis.seek(value)
            }
            ToolBtn {
                objectName: "vtolPlaybackSpeed"
                compact: true; text: qsTr("%1×").arg(bar.playback.speed)
                tip: qsTr("切换播放倍速：1×、2×、4×、0.5×")
                onClicked: {
                    const speeds = [1, 2, 4, 0.5]
                    vtolAnalysis.setPlaybackSpeed(speeds[(speeds.indexOf(bar.playback.speed) + 1) % speeds.length])
                }
            }
            ToolBtn {
                objectName: "vtolPeakFrame"
                visible: !bar.flow
                compact: true; text: bar.playback.kind === "impact" ? qsTr("峰值") : qsTr("满载")
                tip: qsTr("跳到这一帧")
                onClicked: vtolAnalysis.seekPeak()
            }
            ToolBtn {
                objectName: "vtolDeformationScale"
                visible: !bar.flow
                compact: true; text: qsTr("变形 ×%1").arg(bar.playback.scale)
                tip: qsTr("切换变形倍率；×1 显示实际位移")
                onClicked: {
                    const scales = [1, 2, 4, 8, 15, 20]
                    vtolAnalysis.setScale(scales[(scales.indexOf(bar.playback.scale) + 1) % scales.length])
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: !bar.flow
            Caption {
                objectName: "vtolFrameCaption"
                Layout.fillWidth: true
                text: bar.playback.caption
                color: Theme.cText
            }
            Rectangle {
                implicitWidth: 44; implicitHeight: 6; radius: 3
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0; color: "#316eb8" }
                    GradientStop { position: 0.34; color: "#3dc9e3" }
                    GradientStop { position: 0.67; color: "#ffd157" }
                    GradientStop { position: 1; color: "#ff5e30" }
                }
            }
            Caption { text: qsTr("位移") + " 0–" + bar.playback.rangeText; font.pixelSize: 11 }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: bar.flow
            spacing: 6
            Caption { Layout.fillWidth: true; text: bar.playback.detail; font.pixelSize: 11 }
            Caption { text: qsTr("速度 · m/s"); color: Theme.cText; font.pixelSize: 11 }
            ColumnLayout {
                objectName: "vtolFlowLegend"
                Layout.preferredWidth: 180
                Layout.minimumWidth: 104
                spacing: 1
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: 7
                    radius: 3
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0; color: bar.display.palette[0] ?? "transparent" }
                        GradientStop { position: 0.25; color: bar.display.palette[1] ?? "transparent" }
                        GradientStop { position: 0.52; color: bar.display.palette[2] ?? "transparent" }
                        GradientStop { position: 0.76; color: bar.display.palette[3] ?? "transparent" }
                        GradientStop { position: 0.9; color: bar.display.palette[4] ?? "transparent" }
                        GradientStop { position: 1; color: bar.display.palette[5] ?? "transparent" }
                    }
                }
                Item {
                    Layout.fillWidth: true
                    implicitHeight: 14
                    Repeater {
                        model: bar.display.ticks
                        delegate: Caption {
                            required property int index
                            required property string modelData
                            x: index * (parent.width - width) / 4
                            text: modelData
                            font.pixelSize: 10
                        }
                    }
                }
            }
        }
        Caption { Layout.fillWidth: true; visible: !bar.flow; text: bar.playback.detail; font.pixelSize: 11 }
    }
}
