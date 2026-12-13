"""曲面样条的二维构造、等距和三维展开采样。"""
import math

from OCP.Geom2d import Geom2d_BSplineCurve, Geom2d_Line, Geom2d_OffsetCurve, Geom2d_TrimmedCurve
from OCP.Geom2dAPI import Geom2dAPI_Interpolate
from OCP.Geom2dAdaptor import Geom2dAdaptor_Curve
from OCP.Geom2dConvert import Geom2dConvert_ApproxCurve
from OCP.Geom2dInt import Geom2dInt_GInter
from OCP.GeomAbs import GeomAbs_C1
from OCP.collections import HArray1_gp_Pnt2d
from OCP.gp import gp_Dir2d, gp_Pnt2d, gp_Vec2d

from ..build import FeatureError
from .surface_curve_patch import POINT_LIMIT, UV_TOL


OFFSET_FAILED = '这个距离无法生成光顺的等距曲线，请调整距离或反向'


def spline2d(spots):
    if len(spots) < 2:
        raise FeatureError('面上的样条至少要 2 个点')
    points = [gp_Pnt2d(*spot) for spot in spots]
    if any(start.Distance(end) < 1e-9 for start, end in zip(points, points[1:])):
        raise FeatureError('相邻的两个点重合了')
    if len(points) == 2:
        first, second = points
        return Geom2d_TrimmedCurve(Geom2d_Line(first, gp_Dir2d(second.X() - first.X(), second.Y() - first.Y())),
                                   0.0, first.Distance(second))
    array = HArray1_gp_Pnt2d(1, len(points))
    for index, point in enumerate(points, 1):
        array.SetValue(index, point)
    maker = Geom2dAPI_Interpolate(array, False, 1e-9)
    maker.Perform()
    if not maker.IsDone():
        raise FeatureError('这些点连不成光顺的曲线')
    return maker.Curve()


def _scale_u(curve, factor):
    if factor != 1.0:
        for index in range(1, curve.NbPoles() + 1):
            pole = curve.Pole(index)
            curve.SetPole(index, gp_Pnt2d(pole.X() * factor, pole.Y()))
    return curve


def offset_2d(spots, radius, distance):
    curve = spline2d(spots)
    if len(spots) == 2:
        first, second = spots
        along_u = (second[0] - first[0]) * radius
        along_v = second[1] - first[1]
        length = math.hypot(along_u, along_v)
        shift = gp_Vec2d(distance * along_v / (length * radius), -distance * along_u / length)
        return curve.Translated(shift)
    try:
        metric = _scale_u(curve, radius)
        offset = Geom2d_OffsetCurve(metric, distance)
        tolerance = 1e-7
        fitted = Geom2dConvert_ApproxCurve(offset, tolerance, GeomAbs_C1, 96, 12)
        if not fitted.HasResult() or fitted.MaxError() > tolerance:
            raise FeatureError(OFFSET_FAILED)
        result = fitted.Curve()
        crossings = Geom2dInt_GInter(Geom2dAdaptor_Curve(result), tolerance, tolerance)
        if not crossings.IsDone() or not crossings.IsEmpty():
            raise FeatureError(OFFSET_FAILED)
        return _scale_u(result, 1 / radius)
    except RuntimeError as error:
        raise FeatureError(OFFSET_FAILED) from error


def mapped_curve_points(curve, mapping, steps):
    start, stop = curve.FirstParameter(), curve.LastParameter()
    if not math.isfinite(start) or not math.isfinite(stop) or stop <= start:
        raise FeatureError(OFFSET_FAILED)
    points = [mapping(curve.Value(start))]
    tolerance = 1e-4
    limit = POINT_LIMIT * 8

    def chord_error(point, first, last):
        dx, dy = last.X() - first.X(), last.Y() - first.Y()
        length = dx * dx + dy * dy
        if length <= 1e-20:
            return point.Distance(first)
        fraction = min(1.0, max(0.0, ((point.X() - first.X()) * dx + (point.Y() - first.Y()) * dy) / length))
        return math.hypot(point.X() - first.X() - fraction * dx, point.Y() - first.Y() - fraction * dy)

    def refine(left_t, left, right_t, right, depth):
        samples = [(left_t + (right_t - left_t) * fraction, mapping(curve.Value(
            left_t + (right_t - left_t) * fraction))) for fraction in (0.25, 0.5, 0.75)]
        if max(chord_error(point, left, right) for _, point in samples) <= tolerance:
            if len(points) >= limit:
                raise FeatureError(OFFSET_FAILED)
            if points[-1].Distance(right) > 1e-9:
                points.append(right)
            return
        if depth >= 14:
            raise FeatureError(OFFSET_FAILED)
        middle_t, middle = samples[1]
        refine(left_t, left, middle_t, middle, depth + 1)
        refine(middle_t, middle, right_t, right, depth + 1)

    for index in range(steps):
        left_t = start + (stop - start) * index / steps
        right_t = start + (stop - start) * (index + 1) / steps
        refine(left_t, points[-1], right_t, mapping(curve.Value(right_t)), 0)
    if len(points) < 2:
        raise FeatureError(OFFSET_FAILED)
    return points
