"""Build a one-piece, Stork-inspired 288 mm PA12 quadplane airframe."""

import argparse
from functools import partial
import itertools
from pathlib import Path

import numpy as np
from scipy.interpolate import PchipInterpolator
from shapely import Point, Polygon

from analysis_job import (CLOUDWING_ASSEMBLY, CLOUDWING_OPTIMIZED_ASSEMBLY, CLOUDWING_REFINED_ASSEMBLY,
                          CLOUDWING_REINFORCED_ASSEMBLY, CLOUDWING_WIDE_STANCE_ASSEMBLY, read, trim_files)
from build import save_json
from carrera_911 import LANDING_Z, profiles, signed_power, vertical_bore, z_sections
from carrera_case import DESIGN, LIFT_DIAMETER_MM, LIFT_NAMES, LIFT_PLANE_Z_MM, LIFT_SEAT_Z_MM, load_print_mesh, trim_mass_properties
from carrera_control import Geometry, Surface, hinge, preliminary_balance, propulsion_gauges, publish, servos, travel_check
from carrera_open_frame import foil, foil_passage, foil_section, foil_xy
from carrera_streamline import ground_report, rounded_slot, spine_mesh
from pusher import AXIS_Z, FACE_X, motor_bores
from studio_911_mesh import skin, x_cylinder


OUTPUT = DESIGN.with_name('cloudwing_288')
REFINED_OUTPUT = DESIGN.with_name('cloudwing_288_r2')
OPTIMIZED_OUTPUT = DESIGN.with_name('cloudwing_288_r3')
REINFORCED_OUTPUT = DESIGN.with_name('cloudwing_288_r4')
WIDE_STANCE_OUTPUT = DESIGN.with_name('cloudwing_288_r5')
WING = np.array(((0., -27., 62., 4.12, .155, .080), (12., -25.5, 62.3, 4.16, .150, .080),
                 (18., -18.5, 61., 4.22, .130, .080), (23., -8., 59., 4.36, .114, .080),
                 (32., -2., 57., 4.52, .114, .080), (44., .3, 55., 4.67, .113, .080),
                 (59., 2.4, 53.5, 4.96, .115, .080), (76., 5.2, 51.8, 5.40, .118, .075),
                 (97., 8.5, 49.2, 6.04, .123, .070), (117., 12.2, 47., 7.10, .133, .065),
                 (130., 15.6, 44.5, 8.45, .147, .055), (138., 18., 41., 9.65, .165, .045),
                 (142., 22., 37.8, 10.50, .181, .045), (144., 27.5, 33.8, 10.95, .220, .040)))
WING[:, 1:3] += 18. * np.interp(WING[:, 0], (0., 16., 32., 56., 86., 144.), (.35, .40, .74, .99, 1., 1.))[:, None]
TAIL = np.array(((0., 111., 161., 11.65, .110, 0.), (9., 111.7, 161., 11.66, .109, 0.),
                 (20., 115., 160.7, 11.76, .109, 0.), (32., 120., 159.1, 11.92, .116, .005),
                 (43., 125.5, 156.7, 12.2, .128, .008), (51., 130.5, 153.6, 12.5, .150, .010),
                 (55., 135.3, 150.5, 12.8, .170, .010), (57., 141.5, 147.5, 12.95, .217, .010)))
TAIL[:, 0] *= 61. / 57.
FIN = np.array(((10.9, 116.5, 160.7, 0., .128, 0.), (15., 118.5, 160.5, 0., .130, 0.),
                (23., 122.2, 160.1, 0., .132, 0.), (32., 129.2, 159.5, 0., .153, 0.),
                (39., 134.8, 157.5, 0., .175, 0.), (44., 139.5, 155.6, 0., .193, 0.),
                (46.2, 143.2, 153.5, 0., .215, 0.), (47.2, 147., 151.3, 0., .240, 0.)))
SPINE = np.array(((-55.5, .65, 1.0, 2.1), (-55.1, 3.2, -.4, 3.6), (-53.9, 6.5, -3., 6.1),
                  (-51.1, 10.6, -6.7, 9.4), (-46., 14.9, -9.5, 12.3), (-38., 16.4, -10.45, 14.),
                  (-26., 17.2, -10.8, 14.7), (-8., 17.7, -10.55, 14.85), (12., 17.9, -9.6, 14.55),
                  (29., 17.4, -8.7, 13.55), (46., 15.15, -7.7, 12.1), (60., 12.05, -5.7, 11.3),
                  (78., 8.65, -2.6, 11.6), (100., 6.65, 1., 13.), (120., 5.85, 3.85, 15.1),
                  (140., 5.55, 5., 16.4), (152., 6.10, 5.1, 17.1), (159., 6.82, 5.2, 18.4),
                  (162.3, 7.24, 5.18, 19.4), (165., 7.35, 5.25, 19.95)))
OPTIMIZED_SPINE = np.vstack((((-53.4, .61, 1.1, 2.1), (-53.0, 3.15, -.25, 3.56), (-51.85, 6.45, -2.8, 6.),
                              (-49.1, 10.55, -6.32, 9.25)), SPINE[4:]))
SPINE_PASSAGE = np.array(((22., 3.7, -2.2, 3.4), (37., 6.3, -4.4, 5.5), (51., 7.55, -4.12, 7.5),
                          (64., 7.8, -2.55, 8.6), (80., 6.12, .4, 9.1), (100., 4.7, 3.48, 10.8),
                          (123., 3.8, 5.82, 12.7), (140., 3.55, 6.85, 13.9), (151., 2.45, 8.05, 13.2),
                          (154., 1.45, 9.25, 12.4)))
UPPER_CHAMBER = np.array(((-43., 2.3, 7.4, 8.65), (-38., 6.8, 7.36, 10.50), (-28., 10.3, 7.32, 11.95),
                          (-15., 11.55, 7.32, 12.40), (-4., 11.7, 7.32, 12.52), (7., 11.15, 7.32, 12.40),
                          (18., 10.1, 6.10, 11.9), (27., 8.4, 4.66, 11.1), (36., 6.4, 3.25, 9.8),
                          (45., 4., 2.70, 8.60), (48., 2.1, 3.20, 7.0)))
BATTERY = (50., 24., 14.)
BATTERY_X, BATTERY_ROOF = -20.1, 5.8
ELECTRONICS_X = (9.5, 36.)
FOOT_X = (7., 49.)
RECESSED_FOOT_X = (20.75, FOOT_X[1])
WIDE_FOOT_X = (23.5, 53.125)
FOOT_HALF_TRACK_MM = 35.
WIDE_HALF_TRACK_MM = 44.625
REINFORCED_SKIN_MM = 1.65
DISK_SPAN = 65.
DISK_X = (-14.5, 101.7)


def wing_passages(reinforced):
    return (
        ('inner_wing', WING, (.378, .229, 32., 54., 8., REINFORCED_SKIN_MM if reinforced else 1.13, 0.), (36., 48.)),
        ('outer_wing', WING, (.378, .176 if reinforced else .230, 69., 133., 17.,
                              REINFORCED_SKIN_MM if reinforced else 1.13, 0.), (77., 113.)),
        ('tail', TAIL, (.365, .184, 13., 48., 14., REINFORCED_SKIN_MM if reinforced else 1.05, 0.), (20., 37.)),
    )


def rotor_layout(spine_profile=SPINE):
    spine = profiles(spine_profile, 1.0)
    centerline = Polygon(np.r_[spine[:, :2], spine[::-1, :2] * (1., -1.)])
    outlines = {'wing_mm': foil_xy(WING), 'tail_mm': foil_xy(TAIL), 'spine_mm': centerline}
    centers = np.asarray([(station, side * DISK_SPAN, LIFT_PLANE_Z_MM)
                          for station, side in itertools.product(DISK_X, (-1., 1.))])
    gaps = {name: {key: outline.distance(Point(station, abs(span))) - LIFT_DIAMETER_MM / 2.
                   for key, outline in outlines.items()}
            for name, (station, span, _) in zip(LIFT_NAMES, centers, strict=True)}
    if min(value for row in gaps.values() for value in row.values()) < 5.:
        raise RuntimeError(f'Lift disk projection approaches a lifting surface or the spine: {gaps}')
    return centers, gaps


def wing_root_fairings():
    wing = PchipInterpolator(WING[:, 0], WING[:, 1:], axis=0)
    fraction = np.linspace(0., 1., 29)
    rings = []
    for station, width, low, high in profiles(SPINE, .80):
        if not 14. <= station <= 64.:
            continue
        inner, outer = .63 * width, width + 12.5
        span = inner + (outer - inner) * fraction

        def spine_top(span_pos):
            elliptic = np.maximum(0., 1. - (span_pos / width) ** (2. / .68))
            return (high + low) / 2. + (high - low) / 2. * elliptic ** (.72 / 2.)

        def wing_faces(span_pos):
            lead, trail, datum, thickness, camber = np.moveaxis(wing(span_pos), -1, 0)
            chord = trail - lead
            center, depth = foil_section((station - lead) / chord, chord, datum, thickness, camber)
            return center + depth, center - depth

        y_delta = .035
        start_slope = (spine_top(inner + y_delta) - spine_top(inner - y_delta)) / (2. * y_delta)
        stop_slope = (wing_faces(outer + y_delta)[0] - wing_faces(outer - y_delta)[0]) / (2. * y_delta)
        outer_top, outer_bottom = wing_faces(span)
        envelope = np.maximum(outer_top, np.where(span < width, spine_top(span), outer_bottom))
        weight = np.clip(min((station - 14.) / 10., (64. - station) / 10.), 0., 1.)
        weight = weight * weight * (3. - 2. * weight)
        blend = ((1. + 2. * fraction) * (1. - fraction) ** 2 * spine_top(inner)
                 + fraction * (1. - fraction) ** 2 * (outer - inner) * start_slope
                 + fraction ** 2 * (3. - 2. * fraction) * outer_top[-1]
                 + fraction ** 2 * (fraction - 1.) * (outer - inner) * stop_slope)
        top = envelope + weight * np.maximum(0., blend - envelope) - .12
        rings.append(np.column_stack((np.full(2 * len(span), station), np.r_[span, span[::-1]],
                                      np.r_[top, (outer_bottom + .40)[::-1]])))
    return [skin(np.asarray(rings) * (1., side, 1.), cap='strip') for side in (-1., 1.)]


def arm_reach(station, span, front):
    lead, trail, datum, *_ = PchipInterpolator(WING[:, 0], WING[:, 1:], axis=0)(abs(span))
    return (lead - station if front else station - trail), datum


def lift_arm(station, span, front, refined=False, optimized=False):
    inward = 1. if front else -1.
    reach, datum = arm_reach(station, span, front)
    sections = np.asarray(((-6.8, 1.05, 6.32, .96), (-4.6, 3.77, 6.34, 1.65),
                           (0., 5.38, 6.23, 2.20), (7., 4.1, 5.33, 2.35),
                           (.57 * reach, 3.62, 4.30, 2.21), (.81 * reach, 3.90, 4.14, 2.17),
                           (reach, 4.45, 4.00, 2.16), (reach + 6., 6.08, datum - .68, 2.4),
                           (reach + 13., 6.25, datum - .48, 2.10), (reach + 20., 4.6, datum - .25, 1.30)))
    if refined:
        sections[3:] = ((6.2, 4.30, 5.67, 2.22), (.57 * reach, 3.58, 4.92, 2.14),
                        (.80 * reach, 3.96, 4.51, 2.20), (reach, 5.35, 4.25, 2.38),
                        (reach + 6., 7.16, datum - .66, 2.20), (reach + 13., 7.03, datum - .49, 1.80),
                        (reach + 20., 4.65, datum - .25, 1.18))
    if optimized:
        sections[:] = ((-7.05, 1.08, 6.38, 1.02), (-4.9, 4.74, 6.48, 2.04),
                       (0., 6.06, 6.52, 2.53), (6.3, 4.75, 5.93, 2.38),
                       (.57 * reach, 4.45, 5.46, 2.31), (.80 * reach, 4.78, 4.88, 2.31),
                       (reach, 5.72, 4.42, 2.44), (reach + 6., 7.10, datum - .62, 2.16),
                       (reach + 13., 6.7, datum - .52, 1.75), (reach + 20., 4.6, datum - .28, 1.18))
    angles = np.arange(56) * (2 * np.pi / 56)
    across, vertical = signed_power(np.cos(angles), .77), signed_power(np.sin(angles), .85)
    return skin(np.asarray([np.column_stack((np.full(len(angles), station + inward * offset),
                                              span + width * across, height + depth * vertical))
                            for offset, width, height, depth in profiles(sections, .88)]))


def landing_blade(station, side, *, front, refined=False, optimized=False, half_track=FOOT_HALF_TRACK_MM):
    sweep = 1. if front else -.65
    rows = ((LANDING_Z, 0., 35., 4.55, 3.12), (-25.65, 0., 35., 4.8, 3.34),
            (-24.35, .26, 34.65, 4.68, 3.12), (-21.1, 1.15, 33., 3.62, 2.31),
            (-15.2, 2.6, 30.7, 3.42, 2.30), (-8.2, 4.25, 27.75, 4.12, 2.74),
            (-2.15, 5.0, 25., 5.85, 3.62), (2.4, 5.18, 24.15, 6.8, 4.38),
            (5.65, 5.22, 24.05, 5.75, 3.88))
    if refined:
        rows = (*rows[:5], (-8.2, 4.25, 27.75, 4.20, 2.91), (-2.15, 5.0, 25., 6.30, 3.99),
                (2.4, 5.18, 24.15, 7.45, 5.03), (6.45, 5.22, 24.05, 6.55, 4.58))
    if optimized:
        rows = (*rows[:4], (-15.2, 2.6, 30.7, 3.76, 2.55), (-8.2, 4.25, 27.75, 4.66, 3.25),
                (-2.15, 5.0, 25., 6.67, 4.18), (2.4, 5.18, 24.15, 7.50, 5.09),
                (6.45, 5.22, 24.05, 6.56, 4.60))
    def spread(height):
        return (half_track - FOOT_HALF_TRACK_MM) * np.interp(height, (-26., -24.35, -15.2, -2.15, 6.45),
                                                           (1., 1., .78, .43, .38))

    return z_sections([(height, station + sweep * offset, side * (span + spread(height)), chord, width)
                       for height, offset, span, chord, width in rows], exponent=.79)


def compartments(geo):
    battery = rounded_slot(geo, (BATTERY_X - 26.6, -13.4, -16.), (BATTERY_X + 26.6, 13.4, BATTERY_ROOF), 2.2)
    electronics = rounded_slot(geo, (ELECTRONICS_X[0], -9.8, -16.), (ELECTRONICS_X[1], 9.8, 3.45), 2.0)
    wire = rounded_slot(geo, (5.4, -2.65, -15.5), (13., 2.65, 2.8), 1.1)
    anchors, windows = [], {}
    for station, side in itertools.product((-33., -4.5), (-1., 1.)):
        rows = [(-8.6, station, side * 15.25, 3.32, 1.78), (-7.8, station, side * 15.35, 4.13, 2.28),
                (-4.5, station, side * 15.40, 4.44, 2.70), (-1., station, side * 15.30, 4.08, 2.58),
                (3.15, station, side * 14.85, 2.45, 1.70)]
        anchors.append(geo.solid(z_sections(rows, pitch=.78, count=48, exponent=.77)))
        inner, outer = sorted((side * 12.4, side * 21.))
        windows[f'strap_{station:g}_{side:+g}'] = geo.box((station - 2.62, inner, -6.33),
                                                          (station + 2.62, outer, -3.95))
    return anchors, [battery, electronics, wire], windows


def drain_passages(geo, wing, tail, spine, electronics, refined=False, reinforced=False):
    passages, ports, gauges = [], [], {}
    for side in (-1, 1):
        for name, table, shape, spans in wing_passages(reinforced):
            host = tail if name == 'tail' else wing
            mesh, curve = foil_passage(table, side, *shape)
            passage = geo.solid(mesh)
            if passage.volume() - (host ^ passage).volume() > .05:
                raise RuntimeError(f'{name} passage exceeds the airfoil')
            openings = []
            for span in spans:
                lead, trail, datum, *_ = curve(span)
                station = lead + shape[0] * (trail - lead)
                openings.append((station, side * span, datum + .10, 2.22))
            passages.append((f'{name}_{side:+d}', passage, openings))
    tube = geo.solid(spine_mesh(SPINE_PASSAGE))
    if tube.volume() - (tube ^ spine).volume() > .08 or (tube ^ electronics).volume() < 14.:
        raise RuntimeError('The spine passage must be inside the frame and open to the electronics bay')
    passages.append(('spine', tube, [(station, 0., top, 2.48) for station, top in ((61., 2.9), (110., 8.9), (142., 11.1))]))
    if refined:
        chamber_profile = UPPER_CHAMBER.copy()
        if reinforced:
            chamber_profile[:, 2] += np.interp(chamber_profile[:, 0], (-43., 7., 18.), (.40, .40, 0.))
        chamber = geo.solid(spine_mesh(chamber_profile))
        if chamber.volume() - (chamber ^ spine).volume() > .08 or (chamber ^ tube).volume() < 50.:
            raise RuntimeError('The upper chamber must stay inside the fuselage and connect to its powder passage')
        passages.append(('upper_chamber', chamber, [(15.63, -.42, 9.15, 2.6), (31.58, .38, 7.65, 2.6)]))
    for name, channel, openings in passages:
        for index, (station, span, top, radius) in enumerate(openings):
            bore = geo.solid(vertical_bore(station, span, radius, -15., top))
            volume = (bore ^ channel).volume()
            if volume < 8.:
                raise RuntimeError(f'{name}: powder outlet {index} does not open into the channel ({volume:.2f} mm³)')
            gauges[f'{name}_powder_{index}'] = bore
            ports.append({'passage': name, 'xy_mm': [station, span], 'diameter_mm': 2. * radius,
                          'opening_overlap_mm3': volume})
    return [channel for _, channel, _ in passages], gauges, ports


def motor_mount_holes(geo, centers):
    holes, gauges = {}, {}
    for name, (station, span, _) in zip(LIFT_NAMES, centers, strict=True):
        for index, (dx, dy) in enumerate(itertools.product((-3.3, 3.3), repeat=2)):
            key = f'{name}_bore_{index}'
            holes[key] = geo.solid(vertical_bore(station + dx, span + dy, .885, 3., LIFT_SEAT_Z_MM + .6))
            gauges[key] = geo.solid(vertical_bore(station + dx, span + dy, .85, 3.05, LIFT_SEAT_Z_MM + .30))
    for index, (span, height, diameter) in enumerate(motor_bores()):
        key = f'pusher_bore_{index}'
        holes[key] = geo.solid(x_cylinder(157.9, FACE_X + .5, span, height, diameter / 2 + .05))
        gauges[key] = geo.solid(x_cylinder(158.1, FACE_X + .30, span, height, diameter / 2))
    return holes, gauges


def finish(mesh, moving=False, refined=False, optimized=False):
    station, span, height = mesh.triangles_center.T
    ivory, graphite, teal = (np.asarray(tone) for tone in ((223., 228., 225.), (60., 72., 79.), (88., 137., 145.)))
    paint = np.tile(ivory if not moving else (.62 * ivory + .38 * teal), (len(station), 1))

    def shade(tone, fraction):
        scale = np.clip(fraction, 0., 1.)
        paint[:] += (tone - paint) * (scale * scale * (3. - 2. * scale))[:, None]

    if optimized:
        paint[:] = np.array((183., 196., 207.)) if not moving else np.array((56., 77., 89.))
        shade(np.array((37., 52., 63.)), (-height - 3.8) / 18.5)
        tip = np.where(station < 85., (abs(span) - 131.) / 12., (abs(span) - 51.5) / 8.6)
        shade(np.array((48., 112., 123.)), .69 * tip)
        return np.rint(paint).astype(np.uint8)

    shade(teal, np.where(station < 85., (abs(span) - 124.) / 15., (abs(span) - 47.5) / 8.5) * (.65 if refined else .86))
    shade(graphite, (-height - 5.5) / 14.0)
    if refined:
        hubs = np.hypot(abs(span) - DISK_SPAN, np.minimum(abs(station - DISK_X[0]), abs(station - DISK_X[1])))
        shade(graphite, np.clip((9.0 - hubs) / 3.2, 0., 1.) * .43)
    else:
        rails = np.clip((11. - abs(abs(span) - DISK_SPAN)) / 4.5, 0., 1.)
        shade(graphite, rails * np.maximum((-7.0 - station) / 12., (station - 57.) / 12.))
    return np.rint(paint).astype(np.uint8)


def build(refined=False, optimized=False, reinforced=False, *, wide_stance=False, pocket_reference=None):
    reinforced = reinforced or wide_stance
    optimized = optimized or reinforced
    refined = refined or optimized
    geo = Geometry()
    spine_profile = OPTIMIZED_SPINE if optimized else SPINE
    foot_stations = WIDE_FOOT_X if wide_stance else RECESSED_FOOT_X if reinforced else FOOT_X
    half_track = WIDE_HALF_TRACK_MM if wide_stance else FOOT_HALF_TRACK_MM
    centers, gaps = rotor_layout(spine_profile)
    print('Lofting the fuselage and wings; fusing the four motor mounts and landing feet', flush=True)
    wing, tail, fin = (geo.solid(foil(table, symmetric=not vertical, fin=vertical))
                       for table, vertical in ((WING, False), (TAIL, False), (FIN, True)))
    spine = geo.solid(spine_mesh(spine_profile))
    pusher = geo.solid(x_cylinder(161.6, FACE_X, 0., AXIS_Z, 7.45))
    arms = [geo.solid(lift_arm(station, span, index < 2, refined, optimized)) for index, (station, span, _) in enumerate(centers)]
    seats = [geo.solid(z_sections([(height, station, span, radius, radius) for height, radius in
                                  ((5.02, 6.05), (6.45, 7.20), (7.55, 7.45), (9.9, 7.38), (LIFT_SEAT_Z_MM, 7.16))]))
             for station, span, _ in centers]
    feet = [geo.solid(landing_blade(station, side, front=index == 0, refined=refined, optimized=optimized, half_track=half_track))
            for index, station in enumerate(foot_stations) for side in (-1, 1)]
    joins = {name: (left ^ right).volume() for name, left, right in
             (('wing_to_spine', wing, spine), ('tail_to_spine', tail, spine),
              ('fin_to_tail', fin, tail), ('pusher_to_spine', pusher, spine))}
    if min(joins.values()) < 80. or min((seat ^ arm).volume() for seat, arm in zip(seats, arms, strict=True)) < 105.:
        raise RuntimeError(f'Insufficient primary joint overlap: {joins}')
    anchors, bays, windows = compartments(geo)
    base = geo.merge((wing, tail, fin, spine, pusher, *arms, *seats, *feet))
    fairing_volume = 0.
    if refined:
        fairings = [geo.solid(mesh) for mesh in wing_root_fairings()]
        for fairing in fairings:
            if min((fairing ^ wing).volume(), (fairing ^ spine).volume()) < 250.:
                raise RuntimeError('The wing-root blend must overlap both primary shells')
            added = (fairing - base).volume()
            if not 60. < added < 3500.:
                raise RuntimeError(f'Unexpected wing-root fairing volume: {added:.2f} mm³')
            fairing_volume += added
        base = geo.merge((base, *fairings))
    if min((anchor ^ base).volume() for anchor in anchors) < 40.:
        raise RuntimeError('A strap bridge does not tie into the fuselage')
    channels, cleanouts, ports = drain_passages(geo, wing, tail, spine, bays[1], refined, reinforced)
    holes, motor_gauges = motor_mount_holes(geo, centers)
    opening_gauges = {**windows, **cleanouts, **motor_gauges}
    surfaces = [Surface(f'{key}_{suffix}', f'{label}{name}', table, side, span, fraction)
                for key, name, table, span, fraction in (('aileron', '副翼', WING, (84., 138.5), .680),
                                                         ('elevator', '升降舵', TAIL, (10.5, 51.2), .684))
                for suffix, label, side in (('left', '左', -1), ('right', '右', 1))]
    surfaces.append(Surface('rudder', '方向舵', FIN, 1, (17.2, 43.), .648, True))
    moving, details, slots, bearings, bores = {}, {}, [], [], []
    for surface in surfaces:
        moving[surface.key], slot, mounts, bore, details[surface.key] = hinge(geo, surface)
        slots.append(slot)
        bearings.extend(mounts)
        bores.append(bore)
    cuts = [*bays, *channels, *windows.values(), *cleanouts.values(), *holes.values()]
    body = geo.cut(geo.merge((base, *anchors)), [*cuts, *slots])
    if min((body ^ lug).volume() for lug in bearings) < 2.5:
        raise RuntimeError('A hinge bearing does not tie into the fixed spar')
    layout = [('aileron_left', 37.95, -88., .60, False, 5.90), ('aileron_right', 37.95, 88., .60, False, 5.90),
              ('elevator_left', 30., -15.25, -9.85, False, 1.6), ('elevator_right', 30., 15.25, -9.85, False, 1.6),
              ('rudder', 48.5, 0., -8.9, False, .2)]
    pads, pilots, servo_gauges, servo_seats = servos(geo, body, layout)
    body = geo.cut(geo.merge((body, *pads, *bearings)), [*cuts, *bores, *pilots])
    body = body.set_tolerance(.001).simplify(.006)
    topology = None
    if optimized:
        from cloudwing_topology import optimize_arms

        reaches = [arm_reach(centers[index, 0], centers[index, 1], index == 0)[0] for index in (0, 2)]
        body, topology = optimize_arms(geo, body, centers, reaches, reference=pocket_reference)
    items = {name: geo.mesh(product, name) for name, product in [('frame', body), *moving.items()]}
    battery_low = (BATTERY_X - BATTERY[0] / 2., -BATTERY[1] / 2.)
    battery_high = (BATTERY_X + BATTERY[0] / 2., BATTERY[1] / 2.)
    pack = geo.box((*battery_low, -19.), (*battery_high, BATTERY_ROOF - .04))
    roof_top = BATTERY_ROOF + (1.64 if reinforced else 1.24)
    roof = geo.box((*battery_low, BATTERY_ROOF + .04), (*battery_high, roof_top))
    coverage = (roof ^ body).volume() / roof.volume()
    if coverage < .997:
        raise RuntimeError(f'Battery roof coverage is {coverage:.2%}')
    propulsion = list(propulsion_gauges(geo, centers))
    fixed = {name: (body ^ gauge).volume() for name, gauge in [*propulsion, *servo_gauges, *opening_gauges.items(), ('battery', pack)]}
    blocked = {name: value for name, value in fixed.items() if value > .035}
    if blocked:
        raise RuntimeError(f'Blocked fixed-frame clearances: {blocked}')
    retained_feet = [(body ^ (foot ^ wing)).volume() for foot in feet]
    retained_arms = [(body ^ (arm ^ wing)).volume() for arm in arms]
    if min(retained_feet) < 170. or min(retained_arms) < 240.:
        raise RuntimeError(f'A load-bearing connection was cut away: feet {retained_feet}, arms {retained_arms}')
    print('Checking four rotor disks, tail drive and five control surfaces through ±20°', flush=True)
    swept = travel_check(body, moving, details, propulsion, servo_gauges)
    battery_center = (BATTERY_X, 0., BATTERY_ROOF - BATTERY[2] / 2.)
    equipment = [('tail_motor', 4.5, (171., 0., AXIS_Z)), ('battery', 40., battery_center),
                 ('flight_electronics', 6., (float(np.mean(ELECTRONICS_X)), 0., .0)), ('pins_and_links', 2., (76., 0., 4.))]
    balance = preliminary_balance(items, centers, servo_seats, WING, TAIL, equipment)
    ground = ground_report(items['frame'], centers, balance['example_cg_mm'], foot_stations)
    report = {'one_piece_fixed_structure': True, 'fixed_frame_envelope_mm': items['frame'].extents.tolist(),
              'nose': {'fuselage_tip_x_mm': float(spine_profile[0, 0]), 'battery_center_mm': battery_center,
                       'battery_case_xyz_mm': BATTERY, 'insertion_direction': 'bottom', 'battery_roof_coverage': coverage},
              'motor_disk_centers_xyz_mm': centers.tolist(), 'disk_projection_gaps': gaps,
              'primary_joint_intersections_mm3': joins, 'retained_foot_root_mm3': retained_feet,
              'retained_arm_wing_intersections_mm3': retained_arms, 'powder_ports': ports,
              'keepout_intersection_mm3': fixed, 'ground': ground, 'servo_seats': servo_seats,
              'surface_hinges': details, 'hinge_positions_step_deg': 5., 'max_intersection_at_sampled_hinge_positions_mm3': swept,
              'balance_screen': balance, 'flight_geometry': {'wing_stations': WING.tolist(), 'tail_stations': TAIL.tolist(),
                                                            'fin_stations': FIN.tolist(), 'foot_centers_x_mm': list(foot_stations),
                                                            'flaps': {surface.key: {'span_mm': list(surface.span),
                                                                                   'hinge_chord_fraction': surface.fraction}
                                                                      for surface in surfaces}}}
    if refined:
        report['root_fairings_added_before_cuts_mm3'] = fairing_volume
        report['upper_chamber_volume_before_outlets_mm3'] = channels[-1].volume()
    if wide_stance:
        report['flight_geometry']['foot_half_track_mm'] = half_track
    if reinforced:
        from cloudwing_print_check import reinforcement_check

        print('Checking recessed feet and reinforced wall thickness', flush=True)
        report['reinforcement_check'] = reinforcement_check(items['frame'], report, wing_passages(True))
    return items, details, report, topology


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    revision = parser.add_mutually_exclusive_group()
    revision.add_argument('--refine', action='store_true', help='Build the blended wing-root and drained upper-chamber revision.')
    revision.add_argument('--optimize', action='store_true', help='Build the rounded motor-arm revision with optimized underside pockets.')
    revision.add_argument('--reinforce', action='store_true', help='Build R4 with recessed front feet and thicker cavity walls.')
    revision.add_argument('--wide-stance', action='store_true', help='Build R5 with the reinforced skins and wider landing feet.')
    parser.add_argument('--baseline', type=Path, help='Verified previous revision (R2 for R3, R3 for R4, R4 for R5).')
    args = parser.parse_args(argv)
    reinforced = args.reinforce or args.wide_stance
    optimized = args.optimize or reinforced
    output = args.output or (WIDE_STANCE_OUTPUT if args.wide_stance else REINFORCED_OUTPUT if args.reinforce else
                             OPTIMIZED_OUTPUT if args.optimize else REFINED_OUTPUT if args.refine else OUTPUT)
    if (output / 'control_check.json').exists() or optimized and output.exists() and any(output.iterdir()):
        parser.error('Use a new output folder for this build.')
    pocket_reference = None
    if optimized:
        reference_assembly, reference_folder = (
            (CLOUDWING_REINFORCED_ASSEMBLY, REINFORCED_OUTPUT) if args.wide_stance else
            (CLOUDWING_OPTIMIZED_ASSEMBLY, OPTIMIZED_OUTPUT) if args.reinforce else
            (CLOUDWING_REFINED_ASSEMBLY, REFINED_OUTPUT))
        reference = args.baseline or reference_folder
        if trim_files(reference)[1] != reference_assembly:
            raise ValueError(f'Select the verified {reference_assembly} as the topology comparison reference.')
        _, baseline = load_print_mesh(reference)
        if reinforced:
            pocket_reference = read(reference / 'topology_report.json')
            if (pocket_reference['result_assembly'] != reference_assembly
                    or pocket_reference['result_sha256'] != baseline['verified_input_sha256']):
                raise ValueError(f'The topology reference does not match {reference_assembly}.')
    refined = args.refine or optimized
    items, details, report, topology = build(refined, optimized, reinforced, wide_stance=args.wide_stance,
                                             pocket_reference=pocket_reference)
    assembly, name = ((CLOUDWING_WIDE_STANCE_ASSEMBLY, '云翼 288 · 宽脚距版') if args.wide_stance
                      else (CLOUDWING_REINFORCED_ASSEMBLY, '云翼 288 · 收脚加厚版') if args.reinforce
                      else (CLOUDWING_OPTIMIZED_ASSEMBLY, '云翼 288 · 一体导流版') if args.optimize
                      else (CLOUDWING_REFINED_ASSEMBLY, '云翼 288 · 圆顺轻量版') if args.refine
                      else (CLOUDWING_ASSEMBLY, '云翼 288 · 一体机架'))
    publish(output, items, details, report, assembly_name=assembly, frame_label=name,
            colors=partial(finish, refined=refined, optimized=optimized))
    if topology is not None:
        from cloudwing_topology import plot_density

        _, result = load_print_mesh(output)
        baseline_mass, _, _ = trim_mass_properties(baseline)
        final_mass, _, _ = trim_mass_properties(result)
        topology.update(reference_assembly=reference_assembly, reference_sha256=baseline['verified_input_sha256'],
                        reference_loaded_mass_g=baseline_mass, final_loaded_mass_g=final_mass,
                        result_assembly=assembly, result_sha256=result['verified_input_sha256'])
        save_json(output / 'topology_report.json', topology)
        plot_density(topology, output / 'topology_density.png')
    print(f'PA12 pack: {np.round(report["bed_envelope_mm"], 2)} mm; '
          f'example takeoff mass {report["balance_screen"]["example_mass_g"]:.2f} g', flush=True)


if __name__ == '__main__':
    main()
