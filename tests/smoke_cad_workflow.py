"""Run the modeling and navigation workflow in the offscreen QML window."""
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QCoreApplication, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QWheelEvent
from PySide6.QtQml import QQmlApplicationEngine, qmlRegisterType
from PySide6.QtQuick import QQuickItem, QQuickWindow, QSGRendererInterface
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtTest import QTest

from genform import forms, planes
from genform.app import AppController
from genform.session import Session
from genform.settings import Settings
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


def run():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Software)
    QQuickStyle.setStyle('Basic')
    qt = QGuiApplication([])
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
            sketch_and_extrude(window, app, view)
            linked_face_workflow(window, app, view, folder)
            reselect_sketch_plane(window, app, view, folder)
            reselect_fixed_face(window, app, view, folder)
            multi_body_workflow(window, app, view)
            combine_body_workflow(window, app, view)
            pattern_body_workflow(window, app, view)
            switch_navigation(window, app, view)
            click_cube(window, app, view)
        finally:
            window.close()
            analysis.shutdown()
            app.session.close()
            del window, engine
    print('CAD workflow: commands, dimensions, linked sketches, historical picking, body cuts, combines and patterns, previews, undo, save/reopen, navigation OK')


if __name__ == '__main__':
    run()
