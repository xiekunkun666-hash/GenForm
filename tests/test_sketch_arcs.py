"""Mouse drawing, endpoint relations and line-to-arc continuity."""
import math
import unittest

from genform import sketchgeom as geom
from genform.sketch.constraints import relation_point
from genform.sketcher import SketchEditor
from tests.test_sketcher import PIXEL, click


class SketchArcTests(unittest.TestCase):
    def assert_join(self, editor, tangent):
        first, last = [editor.shapes[index] for index in tangent['shapes']]
        joint = relation_point(first, tangent['points'][0])
        self.assertLess(geom.dist(joint, relation_point(last, tangent['points'][1])), 1e-7)
        radial = geom._unit(joint[0] - last['cx'], joint[1] - last['cy'])
        if first['type'] == 'line':
            along = geom._unit(first['x2'] - first['x1'], first['y2'] - first['y1'])
            self.assertAlmostEqual(radial[0] * along[0] + radial[1] * along[1], 0, places=7)
        else:
            direction = geom._unit(joint[0] - first['cx'], joint[1] - first['cy'])
            self.assertAlmostEqual(radial[0] * direction[1] - radial[1] * direction[0], 0, places=7)

    def test_three_points_preview_major_arc_at_large_offset(self):
        origin = 1e9
        start, end, third = (origin + 10, origin), (origin, origin + 10), (origin, origin - 10)
        editor = SketchEditor()
        editor.set_tool('arc3')
        editor.snaps.clear()
        click(editor, start)
        editor.move(end, PIXEL)
        self.assertEqual(editor.preview()['type'], 'line')
        click(editor, end)
        editor.move(third, PIXEL)
        arc = editor.preview()
        self.assertEqual((arc['cx'], arc['cy'], arc['r']), (origin, origin, 10.0))
        self.assertAlmostEqual(math.degrees(geom.prims(arc)[0][4] - geom.prims(arc)[0][3]), 270)
        click(editor, third)
        self.assertEqual(editor.shapes, [arc])
        for point in (start, end, third):
            self.assertLess(geom.nearest(arc, point)[0], 1e-6)

    def test_collinear_pick_keeps_the_endpoints_and_snap_relations(self):
        base = SketchEditor._line((-10, 0), (10, 0))
        editor = SketchEditor(shapes=[base])
        editor.set_tool('arc3')
        click(editor, (-9.8, 0.1))
        click(editor, (10.2, -0.1))
        click(editor, (0, 0))
        self.assertEqual(editor.shapes, [base])
        self.assertIn('同一直线', editor.message)
        self.assertEqual(editor.draft['points'], [(-10, 0), (10, 0)])
        click(editor, (0, 6))
        self.assertEqual(editor.shapes[-1]['type'], 'arc')
        self.assertEqual([item['points'] for item in editor.constraints], [[['end', 0], ['end', 1]], [['end', 1], ['end', 0]]])
        editor.set_tool('select')
        editor.selected = 0
        editor.set_field('len', 27)
        self.assertAlmostEqual(geom.dist(*geom.ends(editor.shapes[1])), 27)
        self.assertEqual(len(geom.loops(editor.shapes)[0]), 1)

    def test_clockwise_arc_and_arc_to_arc_maintain_tangent_joints(self):
        editor = SketchEditor(shapes=[SketchEditor._line((0, 0), (20, 0))])
        editor.set_tool('tangent_arc')
        click(editor, (10, 0))
        self.assertIsNone(editor.draft)
        click(editor, (20, 0))
        click(editor, (26, 0))
        self.assertIn('切线上', editor.message)
        self.assertIsNotNone(editor.draft)
        editor.move((25, -5), PIXEL)
        self.assertAlmostEqual(editor.preview()['r'], 5)
        click(editor, (25, -5))
        click(editor, (25, -5))
        click(editor, (30, -10))
        self.assertEqual([shape['type'] for shape in editor.shapes], ['line', 'arc', 'arc'])
        tangents = [relation for relation in editor.constraints if relation['kind'] == 'tangent']
        self.assertEqual([relation['points'] for relation in tangents], [[['end', 1], ['end', 1]], [['end', 0], ['end', 0]]])
        self.assertEqual(sum(mark[0] == 'tangent' and mark[-1].startswith('constraint:') for mark in editor.relation_marks()), 2)
        for tangent in tangents:
            self.assert_join(editor, tangent)
        editor.set_tool('select')
        editor.selected = 0
        editor.set_field('y2', 3)
        self.assertEqual(editor.shapes[0]['y2'], 3)
        for tangent in tangents:
            self.assert_join(editor, tangent)
        restored = SketchEditor(**editor.params())
        self.assertEqual(restored.snapshot(), editor.snapshot())

    def test_interleave_lines_and_tangent_arcs_close_the_chain(self):
        editor = SketchEditor()
        editor.set_tool('line')
        click(editor, (-16, -8))
        self.assertFalse(editor.toggle_line_arc())
        click(editor, (16, -8))
        self.assertTrue(editor.toggle_line_arc())
        self.assertEqual(editor.tool, 'tangent_arc')
        self.assertTrue(editor.toggle_line_arc())
        self.assertEqual(editor.tool, 'line')
        self.assertEqual(len(editor.shapes), 1)
        self.assertTrue(editor.toggle_line_arc())
        click(editor, (16, 8))
        self.assertEqual(editor.tool, 'line')
        click(editor, (-16, 8))
        self.assertTrue(editor.toggle_line_arc())
        click(editor, (-16, -8))
        self.assertEqual(editor.tool, 'line')
        self.assertIsNone(editor.draft)
        self.assertEqual([item['type'] for item in editor.shapes], ['line', 'arc', 'line', 'arc'])
        self.assertEqual(sorted(relation['kind'] for relation in editor.constraints), ['coincident'] * 4 + ['horizontal'] * 2 + ['tangent'] * 2)
        loops, open_count = geom.loops(editor.shapes)
        self.assertEqual((len(loops), open_count), (1, 0))
        self.assertAlmostEqual(abs(geom.signed_area(geom.loop_ring(loops[0], 512))), 32 * 16 + math.pi * 8 ** 2, delta=0.01)

    def test_tangent_arc_does_not_use_infinite_or_broken_references(self):
        shapes = [dict(SketchEditor._line((0, 0), (20, 0)), infinite=True, construction=True),
                  dict(SketchEditor._line((0, 20), (20, 20)), projection_ref='missing')]
        editor = SketchEditor(shapes=shapes, broken_projections=('missing',))
        editor.set_tool('tangent_arc')
        click(editor, (20, 0))
        click(editor, (20, 20))
        self.assertIsNone(editor.draft)
        self.assertEqual(editor.shapes, shapes)
