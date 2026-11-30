import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np


CFD = Path(__file__).resolve().parents[1] / 'examples' / 'vtol_fixed_wing'
sys.path.insert(0, str(CFD))
from carrera_cruise import compare_loads, cruise_screen, domain_for
from carrera_trim import checked_cfd, usable_hover_loads
from cfd_walls import grid_center_phase, surface_walls
from cruise_lbm import box_mesh
from cruise_opencl import DIRECTIONS, pair_is_due, prepare_walls


class CloudwingCFDTests(unittest.TestCase):
    origin = np.full(3, -6.5)
    shape = (13, 13, 13)

    def test_pair_sampler_uses_both_phases_inside_each_window(self):
        loads = np.tile([2.7, -1.3], 40)
        for start in (9, 10):
            for stride in (1, 3, 16):
                with self.subTest(start=start, stride=stride):
                    steps = np.flatnonzero([pair_is_due(step, stride) for step in range(65)]) + start
                    np.testing.assert_array_equal(steps, np.arange(start + 2, start + 65, stride))
                    np.testing.assert_allclose((loads[steps - 1] + loads[steps]) / 2, .7)

    def test_subcell_shell_respects_cavity_and_sums_zero_equilibrium_load(self):
        outer, faces = box_mesh((-2.4,) * 3, (2.4,) * 3)
        inner, _ = box_mesh((-2.1,) * 3, (2.1,) * 3)
        faces = np.concatenate([faces, faces[:, ::-1] + len(outer)])
        solid, subcell, _ = surface_walls(np.concatenate([outer, inner]), faces, np.zeros(len(faces), dtype=int),
                                          self.origin, 1., self.shape)
        self.assertFalse(solid.any())
        mask, links, offsets = prepare_walls(solid, subcell)
        self.assertEqual(len(links), 2 * len(subcell))

        interior = np.argwhere(np.all(abs(np.indices(self.shape) - 6) <= 2, axis=0))
        for direction_id, direction in enumerate(DIRECTIONS[1:], 1):
            outward = np.any(abs(interior + direction - 6) > 2, axis=1)
            exit_cell = interior[outward]
            flat = np.ravel_multi_index(exit_cell.T, self.shape)
            reflected = direction_id + (1 if direction_id & 1 else -1)
            self.assertTrue(np.all(mask.ravel()[flat] & (1 << reflected)))
            self.assertTrue(np.all(mask.ravel()[flat + offsets[direction_id]] & (1 << direction_id)))

        directions = DIRECTIONS[links[:, 1]]
        weight36 = np.where(abs(directions).sum(axis=1) == 1, 2, 1)
        impulse = directions * weight36[:, None]
        lever_twice = 2 * np.array(np.unravel_index(links[:, 0], self.shape)).T + 1 + directions - [8, 6, 10]
        np.testing.assert_array_equal(impulse.sum(axis=0), [0, 0, 0])
        np.testing.assert_array_equal(np.cross(lever_twice, impulse).sum(axis=0), [0, 0, 0])

    def test_subcell_wall_keeps_real_gap_and_handles_exact_ray_edges(self):
        left, faces = box_mesh((-2., -2., .2), (2., -.75, .4))
        right, _ = box_mesh((-2., .75, .2), (2., 2., .4))
        vertices = np.concatenate([left, right])
        faces = np.concatenate([faces, faces + len(left)])
        solid, subcell, _ = surface_walls(vertices, faces, np.repeat([0, 1], len(faces) // 2),
                                          self.origin, 1., self.shape)
        self.assertFalse(solid.any())
        mask, _, _ = prepare_walls(solid, subcell)
        self.assertFalse(mask[6, 6, 6] & (1 << 6))
        self.assertTrue(mask[6, 5, 6] & (1 << 6))
        self.assertTrue(mask[6, 7, 6] & (1 << 6))

    def test_grid_center_phase_keeps_span_mirrored(self):
        bounds = np.array([[-55.5, -144., -26.], [166., 144., 47.2]])
        for spacing in (3., 2.5):
            origin, shape = domain_for(bounds, spacing, (.25, .75))
            np.testing.assert_allclose(grid_center_phase(origin, spacing), [.25, 0., .75])
            self.assertAlmostEqual(origin[1] + (shape[1] // 2 + .5) * spacing, 0.)

    def test_farfield_changes_only_transverse_padding_and_not_grid_phase(self):
        bounds = np.array([[-53.4, -144., -26.], [166., 144., 47.2]])
        base, base_shape = domain_for(bounds, 3., (0., 0.))
        expanded, expanded_shape = domain_for(bounds, 3., (0., 0.), 1.6)
        self.assertEqual(base_shape[0], expanded_shape[0])
        self.assertTrue(np.all(np.asarray(expanded_shape[1:]) > base_shape[1:]))
        np.testing.assert_array_equal(grid_center_phase(base, 3.), grid_center_phase(expanded, 3.))

    def test_transition_uses_hover_force_without_unsteady_pitch(self):
        result = {'screening': {'with_frame': {'Fz_N': {'within_limits': True}, 'My_Nm': {'within_limits': False}}},
                  'window_coverage': {'within_limits': True}}
        self.assertEqual(usable_hover_loads(result), {'Fz_N': True, 'My_Nm': False})
        result['window_coverage']['within_limits'] = False
        self.assertEqual(usable_hover_loads(result), {'Fz_N': False, 'My_Nm': False})

    def test_trim_rejects_single_grid_previews(self):
        source = {'verified_input_sha256': {'frame_pa12.stl': 'digest'}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'report.json'
            path.write_text(json.dumps({'source': source, 'status': 'completed', 'solve_mode': 'preview'}), encoding='utf-8')
            for kind in ('Cruise', 'Hover', 'Refined cruise'):
                with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, 'single-grid preview'):
                    checked_cfd(path, source, kind)

    def test_trim_ignores_old_single_step_sampling(self):
        source = {'verified_input_sha256': {'frame_pa12.stl': 'digest'}}
        report = {'source': source, 'status': 'completed'}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'report.json'
            path.write_text(json.dumps(report), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'old single-step sampling'):
                checked_cfd(path, source, 'Cruise')
            report['sample_width_steps'] = 2
            path.write_text(json.dumps(report), encoding='utf-8')
            self.assertEqual(checked_cfd(path, source, 'Cruise'), report)

    def test_cruise_pitch_uses_dimensional_floor_and_reports_failure(self):
        name = 'nose_up_Nm'
        runs = [{'dx_mm': spacing, 'loads': {name: {'mean': mean, 'first_half_mean': mean, 'second_half_mean': mean}}}
                for spacing, mean in ((3., .0001), (2.5, -.0001))]
        pitch = compare_loads(runs, (name,))[name]
        self.assertFalse(pitch['within_screening_limits'])
        self.assertAlmostEqual(pitch['grid_pairs'][0]['delta_Nm'], -.0002)
        self.assertAlmostEqual(pitch['grid_pairs'][0]['relative_change'], .4)

    def test_stable_negative_drag_or_short_window_cannot_pass(self):
        run = {'dx_mm': 3., 'warmup_x_transits': 3.1, 'average_x_transits': 2.1,
               'loads': {'drag_N': {'mean': -1., 'first_half_mean': -1., 'second_half_mean': -1.}}}
        pair = [run, run | {'dx_mm': 2.5}]
        outcome = cruise_screen(pair, ('drag_N',), cloudwing=True)
        self.assertTrue(outcome['loads']['drag_N']['within_screening_limits'])
        self.assertFalse(outcome['within_screening_limits'])
        run['loads']['drag_N'] = {'mean': 1., 'first_half_mean': 1., 'second_half_mean': 1.}
        self.assertTrue(cruise_screen(pair, ('drag_N',), cloudwing=True)['within_screening_limits'])
        self.assertIsNone(cruise_screen([run], ('drag_N',), cloudwing=True)['within_screening_limits'])
        run['average_x_transits'] = .6
        self.assertFalse(cruise_screen(pair, ('drag_N',), cloudwing=True)['within_screening_limits'])


if __name__ == '__main__':
    unittest.main()
