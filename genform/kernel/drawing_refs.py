"""用消隐后的可见边把标注的位置对应到当前实体。"""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.GeomAbs import GeomAbs_Circle
from OCP.HLRAlgo import HLRAlgo_EdgeIterator
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_VERTEX
from OCP.TopExp import TopExp

from .model.solids import _indexed
from .occ_compat import _as_edge


def _digest(data):
    return hashlib.sha256(json.dumps(data, separators=(',', ':')).encode('utf-8')).hexdigest()


def point_key(x, y):
    return tuple(round(float(value), 5) + 0.0 for value in (x, y))


def circle_key(x, y, radius):
    return tuple(round(float(value), 3) + 0.0 for value in (x, y, radius))


def _unique_names(groups, minimum, kind):
    labels = {index: tuple(sorted(refs)) for index, refs in groups.items() if len(refs) >= minimum and all(refs)}
    uses = Counter(labels.values())
    return {index: 'model:' + _digest((kind, key)) for index, key in labels.items() if uses[key] == 1}


def topology(shape, record):
    """用相交的特征面命名顶点和边，同一个名字只准指向一个实体元素。"""
    names = defaultdict(list)
    for index, support in (record.get('supports') or {}).items():
        ref = support['ref']
        names[index].append(('cap', ref['feature'], ref['cap']) if 'cap' in ref else ('side', ref['feature'], ref['edge']))
    for ref, indices in (record.get('round_faces') or {}).items():
        for index in indices:
            names[index].append(ref)
    if not names:
        return None
    counts = Counter(ref for refs in names.values() for ref in refs)
    edges, vertices = _indexed(shape, TopAbs_EDGE), _indexed(shape, TopAbs_VERTEX)
    face_map = _indexed(shape, TopAbs_FACE)
    vertex_groups, edge_groups = defaultdict(list), defaultdict(list)
    for index in range(1, face_map.Extent() + 1):
        face = face_map.FindKey(index)
        refs = names[index - 1]
        ref = refs[0] if len(refs) == 1 and counts[refs[0]] == 1 else None
        for kind, mapping, groups in ((TopAbs_VERTEX, vertices, vertex_groups), (TopAbs_EDGE, edges, edge_groups)):
            members = _indexed(face, kind)
            for number in range(1, members.Extent() + 1):
                groups[mapping.FindIndex(members.FindKey(number))].append(ref)
    vertex_names = _unique_names(vertex_groups, 3, 'vertex')
    profile_vertices = defaultdict(list)
    for source, index in (record.get('profile_tips') or {}).items():
        refs = vertex_groups.get(index, ())
        if index not in vertex_names and len(refs) >= 3 and all(refs):
            profile_vertices[index].append(source)
    vertex_names.update(_unique_names(profile_vertices, 1, 'profile_vertex'))
    return edges, vertices, vertex_names, _unique_names(edge_groups, 2, 'rim')


def visible_anchors(algo, topology, frame, ends, circles):
    """原边的可见区间可以区分投影重合的正反两面，也能排除消隐算法切出来的新端点。"""
    edges, vertices, vertex_refs, edge_refs = topology
    x_dir, y_dir = frame
    normal = np.cross(x_dir, y_dir)
    data = algo.DataStructure()
    items, mapping = data.EDataArray(), data.EdgeMap()
    point_sources, round_sources = defaultdict(set), defaultdict(set)
    iterator = HLRAlgo_EdgeIterator()

    def flat(point):
        coords = point.Coord()
        return float(x_dir @ coords), float(y_dir @ coords)

    for index in range(1, mapping.Extent() + 1):
        visible = items.Value(index)
        if visible.Vertical() or visible.Rg1Line() or visible.RgNLine() or visible.Status().AllHidden():
            continue
        edge = _as_edge(mapping.FindKey(index))
        source = edges.FindIndex(edge)
        if BRep_Tool.Degenerated_s(edge):
            continue
        curve = BRepAdaptor_Curve(edge)
        first, last = curve.FirstParameter(), curve.LastParameter()
        if curve.GetType() == GeomAbs_Circle:
            circle = curve.Circle()
            if abs(float(normal @ circle.Axis().Direction().Coord())) >= 1 - 1e-9:
                key = circle_key(*flat(circle.Location()), circle.Radius())
                if key in circles:
                    round_sources[key].add(source)
        geometry = visible.Geometry()
        iterator.InitVisible(visible.Status())
        spans = []
        while iterator.MoreVisible():
            start, tol_start, stop, tol_stop = iterator.Visible()
            spans.append((start - tol_start, stop + tol_stop))
            iterator.NextVisible()
        for param, vertex in ((first, TopExp.FirstVertex_s(edge)), (last, TopExp.LastVertex_s(edge))):
            projected = geometry.Parameter2d(param)
            if vertex.IsNull() or not any(start <= projected <= stop for start, stop in spans):
                continue
            point = point_key(*flat(curve.Value(param)))
            if point in ends:
                point_sources[point].add(vertices.FindIndex(vertex) if source else 0)

    def select(sources, refs):
        chosen = {}
        for key, found in sources.items():
            if len(found) == 1 and (index := next(iter(found))) in refs:
                chosen[key] = refs[index]
        return chosen

    return select(point_sources, vertex_refs), select(round_sources, edge_refs)


def anchors(visible, hidden, circles, ends, linked_points, linked_rounds):
    """没有稳定来源时，只在投影保持原样时沿用标注。"""
    stamp = None

    def canon(lines):
        return sorted(min(tuple(line), tuple(reversed(line))) for line in lines)

    def snapshot(kind, coords):
        nonlocal stamp
        if stamp is None:
            stamp = _digest((canon(visible), canon(hidden), sorted(circles)))
        return 'projection:' + _digest((stamp, kind, coords))

    points = {point: {linked_points.get(point)} for point in ends}
    rounds = []
    for x, y, radius, full in circles:
        key, center = circle_key(x, y, radius), point_key(x, y)
        ref = linked_rounds.get(key) or snapshot('round', (*key, full))
        rounds.append(ref)
        points.setdefault(center, set()).add('center:' + ref)
    snaps = [(point, next(iter(refs)) if len(refs) == 1 and None not in refs else snapshot('point', point))
             for point, refs in sorted(points.items())]
    return snaps, rounds
