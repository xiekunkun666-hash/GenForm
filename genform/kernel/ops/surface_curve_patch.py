"""选面、面参数范围、修剪边界和曲线边的公共操作。"""
from itertools import product
import math

from OCP.Bnd import Bnd_Box2d
from OCP.BndLib import BndLib_Add2dCurve
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib
from OCP.Geom2d import Geom2d_TrimmedCurve
from OCP.Geom2dAdaptor import Geom2dAdaptor_Curve
from OCP.Geom2dInt import Geom2dInt_GInter
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_IN, TopAbs_ON
from OCP.GProp import GProp_GProps
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.gp import gp_Lin, gp_Pnt2d, gp_Vec2d

from .. import build
from ..build import FeatureError
from ..model.faces import _surface_name
from ..occ_compat import _as_edge, _as_face
from .helpers import _dir, _explore, _faces, _need_body, _pnt


UV_TOL = 1e-8
POINT_LIMIT = 512
OUTSIDE = '曲线超出了所选面的边界或穿过了孔，请调整点的位置'


def _box(curve):
    box = Bnd_Box2d()
    BndLib_Add2dCurve.Add_s(curve, UV_TOL, box)
    return box.GetXMin(), box.GetYMin(), box.GetXMax(), box.GetYMax()


def _shifts(low, high, edge_low, edge_high, period):
    if not period:
        return (0.0,) if low <= edge_high and edge_low <= high else ()
    first = math.ceil((low - edge_high) / period)
    last = math.floor((high - edge_low) / period)
    if last - first > POINT_LIMIT:
        raise FeatureError('曲线绕过接缝的圈数太多')
    return (step * period for step in range(first, last + 1))


def selected_face(body, refs, ctx):
    _need_body(body, '在面上画样条')
    if len(refs or ()) != 1:
        raise FeatureError('请先选一张曲线所在的面')
    ref = refs[0]
    faces = build._indexed(body, TopAbs_FACE)
    if not isinstance(ref, dict) or 'type' not in ref:
        face = _faces(body, refs, '曲面上的样条曲线', count=1)[0]
        return face, faces.FindIndex(face) - 1

    def candidate(index):
        face = _as_face(faces.FindKey(index + 1))
        if _surface_name(BRepAdaptor_Surface(face).GetType()) != ref['type']:
            return None
        if ref.get('owner') is not None and ctx.owners.get(index) != ref['owner']:
            return None
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        return (math.dist(props.CentreOfMass().Coord(), ref['point']), abs(props.Mass() - ref['area']),
                index != hint, index), face

    hint = ref.get('index', -1)
    if isinstance(hint, int) and 0 <= hint < faces.Extent():
        found = candidate(hint)
        if found and found[0][0] < 1e-7 and found[0][1] < 1e-7:
            return found[1], hint
    known = [entry for index in range(faces.Extent()) if (entry := candidate(index)) is not None]
    if known:
        rank, face = min(known, key=lambda pair: (round(pair[0][0], 7), *pair[0][1:]))
        if rank[0] <= 0.25 * build._model_size(body):
            return face, rank[-1]
    raise FeatureError('引用的面找不到了（前面的特征改动后这个面可能已经消失），请重新选择面')


class FacePatch:
    def __init__(self, face):
        self.face = _as_face(face.Oriented(TopAbs_FORWARD))
        self.surface = BRepAdaptor_Surface(self.face)
        self.low = (self.surface.FirstUParameter(), self.surface.FirstVParameter())
        high = (self.surface.LastUParameter(), self.surface.LastVParameter())
        self.span = tuple(stop - start for start, stop in zip(self.low, high))
        if any(not math.isfinite(size) or not UV_TOL < size < 1e90 for size in self.span):
            raise FeatureError('这张面没有可用的参数范围，请重选面')
        periods = (self.surface.UPeriod() if self.surface.IsUPeriodic() else 0.0,
                   self.surface.VPeriod() if self.surface.IsVPeriodic() else 0.0)
        self.periods = tuple(period if period and abs(size - period) < UV_TOL else 0.0
                             for period, size in zip(periods, self.span))

    def _in_face(self, point):
        uv = tuple((value - low) % period + low if period else value
                   for value, low, period in zip(point.Coord(), self.low, self.periods))
        return BRepClass_FaceClassifier(self.face, gp_Pnt2d(*uv), UV_TOL).State() in (TopAbs_IN, TopAbs_ON)

    def spots(self, rows, wrap):
        if len(rows) > POINT_LIMIT:
            raise FeatureError('面上的样条最多支持 512 个点')
        spots = []
        for row in rows:
            if len(row) != 2 or not all(0.0 <= value <= 1.0 for value in row):
                raise FeatureError('面上的点要写成 U,V，两个数都在 0 到 1 之间（它在这张面上的位置）')
            uv = tuple(low + size * value for low, size, value in zip(self.low, self.span, row))
            if wrap and spots:
                uv = tuple(value + period * round((last - value) / period) if period else value
                           for value, last, period in zip(uv, spots[-1], self.periods))
            spots.append(uv)
        return spots

    def world(self, spots):
        return [self.surface.Value(*spot).Coord() for spot in spots]

    def ray_point(self, origin, direction, reach):
        hit = IntCurvesFace_ShapeIntersector()
        hit.Load(self.face, UV_TOL)
        hit.Perform(gp_Lin(_pnt(origin), _dir(direction)), 0.0, max(1.0, reach * 2))
        if not hit.IsDone() or not hit.NbPnt():
            raise FeatureError('光标没有落在所选面上')
        nearest = min(range(1, hit.NbPnt() + 1), key=lambda index: abs(hit.WParameter(index) - reach))
        uv = (hit.UParameter(nearest), hit.VParameter(nearest))
        return tuple(min(1.0, max(0.0, (value - low) / size)) if not period else
                     ((value - low) % period) / size
                     for value, low, size, period in zip(uv, self.low, self.span, self.periods))

    def check_trim(self, curve, message=OUTSIDE):
        start, stop = curve.FirstParameter(), curve.LastParameter()
        if not all(self._in_face(curve.Value(value)) for value in (start, stop)):
            raise FeatureError(message)
        cuts = {start, stop}
        source = Geom2dAdaptor_Curve(curve)
        low_u, low_v, high_u, high_v = _box(curve)
        for edge in _explore(self.face, TopAbs_EDGE):
            boundary = BRepAdaptor_Curve2d(_as_edge(edge), self.face)
            first, last = boundary.FirstParameter(), boundary.LastParameter()
            if not first < last:
                continue
            trim = Geom2d_TrimmedCurve(boundary.Curve(), first, last, True, False)
            u0, v0, u1, v1 = _box(trim)
            for du, dv in product(_shifts(low_u, high_u, u0, u1, self.periods[0]),
                                  _shifts(low_v, high_v, v0, v1, self.periods[1])):
                other = trim.Translated(gp_Vec2d(du, dv)) if du or dv else trim
                result = Geom2dInt_GInter(source, Geom2dAdaptor_Curve(other), UV_TOL, UV_TOL)
                if not result.IsDone():
                    raise FeatureError('无法检查曲线与所选面边界的交点')
                for index in range(1, result.NbPoints() + 1):
                    cuts.add(result.Point(index).ParamOnFirst())
                for index in range(1, result.NbSegments() + 1):
                    overlap = result.Segment(index)
                    if overlap.HasFirstPoint():
                        cuts.add(overlap.FirstPoint().ParamOnFirst())
                    if overlap.HasLastPoint():
                        cuts.add(overlap.LastPoint().ParamOnFirst())
        ordered = sorted(value for value in cuts if start <= value <= stop)
        if any(not self._in_face(curve.Value((left + right) / 2))
               for left, right in zip(ordered, ordered[1:]) if right - left > 1e-11):
            raise FeatureError(message)

    def wire(self, curve):
        maker = BRepBuilderAPI_MakeEdge(curve, BRep_Tool.Surface_s(self.face))
        if not maker.IsDone() or not BRepLib.BuildCurve3d_s(maker.Edge(), 1e-6):
            raise FeatureError('算不出贴在这张面上的三维曲线')
        return BRepBuilderAPI_MakeWire(maker.Edge()).Wire()
