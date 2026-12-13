"""Associative offsets and mirrors in the editor, constraint solver and solid history."""
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QGuiApplication

from genform import planes, sketchgeom as geom
from genform.app import AppController
from genform.kernel import build, store
from genform.kernel.client import ProcessBuilder
from genform.kernel.model import projections, rebuild as rebuild_steps
from genform.session import Session
from genform.sketch.constraints import ConstraintError, definition, solve
from genform.sketcher import SketchEditor


def line(start, end, **flags):
    return dict(SketchEditor._line(start, end), **flags)


def circle(xpos, radius, **flags):
    return {'type': 'circle', 'cx': xpos, 'cy': 0, 'r': radius, **flags}


def click(editor, point):
    editor.press(point, 0.03)
    editor.release(point, 0.03)


class DerivedSketchTests(unittest.TestCase):
    def test_offset_exact_distance_and_coincident_endpoint_follow_edits(self):
        editor = SketchEditor(shapes=[line((0, 0), (20, 0)), {'type': 'point', 'x': 20, 'y': 2.375}])
        editor.selected = 0
        editor.set_tool('offset')
        self.assertEqual(editor.properties()['params'][0]['key'], 'offset_distance')
        editor.set_field('offset_distance', 2.375)
        self.assertEqual(editor.preview()['y2'], 2.375)
        self.assertTrue(editor.key('enter'))
        self.assertEqual((editor.tool, editor.selected), ('select', 2))
        copy_id = editor.shapes[2]['entity_id']
        self.assertNotEqual(copy_id, editor.shapes[0]['entity_id'])
        self.assertEqual(editor.shapes[2]['derived']['source'], editor.shapes[0]['entity_id'])
        self.assertEqual(editor.definition().freedom, 6)
        editor.selection = [2, 1]
        editor.relate_now('coincident')
        self.assertEqual(editor.definition().freedom, 4)
        editor.selected = 0
        editor.set_field('x2', 31)
        self.assertAlmostEqual(editor.shapes[2]['x2'], 31)
        self.assertAlmostEqual(editor.shapes[1]['x'], 31)
        editor.selected = 2
        editor.set_field('offset_distance', -3.125)
        self.assertAlmostEqual(editor.shapes[2]['y2'], -3.125)
        self.assertAlmostEqual(editor.shapes[1]['y'], -3.125)
        editor.set_field('x2', 100)
        self.assertIn('解除关联', editor.message)
        self.assertEqual(editor.shapes[2]['x2'], 31)
        editor.unlink_derived()
        self.assertEqual(editor.shapes[2]['entity_id'], copy_id)
        editor.set_field('x2', 36)
        self.assertEqual(editor.shapes[2]['x2'], 36)
        self.assertEqual(editor.shapes[0]['x2'], 31)

    def test_mouse_distance_uses_perpendicular_line_and_radial_arc(self):
        editor = SketchEditor(shapes=[line((0, 0), (10, 0))])
        editor.set_tool('offset')
        click(editor, (5, 0))
        click(editor, (40, 4))
        self.assertEqual(editor.shapes[-1]['derived']['distance'], 4)
        arc = {'type': 'arc', 'cx': 0, 'cy': 0, 'r': 10, 'a0': 0, 'a1': 90}
        self.assertAlmostEqual(geom.signed_distance(arc, (-12, 0)), 2)

    def test_mirror_follows_axis_without_changing_rectangle_vertex_identity(self):
        rectangle = {'type': 'rect', 'cx': 20, 'cy': 5, 'w': 10, 'h': 8}
        original_axis = line((0, -10), (0, 10), construction=True)
        alternate_axis = line((-25, 15), (-10, 0), construction=True)
        editor = SketchEditor(shapes=[rectangle, original_axis, alternate_axis])
        editor.selected = 0
        editor.set_tool('mirror')
        editor.move((0, 0), 0.03)
        self.assertEqual(editor.preview()['points'][0], [-15, 1])
        click(editor, (0, 0))
        result_id = editor.shapes[3]['entity_id']
        editor.selected = 1
        editor.set_field('x2', 3)
        expected = geom.mirrored({'type': 'polygon', 'points': geom.vertices(rectangle)}, *geom.ends(editor.shapes[1]))
        self.assertEqual((editor.shapes[3]['type'], editor.shapes[3]['points']), ('polygon', expected['points']))
        editor.selected = 3
        editor.start_derived_pick('axis')
        click(editor, (-17.5, 7.5))
        self.assertEqual(editor.shapes[3]['entity_id'], result_id)
        self.assertEqual(editor.shapes[3]['derived']['axis'], editor.shapes[2]['entity_id'])
        self.assertEqual(editor.selected, 3)
        editor.selected = 2
        editor.key('delete')
        self.assertEqual(editor.derivation_issue(editor.shapes[2]), '找不到镜向轴')
        editor.selected = 2
        editor.start_derived_pick('axis')
        click(editor, (1.5, 0))
        self.assertFalse(editor.derivation_issue(editor.shapes[2]))
        self.assertEqual(editor.shapes[2]['entity_id'], result_id)

    def test_static_copy_does_not_inherit_source_identity_or_link(self):
        editor = SketchEditor(shapes=[circle(16, 6, fixed=True), line((0, -10), (0, 10), construction=True)])
        editor.selected = 0
        editor.set_tool('offset')
        editor.link_copies = False
        editor.set_field('offset_distance', 2)
        editor.key('enter')
        self.assertEqual(editor.shapes[-1], circle(16, 8))
        editor.set_tool('mirror')
        editor.link_copies = False
        click(editor, (0, 0))
        self.assertEqual(editor.shapes[-1], circle(-16, 8))
        self.assertEqual(len(editor.shapes), 4)

    def test_deleted_source_keeps_last_good_curve_until_reselected(self):
        editor = SketchEditor(shapes=[circle(5, 6), circle(25, 8)])
        editor.selected = 0
        editor.set_tool('offset')
        editor.set_field('offset_distance', -2)
        editor.key('enter')
        saved = editor.snapshot()
        result = editor.shapes[2]
        editor.set_field('offset_distance', -20)
        self.assertEqual(editor.snapshot(), saved)
        editor.selected = 0
        editor.key('delete')
        self.assertEqual(editor.shapes[1], result)
        self.assertEqual(editor.derivation_issue(result), '找不到原图形')
        self.assertIn(7, [state for _, _, state in editor.drawing()[0]])
        editor.selected = 1
        editor.start_derived_pick('source')
        click(editor, (33, 0))
        self.assertEqual((editor.shapes[1]['cx'], editor.shapes[1]['r'], editor.shapes[1]['entity_id']),
                         (25, 6, result['entity_id']))
        self.assertFalse(editor.derivation_issue(editor.shapes[1]))
        editor.restore(saved)
        self.assertEqual(editor.shapes[2], result)
        self.assertFalse(editor.derivation_issue(result))

    def test_solver_uses_derivatives_through_two_links_in_any_shape_order(self):
        source = line((0, 0), (10, 0), entity_id='source')
        axis = line((0, -20), (0, 20), entity_id='axis', fixed=True)
        offset = line((0, 5), (10, 5), entity_id='offset', derived={'kind': 'offset', 'source': 'source', 'distance': 5})
        mirror = line((0, 5), (-10, 5), entity_id='mirror', derived={'kind': 'mirror', 'source': 'offset', 'axis': 'axis'})
        target = {'type': 'point', 'x': -20, 'y': 5, 'fixed': True}
        dims = [{'a': 4, 'ta': 'line', 'b': None, 'single': 'len', 'mode': 'a', 'target': 20}]
        relations = [{'kind': 'coincident', 'shapes': [0, 1], 'types': ['line', 'point'], 'points': [['end', 1], ['end', 0]]},
                     {'kind': 'horizontal', 'shapes': [4], 'types': ['line']}]
        inputs = [mirror, target, offset, axis, source]
        resolved = solve(inputs, dims, relations, changed=(4,))
        self.assertEqual(source['x2'], 10)
        self.assertAlmostEqual(resolved[4]['x1'], 0)
        self.assertAlmostEqual(resolved[4]['x2'], 20)
        self.assertAlmostEqual(resolved[0]['x2'], -20)
        self.assertAlmostEqual(resolved[0]['y2'], 5)
        self.assertEqual(definition(resolved, dims, relations).freedom, 0)

    def test_cycles_and_nonunique_sources_fail_instead_of_using_fallback(self):
        first = circle(0, 6, entity_id='first', derived={'kind': 'offset', 'source': 'second', 'distance': 2})
        second = circle(0, 8, entity_id='second', derived={'kind': 'offset', 'source': 'first', 'distance': 2})
        with self.assertRaisesRegex(ConstraintError, '循环引用'):
            solve([first, second])
        with self.assertRaisesRegex(ConstraintError, '找不到原图形'):
            solve([first, circle(0, 2, entity_id='second'), circle(0, 4, entity_id='second')])
        with self.assertRaisesRegex(ConstraintError, '镜向轴'):
            solve([circle(0, 3, entity_id='original'), line((0, 0), (0, 0), entity_id='axis'),
                   dict(first, derived={'kind': 'mirror', 'source': 'original', 'axis': 'axis'})])


class DerivedHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, GENFORM_SETTINGS=str(self.folder / 'settings.json'), GENFORM_CACHE='off'))
        self.session = Session()
        self.addCleanup(self.session.close)
        self.app = AppController(self.session)
        self.app.closeStart()

    def command(self, name, expected=True, **args):
        replies = []
        self.session.execute(name, args, replies.append)
        self.assertEqual(replies[0]['ok'], expected, replies[0])
        return replies[0]

    def test_projection_offset_and_mirror_rebuild_downstream_and_recover_after_cold_open(self):
        base = self.command('sketch', shapes=[circle(25, 12)])['id']
        self.command('extrude', sketch=base, distance=6)
        self.app._sketch_at('XY', 6)
        self.app.setSketchTool('convert')
        editor = self.app._sketch
        rim = next(edge['id'] for edge in self.session.model['edges'] if edge['type'] == 'circle' and edge['mid'][2] == 6)
        editor.press((37, 0), 0.03, source_edge=rim)
        self.app.enterKey()
        self.app.sketchAction('flag:construction')
        self.app.setSketchTool('offset')
        self.app.setField('offset_distance', -4)
        self.app.enterKey()
        self.app.sketchAction('flag:construction')
        editor._add(line((0, -15), (0, 15), construction=True))
        editor.selected = 1
        self.app.setSketchTool('mirror')
        click(editor, (0, 0))
        self.app.finishSketch()
        child = self.session.document.last('sketch')
        dependent = self.command('extrude', sketch=child, distance=2, op='new')['id']
        root = self.session.document.find(base)['params']['shapes'][0]

        self.command('edit_feature', id=base, params={'shapes': [dict(root, r=15)]})
        resolved = self.session.model['linked_sketch_shapes'][child]
        self.assertEqual((resolved[0]['r'], resolved[1]['r'], resolved[3]['r'], resolved[3]['cx']), (15, 11, 11, -25))
        self.assertAlmostEqual(self.session.model['props']['volume'], math.pi * (225 * 6 + 121 * 4))
        self.assertEqual(self.session.model['status'][dependent], 'ok')

        self.enterContext(patch.dict(os.environ, GENFORM_CACHE=str(self.folder / 'cache')))
        with patch.object(rebuild_steps, 'CHECKPOINT_EVERY', 0):
            build.keep()
        keys = build._step_keys(self.session.document.features)
        self.assertTrue(store.has(keys[-1]))
        path = str(self.folder / 'linked-copies.gform')
        self.app.saveDocument(path)
        self.app.newDocument()
        for cached in (build._STEPS, build._SPARE, build._SHOWN, rebuild_steps._MESHED):
            cached.clear()
        with patch.object(projections, 'resolve', wraps=projections.resolve) as resolve:
            self.app.openDocument(path)
            resolve.assert_not_called()
            self.assertIs(build._STEPS[0][1], build._MISSING)
            self.assertEqual(self.session.model['linked_sketch_shapes'][child], resolved)

        self.command('edit_feature', expected=False, id=base, params={'shapes': [dict(root, r=3)]})
        self.assertIn('等距后图形缩没了', self.session.model['status'][child])
        self.assertEqual(self.session.model['status'][dependent], 'skipped')
        self.assertAlmostEqual(self.session.model['props']['volume'], math.pi * 9 * 6)
        self.app.editFeature(child)
        editor = self.app._sketch
        self.assertEqual(editor.shapes[0]['r'], 3)
        self.assertEqual(self.app.sketchDefinition['broken_derived'], 2)
        self.app.finishSketch()
        self.assertTrue(self.app.sketchActive)
        editor.selected = 1
        self.app.setField('offset_distance', -1)
        self.assertEqual(self.app.sketchDefinition['broken_derived'], 0)
        self.app.undo()
        self.assertEqual(self.app.sketchDefinition['broken_derived'], 2)
        self.app.redo()
        self.assertEqual(self.app.sketchDefinition['broken_derived'], 0)
        self.app.finishSketch()
        self.assertEqual(self.session.model['status'][dependent], 'ok')
        self.assertAlmostEqual(self.session.model['props']['volume'], math.pi * (9 * 6 + 4 * 4))

    def test_closed_chain_rebuilds_exact_arcs_and_recovers_a_collapsed_profile(self):
        def capsule(radius):
            return geom.explode({'type': 'slot', 'x1': -10, 'y1': 0, 'x2': 10, 'y2': 0, 'w': 2 * radius, 'construction': True})

        def volume(radius):
            return (40 * radius + math.pi * radius ** 2) * 3

        sketch = self.command('sketch', shapes=capsule(5))['id']
        self.app.editFeature(sketch)
        editor = self.app._sketch
        editor.selected = 0
        self.app.setSketchTool('offset')
        self.app.setField('offset_distance', -2)
        self.app.enterKey()
        self.assertEqual(editor.selection, [4, 5, 6, 7])
        self.app.sketchAction('flag:construction')
        self.app.finishSketch()
        solid = self.command('extrude', sketch=sketch, distance=3)['id']
        self.assertAlmostEqual(self.session.model['props']['volume'], volume(3))
        saved = self.session.document.find(sketch)['params']['shapes']
        identities = [shape['entity_id'] for shape in saved]

        def change_radius(radius, expected=True):
            resized = [dict(shape, entity_id=identifier) for shape, identifier in zip(capsule(radius), identities)]
            self.command('edit_feature', expected=expected, id=sketch, params={'shapes': resized + saved[4:]})

        change_radius(7)
        resolved = self.session.model['linked_sketch_shapes'][sketch]
        self.assertEqual([shape['entity_id'] for shape in resolved], identities)
        self.assertEqual([shape['r'] for shape in resolved[4:] if shape['type'] == 'arc'], [5, 5])
        self.assertAlmostEqual(self.session.model['props']['volume'], volume(5))
        path = str(self.folder / 'chain-offset.gform')
        self.app.saveDocument(path)
        self.app.newDocument()
        for cached in (build._STEPS, build._SPARE, build._SHOWN, rebuild_steps._MESHED):
            cached.clear()
        self.app.openDocument(path)
        self.assertEqual(self.session.model['linked_sketch_shapes'][sketch], resolved)
        self.assertAlmostEqual(self.session.model['props']['volume'], volume(5))

        change_radius(1, expected=False)
        self.assertIn('等距后图形缩没了', self.session.model['status'][sketch])
        self.assertEqual(self.session.model['status'][solid], 'skipped')
        self.app.editFeature(sketch)
        editor = self.app._sketch
        self.assertEqual(self.app.sketchDefinition['broken_derived'], 4)
        editor.selected = 5
        self.app.setField('offset_distance', 1)
        self.assertEqual(self.app.sketchDefinition['broken_derived'], 0)
        self.app.undo()
        self.assertEqual(self.app.sketchDefinition['broken_derived'], 4)
        self.app.redo()
        self.assertEqual(self.app.sketchDefinition['broken_derived'], 0)
        self.app.finishSketch()
        self.assertEqual(self.session.model['status'][solid], 'ok')
        self.assertAlmostEqual(self.session.model['props']['volume'], volume(2))

    def test_broken_projection_does_not_feed_local_links_with_cached_values(self):
        input_shape = circle(15, 10, entity_id='edge', projection_ref='edge-ref')
        result = circle(15, 12, entity_id='offset', derived={'kind': 'offset', 'source': 'edge', 'distance': 2})
        editor = SketchEditor(shapes=[input_shape, result], broken_projections=('edge-ref',))
        self.assertTrue(editor.projection_broken(editor.shapes[0]))
        self.assertTrue(editor.derivation_issue(editor.shapes[1]))
        editor.selected = 0
        editor.unlink_projections()
        self.assertFalse(editor.derivation_issue(editor.shapes[1]))
        self.assertEqual(editor.shapes[1]['r'], 12)
        editor.set_field('r', 7)
        self.assertEqual(editor.shapes[1]['r'], 9)

    def test_constraints_wait_for_broken_link_instead_of_blocking_the_editor(self):
        projected = circle(30, 3, entity_id='edge', projection_ref='edge-ref')
        fallback = circle(15, 4, entity_id='offset', derived={'kind': 'offset', 'source': 'edge', 'distance': -4})
        concentric = {'kind': 'concentric', 'shapes': [0, 1], 'types': ['circle', 'circle']}
        editor = SketchEditor(shapes=[projected, fallback], constraints=[concentric])
        self.assertTrue(editor.derivation_issue(editor.shapes[1]))
        self.assertEqual(editor.shapes[1], fallback)
        editor.selected = 1
        editor.set_field('offset_distance', -1)
        self.assertFalse(editor.derivation_issue(editor.shapes[1]))
        self.assertEqual((editor.shapes[1]['cx'], editor.shapes[1]['r']), (30, 2))
        self.assertEqual(editor.constraints, [concentric])

    def test_model_worker_returns_current_geometry_for_sketch_with_only_local_links(self):
        session = Session(ProcessBuilder())
        self.addCleanup(session.close)

        def execute(name, expected=True, **params):
            replies, loop = [], QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)

            def done(reply):
                replies.append(reply)
                loop.quit()

            session.execute(name, params, done)
            if not replies:
                timer.start(10000)
                loop.exec()
                timer.stop()
            self.assertTrue(replies, f'Kernel worker did not reply to {name}')
            self.assertEqual(replies[0]['ok'], expected, replies[0])
            return replies[0]

        source = circle(0, 6, construction=True, entity_id='source')
        linked = circle(0, 8, entity_id='offset', derived={'kind': 'offset', 'source': 'source', 'distance': 2})
        sketch = execute('sketch', shapes=[source, linked])['id']
        solid = execute('extrude', sketch=sketch, distance=4)['id']
        self.assertAlmostEqual(session.model['props']['volume'], math.pi * 8 ** 2 * 4)
        execute('edit_feature', id=sketch, params={'shapes': [dict(source, r=9), linked]})
        resolved = session.model['linked_sketch_shapes'][sketch]
        self.assertEqual((resolved[-1]['entity_id'], resolved[-1]['r']), ('offset', 11))
        self.assertAlmostEqual(session.model['props']['volume'], math.pi * 11 ** 2 * 4)
        execute('edit_feature', expected=False, id=sketch, params={'shapes': [linked]})
        self.assertEqual(session.model['status'][solid], 'skipped')
        self.assertFalse(session.model['has_body'])
        execute('undo')
        self.assertEqual(session.model['linked_sketch_shapes'][sketch], resolved)
