"""沿参数区间拟合周期曲面等距曲线并保护接缝和尖点。"""
import math

from OCP.Geom2d import Geom2d_BSplineCurve
from OCP.Geom2dAPI import Geom2dAPI_Interpolate
from OCP.collections import Array1_gp_Vec2d, HArray1_bool, HArray1_double, HArray1_gp_Pnt2d
from OCP.gp import gp_Pnt2d, gp_Vec2d

from ..build import FeatureError
from .surface_curve_geometry import OFFSET_FAILED
from .surface_curve_patch import POINT_LIMIT


def fit_periodic_offset(source, evaluate, tolerance, anchor, periods, singular_message):
    knots = ([source.Knot(index) for index in range(1, source.NbKnots() + 1)]
             if isinstance(source, Geom2d_BSplineCurve) else [source.FirstParameter(), source.LastParameter()])

    def unwrap(sample, reference):
        parameter, point, tangent, *diagnostics = sample
        point = tuple(value + period * round((target - value) / period) if period else value
                      for value, target, period in zip(point, reference, periods))
        return parameter, point, tangent, *diagnostics

    samples = [unwrap(evaluate(knots[0]), anchor)]
    fractions = (0.25, 0.5, 0.75)

    def refine(end, depth):
        start_t, start_uv, start_tangent, *_ = samples[-1]
        width = end[0] - start_t
        checks = [evaluate(start_t + width * fraction) for fraction in fractions]
        lifted = [samples[-1]]
        for sample in (*checks, end):
            lifted.append(unwrap(sample, lifted[-1][1]))
        _, end_uv, end_tangent, *_ = lifted[-1]

        def error(sample, fraction):
            blend = fraction ** 2 * (3 - 2 * fraction)
            before = width * fraction * (1 - fraction) ** 2
            after = width * (fraction - 1) * fraction ** 2
            predicted = tuple(start + blend * (stop - start) + before * first + after * last
                              for start, stop, first, last in zip(start_uv, end_uv, start_tangent, end_tangent))
            return math.dist(sample[1], predicted)

        turns = [abs(first[1][axis] - last[1][axis]) for first, last in zip(lifted, lifted[1:])
                 for axis, period in enumerate(periods) if period]
        if max(turns) < math.pi / 2 and all(error(sample, fraction) <= tolerance
                                            for sample, fraction in zip(lifted[1:-1], fractions)):
            if len(samples) >= POINT_LIMIT * 8:
                raise FeatureError(OFFSET_FAILED)
            samples.append(lifted[-1])
            return
        if depth >= 16:
            if min(sample[3] for sample in lifted) <= 1e-3:
                raise FeatureError(singular_message)
            raise FeatureError(OFFSET_FAILED)
        refine(checks[1], depth + 1)
        refine(end, depth + 1)

    for knot in knots[1:]:
        refine(evaluate(knot), 0)

    size = len(samples)
    points = HArray1_gp_Pnt2d(1, size)
    parameters = HArray1_double(1, size)
    tangents = Array1_gp_Vec2d(1, size)
    for index, (parameter, point, tangent, *_) in enumerate(samples, 1):
        parameters.SetValue(index, parameter)
        points.SetValue(index, gp_Pnt2d(*point))
        tangents.SetValue(index, gp_Vec2d(*tangent))
    spline = Geom2dAPI_Interpolate(points, parameters, False, 1e-12)
    spline.Load(tangents, HArray1_bool(1, size, True), False)
    spline.Perform()
    if not spline.IsDone():
        raise FeatureError(OFFSET_FAILED)
    return spline.Curve()
