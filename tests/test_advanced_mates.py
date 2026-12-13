"""Angle and limit mates are solved together with the rest of the assembly."""
import copy
import math
import unittest

import numpy as np

from genform import assembly_mates as mating
from tests.test_assembly_mates import entry, mate, world


def positioned(move=(0, 0, 0), turn=(0, 0, 0), mirror=False):
    return {'path': 'part', 'move': list(move), 'turn': list(turn), 'mirror': mirror}


def advanced(kind, part, base, first, second, **options):
    return dict(mate(part, base, first, second), kind=kind, **{key: value for key, value in options.items() if key not in ('value', 'flip')},
                value=options.get('value', 0), flip=options.get('flip', False))


class AdvancedSolve(unittest.TestCase):
    def solve(self, parts, rows, tables, known=None, **kwargs):
        before = copy.deepcopy(parts)
        poses, errors = mating.solve(parts, rows, tables, known or {}, **kwargs)
        self.assertEqual(parts, before)
        self.assertFalse(errors)
        return [dict(part, **poses.get(index, {})) for index, part in enumerate(parts)]

    def test_fixed_angle_changes_orientation_not_translation_and_can_flip(self):
        base = entry('plane', (0, 0, 5), (0, 0, 1), 'top')
        moving = entry('plane', (4, 5, 6), (0, 0, 1), 'face')
        parts = [positioned((1, 3, 0), (15, 9, 5)), positioned((6, -10, 18), mirror=True)]
        tables = {0: {0: base}, 1: {1: moving}}
        for flip in (False, True):
            with self.subTest(flip=flip):
                row = advanced('angle', 1, 0, moving, base, value='=tilt + 5', flip=flip)
                result = self.solve(parts, [row], tables, {'tilt': 40})
                self.assertEqual(result[1]['move'], parts[1]['move'])
                self.assertAlmostEqual(mating.measure(row, result, tables)[0], 45)
                dot = float(world(result[1], moving)[1] @ world(result[0], base)[1])
                self.assertAlmostEqual(math.degrees(math.acos(dot)), 135 if flip else 45)
        for value in (0, 180):
            row = advanced('angle', 1, 0, moving, base, value=value)
            result = self.solve([positioned(), positioned()], [row], tables)
            self.assertAlmostEqual(mating.measure(row, result, tables)[0], value)

    def test_concentric_end_face_and_limit_angle_share_one_pose(self):
        base_axis = entry('cylinder', (2, 3, 0), (0, 0, 1), 'base axis')
        pin_axis = entry('cylinder', (-2, 0, 0), (0, 0, 1), 'pin axis')
        cap = entry('plane', (0, 0, 8), (0, 0, 1), 'cap')
        end = entry('plane', (0, 0, 0), (0, 0, -1), 'end')
        stop = entry('plane', (0, 0, 0), (1, 0, 0), 'stop')
        vane = entry('plane', (0, 0, 0), (1, 0, 0), 'vane')
        rows = [mate(1, 0, pin_axis, base_axis), mate(1, 0, end, cap, gap=1),
                advanced('limit_angle', 1, 0, vane, stop, min=15, max=55)]
        tables = {0: dict(enumerate((base_axis, cap, stop))), 1: dict(enumerate((pin_axis, end, vane)))}
        parts = [positioned((4, -7, 2), turn=(15, 10, -17)), positioned((20, 15, 8), turn=(5, 7, 93))]
        result = self.solve(parts, rows, tables)
        self.assertAlmostEqual(mating.measure(rows[2], result, tables)[0], 55)
        for desired, expected in ((31, 31), (300, 55), (-20, 15)):
            result = self.solve(result, rows, tables, drive=(2, desired))
            self.assertAlmostEqual(mating.measure(rows[2], result, tables)[0], expected)
            self.assertAlmostEqual(mating.measure(rows[1], result, tables)[0], 1)
            first, axis = world(result[0], base_axis)
            last, pin = world(result[1], pin_axis)
            np.testing.assert_allclose(np.cross(axis, pin), 0, atol=1e-7)
            np.testing.assert_allclose(np.cross(axis, last - first), 0, atol=1e-7)
        inside = self.solve(result, rows, tables)
        self.assertEqual(result[1]['turn'], inside[1]['turn'])

    def test_signed_distance_preserves_in_plane_position_and_intersects_limits(self):
        cap = entry('plane', (0, 0, 8), (0, 0, 1), 'cap')
        bottom = entry('plane', (0, 0, 6), (0, 0, -1), 'bottom')
        top = entry('plane', (0, 0, 6), (0, 0, 1), 'top')
        side = entry('plane', (2, 0, 0), (1, 0, 0), 'side')
        guide = entry('plane', (-1, 0, 0), (-1, 0, 0), 'guide')
        tables = {0: {0: cap, 1: side}, 1: {0: bottom, 1: top, 2: guide}}
        base = positioned((8, 4, 7))
        for flip in (False, True):
            row = advanced('limit_distance', 1, 0, top if flip else bottom, cap, min='=-slide', max='=slide - 1', flip=flip)
            rows = [row, mate(1, 0, guide, side, gap=2)]
            result = self.solve([base, positioned((50, -13, 11))], rows, tables, {'slide': 4})
            self.assertEqual(result[1]['move'], [13, -13, 11])
            result = self.solve(result, rows, tables, {'slide': 4}, drive=(0, 70))
            self.assertEqual(result[1]['move'], [13, -13, 12])
            result = self.solve(result, rows, tables, {'slide': 4}, drive=(0, -70))
            self.assertEqual(result[1]['move'], [13, -13, 5])
        rows = [advanced('limit_distance', 1, 0, bottom, cap, min=-5, max=5),
                advanced('limit_distance', 1, 0, bottom, cap, min=3, max=12),
                advanced('limit_distance', 1, 0, guide, side, min=-2, max=2)]
        result = self.solve([base, positioned((20, -13, 50))], rows, tables)
        self.assertTrue(np.allclose(result[1]['move'], [13, -13, 14]))

    def test_two_nonparallel_angle_constraints_can_be_solved_without_a_joint(self):
        front = entry('plane', (0, 0, 0), (0, 1, 0), 'front')
        side = entry('plane', (0, 0, 0), (1, 0, 0), 'side')
        cap = entry('plane', (0, 0, 0), (0, 0, 1), 'cap')
        faces = dict(enumerate((front, side, cap)))
        tables = {0: faces, 1: faces}
        parts = [positioned(), positioned((10, 20, 25))]
        rows = [advanced('angle', 1, 0, cap, front, value=60), advanced('angle', 1, 0, cap, side, value=52)]
        result = self.solve(parts, rows, tables)
        for row in rows:
            self.assertAlmostEqual(mating.measure(row, result, tables)[0], row['value'], places=5)

    def test_invalid_intervals_conflict_and_existing_joint_do_not_move_the_group(self):
        cap = entry('plane', (0, 0, 8), (0, 0, 1), 'cap')
        end = entry('plane', (0, 0, 0), (0, 0, -1), 'end')
        tables = {part: {0: cap, 1: end} for part in range(3)}
        parts = [positioned(), positioned((0, 0, 13)), positioned((0, 0, 28))]
        invalid = [(advanced('limit_distance', 1, 0, end, cap, min=4, max=-1), '最小值'),
                   (advanced('limit_angle', 1, 0, end, cap, min=-1, max=42), '180'),
                   (advanced('limit_angle', 1, 0, end, cap, min='=not_defined', max=42), '表达式')]
        for row, message in invalid:
            poses, errors = mating.solve(parts, [row], tables, {})
            self.assertEqual(poses, {})
            self.assertIn(message, errors[0])
        allowed = advanced('limit_distance', 1, 0, end, cap, min=0, max=5)
        stacked = mate(2, 1, end, cap, gap=2)
        impossible = mate(1, 0, end, cap, gap=6)
        poses, errors = mating.solve(parts, [allowed, stacked, impossible], tables, {})
        self.assertEqual(poses, {})
        self.assertEqual(set(errors), {0, 1, 2})
        self.assertTrue(any('冲突' in message for message in errors.values()))
        poses, errors = mating.solve(parts, [allowed, stacked], tables, {}, motion_parts={2})
        self.assertEqual(poses, {})
        self.assertEqual(set(mating.advanced_members([allowed, stacked])), {0, 1, 2})
        self.assertEqual(errors, {0: mating.MOTION_CONFLICT, 1: mating.MOTION_CONFLICT})

    def test_drive_moves_connected_dependents_without_touching_other_groups(self):
        cap = entry('plane', (0, 0, 8), (0, 0, 1), 'cap')
        end = entry('plane', (0, 0, 0), (0, 0, -1), 'end')
        tables = {index: {0: cap, 1: end} for index in range(5)}
        parts = [positioned((0, 0, offset)) for offset in (0, 8, 18, 4, 20)]
        travel = advanced('limit_distance', 1, 0, end, cap, min=0, max=7)
        follower = mate(2, 1, end, cap, gap=2)
        unrelated = advanced('limit_distance', 4, 3, end, cap, min=5, max=1)
        poses, errors = mating.solve(parts, [travel, follower, unrelated], tables, {}, drive=(0, 6))
        self.assertEqual(errors, {})
        self.assertEqual(set(poses), {1, 2})
        self.assertEqual(poses[1]['move'], [0, 0, 14])
        self.assertEqual(poses[2]['move'], [0, 0, 24])
