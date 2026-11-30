"""Build the faired one-piece VTOL airframe with a reference tail pusher mount."""

import argparse
import math

import numpy as np
import trimesh
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

from build import PRINT_BOX_MM, ROTOR_DIAMETER, ROTOR_PLANE_Z, ROTOR_X, ROTOR_Y, box, circle, move_body, new_part, prism, save_json, stl
from genform.document import Document
from genform.kernel.model import rebuild
from genform.kernel.ops.solid_validation import mass
from integrated_wing import cylinder, rebuild_count, verify_channels
from mounted_tail import FRAME, TAIL_FILE, TAIL_NAME, contact_area, tail_document, verify_tail_fit
from one_piece import bore_gauge, cast, export_step, intersection_volume, nose_holes, read_json, rectangle, rounded, verify_interfaces, verify_step

OUTPUT = FRAME.with_name('tail_pusher')
STEM = 'tail_pusher_frame'
FRAME_NAME = '尾推版 PA12 主翼与机架'
PROP_FILE = 'prop_sweep_reference.gform'
FACE_X, PLATE_FRONT, AXIS_Z = 166.0, 163.0, 12.6
PROP_DIAMETER, PROP_PLANE_X, PROP_AXIAL_HALF = 50.8, 178.0, 2.0
MOTOR_DIAMETER, MOTOR_BACK_X = 14.0, 175.0
STL_ENVELOPE_TOLERANCE = 0.01
FOOT_Z, FOOT_Y, SOLE_THICKNESS = -26.0, 37.0, 2.6
SOLE_HALF_LENGTH, SOLE_HALF_WIDTH, SOLE_RADIUS = 4.8, 4.1, 1.4
LEG_WIDTH = 6.2
LEG_PROFILE = [(23.5, 4.6), (31.6, 4.6), (40.0, -25.1), (34.0, -25.1)]


def motor_bores():
    return [(span, AXIS_Z + height - 12.6, diameter) for span, height, diameter in nose_holes()]


def frame_document():
    document = Document()
    document.load_data(read_json(FRAME / 'integrated_wing_frame.gform'))
    for name in ('巡航电机轴孔及四个贯穿安装孔', '巡航电机座与圆弧根'):
        for label in (name, name + '轮廓'):
            feature, = (item for item in document.features if item['name'] == label)
            document.delete(feature['id'])
    document.set_prop('name', FRAME_NAME)
    arm = [(146.5, 5.7), (151, 5.5), (158, 5.9), (164.5, 7.1), (164.5, 10.95),
           (156, 10.35), (146.5, 10.55)]
    prism(document, '尾梁下沿一体电机托臂', 'XZ', -5.2, rounded(arm, [0.5, 0.7, 1.0, 0.5, 0.5, 0.8, 0.5]), 10.4)
    plate = [(-7, AXIS_Z - 6.7), (7, AXIS_Z - 6.7), (7, AXIS_Z + 6.7), (-7, AXIS_Z + 6.7)]
    prism(document, '尾推电机后向安装面', 'YZ', PLATE_FRONT, rounded(plate, 1.8), FACE_X - PLATE_FRONT)
    prism(document, '尾推电机四孔及轴孔', 'YZ', 162.0,
          [circle(*hole) for hole in motor_bores()], FACE_X + 0.5 - 162.0, 'cut')
    return document


def add_landing_gear(document):
    features = {}
    for end, station in zip(('前', '后'), ROTOR_X, strict=True):
        center_x = station + 1.0
        for label, side in [('左', -1), ('右', 1)]:
            name = f'{label}{end}起落脚'
            center_y = side * FOOT_Y
            ankle = prism(document, f'{name}外撇斜撑', 'YZ', center_x - LEG_WIDTH / 2,
                          rounded([(side * span, height) for span, height in LEG_PROFILE],
                                  [1.1, 1.1, 0.65, 0.65]), LEG_WIDTH)
            sole_shape = rectangle(center_x - SOLE_HALF_LENGTH, center_x + SOLE_HALF_LENGTH,
                                   SOLE_HALF_WIDTH, SOLE_RADIUS)
            for shape in sole_shape:
                for key in ('cy', 'y1', 'y2'):
                    if key in shape:
                        shape[key] += center_y
            sole = prism(document, f'{name}圆角平底', 'XY', FOOT_Z, sole_shape, SOLE_THICKNESS)
            features[name] = (center_x, center_y, ankle, sole)
    return features


def verify_landing_faces(frame, tail, feet):
    if abs(box(frame)[0, 2] - FOOT_Z) > 1e-5:
        raise RuntimeError('Landing feet do not define the ground plane')
    if box(tail)[0, 2] <= FOOT_Z:
        raise RuntimeError('Tail hits the ground plane')
    plane = gp_Pln(gp_Pnt(0, 0, FOOT_Z), gp_Dir(0, 0, 1))
    expected = 4 * SOLE_HALF_LENGTH * SOLE_HALF_WIDTH - (4 - math.pi) * SOLE_RADIUS**2
    footprints = []
    for name, (center_x, center_y, _, _) in feet.items():
        region = BRepBuilderAPI_MakeFace(plane, center_x - SOLE_HALF_LENGTH - 1, center_x + SOLE_HALF_LENGTH + 1,
                                        center_y - SOLE_HALF_WIDTH - 1, center_y + SOLE_HALF_WIDTH + 1).Face()
        area = contact_area(frame, region)
        if abs(area - expected) > 1e-3:
            raise RuntimeError(f'{name} flat landing surface missing: {area:g} mm²')
        footprints.append({'name': name, 'center_xyz_mm': [center_x, center_y, FOOT_Z], 'contact_area_mm2': area})
    front_x, rear_x = [station + 1.0 for station in ROTOR_X]
    _, center = mass(frame)
    if not (front_x < center[0] < rear_x and abs(center[1]) < FOOT_Y):
        raise RuntimeError('Bare frame centroid is outside the four-foot support rectangle')
    prop_clearance = AXIS_Z - PROP_DIAMETER / 2 - FOOT_Z
    if prop_clearance < 12:
        raise RuntimeError(f'Insufficient static tail prop ground clearance: {prop_clearance:g} mm')
    return {'flat_ground_z_mm': FOOT_Z, 'footprints': footprints, 'center_spacing_xy_mm': [rear_x - front_x, 2 * FOOT_Y],
            'reference_tail_prop_static_ground_clearance_mm': prop_clearance,
            'reference_lift_prop_static_ground_clearance_mm': ROTOR_PLANE_Z - FOOT_Z,
            'bare_frame_centroid_inside_support_rectangle': True}


def verify_landing_roots(base, context, feet):
    roots = {}
    for name, (_, _, ankle, sole) in feet.items():
        leg_tool = context.tools[ankle][0]
        root_overlap = intersection_volume(base, leg_tool)
        sole_overlap = intersection_volume(leg_tool, context.tools[sole][0])
        if min(root_overlap, sole_overlap) < 45:
            raise RuntimeError(f'{name} has insufficient positive overlap: root={root_overlap:g}, sole={sole_overlap:g}')
        roots[name] = {'frame_overlap_mm3': root_overlap, 'sole_overlap_mm3': sole_overlap}
    return roots


def coaxial_gauge(start, end, radius):
    return cylinder(np.array([start, 0, AXIS_Z]), np.array([end, 0, AXIS_Z]), radius)


def verify_propulsion(frame, tail):
    surface = IntCurvesFace_ShapeIntersector()
    surface.Load(frame, 1e-7)
    bores = []
    for span, height, diameter in motor_bores():
        if cast(surface, (0, span, height), (1, 0, 0), (162.1, FACE_X + 0.1)):
            raise RuntimeError(f'Pusher mounting bore blocked at {(span, height)}')
        gauge = bore_gauge((162.1, span, height), (1, 0, 0), FACE_X + 0.1 - 162.1, diameter / 2)
        if intersection_volume(frame, gauge) > 1e-5:
            raise RuntimeError(f'Pusher mounting bore is undersized at {(span, height)}')
        witness = cast(surface, (0, span, height + diameter / 2 + 0.15), (1, 0, 0), (162.0, FACE_X + 0.1))
        if not witness or witness[-1] != FACE_X:
            raise RuntimeError(f'No rear mounting face beside bore {(span, height)}')
        bores.append({'yz_mm': [span, height], 'diameter_mm': diameter})
    prop_front = PROP_PLANE_X - PROP_AXIAL_HALF
    prop_back = PROP_PLANE_X + PROP_AXIAL_HALF
    sweep = coaxial_gauge(prop_front, prop_back, PROP_DIAMETER / 2)
    motor = coaxial_gauge(FACE_X + 0.02, MOTOR_BACK_X, MOTOR_DIAMETER / 2)
    parts = {'frame': frame, 'tail': tail}
    collisions = {f'{name}_{label}': intersection_volume(part, gauge)
                  for name, part in parts.items() for label, gauge in [('prop', sweep), ('motor', motor)]}
    if max(collisions.values()) > 1e-5:
        raise RuntimeError(f'Pusher clearance blocked: {collisions}')
    lift_aft_x = max(ROTOR_X) + ROTOR_DIAMETER / 2
    rear_x = {name: float(box(part)[1][0]) for name, part in parts.items()}
    gaps = {name: prop_front - limit for name, limit in rear_x.items()}
    gaps.update(lift_discs=prop_front - lift_aft_x, reference_motor=prop_front - MOTOR_BACK_X)
    if min(gaps.values()) < 0.9:
        raise RuntimeError(f'Pusher CAD envelopes lack axial clearance: {gaps}')
    return {'motor_face_x_mm': FACE_X, 'shaft_axis_yz_mm': [0, AXIS_Z], 'mount_bores': bores,
            'reference_motor_envelope': {'diameter_mm': MOTOR_DIAMETER, 'x_limits_mm': [FACE_X, MOTOR_BACK_X]},
            'reference_prop_swept_envelope': {'diameter_mm': PROP_DIAMETER, 'x_limits_mm': [prop_front, prop_back]},
            'static_axial_clearance_lower_bound_mm': gaps, 'solid_gauge_overlaps_mm3': collisions,
            'reference_lift_discs': {'centers_xy_mm': [[station, span] for station in ROTOR_X for span in ROTOR_Y],
                                     'diameter_mm': ROTOR_DIAMETER, 'plane_z_mm': ROTOR_PLANE_Z}}


def write_assemblies(output, frame_name, translation, tail):
    editable = {'name': frame_name, 'file': f'{STEM}.gform', 'move': [0, 0, 0], 'turn': [0, 0, 0]}
    step = {**editable, 'file': f'{STEM}.step'}
    assembly = {'format': 'genform-assembly', 'version': 1}
    tail_part = {'name': TAIL_NAME, 'file': TAIL_FILE, 'move': [0, 0, 0], 'turn': [0, 0, 0]}
    for name, frame_part in [('tail_pusher.gasm', editable), ('tail_pusher_preview.gasm', step),
                             ('tail_pusher_fast.gasm', {**editable, 'file': f'{STEM}.stl', 'move': translation})]:
        save_json(output / name, {**assembly, 'parts': [frame_part, tail_part]})
    ref_name = 'Ø50.8 尾桨扫掠参考（不打印）'
    ref = new_part(ref_name, '#e2a34d', printable=False)
    prism(ref, ref_name, 'YZ', PROP_PLANE_X - PROP_AXIAL_HALF,
          [circle(0, AXIS_Z, PROP_DIAMETER)], 2 * PROP_AXIAL_HALF)
    save_json(output / PROP_FILE, ref.to_data())
    save_json(output / 'tail_pusher_sweep.gasm', {**assembly, 'parts': [step, tail_part, {**tail_part, 'name': ref_name,
              'file': PROP_FILE}]})
    save_json(output / TAIL_FILE, tail.to_data())


def main(landing_gear=False):
    rebuild.on_step = lambda index, total, name: print(f'GenForm {index + 1}/{total}: {name}', flush=True)
    output = OUTPUT.with_name('tail_pusher_landing') if landing_gear else OUTPUT
    document = frame_document()
    base_count = len(document.features)
    feet = add_landing_gear(document) if landing_gear else {}
    frame_name = f'{FRAME_NAME}（一体起落脚）' if landing_gear else FRAME_NAME
    document.set_prop('name', frame_name)
    document.load_data(document.to_data())
    base, _ = rebuild_count(document, base_count) if feet else (None, None)
    frame, context = rebuild_count(document)
    tail_doc, shoe, fins = tail_document()
    tail, tail_fit = verify_tail_fit(frame, tail_doc, shoe, fins)
    propulsion = verify_propulsion(frame, tail)
    interfaces = verify_interfaces(frame, include_nose=False)
    powder = verify_channels(frame)
    landing = verify_landing_faces(frame, tail, feet) if feet else {}
    if feet:
        landing['solid_joints'] = verify_landing_roots(base, context, feet)
    output.mkdir(parents=True, exist_ok=True)
    step_path = output / f'{STEM}.step'
    export_step(step_path, frame)
    roundtrip, bounds_error, volume_error = verify_step(step_path, frame)
    if verify_interfaces(roundtrip, include_nose=False) != interfaces:
        raise RuntimeError('STEP changed frame interfaces')
    verify_tail_fit(roundtrip, tail_doc, shoe, fins)
    verify_propulsion(roundtrip, tail)
    verify_channels(roundtrip)
    if feet:
        verify_landing_faces(roundtrip, tail, feet)
    print('Meshing and reading back the one-piece frame STL', flush=True)
    bounds = box(frame)
    stl_path = output / f'{STEM}.stl'
    mesh_metrics = stl(stl_path, move_body(frame, -bounds[0]), 1)
    mesh = trimesh.load_mesh(stl_path)
    volume, center = mass(frame)
    mesh_bounds_error = float(np.max(np.abs(mesh.bounds - (bounds - bounds[0]))))
    if (not mesh.is_volume or mesh.body_count != 1 or max(mesh.extents) > PRINT_BOX_MM
            or mesh_bounds_error > STL_ENVELOPE_TOLERANCE
            or abs(mesh.volume - volume) > 0.005 * volume):
        raise RuntimeError('STL failed closed-volume or print-envelope validation')
    save_json(output / f'{STEM}.gform', document.to_data())
    write_assemblies(output, frame_name, bounds[0].tolist(), tail_doc)
    report = {'pa12_frame_estimated_mass_g': volume * 1.01 / 1000, 'bare_frame_centroid_xyz_mm': list(center),
              'stl': {**mesh_metrics, 'cad_bounds_error_mm': mesh_bounds_error}, 'step_readback_bounds_error_mm': bounds_error,
              'step_readback_volume_error_mm3': volume_error, 'tail_fit': tail_fit, 'propulsion': propulsion,
              'preserved_interfaces': interfaces, 'cleanout': powder}
    if feet:
        report['landing_gear'] = landing
    save_json(output / 'pusher_verification.json', report)
    print({key: report[key] for key in ('pa12_frame_estimated_mass_g', 'stl', 'landing_gear') if key in report},
          flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--landing-gear', action='store_true', help='Build a separate one-piece four-foot revision.')
    main(parser.parse_args().landing_gear)
