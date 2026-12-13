"""Chain offsets preserve analytic curves, source connections and entity identity."""
import math
import unittest

from genform import sketchgeom as geom
from genform.sketchgeo.chain_offset import ChainOffsetError, chain_distance, chain_offset, find_chain, reverse_chain
from genform.sketchgeo.derived import BAD_LINK, CYCLE, LOST_INPUT, LOST_SOURCE, prepare
from genform.sketcher import SketchEditor


def line(first, last, **flags):
    return dict(SketchEditor._line(first, last), **flags)


def arc(centre, radius, start, end, **flags):
    return {'type': 'arc', 'cx': centre[0], 'cy': centre[1], 'r': radius, 'a0': start, 'a1': end, **flags}


def rectangle(width=20, height=10, **flags):
    return [line((0, 0), (width, 0), **flags), line((width, height), (width, 0), **flags),
            line((width, height), (0, height), **flags), line((0, 0), (0, height), **flags)]


def offset_result(shapes, seed, distance):
    chain = find_chain(shapes, seed)
    indices, directions = zip(*chain.members)
    result = chain_offset([shapes[index] for index in indices], directions, chain.closed, distance)
    return dict(zip(indices, result))


def click(editor, spot):
    editor.press(spot, 0.03)
    editor.release(spot, 0.03)


def linked_copy(editor, seed, distance):
    editor.selected = seed
    editor.set_tool('offset')
    editor.set_field('offset_distance', distance)
    editor.key('enter')
    return [editor.shapes[index] for index in editor.selection]


class ChainOffsetGeometryTests(unittest.TestCase):
    def test_closed_chain_finds_reversed_neighbors_and_keeps_outward_sign(self):
        shapes = rectangle() + [line((0, 0), (-5, 0), construction=True), line((40, 0), (45, 0))]
        for seed in range(4):
            with self.subTest(seed=seed):
                chain = find_chain(shapes, seed)
                self.assertTrue(chain.closed)
                self.assertEqual({index for index, _ in chain.members}, set(range(4)))
                self.assertAlmostEqual(chain_distance(shapes, chain, (5, -2)), 2)
                self.assertAlmostEqual(chain_distance(shapes, chain, (5, 2)), -2)
                result = offset_result(shapes, seed, 2)
                self.assertEqual(geom.ends(result[1]), ((22, 12), (22, -2)))
                loops, loose = geom.loops(result.values())
                self.assertEqual((len(loops), loose), (1, 0))
                self.assertAlmostEqual(abs(geom.signed_area(geom.loop_ring(loops[0]))), 24 * 14)
        with self.assertRaisesRegex(ChainOffsetError, '缩没了'):
            offset_result(shapes, 1, -5)

    def test_tangent_path_stays_tangent_when_expanded_from_an_arc(self):
        shapes = [line((-10, 0), (0, 0)), arc((0, 5), 5, -90, 0), line((5, 12), (5, 5))]
        chain = find_chain(shapes, 1)
        self.assertFalse(chain.closed)
        self.assertEqual(chain.members, ((2, False), (1, True), (0, True)))
        self.assertEqual(chain_distance(shapes, chain, (-5, -2)), 2)
        result = offset_result(shapes, 1, 2)
        self.assertAlmostEqual(result[1]['r'], 7)
        self.assertAlmostEqual(result[0]['y2'], -2)
        self.assertAlmostEqual(result[2]['x2'], 7)
        self.assertAlmostEqual(geom.dist(geom.ends(result[0])[1], geom.ends(result[1])[0]), 0)
        self.assertAlmostEqual(geom.dist(geom.ends(result[1])[1], geom.ends(result[2])[1]), 0)

    def test_non_tangent_joint_uses_line_circle_intersection(self):
        shapes = [line((0, 0), (10, 0)), arc((5, 0), 5, 0, 90)]
        result = offset_result(shapes, 0, 1)
        self.assertAlmostEqual(result[0]['x2'], 5 + math.sqrt(15))
        self.assertEqual(result[0]['y2'], 1)
        self.assertAlmostEqual(result[1]['a0'], math.degrees(math.asin(0.25)))
        self.assertAlmostEqual(geom.dist(geom.ends(result[0])[1], geom.ends(result[1])[0]), 0)

    def test_arc_to_arc_junction_keeps_exact_closed_profile(self):
        shapes = [arc((-3, 0), 5, -math.degrees(math.atan2(4, 3)), math.degrees(math.atan2(4, 3))),
                  arc((3, 0), 5, 180 - math.degrees(math.atan2(4, 3)), 180 + math.degrees(math.atan2(4, 3)))]
        chain = find_chain(shapes, 0)
        self.assertTrue(chain.closed)
        result = offset_result(shapes, 0, 1)
        self.assertEqual([shape['r'] for shape in result.values()], [6, 6])
        start, end = geom.ends(result[0])
        self.assertAlmostEqual(start[1], -math.sqrt(27))
        self.assertAlmostEqual(end[1], math.sqrt(27))
        self.assertAlmostEqual(geom.dist(end, geom.ends(result[1])[0]), 0)
        self.assertAlmostEqual(geom.dist(start, geom.ends(result[1])[1]), 0)
        flipped = reverse_chain(chain.members)
        recalculated = chain_offset([shapes[index] for index, _ in flipped], [backwards for _, backwards in flipped], True, 1)
        self.assertEqual([shape['r'] for shape in recalculated], [6, 6])

    def test_crossing_source_and_overlapping_result_are_rejected(self):
        points = [(0, 0), (6, 6), (0, 6), (6, 0)]
        source = [line(first, last) for first, last in zip(points, points[1:])]
        with self.assertRaisesRegex(ChainOffsetError, '轮廓有交叉'):
            offset_result(source, 0, -1)
        points = [(0, 0), (10, 0), (10, 8), (1, 8), (1, 3), (8, 3)]
        source = [line(first, last) for first, last in zip(points, points[1:])]
        self.assertEqual(len(offset_result(source, 0, 1)), 5)
        with self.assertRaisesRegex(ChainOffsetError, '等距后轮廓有交叉'):
            offset_result(source, 0, 2.2)


class ChainOffsetEditorTests(unittest.TestCase):
    def test_hover_option_and_mouse_commit_create_one_static_copy_of_each_segment(self):
        editor = SketchEditor(shapes=rectangle())
        editor.set_tool('offset')
        editor.move((8, 0), 0.03)
        self.assertEqual(sum(state == 1 for _, _, state in editor.drawing()[0]), 4)
        click(editor, (8, 0))
        self.assertEqual(set(editor.selection), set(range(4)))
        editor.toggle_offset_chain()
        self.assertEqual(editor.selection, [0])
        editor.toggle_offset_chain()
        self.assertEqual(set(editor.selection), set(range(4)))
        editor.key('delete')
        self.assertEqual(len(editor.shapes), 4)
        editor.link_copies = False
        editor.move((8, -2), 0.03)
        self.assertEqual(sum(state == 3 for _, _, state in editor.drawing()[0]), 4)
        click(editor, (8, -2))
        self.assertEqual(editor.selection, [4, 5, 6, 7])
        self.assertTrue(all('entity_id' not in shape and 'derived' not in shape for shape in editor.shapes))
        self.assertEqual(editor.shapes[4]['y1'], -2)

    def test_branch_refuses_to_guess_and_one_segment_can_still_offset(self):
        editor = SketchEditor(shapes=rectangle() + [line((0, 0), (-5, -3))])
        editor.set_tool('offset')
        click(editor, (8, 0))
        self.assertIsNone(editor.draft)
        self.assertIn('分叉', editor.message)
        editor.toggle_offset_chain()
        click(editor, (8, 0))
        self.assertEqual(editor.selection, [0])
        editor.set_field('offset_distance', 2)
        editor.key('enter')
        self.assertEqual(len(editor.shapes), 6)
        self.assertEqual(editor.shapes[-1]['derived']['kind'], 'offset')

    def test_offset_updates_after_connected_source_edit_and_drives_a_follower(self):
        shapes = [line((0, 0), (10, 0)), line((10, 0), (10, 8)), {'type': 'point', 'x': 8, 'y': 2}]
        constraints = [{'kind': 'horizontal', 'shapes': [0], 'types': ['line']},
                       {'kind': 'vertical', 'shapes': [1], 'types': ['line']},
                       {'kind': 'coincident', 'shapes': [0, 1], 'types': ['line', 'line'], 'points': [('end', 1), ('end', 0)]}]
        editor = SketchEditor(shapes=shapes, constraints=constraints)
        copies = linked_copy(editor, 0, 2)
        self.assertEqual(len(copies), 2)
        follower = {'kind': 'coincident', 'shapes': [3, 2], 'types': ['line', 'point'], 'points': [('end', 1), ('end', 0)]}
        editor = SketchEditor(shapes=editor.shapes, constraints=constraints + [follower])
        self.assertEqual(editor.definition().freedom, 4)
        identities = [shape['entity_id'] for shape in editor.shapes[3:]]
        editor.selected = 0
        editor.set_field('x2', 14)
        self.assertAlmostEqual(editor.shapes[0]['x2'], 14)
        self.assertAlmostEqual(editor.shapes[1]['x1'], 14)
        self.assertAlmostEqual(editor.shapes[3]['x2'], 12)
        self.assertAlmostEqual(editor.shapes[2]['x'], 12)
        editor.selected = 4
        editor.set_field('offset_distance', -1)
        self.assertEqual([shape['derived']['distance'] for shape in editor.shapes[3:]], [-1, -1])
        self.assertAlmostEqual(editor.shapes[2]['x'], 15)
        self.assertAlmostEqual(editor.shapes[2]['y'], -1)
        self.assertEqual([shape['entity_id'] for shape in editor.shapes[3:]], identities)

    def test_invalid_distance_and_broken_source_keep_last_result_until_reselection(self):
        editor = SketchEditor(shapes=rectangle())
        results = linked_copy(editor, 0, -2)
        self.assertEqual(len(results), 4)
        self.assertEqual(editor.properties()['params'][0]['value'], -2)
        snapshot = editor.snapshot()
        editor.set_field('offset_distance', -7)
        self.assertIn('缩没了', editor.message)
        self.assertEqual(editor.snapshot(), snapshot)
        editor.selected = 0
        editor.key('delete')
        self.assertEqual(editor.shapes[3:], results)
        self.assertEqual([editor.derivation_issue(shape) for shape in results], [LOST_SOURCE] * 4)
        editor.shapes.append(line((20, 0), (0, 0)))
        editor.selected = 5
        editor.start_derived_pick('source')
        click(editor, (8, 0))
        self.assertEqual(editor.tool, 'select')
        self.assertTrue(all(not editor.derivation_issue(shape) for shape in editor.shapes[3:7]))
        self.assertEqual([shape['entity_id'] for shape in editor.shapes[3:7]], [shape['entity_id'] for shape in results])
        self.assertTrue(all(shape['derived']['source'] == old['derived']['source'] for shape, old in zip(editor.shapes[4:7], results[1:])))
        self.assertEqual(editor.shapes[3]['derived']['source'], editor.shapes[-1]['entity_id'])
        editor.unlink_derived()
        self.assertTrue(all('derived' not in shape for shape in editor.shapes))
        editor.restore(snapshot)
        editor.selected = 6
        editor.key('delete')
        self.assertEqual(editor.shapes, snapshot[0][:4])

    def test_missing_projection_malformed_or_circular_group_fails_as_a_unit(self):
        editor = SketchEditor(shapes=[line((0, 0), (10, 0), projection_ref='projected'), line((10, 0), (10, 8))])
        first, second = linked_copy(editor, 0, 2)
        mirror = line((0, 0), (10, 0), entity_id='following', derived={'kind': 'offset', 'source': second['entity_id'], 'distance': 1})
        shapes = editor.shapes + [mirror]
        draft = list(shapes)
        _, issues = prepare(draft, broken_projections=('projected',))
        self.assertEqual(issues, {2: LOST_INPUT, 3: LOST_INPUT, 4: LOST_INPUT})
        self.assertEqual(draft, shapes)
        draft = [*shapes[:3], dict(second, derived=dict(second['derived'], segment=0)), mirror]
        _, issues = prepare(draft)
        self.assertEqual(issues, {2: BAD_LINK, 3: BAD_LINK, 4: LOST_INPUT})
        draft = [*shapes[:3], dict(second, derived=dict(second['derived'], source=first['entity_id'])), mirror]
        _, issues = prepare(draft)
        self.assertEqual(issues, {2: CYCLE, 3: CYCLE, 4: CYCLE})
