"""球面测地等距和极点检测。"""
import math

from OCP.Geom2dAdaptor import Geom2dAdaptor_Curve
from OCP.Geom2dInt import Geom2dInt_GInter
from OCP.gp import gp_Pnt2d, gp_Vec2d

from ..build import FeatureError
from .surface_curve_fit import fit_periodic_offset
from .surface_curve_geometry import OFFSET_FAILED, spline2d
from .surface_curve_patch import FacePatch, UV_TOL, _box, _shifts


SPHERE_POLE = '原曲线或等距曲线太靠近球面极点，请调整样条或等距距离'


def sphere_offset(patch: FacePatch, spots, distance):
    radius = patch.surface.Sphere().Radius()
    if radius <= UV_TOL or not abs(distance / radius) < math.pi:
        raise FeatureError(OFFSET_FAILED)
    angle = distance / radius
    sin_offset, cos_offset = math.sin(angle), math.cos(angle)
    source = spline2d(spots)
    point, tangent, second = gp_Pnt2d(), gp_Vec2d(), gp_Vec2d()

    def evaluate(parameter):
        source.D2(parameter, point, tangent, second)
        u, v = point.Coord()
        du, dv = tangent.Coord()
        ddu, ddv = second.Coord()
        sin_v, cos_v = math.sin(v), math.cos(v)
        if cos_v <= UV_TOL:
            raise FeatureError(SPHERE_POLE)
        east = cos_v * du
        speed = math.hypot(east, dv)
        if speed <= 1e-10:
            raise FeatureError(OFFSET_FAILED)
        right_east, right_north = dv / speed, -east / speed
        x = cos_offset * cos_v - sin_offset * right_north * sin_v
        y = sin_offset * right_east
        z = cos_offset * sin_v + sin_offset * right_north * cos_v
        horizontal = math.hypot(x, y)
        if horizontal <= UV_TOL:
            raise FeatureError(SPHERE_POLE)
        accel_east = cos_v * ddu - 2 * sin_v * du * dv
        accel_north = ddv + east * sin_v * du
        curvature = (accel_east * right_east + accel_north * right_north) / speed ** 2
        stretch = cos_offset - curvature * sin_offset
        if not stretch > 1e-9:
            if horizontal <= 2e-2 or cos_v <= abs(sin_offset) + 2e-2:
                raise FeatureError(SPHERE_POLE)
            raise FeatureError(OFFSET_FAILED)
        uv = (u + math.atan2(y, x), math.atan2(z, horizontal))
        velocity = (stretch * (x * east + y * sin_v * dv) / horizontal ** 2,
                    stretch * (dv * sin_v * z * x / horizontal ** 2 - east * z * y / horizontal ** 2 +
                               dv * cos_v * horizontal))
        return parameter, uv, velocity, min(cos_v, horizontal)

    tolerance = max(1e-12, min(1e-6, 1e-4 / radius))
    center = patch.low[0] + 0.5 * patch.span[0]
    curve = fit_periodic_offset(source, evaluate, tolerance,
                                (center, source.Value(source.FirstParameter()).Y()),
                                (math.tau, 0.0), SPHERE_POLE)
    adaptor = Geom2dAdaptor_Curve(curve)
    crossings = Geom2dInt_GInter(adaptor, UV_TOL, UV_TOL)
    if not crossings.IsDone() or not crossings.IsEmpty():
        raise FeatureError(OFFSET_FAILED)
    low, _, high, _ = _box(curve)
    if patch.periods[0] and high - low >= math.tau - UV_TOL:
        for shift in _shifts(low, high, low, high, math.tau):
            if abs(shift) <= UV_TOL:
                continue
            copy = curve.Translated(gp_Vec2d(shift, 0.0))
            crossings = Geom2dInt_GInter(adaptor, Geom2dAdaptor_Curve(copy), UV_TOL, UV_TOL)
            if not crossings.IsDone() or not crossings.IsEmpty():
                raise FeatureError(OFFSET_FAILED)
    return curve
