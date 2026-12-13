"""Project solid edges and resolve links against the solid before a sketch."""
from __future__ import annotations

import math

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_BezierCurve, GeomAbs_BSplineCurve, GeomAbs_Circle, GeomAbs_Ellipse, GeomAbs_Line, GeomAbs_Plane
from OCP.GeomConvert import GeomConvert_BSplineCurveToBezierCurve
from OCP.Standard import Standard_Failure
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp

from ...sketchgeo.base import JOIN, STYLE_POINTS, TINY, is_closed, length
from ...sketchgeo.fitting import fit_line
from ...sketchgeo.projection import REVERSIBLE_PROJECTIONS, projection_kind, reverse_projection
from ..drawing_refs import topology
from ..occ_compat import _as_edge, _as_face
from .base import CURVE_SEGMENTS
from .faces import linked_face_supports
from .solids import _indexed, _is_empty


def _topology(body, ctx):
    return topology(body, {'supports': linked_face_supports(body, ctx), 'round_faces': {**ctx.round_faces, **ctx.curve_faces},
                           'profile_tips': ctx.profile_tips})


def _ellipse(conic, radii, first, last, x_dir, y_dir, flat):
    axes = conic.Position()
    basis = np.asarray([axes.XDirection().Coord(), axes.YDirection().Coord()])
    matrix = (np.asarray([x_dir, y_dir]) @ basis.T) * radii
    directions, (major, minor), _ = np.linalg.svd(matrix)
    if minor <= JOIN:
        return None, False
    angle = math.atan2(directions[1, 0], directions[0, 0]) % math.pi
    along = np.array([math.cos(angle), math.sin(angle)])
    across = np.array([-along[1], along[0]])
    cx, cy = flat(conic.Location())
    shape = dict(type='ellipse', cx=cx, cy=cy, rx=float(major), ry=float(minor), angle=math.degrees(angle))
    if abs(last - first - math.tau) <= 1e-8:
        return shape, False
    backwards = float(np.linalg.det(matrix)) < 0
    start = last if backwards else first
    point = matrix @ (math.cos(start), math.sin(start))
    phase = math.degrees(math.atan2(float(across @ point) / minor, float(along @ point) / major)) % 360
    return dict(shape, a0=phase, a1=phase + math.degrees(last - first)), backwards


def _spline(curve, kind, first, last, flat):
    spline = curve.Bezier() if kind == GeomAbs_BezierCurve else curve.BSpline()
    if spline.IsRational() or not 1 <= spline.Degree() < STYLE_POINTS:
        return None
    if kind == GeomAbs_BezierCurve:
        if first != spline.FirstParameter() or last != spline.LastParameter():
            spline = spline.Copy()
            spline.Segment(first, last)
        spans = (spline,)
    else:
        converter = GeomConvert_BSplineCurveToBezierCurve(spline, first, last, 1e-9)
        spans = (converter.Arc(number) for number in range(1, converter.NbArcs() + 1))
    poles, degrees = [], []
    for span in spans:
        poles.extend(list(flat(span.Pole(number))) for number in range(2 if poles else 1, span.NbPoles() + 1))
        degrees.append(span.Degree())
    return dict(type='spline', points=poles, bezier_degrees=degrees) if degrees else None


def _shape(curve, frame, approximate, *, exact_curves=True):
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
    if exact_curves and kind in (GeomAbs_Circle, GeomAbs_Ellipse):
        conic = circle if kind == GeomAbs_Circle else curve.Ellipse()
        radii = (conic.Radius(),) * 2 if kind == GeomAbs_Circle else (conic.MajorRadius(), conic.MinorRadius())
        shape, backwards = _ellipse(conic, radii, first, last, x_dir, y_dir, flat)
        if shape is not None:
            return shape, True, backwards
    if exact_curves and kind in (GeomAbs_BezierCurve, GeomAbs_BSplineCurve):
        try:
            shape = _spline(curve, kind, first, last, flat)
        except (Standard_Failure, RuntimeError):
            shape = None
        if shape is not None:
            return shape, True, False
    if approximate:
        samples = [flat(curve.Value(first + (last - first) * step / CURVE_SEGMENTS)) for step in range(CURVE_SEGMENTS + 1)]
        return fit_line(samples), False, False
    return None, False, False


def _project(edge, index, names, frame, *, approximate=True, exact_curves=True):
    edge = _as_edge(edge)
    if BRep_Tool.Degenerated_s(edge):
        return None
    shape, exact, backwards = _shape(BRepAdaptor_Curve(edge), frame, approximate, exact_curves=exact_curves)
    if shape is None or length(shape) < TINY:
        return None
    if not exact or names is None or index not in names[3]:
        return shape
    _, vertices, vertex_refs, edge_refs = names
    reference = edge_refs[index]
    if is_closed(shape):
        return dict(shape, projection_ref=reference)
    start = vertex_refs.get(vertices.FindIndex(TopExp.FirstVertex_s(edge, False)))
    end = vertex_refs.get(vertices.FindIndex(TopExp.LastVertex_s(edge, False)))
    if not start or not end or start == end:
        return shape
    if backwards:
        start, end = end, start
    linked = dict(shape, projection_ref='/'.join((reference, start, end)))
    return reverse_projection(linked) if shape['type'] in REVERSIBLE_PROJECTIONS and start > end else linked


def candidates(body, ctx, frame, *, linked=True, exact_curves=True):
    """Return exact geometry where possible, with ephemeral pick IDs and optional persistent links."""
    if _is_empty(body):
        return []
    names = _topology(body, ctx) if linked else None
    edges = names[0] if names is not None else _indexed(body, TopAbs_EDGE)
    found = []
    for index in range(1, edges.Extent() + 1):
        shape = _project(edges.FindKey(index), index, names, frame, exact_curves=exact_curves)
        if shape is not None:
            found.append(dict(shape, source_edge=index - 1))
    return found


def face_loops(body, frame):
    """Offer planar outer loops that do not collapse to a line in the sketch plane."""
    faces, edges = _indexed(body, TopAbs_FACE), _indexed(body, TopAbs_EDGE)
    loops = {}
    for index in range(1, faces.Extent() + 1):
        face = _as_face(faces.FindKey(index))
        surface = BRepAdaptor_Surface(face)
        if surface.GetType() != GeomAbs_Plane or abs(float(frame[3] @ surface.Plane().Axis().Direction().Coord())) <= 1e-9:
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
            if shape['type'] in REVERSIBLE_PROJECTIONS:
                reverse = reverse_projection(shape)
                matched[reverse['projection_ref']] = reverse
    resolved, missing = [], []
    for shape in shapes:
        ref = shape.get('projection_ref')
        if not ref:
            resolved.append(shape)
        elif isinstance(ref, str) and ref in matched and projection_kind(matched[ref]) == projection_kind(shape):
            resolved.append(dict(shape, **matched[ref]))
        else:
            resolved.append(shape)
            missing.append(ref)
    return resolved, missing
