// DrawingPanel.qml - 工程图的设置: 在窗口左边 (零件的设计树那个位置)。画哪个零件、图纸、比例、显示哪些视图、标题栏里填什么
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: panel
    readonly property var state: drawing.state
    signal choosePart()

    component Head: Row {
        property string text: ""
        spacing: 6
        topPadding: 6
        Rectangle { width: 3; height: 12; radius: 1.5; color: Theme.cAccent; anchors.verticalCenter: headText.verticalCenter }
        Text { id: headText; text: parent.text; color: Theme.cTextSec; font.family: Theme.font; font.pixelSize: Theme.smallSize; font.bold: true }
    }
    component Chip: Rectangle {
        id: chip
        property string text: ""
        property bool on: false
        signal clicked()
        width: Math.max(38, chipText.implicitWidth + 16); height: 26; radius: 5
        color: on ? Theme.cAccentStrong : (chipArea.containsMouse ? Theme.cBgHover : Theme.cBgInput)
        border.width: on ? 0 : 1; border.color: Theme.cDivider
        Text { id: chipText; anchors.centerIn: parent; text: chip.text; color: chip.on ? "#FFFFFF" : Theme.cText; font.family: Theme.font; font.pixelSize: Theme.textSize }
        MouseArea { id: chipArea; anchors.fill: parent; hoverEnabled: true; onClicked: chip.clicked() }
    }
    component Check: Item {
        id: check
        property string text: ""
        property bool on: false
        signal clicked()
        width: parent ? parent.width : 100; height: 26
        opacity: enabled ? 1 : 0.5
        Rectangle {
            width: 16; height: 16; radius: 4; anchors.verticalCenter: parent.verticalCenter
            color: check.on ? Theme.cAccentStrong : Theme.cBgInput
            border.width: check.on ? 0 : 1; border.color: Theme.cDivider
            Icon { anchors.centerIn: parent; size: 12; name: "check"; color: "#FFFFFF"; visible: check.on }
        }
        Text { x: 24; anchors.verticalCenter: parent.verticalCenter; text: check.text; color: Theme.cText; font.family: Theme.font; font.pixelSize: Theme.textSize }
        MouseArea { anchors.fill: parent; onClicked: check.clicked() }
    }

    Flickable {
        anchors.fill: parent; anchors.margins: 12
        contentHeight: column.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        Column {
            id: column
            width: parent.width
            spacing: 7

            Head { text: qsTr("源模型") }
            Text {
                width: parent.width; elide: Text.ElideMiddle
                text: panel.state.source !== "" ? panel.state.source : qsTr("还没选")
                color: panel.state.source !== "" ? Theme.cText : Theme.cTextMuted
                font.family: Theme.font; font.pixelSize: Theme.textSize; font.bold: true
            }
            Text { visible: panel.state.size !== ""; text: panel.state.size; color: Theme.cTextSec; font.family: Theme.font; font.pixelSize: Theme.smallSize }
            Flow {
                width: parent.width
                spacing: 6
                Chip { text: qsTr("选择源模型…"); onClicked: panel.choosePart() }
                Chip { objectName: "drawingRefresh"; text: qsTr("重新投影"); enabled: panel.state.canProject; onClicked: app.runAction("drawing.project") }
            }
            Text { visible: panel.state.running; text: qsTr("正在投影…"); color: Theme.cAccent; font.family: Theme.font; font.pixelSize: Theme.smallSize }
            Text { visible: panel.state.error !== ""; width: parent.width; wrapMode: Text.Wrap; text: panel.state.error; color: Theme.cBad; font.family: Theme.font; font.pixelSize: Theme.textSize }
            Text { visible: panel.state.warning !== ""; width: parent.width; wrapMode: Text.Wrap; text: panel.state.warning; color: Theme.cError; font.family: Theme.font; font.pixelSize: Theme.textSize }

            Column {
                visible: panel.state.pages.length > 1
                width: parent.width; spacing: 4
                Head { text: panel.state.pageLabel }
                RowLayout {
                    width: parent.width; spacing: 3
                    IconBtn {
                        objectName: "drawingPrevPage"
                        icon: "page_prev"; tip: qsTr("上一页"); action: "drawing.prev_page"
                        enabled: !panel.state.running && panel.state.page > 0
                        onClicked: app.runAction(action)
                    }
                    ComboBox {
                        objectName: "drawingPages"
                        Layout.fillWidth: true; Layout.minimumWidth: 60; Layout.preferredHeight: 28
                        model: panel.state.pages; currentIndex: panel.state.page
                        Accessible.name: qsTr("图纸页码")
                        enabled: !panel.state.running
                        onActivated: drawing.setPage(index)
                    }
                    IconBtn {
                        objectName: "drawingNextPage"
                        icon: "page_next"; tip: qsTr("下一页"); action: "drawing.next_page"
                        enabled: !panel.state.running && panel.state.page + 1 < panel.state.pages.length
                        onClicked: app.runAction(action)
                    }
                }
            }

            Flow {
                visible: panel.state.canUndoOffset; width: parent.width; spacing: 4
                Chip { objectName: "drawingUndoOffset"; text: qsTr("撤回上一点"); onClicked: drawing.undoOffsetPoint() }
                Chip { objectName: "drawingPreviewOffset"; text: qsTr("预览剖视"); visible: panel.state.canPreviewOffset; onClicked: drawing.previewOffsetSection() }
            }

            Head { visible: panel.state.assembly; text: qsTr("装配标注") }
            Check { visible: panel.state.assembly; text: qsTr("显示物料清单"); on: panel.state.billOn; enabled: panel.state.canBill; onClicked: app.runAction("drawing.bom") }
            Check {
                objectName: "drawingSeparateBill"
                visible: panel.state.billOn; enabled: !panel.state.running
                text: qsTr("清单单独放附页"); on: panel.state.billSeparate
                onClicked: drawing.setBillSeparate(!on)
            }
            Flow {
                visible: panel.state.billOn; enabled: !panel.state.running
                width: parent.width; spacing: 5
                Text {
                    height: 28; verticalAlignment: Text.AlignVCenter
                    text: qsTr("每页行数（0 自动）"); color: Theme.cTextSec
                    font.family: Theme.font; font.pixelSize: Theme.smallSize
                }
                SpinBox {
                    objectName: "drawingBillRowLimit"
                    height: 28; implicitWidth: 110; from: 0; to: 99; editable: true
                    value: panel.state.billRowLimit
                    Accessible.name: qsTr("每页最多行数")
                    onValueModified: drawing.setBillRowLimit(value)
                }
            }
            Column {
                visible: panel.state.tool === "auto_balloon"
                width: parent.width; spacing: 5
                ComboBox {
                    objectName: "drawingAutoBalloonSide"
                    width: parent.width; height: 28
                    model: panel.state.autoBalloonSides; textRole: "title"; valueRole: "id"
                    currentIndex: indexOfValue(panel.state.autoBalloonSide)
                    Accessible.name: qsTr("气泡排列位置")
                    onActivated: drawing.setAutoBalloonOptions(currentValue, panel.state.autoBalloonInstances)
                }
                Check {
                    objectName: "drawingAutoBalloonInstances"
                    text: qsTr("每个可见实例都编号"); on: panel.state.autoBalloonInstances
                    onClicked: drawing.setAutoBalloonOptions(panel.state.autoBalloonSide, !on)
                }
                Text {
                    width: parent.width; wrapMode: Text.Wrap; visible: text !== ""
                    text: panel.state.autoBalloonSummary
                    color: Theme.cTextSec; font.family: Theme.font; font.pixelSize: Theme.smallSize
                }
                Chip { objectName: "drawingPlaceAutoBalloon"; text: qsTr("放置气泡"); visible: panel.state.canPlaceAutoBalloons; onClicked: drawing.placeAutoBalloons() }
            }
            Flow {
                visible: panel.state.balloonSelected; width: parent.width; spacing: 4
                Chip { objectName: "drawingRelinkBalloon"; text: qsTr("重选气泡引线"); enabled: panel.state.canRelinkBalloon; onClicked: app.runAction("drawing.balloon_relink") }
                Chip { objectName: "drawingDeleteBalloon"; text: qsTr("删除气泡"); onClicked: drawing.deleteSelected() }
            }

            Head { visible: panel.state.derived.length > 0 || panel.state.showViewScale; text: qsTr("剖视与局部图") }
            Repeater {
                model: panel.state.derived
                delegate: Column {
                    required property var modelData
                    width: parent.width; spacing: 3
                    Chip {
                        objectName: "drawingDerived_" + modelData.id
                        text: modelData.title; on: modelData.selected
                        enabled: panel.state.tool === "" && !panel.state.running; onClicked: drawing.selectView(modelData.id)
                    }
                    Text { visible: modelData.error !== ""; width: parent.width; wrapMode: Text.Wrap; text: modelData.error; color: Theme.cError; font.family: Theme.font; font.pixelSize: Theme.smallSize }
                }
            }
            ComboBox {
                objectName: "drawingDerivedScale"
                width: parent.width; height: 28
                visible: panel.state.showViewScale; enabled: !panel.state.running
                model: panel.state.viewScales; textRole: "title"; valueRole: "id"
                currentIndex: indexOfValue(panel.state.viewScaleChoice)
                Accessible.name: qsTr("视图比例")
                onActivated: drawing.setViewScale(currentValue)
            }
            Flow {
                visible: panel.state.derivedSelected; width: parent.width; spacing: 4
                enabled: !panel.state.running
                Chip { objectName: "drawingRedefineView"; text: qsTr("重画范围"); enabled: panel.state.canDerive; onClicked: drawing.redefineView() }
                Chip { objectName: "drawingDeleteView"; text: panel.state.assembly ? qsTr("删除视图及标注") : qsTr("删除视图及尺寸"); onClicked: drawing.deleteSelected() }
            }

            Head { visible: panel.state.modelPage; text: qsTr("图纸") }
            Row {
                visible: panel.state.modelPage
                spacing: 4
                Repeater {
                    model: panel.state.sheets
                    delegate: Chip { required property string modelData; text: modelData; on: panel.state.sheet === modelData; onClicked: drawing.setSheet(modelData) }
                }
            }

            Head { visible: panel.state.modelPage; text: qsTr("比例") + (panel.state.scale !== "" ? "　" + panel.state.scale : "") }
            Flow {
                visible: panel.state.modelPage
                width: parent.width; spacing: 4
                Repeater {
                    model: panel.state.scales
                    delegate: Chip { required property var modelData; text: modelData.title; on: panel.state.scaleChoice === modelData.id; onClicked: drawing.setScale(modelData.id) }
                }
            }

            Head { visible: panel.state.modelPage; text: qsTr("投影法") }
            Flow {
                visible: panel.state.modelPage
                width: parent.width; spacing: 4
                Repeater {
                    model: panel.state.projections
                    delegate: Chip {
                        required property var modelData
                        objectName: "drawingProjection_" + modelData.id
                        text: modelData.title; on: panel.state.projection === modelData.id
                        onClicked: drawing.setProjection(modelData.id)
                    }
                }
            }

            Head { visible: panel.state.modelPage; text: qsTr("视图") }
            Repeater {
                model: panel.state.views
                delegate: Check {
                    required property var modelData
                    objectName: "drawingView_" + modelData.id
                    text: modelData.title; on: modelData.on; enabled: !panel.state.running
                    onClicked: drawing.toggleView(modelData.id)
                }
            }
            Chip { visible: panel.state.moved; text: qsTr("视图摆回原位"); onClicked: drawing.resetLayout() }

            Head { visible: panel.state.modelPage; text: qsTr("显示") }
            Check { visible: panel.state.modelPage; text: qsTr("隐藏线（虚线）"); on: panel.state.hidden; onClicked: drawing.toggle("hidden") }
            Check { visible: panel.state.modelPage; text: qsTr("自动标长宽高"); on: panel.state.auto; onClicked: drawing.toggle("auto") }
            Check { visible: panel.state.modelPage; text: qsTr("圆的中心线"); on: panel.state.centers; onClicked: drawing.toggle("centers") }

            Head { text: qsTr("标题栏") }
            Repeater {
                model: panel.state.title
                delegate: Item {
                    id: field
                    required property var modelData
                    width: column.width; height: 28
                    Text { anchors.verticalCenter: parent.verticalCenter; text: field.modelData.label; color: Theme.cTextSec; font.family: Theme.font; font.pixelSize: Theme.textSize }
                    TextField {
                        id: input
                        x: 44; width: parent.width - 44; height: 26
                        text: field.modelData.value
                        selectByMouse: true
                        color: Theme.cText
                        font.family: Theme.font; font.pixelSize: Theme.textSize
                        leftPadding: 6; rightPadding: 6; topPadding: 0; bottomPadding: 0
                        background: Rectangle { radius: 5; color: Theme.cBgInput; border.width: 1; border.color: input.activeFocus ? Theme.cAccent : Theme.cDivider }
                        onEditingFinished: drawing.setTitle(field.modelData.id, text)
                    }
                }
            }

            Item { width: 1; height: 4 }
            Repeater {
                model: panel.state.notes
                delegate: Text {
                    required property string modelData
                    width: column.width; wrapMode: Text.Wrap
                    text: modelData
                    color: Theme.cTextMuted; font.family: Theme.font; font.pixelSize: 11
                }
            }
        }
    }
}
