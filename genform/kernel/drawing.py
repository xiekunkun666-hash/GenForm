# -*- coding: utf-8 -*-
"""工程图的投影 (只读): 把一个零件朝几个方向投到平面上, 看得见的线和被挡住的线分开给。

相机方向不随图纸的投影法改变。同一个视图在第一角和第三角画法中只改变排版位置。
各视图的平面坐标 (x 向右, y 向上, 单位 mm, 都是零件自己的尺寸, 没乘比例):
    front 主视图  x = 零件的 X,  y = Z          top 俯视图  x = X,  y = Y
    left  左视图  x = -Y,        y = Z          iso 轴测图  从右前上方看

零件面很多时 (FACE_LIMIT 以上) 改用网格来消隐: 精确算法要几分钟, 网格的几秒, 代价是曲面的轮廓线是折线、认不出圆。
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepLib import BRepLib
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.Bnd import Bnd_Box
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
from OCP.HLRAlgo import HLRAlgo_Projector
from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape, HLRBRep_PolyAlgo, HLRBRep_PolyHLRToShape
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

from .. import drawing_views
from . import build, drawing_assembly, drawing_detail, drawing_offset, drawing_refs, drawing_section
from .occ_compat import _as_edge

_S = math.sqrt(0.5)
FRAMES = {                                  # 视图 → (屏幕 x 方向, 屏幕 y 方向); 人站在 x × y 那一边往回看
    'front': ((1, 0, 0), (0, 0, 1)),
    'top': ((1, 0, 0), (0, 1, 0)),
    'left': ((0, -1, 0), (0, 0, 1)),
    'right': ((0, 1, 0), (0, 0, 1)),
    'bottom': ((1, 0, 0), (0, -1, 0)),
    'back': ((-1, 0, 0), (0, 0, 1)),
    'iso': ((_S, _S, 0), (-1 / math.sqrt(6), 1 / math.sqrt(6), 2 / math.sqrt(6))),
}
FACE_LIMIT = 900                            # 面比这多: 用网格消隐
CURVE_SEGMENTS = 48                         # 一条曲线折成多少段
FULL_TURN = 2 * math.pi - 1e-6


def _curve_points(curve, first, last):
    count = 1 if curve.GetType() == GeomAbs_Line else CURVE_SEGMENTS
    return [curve.Value(first + (last - first) * step / count) for step in range(count + 1)]


def _polylines(shape, circles=None):
    """投影出来的一堆边 → 折线 [[(x, y)...]...]; circles 给了就顺手把里面的圆和圆弧记进去 (圆心 x, y, 半径, 是不是整圆)。"""
    lines = []
    if shape is None or shape.IsNull():
        return lines
    BRepLib.BuildCurves3d_s(shape)
    mapping = build._indexed(shape, TopAbs_EDGE)
    for index in range(1, mapping.Extent() + 1):
        edge = _as_edge(mapping.FindKey(index))
        if BRep_Tool.Degenerated_s(edge):
            continue
        try:
            curve = BRepAdaptor_Curve(edge)
        except Exception:
            continue
        first, last = curve.FirstParameter(), curve.LastParameter()
        if not (math.isfinite(first) and math.isfinite(last)) or last - first < 1e-12:
            continue
        points = [drawing_refs.point_key(point.X(), point.Y()) for point in _curve_points(curve, first, last)]
        if curve.GetType() == GeomAbs_Circle and circles is not None:
            circle = curve.Circle()
            center = circle.Location()
            x, y, radius = drawing_refs.circle_key(center.X(), center.Y(), circle.Radius())
            start = curve.Value(first)
            angle = math.atan2(start.Y() - center.Y(), start.X() - center.X())
            spread = math.copysign(last - first, circle.Axis().Direction().Z())
            circles.append((x, y, radius, last - first >= FULL_TURN, (angle, spread)))
        lines.append(points)
    return lines


def _project(shape, frame, exact, hidden, topology, *, dimensions, components=None, seams=None):
    x_dir, y_dir = (np.asarray(vector, dtype=float) for vector in frame)
    normal = np.cross(x_dir, y_dir)
    projector = HLRAlgo_Projector(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(*normal.tolist()), gp_Dir(*x_dir.tolist())))
    circles = []
    if exact:
        algo = HLRBRep_Algo()
        for item in components.values() if components else (shape,):
            algo.Add(item)
        algo.Projector(projector)
        algo.Update()
        algo.Hide()
        out = HLRBRep_HLRToShape(algo)
    else:
        algo = HLRBRep_PolyAlgo()
        for item in components.values() if components else (shape,):
            algo.Load(item)
        algo.Projector(projector)
        algo.Update()
        out = HLRBRep_PolyHLRToShape()
        out.Update(algo)
    captured = circles if exact else None

    def visible_lines(*shape_arg):
        return _polylines(out.VCompound(*shape_arg), captured) + _polylines(out.OutLineVCompound(*shape_arg))

    if seams:
        by_part = {part: lines for part, item in components.items()
                   if (lines := drawing_offset.trim(visible_lines(item), seams.get(part)))}
        visible = [line for lines in by_part.values() for line in lines]
    else:
        visible = visible_lines()
        by_part = drawing_assembly.projected_components(out, components, _polylines) if components else None
    covered = (_polylines(out.HCompound()) + _polylines(out.OutLineHCompound())) if hidden else []
    rounds, arcs = _unique(circles)
    result = {'visible': visible, 'hidden': covered, 'circles': rounds}
    if components:
        result['components'] = by_part
    if dimensions:
        ends = {point for line in visible if line[0] != line[-1] for point in (line[0], line[-1])}
        linked_points, linked_rounds = drawing_refs.visible_anchors(
            algo, topology, (x_dir, y_dir), ends, {tuple(row[:3]) for row in rounds}) if exact and topology else ({}, {})
        snaps, refs = drawing_refs.anchors(visible, covered, rounds, ends, linked_points, linked_rounds)
        result.update(arcs=arcs, snaps=snaps, circle_refs=refs)
    return result


def _unique(circles):
    """同一个圆的两半、同一根轴上前后两个一样大的圆: 只留一个。整圆优先。"""
    kept = {}
    for x, y, radius, full, arc in circles:
        previous, spans = kept.get((x, y, radius), (False, []))
        spans.append(arc)
        kept[x, y, radius] = previous or full, spans
    return ([[*key, full] for key, (full, _) in kept.items()], [spans for _, spans in kept.values()])


def _box(view):
    points = [point for line in view['visible'] for point in line]
    if not points:
        raise build.FeatureError('投影出来是空的')
    array = np.asarray(points)
    view['box'] = [*array.min(axis=0).tolist(), *array.max(axis=0).tolist()]
    return view


def views(features, upto, data):
    """投影指定方向和派生视图。派生失败的原因按视图 ID 单独返回，不影响其余投影。"""
    from . import assembly
    try:
        derived = drawing_views.normalize(data.get('derived', {}), unique_labels=False)
    except ValueError as error:
        raise build.FeatureError(str(error)) from error
    source = data.get('assembly')
    record, components, copies, rows, instances = None, None, (), (), ()
    if source:
        shape, components, copies, rows, instances = drawing_assembly.prepare(source, features, upto)
    else:
        record = assembly._record(data.get('part') or {}, features, upto)
        if record.get('build_error'):
            raise build.FeatureError(record['build_error'])
        shape = assembly._solid_shape(record)
    faces = build._indexed(shape, TopAbs_FACE).Extent()
    exact = faces <= FACE_LIMIT
    if not exact:
        BRepMesh_IncrementalMesh(shape, build.LINEAR_DEFLECTION, False, build.ANGULAR_DEFLECTION, True)
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False) if exact else BRepBndLib.Add_s(shape, box)
    low, high = (np.asarray(corner.Coord()) for corner in (box.CornerMin(), box.CornerMax()))
    result = {'size': (high - low).tolist(), 'exact': exact, 'faces': faces, 'views': {}, 'errors': {}}
    if source:
        result['bom'] = [{'number': number, 'name': row['name'], 'spec': row['spec'], 'material': row['material'], 'count': row['count'],
                          'parts': [instances[index] for index in row['indices']]} for number, row in enumerate(rows, 1)]
    topology = (drawing_assembly.topology(shape, copies) if source else drawing_refs.topology(shape, record)) if exact else None
    hidden = bool(data.get('hidden', True))
    names = data.get('views')
    if names is None or not names and not derived:
        names = ('front', 'top', 'left')

    def base_view(name):
        return _box(_project(shape, FRAMES[name], exact, hidden and name != 'iso', topology,
                             dimensions=name != 'iso', components=components))

    for name in names:
        if name not in FRAMES:
            raise build.FeatureError(f'不认识的视图 {name!r}')
        result['views'][name] = base_view(name)
    parents = dict(result['views'])
    for identifier, spec in derived.items():
        try:
            if spec['kind'] == 'detail':
                parent = spec['parent']
                if parent not in parents:
                    parents[parent] = base_view(parent)
                result['views'][identifier] = drawing_detail.crop(parents[parent], spec)
                continue
            parent_frame = FRAMES[spec['parent']]
            if 'path' in spec:
                sliced, frame, hatch, members, seams = drawing_offset.cut(shape, parent_frame, spec, low, high, _curve_points,
                                                                          components=components)
            else:
                sliced, frame, caps, members = drawing_section.cut(shape, parent_frame, spec, low, high, components=components)
                hatch, seams = drawing_section.contours(caps, frame, _curve_points), None
            precise = build._indexed(sliced, TopAbs_FACE).Extent() <= FACE_LIMIT
            if not precise:
                BRepMesh_IncrementalMesh(sliced, build.LINEAR_DEFLECTION, False, build.ANGULAR_DEFLECTION, True)
            view = _box(_project(sliced, frame, precise, False, None, dimensions=True, components=members, seams=seams))
            if 'path' in spec:
                bodies = view.pop('components')
                if components:
                    by_part = defaultdict(list)
                    for (part, _), lines in bodies.items():
                        by_part[part].extend(lines)
                    view['components'] = dict(by_part)
            view['hatch'] = hatch
            result['views'][identifier] = view
        except (build.FeatureError, RuntimeError) as error:
            result['errors'][identifier] = str(error) or '无法生成这个视图'
    return result
