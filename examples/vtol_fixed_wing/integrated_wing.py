"""Build the editable GenForm SLS PA12 main-wing/chassis print and verify its exports."""

import argparse
import json
import math
from functools import lru_cache

import numpy as np
import trimesh
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeSphere
from OCP.GProp import GProp_GProps
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.TopAbs import TopAbs_FACE
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pln, gp_Pnt
from shapely.geometry import Point, Polygon

from build import OUT, PRINT_BOX_MM, ROTOR_X, ROTOR_Y, assembly_clearance, box, circle, move_body, polygon, prism, save_json, sketch, solid_of, stl
from genform.document import Document
from genform.kernel import build
from genform.kernel.model import rebuild
from genform.kernel.ops.solid_validation import mass
from one_piece import PILOT_RADIUS, assert_solid, cast, export_step, frame_document, intersection_volume, lift_holes, read_json, rounded, verify_interfaces, verify_step

BASE_OUTPUT = OUT / 'integrated_wing' / 'cad'
STEM = 'integrated_wing_frame'
PART_NAME = '一体打印 PA12 主翼与机架'
HALF_SPAN = 145.0
ROOT_CHORD, TIP_CHORD, TIP_LE = 47.1, 29.0, 8.2
PLANE_Z, THICKNESS_RATIO, TARGET_TE = 4.5, 0.15, 0.94
WALL, WEB = 1.10, 1.25
CHANNEL_EXIT, CHANNEL_BLEND, CHANNEL_END = 14.0, 24.0, 146.0
EXIT_DROP, ACCESS_SPAN, ACCESS_DIAMETER = 9.0, 84.0, 3.6
ACCESS_BOTTOM, ACCESS_TOP = 0.0, 5.1
SADDLES = (('前', 8.0, 1.5), ('后', 33.0, 2.3))
SADDLE_TOP = 4.1
CHANNELS = ('front', 'rear')
SIDES = (-1, 1)
RAIL_SECTIONS = ((-5.2, False), (-3.2, True), (3.2, True), (5.2, False))
RAIL_CHORD_STATIONS = (5.8, 8.0, 12.0, 17.0, 23.0, 29.0, 34.0, 38.0, 40.0, 41.2)
RAIL_FILL_TOP = 8.55
RAIL_WINDOW_X = (-10.0, 44.9)
RAIL_JOIN_HALF_WIDTH = 3.3
RAIL_END_PROFILES = (
    ('前', [(-12.0, 7.75), (-10.0, 7.65), (3.6, 3.55), (6.85, 3.50),
            (6.85, 5.50), (3.6, 5.45), (-10.0, 10.85), (-12.0, 10.85)],
     [0.10, 0.55, 0.65, 0.15, 0.15, 0.65, 0.55, 0.10]),
    ('后', [(37.5, 4.05), (43.08, 4.08), (45.85, 7.65), (46.70, 7.70),
            (46.70, 10.85), (45.90, 10.85), (43.02, 4.91), (37.5, 4.95)],
     [0.12, 0.38, 0.36, 0.10, 0.10, 0.32, 0.38, 0.12]),
)
FAIRED_PAD_DIAMETER = 15.0
FAIRED_END_SECTIONS = (
    ('前', ((-19.0, 0.0, 9.05, 3.5, 0.95), (-14.0, 0.0, 8.75, 4.45, 1.70),
           (-7.0, -0.20, 7.35, 4.55, 1.70), (0.0, -0.65, 5.55, 5.25, 1.55),
           (4.0, -1.0, 4.70, 6.25, 1.50), (6.85, -1.2, 4.50, 6.75, 1.25))),
    ('后', ((34.5, -1.2, 4.50, 6.35, 0.60), (38.7, -1.1, 4.50, 6.65, 0.80),
           (42.6, -0.75, 4.90, 6.25, 1.12), (46.6, -0.30, 6.80, 5.40, 1.62),
           (49.5, -0.05, 8.55, 4.45, 1.60), (53.0, 0.0, 9.15, 3.55, 1.00))),
)


@lru_cache(maxsize=2)
def edges(leading, chord):
    fraction = np.unique(np.r_[(1 - np.cos(np.linspace(0, np.pi, 25))) / 2, 0.975, 0.995])
    shape = lambda value: (0.2969 * np.sqrt(value) - 0.1260 * value - 0.3516 * value**2
                           + 0.2843 * value**3 - 0.1015 * value**4)
    raw = 5 * THICKNESS_RATIO * chord * shape(fraction)
    blend = np.clip((fraction - 0.72) / 0.28, 0, 1)
    blend **= 2
    thickness = (1 - blend) * raw + blend * TARGET_TE / 2
    return np.column_stack((leading + chord * fraction, thickness))


def outer_upper(span):
    taper = abs(span) / HALF_SPAN
    return (1 - taper) * edges(0, ROOT_CHORD) + taper * edges(TIP_LE, TIP_CHORD)


def symmetric_profile(upper):
    bottom = upper * [1, -1]
    return np.concatenate((upper, bottom[::-1])) + [0, PLANE_Z]


def outer_profile(span):
    return symmetric_profile(outer_upper(span))[0:-1]


@lru_cache(maxsize=4)
def channel_profile(which, span):
    taper = abs(span) / HALF_SPAN
    leading = taper * TIP_LE
    chord = (1 - taper) * ROOT_CHORD + taper * TIP_CHORD
    web = leading + 0.355 * chord
    if which == 'front':
        stations = [leading + chord * fraction for fraction in (0.105, 0.15, 0.22, 0.29)] + [web - WEB / 2]
    else:
        stations = [web + WEB / 2] + [leading + chord * fraction for fraction in (0.43, 0.49, 0.57, 0.64, 0.69)]
    inset = Polygon(outer_profile(span)).buffer(-WALL, join_style='mitre')
    profile = np.asarray(inset.exterior.coords)
    heights = []
    for station in stations:
        upper = [start[1] + (station - start[0]) * (end[1] - start[1]) / (end[0] - start[0])
                 for start, end in zip(profile[:-1], profile[1:], strict=True)
                 if min(start[0], end[0]) <= station <= max(start[0], end[0]) and abs(start[0] - end[0]) > 1e-9]
        heights.append(max(upper) - PLANE_Z - 0.015)
    if min(heights) <= 0:
        raise RuntimeError(f'{which}: inset exceeds the profile at y={span:g}')
    return symmetric_profile(np.column_stack((stations, heights)))


def channel_at(which, span):
    start = channel_profile(which, CHANNEL_BLEND)
    end = channel_profile(which, CHANNEL_END)
    if span < CHANNEL_BLEND:
        return start - [0, EXIT_DROP * (CHANNEL_BLEND - span) / (CHANNEL_BLEND - CHANNEL_EXIT)]
    return start + (span - CHANNEL_BLEND) / (CHANNEL_END - CHANNEL_BLEND) * (end - start)


def channel_center(which, span):
    profile = channel_at(which, span)
    if which == 'front':
        station = 0.35 * profile[2, 0] + 0.65 * profile[3, 0]
    else:
        station = 0.58 * profile[1, 0] + 0.42 * profile[2, 0]
    return np.array([station, span, 0.5 * (profile[0, 1] + profile[-1, 1])])


def add_loft(document, name, profiles, operation):
    sections = [sketch(document, f'{name} Y{span:+g}', 'XZ', -span, [polygon(profile.tolist())])
                for span, profile in profiles]
    feature = document.add('loft', {'sketches': sections, 'ruled': True, 'op': operation}, name)
    document.set_folder([*sections, feature], name)
    return feature


def add_wing(document):
    outer_feature = add_loft(document, '主翼 15% 对称翼型与有限厚后缘',
                             [(span, outer_profile(span)) for span in (-HALF_SPAN, 0, HALF_SPAN)], 'add')
    for side in SIDES:
        for which in CHANNELS:
            profiles = [(side * span, channel_at(which, span)) for span in (CHANNEL_EXIT, CHANNEL_BLEND, CHANNEL_END)]
            add_loft(document, f'主翼 {which} Y{side:+d} 斜向根部及翼尖穿通孔', sorted(profiles, key=lambda entry: entry[0]), 'cut')
    holes = [circle(channel_center(which, ACCESS_SPAN)[0], side * ACCESS_SPAN, ACCESS_DIAMETER)
             for side in SIDES for which in CHANNELS]
    prism(document, '主翼中段四个下表面清粉孔', 'XY', ACCESS_BOTTOM, holes, ACCESS_TOP - ACCESS_BOTTOM, 'cut')
    return outer_feature


def rail_profile(span, under_rail):
    foil = outer_upper(span)
    stations = np.array(RAIL_CHORD_STATIONS)
    wing_top = PLANE_Z + np.interp(stations, foil[:, 0], foil[:, 1])
    taper = np.minimum(np.clip((stations - stations[0]) / 2.2, 0, 1),
                       np.clip((stations[-1] - stations) / 3.2, 0, 1))
    bottom = wing_top - 0.40
    top = wing_top - 0.12
    if under_rail:
        top += taper * (RAIL_FILL_TOP - top)
    return np.concatenate((np.column_stack((stations, top)), np.column_stack((stations, bottom))[::-1]))


def add_rail_fusions(document):
    features = {}
    for label, center in zip(('左', '右'), ROTOR_Y, strict=True):
        side = math.copysign(1, center)
        profiles = [(center + offset * side, rail_profile(center + offset * side, under_rail))
                    for offset, under_rail in RAIL_SECTIONS]
        connector = add_loft(document, f'{label}边梁与主翼融合过渡', sorted(profiles), 'add')
        rail, = (feature['id'] for feature in document.features if feature['name'] == f'{label}纵向双电机座')
        features[connector] = (label, center, rail)
    return features


def align_rails_with_wing(document):
    window_low, window_high = RAIL_WINDOW_X
    windows = [polygon([(window_low, span - 7.5), (window_high, span - 7.5),
                        (window_high, span + 7.5), (window_low, span + 7.5)]) for span in ROTOR_Y]
    prism(document, '移除左右边梁高于主翼的重叠段', 'XY', 7.45, windows, 3.7, 'cut')
    joins = {}
    for label, span in zip(('左', '右'), ROTOR_Y, strict=True):
        for end, points, radii in RAIL_END_PROFILES:
            feature = prism(document, f'{label}边梁{end}端与主翼同高接合', 'XZ', -span - RAIL_JOIN_HALF_WIDTH,
                            rounded(points, radii), 2 * RAIL_JOIN_HALF_WIDTH)
            joins[feature] = (label, end, span)
    return joins


def fair_rails_with_wing(document):
    joins = {}
    for label, span in zip(('左', '右'), ROTOR_Y, strict=True):
        pad, = (feature for feature in document.features if feature['name'] == f'{label}纵向双电机座轮廓')
        document.edit(pad['id'], {'shapes': [circle(station, span, FAIRED_PAD_DIAMETER) for station in ROTOR_X]})
        document.rename(pad['id'], f'{label}圆形电机座轮廓')
        pad_solid, = (feature for feature in document.features if feature['name'] == f'{label}纵向双电机座')
        document.rename(pad_solid['id'], f'{label}圆形电机座')
        side = math.copysign(1, span)
        for end, profiles in FAIRED_END_SECTIONS:
            name = f'{label}电机座{end}端圆顺翼面过渡'
            sections = [sketch(document, f'{name} X{station:+g}', 'YZ', station,
                               [{'type': 'ellipse', 'cx': span + side * offset, 'cy': height, 'rx': width, 'ry': depth}])
                        for station, offset, height, width, depth in profiles]
            feature = document.add('loft', {'sketches': sections, 'ruled': False, 'op': 'add'}, name)
            document.set_folder([*sections, feature], name)
            joins[feature] = (label, end, span)
    prism(document, '圆顺过渡后的升力电机安装孔', 'XY', 0.7,
          [circle(station, span, 2 * PILOT_RADIUS) for station, span in lift_holes()], 11.3, 'cut')
    return joins


def verify_aligned_rails(body, outer, chassis_context, joins):
    contacts = []
    for feature, (label, end, span) in joins.items():
        tip, _ = chassis_context.tools[feature]
        overlap = intersection_volume(outer, tip)
        if overlap < 20:
            raise RuntimeError(f'{label}{end} aligned rail tip does not fuse into the airfoil: {overlap:g}')
        contacts.append({'side': label, 'end': end, 'rail_y_mm': span, 'wing_overlap_mm3': overlap})
    final_surface = IntCurvesFace_ShapeIntersector()
    final_surface.Load(body, 1e-7)
    foil_surface = IntCurvesFace_ShapeIntersector()
    foil_surface.Load(outer, 1e-7)
    max_deviation = 0.0
    for span in ROTOR_Y:
        for line in (span - 3, span, span + 3):
            for station in (8.0, 12.0, 20.0, 28.0, 34.0, 37.0):
                exterior = [cast(surface, (station, line, 0), (0, 0, 1), (-2, 12))
                            for surface in (foil_surface, final_surface)]
                if any(len(hits) < 2 for hits in exterior):
                    raise RuntimeError(f'Could not measure airfoil profile at X{station:g}, Y{line:g}')
                delta = max(abs(exterior[0][edge] - exterior[1][edge]) for edge in (0, -1))
                max_deviation = max(max_deviation, delta)
    if max_deviation > 0.001:
        raise RuntimeError(f'An overlaid rail still protrudes from the wing by {max_deviation:g} mm')
    return {'wing_end_contacts': contacts, 'outer_foil_sample_max_deviation_mm': max_deviation}


def make_document(fused_rails=False, aligned_rails=False, faired_rails=False):
    document = frame_document(read_json(OUT / 'topology.json'))
    saddle_features = {}
    for label, station, original_top in SADDLES:
        name = f'{label}机翼座'
        source, = (feature for feature in document.features if feature['name'] == name + '轮廓')
        target, = (feature for feature in document.features if feature['name'] == name)
        foot = [(station - 3.1, -4.8), (station + 3.1, -4.8)]
        radii = [0.7, 0.7, 0.45, 0.45]
        original = rounded([*foot, (station + 3.1, original_top), (station - 3.1, original_top)], radii)
        if source['params']['shapes'] != original:
            raise RuntimeError(f'Unexpected baseline saddle {station:g}')
        profile = rounded([*foot, (station + 3.1, SADDLE_TOP), (station - 3.1, SADDLE_TOP)], radii)
        document.edit(source['id'], {'shapes': profile})
        document.rename(target['id'], f'{name} X{station:g}（与主翼融合）')
        saddle_features[station] = target['id']
    aligned_features = (fair_rails_with_wing(document) if faired_rails else
                        align_rails_with_wing(document) if aligned_rails else {})
    baseline_features = len(document.features)
    document.set_prop('name', PART_NAME)
    outer_feature = add_wing(document)
    rail_features = add_rail_fusions(document) if fused_rails else {}
    return document, baseline_features, saddle_features, outer_feature, rail_features, aligned_features


def rebuild_count(document, count=None):
    selected = document.features[:count]
    body, context, status = build._rebuild(document.features, count)
    failures = {feature['name']: status[feature['id']] for feature in selected if status[feature['id']] != 'ok'}
    if failures:
        raise RuntimeError(f'GenForm rebuild failed: {failures}')
    assert_solid(body, 'native rebuild')
    return body, context


def common_if_overlapping(first, second):
    first_bounds, second_bounds = box(first), box(second)
    if np.min(np.minimum(first_bounds[1], second_bounds[1]) - np.maximum(first_bounds[0], second_bounds[0])) < 1e-7:
        return 0.0
    return intersection_volume(first, second)


def verify_additions(document, baseline, saddle_features, outer_feature, rail_features, aligned_features):
    chassis, chassis_context = rebuild_count(document, baseline)
    outer_index = next(index for index, feature in enumerate(document.features, 1) if feature['id'] == outer_feature)
    fused, context = rebuild_count(document, outer_index)
    outer, _ = context.tools[outer_feature]
    overlap = mass(chassis)[0] + mass(outer)[0] - mass(fused)[0]
    if overlap < 100 or mass(fused)[0] <= mass(chassis)[0]:
        raise RuntimeError(f'Wing loft did not add material and fuse over a broad root: {overlap:g}')
    saddles = []
    for _, station, original_top in SADDLES:
        saddle, _ = chassis_context.tools[saddle_features[station]]
        gauge_overlap = intersection_volume(outer, saddle)
        if gauge_overlap < 100:
            raise RuntimeError(f'Wing does not overlap saddle X{station:g}: {gauge_overlap:g}')
        saddles.append({'x_mm': station, 'baseline_top_z_mm': original_top, 'restored_top_z_mm': SADDLE_TOP,
                        'fused_tool_intersection_mm3': gauge_overlap})
    previous = mass(fused)[0]
    history = []
    cut_tools = []
    bridges = []
    for index in range(outer_index + 1, len(document.features) + 1):
        feature = document.features[index - 1]
        if feature['type'] == 'sketch':
            continue
        body, context = rebuild_count(document, index)
        tool, _ = context.tools[feature['id']]
        volume = mass(body)[0]
        if feature['id'] in rail_features:
            label, span, rail_id = rail_features[feature['id']]
            rail, _ = chassis_context.tools[rail_id]
            wing_overlap = intersection_volume(outer, tool)
            rail_overlap = intersection_volume(rail, tool)
            cut_overlap = sum(common_if_overlapping(tool, cut) for cut in cut_tools)
            if min(wing_overlap, rail_overlap, volume - previous) < 40 or cut_overlap > 1e-5:
                raise RuntimeError(f'{label} rail fusion failed: wing={wing_overlap:g}, rail={rail_overlap:g}, '
                                   f'added={volume - previous:g}, clearout={cut_overlap:g}')
            bridges.append({'side': label, 'rail_y_mm': span, 'wing_overlap_mm3': wing_overlap,
                            'rail_overlap_mm3': rail_overlap, 'new_material_mm3': volume - previous,
                            'clearout_overlap_mm3': cut_overlap})
            previous = volume
            continue
        chassis_cut = common_if_overlapping(chassis, tool)
        if chassis_cut > 1e-5 or previous - volume < 1.0:
            raise RuntimeError(f'{feature["name"]}: cut did not act exclusively on the wing')
        history.append({'feature': feature['name'], 'wing_material_removed_mm3': previous - volume,
                        'chassis_material_removed_mm3': chassis_cut})
        cut_tools.append(tool)
        previous = volume
    if bridges and (len(bridges) != 2 or abs(bridges[0]['new_material_mm3'] - bridges[1]['new_material_mm3']) > 0.01):
        raise RuntimeError('The two rail fusions must be symmetric')
    fusion = {'wing_chassis_overlap_mm3': overlap, 'restored_saddles': saddles, 'cuts': history, 'rail_fusions': bridges}
    if aligned_features:
        fusion['aligned_rails'] = verify_aligned_rails(body, outer, chassis_context, aligned_features)
    return body, chassis, outer, fusion


def verify_profile(outer):
    intersector = IntCurvesFace_ShapeIntersector()
    intersector.Load(outer, 1e-7)
    if not np.allclose(box(outer)[:, 1], [-HALF_SPAN, HALF_SPAN], atol=1e-6, rtol=0):
        raise RuntimeError('Wing span is not 290 mm')
    records = []
    for span in (-HALF_SPAN + 0.0001, -120., -40., 0., 40., 120., HALF_SPAN - 0.0001):
        samples = outer_upper(span)
        chord_edges = cast(intersector, (0, span, PLANE_Z), (1, 0, 0), (-1, 50))
        trailing = cast(intersector, (chord_edges[-1] - 0.002, span, 0), (0, 0, 1), (-1, 10))
        thickest_x = float(samples[np.argmax(samples[:, 1]), 0])
        thickest = cast(intersector, (thickest_x, span, 0), (0, 0, 1), (-1, 10))
        if (not np.allclose(chord_edges, samples[[0, -1], 0], atol=1e-5, rtol=0)
                or len(trailing) != 2 or len(thickest) != 2
                or any(abs(np.mean(pair) - PLANE_Z) > 2e-6 for pair in (trailing, thickest))):
            raise RuntimeError(f'Invalid wing planform at y={span:g}')
        records.append({'span_y_mm': span, 'leading_edge_x_mm': chord_edges[0], 'trailing_edge_x_mm': chord_edges[1],
                        'chord_mm': chord_edges[1] - chord_edges[0], 'chord_plane_z_mm': PLANE_Z,
                        'maximum_thickness_mm': thickest[1] - thickest[0],
                        'trailing_edge_thickness_0p002_mm_inboard_of_edge_mm': trailing[1] - trailing[0]})
    if min(record['trailing_edge_thickness_0p002_mm_inboard_of_edge_mm'] for record in records) < 0.90:
        raise RuntimeError('Trailing edge is thinner than 0.90 mm')
    return records


def cylinder(start, end, radius):
    vector = end - start
    axis = gp_Ax2(gp_Pnt(*start), gp_Dir(*vector))
    return BRepPrimAPI_MakeCylinder(axis, radius, float(np.linalg.norm(vector))).Shape()


def verify_channels(body):
    tip_openings = []
    paths = []
    for which in CHANNELS:
        spans = np.linspace(CHANNEL_BLEND, HALF_SPAN, 243)
        sections = [(span, Polygon(channel_at(which, span))) for span in spans]
        skin = min(Polygon(outer_profile(span)).boundary.distance(shape.boundary) for span, shape in sections)
        if skin < WALL - 0.005:
            raise RuntimeError(f'{which}: intact-skin section spacing only {skin:g} mm')
        radius_limit = min(shape.boundary.distance(Point(channel_center(which, span)[[0, 2]])) for span, shape in sections)
        gauge_radius = math.floor((radius_limit - 0.035) / 0.025) * 0.025
        if gauge_radius < 0.8:
            raise RuntimeError(f'{which}: powder-gauge diameter below 1.60 mm')
        tip_shape = sections[-1][1]
        tip_openings.append({'channel': which, 'opening_area_mm2': tip_shape.area,
                             'x_width_mm': tip_shape.bounds[2] - tip_shape.bounds[0],
                             'max_z_height_mm': tip_shape.bounds[3] - tip_shape.bounds[1],
                             'minimum_intact_skin_section_spacing_mm': skin})
        for side in SIDES:
            mirror = np.array([1, side, 1])
            root, knee, tip = [channel_center(which, span) * mirror for span in (CHANNEL_EXIT, CHANNEL_BLEND, CHANNEL_END)]
            access = channel_center(which, ACCESS_SPAN) * mirror
            gauge_top = access + [0, 0, 0.3]
            gauge_bottom = access * [1, 1, 0] + [0, 0, -1]
            gauges = [cylinder(root, knee, gauge_radius), cylinder(knee, tip, gauge_radius),
                      BRepPrimAPI_MakeSphere(gp_Pnt(*knee), gauge_radius).Shape(),
                      cylinder(gauge_bottom, gauge_top, ACCESS_DIAMETER / 2 - 0.005)]
            collisions = [intersection_volume(body, gauge) for gauge in gauges]
            if max(collisions) > 1e-5:
                raise RuntimeError(f'{which} y={side:+d}: blocked powder gauges {collisions}')
            paths.append({'channel': which, 'y_sign': side, 'root_exit_gauge_start_xyz_mm': root.tolist(),
                          'inner_transition_xyz_mm': knee.tolist(), 'tip_exit_gauge_end_xyz_mm': tip.tolist(),
                          'cad_verified_continuous_diameter_mm': 2 * gauge_radius,
                          'cad_gauge_intersections_mm3': collisions, 'connected_to_exterior_at_root_and_tip': True,
                          'midspan_underside_port_xy_mm': access[:2].tolist(),
                          'midspan_port_nominal_diameter_mm': ACCESS_DIAMETER,
                          'midspan_port_cad_gauge_diameter_mm': ACCESS_DIAMETER - 0.01})
    min_web = min(float(np.min(channel_at('rear', span)[:, 0]) - np.max(channel_at('front', span)[:, 0]))
                  for span in np.linspace(CHANNEL_EXIT, HALF_SPAN, 263))
    if min_web < WEB - 1e-6:
        raise RuntimeError('Insufficient chordwise separation between tunnels')
    return {'through_tunnels': paths, 'tip_opening_sections_each_side': tip_openings,
            'web_center_chord_fraction': 0.355, 'web_chordwise_min_mm': min_web,
            'maximum_spanwise_opening_spacing_upper_bound_mm': max(ACCESS_SPAN - CHANNEL_EXIT, HALF_SPAN - ACCESS_SPAN),
            'depowdering': 'CAD gauges and open topology only; check real builds for retained powder before use.'}


def section_properties(wing, span):
    plane = gp_Pln(gp_Pnt(0, span, 0), gp_Dir(0, 1, 0))
    face = BRepBuilderAPI_MakeFace(plane, -20, 20, -5, 55).Face()
    common = BRepAlgoAPI_Common(wing, face)
    if not common.IsDone() or build._indexed(common.Shape(), TopAbs_FACE).Extent() != 1:
        raise RuntimeError(f'Could not make single CAD area section at y={span:g}')
    profile = common.Shape()
    properties = GProp_GProps()
    BRepGProp.SurfaceProperties_s(profile, properties)
    center = properties.CentreOfMass()
    bounds = box(profile)
    return {'span_y_mm': span, 'area_mm2': properties.Mass(), 'centroid_xz_mm': [center.X(), center.Z()],
            'I_x_mm4': properties.MomentOfInertia(gp_Ax1(center, gp_Dir(1, 0, 0))),
            'I_z_mm4': properties.MomentOfInertia(gp_Ax1(center, gp_Dir(0, 0, 1))),
            'top_distance_mm': float(bounds[1, 2] - center.Z()), 'bottom_distance_mm': float(center.Z() - bounds[0, 2])}


def assembly_data(body):
    items = [(PART_NAME, STEM, [0, 0, 0])]
    parts = [{'name': PART_NAME, 'file': f'{STEM}.gform', 'move': [0, 0, 0], 'turn': [0, 0, 0]}]
    solids = {STEM: body}
    for part in read_json(OUT / 'micro_vtol.gasm')['parts']:
        stem = part['file'].rsplit('/', 1)[-1].removesuffix('.gform')
        if stem not in ('tailplane', 'fin'):
            continue
        if part['turn'] != [0, 0, 0]:
            raise RuntimeError('Expected untranslated rotations in tail reference')
        if stem not in solids:
            reference = Document()
            reference.load_data(read_json(OUT / part['file']))
            solids[stem] = solid_of(reference, stem)
        parts.append({**part, 'file': f'../../{part["file"]}'})
        items.append((part['name'], stem, part['move']))
    if [item[1] for item in items] != [STEM, 'tailplane', 'fin', 'fin']:
        raise RuntimeError('Assembly must reference only the fused print, horizontal tail and two fins')
    return {'format': 'genform-assembly', 'version': 1, 'parts': parts}, assembly_clearance(items, solids)


def wing_sections(output=BASE_OUTPUT):
    wing_document = Document()
    add_wing(wing_document)
    wing, _ = rebuild_count(wing_document)
    sections = [section_properties(wing, span) for span in (12., 20., 30., 40., 60., 80., 84., 100., 120., 140.)]
    for record in sections:
        other = section_properties(wing, -record['span_y_mm'])
        keys = ('area_mm2', 'I_x_mm4', 'I_z_mm4', 'top_distance_mm', 'bottom_distance_mm')
        if not all(math.isclose(record[key], other[key], abs_tol=1e-4) for key in keys):
            raise RuntimeError(f'Asymmetric CAD section at y={record["span_y_mm"]:g}')
    output.mkdir(parents=True, exist_ok=True)
    section_data = {'units': 'mm', 'source': 'Exact OpenCascade planar intersections of independent GenForm wing-only solid'
                    ' using the same editable outer loft and cuts as the fused part.',
                    'I_x_mm4_definition': 'Centroidal chordwise x axis; integrates (z-z_centroid)^2 for vertical span bending.',
                    'symmetric_about_y0': True, 'sections': sections}
    save_json(output / 'wing_sections.json', section_data)
    return sections, mass(wing)[0]


def main(sections_only=False, fused_rails=False, aligned_rails=False, faired_rails=False):
    variant = ('faired_rail' if faired_rails else 'flush_rail' if aligned_rails else
               'side_fused' if fused_rails else None)
    output = BASE_OUTPUT.with_name(variant) if variant else BASE_OUTPUT
    output.mkdir(parents=True, exist_ok=True)
    rebuild.on_step = lambda index, total, name: print(f'GenForm {index + 1}/{total}: {name}', flush=True)
    if sections_only:
        wing_sections(output)
        return
    document, baseline, saddle_features, outer_feature, rail_features, aligned_features = make_document(
        fused_rails, aligned_rails, faired_rails)
    reopened = Document()
    reopened.load_data(json.loads(json.dumps(document.to_data())))
    print('Rebuilding serialized native history and checking saddle fusion', flush=True)
    body, chassis, outer, fusion = verify_additions(reopened, baseline, saddle_features, outer_feature,
                                                  rail_features, aligned_features)
    planform = verify_profile(outer)
    print('Verifying preserved chassis interfaces', flush=True)
    interfaces = verify_interfaces(body)
    print('Verifying continuous powder paths', flush=True)
    powder = verify_channels(body)
    assembly, assembly_size = assembly_data(body)
    print('Computing exact wing-only planar section properties', flush=True)
    sections, wing_volume = wing_sections(output)
    volume, center = mass(body)
    chassis_volume = mass(chassis)[0]
    rail_volume = sum(bridge['new_material_mm3'] for bridge in fusion['rail_fusions'])
    if abs(chassis_volume + wing_volume - fusion['wing_chassis_overlap_mm3'] + rail_volume - volume) > 0.01:
        raise RuntimeError('Wing-only, chassis and fused solid volumes do not reconcile')
    print('Writing and reading back STEP', flush=True)
    step_path = output / f'{STEM}.step'
    export_step(step_path, body)
    roundtrip, bounds_error, volume_error = verify_step(step_path, body)
    if verify_interfaces(roundtrip) != interfaces:
        raise RuntimeError('STEP changed chassis interfaces')
    verify_channels(roundtrip)
    print('Meshing and reading back STL', flush=True)
    bounds = box(body)
    translation = -bounds[0]
    stl_path = output / f'{STEM}.stl'
    stl_metrics = stl(stl_path, move_body(body, translation), 1)
    mesh = trimesh.load_mesh(stl_path)
    if (not mesh.is_volume or mesh.body_count != 1 or np.max(mesh.extents) > PRINT_BOX_MM
            or not np.allclose(mesh.bounds[0], 0, atol=1e-5, rtol=0)
            or not np.allclose(mesh.extents, bounds[1] - bounds[0], atol=1e-4, rtol=0)
            or abs(mesh.volume - volume) > 0.005 * volume):
        raise RuntimeError('STL failed the print box, native geometry or closed connected volume validation')
    density = 1.01
    report = {'units': 'mm', 'assembly_axes': {'x': 'aft', 'y': 'span', 'z': 'up'},
              'pa12_mass_g': volume * density / 1000,
              'frame_and_main_wing': {'volume_mm3': volume, 'pa12_density_g_cm3': density,
                                      'center_of_volume_xyz_mm': list(center), 'cad_solid_count': 1,
                                      'closed_shell_count': 1, 'sealed_cavities': 0,
                                      'bounds_min_max_xyz_mm': bounds.tolist(), 'extents_xyz_mm': (bounds[1] - bounds[0]).tolist(),
                                      'restored_chassis_volume_mm3': chassis_volume, 'wing_only_net_volume_mm3': wing_volume,
                                      'net_wing_added_mass_g': (volume - chassis_volume) * density / 1000,
                                      'editable_feature_count': len(document.features), **fusion},
              'wing_planform': {'actual_span_mm': float(bounds[1, 1] - bounds[0, 1]), 'root_chord_mm': ROOT_CHORD,
                                'tip_chord_mm': TIP_CHORD, 'root_le_x_mm': 0, 'tip_le_x_mm': TIP_LE,
                                'chord_plane_z_mm': PLANE_Z, 'incidence_deg': 0, 'dihedral_deg': 0,
                                'nominal_foil_thickness_ratio': THICKNESS_RATIO,
                                'trailing_edge_face_height_mm': TARGET_TE, 'cad_section_checks': planform},
              'wing_sections': sections, 'cleanout': powder, 'preserved_interfaces': interfaces,
              'step': {'native_coordinate_transform': {'translation_xyz_mm': [0, 0, 0], 'rotation_deg_xyz': [0, 0, 0], 'scale': 1},
                       'readback_closed_positive_solid_count': 1, 'readback_bounds_max_error_mm': bounds_error,
                       'readback_volume_error_mm3': volume_error, 'bores_and_cleanout_gauges_reverified': True},
              'stl': {**stl_metrics, 'watertight': bool(mesh.is_watertight), 'connected_volume_count': int(mesh.body_count),
                      'consistent_winding': bool(mesh.is_winding_consistent), 'positive_volume_mm3': mesh.volume,
                      'print_box_limit_xyz_mm': [PRINT_BOX_MM] * 3,
                      'native_to_stl_translation_xyz_mm': translation.tolist(),
                      'stl_to_native_translation_xyz_mm': (-translation).tolist(), 'rotation_deg_xyz': [0, 0, 0], 'scale': 1},
              'assembly': {'reference_size_xyz_mm': assembly_size, 'cad_positive_volume_interferences': 0,
                           'print_instances': 1, 'horizontal_tail_instances': 1, 'legacy_fin_instances': 2}}
    save_json(output / f'{STEM}.gform', document.to_data())
    save_json(output / f'{STEM}.gasm', assembly)
    if variant:
        label = '圆顺过渡' if faired_rails else '边梁与主翼同高' if aligned_rails else '双边梁融合'
        preview_part = {**assembly['parts'][0], 'name': f'{PART_NAME}（{label}）',
                        'file': f'{STEM}.stl', 'move': bounds[0].tolist()}
        save_json(output / 'integrated_wing_preview.gasm', {**assembly, 'parts': [preview_part, *assembly['parts'][1:]]})
    save_json(output / 'cad_verification.json', report)
    print(json.dumps({'stl_xyz_mm': stl_metrics['size_xyz_mm'], 'volume_mm3': volume,
                      'pa12_mass_g': report['pa12_mass_g'], 'stl_triangles': len(mesh.faces)}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sections-only', action='store_true', help='Rebuild and measure the independent wing-only CAD solid.')
    revision = parser.add_mutually_exclusive_group()
    revision.add_argument('--fuse-side-rails', action='store_true', help='Bridge both rails down to the wing.')
    revision.add_argument('--align-side-rails', action='store_true', help='Replace each elevated rail midsection with the airfoil.')
    revision.add_argument('--fair-side-rails', action='store_true', help='Round the motor pads and loft smooth transitions into the airfoil.')
    args = parser.parse_args()
    main(args.sections_only, args.fuse_side_rails, args.align_side_rails, args.fair_side_rails)
