"""Associative sketch projection: pick history, rebuild, repair and recovery."""
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtGui import QGuiApplication

from genform import planes, sketchgeom
from genform.app import AppController
from genform.kernel import build, store
from genform.kernel.model import projections, rebuild as rebuild_steps
from genform.session import Session
from genform.sketch.dimension import dimension_value
from genform.sketcher import SketchEditor


PLATE = {'type': 'rect', 'w': 40, 'h': 30}
CIRCLE = {'type': 'circle', 'cx': 0, 'cy': 0, 'r': 4}


class SketchProjection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'GENFORM_CACHE': 'off', 'GENFORM_SETTINGS': str(self.folder / 'settings.json')}))
        self.session = Session()
        self.addCleanup(self.session.close)
        self.app = AppController(self.session)
        self.app.closeStart()

    def command(self, name, ok=True, **args):
        replies = []
        self.session.execute(name, args, replies.append)
        self.assertEqual(replies[0]['ok'], ok, replies[0].get('error'))
        return replies[0]

    def prism(self, shapes, offset=0, **options):
        sketch = self.command('sketch', offset=offset, shapes=shapes)['id']
        solid = self.command('extrude', sketch=sketch, distance=10, **options)['id']
        return sketch, solid

    def query(self, identifier=None, mode='link', plane='XY', offset=10, error_text=None):
        replies = []
        data = {'id': identifier, 'mode': mode, 'plane': planes.frame_data(planes.frame(plane, offset))}
        self.session.query('sketch_projection', data, lambda result, error: replies.append((result, error)))
        result, error = replies[0]
        if error_text is not None:
            self.assertIsNone(result)
            self.assertIn(error_text, error)
        else:
            self.assertIsNone(error)
        return result

    def top_face(self):
        return next(face['id'] for face in self.session.model['faces'] if face['normal'] and face['normal'][2] > 0.99)

    def project_outer_loop(self, offset=10):
        self.app._sketch_at('XY', offset)
        self.app.setSketchTool('convert')
        editor = self.app._sketch
        editor.press((0, 0), 0.03, True, source_face=self.top_face())
        self.app._on_sketch_edited()
        self.app.enterKey()
        return editor

    def test_outer_loop_is_one_edit_and_follows_width_after_cold_reopen(self):
        source, _ = self.prism([PLATE])
        editor = self.project_outer_loop()
        self.assertEqual((len(editor.shapes), editor.definition().freedom), (4, 0))
        self.app.undo()
        self.assertFalse(editor.shapes)
        self.app.redo()
        self.assertEqual(len(editor.shapes), 4)
        self.app.finishSketch()
        child = self.session.document.last('sketch')
        dependent = self.command('extrude', sketch=child, distance=2)['id']
        document = self.session.document
        base = document.find(source)['params']['shapes'][0]
        raw = document.find(child)['params']['shapes']
        self.command('edit_feature', id=source, params={'shapes': [dict(base, w=60)]})
        current = self.session.model
        self.assertEqual(current['status'][dependent], 'ok')
        self.assertAlmostEqual(current['props']['volume'], 60 * 30 * 12)
        projected = current['linked_sketch_shapes'][child]
        self.assertEqual({shape['entity_id'] for shape in raw}, {shape['entity_id'] for shape in projected})
        self.assertEqual({abs(shape['x1']) for shape in raw}, {20.0})
        self.assertEqual({abs(shape['x1']) for shape in projected}, {30.0})
        self.app.editFeature(child)
        self.assertEqual(self.app._sketch.shapes, projected)
        self.app.cancelSketch()

        self.enterContext(patch.dict(os.environ, {'GENFORM_CACHE': str(self.folder / 'cache')}))
        with patch.object(rebuild_steps, 'CHECKPOINT_EVERY', 0):
            build.keep()
        keys = build._step_keys(document.features)
        self.assertTrue(store.has(keys[-1]) and store.has(keys[-2]))
        path = str(self.folder / 'projected.gform')
        self.app.saveDocument(path)
        self.app.newDocument()
        for cached in (build._STEPS, build._SPARE, build._SHOWN, rebuild_steps._MESHED):
            cached.clear()
        with patch.object(projections, 'resolve', wraps=projections.resolve) as resolve:
            self.app.openDocument(path)
            self.assertIs(build._STEPS[0][1], build._MISSING)
            self.assertEqual(self.session.model['linked_sketch_shapes'][child], projected)
            self.command('edit_feature', id=dependent, params={'distance': 4})
            resolve.assert_not_called()
        self.assertAlmostEqual(self.session.model['props']['volume'], 60 * 30 * 14)

    def test_face_conversion_leaves_holes_out_and_history_excludes_downstream_edges(self):
        source, _ = self.prism([PLATE, CIRCLE])
        result = self.query()
        outer = set(result['face_loops'][self.top_face()])
        self.assertEqual(len(outer), 4)
        self.assertEqual({shape['type'] for shape in result['references'] if shape['source_edge'] in outer}, {'line'})
        editor = self.project_outer_loop()
        self.assertEqual(len(editor.shapes), 4)
        self.app.finishSketch()
        child = self.session.document.last('sketch')
        self.command('extrude', sketch=child, distance=2)
        current, revision = self.session.model, self.session.document.revision
        historic = self.query(child)
        self.assertEqual(historic['model']['props']['bbox_max'][2], 10)
        self.assertEqual(current['props']['bbox_max'][2], 12)
        self.assertEqual(historic['references'], result['references'])
        self.assertIs(current, self.session.model)
        self.assertEqual(self.session.document.revision, revision)
        for mode in ('copy', 'section', 'silhouette'):
            with self.subTest(mode=mode):
                static = self.query(child, mode=mode, offset=5)
                self.assertTrue(static['references'])
                self.assertTrue(all('projection_ref' not in shape for shape in static['references']))
                self.assertEqual(static['model']['props']['bbox_max'][2], 10)
        self.query(source, error_text='没有实体边')
        self.command('rollback', count=2)
        self.query(child, error_text='回退线之后')

    def test_circle_link_does_not_switch_to_overlapping_source_and_can_be_repaired(self):
        source, original = self.prism([CIRCLE], op='new')
        alternate_source, _ = self.prism([CIRCLE], offset=30, op='new')
        self.app._sketch_at('XY', 60)
        self.app.setSketchTool('convert')
        editor = self.app._sketch
        editor.press((4, 0), 0.03)
        self.assertIn('重合', editor.message)
        self.assertFalse(editor.shapes)
        rim = next(edge['id'] for edge in self.session.model['edges'] if edge['type'] == 'circle' and edge['mid'][2] == 10)
        editor.press((4, 0), 0.03, source_edge=rim)
        self.app._on_sketch_edited()
        self.app.enterKey()
        editor.dimension_selected()
        editor.press((15, 12), 0.03)
        self.assertNotIn('target', editor.dims[0])
        self.app._on_sketch_edited()
        self.app.finishSketch()
        child = self.session.document.last('sketch')
        dependent = self.command('extrude', sketch=child, distance=3, op='new')['id']
        document = self.session.document
        base = document.find(source)['params']['shapes'][0]
        saved = document.find(child)['params']['shapes'][0]
        self.command('edit_feature', id=source, params={'shapes': [dict(base, r=6)]})
        self.app.editFeature(child)
        editor = self.app._sketch
        self.assertAlmostEqual(dimension_value(editor.shapes, editor.dims[0]), 12)
        self.app.cancelSketch()
        self.command('suppress_feature', ok=False, id=original)
        self.assertEqual(self.session.model['broken_projections'][child], [saved['projection_ref']])
        self.assertEqual(self.session.model['status'][dependent], 'skipped')
        self.assertAlmostEqual(self.session.model['props']['volume'], math.pi * 4 ** 2 * 10)
        self.app.editFeature(child)
        editor = self.app._sketch
        self.assertEqual(self.app.sketchDefinition['broken'], 1)
        self.assertIn(7, [state for _, _, state in editor.drawing()[0]])
        self.app.finishSketch()
        self.assertTrue(self.app.sketchActive)
        editor.selected = 0
        self.app.sketchAction('projection_reselect')
        new_rim = next(shape for shape in editor.references if shape.get('projection_ref'))
        editor.press((4, 0), 0.03, source_edge=new_rim['source_edge'])
        self.app._on_sketch_edited()
        self.assertEqual(self.app.sketchDefinition['broken'], 0)
        self.assertEqual(editor.shapes[0]['entity_id'], saved['entity_id'])
        self.assertNotEqual(editor.shapes[0]['projection_ref'], saved['projection_ref'])
        self.app.undo()
        self.assertEqual(self.app.sketchDefinition['broken'], 1)
        self.app.redo()
        self.assertEqual(self.app.sketchDefinition['broken'], 0)
        self.app.finishSketch()
        self.assertEqual(self.session.model['status'][dependent], 'ok')
        alternate = document.find(alternate_source)['params']['shapes'][0]
        self.command('edit_feature', id=alternate_source, params={'shapes': [dict(alternate, r=7)]})
        self.assertAlmostEqual(self.session.model['props']['volume'], math.pi * 7 ** 2 * 13)

    def test_cut_that_splits_projected_edge_stops_dependent_extrusion(self):
        self.prism([PLATE])
        slot = self.command('sketch', offset=10, shapes=[dict(PLATE, w=3, h=8)])['id']
        self.command('extrude', sketch=slot, distance=20, reverse=True, op='cut')
        self.project_outer_loop()
        self.app.finishSketch()
        child = self.session.document.last('sketch')
        dependent = self.command('extrude', sketch=child, distance=2, op='new')['id']
        notch = self.session.document.find(slot)['params']['shapes'][0]
        self.command('edit_feature', ok=False, id=slot, params={'shapes': [dict(notch, cy=14)]})
        self.assertTrue(self.session.model['broken_projections'][child])
        self.assertNotIn(child, self.session.model['sketches'])
        self.assertEqual(self.session.model['status'][dependent], 'skipped')
        self.command('undo')
        self.assertEqual(self.session.model['status'][dependent], 'ok')

    def test_projected_endpoint_drives_coincident_sketch_geometry(self):
        source, _ = self.prism([PLATE])
        result = self.query()
        bottom = next(edge['id'] for edge in self.session.model['edges'] if edge['mid'] == (0, -15, 10))
        projected = next(shape for shape in result['references'] if shape['source_edge'] == bottom)
        start = {'type': 'point', 'x': projected['x1'], 'y': projected['y1']}
        edge = {key: value for key, value in projected.items() if key != 'source_edge'}
        constraint = {'kind': 'coincident', 'shapes': [0, 1], 'types': ['line', 'point'], 'points': [['end', 0], ['end', 0]]}
        child = self.command('sketch', offset=10, shapes=[edge, start], constraints=[constraint])['id']
        original = self.session.document.find(source)['params']['shapes'][0]
        self.command('edit_feature', id=source, params={'shapes': [dict(original, w=60)]})
        self.app.editFeature(child)
        projected, point = self.app._sketch.shapes
        self.assertAlmostEqual(abs(point['x']), 30)
        self.assertAlmostEqual(point['x'], projected['x1'])
        self.assertAlmostEqual(point['y'], projected['y1'])
        self.assertEqual(self.app.sketchDefinition['freedom'], 0)

    def test_arc_links_follow_slot_width_and_unlink_releases_just_one_shape(self):
        slot = {'type': 'slot', 'x1': -10, 'y1': 0, 'x2': 10, 'y2': 0, 'w': 6}
        source, _ = self.prism([slot])
        self.project_outer_loop()
        self.app.finishSketch()
        child = self.session.document.last('sketch')
        self.command('extrude', sketch=child, distance=2)
        original = self.session.document.find(source)['params']['shapes'][0]
        self.command('edit_feature', id=source, params={'shapes': [dict(original, w=10)]})
        self.assertAlmostEqual(self.session.model['props']['volume'], 12 * (200 + math.pi * 25))
        self.app.editFeature(child)
        editor = self.app._sketch
        editor.selected = next(index for index, shape in enumerate(editor.shapes) if shape['type'] == 'arc')
        index = editor.selected
        shape = editor.shapes[index]
        self.app.setField('r', 6)
        self.assertEqual(editor.shapes[index]['r'], 5)
        self.app.sketchAction('projection_unlink')
        self.assertNotIn('projection_ref', editor.shapes[index])
        self.assertEqual(editor.shapes[index]['entity_id'], shape['entity_id'])
        self.app.setField('r', 6)
        self.assertEqual(editor.shapes[index]['r'], 6)
        self.app.undo()
        self.app.undo()
        self.assertEqual(editor.shapes[index], shape)

    def test_static_copy_of_imported_outline_and_request_cancellation(self):
        self.prism([PLATE])
        path = str(self.folder / 'unlinked.step')
        self.command('export', path=path)
        self.app.newDocument()
        self.command('import_step', path=path)
        self.app._sketch_at('XY', 10)
        self.app.setSketchTool('convert')
        editor = self.app._sketch
        editor.press((0, 0), 0.03, True, source_face=self.top_face())
        self.assertIn('不能稳定关联', editor.message)
        self.assertEqual(editor.shapes, [])
        copy_result = self.query(mode='copy')
        pending = []
        with patch.object(self.session, 'query', side_effect=lambda mode, data, reply: pending.append(reply)):
            self.app.sketchPick('copy_edges')
            self.app.escape()
            pending[0](copy_result, None)
            self.assertEqual((editor.tool, editor.references), ('select', []))
        self.app.sketchPick('copy_edges')
        editor.press((0, 0), 0.03, True, source_face=self.top_face())
        self.assertEqual(len(editor.shapes), 4)
        self.assertTrue(all('projection_ref' not in shape and 'source_edge' not in shape for shape in editor.shapes))
        self.assertEqual(editor.definition().freedom, 16)

    def test_reselect_line_preserves_end_semantics_and_copies_drop_link_metadata(self):
        line = dict(SketchEditor._line((-20, 0), (20, 0)), projection_ref='old/left/right', entity_id='keep')
        point = {'type': 'point', 'x': -20, 'y': 0, 'fixed': True}
        relation = {'kind': 'coincident', 'shapes': [0, 1], 'types': ['line', 'point'], 'points': [['end', 0], ['end', 0]]}
        editor = SketchEditor(shapes=[line, point], constraints=[relation], broken_projections=['old/left/right'])
        editor.start_projection('reselect', 0)
        other = dict(SketchEditor._line((20, 0), (-20, 0)), projection_ref='new/right/left', source_edge=8)
        editor.offer_projections([other])
        editor.press((0, 0), 0.03, source_edge=8)
        self.assertEqual(editor.shapes[0]['projection_ref'], 'new/left/right')
        self.assertEqual(editor.shapes[0]['entity_id'], 'keep')
        self.assertEqual(sketchgeom.ends(editor.shapes[0]), ((-20, 0), (20, 0)))
        self.assertEqual(editor.constraints, [relation])
        editor.start_pattern()
        editor.apply_operation()
        self.assertEqual(len(editor.shapes), 3)
        self.assertNotIn('projection_ref', editor.shapes[-1])
        self.assertNotIn('entity_id', editor.shapes[-1])
