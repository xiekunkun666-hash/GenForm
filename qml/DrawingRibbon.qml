import QtQuick
import QtQuick.Layouts

Flickable {
    id: ribbon
    objectName: "drawingRibbon"
    x: 12; y: 6; height: 54
    width: parent.width - 24
    visible: app.tab === "drawing"
    contentWidth: buttons.implicitWidth; contentHeight: height
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    flickableDirection: Flickable.HorizontalFlick
    interactive: contentWidth > width
    WheelHandler {
        onWheel: (event) => ribbon.contentX = Math.max(0, Math.min(ribbon.contentWidth - ribbon.width,
                                                                   ribbon.contentX - (event.angleDelta.x || event.angleDelta.y)))
    }
    RowLayout {
        id: buttons
        height: ribbon.height
        spacing: 1
        RibbonBtn { icon: "open"; text: qsTr("选择源模型"); tip: qsTr("选择要出图的零件或装配体"); action: "drawing.part"; onClicked: app.runAction(action) }
        RibbonSeparator {}
        RibbonBtn { objectName: "drawingSection"; icon: "section"; text: qsTr("剖视图"); tip: qsTr("在正投影视图上点两点画剖切线，然后把预览放到图纸上"); enabled: drawing.state.canDerive; active: drawing.state.tool === "section"; action: "drawing.section"; onClicked: app.runAction(action) }
        RibbonBtn { objectName: "drawingOffsetSection"; icon: "offset_section"; text: qsTr("折线剖视图"); tip: qsTr("依次点出剖切线的起点、拐点和终点，按回车预览，再点一下放置"); enabled: drawing.state.canDerive; active: drawing.state.tool === "offset_section"; action: "drawing.offset_section"; onClicked: app.runAction(action) }
        RibbonBtn { objectName: "drawingDetail"; icon: "zoom_box"; text: qsTr("局部放大图"); tip: qsTr("在正投影视图上点圆心和半径，然后把放大预览放到图纸上"); enabled: drawing.state.canDerive; active: drawing.state.tool === "detail"; action: "drawing.detail"; onClicked: app.runAction(action) }
        RibbonBtn { objectName: "drawingFlipSection"; icon: "flip"; text: qsTr("反转剖切方向"); enabled: drawing.state.canFlip; onClicked: drawing.flipSection() }
        RibbonSeparator {}
        RibbonBtn { objectName: "drawingSmartDimension"; icon: "dimension"; text: qsTr("智能尺寸"); tip: qsTr("点两个端点或圆心标长度，也可点圆或圆弧标直径或半径；移动鼠标预览，再点一下放下"); enabled: drawing.state.modelPage; active: drawing.state.tool === "dimension"; action: "drawing.dimension"; onClicked: app.runAction(action) }
        RibbonBtn { objectName: "drawingReselect"; icon: "relation"; text: qsTr("重选尺寸引用"); tip: qsTr("先点尺寸的数字或问号，再选原视图里的端点或圆"); enabled: drawing.state.canReselect; action: "drawing.reselect"; onClicked: app.runAction(action) }
        RibbonBtn { icon: "trash"; text: qsTr("删除尺寸"); tip: qsTr("删除选中的那个尺寸（先点一下它的数字；按 Delete 也行）"); enabled: drawing.state.selected && drawing.state.tool === ""; onClicked: drawing.deleteSelected() }
        RibbonSeparator { visible: drawing.state.assembly }
        RibbonBtn { objectName: "drawingBill"; icon: "props"; text: qsTr("物料清单"); tip: qsTr("显示物料清单；表太长时自动生成附页"); visible: drawing.state.assembly; enabled: drawing.state.canBill; active: drawing.state.billOn; action: "drawing.bom"; onClicked: app.runAction(action) }
        RibbonBtn { objectName: "drawingBalloon"; icon: "balloon"; text: qsTr("气泡序号"); tip: qsTr("点零件的可见轮廓，移动预览，再点一下放置气泡"); visible: drawing.state.assembly; enabled: drawing.state.canBalloon || drawing.state.tool === "balloon"; active: drawing.state.tool === "balloon"; action: "drawing.balloon"; onClicked: app.runAction(action) }
        RibbonBtn { objectName: "drawingAutoBalloon"; icon: "auto_balloon"; text: qsTr("自动排气泡"); tip: qsTr("点一张装配视图，预览自动排好的气泡"); visible: drawing.state.assembly; enabled: drawing.state.canBalloon || drawing.state.tool === "auto_balloon"; active: drawing.state.tool === "auto_balloon"; action: "drawing.auto_balloon"; onClicked: app.runAction(action) }
        RibbonSeparator {}
        RibbonBtn { icon: "fit"; text: qsTr("整张图纸"); tip: qsTr("把整张图纸放满窗口"); action: "drawing.fit"; onClicked: app.runAction(action) }
        RibbonSeparator {}
        RibbonBtn { objectName: "drawingExport"; icon: "export"; text: qsTr("导出"); tip: qsTr("PDF 导出全部页，DXF / SVG / PNG 导出当前页"); onClicked: app.runAction("file.export") }
        RibbonBtn { objectName: "drawingEditPart"; icon: "cube"; text: qsTr("回到零件"); tip: qsTr("回到零件：保留当前图纸，改完零件后可以返回"); visible: !drawing.state.assembly; enabled: !app.busy; action: "drawing.edit_part"; onClicked: app.runAction(action) }
    }
}
