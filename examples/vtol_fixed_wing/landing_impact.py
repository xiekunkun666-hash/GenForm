"""Explicit 3D linear-elastic drop impact with four unilateral foot contact surfaces."""

import csv
import math
from time import perf_counter

import numpy as np
from scipy import sparse
from scipy.linalg import eigh

from analysis_job import write as save_json
from one_piece_fea import GRAVITY, compact_surface, factor_cholesky, log, strain_matrix, volume_percentile, von_mises


def contact_force(clearance, springs):
    return springs * np.maximum(0., -clearance)


def drop_contact(model):
    points = model.mesh.points
    tilt = math.tan(math.radians(4.))
    normal = np.array([tilt, tilt, 1.])
    normal /= np.linalg.norm(normal)
    height = points @ normal
    groups = np.zeros(5, dtype=int)
    groups[1:] = np.cumsum([len(foot.nodes) for foot in model.feet])
    nodes = np.concatenate([foot.nodes for foot in model.feet])
    weights = np.concatenate([foot.weights_mm2 for foot in model.feet])
    if len(np.unique(nodes)) != len(nodes) or np.any(weights < 0):
        raise ValueError('Invalid or overlapping foot contact nodes.')
    plane = height[model.feet[0].nodes].min()
    gaps = height - plane
    if any(gaps[foot.nodes].min() <= 0 for foot in model.feet[1:]) or gaps.min() < -1e-8:
        raise ValueError('Left front is not the first point to contact the floor.')
    nonfeet = np.setdiff1d(np.arange(len(points)), nodes)
    return normal, gaps, groups, nodes, weights, nonfeet


def ritz_family(model, contact, *, factor=factor_cholesky, orders=(2, 3)):
    normal, _, groups, nodes, weights, _ = contact
    stiffness = model.system[4]
    mass = np.repeat(model.node_kg / 1000, 3)
    sqrt_mass = np.sqrt(mass)
    points = model.mesh.points - np.average(model.mesh.points, axis=0, weights=model.node_kg)
    translations = np.tile(np.eye(3), (len(points), 1))
    rotations = np.cross(np.eye(3)[None, :, :], points[:, None, :]).transpose(0, 2, 1).reshape(-1, 3)
    space = np.linalg.qr(sqrt_mass[:, None] * np.column_stack((translations, rotations)), mode='reduced')[0]
    loads = np.zeros((len(points), 3, 16))
    for index, (first, last) in enumerate(zip(groups[:-1], groups[1:], strict=True)):
        ids = nodes[first:last]
        local = points[ids, :2] - points[ids, :2].mean(axis=0)
        station, span = (local / np.ptp(local, axis=0)).T
        shapes = np.column_stack((np.ones(len(ids)), station, span, station * span)) * weights[first:last, None]
        loads[ids, :, 4 * index:4 * index + 4] = normal[None, :, None] * shapes[:, None, :]
    log('构建接触振动子空间：6 个刚体方向、四脚各 4 种载荷形状')
    shift = (2 * np.pi * 650.) ** 2
    shifted = stiffness + sparse.diags(shift * mass, format='csr')
    solve = factor(shifted)
    del shifted
    log('  已完成子空间刚度分解')
    rhs = loads.reshape(len(mass), -1)
    del loads
    bases = {}
    for round_index in range(1, max(orders) + 1):
        response = sqrt_mass[:, None] * solve(rhs)
        for _ in range(2):
            response -= space @ (space.T @ response)
        block, triangular = np.linalg.qr(response, mode='reduced')
        keep = abs(np.diag(triangular)) > np.linalg.norm(triangular) * 1e-10
        if not np.any(keep):
            raise ValueError('Contact Ritz enrichment lost rank.')
        block = block[:, keep]
        space = np.column_stack((space, block))
        rhs = sqrt_mass[:, None] * block
        if round_index in orders:
            bases[round_index] = space
        log(f'  子空间第 {round_index} 层：{space.shape[1]} 个自由度')
        del response, block
    del solve, rhs
    return {count: diagonalize(basis, sqrt_mass, stiffness, translations, rotations) for count, basis in bases.items()}


def diagonalize(space, sqrt_mass, stiffness, translations, rotations):
    basis = space / sqrt_mass[:, None]
    reduced = basis.T @ (stiffness @ basis)
    frequencies, modes = eigh((reduced + reduced.T) / 2)
    if np.count_nonzero(frequencies < 1.) != 6 or frequencies[0] < -1.:
        raise ValueError('Expected six free rigid-body modes in the contact model.')
    frequencies[:6] = 0.
    basis = basis @ modes
    projection = basis.T * sqrt_mass[None, :] ** 2
    rigid = np.column_stack((translations, rotations))
    errors = np.linalg.norm(sqrt_mass[:, None] * (rigid - basis @ (projection @ rigid)), axis=0)
    if max(errors / np.linalg.norm(sqrt_mass[:, None] * rigid, axis=0)) > 1e-8:
        raise ValueError('Reduced model does not preserve rigid motion.')
    return basis, frequencies, projection @ translations


def project_angular_momentum(model, shapes, normal, nodes):
    cg = np.average(model.mesh.points, axis=0, weights=model.node_kg)
    arms = model.mesh.points - cg
    weighted_arms = arms * (model.node_kg[:, None] / 1000)
    products = np.einsum('ni,njk->ijk', weighted_arms, shapes, optimize=True)
    projection = np.stack((products[1, 2] - products[2, 1], products[2, 0] - products[0, 2],
                           products[0, 1] - products[1, 0]))
    radius = math.sqrt(np.average(np.einsum('ni,ni->n', arms, arms), weights=model.node_kg))
    return projection, np.cross(arms[nodes], normal), cg, radius


def save_playback(path, mesh, basis, snapshots, normal, gaps, dt, source, drop_mm):
    nodes, triangles = compact_surface(mesh)
    points = mesh.points[nodes]
    center = points.mean(axis=0)
    time_steps = sorted(snapshots)
    coordinates = np.stack([snapshots[index][0] for index in time_steps], axis=1)
    force = [snapshots[index][1] for index in time_steps]
    surface = basis.reshape(len(mesh.points), 3, -1)[nodes].reshape(len(nodes) * 3, -1)
    rigid = surface[:, :6].reshape(len(nodes), 3, 6)
    translation_modes = rigid.mean(axis=0)
    rotation_geometry = np.cross(np.eye(3)[None, :, :], (points - center)[:, None, :]).transpose(0, 2, 1)
    rotation_modes = np.linalg.lstsq(rotation_geometry.reshape(-1, 3),
                                      (rigid - translation_modes).reshape(-1, 6), rcond=None)[0]
    elastic = (surface[:, 6:] @ coordinates[6:]).T.reshape(-1, len(nodes), 3)
    quantum = max(float(np.max(np.abs(elastic))) / 32760., 1e-9)
    np.savez_compressed(path, schema=np.int32(1), points_mm=points.astype(np.float32), triangles=triangles,
                        time_ms=np.asarray(time_steps, dtype=float) * dt * 1000, front_left_N=np.asarray(force),
                        elastic_quanta=np.rint(elastic / quantum).astype(np.int16), quantum_mm=quantum,
                        translations_mm=(translation_modes @ coordinates[:6]).T,
                        rotations_rad=(rotation_modes @ coordinates[:6]).T, rigid_center_mm=center,
                        floor_normal=normal, floor_height_mm=float(np.min(mesh.points @ normal - gaps)),
                        source_stl_sha256=source['source_stl_sha256'], mass_g=source['mass_g'], drop_mm=drop_mm,
                        step_us=dt * 1e6, steps=time_steps[-1])


def simulate(model, drop_mm, duration_ms, contact, family, penalty, fraction, output, label, *,
             audit_vector_momentum=False, playback_source=None):
    started = perf_counter()
    normal, gaps, groups, nodes, weights, nonfeet = contact
    springs = penalty * weights
    inverse_spring = np.divide(1., springs, out=np.zeros_like(springs), where=springs > 0)
    basis, omega_squared, translation = family
    shapes = basis.reshape(len(model.node_kg), 3, -1)
    influence = np.einsum('ijk,j->ik', shapes[nodes], normal)
    full_contact_tangent = np.diag(omega_squared) + influence.T @ (springs[:, None] * influence)
    limit = 2 / math.sqrt(eigh(full_contact_tangent, eigvals_only=True)[-1])
    steps = math.ceil(duration_ms / 1000 / (fraction * limit))
    if steps > 160_000:
        raise ValueError('Impact exceeds explicit time-step budget; shorten the requested window.')
    dt = duration_ms / 1000 / steps
    sample_steps = set(np.rint(np.linspace(0, steps, 81)).astype(int)) if playback_source is not None else set()
    snapshots = {}
    peak_frame = None
    stress_frame = None
    sample = max(1, round(10e-6 / dt))
    audit = max(sample, round(100e-6 / dt))
    contact_step = dt ** 2 * influence.T.copy()
    initial_speed = math.sqrt(2 * GRAVITY * 1000 * drop_mm)
    gravity_mode = translation @ normal
    gravity_step = -GRAVITY * 1000 * gravity_mode * dt ** 2
    initial_velocity = -initial_speed * gravity_mode
    displacement = np.zeros(basis.shape[1])
    previous = -dt * initial_velocity + .5 * gravity_step
    total_mass = model.node_kg.sum() / 1000
    initial_energy = .5 * total_mass * initial_speed ** 2
    root_indices = np.flatnonzero(model.root)
    root_tets = model.mesh.tets[root_indices]
    root_nodes, root_mapping = np.unique(root_tets, return_inverse=True)
    root_mapping = root_mapping.reshape(root_tets.shape)
    root_shapes = np.ascontiguousarray(shapes[root_nodes], dtype=np.float32).reshape(-1, shapes.shape[2])
    normal_shapes = np.ascontiguousarray(np.einsum('ijk,j->ik', shapes[nonfeet], normal), dtype=np.float32)
    root_matrix = strain_matrix(model.system[0][root_indices])
    root_volume = model.system[1][root_indices]
    quantile_target = .95 * len(root_volume)
    equal_root_volumes = np.ptp(root_volume) <= 1e-11 * root_volume[0]
    root_rank = (math.ceil(quantile_target) - 1 if equal_root_volumes and
                 abs(quantile_target - round(quantile_target)) > 1e-4 else None)
    material = model.system[3]
    register = {'peak_total_contact_N': (0., 0.), 'peak_left_front_contact_N': (0., 0.),
                'peak_junction_p95_MPa': (0., 0.), 'peak_junction_element_MPa': (0., 0.)}
    worst_displacement = None
    worst_stress = None
    first_hits = [None] * 4
    peak_penetration = 0.
    net_impulse = 0.
    worst_energy = 0.
    worst_momentum = 0.
    worst_linear = worst_angular = 0.
    if audit_vector_momentum:
        angular_projection, contact_arms, initial_cg, radius = project_angular_momentum(model, shapes, normal, nodes)
        initial_linear = translation.T @ initial_velocity
        initial_angular = angular_projection @ initial_velocity
        net_angular_impulse = last_moment = np.zeros(3)
    minimum_nonfoot = float(gaps[nonfeet].min())
    contact_released = None
    last_forces = None
    log(f'跌落 {label}：{steps:,} 步，Δt={dt * 1e6:.3f} µs，接触罚刚度 {penalty:g} N/mm³')
    with (output / f'left_front_impact_{label}.csv').open('w', newline='', encoding='utf-8', buffering=1) as stream:
        table = csv.writer(stream)
        table.writerow(('time_ms', 'front_left_N', 'front_right_N', 'rear_left_N', 'rear_right_N', 'junction_p95_MPa',
                        'junction_peak_MPa', 'minimum_nonfoot_clearance_mm', 'relative_energy_error'))
        for index in range(steps + 1):
            time_ms = 1000 * index * dt
            elastic = omega_squared * displacement
            nodal_force = contact_force(gaps[nodes] + influence @ displacement, springs)
            advance = 2 * displacement - previous - elastic * dt ** 2 + gravity_step + contact_step @ nodal_force
            forces = np.add.reduceat(nodal_force, groups[:-1])
            total = float(forces.sum())
            front_force = float(forces[0])
            if index in sample_steps:
                snapshots[index] = (displacement.copy(), front_force)
            if sample_steps and front_force > register['peak_left_front_contact_N'][0]:
                peak_frame = index, displacement.copy(), front_force
            if last_forces is not None:
                net_impulse += .5 * dt * (total + last_forces)
            last_forces = total
            if audit_vector_momentum:
                moment = nodal_force @ contact_arms
                net_angular_impulse = net_angular_impulse + .5 * dt * (moment + last_moment)
                last_moment = moment
            for foot, force in enumerate(forces):
                if first_hits[foot] is None and force > 1e-7:
                    first_hits[foot] = time_ms
            if first_hits[0] is not None and contact_released is None and total <= 1e-7:
                contact_released = time_ms
            for key, value in [('peak_total_contact_N', total), ('peak_left_front_contact_N', front_force)]:
                if value > register[key][0]:
                    register[key] = (value, time_ms)
            peak_penetration = max(peak_penetration, np.max(nodal_force * inverse_spring))
            if index % sample == 0 or index == steps:
                modal32 = displacement.astype(np.float32)
                root_displacement = (root_shapes @ modal32).reshape(-1, 3)
                deformation = root_displacement[root_mapping].reshape(-1, 12, 1)
                stress = von_mises((root_matrix @ deformation)[:, :, 0] @ material.T)
                p95 = volume_percentile(stress, root_volume, .95) if root_rank is None else float(np.partition(stress, root_rank)[root_rank])
                peak = float(stress.max())
                if p95 > register['peak_junction_p95_MPa'][0]:
                    register['peak_junction_p95_MPa'] = (p95, time_ms)
                    worst_displacement = displacement.copy()
                    worst_stress = stress.astype(np.float32)
                    if sample_steps:
                        stress_frame = index, worst_displacement, front_force
                if peak > register['peak_junction_element_MPa'][0]:
                    register['peak_junction_element_MPa'] = (peak, time_ms)
                closest = float(np.min(gaps[nonfeet] + normal_shapes @ modal32))
                minimum_nonfoot = min(minimum_nonfoot, closest)
                if closest < -1e-4:
                    raise ValueError(f'Non-foot geometry hit the floor at {time_ms:.3f} ms; shorten the foot-contact window.')
                velocity = (advance - previous) / (2 * dt)
                kinetic = .5 * np.dot(velocity, velocity)
                elastic_energy = .5 * np.sum(displacement * elastic)
                gravitational = GRAVITY * 1000 * np.dot(gravity_mode, displacement)
                penalty_energy = .5 * np.sum(np.divide(nodal_force ** 2, springs, out=np.zeros_like(springs), where=springs > 0))
                energy_error = abs(kinetic + elastic_energy + gravitational + penalty_energy - initial_energy) / initial_energy
                worst_energy = max(worst_energy, energy_error)
                momentum_change = np.dot(gravity_mode, velocity) + total_mass * initial_speed
                momentum_error = abs(momentum_change - net_impulse + total_mass * GRAVITY * time_ms) / (total_mass * initial_speed)
                worst_momentum = max(worst_momentum, momentum_error)
                if audit_vector_momentum:
                    linear = translation.T @ velocity
                    angular = angular_projection @ velocity
                    linear_impulse = (net_impulse - total_mass * GRAVITY * time_ms) * normal
                    momentum_scale = total_mass * initial_speed
                    worst_linear = max(worst_linear, np.linalg.norm(linear - initial_linear - linear_impulse) / momentum_scale)
                    worst_angular = max(worst_angular,
                                        np.linalg.norm(angular - initial_angular - net_angular_impulse) / (momentum_scale * radius))
                table.writerow((time_ms, *forces, p95, peak, closest, energy_error))
            if index % (20 * audit) == 0 or index == steps:
                log(f'  {label}: {time_ms:.2f}/{duration_ms:g} ms，{perf_counter() - started:.1f} s')
            previous, displacement = displacement, advance
    if worst_displacement is None or worst_energy > .02 or worst_momentum > .002 or not np.isfinite(displacement).all():
        raise ValueError(f'Impact audit failed: relative energy {worst_energy:.3e}, momentum {worst_momentum:.3e}.')
    if max(worst_linear, worst_angular) > .002:
        raise ValueError(f'Impact vector momentum audit failed: linear {worst_linear:.3e}, angular {worst_angular:.3e}.')
    if sample_steps:
        for frame in (peak_frame, stress_frame):
            if frame is not None:
                index, motion, force = frame
                snapshots[index] = (motion, force)
        save_playback(output / f'left_front_impact_{label}_playback.npz', model.mesh, basis, snapshots,
                      normal, gaps, dt, playback_source, drop_mm)
    np.savez_compressed(output / f'left_front_impact_{label}_fields.npz', points_mm=model.mesh.points, tets=model.mesh.tets,
                        displacement_at_peak_junction_p95_mm=(basis @ worst_displacement).reshape(-1, 3).astype(np.float32),
                        junction_element_indices=root_indices,
                        junction_von_mises_at_peak_p95_MPa=worst_stress)
    result = {'steps': steps, 'step_us': dt * 1e6, 'conservative_limit_us': 1e6 * limit,
            'ritz_dofs': basis.shape[1], 'maximum_ritz_frequency_Hz': math.sqrt(omega_squared[-1]) / (2 * np.pi),
            'stress_sampling_us': dt * sample * 1e6, 'penalty_N_mm3': penalty,
            'peaks': {key: {'value': value, 'time_ms': stamp} for key, (value, stamp) in register.items()},
            'contact_start_ms': dict(zip((foot.name for foot in model.feet), first_hits, strict=True)),
            'first_full_contact_release_ms': contact_released, 'maximum_penetration_mm': float(peak_penetration),
            'minimum_nonfoot_clearance_mm': minimum_nonfoot, 'maximum_relative_energy_error': float(worst_energy),
            'maximum_relative_vertical_momentum_error': float(worst_momentum), 'final_normal_impulse_Ns': net_impulse}
    if audit_vector_momentum:
        result.update(maximum_relative_linear_momentum_error=float(worst_linear),
                      maximum_relative_angular_momentum_error=float(worst_angular),
                      initial_linear_momentum_model_Ns=initial_linear.tolist(), final_linear_momentum_model_Ns=linear.tolist(),
                      initial_angular_momentum_model_Nmm_s=initial_angular.tolist(), final_angular_momentum_model_Nmm_s=angular.tolist(),
                      final_contact_angular_impulse_model_Nmm_s=net_angular_impulse.tolist(),
                      angular_momentum_reference_cg_model_mm=initial_cg.tolist(), momentum_reference_radius_mm=radius,
                      momentum_audit='Model-axis linear and small-motion angular impulses about initial CG; scaled by '
                                     'initial linear momentum and by initial momentum times RMS mass radius, respectively.',
                      elapsed_seconds=perf_counter() - started)
    return result


def impact_study(model, output, source, drop_mm, duration_ms, *, factor=factor_cholesky,
                 audit_vector_momentum=False, additional_limitations='', orders=(2, 3)):
    contact = drop_contact(model)
    smaller, larger = orders
    family = ritz_family(model, contact, factor=factor, orders=orders)
    results = {}
    variations = [('base_dt', 60., .24, larger), ('fine_dt', 60., .12, larger),
                  ('stiffer_floor', 120., .12, larger), ('smaller_space', 60., .12, smaller)]
    for label, penalty, fraction, order in variations:
        result = simulate(model, drop_mm, duration_ms, contact, family[order], penalty, fraction, output, label,
                          audit_vector_momentum=audit_vector_momentum, playback_source=source if label == 'fine_dt' else None)
        save_json(output / f'left_front_impact_{label}.json',
                  {**result, 'provenance': {**source, 'refine_divisions': model.info['refine_divisions'], 'drop_mm': drop_mm}})
        results[label] = result
    fine = results['fine_dt']['peaks']
    comparisons = {label: {key: abs(result['peaks'][key]['value'] - fine[key]['value']) / max(fine[key]['value'], .01)
                           for key in fine} for label, result in results.items() if label != 'fine_dt'}
    normal, gaps, _, _, _, _ = contact
    max_changes = {label: max(changes.values()) for label, changes in comparisons.items()}
    limitations = ('Small-strain isotropic linear structural transient; no plasticity, fracture, friction, material rate effects or thrust. '
                   'Gravity and initial fall velocity point along plane normal. Surface stair steps and the truncated vibration basis '
                   'can affect local peaks. Only the simulated first-touch time window is covered.')
    if additional_limitations:
        limitations += ' ' + additional_limitations
    save_json(output / 'left_front_impact_comparison.json', {**source, 'mesh': model.info, 'drop_height_mm': drop_mm,
              'velocity_at_first_touch_m_s': math.sqrt(2 * GRAVITY * drop_mm / 1000), 'duration_after_first_touch_ms': duration_ms,
              'floor_normal_model_xyz': normal.tolist(), 'floor_contact': 'Rigid plane, frictionless unilateral penalty contact on four soles',
              'method': 'Contact-loaded shifted block Ritz reduction of the locally refined 3D finite element mesh; explicit central differences',
              'initial_sole_gaps_mm': {foot.name: float(gaps[foot.nodes].min()) for foot in model.feet},
              'runs': results, 'ritz_enrichment_orders': list(orders), 'relative_peak_changes_vs_fine_dt': comparisons,
              'peak_sensitivity_screening_limit': .15, 'all_variations_within_screening_limit': all(value <= .15 for value in max_changes.values()),
              'limitations': limitations})
    log(f'触地峰值 {fine["peak_total_contact_N"]["value"]:.3f} N；接头峰值 P95 {fine["peak_junction_p95_MPa"]["value"]:.3f} MPa')
    if any(value > .15 for value in max_changes.values()):
        log('部分冲击峰值仍对时间步、接触罚刚度或振动子空间敏感；请查看对比报告。')
