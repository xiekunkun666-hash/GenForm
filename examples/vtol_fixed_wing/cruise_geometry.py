"""Prepare baseline and rounded-bridge civil VTOL CAD and closed-shell cruise meshes."""

from itertools import combinations

import numpy as np
import trimesh
from OCP.BRep import BRep_Tool
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

from build import OUT, ROTOR_X, box, move_body, save_json, sketch, solid_of
from genform.document import Document
from genform.kernel import build
from genform.kernel.ops.solid_validation import mass
from one_piece import (DIRECTORY, STEM, assert_solid, cast, export_step, intersection_volume, read_json,
                       rounded, verify_interfaces, verify_step)

OUTPUT = OUT / 'cruise_cfd' / 'geometry'
CANDIDATE = 'micro_vtol_rounded_bridge_design_candidate'
LABELS = ('frame', 'main_wing', 'tailplane', 'fin_left', 'fin_right')
SOURCE_PARTS = ('main_wing.gform', 'tailplane.gform', 'fin.gform', 'fin.gform')
BRIDGE_SPANS = (16.0, 23.0, 35.0, 42.0)
BRIDGE_Z = (2.0, 5.5)
BRIDGE_EDGES = (('leading', -3.5, 1, 0.9, 1.25), ('trailing', 5.5, -1, 1.9, 0.85))
NOSE_SKETCH = '巡航电机座与圆弧根轮廓'
NOSE_PROFILE = [(-35, 4.8), (-13.5, 4.8), (-13.5, 8.4), (-28.5, 8.4), (-31.9, 10),
                (-31.9, 17.6), (-35, 17.6)]
NOSE_RADII = (0.4, 0.4, 0.4, 1.2, 1.2, 0.4, 0.4)
NOSE_BLEND_RADIUS = 2.8
LINEAR_DEFLECTION = 0.035
ANGULAR_DEFLECTION = 0.12
WELD_DECIMALS = 6


def native_document(data):
    document = Document()
    document.load_data(data)
    return document


def load_step(path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or reader.TransferRoots() != 1:
        raise RuntimeError(f'Failed to read STEP: {path.name}')
    body = reader.OneShape()
    assert_solid(body, path.name)
    return body


def cutter_profile(station, edge, full):
    _, offset, inward, trim, radius = edge
    inner = trim if full else -0.35
    bottom, top = BRIDGE_Z if full else (0.5, 7.25)
    shoulder = inner + radius
    points = [(-2, -1), (shoulder, -1), (shoulder, bottom), (inner, bottom), (inner, top),
              (shoulder, top), (shoulder, 9), (-2, 9)]
    return rounded([(station + offset + inward * local, height) for local, height in points],
                   [0, 0, 0, radius, radius, 0, 0, 0])


def candidate_document(source):
    document = native_document(source)
    nose_sketch, = (feature for feature in document.features if feature['name'] == NOSE_SKETCH)
    if nose_sketch['params']['shapes'] != rounded(NOSE_PROFILE, NOSE_RADII):
        raise RuntimeError('Original nose sketch differs from the assumed blend geometry')
    radii = [*NOSE_RADII]
    radii[3] = NOSE_BLEND_RADIUS
    document.edit(nose_sketch['id'], {'shapes': rounded(NOSE_PROFILE, radii)})
    document.rename(nose_sketch['id'], '巡航电机座后肩过渡 R2.8 轮廓')
    document.set_prop('name', '圆肩窄横梁巡航 CFD 设计候选（未验证强度）')
    for station in ROTOR_X:
        for side in (-1, 1):
            folder = f'巡航横梁圆肩 X{station:g} Y{side:+d}'
            for edge in BRIDGE_EDGES:
                title = f'{folder} {edge[0]}'
                sections = [sketch(document, f'{title} Y{side * span:g}', 'XZ', -side * span,
                                   cutter_profile(station, edge, span in BRIDGE_SPANS[1:-1]))
                            for span in BRIDGE_SPANS]
                cut = document.add('loft', {'sketches': sections, 'ruled': True, 'op': 'cut'}, title)
                document.set_folder([*sections, cut], folder)
    return document


def build_candidate(document, base_volume, original_feature_count):
    volumes = []
    checkpoints = [original_feature_count, *(number for number, feature in enumerate(document.features, 1)
                                             if number > original_feature_count and feature['type'] == 'loft')]
    last_volume = base_volume
    for count in checkpoints:
        feature = document.features[count - 1]
        name = 'nose shoulder blend only' if count == original_feature_count else feature['name']
        print(f'  Rebuilding {name}', flush=True)
        body, _, status = build._rebuild(document.features, count)
        failures = {item['name']: status[item['id']] for item in document.features[:count] if status[item['id']] != 'ok'}
        if failures:
            raise RuntimeError(f'{feature["name"]}: {failures}')
        assert_solid(body, feature['name'])
        volume = mass(body)[0]
        delta = volume - last_volume
        if (count == original_feature_count and delta <= 0) or (count != original_feature_count and delta >= 0):
            raise RuntimeError(f'Unexpected chassis volume change at {feature["name"]}: {delta:g} mm³')
        volumes.append({'feature': name, 'volume_mm3': volume, 'change_mm3': delta})
        last_volume = volume
    return body, volumes


def bridge_sections(body, candidate):
    surfaces = IntCurvesFace_ShapeIntersector()
    surfaces.Load(body, 1e-7)
    readings = []
    for station in ROTOR_X:
        for side in (-1, 1):
            for abs_span in (15, 16, 20, 29, 38, 42, 43):
                span = side * abs_span
                mid = cast(surfaces, (station, span, 3.75), (1, 0, 0), (-7, 7))
                shoulder = cast(surfaces, (station, span, 2.1), (1, 0, 0), (-7, 7))
                height = cast(surfaces, (station, span, 0), (0, 0, 1), (1, 9))
                expected_mid = [-2.6, 3.6] if candidate and abs_span == 29 else [-3.5, 5.5]
                if len(mid) != 2 or len(shoulder) != 2 or len(height) != 2:
                    raise RuntimeError(f'Open bridge section at X{station:g}/Y{span:g}')
                if abs_span in (15, 16, 29, 42, 43) or not candidate:
                    if not np.allclose(mid, expected_mid, atol=1e-5, rtol=0):
                        raise RuntimeError(f'Unexpected bridge chord at X{station:g}/Y{span:g}: {mid}')
                elif not 6.2 < mid[1] - mid[0] < 9:
                    raise RuntimeError(f'Bridge transition is not tapered at X{station:g}/Y{span:g}')
                if abs_span in BRIDGE_SPANS[::3]:
                    upper = cast(surfaces, (station, span, 5.4), (1, 0, 0), (-7, 7))
                    if shoulder != [-3.5, 5.5] or upper != [-3.5, 5.5]:
                        raise RuntimeError(f'Bridge loft cuts across the full-width end at X{station:g}/Y{span:g}')
                if abs_span == 29:
                    expected_shoulder = [-3.5, 5.5]
                    if candidate:
                        sags = [radius - np.sqrt(radius**2 - (radius - 0.1)**2) for *_, radius in BRIDGE_EDGES]
                        expected_shoulder = [mid[0] + sags[0], mid[1] - sags[1]]
                    if not np.allclose(shoulder, expected_shoulder, atol=2e-5, rtol=0) or height != list(BRIDGE_Z):
                        raise RuntimeError(f'Incorrect bridge radius or depth at X{station:g}/Y{span:g}: {shoulder}, {height}')
                readings.append({'station_x_mm': station, 'span_y_mm': span,
                                 'x_at_z3p75_mm': [station + value for value in mid],
                                 'x_at_z2p1_mm': [station + value for value in shoulder], 'z_at_station_mm': height})
    return readings


def reference_parts():
    assembly_folder = DIRECTORY
    assembly = read_json(assembly_folder / f'{STEM}.gasm')
    frame, *parts = assembly['parts']
    if (frame['file'] != f'{STEM}.gform' or frame['move'] != [0, 0, 0] or frame['turn'] != [0, 0, 0]
            or tuple(part['file'].rsplit('/', 1)[-1] for part in parts) != SOURCE_PARTS
            or [part['move'] for part in parts] != [[0, 0, 0], [0, 0, 0], [0, -45, 0], [0, 45, 0]]):
        raise RuntimeError('Unexpected one-piece assembly reference layout')
    referenced = {}
    bodies = []
    for part in parts:
        if part['turn'] != [0, 0, 0]:
            raise RuntimeError('Reference has a rotation; the reference placement must be updated')
        path = (assembly_folder / part['file']).resolve()
        if path not in referenced:
            referenced[path] = solid_of(native_document(read_json(path)), path.name)
        bodies.append(move_body(referenced[path], part['move']))
        part['file'] = '../../' + path.relative_to(OUT).as_posix()
    assembly['parts'][0] = {**frame, 'name': '圆肩窄横梁巡航 CFD 设计候选', 'file': f'{CANDIDATE}.gform'}
    return bodies, assembly


def assembly_clearances(bodies):
    bounds = [box(body) for body in bodies]
    clearances = []
    for (first, first_body), (second, second_body) in combinations(enumerate(bodies), 2):
        overlap = 0.0
        if np.all(np.minimum(bounds[first][1], bounds[second][1]) - np.maximum(bounds[first][0], bounds[second][0]) > 1e-6):
            overlap = intersection_volume(first_body, second_body)
        if overlap > 1e-4:
            raise RuntimeError(f'CAD clearance failed for {LABELS[first]} / {LABELS[second]} ({overlap:g} mm³)')
        clearances.append({'parts': [LABELS[first], LABELS[second]], 'positive_interference_volume_mm3': overlap})
    return clearances


def cad_metrics(body):
    surface = GProp_GProps()
    BRepGProp.SurfaceProperties_s(body, surface)
    volume, center = mass(body)
    area = surface.Mass()
    return {'bounds_min_max_xyz_mm': box(body).tolist(), 'volume_mm3': volume, 'surface_area_mm2': area,
            'volume_to_surface_mm': volume / area, 'center_of_volume_xyz_mm': list(center)}


def tessellate(body, label):
    assert_solid(body, label)
    BRepTools.Clean_s(body)
    mesher = BRepMesh_IncrementalMesh(body, LINEAR_DEFLECTION, False, ANGULAR_DEFLECTION, True)
    if not mesher.IsDone():
        raise RuntimeError(f'Unable to tessellate {label}')
    mapping = build._indexed(body, TopAbs_FACE)
    vertices, faces, offset = [], [], 0
    for index in range(1, mapping.Extent() + 1):
        face = TopoDS.Face(mapping.FindKey(index))
        location = TopLoc_Location()
        triangulation = BRep_Tool.Triangulation_s(face, location)
        if triangulation is None or not triangulation.NbTriangles():
            raise RuntimeError(f'Missing triangles on {label} CAD face {index}')
        transform = location.Transformation()
        points = [triangulation.Node(node).Transformed(transform).Coord()
                  for node in range(1, triangulation.NbNodes() + 1)]
        triangles = np.asarray([triangulation.Triangle(triangle).Get()
                                for triangle in range(1, triangulation.NbTriangles() + 1)], dtype=np.int32)
        vertices.extend(points)
        faces.append((triangles[:, ::-1] if face.Orientation() == TopAbs_REVERSED else triangles) + offset - 1)
        offset += len(points)
    welded, inverse = np.unique(np.round(vertices, WELD_DECIMALS), axis=0, return_inverse=True)
    triangles = inverse[np.concatenate(faces)]
    mesh = trimesh.Trimesh(vertices=welded, faces=triangles, process=False)
    mesh.update_faces(mesh.nondegenerate_faces(height=1e-10))
    mesh.remove_unreferenced_vertices()
    verify_mesh(mesh, label)
    exact = mass(body)[0]
    if abs(mesh.volume / exact - 1) > 0.005 or np.max(np.abs(mesh.bounds - box(body))) > LINEAR_DEFLECTION:
        raise RuntimeError(f'{label}: mesh differs from CAD volume or bounds')
    return mesh


def verify_mesh(mesh, label, shell_count=1):
    if not mesh.is_volume or mesh.body_count != shell_count:
        raise RuntimeError(f'{label}: expected {shell_count} closed, consistently wound, positive shell(s); '
                           f'got {mesh.body_count}, watertight={mesh.is_watertight}, volume={mesh.volume:g}')


def save_mesh(path, meshes):
    combined = trimesh.util.concatenate(meshes)
    verify_mesh(combined, path.name, len(LABELS))
    owners = np.repeat(np.arange(len(LABELS), dtype=np.int8), [len(mesh.faces) for mesh in meshes])
    np.savez_compressed(path, vertices_mm=np.asarray(combined.vertices), faces=np.asarray(combined.faces, dtype=np.int32),
                        face_part=owners, labels=np.asarray(LABELS))


def verify_npz(path):
    """Read back the public NPZ schema; return meshes in label order without cross-part welding."""
    with np.load(path, allow_pickle=False) as data:
        vertices, faces, owners, labels = (data[key] for key in ('vertices_mm', 'faces', 'face_part', 'labels'))
        if (set(data.files) != {'vertices_mm', 'faces', 'face_part', 'labels'} or tuple(labels) != LABELS
                or vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.dtype.kind != 'f'
                or faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in 'iu'
                or owners.shape != (len(faces),) or owners.dtype.kind not in 'iu'
                or not np.isfinite(vertices).all() or not len(faces) or faces.min() < 0 or faces.max() >= len(vertices)
                or not np.array_equal(np.unique(owners), np.arange(len(LABELS)))):
            raise RuntimeError(f'{path.name}: invalid CFD geometry schema')
    verify_mesh(trimesh.Trimesh(vertices=vertices, faces=faces, process=False), path.name, len(LABELS))
    meshes = []
    for index, label in enumerate(LABELS):
        indices, local_faces = np.unique(faces[owners == index], return_inverse=True)
        mesh = trimesh.Trimesh(vertices=vertices[indices], faces=local_faces.reshape(-1, 3), process=False)
        verify_mesh(mesh, f'{path.name}:{label}')
        meshes.append(mesh)
    return meshes


def mesh_record(mesh):
    return {'bounds_min_max_xyz_mm': mesh.bounds.tolist(), 'volume_mm3': mesh.volume, 'surface_area_mm2': mesh.area,
            'vertices': len(mesh.vertices), 'triangles': len(mesh.faces), 'closed_positive_shells': mesh.body_count}


def main():
    print('Reading and checking the original chassis STEP', flush=True)
    baseline_path = DIRECTORY / f'{STEM}.step'
    baseline = load_step(baseline_path)
    baseline_interfaces = verify_interfaces(baseline)
    print('Rebuilding the four placed legacy references', flush=True)
    source = read_json(DIRECTORY / f'{STEM}.gform')
    references, assembly = reference_parts()
    baseline_cad = cad_metrics(baseline)
    print('Rebuilding the native nose blend and eight tapered shoulder cuts', flush=True)
    document = candidate_document(source)
    faired, stages = build_candidate(native_document(document.to_data()), baseline_cad['volume_mm3'], len(source['features']))
    print('Checking candidate motor, battery, and bridge interfaces', flush=True)
    faired_cad = cad_metrics(faired)
    faired_interfaces = verify_interfaces(faired)
    baseline_sections = bridge_sections(baseline, False)
    faired_sections = bridge_sections(faired, True)
    if (not np.allclose(box(baseline), box(faired), atol=1e-5, rtol=0)
            or any(value != faired_interfaces[key] for key, value in baseline_interfaces.items()
                   if key != 'nose_through_bores')):
        raise RuntimeError('Candidate changed the chassis bounding box or a protected interface')
    print('Checking assembly clearances and tessellating both cases', flush=True)
    baseline_clearances = assembly_clearances([baseline, *references])
    faired_clearances = assembly_clearances([faired, *references])
    print('Tessellating the legacy surfaces and both chassis variants', flush=True)
    reference_meshes = [tessellate(body, label) for body, label in zip(references, LABELS[1:], strict=True)]
    pairs = {'baseline': [tessellate(baseline, 'baseline'), *reference_meshes],
             'faired': [tessellate(faired, 'faired'), *reference_meshes]}

    OUTPUT.mkdir(parents=True, exist_ok=True)
    print('Writing and checking candidate STEP, editable assembly, and NPZ assets', flush=True)
    step_path = OUTPUT / f'{CANDIDATE}.step'
    export_step(step_path, faired)
    roundtrip, bounds_error, volume_error = verify_step(step_path, faired)
    if verify_interfaces(roundtrip) != faired_interfaces:
        raise RuntimeError('STEP roundtrip changed a candidate interface')
    save_json(OUTPUT / f'{CANDIDATE}.gform', document.to_data())
    save_json(OUTPUT / f'{CANDIDATE}.gasm', assembly)
    for part in read_json(OUTPUT / f'{CANDIDATE}.gasm')['parts']:
        if not (OUTPUT / part['file']).is_file():
            raise RuntimeError(f'Broken candidate GASM reference: {part["file"]}')

    for variant, meshes in pairs.items():
        path = OUTPUT / f'{variant}.npz'
        save_mesh(path, meshes)
        pairs[variant] = verify_npz(path)
    for first, second in zip(pairs['baseline'][1:], pairs['faired'][1:], strict=True):
        if not np.array_equal(first.vertices, second.vertices) or not np.array_equal(first.faces, second.faces):
            raise RuntimeError('The lifting-surface meshes must match exactly between variants')

    variants = {}
    for name, cad, clearances, interfaces, sections in (
            ('baseline', baseline_cad, baseline_clearances, baseline_interfaces, baseline_sections),
            ('faired', faired_cad, faired_clearances, faired_interfaces, faired_sections)):
        variants[name] = {'npz': f'{name}.npz', 'frame_cad': {**cad, 'solid_count': 1, 'closed_shell_count': 1,
                                                            'pa12_mass_g': cad['volume_mm3'] * 0.00101},
                          'assembly_mesh': mesh_record(trimesh.util.concatenate(pairs[name])),
                          'parts': {label: mesh_record(mesh) for label, mesh in zip(LABELS, pairs[name], strict=True)},
                          'cad_pair_clearances': clearances, 'verified_interfaces': interfaces,
                          'bridge_section_checks': sections}
    reference_cad = [cad_metrics(body) for body in references]
    relative = {key: faired_cad[key] / baseline_cad[key] - 1
                for key in ('volume_mm3', 'surface_area_mm2', 'volume_to_surface_mm')}
    for variant in variants.values():
        volume, area = (variant['frame_cad'][key] + sum(part[key] for part in reference_cad)
                        for key in ('volume_mm3', 'surface_area_mm2'))
        variant['assembly_cad'] = {'volume_mm3': volume, 'surface_area_mm2': area, 'volume_to_surface_mm': volume / area}
    assembly_relative = {key: variants['faired']['assembly_cad'][key] / variants['baseline']['assembly_cad'][key] - 1
                         for key in variants['baseline']['assembly_cad']}
    record = {'units': 'mm', 'assembly_axes': {'x': 'aft', 'y': 'span', 'z': 'up'},
              'scope': 'Stationary, solid chassis and four lifting-surface references. No rotating geometry or CFD solve.',
              'candidate_status': 'Aerodynamic design candidate; strength, stiffness and flight suitability not verified.',
              'npz_schema': {'vertices_mm': 'float64[N,3]', 'faces': 'int32[M,3], zero-based oriented triangles',
                             'face_part': 'int8[M], indices into labels in the written order', 'labels': list(LABELS),
                             'topology': 'Five individually closed shells, not boolean-fused or welded across part IDs. '
                                         'Use face_part to extract any member; union occupied cells for the full assembly.'},
              'tessellation': {'linear_deflection_mm': LINEAR_DEFLECTION, 'angular_deflection_rad': ANGULAR_DEFLECTION,
                               'weld_coordinate_decimals_mm': WELD_DECIMALS, 'reference_meshes_match_exactly': True},
              'baseline_step_source': f'../../one_piece/{STEM}.step',
              'faired_files': {suffix: f'{CANDIDATE}.{suffix}' for suffix in ('gform', 'gasm', 'step')},
              'design_changes': {'bridge': {'stations_x_mm': list(ROTOR_X), 'both_sides': True,
                                            'absolute_span_section_stations_mm': list(BRIDGE_SPANS),
                                            'full_round_shoulder_absolute_span_mm': list(BRIDGE_SPANS[1:-1]),
                                            'untouched_span_at_or_below_and_at_or_above_mm': [BRIDGE_SPANS[0], BRIDGE_SPANS[-1]],
                                            'baseline_x_offsets_mm': [-3.5, 5.5], 'full_candidate_x_offsets_mm': [-2.6, 3.6],
                                            'baseline_and_candidate_mid_chord_depth_mm': BRIDGE_Z[1] - BRIDGE_Z[0],
                                            'cut_profile_edges': [{'edge': edge[0], 'planform_trim_mm': edge[3],
                                                                   'shoulder_radius_mm': edge[4]} for edge in BRIDGE_EDGES],
                                            'transitions': 'Ruled sections; end tools clear the original side walls by 0.35 mm.'},
                                 'nose': {'transition_vertex_xz_mm': list(NOSE_PROFILE[3]), 'span_width_mm': 14,
                                          'previous_radius_mm': NOSE_RADII[3], 'candidate_radius_mm': NOSE_BLEND_RADIUS,
                                          'feature_order': 'Local concave blend upstream of the original shaft and pilot bores.'},
                                 'volume_by_changed_feature': stages},
              'cad_constraints': {'unchanged_lift_bores': 16, 'open_nose_shaft_and_pilot_bores': 5,
                                  'unchanged_lift_pads_tray_support_tail_patch_and_battery_clearance': True,
                                  'unchanged_outer_frame_envelope': True,
                                  'positive_interference_tolerance_mm3': 1e-4,
                                  'step_readback_bounds_error_mm': bounds_error, 'step_readback_volume_error_mm3': volume_error,
                                  'step_readback_interfaces_match': True, 'faired_native_features': len(document.features),
                                  'pa12_density_g_cm3': 1.01},
              'reference_cad': dict(zip(LABELS[1:], reference_cad, strict=True)),
              'frame_faired_fractional_change_from_baseline': relative,
              'assembly_faired_fractional_change_from_baseline': assembly_relative, 'variants': variants}
    save_json(OUTPUT / 'geometry.json', record)
    for name, variant in variants.items():
        print(f'{name}: {variant["assembly_mesh"]["triangles"]:,} triangles, '
              f'{variant["frame_cad"]["pa12_mass_g"]:.3f} g PA12 chassis', flush=True)


if __name__ == '__main__':
    main()
