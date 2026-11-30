"""Wing-only beam check in N and mm; no 3-D joint or airframe analysis.

STEP: --step wing_chassis.step [--root-y 10] [--stations 12 20 34 68 92 120 142]
Use --wing-only for a dedicated STEP without the fused-airframe envelope filter.
JSON: --sections-json sections.json --side positive (omit --side to check both).
Input schema: {"sections": [{"y_mm": 12, "outer_xz_mm": [[x,z], ...],
                             "holes_xz_mm": [[[x,z], ...], ...]}]}.
Rings may be open or explicitly closed; y is signed, and dimensions are mm.
An optional --export-sections PATH writes the same schema from accepted sections.
The result goes to stdout, or use --output PATH. Use --self-test for checks.
"""

from argparse import ArgumentParser
from dataclasses import dataclass
import json
from math import degrees, pi, tanh
from pathlib import Path
import sys

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve
from shapely.geometry import Polygon
from shapely.geometry.polygon import orient
from shapely.validation import explain_validity


SEMISPAN = 145.0
ROOT_CHORD = 47.1
TIP_CHORD = 29.0
TIP_LE = 8.2
CHORD_PLANE_Z = 4.5
POD_Y = 52.0
GRAVITY = 9.80665
CHORD_SLOPE = (TIP_CHORD - ROOT_CHORD) / SEMISPAN
GAUSS_POINTS, GAUSS_WEIGHTS = np.polynomial.legendre.leggauss(12)


@dataclass(frozen=True)
class Section:
    y_mm: float
    polygon: Polygon

    def rings_json(self):
        return {
            'y_mm': self.y_mm,
            'outer_xz_mm': list(self.polygon.exterior.coords)[:-1],
            'holes_xz_mm': [list(ring.coords)[:-1] for ring in self.polygon.interiors],
        }


def checked_polygon(outer, holes=()):
    rings = []
    for ring in (outer, *holes):
        points = np.asarray(ring, dtype=float)
        if points.ndim != 2 or points.shape[1] != 2 or not np.all(np.isfinite(points)):
            raise ValueError('Each section ring must contain finite [x,z] pairs')
        if len(points) >= 2:
            points = points[np.r_[True, np.any(np.diff(points, axis=0), axis=1)]]
            if np.array_equal(points[0], points[-1]):
                points = points[:-1]
        if len(points) < 3:
            raise ValueError('A section ring needs at least three distinct points')
        rings.append(points)
    polygon = Polygon(rings[0], rings[1:])
    if not polygon.is_valid or polygon.area <= 0 or polygon.minimum_clearance <= 1e-8:
        raise ValueError(f'Invalid or unresolved section polygon: {explain_validity(polygon)}')
    return orient(polygon, sign=1.0)


def read_sections(path):
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    return [Section(float(row['y_mm']), checked_polygon(row['outer_xz_mm'], row.get('holes_xz_mm', [])))
            for row in data['sections']]


def read_step(path):
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or not reader.TransferRoots():
        raise ValueError(f'Could not read STEP solids: {path}')
    shape = reader.OneShape()
    if not TopExp_Explorer(shape, TopAbs_SOLID).More():
        raise ValueError(f'STEP contains no solids: {path}')
    return shape


def wire_points(face, wire, tolerance):
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GCPnts import GCPnts_QuasiUniformDeflection
    from OCP.TopAbs import TopAbs_REVERSED

    points = []
    edges = BRepTools_WireExplorer(wire, face)
    join_tolerance = min(0.005, tolerance * 0.25)
    while edges.More():
        edge = edges.Current()
        edges.Next()
        if BRep_Tool.Degenerated_s(edge):
            continue
        curve = BRepAdaptor_Curve(edge)
        sampler = GCPnts_QuasiUniformDeflection(curve, tolerance)
        if not sampler.IsDone():
            raise ValueError('Could not sample a section edge')
        samples = [sampler.Value(index) for index in range(1, sampler.NbPoints() + 1)]
        coords = [(point.X(), point.Z()) for point in samples]
        if edge.Orientation() == TopAbs_REVERSED:
            coords.reverse()
        if points and np.linalg.norm(np.subtract(points[-1], coords[0])) > join_tolerance:
            raise ValueError('Discontinuous STEP section wire')
        points.extend(coords[1:] if points else coords)
    if not points or np.linalg.norm(np.subtract(points[-1], points[0])) > join_tolerance:
        raise ValueError('Unclosed STEP section wire')
    return points[:-1]


def cut_section(shape, signed_y, tolerance, wing_only):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_FACE, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

    as_face = getattr(TopoDS, 'Face_s', None) or TopoDS.Face
    as_wire = getattr(TopoDS, 'Wire_s', None) or TopoDS.Wire
    plane = gp_Pln(gp_Pnt(0, signed_y, 0), gp_Dir(0, 1, 0))
    blade = BRepBuilderAPI_MakeFace(plane, -20, 20, -5, 55).Face()
    common = BRepAlgoAPI_Common(shape, blade)
    if not common.IsDone():
        raise ValueError('OCC solid-plane intersection failed')
    candidates = []
    faces = TopExp_Explorer(common.Shape(), TopAbs_FACE)
    chord = ROOT_CHORD + CHORD_SLOPE * abs(signed_y)
    leading = TIP_LE * abs(signed_y) / SEMISPAN
    while faces.More():
        face = as_face(faces.Current())
        faces.Next()
        outer = BRepTools.OuterWire_s(face)
        points = wire_points(face, outer, tolerance)
        min_x, min_z = np.min(points, axis=0)
        max_x, max_z = np.max(points, axis=0)
        if not wing_only and not (
            min_x >= leading - 0.75 and max_x <= leading + chord + 0.75
            and max_x - min_x >= 0.85 * chord
            and min_z >= CHORD_PLANE_Z - 0.16 * chord
            and max_z <= CHORD_PLANE_Z + 0.16 * chord
        ):
            continue
        holes = []
        wires = TopExp_Explorer(face, TopAbs_WIRE)
        while wires.More():
            wire = as_wire(wires.Current())
            wires.Next()
            if not wire.IsSame(outer):
                holes.append(wire_points(face, wire, tolerance))
        candidates.append(checked_polygon(points, holes))
    if len(candidates) != 1:
        raise ValueError(f'Expected one connected wing section, found {len(candidates)}')
    return Section(signed_y, candidates[0])


def bending_properties(polygon):
    center = np.array(polygon.centroid.coords[0])
    ixx, izz, ixz = 0.0, 0.0, 0.0
    for ring in (polygon.exterior, *polygon.interiors):
        longitude, height = (np.asarray(ring.coords) - center).T
        xx, xn = longitude[:-1], longitude[1:]
        zz, zn = height[:-1], height[1:]
        cross = xx * zn - xn * zz
        ixx += np.sum(cross * (zz**2 + zz * zn + zn**2)) / 12
        izz += np.sum(cross * (xx**2 + xx * xn + xn**2)) / 12
        ixz += np.sum(cross * (2 * xx * zz + xx * zn + xn * zz + 2 * xn * zn)) / 24
    effective = ixx - ixz**2 / izz
    if not effective > 0:
        raise ValueError('Section has no positive unsymmetric bending inertia')
    outline = np.asarray(polygon.exterior.coords) - center
    stress_lever = np.max(np.abs(outline[:, 1] - ixz / izz * outline[:, 0]))
    return {
        'area_mm2': polygon.area, 'centroid_xz_mm': center.tolist(),
        'ixx_mm4': float(ixx), 'izz_mm4': float(izz), 'ixz_mm4': float(ixz),
        'vertical_bending_i_mm4': float(effective),
        'max_skin_stress_per_n_mm_moment_per_mm3': float(stress_lever / effective),
        'enclosed_hole_areas_mm2': [Polygon(ring).area for ring in polygon.interiors],
    }


def torsion_fem(gmsh, boundaries, hole_areas):
    node_tags, coordinates, _ = gmsh.model.mesh.getNodes()
    order = np.argsort(node_tags)
    node_tags = node_tags[order]
    xy = coordinates.reshape(-1, 3)[order, :2]
    element_types, _, connectivity = gmsh.model.mesh.getElements(2)
    if list(element_types) != [2]:
        raise ValueError('Section mesher did not return linear triangles')
    triangles = np.searchsorted(node_tags, connectivity[0]).reshape(-1, 3)
    vertices = xy[triangles]
    doubled_area = np.abs(
        (vertices[:, 1, 0] - vertices[:, 0, 0]) * (vertices[:, 2, 1] - vertices[:, 0, 1])
        - (vertices[:, 2, 0] - vertices[:, 0, 0]) * (vertices[:, 1, 1] - vertices[:, 0, 1])
    )
    if not np.all(doubled_area > 0):
        raise ValueError('Section mesh contains a degenerate triangle')
    delta = np.roll(vertices, -1, axis=1) - np.roll(vertices, -2, axis=1)
    local_stiffness = np.einsum('mik,mjk->mij', delta, delta) / (2 * doubled_area[:, None, None])
    labels = np.full(len(xy), -1, dtype=int)
    for boundary_number, line_tags in enumerate(boundaries):
        for line_tag in line_tags:
            tags, _, _ = gmsh.model.mesh.getNodes(1, line_tag, includeBoundary=True)
            indices = np.searchsorted(node_tags, tags)
            if np.any((labels[indices] != -1) & (labels[indices] != boundary_number)):
                raise ValueError('Section mesh boundaries touch')
            labels[indices] = boundary_number
    dofs = labels - 1
    interior = labels == -1
    dofs[interior] = len(hole_areas) + np.arange(np.count_nonzero(interior))
    local_dofs = dofs[triangles]
    rows = np.broadcast_to(local_dofs[:, :, None], local_stiffness.shape).ravel()
    cols = np.broadcast_to(local_dofs[:, None, :], local_stiffness.shape).ravel()
    mask = (rows >= 0) & (cols >= 0)
    count = len(hole_areas) + np.count_nonzero(interior)
    if count == 0:
        return 0.0, len(triangles), float(sum(doubled_area) / 2)
    stiffness = coo_matrix((local_stiffness.ravel()[mask], (rows[mask], cols[mask])),
                          shape=(count, count)).tocsr()
    rhs = np.zeros(count)
    rhs[:len(hole_areas)] = 2 * np.asarray(hole_areas)
    active = local_dofs >= 0
    np.add.at(rhs, local_dofs[active], np.broadcast_to(doubled_area[:, None] / 3, local_dofs.shape)[active])
    solution = spsolve(stiffness, rhs)
    return float(rhs @ solution), len(triangles), float(np.sum(doubled_area) / 2)


class SectionMesher:
    """P1 Prandtl solve: -laplacian(phi)=2, phi=0 outside, one free constant per hole.

    Each hole DOF adds 2*A_hole to the weak-form load to enforce single-valued
    warping. J is 2*(integral(phi) + sum(A_hole*phi_hole)), i.e. rhs @ phi.
    """

    def __enter__(self):
        import gmsh

        self.gmsh = gmsh
        gmsh.initialize([], readConfigFiles=False)
        gmsh.option.setNumber('General.Terminal', 0)
        gmsh.option.setNumber('General.NumThreads', 1)
        gmsh.option.setNumber('Mesh.Algorithm', 6)
        gmsh.option.setNumber('Mesh.ElementOrder', 1)
        return self

    def __exit__(self, *_):
        self.gmsh.finalize()

    def torsion(self, polygon, size, refinements, tolerance):
        gmsh = self.gmsh
        gmsh.clear()
        gmsh.model.add('wing_xz')
        gmsh.option.setNumber('Mesh.MeshSizeMax', size)
        gmsh.option.setNumber('Mesh.MeshSizeFromCurvature', 0)
        geometry = gmsh.model.geo
        boundaries, loops = [], []
        for ring in (polygon.exterior, *polygon.interiors):
            points = [geometry.addPoint(xx, zz, 0, size) for xx, zz in list(ring.coords)[:-1]]
            lines = [geometry.addLine(start, end) for start, end in zip(points, points[1:] + points[:1])]
            boundaries.append(lines)
            loops.append(geometry.addCurveLoop(lines))
        geometry.addPlaneSurface(loops)
        geometry.synchronize()
        gmsh.model.mesh.generate(2)
        hole_areas = [Polygon(ring).area for ring in polygon.interiors]
        history = []
        change = None
        for level in range(refinements + 1):
            if level:
                gmsh.model.mesh.refine()
            torsion_j, count, area = torsion_fem(gmsh, boundaries, hole_areas)
            if not np.isfinite(torsion_j) or not np.isclose(area, polygon.area, rtol=1e-7, atol=1e-8):
                raise ValueError('Invalid torsion solution or mesh area does not match the section')
            if history and torsion_j > 0:
                change = abs(torsion_j - history[-1]['j_mm4']) / torsion_j
            history.append({'j_mm4': torsion_j, 'triangles': count})
            if change is not None and change <= tolerance:
                break
        return {
            'j_mm4': torsion_j, 'last_relative_change': change, 'refinements': history,
            'converged': change is not None and torsion_j > 0 and change <= tolerance,
        }


def span_integral(stations, function):
    start, end = np.asarray(stations[:-1]), np.asarray(stations[1:])
    half = (end - start) / 2
    points = (start + half)[:, None] + half[:, None] * GAUSS_POINTS
    return float(np.sum(half * (function(points) @ GAUSS_WEIGHTS)))


def lift_resultants(y, total_lift):
    fraction = np.asarray(y) / SEMISPAN
    sine = np.sqrt(np.maximum(0, 1 - fraction**2))
    q0 = 2 * total_lift / (pi * SEMISPAN)
    shear = q0 * SEMISPAN / 2 * (np.arctan2(sine, fraction) - fraction * sine)
    moment = q0 * SEMISPAN**2 / 3 * sine**3 - y * shear
    return shear, moment


def beam_cases(rows, args, side_sign):
    ys = np.array([abs(row['y_mm']) for row in rows])
    root = args.root_y
    if ys[0] - root > args.max_root_gap or SEMISPAN - ys[-1] > args.max_tip_gap:
        raise ValueError(f'Section coverage {ys[0]:g}–{ys[-1]:g} mm exceeds allowed root/tip gaps')
    stations = np.unique(np.r_[root, ys, SEMISPAN])
    inertia = np.array([row['vertical_bending_i_mm4'] for row in rows])
    stress_factor = np.array([row['max_skin_stress_per_n_mm_moment_per_mm3'] for row in rows])
    stress_points = np.unique(np.r_[np.linspace(root, SEMISPAN, 4001), ys])
    torsion_ok = all(row['torsion'].get('converged', False) for row in rows)
    if torsion_ok:
        torsion_j = np.array([row['torsion']['j_mm4'] for row in rows])
    shear_modulus = args.young_mpa / (2 * (1 + args.poisson))
    arm_fraction = args.load_fraction - args.axis_fraction
    cases = []
    for load_factor in args.load_factors:
        total = (args.mass_g / 1000) * GRAVITY * load_factor
        root_shear, root_moment = lift_resultants(root, total)

        def torque(y):
            shear, moment = lift_resultants(y, total)
            return -side_sign * arm_fraction * ((ROOT_CHORD + CHORD_SLOPE * y) * shear + CHORD_SLOPE * moment)

        stresses = np.abs(lift_resultants(stress_points, total)[1]) * np.interp(stress_points, ys, stress_factor)
        peak = np.argmax(stresses)
        case = {
            'load_factor_g': load_factor, 'total_vertical_elliptical_lift_n': total,
            'root_shear_n': float(root_shear), 'root_bending_moment_n_mm': float(root_moment),
            'root_torque_about_local_outboard_axis_n_mm': float(torque(root)),
            'root_skin_normal_stress_mpa_abs': float(abs(root_moment) * stress_factor[0]),
            'peak_skin_normal_stress_mpa_abs': float(stresses[peak]),
            'peak_skin_stress_y_abs_mm': float(stress_points[peak]),
            'tip_bending_deflection_up_mm': span_integral(stations, lambda y: (
                lift_resultants(y, total)[1] * (SEMISPAN - y) / (args.young_mpa * np.interp(y, ys, inertia))
            )),
            'tip_twist_about_local_outboard_axis_deg': None,
        }
        if torsion_ok:
            case['tip_twist_about_local_outboard_axis_deg'] = degrees(span_integral(
                stations, lambda y: torque(y) / (shear_modulus * np.interp(y, ys, torsion_j))))
        cases.append(case)
    return cases, {
        'root_property_extrapolation_mm': float(ys[0] - root),
        'tip_property_extrapolation_mm': float(SEMISPAN - ys[-1]),
        'largest_sample_gap_mm': float(np.max(np.diff(ys))),
        'section_torsion_converged_at_all_stations': torsion_ok,
    }


def self_test():
    rectangle = checked_polygon([(0, 0), (8, 0), (8, 3), (0, 3)])
    props = bending_properties(rectangle)
    assert np.isclose(props['area_mm2'], 24) and np.isclose(props['ixx_mm4'], 18)
    length, force, modulus = 60, 3, 1500
    exact_deflection = force * length**3 / (3 * modulus * 18)
    deflection = span_integral([0, 23, length], lambda y: force * (length - y)**2 / (modulus * props['ixx_mm4']))
    assert np.isclose(deflection, exact_deflection)
    shear, moment = lift_resultants(0, 4)
    assert np.isclose(shear, 2) and np.isclose(moment, 8 * SEMISPAN / (3 * pi))
    angles = np.linspace(0, 2 * pi, 192, endpoint=False)
    circle = np.column_stack((np.cos(angles), np.sin(angles)))
    annulus = checked_polygon(5 * circle, [4.5 * circle])
    box = checked_polygon([(0, 0), (20, 0), (20, 10), (0, 10)], [
        [(0.25, 0.25), (6.75, 0.25), (6.75, 9.75), (0.25, 9.75)],
        [(7, 0.25), (19.75, 0.25), (19.75, 9.75), (7, 9.75)],
    ])
    box_cell_areas = 9.75 * np.array([6.75, 13.0])
    box_resistance = np.array([[2 * (6.75 + 9.75), -9.75], [-9.75, 2 * (13.0 + 9.75)]]) / 0.25
    box_bredt_j = float(4 * box_cell_areas @ np.linalg.solve(box_resistance, box_cell_areas))
    rectangle_j = 8 * 3**3 / 3 * (1 - 192 * 3 / (pi**5 * 8) * sum(
        tanh(index * pi * 8 / (2 * 3)) / index**5 for index in range(1, 60, 2)))
    outcomes = {'rectangle_area_mm2': props['area_mm2'], 'rectangle_ixx_mm4': props['ixx_mm4'],
                'cantilever_deflection_mm': deflection, 'cantilever_exact_mm': exact_deflection}
    with SectionMesher() as mesher:
        for name, polygon, reference, allowance in (
            ('solid_rectangle', rectangle, rectangle_j, 0.008),
            ('annulus', annulus, pi / 2 * (5**4 - 4.5**4), 0.007),
            ('asymmetric_two_cell_box_vs_thin_wall', box, box_bredt_j, 0.03),
        ):
            numeric = mesher.torsion(polygon, 0.5, 3, 0.004)
            error = abs(numeric['j_mm4'] - reference) / reference
            assert numeric['converged'] and error < allowance, (name, numeric, reference, error)
            outcomes[name] = {'reference_j_mm4': reference, 'relative_error': error, **numeric}
    return outcomes


def analyze(args):
    signs = {'positive': (1,), 'negative': (-1,), 'both': (1, -1)}[args.side]
    rejected = []
    if args.step:
        shape = read_step(args.step)
        locations = args.stations or sorted(set([
            args.root_y, *(args.root_y + offset for offset in (2, 5, 9, 14, 20)),
            14.5, 16, 18, 19.5, 20.5, 21.5, 22.5, 23.5, 24, 33, 38, 42, 48, 52, 57, 61, 65, 72,
            81.9, 82.5, 83.2, 84, 84.8, 85.5, 86.1, 98, 112, 125, 136, 142, 144.5,
        ]))
        exclusion = args.pod_exclusion_mm if args.pod_exclusion_mm is not None else (0 if args.wing_only else 11)
        sections = []
        for sign in signs:
            for y in locations:
                if not args.root_y <= y < SEMISPAN:
                    continue
                if exclusion and abs(y - POD_Y) <= exclusion:
                    rejected.append({'y_mm': sign * y, 'reason': 'Inside requested motor-pod exclusion band'})
                    continue
                try:
                    sections.append(cut_section(shape, sign * y, args.curve_tol_mm, args.wing_only))
                except Exception as error:
                    rejected.append({'y_mm': sign * y, 'reason': str(error)})
    else:
        exclusion = None
        sections = read_sections(args.sections_json)
    if args.stations and rejected:
        raise ValueError(f'Explicit STEP stations were not all recovered: {rejected}')
    if any(not np.isfinite(section.y_mm) or abs(section.y_mm) > SEMISPAN for section in sections):
        raise ValueError('Section y coordinates must be finite and within ±145 mm')
    signed_values = [section.y_mm for section in sections]
    if len(signed_values) != len(set(signed_values)):
        raise ValueError('Duplicate signed section y coordinate')
    results = {}
    used_sections = []
    with SectionMesher() if not args.bending_only else NoTorsion() as mesher:
        for sign in signs:
            selected = sorted((section for section in sections if args.root_y <= sign * section.y_mm <= SEMISPAN),
                              key=lambda section: abs(section.y_mm))
            if len(selected) < 2:
                raise ValueError(f'Need at least two sections outboard of root on side {sign:+d}; rejected: {rejected}')
            rows = []
            for section in selected:
                props = bending_properties(section.polygon)
                try:
                    torsion = mesher.torsion(section.polygon, args.mesh_size_mm, args.mesh_refinements, args.j_rtol)
                except Exception as error:
                    torsion = {'converged': False, 'reason': str(error)}
                rows.append({'y_mm': section.y_mm, **props, 'torsion': torsion})
            try:
                cases, coverage = beam_cases(rows, args, sign)
            except ValueError as error:
                raise ValueError(f'Side {sign:+d}: {error}; rejected: {rejected}') from error
            results['positive' if sign > 0 else 'negative'] = {'coverage': coverage, 'sections': rows, 'load_cases': cases}
            used_sections.extend(selected)
    if args.export_sections:
        write_json(args.export_sections, {'sections': [section.rings_json() for section in used_sections]})
    return {
        'method': 'Euler–Bernoulli vertical bending; 2-D Saint-Venant Prandtl torsion, not 3-D FEA',
        'source': str(args.step or args.sections_json),
        'section_source': 'wing-only STEP' if args.wing_only else ('fused STEP envelope-filtered' if args.step else 'signed XZ rings JSON'),
        'assumptions': {
            'semispan_mm': SEMISPAN, 'fixed_root_y_abs_mm': args.root_y,
            'mass_g': args.mass_g, 'young_mpa': args.young_mpa, 'poisson': args.poisson,
            'shear_modulus_mpa': args.young_mpa / (2 * (1 + args.poisson)),
            'elliptical_loading': 'Full span lift = mass times gravity times load factor, all assigned to main wing',
            'load_fraction_from_le': args.load_fraction, 'elastic_axis_fraction_from_le_assumed': args.axis_fraction,
            'pod_exclusion_half_width_mm': exclusion, 'pod_y_abs_mm': POD_Y,
            'step_curve_tolerance_mm': args.curve_tol_mm if args.step else None,
            'torsion_mesh_initial_size_mm': args.mesh_size_mm if not args.bending_only else None,
            'torsion_mesh_max_refinements': args.mesh_refinements if not args.bending_only else None,
            'torsion_j_relative_change_tolerance': args.j_rtol if not args.bending_only else None,
            'interpolation': 'Linear station interpolation of I, stress factor and J, nearest station held at uncovered ends',
            'twist_scope': 'Only modeled lift eccentricity; no pitching moment, no measured shear center, no bend–twist coupling',
            'twist_sign': 'Right-hand rotation about the local outboard axis: positive lowers trailing edge on +y and raises it on -y; null when any station lacks converged J',
        },
        'limitations': [
            'Linear isotropic bulk PA12 estimate; print-dependent strength, creep, fatigue and manufacturing defects not assessed.',
            'No concentrated motor loads, wing weight relief, chordwise bending loads, local buckling or transverse shear deflection.',
            'Fixed-root idealization: chassis compliance, connection/load transfer and stress concentrations at the fused interface are not evaluated.',
            'Unsampled features can change stress and especially torsion; even when powder openings are sampled, station interpolation is not a bound.',
            'Mesh refinement measures section discretization only, not STEP polygon sampling error or spanwise model validity.',
        ],
        'rejected_step_stations': rejected, 'sides': results,
    }


class NoTorsion:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def torsion(self, *_):
        return {'converged': False, 'reason': 'Bending-only requested'}


def write_json(path, data):
    encoded = json.dumps(data, indent=2, allow_nan=False)
    if path:
        path.write_text(encoded + '\n', encoding='utf-8')
    else:
        print(encoded)


def main():
    parser = ArgumentParser(description=__doc__.splitlines()[0], epilog='See the source docstring for the section JSON schema.')
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--step', type=Path, help='STEP with solid material; cut signed XZ sections')
    source.add_argument('--sections-json', type=Path, help='Section ring JSON in signed y and [x,z] mm')
    source.add_argument('--self-test', action='store_true', help='Run analytical beam and torsion checks')
    parser.add_argument('--side', choices=('positive', 'negative', 'both'), default='both')
    parser.add_argument('--wing-only', action='store_true', help='STEP is a dedicated wing solid; skip nominal envelope filtering')
    parser.add_argument('--root-y', type=float, default=10.0, help='Absolute span station of idealized fixture in mm')
    parser.add_argument('--stations', type=float, nargs='+', help='Explicit absolute STEP cut stations, all required')
    parser.add_argument('--pod-exclusion-mm', type=float, help='Half-width of ±52 mm station exclusion; 0 disables')
    parser.add_argument('--max-root-gap', type=float, default=15.0, help='Reject if first usable station is farther from root')
    parser.add_argument('--max-tip-gap', type=float, default=6.0, help='Reject if last usable station is farther from tip')
    parser.add_argument('--curve-tol-mm', type=float, default=0.012, help='STEP outline discretization deflection tolerance')
    parser.add_argument('--mesh-size-mm', type=float, default=0.75, help='Initial maximum 2D element size')
    parser.add_argument('--mesh-refinements', type=int, choices=range(1, 4), default=3, help='Maximum uniform refinement levels')
    parser.add_argument('--j-rtol', type=float, default=0.02, help='Required relative J change on the last refinement')
    parser.add_argument('--mass-g', type=float, default=100.0)
    parser.add_argument('--young-mpa', type=float, default=1500.0)
    parser.add_argument('--poisson', type=float, default=0.39)
    parser.add_argument('--load-factors', type=float, nargs='+', default=[2, 3])
    parser.add_argument('--load-fraction', type=float, default=0.25, help='Lift line as a fraction of local chord from LE')
    parser.add_argument('--axis-fraction', type=float, default=0.40, help='Assumed torsion axis as a fraction of local chord from LE')
    parser.add_argument('--bending-only', action='store_true', help='Do not compute J or twist; does not import Gmsh')
    parser.add_argument('--export-sections', type=Path, help='Write accepted section rings to JSON')
    parser.add_argument('--output', type=Path, help='Write report JSON to this path instead of stdout')
    args = parser.parse_args()
    numbers = [value for value in vars(args).values() if isinstance(value, float)] + args.load_factors + (args.stations or [])
    if not np.all(np.isfinite(numbers)) or not (
        0 < args.root_y < SEMISPAN and -1 < args.poisson < 0.5
        and min(args.mass_g, args.young_mpa, args.curve_tol_mm, args.mesh_size_mm, *args.load_factors) > 0
        and 0 < args.j_rtol < 1 and 0 <= args.load_fraction <= 1 and 0 <= args.axis_fraction <= 1
        and min(args.max_root_gap, args.max_tip_gap, args.pod_exclusion_mm or 0) >= 0
    ):
        parser.error('Invalid input parameter range')
    if (args.wing_only or args.stations or args.pod_exclusion_mm is not None) and not args.step:
        parser.error('--wing-only, --stations and --pod-exclusion-mm require --step')
    if args.stations and (any(not args.root_y <= y < SEMISPAN for y in args.stations)
                          or len(set(args.stations)) != len(args.stations)):
        parser.error('--stations must be distinct and lie from the root to just inboard of the tip')
    inputs = [path.resolve() for path in (args.step, args.sections_json) if path]
    outputs = [path.resolve() for path in (args.export_sections, args.output) if path]
    if set(inputs) & set(outputs) or len(set(outputs)) != len(outputs):
        parser.error('Input, exported sections and report paths must be distinct')
    try:
        write_json(args.output, self_test() if args.self_test else analyze(args))
    except (ImportError, KeyError, OSError, RuntimeError, TypeError, ValueError) as error:
        parser.exit(2, f'{parser.prog}: {error}\n')


if __name__ == '__main__':
    sys.exit(main())
