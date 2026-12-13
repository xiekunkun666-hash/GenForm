"""Exact face mates, preview, references that survive reload, and legacy compatibility."""
import copy
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PySide6.QtGui import QGuiApplication

from genform import assembly_mates as mating
from genform.app import AppController
from genform.kernel import assembly
from genform.session import Session, SyncBuilder
from tests.test_assembly_parts import Files
from tests.test_assembly_tree import FakeViewport
from tests.test_features import Part
from tests.test_import import _write


def entry(kind, point, axis, name):
    return {'kind': kind, 'point': point, 'axis': axis, 'ref': {'geometry': name}}


def mate(part, base, first, second, gap=0, flip=False):
    return {'kind': first['kind'], 'part': part, 'to': base, 'face': first['ref'], 'target': second['ref'],
            'value': gap, 'flip': flip}


def world(part, face):
    turn, move = mating.pose(part)
    return turn @ face['point'] + move, turn @ face['axis']


class Solve(unittest.TestCase):
    def test_rotation_agrees_with_kernel_with_and_without_mirror(self):
        for turn in ([22, -90, 13], [-18, 90, 65], [40, 123, -17]):
            for mirror in (True, False):
                data = {'turn': turn, 'move': [10, 20, 15], 'mirror': mirror}
                expected, origin = assembly._matrix(**data)
                actual, center = mating.pose(data)
                np.testing.assert_allclose(actual, expected, atol=1e-12)
                np.testing.assert_allclose(center, origin, atol=1e-12)
                np.testing.assert_allclose(mating.rotation(mating._angles(mating.rotation(turn))), mating.rotation(turn), atol=1e-12)

    def test_two_offset_axes_also_set_the_roll(self):
        base_first = entry('cylinder', (5, 4, 7), (0, 0, 1), 'base_a')
        base_second = entry('cylinder', (5, 14, 7), (0, 0, 1), 'base_b')
        move_first = entry('cylinder', (0, 0, 0), (0, 0, 1), 'shaft_a')
        move_second = entry('cylinder', (10, 0, 0), (0, 0, 1), 'shaft_b')
        parts = [{'path': 'base', 'move': [0, 0, 0], 'turn': [0, 0, 0]},
                 {'path': 'shafts', 'move': [3, 9, 26], 'turn': [0, 0, 0]}]
        tables = {0: {1: base_first, 2: base_second}, 1: {3: move_first, 4: move_second}}
        rows = [mate(1, 0, move_first, base_first), mate(1, 0, move_second, base_second)]
        poses, errors = mating.solve(parts, rows, tables, {})
        self.assertEqual(errors, {})
        np.testing.assert_allclose(poses[1]['move'], [5, 4, 26], atol=1e-10)
        np.testing.assert_allclose(poses[1]['turn'], [0, 0, 90], atol=1e-10)

    def test_chained_mates_are_resolved_in_dependency_order(self):
        upper = entry('plane', (0, 0, 4), (0, 0, 1), 'upper')
        lower = entry('plane', (0, 0, 0), (0, 0, -1), 'lower')
        parts = [{'path': str(index), 'move': [index, 2 * index, 0], 'turn': [0, 0, 0]} for index in range(3)]
        tables = {index: {0: upper, 1: lower} for index in range(3)}
        rows = [mate(2, 1, lower, upper, 2), mate(1, 0, lower, upper, 1)]
        poses, errors = mating.solve(parts, rows, tables, {})
        self.assertEqual(errors, {})
        np.testing.assert_allclose(poses[1]['move'], [1, 2, 5])
        np.testing.assert_allclose(poses[2]['move'], [2, 4, 11])
        poses, errors = mating.solve(parts, [*rows, mate(0, 2, lower, upper)], tables, {})
        self.assertEqual(poses, {})
        self.assertEqual(set(errors), {0, 1, 2})
        self.assertTrue(all('循环' in error for error in errors.values()))

    def test_ambiguous_reference_and_conflict_do_not_change_group(self):
        upper = entry('plane', (0, 0, 4), (0, 0, 1), 'upper')
        lower = entry('plane', (0, 0, 1), (0, 0, -1), 'lower')
        parts = [{'path': str(index), 'move': [0, 0, 13], 'turn': [0, 0, 0]} for index in range(2)]
        tables = {0: {0: upper, 2: upper}, 1: {1: lower}}
        rows = [mate(1, 0, lower, upper)]
        poses, errors = mating.solve(parts, rows, tables, {})
        self.assertEqual(poses, {})
        self.assertIn('重选', errors[0])
        del tables[0][2]
        poses, errors = mating.solve(parts, [*rows, mate(1, 0, lower, upper, 5)], tables, {})
        self.assertEqual(poses, {})
        self.assertIn('冲突', errors[1])
        self.assertEqual(parts[1]['move'], [0, 0, 13])


class AssemblyMates(unittest.TestCase):
    def setUp(self):
        self.qt = QGuiApplication.instance() or QGuiApplication([])
        self.files = Files(self)
        self.folder = Path(self.files.folder.name)
        settings = patch.dict(os.environ, {'GENFORM_SETTINGS': str(self.folder / 'settings.json'),
                                           'GENFORM_CACHE': str(self.folder / 'cache')})
        settings.start()
        self.addCleanup(settings.stop)
        self.app = AppController(Session())
        self.view = self.app.viewport = FakeViewport()
        self.app.newOf('assembly')
        self.sim = self.app.sim

    def face(self, index, kind='plane', cap=None):
        return next((index, number) for number, item in self.sim._face_tables()[index].items() if item['kind'] == kind
                    and (cap is None or item['ref'].get('support', {}).get('cap') == cap))

    def pick(self, *faces):
        for identifier in faces:
            self.app._on_picked('part_face', identifier, False)

    def plate_pair(self):
        base = self.files.block('base')
        loose = self.files.block('loose', cx=4, z=3, w=10, h=10, d=5)
        self.sim.addParts([base, loose])
        self.sim.placePart(1, 'move', 0, '17')
        self.sim.placePart(1, 'move', 1, '-9')
        self.sim.placePart(1, 'move', 2, '35')
        return base, loose

    def cylinder(self, name, radius, cx, cy, length):
        part = Part(self)
        sketch = part.sketch({'type': 'circle', 'cx': cx, 'cy': cy, 'r': radius})
        part.do('extrude', sketch=sketch, distance=length)
        path = str(self.folder / f'{name}.gform')
        part.session.document.save(path)
        return path

    def commit(self, first, second, gap='0'):
        self.sim.startFaceMate()
        self.assertTrue(self.sim.faceMate['active'])
        self.pick(first, second)
        if gap != '0':
            self.sim.setFaceMate('value', gap)
        self.assertTrue(self.sim.faceMate['canApply'], self.sim.faceMate)
        self.app.enterKey()
        self.assertFalse(self.sim.faceMate['active'])

    def preview_mesh(self, index):
        return next(mesh for mesh in self.view.extras if mesh['pick'] == index)

    def draft(self, kind, first, second, **fields):
        self.sim.startFaceMate()
        self.pick(first, second)
        self.sim.setFaceMate('kind', kind)
        for field, text in fields.items():
            self.sim.setFaceMate(field, text)

    def test_distance_limit_preview_slider_and_reload_after_part_edit(self):
        base, _ = self.plate_pair()
        self.sim.setParam('stroke', '12')
        bottom, top = self.face(1, cap='start'), self.face(0, cap='end')
        self.draft('limit_distance', bottom, top, min='-2', max='=stroke')
        self.assertTrue(self.sim.faceMate['canApply'])
        self.assertEqual(self.sim._parts[1]['move'], [17, -9, 35])
        self.assertAlmostEqual(self.preview_mesh(1)['low'][2], 22)
        self.sim.setFaceMate('min', '13')
        self.app.enterKey()
        self.assertFalse(self.sim.mates)
        self.assertIn('最小值', self.sim.faceMate['error'])
        self.assertAlmostEqual(self.preview_mesh(1)['low'][2], 38)
        self.sim.setFaceMate('min', '-2')
        self.app.enterKey()
        self.assertEqual(self.sim.mates[0]['range'], {'min': -2, 'max': 12, 'value': 12})

        vertices = self.preview_mesh(1)['verts']
        with patch.object(self.app.session, 'query', side_effect=AssertionError('Moving a mate should reuse the meshes')):
            for requested, actual in ((6, 6), (120, 12), (-90, -2)):
                self.sim.driveFaceLimit(0, requested)
                self.assertAlmostEqual(self.sim.mates[0]['range']['value'], actual)
                self.assertAlmostEqual(self.preview_mesh(1)['low'][2], 10 + actual)
                self.assertIs(self.preview_mesh(1)['verts'], vertices)

        path = self.folder / 'travel.gasm'
        self.sim.saveAssembly(str(path))
        self.assertFalse(self.sim.dirty)
        saved = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual((saved['mates'][0]['min'], saved['mates'][0]['max']), (-2, '=stroke'))
        self.assertEqual(saved['parts'][1]['move'], [17, -9, 5])
        self.app.openDocument(str(path))
        self.assertAlmostEqual(self.sim.mates[0]['range']['value'], -2)
        self.sim.editFaceMate(0)
        self.assertEqual(self.sim.faceMate['max'], '=stroke')
        self.sim.setFaceMate('max', '=stroke/2')
        self.app.escape()
        self.assertEqual(self.sim._mates[0]['max'], '=stroke')
        self.assertFalse(self.sim.dirty)

        source = Path(base)
        data = json.loads(source.read_text(encoding='utf-8'))
        next(row for row in data['features'] if row['type'] == 'extrude')['params']['distance'] = 18
        source.write_text(json.dumps(data), encoding='utf-8')
        self.app.openDocument(str(path))
        self.assertEqual(self.sim.mates[0]['error'], '')
        self.assertAlmostEqual(self.sim.mates[0]['range']['value'], -2)
        self.assertAlmostEqual(self.preview_mesh(1)['low'][2], 16)

    def test_angle_limit_keeps_settings_when_reselecting_and_switching_types(self):
        self.plate_pair()
        self.sim.setParam('tilt', '50')
        faces = (self.face(1, cap='end'), self.face(0, cap='end'))
        self.draft('angle', *faces, value='=tilt', flip='true')
        self.assertTrue(self.sim.faceMate['canApply'])
        self.sim.setFaceMate('value', '181')
        self.assertIn('180', self.sim.faceMate['error'])
        self.sim.setFaceMate('value', '=tilt')
        self.app.enterKey()
        self.assertEqual(self.sim.mates[0]['value'], '=tilt')
        self.assertEqual(self.sim.mates[0]['unit'], '°')
        self.assertAlmostEqual(mating.measure(self.sim._mates[0], self.sim._parts, self.sim._face_tables())[0], 50)
        initial_move = self.sim._parts[1]['move'][:]
        self.sim.editFaceMate(0)
        self.sim.setFaceMate('kind', 'limit_angle')
        self.sim.setFaceMate('min', '30')
        self.sim.setFaceMate('max', '=tilt + 20')
        self.sim.setFaceMate('kind', 'angle')
        self.assertEqual(self.sim.faceMate['value'], '=tilt')
        self.sim.setFaceMate('kind', 'limit_angle')
        self.sim.resetFaceMatePicks()
        self.pick(*faces)
        self.assertTrue(self.sim.faceMate['canApply'])
        self.assertEqual((self.sim.faceMate['kind'], self.sim.faceMate['max'], self.sim.faceMate['flip']), ('limit_angle', '=tilt + 20', True))
        self.app.enterKey()
        for requested, actual in ((100, 70), (44, 44), (0, 30)):
            self.sim.driveFaceLimit(0, requested)
            self.assertAlmostEqual(mating.measure(self.sim._mates[0], self.sim._parts, self.sim._face_tables())[0], actual)
            self.assertEqual(self.sim._parts[1]['move'], initial_move)
        path = self.folder / 'angle-stop.gasm'
        self.sim.saveAssembly(str(path))
        self.app.openDocument(str(path))
        self.assertAlmostEqual(self.sim.mates[0]['range']['value'], 30)

    def test_overlapping_limit_and_position_formula_keep_last_valid_pose(self):
        self.plate_pair()
        faces = (self.face(1, cap='start'), self.face(0, cap='end'))
        for low, high in (('0', '12'), ('2', '4')):
            self.draft('limit_distance', *faces, min=low, max=high)
            self.app.enterKey()
        path = self.folder / 'overlap.gasm'
        self.sim.saveAssembly(str(path))
        old = copy.deepcopy(self.sim._parts)
        self.sim.driveFaceLimit(0, 9)
        self.assertIn('冲突', self.sim.mates[0]['driveError'])
        self.assertFalse(self.sim.dirty)
        self.assertEqual(old, self.sim._parts)
        self.sim.driveFaceLimit(0, 3)
        for item in self.sim.mates:
            self.assertAlmostEqual(item['range']['value'], 3)
            self.assertEqual(item['driveError'], '')
        self.sim.placePart(1, 'move', 2, '=10')
        old = copy.deepcopy(self.sim._parts)
        self.sim.driveFaceLimit(0, 4)
        self.assertIn('表达式', self.sim.mates[0]['driveError'])
        self.assertEqual(old, self.sim._parts)

    def test_real_hinge_limits_keep_the_pin_and_end_faces_aligned(self):
        def hinge(name, center, radius, height):
            part = Part(self)
            pin = part.sketch({'type': 'circle', 'cx': center, 'cy': 0, 'r': radius})
            part.do('extrude', sketch=pin, distance=height)
            tab = part.sketch({'type': 'rect', 'cx': center + radius + 1, 'cy': 0, 'w': 6, 'h': 2})
            part.do('extrude', sketch=tab, distance=2)
            target = str(self.folder / f'{name}.gform')
            part.session.document.save(target)
            return target

        def planar(index, direction, height=None):
            return next((index, face) for face, entry in self.sim._face_tables()[index].items()
                        if entry['kind'] == 'plane' and np.allclose(entry['axis'], direction)
                        and (height is None or abs(entry['point'][2] - height) < 1e-6))

        self.sim.addParts([hinge('mount', 5, 4, 8), hinge('lever', -3, 2, 6)])
        self.sim.placePart(0, 'turn', 0, '20')
        self.sim.placePart(1, 'turn', 2, '30')
        self.sim.placePart(1, 'move', 2, '16')
        self.commit(self.face(1, 'cylinder'), self.face(0, 'cylinder'))
        self.commit(planar(1, (0, 0, -1), 0), planar(0, (0, 0, 1), 8), '1')
        self.draft('limit_angle', planar(1, (1, 0, 0)), planar(0, (1, 0, 0)), min='15', max='65')
        self.assertTrue(self.sim.faceMate['canApply'], self.sim.faceMate)
        self.app.enterKey()
        tables = self.sim._face_tables()
        concentric, end, limit = self.sim._mates
        pin, mount = (tables[index][mating.face_id(tables[index], concentric[key])]
                      for index, key in ((1, 'face'), (0, 'target')))
        for requested, actual in ((40, 40), (90, 65), (5, 15)):
            self.sim.driveFaceLimit(2, requested)
            self.assertAlmostEqual(mating.measure(limit, self.sim._parts, tables)[0], actual)
            self.assertAlmostEqual(mating.measure(end, self.sim._parts, tables)[0], 1)
            mount_pos, axis = world(self.sim._parts[0], mount)
            pin_pos, pin_axis = world(self.sim._parts[1], pin)
            np.testing.assert_allclose(np.cross(axis, pin_axis), 0, atol=1e-8)
            np.testing.assert_allclose(np.cross(axis, pin_pos - mount_pos), 0, atol=1e-8)

    def test_joint_conflicts_are_rejected_on_either_edit_path_or_reload(self):
        self.plate_pair()
        self.sim.addParts([self.files.block('unrelated')])
        self.sim.addJoint(1)
        faces = (self.face(1, cap='start'), self.face(0, cap='end'))
        self.draft('limit_distance', *faces)
        self.assertIn('运动副', self.sim.faceMate['error'])
        self.assertFalse(self.sim.faceMate['canApply'])
        self.app.escape()
        self.sim.deleteJoint(0)
        self.draft('limit_distance', *faces)
        self.app.enterKey()
        self.sim.addJoint(1)
        self.assertFalse(self.sim.joints)
        self.sim.addJoint(2)
        self.sim.pickJointParts(0)
        self.sim.selectPart(1)
        self.assertEqual(self.sim.joints[0]['partIndices'], [2])
        self.sim.pickJointParts(0)
        self.sim.setJoint(0, 35)
        self.assertIn('swing', self.sim._posed_parts()[2])
        self.assertNotIn('swing', self.sim._posed_parts()[1])

        path = self.folder / 'joint-conflict.gasm'
        self.sim.saveAssembly(str(path))
        data = json.loads(path.read_text(encoding='utf-8'))
        data['joints'][0]['parts'].append(1)
        path.write_text(json.dumps(data), encoding='utf-8')
        self.app.openDocument(str(path))
        self.assertIn('运动副', self.sim.mates[0]['error'])
        self.assertTrue(self.sim.joints[0]['blocked'])
        self.assertIsNone(self.sim.joint_axis(1))
        old = copy.deepcopy(self.sim._parts)
        self.sim.playMotion()
        self.sim.scrubMotion(1.8)
        self.sim.setJoint(0, 20)
        self.assertFalse(self.sim.motion['playing'])
        self.assertFalse(any('swing' in part for part in self.sim._posed_parts()))
        self.assertEqual(old, self.sim._parts)
        self.sim.deleteJoint(0)
        self.assertEqual(self.sim.mates[0]['error'], '')
        self.assertAlmostEqual(self.sim.mates[0]['range']['value'], 10)

    def test_preview_plane_and_flip_cancel_and_commit_without_meshing_again(self):
        self.plate_pair()
        file = str(self.folder / 'plates.gasm')
        self.sim.saveAssembly(file)
        prior = copy.deepcopy(self.sim._parts)
        top, bottom = self.face(0, cap='end'), self.face(1, cap='start')
        before = self.preview_mesh(1)['verts']
        self.sim.startFaceMate()
        self.pick(top, bottom)
        self.assertTrue(self.sim.faceMate['canApply'])
        self.assertEqual(self.sim._mate_draft['picks'], [bottom, top])
        self.sim.setFaceMate('value', '6')
        preview = self.preview_mesh(1)
        self.assertIs(preview['verts'], before)
        self.assertLess(preview['alpha'], 1.0)
        self.assertAlmostEqual(preview['low'][2], 16.0)
        self.assertFalse(self.sim.dirty)
        self.sim.setFaceMate('flip', 'true')
        self.assertAlmostEqual(self.preview_mesh(1)['high'][2], 16.0)
        self.assertEqual(prior, self.sim._parts)
        self.app.escape()
        self.assertFalse(self.sim.faceMate['active'])
        self.assertEqual(self.sim.mates, [])
        self.assertFalse(self.sim.dirty)
        self.assertEqual(prior, self.sim._parts)
        self.assertAlmostEqual(self.preview_mesh(1)['low'][2], 38.0)

        with patch.object(self.app.session, 'query', side_effect=AssertionError('Preview should reuse the meshes')):
            self.commit(bottom, top, '6')
        np.testing.assert_allclose(self.sim._parts[1]['move'], [17, -9, 13])
        self.assertIs(self.preview_mesh(1)['verts'], before)
        self.assertAlmostEqual(self.preview_mesh(1)['low'][2], 16.0)
        self.assertTrue(self.sim.dirty)

    def test_persistent_cap_moves_when_part_height_changes_and_after_reorder(self):
        base, _ = self.plate_pair()
        self.sim.setParam('gap', '2')
        self.commit(self.face(1, cap='start'), self.face(0, cap='end'), '=gap + 1')
        self.sim.setParam('gap', '5')
        np.testing.assert_allclose(self.sim._parts[1]['move'], [17, -9, 13])
        self.sim.shiftPart(1, -1)
        self.assertEqual([(row['part'], row['to']) for row in self.sim.mates], [(0, 1)])
        self.assertFalse(self.sim.components[0]['fixed'])
        self.assertAlmostEqual(self.preview_mesh(0)['low'][2], 16.0)
        file = self.folder / 'linked.gasm'
        self.sim.saveAssembly(str(file))
        saved = json.loads(file.read_text(encoding='utf-8'))
        self.assertEqual(saved['mates'][0]['target']['support']['cap'], 'end')
        self.assertEqual(saved['mates'][0]['value'], '=gap + 1')
        source = Path(base)
        data = json.loads(source.read_text(encoding='utf-8'))
        next(row for row in data['features'] if row['type'] == 'extrude')['params']['distance'] = 18
        source.write_text(json.dumps(data), encoding='utf-8')
        self.app.openDocument(str(file))
        self.assertEqual(self.sim.mates[0]['error'], '')
        np.testing.assert_allclose(self.sim._parts[0]['move'], [17, -9, 21])
        self.assertAlmostEqual(self.preview_mesh(0)['low'][2], 24.0)
        self.sim.removePart(1)
        self.assertEqual(self.sim.mates, [])

    def test_cylinder_with_different_radius_and_plane_mate_stay_aligned(self):
        base = self.cylinder('base_shaft', 5, 3, 1, 8)
        moving = self.cylinder('loose_shaft', 3, -4, 2, 12)
        self.sim.addParts([base, moving])
        self.sim.placePart(0, 'turn', 0, '23')
        self.sim.placePart(0, 'move', 1, '11')
        self.sim.mirrorPart(1)
        self.sim.placePart(1, 'turn', 1, '27')
        self.sim.placePart(1, 'move', 0, '33')
        self.commit(self.face(1, 'cylinder'), self.face(0, 'cylinder'))
        self.commit(self.face(1, cap='start'), self.face(0, cap='end'), '2')
        self.sim.placePart(0, 'move', 0, '14')
        self.sim.placePart(0, 'turn', 2, '39')
        tables = self.sim._face_tables()
        for row in self.sim._mates:
            first = tables[1][mating.face_id(tables[1], row['face'])]
            second = tables[0][mating.face_id(tables[0], row['target'])]
            position, normal = world(self.sim._parts[1], first)
            reference, axis = world(self.sim._parts[0], second)
            if row['kind'] == 'plane':
                np.testing.assert_allclose(normal, -axis, atol=1e-9)
                self.assertAlmostEqual(float((position - reference) @ axis), 2.0)
            else:
                np.testing.assert_allclose(np.cross(normal, axis), 0, atol=1e-9)
                np.testing.assert_allclose(np.cross(position - reference, axis), 0, atol=1e-9)
        self.assertEqual(self.sim._mate_errors, {})

    def test_step_cache_missing_face_and_reselect(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
        source = str(self.folder / 'changed.step')
        _write(BRepPrimAPI_MakeCylinder(3, 12).Shape(), source)
        base = self.cylinder('base', 5, 10, -4, 6)
        self.sim.addParts([base, source])
        cached = self.preview_mesh(1)
        assembly._FILES.pop(os.path.normcase(source), None)
        with patch.object(assembly, '_record', side_effect=AssertionError('STEP mesh should come from its disk cache')):
            result = assembly.meshes([], None, {'parts': [{'path': source}]})[0]
        np.testing.assert_array_equal(result['tri_face'], cached['tri_face'])
        self.assertEqual(result['mate_faces'], cached['mate_faces'])
        self.sim.placePart(1, 'move', 2, '18')
        self.commit(self.face(1, 'cylinder'), self.face(0, 'cylinder'))
        saved = self.folder / 'shafts.gasm'
        self.sim.saveAssembly(str(saved))
        committed = self.sim._parts[1]['move'][:]
        _write(BRepPrimAPI_MakeCylinder(4, 12).Shape(), source)
        self.app.openDocument(str(saved))
        self.assertIn('重选', self.sim.mates[0]['error'])
        np.testing.assert_allclose(self.sim._parts[1]['move'], committed)
        self.sim.editFaceMate(0)
        self.assertTrue(self.sim.faceMate['editing'])
        self.assertFalse(self.sim.faceMate['canApply'])
        self.pick(self.face(1, 'cylinder'), self.face(0, 'cylinder'))
        self.assertTrue(self.sim.faceMate['canApply'])
        self.sim.acceptFaceMate()
        self.assertEqual(len(self.sim.mates), 1)
        self.assertEqual(self.sim.mates[0]['error'], '')

    def test_late_mesh_callback_does_not_override_reordered_parts(self):
        base, moving = self.plate_pair()
        self.commit(self.face(1, cap='start'), self.face(0, cap='end'))
        pending = []

        class Deferred(SyncBuilder):
            def outline(self, features, upto, mode, data, done):
                if mode == 'meshes':
                    pending.append(lambda: super(Deferred, self).outline(features, upto, mode, data, done))
                else:
                    super().outline(features, upto, mode, data, done)

        self.app.session.builder = Deferred()
        self.sim.placePart(0, 'move', 2, '15')
        self.sim.shiftPart(1, -1)
        self.assertFalse(self.sim.faceMate['available'])
        self.assertEqual(len(pending), 2)
        pending[1]()
        self.assertTrue(self.sim.faceMate['available'])
        pending[0]()
        self.assertEqual([part['path'] for part in self.sim._parts], [moving, base])
        self.assertEqual(self.sim._mate_errors, {})
        self.assertAlmostEqual(self.preview_mesh(0)['low'][2], 25.0)
        self.assertAlmostEqual(self.preview_mesh(1)['low'][2], 15.0)


if __name__ == '__main__':
    unittest.main()
