"""折线剖切：保留阶梯刀具之后的实体，去掉同一实体上纯粹由转弯产生的投影接缝。"""
from __future__ import annotations

import numpy as np
from OCP.BOPAlgo import BOPAlgo_CellsBuilder
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCP.GeomAbs import GeomAbs_Plane
from OCP.TopAbs import TopAbs_FACE
from OCP.gp import gp_Pnt, gp_Vec

from ..drawing_views import TOL, offset_direction
from .drawing_section import contours
from .model.base import FeatureError
from .model.solids import _indexed, _pack_solids, _rough_bounds, solid_parts
from .occ_compat import _ShapeList, _as_face


JOIN_TOL = 2e-5


def _extent(low, high, axis):
    middle = float(((low + high) / 2) @ axis)
    radius = float(((high - low) / 2) @ np.abs(axis))
    return middle - radius, middle + radius


def _frame(path, parent_frame, flip):
    sx, sy = offset_direction(*path[:2])
    across, up = np.asarray(parent_frame, dtype=float)
    along = across * sx + up * sy
    through = np.cross(across, up)
    toward = np.cross(along, through)
    flat = np.asarray(path) @ np.asarray(((sx, sy), (sy, -sx))).T
    for index in range(1, len(flat)):
        axis = index % 2
        flat[index, axis] = flat[index - 1, axis]
    if flip:
        return (-along, through, -toward), -flat[::-1]
    return (along, through, toward), flat


def _tool(axes, flat, low, high):
    along, through, toward = axes
    left, right = _extent(low, high, along)
    _, near = _extent(low, high, toward)
    start, end = _extent(low, high, through)
    margin = max(1.0, float(np.linalg.norm(high - low)) * 1e-6)
    left = min(left, flat[0, 0]) - margin
    right = max(right, flat[-1, 0]) + margin
    near = max(near, float(flat[:, 1].max())) + margin
    profile = [(left, flat[0, 1]), *flat[1:-1], (right, flat[-1, 1]), (right, near), (left, near)]
    polygon = BRepBuilderAPI_MakePolygon()
    for advance, depth in profile:
        position = advance * along + depth * toward + (start - margin) * through
        polygon.Add(gp_Pnt(*position.tolist()))
    polygon.Close()
    if not polygon.IsDone():
        raise FeatureError('无法构造折线剖切面')
    face = BRepBuilderAPI_MakeFace(polygon.Wire())
    if not face.IsDone():
        raise FeatureError('无法构造折线剖切面')
    return BRepPrimAPI_MakePrism(face.Face(), gp_Vec(*(through * (end - start + 2 * margin)).tolist())).Shape()


def _shapes(*items):
    shapes = _ShapeList()
    for item in items:
        shapes.Append(item)
    return shapes


def _split(solid, tool, toward):
    work = BOPAlgo_CellsBuilder()
    args = _shapes(solid, tool)
    work.SetArguments(args)
    work.SetRunParallel(True)
    work.SetNonDestructive(True)
    work.SetUseOBB(True)
    work.Perform()
    if work.HasErrors():
        raise FeatureError('折线剖切实体失败')
    work.AddToResult(_shapes(solid), _shapes(tool))
    back = solid_parts(work.Shape())
    work.RemoveAllFromResult()
    work.AddToResult(args, _shapes())
    front = _indexed(work.Shape(), TopAbs_FACE)
    caps = []
    for piece in back:
        faces = _indexed(piece, TopAbs_FACE)
        for index in range(1, faces.Extent() + 1):
            face = faces.FindKey(index)
            if front.Contains(face):
                surface = BRepAdaptor_Surface(_as_face(face))
                if surface.GetType() == GeomAbs_Plane and abs(surface.Plane().Axis().Direction().Coord() @ toward) > 1 - TOL:
                    caps.append(face)
    return back, caps


def _merged(ranges):
    merged = []
    for low, high in sorted(ranges):
        if merged and low <= merged[-1][1] + JOIN_TOL:
            merged[-1] = merged[-1][0], max(high, merged[-1][1])
        else:
            merged.append((low, high))
    return merged


def _joins(regions, jogs):
    """只有同一实体的相邻切面两边都有材料，才把它们在折点共用的那段线去掉。"""
    for advance in jogs:
        before, after = [], []
        for _, rings in regions:
            walks = [point[0] for ring in rings for point in ring]
            if max(walks) <= advance + JOIN_TOL and min(walks) < advance - JOIN_TOL:
                side = before
            elif min(walks) >= advance - JOIN_TOL and max(walks) > advance + JOIN_TOL:
                side = after
            else:
                continue
            for ring in rings:
                for first, last in zip(ring, ring[1:]):
                    if max(abs(first[0] - advance), abs(last[0] - advance)) <= JOIN_TOL:
                        side.append(tuple(sorted((first[1], last[1]))))
        spans = [(max(start, low), min(end, high)) for start, end in _merged(before) for low, high in _merged(after)
                 if min(end, high) - max(start, low) > JOIN_TOL]
        if spans:
            yield advance, spans


def cut(shape, parent_frame, spec, low, high, sample, *, components=None):
    axes, flat = _frame(spec['path'], parent_frame, spec['flip'])
    along, through, toward = axes
    frame = along, through
    tool = _tool(axes, flat, low, high)
    jogs = flat[1:-1:2, 0].tolist()
    min_depth, max_depth = float(flat[:, 1].min()), float(flat[:, 1].max())
    kept, hatch, seams = {}, [], {}
    for index, (part, product) in enumerate((components or {None: shape}).items()):
        for body, solid in enumerate(solid_parts(product)):
            key = part, body
            lower, upper = _extent(*[np.asarray(corner) for corner in _rough_bounds(solid)], toward)
            if upper < min_depth - TOL:
                kept[key] = solid
                continue
            if lower > max_depth + TOL:
                continue
            back, caps = _split(solid, tool, toward)
            if back:
                kept[key] = _pack_solids(back)
            regions = contours([(index if components else body, face) for face in caps], frame, sample)
            hatch.extend(regions)
            if joins := list(_joins(regions, jogs)):
                seams[key] = joins
    if not hatch:
        raise FeatureError('剖切线没有穿过实体')
    return _pack_solids(list(kept.values())), frame, hatch, kept, seams


def trim(lines, seams):
    if not seams:
        return lines
    result = []
    for line in lines:
        kept = []
        for first, last in zip(line, line[1:]):
            intervals = next((spans for advance, spans in seams
                              if max(abs(first[0] - advance), abs(last[0] - advance)) <= JOIN_TOL), ())
            if not intervals or abs(first[1] - last[1]) <= JOIN_TOL:
                spans = [(first, last)]
            else:
                low, high = sorted((first[1], last[1]))
                spans = []
                for start, end in intervals:
                    if start > high:
                        break
                    if end <= low:
                        continue
                    if start - low > JOIN_TOL:
                        spans.append(((first[0], low), (first[0], start)))
                    low = max(low, end)
                if high - low > JOIN_TOL:
                    spans.append(((first[0], low), (first[0], high)))
                if first[1] > last[1]:
                    spans = [(finish, begin) for begin, finish in reversed(spans)]
            for begin, finish in spans:
                if kept and kept[-1] == begin:
                    kept.append(finish)
                else:
                    kept = [begin, finish]
                    result.append(kept)
        if len(line) == 1:
            result.append(line)
    return result
