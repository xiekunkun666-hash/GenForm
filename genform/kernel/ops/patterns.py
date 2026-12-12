"""阵列和镜向: 线性、圆周、沿曲线、按草图点、按表格、填充、变量阵列。"""
from __future__ import annotations

import math
from collections import Counter

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_CompCurve
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

from ..build import FeatureError
from .. import build
from ..model.solids import _pack_solids, solid_parts
from ... import sketchgeom
from .helpers import (
    _axis, _centroid, _dir, _frame, _moved, _need_body, _number, _path, _pnt, _profile, _reach, _sketch, _spots,
    _translation, _xyz)
from .modify import draft, rib, shell, split, thread, wrap


# ---- 阵列 ----
class _Seeds(list):
    """要复制的东西, 外加这次复制出来的 [(工具体, 方式)...] (made): 重算时记成这个阵列特征的工具体,
    后面的阵列 / 镜像就能把这个阵列整个当对象 (比如先阵列螺栓孔, 再把轮子连孔一起镜像到另一边)。"""

    def __init__(self, mode):
        super().__init__()
        self.mode = mode
        self.made = []
        self.origins = []               # 和 made 一一对应: 每一份是照着哪个特征复制的 (阵列的阵列 → 最早的原件)
        self.origins_of = []            # 和种子一一对应: 每个种子的原件特征 (整个实体当种子的是 None)
        self.refs_of = []
        self.made_sources = []

    def add(self, solid, op, feature=None, origin=None, refs=None):
        self.append((solid, op, feature))
        self.origins_of.append(origin)
        self.refs_of.append(refs or {})


def _seeds(body, params, ctx, need=False):
    """要复制的东西 → [(工具体, 方式, 造它的特征或 None)...]。实体模式复制当前整块，特征模式复制原工具体。"""
    identifiers = params.get('features') or []
    references = params.get('bodies', [])
    if not isinstance(references, list) or any(not isinstance(ref, str) or not ref for ref in references):
        raise FeatureError('实体对象要用 list_bodies 返回的 ref 列表')
    seeds = ctx.pattern = _Seeds('body' if references else 'feature')
    if references:
        if need or identifiers:
            raise FeatureError('阵列或镜像只能选实体或造型特征中的一种')
        if len(references) != len(set(references)):
            raise FeatureError('不能重复选同一个实体')
        if any(ref not in ctx.body_refs for ref in references):
            raise FeatureError('找不到要复制的实体：它可能已被移除、合并或分割。请重选实体')
        parts = solid_parts(body)
        for ref in references:
            part = parts[ctx.body_refs[ref]]
            seeds.add(part, 'new', refs={ref: part})
        return seeds
    if not identifiers:
        if need:
            raise FeatureError('要选对象：写上造型特征的 id（features）')
        _need_body(body, '阵列')
        seeds.add(body, 'add')
        return seeds
    counts = Counter(identifiers)
    for identifier in identifiers:
        if identifier not in ctx.tools:
            raise FeatureError(f'{identifier} 不能被阵列或镜像：只有拉伸、旋转、扫描、放样、孔、螺柱这类特征和阵列、镜像可以'
                               '（并且要算成功了）')
        feature = next(item for item in ctx.features if item['id'] == identifier)
        if feature['type'] == 'extrude' and feature['params'].get('body_scope'):
            raise FeatureError('指定了实体范围的切除暂不能阵列或镜像：复制后可能会切到不该切的实体')
        made = ctx.tools[identifier]
        origins = ctx.sources.get(identifier) or []
        refs = ctx.tool_refs.get(identifier, []) if counts[identifier] == 1 else []
        for number, (solid, op) in enumerate(made if isinstance(made, list) else [made]):  # 阵列 / 镜像: 它复制出来的每一份
            parts = solid_parts(solid) if number < len(refs) and refs[number] else ()
            known = {ref: parts[index] for ref, index in refs[number].items()} if parts else None
            origin = origins[number] if number < len(origins) else identifier
            seeds.add(solid, op, feature, origin, known)
    return seeds


MAX_BODY_COPIES = 2000


def _check_copy_count(seeds, count):
    if seeds.mode == 'body' and count * len(seeds) > MAX_BODY_COPIES:
        raise FeatureError(f'一次最多复制 {MAX_BODY_COPIES} 个实体，请减少数量或扩大间距')


def _replicate(body, seeds, transforms, history):
    """把每个工具体按每个变换复制一份, 用它原来的方式并进实体: 加料的攒到一起一次并进去, 再把切除的攒到一起一次切
    (一份一份来的话, 每一份都要和越来越大的实体整个求交一遍: 911 的车身上镜像一套轮子要 15 次、将近 7 秒)。"""
    _check_copy_count(seeds, len(transforms))
    adds, cuts, independent = [], [], []
    batch_new = all(op in ('add', 'new', 'cut') for _, op, _ in seeds)
    counts = Counter(token for token, _ in transforms)
    for token, transform in transforms:
        for number, (solid, op, _) in enumerate(seeds):
            maker = BRepBuilderAPI_Transform(solid, transform, True)
            copy = maker.Shape()
            sources = {(seeds.mode, ref, token): maker.ModifiedShape(part) for ref, part in seeds.refs_of[number].items()
                       if token is not None and counts[token] == 1}
            seeds.made.append((copy, op))
            seeds.origins.append(seeds.origins_of[number])
            seeds.made_sources.append(sources)
            if op == 'cut':
                cuts.append(copy)
            elif op == 'add':
                adds.append(copy)
            elif op == 'new' and batch_new:
                independent.append(copy)
            else:
                body = build.combine(body, copy, op, '阵列', history=history, track_tool=bool(sources))
    if independent:
        body = build.combine(body, _pack_solids(independent), 'new', '阵列', history=history, track_tool=True)
    if adds:
        body = build.combine(body, _pack_solids(adds), 'add', '阵列', history=history,
                             track_tool=any(seeds.made_sources))
    if cuts:
        body = build.combine(body, _pack_solids(cuts), 'cut', '阵列', history=history)
    return body


def _count(params, key):
    count = int(round(_number(params, key)))
    if not 1 <= count <= 500:
        raise FeatureError('数量要在 1 到 500 之间')
    return count


def pattern_linear(body, params, ctx, *, history=None):
    seeds = _seeds(body, params, ctx)
    first, second = _axis(ctx, params.get('axis1', 'X'))[1], _axis(ctx, params.get('axis2', 'Y'))[1]
    count1, count2 = _count(params, 'count1'), _count(params, 'count2')
    step1, step2 = _number(params, 'spacing1'), _number(params, 'spacing2')
    _check_copy_count(seeds, count1 * count2 - 1)
    moves = [((column, row), _translation(first * step1 * column + second * step2 * row))
             for row in range(count2) for column in range(count1) if column or row]
    return _replicate(body, seeds, moves, history)


def pattern_circular(body, params, ctx, *, history=None):
    seeds = _seeds(body, params, ctx)
    origin, direction = _axis(ctx, params.get('axis', 'Z'))
    count, total = _count(params, 'count'), _number(params, 'angle')
    if count < 2:
        return body
    step = total / count if abs(abs(total) - 360.0) < 1e-9 else total / (count - 1)
    moves = []
    for index in range(1, count):
        turn = gp_Trsf()
        turn.SetRotation(gp_Ax1(_pnt(origin), _dir(direction)), math.radians(step * index))
        moves.append((index, turn))
    return _replicate(body, seeds, moves, history)


def mirror(body, params, ctx, *, history=None):
    seeds = _seeds(body, params, ctx)
    origin, _, _, normal = _frame(ctx, params.get('plane', 'YZ'), float(params.get('offset', 0.0)))
    flip = gp_Trsf()
    flip.SetMirror(gp_Ax2(_pnt(origin), _dir(normal)))
    return _replicate(body, seeds, [('mirror', flip)], history)


def pattern_curve(body, params, ctx, *, history=None):
    seeds = _seeds(body, params, ctx)
    adaptor = BRepAdaptor_CompCurve(_path(ctx, params.get('path')))
    count, spacing = _count(params, 'count'), _number(params, 'spacing', least=0.0)
    total = GCPnts_AbscissaPoint.Length_s(adaptor)
    closed = adaptor.Value(adaptor.FirstParameter()).Distance(adaptor.Value(adaptor.LastParameter())) < 1e-6
    if spacing <= 0:
        spacing = total / (count if closed else max(count - 1, 1))
    if spacing * (count - 1) > total + 1e-6:
        raise FeatureError(f'路径不够长：全长 {total:.4g} mm，放不下 {count} 个间距 {spacing:.4g} mm 的实例')

    def at(distance):
        parameter = GCPnts_AbscissaPoint(adaptor, distance, adaptor.FirstParameter()).Parameter()
        point, tangent = gp_Pnt(), gp_Vec()
        adaptor.D1(parameter, point, tangent)
        return point, tangent

    start, heading = at(0.0)
    moves = []
    for index in range(1, count):
        point, tangent = at(min(spacing * index, total))
        move = _translation(_xyz(point) - _xyz(start))
        if params.get('align') and heading.Magnitude() > 1e-9 and tangent.Magnitude() > 1e-9:
            pivot = heading.Crossed(tangent)
            if pivot.Magnitude() > 1e-9:
                turn = gp_Trsf()
                turn.SetRotation(gp_Ax1(start, gp_Dir(pivot)), heading.Angle(tangent))
                move = move.Multiplied(turn)
        moves.append(((params.get('path'), index), move))
    return _replicate(body, seeds, moves, history)


def _seed_center(seeds):
    return _centroid(_pack_solids([solid for solid, _, _ in seeds]) if seeds.mode == 'body' else seeds[0][0])


def _to_spots(body, seeds, spots, history, normal=None):
    """把对象的质心挪到每个位置上 (normal: 只在垂直于它的平面里挪)。"""
    centre = _seed_center(seeds)
    moves = []
    for token, spot in spots:
        shift = np.asarray(spot, dtype=float) - centre
        if normal is not None:
            shift = shift - normal * float(np.dot(shift, normal))
        if np.linalg.norm(shift) > 1e-9:
            moves.append((token, _translation(shift)))
    return _replicate(body, seeds, moves, history)


def pattern_sketch(body, params, ctx, *, history=None):
    sketch = _sketch(ctx, params)
    spots = [((params.get('sketch'), entity) if entity else None, point) for entity, point in _spots(sketch, with_ids=True)]
    return _to_spots(body, _seeds(body, params, ctx), spots, history, sketch.frame[3])


def pattern_table(body, params, ctx, *, history=None):
    seeds = _seeds(body, params, ctx)
    centre = _seed_center(seeds)
    rows = params.get('points') or []
    if not rows:
        raise FeatureError('坐标表是空的')
    spots = [(tuple(map(float, row)), [*row[:2], row[2] if len(row) > 2 else centre[2]]) for row in rows]
    return _to_spots(body, seeds, spots, history)


def pattern_fill(body, params, ctx, *, history=None):
    _need_body(body, '填充阵列')
    sketch = _profile(ctx, params)
    spacing, margin = _number(params, 'spacing', positive=True), _number(params, 'margin', least=0.0)
    loops, _ = sketchgeom.loops(sketch.shapes)
    ring = max((sketchgeom.loop_ring(loop) for loop in loops), key=lambda item: abs(sketchgeom.signed_area(item)))
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    centre = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
    half = math.hypot(max(xs) - min(xs), max(ys) - min(ys)) / 2 + spacing
    turn = math.radians(float(params.get('angle', 0.0)))
    cos, sin = math.cos(turn), math.sin(turn)
    hexagonal = params.get('layout') == 'hex'
    row_step = spacing * (math.sqrt(3) / 2 if hexagonal else 1.0)
    rows, spots = int(half / row_step) + 1, []
    if (2 * rows + 1) * (2 * int(half / spacing) + 3) > 20000:
        raise FeatureError('间距相对边界太小，实例太多')
    for row in range(-rows, rows + 1):
        shift = spacing / 2 if hexagonal and row % 2 else 0.0
        for column in range(-int(half / spacing) - 1, int(half / spacing) + 2):
            x, y = column * spacing + shift, row * row_step
            point = (centre[0] + x * cos - y * sin, centre[1] + x * sin + y * cos)
            if sketchgeom.contains(ring, point) and \
                    min(sketchgeom.dist(point, sketchgeom._nearest_on_segment(point, a, b)) for a, b in zip(ring, ring[1:] + ring[:1])) >= margin:
                spots.append(((params.get('sketch'), params.get('layout', 'square'), column, row), point))
    if not spots:
        raise FeatureError('边界里一个实例也放不下：间距或离边界的距离太大')
    origin, x_dir, y_dir, normal = sketch.frame
    world = [(token, origin + x_dir * x + y_dir * y) for token, (x, y) in spots]
    if params.get('features') or params.get('bodies', []) != []:
        return _to_spots(body, _seeds(body, params, ctx), world, history, normal)
    diameter, reach = _number(params, 'diameter', positive=True), _reach(body)
    holes = [BRepPrimAPI_MakeCylinder(gp_Ax2(_pnt(spot - normal * reach), _dir(normal)), diameter / 2, reach * 2).Shape()
             for _, spot in world]
    return build.combine(body, build._compound(holes), 'cut', '填充阵列', history=history)


def pattern_variable(body, params, ctx):
    seeds = _seeds(body, params, ctx, need=True)
    rows = [row.strip() for row in str(params.get('rows', '')).replace('；', ';').replace('\n', ';').split(';') if row.strip()]
    if not rows:
        raise FeatureError('实例表是空的：每行写 "dx,dy,dz,参数=值,…"，行之间用分号')
    for row in rows:
        parts = [part.strip() for part in row.replace('，', ',').split(',') if part.strip()]
        try:
            shift = [float(part) for part in parts if '=' not in part]
            changes = {part.split('=')[0].strip(): float(part.split('=')[1]) for part in parts if '=' in part}
        except ValueError:
            raise FeatureError(f'实例表这一行看不懂: {row!r}') from None
        if len(shift) != 3:
            raise FeatureError(f'实例表每行开头要有 dx,dy,dz 三个数: {row!r}')
        for _, op, feature in seeds:
            if feature['type'] in MODIFIERS:
                raise FeatureError(f'{feature["name"]} 是阵列 / 镜像，变量阵列只能放造型特征（要按参数重做一遍）')
            unknown = [key for key in changes if key not in feature['params']]
            if unknown:
                raise FeatureError(f'{feature["name"]} 没有参数 {", ".join(unknown)}；它有: {", ".join(feature["params"])}')
            solid = ctx.make(feature['type'], dict(feature['params'], **changes), body)
            body = build.combine(body, _moved(solid, _translation(shift)), op, '变量阵列')
    return body


MODIFIERS = {'thread': thread, 'rib': rib, 'draft': draft, 'shell': shell, 'wrap': wrap, 'split': split,
             'pattern_linear': pattern_linear, 'pattern_circular': pattern_circular, 'mirror': mirror,
             'pattern_curve': pattern_curve, 'pattern_sketch': pattern_sketch, 'pattern_table': pattern_table,
             'pattern_fill': pattern_fill, 'pattern_variable': pattern_variable}
