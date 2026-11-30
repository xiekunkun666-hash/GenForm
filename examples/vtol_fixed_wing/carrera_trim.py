"""Screen short-nose Carrera cruise trim and a steady lift-transfer schedule."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from scipy.linalg import lu_factor, lu_solve
from scipy.optimize import least_squares

from aero import GRAVITY, MU, RHO, trefftz_loads, wind_axes
from analysis_job import CONTROL_PARTS, paired_cfd_sampling, trim_files
from build import save_json
from carrera_case import lift_centers, load_print_mesh, trim_mass_properties
from carrera_control import END_BEARING, END_GAP, section_moments
from carrera_lift_check import finite_velocity, lattice, self_check, wake_normal
from pusher import AXIS_Z


PROFILE_CD = .07


def subdivide(knots, size):
    edges = []
    for low, high in zip(knots[:-1], knots[1:], strict=True):
        count = max(2, round((high - low) / size))
        edges.extend(np.linspace(low, high, count, endpoint=False))
    return np.r_[edges, knots[-1]]


class LiftModel:
    def __init__(self, assembly, geometry, hinges, spacing, chord_count):
        tables = [np.asarray(geometry[name + '_stations']) for name in ('wing', 'tail', 'fin')]
        self.area, self.mac, _ = section_moments(tables[0])
        self.area *= 1e-6
        self.mac *= .001
        panels, controls, wake = [], [], []
        self.table_labels = ('wing_left', 'wing_right', 'tail_left', 'tail_right', 'fin')
        for table, key, joint in zip((tables[0], tables[0], tables[1], tables[1], tables[2]), CONTROL_PARTS[1:],
                                     assembly['joints'], strict=True):
            fin = key == 'rudder'
            side = -1 if key.endswith('left') else 1
            start = table[0, 0] if fin else 0.
            end = table[-1, 0]
            hinge = hinges[key]
            hinge_xyz = np.asarray(hinge['hinge_axis_xyz_mm'])
            step = (END_BEARING + END_GAP) / hinge['hinge_axis_length_mm']
            height_axis = 2 if fin else 1
            active = np.abs(hinge_xyz[:, height_axis])
            guard = np.diff(active).item() * step
            active += (guard, -guard)
            span_edges = subdivide(np.sort(np.array([start, *active, end]) * side), spacing)
            fraction = geometry['flaps'][key]['hinge_chord_fraction']
            chord_edges = subdivide((0., fraction, 1.), 1. / chord_count)
            panel = lattice(table, 0., 0., 0, 0, span_edges=span_edges, chord_edges=chord_edges, fin=fin)
            centers = abs((span_edges[:-1] + span_edges[1:]) / 2.)
            spans = (centers > active[0]) & (centers < active[1])
            chord = chord_edges[:-1] >= fraction - 1e-9
            controls.append((joint['axis'], np.outer(chord, spans).ravel()))
            panels.append(panel)
            strip_count = len(span_edges) - 1
            wake.append((np.vstack((panel[2][:strip_count], panel[3][strip_count-1])), strip_count))
        left, right, tl, tr, points, self.normals = (np.concatenate(block) for block in zip(*panels, strict=True))
        self.bound_mid, self.bound_length = (left + right) / 2., right - left
        self.panel_edges = np.cumsum([len(panel[0]) for panel in panels])[:-1]
        self.wake = wake
        self.controls = controls
        stream = np.array([1., 0., 0.])
        self.influence = (finite_velocity(points, left, right, self.normals) + finite_velocity(points, right, tr, self.normals)
                          + finite_velocity(points, tl, left, self.normals) + wake_normal(points, tr, stream, self.normals)
                          - wake_normal(points, tl, stream, self.normals))
        self.factors = lu_factor(self.influence)

    def evaluate(self, speed, alpha, elevator, cg_m, *, aileron=0., rudder=0., profile_cd=PROFILE_CD):
        stream, up = wind_axes(alpha)
        normals = self.normals.copy()
        offsets = np.r_[0, self.panel_edges, len(normals)]
        for index, (angle, (axis, mask)) in enumerate(zip((aileron, aileron, elevator, elevator, rudder), self.controls, strict=True)):
            if angle:
                index_set = offsets[index] + np.flatnonzero(mask)
                sections = normals[index_set]
                radians = np.deg2rad(angle)
                normals[index_set] = (sections * np.cos(radians) + np.cross(axis, sections) * np.sin(radians)
                                      + np.outer(sections @ axis, axis) * (1. - np.cos(radians)))
        rhs = -speed * (normals @ stream)
        gamma = lu_solve(self.factors, rhs)
        loads = (RHO * speed * gamma[:, None]) * np.cross(stream, self.bound_length)
        wake = [(edges, panel.reshape(-1, strips).sum(axis=0)) for (edges, strips), panel in
                zip(self.wake, np.split(gamma, self.panel_edges), strict=True)]
        drag, _ = trefftz_loads(wake, RHO)
        induced = max(0., sum(patch.sum() for patch in drag))
        return {'lift_N': float(loads.sum(axis=0) @ up), 'pitch_Nm': float(np.cross(self.bound_mid - cg_m, loads).sum(axis=0)[1]),
                'moments_xyz_Nm': np.cross(self.bound_mid - cg_m, loads).sum(axis=0).tolist(),
                'side_N': float(loads[:, 1].sum()), 'induced_drag_N': float(induced),
                'drag_N': float(induced + .5 * RHO * speed**2 * self.area * profile_cd),
                'body_z_aero_N': float(loads[:, 2].sum()),
                'surface_lift_N': dict(zip(self.table_labels, [float(group.sum()) for group in np.split(loads @ up, self.panel_edges)], strict=True)),
                'relative_boundary_residual': float(np.max(abs(self.influence @ gamma - rhs)) / speed)}

    def solve_cruise(self, speed, weight, cg_m, profile_cd=PROFILE_CD):
        tail_arm = AXIS_Z / 1000. - cg_m[2]

        def at(angles):
            alpha, elevator = angles
            state = self.evaluate(speed, alpha, elevator, cg_m, profile_cd=profile_cd)
            thrust = state['drag_N'] / np.cos(np.deg2rad(alpha))
            return state, thrust

        def residual(angles):
            alpha, _ = angles
            state, thrust = at(angles)
            return ((state['lift_N'] + thrust * np.sin(np.deg2rad(alpha)) - weight) / weight,
                    (state['pitch_Nm'] - thrust * tail_arm) / (weight * self.mac))

        answer = least_squares(residual, (6., 4.), bounds=((-6., -20.), (16., 20.)), gtol=1e-11)
        alpha, elevator = map(float, answer.x)
        state, thrust = at(answer.x)
        low, high = (self.evaluate(speed, alpha + delta, elevator, cg_m, profile_cd=profile_cd) for delta in (-.2, .2))
        dl, dm = (high[key] - low[key] for key in ('lift_N', 'pitch_Nm'))
        margin = -dm / (dl * self.mac)
        response = {}
        for key, axis in (('aileron', 0), ('rudder', 2)):
            states = [self.evaluate(speed, alpha, elevator, cg_m, **{key: sign * 3.}) for sign in (-1, 1)]
            response[f'{key}_moment_Nm_per_deg'] = (states[1]['moments_xyz_Nm'][axis] - states[0]['moments_xyz_Nm'][axis]) / 6.
        return {'speed_m_s': speed, 'alpha_deg': alpha, 'elevator_deg_trailing_edge_up': elevator, 'pusher_thrust_N': float(thrust),
                'residual': list(residual(answer.x)), 'mathematical_trim_found': bool(answer.success and max(abs(answer.fun)) < 1e-5),
                'static_margin_MAC': float(margin), 'neutral_point_x_mm': float(1000. * (cg_m[0] + margin * self.mac)),
                'screen_angles': abs(alpha) <= 9. and abs(elevator) <= 15., 'moment_response': response, **state}


def checked_cfd(path, source, kind):
    if path is None:
        return None
    data = json.loads(path.read_bytes())
    if data['status'] != 'completed' or data['source'].get('verified_input_sha256') != source['verified_input_sha256']:
        raise ValueError(f'{kind} report was not generated from this verified assembly.')
    if data.get('solve_mode') == 'preview':
        raise ValueError(f'{kind} is a single-grid preview; use a review report for trim.')
    if not paired_cfd_sampling(data):
        raise ValueError(f'{kind} uses old single-step sampling; rerun with adjacent-step sampling before trim.')
    return data


def usable_hover_loads(hover):
    if hover is None:
        return {'Fz_N': False, 'My_Nm': False}
    checks = hover['screening']['with_frame']
    coverage = hover.get('window_coverage', {}).get('within_limits', True)
    return {key: bool(coverage and checks[key]['within_limits']) for key in ('Fz_N', 'My_Nm')}


def lift_transfer(model, cruise, centers, cg_m, weight, hover):
    front_x, rear_x = centers[[0, 2], 0] / 1000. - cg_m[0]
    tail_arm = AXIS_Z / 1000. - cg_m[2]
    hover_force, hover_pitch = 0., 0.
    if hover is not None:
        measured = hover['runs']['with_frame'][-1]['loads']
        thrust = hover['vertical_force_from_disks_N']
        usable = usable_hover_loads(hover)
        hover_force = measured['Fz_N']['mean'] / thrust if usable['Fz_N'] else 0.
        hover_pitch = measured['My_Nm']['mean'] / thrust if usable['My_Nm'] else 0.
    rows = []
    for ratio in np.linspace(0., 1., 9):
        speed = ratio * cruise['speed_m_s']
        rotor_support = 1. - ratio**2
        elevator = ratio * cruise['elevator_deg_trailing_edge_up']
        download_factor = hover_force * (1 - ratio)
        total = weight * rotor_support / (1 + download_factor)
        if ratio:
            def at(angle):
                state = model.evaluate(speed, angle, elevator, cg_m)
                sin, cos = np.sin(np.deg2rad(angle)), np.cos(np.deg2rad(angle))
                tail = (state['drag_N'] + total * (1 + download_factor) * sin) / cos
                vertical = state['lift_N'] + total * (1 + download_factor) * cos + tail * sin
                return vertical, state['pitch_Nm'], tail

            answer = least_squares(lambda trial: [(at(trial[0])[0] - weight) / weight], (cruise['alpha_deg'],), bounds=(-6., 16.))
            alpha = float(answer.x[0])
            vertical, pitch, tail = at(alpha)
        else:
            alpha, vertical, pitch, tail = 0., weight, 0., 0.
        before_rotors = pitch - tail * tail_arm + hover_pitch * (1 - ratio) * total
        rear = (before_rotors - front_x * total) / (rear_x - front_x)
        front = total - rear
        residual = before_rotors - rear_x * rear - front_x * front
        rows.append({'speed_m_s': float(speed), 'alpha_deg': alpha, 'elevator_deg': float(elevator), 'rear_per_motor_N': float(rear / 2),
                     'front_per_motor_N': float(front / 2), 'pusher_thrust_N': float(tail), 'wing_lift_fraction_command': float(ratio**2),
                     'vertical_residual_N': float(vertical - weight), 'pitch_residual_Nm': float(residual),
                     'within_nonnegative_screen': bool(min(front, rear, tail) >= -.001 and abs(vertical-weight) <= .003
                                                       and abs(alpha) <= 9. and abs(elevator) <= 15.)})
    return rows


def compare_viscous(cruise, refined, trimmed, weight, cg_z_mm):
    if cruise is None:
        return None
    conditions = [cruise['speed_m_s'], cruise['alpha_deg'], cruise['elevator_deg_trailing_edge_up']]
    matching = bool(np.allclose(conditions, [trimmed['speed_m_s'], trimmed['alpha_deg'],
                                             trimmed['elevator_deg_trailing_edge_up']], atol=.05, rtol=0.))
    runs = sorted(cruise['runs'] + (refined['runs'] if refined is not None else []), key=lambda run: -run['dx_mm'])
    rows = []
    sin, cos = np.sin(np.deg2rad(conditions[1])), np.cos(np.deg2rad(conditions[1]))
    for run in runs:
        loads = run['loads']
        tail = loads['drag_N']['mean'] / cos
        rows.append({'dx_mm': run['dx_mm'], 'lift_N': loads['lift_N']['mean'], 'drag_N': loads['drag_N']['mean'],
                     'pitch_Nm': loads['nose_up_Nm']['mean'], 'pusher_to_balance_drag_N': float(tail),
                     'vertical_residual_N': float(loads['lift_N']['mean'] + tail * sin - weight),
                     'pitch_residual_Nm': float(loads['nose_up_Nm']['mean'] - tail * (AXIS_Z - cg_z_mm) / 1000.)})
    signs_differ = min(row['lift_N'] for row in rows) < 0. < max(row['lift_N'] for row in rows)
    return {'speed_m_s': conditions[0], 'alpha_deg': conditions[1], 'elevator_deg_trailing_edge_up': conditions[2],
            'tested_at_thin_surface_trim_point': matching, 'grids': rows, 'lift_changes_sign_across_grids': signs_differ,
            'base_double_grid_screen_passed': cruise['within_screening_limits'],
            'supports_thin_surface_lift_handoff': bool(matching and not signs_differ and cruise['within_screening_limits']
                                                       and all(abs(row['vertical_residual_N']) <= .05 * weight for row in rows))}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--design', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--speed', type=float, default=19.)
    parser.add_argument('--hover-report', type=Path)
    parser.add_argument('--cruise-report', type=Path)
    parser.add_argument('--refined-cruise-report', type=Path)
    args = parser.parse_args(argv)
    if not np.isfinite(args.speed) or not 12. <= args.speed <= 30. or args.output.exists():
        parser.error('Use 12–30 m/s and a new report path.')
    _, source = load_print_mesh(args.design, include_controls=True)
    mass, cg, _ = trim_mass_properties(source)
    centers = lift_centers(source)
    cg_m, weight = cg / 1000., mass / 1000. * GRAVITY
    assembly, report = [json.loads((args.design / name).read_bytes()) for name in trim_files(args.design)[1:]]
    hover = checked_cfd(args.hover_report, source, 'Hover')
    cfd_cruise = checked_cfd(args.cruise_report, source, 'Cruise')
    refined = checked_cfd(args.refined_cruise_report, source, 'Refined cruise')
    if hover is not None and (not np.isclose(hover['mass_g'], mass) or not np.allclose(hover['cg_xyz_mm'], cg, atol=.002)):
        raise ValueError('Hover and trim use different takeoff mass or CG.')
    conditions = ('speed_m_s', 'alpha_deg', 'elevator_deg_trailing_edge_up')
    if refined is not None and (cfd_cruise is None or any(refined[key] != cfd_cruise[key] for key in conditions)):
        raise ValueError('The refined cruise case must have the same velocity and angles as the base two grids.')
    reference = self_check()
    grids = []
    for spacing, chords in ((11., 4), (7.5, 6)):
        model = LiftModel(assembly, report['flight_geometry'], report['surface_hinges'], spacing, chords)
        trimmed = model.solve_cruise(args.speed, weight, cg_m)
        grids.append({'panels': len(model.normals), 'case': trimmed})
    fine = grids[-1]['case']
    schedule = lift_transfer(model, fine, centers, cg_m, weight, hover)
    delta = {key: fine[key] - grids[0]['case'][key] for key in ('alpha_deg', 'elevator_deg_trailing_edge_up', 'static_margin_MAC')}
    matches = compare_viscous(cfd_cruise, refined, fine, weight, cg[2])
    if matches is not None:
        limit = .05 * weight * model.mac
        matches['pitch_residual_limit_Nm'] = float(limit)
        matches['supports_thin_surface_lift_handoff'] = bool(
            matches['supports_thin_surface_lift_handoff'] and (refined is None or refined['within_screening_limits'])
            and all(abs(row['pitch_residual_Nm']) <= limit for row in matches['grids']))
    hover_use = usable_hover_loads(hover)
    reports = {key: hashlib.sha256(path.read_bytes()).hexdigest() for key, path in
               (('hover', args.hover_report), ('cruise', args.cruise_report),
                ('refined_cruise', args.refined_cruise_report)) if path is not None}
    save_json(args.output, {'status': 'completed', 'source': source['verified_input_sha256'], 'anchor_reports_sha256': reports,
                            'mass_g': mass, 'cg_xyz_mm': cg.tolist(), 'weight_N': weight,
                            'method': 'Loft camber vortex lattice with small-deflection boundary normals, steady lift-transfer equilibrium.',
                            'analytical_check': reference, 'profile_CD_assumed': PROFILE_CD, 'reynolds_MAC': RHO * args.speed * model.mac / MU,
                            'grids': grids, 'fine_minus_coarse': delta,
                            'reference_cruise': fine, 'cruise_viscous_cross_check': matches,
                            'hover_download_used': hover_use['Fz_N'], 'hover_cfd_loads_used': hover_use, 'lift_transfer': schedule,
                            'hover_force_grid_check': hover['screening']['with_frame']['Fz_N'] if hover is not None else None,
                            'hover_moment_grid_check': hover['screening']['with_frame']['My_Nm'] if hover is not None else None,
                            'limitations': ['Linearized control boundary uses neutral lattice and +X wake: no separation, hinge gap, moving wake or true rotor blades.',
                                            'Steady schedule only, not a time-domain transition, motor capacity, control-law or dynamic stability result.',
                                            'Hover interference, when available, is linearly reduced with speed and scaled with total rotor thrust; not coupled flow.']})
    print(f'{args.speed:g} m/s | alpha {fine["alpha_deg"]:.2f}° | elevator-up {fine["elevator_deg_trailing_edge_up"]:.2f}° | '
          f'static margin {fine["static_margin_MAC"]:.1%} | trim residual {max(map(abs, fine["residual"])):.2g}', flush=True)
    print(f'定常过渡：{sum(row["within_nonnegative_screen"] for row in schedule)}/{len(schedule)} 个速度点满足简化力平衡。'
          + ('巡航流场仍未支持末端切换。' if matches and not matches['supports_thin_surface_lift_handoff'] else ''), flush=True)


if __name__ == '__main__':
    main()
