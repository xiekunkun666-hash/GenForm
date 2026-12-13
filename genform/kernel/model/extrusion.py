"""从封闭草图拉伸工具体，并追踪端面、侧壁和轮廓顶点。"""
import math

import numpy as np
from OCP.BRep import BRep_Builder
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCP.GProp import GProp_GProps
from OCP.GeomAbs import GeomAbs_Line, GeomAbs_Plane
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS_Compound
from OCP.gp import gp_Dir, gp_Pnt, gp_Vec

from ..occ_compat import _as_edge
from .base import FeatureError
from .solid_topology import bounds, indexed, is_empty, model_size
from .solids import _boolean


EXTRUDE_ENDS = ('blind', 'through', 'vertex', 'surface', 'offset', 'body', 'mid')


def _prism(profile, normal, start, stop, *, profile_edges=None, side_faces=None, profile_tips=None,
           profile_regions=None, region_solids=None):
    """轮廓沿草图法向从 start 拉到 stop (都是离草图平面的距离, 可正可负)。"""
    if abs(stop - start) < 1e-9:
        raise FeatureError('拉伸出来的厚度是 0')
    if abs(start) > 1e-12:
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
        from OCP.gp import gp_Trsf
        move = gp_Trsf()
        move.SetTranslation(gp_Vec(*(normal * start)))
        transform = BRepBuilderAPI_Transform(profile, move, True)
        profile = transform.Shape()
        if profile_edges:
            profile_edges = {token: transform.ModifiedShape(edge) for token, edge in profile_edges.items()}
        if profile_regions:
            profile_regions = {token: transform.ModifiedShape(face) for token, face in profile_regions.items()}
    prism = BRepPrimAPI_MakePrism(profile, gp_Vec(*(normal * (stop - start))))
    if side_faces is not None and profile_edges:
        for token, edge in profile_edges.items():
            faces = [shape for shape in prism.Generated(edge) if shape.ShapeType() == TopAbs_FACE]
            if len(faces) == 1:
                side_faces[token] = faces[0]
                if profile_tips is not None and BRepAdaptor_Curve(_as_edge(edge)).GetType() != GeomAbs_Line:
                    source = _as_edge(edge)
                    ends = TopExp.FirstVertex_s(source, False), TopExp.LastVertex_s(source, False)
                    if ends[0].IsNull() or ends[1].IsNull() or ends[0].IsSame(ends[1]):
                        continue
                    for role, locate in (('start', prism.FirstShape), ('end', prism.LastShape)):
                        for tip, vertex in enumerate(ends):
                            target = locate(vertex)
                            if not target.IsNull():
                                profile_tips[token, role, tip] = target
    if region_solids is not None:
        for token, region in (profile_regions or {}).items():
            solids = [shape for shape in prism.Generated(region) if shape.ShapeType() == TopAbs_SOLID]
            if len(solids) == 1:
                region_solids[token] = solids[0]
    return prism.Shape()


def extrude_solid(params, ctx, body=None, *, cap_frames=None, side_faces=None, profile_tips=None, region_solids=None):
    """拉伸出来的那块料 (还没和实体合并)。拉到哪为止看 params['end']:
        blind   给定深度 (distance; distance2 > 0 时反方向再拉这么多)      mid     两侧对称 (distance 是总厚度)
        through 完全贯穿 (穿过整个实体)                                  vertex  成形到顶点 (target 那个点所在的高度)
        surface 成形到面 (target 那张面)                                 offset  到离指定面指定的距离 (gap: 正 = 还差这么多没到)
        body    成形到实体 (一直拉到碰上现有的实体)
    reverse = 反向。老文档里没有 end: symmetric 为真就是 mid, 否则 blind。
    cap_frames 可记录单轮廓拉伸两端的坐标系，以草图原点为锚，法向朝向实体外侧。"""
    sketch_id = params.get('sketch')
    if sketch_id not in ctx.sketches:
        raise FeatureError(f'找不到草图 {sketch_id!r}（可能被删除、抑制或出错了）')
    sketch = ctx.sketches[sketch_id]
    profile = sketch.profile
    origin, x_dir, y_dir, normal = sketch.frame
    if profile is None:
        raise FeatureError('这个草图里没有封闭轮廓：线要首尾相接围成一圈才能拉伸（草图页的“修复草图”能找出没接上的地方）')
    end = str(params.get('end') or ('mid' if params.get('symmetric') else 'blind'))
    if end not in EXTRUDE_ENDS:
        raise FeatureError(f'不认识的终止条件 {end!r}')
    sign = -1.0 if params.get('reverse') else 1.0

    def number(key, zero=False):
        try:
            value = float(params.get(key) or 0.0)
        except (TypeError, ValueError):
            raise FeatureError('拉伸距离不是数字') from None
        if not math.isfinite(value) or (not zero and abs(value) < 1e-9):
            raise FeatureError('拉伸距离不能为 0')
        return value

    operation = params.get('op', 'add')

    def flat_prism(start, stop, *, record_caps=True):
        supports_faces = operation in ('add', 'cut', 'new')
        walls = side_faces if supports_faces else None
        solid = _prism(profile, normal, start, stop,
                       profile_edges=sketch.profile_edges if walls is not None else None, side_faces=walls,
                       profile_tips=profile_tips if record_caps else None,
                       profile_regions=sketch.profile_regions, region_solids=region_solids if operation in ('add', 'new') else None)
        if record_caps and cap_frames is not None and supports_faces and indexed(profile, TopAbs_FACE).Extent() == 1:
            facing = math.copysign(1.0, stop - start) * (-1.0 if operation == 'cut' else 1.0)
            for role, reach, side in (('start', start, -facing), ('end', stop, facing)):
                cap_frames[role] = (origin + normal * reach, x_dir, y_dir * side, normal * side)
        return solid

    if end == 'blind':
        second = number('distance2', zero=True)
        return flat_prism(-sign * second if second > 0 else 0.0, sign * number('distance'))
    if end == 'mid':
        distance = abs(number('distance'))
        return flat_prism(-distance / 2, distance / 2)
    target = params.get('target') or []
    point = target[0].get('point') if target and isinstance(target[0], dict) else None
    if end == 'vertex':
        if point is None or len(point) != 3:
            raise FeatureError('成形到顶点：先点一个顶点')
        reach = float((np.asarray(point, dtype=float) - origin) @ normal)
        if abs(reach) < 1e-6:
            raise FeatureError('这个顶点就在草图平面上：拉不出厚度')
        return flat_prism(0.0, reach)
    if is_empty(body):
        raise FeatureError('完全贯穿 / 成形到面 / 成形到实体：要先有实体')
    low, high = bounds(body)
    corners = np.array([(px, py, pz) for px in (low[0], high[0]) for py in (low[1], high[1]) for pz in (low[2], high[2])])
    heights = (corners - origin) @ normal
    edge = float(heights.max()) if sign > 0 else float(heights.min())
    if edge * sign <= 1e-6:
        raise FeatureError('这个方向上没有实体：勾上“反向”试试')
    far = edge + sign * 1.0
    if end == 'through':
        return flat_prism(0.0, far, record_caps=False)
    if end in ('surface', 'offset'):
        from ..ops.helpers import _faces
        face = _faces(body, target, '终止面', 1)[0] if target else None
        if face is None:
            raise FeatureError('先点一张面：拉到它为止')
        surface = BRepAdaptor_Surface(face)
        gap = number('gap', zero=True) if end == 'offset' else 0.0
        if surface.GetType() == GeomAbs_Plane:
            plane = surface.Plane()
            spot = np.array(plane.Location().Coord())
            facing = np.array(plane.Axis().Direction().Coord())
            slope = float(facing @ normal)
            if abs(slope) < 1e-6:
                raise FeatureError('这张面和拉伸方向平行：拉不到它')
            centre = GProp_GProps()
            BRepGProp.SurfaceProperties_s(profile, centre)
            middle = np.array(centre.CentreOfMass().Coord())
            reach = float((spot - middle) @ facing) / slope
            if abs(reach) < 1e-6:
                raise FeatureError('这张面就在草图平面上：拉不出厚度')
            toward = 1.0 if reach > 0 else -1.0
            if abs(slope) > 1 - 1e-9:
                return flat_prism(0.0, reach - toward * gap)
            from OCP.BRepPrimAPI import BRepPrimAPI_MakeHalfSpace
            from OCP.gp import gp_Pln
            shifted = spot - normal * toward * gap
            wall = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(*shifted.tolist()), gp_Dir(*facing.tolist()))).Face()
            beyond = shifted + normal * toward * 1.0
            long = _prism(profile, normal, 0.0, toward * (abs(reach) + 2.0 * model_size(body) + 10.0))
            rest = _boolean(BRepAlgoAPI_Cut, long, BRepPrimAPI_MakeHalfSpace(wall, gp_Pnt(*beyond.tolist())).Solid(), '成形到面')
            if is_empty(rest):
                raise FeatureError('成形到面：削完什么都没剩下')
            return rest
        if end == 'offset':
            raise FeatureError('到离指定面指定的距离：目前只支持平面')
    if operation not in ('add', 'new'):
        raise FeatureError('成形到实体 / 成形到曲面只能用在加料上；切除请用“完全贯穿”或“成形到面”（平面）')
    pieces = _boolean(BRepAlgoAPI_Cut, _prism(profile, normal, 0.0, far), body, '成形到实体')
    mapping = indexed(pieces, TopAbs_SOLID)
    near = []
    for index in range(1, mapping.Extent() + 1):
        piece = mapping.FindKey(index)
        piece_low, piece_high = bounds(piece)
        spread = (np.array([(px, py, pz) for px in (piece_low[0], piece_high[0]) for py in (piece_low[1], piece_high[1])
                            for pz in (piece_low[2], piece_high[2])]) - origin) @ normal
        if float(np.abs(spread).min()) < 1e-4 or spread.min() * spread.max() < 0:
            near.append(piece)
    if not near:
        raise FeatureError('成形到实体：草图就在实体里面，往这个方向拉不出东西')
    if len(near) == 1:
        return near[0]
    builder, whole = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(whole)
    for piece in near:
        builder.Add(whole, piece)
    return whole
