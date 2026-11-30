"""Build the short-nose Carrera with a battery pocket inside the continuous wing root."""

import argparse
from dataclasses import dataclass, replace
from functools import partial
import itertools
from pathlib import Path

import numpy as np
from scipy.interpolate import PchipInterpolator
from shapely import Point
from shapely.ops import nearest_points

from analysis_job import LOW_WING_ASSEMBLY, SMOOTH_WING_ASSEMBLY
from carrera_911 import landing_leg, profiles, signed_power, vertical_bore, z_sections
from carrera_case import DESIGN, LIFT_DIAMETER_MM, LIFT_NAMES, LIFT_PLANE_Z_MM, LIFT_SEAT_Z_MM
from carrera_control import Geometry, Surface, hinge, preliminary_balance, propulsion_gauges, publish, servos, travel_check
from carrera_open_frame import foil, foil_passage, foil_xy
from pusher import AXIS_Z, FACE_X, PROP_AXIAL_HALF, PROP_DIAMETER, PROP_PLANE_X, motor_bores
from studio_911_mesh import skin, x_cylinder


OUTPUT = DESIGN.with_name('carrera_short_nose')
ASSEMBLY = 'carrera_short_nose.gasm'
TRIM_OUTPUT = DESIGN.with_name('carrera_short_nose_trim')
TRIM_ASSEMBLY = 'carrera_short_nose_trim.gasm'
SMOOTH_WING_OUTPUT = DESIGN.with_name('carrera_smooth_wing')
LOW_WING_OUTPUT = DESIGN.with_name('carrera_low_wing')
WING = np.array(((0., -47., 82., 4.30, .106, .07), (9., -46., 82.4, 4.35, .105, .07),
                 (16., -42.8, 83.9, 4.42, .103, .07), (28., -26.5, 88., 4.60, .097, .07),
                 (43., -.5, 95., 5.00, .093, .075), (60., 23., 103., 5.68, .093, .075),
                 (77., 34., 105., 6.69, .098, .07), (96., 40., 104., 7.80, .103, .065),
                 (106., 43., 104., 8.45, .109, .060), (128., 48., 101., 9.52, .118, .055),
                 (138., 53., 99., 9.94, .126, .052), (143., 57.5, 95.5, 10.12, .136, .05),
                 (144., 63., 90.5, 10.16, .152, .05)))
TAIL = np.array(((0., 108., 159.8, 11.75, .098, .0), (12., 108.5, 159.7, 11.79, .097, .0),
                 (30., 113., 157.6, 12.04, .101, .01), (43., 118.3, 156., 12.34, .111, .015),
                 (49., 124.2, 153.7, 12.49, .13, .02), (52., 130., 150.8, 12.58, .146, .02),
                 (54., 136., 147., 12.64, .178, .02)))
FIN = np.array(((11., 115., 159.1, 0., .129, 0.), (16., 118., 159.2, 0., .131, 0.),
                (24., 124., 158.7, 0., .135, 0.), (33., 132.2, 157.1, 0., .152, 0.),
                (40., 138.8, 155.2, 0., .178, 0.), (42., 142.3, 153.7, 0., .204, 0.),
                (43., 146., 151.3, 0., .240, 0.)))
SPINE = np.array(((44., 3.2, .5, 7.3), (54., 7.6, -.65, 7.95), (65., 9.55, -1.6, 8.35),
                  (76., 9.6, -1.55, 9.0), (85., 9.25, -1.05, 10.12),
                  (98., 7.0, .45, 11.65), (112., 5.6, 2.3, 13.55),
                  (129., 4.6, 4.6, 14.15), (147., 4.60, 5.05, 14.48), (156., 5.55, 4.9, 15.25),
                  (163.8, 6.4, 5.20, 16.25), (165., 6.42, 5.25, 16.20)))
SPINE_PASSAGE = np.array(((76., 2.4, 1.9, 5.7), (85., 6.5, 1.6, 8.02), (98., 4.95, 3.05, 9.75),
                          (112., 3.7, 4.0, 11.4), (126., 2.95, 5.95, 12.3), (143., 2.6, 6.75, 12.8),
                          (151., 2., 7.20, 12.65), (153., 1.2, 8.05, 12.25)))
DISK_RADIUS = LIFT_DIAMETER_MM / 2.


@dataclass(frozen=True)
class Layout:
    wing: np.ndarray
    tail: np.ndarray
    feet: tuple = (16., 72.)
    disk_span: float = 86.
    front_rotor: float | None = None
    battery_x: tuple = (-38., 16.)
    battery_half_width: float = 13.25
    battery_floor_z: float = 1.8
    battery_case_xyz: tuple = (50., 24., 8.)
    battery_mass_g: float = 27.
    electronics_x: tuple = (23., 51.)
    electronics_top_z: float = 4.5
    compact_mounts: bool = False
    tip_pods: bool = False

    @property
    def transverse_battery(self):
        return self.battery_case_xyz[1] > self.battery_case_xyz[0]


ORIGINAL = Layout(WING, TAIL)
TRIM_WING = WING.copy()
TRIM_WING[:, 1:3] = ((-47., 67.), (-46.4, 67.6), (-43., 70.), (-29., 76.), (4., 88.), (36., 101.),
                     (55., 107.), (62., 109.), (65., 109.), (70., 106.), (73., 103.), (77., 98.), (82., 94.))
TRIM_WING[:, 4] *= .95
TRIM_WING[-3:, 4] += (.01, .015, .075)
TRIM_TAIL = TAIL.copy()
TRIM_TAIL[:, 0] *= 1.185
TRIMMED = Layout(TRIM_WING, TRIM_TAIL, feet=(14., 65.), disk_span=99., front_rotor=2.,
                 battery_x=(-32.5, -5.5), battery_half_width=26.35, battery_floor_z=4.1,
                 battery_case_xyz=(24., 50., 14.), battery_mass_g=40.,
                 electronics_x=(-30.5, -3.5), electronics_top_z=2.0)
SMOOTH_WING = TRIM_WING.copy()
SMOOTH_WING[:, 1:3] = ((-47., 79.), (-46.5, 79.1), (-43.2, 79.7), (-30.7, 81.2),
                      (1.4, 84.), (30.4, 88.), (49.8, 92.), (57.4, 94.), (57.8, 94.),
                      (63.6, 93.), (65., 91.), (66.6, 88.), (68., 83.))
SMOOTH_WING[:, 4] *= np.diff(TRIM_WING[:, 1:3], axis=1).ravel() / np.diff(SMOOTH_WING[:, 1:3], axis=1).ravel()
SMOOTH = replace(TRIMMED, wing=SMOOTH_WING, disk_span=93.5, front_rotor=8.25, compact_mounts=True)
LOW_WING = np.array(((0., -43., 67., 4.30, 10.8, .070), (14., -42.8, 67., 4.33, 10.8, .070),
                     (22., -42., 67.3, 4.38, 10.7, .070), (27., -39.8, 68., 4.46, 10.6, .070),
                     (34., -27., 70., 4.62, 9.82, .071), (41., -.9, 72., 4.92, 8.52, .072),
                     (50., 28.4, 79.6, 5.31, 7.33, .073), (63., 46.25, 86.2, 5.83, 6.40, .073),
                     (78., 54., 93.3, 6.48, 5.92, .070), (93., 55.3, 96.5, 7.09, 5.60, .065),
                     (102., 56.6, 97., 7.46, 5.41, .061), (110., 57.8, 96., 7.79, 5.22, .057),
                     (115., 60., 93.8, 8., 5.03, .054), (116., 63., 90.6, 8.02, 4.70, .050)))
LOW_WING[:, 4] /= LOW_WING[:, 2] - LOW_WING[:, 1]
LOW_TAIL = np.array(((0., 110., 159.8, 11.75, .102, 0.), (13., 110.8, 159.6, 11.76, .101, 0.),
                     (32., 112.5, 159.1, 11.85, .103, .01), (48., 116., 158.3, 11.98, .110, .014),
                     (62., 119.8, 157.4, 12.12, .120, .019), (69., 122.8, 155.5, 12.23, .134, .020),
                     (74., 128., 153.4, 12.30, .153, .020), (76., 133.5, 150.8, 12.33, .176, .018)))
LOW_TAIL[:, 0] *= 1.03
LOW_FIN = np.array(((11., 115., 159.1, 0., .129, 0.), (15.5, 117., 159.4, 0., .129, 0.),
                    (23., 122., 158., 0., .137, 0.), (31.5, 128.5, 155.6, 0., .152, 0.),
                    (37.2, 134.6, 152.4, 0., .179, 0.), (39., 138.8, 150.2, 0., .199, 0.),
                    (39.8, 142.2, 147.5, 0., .238, 0.)))
LOW_SPINE = SPINE.copy()
LOW_SPINE[:8, 1] = (8.3, 14.8, 16., 14.8, 12.4, 9.6, 7.2, 5.0)
LOW_SPINE[:6, 3] = (7.2, 7.65, 7.9, 8.25, 9.2, 11.1)
LOW = replace(TRIMMED, wing=LOW_WING, tail=LOW_TAIL, feet=(13., 58.), disk_span=118., front_rotor=-12.,
              battery_x=(-34.5, -7.5), battery_floor_z=4.65, electronics_x=(3., 31.), electronics_top_z=2.15,
              tip_pods=True)


def rotor_layout(design):
    wing, tail = foil_xy(design.wing), foil_xy(design.tail)
    ranges = (np.arange(-36., 26., .25), np.arange(111., 149., .25))
    stations = []
    for index, choices in enumerate(ranges):
        if index == 0 and design.front_rotor is not None:
            choices = (design.front_rotor,)
        good = [(wing.distance(Point(station, design.disk_span)) - DISK_RADIUS, station) for station in choices
                if tail.distance(Point(station, design.disk_span)) >= DISK_RADIUS + 6.]
        stations.append(min(pair for pair in good if pair[0] >= 6.5)[1])
    centers = np.asarray([(station, side * design.disk_span, LIFT_PLANE_Z_MM) for station in stations for side in (-1., 1.)])
    clearances = {name: {'wing_mm': wing.distance(Point(station, abs(span))) - DISK_RADIUS,
                         'tail_mm': tail.distance(Point(station, abs(span))) - DISK_RADIUS}
                  for name, (station, span, _) in zip(LIFT_NAMES, centers, strict=True)}
    return centers, clearances


def spine_mesh(sections=SPINE):
    angles = np.linspace(0., 2 * np.pi, 64, endpoint=False)
    across, vertical = signed_power(np.cos(angles), .68), signed_power(np.sin(angles), .72)
    return skin(np.asarray([np.column_stack((np.full(len(angles), station), width * across,
                                             (top + bottom) / 2 + (top - bottom) / 2 * vertical))
                            for station, width, bottom, top in profiles(sections, 1.35)]))


def inline_boom(front, rear, span):
    length = rear - front
    rows = ((front - 8.7, 1.75, 6.65, 1.40), (front - 7.5, 4.85, 6.75, 2.32),
            (front - 4.5, 7.05, 6.82, 2.90), (front, 7.40, 6.87, 3.25),
            (front + 6., 7.12, 6.75, 3.02), (front + 17., 6.55, 6.50, 2.55),
            (front + .225 * length, 6.18, 6.30, 2.42), (front + .32 * length, 7.4, 6.14, 2.52),
            (front + .46 * length, 7.9, 6.16, 2.45), (front + .64 * length, 7.55, 6.37, 2.49),
            (front + .77 * length, 7.38, 6.54, 2.57),
            (rear - 17., 6.55, 6.61, 2.57), (rear - 6., 7.12, 6.77, 3.03),
            (rear, 7.40, 6.87, 3.25), (rear + 4.5, 7.05, 6.82, 2.90),
            (rear + 7.5, 4.85, 6.75, 2.32), (rear + 8.7, 1.78, 6.66, 1.42))
    angles = np.linspace(0., 2 * np.pi, 48, endpoint=False)
    across, vertical = signed_power(np.cos(angles), .73), signed_power(np.sin(angles), .82)
    return skin(np.asarray([np.column_stack((np.full(len(angles), station), span + width * across, datum + depth * vertical))
                            for station, width, datum, depth in profiles(np.asarray(rows), 1.1)]))


def pod_sections(front, rear):
    length = rear - front
    return np.asarray(((front - 8.2, 1.40, 6.42, 1.40, 0.), (front - 6.7, 4.55, 6.51, 2.02, 0.),
                       (front - 3.5, 6.67, 6.64, 2.57, 0.), (front + 1., 7.28, 6.70, 2.75, 0.),
                       (front + 12., 7.80, 6.66, 2.54, -.40), (front + .26 * length, 8.75, 6.64, 2.42, -1.1),
                       (front + .48 * length, 11.8, 6.98, 2.54, -2.0), (front + .64 * length, 13., 7.16, 2.70, -2.8),
                       (rear - .21 * length, 10.3, 7.01, 2.52, -1.3), (rear - 11., 7.83, 6.72, 2.52, -.35),
                       (rear - 1., 7.39, 6.71, 2.75, 0.), (rear + 3.5, 6.64, 6.67, 2.60, 0.),
                       (rear + 6.7, 4.55, 6.61, 2.06, 0.), (rear + 8.2, 1.40, 6.5, 1.4, 0.)))


def pod_mesh(sections, span, *, passage=False):
    rows = profiles(sections, 1.0)
    if passage:
        start, end = sections[3, 0] + 14., sections[-4, 0] - 14.
        stations = np.unique(np.r_[start, rows[(rows[:, 0] > start) & (rows[:, 0] < end), 0], end])
        inner = PchipInterpolator(sections[:, 0], sections[:, 1:], axis=0)(stations)
        taper = np.minimum(1., .32 + np.minimum(stations - start, end - stations) / 13.)
        inner[:, 0] = (inner[:, 0] - 2.10) * taper
        inner[:, 2] = (inner[:, 2] - 1.12) * taper
        rows = np.column_stack((stations, inner))
    angles = np.arange(64) * (2 * np.pi / 64)
    across, vertical = signed_power(np.cos(angles), .76), signed_power(np.sin(angles), .81)
    return skin(np.asarray([np.column_stack((np.full(len(angles), station),
                                              span + np.sign(span) * offset + width * across,
                                              height + depth * vertical))
                            for station, width, height, depth, offset in rows]))


def mount_axis(outline, station, span):
    hub = np.asarray([station, abs(span)])
    edge = np.asarray(nearest_points(outline.boundary, Point(hub))[0].coords[0])
    reach = np.linalg.norm(hub - edge)
    return edge, (hub - edge) / reach, reach


def wing_mount(wing, outline, station, span):
    edge, direction, reach = mount_axis(outline, station, span)
    tangent = np.asarray([-direction[1], direction[0]])
    datum = PchipInterpolator(wing[:, 0], wing[:, 3])
    root_height = float(datum((edge - 25. * direction)[1]))
    edge_height = float(datum(edge[1]))
    rows = ((-25., 7.1, root_height, 1.54), (-15., 9.65, .66 * root_height + .34 * edge_height, 1.95),
            (-6., 10.35, edge_height - .10, 2.08), (0., 10.0, edge_height - .22, 2.07),
            (.36 * reach, 8.1, .64 * edge_height + 2.13, 2.13), (.68 * reach, 6.65, 6.59, 2.31),
            (.88 * reach, 6.68, 6.62, 2.62), (reach, 6.82, 6.70, 2.85),
            (reach + 4., 5.35, 6.74, 2.40), (reach + 6.5, 2.6, 6.69, 1.80))
    angles = np.arange(64) * (2 * np.pi / 64)
    across = signed_power(np.cos(angles), .76)[:, None] * tangent
    vertical = signed_power(np.sin(angles), .81)
    rings = []
    for distance, width, height, depth in profiles(np.asarray(rows), .9):
        xy = edge + distance * direction + width * across
        rings.append(np.column_stack((xy[:, 0], np.sign(span) * xy[:, 1], height + depth * vertical)))
    return skin(np.asarray(rings))


def rounded_slot(geo, lower, upper, radius):
    width = np.asarray(upper[:2]) - lower[:2]
    center = (np.asarray(lower[:2]) + upper[:2]) / 2
    corner = geo.kernel.CrossSection.square(tuple(width - 2 * radius), center=True).offset(radius, circular_segments=32)
    return corner.extrude(upper[2] - lower[2]).translate((*center, lower[2]))


def deck_cuts(geo, design):
    opening = (-19., design.battery_floor_z) if design.tip_pods else (design.battery_floor_z, 26.)
    battery = rounded_slot(geo, (design.battery_x[0], -design.battery_half_width, opening[0]),
                           (design.battery_x[1], design.battery_half_width, opening[1]), 3.2)
    electronics = rounded_slot(geo, (design.electronics_x[0], -9.6, -14.),
                                (design.electronics_x[1], 9.6, design.electronics_top_z), 2.5)
    if design.tip_pods:
        wiring = rounded_slot(geo, (design.battery_x[1] - 1., -2.9, -15.),
                              (design.electronics_x[0] + 4.1, 2.9, design.electronics_top_z), 1.7)
        straps = []
    elif design.transverse_battery:
        wiring = rounded_slot(geo, (-6.7, -2.9, -13.), (-.45, 2.9, 8.05), 1.8)
        straps = [rounded_slot(geo, (station - .90, span - 3.45, -12.), (station + .90, span + 3.45, 26.), .65)
                  for station, span in itertools.product((-35.25, -2.85), (-12., 12.))]
    else:
        wiring = rounded_slot(geo, (design.battery_x[1] - 1.1, -2.8, -13.),
                              (design.electronics_x[0] + 3., 2.8, design.electronics_top_z), 2.25)
        straps = [rounded_slot(geo, (station - 3.45, span - .90, -12.), (station + 3.45, span + .90, 26.), .65)
                  for station, span in itertools.product((-27., 5.), (-15.4, 15.4))]
    return [battery, electronics, wiring, *straps]


def lower_strap_bridges(geo, wing, design):
    bridges, windows, checks = [], [], {}
    battery_x = sum(design.battery_x) / 2.
    for station, side in itertools.product((battery_x - 5.6, battery_x + 5.6), (-1., 1.)):
        inner, outer = sorted((side * 26.15, side * 34.2))
        bridge = rounded_slot(geo, (station - 4.4, inner, -6.15), (station + 4.4, outer, 3.4), 1.25)
        if (bridge ^ wing).volume() < 65.:
            raise RuntimeError('Battery strap bridge has inadequate overlap with the wing root')
        window = geo.box((station - 2.9, inner - .6, -4.75), (station + 2.9, outer + .6, -2.45))
        bridges.append(bridge)
        windows.append(window)
        checks[f'underwing_strap_{station:g}_{side:+g}'] = window
    return bridges, windows, checks


def deck_checks(geo, body, design):
    battery_x = sum(design.battery_x) / 2
    length, width, height = design.battery_case_xyz
    corner_low = (battery_x - length / 2, -width / 2)
    corner_high = (battery_x + length / 2, width / 2)
    seat = design.battery_floor_z
    opening = (-19., seat - .035) if design.tip_pods else (seat + .035, 26.)
    seat_skin = (seat + .02, seat + 1.2) if design.tip_pods else (seat - 1.2, seat - .02)
    battery = geo.box((*corner_low, opening[0]), (*corner_high, opening[1]))
    electronics_x = sum(design.electronics_x) / 2
    electronics = geo.box((electronics_x - 12., -8.5, -14.), (electronics_x + 12., 8.5, design.electronics_top_z - .035))
    floor = geo.box((*corner_low, seat_skin[0]), (*corner_high, seat_skin[1]))
    supported = (body ^ floor).volume() / floor.volume()
    if supported < .999:
        raise RuntimeError(f'Wingskin fails the battery floor check: {supported:.4f}')
    insertion = 'bottom' if design.tip_pods else 'top'
    pack_center = (battery_x, 0., seat + (-height if design.tip_pods else height) / 2)
    return [(f'battery_from_{insertion}', battery), ('electronics_from_bottom', electronics)], pack_center, supported


def controls(design):
    elevator = (12., design.tail[-1, 0] - 4.)
    aileron = (62.5, 105.5) if design.tip_pods else (102., 140.)
    fin, rudder = (LOW_FIN, (17., 37.7)) if design.tip_pods else (FIN, (17., 40.7))
    return [Surface('aileron_left', '左副翼', design.wing, -1, aileron, .70),
            Surface('aileron_right', '右副翼', design.wing, 1, aileron, .70),
            Surface('elevator_left', '左升降舵', design.tail, -1, elevator, .695),
            Surface('elevator_right', '右升降舵', design.tail, 1, elevator, .695),
            Surface('rudder', '方向舵', fin, 1, rudder, .645, True)]


def shell_features(geo, centers, wing, tail, spine, design):
    cuts, checks, passages, ports = [], {}, [], []
    front_webs = {}
    if design.compact_mounts:
        outline = foil_xy(design.wing)
        for station, span, _ in centers[:2]:
            edge, direction, _ = mount_axis(outline, station, span)
            root_x, root_span = edge - 11. * direction
            side = int(np.sign(span))
            front_webs[side] = geo.solid(vertical_bore(root_x, side * root_span, 8.8, -6., 14.))
    front = ((.315, .219, 28., 118., 22., 1.12, .030), (42., 110.)) if design.transverse_battery else (
        (.31, .218, 19., 132., 21., 1.18, .040), (43., 99.))
    rear = ((.639, .191, 16., 92., 19., 1.11, .027), (44., 73.)) if design.transverse_battery else (
        (.658, .181, 17., 100., 17., 1.17, .050), (47., 77.))
    tail_channel = ((.365, .200, 9., 53., 16., 1.10, 0.), (24., 45.)) if design.transverse_battery else (
        (.372, .152, 9., 44., 14., 1.08, 0.), (20., 38.))
    if design.tip_pods:
        front = ((.315, .223, 28., 108., 17., 1.10, .026), (42., 100.))
        rear = ((.629, .201, 16., 61.5, 13., 1.11, .023), (44., 54.))
        tail_channel = ((.355, .207, 9., 64., 17., 1.10, 0.), (24., 56.))
    for side in (-1, 1):
        for name, table, (params, stations), radius in (
                ('front', design.wing, front, 2.25), ('rear', design.wing, rear, 2.25),
                ('tail', design.tail, tail_channel, 2.05)):
            mesh, curve = foil_passage(table, side, *params)
            hollow = geo.solid(mesh)
            if name == 'front':
                hollow -= geo.solid(vertical_bore(design.feet[0], side * 26.4, 7.9, -5., 8.))
                if design.compact_mounts:
                    hollow -= front_webs[side]
                elif design.transverse_battery and not design.tip_pods:
                    lead, trail, *_ = curve(design.disk_span)
                    station = lead + .32 * (trail - lead)
                    hollow -= geo.solid(vertical_bore(station, side * design.disk_span, 5.8, 0., 14.))
            if name == 'rear' and design.transverse_battery:
                hollow -= geo.solid(vertical_bore(design.feet[1], side * 26.4, 7.9, -5., 8.))
                if design.tip_pods:
                    hollow -= geo.solid(vertical_bore(design.feet[0], side * 26.4, 8.2, -5., 8.))
            cuts.append(hollow)
            passages.append(hollow)
            skin_body = wing if name != 'tail' else tail
            if (skin_body ^ hollow).volume() < hollow.volume() - .06:
                raise RuntimeError(f'{name} {side:+}: a powder channel exceeds its airfoil')
            openings = []
            for span in stations:
                lead, trail, height, *_ = curve(span)
                station = lead + (trail - lead) * params[0]
                bore = geo.solid(vertical_bore(station, side * span, radius, -9., height + .40))
                opened = (bore ^ hollow).volume()
                if opened < 9.:
                    raise RuntimeError(f'{name} powder port does not open into its passage: {opened:.2f} mm³')
                cuts.append(bore)
                openings.append(bore)
                checks[f'{name}_{side:+}_{span:g}_powder'] = bore
                ports.append({'passage': name, 'xy_mm': [station, side * span], 'diameter_mm': radius * 2,
                              'opening_overlap_mm3': opened})
            if (design.compact_mounts or design.tip_pods) and any(
                    max((void ^ bore).volume() for bore in openings) < 9. for void in hollow.decompose()):
                raise RuntimeError(f'{name} {side:+}: a powder passage has no exit')
    tail_beam = geo.solid(spine_mesh(SPINE_PASSAGE))
    if (spine ^ tail_beam).volume() < tail_beam.volume() - .06:
        raise RuntimeError('Tail beam passage exceeds the spar')
    cuts.append(tail_beam)
    passages.append(tail_beam)
    for station, top in ((91., 5.0), (132., 8.05)):
        bore = geo.solid(vertical_bore(station, 0., 2.2, -9., top))
        opened = (tail_beam ^ bore).volume()
        if opened < 9.:
            raise RuntimeError(f'Tail beam powder port does not open into its passage: {opened:.2f} mm³')
        cuts.append(bore)
        checks[f'beam_{station:g}_powder'] = bore
        ports.append({'passage': 'tail_beam', 'xy_mm': [station, 0.], 'diameter_mm': 4.4,
                      'opening_overlap_mm3': opened})
    voids = geo.merge(passages)
    for name, (station, span, _) in zip(LIFT_NAMES, centers, strict=True):
        for index, (dx, dy) in enumerate(itertools.product((-3.3, 3.3), repeat=2)):
            wall = geo.solid(vertical_bore(station + dx, span + dy, 1.8, -.9, LIFT_SEAT_Z_MM))
            if (voids ^ wall).volume() > .015:
                raise RuntimeError(f'{name}: powder passage cuts into a screw boss')
            bore = geo.solid(vertical_bore(station + dx, span + dy, .865, -1., LIFT_SEAT_Z_MM + .6))
            cuts.append(bore)
            checks[f'{name}_bore_{index}'] = bore
    for index, (span, height, diameter) in enumerate(motor_bores()):
        bore = geo.solid(x_cylinder(157.9, FACE_X + .5, span, height, diameter / 2 + .035))
        cuts.append(bore)
        checks[f'pusher_bore_{index}'] = geo.solid(x_cylinder(158.1, FACE_X + .30, span, height, diameter / 2 - .01))
    return cuts, checks, ports, voids


def pod_features(geo, sections, span, pods):
    passages, ports, gauges = [], [], {}
    front, rear = sections[3, 0] - 1., sections[-4, 0] + 1.
    profile = PchipInterpolator(sections[:, 0], sections[:, 1:], axis=0)
    for side, pod in zip((-1., 1.), pods, strict=True):
        cavity = geo.solid(pod_mesh(sections, side * span, passage=True))
        if (pod ^ cavity).volume() < cavity.volume() - .04:
            raise RuntimeError('Wingtip pod passage breaks through its skin')
        inner, outer = sorted((side * (span - 18.), side * span))
        root = geo.box((64., inner, -6.), (81., outer, 15.))
        cavity -= root
        passages.append(cavity)
        openings = []
        for station in (front + .235 * (rear - front), rear - .24 * (rear - front)):
            _, height, _, offset = map(float, profile(station))
            across = side * (span + offset)
            bore = geo.solid(vertical_bore(station, across, 2.12, -9., height + .45))
            opened = (cavity ^ bore).volume()
            if opened < 9.:
                raise RuntimeError('Wingtip pod cleanout does not open into its passage')
            openings.append(bore)
            gauges[f'wingtip_pod_{side:+g}_{station:.1f}_powder'] = bore
            ports.append({'passage': 'wingtip_pod', 'xy_mm': [station, across], 'diameter_mm': 4.24,
                          'opening_overlap_mm3': opened})
        if any(max((void ^ bore).volume() for bore in openings) < 9. for void in cavity.decompose()):
            raise RuntimeError('Wingtip pod passage has no exit')
    return passages, gauges, ports


def ground_report(mesh, centers, cg, feet):
    prop = np.array([PROP_PLANE_X, 0., AXIS_Z])
    tail_clear, lift_clear = [], []
    for pitch, roll in itertools.product((-4., 0., 4.), repeat=2):
        upward = np.r_[np.tan(np.deg2rad([pitch, roll])), 1.]
        upward /= np.linalg.norm(upward)
        rest = (mesh.vertices @ upward).min()
        tail_clear.append(prop @ upward - rest - PROP_DIAMETER / 2 * np.linalg.norm(upward[1:]) - PROP_AXIAL_HALF * abs(upward[0]))
        lift_clear.append((centers @ upward).min() - rest - DISK_RADIUS * np.linalg.norm(upward[:2]) - upward[2])
    if min(tail_clear) < 3. or min(lift_clear) < 20. or not (feet[0] < cg[0] < feet[-1] and abs(cg[1]) < 37.):
        raise RuntimeError(f'Landing stance is inadequate at the estimated CG: {tail_clear}, {lift_clear}')
    rotor_half = np.array([DISK_RADIUS, DISK_RADIUS, 1.])
    tail_half = np.array([PROP_AXIAL_HALF, PROP_DIAMETER / 2, PROP_DIAMETER / 2])
    low = np.min(np.vstack((mesh.bounds[0], centers - rotor_half, prop - tail_half)), axis=0)
    high = np.max(np.vstack((mesh.bounds[1], centers + rotor_half, prop + tail_half)), axis=0)
    if np.max(high - low) > 300.:
        raise RuntimeError('Assembled frame with nominal prop disks exceeds 300 mm')
    return {'tail_clearance_flat_mm': tail_clear[4], 'lift_clearance_flat_mm': lift_clear[4],
            'tail_clearance_worst_tilt_mm': min(tail_clear), 'lift_clearance_worst_tilt_mm': min(lift_clear),
            'tilt_tests_deg': [-4., 0., 4.], 'assembled_envelope_including_nominal_disks_mm': (high - low).tolist()}


def finish(mesh, moving=False, accent_tips=True):
    station, span, height = mesh.triangles_center.T
    if moving:
        color = (122, 133, 140) if accent_tips else (169, 181, 190)
        return np.tile(np.asarray(color, dtype=np.uint8), (len(station), 1))
    ivory, dark = np.asarray([212., 217., 216.]), np.asarray([65., 73., 81.])
    paint = np.tile(ivory, (len(station), 1))
    under = np.clip((-height - 4.) / 17., 0., 1.)
    paint += (dark - paint) * (under ** 2 * (3 - 2 * under))[:, None]
    if accent_tips:
        tips = np.clip((abs(span) - 138.5) / 4., 0., 1.)
        paint += (np.asarray([154., 38., 50.]) - paint) * (tips ** 2 * (3 - 2 * tips))[:, None]
    return np.rint(paint).astype(np.uint8)


def build(design=ORIGINAL):
    geo = Geometry()
    centers, gaps = rotor_layout(design)
    print(f'Lift mounts: {centers[[0, 2], 0].tolist()} mm, span ±{design.disk_span:g} mm', flush=True)
    fin_table = LOW_FIN if design.tip_pods else FIN
    wing, tail, fin = (geo.solid(foil(table, symmetric=not vertical, fin=vertical))
                       for table, vertical in ((design.wing, False), (design.tail, False), (fin_table, True)))
    spine = geo.solid(spine_mesh(LOW_SPINE if design.tip_pods else SPINE))
    pusher = geo.solid(x_cylinder(157.9, FACE_X, 0., AXIS_Z, 7.55))
    front, rear = centers[[0, 2], 0]
    if design.tip_pods:
        sections = pod_sections(front, rear)
        booms = [geo.solid(pod_mesh(sections, side * design.disk_span)) for side in (-1., 1.)]
    elif design.compact_mounts:
        outline = foil_xy(design.wing)
        booms = [geo.solid(wing_mount(design.wing, outline, station, span)) for station, span, _ in centers]
    else:
        booms = [geo.solid(inline_boom(front, rear, side * design.disk_span)) for side in (-1, 1)]
    feet = [geo.solid(landing_leg(station, side)) for station, side in itertools.product(design.feet, (-1, 1))]
    seats = [geo.solid(z_sections(((6.1, station, span, 6.4, 6.4), (7.4, station, span, 7.48, 7.48),
                                   (9.78, station, span, 7.43, 7.43), (LIFT_SEAT_Z_MM, station, span, 7.15, 7.15))))
             for station, span, _ in centers]
    feet_roots = [foot ^ wing for foot in feet]
    joins = {'wing_to_spine': (wing ^ spine).volume(), 'tail_to_spine': (tail ^ spine).volume(),
             'fin_to_tail': (fin ^ tail).volume(), 'pusher_to_spine': (pusher ^ spine).volume()}
    if min(joins.values()) < 55.:
        raise RuntimeError(f'Continuous wing or tail connection too small: {joins}')
    for index, (disc, boom) in enumerate(zip(seats, booms if design.compact_mounts else booms * 2, strict=True)):
        if (disc ^ boom).volume() < 110.:
            raise RuntimeError(f'Lift seat {index}: inadequate connection to its boom')
    print('Adding wing-root battery pocket, powder passages and hinge clearances', flush=True)
    cuts, gauges, ports, hollow = shell_features(geo, centers, wing, tail, spine, design)
    deck = deck_cuts(geo, design)
    bridges = []
    if design.tip_pods:
        passages, outlets, cleanouts = pod_features(geo, sections, design.disk_span, booms)
        cuts.extend([*passages, *outlets.values()])
        gauges.update(outlets)
        ports.extend(cleanouts)
        hollow = geo.merge([hollow, *passages])
        bridges, windows, strap_gauges = lower_strap_bridges(geo, wing, design)
        deck.extend(windows)
        gauges.update(strap_gauges)
    body = geo.merge([spine, wing, tail, fin, pusher, *booms, *feet, *seats, *bridges])
    moving, details, bearings, slots, bores = {}, {}, [], [], []
    control_surfaces = controls(design)
    for surface in control_surfaces:
        moving[surface.key], slot, lugs, bore, details[surface.key] = hinge(geo, surface)
        bearings.extend((surface.key, lug) for lug in lugs)
        slots.append(slot)
        bores.append(bore)
    body = geo.cut(body, [*cuts, *deck, *slots])
    for name, lug in bearings:
        overlap = (body ^ lug).volume()
        if overlap < 2.5:
            raise RuntimeError(f'{name}: fixed hinge bearing has only {overlap:.2f} mm³ of attachment')
    if design.tip_pods:
        servo_layout = [('aileron_left', 63.5, -57., 1.95, False, 7.65),
                        ('aileron_right', 63.5, 57., 1.95, False, 7.65),
                        ('elevator_left', 15., -17.5, -1.7, False, 4.9), ('elevator_right', 15., 17.5, -1.7, False, 4.9),
                        ('rudder', 41.5, 0., -1.6, False, 4.85)]
    elif design.transverse_battery:
        aileron_servo_x = 68. if design.compact_mounts else 78.5
        servo_layout = [('aileron_left', aileron_servo_x, -112.5, 4.35, False, 9.15),
                        ('aileron_right', aileron_servo_x, 112.5, 4.35, False, 9.15),
                        ('elevator_left', 15., -11.2, -1.7, False, 4.9), ('elevator_right', 15., 11.2, -1.7, False, 4.9),
                        ('rudder', 21., 0., -1.6, False, 4.5)]
    else:
        servo_layout = [('aileron_left', 67., -112.5, 4.35, False, 9.05), ('aileron_right', 67., 112.5, 4.35, False, 9.05),
                        ('elevator_left', 55., -11.2, -1.3, False, 4.6), ('elevator_right', 55., 11.2, -1.3, False, 4.6),
                        ('rudder', 65., 0., -1.82, False, 4.2)]
    pads, pilots, servo_space, servo_seats = servos(geo, body, servo_layout)
    body = geo.cut(geo.merge([body, *pads, *(lug for _, lug in bearings)]),
                   [*bores, *pilots, *cuts, *deck]).set_tolerance(.001).simplify(.006)
    products = {'frame': body, **moving}
    pieces = {name: geo.mesh(product, name) for name, product in products.items()}
    propulsion = list(propulsion_gauges(geo, centers))
    deck_space, battery_center, floor_support = deck_checks(geo, body, design)
    fixed = {name: (body ^ gauge).volume() for name, gauge in [*propulsion, *servo_space, *gauges.items(), *deck_space]}
    blocked = {name: overlap for name, overlap in fixed.items() if overlap > .035}
    if blocked:
        raise RuntimeError(f'Blocked assembly or powder clearance: {blocked}')
    root_remaining = [float((body ^ root).volume()) for root in feet_roots]
    boom_remaining = [float((body ^ (boom ^ wing)).volume()) for boom in booms]
    boom_floor = 550. if design.compact_mounts else 1100.
    if min(root_remaining) < 125. or min(boom_remaining) < boom_floor:
        raise RuntimeError(f'Channel cut into a connector: feet {root_remaining}, booms {boom_remaining}')
    print('Checking rotor clearances and five control surfaces through ±20°', flush=True)
    swept = travel_check(body, moving, details, propulsion, servo_space)
    equipment = [('tail_motor', 4.5, (171., 0., AXIS_Z)), ('battery', design.battery_mass_g, battery_center),
                 ('flight_electronics', 6., (sum(design.electronics_x) / 2, 0., design.electronics_top_z - 2.8)),
                 ('pins_and_links', 2., (81., 0., 7.))]
    balance = preliminary_balance(pieces, centers, servo_seats, design.wing, design.tail, equipment)
    ground = ground_report(pieces['frame'], centers, balance['example_cg_mm'], design.feet)
    nose_overhang = float(design.wing[0, 1] - pieces['frame'].bounds[0, 0])
    if abs(nose_overhang) > .01:
        raise RuntimeError(f'Nose is not formed by the wing root: {nose_overhang:.2f} mm overhang')
    report = {'one_piece_fixed_structure': True, 'fixed_frame_envelope_mm': pieces['frame'].extents.tolist(),
              'nose': {'wing_root_leading_edge_x_mm': float(design.wing[0, 1]), 'overhang_ahead_of_wing_root_mm': nose_overhang,
                       'battery_opening_x_mm': list(design.battery_x), 'battery_center_mm': battery_center,
                       'insertion_direction': 'bottom' if design.tip_pods else 'top', 'floor_support_fraction': floor_support},
              'hinge_positions_step_deg': 5., 'surface_hinges': details, 'servo_seats': servo_seats,
              'max_intersection_at_sampled_hinge_positions_mm3': swept, 'keepout_intersection_mm3': fixed,
              'motor_disk_centers_xyz_mm': centers.tolist(), 'disk_projection_gaps': gaps,
              'primary_joint_intersections_mm3': joins, 'retained_foot_root_mm3': root_remaining,
              'retained_boom_wing_intersections_mm3': boom_remaining, 'hollow_passage_mm3': hollow.volume(),
              'powder_ports': ports, 'battery_case_nominal_max_mm': sorted(design.battery_case_xyz, reverse=True),
              'ground': ground, 'balance_screen': balance}
    if design.transverse_battery:
        report['nose']['battery_case_xyz_mm'] = list(design.battery_case_xyz)
        report['flight_geometry'] = {'wing_stations': design.wing.tolist(), 'tail_stations': design.tail.tolist(),
                                     'fin_stations': fin_table.tolist(), 'foot_centers_x_mm': list(design.feet),
                                     'flaps': {surface.key: {'span_mm': list(surface.span), 'hinge_chord_fraction': surface.fraction}
                                               for surface in control_surfaces}}
    if design.tip_pods:
        report['nose']['battery_ground_clearance_flat_mm'] = float(
            design.battery_floor_z - design.battery_case_xyz[2] - pieces['frame'].bounds[0, 2])
    return pieces, details, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    revision = parser.add_mutually_exclusive_group()
    revision.add_argument('--trim', action='store_true', help='Build the lighter transverse-battery revision.')
    revision.add_argument('--smooth-wing', action='store_true', help='Build the smoother wing and compact lift mounts.')
    revision.add_argument('--low-wing', action='store_true', help='Build the wingtip-pod and underside-battery revision.')
    args = parser.parse_args(argv)
    if args.low_wing:
        design, default_output, assembly_name, frame_label = (
            LOW, LOW_WING_OUTPUT, LOW_WING_ASSEMBLY, 'Carrera GT · 翼尖双舱一体机架')
    elif args.smooth_wing:
        design, default_output, assembly_name, frame_label = (
            SMOOTH, SMOOTH_WING_OUTPUT, SMOOTH_WING_ASSEMBLY, 'Carrera 宽翼 · 一体固定骨架')
    elif args.trim:
        design, default_output, assembly_name, frame_label = TRIMMED, TRIM_OUTPUT, TRIM_ASSEMBLY, 'Carrera 短机头 · 配平版'
    else:
        design, default_output, assembly_name, frame_label = ORIGINAL, OUTPUT, ASSEMBLY, 'Carrera 短机头 · 一体固定骨架'
    output = args.output or default_output
    if (output / 'control_check.json').exists():
        parser.error('Use a new output folder for this build.')
    items, details, report = build(design)
    publish(output, items, details, report, assembly_name=assembly_name, frame_label=frame_label,
            colors=partial(finish, accent_tips=not (args.smooth_wing or args.low_wing)))
    print(f'PA12: {sum(row["mass_g_at_1p01"] for row in report["parts"].values()):.2f} g, '
          f'print envelope {np.round(report["bed_envelope_mm"], 2)} mm', flush=True)
    print(f'Example loaded CG: {np.round(report["balance_screen"]["example_cg_mm"], 2)} mm', flush=True)


if __name__ == '__main__':
    main()
