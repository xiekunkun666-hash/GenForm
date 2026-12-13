import unittest
from dataclasses import replace

import numpy as np

from genform import features, planes
from genform.session import Session
from genform.sketch.spatial import Path, SpatialSketch


class SpatialSketchTest(unittest.TestCase):
    def test_work_planes_follow_the_last_point_or_point_being_moved(self):
        editor = SpatialSketch({'points': [[2, 3, 4], [10, 20, 30]]})
        ray = np.array([100, 100, 100]), np.array([-1.0, -0.8, -0.6])
        for plane, axis in (('XY', 2), ('YZ', 0), ('XZ', 1)):
            editor.plane = plane
            added = editor.on_plane(*ray)
            moved = editor.on_plane(*ray, index=0)
            self.assertEqual(added[axis], editor.path.points[-1][axis])
            self.assertEqual(moved[axis], editor.path.points[0][axis])
            aligned = editor.on_plane(*ray, index=0, align=True)
            self.assertEqual(sum(value == anchor for value, anchor in zip(aligned, editor.path.points[0])), 2)
        self.assertIsNone(editor.on_plane(np.zeros(3), np.array([1.0, 0.001, 0.0])))
        self.assertIsNone(editor.on_plane(np.full(3, 100.0), np.array([0.0, 1.0, 0.0])))

    def test_draft_history_restores_points_and_settings_together(self):
        editor = SpatialSketch()
        self.assertTrue(editor.put((0, 0, 0)))
        self.assertFalse(editor.put((0, 0, 0)))
        self.assertTrue(editor.put((0, 0, 10)))
        self.assertTrue(editor.put((10, 0, 10)))
        self.assertTrue(editor.change(replace(editor.path, kind='spline', closed=True)))
        loop = editor.path
        self.assertFalse(editor.put((0, 0, 0)))
        self.assertFalse(loop.problem())
        self.assertTrue(editor.put((10, 5, 10), 2))
        self.assertTrue(editor.delete_selected())
        self.assertTrue(editor.path.problem())
        for _ in range(2):
            self.assertTrue(editor.step(False))
        self.assertEqual(editor.path, loop)
        self.assertTrue(editor.step(False))
        self.assertEqual((editor.path.kind, editor.path.closed), ('line', False))
        self.assertTrue(editor.step(True))
        self.assertEqual(editor.path, loop)
        self.assertTrue(editor.change(replace(editor.path, closed=False)))
        self.assertFalse(editor.step(True))

    def test_a_tilted_reference_plane_starts_on_its_origin_then_follows_the_points(self):
        server_frame = features.plane_at((7, 20, 50), (0, -1, 1))
        base, across, up, normal = planes.frame(server_frame)
        editor = SpatialSketch(reference=server_frame)
        target = base + across * 20 + up * 5
        np.testing.assert_allclose(editor.on_plane(target + normal * 100, -normal), target)
        np.testing.assert_allclose(editor.on_plane(target + normal * 100, -normal, align=True), base + across * 20)
        fixed = base + normal * 8
        editor.put(tuple(fixed))
        placed = editor.on_plane(target + normal * 100, -normal)
        np.testing.assert_allclose(placed, target + normal * 8)
        self.assertAlmostEqual(float((np.asarray(placed) - fixed) @ normal), 0.0, places=12)

    def test_pasted_coordinates_preserve_precision_and_reject_invalid_input(self):
        editor = SpatialSketch()
        self.assertTrue(editor.set_coordinates('0,0,0;\n12.345678912345678,0,15\n10，4，15'))
        path = editor.path
        self.assertEqual(path.points[1][0], 12.345678912345678)
        self.assertFalse(editor.set_coordinates(editor.coordinates))
        for text in ('0,0\n1,0,0', 'nan,0,0', '0,inf,0'):
            self.assertFalse(editor.set_coordinates(text))
            self.assertEqual(editor.coordinates, text)
            self.assertTrue(editor.coordinate_error)
            self.assertFalse(editor.put((1, 1, 1)))
            self.assertFalse(editor.step(False))
            self.assertFalse(editor.coordinate_error)
            self.assertEqual(editor.path, path)
        self.assertTrue(Path(((0, 0, 0), (0, 0, 1), (0, 0, 0)), closed=True).problem())

    def test_exact_spline_preview_matches_the_saved_feature(self):
        params = {'kind': 'spline', 'closed': True, 'points': [[0, 0, 0], [0, 0, 24], [24, 0, 24], [24, 24, 24]]}
        session = Session()
        before = session.document.revision
        preview, replies = [], []
        session.query('sketch3d_preview', params, lambda lines, error: preview.append((lines, error)))
        self.assertIsNone(preview[0][1], preview[0][1])
        self.assertEqual(session.document.revision, before)
        self.assertFalse(session.document.can_undo())
        session.execute('sketch3d', params, replies.append)
        self.assertTrue(replies[0]['ok'], replies[0])
        drawn = session.model['sketches'][replies[0]['id']]
        self.assertGreater(len(drawn), 10)
        np.testing.assert_array_equal(drawn, preview[0][0])
        np.testing.assert_allclose(drawn[0, 0], drawn[-1, 1], atol=1e-7)


if __name__ == '__main__':
    unittest.main()
