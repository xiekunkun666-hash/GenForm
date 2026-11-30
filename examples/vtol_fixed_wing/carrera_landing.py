"""Single-sole 3g static and first-touch drop simulations of verified Carrera and Cloudwing PA12 STLs."""

import argparse
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path
from time import perf_counter

import numpy as np
from scipy import sparse

from carrera_case import DESIGN, LIFT_SEAT_Z_MM, MASS_G, lift_centers, load_print_mesh
from landing_drop import save_json
from landing_fea import LIFT_MOTOR_KG, TAIL_MOTOR_KG, mesh_patch, verify_and_measure
from landing_mesh import HEX_OFFSETS, HEX_TETS, sample_refined_cells, transition_tets, voxel_mesh
from one_piece_fea import (DENSITY, EDGES, GRAVITY, POISSON, YOUNG, Elasticity, Footprint, Mesh, Patch,
                           circle, clip_triangle, exterior_faces, fixed_xyz, log, prepare_elasticity, rectangle)


BASE_MM = 1.3
DIVISIONS = (2, 3)
MAX_TETS = 375_000
REFINEMENT_BOX_MM = np.array(((-22.4, -35.8, -15.), (-11.5, -22.8, 5.4)))
ROOT_ZONE_MM = np.array(((-22.4, -35., -8.), (-11.5, -22.8, 5.4)))
SOLE_STATIONS_MM = (-17., 52.)
SOLE_SPANS_MM = (-37., 37.)
CROSSBARS = (('equipment_front_crossbar', -11.), ('equipment_rear_crossbar', 35.))
CROSSBAR_Z_MM = -2.48
STATIC_G = 3.
SCREENING_LIMIT = .15
FOOT_NAMES = ('front_left', 'front_right', 'rear_left', 'rear_right')


@dataclass
class Model:
    mesh: Mesh
    info: dict
    system: tuple
    feet: tuple[Patch, ...]
    equipment: tuple[Patch, ...]
    node_kg: np.ndarray
    centers: np.ndarray
    root: np.ndarray
    order: np.ndarray


def nested_dof_order(mesh):
    """Reduce factor fill with spatial separators on the mesh-node graph."""
    try:
        from cvxopt import amd, matrix, spmatrix
    except ImportError as error:
        raise RuntimeError('The Carrera solver requires cvxopt with CHOLMOD.') from error

    first, last = mesh.tets[:, EDGES].reshape(-1, 2).T
    node_count = len(mesh.points)
    adjacency = sparse.coo_matrix((np.ones(len(first), dtype=np.int8), (first, last)),
                                  shape=(node_count, node_count)).tocsr()
    adjacency = adjacency + adjacency.T

    def order_block(group):
        if len(group) < 4:
            return group
        block = sparse.tril(adjacency[group][:, group], format='coo')
        graph = spmatrix(1., matrix(block.row.astype(np.int64), tc='i'),
                         matrix(block.col.astype(np.int64), tc='i'), size=block.shape)
        return group[np.asarray(amd.order(graph)).ravel()]

    def split(group):
        best = None
        if len(group) > 200:
            for coord in mesh.points[group].T:
                for cut in np.unique(np.quantile(coord, (.35, .5, .65))):
                    side = coord < cut
                    if not .25 * len(group) <= side.sum() <= .75 * len(group):
                        continue
                    left, right = group[side], group[~side]
                    pairs = adjacency[left][:, right].tocoo()
                    left_cut, right_cut = np.unique(pairs.row), np.unique(pairs.col)
                    cost = min(len(left_cut), len(right_cut)) + .02 * abs(len(left) - len(right))
                    if best is None or cost < best[0]:
                        best = cost, left, right, left_cut, right_cut
        if best is None:
            return [order_block(group)]
        _, left, right, left_cut, right_cut = best
        if len(left_cut) <= len(right_cut):
            separator, left = left[left_cut], np.delete(left, left_cut)
        else:
            separator, right = right[right_cut], np.delete(right, right_cut)
        return split(left) + split(right) + [order_block(separator)]

    nodes = np.concatenate(split(np.arange(node_count)))
    if not np.array_equal(np.sort(nodes), np.arange(node_count)):
        raise ValueError('Invalid mesh ordering for the CHOLMOD factorization.')
    return (3 * nodes[:, None] + np.arange(3)).ravel()


def ordered_cholesky(stiffness, order):
    from cvxopt import cholmod, matrix, spmatrix

    lower = sparse.tril(stiffness, format='coo')
    lower.eliminate_zeros()
    system = spmatrix(matrix(lower.data), matrix(lower.row.astype(np.int64), tc='i'),
                      matrix(lower.col.astype(np.int64), tc='i'), size=lower.shape)
    del lower
    options = dict(cholmod.options)
    try:
        cholmod.options.update(nmethods=1, supernodal=2)
        factor = cholmod.symbolic(system, p=matrix(order, tc='i'), uplo='L')
        cholmod.numeric(system, factor)
    except ArithmeticError as error:
        raise ValueError('CHOLMOD could not factor the Carrera stiffness; check the mesh and constraints.') from error
    finally:
        cholmod.options.clear()
        cholmod.options.update(options)

    def solve(rhs):
        result = matrix(rhs)
        cholmod.solve(factor, result)
        array = np.asarray(result)
        return array.ravel() if np.ndim(rhs) == 1 else array

    return solve


class CarreraElasticity(Elasticity):
    def __init__(self, model, nodes):
        self.mesh = model.mesh
        self.fixed = np.unique(fixed_xyz(nodes))
        self.free = np.setdiff1d(np.arange(len(model.order)), self.fixed)
        points = self.mesh.points[nodes]
        if len(points) < 3 or not len(self.free) or np.linalg.matrix_rank(points - points.mean(axis=0)) < 2:
            raise ValueError('The left-front sole clamp does not restrain rigid motion.')
        self.gradients, self.volumes, self.quality, self.constitutive, self.stiffness = model.system
        compact = np.full(len(model.order), -1, dtype=int)
        compact[self.free] = np.arange(len(self.free))
        reduced_order = compact[model.order]
        self.method = 'CHOLMOD sparse Cholesky with spatial nested dissection'
        log(f'  {len(self.free):,} free DOFs; {self.method}')
        self.direct = ordered_cholesky(self.stiffness[self.free][:, self.free], reduced_order[reduced_order >= 0])


def mesh_junction(part, divisions):
    background, info = voxel_mesh(part, BASE_MM, MAX_TETS)
    origin = np.asarray(info['grid_origin_mm'])
    centers = background.points[background.tets].mean(axis=1)
    cells = np.unique(np.floor((centers - origin) / BASE_MM).astype(int), axis=0)
    if len(cells) != info['voxel_count']:
        raise ValueError('Could not recover the checked background voxels.')
    del background, centers
    lower = np.floor((REFINEMENT_BOX_MM[0] - origin) / BASE_MM).astype(int)
    upper = np.ceil((REFINEMENT_BOX_MM[1] - origin) / BASE_MM).astype(int)
    inside = ((cells >= lower) & (cells < upper)).all(axis=1)
    transition = ~inside & ((cells >= lower - 1) & (cells <= upper)).all(axis=1)
    fine = np.argwhere(sample_refined_cells(part, origin + BASE_MM * lower, BASE_MM / divisions,
                                           tuple((upper - lower) * divisions)))
    if not len(fine):
        raise ValueError('No material in the Carrera junction refinement region.')
    regular = cells[~(inside | transition)]
    shared_step = 2 * divisions
    blocks = [(regular[:, None, :] + HEX_OFFSETS)[:, HEX_TETS].reshape(-1, 4, 3) * shared_step,
              ((fine[:, None, :] + HEX_OFFSETS)[:, HEX_TETS].reshape(-1, 4, 3) + lower * divisions) * 2]
    if transition.any():
        blocks.append(np.asarray([tet for cell in cells[transition] for tet in transition_tets(cell, lower, upper, divisions)]))
    if sum(map(len, blocks)) > MAX_TETS:
        raise ValueError(f'Carrera grid exceeds the {MAX_TETS:,} tetrahedron memory budget.')
    lattice = np.concatenate(blocks)
    node_shape = tuple(lattice.max(axis=(0, 1)) + 1)
    keys = np.ravel_multi_index(tuple(lattice.transpose(2, 0, 1)), node_shape)
    unique, inverse = np.unique(keys, return_inverse=True)
    points = origin + BASE_MM / shared_step * np.column_stack(np.unravel_index(unique, node_shape))
    tets = inverse.reshape(keys.shape).astype(np.int32)
    grid_volume = BASE_MM ** 3 * (np.count_nonzero(~inside) + len(fine) / divisions ** 3)
    info.update(method='Center-sampled STL; conforming local block refinement around the upper left-front leg',
                refine_divisions=divisions, local_spacing_mm=BASE_MM / divisions, grid_volume_mm3=float(grid_volume),
                fine_voxels=len(fine), transition_voxels=int(transition.sum()),
                refinement_box_mm=(origin + BASE_MM * np.stack((lower, upper))).tolist())
    return Mesh(points, tets), info


def crossbar_patch(mesh, surface, name, station, padding):
    triangles, vertices, normals = surface
    polygon = rectangle(station, 0., 5., 8.)
    lower, upper = polygon.min(axis=0), polygon.max(axis=0)
    heights = vertices[:, :, 2]
    half_band = .7 + padding
    candidates = ((normals[:, 2] > 1e-6) & (heights.min(axis=1) >= CROSSBAR_Z_MM - half_band)
                  & (heights.max(axis=1) <= CROSSBAR_Z_MM + half_band)
                  & (vertices[:, :, :2].max(axis=1) >= lower).all(axis=1)
                  & (vertices[:, :, :2].min(axis=1) <= upper).all(axis=1))
    entries = []
    for index in np.flatnonzero(candidates):
        weights, _ = clip_triangle(vertices[index], polygon)
        projected = weights * normals[index, 2]
        if projected.sum() > 1e-5:
            entries.append((triangles[index], projected))
    if not entries:
        raise ValueError(f'{name}: missing upper crossbar bearing surface.')
    facets, integrals = zip(*entries, strict=True)
    nodes, mapping = np.unique(np.concatenate(facets), return_inverse=True)
    weights = np.bincount(mapping, weights=np.concatenate(integrals))
    area = float(weights.sum())
    if not 136. <= area <= 160.01 or len(nodes) < 4:
        raise ValueError(f'{name}: expected a near-continuous 160 mm² projected bearing patch, got {area:.2f} mm².')
    return Patch(name, nodes, weights, {'area_mm2': area, 'node_count': len(nodes), 'triangle_count': len(facets),
                                       'centroid_mm': np.average(mesh.points[nodes], axis=0, weights=weights).tolist(),
                                       'area_definition': 'XY projection of the upper crossbar bearing surface',
                                       'xy_footprint_bounds_mm': [lower.tolist(), upper.tolist()],
                                       'nominal_z_mm': CROSSBAR_Z_MM})


def patch_summary(patch, axis):
    order = (2, 0, 1) if axis == 'x' else (0, 1, 2)
    return {'area_mm2': patch.details['area_mm2'], 'reference_stl_area_mm2': patch.details['reference_area_mm2'],
            'relative_area_error': patch.details['relative_area_error'], 'facets': patch.details['triangle_count'],
            'nodes': len(patch.nodes), 'centroid_model_mm': [patch.details['centroid_mm'][index] for index in order],
            'centroid_shift_mm': patch.details['centroid_shift_mm'], 'normal_axis': axis,
            'nominal_plane_coordinate_mm': patch.details['nominal_z_mm'],
            'mesh_plane_coordinate_mm': patch.details.get('selected_seed_z_mm'),
            'area_definition': patch.details.get('area_definition', 'planar interface area')}


def load_patches(part, mesh, surface, rotor_centers):
    feet_specs = (Footprint(name, rectangle(station, span, 6., 5.5), -26., .015, -1, 55., .04)
                  for name, (station, span) in zip(FOOT_NAMES, ((station, span) for station in SOLE_STATIONS_MM
                                                                for span in SOLE_SPANS_MM), strict=True))
    feet = tuple(mesh_patch(mesh, surface, spec, part, BASE_MM) for spec in feet_specs)
    lift_specs = (Footprint(f'{name}_lift_motor', circle(station, span, 8.25), LIFT_SEAT_Z_MM, .015, 1, 125., .04)
                  for name, (station, span, _) in zip(FOOT_NAMES, rotor_centers, strict=True))
    lift = tuple(mesh_patch(mesh, surface, spec, part, BASE_MM) for spec in lift_specs)
    axes = [1, 2, 0]
    pusher_spec = Footprint('pusher_motor', circle(0., 12.6, 8.55), 166., .015, 1, 125., .04)
    pusher = mesh_patch(Mesh(mesh.points[:, axes], mesh.tets),
                        (surface[0], surface[1][:, :, axes], surface[2][:, axes]),
                        pusher_spec, part, BASE_MM, axes)
    exact_mesh = Mesh(part.vertices, None)
    exact_surface = (part.faces, part.triangles, part.face_normals)
    equipment = []
    for name, station in CROSSBARS:
        exact = crossbar_patch(exact_mesh, exact_surface, name, station, 0.)
        patch = crossbar_patch(mesh, surface, name, station, .51 * BASE_MM)
        area, reference = patch.details['area_mm2'], exact.details['area_mm2']
        relative = abs(area / reference - 1.)
        shift = float(np.linalg.norm(np.subtract(patch.details['centroid_mm'], exact.details['centroid_mm'])))
        if relative > .15 or shift > BASE_MM:
            raise ValueError(f'{name}: voxel bearing patch shifts {shift:.3f} mm or differs in area by {relative:.1%}.')
        patch.details.update(reference_area_mm2=reference, relative_area_error=relative, centroid_shift_mm=shift)
        equipment.append(patch)
        log(f'  {name}: {area:.2f} mm² projected (STL {reference:.2f} mm²), {len(patch.nodes):,} nodes')
    return feet, lift, pusher, tuple(equipment)


def distribute_mass(mesh, volumes, frame_kg, mass_kg, lift, pusher, equipment):
    equipment_kg = mass_kg - frame_kg - len(lift) * LIFT_MOTOR_KG - TAIL_MOTOR_KG
    if equipment_kg <= 0:
        raise ValueError(f'Takeoff mass must exceed {1000 * (mass_kg - equipment_kg):.3f} g for this print and its motors.')
    nominal_frame_kg = volumes.sum() * DENSITY / 1e6
    element_kg = (frame_kg / volumes.sum()) * volumes
    node_kg = np.bincount(mesh.tets.ravel(), weights=np.repeat(element_kg / 4., 4), minlength=len(mesh.points))
    components = {'printed_frame': {'mass_g': 1000 * frame_kg,
                                    'centroid_model_mm': np.average(mesh.points, weights=node_kg, axis=0).tolist()}}
    component_masses = [(patch, LIFT_MOTOR_KG) for patch in lift]
    component_masses += [(pusher, TAIL_MOTOR_KG), *((patch, equipment_kg / len(equipment)) for patch in equipment)]
    for patch, kilograms in component_masses:
        node_kg[patch.nodes] += kilograms * patch.weights_mm2 / patch.details['area_mm2']
        components[patch.name] = {'mass_g': 1000 * kilograms, 'centroid_model_mm': patch.mean(mesh.points).tolist()}
    if node_kg.min() <= 0 or not np.isclose(node_kg.sum(), mass_kg, rtol=0., atol=1e-10):
        raise ValueError('Nodal mass does not balance to the requested takeoff mass.')
    for data in components.values():
        data['static_3g_force_model_N'] = [0., 0., -data['mass_g'] / 1000 * STATIC_G * GRAVITY]
    return node_kg, {'printed_structure_mass_g': 1000 * frame_kg, 'equipment_mass_g': 1000 * equipment_kg,
                     'unscaled_FEA_volume_mass_g': 1000 * nominal_frame_kg, 'FEA_mass_scale': frame_kg / nominal_frame_kg,
                     'total_nodal_mass_g': 1000 * float(node_kg.sum()),
                     'aircraft_cg_model_mm': np.average(mesh.points, weights=node_kg, axis=0).tolist(),
                     'method': 'Volume-lumped PA12 mass scaled to the verified STL mass; area-lumped motors and equal equipment mass on each crossbar.',
                     'components': components}


def prepare(part, geometry, divisions, mass_kg):
    started = perf_counter()
    frame_kg = geometry['stl_volume_mm3'] * DENSITY / 1e6
    rotor_centers = lift_centers(geometry)
    if mass_kg <= frame_kg + len(rotor_centers) * LIFT_MOTOR_KG + TAIL_MOTOR_KG:
        raise ValueError(f'Takeoff mass {1000 * mass_kg:g} g leaves no positive equipment mass for this print and its motors.')
    log(f'Carrera: {BASE_MM:g} mm background grid, {BASE_MM / divisions:.3f} mm left-front refinement')
    mesh, info = mesh_junction(part, divisions)
    volume_error = abs(info['grid_volume_mm3'] / geometry['stl_volume_mm3'] - 1.)
    if volume_error > .03:
        raise ValueError(f'FE grid volume differs from the verified Carrera STL by {volume_error:.2%}.')
    surface = exterior_faces(mesh)
    feet, lift, pusher, equipment = load_patches(part, mesh, surface, rotor_centers)
    del surface
    log(f'Assembling {len(mesh.tets):,} face-connected tetrahedra')
    system = prepare_elasticity(mesh)
    _, volumes, quality, _, _ = system
    if abs(volumes.sum() / info['grid_volume_mm3'] - 1.) > 1e-10:
        raise ValueError('The conforming transition tetrahedra do not match the sampled grid volume.')
    node_kg, distribution = distribute_mass(mesh, volumes, frame_kg, mass_kg, lift, pusher, equipment)
    centers = mesh.points[mesh.tets].mean(axis=1)
    centroid = np.average(centers, weights=volumes, axis=0)
    if np.linalg.norm(centroid - part.center_mass) > BASE_MM:
        raise ValueError('The refined grid centroid differs from the STL centroid by over one base cell.')
    root = ((centers >= ROOT_ZONE_MM[0]) & (centers <= ROOT_ZONE_MM[1])).all(axis=1)
    if not root.any():
        raise ValueError('No tetrahedra in the left-front landing-root stress region.')
    order = nested_dof_order(mesh)
    patches = {patch.name: patch_summary(patch, 'z') for patch in (*feet, *lift, *equipment)}
    patches[pusher.name] = patch_summary(pusher, 'x')
    info.update(geometry, nodes=len(mesh.points), tets=len(mesh.tets), base_spacing_mm=BASE_MM,
                relative_volume_error=volume_error, integrated_tet_volume_mm3=float(volumes.sum()), grid_centroid_mm=centroid.tolist(),
                minimum_mean_ratio=float(quality.min()), junction_tets=int(root.sum()),
                junction_volume_mm3=float(volumes[root].sum()), root_zone_mm=ROOT_ZONE_MM.tolist(),
                front_left_support_area_mm2=patches[FOOT_NAMES[0]]['area_mm2'], patches=patches,
                mass_distribution=distribution, mesh_and_assembly_seconds=perf_counter() - started)
    log(f'  Frame {1000 * frame_kg:.3f} g; equipment {distribution["equipment_mass_g"]:.3f} g; '
        f'grid volume error {volume_error:.2%}')
    return Model(mesh, info, system, feet, equipment, node_kg, centers, root, order)


def solve_static(model, output, *, name='Carrera'):
    started = perf_counter()
    foot = model.feet[0]
    solver = CarreraElasticity(model, foot.nodes)
    load = model.node_kg[:, None] * np.array([0., 0., -STATIC_G * GRAVITY])
    result, displacement, stress = verify_and_measure(solver, load, model.equipment[0], model.root, model.centers, [foot])
    peak_node = np.argmax(np.linalg.norm(displacement, axis=1))
    result.update(case='front_left_first_3g', solver=solver.method, mesh=model.info,
                  max_displacement_xyz_mm=model.mesh.points[peak_node].tolist(),
                  crossbar_displacements_xyz_mm={patch.name: patch.mean(displacement).tolist() for patch in model.equipment},
                  solve_seconds=perf_counter() - started)
    if 'landing_assembly' in model.info:
        result['equipment_mount_displacements_xyz_mm'] = result['crossbar_displacements_xyz_mm']
    slug = f'div{model.info["refine_divisions"]}'
    result['fields'] = f'left_front_static_{slug}_fields.npz'
    np.savez_compressed(output / result['fields'], points_mm=model.mesh.points, tets=model.mesh.tets,
                        nodal_mass_kg=model.node_kg, front_left_clamped_nodes=foot.nodes,
                        junction_element_indices=np.flatnonzero(model.root), displacement_mm=displacement.astype(np.float32),
                        element_von_mises_MPa=stress.astype(np.float32))
    log(f'{name} 3g: {result["max_displacement_mm"]:.3f} mm max displacement; '
        f'{result["target_zone_p95_von_mises_MPa"]:.3f} MPa junction P95')
    return result


def static_study(part, source, output, *, prepare_model=prepare, name='Carrera', limitations=None):
    rows = []
    for divisions in DIVISIONS:
        model = prepare_model(part, source, divisions, source['mass_g'] / 1000)
        result = solve_static(model, output, name=name)
        save_json(output / f'left_front_static_div{divisions}.json', {**source, **result})
        rows.append(result)
        if divisions != DIVISIONS[-1]:
            del model
    coarse, fine = rows
    metrics = ('max_displacement_mm', 'target_zone_p95_von_mises_MPa', 'target_zone_peak_von_mises_MPa')
    changes = {key: abs(fine[key] - coarse[key]) / max(abs(fine[key]), .01) for key in metrics}
    passed = all(changes[key] <= SCREENING_LIMIT for key in metrics[:2])
    limitations = limitations or ('Small-strain isotropic linear 3g inertial load with all translations fixed on the left-front sole only. '
                                  'Only the upper left-front leg and junction are refined; all soles and the rest of the frame use the same stair-step base grid. '
                                  'Junction stress and element peaks are screening results, not material allowables.')
    save_json(output / 'left_front_static_comparison.json', {**source, 'cases': rows, 'acceleration_model_m_s2': [0., 0., -STATIC_G * GRAVITY],
              'successive_relative_changes': [changes], 'screening_limit': SCREENING_LIMIT, 'within_screening_limit': passed,
              'screened_metrics': list(metrics[:2]), 'limitations': limitations})
    if not passed:
        log(f'{name}: the two local meshes differ by over 15% in displacement or junction P95; the static result is not mesh-converged.')
    return model


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--design', type=Path, default=DESIGN, help='Folder containing the verified print STL, assembly and print check')
    parser.add_argument('--output', type=Path, help='Results folder (default: simulation inside the design folder)')
    parser.add_argument('--mass-g', type=float, help='Takeoff mass in g (default: nominal mass of the selected design)')
    parser.add_argument('--drop-mm', type=float, default=20.)
    parser.add_argument('--duration-ms', type=float, default=6.)
    phases = parser.add_mutually_exclusive_group()
    phases.add_argument('--static-only', action='store_true')
    phases.add_argument('--impact-only', action='store_true')
    args = parser.parse_args(argv)
    if ((args.mass_g is not None and not 0 < args.mass_g <= 10_000)
            or not 1 <= args.drop_mm <= 100 or not .1 <= args.duration_ms <= 15):
        parser.error('Use mass > 0 and ≤ 10000 g, drop 1–100 mm, and duration .1–15 ms.')
    part, geometry = load_print_mesh(args.design)
    cloudwing = next((name for name in geometry.get('verified_input_sha256', {})
                      if fnmatchcase(name, 'cloudwing_288*.gasm')), None)
    name, default_mass, prepare_model, static_limits, impact_options = 'Carrera', MASS_G, prepare, None, {}
    if cloudwing:
        from cloudwing_landing import IMPACT_LIMITATIONS, STATIC_LIMITATIONS, component_inputs, read_control_check
        from cloudwing_landing import prepare as prepare_cloudwing

        control = read_control_check(args.design, geometry)
        components = component_inputs(geometry)
        default_mass = sum(mass for mass, _ in components.values())
        geometry = {**geometry, 'landing_assembly': cloudwing}
        name = 'Cloudwing 288'
        prepare_model = partial(prepare_cloudwing, control=control, components=components)
        static_limits = STATIC_LIMITATIONS
        impact_options = {'audit_vector_momentum': True, 'additional_limitations': IMPACT_LIMITATIONS, 'orders': (3, 4)}
    if args.mass_g is None:
        args.mass_g = default_mass
    source = {**geometry, 'mass_g': args.mass_g, 'PA12_E_MPa': YOUNG, 'PA12_nu': POISSON,
              'PA12_density_g_cm3': DENSITY}
    output = args.output or args.design / 'simulation'
    output.mkdir(parents=True, exist_ok=True)
    model = (prepare_model(part, source, DIVISIONS[-1], args.mass_g / 1000) if args.impact_only
             else static_study(part, source, output, prepare_model=prepare_model, name=name, limitations=static_limits))
    if not args.static_only:
        from landing_impact import impact_study

        impact_source = {**source, 'initial_drop_kinetic_energy_J': (args.mass_g / 1000) * GRAVITY * (args.drop_mm / 1000),
                         'initial_state': 'Unstrained; no clamped-static preload or spin; speed from gravity-only free fall.',
                         'initial_attitude': 'Floor normal proportional to (tan(4°), tan(4°), 1) in model axes.'}
        impact_study(model, output, impact_source, args.drop_mm, args.duration_ms,
                     factor=lambda stiffness: ordered_cholesky(stiffness, model.order), **impact_options)


if __name__ == '__main__':
    main()
