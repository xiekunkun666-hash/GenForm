import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

ColumnLayout {
    id: panel
    objectName: "vtolParameters"
    property string studyTitle
    signal showResults()
    readonly property string study: vtolAnalysis.study
    readonly property var source: vtolAnalysis.source
    readonly property bool busy: vtolAnalysis.runningStudy.length > 0
    property var edits: ({})
    readonly property string solveMode: source.cfdPreview ? (edits[study + ":mode"] ?? "preview") : "review"
    property string previousFolder: ""
    spacing: 8

    function selectMode(mode) {
        const values = Object.assign({}, edits)
        values[study + ":mode"] = mode
        edits = values
    }

    readonly property var fields: {
        const mass = {key: "mass", label: qsTr("起飞重量 · g"), value: source.defaultMass}
        const speed = {key: "speed", label: qsTr("来流速度 · m/s"), value: source.cloudwing ? "20" : source.shortNose ? "19" : "14"}
        if (study === "structure")
            return source.family === "carrera" ? [mass] : [mass, {key: "thrust", label: qsTr("尾推力 · N"), value: "0.5"},
                                                                 {key: "side", label: qsTr("侧向力 · N"), value: "0.15"}]
        if (study === "impact")
            return [mass, {key: "drop", label: qsTr("落高 · mm"), value: "20"},
                          {key: "duration", label: qsTr("触地时长 · ms"), value: "6"}]
        if (study === "powered_hover")
            return [mass]
        if (study === "cruise") {
            const values = [speed, {key: "alpha", label: qsTr("迎角 · °"), value: source.cloudwing ? "6.9" : source.shortNose ? "7.23" : "7"}]
            if (source.shortNose)
                values.push({key: "elevator", label: qsTr("升降舵上抬 · °"), value: source.cloudwing ? "4.6" : "6.44"})
            return values
        }
        if (study === "trim")
            return [speed]
        if (study === "hover")
            return [mass, {key: "rotors", label: qsTr("旋翼数量"), value: "4"},
                          {key: "diameter", label: qsTr("旋翼直径 · mm"), value: "48"}]
        return []
    }

    readonly property string description: {
        if (study === "structure")
            return source.family === "carrera" ? qsTr("固定左前脚，比较两档局部网格的 3g 位移和接头应力。")
                                                : qsTr("比较四脚 4g、左前单脚 3g 与尾推座的静载结果。")
        if (study === "impact")
            return qsTr("左前脚先触地，计算硬地无摩擦接触。播放从首次触地开始。")
        if (study === "cruise")
            return qsTr("计算机翼和机架周围的气流，输出升力、阻力和俯仰力矩。")
        if (study === "powered_hover")
            return qsTr("计算四个 Ø48 mm 桨盘的下洗和机架受力，尾推关闭。")
        if (study === "trim")
            return qsTr("估算由悬停到巡航时各速度点的定常升力与舵角。")
        if (study === "hover")
            return qsTr("按桨盘估算悬停推力和诱导功率。")
        if (study === "topology")
            return source.cloudwing ? qsTr("从 R2 优化四个电机支架，输出新装配和密度图。")
                 : source.family === "carrera" ? qsTr("优化 Carrera 的原始尾梁，输出新装配和密度图。")
                 : qsTr("按预设载荷优化侧板，输出轮廓和报告。")
        return ""
    }

    Connections {
        target: vtolAnalysis
        function onSourceChanged() {
            if (panel.previousFolder !== vtolAnalysis.folder) {
                panel.edits = ({})
                panel.previousFolder = vtolAnalysis.folder
            }
            folder.text = vtolAnalysis.folder
        }
    }

    FolderDialog {
        id: folders
        title: qsTr("选择模型算例目录")
        onAccepted: vtolAnalysis.setFolder(vtolAnalysis.folderPath(selectedFolder))
    }

    component Caption: Label {
        color: Theme.cTextSec
        font.family: Theme.font
        font.pixelSize: Theme.smallSize
        wrapMode: Text.Wrap
    }

    component Field: TextField {
        Layout.fillWidth: true
        Layout.minimumWidth: 30
        implicitHeight: 34
        selectByMouse: true
        color: Theme.cText
        placeholderTextColor: Theme.cTextMuted
        selectionColor: Theme.cAccentLine
        font.family: Theme.font
        font.pixelSize: Theme.textSize
        background: Rectangle {
            radius: 6
            color: Theme.cBgInput
            border.color: parent.activeFocus ? Theme.cAccent : Theme.cDivider
        }
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 8
        Rectangle {
            implicitWidth: 34; implicitHeight: 34; radius: 8
            color: Theme.cAccentSoft
            Icon { anchors.centerIn: parent; name: "props"; size: 19; color: Theme.cAccent }
        }
        Caption { Layout.fillWidth: true; text: panel.studyTitle; font.pixelSize: 17; font.bold: true; color: Theme.cText }
        IconBtn { icon: "close"; tip: qsTr("退出此仿真"); onClicked: vtolAnalysis.closeStudy() }
    }

    ScrollView {
        id: form
        Layout.fillWidth: true
        Layout.fillHeight: true
        contentWidth: availableWidth
        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
        clip: true
        ColumnLayout {
            width: form.availableWidth
            spacing: 12
            Caption { Layout.fillWidth: true; text: panel.description; objectName: "vtolAnalysisDescription"; lineHeight: 1.3 }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.cDivider }
            ColumnLayout {
                Layout.fillWidth: true
                visible: panel.study !== "hover"
                spacing: 5
                Caption { text: qsTr("算例目录"); font.bold: true }
                RowLayout {
                    Layout.fillWidth: true
                    Field {
                        id: folder
                        objectName: "vtolAnalysisFolder"
                        text: vtolAnalysis.folder
                        enabled: !panel.busy
                        placeholderText: qsTr("打开模型或选目录")
                        onEditingFinished: vtolAnalysis.setFolder(text)
                    }
                    IconBtn { icon: "open"; tip: qsTr("浏览算例目录"); enabled: !panel.busy; onClicked: folders.open() }
                }
                Caption {
                    objectName: "vtolAnalysisSourceHint"
                    Layout.fillWidth: true
                    visible: text.length > 0
                    color: Theme.cError
                    text: panel.source.error
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                visible: panel.source.cfdPreview
                spacing: 5
                Caption { text: qsTr("求解档位"); font.bold: true }
                RowLayout {
                    Layout.fillWidth: true
                    ToolBtn {
                        objectName: "vtolPreviewMode"
                        Layout.fillWidth: true
                        text: qsTr("快速预览")
                        primary: panel.solveMode === "preview"
                        enabled: !panel.busy
                        onClicked: panel.selectMode("preview")
                    }
                    ToolBtn {
                        objectName: "vtolReviewMode"
                        Layout.fillWidth: true
                        text: qsTr("双网格复核")
                        primary: panel.solveMode === "review"
                        enabled: !panel.busy
                        onClicked: panel.selectMode("review")
                    }
                }
                Caption {
                    Layout.fillWidth: true
                    text: panel.solveMode === "preview"
                          ? (panel.study === "powered_hover" ? qsTr("只算有机架的单网格流场，先看下洗。") : qsTr("只算一档粗网格，先看流场。"))
                          : (panel.study === "powered_hover" ? qsTr("两档网格分别对比有机架和无机架。") : qsTr("对比两档网格的气动力和前后采样窗。"))
                }
            }
            GridLayout {
                Layout.fillWidth: true
                columns: 2
                rowSpacing: 10
                columnSpacing: 8
                Repeater {
                    id: entries
                    model: panel.fields
                    delegate: ColumnLayout {
                        required property var modelData
                        property alias value: input.text
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        spacing: 5
                        Caption { text: parent.modelData.label; Layout.fillWidth: true }
                        Field {
                            id: input
                            objectName: "vtolParam_" + parent.modelData.key
                            text: panel.edits[panel.study + ":" + parent.modelData.key] ?? parent.modelData.value
                            enabled: !panel.busy
                            inputMethodHints: Qt.ImhFormattedNumbersOnly
                            onTextEdited: panel.edits[panel.study + ":" + parent.modelData.key] = text
                        }
                    }
                }
            }
        }
    }
    Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.cDivider }
    RowLayout {
        Layout.fillWidth: true
        spacing: 4
        ToolBtn { compact: true; text: qsTr("结果"); onClicked: panel.showResults() }
        Item { Layout.fillWidth: true }
        ToolBtn {
            objectName: "vtolAnalysisStop"
            visible: panel.busy
            text: qsTr("停止求解")
            onClicked: { panel.showResults(); vtolAnalysis.stop() }
        }
        ToolBtn {
            objectName: "vtolAnalysisRun"
            visible: !panel.busy
            text: qsTr("开始求解")
            primary: true
            enabled: panel.study.length > 0 && (panel.study === "hover" || panel.source.error.length === 0)
            onClicked: {
                if (panel.study !== "hover" && folder.text !== vtolAnalysis.folder) {
                    vtolAnalysis.setFolder(folder.text)
                    return
                }
                const params = {mode: panel.solveMode}
                for (let index = 0; index < entries.count; index++)
                    params[panel.fields[index].key] = entries.itemAt(index).value
                panel.showResults()
                vtolAnalysis.start(params)
            }
        }
    }
}
