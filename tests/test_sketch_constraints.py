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

    def test_angle_follows_quadrant_and_can_be_dragged_and_edited(self):
        first = SketchEditor._line((0, 0), (40, 0))
        second = SketchEditor._line((0, 0), (30, 30))
        editor = SketchEditor(shapes=[first, second])
        editor.set_tool('dimension')
        click(editor, (20, 0))
        click(editor, (15, 15))
        self.assertEqual(editor.panel()['fields'][0]['unit'], '°')
        for place, label in (((28, 8), '45°'), ((-10, 25), '135°'), ((-28, -8), '45°'), ((10, -25), '135°')):
            editor.move(place, PIXEL)
            self.assertEqual(editor.dim_labels()[-1][0], label)
        click(editor, (-10, 25))
        dim = editor.dims[0]
        self.assertEqual((dim['mode'], dim['rays'], dim['target']), ('angle', [-1, 1], 135))
        self.assertEqual((editor.properties()['params'][0]['unit'], editor.definition().freedom), ('°', 7))

        editor.set_field('dim_value', 115)
        self.assertEqual(editor.shapes[0], first)
        self.assertEqual(geom.ends(editor.shapes[1])[0], (0, 0))
        self.assertAlmostEqual(geom.length(editor.shapes[1]), geom.length(second))
        self.assertAlmostEqual(dimension_value(editor.shapes, editor.dims[0]), 115)
        editor.set_tool('select')
        old_label = editor.dim_labels()[0][1]
        drag(editor, old_label, (20, -30))
        self.assertEqual(editor.dims[0]['rays'], [-1, 1])
        self.assertNotEqual(editor.dim_labels()[0][1], old_label)
        self.assertEqual(editor.double_click(editor.dim_labels()[0][1], PIXEL), 'dim:0')
        for wanted in (0, 180, 75):
            editor.set_field('dim_value', wanted)
            self.assertAlmostEqual(dimension_value(editor.shapes, editor.dims[0]), wanted)
            self.assertEqual(editor.dim_labels()[0][0], f'{wanted}°')
            self.assertEqual(editor.definition().freedom, 7)
        before = editor.snapshot()
        editor.set_field('dim_value', 181)
        self.assertEqual(editor.snapshot(), before)
        self.assertIn('180°', editor.message)

    def test_preselected_lines_allow_direct_angle_entry_against_fixed_line(self):
        first = SketchEditor._line((20, 20), (0, 0))
        fixed = dict(SketchEditor._line((50, 0), (0, 0)), fixed=True)
        editor = SketchEditor(shapes=[first, fixed])
        click(editor, (10, 10))
        click(editor, (20, 0), additive=True)
        self.assertIn('dimension', [row['id'] for row in editor.context_items()])
        editor.dimension_selected()
        editor.move((23, 8), PIXEL)
        editor.set_field('distance', 64)
        editor.apply_operation()
        self.assertEqual(editor.shapes[1], fixed)
        self.assertEqual(geom.ends(editor.shapes[0])[1], (0, 0))
        self.assertAlmostEqual(dimension_value(editor.shapes, editor.dims[0]), 64)
        self.assertEqual(editor.definition().freedom, 3)

    def test_dependent_angle_stays_reference_then_can_drive(self):
        editor = SketchEditor(shapes=[SketchEditor._line((0, 0), (40, 0)), SketchEditor._line((0, 0), (0, 40))])
        editor.selection = [0, 1]
        editor.relate_now('perpendicular')
        editor.set_tool('dimension')
        click(editor, (20, 15))
        self.assertEqual(editor.dim_labels()[0][0], '(90°)')
        self.assertTrue(editor.properties()['params'][0]['readonly'])
        editor.toggle_dimension()
        self.assertNotIn('target', editor.dims[0])
        self.assertIn('参考尺寸', editor.message)
        editor.select_relation('constraint:0')
        editor.delete_relation()
        self.assertEqual(editor.definition().freedom, 8)
        editor.select_relation('dim:0')
        editor.toggle_dimension()
        editor.set_field('dim_value', 60)
        self.assertEqual(editor.dims[0]['target'], 60)
        self.assertEqual(editor.definition().freedom, 7)

        editor.set_tool('select')
        editor.selection = [0, 1]
        before = editor.snapshot()
        editor.relate_now('perpendicular')
        self.assertEqual(editor.snapshot(), before)
        self.assertIn('约束冲突', editor.message)
        editor.toggle_flag('fixed')
        after_fix = editor.snapshot()
        editor.select_relation('dim:0')
        editor.set_field('dim_value', 110)
        self.assertEqual(editor.snapshot(), after_fix)
        self.assertIn('约束冲突', editor.message)

    def test_rectangular_edges_offer_reference_angle(self):
        editor = SketchEditor(shapes=[{'type': 'rect', 'cx': 0, 'cy': 0, 'w': 40, 'h': 20}])
        editor.set_tool('dimension')
        click(editor, (0, -10))
        click(editor, (20, 0))
        click(editor, (7, 3))
        dim = editor.dims[0]
        self.assertEqual((dim['pa'], dim['pb'], 'target' in dim), ('s0', 's1', False))
        self.assertEqual(editor.dim_labels()[0][0], '(90°)')
        self.assertEqual(editor.definition().freedom, 4)

    def test_reference_angle_tracks_drag_and_converts_without_moving_geometry(self):
        fixed = dict(SketchEditor._line((0, 0), (40, 0)), fixed=True)
        editor = SketchEditor(shapes=[fixed, SketchEditor._line((0, 0), (20, 20))])
        editor.set_tool('dimension')
        for point in ((20, 0), (10, 10), (12, 3)):
            click(editor, point)
        editor.toggle_dimension()
        editor.set_tool('select')
        drag(editor, (20, 20), (10, -20))
        self.assertEqual(editor.dim_labels()[0][0], '(63.4349°)')
        self.assertEqual(editor.definition().freedom, 4)
        unchanged = list(editor.shapes)
        editor.select_relation('dim:0')
        editor.toggle_dimension()
        self.assertEqual(editor.shapes, unchanged)
        self.assertEqual(editor.dims[0]['sense'], -1)
        self.assertEqual(editor.definition().freedom, 3)
        editor.set_field('dim_value', 30)
        self.assertLess(editor.shapes[1]['y2'], 0)
        self.assertAlmostEqual(dimension_value(editor.shapes, editor.dims[0]), 30)

    def test_definition_counts_equation_rank_and_reports_uncounted_text(self):
        origin = {'type': 'point', 'x': 0, 'y': 0, 'fixed': True}
        line = SketchEditor._line((0, 0), (40, 0))
        text = {'type': 'text', 'x': 60, 'y': 10, 'text': 'Part'}
        start = {'kind': 'coincident', 'shapes': [0, 1], 'types': ['point', 'line'], 'points': [['end', 0], ['end', 0]]}
        flat = {'kind': 'horizontal', 'shapes': [1], 'types': ['line']}
        editor = SketchEditor(shapes=[origin, line, text], constraints=[start, flat, start, flat])
        self.assertEqual(editor.definition(), (1, frozenset({0}), 1))
        before = editor.snapshot()
        dimension(editor, (20, 0), (20, 13))
        self.assertEqual(editor.definition(), (0, frozenset({0, 1}), 1))
        editor.toggle_dimension()
        self.assertEqual(editor.definition(), (1, frozenset({0}), 1))
        editor.restore(before)
        self.assertEqual(editor.definition(), (1, frozenset({0}), 1))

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
        self.assertEqual({relation['kind'] for relation in editor.constraints}, {'horizontal', 'vertical', 'coincident', 'tangent'})
        for kind in ('coincident', 'tangent'):
            self.assertEqual([relation['shapes'] for relation in editor.constraints if relation['kind'] == kind], [[0, 2], [1, 2]])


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

    def test_angle_undo_save_reopen_and_rebuild_connected_profile(self):
        shapes = [dict(SketchEditor._line((0, 0), (40, 0)), fixed=True),
                  SketchEditor._line((0, 0), (20, 20)), SketchEditor._line((20, 20), (40, 0))]
        ties = [{'kind': 'coincident', 'shapes': [first, second], 'types': ['line', 'line'],
                 'points': [['end', start], ['end', end]]}
                for first, second, start, end in ((0, 1, 0, 0), (1, 2, 1, 0), (2, 0, 1, 1))]
        length = math.sqrt(800)
        dims = [{'a': 1, 'b': None, 'ta': 'line', 'mode': 'a', 'single': 'len', 'target': length, 'place': [8, 15]}]
        sketch = self.run_command('sketch', shapes=shapes, dims=dims, constraints=ties)['id']
        self.run_command('extrude', sketch=sketch, distance=5)
        self.app.editFeature(sketch)
        editor = self.app._sketch
        self.assertEqual(self.app.sketchDefinition['freedom'], 1)
        editor.set_tool('dimension')
        for point in ((20, 0), (12, 12), (27, 7)):
            click(editor, point)
        self.app._on_sketch_edited()
        self.assertEqual(self.app.sketchDefinition['freedom'], 0)
        self.app.setField('dim_value', 60)
        self.assertEqual(editor.dims[1]['target'], 60)
        self.app.undo()
        self.assertAlmostEqual(editor.dims[1]['target'], 45)
        self.app.undo()
        self.assertEqual((len(editor.dims), self.app.sketchDefinition['freedom']), (1, 1))
        self.app.redo()
        self.app.redo()
        self.app.finishSketch()
        self.assertAlmostEqual(self.session.model['props']['volume'], 100 * length * math.sin(math.radians(60)), places=4)

        path = str(self.folder / 'sketch-angle.gform')
        self.app.saveDocument(path)
        self.app.newDocument()
        self.app.openDocument(path)
        self.app.editFeature(sketch)
        restored = self.app._sketch
        self.assertEqual((restored.dims[1]['target'], restored.dims[1]['rays']), (60, [1, 1]))
        self.assertEqual(self.app.sketchDefinition['freedom'], 0)
        self.assertAlmostEqual(dimension_value(restored.shapes, restored.dims[1]), 60)
        self.app.cancelSketch()
        self.run_command('edit_feature', id=sketch, params={'dims': [restored.dims[0], dict(restored.dims[1], target=72)]})
        self.assertAlmostEqual(self.session.model['props']['volume'], 100 * length * math.sin(math.radians(72)), places=4)
