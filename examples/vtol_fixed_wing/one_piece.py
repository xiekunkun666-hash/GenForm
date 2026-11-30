"""Build and verify the native GenForm one-piece PA12 micro-VTOL frame."""

import json
import math

import numpy as np
import trimesh
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.IFSelect import IFSelect_RetDone
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_SHELL, TopAbs_SOLID
from OCP.gp import gp_Ax2, gp_Dir, gp_Lin, gp_Pnt

from build import (OUT, PRINT_BOX_MM, ROTOR_X, ROTOR_Y, assembly_clearance, box, circle,
                   move_body, new_part, polygon, prism, save_json, solid_of, stl)
from genform.document import Document
from genform.kernel import build
from genform.kernel.ops.solid_validation import mass

DIRECTORY = OUT / 'one_piece'
STEM = 'micro_vtol_one_piece'
FRAME_NAME = '一体式 PA12 固定翼垂起机架'
PAD_TOP = 10.9
POD_BOTTOM = 7.55
LIFT_BORE_BOTTOM = 2.0
PILOT_RADIUS = 0.85
HOLE_OFFSETS = (-3.3, 3.3)
PUCK_X = (12.0, 28.0)
PUCK_BOTTOM = -16.0
TAIL_LOAD_TOP = 11.35
TOLERANCE = 1e-5


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def rounded(points, radii):
    vertices = np.asarray(points, dtype=float)
    if isinstance(radii, (float, int)):
        radii = [radii] * len(vertices)
    corners = []
    for index, (point, radius) in enumerate(zip(vertices, radii, strict=True)):
        if not radius:
            corners.append((point, point, None))
            continue
        incoming = point - vertices[index - 1]
        outgoing = vertices[(index + 1) % len(vertices)] - point
        incoming /= np.linalg.norm(incoming)
        outgoing /= np.linalg.norm(outgoing)
        turn = math.atan2(incoming[0] * outgoing[1] - incoming[1] * outgoing[0], incoming @ outgoing)
        setback = radius * math.tan(abs(turn) / 2)
        before, after = point - incoming * setback, point + outgoing * setback
        center = before + math.copysign(radius, turn) * np.array([-incoming[1], incoming[0]])
        angles = [math.degrees(math.atan2(*(end - center)[::-1])) for end in (before, after)]
        if turn < 0:
            angles.reverse()
        arc = {'type': 'arc', 'cx': float(center[0]), 'cy': float(center[1]),
               'r': radius, 'a0': angles[0], 'a1': angles[1]}
        corners.append((before, after, arc))
    shapes = []
    for index, (before, _, arc) in enumerate(corners):
        start = corners[index - 1][1]
        if np.linalg.norm(before - start) > 1e-8:
            shapes.append(dict(zip(('type', 'x1', 'y1', 'x2', 'y2'), ('line', *map(float, start), *map(float, before)))))
        if arc:
            shapes.append(arc)
    return shapes


def rectangle(low_x, high_x, half_width, radius):
    return rounded([(low_x, -half_width), (high_x, -half_width),
                    (high_x, half_width), (low_x, half_width)], radius)


def lift_centers():
    return [(shaft_x, shaft_y) for shaft_x in ROTOR_X for shaft_y in ROTOR_Y]


def lift_holes():
    return [[shaft_x + offset_x, shaft_y + offset_y] for shaft_x, shaft_y in lift_centers()
            for offset_x in HOLE_OFFSETS for offset_y in HOLE_OFFSETS]


def nose_holes():
    return [[0.0, 12.6, 4.0], *[[span, 12.6 + offset, 1.7] for span in HOLE_OFFSETS for offset in HOLE_OFFSETS]]


def frame_document(topology):
    document = new_part(FRAME_NAME, '#345a71')
    prism(document, '设备托架底板', 'XY', -13.7, rectangle(5, 35, 9.35, 1.4), 2.0)
    for station in PUCK_X:
        prism(document, f'托架支承垫 X{station:g}', 'XY', PUCK_BOTTOM,
              rectangle(station - 3, station + 3, 5, 1.2), 2.6)
    thickness = topology['plate']['thickness_mm']
    plate = [polygon(ring) for ring in [topology['outline_mm'], *topology['cutouts_mm']]]
    for label, span in [('左', -9), ('右', 9)]:
        prism(document, f'{label} SIMP 拓扑侧板', 'XZ', -span - thickness / 2, plate, thickness)
    for label, station, top in [('前', 8, 1.5), ('后', 33, 2.3)]:
        saddle = [(station - 3.1, -4.8), (station + 3.1, -4.8),
                  (station + 3.1, top), (station - 3.1, top)]
        prism(document, f'{label}机翼座', 'XZ', -9.35, rounded(saddle, [0.7, 0.7, 0.45, 0.45]), 18.7)

    underside = [(-58, 2), (-14.8, 2), (-12.2, -1), (-11.5, -5.35), (-10.6, -6.5),
                 (-7.8, -6.5), (-6.8, -5.5), (-6.8, 0.2), (-5, 2)]
    ceiling = [(58, 7.8), (46, 7.8), (42, 5.5), (-42, 5.5), (-46, 7.8), (-58, 7.8)]
    ear_radii = [0.35, 1.35, 0.65, 0.6, 0.45, 0.45, 0.6, 0.65, 1.15]
    bridge = rounded([*underside, *[(-span, height) for span, height in reversed(underside)], *ceiling],
                     [*ear_radii, *reversed(ear_radii), 0.45, 1.8, 1.8, 1.8, 1.8, 0.45])
    for label, station in zip(('前', '后'), ROTOR_X):
        prism(document, f'{label}升力横梁与斜根', 'YZ', station - 3.5, bridge, 9.0)

    gusset = [(-2.4, -7.7), (-5.6, -5.3), (-5.6, 4.9), (-4.4, 5.85), (1.0, 5.05), (1.0, -5.3)]
    for shaft_x, shaft_y in lift_centers():
        sign = math.copysign(1, shaft_y)
        profile = [(shaft_x + offset_x, shaft_y + sign * offset_y) for offset_x, offset_y in gusset]
        prism(document, f'升力斜向加宽根 X{shaft_x:g} Y{shaft_y:g}', 'XY', LIFT_BORE_BOTTOM,
              rounded(profile, [0.65, 0.95, 0.65, 0.5, 0.55, 0.6]), 5.74)

    pod = [(-26, -3.8), (-22, -7.8), (-14, -7.8), (-9, -3.6), (42, -3.6), (47, -7.8),
           (55, -7.8), (59, -3.8), (59, 3.8), (55, 7.8), (47, 7.8), (42, 3.6), (-9, 3.6),
           (-14, 7.8), (-22, 7.8), (-26, 3.8)]
    pod_radii = [0.85, 1.1, 1.6, 2.0, 2.0, 1.6, 1.1, 0.85, 0.85, 1.1, 1.6, 2.0, 2.0, 1.6, 1.1, 0.85]
    for label, span in zip(('左', '右'), ROTOR_Y):
        prism(document, f'{label}纵向双电机座', 'XY', POD_BOTTOM,
              rounded([(station, span + offset) for station, offset in pod], pod_radii), PAD_TOP - POD_BOTTOM)

    nose = [(-35, 4.8), (-13.5, 4.8), (-13.5, 8.4), (-28.5, 8.4), (-31.9, 10), (-31.9, 17.6), (-35, 17.6)]
    prism(document, '巡航电机座与圆弧根', 'XZ', -7, rounded(nose, [0.4, 0.4, 0.4, 1.2, 1.2, 0.4, 0.4]), 14)
    tail = [(46.65, -6), (61, -6), (69, -4), (131, -4), (135, -7.5), (151, -7.5),
            (151, 7.5), (135, 7.5), (131, 4), (69, 4), (61, 6), (46.65, 6)]
    prism(document, '尾梁与尾翼平台', 'XY', 5.1, rounded(tail, [0.7, 1.6, 1.6, 1.6, 1.6, 0.8] * 2),
          TAIL_LOAD_TOP - 5.1)
    prism(document, '尾梁向上开口减重槽', 'XY', 7.2,
          [{'type': 'slot', 'x1': 60.8, 'y1': 0, 'x2': 128, 'y2': 0, 'w': 4.0}], 5, 'cut')
    strap_slots = [{'type': 'slot', 'x1': 17.2, 'y1': span, 'x2': 22.8, 'y2': span, 'w': 2.6} for span in (-6, 6)]
    prism(document, '电池绑带与清粉通槽', 'XY', -14.4, strap_slots, 3.5, 'cut')
    prism(document, '巡航电机轴孔及四个贯穿安装孔', 'YZ', -36,
          [circle(*hole) for hole in nose_holes()], 9.5, 'cut')
    prism(document, '四组升力电机贯穿安装孔', 'XY', 0.7,
          [circle(*hole, 2 * PILOT_RADIUS) for hole in lift_holes()], 11.3, 'cut')
    return document


def assert_solid(body, description):
    if (build._is_empty(body) or build._indexed(body, TopAbs_SOLID).Extent() != 1
            or not BRepCheck_Analyzer(body).IsValid()):
        raise RuntimeError(f'{description}: expected a valid single solid')
    shells = build._indexed(body, TopAbs_SHELL)
    if shells.Extent() != 1 or not BRep_Tool.IsClosed_s(shells.FindKey(1)) or mass(body)[0] <= 0:
        raise RuntimeError(f'{description}: expected one closed positive outer shell without sealed voids')


def verify_history(document):
    stages = []
    before_volume, body = 0.0, None
    for count, feature in enumerate(document.features, 1):
        if feature['type'] == 'sketch':
            continue
        body, context, status = build._rebuild(document.features, count)
        failures = {item['name']: status[item['id']] for item in document.features[:count] if status[item['id']] != 'ok'}
        if failures:
            raise RuntimeError(f'GenForm history failed: {failures}')
        assert_solid(body, feature['name'])
        volume = mass(body)[0]
        stage = {'feature': feature['name'], 'operation': feature['params']['op'], 'volume_mm3': round(volume, 5)}
        if stage['operation'] == 'add' and stages:
            tool, _ = context.tools[feature['id']]
            overlap = before_volume + mass(tool)[0] - volume
            if overlap <= TOLERANCE or volume - before_volume <= TOLERANCE:
                raise RuntimeError(f'{feature["name"]}: expected positive overlap and material added ({overlap})')
            stage['positive_overlap_mm3'] = round(overlap, 5)
        if stage['operation'] == 'cut' and before_volume - volume <= TOLERANCE:
            raise RuntimeError(f'{feature["name"]}: no material removed')
        stages.append(stage)
        before_volume = volume
        print(f'Validated {feature["name"]}: {volume:.2f} mm³', flush=True)
    return body, stages


def assembly_data(body):
    references = {'main_wing', 'tailplane', 'fin'}
    items = [(FRAME_NAME, STEM, [0, 0, 0])]
    solids = {STEM: body}
    parts = [{'name': FRAME_NAME, 'file': f'{STEM}.gform', 'move': [0, 0, 0], 'turn': [0, 0, 0]}]
    for part in read_json(OUT / 'micro_vtol.gasm')['parts']:
        stem = part['file'].rsplit('/', 1)[-1].removesuffix('.gform')
        if stem not in references:
            continue
        if stem not in solids:
            document = Document()
            document.load_data(read_json(OUT / part['file']))
            solids[stem] = solid_of(document, stem)
        parts.append({**part, 'file': f'../{part["file"]}'})
        items.append((part['name'], stem, part['move']))
    if len(parts) != 5 or set(solids) != {STEM, *references}:
        raise RuntimeError('Expected one frame and four legacy reference instances')
    return {'format': 'genform-assembly', 'version': 1, 'parts': parts}, assembly_clearance(items, solids)


def intersection_volume(body, tool):
    common = BRepAlgoAPI_Common(body, tool)
    if not common.IsDone():
        raise RuntimeError('CAD gauge intersection failed')
    solids = build._indexed(common.Shape(), TopAbs_SOLID)
    return sum(mass(solids.FindKey(index))[0] for index in range(1, solids.Extent() + 1))


def cast(intersector, point, direction, bounds):
    intersector.Perform(gp_Lin(gp_Pnt(*point), gp_Dir(*direction)), *bounds)
    if not intersector.IsDone():
        raise RuntimeError(f'Failed to inspect surface at {point}')
    return sorted({round(intersector.WParameter(index), 6) for index in range(1, intersector.NbPnt() + 1)})


def bore_gauge(location, direction, depth, radius):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*location), gp_Dir(*direction)), radius - 0.001, depth).Shape()


def verify_interfaces(body, include_nose=True):
    surfaces = IntCurvesFace_ShapeIntersector()
    surfaces.Load(body, 1e-7)
    up, aft = (0, 0, 1), (1, 0, 0)
    lift, gauges = [], []
    for station, span in lift_holes():
        gauges.append(bore_gauge((station, span, 0), up, 12, PILOT_RADIUS))
        if cast(surfaces, (station, span, 0), up, (0, 12)):
            raise RuntimeError(f'Lift bore axis blocked at {(station, span)}')
        witnesses = [(station + step_x, span + step_y) for step_x, step_y in ((0.95, 0), (-0.95, 0), (0, 0.95), (0, -0.95))]
        if any(cast(surfaces, (*point, 0), up, (0, 12)) != [LIFT_BORE_BOTTOM, PAD_TOP] for point in witnesses):
            raise RuntimeError(f'Lift bore does not have a full-height wall near {(station, span)}')
        lift.append({'center_xy_mm': [station, span], 'open_z_mm': [LIFT_BORE_BOTTOM, PAD_TOP]})
    for station, span in lift_centers():
        if cast(surfaces, (station, span, 0), up, (0, 12)) != [LIFT_BORE_BOTTOM, PAD_TOP]:
            raise RuntimeError(f'Unexpected rotor seating pad at {(station, span)}')

    nose = []
    for span, height, diameter in nose_holes() if include_nose else ():
        gauges.append(bore_gauge((-36, span, height), aft, 9.5, diameter / 2))
        if cast(surfaces, (0, span, height), aft, (-36, -26.5)):
            raise RuntimeError(f'Nose bore axis blocked at {(span, height)}')
        wall_ray = cast(surfaces, (0, span + diameter / 2 + 0.1, height), aft, (-36, -26.5))
        if len(wall_ray) != 2 or wall_ray[0] != -35:
            raise RuntimeError(f'Nose pilot has no front and rear wall exits at {(span, height)}')
        nose.append({'center_yz_mm': [span, height], 'diameter_mm': diameter, 'adjacent_wall_x_mm': wall_ray})

    for station in PUCK_X:
        for delta_x, span in [(0, 0), (-2, -4), (-2, 4), (2, -4), (2, 4)]:
            contacts = cast(surfaces, (station + delta_x, span, 0), up, (-17, -14))
            if contacts != [PUCK_BOTTOM]:
                raise RuntimeError(f'Puck underside gauge failed at {(station + delta_x, span)}')
    for station in (141, 143, 145):
        for span in (-4, 0, 4):
            if cast(surfaces, (station, span, 0), up, (10, 13)) != [TAIL_LOAD_TOP]:
                raise RuntimeError(f'Tail load patch gauge failed at {(station, span)}')

    battery = [[-36, -6, -11.6], [35, 6, -5.25]]
    gauges.append(BRepPrimAPI_MakeBox(*[gp_Pnt(*corner) for corner in battery]).Shape())
    if intersection_volume(body, build._compound(gauges)) > TOLERANCE:
        blocked = [index for index, gauge in enumerate(gauges, 1) if intersection_volume(body, gauge) > TOLERANCE]
        raise RuntimeError(f'Motor bore or battery insertion clearance gauge blocked: {blocked}')
    return {'lift_motor_centers_xy_mm': lift_centers(), 'lift_pad_top_z_mm': PAD_TOP,
            'lift_pilot_diameter_mm': 2 * PILOT_RADIUS, 'lift_pilot_spacing_mm': [6.6, 6.6],
            'lift_through_bores': lift, 'nose_through_bores': nose,
            'tray_support_patches': [{'center_xyz_mm': [station, 0, PUCK_BOTTOM],
                                      'rounded_planform_size_xy_mm': [6, 10], 'corner_radius_mm': 1.2}
                                     for station in PUCK_X],
            'tail_load_patch': {'center_xyz_mm': [143, 0, TAIL_LOAD_TOP], 'verified_size_xy_mm': [4, 8]},
            'front_battery_insertion_clearance_gauge_min_max_xyz_mm': battery}


def export_step(path, body):
    writer = STEPControl_Writer()
    if writer.Transfer(body, STEPControl_AsIs) != IFSelect_RetDone or writer.Write(str(path)) != IFSelect_RetDone:
        raise RuntimeError('OpenCascade STEP write failed')


def verify_step(path, body):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or reader.TransferRoots() != 1:
        raise RuntimeError('OpenCascade STEP readback failed')
    roundtrip = reader.OneShape()
    assert_solid(roundtrip, 'Exported STEP')
    bounds_error = float(np.max(np.abs(box(roundtrip) - box(body))))
    volume_error = abs(mass(roundtrip)[0] - mass(body)[0])
    if bounds_error > TOLERANCE or volume_error > 1e-6 * mass(body)[0]:
        raise RuntimeError(f'STEP roundtrip changed the assembly bounds ({bounds_error:g} mm) or volume ({volume_error:g} mm³)')
    return roundtrip, bounds_error, volume_error


def main(reuse_step=False):
    document = frame_document(read_json(OUT / 'topology.json'))
    reopened = Document()
    reopened.load_data(json.loads(json.dumps(document.to_data())))
    body, stages = verify_history(reopened)
    print('Checking legacy wing and tail references', flush=True)
    assembly, assembly_size = assembly_data(body)
    print('Checking motor bores, cradle supports, tail patch and battery access', flush=True)
    interfaces = verify_interfaces(body)
    DIRECTORY.mkdir(exist_ok=True)
    step_path = DIRECTORY / f'{STEM}.step'
    if not reuse_step:
        print('Writing STEP', flush=True)
        export_step(step_path, body)
    print('Reading back STEP', flush=True)
    roundtrip, step_bounds_error, step_volume_error = verify_step(step_path, body)
    if verify_interfaces(roundtrip) != interfaces:
        raise RuntimeError('STEP roundtrip changed mating interfaces')
    bounds = box(body)
    translation = -bounds[0]
    print_path = DIRECTORY / f'{STEM}.stl'
    print('Writing and reading back origin-translated STL', flush=True)
    print_metrics = stl(print_path, move_body(body, translation), 1)
    mesh = trimesh.load_mesh(print_path)
    volume, center = mass(body)
    if (any(size > PRINT_BOX_MM for size in mesh.extents) or not np.allclose(mesh.bounds[0], 0, atol=1e-5, rtol=0)
            or not np.allclose(mesh.extents, bounds[1] - bounds[0], atol=1e-4, rtol=0)
            or abs(mesh.volume - volume) > 0.005 * volume):
        raise RuntimeError('STL export fails print envelope, placement, scale or volume checks')
    record = {'units': 'mm', 'assembly_axes': {'x': 'aft', 'y': 'span', 'z': 'up'},
              'cad': {'solid_count': 1, 'closed_shell_count': 1, 'sealed_internal_voids': 0,
                      'volume_mm3': round(volume, 5), 'center_of_volume_xyz_mm': np.round(center, 5).tolist(),
                      'pa12_density_g_cm3': 1.01, 'pa12_frame_mass_g_without_fasteners': round(volume * 0.00101, 5),
                      'bounds_min_max_xyz_mm': np.round(bounds, 5).tolist(), 'history_feature_count': len(document.features),
                      'single_solid_history': stages},
              'step': {'single_valid_closed_solid': True, 'assembly_origin_preserved': True,
                       'readback_bounds_max_error_mm': step_bounds_error, 'readback_volume_error_mm3': step_volume_error,
                       'mating_interfaces_verified_on_readback': True},
              'stl': {**print_metrics, 'watertight': bool(mesh.is_watertight),
                      'consistent_winding': bool(mesh.is_winding_consistent), 'positive_volume_mm3': round(mesh.volume, 5),
                      'scale': 1.0, 'rotation_deg_xyz': [0, 0, 0], 'print_box_limit_xyz_mm': [PRINT_BOX_MM] * 3,
                      'assembly_to_stl_translation_xyz_mm': np.round(translation, 5).tolist(),
                      'stl_to_assembly_translation_xyz_mm': np.round(-translation, 5).tolist()},
              'assembly': {'reference_size_xyz_mm': assembly_size, 'cad_positive_volume_interferences': 0,
                           'printable_frame_instances': 1, 'legacy_reference_instances': len(assembly['parts']) - 1},
              'interfaces': interfaces}
    save_json(DIRECTORY / f'{STEM}.gform', document.to_data())
    save_json(DIRECTORY / f'{STEM}.gasm', assembly)
    save_json(DIRECTORY / 'cad_verification.json', record)
    print(json.dumps({'assembly_xyz_mm': assembly_size, 'stl_xyz_mm': print_metrics['size_xyz_mm'],
                      'closed_positive_shells': print_metrics['closed_positive_shells'], 'volume_mm3': volume,
                      'mass_g_pa12': record['cad']['pa12_frame_mass_g_without_fasteners']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
