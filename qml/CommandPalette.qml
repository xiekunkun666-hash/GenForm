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
    readonly property bool customizable: workspace !== "start"
    readonly property bool showingFavorites: query.text.trim() === ""
    property var rows: []
    property bool customized: false

    function refreshResults(keepSelection) {
        const previous = results.currentIndex
        const selected = keepSelection && previous >= 0 && previous < rows.length ? rows[previous].id : ""
        rows = app.commandResults(query.text)
        customized = app.hasCustomCommandFavorites()
        const next = selected === "" ? -1 : rows.findIndex(row => row.id === selected)
        results.currentIndex = next >= 0 ? next : rows.length > 0 ? Math.min(keepSelection ? Math.max(0, previous) : 0, rows.length - 1) : -1
        if (results.currentIndex >= 0) results.positionViewAtIndex(results.currentIndex, ListView.Contain)
        else results.positionViewAtBeginning()
    }

    function execute(identifier) {
        palette.close()
        app.runPaletteCommand(identifier)
    }

    onAboutToShow: { query.clear(); refreshResults(false) }
    onOpened: query.forceActiveFocus(Qt.PopupFocusReason)
    onWorkspaceChanged: { if (opened) refreshResults(false) }
    Connections {
        target: app
        enabled: palette.opened
        function onSettingsChanged() { palette.refreshResults(true) }
        function onCommandFavoritesChanged() { palette.refreshResults(true) }
    }
    Connections {
        target: drawing
        enabled: palette.opened && palette.workspace === "drawing"
        function onChanged() { palette.refreshResults(true) }
    }

    component ResultButton: ToolButton {
        id: control
        property string symbol: ""
        property string tip: ""
        property bool selected: false
        Layout.preferredWidth: 26; Layout.preferredHeight: 26
        padding: 0; hoverEnabled: true; focusPolicy: Qt.NoFocus
        Accessible.name: tip
        background: Rectangle {
            radius: 4
            color: control.down ? Theme.cDivider : control.hovered ? Theme.cBgHover : "transparent"
        }
        contentItem: Item {
            Icon {
                anchors.centerIn: parent; name: control.symbol; size: 15
                color: control.selected || control.hovered ? Theme.cAccent : Theme.cTextMuted
                opacity: control.enabled ? 1 : 0.45
            }
        }
        Tip { shown: control.hovered && control.enabled; text: control.tip }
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
            onTextChanged: { if (palette.visible) palette.refreshResults(false) }
            Keys.onPressed: (event) => {
                if (query.inputMethodComposing || results.count === 0) return
                if (palette.customizable && event.modifiers === Qt.ControlModifier && event.key === Qt.Key_D) {
                    if (results.currentIndex >= 0) app.toggleCommandFavorite(palette.rows[results.currentIndex].id)
                } else if (event.key === Qt.Key_Up || event.key === Qt.Key_Down) {
                    const offset = event.key === Qt.Key_Down ? 1 : -1
                    if (palette.customizable && palette.showingFavorites && event.modifiers === Qt.ControlModifier) {
                        if (results.currentIndex >= 0) app.moveCommandFavorite(palette.rows[results.currentIndex].id, offset)
                    } else {
                        results.currentIndex = (results.currentIndex + offset + results.count) % results.count
                        results.positionViewAtIndex(results.currentIndex, ListView.Contain)
                    }
                } else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                    if (results.currentIndex >= 0) palette.execute(palette.rows[results.currentIndex].id)
                } else return
                event.accepted = true
            }
        }
        RowLayout {
            Layout.fillWidth: true; Layout.leftMargin: 6; Layout.rightMargin: 4
            Text {
                Layout.fillWidth: true
                text: palette.showingFavorites ? qsTr("常用命令") : qsTr("搜索结果")
                color: Theme.cTextSec
                font.family: Theme.font; font.pixelSize: Theme.smallSize; font.bold: true
            }
            ToolButton {
                id: restore
                objectName: "resetCommandFavorites"
                implicitHeight: 25
                visible: palette.customizable && palette.customized
                focusPolicy: Qt.NoFocus
                text: qsTr("恢复默认命令")
                font.family: Theme.font; font.pixelSize: Theme.smallSize
                palette.buttonText: hovered ? Theme.cAccent : Theme.cTextSec
                background: Rectangle { radius: 4; color: restore.hovered ? Theme.cBgHover : "transparent" }
                onClicked: app.resetCommandFavorites()
            }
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
                    Text { visible: !palette.showingFavorites; text: row.modelData.group; color: Theme.cTextMuted; font.family: Theme.font; font.pixelSize: Theme.smallSize }
                    Text { text: row.modelData.key; color: Theme.cTextSec; font.family: Theme.font; font.pixelSize: Theme.smallSize }
                    ResultButton {
                        objectName: "moveCommandUp_" + row.modelData.id
                        visible: palette.customizable && palette.showingFavorites
                        enabled: row.index > 0
                        symbol: "up"; tip: qsTr("上移常用命令")
                        onClicked: { results.currentIndex = row.index; app.moveCommandFavorite(row.modelData.id, -1) }
                    }
                    ResultButton {
                        objectName: "moveCommandDown_" + row.modelData.id
                        visible: palette.customizable && palette.showingFavorites
                        enabled: row.index + 1 < results.count
                        symbol: "down"; tip: qsTr("下移常用命令")
                        onClicked: { results.currentIndex = row.index; app.moveCommandFavorite(row.modelData.id, 1) }
                    }
                    ResultButton {
                        objectName: "pinCommand_" + row.modelData.id
                        visible: palette.customizable
                        symbol: row.modelData.pinned ? "star_fill" : "star"
                        selected: row.modelData.pinned
                        tip: selected ? qsTr("从常用命令移除") : qsTr("加到常用命令")
                        onClicked: { results.currentIndex = row.index; app.toggleCommandFavorite(row.modelData.id) }
                    }
                }
                onClicked: palette.execute(modelData.id)
            }
            Text {
                anchors.centerIn: parent; width: parent.width - 8
                visible: results.count === 0
                text: palette.showingFavorites && palette.customizable
                      ? qsTr("没有可用的常用命令。输入名称搜索，点星标添加。") : qsTr("没有匹配的命令")
                wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter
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
        Text {
            visible: palette.customizable
            Layout.leftMargin: 6
            text: qsTr("Ctrl+D 加入或移除常用　Ctrl+↑/↓ 调整顺序")
            color: Theme.cTextMuted
            font.family: Theme.font; font.pixelSize: Theme.smallSize
        }
    }
}
