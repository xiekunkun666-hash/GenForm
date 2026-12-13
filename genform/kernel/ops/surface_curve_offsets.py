"""按曲面类型计算毫米等距，并统一检查引用和修剪边界。"""
from itertools import product
import math

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.Geom2dAdaptor import Geom2dAdaptor_Curve
from OCP.Geom2dInt import Geom2dInt_GInter
from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus
from OCP.gp import gp_Pnt2d, gp_Vec2d

from ..build import FeatureError
from .helpers import _number
from .surface_curve_fit import fit_periodic_offset
from .surface_curve_geometry import OFFSET_FAILED, mapped_curve_points, offset_2d, spline2d
from .surface_curve_patch import FacePatch, POINT_LIMIT, UV_TOL, _box, _shifts, selected_face
from .surface_curve_sphere import sphere_offset


OFFSET_OUTSIDE = '等距曲线超出了所选面的边界或穿过了孔，请缩短距离或反向'
TORUS_SINGULAR = '环面等距曲线到达尖点或发生折叠，请调整样条或等距距离'


def _cone_offset(patch, spots, distance):
    cone = patch.surface.Cone()
    semi_angle = cone.SemiAngle()
    sine = math.sin(semi_angle)
    scale = abs(sine)
    if scale <= 1e-8:
        raise FeatureError(OFFSET_FAILED)

    def develop(point):
        radius = cone.RefRadius() + point.Y() * sine
        if radius <= 1e-8:
            raise FeatureError(OFFSET_FAILED)
        slant = radius / scale
        angle = point.X() * scale
        return gp_Pnt2d(slant * math.cos(angle), slant * math.sin(angle))

    source = spline2d(spots)
    developed = mapped_curve_points(source, develop, min(1024, max(16, (len(spots) - 1) * 4)))
    offset = offset_2d([(point.X(), point.Y()) for point in developed], 1.0, distance)
    start, stop = offset.FirstParameter(), offset.LastParameter()
    if not math.isfinite(start) or not math.isfinite(stop) or stop <= start:
        raise FeatureError(OFFSET_FAILED)
    knot_count = getattr(offset, 'NbKnots', lambda: 16)()
    count = max(256, min(2048, knot_count * 16))
    points, previous = [], None
    for index in range(count):
        point = offset.Value(start + (stop - start) * index / (count - 1))
        radius = math.hypot(point.X(), point.Y())
        if radius <= 1e-8:
            raise FeatureError(OFFSET_FAILED)
        angle = math.atan2(point.Y(), point.X())
        if previous is not None:
            angle += math.tau * round((previous - angle) / math.tau)
        previous = angle
        uv = (angle / scale, (radius * scale - cone.RefRadius()) / sine)
        if not points or math.dist(points[-1], uv) > 1e-9:
            points.append(uv)
    return spline2d(points)


def _torus_geodesic(point, tangent, distance, major, minor):
    u, v = point
    du, dv = tangent
    steps = min(8192, max(8, math.ceil(abs(distance) * 16 / min(minor, major - minor))))
    step = distance / steps

    def derivative(state):
        u, v, du, dv = state
        radius = major + minor * math.cos(v)
        if radius <= UV_TOL:
            raise FeatureError(TORUS_SINGULAR)
        return du, dv, 2 * minor * math.sin(v) / radius * du * dv, radius * math.sin(v) / minor * du * du

    state = (u, v, du, dv)
    for _ in range(steps):
        first = derivative(state)
        second = derivative(tuple(value + step * delta / 2 for value, delta in zip(state, first)))
        third = derivative(tuple(value + step * delta / 2 for value, delta in zip(state, second)))
        fourth = derivative(tuple(value + step * delta for value, delta in zip(state, third)))
        state = tuple(value + step * (left + 2 * middle + 2 * later + right) / 6
                      for value, left, middle, later, right in zip(state, first, second, third, fourth))
    return state[:2]


def _torus_offset(patch, spots, distance):
    torus = patch.surface.Torus()
    major, minor = torus.MajorRadius(), torus.MinorRadius()
    if minor <= UV_TOL or major <= minor + UV_TOL:
        raise FeatureError(TORUS_SINGULAR)

    source = spline2d(spots)
    first, stop = source.FirstParameter(), source.LastParameter()

    def point(parameter):
        position, tangent, second = gp_Pnt2d(), gp_Vec2d(), gp_Vec2d()
        source.D2(parameter, position, tangent, second)
        u, v = position.Coord()
        du, dv = tangent.Coord()
        radius = major + minor * math.cos(v)
        speed = math.hypot(radius * du, minor * dv)
        if radius <= UV_TOL or speed <= 1e-10:
            raise FeatureError(OFFSET_FAILED)
        east, north = minor * dv / speed, -radius * du / speed
        return _torus_geodesic((u, v), (east / radius, north / minor), distance, major, minor)

    def evaluate(parameter):
        position, tangent, second = gp_Pnt2d(), gp_Vec2d(), gp_Vec2d()
        source.D2(parameter, position, tangent, second)
        u, v = position.Coord()
        du, dv = tangent.Coord()
        source_speed = math.hypot((major + minor * math.cos(v)) * du, minor * dv)
        step = max((stop - first) * 1e-5, 1e-8)
        left, right = max(first, parameter - step), min(stop, parameter + step)
        before, after, mapped = point(left), point(right), point(parameter)
        before = tuple(value + period * round((target - value) / period) if period else value
                       for value, target, period in zip(before, mapped, (math.tau, math.tau)))
        after = tuple(value + period * round((target - value) / period) if period else value
                      for value, target, period in zip(after, mapped, (math.tau, math.tau)))
        velocity = tuple((end - start) / (right - left) for start, end in zip(before, after))
        radius = major + minor * math.cos(mapped[1])
        mapped_speed = math.hypot(radius * velocity[0], minor * velocity[1])
        if source_speed <= 1e-10:
            raise FeatureError(OFFSET_FAILED)
        return parameter, mapped, velocity, mapped_speed / source_speed

    anchor = (source.Value(first).X(), source.Value(first).Y())
    tolerance = max(1e-11, min(1e-6, 1e-4 / major))
    curve = fit_periodic_offset(source, evaluate, tolerance, anchor, (math.tau, math.tau), TORUS_SINGULAR)
    adaptor = Geom2dAdaptor_Curve(curve)
    crossings = Geom2dInt_GInter(adaptor, UV_TOL, UV_TOL)
    if not crossings.IsDone() or not crossings.IsEmpty():
        raise FeatureError(OFFSET_FAILED)
    low_u, low_v, high_u, high_v = _box(curve)
    u_shifts = tuple(_shifts(low_u, high_u, low_u, high_u, patch.periods[0]))
    v_shifts = tuple(_shifts(low_v, high_v, low_v, high_v, patch.periods[1]))
    if len(u_shifts) * len(v_shifts) > POINT_LIMIT:
        raise FeatureError(OFFSET_FAILED)
    for du, dv in product(u_shifts, v_shifts):
        if abs(du) <= UV_TOL and abs(dv) <= UV_TOL:
            continue
        copy = curve.Translated(gp_Vec2d(du, dv))
        crossings = Geom2dInt_GInter(adaptor, Geom2dAdaptor_Curve(copy), UV_TOL, UV_TOL)
        if not crossings.IsDone() or not crossings.IsEmpty():
            raise FeatureError(OFFSET_FAILED)
    return curve


def curve_surface_offset(body, params, ctx, identifier):
    source = params.get('path')
    data = ctx.surface_paths.get(source)
    if data is None:
        raise FeatureError('请选择一条已建成的曲面样条作为等距来源')
    distance = _number(params, 'distance', positive=True)
    if distance < 1e-6:
        raise FeatureError('等距距离至少要 0.000001 mm')
    original, spots = data
    feature = next(item for item in ctx.features if item['id'] == source)
    face, _ = selected_face(body, feature['params'].get('faces'), ctx)
    patch = FacePatch(face)
    kind = patch.surface.GetType()
    supported = (GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone, GeomAbs_Sphere, GeomAbs_Torus)
    if kind not in supported:
        raise FeatureError('曲面等距目前支持平面、圆柱面、圆锥面、球面和圆环面')
    if not original.IsSame(face):
        before = FacePatch(original)
        basis = ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0))
        if kind != before.surface.GetType() or any(math.dist(start, stop) > 1e-6
                                                  for start, stop in zip(before.world(basis), patch.world(basis))):
            raise FeatureError('原样条所在的面已改变，请在当前面上重新画样条')
        patch.check_trim(spline2d(spots), '原样条已不在当前面的边界内，请调整样条或特征顺序')
    signed = -distance if params.get('reverse') else distance
    try:
        if kind == GeomAbs_Cone:
            curve = _cone_offset(patch, spots, signed)
        elif kind == GeomAbs_Sphere:
            curve = sphere_offset(patch, spots, signed)
        elif kind == GeomAbs_Torus:
            curve = _torus_offset(patch, spots, signed)
        else:
            radius = patch.surface.Cylinder().Radius() if kind == GeomAbs_Cylinder else 1.0
            curve = offset_2d(spots, radius, signed)
    except RuntimeError as error:
        raise FeatureError(OFFSET_FAILED) from error
    patch.check_trim(curve, OFFSET_OUTSIDE)
    return patch.wire(curve)
