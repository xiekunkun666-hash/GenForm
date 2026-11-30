"""Run with python -B examples/vtol_fixed_wing/integrated_trim.py (NumPy and SciPy)."""

import argparse
import csv
import json
from dataclasses import fields
from pathlib import Path
from platform import python_version

import numpy as np
import scipy
from scipy.linalg import solve
from scipy.optimize import least_squares

import aero


ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / 'models' / 'vtol_fixed_wing' / 'aero.json'
OUT = BASELINE.parent / 'integrated_wing' / 'trim'
ANGLE_SCREEN_DEG = 8.0
SOLVER_BOUND_DEG = 30.0
LOW_RE = 50_000
SLOPE_STEP_DEG = 0.01
RESIDUAL_TOL = 1e-10
BASELINE_TOL = 1e-11
ANGLE_MESH_TOL_DEG = 0.15
RELATIVE_MESH_TOL = 0.02
FORCING_ANGLES_DEG = (-8.0, -6.0, -4.0, -2.0, 0.0, 2.0, 4.0, 6.0, 8.0)


class TrimLattice:
    def __init__(self, surfaces, mesh):
        self.system = aero.VortexSystem(surfaces, mesh)
        self.wing, self.tail = surfaces
        system = self.system
        self.tail_mask = np.arange(len(system.left)) >= system.surface_cuts[0]
        self.rhs_basis = -np.column_stack((np.ones(len(self.tail_mask)), self.tail_mask))
        self.response = solve(system.matrix, self.rhs_basis)
        self.bound_mid = (system.left + system.right) / 2
        self.bound_segment = system.right - system.left

    @staticmethod
    def forcing(alpha_deg, incidence_deg):
        wing, tail = np.sin(np.deg2rad([alpha_deg, alpha_deg + incidence_deg]))
        return np.array([wing, tail - wing])

    def evaluate(self, alpha_deg, incidence_deg, speed, cg, *, details=False):
        system = self.system
        stream, lift_axis = aero.wind_axes(alpha_deg)
        forcing = self.forcing(alpha_deg, incidence_deg)
        gamma = speed * (self.response @ forcing)
        panel_force = (aero.RHO * speed * gamma[:, None]) * np.cross(stream, self.bound_segment)
        panel_moment = np.cross(self.bound_mid - cg, panel_force)[:, 1]
        lifts = [float(part.sum()) for part in np.split(panel_force @ lift_axis, system.surface_cuts)]
        moments = [float(part.sum()) for part in np.split(panel_moment, system.surface_cuts)]
        qs = 0.5 * aero.RHO * speed**2 * self.wing.area
        result = {'CL': sum(lifts) / qs, 'Cm_cg': sum(moments) / (qs * self.wing.mac)}
        if not details:
            return result

        separate_gamma = np.split(gamma, system.surface_cuts)
        wake = [(lattice.te_edges, lattice.strip_gamma(part))
                for lattice, part in zip(system.lattices, separate_gamma, strict=True)]
        drag, _ = aero.trefftz_loads(wake, aero.RHO)
        total_drag = float(sum(part.sum() for part in drag))
        mirror_error = max(float(np.max(np.abs(block - block[:, ::-1])))
                           for lattice, part in zip(system.lattices, separate_gamma, strict=True)
                           for block in [part.reshape(lattice.chord_panels, lattice.span_panels)])
        rhs = speed * (self.rhs_basis @ forcing)
        return {**result, 'CDi': total_drag / qs, 'induced_drag_N': total_drag,
                'lift_N': sum(lifts), 'pitching_moment_cg_Nm': sum(moments),
                'wing_lift_N': lifts[0], 'tail_lift_N': lifts[1],
                'wing_pitching_moment_cg_Nm': moments[0], 'tail_pitching_moment_cg_Nm': moments[1],
                'max_normal_residual_over_U': float(np.max(np.abs(system.matrix @ gamma - rhs))) / speed,
                'max_mirror_gamma_error_over_peak': mirror_error / max(float(np.max(np.abs(gamma))), 1e-15)}

    def slopes(self, alpha_deg, incidence_deg, speed, cg):
        slopes = []
        for step in (SLOPE_STEP_DEG, SLOPE_STEP_DEG / 2):
            minus = self.evaluate(alpha_deg - step, incidence_deg, speed, cg)
            plus = self.evaluate(alpha_deg + step, incidence_deg, speed, cg)
            slopes.append({key: (plus[key] - minus[key]) / np.deg2rad(2 * step) for key in plus})
        refined = slopes[-1]
        return {'CL_alpha_fixed_i_per_rad': float(refined['CL']),
                'Cm_alpha_fixed_i_per_rad': float(refined['Cm_cg']),
                'static_margin_fixed_i_MAC': float(-refined['Cm_cg'] / refined['CL']),
                'static_slope_step_halving_max_abs_per_rad': max(float(abs(slopes[0][key] - refined[key]))
                                                                 for key in refined)}

    def trim(self, name, mass_g, speed, cg):
        weight = mass_g * 0.001 * aero.GRAVITY
        target_cl = weight / (0.5 * aero.RHO * speed**2 * self.wing.area)

        def residual(angles):
            state = self.evaluate(*angles, speed, cg)
            return np.array([state['CL'] - target_cl, state['Cm_cg']])

        fit = least_squares(residual, (0.0, 0.0), bounds=(-SOLVER_BOUND_DEG, SOLVER_BOUND_DEG),
                            ftol=1e-13, xtol=1e-13, gtol=1e-14)
        alpha, incidence = map(float, fit.x)
        state = self.evaluate(alpha, incidence, speed, cg, details=True)
        slopes = self.slopes(alpha, incidence, speed, cg)
        neutral_slopes = self.slopes(alpha, 0.0, speed, cg)
        residual_norm = float(np.linalg.norm(fit.fun, ord=np.inf))
        solved = bool(fit.success and residual_norm <= RESIDUAL_TOL)
        tail_angle = alpha + incidence
        angle_excess = {'alpha_over_screen': abs(alpha), 'tail_incidence_over_screen': abs(incidence),
                        'tail_geometric_aoa_over_screen': abs(tail_angle)}
        flags = [key for key, angle in angle_excess.items() if angle > ANGLE_SCREEN_DEG]
        angle_screen_pass = not flags
        reynolds = {f'Re_{tag}_{label}': aero.RHO * speed * chord / aero.MU
                    for tag, surface in (('wing', self.wing), ('tail', self.tail))
                    for label, chord in (('root', surface.root_chord_m), ('MAC', surface.mac),
                                         ('tip', surface.tip_chord_m))}
        if any(value < LOW_RE for value in reynolds.values()):
            flags.append('low_re_any_station')
        if not solved:
            flags.append('no_trim_inside_solver_bounds')
        stable = slopes['Cm_alpha_fixed_i_per_rad'] < 0 and slopes['CL_alpha_fixed_i_per_rad'] > 0
        if not stable:
            flags.append('not_statically_restoring_in_vlm')
        return {'case': name, 'mass_g': mass_g, 'speed_m_s': speed, 'cg_x_mm': float(cg[0] * 1000),
                'cg_y_mm': float(cg[1] * 1000), 'cg_z_mm': float(cg[2] * 1000), 'weight_N': weight,
                'target_CL': target_cl, 'alpha_deg': alpha, 'tail_incidence_deg': incidence,
                'tail_geometric_aoa_deg': tail_angle, 'trim_solved': solved, 'angle_screen_pass': angle_screen_pass,
                'fixed_incidence_statically_restoring': stable, 'solver_evaluations': fit.nfev,
                'trim_residual_inf': residual_norm, 'lift_error_N': state['lift_N'] - weight, **state, **slopes,
                'Cm_alpha_neutral_i_at_trim_alpha_per_rad': neutral_slopes['Cm_alpha_fixed_i_per_rad'],
                **reynolds, 'flags': flags}

    def direct_solve_check(self, row):
        alpha, incidence = row['alpha_deg'], row['tail_incidence_deg']
        speed = row['speed_m_s']
        angles = np.where(self.tail_mask, alpha + incidence, alpha)
        direct = solve(self.system.matrix, -speed * np.sin(np.deg2rad(angles)))
        reduced = speed * (self.response @ self.forcing(alpha, incidence))
        return float(np.max(np.abs(direct - reduced)) / max(float(np.max(np.abs(direct))), 1e-15))


def load_surfaces(baseline):
    names = [field.name for field in fields(aero.Surface)]
    surfaces = tuple(aero.Surface(**{name: row[name] for name in names}) for row in baseline['surfaces'])
    if surfaces != aero.SURFACES or any(row['incidence_deg'] != 0.0 or row['dihedral_deg'] != 0.0
                                        for row in baseline['surfaces']):
        raise ValueError('aero.json must match the neutral, zero-dihedral planforms in aero.py.')
    return surfaces


def verify_baseline(lattice, baseline):
    speed = baseline['conditions']['speed_m_s']
    cg = np.array(baseline['reference']['cg_assumed_xyz_m'])
    if speed != aero.SPEED or not np.array_equal(cg, aero.CG):
        raise ValueError('aero.json must match the speed and CG in aero.py for baseline verification.')
    max_stored, max_live = {}, {}
    stored_rows = [*baseline['polar'], baseline['level_lift_no_trim']]
    for stored in stored_rows:
        alpha = stored['alpha_deg']
        live, _, _ = lattice.system.evaluate(alpha)
        reduced = lattice.evaluate(alpha, 0.0, speed, cg, details=True)
        for key in live.keys() - {'alpha_deg'}:
            max_stored[key] = max(max_stored.get(key, 0.0), abs(reduced[key] - stored[key]))
            max_live[key] = max(max_live.get(key, 0.0), abs(reduced[key] - live[key]))
    if max((*max_stored.values(), *max_live.values())) > BASELINE_TOL:
        raise RuntimeError('Neutral-tail trim lattice disagrees with the validated aero baseline.')
    level = stored_rows[-1]
    return {'source': BASELINE.relative_to(ROOT).as_posix(), 'speed_m_s': speed, 'cg_xyz_m': cg.tolist(),
            'states_compared': len(stored_rows), 'absolute_tolerance_per_quantity': BASELINE_TOL,
            'max_abs_difference_vs_stored_by_quantity': dict(sorted(max_stored.items())),
            'max_abs_difference_vs_live_by_quantity': dict(sorted(max_live.items())),
            'neutral_tail_level_lift': {key: level[key] for key in ('assumed_mass_kg', 'alpha_deg', 'CL', 'Cm_cg')}}


def compare_meshes(medium, fine):
    values = {}
    for key in ('alpha_deg', 'tail_incidence_deg', 'tail_geometric_aoa_deg', 'tail_lift_N'):
        values[f'fine_minus_medium_{key}'] = fine[key] - medium[key]
    for key in ('CDi', 'CL_alpha_fixed_i_per_rad', 'Cm_alpha_fixed_i_per_rad'):
        values[f'fine_vs_medium_relative_{key}'] = abs(fine[key] - medium[key]) / max(abs(fine[key]), 1e-15)
    values['mesh_check_pass'] = (all(abs(values[f'fine_minus_medium_{key}']) <= ANGLE_MESH_TOL_DEG
                                    for key in ('alpha_deg', 'tail_incidence_deg', 'tail_geometric_aoa_deg'))
                                 and all(values[f'fine_vs_medium_relative_{key}'] <= RELATIVE_MESH_TOL
                                         for key in ('CDi', 'CL_alpha_fixed_i_per_rad', 'Cm_alpha_fixed_i_per_rad')))
    return values


def forcing_polars(lattices):
    rows = []
    for mesh_name, lattice in lattices.items():
        for forcing in ('alpha_at_neutral_tail', 'tail_incidence_at_zero_alpha'):
            for angle in FORCING_ANGLES_DEG:
                alpha, incidence = (angle, 0.0) if forcing == 'alpha_at_neutral_tail' else (0.0, angle)
                state = lattice.evaluate(alpha, incidence, 16.0, aero.CG, details=True)
                rows.append({'mesh': mesh_name, 'forcing': forcing, 'speed_m_s': 16.0, 'cg_x_mm': 12.0,
                             'alpha_deg': alpha, 'tail_incidence_deg': incidence, **state})
    return rows


def make_results(selected):
    baseline = json.loads(BASELINE.read_text(encoding='utf-8'))
    surfaces = load_surfaces(baseline)
    meshes = dict(zip(('medium', 'fine'), aero.MESHES[-2:], strict=True))
    lattices = {name: TrimLattice(surfaces, mesh) for name, mesh in meshes.items()}
    baseline_check = verify_baseline(lattices['fine'], baseline)
    cases = [('speed_mass_map', mass, speed, 12.0) for speed in (14.0, 16.0, 18.0)
             for mass in (70.0, 85.0, 100.0, 115.0)]
    cases.extend(('reference_cg_sweep', 95.0, 16.0, x_mm) for x_mm in (8.0, 12.0, 16.0))
    if selected is not None:
        cases.append(('selected', *selected))

    rows, mesh_results = [], []
    for name, mass, speed, x_mm in cases:
        cg = np.array([x_mm / 1000, aero.CG[1], aero.CG[2]])
        medium, fine = (lattice.trim(name, mass, speed, cg) for lattice in lattices.values())
        rows.append({**fine, **compare_meshes(medium, fine)})
        mesh_results.extend((medium, fine))

    reference = next(row for row in rows if row['case'] == 'reference_cg_sweep' and row['cg_x_mm'] == 12.0)
    force_rows = forcing_polars(lattices)
    if any(not row['trim_solved'] for row in mesh_results if row['case'] != 'selected'):
        raise RuntimeError('A required map or reference case failed to reach the trim residual tolerance.')
    if any(row['CDi'] < 0 for row in (*mesh_results, *force_rows)):
        raise RuntimeError('A trial returned negative total Trefftz induced drag.')
    direct = {name: lattice.direct_solve_check(reference) for name, lattice in lattices.items()}
    numeric_keys = ('max_normal_residual_over_U', 'max_mirror_gamma_error_over_peak')
    numerical = {key: max(row[key] for row in (*mesh_results, *force_rows)) for key in numeric_keys}
    if max((*numerical.values(), *direct.values())) > RESIDUAL_TOL:
        raise RuntimeError('Normal boundary, combined direct solve, or mirror check failed.')
    required = [row for row in rows if row['case'] != 'selected']
    mesh_keys = [key for key in reference if key.startswith(('fine_minus_medium_', 'fine_vs_medium_relative_'))]
    metadata = {
        'method': {'name': 'Coupled neutral-geometry wing/tail horseshoe VLM with fixed wake',
                   'boundary': 'Wing RHS/U = -sin(alpha); tail RHS/U = -sin(alpha + i_tail). The two circulation responses are solved at unit speed with whole-airframe and tail-only forcing; their linear combination reuses the neutral influence matrix.',
                   'actuator': 'Positive whole-stabilizer incidence i_tail increases tail nose-up incidence and tail normal freestream forcing. The CAD is at 0 degrees; no all-moving adjuster is modeled or known to exist.',
                   'trim': 'Bounded numerical zero of [CL - mass*g/(q*S), Cm_cg]. The incidence is locked when differentiating in alpha. Tail geometric AoA is alpha+i_tail before induced downwash.',
                   'loads': baseline['method']['force_and_moment'], 'induced_drag': baseline['method']['induced_drag'],
                   'limitations': [
                       'The design target is a one-piece integrated wing/main body. This lift model uses zero-thickness symmetric wing/tail chord planes; thicker shell does not change this inviscid model. Shell stiffness, connections, stress and structural strength need separate analysis.',
                       'No airframe body/frame, slots, connections, fins, rotor/propeller forces, propwash, wake roll-up, profile drag, separation, stall, transition, or dynamic stability. No thrust/drag balance. This is neither rotating CFD nor full viscous CFD.',
                       'Actual integrated all-up mass and CG must be measured; the 95 g / 16 m/s reference is an assumption. At wing chord Reynolds numbers around 30–50k and even lower tail values, real trim, drag and flight performance are unknown.',
                   ]},
        'reference': {**baseline['reference'], 'rho_kg_m3': aero.RHO, 'mu_Pa_s': aero.MU,
                      'gravity_m_s2': aero.GRAVITY, 'sideslip_deg': 0.0, 'thin_surfaces': baseline['surfaces']},
        'thresholds': {'angle_screen_deg': ANGLE_SCREEN_DEG, 'angle_screen_interpretation': 'Screen only, not a stall or actuator limit.',
                       'solver_bounds_deg_each': [-SOLVER_BOUND_DEG, SOLVER_BOUND_DEG],
                       'low_re_threshold_any_station': LOW_RE, 'coefficient_residual_inf': RESIDUAL_TOL,
                       'static_slope_finite_difference_step_deg': SLOPE_STEP_DEG / 2,
                       'mesh_angle_diff_deg': ANGLE_MESH_TOL_DEG, 'mesh_relative_diff': RELATIVE_MESH_TOL},
        'meshes': {name: {'panels': aero.mesh_definition(mesh), 'unknowns': len(lattices[name].system.left)}
                   for name, mesh in meshes.items()},
        'verification': {'baseline': baseline_check, 'original_analytical_checks': aero.analytical_checks(),
                         'combined_direct_gamma_max_relative_by_mesh': direct, **numerical,
                         'max_static_slope_step_halving_abs_per_rad': max(row['static_slope_step_halving_max_abs_per_rad']
                                                                        for row in mesh_results),
                         'max_required_trim_residual_inf_all_meshes': max(row['trim_residual_inf'] for row in mesh_results
                                                                         if row['case'] != 'selected'),
                         'all_required_cases_pass_mesh_check': all(row['mesh_check_pass'] for row in required),
                         'required_cases_max_abs_mesh_differences': {key: max(abs(row[key]) for row in required)
                                                                     for key in mesh_keys}},
        'runtime': {'python': python_version(), 'numpy': np.__version__, 'scipy': scipy.__version__},
        'reference_case': reference, 'cases': rows,
        'medium_cases': mesh_results[::2], 'forcing_polars_csv': 'forcing_polars.csv',
    }
    return metadata, force_rows


def write_csv(path, rows):
    with path.open('w', encoding='utf-8', newline='') as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows({**row, 'flags': ';'.join(row['flags'])} if 'flags' in row else row for row in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mass-g', type=float, help='Append a selected AUW case, keeping the standard maps.')
    parser.add_argument('--speed-m-s', type=float, default=16.0, help='Selected case speed (default 16).')
    parser.add_argument('--cg-x-mm', type=float, default=12.0, help='Selected case CG x (default 12).')
    args = parser.parse_args()
    selected = None
    if args.mass_g is not None:
        selected = (args.mass_g, args.speed_m_s, args.cg_x_mm)
        if not np.all(np.isfinite(selected)) or args.mass_g <= 0 or args.speed_m_s <= 0:
            parser.error('Selected mass and speed must be positive and finite; CG x must be finite.')
    elif (args.speed_m_s, args.cg_x_mm) != (16.0, 12.0):
        parser.error('--speed-m-s and --cg-x-mm require --mass-g.')

    report, polars = make_results(selected)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'trim.json').write_text(json.dumps(report, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    write_csv(OUT / 'trim_cases.csv', report['cases'])
    write_csv(OUT / 'forcing_polars.csv', polars)
    print(json.dumps({'artifact_directory': OUT.relative_to(ROOT).as_posix(),
                      'reference_case': report['reference_case'],
                      'selected_case': report['cases'][-1] if selected is not None else None,
                      'case_count': len(report['cases']), 'verification': report['verification']}, allow_nan=False))


if __name__ == '__main__':
    main()
