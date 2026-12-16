"""Cloudwing 288 whole-frame landing geometry and mount-based mass transfers."""

from dataclasses import replace
import hashlib
from itertools import product
import json
from time import perf_counter

import numpy as np
from scipy.spatial import ConvexHull

from analysis_job import CLOUDWING_REINFORCED_ASSEMBLY, CLOUDWING_WIDE_STANCE_ASSEMBLY
from carrera_case import CONTROL_PARTS, LIFT_SEAT_Z_MM
from carrera_landing import FOOT_NAMES, STATIC_G, Model, nested_dof_order, patch_summary
from landing_fea import mesh_patch
from landing_mesh import voxel_mesh
from one_piece_fea import (DENSITY, GRAVITY, Footprint, Mesh, circle, exterior_faces, locate_patch, log,
                           patch_from_triangles, prepare_elasticity, rectangle)


BASE_MM = 1.375
MAX_TETS = 410_000
TET_LIMITS = dict.fromkeys((CLOUDWING_REINFORCED_ASSEMBLY, CLOUDWING_WIDE_STANCE_ASSEMBLY), 450_000)
SOLE_Z_MM = -26.
SOLE_HALF_TRACK_MM = 35.
SOLE_X_GRID_OFFSET_MM = .561625
REFINEMENT_OFFSETS_MM = np.array(((-5., -31., -8.5), (14.5, -19., 6.1)))
ROOT_ZONE_OFFSETS_MM = np.array(((-4., -30.5, -7.), (14., -19.5, 5.)))
CONTROL_NAMES = CONTROL_PARTS[1:]
SERVO_NAMES = tuple(f'{name}_servo' for name in CONTROL_NAMES)
ADJUSTABLE = ('battery', 'flight_electronics')
STATIC_LIMITATIONS = (
    'Small-strain isotropic linear 3g inertial load on the whole printed frame with XYZ translations fixed only on '
    'the front-left sole. The clamp can carry a couple and is not a frictionless ground-contact boundary. '
    'Both grids share the stair-step background and soles; only the upper front-left blade and its junction are '
    'refined. Peaks are screening values; no global mesh convergence, material allowable, or print validation is implied. '
    'Moving controls and equipment are rigid mass transfers to the frame, not modeled solids or mount stiffnesses.'
)
IMPACT_LIMITATIONS = (
    'Only the four fixed-frame sole patches can contact the floor. Ground onset within each patch is nodal on the '
    'stair-step grid; stiffness, time step and Ritz order are varied on the same fine junction mesh, not across meshes. '
    'Moving controls and equipment are transferred to mounts; eccentric component inertia, hardware compliance, '
    'finite rigid-body rotation and rebound damping are not modeled.'
)


def read_control_check(design, source):
    data = (design / 'control_check.json').read_bytes()
    if hashlib.sha256(data).hexdigest() != source['verified_input_sha256'].get('control_check.json'):
        raise ValueError('Cloudwing control_check.json changed after verifying the selected assembly.')
    return json.loads(data)


def component_inputs(source):
    components = {}
    for row in source['loaded_components']:
        mass = float(row['mass_g'])
        center = np.asarray(row['center_mm'], dtype=float)
        name = row['name']
        if name in components or not np.isfinite(mass) or mass <= 0 or center.shape != (3,) or not np.isfinite(center).all():
            raise ValueError(f'Invalid Cloudwing mass record for {name}.')
        components[name] = mass, center
    required = {'frame', *CONTROL_NAMES, *FOOT_NAMES, *SERVO_NAMES, *ADJUSTABLE, 'pins_and_links', 'tail_motor'}
    if components.keys() != required:
        raise ValueError('Cloudwing mass records do not match the supported frame, motors, controls and equipment mounts.')
    return components


def split_at_center(points, patches, center, direction):
    locations = np.asarray([patch.mean(points) @ direction for patch in patches])
    length = locations[1] - locations[0]
    if length <= BASE_MM:
        raise ValueError('Expected two distinct Cloudwing equipment supports.')
    last = float(np.clip((center @ direction - locations[0]) / length, 0., 1.))
    return 1. - last, last


def sole_patches(part, mesh, surface, stations, half_track):
    exact_mesh = Mesh(part.vertices, None)
    exact = part.faces, part.triangles, part.face_normals
    feet = []
    for name, (station, span) in zip(FOOT_NAMES, product(stations, (-half_track, half_track)), strict=True):
        spec = Footprint(name, rectangle(station, span, 8., 7.), SOLE_Z_MM, .016, -1, 30., .04)
        reference = locate_patch(exact_mesh, exact, spec)
        polygon = exact_mesh.points[reference.nodes, :2]
        patch = mesh_patch(mesh, surface, replace(spec, polygon=polygon[ConvexHull(polygon).vertices]), part, BASE_MM)
        patch.details['area_definition'] = 'Sole exterior projected and clipped to the verified STL sole outline'
        if (patch.details['relative_area_error'] > .15
                or not np.allclose(mesh.points[patch.nodes, 2], SOLE_Z_MM, atol=1e-8)):
            raise ValueError(f'{name}: the ground-plane mesh does not resolve the verified sole patch.')
        feet.append(patch)
    return tuple(feet)


def battery_supports(part, mesh, surface, control, center):
    spans = control['nose']['battery_case_xyz_mm'][1] / 2 + 4.7
    slots = sorted((float(station), float(side), key) for key in control['keepout_intersection_mm3']
                   if key.startswith('strap_') for _, station, side in [key.split('_')])
    if (len(slots) != 4 or [side for _, side, _ in slots] != [-1., 1., -1., 1.]
            or slots[0][0] != slots[1][0] or slots[2][0] != slots[3][0] or slots[2][0] - slots[0][0] < 10.):
        raise ValueError('Expected two Cloudwing battery strap stations, with a bearing on each side.')
    patches = tuple(mesh_patch(mesh, surface, Footprint(key, rectangle(station, side * spans, 2.45, 4.),
                                                      -6.33, .03, 1, 5., .04), part, BASE_MM)
                    for station, side, key in slots)
    negative, positive = (split_at_center(mesh.points, patches[index::2], center, (1., 0., 0.)) for index in (0, 1))
    shares = .5 * np.asarray((negative, positive)).T.ravel()
    return tuple(zip(patches, shares, strict=True))


def hinge_patches(part, mesh, surface, hinges):
    exact_mesh = Mesh(part.vertices, None)
    exact_centers = part.triangles_center
    triangles, vertices, _ = surface
    centroids = vertices.mean(axis=1)
    bearings = {}
    for key in CONTROL_NAMES:
        ends = np.asarray(hinges[key]['hinge_axis_xyz_mm'])
        direction = (ends[1] - ends[0]) / np.linalg.norm(ends[1] - ends[0])
        pads = []
        for index, center in enumerate(ends + np.array([[1.65], [-1.65]]) * direction, 1):
            name = f'{key}_hinge_bearing_{index}'
            mask = np.linalg.norm(centroids - center, axis=1) <= 3.75
            exact_mask = np.linalg.norm(exact_centers - center, axis=1) <= 3.75
            if mask.sum() < 3 or exact_mask.sum() < 3:
                raise ValueError(f'{name}: no resolved frame surface near the verified hinge axis.')
            patch = patch_from_triangles(mesh, name, triangles[mask])
            reference = patch_from_triangles(exact_mesh, name, part.faces[exact_mask])
            actual_center, reference_center = patch.mean(mesh.points), reference.mean(part.vertices)
            shift = float(np.linalg.norm(actual_center - reference_center))
            area, exact_area = patch.details['area_mm2'], reference.details['area_mm2']
            if shift > BASE_MM or area < 3. or exact_area < 3.:
                raise ValueError(f'{name}: the mesh does not resolve the hinge-bearing neighborhood.')
            patch.details.update(reference_area_mm2=exact_area, relative_area_error=abs(area / exact_area - 1.),
                                 centroid_shift_mm=shift, centroid_mm=actual_center.tolist(), triangle_count=int(mask.sum()),
                                 nominal_z_mm=float(center[2]), target_center_model_mm=center.tolist(),
                                 area_definition='Exterior face weighting within a 3.75 mm bearing neighborhood; not pin contact area')
            pads.append(patch)
        bearings[key] = tuple(pads), direction
    return bearings


def load_patches(part, mesh, surface, control, components):
    transfers = {}
    for name in FOOT_NAMES:
        _, (station, span, _) = components[name]
        patch = mesh_patch(mesh, surface, Footprint(f'{name}_lift_motor', circle(station, span, 8.2), LIFT_SEAT_Z_MM,
                                                   .016, 1, 120., .04), part, BASE_MM)
        transfers[name] = ((patch, 1.),)
    axes = [1, 2, 0]
    _, (tail_x, tail_y, tail_z) = components['tail_motor']
    seat = Footprint('pusher_motor', circle(tail_y, tail_z, 8.3), tail_x - 5., .016, 1, 120., .04)
    pusher = mesh_patch(Mesh(mesh.points[:, axes], mesh.tets),
                        (surface[0], surface[1][:, :, axes], surface[2][:, axes]), seat, part, BASE_MM, axes)
    transfers['tail_motor'] = ((pusher, 1.),)

    transfers['battery'] = battery_supports(part, mesh, surface, control, components['battery'][1])
    _, (equipment_x, equipment_y, _) = components['flight_electronics']
    electronics = mesh_patch(mesh, surface, Footprint('electronics_bay_roof', rectangle(equipment_x, equipment_y, 9., 6.),
                                                     3.45, .03, -1, 100., .04), part, BASE_MM)
    transfers['flight_electronics'] = ((electronics, 1.),)
    electronics.details['area_definition'] = 'Selected underside of the electronics bay roof, assumed bonded'
    equipment = (electronics, *(patch for patch, _ in transfers['battery']))

    bearings = hinge_patches(part, mesh, surface, control['surface_hinges'])
    links = []
    for key, servo_name in zip(CONTROL_NAMES, SERVO_NAMES, strict=True):
        servo = control['servo_seats'][key]
        sign = {'top': 1, 'bottom': -1}[servo['installation']]
        seats = tuple(mesh_patch(mesh, surface, Footprint(f'{servo_name}_seat_{index}', circle(station, span, 2.7),
                                                         height, .03, sign, 9., .04), part, BASE_MM)
                      for index, (station, span, height) in enumerate(servo['seat_pilot_xyz_mm'], 1))
        transfers[servo_name] = tuple(zip(seats, (.5, .5), strict=True))
        pads, direction = bearings[key]
        shares = split_at_center(mesh.points, pads, components[key][1], direction)
        transfers[key] = tuple(zip(pads, shares, strict=True))
        links.extend((patch, fraction / (2 * len(CONTROL_NAMES)))
                     for patch, fraction in (*transfers[servo_name], *transfers[key]))
    transfers['pins_and_links'] = tuple(links)
    patches = {}
    for key, mounts in transfers.items():
        if key == 'pins_and_links':
            continue
        for patch, _ in mounts:
            summary = patch_summary(patch, 'x' if key == 'tail_motor' else 'z')
            if 'target_center_model_mm' in patch.details:
                summary.update(normal_axis=None, nominal_plane_coordinate_mm=None,
                               target_center_model_mm=patch.details['target_center_model_mm'])
            patches[patch.name] = summary
    return transfers, equipment, patches


def mass_budget(components, mass_kg):
    fixed_g = sum(mass for key, (mass, _) in components.items() if key not in ADJUSTABLE)
    nominal_adjustable_g = sum(components[key][0] for key in ADJUSTABLE)
    scale = (1000 * mass_kg - fixed_g) / nominal_adjustable_g
    if scale <= 0.:
        raise ValueError(f'Cloudwing takeoff mass must exceed {fixed_g:.3f} g for the print, motors, servos and links.')
    return fixed_g, scale


def distribute_mass(mesh, volumes, components, transfers, mass_kg, budget):
    frame_g = components['frame'][0]
    fixed_g, scale = budget
    element_kg = volumes * (frame_g / (1000 * volumes.sum()))
    node_kg = np.bincount(mesh.tets.ravel(), weights=np.repeat(element_kg / 4., 4), minlength=len(mesh.points))
    mapped = {'frame': (frame_g, np.average(mesh.points, axis=0, weights=node_kg), {})}
    for key, (mass, _) in components.items():
        if key == 'frame':
            continue
        mass *= scale if key in ADJUSTABLE else 1.
        shares = transfers[key]
        fractions = np.asarray([fraction for _, fraction in shares])
        if np.any(fractions < 0) or not np.isclose(fractions.sum(), 1.):
            raise ValueError(f'{key}: invalid Cloudwing mount-mass fractions.')
        centers = []
        for patch, fraction in shares:
            node_kg[patch.nodes] += (mass * fraction / 1000) * patch.weights_mm2 / patch.details['area_mm2']
            centers.append(patch.mean(mesh.points))
        mapped[key] = (mass, np.average(centers, axis=0, weights=fractions),
                       {patch.name: float(fraction * mass) for patch, fraction in shares})
    if node_kg.min() <= 0 or not np.isclose(node_kg.sum(), mass_kg, rtol=0., atol=1e-10):
        raise ValueError('Cloudwing nodal mass does not balance to the requested takeoff mass.')
    entries = {key: {'mass_g': mass, 'design_reference_mass_g': components[key][0],
                     'design_reference_center_model_mm': components[key][1].tolist(),
                     'centroid_model_mm': center.tolist(), 'mount_mass_g': mounts,
                     'static_3g_force_model_N': [0., 0., -mass / 1000 * STATIC_G * GRAVITY]}
               for key, (mass, center, mounts) in mapped.items()}
    cg = np.average(mesh.points, axis=0, weights=node_kg)
    reference_cg = np.average([center for _, center in components.values()], axis=0,
                              weights=[mapped[key][0] for key in components])
    unscaled_g = volumes.sum() * DENSITY / 1000
    return node_kg, {'printed_structure_mass_g': frame_g, 'printed_control_mass_g': sum(mapped[key][0] for key in CONTROL_NAMES),
                     'motor_mass_g': sum(mapped[key][0] for key in (*FOOT_NAMES, 'tail_motor')),
                     'equipment_mass_g': sum(mapped[key][0] for key in (*ADJUSTABLE, *SERVO_NAMES, 'pins_and_links')),
                     'fixed_mass_g': fixed_g, 'adjustable_battery_electronics_scale': scale,
                     'unscaled_FEA_volume_mass_g': unscaled_g, 'FEA_mass_scale': frame_g / unscaled_g,
                     'total_nodal_mass_g': 1000 * float(node_kg.sum()), 'aircraft_cg_model_mm': cg.tolist(),
                     'component_reference_cg_model_mm': reference_cg.tolist(), 'mount_transfer_cg_shift_mm': (cg - reference_cg).tolist(),
                     'method': 'STL frame mass distributed by tet volume. Verified component masses transferred to lift and '
                               'pusher seats, two servo pilots per servo, paired hinge-bearing neighborhoods with axial '
                               'moment matched, lower strap-slot bearing faces, and the electronics-bay roof. Pins and links '
                               'are split between the five servo/hinge pairs. Requested mass adjusts only battery and electronics '
                               'in their recorded ratio; transfers do not preserve component offsets and inertia.',
                     'components': entries}


def prepare(part, source, divisions, mass_kg, *, control, components):
    started = perf_counter()
    flight_geometry = control['flight_geometry']
    stations = np.asarray(flight_geometry['foot_centers_x_mm'], dtype=float)
    if stations.shape != (2,) or not np.isfinite(stations).all() or stations[1] - stations[0] < 20.:
        raise ValueError('Expected distinct Cloudwing front and rear sole stations.')
    half_track = float(flight_geometry.get('foot_half_track_mm', SOLE_HALF_TRACK_MM))
    if not SOLE_HALF_TRACK_MM <= half_track <= 50.:
        raise ValueError('Invalid Cloudwing sole track.')
    budget = mass_budget(components, mass_kg)
    spread = (half_track - SOLE_HALF_TRACK_MM) / 2.
    anchor = np.array((stations[0], -spread, 0.))
    refinement_box = REFINEMENT_OFFSETS_MM + anchor
    refinement_box[:, 1] += (-.4 * spread, .3 * spread)
    limit = TET_LIMITS.get(source.get('landing_assembly'), MAX_TETS)
    log(f'Cloudwing 288: {BASE_MM:g} mm background; {BASE_MM / divisions:.3f} mm left-front junction')
    mesh, info = voxel_mesh(part, BASE_MM, limit, refine_divisions=divisions,
                           align_x_mm=stations[0] + SOLE_X_GRID_OFFSET_MM,
                            refinement_box=refinement_box, align_z_mm=SOLE_Z_MM)
    volume_error = abs(info['grid_volume_mm3'] / source['stl_volume_mm3'] - 1.)
    if volume_error > .03:
        raise ValueError(f'Cloudwing mesh differs from the verified STL volume by {volume_error:.2%}.')
    surface = exterior_faces(mesh)
    feet = sole_patches(part, mesh, surface, stations, half_track)
    transfers, equipment, patches = load_patches(part, mesh, surface, control, components)
    del surface
    patches.update({foot.name: patch_summary(foot, 'z') for foot in feet})
    log(f'Assembling {len(mesh.tets):,} face-connected tetrahedra')
    system = prepare_elasticity(mesh)
    _, volumes, quality, _, _ = system
    node_kg, distribution = distribute_mass(mesh, volumes, components, transfers, mass_kg, budget)
    centers = mesh.points[mesh.tets].mean(axis=1)
    root_box = ROOT_ZONE_OFFSETS_MM + anchor
    root = ((centers >= root_box[0]) & (centers <= root_box[1])).all(axis=1)
    if not root.any():
        raise ValueError('No Cloudwing tetrahedra in the front-left junction stress region.')
    order = nested_dof_order(mesh)
    info.update(source, nodes=len(mesh.points), tets=len(mesh.tets), base_spacing_mm=BASE_MM,
                relative_volume_error=volume_error, integrated_tet_volume_mm3=float(volumes.sum()),
                minimum_mean_ratio=float(quality.min()), junction_tets=int(root.sum()),
                junction_volume_mm3=float(volumes[root].sum()), root_zone_mm=root_box.tolist(),
                front_left_support_area_mm2=feet[0].details['area_mm2'], patches=patches,
                mass_distribution=distribution, mesh_and_assembly_seconds=perf_counter() - started)
    log(f'  Frame {distribution["printed_structure_mass_g"]:.3f} g / loaded {1000 * mass_kg:.3f} g; '
        f'grid volume error {volume_error:.2%}')
    return Model(mesh, info, system, feet, equipment, node_kg, centers, root, order)
