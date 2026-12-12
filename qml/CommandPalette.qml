import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    id: palette
    objectName: "commandPalette"
    parent: Overlay.overlay
    width: Math.min(520, parent ? parent.width - 32 : 520)
    x: parent ? Math.round((parent.width - width) / 2) : 0
    y: parent ? Math.min(112, Math.round(parent.height * 0.16)) : 0
    padding: 12
    modal: true
    dim: false
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    readonly property string workspace: app.startPage ? "start" : app.sketchActive ? "sketch" : app.docKind
    property var rows: []

    function refreshResults() {
        rows = app.commandResults(query.text)
        results.currentIndex = rows.length > 0 ? 0 : -1
        results.positionViewAtBeginning()
    }

    function execute(identifier) {
        palette.close()
        app.runPaletteCommand(identifier)
    }

    onAboutToShow: { query.clear(); refreshResults() }
    onOpened: query.forceActiveFocus(Qt.PopupFocusReason)
    onWorkspaceChanged: { if (opened) refreshResults() }
    Connections {
        target: app
        enabled: palette.opened
        function onSettingsChanged() { palette.refreshResults() }
    }

    background: Rectangle {
        color: Theme.cBgCard
        border.color: Theme.cDivider
        radius: 12
    }

    contentItem: ColumnLayout {
        spacing: 8
        TextField {
            id: query
            objectName: "commandQuery"
            Layout.fillWidth: true
            Layout.preferredHeight: 42
            leftPadding: 37
            rightPadding: 12
            placeholderText: qsTr("输入命令名，例如拉伸、圆角或 Extrude")
            color: Theme.cText
            placeholderTextColor: Theme.cTextMuted
            selectionColor: Theme.cAccentSoft
            selectedTextColor: Theme.cText
            font.family: Theme.font
            font.pixelSize: Theme.textSize + 1
            selectByMouse: true
            Accessible.name: qsTr("命令搜索")
            background: Rectangle {
                color: Theme.cBgInput
                radius: 7
                border.color: query.activeFocus ? Theme.cAccentLine : Theme.cDivider
            }
            Icon { x: 11; anchors.verticalCenter: parent.verticalCenter; name: "search"; size: 17; color: Theme.cTextMuted }
            onTextChanged: { if (palette.visible) palette.refreshResults() }
            Keys.onPressed: (event) => {
                if (query.inputMethodComposing || results.count === 0) return
                if (event.key === Qt.Key_Up || event.key === Qt.Key_Down) {
                    const offset = event.key === Qt.Key_Down ? 1 : -1
                    results.currentIndex = (results.currentIndex + offset + results.count) % results.count
                    results.positionViewAtIndex(results.currentIndex, ListView.Contain)
                } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                    if (results.currentIndex >= 0) palette.execute(palette.rows[results.currentIndex].id)
                } else return
                event.accepted = true
            }
        }
        Text {
            Layout.leftMargin: 6
            text: query.text.trim() === "" ? qsTr("常用命令") : qsTr("搜索结果")
            color: Theme.cTextSec
            font.family: Theme.font; font.pixelSize: Theme.smallSize; font.bold: true
        }
        ListView {
            id: results
            objectName: "commandResults"
            Layout.fillWidth: true
            Layout.preferredHeight: 36 * Math.max(1, Math.min(count, 8))
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            model: palette.rows
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
            delegate: ItemDelegate {
                id: row
                required property var modelData
                required property int index
                width: results.width - (results.count > 8 ? 12 : 0)
                height: 36
                padding: 8
                focusPolicy: Qt.NoFocus
                hoverEnabled: true
                highlighted: row.ListView.isCurrentItem
                Accessible.name: modelData.title
                background: Rectangle {
                    radius: 5
                    color: row.highlighted ? Theme.cAccentSoft : row.hovered ? Theme.cBgHover : "transparent"
                }
                contentItem: RowLayout {
                    spacing: 8
                    Icon { name: row.modelData.icon; size: 17; color: row.highlighted ? Theme.cAccent : Theme.cIcon }
                    Text {
                        Layout.fillWidth: true
                        text: row.modelData.title
                        color: Theme.cText
                        font.family: Theme.font; font.pixelSize: Theme.textSize
                        elide: Text.ElideRight
                    }
                    Text { text: row.modelData.group; color: Theme.cTextMuted; font.family: Theme.font; font.pixelSize: Theme.smallSize }
                    Text { text: row.modelData.key; color: Theme.cTextSec; font.family: Theme.font; font.pixelSize: Theme.smallSize }
                }
                onClicked: palette.execute(modelData.id)
            }
            Text {
                anchors.centerIn: parent
                visible: results.count === 0
                text: qsTr("没有匹配的命令")
                color: Theme.cTextMuted
                font.family: Theme.font; font.pixelSize: Theme.textSize
            }
        }
        Rectangle { Layout.fillWidth: true; height: 1; color: Theme.cDivider }
        Text {
            Layout.leftMargin: 6
            text: qsTr("↑ ↓ 选择　Enter 执行　Esc 关闭")
            color: Theme.cTextMuted
            font.family: Theme.font; font.pixelSize: Theme.smallSize
        }
    }
}
