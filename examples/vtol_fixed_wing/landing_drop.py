"""Left-front local refinement, static recheck and drop-contact screening."""

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

import numpy as np

from landing_fea import (AUW_KG, DENSITY, GRAVITY, LIFT_MOTOR_KG, MAX_TETS, OUTPUT, POISSON,
                         PUSHER_FACE, STEP, TAIL_MOTOR_KG, YOUNG, mesh_patch, patch_specs, verify_and_measure)
from landing_mesh import load_geometry, voxel_mesh
from one_piece_fea import Elasticity, Mesh, exterior_faces, fixed_xyz, log, prepare_elasticity, volume_percentile


BASE_MM = 1.2
ROOT_ZONE_MM = np.array(((-23, -37, -8), (-10, -19, 6)))


@dataclass
class Model:
    mesh: Mesh
    info: dict
    system: tuple
    feet: list
    equipment: object
    node_kg: np.ndarray
    centers: np.ndarray
    root: np.ndarray


def prepare(part, geometry, divisions, mass_kg):
    log(f'生成基准 {BASE_MM:g} mm、左前局部 {BASE_MM / divisions:g} mm 网格')
    mesh, info = voxel_mesh(part, BASE_MM, MAX_TETS, refine_divisions=divisions)
    surface = exterior_faces(mesh)
    feet, motors, tray, _ = patch_specs()
    pads = [mesh_patch(mesh, surface, spec, part, BASE_MM) for spec in feet]
    lift = [mesh_patch(mesh, surface, spec, part, BASE_MM) for spec in motors]
    equipment = mesh_patch(mesh, surface, tray, part, BASE_MM)
    axes = [1, 2, 0]
    pusher = mesh_patch(Mesh(mesh.points[:, axes], mesh.tets),
                        (surface[0], surface[1][:, :, axes], surface[2][:, axes]),
                        PUSHER_FACE, part, BASE_MM, axes)
    volume_error = abs(info['grid_volume_mm3'] / geometry['cad_volume_mm3'] - 1)
    if volume_error > .03:
        raise ValueError(f'Refined grid volume differs from STEP by {volume_error:.2%}.')
    log(f'组装 {len(mesh.tets):,} 个连通四面体')
    system = prepare_elasticity(mesh)
    volumes = system[1]
    node_kg = np.bincount(mesh.tets.ravel(), weights=np.repeat(volumes * DENSITY / 4e6, 4), minlength=len(mesh.points))
    equipment_kg = mass_kg - node_kg.sum() - len(lift) * LIFT_MOTOR_KG - TAIL_MOTOR_KG
    if equipment_kg <= 0:
        raise ValueError('Takeoff mass does not leave a positive equipment mass.')
    for patch, kg in [(equipment, equipment_kg), (pusher, TAIL_MOTOR_KG), *[(motor, LIFT_MOTOR_KG) for motor in lift]]:
        node_kg[patch.nodes] += kg * patch.weights_mm2 / patch.details['area_mm2']
    if node_kg.min() <= 0 or abs(node_kg.sum() - mass_kg) > 1e-10:
        raise ValueError('Invalid nodal mass distribution.')
    centers = mesh.points[mesh.tets].mean(axis=1)
    root = np.all((centers >= ROOT_ZONE_MM[0]) & (centers <= ROOT_ZONE_MM[1]), axis=1)
    if not root.any():
        raise ValueError('Missing elements at the left-front landing-foot junction.')
    info.update(geometry, base_spacing_mm=BASE_MM, nodes=len(mesh.points), tets=len(mesh.tets),
                junction_tets=int(root.sum()), root_zone_mm=ROOT_ZONE_MM.tolist(),
                minimum_mean_ratio=float(system[2].min()), relative_volume_error=volume_error,
                equipment_mass_g=float(equipment_kg * 1000), front_left_support_area_mm2=pads[0].details['area_mm2'])
    return Model(mesh, info, system, pads, equipment, node_kg, centers, root)


def static(model, output):
    foot = model.feet[0]
    solver = Elasticity(model.mesh, fixed_xyz(foot.nodes), system=model.system, cholesky=True)
    force = model.node_kg[:, None] * np.array([0., 0., -3 * GRAVITY])
    result, movement, stress = verify_and_measure(solver, force, model.equipment, model.root, model.centers, [foot])
    peak = int(np.argmax(np.linalg.norm(movement, axis=1)))
    station, span, height = model.centers.T
    leg = (abs(station + 17) < 5) & (span > -42) & (span < -23) & (height < 4.7)
    result.update(mesh=model.info, max_displacement_xyz_mm=model.mesh.points[peak].tolist(),
                  full_left_gear_p95_MPa=volume_percentile(stress[leg], solver.volumes[leg], .95))
    slug = f'div{model.info["refine_divisions"]}'
    np.savez_compressed(output / f'left_front_static_{slug}_fields.npz', points_mm=model.mesh.points,
                        tets=model.mesh.tets, displacement_mm=movement.astype(np.float32),
                        element_von_mises_MPa=stress.astype(np.float32))
    log(f'单脚 3g：全机最大位移 {result["max_displacement_mm"]:.3f} mm，'
        f'接头 P95 {result["target_zone_p95_von_mises_MPa"]:.3f} MPa')
    return result


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def inputs(step, mass_g):
    stl = step.with_suffix('.stl')
    return {'source_step_sha256': hashlib.sha256(step.read_bytes()).hexdigest(),
            'source_stl_sha256': hashlib.sha256(stl.read_bytes()).hexdigest(),
            'mass_g': mass_g, 'PA12_E_MPa': YOUNG, 'PA12_nu': POISSON, 'PA12_density_g_cm3': DENSITY}


def static_study(part, geometry, mass_g, output, source, divisions):
    rows = []
    finest = None
    for count in divisions:
        del finest
        finest = prepare(part, geometry, count, mass_g / 1000)
        row = static(finest, output)
        save_json(output / f'left_front_static_div{count}.json', {**source, **row})
        rows.append(row)
    keys = ('max_displacement_mm', 'target_zone_p95_von_mises_MPa', 'target_zone_peak_von_mises_MPa')
    changes = [{key: abs(before[key] - after[key]) / max(abs(after[key]), .01) for key in keys}
               for before, after in zip(rows[:-1], rows[1:], strict=True)]
    passed = bool(changes) and max(changes[-1][key] for key in keys[:2]) <= .15
    save_json(output / 'left_front_static_comparison.json', {**source, 'cases': rows, 'successive_relative_changes': changes,
              'screening_limit': .15, 'within_screening_limit': passed,
              'limitations': 'Linear static 3g body force; all translations fixed at the left-front sole. Box-based junction P95 and peak are not material allowables.'})
    if changes and not passed:
        log('静载两档加密结果的位移或接头 P95 差异超过 15%；先用于定位薄弱部位。')
    return finest


def first_contact(part, geometry, args, source, model):
    from landing_impact import impact_study

    if model is None or model.info['refine_divisions'] != args.impact_divisions:
        model = prepare(part, geometry, args.impact_divisions, args.mass_g / 1000)
    impact_study(model, args.output, source, args.drop_mm, args.duration_ms)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--step', type=Path, default=STEP)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--mass-g', type=float, default=AUW_KG * 1000)
    parser.add_argument('--divisions', type=int, nargs='+', default=(2, 3))
    parser.add_argument('--impact-divisions', type=int, choices=(2, 3), default=2)
    parser.add_argument('--drop-mm', type=float, default=20.)
    parser.add_argument('--duration-ms', type=float, default=6.)
    phases = parser.add_mutually_exclusive_group()
    phases.add_argument('--static-only', action='store_true')
    phases.add_argument('--impact-only', action='store_true')
    args = parser.parse_args(argv)
    if (not np.isfinite([args.mass_g, args.drop_mm, args.duration_ms]).all() or not 80 <= args.mass_g <= 10000
            or not 1 <= args.drop_mm <= 100 or not .1 <= args.duration_ms <= 15 or not set(args.divisions) <= {1, 2, 3}):
        parser.error('Use mass 80–10000 g, drop 1–100 mm, duration .1–15 ms, and mesh divisions 1–3.')
    args.output.mkdir(parents=True, exist_ok=True)
    part, geometry = load_geometry(args.step, args.step.with_suffix('.stl'))
    source = inputs(args.step, args.mass_g)
    model = None if args.impact_only else static_study(part, geometry, args.mass_g, args.output, source, sorted(set(args.divisions)))
    if not args.static_only:
        if model is not None and model.info['refine_divisions'] != args.impact_divisions:
            model = None
        first_contact(part, geometry, args, source, model)


if __name__ == '__main__':
    main()
