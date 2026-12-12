import QtQuick

Item {
    id: cube
    objectName: "viewCube"
    property var view
    width: 100
    height: body.height + 26
    readonly property var axes: view ? view.axes : []
    readonly property var sides: [
        { axis: 0, sign: -1, label: qsTr("左视") }, { axis: 0, sign: 1, label: qsTr("右视") },
        { axis: 1, sign: -1, label: qsTr("前视") }, { axis: 1, sign: 1, label: qsTr("后视") },
        { axis: 2, sign: -1, label: qsTr("下视") }, { axis: 2, sign: 1, label: qsTr("上视") }
    ]
    readonly property real split: 0.66
    readonly property var faces: projectFaces(axes, sides, body.width, body.height)
    property var hovered: []

    function projectFaces(basis, definitions, width, height) {
        if (!basis || basis.length !== 3) return []
        const reach = Math.min(width, height) * 0.267
        const visible = []
        for (const side of definitions) {
            const normal = basis[side.axis]
            const facing = -normal[2] * side.sign
            if (facing <= 0.006) continue
            const u = (side.axis + 1) % 3, v = (side.axis + 2) % 3
            const originX = width / 2 + reach * side.sign * normal[0]
            const originY = height / 2 + reach * side.sign * normal[1]
            const ux = reach * basis[u][0], uy = reach * basis[u][1]
            const vx = reach * basis[v][0], vy = reach * basis[v][1]
            visible.push({ axis: side.axis, sign: side.sign, label: side.label, facing: facing,
                           u: u, v: v, x: originX, y: originY, ux: ux, uy: uy, vx: vx, vy: vy,
                           determinant: ux * vy - uy * vx })
        }
        return visible
    }

    function hit(x, y) {
        for (const face of faces) {
            const dx = x - face.x, dy = y - face.y
            const u = (dx * face.vy - dy * face.vx) / face.determinant
            const v = (face.ux * dy - face.uy * dx) / face.determinant
            if (Math.abs(u) > 1.0001 || Math.abs(v) > 1.0001) continue
            const result = [0, 0, 0]
            result[face.axis] = face.sign
            result[face.u] = Math.abs(u) > split ? Math.sign(u) : 0
            result[face.v] = Math.abs(v) > split ? Math.sign(v) : 0
            return result
        }
        return []
    }

    function patchPath(context, face, uLow, uHigh, vLow, vHigh) {
        context.beginPath()
        context.moveTo(face.x + uLow * face.ux + vLow * face.vx, face.y + uLow * face.uy + vLow * face.vy)
        context.lineTo(face.x + uHigh * face.ux + vLow * face.vx, face.y + uHigh * face.uy + vLow * face.vy)
        context.lineTo(face.x + uHigh * face.ux + vHigh * face.vx, face.y + uHigh * face.uy + vHigh * face.vy)
        context.lineTo(face.x + uLow * face.ux + vHigh * face.vx, face.y + uLow * face.uy + vHigh * face.vy)
        context.closePath()
    }

    function hoverBounds(sign) {
        return sign < 0 ? [-1, -split] : sign > 0 ? [split, 1] : [-split, split]
    }

    onFacesChanged: {
        if (hitArea && hitArea.containsMouse) hovered = hit(hitArea.mouseX, hitArea.mouseY)
        body.requestPaint()
    }
    onHoveredChanged: body.requestPaint()
    Connections { target: Theme; function onDarkModeChanged() { body.requestPaint() } }

    Canvas {
        id: body
        objectName: "viewCubeBody"
        width: cube.width; height: width
        Accessible.name: qsTr("视角方块")
        onPaint: {
            const context = getContext("2d")
            context.reset()
            context.lineJoin = "round"
            context.textAlign = "center"
            context.textBaseline = "middle"
            for (const face of cube.faces) {
                cube.patchPath(context, face, -1, 1, -1, 1)
                context.fillStyle = Theme.darkMode ? Qt.lighter(Theme.cBgHover, 1 + face.facing * 0.3)
                                                   : Qt.darker(Theme.cBgHover, 1 + (1 - face.facing) * 0.16)
                context.fill()
                context.strokeStyle = Theme.cTextMuted
                context.lineWidth = 1
                context.stroke()
                if (cube.hovered[face.axis] === face.sign) {
                    const u = cube.hoverBounds(cube.hovered[face.u]), v = cube.hoverBounds(cube.hovered[face.v])
                    cube.patchPath(context, face, u[0], u[1], v[0], v[1])
                    context.fillStyle = Theme.cAccentSoft
                    context.fill()
                    context.strokeStyle = Theme.cAccent
                    context.stroke()
                }
                if (face.facing > 0.34) {
                    context.font = "bold " + Math.round(9 + face.facing * 3) + "px '" + Theme.font + "'"
                    context.fillStyle = Theme.cText
                    context.fillText(face.label, face.x, face.y)
                }
            }
        }

        MouseArea {
            id: hitArea
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: cube.hovered.length ? Qt.PointingHandCursor : Qt.ArrowCursor
            onPositionChanged: (mouse) => cube.hovered = cube.hit(mouse.x, mouse.y)
            onExited: cube.hovered = []
            onPressed: (mouse) => mouse.accepted = cube.hit(mouse.x, mouse.y).length === 3
            onClicked: (mouse) => {
                const direction = cube.hit(mouse.x, mouse.y)
                if (direction.length === 3 && cube.view) cube.view.orientCube(direction[0], direction[1], direction[2])
            }
        }
        Tip { shown: cube.hovered.length > 0; text: qsTr("点击面、棱或角切换视角") }
    }

    IconBtn {
        anchors.right: parent.right; anchors.bottom: parent.bottom
        implicitWidth: 27; implicitHeight: 26
        icon: "reset"; action: "view:iso"; iconSize: 16
        tip: qsTr("恢复等轴测并适应全图")
        onClicked: { if (cube.view) cube.view.setView("iso") }
    }
}
