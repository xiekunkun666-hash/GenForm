"""Verified print-mesh input for the open-frame solvers."""

import hashlib
from io import BytesIO
import json
import math
from pathlib import Path

import numpy as np
import trimesh

from analysis_job import CONTROL_PARTS, short_nose_source, trim_files


DESIGN = Path(__file__).resolve().parents[2] / 'models/vtol_fixed_wing/integrated_wing/carrera_open_frame'
STEM = 'carrera_open_frame'
PRINT_FILE = f'{STEM}_pa12.stl'
ASSEMBLY_FILE = f'{STEM}.gasm'
REPORT_FILE = 'print_check.json'
MASS_G = 125.
LIFT_DIAMETER_MM = 48.
LIFT_SEAT_Z_MM = 10.8
LIFT_PLANE_Z_MM = 15.5
LIFT_NAMES = ('front_left', 'front_right', 'rear_left', 'rear_right')
LIFT_DEFAULT = [(-18., -52., LIFT_PLANE_Z_MM), (-18., 52., LIFT_PLANE_Z_MM),
                (51., -52., LIFT_PLANE_Z_MM), (51., 52., LIFT_PLANE_Z_MM)]


def lift_centers(facts):
    centers = np.asarray(facts.get('lift_rotor_centers_xyz_mm', LIFT_DEFAULT), dtype=float)
    if (centers.shape != (4, 3) or not np.isfinite(centers).all()
            or not np.allclose(centers[:, 2], LIFT_PLANE_Z_MM, rtol=0., atol=1e-6)):
        raise ValueError('Expected four finite lift disk centers in the nominal lift plane.')
    front, rear = centers[[0, 2], 0]
    span = centers[1, 1]
    if (rear - front <= LIFT_DIAMETER_MM or 2 * span <= LIFT_DIAMETER_MM
            or not np.allclose(centers[:, :2], [(front, -span), (front, span), (rear, -span), (rear, span)],
                               rtol=0., atol=1e-6)):
        raise ValueError('The front/rear left/right lift disks must be rectangular and disjoint.')
    return centers


def load_print_mesh(folder, *, include_controls=False, elevator_deg=0.):
    folder = Path(folder)
    if short_nose_source(folder):
        return load_trim_mesh(folder, include_controls=include_controls, elevator_deg=elevator_deg)
    if elevator_deg:
        raise ValueError('Elevator deflection requires the verified short-nose assembly.')
    stl = folder / PRINT_FILE
    data_hash = hashlib.sha256(stl.read_bytes()).hexdigest()
    report = json.loads((folder / REPORT_FILE).read_text(encoding='utf-8'))
    assembly = json.loads((folder / ASSEMBLY_FILE).read_text(encoding='utf-8'))
    if data_hash != report.get('stl_sha256'):
        raise ValueError(f'{PRINT_FILE} differs from its print-check record.')
    parts = assembly.get('parts', ())
    if (assembly.get('format') != 'genform-assembly' or len(parts) != 1
            or parts[0].get('file') not in (PRINT_FILE, f'{STEM}_finish.stl') or parts[0].get('turn') != [0, 0, 0]):
        raise ValueError('Expected the single open-frame assembly with a translation only.')
    translation = np.asarray(parts[0]['move'], dtype=float)
    if translation.shape != (3,) or not np.isfinite(translation).all():
        raise ValueError('Invalid print-to-model translation.')
    mesh = trimesh.load_mesh(stl)
    if (not mesh.is_volume or mesh.body_count != 1 or not np.allclose(mesh.bounds[0], 0., atol=.002)
            or not np.allclose(mesh.extents, report['print_envelope_mm'], atol=.002)
            or not np.all(mesh.extents <= 300.01)):
        raise ValueError('Expected a matching, closed one-piece print mesh in millimeters.')
    mesh.apply_translation(translation)
    if (not np.isclose(mesh.bounds[0, 2], -26., atol=.002)
            or not np.allclose(mesh.center_mass, report['bare_frame_center_of_mass_mm'], atol=.002)
            or not np.isclose(mesh.volume * .00101, report['estimated_PA12_g'], atol=.002)):
        raise ValueError('Print mesh does not match the validated model position, centroid or mass.')
    centers = lift_centers(report)
    seat_faces = np.all(np.abs(mesh.triangles[..., 2] - LIFT_SEAT_Z_MM) <= .015, axis=1) & (mesh.face_normals[:, 2] > .99)
    seat_xy = mesh.triangles_center[seat_faces, :2]
    seat_area = mesh.area_faces[seat_faces]
    for name, (station, span, _) in zip(LIFT_NAMES, centers, strict=True):
        pad = np.hypot(seat_xy[:, 0] - station, seat_xy[:, 1] - span) < 7.35
        if seat_area[pad].sum() < 125.:
            raise ValueError(f'{name}: the listed lift disk does not match a motor seat on the print mesh.')
    return mesh, {'source_stl': stl.name, 'source_stl_sha256': data_hash, 'stl_to_model_mm': translation.tolist(),
                  'stl_volume_mm3': float(mesh.volume), 'stl_bounds_mm': mesh.bounds.tolist(),
                  'bare_frame_center_of_mass_mm': mesh.center_mass.tolist(),
                  'lift_rotor_centers_xyz_mm': centers.tolist(), 'powder_ports': report.get('powder_ports')}


def load_trim_mesh(folder, *, include_controls=False, elevator_deg=0.):
    folder = Path(folder)
    if not math.isfinite(elevator_deg) or abs(elevator_deg) > 20. or (elevator_deg and not include_controls):
        raise ValueError('Use a tested elevator angle within ±20° with all controls present.')
    digest = {}

    def read(name):
        data = (folder / name).read_bytes()
        digest[name] = hashlib.sha256(data).hexdigest()
        return data

    frame_name, assembly_name, report_name = trim_files(folder)
    assembly, report = json.loads(read(assembly_name)), json.loads(read(report_name))
    parts, joints = assembly['parts'], assembly['joints']
    if (assembly.get('format') != 'genform-assembly' or assembly.get('version') != 1
            or len(parts) != len(CONTROL_PARTS) or len(joints) != len(CONTROL_PARTS) - 1
            or not report.get('one_piece_fixed_structure') or 'flight_geometry' not in report):
        raise ValueError('Expected a short-nose one-piece frame with five control surfaces.')
    meshes, included, facts_by_part = [], [], {}
    for index, (key, part) in enumerate(zip(CONTROL_PARTS, parts, strict=True)):
        stl = f'{key}_pa12.stl'
        data = read(stl)
        verified = report['parts'][key]
        location = np.asarray(part['move'], dtype=float)
        if (part.get('file') != f'{key}_preview.stl' or part.get('turn') != [0, 0, 0]
                or location.shape != (3,) or not np.isfinite(location).all()
                or verified['print_file'] != stl or verified['sha256'] != digest[stl]):
            raise ValueError(f'{stl}: the files do not match the verified assembly.')
        mesh = trimesh.load_mesh(BytesIO(data), file_type='stl')
        if (not mesh.is_volume or mesh.body_count != 1 or not np.allclose(mesh.bounds[0], 0., atol=.002)
                or not np.allclose(mesh.extents, verified['print_bounds_mm'], atol=.002)
                or not np.isclose(mesh.volume * .00101, verified['mass_g_at_1p01'], atol=.002)):
            raise ValueError(f'{stl}: expected a single closed shell of the recorded size and mass.')
        mesh.apply_translation(location)
        if index:
            joint = joints[index - 1]
            origin, direction = (np.asarray(joint[field], dtype=float) for field in ('origin', 'axis'))
            hinge = np.asarray(report['surface_hinges'][key]['hinge_axis_xyz_mm'], dtype=float)
            if (joint.get('kind') != 'hinge' or joint.get('parts') != [index] or joint.get('base') != 0
                    or joint.get('value') != 0. or origin.shape != (3,) or direction.shape != (3,)
                    or not np.allclose(origin, hinge[0], atol=1e-6) or not np.isclose(np.linalg.norm(direction), 1.)
                    or not np.isclose(abs(direction @ ((hinge[1] - hinge[0]) / np.linalg.norm(hinge[1] - hinge[0]))), 1.)):
                raise ValueError(f'{key}: expected the tested neutral hinge and orientation.')
            if key.startswith('elevator') and elevator_deg:
                mesh.apply_transform(trimesh.transformations.rotation_matrix(math.radians(elevator_deg), direction, origin))
        facts_by_part[key] = {'stl': stl, 'sha256': digest[stl], 'triangle_count': len(mesh.faces)}
        if not index or include_controls:
            meshes.append(mesh)
            included.append(key)
    frame = meshes[0]
    nose = report['nose']
    tip = nose['fuselage_tip_x_mm'] if 'fuselage_tip_x_mm' in nose else nose['wing_root_leading_edge_x_mm']
    if (not np.isclose(frame.bounds[0, 2], -26., atol=.002)
            or not np.allclose(frame.extents, report['fixed_frame_envelope_mm'], atol=.002)
            or not np.isclose(frame.bounds[0, 0], tip, atol=.01)):
        raise ValueError('Print frame position disagrees with the verified airframe geometry.')
    centers = lift_centers({'lift_rotor_centers_xyz_mm': report['motor_disk_centers_xyz_mm']})
    reference = {'source_stl': frame_name, 'source_stl_sha256': digest[frame_name],
                 'verified_input_sha256': digest, 'assembly_parts': included, 'parts': facts_by_part,
                 'elevator_deg_trailing_edge_up': elevator_deg, 'stl_volume_mm3': float(frame.volume),
                 'stl_bounds_mm': frame.bounds.tolist(), 'stl_to_model_mm': frame.bounds[0].tolist(),
                 'bare_frame_center_of_mass_mm': frame.center_mass.tolist(), 'lift_rotor_centers_xyz_mm': centers.tolist(),
                 'powder_ports': report['powder_ports'], 'loaded_components': report['balance_screen']['components']}
    for key, mesh in zip(included, meshes, strict=True):
        component = next(row for row in reference['loaded_components'] if row['name'] == key)
        if (not np.isclose(component['mass_g'], mesh.volume * .00101, atol=.002)
                or not (elevator_deg and key.startswith('elevator'))
                and not np.allclose(component['center_mm'], mesh.center_mass, atol=.002)):
            raise ValueError(f'{key}: assembly position or mass differs from the build record.')
    combined = trimesh.util.concatenate(meshes)
    combined.metadata['face_part'] = np.repeat(np.arange(len(meshes)), [len(mesh.faces) for mesh in meshes])
    return combined, reference


def airframe_face_parts(mesh):
    return mesh.metadata.get('face_part', np.zeros(len(mesh.faces), dtype=np.int32))


def trim_mass_properties(source, mass_g=None):
    components = [dict(row) for row in source['loaded_components']]
    if len({row['name'] for row in components}) != len(components):
        raise ValueError('The loaded mass model has duplicate component names.')
    nominal = sum(row['mass_g'] for row in components)
    battery = next(row for row in components if row['name'] == 'battery')
    if mass_g is not None:
        battery['mass_g'] += mass_g - nominal
    weights = np.asarray([row['mass_g'] for row in components], dtype=float)
    positions = np.asarray([row['center_mm'] for row in components], dtype=float)
    if not np.isfinite(weights).all() or weights.min() <= 0 or not np.isfinite(positions).all() or positions.shape != (len(weights), 3):
        raise ValueError('Takeoff mass must leave a positive battery mass at the verified tray position.')
    return float(weights.sum()), np.average(positions, axis=0, weights=weights), components
