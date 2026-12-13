"""Run the modeling and navigation workflow in the offscreen QML window."""
import json
import math
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QPointF, QStandardPaths, Qt, QUrl
from PySide6.QtGui import QFontDatabase, QGuiApplication, QHoverEvent, QWheelEvent
from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlExpression, qmlRegisterType
from PySide6.QtQuick import QQuickItem, QQuickWindow, QSGRendererInterface
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtTest import QTest

from genform import assembly_mates as mating, forms, planes
from genform.app import AppController
from genform.session import Session
from genform.settings import Settings
from genform.sketch.spatial import SELECTED_PLANE
from genform.view.camera import cube_angles
from genform.view.sheet import SheetView
from genform.view.viewer.common import VIEW_GLIDE
from genform.view.viewport import Viewport
from genform.vtol_analysis import VtolAnalysis


def scene_point(item, x, y):
    return item.mapToScene(QPointF(x, y)).toPoint()


def visual_item(window, name):
    pending = [window.contentItem()]
    while pending:
        item = pending.pop()
        if item.objectName() == name:
            return item
        pending.extend(item.childItems())
    raise AssertionError(f'No item named {name}')


def wait_for_view():
    QTest.qWait(round(VIEW_GLIDE * 1000) + 80)


def model_point(view, point):
    screen, _ = view._camera.project([point], view.width(), view.height())
    return scene_point(view, *screen[0])


def hover_view(window, view, point):
    local = view.mapFromScene(QPointF(point))
    event = QHoverEvent(QEvent.Type.HoverMove, local, QPointF(window.mapToGlobal(point)), local)
    QCoreApplication.sendEvent(view, event)


def edit_circle_dimension(window, app, view):
    editor = app._sketch
    circle = editor.shapes[0]
    old_radius = circle['r']
    rim, place = planes.to_world([(circle['cx'] + old_radius, circle['cy']),
                                  (circle['cx'] + old_radius * 1.5, circle['cy'] + old_radius * 1.3)], editor.plane, editor.offset)
    QTest.keyClick(window, Qt.Key_D)
    assert editor.tool == 'dimension'
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, rim))
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, place))
    QTest.qWait(45)
    field = visual_item(window, 'sketchDimensionValue')
    assert field.hasActiveFocus() and editor.dims[0]['target'] == 2 * old_radius
    new_size = max(1, int(1.5 * old_radius))
    for digit in str(new_size):
        QTest.keyClick(window, Qt.Key_0 + int(digit))
    QTest.keyClick(window, Qt.Key_Return)
    assert editor.dims[0]['target'] == new_size and editor.shapes[0]['r'] == new_size / 2
    QTest.keyClick(window, Qt.Key_Escape)
    app.setSketchTool('select')
    row = next(row for row in view.labels if row.get('id') == 'dim:0')
    QTest.mouseDClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(view, row['x'], row['y']))
    QTest.qWait(45)
    assert visual_item(window, 'sketchDimensionValue').hasActiveFocus()
    QTest.keyClick(window, Qt.Key_Escape)


def sketch_angle_workflow(window, app, view):
    app.newOf('part')
    replies = []
    shapes = [{'type': 'line', 'x1': -35, 'y1': -18, 'x2': 35, 'y2': -18, 'fixed': True},
              {'type': 'line', 'x1': -35, 'y1': -18, 'x2': 5, 'y2': 22}]
    app.session.execute('sketch', {'shapes': shapes}, replies.append)
    assert replies[0]['ok'], replies[0]
    app.editFeature(replies[0]['id'])
    wait_for_view()
    editor = app._sketch
    badge = visual_item(window, 'sketchDefinitionStatus')
    assert badge.isVisible() and badge.property('text') == '欠约束 · 4 个自由度'

    def scene_xy(point):
        return model_point(view, planes.to_world([point], editor.plane, editor.offset)[0])

    QTest.keyClick(window, Qt.Key_D)
    for point in ((0, -18), (-15, 2)):
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_xy(point))
    assert editor.operation and editor.operation['mode'] == 'angle', editor.operation
    place = scene_xy((5, -4))
    QTest.mouseMove(window, place)
    assert any(row['text'] == '45°' and row['kind'] == 'dim' for row in view.labels), view.labels
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, place)
    QTest.qWait(45)
    assert visual_item(window, 'sketchDimensionValue').hasActiveFocus()
    QTest.keyClick(window, Qt.Key_6)
    QTest.keyClick(window, Qt.Key_0)
    QTest.keyClick(window, Qt.Key_Return)
    assert editor.dims[0]['target'] == 60 and badge.property('text') == '欠约束 · 3 个自由度'
    QTest.keyClick(window, Qt.Key_Escape)
    app.setSketchTool('select')
    label = next(row for row in view.labels if row.get('id') == 'dim:0')
    assert label['text'] == '60°'
    QTest.mouseDClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(view, label['x'], label['y']))
    QTest.qWait(45)
    assert visual_item(window, 'sketchDimensionValue').hasActiveFocus()
    app.sketchAction('toggle_dimension')
    assert editor.dim_labels()[0][0] == '(60°)' and badge.property('text') == '欠约束 · 4 个自由度'

    editor.selection = [1]
    app.sketchAction('flag:fixed')
    assert badge.property('text') == '完全约束'
    app.undo()
    assert badge.property('text') == '欠约束 · 4 个自由度'
    app.cancelSketch()
    assert not badge.isVisible()


def sketch_command_favorites(window, app, popup, query, results):
    def click(name):
        button = visual_item(window, name)
        assert button.isVisible() and button.isEnabled(), name
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(button, button.width() / 2, button.height() / 2))
        QTest.qWait(25)

    QTest.keyClick(window, Qt.Key_S)
    query.setProperty('text', 'center rectangle')
    QTest.qWait(25)
    star = 'pinCommand_tool:crect'
    click(star)
    assert popup.property('visible') and query.property('activeFocus') and app._sketch.tool == 'select'
    assert visual_item(window, star).property('selected')
    query.setProperty('text', '')
    assert app.commandResults('')[0]['id'] == 'tool:crect'
    QTest.keyClick(window, Qt.Key_Down, Qt.ControlModifier)
    QTest.qWait(25)
    assert results.property('currentIndex') == 1 and app.commandResults('')[1]['id'] == 'tool:crect'
    click('moveCommandUp_tool:crect')
    assert results.property('currentIndex') == 0 and Settings().favorite_commands('sketch')[0] == 'tool:crect'
    QTest.keyClick(window, Qt.Key_Escape)
    QTest.keyClick(window, Qt.Key_S)
    assert popup.property('visible') and results.property('currentIndex') == 0
    QTest.keyClick(window, Qt.Key_D, Qt.ControlModifier)
    assert app.commandResults('')[0]['id'] == 'tool:line' and not app.hasCustomCommandFavorites()
    QTest.keyClick(window, Qt.Key_Down, Qt.ControlModifier)
    QTest.qWait(25)
    click('resetCommandFavorites')
    assert app.commandResults('')[0]['id'] == 'tool:line' and not app.hasCustomCommandFavorites()
    QTest.keyClick(window, Qt.Key_Escape)


def sketch_projection_workflow(window, app, view, folder):
    app.newOf('part')

    def command(name, expected=True, **args):
        replies = []
        app.session.execute(name, args, replies.append)
        assert replies[0]['ok'] is expected, replies[0]
        return replies[0]

    base = command('sketch', shapes=[{'type': 'rect', 'w': 40, 'h': 30}])['id']
    plate = command('extrude', sketch=base, distance=10)['id']
    app._sketch_at('XY', 10)
    app.viewAction('normal')
    wait_for_view()
    view.forceActiveFocus()
    editor = app._sketch
    badge = visual_item(window, 'sketchDefinitionStatus')
    QTest.keyClick(window, Qt.Key_P)
    assert editor.tool == 'convert' and editor.reference_faces
    visible_edge = next(edge['id'] for edge in view._full['edges'] if np.allclose(edge['mid'], (0, -15, 10)))
    expected_ref = editor.references[editor.reference_edges[visible_edge]]['projection_ref']
    near = model_point(view, (0, -15, 10))
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, near)
    assert len(editor.shapes) == 1 and editor.shapes[0]['projection_ref'] == expected_ref
    top = model_point(view, (0, 0, 10))
    QTest.mouseClick(window, Qt.LeftButton, Qt.ControlModifier, top)
    assert len(editor.shapes) == 4 and all(shape.get('projection_ref') for shape in editor.shapes)
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert len(editor.shapes) == 1
    QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
    assert len(editor.shapes) == 4 and badge.property('text') == '完全约束'
    assert set(view._data['drawing'][1]) == {6.0}
    app.finishSketch()
    child = app.session.document.last('sketch')
    rise = command('extrude', sketch=child, distance=2)['id']

    shape = app.session.document.find(base)['params']['shapes'][0]
    command('edit_feature', id=base, params={'shapes': [dict(shape, w=60)]})
    assert np.isclose(app.session.model['props']['volume'], 60 * 30 * 12)
    app.editFeature(child)
    assert {abs(shape['x1']) for shape in app._sketch.shapes} == {30.0}
    QTest.keyClick(window, Qt.Key_P)
    assert view._full['props']['bbox_max'][2] == 10 and app.session.model['props']['bbox_max'][2] == 12
    QTest.keyClick(window, Qt.Key_Escape)
    assert app.sketchActive and view._full['props']['bbox_max'][2] == 12
    app.cancelSketch()

    broken_path = str(Path(folder) / 'broken-projection.gform')
    command('suppress_feature', expected=False, id=plate)
    assert app.session.model['status'][rise] == 'skipped'
    app.saveDocument(broken_path)
    app.newDocument()
    app.openDocument(broken_path)
    app.editFeature(child)
    wait_for_view()
    editor = app._sketch
    assert badge.property('text') == '4 条投影断开' and set(view._data['drawing'][1]) == {7.0}
    app.viewAction('normal')
    wait_for_view()
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, (0, -15, 10)))
    assert editor.selected is not None
    app._drop_context()
    QTest.qWait(65)
    unlink = visual_item(window, 'sketchPropertyAction_projection_unlink')
    assert unlink.isVisible()
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(unlink, unlink.width() / 2, unlink.height() / 2))
    assert badge.property('text') == '3 条投影断开'
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert badge.property('text') == '4 条投影断开'
    app.cancelSketch()


def sketch_curved_projection_workflow(window, app, view, folder):
    app.newOf('part')

    def command(name, **params):
        replies = []
        app.session.execute(name, params, replies.append)
        assert replies[-1]['ok'], replies[-1]
        return replies[-1]['id']

    source = command('sketch', shapes=[dict(type='ellipse', rx=20, ry=8, a0=180, a1=360),
                                       dict(type='spline', points=[[20, 0], [0, 16], [-20, 0]], style=True)])
    command('extrude', sketch=source, distance=10)
    app._sketch_at('XY', 10)
    app.viewAction('normal')
    wait_for_view()
    editor = app._sketch
    view.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_P)
    assert editor.tool == 'convert'
    QTest.mouseClick(window, Qt.LeftButton, Qt.ControlModifier, model_point(view, (0, 0, 10)))
    projected = {shape['type']: shape for shape in editor.shapes}
    assert set(projected) == {'ellipse', 'spline'} and all(shape.get('projection_ref') for shape in projected.values())
    assert projected['spline']['bezier_degrees'] == [2]
    assert editor.definition().freedom == 0
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert not editor.shapes
    QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
    assert {shape['type']: shape for shape in editor.shapes} == projected
    assert set(view._data['drawing'][1]) == {6.0}
    app.finishSketch()
    child = app.session.document.last('sketch')
    solid = command('extrude', sketch=child, distance=2)
    raw = app.session.document.find(source)['params']['shapes']
    target = str(Path(folder) / 'curved-projection.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    assert app.session.model['status'][solid] == 'ok'
    np.testing.assert_allclose(app.session.model['props']['volume'], 12 * (80 * np.pi + 40 * 16 / 3))
    command('edit_feature', id=source, params={'shapes': [dict(raw[0], ry=12), dict(raw[1], points=[[20, 0], [0, 24], [-20, 0]])]})
    np.testing.assert_allclose(app.session.model['props']['volume'], 12 * (120 * np.pi + 320))
    app.editFeature(child)
    updated = {shape['type']: shape for shape in app._sketch.shapes}
    assert updated['ellipse']['ry'] == 12 and updated['spline']['points'][1] == [0, 24]
    assert [shape['projection_ref'] for shape in updated.values()] == [shape['projection_ref'] for shape in projected.values()]
    app.cancelSketch()


def sketch_derived_workflow(window, app, view):
    app.newOf('part')
    replies = []
    shapes = [{'type': 'circle', 'cx': 20, 'cy': 0, 'r': 8},
              {'type': 'line', 'x1': 0, 'y1': -24, 'x2': 0, 'y2': 24, 'construction': True}]
    app.session.execute('sketch', {'shapes': shapes}, replies.append)
    assert replies[0]['ok'], replies[0]
    app.editFeature(replies[0]['id'])
    wait_for_view()
    editor = app._sketch
    badge = visual_item(window, 'sketchDefinitionStatus')

    def at(xpos, ypos):
        return model_point(view, planes.to_world([(xpos, ypos)], editor.plane, editor.offset)[0])

    def click(name):
        control = visual_item(window, name)
        assert control.isVisible() and control.isEnabled(), name
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(control, control.width() / 2, control.height() / 2))

    def enter_distance(keys, confirm=True):
        QTest.qWait(40)
        click('sketchOffsetDistance')
        assert visual_item(window, 'sketchOffsetDistance').hasActiveFocus()
        QTest.keyClick(window, Qt.Key_A, Qt.ControlModifier)
        for key in keys:
            QTest.keyClick(window, key)
        if confirm:
            QTest.keyClick(window, Qt.Key_Return)

    view.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_O)
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(28, 0))
    assert editor.tool == 'offset' and editor.draft['source'] == 0
    QTest.qWait(40)
    click('sketchOption_derived_link_mode')
    assert not editor.link_copies
    click('sketchOption_derived_link_mode')
    assert editor.link_copies
    enter_distance((Qt.Key_Minus, Qt.Key_2, Qt.Key_Period, Qt.Key_5))
    assert editor.tool == 'select' and editor.shapes[2]['r'] == 5.5
    assert editor.shapes[2]['derived']['distance'] == -2.5
    enter_distance((Qt.Key_3, Qt.Key_Period, Qt.Key_2, Qt.Key_5), confirm=False)
    click('propsOk')
    assert editor.shapes[2]['r'] == 11.25, editor.shapes[2]
    assert 6 in set(view._data['drawing'][1])

    view.forceActiveFocus()
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(31.25, 0))
    app._drop_context()
    assert editor.selected == 2
    QTest.keyClick(window, Qt.Key_S)
    query = window.findChild(QObject, 'commandQuery')
    query.setProperty('text', 'mirror entities')
    QTest.keyClick(window, Qt.Key_Return)
    assert editor.tool == 'mirror', app.commandResults('mirror entities')
    QTest.mouseMove(window, at(0, 8))
    assert editor.preview() is not None and editor.preview()['cx'] == -20
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(0, 8))
    mirror = editor.shapes[3]
    assert mirror['derived']['axis'] == editor.shapes[1]['entity_id'] and mirror['r'] == 11.25
    app._drop_context()

    QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, at(0, 8))
    QTest.mouseMove(window, at(6, 8))
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, at(6, 8))
    assert editor.shapes[1]['x1'] > 4 and editor.shapes[3]['cx'] > -12
    assert editor.shapes[3]['entity_id'] == mirror['entity_id']
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert editor.shapes[3] == mirror and editor.shapes[1]['x1'] == 0
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(0, 8))
    app._drop_context()
    QTest.keyClick(window, Qt.Key_Delete)
    assert badge.property('text') == '1 个草图关联断开' and 7 in set(view._data['drawing'][1])
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(-31.25, 0))
    app._drop_context()
    QTest.qWait(45)
    click('sketchPropertyAction_derived_unlink')
    assert 'derived' not in editor.shapes[2] and editor.shapes[2]['entity_id'] == mirror['entity_id']
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert badge.property('text') == '1 个草图关联断开'
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert not app.sketchDefinition['broken_derived'] and len(editor.shapes) == 4
    app.cancelSketch()


def sketch_chain_offset_workflow(window, app, view, folder):
    app.newOf('part')

    def command(name, **params):
        replies = []
        app.session.execute(name, params, replies.append)
        assert replies[0]['ok'], replies[0]
        return replies[0]['id']

    def click(name):
        control = visual_item(window, name)
        assert control.isVisible() and control.isEnabled(), name
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(control, control.width() / 2, control.height() / 2))

    def distance(keys, confirm=True):
        QTest.qWait(45)
        click('sketchOffsetDistance')
        assert visual_item(window, 'sketchOffsetDistance').hasActiveFocus()
        QTest.keyClick(window, Qt.Key_A, Qt.ControlModifier)
        for key in keys:
            QTest.keyClick(window, key)
        if confirm:
            QTest.keyClick(window, Qt.Key_Return)

    corners = [(-18, -12), (18, -12), (18, 12), (-18, 12)]
    source = [{'type': 'line', 'x1': start[0], 'y1': start[1], 'x2': end[0], 'y2': end[1]}
              for start, end in zip(corners, corners[1:] + corners[:1])]
    sketch = command('sketch', shapes=source)
    app.editFeature(sketch)
    wait_for_view()
    editor = app._sketch

    def at(xpos, ypos):
        return model_point(view, planes.to_world([(xpos, ypos)], editor.plane, editor.offset)[0])

    view.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_O)
    hover_view(window, view, at(0, -12))
    assert sum(state == 1 for _, _, state in editor.drawing()[0]) == 4
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(0, -12))
    assert editor.tool == 'offset' and len(editor.selection) == 4
    QTest.qWait(45)
    click('sketchOption_offset_chain_mode')
    assert not editor.offset_chain and editor.selection == [0]
    click('sketchOption_offset_chain_mode')
    assert editor.offset_chain and len(editor.selection) == 4
    hover_view(window, view, at(0, -9.5))
    assert editor._offset_distance() < 0 and len(editor._preview_shapes()) == 4
    distance((Qt.Key_Minus, Qt.Key_2, Qt.Key_Period, Qt.Key_5))
    assert editor.tool == 'select' and editor.selection == [4, 5, 6, 7]
    copies = editor.shapes[4:]
    assert len({shape['derived']['group'] for shape in copies}) == 1
    assert [shape['derived']['distance'] for shape in copies] == [-2.5] * 4

    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(0, 0))
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(15.5, 0))
    app._drop_context()
    assert editor.selected in range(4, 8)
    distance((Qt.Key_Minus, Qt.Key_1, Qt.Key_Period, Qt.Key_2, Qt.Key_5), confirm=False)
    click('propsOk')
    edited = editor.shapes[4:]
    assert [shape['derived']['distance'] for shape in edited] == [-1.25] * 4
    assert [shape['entity_id'] for shape in edited] == [shape['entity_id'] for shape in copies]
    view.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert editor.shapes[4:] == copies
    QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
    assert editor.shapes[4:] == edited
    app.finishSketch()
    solid = command('extrude', sketch=sketch, distance=3)
    expected = (36 * 24 - 33.5 * 21.5) * 3
    assert np.isclose(app.session.model['props']['volume'], expected)
    target = str(Path(folder) / 'chain-offset-workflow.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    assert app.session.model['status'][solid] == 'ok' and np.isclose(app.session.model['props']['volume'], expected)
    app.editFeature(sketch)
    assert app._sketch.shapes[4:] == edited and not app.sketchDefinition['broken_derived']
    app.cancelSketch()


def sketch_arc_workflow(window, app, view, folder):
    app.newOf('part')
    app.session.selection['plane'] = 'XY'
    app.startSketch()
    wait_for_view()
    editor = app._sketch
    editor.snaps = editor.snaps | {'grid'}

    def at(xpos, ypos):
        return model_point(view, planes.to_world([(xpos, ypos)], editor.plane, editor.offset)[0])

    def click(xpos, ypos):
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(xpos, ypos))

    def press(key, modifier=Qt.NoModifier):
        QTest.keyClick(window, key, modifier)

    view.forceActiveFocus()
    press(Qt.Key_A)
    assert editor.tool == 'arc'
    menu = visual_item(window, 'sketchArcMenu')
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(menu, menu.width() / 2, menu.height() / 2))
    QTest.qWait(40)
    item = visual_item(window, 'menuItem_arc3')
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))
    assert editor.tool == 'arc3'
    click(-10, 0)
    click(10, 0)
    hover_view(window, view, at(0, 10))
    assert editor.preview()['type'] == 'arc'
    click(0, 10)
    assert np.isclose(editor.shapes[0]['r'], 10)
    press(Qt.Key_Z, Qt.ControlModifier)
    assert not editor.shapes

    press(Qt.Key_L)
    click(-15, -10)
    click(15, -10)
    press(Qt.Key_A)
    assert editor.tool == 'tangent_arc' and editor.draft['source'] == 0
    hover_view(window, view, at(15, 10))
    assert editor.preview()['type'] == 'arc'
    click(15, 10)
    assert editor.tool == 'line' and editor.draft['tail_ref'] == (1, ('end', 1))
    click(-15, 10)
    press(Qt.Key_A)
    assert editor.tool == 'tangent_arc'
    click(-15, -10)
    assert editor.tool == 'line' and editor.draft is None
    tangents = [relation for relation in editor.constraints if relation['kind'] == 'tangent']
    assert len(tangents) == 2 and [relation['shapes'] for relation in tangents] == [[0, 1], [2, 3]]
    app.finishSketch()
    sketch = app.session.document.last('sketch')
    replies = []
    app.session.execute('extrude', {'sketch': sketch, 'distance': 3}, replies.append)
    assert replies[0]['ok'], replies[0]
    expected = (30 * 20 + np.pi * 10 ** 2) * 3
    assert np.isclose(app.session.model['props']['volume'], expected)
    target = str(Path(folder) / 'tangent-arcs.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    assert np.isclose(app.session.model['props']['volume'], expected)
    app.editFeature(sketch)
    assert [relation for relation in app._sketch.constraints if relation['kind'] == 'tangent'] == tangents
    app.cancelSketch()


def sketch_fillet_workflow(window, app, view, folder):
    app.newOf('part')
    source = [{'type': 'line', 'x1': -28, 'y1': 0, 'x2': 20, 'y2': 0, 'entity_id': 'diameter'},
              {'type': 'arc', 'cx': 0, 'cy': 0, 'r': 20, 'a0': 0, 'a1': 220, 'entity_id': 'rim'}]
    replies = []
    app.session.execute('sketch', {'shapes': source}, replies.append)
    assert replies[0]['ok'], replies[0]
    sketch = replies[-1]['id']
    app.editFeature(sketch)
    wait_for_view()
    editor = app._sketch

    def at(xpos, ypos):
        return model_point(view, planes.to_world([(xpos, ypos)], editor.plane, editor.offset)[0])

    def click(xpos, ypos):
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(xpos, ypos))

    def click_item(name):
        item = visual_item(window, name)
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    def radius(*keys):
        QTest.qWait(30)
        click_item('formNumber_opt_radius')
        assert visual_item(window, 'formNumber_opt_radius').hasActiveFocus()
        QTest.mouseMove(window, at(20, 0))
        hover_view(window, view, at(20, 0))
        QTest.keyClick(window, Qt.Key_A, Qt.ControlModifier)
        for key in keys:
            QTest.keyClick(window, key)

    view.forceActiveFocus()
    click_item('sketchFillet')
    assert editor.tool == 'fillet'
    hover_view(window, view, at(20, 0))
    assert editor.preview()['r'] == 5 and any(row['text'].startswith('R 5') for row in view.labels)
    original = editor.snapshot()
    notices = []
    app.notice.connect(notices.append)
    radius(Qt.Key_4, Qt.Key_0)
    assert editor.options['radius'] == 40 and editor.preview() is None
    click(20, 0)
    assert editor.snapshot() == original and any('太大' in notice for notice in notices)
    app.notice.disconnect(notices.append)
    radius(Qt.Key_4)
    preview = editor.preview()
    assert preview is not None and preview['r'] == 4, (editor.options, editor.cursor, editor._fillet_preview()[1])
    click(20, 0)
    first = editor.snapshot()
    assert len(first[0]) == 3 and first[0][2]['r'] == 4

    click(-7, 0)
    assert editor._fillet_first == (0, 0)
    QTest.keyClick(window, Qt.Key_Escape)
    assert editor._fillet_first is None and editor.tool == 'fillet'
    click(-7, 0)
    arc_pick = (-10 * np.sqrt(3), 10)
    hover_view(window, view, at(*arc_pick))
    preview = editor.preview()
    np.testing.assert_allclose([preview['cx'], preview['cy'], preview['r']], [-np.sqrt(240), 4, 4])
    assert editor.snapshot() == first
    click(*arc_pick)
    both = editor.snapshot()
    assert len(both[0]) == 4 and both[0][-1] == preview
    assert sum(relation['kind'] == 'tangent' for relation in both[2]) == 4
    view.forceActiveFocus()
    for key, snapshot in ((Qt.Key_Z, first), (Qt.Key_Z, original), (Qt.Key_Y, first), (Qt.Key_Y, both)):
        QTest.keyClick(window, key, Qt.ControlModifier)
        assert editor.snapshot() == snapshot
    app.finishSketch()
    stored = app.session.document.find(sketch)['params']
    assert stored['constraints'] == both[2]
    assert stored['shapes'][:2] == both[0][:2]
    new_ids = [shape['entity_id'] for shape in stored['shapes'][2:]]
    assert len(set(new_ids)) == 2 and all(new_ids)
    assert [dict(arc, entity_id=identifier) for arc, identifier in zip(both[0][2:], new_ids)] == stored['shapes'][2:]

    app.session.execute('extrude', {'sketch': sketch, 'distance': 3}, replies.append)
    assert replies[-1]['ok'], replies[-1]
    solid = replies[-1]['id']
    centre = np.sqrt(240)
    angle = np.arctan2(4, centre)
    expected = 3 * (20 ** 2 * (np.pi - 2 * angle) / 2 + 4 * centre + 4 ** 2 * (np.pi / 2 + angle))
    np.testing.assert_allclose(app.session.model['props']['volume'], expected, rtol=1e-10)
    target = str(Path(folder) / 'sketch-fillets.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    assert app.session.model['status'][solid] == 'ok'
    np.testing.assert_allclose(app.session.model['props']['volume'], expected, rtol=1e-10)
    app.editFeature(sketch)
    assert app._sketch.snapshot() == (stored['shapes'], both[1], stored['constraints'], both[3])
    app.cancelSketch()


def sketch_curve_edit_workflow(window, app, view, folder):
    app.newOf('part')
    source = [dict(type='ellipse', cx=-26, cy=0, rx=13, ry=8, entity_id='ellipse'),
              dict(type='line', x1=-39, y1=0, x2=-13, y2=0, entity_id='chord'),
              dict(type='spline', points=[[14, 0], [22, 16], [30, 0]], style=True, entity_id='spline'),
              dict(type='line', x1=34, y1=-8, x2=14, y2=-8, entity_id='base'),
              dict(type='line', x1=14, y1=-8, x2=14, y2=0, entity_id='side')]
    replies = []
    app.session.execute('sketch', {'shapes': source}, replies.append)
    assert replies[-1]['ok'], replies[-1]
    sketch = replies[-1]['id']
    app.editFeature(sketch)
    wait_for_view()
    editor = app._sketch

    def at(xpos, ypos):
        world = planes.to_world([(xpos, ypos)], editor.plane, editor.offset)[0]
        return model_point(view, world)

    def click(xpos, ypos):
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at(xpos, ypos))

    def click_item(name):
        item = visual_item(window, name)
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    original = editor.snapshot()
    view.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_T)
    assert editor.tool == 'trim'
    hover_view(window, view, at(-26, 8))
    mark = editor.preview()
    assert mark['type'] == 'ellipse' and editor.snapshot() == original
    np.testing.assert_allclose([mark['a0'], mark['a1']], [0, 180], atol=1e-9)
    orange = [(start, end) for start, end, state in editor.drawing()[0] if state == 1]
    assert orange and all(min(start[1], end[1]) >= -1e-9 for start, end in orange)
    click(-26, 8)
    trimmed = editor.snapshot()
    assert trimmed != original and trimmed[0][0]['entity_id'] == 'ellipse'
    np.testing.assert_allclose([trimmed[0][0]['a0'], trimmed[0][0]['a1']], [180, 360], atol=1e-9)
    click_item('sketchTrimMenu')
    QTest.qWait(40)
    click_item('menuItem_extend')
    assert editor.tool == 'extend'
    hover_view(window, view, at(29, 1.875))
    mark = editor.preview()
    assert mark['type'] == 'line' and editor.snapshot() == trimmed
    np.testing.assert_allclose([mark['x1'], mark['y1'], mark['x2'], mark['y2']], [30, 0, 34, -8], atol=1e-9)
    click(29, 1.875)
    extended = editor.snapshot()
    assert extended[0][2]['entity_id'] == 'spline' and extended[0][2]['bezier_degrees'] == [2, 1], editor.shapes[2]
    np.testing.assert_allclose(extended[0][2]['points'][-1], [34, -8])
    view.forceActiveFocus()
    for key, expected in ((Qt.Key_Z, trimmed), (Qt.Key_Z, original), (Qt.Key_Y, trimmed), (Qt.Key_Y, extended)):
        QTest.keyClick(window, key, Qt.ControlModifier)
        assert editor.snapshot() == expected
    app.finishSketch()
    app.session.execute('extrude', {'sketch': sketch, 'distance': 3}, replies.append)
    assert replies[-1]['ok'], replies[-1]
    expected = (np.pi * 13 * 8 / 2 + 16 * 16 / 3 + 16 * 8 + 4 * 8 / 2) * 3
    np.testing.assert_allclose(app.session.model['props']['volume'], expected, rtol=1e-9)
    target = str(Path(folder) / 'curve-edits.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    np.testing.assert_allclose(app.session.model['props']['volume'], expected, rtol=1e-9)
    app.editFeature(sketch)
    assert app._sketch.snapshot() == extended
    app.cancelSketch()


def spatial_sketch_workflow(window, app, view, folder):
    session = app.session
    app.newOf('part')
    app.setTab('sketch')
    view.snap_view('iso')
    wait_for_view()

    def click_item(name, double=False):
        QTest.qWait(35)
        item = visual_item(window, name)
        assert item.isVisible(), name
        click = QTest.mouseDClick if double else QTest.mouseClick
        click(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    def point(world, modifiers=Qt.NoModifier):
        QTest.mouseClick(window, Qt.LeftButton, modifiers, model_point(view, world))

    def key(code, modifiers=Qt.NoModifier):
        QTest.keyClick(window, code, modifiers)

    before = session.document.revision
    click_item('spatialSketchMenu')
    click_item('menuItem_sketch3d')
    editor = app._spatial
    assert editor is not None and not editor.path.points and not app.canUndo
    assert visual_item(window, 'spatialCoordinates').isVisible()
    key(Qt.Key_Return)
    assert app._spatial is editor and session.document.revision == before
    hover_view(window, view, model_point(view, (0, 0, 0)))
    assert '原点' in app.hoverText and view._spatial_cursor == (0, 0, 0)
    point((0, 0, 0))
    for plane, target in (('YZ', (0, 0, 24)), ('XZ', (24, 0, 24)), ('XY', (24, 24, 24))):
        key(Qt.Key_Tab)
        assert editor.plane == plane, (editor.plane, view.hasActiveFocus())
        hover_view(window, view, model_point(view, target))
        assert any(view._data['drawing'][1] == 3) and 'Z ' in app.hoverText
        point(target, Qt.ShiftModifier)
    path = editor.path
    first, second, third, last = path.points
    assert first == (0, 0, 0) and second[:2] == (0, 0) and second[2] == third[2] == last[2] and third[0] == last[0]
    np.testing.assert_allclose(path.points, [[0, 0, 0], [0, 0, 24], [24, 0, 24], [24, 24, 24]], atol=0.6)
    assert abs(np.linalg.det(path.points[1:])) > 10000

    start, end = model_point(view, last), model_point(view, (last[0], 32, last[2]))
    QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseMove(window, end)
    assert editor.path == path and view._spatial_grab is not None
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, end)
    moved = editor.path
    assert moved.points[:3] == path.points[:3] and moved.points[-1][2] == last[2] and moved.points[-1][1] > 30
    key(Qt.Key_Z, Qt.ControlModifier)
    assert editor.path == path and app.canRedo
    key(Qt.Key_Y, Qt.ControlModifier)
    assert editor.path == moved
    key(Qt.Key_Z, Qt.ControlModifier)
    point(last)
    key(Qt.Key_Delete)
    assert editor.path.points == path.points[:3]
    key(Qt.Key_Z, Qt.ControlModifier)
    assert editor.path == path and session.document.revision == before
    app.startCommand('extrude')
    app.newDocument()
    assert app._spatial is editor and editor.path == path and not session.document.features
    key(Qt.Key_Return)
    assert not app.spatialSketch['active'] and app.canUndo and not app.canRedo
    identifier = session.selection['feature']
    feature = session.document.find(identifier)
    assert feature['type'] == 'sketch3d' and feature['params'] == path.params()
    assert session.document.revision == before + 1 and session.model['status'][identifier] == 'ok'
    np.testing.assert_allclose(session.model['sketches'][identifier], np.stack([path.points[:-1], path.points[1:]], axis=1))

    click_item('featureRow_' + identifier, double=True)
    editor = app._spatial
    assert editor is not None and editor.path == path and identifier not in view._sketch_owner
    item = visual_item(window, 'spatialCoordinates')
    click_item('spatialCoordinates')
    key(Qt.Key_A, Qt.ControlModifier)
    key(Qt.Key_1)
    assert item.property('text') == '1'
    click_item('spatialFormAccept')
    assert app._spatial is editor and app.spatialSketch['error'] and session.document.revision == before + 1
    key(Qt.Key_Escape)
    assert app._spatial is None and identifier in view._sketch_owner and session.document.find(identifier)['params'] == path.params()

    replies = []
    session.execute('sketch', {'plane': 'XY', 'shapes': [dict(type='circle', cx=0, cy=0, r=1.5)]}, replies.append)
    assert replies[-1]['ok'], replies[-1]
    profile = replies[-1]['id']
    app.selectFeature(identifier)
    app.startCommand('sweep')
    assert forms.values_of(app._form)['path'] == identifier and forms.values_of(app._form)['sketch'] == profile
    click_item('featureFormAccept')
    sweep = session.document.features[-1]
    assert sweep['type'] == 'sweep' and session.model['status'][sweep['id']] == 'ok', session.model['status']
    expected = np.pi * 1.5 ** 2 * np.linalg.norm(np.diff(path.points, axis=0), axis=1).sum()
    np.testing.assert_allclose(session.model['props']['volume'], expected, rtol=0.02)
    target = str(Path(folder) / 'spatial-sweep.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    assert session.document.find(identifier)['params'] == path.params() and session.model['status'][sweep['id']] == 'ok'
    np.testing.assert_allclose(session.model['props']['volume'], expected, rtol=0.02)
    click_item('featureRow_' + identifier, double=True)
    revised = list(path.points)
    revised[-1] = (last[0], last[1] + 12, last[2])
    app.setField('points', '; '.join(','.join(map(str, coords)) for coords in revised))
    click_item('spatialFormAccept')
    assert session.document.find(identifier)['params']['points'] == [list(coords) for coords in revised]
    assert session.model['status'][sweep['id']] == 'ok' and session.model['props']['volume'] > expected
    key(Qt.Key_Z, Qt.ControlModifier)
    np.testing.assert_allclose(session.model['props']['volume'], expected, rtol=0.02)

    app.newOf('part')
    app.startCommand('sketch3d')
    app.setField('points', '0, 0, 0; 0, 0, 24; 24, 0, 24; 24, 24, 24')
    click_item('formOption_kind_spline')
    click_item('formCheck_closed')
    QTest.qWait(210)
    samples = app._spatial.samples
    assert samples is not None and len(samples) > 10 and not session.document.features
    click_item('spatialFormAccept')
    stored = session.document.features[-1]
    assert stored['params']['closed'] and stored['params']['kind'] == 'spline' and app._spatial is None
    np.testing.assert_array_equal(session.model['sketches'][stored['id']], samples)


def spatial_face_workflow(window, app, view):
    session = app.session
    app.newOf('part')

    def execute(command, **params):
        replies = []
        session.execute(command, params, replies.append)
        assert replies[-1]['ok'], replies[-1]
        return replies[-1].get('id')

    def click(name):
        item = visual_item(window, name)
        assert item.isVisible(), name
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    identifier = execute('plane', base='XY', offset=15, angle=34)
    execute('sketch', plane=identifier, shapes=[dict(type='rect', cx=30, cy=8, w=42, h=24)])
    execute('extrude', distance=11)
    frame = session.model['work_planes'][identifier]
    base, _, _, normal = planes.frame(frame)
    view.snap_view('iso')
    app.selectFeature(identifier)
    before = session.document.revision
    app.startCommand('sketch3d')
    assert app._spatial.plane == SELECTED_PLANE and app._spatial.reference == frame
    np.testing.assert_allclose(app._spatial.anchor(), base)
    QTest.keyClick(window, Qt.Key_Escape)
    app.startCommand('sketch3d')
    editor = app._spatial
    assert editor.plane == 'XY'

    preset_before = app.navigationPreset
    start, end = scene_point(view, view.width() / 2, view.height() / 2), scene_point(view, view.width() / 2 + 43, view.height() / 2 + 20)
    for preset, modifier, rotates in (('solidworks', Qt.NoModifier, True), ('solidworks', Qt.ShiftModifier, False),
                                     ('fusion', Qt.NoModifier, False), ('fusion', Qt.ShiftModifier, True)):
        app.setNavigationPreset(preset)
        heading = view.view_state()[:2]
        target = view.view_state()[2]
        QTest.mousePress(window, Qt.MiddleButton, modifier, start)
        QTest.mouseMove(window, end)
        QTest.mouseRelease(window, Qt.MiddleButton, modifier, end)
        assert (view.view_state()[:2] != heading) == rotates and not editor.path.points
        if not rotates:
            assert not np.array_equal(view.view_state()[2], target)
    app.setNavigationPreset(preset_before)
    view.snap_view('iso')

    vertices = session.model['vertices']
    screen, depths = view._camera.project(vertices, view.width(), view.height())
    near, far = int(depths.argmin()), int(depths.argmax())
    assert view._spatial_snap(*screen[far]) is None
    corner = tuple(vertices[near])
    local = model_point(view, corner)
    body_id = session.model['bodies'][0]['id']
    app._body_action(body_id, 'toggle')
    assert view._spatial_snap(*screen[near]) is None
    app._body_action(body_id, 'toggle')
    hover_view(window, view, local)
    assert view._spatial_cursor == corner and '实体顶点' in app.hoverText
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, local)
    assert editor.path.points == (corner,)
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert not editor.path.points

    click('spatialPickPlane')
    assert app.spatialSketch['pickingPlane']
    QTest.keyClick(window, Qt.Key_Escape)
    assert not app.spatialSketch['pickingPlane'] and app._spatial is editor
    click('spatialPickPlane')
    cap = next(face for face in session.model['faces'] if face.get('normal') is not None and face['normal'] @ normal > 0.999)
    centre = cap['center']
    local = model_point(view, centre)
    hover_view(window, view, local)
    assert view._hover == ('face', cap['id'])
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, local)
    assert editor.plane == SELECTED_PLANE and not editor.picking_plane and not editor.path.points
    offset = float(np.asarray(centre) @ normal)
    _, across, up, _ = planes.frame(editor.support)
    for target in (np.asarray(centre) - across * 6, np.asarray(centre) + across * 7 + up * 3):
        QTest.mouseClick(window, Qt.LeftButton, Qt.ControlModifier, model_point(view, target))
        assert np.isclose(np.asarray(editor.path.points[-1]) @ normal, offset, atol=1e-7)
        np.testing.assert_allclose(editor.path.points[-1], target, atol=0.4)
    QTest.keyClick(window, Qt.Key_Tab)
    assert editor.plane == 'XY'
    click('formOption_work_plane_' + SELECTED_PLANE)
    assert editor.plane == SELECTED_PLANE
    app.viewAction('normal')
    wait_for_view()
    np.testing.assert_allclose(view._camera.basis()[0], -normal, atol=1e-7)
    QTest.keyClick(window, Qt.Key_Escape)
    assert app._spatial is None and session.document.revision == before


def surface_curve_workflow(window, app, view, folder):
    session = app.session
    app.newOf('part')

    def execute(command, **params):
        replies = []
        session.execute(command, params, replies.append)
        assert replies[-1]['ok'], replies[-1]
        return replies[-1].get('id')

    def click(name, *, double=False):
        QTest.qWait(35)
        item = visual_item(window, name)
        assert item.isVisible() and item.isEnabled(), name
        (QTest.mouseDClick if double else QTest.mouseClick)(window, Qt.LeftButton, Qt.NoModifier,
                                                           scene_point(item, item.width() / 2, item.height() / 2))
        QTest.qWait(25)

    def cylinder(angle, height):
        return 20 * math.cos(angle), 20 * math.sin(angle), height

    def point(world):
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, world))

    base = execute('sketch', shapes=[dict(type='circle', cx=0, cy=0, r=20)])
    source_body = execute('extrude', sketch=base, distance=44)
    view.snap_view('right')
    app.setTab('sketch')
    wait_for_view()
    before = session.document.revision
    click('spatialSketchMenu')
    click('menuItem_curve_surface')
    editor = app._surface_sketch
    assert editor is not None and editor.picking_face and not editor.path.points
    assert visual_item(window, 'surfaceCoordinates').isVisible()
    side = next(face['id'] for face in session.model['faces'] if face['type'] == 'cylinder')
    spot = model_point(view, cylinder(0.1, 22))
    hover_view(window, view, spot)
    assert view._hover == ('face', side)
    point(cylinder(0.1, 22))
    assert editor.face == side and not editor.picking_face and not editor.path.points
    assert editor.path.faces[0]['owner'] == source_body
    QTest.keyClick(window, Qt.Key_Return)
    assert app._surface_sketch is editor and session.document.revision == before

    targets = [cylinder(-0.42, 11), cylinder(-0.05, 23), cylinder(0.38, 34)]
    for target in targets:
        point(target)
    QTest.qWait(195)
    assert len(editor.path.points) == 3 and editor.preview is not None and not editor.error, (editor.path, editor.error)
    assert editor.path.wrap and abs(editor.path.points[1][0] - editor.path.points[2][0]) > 0.8
    np.testing.assert_allclose(editor.world, targets, atol=0.35)
    path = editor.path
    start, end = model_point(view, editor.world[1]), model_point(view, cylinder(0.06, 29))
    QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseMove(window, end)
    assert view._surface_grab is not None and editor.path == path
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, end)
    changed = editor.path
    assert changed.points[1] != path.points[1] and changed.points[::2] == path.points[::2]
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert editor.path == path and app.canRedo
    QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
    assert editor.path == changed
    QTest.keyClick(window, Qt.Key_Delete)
    assert editor.path == changed
    QTest.qWait(195)
    point(editor.world[1])
    QTest.keyClick(window, Qt.Key_Delete)
    assert editor.path.points == changed.points[::2]
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert editor.path == changed and session.document.revision == before
    click('surfacePickFace')
    assert editor.picking_face
    QTest.keyClick(window, Qt.Key_Escape)
    assert app._surface_sketch is editor and not editor.picking_face
    QTest.qWait(195)
    samples = editor.preview['lines']
    assert samples is not None and len(samples) > 10
    points = samples.reshape(-1, 3)
    np.testing.assert_allclose(np.linalg.norm(points[:, :2], axis=1), 20, atol=1e-5)
    assert np.min(points[:, 0]) > 17 and 0 < np.min(points[:, 2]) and np.max(points[:, 2]) < 44
    click('surfaceFormAccept')
    identifier = session.document.features[-1]['id']
    assert app._surface_sketch is None and session.document.find(identifier)['params'] == changed.params(), (
        app.surfaceSketch, session.document.find(identifier), changed.params(), session.model['status'])
    np.testing.assert_array_equal(session.model['sketches'][identifier], samples)

    extra = execute('sketch', shapes=[dict(type='rect', cx=68, cy=0, w=18, h=12)])
    execute('extrude', sketch=extra, distance=22, op='new')
    assert len(view._full['bodies']) == 2
    click('featureRow_' + identifier, double=True)
    editor = app._surface_sketch
    assert editor is not None and editor.path == changed and len(view._full['bodies']) == 1
    click('surfaceCoordinates')
    QTest.keyClick(window, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClick(window, Qt.Key_2)
    click('surfaceFormAccept')
    assert app._surface_sketch is editor and app.surfaceSketch['error']
    app.setField('points', '0.92, 0.22; 0.99, 0.44; 0.06, 0.72')
    QTest.qWait(195)
    assert editor.preview['lines'] is not None and not app.surfaceSketch['error']
    params = editor.path.params()
    click('surfaceFormAccept')
    assert app._surface_sketch is None and len(view._full['bodies']) == 2
    assert session.document.find(identifier)['params'] == params and session.model['status'][identifier] == 'ok'
    target = str(Path(folder) / 'surface-curve.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    assert session.document.find(identifier)['params'] == params and session.model['status'][identifier] == 'ok'

    app.startCommand('curve_surface_offset')
    assert app._form['kind'] == 'curve_surface_offset'
    if next(field for field in app._form['fields'] if field['key'] == 'path')['value'] != identifier:
        app.setField('path', identifier)
    app.setField('distance', 25.0)
    QTest.qWait(250)
    assert app.previewNote and not len(view._curve_preview), app.previewNote
    app.setField('distance', 2.0)
    QTest.qWait(250)
    preview = view._curve_preview.copy()
    assert len(preview) > 10 and not app.previewNote, (len(preview), app.previewNote)
    source = session.model['sketches'][identifier].reshape(-1, 2, 3)

    def distances_to_curve(points, segments):
        starts, directions = segments[:, 0], segments[:, 1] - segments[:, 0]
        squared = np.einsum('ij,ij->i', directions, directions)
        projection = np.einsum('ijk,ijk->ij', points[:, None] - starts[None], directions[None]) / squared[None]
        nearest = starts[None] + np.clip(projection, 0.0, 1.0)[:, :, None] * directions[None]
        return np.linalg.norm(points[:, None] - nearest, axis=2).min(axis=1)

    gaps = distances_to_curve(preview.reshape(-1, 3), source)
    np.testing.assert_allclose(gaps, 2.0, atol=1e-3)

    app.setField('reverse', True)
    QTest.qWait(250)
    reversed_preview = view._curve_preview.copy()
    reversed_points = reversed_preview.reshape(-1, 3)
    np.testing.assert_allclose(distances_to_curve(reversed_points, source), 2.0, atol=1e-3)
    np.testing.assert_allclose(distances_to_curve(reversed_points, preview.reshape(-1, 2, 3)), 4.0, atol=5e-3)
    app.acceptForm()
    offset = session.document.features[-1]['id']
    assert session.model['status'][offset] == 'ok'
    saved_lines = session.model['sketches'][offset]
    np.testing.assert_array_equal(saved_lines, reversed_preview)
    target = str(Path(folder) / 'surface-offset.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    assert session.model['status'][offset] == 'ok'
    np.testing.assert_array_equal(session.model['sketches'][offset], saved_lines)

    click('featureRow_' + offset, double=True)
    assert app._form['kind'] == 'curve_surface_offset' and app._form['editing'] == offset
    QTest.qWait(250)
    assert len(view._curve_preview) > 10 and not app.previewNote
    app.setField('distance', 3.0)
    QTest.qWait(250)
    edited_preview = view._curve_preview.copy()
    np.testing.assert_allclose(distances_to_curve(edited_preview.reshape(-1, 3), source), 3.0, atol=2e-3)
    app.acceptForm()
    assert session.document.find(offset)['params']['distance'] == 3.0
    assert session.model['status'][offset] == 'ok'
    edited_lines = session.model['sketches'][offset]
    np.testing.assert_array_equal(edited_lines, edited_preview)
    target = str(Path(folder) / 'surface-offset-edited.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    assert session.document.find(offset)['params']['distance'] == 3.0
    assert session.model['status'][offset] == 'ok'
    np.testing.assert_array_equal(session.model['sketches'][offset], edited_lines)

    app.newOf('part')
    profile = execute('sketch', plane='XZ', shapes=[
        dict(type='line', x1=0, y1=0, x2=10, y2=0),
        dict(type='line', x1=10, y1=0, x2=0, y2=30),
        dict(type='line', x1=0, y1=30, x2=0, y2=0),
    ])
    execute('revolve', sketch=profile, axis='SY', angle=360)
    face = next(face for face in session.model['faces'] if face['type'] == 'cone')
    reference = {'point': face['center'], 'area': face['area'], 'type': face['type'],
                 'owner': face.get('feature'), 'index': face['id']}
    cone_path = execute('curve_surface', faces=[reference], points=[[0.05, 0.15], [0.20, 0.32], [0.4, 0.48]])
    app.selectFeature(cone_path)
    app.startCommand('curve_surface_offset')
    if next(field for field in app._form['fields'] if field['key'] == 'path')['value'] != cone_path:
        app.setField('path', cone_path)
    QTest.qWait(250)
    cone_preview = view._curve_preview.copy()
    assert len(cone_preview) > 10 and not app.previewNote, app.previewNote
    app.acceptForm()
    cone_offset = session.document.features[-1]['id']
    assert session.model['status'][cone_offset] == 'ok'
    np.testing.assert_array_equal(session.model['sketches'][cone_offset], cone_preview)

    app.newOf('part')
    profile = execute('sketch', plane='XZ', shapes=[
        dict(type='arc', cx=0, cy=0, r=10, a0=-90, a1=90),
        dict(type='line', x1=0, y1=10, x2=0, y2=-10),
    ])
    execute('revolve', sketch=profile, axis='SY', angle=360)
    face = next(face for face in session.model['faces'] if face['type'] == 'sphere')
    reference = {'point': face['center'], 'area': face['area'], 'type': face['type'],
                 'owner': face.get('feature'), 'index': face['id']}
    sphere_path = execute('curve_surface', faces=[reference],
                          points=[[0.05, 0.54], [0.20, 0.58], [0.40, 0.62]])
    app.selectFeature(sphere_path)
    app.startCommand('curve_surface_offset')
    if next(field for field in app._form['fields'] if field['key'] == 'path')['value'] != sphere_path:
        app.setField('path', sphere_path)
    QTest.qWait(250)
    sphere_preview = view._curve_preview.copy()
    assert len(sphere_preview) > 10 and not app.previewNote, app.previewNote
    app.setField('reverse', True)
    QTest.qWait(250)
    sphere_preview = view._curve_preview.copy()
    assert len(sphere_preview) > 10 and not app.previewNote, app.previewNote
    app.acceptForm()
    sphere_offset = session.document.features[-1]['id']
    assert session.model['status'][sphere_offset] == 'ok'
    np.testing.assert_array_equal(session.model['sketches'][sphere_offset], sphere_preview)
    target = str(Path(folder) / 'surface-sphere-offset.gform')
    app.saveDocument(target)
    app.newDocument()
    app.openDocument(target)
    assert session.model['status'][sphere_offset] == 'ok'
    np.testing.assert_array_equal(session.model['sketches'][sphere_offset], sphere_preview)

    from tests.smoke_surface_torus import torus_offset_workflow
    torus_offset_workflow(app, view, folder)


def sketch_trim_stroke_workflow(window, app, view):
    app.newOf('part')
    heights = (-12, -4, 4, 12)
    bars = [dict(type='line', x1=-20, y1=height, x2=20, y2=height) for height in heights]
    divider = dict(type='line', x1=5, y1=-20, x2=5, y2=20, fixed=True)
    replies = []
    app.session.execute('sketch', {'shapes': [*bars, divider]}, replies.append)
    assert replies[-1]['ok'], replies[-1]
    app.editFeature(replies[-1]['id'])
    wait_for_view()
    editor = app._sketch

    def at(xpos, ypos):
        return model_point(view, planes.to_world([(xpos, ypos)], editor.plane, editor.offset)[0])

    start, finish = at(15, -17), at(15, 17)
    original = editor.snapshot()
    view.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_T)
    assert editor.tool == 'trim'

    def drag():
        QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(window, finish)
        assert editor.snapshot() == original
        ends, states, _ = view._data['drawing']
        orange = ends[states == 1]
        expected = planes.to_world([(xpos, height) for height in heights for xpos in (5, 20)], editor.plane, editor.offset)
        np.testing.assert_allclose(orange, expected)

    drag()
    QTest.keyClick(window, Qt.Key_Escape)
    assert not any(view._data['drawing'][1] == 1) and editor.tool == 'trim'
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, finish)
    assert editor.snapshot() == original
    drag()
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, finish)
    trimmed = editor.snapshot()
    assert trimmed[0] == [*(dict(shape, x2=5) for shape in original[0][:-1]), original[0][-1]]
    assert not any(view._data['drawing'][1] == 1)
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert editor.snapshot() == original
    QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
    assert editor.snapshot() == trimmed
    app.cancelSketch()


def sketch_box_workflow(window, app, view):
    app.newOf('part')
    shapes = [{'type': 'line', 'x1': -32, 'y1': -3, 'x2': 32, 'y2': -3},
              {'type': 'line', 'x1': -5, 'y1': 2, 'x2': 5, 'y2': 6},
              {'type': 'circle', 'cx': 22, 'cy': 14, 'r': 3}]
    replies = []
    app.session.execute('sketch', {'shapes': shapes}, replies.append)
    assert replies[0]['ok'], replies[0]
    app.editFeature(replies[0]['id'])
    wait_for_view()
    editor = app._sketch
    original = editor.snapshot()

    def drag(low, high, *, crossing=False, modifier=Qt.NoModifier):
        corners = [model_point(view, spot) for spot in planes.to_world((low, high), editor.plane, editor.offset)]
        start, end = sorted(corners, key=lambda point: point.x(), reverse=crossing)
        QTest.mousePress(window, Qt.LeftButton, modifier, start)
        QTest.mouseMove(window, end)
        assert len(view.band) == 4 and view.bandCrossing == crossing, (editor.box(), view.band)
        assert view.band[0][1] == view.band[1][1] and view.band[1][0] == view.band[2][0]
        QTest.mouseRelease(window, Qt.LeftButton, modifier, end)
        assert not view.band and not editor.clicked

    drag((-12, -9), (12, 10))
    assert editor.selection == [1]
    drag((-12, -9), (12, 10), crossing=True)
    assert editor.selection == [0, 1]
    drag((16, 9), (28, 20), modifier=Qt.ControlModifier)
    assert editor.selection == [0, 1, 2] and editor.snapshot() == original
    QTest.keyClick(window, Qt.Key_Delete)
    assert not editor.shapes
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert editor.snapshot() == original
    app.cancelSketch()


def sketch_and_extrude(window, app, view):
    popup = window.findChild(QObject, 'commandPalette')
    query = window.findChild(QObject, 'commandQuery')
    results = window.findChild(QObject, 'commandResults')
    QTest.keyClick(window, Qt.Key_S)
    assert popup.property('visible') and query.property('activeFocus')
    assert results.property('count') == 3
    QTest.keyClick(window, Qt.Key_Escape)
    assert not popup.property('visible')

    app.closeStart()
    app.session.selection['plane'] = 'XY'
    QTest.keyClick(window, Qt.Key_S)
    assert results.property('count') == 8
    QTest.keyClick(window, Qt.Key_Return)
    assert app.sketchActive and not popup.property('visible')
    wait_for_view()
    sketch_command_favorites(window, app, popup, query, results)
    QTest.keyClick(window, Qt.Key_S)
    QTest.keyClick(window, Qt.Key_R)
    assert query.property('text') == 'r' and app._sketch.tool == 'select'
    query.setProperty('text', 'rectangle')
    QTest.keyClick(window, Qt.Key_Down)
    assert results.property('currentIndex') == 1
    QTest.keyClick(window, Qt.Key_Up)
    QTest.keyClick(window, Qt.Key_Return)
    assert app._sketch.tool == 'rect'
    QTest.keyClick(window, Qt.Key_S)
    QTest.keyClick(window, Qt.Key_Escape)
    assert app.sketchActive and not popup.property('visible')

    start = scene_point(view, view.width() * 0.35, view.height() * 0.32)
    finish = scene_point(view, view.width() * 0.63, view.height() * 0.61)
    QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseMove(window, finish)
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, finish)
    assert len(app._sketch.shapes) == 1
    QTest.keyClick(window, Qt.Key_S)
    query.setProperty('text', '拉伸凸台')
    QTest.keyClick(window, Qt.Key_Return)
    assert not app.sketchActive and app._form['kind'] == 'extrude'
    app.setField('distance', 12.0)
    app.acceptForm()
    assert app.session.model['has_body']
    assert abs(app.session.model['props']['bbox_max'][2] - 12.0) < 1e-5


def linked_face_workflow(window, app, view, folder):
    document = app.session.document
    plate = document.last('extrude')
    reference = {'feature': plate, 'cap': 'end'}
    top = next(face for face in app.session.model['faces'] if face.get('sketch_support', {}).get('ref') == reference)
    centre = np.asarray(top['center'])
    radius = min(app.session.model['props']['size'][:2]) / 6
    revision = document.revision
    app.viewAction('top')
    wait_for_view()

    bar = window.findChild(QObject, 'sceneContextBar')
    face_point = model_point(view, centre)
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, face_point)
    assert bar.property('visible') and app.session.selection['faces'] == [top['id']]
    QTest.keyClick(window, Qt.Key_Escape)
    assert not bar.property('visible') and app.session.selection['faces'] == [top['id']]
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, face_point)
    QTest.keyClick(window, Qt.Key_S)
    assert window.findChild(QObject, 'commandPalette').property('visible') and not bar.property('visible')
    QTest.keyClick(window, Qt.Key_Escape)
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, face_point)
    QTest.keyClick(window, Qt.Key_S, Qt.ShiftModifier)
    assert app.sketchActive and app._sketch.face_ref == reference
    app.cancelSketch()
    assert document.revision == revision

    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, face_point)
    assert bar.property('visible') and app.session.selection['faces'] == [top['id']]
    action = visual_item(window, 'contextAction_face_sketch')
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(action, action.width() / 2, action.height() / 2))
    assert app.sketchActive and app._sketch.face_ref == reference

    app.setSketchTool('circle')
    start, end = model_point(view, centre), model_point(view, centre + (radius, 0, 0))
    QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseMove(window, end)
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, end)
    edit_circle_dimension(window, app, view)
    assert app._sketch.shapes[0]['type'] == 'circle'
    app.startCommand('extrude')
    child = document.last('sketch')
    assert document.find(child)['params']['face_ref'] == reference
    np.testing.assert_allclose(view._handle[0][2], 12)
    app.setField('distance', 2)
    app.acceptForm()
    assert abs(app.session.model['props']['bbox_max'][2] - 14) < 1e-6

    app.editFeature(plate)
    app.setField('distance', 20)
    QTest.qWait(250)
    assert not app.previewNote
    assert abs(view._data['extras'][0]['high'][2] - 22) < 1e-6
    assert abs(app.session.model['props']['bbox_max'][2] - 14) < 1e-6
    app.acceptForm()
    app.cancelForm()
    assert abs(app.session.model['props']['bbox_max'][2] - 22) < 1e-6

    path = str(Path(folder) / 'linked.gform')
    app.saveDocument(path)
    app.newOf('part')
    app.openDocument(path)
    assert abs(app.session.model['props']['bbox_max'][2] - 22) < 1e-6
    app.editFeature(child)
    assert app.sketchActive and app._sketch.face_ref == reference
    assert app._sketch.plane['origin'][2] == 20
    app.finishSketch()

    app.toggleSuppress(plate)
    assert app.session.model['status'][child].startswith('error: ')
    QTest.qWait(135)
    row = visual_item(window, 'featureRow_' + child)
    menu = window.findChild(QObject, 'designRowMenu')
    QTest.mouseClick(window, Qt.RightButton, Qt.NoModifier, scene_point(row, row.width() / 2, row.height() / 2))
    assert menu.property('visible') and menu.property('target') == child
    menu.choose('sketch_plane')
    assert menu.property('visible') and menu.property('choosingPlane')
    menu.choose('XY')
    assert app.session.model['status'][child] == 'ok'
    assert document.find(child)['params']['face_ref'] is None
    app.undo()
    assert app.session.model['status'][child].startswith('error: ')
    app.undo()
    assert abs(app.session.model['props']['bbox_max'][2] - 22) < 1e-6

    app.selectFeature(child)
    before = app.session.model['props']['volume']
    app.startCommand('cut')
    QTest.qWait(250)
    assert not app.previewNote and view._data['extras']
    app.acceptForm()
    circle = document.find(child)['params']['shapes'][0]
    expected = before - np.pi * circle['r'] ** 2 * 20
    np.testing.assert_allclose(app.session.model['props']['volume'], expected, rtol=1e-7)


def reselect_sketch_plane(window, app, view, folder):
    app.newOf('part')
    session, notices = app.session, []
    app.notice.connect(notices.append)

    def execute(command, **params):
        replies = []
        session.execute(command, params, replies.append)
        assert replies[0]['ok'], replies[0]
        return replies[0].get('id')

    shape = {'type': 'rect', 'w': 40, 'h': 30}
    base = execute('sketch', shapes=[shape])
    plate = execute('extrude', sketch=base, distance=10)
    top = {'feature': plate, 'cap': 'end'}
    child = execute('sketch', face_ref=top, shapes=[shape])
    execute('extrude', sketch=child, distance=2)
    assert all(face.get('sketch_support', {}).get('ref') != top for face in session.model['faces'])
    document = session.document
    revision = document.revision
    data = document.to_data()
    app.viewAction('right')
    wait_for_view()

    def choose_from_history():
        assert app.planePickState['active'] and view.pick_faces_only
        assert document.upto is None and session.model is not view._full
        np.testing.assert_allclose(view._full['props']['bbox_max'], (20, 15, 10))
        assert any(face.get('sketch_support', {}).get('ref') == top for face in view._full['faces'])
        face = next(face for face in view._full['faces'] if face['normal'] and face['normal'][0] > 0.99)
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, face['center']))
        assert app.planePickState['canApply'], notices
        assert view._selection['faces'] == [face['id']] and session.selection['faces'] == []
        return face['sketch_support']['ref']

    row = visual_item(window, 'featureRow_' + child)
    menu = window.findChild(QObject, 'designRowMenu')
    QTest.mouseClick(window, Qt.RightButton, Qt.NoModifier, scene_point(row, row.width() / 2, row.height() / 2))
    assert menu.property('visible') and menu.property('target') == child
    menu.choose('sketch_plane')
    menu.choose('@pick-face')
    ref = choose_from_history()
    assert ref['feature'] == plate and 'edge' in ref
    assert visual_item(window, 'applySketchPlane').isEnabled()
    QTest.keyClick(window, Qt.Key_Escape)
    assert not app.planePickState['active'] and view._full is session.model and not view.pick_faces_only
    assert document.revision == revision and document.to_data() == data

    app.setSketchPlane(child, '@pick-face')
    assert choose_from_history() == ref
    validating = []
    with patch.object(session.builder, 'outline', side_effect=lambda *args: validating.append(args[-1])):
        QTest.keyClick(window, Qt.Key_Return)
        assert app.planePickState['active'] and not app.planePickState['canApply']
        QTest.keyClick(window, Qt.Key_Escape)
    assert len(validating) == 1 and not app.planePickState['active']
    validating[0]({'errors': []}, None)
    assert document.to_data() == data and document.revision == revision

    app.setSketchPlane(child, '@pick-face')
    assert choose_from_history() == ref
    QTest.keyClick(window, Qt.Key_Return)
    assert not app.planePickState['active'] and view._full is session.model, notices
    assert document.revision == revision + 1 and document.upto is None
    assert document.find(child)['params']['face_ref'] == ref
    np.testing.assert_allclose(session.model['props']['bbox_max'][0], 22)
    app.undo()
    assert document.find(child)['params']['face_ref'] == top
    np.testing.assert_allclose(session.model['props']['bbox_max'][2], 12)
    app.redo()
    assert document.find(child)['params']['face_ref'] == ref

    app.editFeature(base)
    app._sketch.selection = [0]
    app.setField('w', 50)
    app.finishSketch()
    np.testing.assert_allclose(session.model['sketch_planes'][child]['origin'], (25, 0, 0))
    np.testing.assert_allclose(session.model['props']['bbox_max'][0], 27)
    path = str(Path(folder) / 'reselected.gform')
    app.saveDocument(path)
    app.openDocument(path)
    assert document.find(child)['params']['face_ref'] == ref
    np.testing.assert_allclose(session.model['props']['bbox_max'][0], 27)

    waiting = []
    with patch.object(session.builder, 'outline', side_effect=lambda *args: waiting.append(args[-1])):
        app.setSketchPlane(child, '@pick-face')
        assert app.planePickState['active'] and not view.pick_faces_only
        app.newOf('part')
    assert len(waiting) == 1 and not app.planePickState['active']
    waiting[0]({'has_body': True}, None)
    assert view._full is session.model and not document.features and not view.pick_faces_only
    app.openDocument(path)
    app.notice.disconnect(notices.append)


def reselect_fixed_face(window, app, view, folder):
    session = app.session
    path = str(Path(folder) / 'fixed-support.step')
    replies = []
    session.execute('export', {'path': path}, replies.append)
    assert replies.pop()['ok']
    app.openDocument(path)
    assert session.model['has_body']
    session.execute('sketch', {'shapes': [{'type': 'circle', 'r': 1}]}, replies.append)
    child = replies.pop()['id']
    app.setSketchPlane(child, '@pick-face')
    assert app.planePickState['active']
    app.viewAction('right')
    wait_for_view()
    face = max((face for face in view._full['faces'] if face['normal'] and face['normal'][0] > 0.99),
               key=lambda face: face['center'][0])
    assert 'sketch_support' not in face
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, face['center']))
    assert app.planePickState['canApply']
    button = visual_item(window, 'applySketchPlane')
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(button, button.width() / 2, button.height() / 2))
    assert not app.planePickState['active'] and view._full is session.model
    params = session.document.find(child)['params']
    assert params['face_ref'] is None and isinstance(params['plane'], dict)
    np.testing.assert_allclose(params['plane']['origin'], (27, 0, 0), atol=1e-8)
    app.editFeature(child)
    assert app.sketchActive and '固定平面' in app.sketchTitle
    app.finishSketch()
    reports = []
    session.query('inspect', {'rules': {'proofing': True}}, lambda report, error: reports.append((report, error)))
    report, error = reports[0]
    assert error is None and report['proof']['sketch_normals'][child] == [1, 0, 0]


def switch_navigation(window, app, view):
    QTest.keyClick(window, Qt.Key_Comma, Qt.ControlModifier)
    QTest.qWait(180)
    preset = visual_item(window, 'navigationPreset_fusion')
    assert preset.isVisible()
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(preset, preset.width() / 2, preset.height() / 2))
    assert app.navigationPreset == view.navigation_preset == Settings(app.settingsPath).navigation == 'fusion'
    QTest.keyClick(window, Qt.Key_Escape)
    assert not preset.isVisible()


def click_cube(window, app, view):
    cube = window.findChild(QQuickItem, 'viewCubeBody')
    bar = window.findChild(QObject, 'viewBar')
    QTest.keyClick(window, Qt.Key_Space)
    assert bar.property('orientationOpen')
    QTest.keyClick(window, Qt.Key_Escape)
    assert not bar.property('orientationOpen')
    QTest.keyClick(window, Qt.Key_Space)
    QTest.keyClick(window, Qt.Key_Down)
    QTest.keyClick(window, Qt.Key_Return)
    assert not bar.property('orientationOpen')
    wait_for_view()
    np.testing.assert_allclose(view._camera.basis()[0], (0, -1, 0), atol=1e-5)
    for across, up, direction in ((0., 0., (0, -1, 0)), (0., 0.85, (0, -1, 1)), (0.85, 0.85, (1, -1, 1))):
        app.viewAction('iso')
        wait_for_view()
        before = view.view_state()
        axes = np.array(view.axes)[:, :2]
        point = np.array([cube.width() / 2, cube.height() / 2]) + cube.width() * 0.267 * (np.array([across, -1., up]) @ axes)
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(cube, *point))
        wait_for_view()
        after = view.view_state()
        np.testing.assert_allclose(after[:2], cube_angles(*direction), atol=1e-5)
        np.testing.assert_allclose(after[2], before[2], atol=1e-5)
        assert after[3] == before[3]


def multi_body_workflow(window, app, view):
    app.newOf('part')
    session, notices = app.session, []
    app.notice.connect(notices.append)

    def execute(command, **params):
        replies = []
        session.execute(command, params, replies.append)
        assert replies[0]['ok'], replies[0]
        return replies[0].get('id')

    def click(name, button=Qt.LeftButton):
        QTest.qWait(35)
        item = visual_item(window, name)
        assert item.isVisible(), name
        QTest.mouseClick(window, button, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    def plate(center):
        return execute('sketch', shapes=[{'type': 'rect', 'cx': center, 'w': 20, 'h': 10}])

    execute('extrude', sketch=plate(-5), distance=10)
    plate(5)
    app.startCommand('extrude')
    click('formOption_op_new')
    assert forms.values_of(app._form)['op'] == 'new'
    app.acceptForm()
    left, right = session.model['bodies']
    left_row, right_row = 'bodyRow_' + left['id'], 'bodyRow_' + right['id']
    click(left_row)
    assert session.selection['body'] == left['id'] and view._selection['faces'] == left['faces']
    click(left_row, Qt.RightButton)
    menu = window.findChild(QObject, 'designRowMenu')
    assert menu.property('visible') and menu.property('target') == left['id']
    menu.choose('toggle')
    assert not np.isin(view._model['tri_face'], left['faces']).any()
    assert set(view._model['tri_face']) == set(right['faces'])
    click(left_row, Qt.RightButton)
    menu.choose('toggle')
    click(right_row, Qt.RightButton)
    menu.choose('isolate')
    assert set(view._model['tri_face']) == set(right['faces'])
    app.toggleShow('isolate_exit')
    assert set(view._model['tri_face']) == set(left['faces'] + right['faces'])

    app.escape()
    execute('sketch', shapes=[{'type': 'circle', 'r': 2}])
    app.viewAction('top')
    wait_for_view()
    app.startCommand('cut')
    click('formOption_cut_scope_selected')
    assert view.pick_faces_only
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, (9, 0, 10)))
    assert forms.values_of(app._form)['body_scope'] == [right['ref']], notices
    assert view._selection['faces'] == right['faces']
    QTest.qWait(250)
    assert view._data['extras'] and not app.previewNote, app.previewNote
    app.acceptForm()
    cut = session.document.last('extrude')
    initial = {body['id']: body['volume'] for body in session.model['bodies']}
    np.testing.assert_allclose([initial[left['id']], initial[right['id']]], [2000, 2000 - 40 * np.pi])

    execute('extrude', sketch=plate(28), distance=10, op='new')
    app.editFeature(cut)
    source = app._feature_input['model']
    assert len(session.model['bodies']) == 3 and len(source['bodies']) == 2
    assert app._form['available_bodies'] == [left['ref'], right['ref']]
    click('formOption_end_surface')
    view._camera.pan(110, 0, view.height())
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, (-8, 0, 10)))
    assert len(app._feature_input['selection']['faces']) == 1, notices
    click('formPick_body_scope')
    click('formPickOption_' + left['ref'])
    click('formPickOption_' + right['ref'])
    assert forms.values_of(app._form)['body_scope'] == [left['ref']]
    assert len(app._feature_input['selection']['faces']) == 1
    app.acceptForm()
    app.cancelForm()
    assert view._full is session.model and not view.pick_faces_only
    params = session.document.find(cut)['params']
    assert params['target'][0]['point'][2] == 10 and params['body_scope'] == [left['ref']]
    edited = {body['id']: body['volume'] for body in session.model['bodies']}
    np.testing.assert_allclose([edited[left['id']], edited[right['id']]], [2000 - 40 * np.pi, 2000])

    waiting = []
    with patch.object(session.builder, 'outline', side_effect=lambda *args: waiting.append(args[-1])):
        app.editFeature(cut)
        assert app._form['input_wait']
        app.cancelForm()
    assert len(waiting) == 1
    waiting[0](source, None)
    assert view._full is session.model and app._form is None and not view.pick_faces_only
    app.notice.disconnect(notices.append)


def combine_body_workflow(window, app, view):
    app.newOf('part')
    session = app.session

    def execute(command, **params):
        replies = []
        session.execute(command, params, replies.append)
        assert replies[0]['ok'], replies[0]
        return replies[0].get('id')

    def click(name):
        QTest.qWait(35)
        item = visual_item(window, name)
        assert item.isVisible(), name
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    def plate(center, operation='new'):
        sketch = execute('sketch', shapes=[{'type': 'rect', 'cx': center, 'w': 20, 'h': 10}])
        execute('extrude', sketch=sketch, distance=10, op=operation)

    plate(-5, 'add')
    plate(5)
    left, right = session.model['bodies']
    app.viewAction('top')
    wait_for_view()
    view._camera.pan(110, 0, view.height())
    click('combineBodiesButton')
    assert app._form['active'] == 'target' and not forms.values_of(app._form)['target']
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, (-8, 0, 10)))
    assert forms.values_of(app._form)['target'] == left['ref'] and app._form['active'] == 'tools'
    click('bodyRow_' + right['ref'])
    assert forms.values_of(app._form)['tools'] == [right['ref']]
    click('formOption_op_cut')
    click('formCheck_keep_tools')
    assert forms.values_of(app._form)['keep_tools']
    QTest.qWait(220)
    assert view._data['extras'] and not app.previewNote, app.previewNote
    click('formCheck_show_preview')
    assert not view._data['extras']
    click('formCheck_show_preview')
    QTest.qWait(220)
    assert view._data['extras'] and not app.previewNote, app.previewNote
    QTest.keyClick(window, Qt.Key_Return)
    combine = session.document.last('combine_bodies')
    assert app._form is None and not view.pick_faces_only
    np.testing.assert_allclose([body['volume'] for body in session.model['bodies']], [1000, 2000])

    plate(38)
    QTest.keyClick(window, Qt.Key_S)
    window.findChild(QObject, 'commandQuery').setProperty('text', 'boolean')
    QTest.keyClick(window, Qt.Key_Return)
    assert app._form['kind'] == 'combine_bodies'
    QTest.keyClick(window, Qt.Key_Escape)
    item = visual_item(window, 'featureRow_' + combine)
    point = scene_point(item, item.width() / 2, item.height() / 2)
    QTest.mouseDClick(window, Qt.LeftButton, Qt.NoModifier, point)
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, point)
    assert app._form is not None and app._form['editing'] == combine
    assert app._form['available_bodies'] == [left['ref'], right['ref']]
    assert len(app._feature_input['model']['bodies']) == 2 and len(session.model['bodies']) == 3
    click('formPick_target')
    click('bodyRow_' + right['ref'])
    click('formPickOption_' + left['ref'])
    assert forms.values_of(app._form)['target'] == right['ref'] and forms.values_of(app._form)['tools'] == [left['ref']]
    click('formOption_op_common')
    click('formCheck_keep_tools')
    QTest.qWait(220)
    assert view._data['extras'] and not app.previewNote, app.previewNote
    assert view._data['extras'][0]['high'][0] == 5
    app.acceptForm()
    QTest.keyClick(window, Qt.Key_Escape)
    assert view._full is session.model and not view.pick_faces_only
    bodies = {body['ref']: body['volume'] for body in session.model['bodies']}
    assert left['ref'] not in bodies and len(bodies) == 2
    np.testing.assert_allclose(bodies[right['ref']], 1000)

    app.newOf('part')
    profiles = [{'type': 'rect', 'cx': 8 * index, 'w': 5, 'h': 5} for index in range(32)]
    execute('extrude', sketch=execute('sketch', shapes=profiles), distance=5, op='new')
    height = window.height()
    window.setHeight(window.minimumHeight())
    QTest.qWait(80)
    click('combineBodiesButton')
    assert app._form is not None and len(app._form['available_bodies']) == 32
    QTest.qWait(100)
    scroll = visual_item(window, 'featureFormScroll')
    assert scroll.property('interactive'), (scroll.property('contentHeight'), scroll.height(), window.height())
    point = scene_point(scroll, scroll.width() / 2, scroll.height() / 2)
    reach = QPointF(window.mapToGlobal(point))
    QCoreApplication.sendEvent(window, QWheelEvent(QPointF(point), reach, QPoint(), QPoint(0, -120),
                                                  Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
    QTest.qWait(180)
    assert scroll.property('contentY') > 0
    click('featureFormAccept')
    assert app._form['kind'] == 'combine_bodies' and session.document.last('combine_bodies') is None
    app.cancelForm()
    window.setHeight(height)


def pattern_body_workflow(window, app, view):
    app.newOf('part')
    session = app.session

    def execute(command, **params):
        replies = []
        session.execute(command, params, replies.append)
        assert replies[0]['ok'], replies[0]
        return replies[0].get('id')

    def click(name):
        QTest.qWait(35)
        item = visual_item(window, name)
        assert item.isVisible(), name
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    def plate(center):
        sketch = execute('sketch', shapes=[{'type': 'rect', 'cx': center, 'w': 20, 'h': 10}])
        return execute('extrude', sketch=sketch, distance=10, op='new')

    first, second = plate(-20), plate(20)
    left, right = session.model['bodies']
    app.viewAction('top')
    wait_for_view()
    view._camera.pan(95, 0, view.height())
    QTest.keyClick(window, Qt.Key_S)
    window.findChild(QObject, 'commandQuery').setProperty('text', 'linear pattern')
    QTest.keyClick(window, Qt.Key_Return)
    assert app._form['kind'] == 'pattern_linear' and app._form['active'] == 'features'
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, (-20, 0, 10)))
    assert forms.values_of(app._form)['features'] == [first]
    click('featureRow_' + second)
    assert forms.values_of(app._form)['features'] == [first, second]
    click('formOption_pattern_objects_bodies')
    assert app._form['active'] == 'bodies' and view.pick_faces_only
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, (-20, 0, 10)))
    assert forms.values_of(app._form)['bodies'] == [left['ref']]
    click('formPickOption_' + right['ref'])
    assert forms.values_of(app._form)['bodies'] == [left['ref'], right['ref']]
    click('bodyRow_' + right['ref'])
    assert forms.values_of(app._form)['bodies'] == [left['ref']]
    click('formPick_axis1')
    assert not view.pick_faces_only and app._form['active'] == 'axis1'
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, (-20, 5, 10)))
    assert forms.values_of(app._form)['axis1'].startswith('@')
    click('formOption_axis1_X')
    click('formPick_bodies')
    assert view.pick_faces_only
    QTest.qWait(220)
    assert view._data['extras'] and not app.previewNote, app.previewNote
    QTest.keyClick(window, Qt.Key_Return)
    identifier = session.document.last('pattern_linear')
    params = session.document.find(identifier)['params']
    assert params['bodies'] == [left['ref']] and params['features'] == []
    assert app._form is None and len(session.model['bodies']) == 4

    last = plate(95)
    item = visual_item(window, 'featureRow_' + identifier)
    point = scene_point(item, item.width() / 2, item.height() / 2)
    QTest.mouseDClick(window, Qt.LeftButton, Qt.NoModifier, point)
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, point)
    assert app._form is not None and app._form['editing'] == identifier
    assert app._form['available_bodies'] == [left['ref'], right['ref']]
    click('bodyRow_' + left['ref'])
    click('bodyRow_' + right['ref'])
    QTest.qWait(220)
    assert view._data['extras'][0]['high'][0] == 70
    click('featureFormAccept')
    assert session.document.find(identifier)['params']['bodies'] == [right['ref']]
    assert any(body['ref'].startswith(last + ':') for body in session.model['bodies'])
    QTest.keyClick(window, Qt.Key_Escape)
    assert view._full is session.model
    click('bodyRow_' + right['ref'])
    app.startCommand('mirror')
    assert forms.values_of(app._form)['pattern_objects'] == 'bodies'
    assert forms.values_of(app._form)['bodies'] == [right['ref']]
    QTest.keyClick(window, Qt.Key_Escape)


def assembly_mate_workflow(window, app, view, folder):
    paths = []
    for name, center in [('Base', -14), ('Loose', 14)]:
        sample, replies = Session(), []
        sample.execute('sketch', {'plane': 'XY', 'shapes': [{'type': 'rect', 'cx': center, 'cy': 0, 'w': 14, 'h': 12}]}, replies.append)
        assert replies[-1]['ok'], replies[-1]
        sample.execute('extrude', {'sketch': replies[-1]['id'], 'distance': 4}, replies.append)
        assert replies[-1]['ok'], replies[-1]
        path = str(Path(folder) / f'{name}.gform')
        sample.document.save(path)
        paths.append(path)
    app.newOf('part')
    app.newOf('assembly')
    sim = app.sim
    sim.addParts(paths)
    sim.placePart(1, 'move', 2, '20')
    app.viewAction('top')
    wait_for_view()

    def click(name):
        QTest.qWait(20)
        item = visual_item(window, name)
        assert item.isVisible() and item.isEnabled(), name
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    def faces():
        for center, height in [(-14, 4), (14, 24)]:
            QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(view, (center, 0, height)))
        assert len(sim.faceMate['picks']) == 2 and sim.faceMate['canApply'], sim.faceMate

    click('assemblyMateCommand')
    assert visual_item(window, 'faceMatePanel').isVisible() and view.mate_picking
    faces()
    click('faceMateFlip')
    click('faceMateOffset')
    QTest.keyClick(window, Qt.Key_3)
    assert sim.faceMate['value'] == '3' and sim._parts[1]['move'][2] == 20
    assert view._data['extras'][1]['alpha'] < 1.0
    np.testing.assert_allclose(view._data['extras'][1]['high'][2], 7)
    QTest.keyClick(window, Qt.Key_Escape)
    assert not sim.faceMate['active'] and not view.mate_picking and not sim.mates
    np.testing.assert_allclose(view._data['extras'][1]['high'][2], 24)

    popup = window.findChild(QObject, 'commandPalette')
    QTest.keyClick(window, Qt.Key_S)
    assert popup.property('visible')
    window.findChild(QObject, 'commandQuery').setProperty('text', 'mate')
    QTest.keyClick(window, Qt.Key_Return)
    assert sim.faceMate['active'] and not popup.property('visible')
    faces()
    click('faceMateFlip')
    click('faceMateOffset')
    QTest.keyClick(window, Qt.Key_3)
    QTest.keyClick(window, Qt.Key_Return)
    assert not sim.faceMate['active'] and len(sim.mates) == 1
    np.testing.assert_allclose(sim._parts[1]['move'], [0, 0, 3])

    target = str(Path(folder) / 'plates.gasm')
    app.saveDocument(target)
    app.newOf('part')
    app.openDocument(target)
    assert len(sim.mates) == 1 and not sim.mates[0]['error']
    np.testing.assert_allclose(sim._parts[1]['move'], [0, 0, 3])
    QTest.qWait(40)
    click('leftTab_props')
    click('faceMateEdit_0')
    assert sim.faceMate['editing'] and sim.faceMate['canApply']
    click('faceMateCancel')
    assert not sim.faceMate['active'] and not sim.dirty

    sim.setMateField(0, 'delete', '')
    sim.placePart(1, 'move', 0, '-28')
    app.viewAction('top')
    wait_for_view()
    click('assemblyMateCommand')
    screen, _ = view._camera.project([(-14, 0, 7)], view.width(), view.height())
    front = scene_point(view, *screen[0])
    view._hover_at(*screen[0])
    assert view._hover[0] == 'part_face' and view._hover[1][0] == 1
    assert len(view._data['extras'][1]['hover_points']) == 8
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, front)
    assert len(sim.faceMate['picks']) == 1
    click('faceMateThrough')
    assert view._data['extras'][1]['alpha'] == 0.25
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, front)
    assert sim.faceMate['canApply'] and not sim.faceMate['through']
    assert sim._mate_draft['picks'][1][0] == 0
    QTest.keyClick(window, Qt.Key_Escape)
    assert not sim.faceMate['active'] and not sim.mates

    def choose_kind(kind):
        combo = visual_item(window, 'faceMateKind')
        choices = [row['id'] for row in sim.faceMate['types']]
        assert combo.property('currentValue') == sim.faceMate['kind']
        steps = choices.index(kind) - choices.index(sim.faceMate['kind'])
        click('faceMateKind')
        for _ in range(abs(steps)):
            QTest.keyClick(window, Qt.Key_Down if steps > 0 else Qt.Key_Up)
        QTest.keyClick(window, Qt.Key_Return)
        assert sim.faceMate['active'] and sim.faceMate['kind'] == kind, sim.faceMate

    def type_value(name, value):
        click(name)
        for character in value:
            QTest.keyClick(window, Qt.Key_Minus if character == '-' else Qt.Key_0 + int(character))

    def exact_angle():
        return mating.measure(sim._mates[0], sim._parts, sim._face_tables())[0]

    sim.placePart(1, 'move', 0, '0')
    sim.placePart(1, 'move', 2, '20')
    view.snap_view('top')
    QTest.keyClick(window, Qt.Key_S)
    assert popup.property('visible')
    window.findChild(QObject, 'commandQuery').setProperty('text', 'angle mate')
    QTest.keyClick(window, Qt.Key_Return)
    assert sim.faceMate['active'] and not popup.property('visible')
    faces()
    choose_kind('angle')
    type_value('faceMateOffset', '60')
    QTest.keyClick(window, Qt.Key_Return)
    assert not sim.faceMate['active'] and sim.mates[0]['kind'] == 'angle'
    np.testing.assert_allclose(exact_angle(), 60, atol=1e-6)

    click('faceMateEdit_0')
    choose_kind('limit_angle')
    type_value('faceMateBound_min', '25')
    type_value('faceMateBound_max', '75')
    assert sim.faceMate['canApply'] and sim.faceMate['min'] == '25' and sim.faceMate['max'] == '75'
    QTest.keyClick(window, Qt.Key_Return)
    assert sim.mates[0]['kind'] == 'limit_angle' and not sim.faceMate['active']
    slider = visual_item(window, 'faceLimitSlider_0')
    assert slider.isVisible() and slider.isEnabled()
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(slider, 2, slider.height() / 2))
    np.testing.assert_allclose(exact_angle(), 25, atol=1e-6)

    view.snap_view('front')
    local = np.array([14, -6, 2])

    def angle_grip(angle):
        return mating.rotation((0, angle, 0)) @ local + sim._parts[1]['move']

    def angle_pixels(angle):
        screen, _ = view._camera.project([angle_grip(angle), angle_grip(angle + 0.1)], view.width(), view.height())
        return (screen[1] - screen[0]) / 0.1

    start = model_point(view, angle_grip(25))
    tangent = angle_pixels(25)
    limit = start + QPoint(*np.rint(tangent * 62).astype(int).tolist())
    QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start)
    assert view._joint_drag is not None and 'limit' in view._joint_drag
    QTest.mouseMove(window, limit)
    np.testing.assert_allclose(exact_angle(), 75, atol=1e-6)
    back = limit - QPoint(*np.rint(angle_pixels(75) * 14).astype(int).tolist())
    QTest.mouseMove(window, back)
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, back)
    assert 25 < exact_angle() < 74

    sim.setMateField(0, 'delete', '')
    for axis in range(3):
        sim.placePart(1, 'turn', axis, '0')
    view.snap_view('top')
    click('assemblyMateCommand')
    faces()
    choose_kind('limit_distance')
    click('faceMateFlip')
    type_value('faceMateBound_min', '-2')
    type_value('faceMateBound_max', '8')
    QTest.keyClick(window, Qt.Key_Return)
    assert sim.mates[0]['kind'] == 'limit_distance' and sim.mates[0]['range']['value'] == 8
    slider = visual_item(window, 'faceLimitSlider_0')
    mid = scene_point(slider, slider.width() / 2, slider.height() / 2)
    QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, mid)
    assert 2 < sim.mates[0]['range']['value'] < 4
    right = scene_point(slider, slider.width() - 2, slider.height() / 2)
    QTest.mouseMove(window, right)
    assert sim.mates[0]['range']['value'] == 8
    left = scene_point(slider, 2, slider.height() / 2)
    QTest.mouseMove(window, left)
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, left)
    assert sim.mates[0]['range']['value'] == -2

    view.snap_view('front')
    start = model_point(view, (14, -6, 0))
    stop = model_point(view, (14, -6, 14))
    QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start)
    assert view._joint_drag is not None and 'limit' in view._joint_drag
    QTest.mouseMove(window, stop)
    np.testing.assert_allclose(sim.mates[0]['range']['value'], 8, atol=1e-6)
    back = model_point(view, (14, -6, 11))
    QTest.mouseMove(window, back)
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, back)
    assert 4 < sim.mates[0]['range']['value'] < 6
    type_value('faceLimitValue_0', '7')
    QTest.keyClick(window, Qt.Key_Return)
    np.testing.assert_allclose(sim.mates[0]['range']['value'], 7, atol=1e-6)

    target = str(Path(folder) / 'travel.gasm')
    app.saveDocument(target)
    app.newOf('part')
    app.openDocument(target)
    assert sim.mates[0]['kind'] == 'limit_distance' and not sim.mates[0]['error'] and not sim.dirty
    np.testing.assert_allclose(sim.mates[0]['range']['value'], 7, atol=1e-6)


def drawing_dimension_workflow(window, app, folder):
    from PySide6.QtPdf import QPdfDocument

    from_start = app.startPage
    app.newOf('part')
    if from_start:
        QTest.qWait(250)
    document = app.session.document
    drawing, sheet = app.drawing, app.drawing.view

    def execute(name, **params):
        results = []
        app.session.execute(name, params, results.append)
        assert results[-1]['ok'], results[-1]
        return results[-1].get('id')

    def click(name):
        item = visual_item(window, name)
        assert item.isVisible() and item.isEnabled(), name
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    def paper_point(point):
        zoom = sheet._frame(drawing.compose()['size'])
        return scene_point(sheet, sheet._origin.x() + point[0] * zoom, sheet._origin.y() + point[1] * zoom)

    def model_point(point):
        drawing.compose()
        return paper_point(drawing._to_sheet(drawing._placed['top'], point))

    def click_model(point):
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, model_point(point))

    def texts(kind=None):
        return {item['text'] for item in drawing.compose()['texts'] if kind is None or item.get('kind') == kind}

    outer = execute('sketch', shapes=[{'type': 'rect', 'cx': 0, 'cy': 0, 'w': 80, 'h': 50}])
    execute('extrude', sketch=outer, distance=20)
    inner = execute('sketch', offset=20, shapes=[{'type': 'circle', 'cx': 10, 'cy': 5, 'r': 6}])
    cut = execute('extrude', sketch=inner, distance=-8, op='cut')
    part_path = str(Path(folder) / 'plate-drawing.gform')
    app.saveDocument(part_path)
    app.newOf('drawing')
    drawing.toggle('auto')
    QTest.qWait(80)
    assert sheet.isVisible() and drawing.state['ready']
    click('drawingSmartDimension')
    for spot in ((-40, -25), (40, -25), (0, -34)):
        click_model(spot)
    click_model((16, 5))
    QTest.mouseMove(window, model_point((25, 14)))
    assert texts('draft') == {'Ø12'} and len(drawing._paper.dims) == 1
    QTest.keyClick(window, Qt.Key_Escape)
    assert not texts('draft') and len(drawing._paper.dims) == 1
    click_model((16, 5))
    click_model((25, 14))
    QTest.keyClick(window, Qt.Key_Escape)
    assert {'80', 'Ø12'} <= texts() and not drawing.state['tool']

    drawing_path = str(Path(folder) / 'plate-drawing.gdrw')
    app.saveDocument(drawing_path)
    line, round_dim = [dict(dim) for dim in drawing._paper.dims]

    def slide(index, step, cancel=False):
        drawing.compose()
        start = paper_point(drawing._handles[index][1:])
        finish = start + step
        QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(window, finish)
        assert drawing._drag['target'] == index and drawing._drag['preview'] is not None
        assert drawing._paper.dims[index]['at'] != drawing._drag['preview']['at']
        if cancel:
            QTest.keyClick(window, Qt.Key_Escape)
        QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, finish)
        assert drawing._drag is None

    slide(0, QPoint(0, -18), cancel=True)
    assert drawing._paper.dims[0] == line and not drawing.dirty
    slide(0, QPoint(0, -18))
    slide(1, QPoint(22, -20))
    assert drawing.dirty and not drawing.state['moved']
    assert drawing._paper.dims[0]['at'] > line['at'] and drawing._paper.dims[1]['at'] != round_dim['at']
    assert [dim['refs'] for dim in drawing._paper.dims] == [line['refs'], round_dim['refs']]
    line_at = drawing._paper.dims[0]['at']
    drawing.compose()
    assert drawing._placed['top'][1] > drawing._placed['front'][1]
    click('drawingProjection_third')
    QTest.qWait(30)
    click('drawingView_right')
    drawing.compose()
    assert drawing.state['projection'] == 'third'
    assert drawing._placed['top'][1] < drawing._placed['front'][1]
    assert drawing._placed['right'][0] > drawing._placed['front'][0]
    app.saveDocument(drawing_path)
    click('drawingEditPart')
    assert app.docKind == 'part' and app.returnDrawing['name'] == 'plate-drawing'
    execute('edit_feature', id=outer, params={'shapes': [dict(document.find(outer)['params']['shapes'][0], w=100)]})
    execute('edit_feature', id=inner, params={'shapes': [dict(document.find(inner)['params']['shapes'][0], r=8)]})
    assert app.returnDrawing['save']
    QTest.qWait(30)
    click('drawingReturn')
    assert app.docKind == 'drawing' and not document.dirty
    assert {'100', 'Ø16'} <= texts() and not drawing.state['broken']
    app.openDocument(drawing_path)
    QTest.qWait(80)
    assert {'100', 'Ø16'} <= texts() and not drawing.state['broken']
    assert drawing.state['projection'] == 'third' and 'right' in drawing._placed
    assert drawing._paper.dims[0]['at'] == line_at
    pdf_path = str(Path(folder) / 'plate-drawing.pdf')
    app.exportModel(pdf_path)
    pdf = QPdfDocument()
    try:
        assert pdf.load(pdf_path) == QPdfDocument.Error.None_ and pdf.pageCount() == 1
        labels = pdf.getAllText(0).text().split()
        assert {'100', 'Ø16'} <= set(labels), labels
    finally:
        pdf.close()

    execute('delete_feature', id=cut)
    new = execute('sketch', offset=20, shapes=[{'type': 'circle', 'cx': 17, 'cy': 5, 'r': 7}])
    execute('extrude', sketch=new, distance=-8, op='cut')
    document.save(part_path)
    click('drawingRefresh')
    assert drawing.state['broken'] == 1 and '?' in texts() and 'Ø16' not in texts()
    _, x, y = drawing._handles[1]
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, paper_point((x, y)))
    click('drawingReselect')
    click_model((24, 5))
    assert {'100', 'Ø14'} <= texts() and not drawing.state['broken']


def drawing_derived_workflow(window, app, folder):
    import math
    from PySide6.QtGui import QImage
    from PySide6.QtPdf import QPdfDocument
    from PySide6.QtSvg import QSvgRenderer

    drawing, sheet = app.drawing, app.drawing.view
    drawing.setScale('1')
    for name in ('front', 'left', 'right', 'iso'):
        drawing.toggleView(name)

    def click_button(name):
        item = visual_item(window, name)
        assert item.isVisible() and item.isEnabled(), name
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    def paper(point):
        zoom = sheet._frame(drawing.compose()['size'])
        return scene_point(sheet, sheet._origin.x() + point[0] * zoom, sheet._origin.y() + point[1] * zoom)

    def pick(point, view='top'):
        drawing.compose()
        at = paper(drawing._to_sheet(drawing._placed[view], point))
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at)

    def place(point):
        QTest.mouseMove(window, paper(point))
        QTest.qWait(35)
        transform, _ = drawing.compose()['preview']
        x0, y0, x1, y1 = drawing._view_draft['geometry']['box']
        center = transform.map(QPointF((x0 + x1) / 2, -(y0 + y1) / 2))
        assert math.dist((center.x(), center.y()), point) < 1.0, (center, point, paper(point), drawing._view_draft['cursor'])
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, paper(point))
        assert not drawing.state['tool'] and 'preview' not in drawing.compose()
        return drawing._selected_view

    assert app.commandResults('section view')[0]['id'] == 'drawing.section'
    assert app.commandResults('offset section')[0]['id'] == 'drawing.offset_section'
    assert app.commandResults('detail view')[0]['id'] == 'drawing.detail'
    click_button('drawingSection')
    pick((17, 5))
    pick((46, 5))
    assert 'preview' in drawing.compose()
    click_button('drawingFlipSection')
    assert drawing._view_draft['spec']['flip']
    cut = place((320, 85))
    assert any(kind == 'hatch' for kind, _ in drawing.compose()['lines'])

    click_button('drawingOffsetSection')
    stepped = [(-30, -9), (0, -9), (0, 5), (32, 5)]
    for point in stepped:
        pick(point)
    assert drawing.state['canPreviewOffset']
    QTest.keyClick(window, Qt.Key_Backspace)
    assert not drawing.state['canPreviewOffset'] and len(drawing._view_draft['points']) == 3
    pick(stepped[-1])
    QTest.keyClick(window, Qt.Key_Return)
    assert 'preview' in drawing.compose() and 'preview' not in drawing._clean()
    click_button('drawingFlipSection')
    offset = place((315, 180))
    assert drawing._paper.derived[offset]['flip'] and len(drawing._paper.derived[offset]['path']) == 4
    assert any(kind == 'cut' and len(points) == 4 for kind, points in drawing.compose()['lines'])

    click_button('drawingDetail')
    pick((17, 5))
    QTest.mouseMove(window, paper((164, 174)))
    assert any(kind == 'draft' for kind, _ in drawing.compose()['lines'])
    QTest.keyClick(window, Qt.Key_Escape)
    assert len(drawing._paper.derived) == 2 and not drawing.state['tool']
    click_button('drawingDetail')
    pick((17, 5))
    pick((30, 5))
    detail = place((80, 70))
    assert drawing.state['viewScaleChoice'] == '2'
    scale_box = visual_item(window, 'drawingDerivedScale')
    assert scale_box.property('currentValue') == '2'
    scale_box.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_Down)
    assert drawing.state['viewScaleChoice'] == '1'
    QTest.keyClick(window, Qt.Key_Up)
    assert drawing.state['viewScaleChoice'] == '2'
    click_button('drawingSmartDimension')
    pick((24, 5), detail)
    pick((35, 15), detail)
    QTest.keyClick(window, Qt.Key_Escape)
    assert drawing._paper.dims[-1]['view'] == detail and drawing._paper.dims[-1]['r'] == 7

    target = Path(folder) / 'derived.gdrw'
    app.saveDocument(str(target))
    app.openDocument(str(target))
    QTest.qWait(40)
    assert set(drawing._paper.derived) == {cut, offset, detail} and not drawing.state['warning']
    click_button('drawingDerived_' + detail)
    assert drawing.state['derivedSelected'] and drawing._selected_view == detail

    exports = {kind: target.with_suffix('.' + kind) for kind in ('pdf', 'dxf', 'svg', 'png')}
    for path in exports.values():
        app.exportModel(str(path))
        assert path.stat().st_size > 1000, path
    pdf = QPdfDocument()
    try:
        assert pdf.load(str(exports['pdf'])) == QPdfDocument.Error.None_ and pdf.pageCount() == 1
        labels = set(pdf.getAllText(0).text().split())
        assert {'A-A', 'B-B', 'C', '1:1', '2:1', 'Ø14'} <= labels, labels
    finally:
        pdf.close()
    del pdf
    assert QSvgRenderer(str(exports['svg'])).isValid()
    image = QImage(str(exports['png']))
    assert (image.width(), image.height()) == (3360, 2376)
    section_line = next(points for kind, points in drawing.compose()['lines'] if kind == 'hatch' and math.dist(*points) > 5)
    x, y = (round((a + b) * 4) for a, b in zip(*section_line))
    assert min(image.pixelColor(x + dx, y + dy).lightness() for dx in (-1, 0, 1) for dy in (-1, 0, 1)) < 180

    rows = exports['dxf'].read_text(encoding='utf-8').splitlines()
    pairs = list(zip(rows[::2], rows[1::2]))
    first = pairs.index(('2', 'ENTITIES')) + 1
    ends = [index for index in range(first, len(pairs)) if pairs[index][0] == '0']
    entities = [(pairs[start][1], dict(pairs[start + 1:end])) for start, end in zip(ends, ends[1:])]
    layers = {data.get('8') for kind, data in entities if kind == 'LINE'}
    assert {'CUT', 'DETAIL', 'HATCH'} <= layers
    assert any(kind == 'TEXT' and data.get('1') == 'A-A  1:1' for kind, data in entities)
    drawing.compose()
    cx, cy, own, _, _ = drawing._placed[detail]
    height = drawing.compose()['size'][1]
    radius = drawing._paper.derived[detail]['radius'] * own
    contours = [data for kind, data in entities if kind == 'LINE' and data.get('8') in ('VISIBLE', 'HIDDEN')]
    prior = sum(len(polyline) - 1 for name in ('top', cut, offset)
                for style in ('visible', 'hidden') for polyline in drawing._data['views'][name][style])
    count = sum(len(polyline) - 1 for style in ('visible', 'hidden') for polyline in drawing._data['views'][detail][style])
    frames = sum(len(points) - 1 for kind, points in drawing.compose()['lines'] if kind == 'frame')
    assert len(contours) == prior + count + frames
    crop_segments = contours[prior:prior + count]
    assert len(crop_segments) > 25
    assert all(math.dist((float(line[x]), height - float(line[y])), (cx, cy)) <= radius + 0.0002
               for line in crop_segments for x, y in (('10', '20'), ('11', '21')))


def assembly_drawing_workflow(window, app, folder):
    source = Path(folder) / 'drawing-source.gasm'
    data = {'format': 'genform-assembly', 'version': 1, 'parts': [
        {'id': 'first', 'file': 'plate-drawing.gform', 'name': 'Plate'},
        {'id': 'second', 'file': 'plate-drawing.gform', 'name': 'Plate', 'move': [115, 0, 0]}]}
    source.write_text(json.dumps(data), encoding='utf-8')
    app.openDocument(str(source))
    drawing, sheet = app.drawing, app.drawing.view

    def click(name):
        item = visual_item(window, name)
        assert item.isVisible() and item.isEnabled(), name
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))

    def paper(point):
        zoom = sheet._frame(drawing.compose()['size'])
        return scene_point(sheet, sheet._origin.x() + point[0] * zoom, sheet._origin.y() + point[1] * zoom)

    def edge(point):
        drawing.compose()
        return paper(drawing._to_sheet(drawing._placed['top'], point))

    def drag(spot, step, kind):
        start = paper(spot)
        QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(window, start + step)
        assert drawing._drag['kind'] == kind and drawing._drag['preview'] is not None
        QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, start + step)
        assert drawing._drag is None

    click('assemblyDrawing')
    assert app.docKind == 'drawing' and drawing.state['assembly'] and drawing.state['ready']
    drawing.setScale('1')
    drawing.toggle('auto')
    for name in ('front', 'left', 'iso'):
        drawing.toggleView(name)
    QTest.qWait(40)

    click('drawingBill')
    assert drawing._data['bom'][0]['count'] == 2 and drawing.state['billOn']
    left, top = drawing._table_place()
    drag((left + 20, top + 3), QPoint(-55, 35), 'bom')
    assert drawing._bom_at[0] < left and drawing._bom_at[1] > top

    click('drawingBalloon')
    part_edge = edge((115, -25))
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, part_edge)
    assert drawing._balloon_draft and drawing._balloon_draft['part'] == 'second'
    spot = (80, 70)
    QTest.mouseMove(window, paper(spot))
    assert any(item.get('kind') == 'draft' and item['text'] == '1' for item in drawing.compose()['texts'])
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, paper(spot))
    QTest.keyClick(window, Qt.Key_Escape)
    old_spot = drawing._paper.balloons[0]['at']
    drag(old_spot, QPoint(15, 20), 'balloon')
    new_spot = drawing._paper.balloons[0]['at']
    assert new_spot[0] > old_spot[0] and new_spot[1] > old_spot[1]
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert drawing._paper.balloons[0]['at'] == old_spot and app.canRedo
    click('documentRedo')
    assert drawing._paper.balloons[0]['at'] == new_spot

    assert app.commandResults('auto balloon')[0]['id'] == 'drawing.auto_balloon'
    click('drawingAutoBalloon')
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, edge((0, 0)))
    assert drawing.state['autoBalloonSummary'] and not drawing.state['canPlaceAutoBalloons']
    click('drawingAutoBalloonInstances')
    assert drawing.state['canPlaceAutoBalloons'] and drawing.state['autoBalloonInstances']
    assert drawing._auto_balloon_draft['balloons'][0]['part'] == 'first'
    QTest.keyClick(window, Qt.Key_Escape)
    assert len(drawing._paper.balloons) == 1 and not drawing.state['tool']
    click('drawingAutoBalloon')
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, edge((0, 0)))
    side_box = visual_item(window, 'drawingAutoBalloonSide')
    side_box.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_Down)
    assert drawing.state['autoBalloonSide'] == 'top'
    assert drawing.state['canPlaceAutoBalloons'] and len(drawing._paper.balloons) == 1
    sheet.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_Return)
    assert not drawing.state['tool'] and [item['part'] for item in drawing._paper.balloons] == ['second', 'first']
    click('documentUndo')
    assert len(drawing._paper.balloons) == 1
    QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
    assert len(drawing._paper.balloons) == 2

    row_limit = visual_item(window, 'drawingBillRowLimit')
    input_field = row_limit.property('contentItem')
    input_field.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClick(window, Qt.Key_1)
    QTest.keyClick(window, Qt.Key_2)
    QTest.keyClick(window, Qt.Key_Return)
    assert drawing.state['billRowLimit'] == 12
    click('drawingSeparateBill')
    assert len(drawing.state['pages']) == 2
    assert not any(item.get('kind') == 'bom' for item in drawing.compose()['texts'])
    assert app.commandResults('next sheet')[0]['id'] == 'drawing.next_page'
    click('drawingNextPage')
    assert drawing.state['page'] == 1 and not drawing.compose()['paths']
    assert not visual_item(window, 'drawingSmartDimension').isEnabled()
    assert visual_item(window, 'drawingPages').property('currentIndex') == 1
    sheet.forceActiveFocus()
    QTest.keyClick(window, Qt.Key_PageUp, Qt.ControlModifier)
    assert drawing.state['page'] == 0 and drawing.compose()['paths']
    QTest.keyClick(window, Qt.Key_PageDown, Qt.ControlModifier)
    assert drawing.state['page'] == 1
    click('drawingPrevPage')
    assert drawing.state['page'] == 0
    click('documentUndo')
    assert len(drawing.state['pages']) == 1 and not drawing.state['billSeparate']
    QTest.keyClick(window, Qt.Key_Y, Qt.ControlModifier)
    assert len(drawing.state['pages']) == 2 and drawing.state['billSeparate']
    target = Path(folder) / 'assembly.gdrw'
    app.saveDocument(str(target))
    app.openDocument(str(target))
    assert drawing.state['billOn'] and drawing._paper.balloons[0]['at'] == list(new_spot)
    assert drawing.state['page'] == 0 and drawing.state['billSeparate'] and drawing.state['billRowLimit'] == 12
    assert not app.canUndo and not app.canRedo
    drawing_export_formats(window, app, folder)

    data['parts'].pop()
    source.write_text(json.dumps(data), encoding='utf-8')
    click('drawingRefresh')
    assert drawing.state['brokenBalloons'] == 1
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, paper(new_spot))
    click('drawingRelinkBalloon')
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, edge((0, -25)))
    assert drawing._paper.balloons[0]['part'] == 'first' and not drawing.state['brokenBalloons']


def drawing_export_formats(window, app, folder):
    dialog = window.findChild(QObject, 'exportDialog')

    def evaluate(scope, source):
        expression = QQmlExpression(QQmlEngine.contextForObject(scope), scope, source)
        value, _ = expression.evaluate()
        assert not expression.hasError(), expression.error().toString()
        return value

    evaluate(dialog, 'exportDialog.options = FileDialog.DontUseNativeDialog')
    dialog.setProperty('currentFolder', QUrl.fromLocalFile(folder))
    app.runAction('file.export')
    QTest.qWait(80)
    try:
        filters = next(item for item in window.findChildren(QQuickItem)
                       if 'ComboBox' in item.metaObject().className() and item.isVisible()
                       and item.property('model') == dialog.property('nameFilters'))
        picker = filters.window()
        filters.forceActiveFocus()
        assert dialog.property('defaultSuffix') == 'pdf'
        for key, suffix in zip((Qt.Key_Down, Qt.Key_Down, Qt.Key_Down, Qt.Key_Up, Qt.Key_Up), ('dxf', 'svg', 'png', 'svg', 'dxf')):
            QTest.keyClick(picker, key)
            assert dialog.property('defaultSuffix') == suffix, (suffix, dialog.property('defaultSuffix'))
        filename = next(item for item in window.findChildren(QQuickItem, 'fileNameTextField') if item.isVisible() and item.window() == picker)
        filename.forceActiveFocus()
        QTest.keyClick(picker, Qt.Key_A, Qt.ControlModifier)
        QTest.keyClick(picker, Qt.Key_Backspace)
        for letter in 'pickerexport':
            QTest.keyClick(picker, getattr(Qt, 'Key_' + letter.upper()))
        buttons = next(item for item in window.findChildren(QQuickItem) if item.isVisible() and item.window() == picker
                       and 'DialogButtonBox' in item.metaObject().className())
        save = evaluate(buttons, 'standardButton(standardButtons & ~DialogButtonBox.Cancel)')
        QTest.mouseClick(picker, Qt.LeftButton, Qt.NoModifier, scene_point(save, save.width() / 2, save.height() / 2))
        QTest.qWait(40)
        output = Path(folder) / 'pickerexport.dxf'
        assert output.read_text(encoding='utf-8').count('\nTEXT\n8\nBALLOON\n') == 2
    finally:
        if dialog.property('visible'):
            evaluate(dialog, 'exportDialog.close()')
        evaluate(dialog, 'exportDialog.options = 0')
        window.requestActivate()
    QTest.qWait(40)
    assert not dialog.property('visible') and window.isVisible()


def drawing_sheets_workflow(window, app, folder):
    drawing = app.drawing

    def tab_click(name, button=Qt.LeftButton):
        item = visual_item(window, name)
        assert item.isVisible() and item.isEnabled(), name
        QTest.mouseClick(window, button, Qt.NoModifier, scene_point(item, item.width() / 2, item.height() / 2))
        QTest.qWait(35)

    assert app.commandResults('add sheet')[0]['id'] == 'drawing.add_sheet'
    tab_click('drawingAddSheet')
    assert drawing.state['page'] == 1 and drawing.state['modelPage'] and len(drawing.state['pages']) == 3
    assert not drawing.compose()['paths'] and not drawing.state['dimensions']
    drawing.setSheet('A4')
    drawing.toggleView('top')
    QTest.qWait(35)
    assert set(drawing.compose()['placed']) == {'top'} and drawing.compose()['size'] == (297, 210)
    QTest.keyClick(window, Qt.Key_F2)
    QTest.qWait(45)
    editor = window.findChild(QObject, 'drawingSheetEditor')
    assert editor.property('visible')
    field = visual_item(window, 'drawingSheetName')
    assert field.hasActiveFocus()
    field.setProperty('text', 'Service View')
    QTest.keyClick(window, Qt.Key_Return)
    QTest.qWait(45)
    assert not editor.property('visible') and drawing.state['pages'][1] == 'Service View'
    tab_click('drawingSheetTab_0')
    assert drawing.state['sheet'] == 'A3' and drawing._paper.balloons
    QTest.keyClick(window, Qt.Key_PageDown, Qt.ControlModifier)
    assert drawing.state['page'] == 1 and not drawing._paper.balloons
    tab_click('drawingSheetTab_2')
    assert drawing.state['page'] == 2 and not drawing.state['modelPage']
    assert not app.commandResults('rename sheet') and not drawing.compose()['paths']

    tab_click('drawingSheetTab_1', Qt.RightButton)
    menu = window.findChild(QObject, 'drawingSheetMenu')
    assert menu.property('visible') and drawing.state['page'] == 1
    QTest.keyClick(window, Qt.Key_Down)
    QTest.keyClick(window, Qt.Key_Return)
    QTest.qWait(45)
    assert editor.property('visible') and editor.property('removing')
    tab_click('drawingAcceptSheetEdit')
    assert len(drawing.state['pages']) == 2 and app.canUndo
    QTest.keyClick(window, Qt.Key_Z, Qt.ControlModifier)
    assert drawing.state['page'] == 1 and drawing.state['pages'][1] == 'Service View'
    assert drawing.compose()['paths']
    target = Path(folder) / 'multiple-sheets.gdrw'
    app.saveDocument(str(target))
    app.openDocument(str(target))
    assert drawing.state['pages'][1] == 'Service View' and not app.canUndo
    tab_click('drawingSheetTab_1')
    assert drawing.state['sheet'] == 'A4' and set(drawing.compose()['placed']) == {'top'}


def drawing_ribbon_workflow(window, app, engine):
    from PySide6.QtCore import QTranslator
    from genform import i18n

    class Translator(QTranslator):
        def isEmpty(self):
            return False

        def translate(self, context, source, disambiguation=None, n=-1):
            return i18n.tr(source)

    translator = Translator()
    qt = QGuiApplication.instance()
    qt.installTranslator(translator)
    before, width = app.language, window.width()
    try:
        app.setLanguage('en')
        engine.retranslate()
        window.setWidth(window.minimumWidth())
        QTest.qWait(50)
        ribbon = visual_item(window, 'drawingRibbon')
        export = visual_item(window, 'drawingExport')
        assert visual_item(window, 'drawingAutoBalloon').property('text') == 'Auto Balloon'
        assert ribbon.property('interactive') and ribbon.property('contentWidth') > ribbon.width()
        point = scene_point(ribbon, ribbon.width() / 2, ribbon.height() / 2)
        global_point = QPointF(window.mapToGlobal(point))
        QCoreApplication.sendEvent(window, QWheelEvent(QPointF(point), global_point, QPoint(), QPoint(0, -480),
                                                      Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
        QTest.qWait(50)
        assert ribbon.property('contentX') > 0
        assert scene_point(export, export.width() / 2, export.height() / 2).x() < window.width()
    finally:
        app.setLanguage(before)
        qt.removeTranslator(translator)
        engine.retranslate()
        window.setWidth(width)


def run(*, drawing_only=False, spatial_only=False, surface_only=False):
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Software)
    QQuickStyle.setStyle('Basic')
    qt = QGuiApplication([])
    if os.name == 'nt' and not QFontDatabase.families():
        for root in QStandardPaths.standardLocations(QStandardPaths.StandardLocation.FontsLocation):
            font = Path(root) / 'msyh.ttc'
            if font.is_file() and QFontDatabase.addApplicationFont(str(font)) >= 0:
                break
    qmlRegisterType(Viewport, 'GenForm', 1, 0, 'Viewport')
    qmlRegisterType(SheetView, 'GenForm', 1, 0, 'SheetView')
    with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'GENFORM_SETTINGS': str(Path(folder) / 'settings.json')}):
        app = AppController(Session())
        analysis = VtolAnalysis(app)
        engine = QQmlApplicationEngine()
        for name, value in {'app': app, 'sim': app.sim, 'drawing': app.drawing, 'vtolAnalysis': analysis, 'apiText': ''}.items():
            engine.rootContext().setContextProperty(name, value)
        root = Path(__file__).resolve().parent.parent
        engine.load(QUrl.fromLocalFile(str(root / 'qml' / 'Main.qml')))
        assert engine.rootObjects(), 'Could not load Main.qml'
        window = engine.rootObjects()[0]
        view = window.findChild(Viewport, 'viewport')
        app.attach_viewport(view)
        app.drawing.attach(window.findChild(SheetView, 'sheetView'))
        QTest.qWait(100)
        try:
            if surface_only:
                surface_curve_workflow(window, app, view, folder)
            elif spatial_only:
                spatial_sketch_workflow(window, app, view, folder)
                spatial_face_workflow(window, app, view)
            elif not drawing_only:
                sketch_and_extrude(window, app, view)
                linked_face_workflow(window, app, view, folder)
                sketch_angle_workflow(window, app, view)
                sketch_projection_workflow(window, app, view, folder)
                sketch_curved_projection_workflow(window, app, view, folder)
                sketch_derived_workflow(window, app, view)
                sketch_chain_offset_workflow(window, app, view, folder)
                sketch_arc_workflow(window, app, view, folder)
                sketch_fillet_workflow(window, app, view, folder)
                sketch_curve_edit_workflow(window, app, view, folder)
                spatial_sketch_workflow(window, app, view, folder)
                spatial_face_workflow(window, app, view)
                surface_curve_workflow(window, app, view, folder)
                sketch_trim_stroke_workflow(window, app, view)
                sketch_box_workflow(window, app, view)
                reselect_sketch_plane(window, app, view, folder)
                reselect_fixed_face(window, app, view, folder)
                multi_body_workflow(window, app, view)
                combine_body_workflow(window, app, view)
                pattern_body_workflow(window, app, view)
                switch_navigation(window, app, view)
                click_cube(window, app, view)
                assembly_mate_workflow(window, app, view, folder)
            if not (spatial_only or surface_only):
                drawing_dimension_workflow(window, app, folder)
                drawing_derived_workflow(window, app, folder)
                assembly_drawing_workflow(window, app, folder)
                drawing_sheets_workflow(window, app, folder)
                drawing_ribbon_workflow(window, app, engine)
        finally:
            window.close()
            analysis.shutdown()
            app.session.close()
            del window, engine
    if surface_only:
        print('Surface curve workflow: cylinder drawing across its seam, cone, sphere, and torus offsets, drag/Delete, undo/redo, bidirectional millimetre offsets, live/edit previews and save/reopen OK')
    elif spatial_only:
        print('3D sketch workflow: mouse drawing, point dragging, datum/face/Tab planes, visible vertex snaps, mouse presets, spline preview, undo/redo and swept solid OK')
    elif drawing_only:
        print('Drawing workflow: dimensions, sections, details, sheet tabs, paged assembly BOM, balloons, undo/redo, save/reopen and exports OK')
    else:
        print('CAD workflow: commands, angular dimensions, sketch freedom, linked straight/curved projections, offsets/mirrors, chain offsets, tangent arcs, sketch fillets at endpoints and crossings, 3D sketch and sweep, surface drawing, cone, sphere, and torus offsets with bidirectional previews, click/drag trim and extend, sketch box selection, linked sketches, historical picking, multi-body features, mates, assembly dragging, sheet tabs, sections, balloons, paged BOM, drawing exports, undo/redo, save/reopen and navigation OK')


if __name__ == '__main__':
    run()
