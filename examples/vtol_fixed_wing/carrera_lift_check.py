"""Inviscid wing and tail lift cross-check on the printed Carrera's loft stations."""

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.linalg import solve

from aero import RHO, analytical_checks, norm, wind_axes
from build import save_json
from carrera_case import load_print_mesh
from carrera_open_frame import TAIL, WING, foil_section


def lattice(table, start, end, span_count, chord_count, *, span_edges=None, chord_edges=None, fin=False):
    curve = PchipInterpolator(table[:, 0], table[:, 1:], axis=0)

    def point(span, fraction):
        lead, trail, height, thickness, camber = curve(abs(span)).T
        chord = trail - lead
        center, _ = foil_section(fraction, chord, height, thickness, camber)
        along = lead + chord * fraction
        return np.column_stack((along, center, span) if fin else (along, span, center)) / 1e3

    edge = (start + (end - start) * (1 - np.cos(np.linspace(0, np.pi, span_count + 1))) / 2
            if span_edges is None else np.asarray(span_edges))
    chord = ((1 - np.cos(np.linspace(0, np.pi, chord_count + 1))) / 2 if chord_edges is None else np.asarray(chord_edges))
    span_count, chord_count = len(edge) - 1, len(chord) - 1
    left, right = np.tile(edge[:-1], chord_count), np.tile(edge[1:], chord_count)
    span = (left + right) / 2
    bound = np.repeat(chord[:-1] + .25 * np.diff(chord), span_count)
    control = np.repeat(chord[:-1] + .75 * np.diff(chord), span_count)
    along = point(span, control + .0001) - point(span, control - .0001)
    across = point(right, control) - point(left, control)
    normal = np.cross(along, across)
    normal /= norm(normal)[:, None]
    return point(left, bound), point(right, bound), point(left, 1.), point(right, 1.), point(span, control), normal


def finite_velocity(points, start, end, normal):
    first = points[:, None, :] - start
    second = points[:, None, :] - end
    edge = end - start
    cross = np.cross(edge, first)
    square = np.einsum('...i,...i->...', cross, cross)
    projection = np.einsum('pvi,vi->pv', first / norm(first)[..., None] - second / norm(second)[..., None], edge)
    numerator = np.einsum('pvi,pi->pv', cross, normal) * projection
    return np.divide(numerator, 4 * np.pi * square, out=np.zeros_like(square), where=square > 1e-30)


def wake_normal(points, start, direction, normal):
    offset = points[:, None, :] - start
    cross = np.cross(direction, offset)
    square = np.einsum('...i,...i->...', cross, cross)
    alignment = np.einsum('pvi,i->pv', offset, direction) / norm(offset)
    numerator = np.einsum('pvi,pi->pv', cross, normal) * (1 + alignment)
    return np.divide(numerator, 4 * np.pi * square, out=np.zeros_like(square), where=square > 1e-30)


def self_check():
    reference = analytical_checks()['single_horseshoe_vertical_velocity_per_gamma_1_m']['analytical']
    center, left, right = np.asarray([[.75, 0., 0.]]), np.asarray([[.25, -1., 0.]]), np.asarray([[.25, 1., 0.]])
    normal, wake = np.asarray([[0., 0., 1.]]), np.asarray([1., 0., 0.])
    induced = (finite_velocity(center, left, right, normal) + wake_normal(center, right, wake, normal)
               - wake_normal(center, left, wake, normal)).item()
    if not np.isclose(induced, reference, rtol=1e-12):
        raise RuntimeError('Projected horseshoe check failed')
    return induced


def cases(grid, speed, center_mm, alpha):
    start, end = WING[[0, -1], 0]
    limit = TAIL[-1, 0]
    surfaces = [lattice(WING, -end, -start, *grid[0]), lattice(WING, start, end, *grid[0]),
                lattice(TAIL, -limit, limit, *grid[1])]
    left, right, trail_l, trail_r, points, normals = (np.concatenate(group) for group in zip(*surfaces, strict=True))
    if normals[:, 2].min() <= 0:
        raise RuntimeError('Invalid loft lattice surface normal')
    solid = (finite_velocity(points, left, right, normals) + finite_velocity(points, right, trail_r, normals)
             + finite_velocity(points, trail_l, left, normals))
    mirror = np.concatenate([start + np.arange(len(surface[0])).reshape(chord, span)[:, ::-1].ravel()
                             for surface, (span, chord), start in zip((surfaces[1], surfaces[0], surfaces[2]),
                             (grid[0], grid[0], grid[1]), (len(surfaces[0][0]), 0, 2 * len(surfaces[0][0])), strict=True)])
    center = np.asarray(center_mm) / 1e3
    lever = (left + right) / 2 - center
    tail_start = len(surfaces[0][0]) + len(surfaces[1][0])
    results = []
    for degrees in sorted({0., 3., 5., 7., 9., alpha, alpha - .25, alpha + .25}):
        stream, lift_axis = wind_axes(degrees)
        influence = solid + wake_normal(points, trail_r, stream, normals) - wake_normal(points, trail_l, stream, normals)
        rhs = -speed * (normals @ stream)
        gamma = solve(influence, rhs)
        residual = np.max(abs(influence @ gamma - rhs)) / speed
        symmetry = np.max(abs(gamma - gamma[mirror])) / max(np.max(abs(gamma)), 1e-10)
        if residual > 1e-9 or symmetry > 1e-8:
            raise RuntimeError(f'Projected lattice residual or symmetry audit failed at {degrees:g} degrees')
        force = (RHO * speed * gamma[:, None]) * np.cross(stream, right - left)
        lift = force @ lift_axis
        moment = np.cross(lever, force).sum(axis=0)[1]
        results.append({'alpha_deg': degrees, 'lift_N': float(lift.sum()), 'main_wing_lift_N': float(lift[:tail_start].sum()),
                        'tail_lift_N': float(lift[tail_start:].sum()), 'pitch_Nm_about_loaded_cg': float(moment),
                        'residual_over_freestream': float(residual), 'relative_mirror_error': float(symmetry)})
    return {'panel_counts': [len(surface[0]) for surface in surfaces], 'cases': results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--design', type=Path, required=True)
    parser.add_argument('--static-report', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--speed', type=float, default=14.)
    parser.add_argument('--alpha', type=float, default=7.)
    args = parser.parse_args(argv)
    if not np.isfinite([args.speed, args.alpha]).all() or not args.speed > 0 or abs(args.alpha) > 12:
        parser.error('Use positive freestream and an angle up to ±12 degrees.')
    _, facts = load_print_mesh(args.design)
    static = json.loads(args.static_report.read_text(encoding='utf-8'))
    if static['source_stl_sha256'] != facts['source_stl_sha256']:
        raise ValueError('The loaded CG comes from a different print STL.')
    center = static['cases'][-1]['mesh']['mass_distribution']['aircraft_cg_model_mm']
    check = self_check()
    rows = [cases(grids, args.speed, center, args.alpha) for grids in (((17, 4), (28, 4)), ((26, 6), (42, 6)))]
    before, fine = [{row['alpha_deg']: row for row in grid['cases']} for grid in rows]
    low, high = fine[args.alpha - .25], fine[args.alpha + .25]
    response = {name: (high[name] - low[name]) / np.deg2rad(.5) for name in ('lift_N', 'pitch_Nm_about_loaded_cg')}
    loads = fine[args.alpha]
    sensitivity = {name: abs(before[args.alpha][name] - loads[name]) / max(abs(loads[name]), scale)
                   for name, scale in (('lift_N', .01), ('pitch_Nm_about_loaded_cg', .0001))}
    weight = static['mass_g'] * .001 * 9.80665
    report = {**facts, 'method': 'Steady incompressible inviscid horseshoe lattice on the exact loft camber surfaces. '
              'Two wing halves retain the actual center gap; horizontal tail and wing loft heights are retained.',
              'speed_m_s': args.speed, 'comparison_alpha_deg': args.alpha, 'assumed_mass_g': static['mass_g'],
              'loaded_cg_model_mm': center, 'weight_N': weight, 'reference_horseshoe_vertical_influence': check,
              'rows': rows, 'relative_panel_refinement_change': sensitivity, 'local_derivative_per_rad': response,
              'limits': 'Lift and pitching tendency of wing and horizontal tail only. No drag, stall, propulsion, '
                        'separation, transition, fuselage rails, or gear loads. This is not validation of the viscous CFD.'}
    save_json(args.output, report)
    print(f'Wing + tail at {args.alpha:g} deg and {args.speed:g} m/s: {loads["lift_N"]:.3f} N vs {weight:.3f} N weight; '
          f'pitch {loads["pitch_Nm_about_loaded_cg"]:+.4f} N m, '
          f'lift panel-refinement delta {sensitivity["lift_N"]:.1%}.', flush=True)


if __name__ == '__main__':
    main()
