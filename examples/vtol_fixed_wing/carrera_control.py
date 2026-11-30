"""Build the wing, pin hinges and servo seats for the open-frame Carrera control study."""

import argparse
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
from pathlib import Path
import struct

import numpy as np
from scipy.interpolate import PchipInterpolator
from shapely import Point, Polygon
import trimesh

from build import PRINT_BOX_MM, ROTOR_X, save_json
from carrera_911 import LANDING_Z, vertical_bore, z_sections
from carrera_case import DESIGN, LIFT_DIAMETER_MM, LIFT_NAMES, LIFT_PLANE_Z_MM
from carrera_open_frame import RAIL, airframe, foil, foil_section, foil_xy
from carrera_topology import cut_mesh
from pusher import AXIS_Z, FACE_X, MOTOR_BACK_X, MOTOR_DIAMETER, PROP_AXIAL_HALF, PROP_DIAMETER, PROP_PLANE_X
from studio_911_mesh import enable_local_manifold, part, x_cylinder


OUTPUT = DESIGN.with_name('carrera_open_frame_control')
TOPOLOGY = DESIGN.with_name('carrera_open_frame_topo') / 'topology_report.json'
WING_SHIFT = 30.
WING = np.array(((14., -19., 58., 2.8, .085, .18), (22., -20.3, 60.7, 3., .088, .19),
                 (34., -23.4, 62.8, 3.55, .089, .21), (46., -25.1, 63., 4.2, .092, .21),
                 (60., -22.1, 61.7, 4.9, .094, .18), (75., -13.6, 57.8, 5.55, .094, .16),
                 (91., -.7, 53.8, 6.5, .101, .12), (102., 5.2, 50.6, 7.1, .109, .11),
                 (116., 10.6, 48.7, 8., .120, .095), (130., 16.8, 46.8, 9.05, .135, .08),
                 (139., 21.8, 44.8, 9.75, .151, .07), (143., 28.3, 42.7, 10.23, .170, .06),
                 (144., 35.8, 40.5, 10.32, .20, .055)))
WING[:, 1:3] += WING_SHIFT
NOSE_RAIL = np.vstack((((-99., 1.12, 1.54, -.55, 1.26), (-97., 2.35, 3.68, -.55, 2.35),
                        (-92., 5.8, 4.05, -.9, 2.8), (-86., 8., 3.9, -1., 2.75),
                        (-76., 9.3, 3.5, -1.2, 2.7), (-65., 11.1, 3.65, -1.22, 2.95),
                        (-52., 13.2, 3.55, -1.15, 3.), (-40., 15.5, 3.8, -1.18, 3.45),
                        (-28., 17.1, 3.92, -1.18, 3.85)), RAIL[RAIL[:, 0] >= -16.]))
TAIL = np.array(((0., 106., 160.2, 11.7, .096, 0.), (11., 107.5, 160.5, 11.85, .094, 0.),
                 (25., 110.8, 159.8, 12.25, .095, .012), (39., 116.9, 158.5, 12.85, .102, .025),
                 (50., 124.9, 154.2, 13.45, .118, .025), (55., 133., 151.2, 13.78, .137, .025),
                 (57.5, 139., 148.6, 13.95, .155, .024), (58., 142.8, 146., 14.04, .20, .02)))
FIN = np.array(((10.9, 118., 158.8, 0., .132, 0.), (15.5, 119.9, 159., 0., .134, 0.),
                (22., 124.8, 159.4, 0., .138, 0.), (29.5, 131.2, 159., 0., .150, 0.),
                (34., 137.2, 157.9, 0., .162, 0.), (36.8, 142., 155.9, 0., .182, 0.),
                (38., 146.5, 153.6, 0., .200, 0.), (38.5, 149.2, 151.8, 0., .240, 0.)))
LANDING_STATIONS = tuple(np.asarray(ROTOR_X) + WING_SHIFT)
PIN_RADIUS = .75
BARREL_RADIUS = 1.80
FORE_CLEARANCE = 2.58
END_BEARING = 3.25
END_GAP = .85
TRAVEL = 20.
TAIL_SLOT_X_LIMIT = 161.8


@dataclass(frozen=True)
class Surface:
    key: str
    name: str
    table: np.ndarray
    side: int
    span: tuple[float, float]
    fraction: float
    fin: bool = False

    def fixture(self):
        curve = PchipInterpolator(self.table[:, 0], self.table[:, 1:], axis=0)
        lead, trail, datum, thickness, camber = curve(self.span).T
        height, _ = foil_section(self.fraction, trail - lead, datum, thickness, camber)
        stations = lead + (trail - lead) * self.fraction
        across = self.side * np.asarray(self.span)
        endpoints = np.column_stack((stations, height, across) if self.fin else (stations, across, height))
        axis = endpoints[1] - endpoints[0]
        length = np.linalg.norm(axis)
        axis /= length
        aft = np.array([1., 0., 0.]) - axis * axis[0]
        aft /= np.linalg.norm(aft)
        basis = np.column_stack((aft, axis, np.cross(aft, axis)))
        return endpoints, basis, length


def surfaces():
    return [Surface('aileron_left', '左副翼', WING, -1, (104., 140.5), .62),
            Surface('aileron_right', '右副翼', WING, 1, (104., 140.5), .62),
            Surface('elevator_left', '左升降舵', TAIL, -1, (11.6, 52.5), .68),
            Surface('elevator_right', '右升降舵', TAIL, 1, (11.6, 52.5), .68),
            Surface('rudder', '方向舵', FIN, 1, (16.8, 35.7), .64, True)]


def rotor_layout():
    wing, tail = foil_xy(WING), foil_xy(TAIL)
    radius = LIFT_DIAMETER_MM / 2
    span = 96.
    front = [(wing.distance(Point(x_pos, span)) - radius, x_pos) for x_pos in np.arange(-42., 11., .5)]
    rear = [(wing.distance(Point(x_pos, span)) - radius, x_pos) for x_pos in np.arange(101., 130., .5)
            if tail.distance(Point(x_pos, span)) >= radius + 6.]
    front_gap, front_x = min(pair for pair in front if pair[0] >= 11.5)
    rear_gap, rear_x = min(pair for pair in rear if pair[0] >= 6.4)
    centers = [(x_pos, side * span, LIFT_PLANE_Z_MM) for x_pos in (front_x, rear_x) for side in (-1, 1)]
    return np.asarray(centers), [front_gap, rear_gap]


class Geometry:
    def __init__(self):
        self.kernel = enable_local_manifold()

    def solid(self, mesh):
        return self.check(self.kernel.Manifold(self.kernel.Mesh64(
            vert_properties=np.array(mesh.vertices, dtype=np.float64, order='C', copy=True),
            tri_verts=np.array(mesh.faces, dtype=np.uint64, order='C', copy=True))))

    def check(self, product, name='solid'):
        if product.is_empty() or product.status() != self.kernel.Error.NoError:
            raise RuntimeError(f'{name}: {product.status()} or empty volume')
        return product

    def mesh(self, product, name):
        self.check(product, name)
        raw = product.to_mesh64()
        mesh = trimesh.Trimesh(raw.vert_properties[:, :3], raw.tri_verts, process=False)
        if not mesh.is_volume or mesh.body_count != 1:
            raise RuntimeError(f'{name}: not a single closed solid')
        return mesh

    def merge(self, pieces):
        return self.kernel.Manifold.batch_boolean(list(pieces), self.kernel.OpType.Add)

    def cut(self, body, cutters):
        return self.kernel.Manifold.batch_boolean([body, *cutters], self.kernel.OpType.Subtract)

    def box(self, lower, upper):
        return self.kernel.Manifold.cube(tuple(np.subtract(upper, lower))).translate(lower)

    def barrel(self, start, end, radius):
        return self.kernel.Manifold.cylinder(end - start, radius, circular_segments=40).rotate((-90., 0., 0.)).translate((0., start, 0.))


def hinge(geo, surface):
    end_points, basis, length = surface.fixture()
    matrix = np.column_stack((basis, end_points[0]))

    def world(shape):
        return shape.transform(matrix)

    lower, upper = END_BEARING + END_GAP, length - END_BEARING - END_GAP
    slot = world(geo.box((-FORE_CLEARANCE, 0., -16.), (44., length, 16.)))
    if surface.fin:
        slot ^= geo.box((105., -18., 6.), (TAIL_SLOT_X_LIMIT, 18., 50.))
    raw = geo.solid(foil(surface.table, side=surface.side, symmetric=surface.table is TAIL, fin=surface.fin))
    clip = world(geo.box((.25, lower, -16.), (44., upper, 16.)))
    flap = raw ^ clip
    horn_position = lower + .29 * (upper - lower)
    direction = 1. if surface.fin else -float(surface.side)
    horn_box = geo.box((.9, horn_position - 1.1, min(-.5, direction * 3.5)),
                      (4.7, horn_position + 1.1, max(.5, direction * 3.5)))
    horn_center = (3.1, 0., direction * 4.8)
    horn_tip = geo.barrel(horn_position - 1.1, horn_position + 1.1, 1.52).translate(horn_center)
    horn = (horn_box + horn_tip).hull()
    horn_hole = geo.barrel(horn_position - 1.4, horn_position + 1.4, .65).translate(horn_center)
    bore = geo.barrel(-4., length + 30., PIN_RADIUS)
    moving = geo.merge((flap, world(geo.barrel(lower, upper, BARREL_RADIUS)), world(horn))) - world(bore + horn_hole)
    mounts = []
    for start, stop in ((.12, END_BEARING), (length - END_BEARING, length - .12)):
        shank = geo.box((-4.7, start, -.94), (-.40, stop, .94))
        mounts.append(world(shank + geo.barrel(start, stop, BARREL_RADIUS)))
    return moving, slot, mounts, world(bore), {
        'name': surface.name, 'hinge_axis_xyz_mm': end_points.tolist(), 'hinge_axis_length_mm': float(length),
        'bearing_pin_target_diameter_mm': 1.2, 'modeled_bore_diameter_mm': 2 * PIN_RADIUS,
        'bearing_nominal_wall_mm': BARREL_RADIUS - PIN_RADIUS, 'axial_end_gap_mm': END_GAP,
        'relative_frame': matrix.tolist(), 'travel_deg_each_way': TRAVEL,
        'horn_neutral_xyz_mm': (end_points[0] + basis @ np.array([horn_center[0], horn_position, horn_center[2]])).tolist(),
        'horn_hole_diameter_mm': 1.30,
    }


def servos(geo, body, specs=None):
    aileron_x = 36.5 + WING_SHIFT - 18.
    if specs is None:
        specs = [('aileron_left', aileron_x, -110., 4.60, False, 8.9), ('aileron_right', aileron_x, 110., 4.60, False, 8.9),
                 ('elevator_left', 49., -16.2, 7.90, True, 3.9), ('elevator_right', 49., 16.2, 7.90, True, 3.9),
                 ('rudder', 23., 16.2, 7.90, True, 3.9)]
    mounts, cutters, gauges, report = [], [], [], {}
    for name, station, span, face, above, reach in specs:
        endpoints, overlaps = [], []
        for screw_x in (station - 8.5, station + 8.5):
            rows = sorted(((face, screw_x, span, 2.45, 2.45), (reach, screw_x, span, 3.9, 3.5)))
            boss = geo.solid(z_sections(rows, pitch=.8, count=40))
            overlap = (boss ^ body).volume()
            if overlap < 8.:
                raise RuntimeError(f'{name}: servo seat has only {overlap:.2f} mm³ root overlap')
            sign = -1. if above else 1.
            bottom, top = sorted((face - sign * .25, face + sign * 2.55))
            mounts.append(boss)
            cutters.append(geo.solid(vertical_bore(screw_x, span, .70, bottom, top)))
            endpoints.append([screw_x, span, face])
            overlaps.append(overlap)
        z_min, z_max = (face + .05, face + 8.60) if above else (face - 8.60, face - .05)
        gauges.append((name, geo.box((station - 7.2, span - 4.3, z_min), (station + 7.2, span + 4.3, z_max))))
        report[name] = {'seat_pilot_xyz_mm': endpoints, 'pilot_diameter_mm': 1.4, 'pilot_depth_mm': 2.55,
                        'seat_root_overlap_mm3': overlaps, 'reserved_case_box_mm': [14.4, 8.6, 8.55],
                        'installation': 'top' if above else 'bottom'}
    return mounts, cutters, gauges, report


def propulsion_gauges(geo, centers):
    for name, (station, span, height) in zip(LIFT_NAMES, centers, strict=True):
        yield name, geo.solid(vertical_bore(station, span, LIFT_DIAMETER_MM / 2 + 1.5, height - 2., height + 2.))
    yield 'tail_prop', geo.solid(x_cylinder(PROP_PLANE_X - PROP_AXIAL_HALF - .8, PROP_PLANE_X + PROP_AXIAL_HALF + .8,
                                            0., AXIS_Z, PROP_DIAMETER / 2 + 1.5))
    yield 'tail_motor', geo.solid(x_cylinder(FACE_X + .035, MOTOR_BACK_X, 0., AXIS_Z, MOTOR_DIAMETER / 2))


def travel_check(body, shapes, specs, propulsion, seat_gauges):
    recorded = {}
    for key, moving in shapes.items():
        matrix = np.asarray(specs[key]['relative_frame'])
        basis, origin = matrix[:, :3], matrix[:, 3]
        local = moving.transform(np.column_stack((basis.T, -(basis.T @ origin))))
        bounds = local.bounding_box()
        if bounds[1] < END_BEARING + .75 or bounds[4] > specs[key]['hinge_axis_length_mm'] - END_BEARING - .75:
            raise RuntimeError(f'{key}: insufficient axial gap')
        worst_case = 0.
        for angle in np.arange(-TRAVEL, TRAVEL + .1, 5.):
            moved = local.rotate((0., float(angle), 0.)).transform(matrix)
            rest = [('frame', body), *propulsion, *seat_gauges, *((name, shape) for name, shape in shapes.items() if name != key)]
            for name, component in rest:
                hit = moved ^ component
                overlap = hit.volume()
                if overlap > .015:
                    raise RuntimeError(f'{key} at {angle:+.0f}° hits {name} by {overlap:.4f} mm³ near {np.round(hit.bounding_box(), 2)}')
                worst_case = max(worst_case, overlap)
        recorded[key] = worst_case
    return recorded


def section_moments(table, both=True):
    span = np.linspace(table[0, 0], table[-1, 0], 301)
    lead, trail = PchipInterpolator(table[:, 0], table[:, 1:3], axis=0)(span).T
    chord = trail - lead
    strip = np.trapezoid(chord, span)
    return (strip * (2. if both else 1.), np.trapezoid(chord * chord, span) / strip,
            np.trapezoid(chord * (lead + .25 * chord), span) / strip)


def preliminary_balance(items, centers, seats, wing=WING, tail=TAIL, equipment=None):
    wing_area, mean_chord, wing_center = section_moments(wing)
    tail_area, _, tail_center = section_moments(tail)
    wing_ar, tail_ar = (2. * wing[-1, 0]) ** 2 / wing_area, (2. * tail[-1, 0]) ** 2 / tail_area
    wing_slope, tail_slope = (2. * np.pi / (1. + 2. / (.85 * aspect)) for aspect in (wing_ar, tail_ar))
    estimated = [dict(name=name, mass_g=mesh.volume * .00101, center_mm=mesh.center_mass.tolist()) for name, mesh in items.items()]
    estimated += [dict(name=name, mass_g=3.4, center_mm=center.tolist()) for name, center in zip(LIFT_NAMES, centers, strict=True)]
    if equipment is None:
        equipment = [('tail_motor', 4.5, (171., 0., AXIS_Z)), ('battery', 24., (-78., 0., 8.)),
                     ('flight_electronics', 6., (-40., 0., 5.)), ('pins_and_links', 2., (91., 0., 8.))]
    for name, mass, center in equipment:
        estimated.append(dict(name=name, mass_g=mass, center_mm=center))
    for name, seat in seats.items():
        center = np.mean(seat['seat_pilot_xyz_mm'], axis=0)
        center[2] += 4. if seat['installation'] == 'top' else -4.
        estimated.append(dict(name=f'{name}_servo', mass_g=2.1, center_mm=center.tolist()))
    weights = np.asarray([row['mass_g'] for row in estimated])
    cg = np.average([row['center_mm'] for row in estimated], weights=weights, axis=0)
    rows = []
    for effectiveness in (.32, .46, .61):
        forces = np.array([wing_slope * wing_area, effectiveness * tail_slope * tail_area])
        neutral = np.average([wing_center, tail_center], weights=forces)
        rows.append({'tail_effectiveness': effectiveness, 'neutral_point_x_mm': float(neutral),
                     'static_margin_pct_mac': 100 * (neutral - cg[0]) / mean_chord})
    return {'model': 'Finite-wing lift slopes and a bracket of combined tail dynamic-pressure and downwash factors. '
                     'Approximate longitudinal screen only; no propulsion, separated flow, dynamic response or transition.',
            'wing_area_mm2': wing_area, 'mean_aerodynamic_chord_mm': mean_chord, 'tail_area_mm2': tail_area,
            'components': estimated, 'example_mass_g': float(weights.sum()), 'example_cg_mm': cg.tolist(),
            'neutral_point_sensitivity': rows,
            'rear_hover_thrust_fraction_before_aero': float((cg[0] - centers[0, 0]) / (centers[-1, 0] - centers[0, 0]))}


def palette(mesh, moving=False):
    height = mesh.triangles_center[:, 2]
    if moving:
        return np.tile(np.array([151, 38, 50], dtype=np.uint8), (len(height), 1))
    grey, dark = np.array([186., 197., 204.]), np.array([70., 77., 84.])
    shade = np.clip((-height - 7.) / 14., 0., 1.)[:, None]
    paint = grey + (dark - grey) * shade ** 2 * (3. - 2. * shade)
    return np.rint(paint).astype(np.uint8)


def preview_stl(data, colors):
    facets = np.frombuffer(bytearray(data), offset=84, dtype=[('geometry', '<f4', 12), ('attribute', '<u2')])
    red, green, blue = np.rint(colors * (31 / 255)).astype(np.uint16).T
    facets['attribute'] = red | (green << 5) | (blue << 10)
    header = b'GenForm Carrera Control  COLOR=' + bytes((186, 197, 204, 255))
    return header.ljust(80, b' ') + struct.pack('<I', len(facets)) + facets.tobytes()


def stl_bytes(mesh, origin):
    vertices, inverse = np.unique((mesh.vertices - origin).astype(np.float32), axis=0, return_inverse=True)
    faces = inverse.reshape(-1)[mesh.faces]
    kept = np.all(np.diff(np.sort(faces, axis=1), axis=1) > 0, axis=1)
    data = trimesh.exchange.stl.export_stl(trimesh.Trimesh(vertices, faces[kept], process=False))
    restored = trimesh.load_mesh(BytesIO(data), file_type='stl')
    if (not restored.is_volume or restored.body_count != mesh.body_count or np.min(restored.area_faces) <= 0.
            or abs(restored.volume / mesh.volume - 1.) > .0001 or not np.allclose(restored.extents, mesh.extents, atol=.002)):
        raise RuntimeError('STL round trip did not preserve the closed print mesh')
    return data, kept


def publish(output, items, joint_specs, report, *, assembly_name='carrera_control.gasm',
            frame_label='Carrera · 一体固定骨架', colors=palette):
    rows, joints, packed, bounds = [], [], [], {}
    bed_x, bed_y = float(items['frame'].extents[0] + 6.), 0.
    output.mkdir(parents=True, exist_ok=True)
    for key, mesh in items.items():
        origin = mesh.bounds[0]
        data, kept = stl_bytes(mesh, origin)
        (output / f'{key}_pa12.stl').write_bytes(data)
        preview = f'{key}_preview.stl'
        (output / preview).write_bytes(preview_stl(data, colors(mesh, moving=key != 'frame')[kept]))
        row = part(frame_label if key == 'frame' else joint_specs[key]['name'], preview, origin)
        if key in joint_specs:
            spec = joint_specs[key]
            axis = np.asarray(spec['relative_frame'])[:, 1]
            if key.startswith('aileron') or key == 'elevator_right':
                axis = -axis
            joints.append({'kind': 'hinge', 'name': spec['name'] + '铰链', 'parts': [len(rows)], 'base': 0,
                           'origin': spec['hinge_axis_xyz_mm'][0], 'axis': axis.tolist(),
                           'min': -TRAVEL, 'max': TRAVEL, 'value': 0.})
        rows.append(row)
        printable = mesh.copy()
        printable.apply_translation(-origin + (np.array([bed_x, bed_y, 0.]) if key != 'frame' else 0.))
        packed.append(printable)
        if key != 'frame':
            bed_y += mesh.extents[1] + 6.
        bounds[key] = {'print_file': f'{key}_pa12.stl', 'mass_g_at_1p01': mesh.volume * .00101,
                       'print_bounds_mm': mesh.extents.tolist(), 'sha256': hashlib.sha256(data).hexdigest(),
                       'bed_bounds_mm': printable.bounds.tolist(), 'closed_shell_count': 1}
    bed = trimesh.util.concatenate(packed)
    if np.max(bed.extents) > min(300., PRINT_BOX_MM) or bed.body_count != len(items):
        raise RuntimeError(f'SLS pack does not fit or shells touched: {bed.extents}')
    data, _ = stl_bytes(bed, bed.bounds[0])
    (output / 'sls_bed_pa12.stl').write_bytes(data)
    save_json(output / assembly_name, {'format': 'genform-assembly', 'version': 1, 'parts': rows, 'joints': joints})
    report.update(parts=bounds, bed_file='sls_bed_pa12.stl', bed_envelope_mm=bed.extents.tolist(),
                  bed_part_count=bed.body_count, bed_sha256=hashlib.sha256(data).hexdigest())
    save_json(output / 'control_check.json', report)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    if (args.output / 'control_check.json').exists():
        parser.error('Use a new output folder for this build.')
    geo = Geometry()
    centers, gaps = rotor_layout()
    print(f'Lift centers: {centers.tolist()}, wing gaps: {np.round(gaps, 2)} mm', flush=True)
    topology = json.loads(TOPOLOGY.read_text(encoding='utf-8'))
    openings = [cut_mesh(Polygon(points)) for points in topology['opening_contours_xz_mm']]
    mesh, base = airframe(openings, centers, wing_table=WING, tail_table=TAIL, fin_table=FIN,
                          rail_table=NOSE_RAIL, landing_stations=LANDING_STATIONS,
                          tray_stations=(-88., -65., -40., 35.), tray_width_scales=(.63, .78, .93, 1.),
                          rear_channel_tip=98., tail_bore_start=159.25)
    print('Splitting five controllable surfaces and adding seat and hinge geometry', flush=True)
    shapes, specs, slots, lugs, bores = {}, {}, [], [], []
    for surface in surfaces():
        moving, slot, mounts, bore, spec = hinge(geo, surface)
        shapes[surface.key], specs[surface.key] = moving, spec
        slots.append(slot)
        lugs.extend((surface.key, mount) for mount in mounts)
        bores.append(bore)
    body = geo.cut(geo.solid(mesh), slots)
    for name, lug in lugs:
        if (body ^ lug).volume() < 2.5:
            raise RuntimeError(f'{name}: fixed hinge bearing does not tie into the fixed spar')
    pads, drills, seat_gauges, seats = servos(geo, body)
    body = geo.cut(geo.merge([body, *pads, *(lug for _, lug in lugs)]), [*bores, *drills]).set_tolerance(.002).simplify(.007)
    items = {name: geo.mesh(product, name) for name, product in [('frame', body), *shapes.items()]}
    propulsion = list(propulsion_gauges(geo, centers))
    fixed_checks = {name: (body ^ gauge).volume() for name, gauge in [*propulsion, *seat_gauges]}
    if any(volume > .015 for volume in fixed_checks.values()):
        raise RuntimeError(f'Fixed frame occupies motor, propeller or servo space: {fixed_checks}')
    print('Checking servo spaces and motion at 5° increments', flush=True)
    travel = travel_check(body, shapes, specs, propulsion, seat_gauges)
    report = {'fixed_frame_envelope_mm': items['frame'].extents.tolist(), 'landing_z_mm': LANDING_Z,
              'one_piece_fixed_structure': True, 'motor_disk_centers_xyz_mm': centers.tolist(),
              'rotor_to_neutral_wing_outline_mm': gaps, 'surface_hinges': specs, 'servo_seats': seats,
              'max_intersection_at_sampled_hinge_positions_mm3': travel, 'hinge_positions_step_deg': 5.,
              'fixed_frame_keepout_intersection_mm3': fixed_checks, 'fixed_base_before_control_cuts': base,
              'tail_web_openings_inherited_from_stl_sha256': topology['result_stl_sha256'],
              'balance_screen': preliminary_balance(items, centers, seats)}
    publish(args.output, items, specs, report)
    print(f'Print bed: {np.round(report["bed_envelope_mm"], 2)} mm; '
          f'PA12 total: {sum(row["mass_g_at_1p01"] for row in report["parts"].values()):.2f} g; '
          f'example CG: {np.round(report["balance_screen"]["example_cg_mm"], 2)} mm', flush=True)


if __name__ == '__main__':
    main()
