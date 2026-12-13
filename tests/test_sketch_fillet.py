import math
import unittest

from genform import sketchgeom as geom
from genform.session import Session
from genform.sketcher import SketchEditor


PIXEL = 0.05
RADIUS_DIMENSION = {'a': 1, 'b': None, 'ta': 'arc', 'mode': 'r', 'single': 'r', 'target': 20, 'place': [30, 10]}


def line(start, end, **flags):
    return dict(SketchEditor._line(start, end), **flags)


def arc(cx, cy, radius, start, stop, **flags):
    return dict(type='arc', cx=cx, cy=cy, r=radius, a0=start, a1=stop, **flags)


def semicircle():
    return [line((-20, 0), (20, 0), entity_id='base'), arc(0, 0, 20, 0, 180, entity_id='rim')]


def lens():
    angle = math.degrees(math.atan2(8, 6))
    return [arc(-6, 0, 10, 360 - angle, angle, entity_id='right'),
            arc(6, 0, 10, 180 - angle, 180 + angle, entity_id='left')]


def click(editor, point):
    editor.press(point, PIXEL)
    editor.release(point, PIXEL)


class SketchFilletTests(unittest.TestCase):
    def assert_joins(self, editor, expected):
        self.assertEqual([relation['shapes'] for relation in editor.constraints if relation['kind'] == 'tangent'], expected)
        coincident = [relation for relation in editor.constraints if relation['kind'] == 'coincident']
        for relation in (relation for relation in editor.constraints if relation['kind'] == 'tangent'):
            self.assertTrue(any(other['shapes'] == relation['shapes'] and other['points'] == relation['points']
                                for other in coincident))
            directions, spots = [], []
            for index, (_, tip) in zip(relation['shapes'], relation['points']):
                shape = editor.shapes[index]
                contact, far = geom.ends(shape)[::(-1 if tip else 1)]
                spots.append(contact)
                directions.append((far[0] - contact[0], far[1] - contact[1]) if shape['type'] == 'line' else
                                  ((shape['cy'] - contact[1]) * (-1 if tip else 1), (contact[0] - shape['cx']) * (-1 if tip else 1)))
            self.assertLess(geom.dist(*spots), 1e-8)
            before, after = [geom._unit(*direction) for direction in directions]
            self.assertAlmostEqual(before[0] * after[0] + before[1] * after[1], -1)

    def test_line_arc_previews_the_trimmed_profile_and_keeps_ids_and_radius_dimension(self):
        editor = SketchEditor(shapes=semicircle(), dims=[RADIUS_DIMENSION])
        editor.set_tool('fillet')
        original = editor.snapshot()
        editor.move((20.12, 0.07), PIXEL)
        self.assertEqual(editor.cursor, (20, 0))
        self.assertEqual(editor.preview()['r'], 5)
        drawing = editor.drawing()[0]
        self.assertTrue(any(state == 3 for _, _, state in drawing))
        self.assertFalse(any((20, 0) in (start, end) for start, end, state in drawing if state != 5))
        editor.set_field('opt_radius', 4)
        preview = editor.preview()
        self.assertAlmostEqual(preview['cx'], math.sqrt(240))
        self.assertAlmostEqual(preview['cy'], 4)
        self.assertEqual(editor.snapshot(), original)
        click(editor, (20.12, 0.07))
        self.assertEqual(editor.shapes[-1], preview)
        self.assertEqual(geom.ends(editor.shapes[0])[0], (-20, 0))
        self.assertEqual(editor.shapes[1]['a1'], 180)
        self.assertEqual([shape['entity_id'] for shape in editor.shapes[:2]], ['base', 'rim'])
        self.assertEqual(editor.dims, [RADIUS_DIMENSION])
        self.assertEqual(len(geom.loops(editor.shapes)[0]), 1)
        self.assert_joins(editor, [[0, 2], [1, 2]])

    def test_arc_arc_two_edge_pick_chooses_the_joint_nearest_the_second_pick(self):
        editor = SketchEditor(shapes=lens())
        editor.set_tool('fillet')
        editor.set_field('opt_radius', 2)
        click(editor, (4, 0))
        self.assertTrue(any(state == 2 for _, _, state in editor.drawing()[0]))
        editor.move((-2, 6), PIXEL)
        preview = editor.preview()
        self.assertIsNotNone(preview)
        self.assertAlmostEqual(preview['cx'], 0)
        self.assertAlmostEqual(preview['cy'], math.sqrt(28))
        click(editor, (-2, 6))
        self.assertEqual(editor.shapes[-1], preview)
        self.assertEqual(len(geom.loops(editor.shapes)[0]), 1)
        self.assert_joins(editor, [[0, 2], [1, 2]])
        editor.set_tool('select')
        editor.selected = 2
        editor.set_field('r', 2.2)
        self.assertAlmostEqual(editor.shapes[2]['r'], 2.2)
        self.assert_joins(editor, [[0, 2], [1, 2]])
        self.assertEqual(len(geom.loops(editor.shapes)[0]), 1)

    def test_lens_fillet_extrudes_as_three_exact_arcs(self):
        editor = SketchEditor(shapes=lens())
        editor.set_tool('fillet')
        editor.set_field('opt_radius', 2)
        click(editor, (0, 8))
        session, replies = Session(), []
        self.addCleanup(session.close)
        session.execute('sketch', editor.params(), replies.append)
        self.assertTrue(replies[-1]['ok'], replies[-1])
        session.execute('extrude', {'distance': 3, 'sketch': replies[-1]['id']}, replies.append)
        self.assertTrue(replies[-1]['ok'], replies[-1])
        centre = math.sqrt(28)
        cut = math.atan2(centre, 6)
        source_sweep, fillet_sweep = math.atan2(8, 6) + cut, math.pi - 2 * cut
        area = 1.5 * (8 + centre * 1.25) + 100 * (source_sweep - math.sin(source_sweep)) + 2 * (fillet_sweep - math.sin(fillet_sweep))
        self.assertAlmostEqual(session.model['props']['volume'], area * 3, places=7)

    def test_fillet_can_be_externally_tangent_to_a_source_arc(self):
        shapes = [line((0, 0), (-25, 0)), arc(10, 0, 10, 90, 180)]
        editor = SketchEditor(shapes=shapes)
        editor.set_tool('fillet')
        editor.set_field('opt_radius', 2)
        click(editor, (0, 0))
        fillet = editor.shapes[-1]
        self.assertAlmostEqual(fillet['cx'], 10 - math.sqrt(140))
        self.assertAlmostEqual(fillet['cy'], 2)
        self.assert_joins(editor, [[0, 2], [1, 2]])

    def test_branch_requires_explicit_edge_picks_and_escape_clears_the_first_pick(self):
        shapes = [line((-25, 0), (0, 0)), line((0, 0), (0, 25)), line((0, 0), (0, -25)), line((30, 30), (40, 35))]
        editor = SketchEditor(shapes=shapes)
        editor.set_tool('fillet')
        click(editor, (0, 0))
        self.assertIn('多条边', editor.message)
        self.assertEqual(editor.shapes, shapes)
        click(editor, (-15, 0))
        click(editor, (35, 32.5))
        self.assertIn('同一个端点', editor.message)
        self.assertEqual(editor.shapes, shapes)
        self.assertTrue(editor.key('escape'))
        self.assertEqual(editor.tool, 'fillet')
        self.assertFalse(any(state == 2 for _, _, state in editor.drawing()[0]))
        click(editor, (-15, 0))
        click(editor, (0, 15))
        self.assertEqual(editor.shapes[2:4], shapes[2:])
        self.assert_joins(editor, [[0, 4], [1, 4]])

    def test_invalid_fillet_and_locked_geometry_leave_the_sketch_untouched(self):
        for radius, error in ((0, '正数'), (math.nan, '正数'), (1e-8, '太小'), (40, '太大')):
            with self.subTest(radius=radius):
                editor = SketchEditor(shapes=semicircle())
                editor.set_tool('fillet')
                editor.options['radius'] = radius
                editor.move((20, 0), PIXEL)
                before = editor.snapshot()
                self.assertIsNone(editor.preview())
                click(editor, (20, 0))
                self.assertIn(error, editor.message)
                self.assertEqual(editor.snapshot(), before)
        objects = semicircle()
        objects[0]['fixed'] = True
        editor = SketchEditor(shapes=objects)
        editor.set_tool('fillet')
        editor.move((20, 0), PIXEL)
        before = editor.snapshot()
        self.assertIsNone(editor.preview())
        click(editor, (20, 0))
        self.assertIn('固定', editor.message)
        self.assertEqual(editor.snapshot(), before)

    def test_profile_takes_priority_over_construction_and_smooth_joints_are_skipped(self):
        shapes = semicircle() + [line((20, 0), (25, -15), construction=True)]
        result = geom.fillet(shapes, (20, 0), 4, 0.1)
        self.assertEqual(result[2], shapes[2])
        self.assertFalse(result[-1].get('construction'))
        result = geom.fillet([dict(shape, construction=True) for shape in semicircle()], (20, 0), 4, 0.1)
        self.assertTrue(result[-1]['construction'])
        with self.assertRaisesRegex(ValueError, '没有可圆整'):
            geom.fillet([line((-25, 0), (0, 0)), arc(0, 10, 10, -90, 0)], (0, 0), 2, 0.1)

    def test_selected_composite_edges_split_once_and_remap_unrelated_annotations(self):
        rect = {'type': 'rect', 'w': 24, 'h': 20}
        shape = arc(40, 0, 20, 0, 90, entity_id='other')
        editor = SketchEditor(shapes=[rect, shape], dims=[RADIUS_DIMENSION])
        editor.set_tool('fillet')
        click(editor, (12, 0))
        click(editor, (0, 10))
        self.assertEqual([item['type'] for item in editor.shapes], ['line'] * 4 + ['arc', 'arc'])
        self.assertEqual(editor.dims, [dict(RADIUS_DIMENSION, a=4)])
        self.assertEqual(editor.shapes[4], shape)
        self.assert_joins(editor, [[1, 5], [2, 5]])
        editor.set_tool('select')
        editor.selected = 5
        editor.set_field('r', 3)
        self.assertAlmostEqual(editor.shapes[5]['r'], 3)
        self.assertEqual(len(geom.loops(editor.shapes)[0]), 1)
        for index, axis in enumerate(('y', 'x', 'y', 'x')):
            self.assertAlmostEqual(editor.shapes[index][f'{axis}1'], editor.shapes[index][f'{axis}2'])

    def test_a_linked_offset_updates_from_the_retained_source_id(self):
        shapes = semicircle() + [line((-20, -3), (20, -3), entity_id='linked', construction=True,
                                     derived={'kind': 'offset', 'source': 'base', 'distance': -3})]
        editor = SketchEditor(shapes=shapes)
        editor.set_tool('fillet')
        editor.set_field('opt_radius', 4)
        click(editor, (20, 0))
        self.assertEqual(len(editor.shapes), 4)
        self.assertEqual(editor.shapes[2]['entity_id'], 'linked')
        self.assertAlmostEqual(editor.shapes[2]['x2'], math.sqrt(240))
        self.assertAlmostEqual(editor.shapes[2]['y2'], -3)

    def test_crossing_lines_keep_the_clicked_quadrant_in_all_four_directions(self):
        source = [line((-24, 0), (24, 0), entity_id='horizontal'), line((0, -24), (0, 24), entity_id='vertical')]
        for sign_x, sign_y in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            with self.subTest(quadrant=(sign_x, sign_y)):
                pick_h, pick_v = (12 * sign_x, 0), (0, 12 * sign_y)
                editor = SketchEditor(shapes=source)
                editor.set_tool('fillet')
                editor.set_field('opt_radius', 3)
                original = editor.snapshot()
                click(editor, pick_h)
                editor.move(pick_v, PIXEL)
                preview = editor.preview()
                self.assertEqual((preview['cx'], preview['cy'], preview['r']), (3 * sign_x, 3 * sign_y, 3))
                self.assertEqual(editor.cursor, (0, 0))
                self.assertEqual(editor.snapshot(), original)
                click(editor, pick_v)
                horizontal, vertical, fillet = editor.shapes
                self.assertEqual(fillet, preview)
                self.assertEqual([horizontal['entity_id'], vertical['entity_id']], ['horizontal', 'vertical'])
                self.assertEqual(set(geom.ends(horizontal)), {(24 * sign_x, 0), (3 * sign_x, 0)})
                self.assertEqual(set(geom.ends(vertical)), {(0, 24 * sign_y), (0, 3 * sign_y)})
                self.assert_joins(editor, [[0, 2], [1, 2]])

    def test_t_joint_allows_choosing_the_interior_edge_branch(self):
        editor = SketchEditor(shapes=[line((0, 0), (24, 0)), line((0, -24), (0, 24))])
        editor.set_tool('fillet')
        click(editor, (12, 0))
        click(editor, (0, -12))
        self.assertEqual(geom.ends(editor.shapes[0]), ((5, 0), (24, 0)))
        self.assertEqual(geom.ends(editor.shapes[1]), ((0, -24), (0, -5)))
        self.assert_joins(editor, [[0, 2], [1, 2]])

    def test_two_interior_line_arc_fillets_close_profile_and_preserve_arc_radius(self):
        shapes = [line((-28, 0), (28, 0), entity_id='base'), arc(0, 0, 20, -40, 220, entity_id='rim')]
        editor = SketchEditor(shapes=shapes, dims=[RADIUS_DIMENSION])
        editor.set_tool('fillet')
        editor.set_field('opt_radius', 4)
        for direction in (1, -1):
            click(editor, (8 * direction, 0))
            pick = (10 * math.sqrt(3) * direction, 10)
            editor.move(pick, PIXEL)
            marker = editor.preview()
            self.assertAlmostEqual(marker['cx'], math.sqrt(240) * direction)
            self.assertAlmostEqual(marker['cy'], 4)
            click(editor, pick)
            self.assertEqual(editor.shapes[-1], marker)
        self.assertEqual([shape['entity_id'] for shape in editor.shapes[:2]], ['base', 'rim'])
        self.assertEqual(editor.dims, [RADIUS_DIMENSION])
        self.assertEqual(len(geom.loops(editor.shapes)[0]), 1)
        self.assert_joins(editor, [[0, 2], [1, 2], [0, 3], [1, 3]])
        session, replies = Session(), []
        self.addCleanup(session.close)
        session.execute('sketch', editor.params(), replies.append)
        self.assertTrue(replies[-1]['ok'], replies[-1])
        session.execute('extrude', {'distance': 3, 'sketch': replies[-1]['id']}, replies.append)
        self.assertTrue(replies[-1]['ok'], replies[-1])
        centre = math.sqrt(240)
        angle = math.atan2(4, centre)
        area = 20 ** 2 * (math.pi - 2 * angle) / 2 + 4 * centre + 4 ** 2 * (math.pi / 2 + angle)
        self.assertAlmostEqual(session.model['props']['volume'], area * 3, places=7)

    def test_two_crossing_arcs_preserve_the_chosen_original_ends(self):
        angle = math.degrees(math.atan2(8, 6))
        shapes = [arc(-6, 0, 10, -angle - 18, angle + 18), arc(6, 0, 10, 180 - angle - 18, 180 + angle + 18)]
        editor = SketchEditor(shapes=shapes)
        editor.set_tool('fillet')
        editor.set_field('opt_radius', 2)
        click(editor, (4, 0))
        click(editor, (-2, 6))
        fillet = editor.shapes[-1]
        self.assertAlmostEqual(fillet['cx'], 0)
        self.assertAlmostEqual(fillet['cy'], math.sqrt(28))
        self.assertEqual((editor.shapes[0]['a0'], editor.shapes[1]['a1']), (shapes[0]['a0'], shapes[1]['a1']))
        self.assert_joins(editor, [[0, 2], [1, 2]])

    def test_ambiguous_or_incompatible_intersection_does_not_change_the_sketch(self):
        source = [line((-24, 0), (24, 0)), line((0, -24), (0, 24))]
        editor = SketchEditor(shapes=source)
        editor.set_tool('fillet')
        click(editor, (0, 0))
        click(editor, (12, 0))
        self.assertIn('要保留', editor.message)
        self.assertEqual(editor.shapes, source)
        dim = dict(a=0, b=None, ta='line', mode='a', single='len', place=[10, 4], target=48)
        editor = SketchEditor(shapes=source, dims=[dim])
        editor.set_tool('fillet')
        original = editor.snapshot()
        click(editor, (12, 0))
        editor.move((0, 12), PIXEL)
        self.assertIsNone(editor.preview())
        click(editor, (0, 12))
        self.assertIn('约束', editor.message)
        self.assertEqual(editor.snapshot(), original)
