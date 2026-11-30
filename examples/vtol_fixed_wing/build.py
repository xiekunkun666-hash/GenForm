"""Build the micro-VTOL with the GenForm kernel; run topology.py and aero.py first."""

import json
import math
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import trimesh
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools
from OCP.StlAPI import StlAPI_Writer
from OCP.TopAbs import TopAbs_SOLID
from OCP.gp import gp_Pnt, gp_Vec, gp_Trsf, gp_Ax1, gp_Dir

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from genform.document import Document
from genform.kernel import build
from genform.kernel.ops.solid_validation import mass

OUT = ROOT / 'models' / 'vtol_fixed_wing'
PRINT_BOX_MM = 400
MATERIAL = '尼龙 PA12'
ROTOR_X = (-18.0, 51.0)
ROTOR_Y = (-52.0, 52.0)
ROTOR_DIAMETER = 48.0
ROTOR_PLANE_Z = 15.5


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def polygon(points):
    return {'type': 'polygon', 'points': points}


def circle(horizontal, vertical, diameter):
    return {'type': 'circle', 'cx': horizontal, 'cy': vertical, 'r': diameter / 2}


def sketch(document, name, plane, offset, shapes):
    return document.add('sketch', {'plane': plane, 'offset': offset, 'shapes': shapes}, name)


def prism(document, name, plane, offset, shapes, distance, operation='add'):
    profile = sketch(document, name + '轮廓', plane, offset, shapes)
    return document.add('extrude', {'sketch': profile, 'distance': distance, 'end': 'blind', 'op': operation}, name)


def new_part(name, color, printable=True):
    document = Document()
    document.props = {'name': name, 'color': color, 'material': MATERIAL if printable else '轻质翼面参考'}
    return document


def side_plate(topology):
    document = new_part('SIMP 拓扑侧板', '#5aafaf')
    rings = [topology['outline_mm'], *topology['cutouts_mm']]
    holes = [circle(*mount) for mount in topology['mount_holes_mm']]
    thickness = topology['plate']['thickness_mm']
    prism(document, '拓扑侧板', 'XZ', -thickness / 2, [*map(polygon, rings), *holes], thickness)
    return document


def bridge():
    document = new_part('升力横梁', '#253d58')
    profile = [(-57.5, 2), (-16, 2), (-15.2, 1.2), (-15.2, -6), (-14.2, -7),
               (-10.5, -7), (-10.3, -6.8), (-10.3, 2), (10.3, 2), (10.3, -6.8),
               (10.5, -7), (14.2, -7), (15.2, -6), (15.2, 1.2), (16, 2),
               (57.5, 2), (58, 2.5), (58, 7.3), (57.5, 7.8), (46, 7.8), (42, 5.5),
               (-42, 5.5), (-46, 7.8), (-57.5, 7.8), (-58, 7.3), (-58, 2.5)]
    prism(document, '跨梁及双侧连接耳', 'YZ', -3.5, [polygon(profile)], 9)
    prism(document, '侧板连接孔', 'XZ', -17, [circle(0, -4, 2.15)], 34, 'cut')
    prism(document, '臂与中心座通孔', 'XY', 1.3,
          [circle(line_x, line_y, 2.1) for line_y in (*ROTOR_Y, 0) for line_x in (-1.5, 2.5)], 7, 'cut')
    return document


def lift_arm():
    document = new_part('升力电机臂', '#ee9d57')
    profile = [(-26, -3.8), (-22, -7.8), (-14, -7.8), (-9, -3.6), (42, -3.6),
               (47, -7.8), (55, -7.8), (59, -3.8), (59, 3.8), (55, 7.8),
               (47, 7.8), (42, 3.6), (-9, 3.6), (-14, 7.8), (-22, 7.8), (-26, 3.8)]
    mounting = [circle(shaft + shift, 0, 2.1) for shaft in ROTOR_X for shift in (-1.5, 2.5)]
    motors = [circle(shaft + shift, side, 1.7) for shaft in ROTOR_X
              for shift in (-3.3, 3.3) for side in (-3.3, 3.3)]
    prism(document, '双电机和横梁安装孔', 'XY', 0, [polygon(profile), *mounting, *motors], 3.1)
    return document


def wing_spacer(height):
    document = new_part('机翼内侧支座', '#294563')
    profile = [(-3.1, -4.8), (3.1, -4.8), (3.1, height), (-3.1, height)]
    prism(document, '翼座 M2 贯穿孔', 'XZ', -7.9, [polygon(profile), circle(0, -2, 2.1)], 15.8)
    return document


def cradle():
    document = new_part('电池与飞控托架', '#284663')
    profile = [(2, -14.7), (6, -14.7), (6, -16.0), (34, -16.0), (34, -14.7),
               (38, -14.7), (38, -12.8), (32, -12.8), (30.8, -10), (25.2, -10),
               (24, -12), (16, -12), (14.8, -10), (9.2, -10), (8, -12.8), (2, -12.8)]
    prism(document, '托架 M2 贯穿孔', 'XZ', -7.9, [polygon(profile), circle(12, -13, 2.1),
                                                       circle(28, -13, 2.1)], 15.8)
    return document


def nose_motor():
    document = new_part('巡航电机前座', '#ee9d57')
    profile = [(-35, 5.5), (-13.5, 5.5), (-13.5, 8.4), (-28.5, 8.4), (-31.9, 10.0),
               (-31.9, 17.6), (-35, 17.6)]
    prism(document, '巡航电机 L 座', 'XZ', -7, [polygon(profile)], 14)
    prism(document, '支座连接孔', 'XY', 4.5, [circle(ROTOR_X[0] + shift, 0, 2.1) for shift in (-1.5, 2.5)],
          5.5, 'cut')
    prism(document, '电机轴和四个安装孔', 'YZ', -36,
          [circle(0, 12.6, 4.0), *[circle(span, 12.6 + offset, 1.7)
                                   for span in (-3.3, 3.3) for offset in (-3.3, 3.3)]], 4.8, 'cut')
    return document


def tail_boom():
    document = new_part('开口槽尾梁', '#253d58')
    profile = [(46.65, -6), (61, -6), (69, -4), (131, -4), (135, -7.5), (151, -7.5),
               (151, 7.5), (135, 7.5), (131, 4), (69, 4), (61, 6), (46.65, 6)]
    mounts = [circle(ROTOR_X[-1] + shift, 0, 2.1) for shift in (-1.5, 2.5)]
    prism(document, '尾梁整体', 'XY', 0, [polygon(profile), *mounts], 5.85)
    channel = [(60, -2.0), (127, -2.0), (130.0, -1), (130.0, 1), (127, 2), (60, 2), (58.8, 1), (58.8, -1)]
    prism(document, '向上开口减重槽', 'XY', 2.15, [polygon(channel)], 4.0, 'cut')
    return document


def airfoil(chord, leading, plane_height, thickness_ratio):
    chord_fractions = (1 - np.cos(np.linspace(0, math.pi, 27))) / 2
    thickness = 5 * thickness_ratio * (0.2969 * np.sqrt(chord_fractions) - 0.1260 * chord_fractions
                                      - 0.3516 * chord_fractions**2 + 0.2843 * chord_fractions**3
                                      - 0.1015 * chord_fractions**4)
    upper = list(zip(leading + chord * chord_fractions, plane_height + chord * thickness))
    lower = list(zip(leading + chord * chord_fractions[:0:-1], plane_height - chord * thickness[:0:-1]))
    return [[round(float(axis), 7) for axis in pair] for pair in [*upper, *lower]]


def lifting_surface(parameters, name, color):
    document = new_part(name, color, printable=False)
    ratio = 0.12 if parameters['name'] == 'wing' else 0.09
    sections = []
    for position, endpoint in [(-0.5, 'tip'), (0, 'root'), (0.5, 'tip')]:
        chord, leading, height = [parameters[key] * 1000 for key in (
            endpoint + '_chord_m', endpoint + '_le_x_m', 'chord_plane_z_m')]
        sections.append(sketch(document, name + '翼型', 'XZ', -position * parameters['span_m'] * 1000,
                               [polygon(airfoil(chord, leading, height, ratio))]))
    document.add('loft', {'sketches': sections, 'ruled': True, 'op': 'add'}, name + '参考外形')
    return document


def fin():
    document = new_part('垂尾参考', '#bad8e8', printable=False)
    prism(document, '垂直安定面参考', 'XZ', -0.43,
          [polygon([(139, 14.3), (157, 14.3), (156, 30.8), (147, 30.8)])], 0.86)
    return document


def solid_of(document, name):
    body, _, status = build.rebuild(document.features)
    if any(value != 'ok' for value in status.values()) or build._is_empty(body):
        raise RuntimeError(f'{name}: {status}')
    if build._indexed(body, TopAbs_SOLID).Extent() != 1 or not BRepCheck_Analyzer(body).IsValid():
        raise RuntimeError(f'{name}: expected one valid GenForm solid')
    return body


def move_body(body, translation):
    transform = gp_Trsf()
    transform.SetTranslation(gp_Vec(*map(float, translation)))
    return body.Moved(location(transform))


def location(transform):
    from OCP.TopLoc import TopLoc_Location
    return TopLoc_Location(transform)


def box(body):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    bounds = Bnd_Box()
    BRepBndLib.AddOptimal_s(body, bounds, False, False)
    return np.asarray([corner.Coord() for corner in (bounds.CornerMin(), bounds.CornerMax())], dtype=float)


def layout_shape(body, axis):
    if axis is None:
        return body
    transform = gp_Trsf()
    transform.SetRotation(gp_Ax1(gp_Pnt(), gp_Dir(*axis)), math.pi / 2)
    return body.Moved(location(transform))


def stl(path, body, expected_components):
    BRepTools.Clean_s(body)
    BRepMesh_IncrementalMesh(body, 0.035, False, 0.12, True)
    writer = StlAPI_Writer()
    writer.ASCIIMode = False
    if not writer.Write(body, str(path)):
        raise RuntimeError(f'Cannot write {path}')
    mesh = trimesh.load_mesh(path)
    components = mesh.split(only_watertight=False)
    if len(components) != expected_components or any(not part.is_volume for part in components):
        raise RuntimeError(f'{path.name}: STL has an open or inverted component ({len(components)} shells)')
    return {'size_xyz_mm': np.round(mesh.extents, 4).tolist(), 'closed_positive_shells': len(components),
            'triangles': len(mesh.faces)}


def assembly_clearance(items, solids):
    placed = [(name, move_body(solids[key], move)) for name, key, move in items]
    bounds = [box(body) for _, body in placed]
    overlap_details = []
    for index, (first_name, first) in enumerate(placed):
        for second_index in range(index + 1, len(placed)):
            second_name, second = placed[second_index]
            if min(np.minimum(bounds[index][1], bounds[second_index][1])
                   - np.maximum(bounds[index][0], bounds[second_index][0])) <= 1e-6:
                continue
            intersection = BRepAlgoAPI_Common(first, second)
            if not intersection.IsDone():
                raise RuntimeError(f'Intersection check failed: {first_name} / {second_name}')
            components = build._indexed(intersection.Shape(), TopAbs_SOLID)
            overlap = sum(mass(components.FindKey(index))[0] for index in range(1, components.Extent() + 1))
            if overlap > 1e-4:
                overlap_details.append([first_name, second_name, overlap])
    if overlap_details:
        raise RuntimeError(f'Assembly interference: {overlap_details}')
    return np.round(np.max([bounds_part[1] for bounds_part in bounds], axis=0)
                    - np.min([bounds_part[0] for bounds_part in bounds], axis=0), 4).tolist()


def print_pack(items, parts, solids):
    directory = OUT / 'print'
    directory.mkdir(exist_ok=True)
    instances = Counter(key for _, key, _ in items if key in parts)
    shapes, metrics, placements = [], {}, []
    gap, shelf_width = 7.0, 238.0
    left, front, row_depth = 0.0, 0.0, 0.0
    for key in sorted(parts, key=lambda candidate: parts[candidate][1]):
        _, _, axis = parts[key]
        oriented = layout_shape(solids[key], axis)
        bounds = box(oriented)
        dx, dy, _ = bounds[1] - bounds[0]
        entry = stl(directory / f'{key}.stl', move_body(oriented, -bounds[0]), 1)
        metrics[key] = {**entry, 'quantity': instances[key], 'volume_mm3': round(mass(solids[key])[0], 4)}
        for _ in range(instances[key]):
            if left and left + dx > shelf_width:
                left, front, row_depth = 0.0, front + row_depth + gap, 0.0
            offset = np.array([left, front, 0.0]) - bounds[0]
            shapes.append(move_body(oriented, offset))
            placements.append({'file': f'print/{key}.stl', 'xy_from_layout_origin_mm': [round(left, 4), round(front, 4)]})
            left += dx + gap
            row_depth = max(row_depth, dy)
    packed = stl(OUT / 'sls_layout.stl', build._compound(shapes), len(shapes))
    if any(size > PRINT_BOX_MM for size in packed['size_xyz_mm']):
        raise RuntimeError(f'Print layout exceeds {PRINT_BOX_MM} mm on an axis')
    return {'bounding_box_limit_mm': [PRINT_BOX_MM] * 3, 'layout': packed, 'parts': metrics, 'placements': placements}


def main():
    topology = json.loads((OUT / 'topology.json').read_text(encoding='utf-8'))
    aero = json.loads((OUT / 'aero.json').read_text(encoding='utf-8'))
    parts = {
        'side_plate': (side_plate(topology), 2, (1, 0, 0)), 'lift_bridge': (bridge(), 0, (0, 1, 0)),
        'lift_arm': (lift_arm(), 3, None), 'wing_spacer_front': (wing_spacer(1.5), 6, (1, 0, 0)),
        'wing_spacer_rear': (wing_spacer(2.3), 7, (1, 0, 0)),
        'cradle': (cradle(), 5, (1, 0, 0)), 'nose_motor': (nose_motor(), 4, (1, 0, 0)),
        'tail_boom': (tail_boom(), 1, None),
    }
    references = {key: lifting_surface(surface, title, '#d5e8ec') for key, surface, title in
                  zip(('main_wing', 'tailplane'), aero['surfaces'], ('主翼', '水平尾翼'))}
    references['fin'] = fin()
    documents = {**{key: record[0] for key, record in parts.items()}, **references}
    items = [(f'{side}侧拓扑板', 'side_plate', [0, span, 0]) for side, span in [('左', -9), ('右', 9)]]
    items += [('前升力横梁', 'lift_bridge', [ROTOR_X[0], 0, 0]), ('后升力横梁', 'lift_bridge', [ROTOR_X[-1], 0, 0])]
    items += [(f'{side}侧升力臂', 'lift_arm', [0, span, 7.8]) for side, span in zip(('左', '右'), ROTOR_Y)]
    items += [('前翼座', 'wing_spacer_front', [8, 0, 0]), ('后翼座', 'wing_spacer_rear', [33, 0, 0]),
              ('电池与飞控托架', 'cradle', [0, 0, 0]), ('巡航电机座', 'nose_motor', [0, 0, 0]),
              ('尾梁', 'tail_boom', [0, 0, 5.5]), ('主翼参考', 'main_wing', [0, 0, 0]),
              ('水平尾翼参考', 'tailplane', [0, 0, 0]), ('左垂尾参考', 'fin', [0, -45, 0]),
              ('右垂尾参考', 'fin', [0, 45, 0])]
    solids = {key: solid_of(document, key) for key, document in documents.items()}
    size = assembly_clearance(items, solids)
    (OUT / 'parts').mkdir(exist_ok=True)
    for key, document in documents.items():
        save_json(OUT / 'parts' / f'{key}.gform', document.to_data())
    for filename, selected in [('micro_vtol.gasm', items), ('micro_vtol_frame.gasm',
                                [item for item in items if item[1] in parts])]:
        save_json(OUT / filename, {'format': 'genform-assembly', 'version': 1,
                                   'parts': [{'name': name, 'file': f'parts/{key}.gform', 'move': move,
                                              'turn': [0, 0, 0]} for name, key, move in selected]})
    packing = print_pack(items, parts, solids)
    frame_mass_g = sum(entry['volume_mm3'] * entry['quantity'] for entry in packing['parts'].values()) * 0.00101
    maximum_reach = [min(*ROTOR_X) - ROTOR_DIAMETER / 2, max(*ROTOR_X) + ROTOR_DIAMETER / 2]
    rotor_clearance = {'rotor_diameter_mm': ROTOR_DIAMETER, 'plane_z_mm': ROTOR_PLANE_Z,
                       'centers_xy_mm': [[x_pos, y_pos] for x_pos in ROTOR_X for y_pos in ROTOR_Y],
                       'front_rear_tip_clearance_mm': ROTOR_X[-1] - ROTOR_X[0] - ROTOR_DIAMETER,
                       'left_right_tip_clearance_mm': ROTOR_Y[-1] - ROTOR_Y[0] - ROTOR_DIAMETER,
                       'rotor_tip_x_range_mm': maximum_reach}
    record = {'assembled_reference_size_xyz_mm': size, 'cad_positive_volume_interferences': 0,
              'rotor_layout_reference': rotor_clearance, 'pa12_frame_mass_g_without_fasteners': frame_mass_g, **packing}
    save_json(OUT / 'print_verification.json', record)
    print(json.dumps({'assembly_xyz_mm': size, 'SLS_layout': packing['layout'],
                      'PA12_frame_mass_g': round(frame_mass_g, 2)}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
