"""草图 → OCC 的线框和面: 基本曲线 → 边、闭合环 → 线框、文字 → 面。"""
from __future__ import annotations

import math
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
from OCP.BRep import BRep_Builder
from OCP.Geom import Geom_BezierCurve
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopoDS import TopoDS_Compound
from OCP.gp import gp_Ax1, gp_Ax2, gp_Circ, gp_Dir, gp_Elips, gp_Pnt, gp_Vec

from ..occ_compat import _PointArray
from ... import planes, sketchgeom
from ...sketch.constraints import solve
from .base import FeatureError
from .extrusion import extrude_solid
from .solids import _boolean, _follow_edits, _indexed


# ---------------------------------------------------------------------------
# 草图
# ---------------------------------------------------------------------------
def plane_frame(params, features=()):
    """草图所在的坐标系 → (原点, X 方向, Y 方向, 法向), 都是 numpy 向量。plane 可以是 XY / XZ / YZ 或基准面特征的 id。"""
    from ... import features as table
    try:
        return planes.frame(table.plane_frame(params.get('plane', 'XY'), features), params.get('offset', 0.0))
    except ValueError as error:
        raise FeatureError(str(error)) from None


class Sketch:
    """一个草图算出来的东西。profile: 能拉伸的面 (没有封闭轮廓时是 None); frame: 坐标系; curves: 全部曲线 (显示、
    作路径用); shapes: 原始的图形参数; wires: 最外层的封闭轮廓 (放样、沿螺旋线扫描用)。"""

    def __init__(self, profile, frame, curves, shapes, wires, profile_edges, profile_regions):
        self.profile, self.frame, self.curves, self.shapes, self.wires = profile, frame, curves, shapes, wires
        self.profile_edges = profile_edges
        self.profile_regions = profile_regions


class Context:
    """重算到现在为止攒下来的东西, 后面的特征会引用。"""

    def __init__(self, features):
        self.features = features        # 全部特征 (纯数据): 查基准面、基准轴、参考点的参数用
        self.sketches = {}              # 草图 id → Sketch
        self.curves = {}                # 曲线特征 id → 一条线 (Wire)
        self.surface_paths = {}
        self.tools = {}                 # 造型特征 id → (工具体, 方式): 阵列和镜像复制的就是它; 阵列 / 镜像 → [(工具体, 方式)...]
        self.after_cut = None           # 造型特征加完料以后还要切掉的 (螺柱的螺纹牙), rebuild 切完清掉
        self.pattern = None
        self.tool_refs = {}
        self.seen_faces = {}            # 本轮面几何缓存 (hash → [记录...]), 见 faces._face_record
        self.sources = {}               # 阵列 / 镜像 id → 和 tools 里一份份复制体对应的 "原件特征 id" 列表
        self.origins = {}               # 当前实体的面序号 → 这张面是从哪个特征复制来的 (只有阵列、镜像做出的面有)
        self.display = {}               # 曲线 / 参考几何体 id → 显示用的线
        self.info = {}                  # 特征 id → 算出来的一句话 (质心坐标、边界框尺寸)
        self.helix_axis = {}            # 螺旋线 id → 轴的方向
        self.current = None             # 正在算的特征 id (造工具体的函数要往 info 里写一句时用)
        self.extrusion_caps = {}
        self.extrusion_sides = {}
        self.round_faces = {}
        self.curve_faces = {}
        self.profile_tips = {}
        self.linked_planes = {}
        self.linked_sketch_shapes = {}
        self.broken_projections = {}
        self.body_refs = {}

    def has_independent_tools(self):
        return any(op == 'new' for entry in self.tools.values() for _, op in (entry if isinstance(entry, list) else [entry]))

    def make(self, kind, params, body):
        """按参数造一个工具体 (变量阵列: 同一个特征换几个尺寸再造一遍)。"""
        from .. import features as more
        if kind == 'extrude':
            return extrude_solid(params, self, body)
        return more.MAKERS[kind](body, params, self)


def _prim_edge(prim, frame):
    """草图里的一条基本曲线 (见 sketchgeom) → 三维的边。"""
    origin, x_dir, y_dir, normal = frame

    def to_point(point):
        return gp_Pnt(*(origin + x_dir * point[0] + y_dir * point[1]))

    kind = prim[0]
    if kind == 'line':
        return BRepBuilderAPI_MakeEdge(to_point(prim[1]), to_point(prim[2])).Edge()
    if kind in ('arc', 'circle'):
        circle = gp_Circ(gp_Ax2(to_point(prim[1]), gp_Dir(*normal), gp_Dir(*x_dir)), prim[2])
        if kind == 'circle':
            return BRepBuilderAPI_MakeEdge(circle).Edge()
        return BRepBuilderAPI_MakeEdge(circle, prim[3], prim[4]).Edge()
    if kind == 'ellipse':
        major, minor, turn = prim[2], prim[3], prim[4]
        phase = 0.0
        if minor > major:                   # 内核要求长轴在前
            major, minor, phase = minor, major, math.pi / 2
        turn += phase
        along = x_dir * math.cos(turn) + y_dir * math.sin(turn)
        ellipse = gp_Elips(gp_Ax2(to_point(prim[1]), gp_Dir(*normal), gp_Dir(*along)), major, minor)
        bounds = tuple(angle - phase for angle in prim[5:])
        return BRepBuilderAPI_MakeEdge(ellipse, *bounds).Edge()
    if kind == 'bezier':
        poles = _PointArray(1, len(prim) - 1)
        for index in range(len(prim) - 1):
            poles.SetValue(index + 1, to_point(prim[index + 1]))
        return BRepBuilderAPI_MakeEdge(Geom_BezierCurve(poles)).Edge()
    raise FeatureError(f'内核不认识的草图曲线 {kind!r}')


def _loop_wire(loop, frame, lineage, edges):
    maker = BRepBuilderAPI_MakeWire()
    for prim, _ in loop:
        maker.Add(_prim_edge(prim, frame))
        if not maker.IsDone():
            raise FeatureError('轮廓的线没有首尾相接（或有重合的线）')
        token = lineage.get(id(prim))
        if token is not None:
            edges.setdefault(token, []).append(maker.Edge())
    return maker.Wire()


_FONTS = {}


def _text_faces(shape, frame):
    """文本 → 每个字的面 (已经摆到草图平面上)。字形来自系统字体, 排版和界面预览用同一个 text_layout。"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.Font import Font_FontAspect
    from OCP.StdPrs import StdPrs_BRepFont
    from OCP.TCollection import TCollection_AsciiString
    from OCP.gp import gp_Ax3, gp_Trsf
    text = str(shape.get('text', ''))
    height = sketchgeom.num(shape, 'height', 10.0, positive=True)
    name = str(shape.get('font') or sketchgeom.DEFAULT_FONT)
    font = _FONTS.get((name, height))
    if font is None:
        font = StdPrs_BRepFont()
        if not font.FindAndInit(TCollection_AsciiString(name), Font_FontAspect.Font_FontAspect_Regular, height):
            raise FeatureError(f'找不到字体 {name!r}')
        _FONTS[(name, height)] = font
    origin, x_dir, y_dir, normal = frame
    to_plane = gp_Trsf()
    to_plane.SetTransformation(gp_Ax3(gp_Pnt(*origin), gp_Dir(*normal), gp_Dir(*x_dir)), gp_Ax3())
    faces, glyphs = [], []
    for letter in text:
        # 先渲染再取宽度: AdvanceX(字) 给的其实是 "刚加载的那个字形" 的宽度 — 新字体上全是 0 (字全叠在一起,
        # 拉伸出来的工具体自己和自己重叠, 布尔把实体算没了), 渲染过别的字后全是最后那个字的宽度
        glyph = font.RenderGlyph(letter)
        glyphs.append((glyph, float(font.AdvanceX(letter))))
    spots = sketchgeom.text_layout(shape, [advance for _, advance in glyphs])
    for (glyph, _), (x, y, turn) in zip(glyphs, spots):
        if glyph.IsNull():                  # 空格
            continue
        place = gp_Trsf()
        place.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), turn)
        shift = gp_Trsf()
        shift.SetTranslation(gp_Vec(x, y, 0))
        faces.append(BRepBuilderAPI_Transform(glyph, to_plane * shift * place, True).Shape())
    return faces


ON_EDGE = 1e-5                  # 点离轮廓线这么近 (mm) 算压在线上: 既不算里面也不算外面


def _off_edge(ring, point):
    """点离折线 ring 有多远。"""
    x, y = point
    best = math.inf
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        dx, dy = x1 - x0, y1 - y0
        span = dx * dx + dy * dy
        t = 0.0 if span == 0 else max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / span))
        best = min(best, math.hypot(x - x0 - t * dx, y - y0 - t * dy))
    return best


def _nested(outer, inner):
    """轮廓 inner 是不是套在 outer 里面 (是孔还是另一块): 看 inner 上不压在 outer 线上的点 — 都在里面才算套着。
    原来只看 inner 的第一个点: 两个矩形共一条边时那个点正好压在线上, 里外全凭浮点误差, 挨着的一块会被当成孔挖掉。"""
    off = [point for point in inner if _off_edge(outer, point) > ON_EDGE]
    return bool(off) and all(sketchgeom.contains(outer, point) for point in off)


def build_sketch(params, features=(), *, frame=None):
    """草图 → Sketch。
    封闭图形和首尾相接成圈的线是轮廓: 套在偶数层里的是实心, 奇数层是孔。没围成圈的线、点只显示, 不参与拉伸。"""
    if frame is None:
        if params.get('face_ref') is not None:
            raise FeatureError('草图的关联面尚未解析')
        frame = plane_frame(params, features)
    shapes = list(params.get('shapes', ()))
    if not shapes:
        raise FeatureError('草图里没有轮廓')
    try:
        shapes = solve(shapes, params.get('dims', ()), params.get('constraints', ()))
        lineage = {}
        loops, _ = sketchgeom.loops(shapes, lineage=lineage)
        rings = [sketchgeom.loop_ring(loop) for loop in loops]
        curves = [_prim_edge(prim, frame) for shape in shapes if not shape.get('construction')    # 构造线只在编辑草图时看得见
                  for prim in sketchgeom.prims(shape) if prim[0] != 'point']
    except ValueError as error:
        raise FeatureError(str(error)) from None
    areas = [abs(sketchgeom.signed_area(ring)) for ring in rings]
    inside = {(outer, inner): areas[outer] > areas[inner] and _nested(rings[outer], rings[inner])
              for outer in range(len(rings)) for inner in range(len(rings)) if outer != inner}
    depths = [sum(1 for other in range(len(rings)) if other != index and inside[other, index]) for index in range(len(rings))]
    faces, outer, edges, regions = [], [], {}, {}
    for index, loop in enumerate(loops):
        if depths[index] % 2:
            continue
        boundary = {}
        wire = _loop_wire(loop, frame, lineage, boundary)
        if depths[index] == 0:
            outer.append(wire)
        maker = BRepBuilderAPI_MakeFace(wire, True)
        if not maker.IsDone():
            raise FeatureError('轮廓围不成面')
        face = maker.Shape()
        for hole in range(len(loops)):
            if depths[hole] == depths[index] + 1 and inside[index, hole]:
                hole_wire = _loop_wire(loops[hole], frame, lineage, boundary)
                hole_face = BRepBuilderAPI_MakeFace(hole_wire, True).Shape()
                history = [] if boundary else None
                face = _boolean(BRepAlgoAPI_Cut, face, hole_face, '草图挖孔', history=history)
                if history:
                    boundary = {token: _follow_edits(candidates, history) for token, candidates in boundary.items()}
        for token, candidates in boundary.items():
            edges.setdefault(token, []).extend(candidates)
        faces.append(face)
        tokens = [lineage.get(id(prim)) for prim, _ in loop]
        if all(tokens) and len(set(tokens)) == len(tokens):
            region = _indexed(face, TopAbs_FACE)
            if region.Extent() == 1:
                regions.setdefault(tuple(sorted(tokens)), []).append(region.FindKey(1))
    for shape in shapes:
        if shape.get('type') == 'text':
            letters = _text_faces(shape, frame)
            faces += letters
            curves += letters
    profile = _compound(faces) if faces else None
    profile_edges = {}
    if profile is not None and edges:
        mapping = _indexed(profile, TopAbs_EDGE)
        for token, candidates in edges.items():
            found = {index for candidate in candidates if (index := mapping.FindIndex(candidate))}
            if len(found) == 1:
                profile_edges[token] = mapping.FindKey(found.pop())
    profile_regions = {key: items[0] for key, items in regions.items() if len(items) == 1}
    return Sketch(profile, frame, _compound(curves), shapes, outer, profile_edges, profile_regions)


def _compound(shapes):
    builder, compound = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(compound)
    for shape in shapes:
        builder.Add(compound, shape)
    return compound
