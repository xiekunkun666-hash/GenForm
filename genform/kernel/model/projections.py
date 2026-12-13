"""Project solid edges and resolve links against the solid before a sketch."""
from __future__ import annotations

import math

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line, GeomAbs_Plane
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp

from ...sketchgeo.base import TINY, length
from ...sketchgeo.fitting import fit_line
from ...sketchgeo.projection import reverse_line, reverse_reference
from ..drawing_refs import topology
from ..occ_compat import _as_edge, _as_face
from .base import CURVE_SEGMENTS
from .faces import linked_face_supports
from .solids import _indexed, _is_empty


def _topology(body, ctx):
    return topology(body, {'supports': linked_face_supports(body, ctx), 'round_faces': ctx.round_faces})


def _shape(curve, frame, approximate):
    origin, x_dir, y_dir, normal = frame
    first, last = curve.FirstParameter(), curve.LastParameter()
    kind = curve.GetType()

    def flat(point):
        local = point.Coord() - origin
        return float(local @ x_dir), float(local @ y_dir)

    if kind == GeomAbs_Line:
        start, end = flat(curve.Value(first)), flat(curve.Value(last))
        return {'type': 'line', 'x1': start[0], 'y1': start[1], 'x2': end[0], 'y2': end[1]}, True, False
    if kind == GeomAbs_Circle:
        circle = curve.Circle()
        facing = float(normal @ circle.Axis().Direction().Coord())
        if abs(facing) >= 1 - 1e-9:
            cx, cy = flat(circle.Location())
            span = last - first
            if abs(span - math.tau) <= 1e-8:
                return {'type': 'circle', 'cx': cx, 'cy': cy, 'r': circle.Radius()}, True, False
            x, y = flat(curve.Value(first if facing > 0 else last))
            angle = math.degrees(math.atan2(y - cy, x - cx)) % 360.0
            return {'type': 'arc', 'cx': cx, 'cy': cy, 'r': circle.Radius(), 'a0': angle,
                    'a1': angle + math.degrees(span)}, True, facing < 0
    if approximate:
        samples = [flat(curve.Value(first + (last - first) * step / CURVE_SEGMENTS)) for step in range(CURVE_SEGMENTS + 1)]
        return fit_line(samples), False, False
    return None, False, False


def _project(edge, index, names, frame, *, approximate=True):
    edge = _as_edge(edge)
    if BRep_Tool.Degenerated_s(edge):
        return None
    shape, exact, reversed_arc = _shape(BRepAdaptor_Curve(edge), frame, approximate)
    if shape is None or length(shape) < TINY:
        return None
    if not exact or names is None or index not in names[3]:
        return shape
    _, vertices, vertex_refs, edge_refs = names
    reference = edge_refs[index]
    if shape['type'] == 'circle':
        return dict(shape, projection_ref=reference)
    start = vertex_refs.get(vertices.FindIndex(TopExp.FirstVertex_s(edge, False)))
    end = vertex_refs.get(vertices.FindIndex(TopExp.LastVertex_s(edge, False)))
    if not start or not end or start == end:
        return shape
    if shape['type'] == 'line' and start > end:
        shape = reverse_line(shape)
        start, end = end, start
    if reversed_arc:
        start, end = end, start
    return dict(shape, projection_ref='/'.join((reference, start, end)))


def candidates(body, ctx, frame, *, linked=True):
    """Return exact geometry where possible, with ephemeral pick IDs and optional persistent links."""
    if _is_empty(body):
        return []
    names = _topology(body, ctx) if linked else None
    edges = names[0] if names is not None else _indexed(body, TopAbs_EDGE)
    found = []
    for index in range(1, edges.Extent() + 1):
        shape = _project(edges.FindKey(index), index, names, frame)
        if shape is not None:
            found.append(dict(shape, source_edge=index - 1))
    return found


def face_loops(body, frame):
    """Only offer outer loops of planar faces parallel to the sketch plane."""
    faces, edges = _indexed(body, TopAbs_FACE), _indexed(body, TopAbs_EDGE)
    loops = {}
    for index in range(1, faces.Extent() + 1):
        face = _as_face(faces.FindKey(index))
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() != GeomAbs_Plane or abs(float(frame[3] @ surface.Plane().Axis().Direction().Coord())) < 1 - 1e-9:
            continue
        wire = BRepTools.OuterWire_s(face)
        if wire.IsNull():
            continue
        members = _indexed(wire, TopAbs_EDGE)
        loop = [edges.FindIndex(members.FindKey(number)) - 1 for number in range(1, members.Extent() + 1)]
        if loop and min(loop) >= 0:
            loops[index - 1] = loop
    return loops


def resolve(shapes, body, ctx, frame):
    """Resolve only the named edges used by this sketch, without mutating the document geometry."""
    needed = [shape['projection_ref'] for shape in shapes if shape.get('projection_ref')]
    if not needed:
        return shapes, []
    names = _topology(body, ctx) if not _is_empty(body) else None
    matched = {}
    if names is not None:
        base_refs = {reference.split('/', 1)[0] for reference in needed if isinstance(reference, str)}
        edges, _, _, edge_refs = names
        for index, reference in edge_refs.items():
            if reference not in base_refs:
                continue
            shape = _project(edges.FindKey(index), index, names, frame, approximate=False)
            if shape is None or not shape.get('projection_ref'):
                continue
            ref = shape['projection_ref']
            matched[ref] = shape
            if shape['type'] == 'line':
                reverse = reverse_reference(ref)
                matched[reverse] = dict(reverse_line(shape), projection_ref=reverse)
    resolved, missing = [], []
    for shape in shapes:
        ref = shape.get('projection_ref')
        if not ref:
            resolved.append(shape)
        elif isinstance(ref, str) and ref in matched and matched[ref]['type'] == shape['type']:
            resolved.append(dict(shape, **matched[ref]))
        else:
            resolved.append(shape)
            missing.append(ref)
    return resolved, missing
