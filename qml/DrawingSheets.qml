import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: rail
    readonly property var state: drawing.state
    readonly property bool editing: sheetMenu.visible || editor.visible
    signal activated()
    color: Theme.cBgWorkspace
    height: 36

    function showSheetEditor(removing) {
        if (!visible || !(removing ? state.canDeleteSheet : state.canRenameSheet)) return
        activated()
        editor.removing = removing
        editor.page = state.page
        editor.pageLabel = state.pages[state.page]
        sheetName.text = state.sheetName
        editor.open()
    }

    function selectPage(index) {
        activated()
        drawing.setPage(index)
    }

    function acceptSheetEdit() {
        if (editor.page === state.page) {
            if (editor.removing) drawing.deleteSheet()
            else drawing.renameSheet(sheetName.text)
        }
        editor.close()
    }

    Rectangle { width: parent.width; height: 1; color: Theme.cDivider }
    RowLayout {
        anchors.fill: parent; anchors.leftMargin: 6; anchors.rightMargin: 6
        spacing: 4
        ListView {
            id: tabs
            objectName: "drawingSheetTabs"
            Layout.fillWidth: true; Layout.fillHeight: true
            model: rail.state.pages
            currentIndex: rail.state.page
            orientation: ListView.Horizontal
            spacing: 3
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            interactive: contentWidth > width
            keyNavigationEnabled: false
            function showCurrent() {
                if (currentIndex >= 0) positionViewAtIndex(currentIndex, ListView.Contain)
            }
            onCountChanged: Qt.callLater(showCurrent)
            onCurrentIndexChanged: Qt.callLater(showCurrent)
            onWidthChanged: Qt.callLater(showCurrent)
            WheelHandler {
                enabled: tabs.interactive
                onWheel: (event) => {
                    tabs.contentX = Math.max(tabs.originX, Math.min(tabs.originX + tabs.contentWidth - tabs.width,
                                                                   tabs.contentX - (event.angleDelta.x || event.angleDelta.y)))
                }
            }
            delegate: Button {
                id: tab
                required property string modelData
                required property int index
                readonly property bool modelSheet: index < rail.state.modelPageCount
                objectName: "drawingSheetTab_" + index
                width: Math.min(175, Math.max(66, implicitWidth)); height: tabs.height - 6; y: 3
                text: modelData
                padding: 9; hoverEnabled: true
                enabled: !rail.state.running
                highlighted: index === rail.state.page
                contentItem: Text {
                    text: tab.text; elide: Text.ElideRight; verticalAlignment: Text.AlignVCenter; horizontalAlignment: Text.AlignHCenter
                    textFormat: Text.PlainText
                    color: tab.highlighted ? Theme.cAccent : Theme.cTextSec
                    font.family: Theme.font; font.pixelSize: Theme.smallSize
                }
                background: Rectangle {
                    radius: 5
                    color: tab.highlighted ? Theme.cAccentSoft : (tab.hovered ? Theme.cBgHover : Theme.cBg)
                    border.width: tab.highlighted || tab.activeFocus ? 1 : 0
                    border.color: Theme.cAccentLine
                }
                onClicked: rail.selectPage(index)
                onDoubleClicked: {
                    if (!modelSheet) return
                    rail.selectPage(index)
                    app.runAction("drawing.rename_sheet")
                }
                TapHandler {
                    acceptedButtons: Qt.RightButton
                    enabled: tab.modelSheet && tab.enabled
                    onTapped: (point) => {
                        const at = tab.mapToItem(rail, point.position.x, 0)
                        rail.selectPage(tab.index)
                        sheetMenu.x = Math.max(0, Math.min(at.x, rail.width - sheetMenu.implicitWidth))
                        sheetMenu.y = -sheetMenu.implicitHeight
                        sheetMenu.open()
                    }
                }
                Tip { shown: tab.hovered && !rail.editing; text: tab.text; above: true }
            }
        }
        IconBtn {
            objectName: "drawingAddSheet"
            icon: "plus"; tip: qsTr("新建图纸页"); action: "drawing.add_sheet"
            enabled: rail.state.canAddSheet
            onClicked: { rail.activated(); app.runAction(action) }
        }
    }

    MenuList {
        id: sheetMenu
        objectName: "drawingSheetMenu"
        keyboardNavigation: true
        items: rail.state.canDeleteSheet
               ? [{id: "drawing.rename_sheet", title: qsTr("重命名图纸页"), icon: "drawing"},
                  {id: "drawing.delete_sheet", title: qsTr("删除图纸页"), icon: "trash"}]
               : [{id: "drawing.rename_sheet", title: qsTr("重命名图纸页"), icon: "drawing"}]
        onPicked: (id) => app.runAction(id)
    }

    Popup {
        id: editor
        objectName: "drawingSheetEditor"
        property bool removing: false
        property int page: -1
        property string pageLabel: ""
        modal: true; focus: true
        anchors.centerIn: Overlay.overlay
        padding: 16; width: 330
        closePolicy: Popup.CloseOnEscape
        background: Rectangle { color: Theme.cBgCard; radius: 9; border.width: 1; border.color: Theme.cDivider }
        Overlay.modal: Rectangle { color: Qt.rgba(0, 0, 0, 0.45) }
        onOpened: {
            if (removing) cancelEdit.forceActiveFocus()
            else { sheetName.forceActiveFocus(); sheetName.selectAll() }
        }
        contentItem: ColumnLayout {
            spacing: 9
            Text {
                text: editor.removing ? qsTr("删除图纸页") : qsTr("重命名图纸页")
                color: Theme.cText; font.family: Theme.font; font.bold: true; font.pixelSize: 15
            }
            Text {
                visible: editor.removing
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                text: qsTr("删除“%1”及本页的视图和标注？").arg(editor.pageLabel)
                color: Theme.cTextSec; font.family: Theme.font; font.pixelSize: Theme.textSize
            }
            TextField {
                id: sheetName
                objectName: "drawingSheetName"
                visible: !editor.removing
                Layout.fillWidth: true
                maximumLength: 64
                placeholderText: editor.pageLabel
                Accessible.name: qsTr("图纸页名称")
                color: Theme.cText; placeholderTextColor: Theme.cTextMuted
                font.family: Theme.font; font.pixelSize: Theme.textSize
                background: Rectangle { color: Theme.cBgInput; radius: 5; border.width: 1; border.color: Theme.cAccentLine }
                onAccepted: rail.acceptSheetEdit()
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                Button { id: cancelEdit; text: qsTr("取消"); onClicked: editor.close() }
                Button {
                    objectName: "drawingAcceptSheetEdit"
                    text: editor.removing ? qsTr("删除") : qsTr("确定")
                    onClicked: rail.acceptSheetEdit()
                }
            }
        }
    }

    Connections {
        target: app
        function onDialogRequested(which) {
            if (which === "renameDrawingSheet") rail.showSheetEditor(false)
            else if (which === "deleteDrawingSheet") rail.showSheetEditor(true)
        }
    }
}
