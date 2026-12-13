"""在剖切面处分割实体，送背面一侧做消隐；只有真正切开的面生成剖面线。"""
from __future__ import annotations

from collections import defaultdict

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepTools import BRepTools_WireExplorer
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_WIRE
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

from ..drawing_views import TOL
from .drawing_refs import point_key
from .model.base import FeatureError
from .model.solids import _boolean, _indexed, _pack_solids, _rough_bounds, solid_parts
from .occ_compat import TopTools_IndexedMapOfShape, _as_wire
from .ops.helpers import _centroid


def cut(shape, parent_frame, spec, low, high, *, components=None):
    """→ 剩下的实体、剖视相机坐标、各剖面和裁后零件。"""
    across, up = (np.asarray(vector, dtype=float) for vector in parent_frame)
    start = across * spec['a'][0] + up * spec['a'][1]
    delta = np.subtract(spec['b'], spec['a'], dtype=float)
    delta /= np.linalg.norm(delta)
    along = across * delta[0] + up * delta[1]
    if spec['flip']:
        along = -along
    up = np.cross(across, up)
    normal = np.cross(along, up)
    middle = (low + high) / 2
    distance = float((middle - start) @ normal)
    if abs(distance) >= float((high - low) @ np.abs(normal)) / 2 - TOL:
        raise FeatureError('剖切线没有穿过实体')
    center = middle - normal * distance
    reach = float(np.linalg.norm(high - low)) + 1.0
    plane = gp_Pln(gp_Pnt(*center.tolist()), gp_Dir(*normal.tolist()))
    tool = BRepBuilderAPI_MakeFace(plane, -reach, reach, -reach, reach).Face()
    kept, caps = defaultdict(list), []
    if components:
        groups = list(components)
        bodies = [(number, solid) for number, part in enumerate(components.values()) for solid in solid_parts(part)]
    else:
        groups = []
        bodies = list(enumerate(solid_parts(shape)))
    positive = normal >= 0
    for body_index, solid in bodies:
        if len(bodies) > 1:
            lower, upper = _rough_bounds(solid)
            if (np.where(positive, upper, lower) - center) @ normal < -TOL:
                kept[body_index].append(solid)
                continue
            if (np.where(positive, lower, upper) - center) @ normal > TOL:
                continue
        pieces = solid_parts(_boolean(BRepAlgoAPI_Splitter, solid, tool, '剖切实体'))
        back, front = [], []
        for piece in pieces:
            (back if (_centroid(piece) - center) @ normal < 0 else front).append(piece)
        if back:
            kept[body_index].extend(back)
        exposed = TopTools_IndexedMapOfShape()
        for piece in front:
            faces = _indexed(piece, TopAbs_FACE)
            for index in range(1, faces.Extent() + 1):
                exposed.Add(faces.FindKey(index))
        for piece in back:
            faces = _indexed(piece, TopAbs_FACE)
            for index in range(1, faces.Extent() + 1):
                face = faces.FindKey(index)
                if exposed.Contains(face):
                    caps.append((body_index, face))
    if not caps:
        raise FeatureError('剖切线没有穿过实体')
    members = {groups[number]: _pack_solids(solids) for number, solids in kept.items()} if groups else None
    return _pack_solids([solid for solids in kept.values() for solid in solids]), (along, up), caps, members


def contours(caps, frame, sample):
    """按线框的拓扑顺序采样，保留截面的外圈和孔圈。"""
    across, up = frame
    result = []
    for body_index, face in caps:
        wires = _indexed(face, TopAbs_WIRE)
        rings = []
        for index in range(1, wires.Extent() + 1):
            walk = BRepTools_WireExplorer(_as_wire(wires.FindKey(index)))
            points = []
            while walk.More():
                edge = walk.Current()
                if not BRep_Tool.Degenerated_s(edge):
                    curve = BRepAdaptor_Curve(edge)
                    sampled = sample(curve, curve.FirstParameter(), curve.LastParameter())
                    if edge.Orientation() == TopAbs_REVERSED:
                        sampled.reverse()
                    for sample_point in sampled:
                        coords = sample_point.Coord()
                        flat = point_key(across @ coords, up @ coords)
                        if not points or flat != points[-1]:
                            points.append(flat)
                walk.Next()
            if len(points) >= 3:
                if points[-1] != points[0]:
                    points.append(points[0])
                rings.append(points)
        if rings:
            result.append((body_index, rings))
    return result
