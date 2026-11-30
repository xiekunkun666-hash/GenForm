import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: dock
    objectName: "vtolResultDock"
    property string studyTitle
    signal hideRequested()
    readonly property var report: vtolAnalysis.result
    readonly property var quality: report.quality
    readonly property var performance: report.performance
    readonly property string reportPath: report.path
    readonly property string status: vtolAnalysis.status
    readonly property bool flow: vtolAnalysis.study === "cruise" || vtolAnalysis.study === "powered_hover"
    property string page: "report"
    color: Theme.cBg

    function checkColor(tone) {
        return tone === "bad" ? Theme.cError : tone === "ok" ? Theme.cGood : Theme.cTextSec
    }

    onReportPathChanged: if (reportScroll && reportScroll.contentItem) reportScroll.contentItem.contentY = 0

    Connections {
        target: vtolAnalysis
        function onStudyChanged() { dock.page = dock.status === "running" ? "log" : "report" }
    }
    onStatusChanged: {
        if (status === "running" || status === "failed" || status === "cancelled") page = "log"
        else if (status === "done" && report.origin === "job") page = "report"
    }

    component Caption: Label {
        color: Theme.cText
        font.family: Theme.font
        font.pixelSize: Theme.textSize
        wrapMode: Text.Wrap
    }

    component SmallCaption: Caption {
        textFormat: Text.PlainText
        font.pixelSize: Theme.smallSize
    }

    component MetricLine: RowLayout {
        id: line
        property var cells: []
        property bool header: false
        property bool shortfall: false
        Layout.fillWidth: true
        spacing: 4
        Repeater {
            model: line.cells
            delegate: SmallCaption {
                required property int index
                required property string modelData
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: index === 0 ? 70 : 55
                Layout.alignment: Qt.AlignVCenter
                horizontalAlignment: index === 0 ? Text.AlignLeft : Text.AlignRight
                text: modelData
                color: line.header ? Theme.cTextSec : index === 3 && line.shortfall ? Theme.cError : Theme.cText
                font.bold: !line.header && index === 3 && line.shortfall
            }
        }
    }

    Rectangle { anchors.left: parent.left; width: 1; height: parent.height; color: Theme.cDivider }
    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 9
        RowLayout {
            Layout.fillWidth: true
            Icon { name: "check"; size: 19; color: Theme.cAccent }
            Caption { text: qsTr("仿真结果"); font.pixelSize: 16; font.bold: true; Layout.fillWidth: true }
            IconBtn { icon: "close"; tip: qsTr("收起结果栏"); onClicked: dock.hideRequested() }
        }
        RowLayout {
            Layout.fillWidth: true
            Caption { text: dock.studyTitle; Layout.fillWidth: true; color: Theme.cTextSec }
            Rectangle {
                implicitWidth: statusBadge.implicitWidth + 16
                implicitHeight: 23
                radius: 6
                color: dock.status === "failed" ? Theme.cErrorSoft : dock.status === "idle" ? Theme.cBgCard : Theme.cAccentSoft
                Caption {
                    id: statusBadge
                    anchors.centerIn: parent
                    font.pixelSize: 11
                    color: dock.status === "failed" ? Theme.cError : dock.status === "idle" ? Theme.cTextSec : Theme.cAccent
                    text: dock.status === "running" ? qsTr("求解中") : dock.status === "done" ? qsTr("已完成")
                        : dock.status === "failed" ? qsTr("失败") : dock.status === "cancelled" ? qsTr("已停止")
                        : dock.report.path.length > 0 && !dock.report.error ? qsTr("已有报告") : qsTr("待求解")
                }
            }
        }
        ProgressBar { Layout.fillWidth: true; visible: dock.status === "running"; indeterminate: visible }
        RowLayout {
            Layout.fillWidth: true
            ToolBtn { compact: true; text: qsTr("报告"); primary: dock.page === "report"; onClicked: dock.page = "report" }
            ToolBtn { compact: true; text: qsTr("求解日志"); primary: dock.page === "log"; onClicked: dock.page = "log" }
            Item { Layout.fillWidth: true }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.cDivider }
        RowLayout {
            visible: dock.page === "report" && (dock.report.hasExample || dock.report.hasJob || dock.report.hasFlowPreview)
            Layout.fillWidth: true
            ToolBtn {
                objectName: "vtolSavedReport"
                compact: true; text: qsTr("算例报告")
                visible: dock.report.hasExample
                primary: dock.report.origin === "example"
                onClicked: vtolAnalysis.selectReport("example")
            }
            ToolBtn {
                objectName: "vtolVolumePreview"
                compact: true; text: qsTr("三维快览")
                visible: dock.report.hasFlowPreview
                primary: dock.report.origin === "flow-preview"
                onClicked: vtolAnalysis.selectReport("flow-preview")
            }
            ToolBtn {
                compact: true; text: qsTr("本次结果")
                visible: dock.report.hasJob
                primary: dock.report.origin === "job"
                onClicked: vtolAnalysis.selectReport("job")
            }
            Item { Layout.fillWidth: true }
        }
        ToolBtn {
            objectName: "vtolStartPlayback"
            visible: dock.page === "report" && dock.report.canAnimate
            Layout.fillWidth: true
            primary: true
            text: dock.flow ? qsTr("播放流场动画") : qsTr("播放三维动画")
            onClicked: vtolAnalysis.startPlayback()
        }
        ScrollView {
            id: reportScroll
            visible: dock.page === "report"
            Layout.fillWidth: true; Layout.fillHeight: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            clip: true
            ColumnLayout {
                width: reportScroll.availableWidth
                spacing: 10
                Rectangle {
                    visible: dock.report.notice.length > 0 || dock.report.playbackError.length > 0
                    Layout.fillWidth: true
                    implicitHeight: warning.implicitHeight + 16
                    color: Theme.cErrorSoft
                    radius: 6
                    Caption {
                        id: warning
                        objectName: "vtolResultWarning"
                        width: parent.width - 16; x: 8; y: 8
                        text: [dock.report.notice, dock.report.playbackError].filter(part => part.length > 0).join("\n")
                        color: Theme.cError
                    }
                }
                Rectangle {
                    objectName: "vtolCalculationChecks"
                    visible: (dock.quality.rows ?? []).length > 0
                    Layout.fillWidth: true
                    implicitHeight: checks.implicitHeight + 20
                    radius: 7
                    color: Theme.cBgCard
                    border.color: Theme.cDivider
                    ColumnLayout {
                        id: checks
                        anchors.fill: parent
                        anchors.margins: 10
                        spacing: 7
                        RowLayout {
                            Layout.fillWidth: true
                            Caption { text: qsTr("计算检查"); font.bold: true; Layout.fillWidth: true }
                            SmallCaption {
                                objectName: "vtolCalculationStatus"
                                text: dock.quality.status ?? ""
                                color: dock.checkColor(dock.quality.tone)
                                font.bold: true
                            }
                        }
                        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.cDivider }
                        Repeater {
                            model: dock.quality.rows ?? []
                            delegate: ColumnLayout {
                                required property var modelData
                                Layout.fillWidth: true
                                spacing: 2
                                RowLayout {
                                    Layout.fillWidth: true
                                    SmallCaption { text: modelData.label; Layout.fillWidth: true }
                                    SmallCaption { text: modelData.status; color: dock.checkColor(modelData.tone) }
                                }
                                SmallCaption { Layout.fillWidth: true; text: modelData.detail; color: Theme.cTextSec }
                            }
                        }
                        SmallCaption { Layout.fillWidth: true; text: qsTr("实测对照：未录入"); color: Theme.cTextSec }
                    }
                }
                Rectangle {
                    objectName: "vtolPerformanceComparison"
                    visible: (dock.performance.rows ?? []).length > 0
                    Layout.fillWidth: true
                    implicitHeight: performanceTable.implicitHeight + 20
                    radius: 7
                    color: Theme.cBgCard
                    border.color: Theme.cDivider
                    ColumnLayout {
                        id: performanceTable
                        anchors.fill: parent
                        anchors.margins: 10
                        spacing: 5
                        Caption { text: qsTr("性能对比"); font.bold: true; Layout.fillWidth: true }
                        SmallCaption {
                            Layout.fillWidth: true
                            visible: text.length > 0
                            text: dock.performance.basis ?? ""
                            color: Theme.cTextSec
                        }
                        MetricLine { header: true; cells: [qsTr("指标"), qsTr("算出"), qsTr("目标"), qsTr("差值")] }
                        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.cDivider }
                        Repeater {
                            model: dock.performance.rows ?? []
                            delegate: MetricLine {
                                required property var modelData
                                cells: [modelData.label + "\n" + modelData.unit, modelData.actual, modelData.target, modelData.difference]
                                shortfall: modelData.shortfall
                            }
                        }
                        SmallCaption { Layout.fillWidth: true; text: dock.performance.note ?? ""; color: Theme.cTextSec }
                    }
                }
                TextArea {
                    objectName: "vtolResultText"
                    Layout.fillWidth: true
                    text: dock.report.text || qsTr("设置左侧参数并运行。求解结束后，报告显示在这里。")
                    textFormat: TextEdit.PlainText
                    wrapMode: TextEdit.Wrap
                    readOnly: true
                    selectByMouse: true
                    color: dock.report.error ? Theme.cError : dock.report.text.length > 0 ? Theme.cText : Theme.cTextSec
                    font.family: Theme.font; font.pixelSize: Theme.textSize
                    padding: 3
                    background: null
                }
                Image {
                    objectName: "vtolResultImage"
                    Layout.fillWidth: true
                    Layout.preferredHeight: visible ? width * sourceSize.height / Math.max(1, sourceSize.width) : 0
                    source: dock.report.image
                    fillMode: Image.PreserveAspectFit
                    visible: status === Image.Ready
                    asynchronous: true
                }
                Caption {
                    Layout.fillWidth: true
                    visible: dock.report.path.length > 0
                    text: dock.report.path
                    textFormat: Text.PlainText
                    wrapMode: Text.WrapAnywhere
                    font.pixelSize: 11
                    color: Theme.cTextMuted
                }
            }
        }
        ScrollView {
            visible: dock.page === "log"
            Layout.fillWidth: true; Layout.fillHeight: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            clip: true
            TextArea {
                objectName: "vtolAnalysisLog"
                text: vtolAnalysis.log
                placeholderText: qsTr("运行后，求解进度显示在这里。")
                placeholderTextColor: Theme.cTextSec
                color: Theme.cText
                textFormat: TextEdit.PlainText
                font.family: Theme.font; font.pixelSize: Theme.smallSize
                readOnly: true; selectByMouse: true; wrapMode: TextEdit.WrapAnywhere
                onTextChanged: if (dock.status === "running") cursorPosition = length
            }
        }
        RowLayout {
            Layout.fillWidth: true
            ToolBtn {
                text: qsTr("结果文件夹")
                visible: dock.report.path.length > 0 || vtolAnalysis.output.length > 0
                compact: true
                onClicked: vtolAnalysis.openResults()
            }
            ToolBtn {
                text: qsTr("打开优化模型")
                visible: dock.report.canOpenModel
                compact: true
                onClicked: vtolAnalysis.openTopologyAssembly()
            }
        }
    }
}
