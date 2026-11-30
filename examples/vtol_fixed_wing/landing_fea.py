"""Static-equivalent load cases for the STEP of the one-piece landing revision."""

import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path

import numpy as np

from landing_mesh import load_geometry, voxel_mesh
from one_piece_fea import (DENSITY, GRAVITY, MAX_TETS, POISSON, YOUNG, Elasticity, Footprint, Mesh,
                           chassis_footprints, circle, exterior_faces, fixed_xyz, locate_patch, log,
                           prepare_elasticity, rectangle, volume_percentile, von_mises)

ROOT = Path(__file__).resolve().parents[2]
DESIGN = ROOT / 'models/vtol_fixed_wing/integrated_wing/tail_pusher_landing'
STEP = DESIGN / 'tail_pusher_frame.step'
OUTPUT = DESIGN / 'simulation'
AUW_KG = 0.100
LIFT_MOTOR_KG = 0.003
TAIL_MOTOR_KG = 0.006
PUSHER_LOAD_N = (-0.50, 0.15, 0.0)
GRID_SIZES_MM = (1.6, 1.2)
PUSHER_FACE = Footprint('pusher_motor_face', circle(0, 12.6, 5.7), 166, .015, 1, 60)


def patch_specs():
    motors, _, _ = chassis_footprints()
    feet = [Footprint(f'{end}_{side}', rectangle(station, span, 4.81, 4.11), -26, .01, -1, 65)
            for end, station in [('front', -17), ('rear', 52)]
            for side, span in [('left', -37), ('right', 37)]]
    tray = Footprint('equipment_tray', rectangle(20, 0, 13, 5.5), -11.7, .04, 1, 190)
    clamp = Footprint('bench_fixture', rectangle(62, 0, 5, 2.7), 5.1, .03, -1, 28)
    return feet, motors, tray, clamp


def verify_and_measure(solver, applied, moving_patch, zone, element_centers, fixed_patches):
    points = solver.mesh.points
    reduced_load = applied.copy()
    reduced_load.ravel()[solver.fixed] = 0
    displacement, reaction, residual, iterations = solver.solve(reduced_load)
    reaction -= applied - reduced_load
    stress = von_mises(solver.stresses(displacement))
    total_force = np.linalg.norm(applied, axis=1).sum()
    balance = applied + reaction
    force_error = np.linalg.norm(balance.sum(axis=0)) / total_force
    moment_error = np.linalg.norm(np.cross(points, balance).sum(axis=0)) / (total_force * np.linalg.norm(points, axis=1).max())
    if max(force_error, moment_error) > 5e-6 or not np.isfinite(stress).all():
        raise RuntimeError(f'Finite-element equilibrium or stress validation failed: {force_error:g}, {moment_error:g}')
    if not zone.any():
        raise RuntimeError('No finite elements in the target stress region')
    peak = int(np.argmax(stress))
    zone_indices = np.flatnonzero(zone)
    zone_peak = zone_indices[np.argmax(stress[zone])]
    return {
        'total_applied_force_N': applied.sum(axis=0).tolist(),
        'fixture_reactions_N': {patch.name: reaction[patch.nodes].sum(axis=0).tolist() for patch in fixed_patches},
        'relative_force_balance_error': float(force_error), 'relative_moment_balance_error': float(moment_error),
        'relative_free_residual': float(residual), 'cg_iterations': iterations if solver.direct is None else None,
        'max_displacement_mm': float(np.linalg.norm(displacement, axis=1).max()),
        'observed_patch': moving_patch.name, 'observed_patch_displacement_xyz_mm': moving_patch.mean(displacement).tolist(),
        'whole_frame_peak_von_mises_MPa': float(stress[peak]), 'peak_centroid_xyz_mm': element_centers[peak].tolist(),
        'target_zone_p95_von_mises_MPa': volume_percentile(stress[zone], solver.volumes[zone], .95),
        'target_zone_peak_von_mises_MPa': float(stress[zone_peak]),
        'target_zone_peak_centroid_xyz_mm': element_centers[zone_peak].tolist(),
    }, displacement, stress


def mesh_patch(mesh, surface, spec, source, size, axes=(0, 1, 2)):
    exact = locate_patch(Mesh(source.vertices[:, axes], None),
                         (source.faces, source.triangles[:, :, axes], source.face_normals[:, axes]), spec)
    reference = exact.details['area_mm2']
    projected = replace(spec, search_mm=max(spec.search_mm, .51 * size), min_area_mm2=.75 * reference)
    patch = locate_patch(mesh, surface, projected)
    relative = abs(patch.details['area_mm2'] / reference - 1)
    shift = np.linalg.norm(np.subtract(patch.details['centroid_mm'], exact.details['centroid_mm']))
    if relative > .25 or shift > size:
        raise ValueError(f'{spec.name}: voxel patch differs from the print face by {relative:.1%} in area '
                         f'and {shift:.3f} mm in centroid; use finer spacing.')
    patch.details.update(reference_area_mm2=reference, relative_area_error=relative, centroid_shift_mm=float(shift))
    return patch


def run(part, geometry, size, fields_path, aircraft_mass=AUW_KG, pusher_load=PUSHER_LOAD_N):
    feet, motors, tray, clamp = patch_specs()
    log(f'Generating {size:g} mm print-geometry grid')
    mesh, info = voxel_mesh(part, size, MAX_TETS)
    surface = exterior_faces(mesh)
    specs = [*feet, *motors, tray, clamp]
    patches = {spec.name: mesh_patch(mesh, surface, spec, part, size) for spec in specs}
    rotated = Mesh(mesh.points[:, [1, 2, 0]], mesh.tets)
    pusher = mesh_patch(rotated, (surface[0], surface[1][:, :, [1, 2, 0]], surface[2][:, [1, 2, 0]]),
                        PUSHER_FACE, part, size, (1, 2, 0))
    patch_info = {patch.name: {key: patch.details[key] for key in ('area_mm2', 'reference_area_mm2',
                  'relative_area_error', 'centroid_shift_mm')} for patch in (*patches.values(), pusher)}
    motor_mounts = [patches[spec.name] for spec in motors]
    pads = [patches[spec.name] for spec in feet]
    equipment = patches[tray.name]
    bench = patches[clamp.name]
    centers = mesh.points[mesh.tets].mean(axis=1)
    station, span, height = centers.T
    near_foot = np.minimum(abs(station + 17), abs(station - 52)) < 5
    gear_zone = near_foot & (abs(span) > 23) & (abs(span) < 42) & (height < 4.7)
    zones = {'four_feet_4g': gear_zone, 'front_left_first_3g': gear_zone & (station < -10) & (span < 0),
             'pusher_bench': station > 145}
    volume = info['voxel_count'] * size ** 3
    volume_error = abs(volume / geometry['cad_volume_mm3'] - 1)
    if volume_error > .03:
        raise ValueError(f'Meshed volume error {volume_error:.2%} exceeds 3%')
    structural_kg = volume * DENSITY / 1e6
    payload_kg = aircraft_mass - structural_kg - 4 * LIFT_MOTOR_KG - TAIL_MOTOR_KG
    if payload_kg <= 0:
        raise ValueError('Mass assumptions leave no equipment load')
    log(f'Assembling {len(mesh.tets):,} tetrahedra on one connected solid')
    system = prepare_elasticity(mesh)
    nodal_volume = np.bincount(mesh.tets.ravel(), weights=np.repeat(system[1] / 4, 4), minlength=len(mesh.points))
    cases = {}
    fields = {'points_mm': mesh.points, 'tets': mesh.tets}
    for name, supports, factor, observed in [('four_feet_4g', pads, 4.0, equipment),
                                               ('front_left_first_3g', pads[:1], 3.0, equipment),
                                               ('pusher_bench', [bench], 0.0, pusher)]:
        log(f'Solving {name}')
        solver = Elasticity(mesh, fixed_xyz(np.concatenate([patch.nodes for patch in supports])),
                            system=system, cholesky=True)
        if factor:
            gravity = np.array([0, 0, -GRAVITY * factor])
            applied = nodal_volume[:, None] * DENSITY / 1e6 * gravity[None, :]
            for patch, kilograms in [(equipment, payload_kg), (pusher, TAIL_MOTOR_KG),
                                      *[(motor, LIFT_MOTOR_KG) for motor in motor_mounts]]:
                applied += patch.force(len(mesh.points), kilograms * gravity)
        else:
            applied = pusher.force(len(mesh.points), pusher_load)
        result, displacement, stress = verify_and_measure(solver, applied, observed, zones[name], centers, supports)
        cases[name] = result
        fields[f'{name}_displacement_mm'] = displacement.astype(np.float32)
        fields[f'{name}_element_von_mises_MPa'] = stress.astype(np.float32)
        log(f'{name}: Umax {result["max_displacement_mm"]:.4f} mm, zone P95 {result["target_zone_p95_von_mises_MPa"]:.4f} MPa, '
            f'zone peak {result["target_zone_peak_von_mises_MPa"]:.4f} MPa')
        del solver
    np.savez_compressed(fields_path, **fields)
    mesh_parameters = {'nodes': len(mesh.points), 'tets': len(mesh.tets), 'volume_mm3': volume,
                       'volume_relative_error': volume_error, 'min_tet_mean_ratio': float(system[2].min())}
    return {'grid_spacing_mm': size, 'mesh': {**geometry, **info, **mesh_parameters},
            'solver': 'CHOLMOD sparse Cholesky',
            'mesh_part_mass_kg': structural_kg, 'equipment_mass_kg': payload_kg, 'patches': patch_info, 'cases': cases}


def compare(rows):
    coarse, fine = sorted(rows, key=lambda row: -row['grid_spacing_mm'])[-2:]
    metrics = {'max_displacement_mm': .01, 'target_zone_p95_von_mises_MPa': .01,
               'target_zone_peak_von_mises_MPa': .01}
    cases = {}
    for name, finest in fine['cases'].items():
        prior = coarse['cases'][name]
        values = {key: {'coarse': prior[key], 'fine': finest[key],
                        'relative_change': abs(prior[key] - finest[key]) / max(abs(finest[key]), floor)}
                  for key, floor in metrics.items()}
        passes = all(value['relative_change'] <= .15 for key, value in values.items()
                     if key != 'target_zone_peak_von_mises_MPa')
        cases[name] = {'within_screening_limits': passes, 'metrics': values}
    return {'mesh_spacing_mm': [coarse['grid_spacing_mm'], fine['grid_spacing_mm']],
            'within_screening_limits': all(case['within_screening_limits'] for case in cases.values()),
            'relative_change_limit': .15, 'cases': cases,
            'criterion': 'Displacement and volume-weighted zone P95 only; local peaks are diagnostic, not allowables.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--step', type=Path, default=STEP)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--mesh-mm', type=float, nargs='+', default=GRID_SIZES_MM)
    parser.add_argument('--mass-g', type=float, default=AUW_KG * 1000)
    parser.add_argument('--pusher-load-n', type=float, nargs=3, default=PUSHER_LOAD_N)
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)
    stl = args.step.with_suffix('.stl')
    part, geometry = load_geometry(args.step, stl)
    source_hash = hashlib.sha256(args.step.read_bytes()).hexdigest()
    hashes = {'source_step': args.step.name, 'source_step_sha256': source_hash,
              'source_stl': stl.name, 'source_stl_sha256': hashlib.sha256(stl.read_bytes()).hexdigest()}
    rows = []
    for size in dict.fromkeys(args.mesh_mm):
        slug = format(size, 'g').replace('.', 'p')
        result = run(part, geometry, size, args.output / f'fea_{slug}mm_fields.npz', args.mass_g / 1000,
                     args.pusher_load_n)
        result.update({**hashes, 'PA12_E_MPa': YOUNG,
                       'PA12_nu': POISSON, 'PA12_density_g_cm3': DENSITY, 'assumed_takeoff_mass_kg': args.mass_g / 1000,
                       'assumed_single_lift_motor_mass_kg': LIFT_MOTOR_KG, 'assumed_tail_motor_mass_kg': TAIL_MOTOR_KG,
                       'pusher_bench_applied_xyz_N': args.pusher_load_n,
                       'limitations': 'Linear isotropic static equivalent; fully clamped feet, or clamped tail-boom underside for pusher bench. '
                                      'Stair-step grid approximates rounded features and small bores. No impact/contact, material anisotropy, '
                                      'fasteners, adhesive, tail structural model or aeroelasticity.'})
        (args.output / f'fea_{slug}mm.json').write_text(json.dumps(result, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        rows.append(result)
    if len(rows) >= 2:
        comparison = {**hashes, **compare(rows)}
        (args.output / 'structural_comparison.json').write_text(json.dumps(comparison, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        passed = comparison['within_screening_limits']
        log('两档结构网格对比：' + ('位移和区域 P95 应力差异通过 15% 初筛。' if passed else '位移或区域 P95 应力差异超过 15%，结果未收敛。'))


if __name__ == '__main__':
    main()
