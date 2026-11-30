"""Generate the open-deck Carrera airframe, in millimeters, as a single PA12 mesh."""

import hashlib
from io import BytesIO
import struct

import numpy as np
from scipy.interpolate import PchipInterpolator
import trimesh

from build import PRINT_BOX_MM, ROTOR_DIAMETER, ROTOR_PLANE_Z, ROTOR_X, ROTOR_Y, save_json
from carrera_911 import LANDING_Z, landing_leg, profiles, signed_power, vertical_bore, z_sections
from carrera_case import LIFT_SEAT_Z_MM, lift_centers
from pusher import AXIS_Z, FACE_X, MOTOR_BACK_X, MOTOR_DIAMETER, PROP_AXIAL_HALF, PROP_DIAMETER, PROP_PLANE_X, motor_bores
from studio_911_mesh import SOURCE, enable_local_manifold, part, skin, x_cylinder


OUTPUT = SOURCE.with_name('carrera_open_frame')
STEM = 'carrera_open_frame'
WING = np.array(((14., -18.5, 58.5, 2.65, .085, .26), (22., -19.5, 60.5, 2.8, .088, .27),
                 (34., -23.8, 62.5, 3.28, .089, .29), (44., -27.7, 62.5, 3.94, .091, .32),
                 (52., -27.6, 62., 4.35, .093, .30), (63., -20.7, 60.3, 4.95, .093, .28),
                 (75., -9., 56., 5.45, .093, .23), (91., 1., 53.2, 6.4, .097, .22),
                 (108., 8., 49., 7.4, .104, .17), (123., 14.6, 46.5, 8.45, .118, .14),
                 (135., 22., 44.6, 9.4, .126, .12), (142., 28.3, 43.6, 10.05, .137, .10),
                 (144.4, 32., 42.4, 10.26, .160, .075), (145., 36.8, 41.8, 10.32, .185, .075)))
TAIL = np.array(((0., 116., 159.5, 11.65, .097, .0), (12., 117.5, 159.3, 11.90, .095, .01),
                 (25., 121., 158.5, 12.4, .095, .03), (39., 127., 157.3, 13.15, .106, .06),
                 (47., 134.2, 155.8, 13.8, .125, .06), (49.4, 140., 154., 14.05, .150, .035),
                 (50., 144., 151.8, 14.10, .160, .025)))
FIN = np.array(((10.9, 121., 158.9, 0., .130, 0.), (15.5, 123., 159.3, 0., .133, 0.),
                (22., 129., 159.3, 0., .136, 0.), (30., 137.5, 158.8, 0., .140, 0.),
                (36.5, 146., 157.8, 0., .150, 0.), (38.4, 150., 156.9, 0., .180, 0.),
                (39., 152., 155.8, 0., .200, 0.)))
RAIL = np.array(((-46., 1.15, 1.55, -.7, 1.1), (-44., 2.1, 3.55, -.7, 2.40),
                 (-40., 6.2, 3.75, -1.0, 3.05), (-34., 12.1, 4.15, -1.1, 3.6),
                 (-26., 16.7, 4.3, -1.25, 4.1), (-16., 17.9, 4.25, -1.25, 4.15),
                 (0., 17.95, 3.95, -1.25, 4.), (24., 17.95, 3.90, -1.22, 3.85),
                 (47., 18.10, 4.10, -1.0, 4.2), (65., 17.1, 3.95, -.2, 3.8),
                 (77., 14.7, 3.65, .7, 3.45), (94., 11.4, 3.35, 2.65, 3.2),
                 (110., 8.9, 3.48, 4.8, 3.7), (123., 7.0, 3.72, 7.3, 4.),
                 (138., 4.8, 4.0, 8.6, 4.1), (150., 3.65, 4.16, 8.1, 4.0),
                 (155., 3.45, 4.35, 6.7, 2.6), (159., 2.65, 4.3, 6.0, 1.94),
                 (163.9, 2.2, 3.8, 6.28, 1.84), (165., 2.2, 3.50, 6.26, 1.78)))
TRAY = np.array(((0., 6.0, -4.15, 1.67), (7., 6.1, -4.15, 1.67), (11., 6.25, -4.05, 1.72),
                 (15., 6.95, -3.4, 2.05), (18., 7.7, -2.0, 2.65), (20., 7.9, -1.05, 2.7)))
TRAY_X = (-11., 35.)
PAD_Z = LIFT_SEAT_Z_MM
PUSHER_START = 162.6
RED = np.array((184., 42., 56.))
SILVER = np.array((164., 176., 190.))
CHARCOAL = np.array((69., 78., 91.))


def foil_section(fraction, chord, datum, thickness, curve):
    half = 5 * thickness * chord * (.2969 * np.sqrt(fraction) - .126 * fraction - .3516 * fraction ** 2
                                    + .2843 * fraction ** 3 - .1005 * fraction ** 4)
    half += np.maximum(0., .55 - .0155 * thickness * chord) * fraction ** 4
    camber = datum + curve * (np.maximum(0., fraction - .67) / .33) ** 2
    return camber, half


def foil(table, side=1, symmetric=False, fin=False):
    if symmetric:
        table = np.vstack((table[:0:-1] * [-1, 1, 1, 1, 1, 1], table))
    fraction = (1 - np.cos(np.linspace(0., np.pi, 38))) / 2
    rings = []
    for span, lead, trail, datum, thickness, curve in profiles(table, .85 if fin else 1.55):
        chord = trail - lead
        camber, half = foil_section(fraction, chord, datum, thickness, curve)
        along = lead + chord * fraction
        profile_x = np.r_[along, along[:0:-1]]
        profile_z = np.r_[camber + half, (camber - half)[:0:-1]]
        across = np.full(len(profile_x), side * span)
        rings.append(np.column_stack((profile_x, profile_z, across) if fin else (profile_x, across, profile_z)))
    return skin(np.asarray(rings))


def foil_passage(table, side, position, radius, start, end, taper, wall, relief):
    angles = np.arange(64) * (2 * np.pi / 64)
    along, vertical = signed_power(np.cos(angles), .52), signed_power(np.sin(angles), .52)
    interpolation = PchipInterpolator(table[:, 0], table[:, 1:], axis=0)
    rings = []
    for span in np.linspace(start, end, int(end - start) + 1):
        lead, trail, datum, thickness, curve = interpolation(span)
        taper_factor = min(1., (end + 2.5 - span) / taper)
        neck = relief * np.exp(-((span - 52.) / 11.) ** 2)
        fraction = position + (radius - neck) * taper_factor * along
        camber, half = foil_section(fraction, trail - lead, datum, thickness, curve)
        if half.min() <= wall:
            raise RuntimeError(f'Wing passage too close to the surface at span {span:.2f} mm')
        rings.append(np.column_stack((lead + (trail - lead) * fraction, np.full(len(along), side * span),
                                      camber + (half - wall) * taper_factor * vertical)))
    return skin(np.asarray(rings)), interpolation


def rail(side, table=RAIL):
    angles = np.arange(64) * (2 * np.pi / 64)
    across, vertical = signed_power(np.cos(angles), .88), signed_power(np.sin(angles), .88)
    return skin(np.asarray([np.column_stack((np.full(len(angles), station), side * (span + width * across),
                                             datum + depth * vertical))
                            for station, span, width, datum, depth in profiles(table, 1.2)]))


def saddle(station, width_scale=1.):
    table = np.vstack((TRAY[:0:-1] * [-1, 1, 1, 1], TRAY))
    angles = np.arange(56) * (2 * np.pi / 56)
    along, vertical = signed_power(np.cos(angles), .53), signed_power(np.sin(angles), .53)
    return skin(np.asarray([np.column_stack((station + width * along, np.full(len(angles), span * width_scale), datum + depth * vertical))
                            for span, width, datum, depth in profiles(table, 1.25)]))


def lift_pad(station, span):
    offset = 2.4 if station < 0 else -2.1
    return z_sections(((2.5, station + offset, span, 10.35, 8.7), (4.6, station + .75 * offset, span, 10., 8.45),
                       (6.7, station + .30 * offset, span, 8.85, 8.05), (8.7, station, span, 7.7, 7.55),
                       (9.95, station, span, 7.28, 7.28), (PAD_Z, station, span, 7.10, 7.10)))


def foil_xy(table):
    from shapely import Polygon

    span, lead, trail, *_ = profiles(table, .75).T
    return Polygon(np.r_[np.column_stack((lead, span)), np.column_stack((trail, span))[::-1]])


def clearwake_mount(station, span, wing_table=WING):
    from shapely import Point
    from shapely.ops import nearest_points

    hub = np.array([station, abs(span)])
    edge = np.array(nearest_points(foil_xy(wing_table).boundary, Point(hub))[0].coords[0])
    reach = np.linalg.norm(hub - edge)
    if not 27. <= reach <= 39.:
        raise ValueError('Lift mount is outside the supported reach of the short swept arm.')
    direction = (hub - edge) / reach
    across = np.array([-direction[1], direction[0]])
    root_span = (edge - 12. * direction)[1]
    height = PchipInterpolator(wing_table[:, 0], wing_table[:, 3])(root_span).item()
    rows = np.array([(-15., height, 8.9, 1.70), (-9., height - .15, 8.2, 1.95),
                     (-3., height - .32, 7.1, 2.17), (4., height - .50, 5.35, 2.15),
                     (11., (height + 6.1) / 2 - .25, 3.95, 2.02),
                     (reach - 12., 6.35, 3.35, 1.97), (reach - 5., 6.65, 4.2, 2.12),
                     (reach, 6.70, 4.0, 2.01)])
    angles = np.arange(48) * (2 * np.pi / 48)
    lateral = signed_power(np.cos(angles), .84)
    vertical = signed_power(np.sin(angles), .80)
    rings = []
    for along, middle, width, half_height in profiles(rows, .9):
        plane = edge + along * direction + (width * lateral)[:, None] * across
        rings.append(np.column_stack((plane[:, 0], np.sign(span) * plane[:, 1], middle + half_height * vertical)))
    pad = z_sections(((4.5, station, span, 6.4, 6.4), (5.3, station, span, 7.03, 7.03),
                      (6.1, station, span, 7.45, 7.45), (9.3, station, span, 7.4, 7.4),
                      (10.12, station, span, 7.33, 7.33), (PAD_Z, station, span, 7.10, 7.10)))
    return skin(np.asarray(rings)), pad, reach


def strap_slot(station, span, half_length, half_width):
    return z_sections([(-9., station, span, half_length, half_width), (2.35, station, span, half_length, half_width)],
                      pitch=12., count=48, exponent=.57)


def airframe(rail_openings=(), relocated_centers=None, *, wing_table=WING, tail_table=TAIL, fin_table=FIN,
             rail_table=RAIL, landing_stations=ROTOR_X, tray_stations=TRAY_X, tray_width_scales=None,
             rear_channel_tip=121., tail_bore_start=159.8):
    kernel = enable_local_manifold()

    def solid(mesh):
        result = kernel.Manifold(kernel.Mesh64(vert_properties=np.ascontiguousarray(mesh.vertices, dtype=np.float64),
                                               tri_verts=np.ascontiguousarray(mesh.faces, dtype=np.uint64)))
        if result.status() != kernel.Error.NoError or result.is_empty():
            raise RuntimeError(f'Invalid input mesh: {result.status()}')
        return result

    def combine(pieces):
        return kernel.Manifold.batch_boolean(pieces, kernel.OpType.Add)

    def box(extents, center):
        return solid(trimesh.creation.box(extents, trimesh.transformations.translation_matrix(center)))

    joints = {}

    def joint(name, first, second, minimum=45.):
        overlap = (first ^ second).volume()
        if overlap < minimum:
            raise RuntimeError(f'{name} overlap is only {overlap:.2f} mm³ (expected at least {minimum:g})')
        joints[name] = overlap

    print('Lofting open rails, two wing halves and all tail surfaces', flush=True)
    rails = [solid(rail(side, rail_table)) for side in (-1, 1)]
    chassis = combine(rails)
    scales = tray_width_scales if tray_width_scales is not None else (1.,) * len(tray_stations)
    yoke = [solid(saddle(station, scale)) for station, scale in zip(tray_stations, scales, strict=True)]
    wings = [solid(foil(wing_table, side=side)) for side in (-1, 1)]
    tail, fin = solid(foil(tail_table, symmetric=True)), solid(foil(fin_table, fin=True))
    pusher = solid(x_cylinder(PUSHER_START, FACE_X, 0., AXIS_Z, 7.55))
    joint('nose_rail_to_rail', *rails, minimum=18.)
    for index, (beam, wing) in enumerate(zip(rails, wings, strict=True)):
        joint(f'wing_to_rail_{index}', wing, beam)
    for index, crossbar in enumerate(yoke):
        for side_index, beam in enumerate(rails):
            joint(f'tray_{index}_to_rail_{side_index}', crossbar, beam)
    joint('horizontal_tail_to_rails', tail, chassis)
    joint('vertical_tail_to_horizontal_tail', fin, tail)
    joint('pusher_to_rails', pusher, chassis, minimum=26.)
    pieces = [chassis, *yoke, *wings, tail, fin, pusher]
    moved = relocated_centers is not None
    rotor_centers = lift_centers({'lift_rotor_centers_xyz_mm': relocated_centers} if moved else {})
    seats = []
    landing_roots = {}
    arm_roots = {}
    reaches = {}
    for side, wing, beam in zip((-1, 1), wings, rails, strict=True):
        root = combine([wing, beam])
        span = side * abs(ROTOR_Y[0])
        for station in landing_stations:
            leg = solid(landing_leg(station + 1, side))
            joint(f'landing_leg_{station:g}_{span:g}', leg, root)
            landing_roots[f'{station:g}_{span:g}'] = root ^ leg
            if not moved:
                pad = solid(lift_pad(station, span))
                joint(f'lift_pad_{station:g}_{span:g}', pad, wing)
                pieces.append(pad)
                seats.append((station, span))
            pieces.append(leg)
        if moved:
            for station, span, _ in rotor_centers[rotor_centers[:, 1] * side > 0]:
                branch_mesh, pad_mesh, reach = clearwake_mount(station, span, wing_table)
                arm, pad = solid(branch_mesh), solid(pad_mesh)
                key = f'{station:g}_{span:g}'
                joint(f'arm_{key}_to_wing', arm, wing, minimum=155.)
                joint(f'pad_{key}_to_arm', pad, arm, minimum=90.)
                arm_roots[key] = arm ^ wing
                reaches[key] = float(reach)
                pieces.extend((arm, pad))
                seats.append((station, span))
    united = combine(pieces)
    if united.status() != kernel.Error.NoError or len(united.decompose()) != 1:
        raise RuntimeError('A wing, tail surface, mount or landing foot did not fuse')

    print('Cutting open straps, all motor holes and two-way powder passages', flush=True)
    cuts, gauges, ports = [solid(opening) for opening in rail_openings], {}, []
    passages = []
    for side in (-1, 1):
        for index, (table, dims, spans, port_radius) in enumerate((
                (wing_table, (.337, .188, 16.5, 132., 25., 1.07, .031), (37., 108.), 2.2),
                (wing_table, (.683, .151, 19.5, rear_channel_tip, 33., 1.06, .028),
                 (43., rear_channel_tip - 24.), 2.2),
                (tail_table, (.364, .145, 12., 43., 17., 1.01, 0.), (22., 33.), 1.95))):
            passage, curve = foil_passage(table, side, *dims)
            bore = solid(passage)
            cuts.append(bore)
            passages.append(bore)
            for span in spans:
                lead, trail, datum, *_ = curve(span)
                station = lead + (trail - lead) * dims[0]
                port = solid(vertical_bore(station, side * span, port_radius, -7., datum + .48))
                overlap = (port ^ bore).volume()
                if overlap < 9.:
                    raise RuntimeError(f'Powder port {side, index, span} opens by only {overlap:.2f} mm³')
                cuts.append(port)
                gauges[f'powder_port_{side}_{index}_{span:g}'] = solid(vertical_bore(station, side * span, port_radius - .05,
                                                                                     -6., datum - .05))
                ports.append({'channel': [side, index], 'xy_mm': [station, side * span], 'diameter_mm': 2 * port_radius,
                              'port_channel_overlap_mm3': overlap})
        for index, (station, scale) in enumerate(zip(tray_stations, scales, strict=True)):
            span = side * 9.5 * scale
            cuts.append(solid(strap_slot(station, span, 2.85, 1.16)))
            gauges[f'tray_slot_{side}_{index}'] = solid(strap_slot(station, span, 2.79, 1.09))

    voids = combine(passages)
    for index, (station, span) in enumerate(seats):
        for hole_index, (fore, lateral) in enumerate((fore, lateral) for fore in (-3.3, 3.3) for lateral in (-3.3, 3.3)):
            x, y = station + fore, span + lateral
            if (voids ^ solid(vertical_bore(x, y, 1.81, -4., PAD_Z))).volume() > .02:
                raise RuntimeError(f'Wing passage removes the lift screw wall at {(x, y)}')
            cuts.append(solid(vertical_bore(x, y, .865, -4.0, 11.3)))
            gauges[f'lift_hole_{index}_{hole_index}'] = solid(vertical_bore(x, y, .805, -3.95, 11.24))
        gauges[f'lift_prop_{index}'] = solid(vertical_bore(station, span, ROTOR_DIAMETER / 2,
                                                          ROTOR_PLANE_Z - 1., ROTOR_PLANE_Z + 1.))
        if moved:
            gauges[f'lift_prop_margin_{index}'] = solid(vertical_bore(station, span, ROTOR_DIAMETER / 2 + 1.5,
                                                                     ROTOR_PLANE_Z - 2.0, ROTOR_PLANE_Z + 2.0))
    for index, (span, height, diameter) in enumerate(motor_bores()):
        cuts.append(solid(x_cylinder(tail_bore_start, FACE_X + .5, span, height, diameter / 2 + .035)))
        gauges[f'tail_hole_{index}'] = solid(x_cylinder(159.55, FACE_X + .3, span, height, diameter / 2 - .022))
    gauges['tail_prop'] = solid(x_cylinder(PROP_PLANE_X - PROP_AXIAL_HALF, PROP_PLANE_X + PROP_AXIAL_HALF,
                                          0, AXIS_Z, PROP_DIAMETER / 2))
    gauges['tail_motor'] = solid(x_cylinder(FACE_X + .035, MOTOR_BACK_X, 0, AXIS_Z, MOTOR_DIAMETER / 2))
    gauges['open_deck_window'] = box((28., 23.6, 55.), (12., 0., -3.))

    body = kernel.Manifold.batch_boolean([united, *cuts], kernel.OpType.Subtract).set_tolerance(.002).simplify(.008)
    if body.status() != kernel.Error.NoError or len(body.decompose()) != 1:
        raise RuntimeError('The result is not one solid, or a sealed void remains')
    interference = {name: (body ^ gauge).volume() for name, gauge in gauges.items()}
    occupied = {name: overlap for name, overlap in interference.items() if overlap > .015}
    if occupied:
        raise RuntimeError(f'Occupied opening, mount or propeller space: {occupied}')
    remaining_roots = {name: (body ^ root).volume() for name, root in landing_roots.items()}
    if min(remaining_roots.values()) < 180.:
        raise RuntimeError(f'Powder passages remove too much of a landing root: {remaining_roots}')
    arm_overlap = {name: (body ^ arm).volume() for name, arm in arm_roots.items()}
    if moved and min(arm_overlap.values()) < 115.:
        raise RuntimeError(f'A powder passage cuts too far into a lift arm transition: {arm_overlap}')

    mounting_areas = []
    for station, span in seats:
        slab = solid(vertical_bore(station, span, 7.1, PAD_Z - .12, PAD_Z))
        mounting_areas.append((body ^ slab).volume() / .12)
    face = solid(x_cylinder(FACE_X - .12, FACE_X, 0., AXIS_Z, 7.55))
    mounting_areas.append((body ^ face).volume() / .12)
    if min(mounting_areas) < 125.:
        raise RuntimeError(f'An integral motor seat has insufficient supporting area: {mounting_areas}')

    raw = body.to_mesh64()
    mesh = trimesh.Trimesh(raw.vert_properties[:, :3], raw.tri_verts, process=False)
    triangles = mesh.triangles
    flat_ground = triangles[np.all(abs(triangles[:, :, 2] - LANDING_Z) < 1e-5, axis=1)]
    centers = flat_ground.mean(axis=1)
    sole_areas = []
    for station in landing_stations:
        for span in (-37., 37.):
            sole = flat_ground[(abs(centers[:, 0] - station - 1.) < 5.) & (abs(centers[:, 1] - span) < 5.)]
            sole_area = trimesh.triangles.area(sole).sum()
            if not 55. < sole_area < 85.:
                raise RuntimeError(f'Landing sole missing or not flat at {(station, span)}: {sole_area:.2f} mm²')
            sole_areas.append({'xy_mm': [station + 1., span], 'contact_mm2': sole_area})
    center_x, center_y, _ = mesh.center_mass
    if (not mesh.is_volume or mesh.body_count != 1 or np.max(mesh.extents) > min(300., PRINT_BOX_MM)
            or abs(mesh.bounds[0, 2] - LANDING_Z) > 1e-5 or not landing_stations[0] + 1 < center_x < landing_stations[-1] + 1
            or abs(center_y) >= 37. or len(flat_ground) == 0):
        raise RuntimeError('Print envelope, connected volume or ground support check failed')
    return mesh, {'print_envelope_mm': mesh.extents.tolist(), 'print_box_mm': [PRINT_BOX_MM] * 3, 'connected_shells': 1,
                  'estimated_PA12_g': mesh.volume * .00101, 'bare_frame_center_of_mass_mm': mesh.center_mass.tolist(),
                  'open_deck_through_window_mm': [28., 23.6], 'joint_overlap_before_cuts_mm3': joints,
                  'landing_soles': sole_areas, 'landing_root_overlap_after_cuts_mm3': remaining_roots,
                  'motor_seat_areas_mm2': mounting_areas,
                  'tail_prop_static_ground_clearance_mm': AXIS_Z - PROP_DIAMETER / 2 - LANDING_Z,
                  'powder_ports': ports, 'gauge_intersections_mm3': interference,
                  'lift_rotor_centers_xyz_mm': rotor_centers.tolist(),
                  'lift_arm_exposed_reach_mm': reaches, 'lift_arm_root_overlap_after_cuts_mm3': arm_overlap}


def finish(mesh, rotor_centers=None):
    station, span, height = mesh.triangles_center.T
    across = abs(span)
    color = np.tile(RED, (len(station), 1))

    def ramp(values, start, end):
        unit = np.clip((values - start) / (end - start), 0, 1)
        return unit ** 2 * (3 - 2 * unit)

    def paint(tone, coverage):
        color[:] += (tone - color) * coverage[:, None]

    wing = (station < 84.) * ramp(across, 22., 36.) * (1 - ramp(across, 127., 141.))
    tail = (station > 113.) * ramp(across, 10., 20.) * (1 - ramp(across, 41., 49.))
    paint(SILVER, np.maximum(wing, tail))
    paint(CHARCOAL, ramp(-height, 6.5, 18.) + .58 * (across < 16.) * ramp(-height, 1.9, 5.5) * (1 - ramp(-height, 6.5, 18.)))
    seats = lift_centers({}) if rotor_centers is None else rotor_centers
    for x_pos, y_pos, _ in seats[seats[:, 1] > 0]:
        radius = np.hypot(station - x_pos, across - y_pos)
        paint(CHARCOAL, (1 - ramp(radius, 6.8, 7.4)) * ramp(height, 9.55, PAD_Z))
    paint(CHARCOAL, ramp(station, 162.6, 165.2))
    return np.rint(color * (31 / 255)).astype(np.uint16)


def export_airframe(output=OUTPUT, rail_openings=(), *, relocated_centers=None):
    mesh, report = airframe(rail_openings, relocated_centers)
    translation = mesh.bounds[0].copy()
    vertices, inverse = np.unique((mesh.vertices - translation).astype(np.float32), axis=0, return_inverse=True)
    faces = inverse.reshape(-1)[mesh.faces]
    distinct = np.all(np.diff(np.sort(faces, axis=1), axis=1) > 0, axis=1)
    data = trimesh.exchange.stl.export_stl(trimesh.Trimesh(vertices, faces[distinct], process=False))
    checked = trimesh.load_mesh(BytesIO(data), file_type='stl')
    if (not checked.is_volume or checked.body_count != 1 or np.min(checked.area_faces) <= 0.
            or abs(checked.volume / mesh.volume - 1) > .0001 or not np.allclose(checked.extents, mesh.extents, atol=.001)):
        raise RuntimeError('STL round trip did not preserve the continuous print mesh')
    facets = np.frombuffer(bytearray(data), offset=84, dtype=[('geometry', '<f4', 12), ('attribute', '<u2')])
    red, green, blue = finish(mesh, lift_centers(report))[distinct].T
    facets['attribute'] = red | (green << 5) | (blue << 10)
    header = b'GenForm Carrera Open Frame  COLOR=' + bytes((*RED.astype(np.uint8), 255))
    output.mkdir(parents=True, exist_ok=True)
    export, preview = output / f'{STEM}_pa12.stl', output / f'{STEM}_finish.stl'
    export.write_bytes(data)
    preview.write_bytes(header.ljust(80, b' ') + struct.pack('<I', len(facets)) + facets.tobytes())
    label = ('Carrera 四桨优化 · 一体开架' if relocated_centers is not None
             else 'Carrera 开架 · 一体主翼、尾翼、五个电机座和四脚')
    save_json(output / f'{STEM}.gasm', {'format': 'genform-assembly', 'version': 1,
              'parts': [part(label, preview.name, translation)]})
    report.update(triangles=len(facets), stl_sha256=hashlib.sha256(data).hexdigest())
    save_json(output / 'print_check.json', report)
    print(f'Open frame: {np.round(mesh.extents, 2)} mm, {report["estimated_PA12_g"]:.2f} g, {len(facets):,} triangles', flush=True)
    return report


if __name__ == '__main__':
    export_airframe()
