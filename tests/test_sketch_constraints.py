import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtGui import QGuiApplication

from genform.app import AppController
from genform.session import Session
from genform.sketch.dimension import dimension_value
from genform.sketcher import SketchEditor
from genform import sketchgeom as geom


PIXEL = 0.05
CIRCLE = {'type': 'circle', 'cx': 0, 'cy': 0, 'r': 5}
DIAMETER = {'a': 0, 'b': None, 'ta': 'circle', 'mode': 'd', 'single': 'd', 'place': [12, 8]}


def click(editor, point, additive=False):
    editor.move(point, PIXEL)
    editor.press(point, PIXEL, additive)
    editor.release(point, PIXEL)


def drag(editor, start, end):
    editor.move(start, PIXEL)
    editor.press(start, PIXEL)
    editor.move(end, PIXEL)
    editor.release(end, PIXEL)


def dimension(editor, curve, place):
    editor.set_tool('dimension')
    click(editor, curve)
    click(editor, place)
    return editor.dims[-1]


class SketchConstraints(unittest.TestCase):
    def test_length_and_horizontal_survive_end_and_body_drags(self):
        editor = SketchEditor(shapes=[SketchEditor._line((0, 0), (40, 0))])
        editor.selected = 0
        editor.relate_now('horizontal')
        self.assertEqual(dimension(editor, (20, 0), (20, 13))['target'], 40)
        editor.set_tool('select')
        drag(editor, (40, 0), (54, 13))
        start, end = geom.ends(editor.shapes[0])
        self.assertEqual(start, (0, 0))
        self.assertAlmostEqual(geom.dist(start, end), 40)
        self.assertAlmostEqual(end[1], 0)
        drag(editor, (20, 0), (26, 8))
        start, end = geom.ends(editor.shapes[0])
        self.assertAlmostEqual(start[0], 6)
        self.assertAlmostEqual(end[0], 46)
        self.assertAlmostEqual(start[1], end[1])
        restored = SketchEditor(**editor.params())
        self.assertEqual(restored.snapshot(), editor.snapshot())

    def test_ctrl_click_uses_the_picked_endpoints_for_coincidence(self):
        editor = SketchEditor(shapes=[SketchEditor._line((0, 0), (20, 0)), SketchEditor._line((30, 8), (40, 14))])
        click(editor, (0, 0))
        click(editor, (40, 14), additive=True)
        editor.relate_now('coincident')
        self.assertEqual(editor.constraints[0]['points'], [['end', 0], ['end', 1]])
        self.assertEqual(geom.ends(editor.shapes[1])[1], (0, 0))
        drag(editor, (0, 0), (-4, 5))
        self.assertLess(geom.dist(geom.ends(editor.shapes[0])[0], geom.ends(editor.shapes[1])[1]), 1e-8)
        self.assertAlmostEqual(geom.ends(editor.shapes[0])[0][0], -4)
        marker = next(mark[4] for mark in editor.relation_marks() if mark[0] == 'coincident')
        editor.select_relation(marker)
        self.assertTrue(editor.key('delete'))
        self.assertEqual(editor.constraints, [])

    def test_snapped_chain_stays_closed_after_dimension_change(self):
        editor = SketchEditor()
        editor.set_tool('line')
        for point in ((0, 0), (30, 0.2), (30.2, 20), (0, 20.1), (0, 0)):
            click(editor, point)
        self.assertEqual(sorted(relation['kind'] for relation in editor.constraints),
                         ['coincident'] * 4 + ['horizontal'] * 2 + ['vertical'] * 2)
        dimension(editor, (16, 0), (15, -7))
        editor.set_field('dim_value', 40)
        self.assertFalse(editor.message)
        loops, open_count = geom.loops(editor.shapes)
        self.assertEqual((len(loops), open_count), (1, 0))
        self.assertAlmostEqual(geom.length(editor.shapes[2]), 40)

    def test_conflict_keeps_last_valid_shape_and_annotations(self):
        editor = SketchEditor(shapes=[SketchEditor._line((0, 0), (40, 0))])
        dimension(editor, (20, 0), (20, 13))
        editor.set_tool('select')
        editor.selected = 0
        editor.relate_now('horizontal')
        before = editor.snapshot()
        editor.relate_now('vertical')
        self.assertEqual(editor.snapshot(), before)
        self.assertIn('约束冲突', editor.message)
        editor.toggle_flag('fixed')
        editor.select_relation('dim:0')
        frozen = editor.snapshot()
        editor.set_field('dim_value', 80)
        self.assertEqual(editor.snapshot(), frozen)
        editor.select_relation('fixed:0')
        editor.delete_relation()
        editor.select_relation('dim:0')
        editor.set_field('dim_value', 80)
        self.assertEqual((editor.dims[0]['target'], geom.length(editor.shapes[0])), (80, 80))

    def test_legacy_dimensions_measure_and_can_be_converted(self):
        editor = SketchEditor(shapes=[CIRCLE], dims=[DIAMETER])
        editor.select_relation('dim:0')
        self.assertTrue(editor.properties()['params'][0]['readonly'])
        editor.set_field('dim_value', 20)
        self.assertEqual(editor.shapes[0]['r'], 5)
        editor.toggle_dimension()
        editor.set_field('dim_value', 20)
        self.assertEqual((editor.dim_labels()[0][0], editor.shapes[0]['r']), ('Ø20', 10))
        editor.toggle_dimension()
        editor.selected = 0
        editor.relation = None
        editor.set_field('d', 12)
        self.assertEqual(editor.dim_labels()[0][0], '(Ø12)')

    def test_topology_edits_remap_following_dimensions_and_protect_targets(self):
        editor = SketchEditor(shapes=[SketchEditor._line((30, 0), (40, 0)), CIRCLE])
        self.assertEqual(dimension(editor, (5, 0), (12, 8))['a'], 1)
        editor.set_tool('trim')
        click(editor, (35, 0))
        self.assertEqual((editor.shapes[0]['type'], editor.dims[0]['a']), ('circle', 0))
        before = editor.snapshot()
        click(editor, (5, 0))
        self.assertEqual(editor.snapshot(), before)
        self.assertTrue(editor.message)
        editor.set_tool('select')
        click(editor, (5, 0))
        self.assertTrue(editor.key('delete'))
        self.assertFalse(editor.dims)

    def test_fillet_replaces_inferred_corner_connection(self):
        editor = SketchEditor()
        editor.set_tool('line')
        for point in ((0, 0), (25, 0), (25, 25)):
            click(editor, point)
        self.assertTrue(any(relation['kind'] == 'coincident' for relation in editor.constraints))
        editor.set_tool('fillet')
        click(editor, (25, 0))
        self.assertEqual([shape['type'] for shape in editor.shapes], ['line', 'line', 'arc'])
        self.assertEqual({relation['kind'] for relation in editor.constraints}, {'horizontal', 'vertical'})


class SketchConstraintDocument(unittest.TestCase):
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

    def run_command(self, command, **args):
        results = []
        self.session.execute(command, args, results.append)
        self.assertTrue(results[0]['ok'], results[0])
        return results[0]

    def test_edit_through_controller_rebuilds_and_reopens_the_document(self):
        sketch = self.run_command('sketch', shapes=[CIRCLE])['id']
        self.run_command('extrude', sketch=sketch, distance=5)
        self.app.editFeature(sketch)
        editor = self.app._sketch
        dimension(editor, (5, 0), (12, 8))
        self.app._on_sketch_edited()
        self.app.setField('dim_value', 24)
        self.assertEqual(editor.dims[0]['target'], 24)
        self.app.undo()
        self.assertEqual(editor.dims[0]['target'], 10)
        self.app.undo()
        self.assertFalse(editor.dims)
        self.assertTrue(self.app.canRedo)
        self.app.redo()
        self.app.redo()
        self.assertEqual(editor.dims[0]['target'], 24)
        self.app.finishSketch()
        self.assertAlmostEqual(self.session.model['props']['volume'], math.pi * 12 ** 2 * 5, places=4)

        path = str(self.folder / 'dimensions.gform')
        self.app.saveDocument(path)
        self.app.newDocument()
        self.app.openDocument(path)
        self.app.editFeature(sketch)
        editor = self.app._sketch
        self.assertEqual(editor.dims[0]['target'], 24)
        self.app.selectSketchRelation('dim:0')
        self.app.sketchAction('delete_relation')
        self.app.finishSketch()
        self.assertEqual(self.session.document.find(sketch)['params']['dims'], [])
        self.app.editFeature(sketch)
        self.assertFalse(self.app._sketch.dims)

    def test_kernel_rebuild_applies_document_dimension_before_extruding(self):
        sketch = self.run_command('sketch', shapes=[CIRCLE], dims=[dict(DIAMETER, target=20)])['id']
        self.run_command('extrude', sketch=sketch, distance=5)
        self.assertAlmostEqual(self.session.model['props']['volume'], math.pi * 10 ** 2 * 5, places=4)
        self.run_command('edit_feature', id=sketch, params={'dims': [dict(DIAMETER, target=12)]})
        self.assertAlmostEqual(self.session.model['props']['volume'], math.pi * 6 ** 2 * 5, places=4)
        self.app.editFeature(sketch)
        editor = self.app._sketch
        self.assertAlmostEqual(dimension_value(editor.shapes, editor.dims[0]), 12)
