import math
import unittest

from genform import sketchgeom as geom
from genform.session import Session
from genform.sketcher import SketchEditor
from genform.sketchgeo.intersections import crossing_parameters
from genform.sketchgeo.parameters import point_at, window


def line(start, end, **metadata):
    return dict(type='line', x1=start[0], y1=start[1], x2=end[0], y2=end[1], **metadata)


class CurveEditingTests(unittest.TestCase):
    def assert_join(self, first, last):
        self.assertLess(geom.dist(first, last), geom.JOIN / 100)

    def assert_window(self, actual, original, low, high):
        for index in range(13):
            fraction = index / 12
            self.assert_join(point_at(actual, fraction), point_at(original, low + (high - low) * fraction))

    def test_trim_rotated_ellipse_keeps_exact_half_and_extrudes_on_yz(self):
        for rx, ry in ((16, 7), (7, 16)):
            with self.subTest(rx=rx, ry=ry):
                shape = dict(type='ellipse', cx=6, cy=-2, rx=rx, ry=ry, angle=28, entity_id='rim')
                ellipse = geom.prims(shape)[0]
                first = 37 / 360
                start, end = point_at(ellipse, first), point_at(ellipse, first + 0.5)
                reference = dict(type='point', x=6 + rx, y=-2)
                dimension = dict(a=0, b=2, ta='ellipse', tb='point', pa='c', mode='h', place=[18, 8], target=rx)
                editor = SketchEditor(shapes=[shape, line(end, start), reference], dims=[dimension])
                original = editor.snapshot()
                editor.set_tool('trim')
                pick = point_at(ellipse, first + 0.75)
                editor.move(pick, 0.02)
                self.assert_window(geom.prims(editor.preview())[0], ellipse, first + 0.5, first + 1)
                self.assertEqual(editor.snapshot(), original)
                editor.press(pick, 0.02)
                editor.release(pick, 0.02)
                arc = editor.shapes[0]
                self.assertEqual(arc['entity_id'], 'rim')
                self.assertEqual(editor.dims, original[1])
                self.assertFalse(geom.is_closed(arc))
                self.assert_window(geom.prims(arc)[0], ellipse, first, first + 0.5)
                self.assertEqual(len(geom.loops(editor.shapes)[0]), 1)
                session = Session()
                try:
                    replies = []
                    session.execute('sketch', dict(editor.params(), plane='YZ'), replies.append)
                    session.execute('extrude', {'distance': 2}, replies.append)
                    self.assertTrue(all(reply['ok'] for reply in replies), replies)
                    self.assertAlmostEqual(session.model['props']['volume'], math.pi * rx * ry, places=5)
                finally:
                    session.close()

    def test_closed_spline_trim_can_cross_its_old_seam(self):
        shape = dict(type='spline', closed=True, points=[[-10, -10], [10, -10], [10, 10], [-10, 10]])
        parts = geom.prims(shape)
        cutter = line(point_at(parts[0], 0.5), point_at(parts[2], 0.5))
        kept = geom.trim([shape, cutter], 0, point_at(parts[1], 0.5))
        self.assertFalse(geom.is_closed(kept[0]))
        span = geom.prims(kept[0])
        self.assertEqual(len(span), 3)
        self.assert_window(span[0], parts[2], 0.5, 1)
        self.assertEqual(span[1], parts[3])
        self.assert_window(span[2], parts[0], 0, 0.5)
        self.assertEqual(len(geom.loops(kept)[0]), 1)

    def test_spline_trim_splits_without_refitting_or_losing_construction(self):
        shape = dict(type='spline', points=[[-18, -2], [-4, 9], [8, 6], [20, -3]], construction=True)
        parts = geom.prims(shape)
        before = point_at(parts[0], 0.43)[0]
        after = point_at(parts[2], 0.61)[0]
        kept = geom.trim([shape, line((before, -25), (before, 25)), line((after, -25), (after, 25))],
                         0, point_at(parts[1], 0.6))[:2]
        self.assertTrue(all(item['construction'] for item in kept))
        self.assert_window(geom.prims(kept[0])[0], parts[0], 0, 0.43)
        self.assert_window(geom.prims(kept[1])[0], parts[2], 0.61, 1)

    def test_spline_tangent_intersection_without_a_polyline_crossing(self):
        shape = dict(type='spline', points=[[-5, 4], [0, -4], [5, 4]], style=True)
        prim = geom.prims(shape)[0]
        cutter = line((-6, 0), (6, 0))
        hits = geom.intersections(prim, geom.prims(cutter)[0])
        self.assertEqual(hits, [(0.0, 0.0)])
        arc = geom.trim([shape, cutter], 0, point_at(prim, 0.25))[0]
        self.assertTrue(arc['style'])
        self.assert_window(geom.prims(arc)[0], prim, 0.5, 1)

    def test_conic_crossings_and_spline_pairs_agree_to_join_tolerance(self):
        oval = ('ellipse', (0, 0), 10, 6, 0)
        shifted = ('ellipse', (4, 0), 10, 6, 0)
        crossing = ('bezier', (-12, -3), (-4, 2), (4, -2), (12, 3))
        other = ('bezier', (-6, 12), (2, 6), (-2, -6), (6, -12))
        for first, last, expected in ((oval, shifted, 2), (oval, crossing, 2), (crossing, other, 1)):
            with self.subTest(first=first[0], last=last[0]):
                hits = crossing_parameters(first, last)
                self.assertEqual(len(hits), expected)
                for before, after in hits:
                    self.assert_join(point_at(first, before), point_at(last, after))
        for spot in geom.intersections(oval, shifted):
            self.assertAlmostEqual(spot[0], 2.0, places=9)
            self.assertAlmostEqual(abs(spot[1]), 6 * math.sqrt(0.96), places=9)
        self.assertFalse(geom.intersections(oval, oval))
        self.assertFalse(geom.intersections(crossing, ('bezier', *crossing[:0:-1])))

    def test_spline_touches_without_false_cuts_on_nearby_or_overlapping_spans(self):
        first = ('bezier', (-10, 10), (0, -10), (10, 10))
        contact = ('bezier', (-8, 9), (0, -9), (8, 9))
        near = ('bezier', *((px, py + 1e-6) for px, py in contact[1:]))
        for angle in (0.0, 0.71):
            cosine, sine = math.cos(angle), math.sin(angle)

            def place(prim):
                return ('bezier', *((38 + px * cosine - py * sine, -21 + px * sine + py * cosine) for px, py in prim[1:]))

            with self.subTest(angle=angle):
                tangent = geom.intersections(place(first), place(contact))
                self.assertEqual(len(tangent), 1)
                self.assertLess(geom.dist(tangent[0], (38, -21)), geom.JOIN)
                self.assertFalse(geom.intersections(place(first), place(near)))
                self.assertFalse(geom.intersections(place(first), place(window(first, 0.2, 0.8))))

    def test_ellipse_extend_in_both_directions_stops_at_first_boundary(self):
        shape = dict(type='ellipse', rx=10, ry=7, a0=30, a1=115, entity_id='rim')
        start, end = geom.ends(shape)
        cuts = [line((xpos, -10), (xpos, 10)) for xpos in (-9, 9, end[0], -7)]
        forward = geom.extend([shape, *cuts], 0, end)[0]
        backward = geom.extend([shape, *cuts], 0, start)[0]
        self.assertAlmostEqual(forward['a1'], math.degrees(math.acos(-0.7)))
        self.assertAlmostEqual(backward['a0'], math.degrees(math.acos(0.9)))
        self.assertEqual((forward['a0'], backward['a1'], forward['entity_id']), (30, 115, 'rim'))
        mirrored = geom.mirrored(forward, (0, 0), (1, 0))
        self.assert_join(geom.ends(mirrored)[0], (geom.ends(forward)[1][0], -geom.ends(forward)[1][1]))

    def test_spline_extend_uses_the_end_tangent_and_skips_current_endpoint(self):
        spline = dict(type='spline', points=[[0, 0], [7, 4], [13, 0]], entity_id='curve')
        cutters = [line((xpos, -10), (xpos, 10)) for xpos in (13, 20, 16, -4)]
        for where, expected, tip in (((12.9, 0), (16, -2), 1), ((0.1, 0), (-4, -16 / 7), 0)):
            with self.subTest(where=where):
                updated = geom.extend([spline, *cutters], 0, where)[0]
                self.assert_join(geom.ends(updated)[tip], expected)
                parts = geom.prims(updated)
                self.assertEqual(parts[:-1] if tip else parts[1:], geom.prims(spline))
                self.assertEqual(updated['entity_id'], 'curve')

    def test_incompatible_dimension_and_locked_curves_survive_trim(self):
        shape = dict(type='ellipse', cx=0, cy=0, rx=12, ry=7, a0=0, a1=180, entity_id='rim')
        cutters = [line((0, -8), (0, 8)), dict(type='point', x=12, y=0)]
        manual = dict(a=0, b=2, ta='ellipse', tb='point', pa='e0', mode='a', place=[14, 8], target=0)
        for arc, dims in ((dict(shape, fixed=True), ()), (dict(shape, projection_ref='old/left/right'), ()), (shape, (manual,))):
            with self.subTest(arc=arc):
                editor = SketchEditor(shapes=[arc, *cutters], dims=dims)
                snapshot = editor.snapshot()
                editor.set_tool('trim')
                editor.move((9.192533, 4.499513), 0.03)
                self.assertIsNone(editor.preview())
                editor.press((9.192533, 4.499513), 0.03)
                editor.release((9.192533, 4.499513), 0.03)
                self.assertTrue(editor.message)
                self.assertEqual(editor.snapshot(), snapshot)


class TrimStrokeTests(unittest.TestCase):
    def test_one_move_previews_every_crossing_and_commit_keeps_left_segments(self):
        heights = (-12, -4, 4, 12)
        source = [line((0, height), (20, height), entity_id=f'bar{index}') for index, height in enumerate(heights)]
        divider = line((12, -20), (12, 20), fixed=True)
        editor = SketchEditor(shapes=[*source, divider])
        editor.set_tool('trim')
        original = editor.snapshot()
        editor.press((18, -18), 0.05)
        editor.move((18, 18), 0.05)
        marks = [(start, end) for start, end, state in editor.drawing()[0] if state == 1]
        self.assertEqual(marks, [((12, height), (20, height)) for height in heights])
        self.assertEqual(editor.snapshot(), original)
        editor.release((18, 18), 0.05)
        self.assertEqual(editor.shapes, [*(dict(bar, x2=12.0) for bar in source), divider])
        self.assertIsNone(editor.preview())

    def test_release_segment_catches_ellipse_and_spline_without_pointer_samples(self):
        shape = dict(type='ellipse', cx=0, cy=0, rx=7, ry=4, entity_id='ellipse')
        spline = dict(type='spline', points=[[16, -5], [8, 0], [16, 5]], style=True, entity_id='spline')
        editor = SketchEditor(shapes=[shape, spline, line((0, -4), (0, 4)), line((11, 3), (18, 3))])
        editor.set_tool('trim')
        editor.press((4, 0), 0.05)
        editor.release((22, 0), 0.05)
        ellipse, kept = editor.shapes[:2]
        self.assertEqual((ellipse['a0'], ellipse['a1'], ellipse['entity_id']), (90, 270, 'ellipse'))
        self.assertEqual(kept['entity_id'], 'spline')
        self.assertLess(geom.dist(geom.ends(kept)[0], (13.44, 3)), 1e-8)
        self.assertEqual(geom.ends(kept)[1], (16, 5))

    def test_escape_cancels_all_previewed_cuts_and_keeps_tool(self):
        editor = SketchEditor(shapes=[line((0, height), (20, height)) for height in (2, 4, 6)])
        editor.set_tool('trim')
        before = editor.snapshot()
        editor.press((10, 0), 0.05)
        editor.move((10, 5), 0.05)
        self.assertIsNotNone(editor.preview())
        self.assertTrue(editor.key('escape'))
        self.assertIsNone(editor.preview())
        editor.release((10, 8), 0.05)
        self.assertEqual(editor.snapshot(), before)
        self.assertEqual(editor.tool, 'trim')

    def test_stroke_skips_fixed_and_dimensioned_edges_and_can_keep_cutting(self):
        lower = line((0, 2), (20, 2))
        fixed = line((0, 4), (20, 4), fixed=True)
        dimensioned = line((0, 6), (20, 6), entity_id='length')
        upper = line((0, 8), (20, 8))
        dimension = dict(a=2, b=None, ta='line', mode='a', single='len', place=[10, 12], target=20)
        editor = SketchEditor(shapes=[lower, fixed, dimensioned, upper], dims=[dimension])
        editor.set_tool('trim')
        editor.press((10, 0), 0.05)
        editor.release((10, 10), 0.05)
        self.assertEqual(editor.shapes, [fixed, dimensioned])
        self.assertEqual(editor.dims, [dict(dimension, a=1)])
        self.assertIn('固定', editor.message)

    def test_small_pointer_jitter_is_one_click(self):
        editor = SketchEditor(shapes=[line((0, 0), (10, 0)), line((5, -4), (5, 4))])
        editor.set_tool('trim')
        editor.press((8, 0), 0.05)
        editor.move((8.05, 0.02), 0.05)
        editor.release((8.1, 0.05), 0.05)
        self.assertEqual(editor.shapes[0], line((0, 0), (5, 0)))
