"""曲面样条和可展开曲面的毫米等距。"""
import math
import unittest

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.gp import gp_Pnt, gp_Pnt2d, gp_Vec, gp_Vec2d
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp_Explorer

from genform.kernel.model.rebuild import _rebuild
from genform.kernel.occ_compat import _as_edge
from genform.kernel.ops.surface_curves import (FacePatch, FeatureError, SPHERE_POLE, _sphere_offset,
                                               curve_surface_offset)
from genform.session import Session


class ConeOffsetTests(unittest.TestCase):
    def setUp(self):
        self.session = Session()
        sketch = self.execute('sketch', plane='XZ', shapes=[
            {'type': 'line', 'x1': 0, 'y1': 0, 'x2': 10, 'y2': 0},
            {'type': 'line', 'x1': 10, 'y1': 0, 'x2': 0, 'y2': 30},
            {'type': 'line', 'x1': 0, 'y1': 30, 'x2': 0, 'y2': 0},
        ])
        self.execute('revolve', sketch=sketch, axis='SY', angle=360)
        face = next(face for face in self.session.model['faces'] if face['type'] == 'cone')
        reference = {'point': face['center'], 'area': face['area'], 'type': face['type'],
                     'owner': face.get('feature'), 'index': face['id']}
        self.source = self.execute('curve_surface', faces=[reference],
                                   points=[[0.05, 0.15], [0.20, 0.32], [0.4, 0.48]])

    def tearDown(self):
        self.session.close()

    def execute(self, name, **params):
        replies = []
        self.session.execute(name, params, replies.append)
        self.assertTrue(replies[0]['ok'], (name, replies[0]))
        return replies[0].get('id')

    def query_offset(self, distance, reverse=False):
        replies = []
        self.session.query('surface_curve_offset_preview',
                           {'params': {'path': self.source, 'distance': distance, 'reverse': reverse}},
                           lambda result, error: replies.append((result, error)))
        return replies[0]

    @staticmethod
    def _curve2d(wire, face):
        edge = _as_edge(TopExp_Explorer(wire, TopAbs_EDGE).Current())
        return BRepAdaptor_Curve2d(edge, face)

    @staticmethod
    def _develop(curve, cone, count=700):
        sine = math.sin(cone.SemiAngle())
        scale = abs(sine)
        parameters = np.linspace(curve.FirstParameter(), curve.LastParameter(), count)
        uv = np.asarray([curve.Value(float(parameter)).Coord() for parameter in parameters])
        radius = cone.RefRadius() + uv[:, 1] * sine
        slant = radius / scale
        angle = uv[:, 0] * scale
        return np.column_stack((slant * np.cos(angle), slant * np.sin(angle)))

    @staticmethod
    def _gaps(points, curve):
        starts = curve[:-1]
        directions = curve[1:] - starts
        lengths = np.einsum('ij,ij->i', directions, directions)
        gaps = []
        for point in points:
            fraction = np.clip(np.einsum('ij,ij->i', point - starts, directions) / lengths, 0.0, 1.0)
            nearest = starts + fraction[:, None] * directions
            gaps.append(np.linalg.norm(point - nearest, axis=1).min())
        return np.asarray(gaps)

    def test_cone_offsets_keep_millimetre_spacing_and_report_trim_errors(self):
        features = self.session.document.features
        body, context, status = _rebuild(features, None)
        self.assertEqual(status[self.source], 'ok')
        face, _ = context.surface_paths[self.source]
        cone = BRepAdaptor_Surface(face).Cone()
        source_curve = self._curve2d(context.curves[self.source], face)
        source_flat = self._develop(source_curve, cone)
        previews = []

        for reverse in (False, True):
            result, error = self.query_offset(2.0, reverse)
            self.assertIsNone(error)
            self.assertGreater(len(result['lines']), 10)
            offset = curve_surface_offset(body, {'path': self.source, 'distance': 2.0, 'reverse': reverse},
                                          context, f'offset-{reverse}')
            flat = self._develop(self._curve2d(offset, face), cone)
            np.testing.assert_allclose(self._gaps(flat, source_flat), 2.0, atol=2e-3)
            previews.append(flat)

            identifier = self.execute('curve_surface_offset', path=self.source, distance=2.0, reverse=reverse)
            self.assertEqual(self.session.model['status'][identifier], 'ok')
            np.testing.assert_allclose(self.session.model['sketches'][identifier], result['lines'], atol=1e-5)

        np.testing.assert_allclose(self._gaps(previews[0], previews[1]), 4.0, atol=2e-3)
        result, error = self.query_offset(25.0)
        self.assertIsNone(result)
        self.assertIn('超出了', error)


class SphereOffsetTests(unittest.TestCase):
    def setUp(self):
        self.session = Session()
        sketch = self.execute('sketch', plane='XZ', shapes=[
            {'type': 'arc', 'cx': 0, 'cy': 0, 'r': 10, 'a0': -90, 'a1': 90},
            {'type': 'line', 'x1': 0, 'y1': 10, 'x2': 0, 'y2': -10},
        ])
        self.execute('revolve', sketch=sketch, axis='SY', angle=360)
        face = next(face for face in self.session.model['faces'] if face['type'] == 'sphere')
        reference = {'point': face['center'], 'area': face['area'], 'type': face['type'],
                     'owner': face.get('feature'), 'index': face['id']}
        self.face_reference = reference
        self.source = self.execute('curve_surface', faces=[reference],
                                   points=[[0.05, 0.54], [0.20, 0.58], [0.40, 0.62]])

    def tearDown(self):
        self.session.close()

    def execute(self, name, **params):
        replies = []
        self.session.execute(name, params, replies.append)
        self.assertTrue(replies[0]['ok'], (name, replies[0]))
        return replies[0].get('id')

    def query_offset(self, distance, reverse=False):
        replies = []
        self.session.query('surface_curve_offset_preview',
                           {'params': {'path': self.source, 'distance': distance, 'reverse': reverse}},
                           lambda result, error: replies.append((result, error)))
        return replies[0]

    def test_sphere_offsets_preserve_geodesic_spacing_tangency_and_feature_preview(self):
        body, context, status = _rebuild(self.session.document.features, None)
        self.assertEqual(status[self.source], 'ok')
        face, _ = context.surface_paths[self.source]
        surface = BRepAdaptor_Surface(face)
        radius = surface.Sphere().Radius()
        source_curve = ConeOffsetTests._curve2d(context.curves[self.source], face)

        for reverse in (False, True):
            result, error = self.query_offset(2.0, reverse)
            self.assertIsNone(error)
            self.assertGreater(len(result['lines']), 10)
            wire = curve_surface_offset(body, {'path': self.source, 'distance': 2.0, 'reverse': reverse},
                                        context, f'sphere-offset-{reverse}')
            offset_curve = ConeOffsetTests._curve2d(wire, face)
            for parameter in np.linspace(source_curve.FirstParameter(), source_curve.LastParameter(), 31):
                source_uv = source_curve.Value(float(parameter))
                offset_uv = offset_curve.Value(float(parameter))
                source_point = gp_Pnt()
                offset_point = gp_Pnt()
                du, dv = gp_Vec(), gp_Vec()
                surface.D1(source_uv.X(), source_uv.Y(), source_point, du, dv)
                source_derivative, source_tangent = gp_Pnt2d(), gp_Vec2d()
                source_curve.D1(float(parameter), source_derivative, source_tangent)
                offset_point = surface.Value(offset_uv.X(), offset_uv.Y())
                first = np.asarray(source_point.Coord())
                second = np.asarray(offset_point.Coord())
                tangent = np.asarray(du.Coord()) * source_tangent.X() + np.asarray(dv.Coord()) * source_tangent.Y()
                unit_first, unit_second = first / radius, second / radius
                angle = math.atan2(np.linalg.norm(np.cross(unit_first, unit_second)),
                                   float(np.dot(unit_first, unit_second)))
                self.assertAlmostEqual(radius * angle, 2.0, delta=2e-5)
                self.assertAlmostEqual(float(np.dot(second - first, tangent)), 0.0, delta=2e-4)

            identifier = self.execute('curve_surface_offset', path=self.source, distance=2.0, reverse=reverse)
            self.assertEqual(self.session.model['status'][identifier], 'ok')
            np.testing.assert_allclose(self.session.model['sketches'][identifier], result['lines'], atol=1e-5)

        result, error = self.query_offset(40.0)
        self.assertIsNone(result)
        self.assertIn('无法生成', error)

    def test_sphere_offset_rejects_curve_at_degenerate_pole(self):
        _, context, _ = _rebuild(self.session.document.features, None)
        face, _ = context.surface_paths[self.source]
        patch = FacePatch(face)
        with self.assertRaisesRegex(FeatureError, SPHERE_POLE):
            _sphere_offset(patch, [(0.1, math.pi / 2), (0.2, math.pi / 2 - 0.05)], 1.0)

    def test_sphere_offsets_cross_the_periodic_seam(self):
        self.source = self.execute('curve_surface', faces=[self.face_reference], wrap=True,
                                   points=[[0.94, 0.54], [0.01, 0.58], [0.08, 0.62]])
        for reverse in (False, True):
            result, error = self.query_offset(1.0, reverse)
            self.assertIsNone(error)
            self.assertGreater(len(result['lines']), 10)

    def test_sphere_offset_reports_a_pole_crossing(self):
        self.source = self.execute('curve_surface', faces=[self.face_reference],
                                   points=[[0.05, 0.99], [0.20, 0.99], [0.40, 0.99]])
        result, error = self.query_offset(2.0, reverse=True)
        self.assertIsNone(result)
        self.assertIn(SPHERE_POLE, error)


class TorusOffsetTests(unittest.TestCase):
    def setUp(self):
        self.session = Session()
        sketch = self.execute('sketch', plane='XZ', shapes=[{'type': 'circle', 'cx': 14, 'cy': 0, 'r': 4}])
        self.execute('revolve', sketch=sketch, axis='SY', angle=360)
        self.face_reference = self.face_reference_of('torus')
        self.source = self.execute('curve_surface', faces=[self.face_reference],
                                   points=[[0.1, 0.0], [0.3, 0.0], [0.5, 0.0]])

    def tearDown(self):
        self.session.close()

    def execute(self, name, **params):
        replies = []
        self.session.execute(name, params, replies.append)
        self.assertTrue(replies[0]['ok'], (name, replies[0]))
        return replies[0].get('id')

    def face_reference_of(self, kind):
        face = next(face for face in self.session.model['faces'] if face['type'] == kind)
        return {'point': face['center'], 'area': face['area'], 'type': face['type'],
                'owner': face.get('feature'), 'index': face['id']}

    def query_offset(self, distance, reverse=False):
        replies = []
        self.session.query('surface_curve_offset_preview',
                           {'params': {'path': self.source, 'distance': distance, 'reverse': reverse}},
                           lambda result, error: replies.append((result, error)))
        return replies[0]

    def test_torus_offsets_preserve_exact_meridian_distance_in_both_directions(self):
        body, context, status = _rebuild(self.session.document.features, None)
        self.assertEqual(status[self.source], 'ok')
        face, _ = context.surface_paths[self.source]
        patch = FacePatch(face)
        major, minor = patch.surface.Torus().MajorRadius(), patch.surface.Torus().MinorRadius()
        self.assertAlmostEqual(major, 14.0)
        self.assertAlmostEqual(minor, 4.0)
        source = ConeOffsetTests._curve2d(context.curves[self.source], face)

        for reverse in (False, True):
            distance = 2.0
            preview, error = self.query_offset(distance, reverse)
            self.assertIsNone(error)
            self.assertGreater(len(preview['lines']), 10)
            wire = curve_surface_offset(body, {'path': self.source, 'distance': distance, 'reverse': reverse},
                                        context, f'torus-offset-{reverse}')
            offset = ConeOffsetTests._curve2d(wire, face)
            direction = 1.0 if reverse else -1.0
            for parameter in np.linspace(source.FirstParameter(), source.LastParameter(), 19):
                source_uv = source.Value(float(parameter))
                offset_uv = offset.Value(float(parameter))
                self.assertAlmostEqual(offset_uv.X(), source_uv.X(), delta=2e-7)
                self.assertAlmostEqual(minor * (offset_uv.Y() - source_uv.Y()), direction * distance,
                                       delta=2e-5)
            identifier = self.execute('curve_surface_offset', path=self.source, distance=distance, reverse=reverse)
            self.assertEqual(self.session.model['status'][identifier], 'ok')
            np.testing.assert_allclose(self.session.model['sketches'][identifier], preview['lines'], atol=1e-5)

    def test_torus_offsets_cross_both_independent_periodic_seams(self):
        for points in (
                [[0.94, 0.42], [0.99, 0.48], [0.06, 0.54]],
                [[0.42, 0.94], [0.48, 0.99], [0.54, 0.06]]):
            self.source = self.execute('curve_surface', faces=[self.face_reference], points=points, wrap=True)
            for reverse in (False, True):
                preview, error = self.query_offset(0.75, reverse)
                self.assertIsNone(error, (points, error))
                self.assertGreater(len(preview['lines']), 10)
                offset = self.execute('curve_surface_offset', path=self.source, distance=0.75, reverse=reverse)
                self.assertEqual(self.session.model['status'][offset], 'ok')
                np.testing.assert_allclose(self.session.model['sketches'][offset], preview['lines'], atol=1e-5)

    def test_partial_torus_offsets_are_checked_against_face_trim(self):
        self.execute('new_document')
        sketch = self.execute('sketch', plane='XZ', shapes=[{'type': 'circle', 'cx': 14, 'cy': 0, 'r': 4}])
        self.execute('revolve', sketch=sketch, axis='SY', angle=125)
        self.face_reference = self.face_reference_of('torus')
        self.source = self.execute('curve_surface', faces=[self.face_reference],
                                   points=[[0.28, 0.42], [0.46, 0.49], [0.64, 0.57]])
        preview, error = self.query_offset(0.4)
        self.assertIsNone(error)
        self.assertGreater(len(preview['lines']), 10)
        offset = self.execute('curve_surface_offset', path=self.source, distance=0.4)
        self.assertEqual(self.session.model['status'][offset], 'ok')
        result, error = self.query_offset(30.0)
        self.assertIsNone(result)
        self.assertIn('超出了', error)


if __name__ == '__main__':
    unittest.main()
