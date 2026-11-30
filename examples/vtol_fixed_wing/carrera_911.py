"""911-inspired compact VTOL: sculpted single-shell STL and a colored GenForm view."""

import hashlib
from io import BytesIO
import math
import struct

import numpy as np
import trimesh
from scipy.interpolate import PchipInterpolator

from build import ROTOR_DIAMETER, ROTOR_PLANE_Z, ROTOR_X, ROTOR_Y, save_json
from pusher import AXIS_Z, FACE_X, MOTOR_BACK_X, MOTOR_DIAMETER, PROP_AXIAL_HALF, PROP_DIAMETER, PROP_PLANE_X, motor_bores
from studio_911_mesh import SOURCE, airfoil, enable_local_manifold, part, skin, x_cylinder


OUTPUT = SOURCE.with_name('carrera_911')
BODY = np.array(((-49., .7, .0, 2.4), (-47.5, 6.2, -3.6, 5.7), (-43., 13.5, -6.9, 8.4),
                 (-36., 18.6, -8.9, 10.2), (-26., 21.4, -10.7, 10.9), (-15., 22.4, -12.0, 12.6),
                 (-5., 23.0, -12.8, 19.6), (10., 24.1, -12.4, 24.6), (23., 25.4, -11.5, 24.2),
                 (38., 27.5, -10.2, 21.7), (53., 29.6, -8.0, 17.3), (67., 27.1, -6.2, 15.6),
                 (83., 22.7, -4.5, 14.5), (100., 18.0, -2.4, 13.8), (118., 14.1, -.1, 13.9),
                 (136., 11.5, 2.7, 14.1), (151., 9.2, 5.0, 15.8), (160., 7.4, 6.7, 16.2),
                 (164., 6.1, 7.9, 16.0)))
MAIN_WING = np.array(((0., -9., 66., 4.1, .153, 1.5), (17., -6., 64., 4.2, .145, 1.25),
                      (29., 0., 59., 4.6, .137, .95), (42., 4.5, 54.5, 4.9, .131, .75),
                      (56., 7.1, 50.2, 5.3, .127, .65), (78., 9.3, 48.8, 5.9, .121, .75),
                      (105., 13.5, 47.6, 7.3, .111, .90), (125., 19., 45.8, 8.8, .119, 1.1),
                      (137., 26.3, 44.4, 10.2, .135, 1.20), (142.5, 32.1, 43.0, 10.8, .151, .90),
                      (144.4, 36.8, 41.8, 11.05, .169, .60), (145., 39., 40.8, 11.1, .22, .25)))
DUCKTAIL = np.array(((0., 121., 163.4, 13.3, .091, 1.6), (20., 123.2, 164., 13.6, .094, 1.7),
                     (37., 128.5, 164.4, 14.15, .102, 1.9), (52., 133.8, 164.3, 15.25, .108, 1.85),
                     (62., 139., 163.1, 16.3, .121, 1.7), (68., 149., 161.8, 17.3, .127, 1.35),
                     (70., 156., 160.6, 17.9, .180, .65)))
FRONT_POD = np.array(((12., -27., 13.0, 1.6, .234, .15), (23., -28., 9., 2.9, .211, .20),
                      (34., -28.4, 2.9, 3.8, .225, .25), (45., -28.7, -3.6, 4.7, .254, .40),
                      (52., -28.0, -7.2, 5.0, .305, .40), (57., -26.0, -8.8, 5.1, .319, .30),
                      (61., -22.0, -12.9, 5.25, .351, .15), (62.4, -18.9, -15.7, 5.3, .40, .08)))
REAR_POD = np.array(((14., 38., 96., 2.4, .139, .30), (26., 38., 85., 3.2, .153, .40),
                     (36., 39., 77., 3.8, .179, .45), (44., 39.5, 69.5, 4.4, .221, .45),
                     (52., 40.6, 64.7, 5.0, .283, .32), (57., 42.7, 61.1, 5.3, .310, .22),
                     (61.4, 45.6, 57.2, 5.5, .370, .16), (63.4, 49.5, 53.5, 5.7, .40, .08)))
TAIL_FIN = np.array(((13.5, 135., 160.6, 43., .14, 0.), (17., 134.2, 161.5, 44.1, .136, 0.),
                     (22., 139., 161.3, 45.8, .134, 0.), (28., 145.7, 160.3, 48.4, .131, 0.),
                     (32.5, 151.2, 158.9, 50.7, .142, 0.), (33.4, 154.1, 157.3, 51.1, .180, 0.)))
LANDING_Z = -26.
PAINT = np.array((196, 30, 57), dtype=float)
SILVER = np.array((172, 184, 198), dtype=float)
GRAPHITE = np.array((44, 48, 58), dtype=float)


def sample(stations, pitch):
    return np.unique(np.round(np.r_[stations, np.linspace(stations[0], stations[-1], math.ceil(np.ptp(stations) / pitch) + 1)], 8))


def profiles(table, pitch):
    positions = sample(table[:, 0], pitch)
    return np.column_stack((positions, PchipInterpolator(table[:, 0], table[:, 1:], axis=0)(positions)))


def signed_power(values, exponent):
    return np.sign(values) * abs(values) ** exponent


def fastback(inner=False):
    table = BODY.copy()
    if inner:
        table = table[1:-1]
        table[:, 1] -= 1.26
        table[:, 2] += 1.20
        table[:, 3] -= 1.26
    angles = np.arange(120) * (2 * np.pi / 120)
    across = signed_power(np.cos(angles), .80)
    vertical = signed_power(np.sin(angles), .93)
    rings = []
    for station, width, lower, upper in profiles(table, .76):
        bonnet = 1.75 * math.exp(-((station + 30.) / 14.) ** 2)
        shoulders = np.exp(-((abs(across) - .77) / .14) ** 2) * np.maximum(vertical, 0) ** .6
        height = (upper + lower) / 2 + (upper - lower) / 2 * vertical + bonnet * shoulders
        rings.append(np.column_stack((np.full(len(angles), station), width * across, height)))
    return skin(np.asarray(rings))


def foil_surface(table, symmetric=True, side=1, fin=False, pitch=1.25):
    if symmetric:
        table = np.vstack((table[:0:-1] * [-1, 1, 1, 1, 1, 1], table))
    rings = []
    for span, lead, trail, datum, thickness, curve in profiles(table, pitch):
        profile = airfoil(lead, trail, datum, thickness, curve)
        if fin:
            rings.append(np.column_stack((profile[:, 0], side * profile[:, 1], np.full(len(profile), span))))
        else:
            rings.append(np.column_stack((profile[:, 0], np.full(len(profile), span * side), profile[:, 1])))
    return skin(np.asarray(rings))


def z_sections(table, pitch=1., count=56, exponent=1.):
    angles = np.arange(count) * (2 * np.pi / count)
    along = signed_power(np.cos(angles), exponent)
    across = signed_power(np.sin(angles), exponent)
    rings = [np.column_stack((x + radius_x * along, y + radius_y * across, np.full(count, height)))
             for height, x, y, radius_x, radius_y in profiles(np.asarray(table), pitch)]
    return skin(np.asarray(rings))


def motor_pad(station, span):
    return z_sections([(height, station, span, radius, radius) for height, radius in
                       ((3.7, 5.9), (4.2, 6.85), (6.6, 7.65), (9.45, 7.52), (10.5, 7.23), (10.9, 6.75))])


def landing_leg(station, side):
    lean = 1. if station < 0 else -.65
    return z_sections([(height, station + offset * lean, side * span, long, wide)
                       for height, offset, span, long, wide in ((LANDING_Z, 0, 37., 4.65, 3.95),
                           (-25.60, 0, 37., 4.80, 4.10), (-24.15, -.07, 36.9, 4.54, 3.86),
                           (-22.7, -.35, 36.1, 3.67, 2.70), (-19., -.95, 34.5, 3.20, 2.15),
                           (-13.2, -1.35, 32.0, 3.42, 2.44), (-7.4, -1.10, 29.65, 4.18, 3.08),
                           (-1.4, -.42, 27.4, 5.57, 3.92), (4.1, .05, 25.9, 6.15, 4.64),
                           (6.4, .25, 25.4, 4.95, 3.55))], exponent=.64)


def channel(table, side, chord_pos, chord_radius, span_range, taper_length, wall):
    angles = np.arange(56) * (2 * np.pi / 56)
    rings = []
    outer = PchipInterpolator(table[:, 0], table[:, 1:], axis=0)
    start_span, finish_span = span_range
    for span in np.linspace(start_span, finish_span, math.ceil(finish_span - start_span) + 1):
        lead, trail, datum, thickness, camber = outer(span)
        chord = trail - lead
        factor = min(1., (finish_span + 1 - span) / taper_length)
        fraction = chord_pos + chord_radius * factor * np.cos(angles)
        station = lead + chord * fraction
        thick = 5 * thickness * chord * (.2969 * np.sqrt(fraction) - .126 * fraction - .3516 * fraction ** 2
                                           + .2843 * fraction ** 3 - .1005 * fraction ** 4)
        height = datum + camber * (np.maximum(0, fraction - .67) / .33) ** 2
        clearance = thick - wall
        if clearance.min() <= 0:
            raise RuntimeError(f'Wing passage is too close to the skin at span {span:.2f} mm')
        height += clearance * factor * np.sin(angles)
        rings.append(np.column_stack((station, np.full(len(angles), side * span), height)))
    return skin(np.asarray(rings)), outer


def vertical_bore(x, y, radius, low, high):
    return trimesh.creation.cylinder(radius, segment=((x, y, low), (x, y, high)), sections=72)


def printable_shell():
    kernel = enable_local_manifold()

    def solid(mesh):
        result = kernel.Manifold(kernel.Mesh64(vert_properties=np.ascontiguousarray(mesh.vertices, dtype=np.float64),
                                               tri_verts=np.ascontiguousarray(mesh.faces, dtype=np.uint64)))
        if result.status() != kernel.Error.NoError or result.is_empty():
            raise RuntimeError(f'Invalid input mesh: {result.status()}')
        return result

    def box(extents, center):
        return solid(trimesh.creation.box(extents, trimesh.transformations.translation_matrix(center)))

    original = trimesh.load_mesh(SOURCE / 'tail_pusher_frame.stl')
    original.apply_translation((-25.5000001, -145.0000001, LANDING_Z))
    aft_mount = solid(original) ^ box((18.6, 28, 30), (157.8, 0., 13.))
    print('Lofting fastback, swept wing and all four blended motor shoulders', flush=True)
    pieces = [solid(fastback()), solid(foil_surface(MAIN_WING)), solid(foil_surface(DUCKTAIL)), aft_mount]
    for side in (-1, 1):
        pieces.extend(solid(surface) for surface in (foil_surface(FRONT_POD, False, side),
                       foil_surface(REAR_POD, False, side), foil_surface(TAIL_FIN, False, side, fin=True, pitch=.78)))
        for station in ROTOR_X:
            pieces.extend((solid(motor_pad(station, side * abs(ROTOR_Y[0]))), solid(landing_leg(station + 1, side))))
    combined = kernel.Manifold.batch_boolean(pieces, kernel.OpType.Add)
    if len(combined.decompose()) != 1:
        raise RuntimeError('An aerodynamic surface, mount or landing foot did not join the body')
    print('Opening the electronics bay and wing powder passages', flush=True)
    bay = z_sections(((-24.5, 13.5, 0, 30.8, 11.3), (-12., 13.5, 0, 30.8, 11.3),
                      (-8.0, 13.5, 0, 30.4, 11.0), (-4.0, 13.5, 0, 30.1, 10.9)), exponent=.48)
    cuts = [solid(fastback(inner=True)), solid(bay)]
    vents = []
    for side in (-1, 1):
        for chord_pos, radius, span, taper in ((.296, .143, 129., 22.), (.579, .113, 120., 30.)):
            bore, curve = channel(MAIN_WING, side, chord_pos, radius, (11., span), taper, 1.08)
            cuts.append(solid(bore))
            for span in (58., 106.):
                lead, trail, datum, *_ = curve(span)
                x = lead + (trail - lead) * chord_pos
                cuts.append(solid(vertical_bore(x, side * span, 2.1, -4., datum)))
                vents.append([x, side * span, 4.2])
        tail_bore, tail_curve = channel(DUCKTAIL, side, .39, .17, (7.5, 52.), 22., .94)
        cuts.append(solid(tail_bore))
        for span in (24., 42.):
            lead, trail, datum, *_ = tail_curve(span)
            x = lead + .39 * (trail - lead)
            cuts.append(solid(vertical_bore(x, side * span, 1.9, 9., datum)))
            vents.append([x, side * span, 3.8])
    lift_bores = [(x + fore, y + lateral) for x in ROTOR_X for y in ROTOR_Y
                  for fore in (-3.3, 3.3) for lateral in (-3.3, 3.3)]
    cuts.extend(solid(vertical_bore(x, y, .865, -2.0, 12.4)) for x, y in lift_bores)
    cuts.extend(solid(x_cylinder(161.7, FACE_X + .5, y, z, diameter / 2 + .026)) for y, z, diameter in motor_bores())
    body = kernel.Manifold.batch_boolean([combined, *cuts], kernel.OpType.Subtract).set_tolerance(.002).simplify(.006)
    if body.status() != kernel.Error.NoError or len(body.decompose()) != 1:
        raise RuntimeError('Finished airframe must have one closed shell, including after all openings are cut')
    supports = []
    for x in ROTOR_X:
        for y in (-37., 37.):
            foot = body ^ box((12., 10., .3), (x + 1, y, LANDING_Z + .10))
            area = foot.volume() / .25
            if not 58. < area < 85.:
                raise RuntimeError(f'Bad sole contact area at {(x, y)}: {area:.2f} mm²')
            supports.append({'xy_mm': [x + 1, y], 'area_of_first_0p25mm_mm2': area})
    gauges = {f'lift_prop_{index}': vertical_bore(x, y, ROTOR_DIAMETER / 2, ROTOR_PLANE_Z - 1., ROTOR_PLANE_Z + 1.)
              for index, (x, y) in enumerate((x, y) for x in ROTOR_X for y in ROTOR_Y)}
    gauges['tail_prop'] = x_cylinder(PROP_PLANE_X - PROP_AXIAL_HALF, PROP_PLANE_X + PROP_AXIAL_HALF, 0, AXIS_Z, PROP_DIAMETER / 2)
    gauges['tail_motor'] = x_cylinder(FACE_X + .035, MOTOR_BACK_X, 0, AXIS_Z, MOTOR_DIAMETER / 2)
    gauges.update({f'tail_hole_{i}': x_cylinder(162.15, FACE_X + .2, y, z, diameter / 2 - .018)
                   for i, (y, z, diameter) in enumerate(motor_bores())})
    gauges.update({f'lift_hole_{i}': vertical_bore(x, y, .805, -1., 11.5) for i, (x, y) in enumerate(lift_bores)})
    clashes = {name: (body ^ solid(gauge)).volume() for name, gauge in gauges.items()}
    if max(clashes.values()) > .015:
        raise RuntimeError(f'Occupied installation or propeller space: {clashes}')
    raw = body.to_mesh64()
    mesh = trimesh.Trimesh(vertices=raw.vert_properties[:, :3], faces=raw.tri_verts, process=False)
    if not mesh.is_volume or mesh.body_count != 1 or abs(mesh.bounds[0, 2] - LANDING_Z) > 1e-5 or max(mesh.extents) > 300.01:
        raise RuntimeError('Single-solid or print envelope check failed')
    return mesh, {'print_envelope_mm': mesh.extents.tolist(), 'connected_shells': 1, 'estimated_PA12_g': mesh.volume * .00101,
                  'center_of_mass_mm': mesh.center_mass.tolist(), 'landing_soles': supports, 'clearout_ports_xy_d_mm': vents,
                  'gauge_intersections_mm3': clashes, 'print_box_mm': [400, 400, 400], 'new_shape_simulated': False}


def finish(mesh):
    station, span, height = mesh.triangles_center.T
    abs_span = abs(span)
    color = np.tile(PAINT, (len(station), 1))

    def ramp(values, start, end):
        unit = np.clip((values - start) / (end - start), 0, 1)
        return unit ** 2 * (3 - 2 * unit)

    def paint(tone, coverage):
        color[:] += (tone - color) * coverage[:, None]

    main_wing = (station < 99.) * ramp(abs_span, 60., 77.)
    paint(SILVER, main_wing * (1 - ramp(abs_span, 127., 143.)))
    paint(GRAPHITE, (abs_span > 20.) * ramp(-height, 10., 15.))
    paint(GRAPHITE, (station > 119.) * ramp(abs_span, 24., 33.) * ramp(height, 17.2, 23.7))
    cockpit = abs((station - 13.5) / 28.1) ** 2.9 + abs(span / 14.4) ** 2.25
    paint(GRAPHITE, (1 - ramp(cockpit, .91, 1.07)) * ramp(height, 14.3, 16.6))
    light = (((station + 33.0 + .30 * (abs_span - 12.3)) / 6.15) ** 2 + ((abs_span - 12.3) / 2.7) ** 2)
    paint(np.array([219., 229., 239.]), (1 - ramp(light, .78, 1.17)) * (height > 5.))
    lamp = ramp(station, 157.8, 160.) * (1 - ramp(station, 161., 162.6))
    paint(np.array([246., 86., 96.]), lamp * ramp(height, 13., 16.) * ramp(abs_span, 10., 18.) * (1 - ramp(abs_span, 57., 62.)))
    return np.rint(color * (31 / 255)).astype(np.uint16)


def main():
    mesh, report = printable_shell()
    translation = mesh.bounds[0].copy()
    vertices, inverse = np.unique((mesh.vertices - translation).astype(np.float32), axis=0, return_inverse=True)
    faces = inverse.reshape(-1)[mesh.faces]
    order = np.sort(faces, axis=1)
    distinct = np.all(np.diff(order, axis=1) > 0, axis=1)
    quantized = trimesh.Trimesh(vertices, faces[distinct], process=False)
    data = trimesh.exchange.stl.export_stl(quantized)
    checked = trimesh.load_mesh(BytesIO(data), file_type='stl')
    if (not checked.is_volume or checked.body_count != 1 or min(checked.area_faces) <= 0.
            or abs(checked.volume / mesh.volume - 1) > .0001):
        raise RuntimeError('STL round-trip did not preserve the continuous print shell')
    colors = finish(mesh)[distinct]
    OUTPUT.mkdir(parents=True, exist_ok=True)
    export = OUTPUT / 'carrera_911_pa12.stl'
    export.write_bytes(data)
    preview = OUTPUT / 'carrera_911_finish.stl'
    facets = np.frombuffer(bytearray(data), offset=84, dtype=[('geometry', '<f4', 12), ('attribute', '<u2')])
    red, green, blue = colors.T
    facets['attribute'] = red | (green << 5) | (blue << 10)
    header = b'GenForm Carrera 911  COLOR=' + bytes((*PAINT.astype(np.uint8), 255))
    preview.write_bytes(header.ljust(80, b' ') + struct.pack('<I', len(facets)) + facets.tobytes())
    save_json(OUTPUT / 'carrera_911.gasm', {'format': 'genform-assembly', 'version': 1,
              'parts': [part('Carrera 911 · 红黑快背、连体主翼、鸭尾', preview.name, translation)]})
    save_json(OUTPUT / 'print_check.json', {**report, 'triangles': len(facets), 'stl_sha256': hashlib.sha256(data).hexdigest()})
    print(f'Carrera: {np.round(mesh.extents, 2)} mm · {report["estimated_PA12_g"]:.2f} g · {len(facets):,} facets', flush=True)


if __name__ == '__main__':
    main()
