"""面上草图按特征历史重新找面，而不是按上一次拾取的面编号。"""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from genform import features, planes
from genform.kernel import build, store
from genform.kernel.model import rebuild as rebuild_steps
from genform.session import Session


PLATE = {'type': 'rect', 'w': 40.0, 'h': 30.0}
CIRCLE = {'type': 'circle', 'r': 4.0}


class LinkedSketches(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'GENFORM_CACHE': 'off'}))
        self.session = Session()

    def run_command(self, command, ok=True, **args):
        replies = []
        self.session.execute(command, args, replies.append)
        self.assertEqual(replies[0]['ok'], ok, replies[0].get('error'))
        return replies[0]

    def plate(self, shape=PLATE, plane='XY', **more):
        sketch = self.run_command('sketch', plane=plane, shapes=[shape])['id']
        return self.run_command('extrude', sketch=sketch, distance=10, **more)['id']

    def linked(self, source, shape=CIRCLE, cap='end', **more):
        return self.run_command('sketch', face_ref={'feature': source, 'cap': cap}, shapes=[shape], **more)['id']

    def frame(self, sketch):
        return planes.frame(self.session.model['sketch_planes'][sketch])

    def support(self, direction, condition=lambda face: True):
        face = next(face for face in self.session.model['faces']
                    if face['normal'] is not None and np.dot(face['normal'], direction) > 0.99 and condition(face))
        return face['sketch_support']['ref']

    def assert_height(self, sketch, sketch_z, top_z):
        self.assertAlmostEqual(self.frame(sketch)[0][2], sketch_z)
        self.assertAlmostEqual(self.session.model['props']['bbox_max'][2], top_z)

    def test_edit_preview_and_undo_when_boss_covers_the_original_cap(self):
        plate = self.plate()
        ref = {'feature': plate, 'cap': 'end'}
        self.assertIn(ref, [face.get('face_ref') for face in self.run_command('list_faces')['faces']])
        top = next(face for face in self.session.model['faces'] if face.get('sketch_support', {}).get('ref') == ref)
        self.session.selection['faces'] = [top['id']]
        self.assertEqual(self.run_command('get_selection')['faces'][0]['face_ref'], ref)
        child = self.linked(plate, PLATE)
        self.run_command('extrude', sketch=child, distance=2)
        self.assertNotIn(ref, [face.get('face_ref') for face in self.run_command('list_faces')['faces']])

        reply = []
        edit = {'id': plate, 'params': {'distance': 20}}
        self.session.preview('edit_feature', edit, lambda result, error: reply.append((result, error)))
        preview, error = reply[0]
        self.assertIsNone(error)
        self.assertFalse(preview['errors'])
        self.assertAlmostEqual(preview['high'][2], 22)
        self.assert_height(child, 10, 12)
        self.run_command('edit_feature', **edit)
        self.assert_height(child, 20, 22)
        self.run_command('undo')
        self.assert_height(child, 10, 12)
        self.run_command('redo')
        self.assert_height(child, 20, 22)

    def test_missing_cap_does_not_attach_to_unrelated_coplanar_part(self):
        self.plate(dict(PLATE, cx=100))
        plate = self.plate()
        child = self.linked(plate)
        boss = self.run_command('extrude', sketch=child, distance=2)['id']
        for command in ('suppress_feature', 'delete_feature'):
            with self.subTest(command=command):
                self.run_command(command, id=plate, ok=False)
                self.assertIn('找不到关联的拉伸端面', self.session.model['status'][child])
                self.assertEqual(self.session.model['status'][boss], 'skipped')
                self.assertNotIn(child, self.session.model['sketches'])
                self.assertAlmostEqual(self.session.model['props']['volume'], 12000)
                self.run_command('undo')
                self.assert_height(child, 10, 12)

    def test_split_cap_reports_ambiguity(self):
        plate = self.plate()
        slot = self.run_command('sketch', offset=10, shapes=[dict(PLATE, w=3, h=8)])['id']
        self.run_command('extrude', sketch=slot, distance=20, reverse=True, op='cut')
        child = self.linked(plate, dict(CIRCLE, cx=10))
        self.run_command('edit_feature', id=slot, params={'shapes': [dict(PLATE, w=3, h=80)]}, ok=False)
        self.assertIn('多个面', self.session.model['status'][child])
        top_faces = [face for face in self.session.model['faces'] if (face['normal'] or (0, 0, 0))[2] > 0.99]
        self.assertEqual(len(top_faces), 2)
        self.assertTrue(all('sketch_support' not in face for face in top_faces))
        self.run_command('undo')
        self.assert_height(child, 10, 10)

    def test_tilted_reverse_extrusion_has_two_roles_with_outward_normals(self):
        datum = self.run_command('plane', base='XY', offset=2, angle=35)['id']
        plate = self.plate(plane=datum, reverse=True, distance2=3)
        normal = planes.frame(features.plane_frame(datum, self.session.document.features))[3]
        start = self.linked(plate, cap='start')
        end = self.linked(plate, cap='end')
        self.run_command('edit_feature', id=plate, params={'distance': 16, 'distance2': 4})
        np.testing.assert_allclose(self.frame(start)[0], normal * 6, atol=1e-9)
        np.testing.assert_allclose(self.frame(start)[3], normal, atol=1e-9)
        np.testing.assert_allclose(self.frame(end)[0], normal * -14, atol=1e-9)
        np.testing.assert_allclose(self.frame(end)[3], -normal, atol=1e-9)

    def test_blind_cut_floor_follows_both_plate_and_cut_depth(self):
        plate = self.plate()
        hole = self.linked(plate)
        cut = self.run_command('extrude', sketch=hole, distance=3, reverse=True, op='cut')['id']
        floor = self.linked(cut, dict(CIRCLE, r=2))
        self.assert_height(floor, 7, 10)
        self.run_command('edit_feature', id=plate, params={'distance': 14})
        self.assert_height(floor, 11, 14)
        self.run_command('edit_feature', id=cut, params={'distance': 5})
        self.assert_height(floor, 9, 14)

    def test_side_follows_the_same_entity_after_reorder_resize_and_rounding(self):
        sketch = self.run_command('sketch', shapes=[PLATE, dict(PLATE, cy=80)])['id']
        plate = self.run_command('extrude', sketch=sketch, distance=14)['id']
        ref = self.support((1, 0, 0), lambda face: abs(face['center'][1]) < 2)
        self.assertEqual(ref['feature'], plate)
        self.assertIn('edge', ref)
        self.run_command('fillet', edges='>Z', radius=1)
        self.assertIn(ref, [face.get('face_ref') for face in self.run_command('list_faces')['faces']])
        child = self.run_command('sketch', face_ref=ref, shapes=[dict(CIRCLE, cy=6, r=2)])['id']
        self.run_command('extrude', sketch=child, distance=2)
        document = self.session.document
        first, second = document.find(sketch)['params']['shapes']
        self.assertAlmostEqual(self.session.model['props']['bbox_max'][0], 22)
        self.run_command('edit_feature', id=sketch, params={'shapes': [second, dict(first, w=52)]})
        np.testing.assert_allclose(self.frame(child)[0], (26, 0, 0), atol=1e-8)
        np.testing.assert_allclose(self.frame(child)[3], (1, 0, 0), atol=1e-8)
        self.assertAlmostEqual(self.session.model['props']['bbox_max'][0], 28)
        self.run_command('undo')
        self.assertAlmostEqual(self.session.model['props']['bbox_max'][0], 22)
        self.run_command('redo')
        self.assertAlmostEqual(self.session.model['props']['bbox_max'][0], 28)

    def test_replaced_edge_does_not_attach_to_same_plane_of_a_new_entity(self):
        plate = self.plate()
        source = self.session.document.find(plate)['params']['sketch']
        ref = self.support((1, 0, 0))
        child = self.run_command('sketch', face_ref=ref, shapes=[dict(CIRCLE, cy=5, r=2)])['id']
        self.run_command('edit_feature', id=source, params={'shapes': [PLATE]}, ok=False)
        self.assertIn('找不到关联的拉伸侧面', self.session.model['status'][child])
        self.assertNotEqual(self.support((1, 0, 0)), ref)
        self.run_command('undo')
        self.assertEqual(self.session.model['status'][child], 'ok')

    def test_side_removed_or_split_by_cut_needs_reselection(self):
        plate = self.plate()
        ref = self.support((1, 0, 0))
        cutter = self.run_command('sketch', offset=10, shapes=[dict(PLATE, w=8, h=2)])['id']
        self.run_command('extrude', sketch=cutter, end='through', reverse=True, op='cut')
        child = self.run_command('sketch', face_ref=ref, shapes=[dict(CIRCLE, cy=5, r=2)])['id']
        self.run_command('edit_feature', id=cutter, params={'shapes': [dict(PLATE, w=80, h=2)]}, ok=False)
        self.assertIn('被分割或合并', self.session.model['status'][child])
        self.assertNotIn(ref, [face.get('face_ref') for face in self.run_command('list_faces')['faces']])
        self.run_command('undo')
        self.assertEqual(self.session.model['status'][child], 'ok')
        side_cut = self.run_command('sketch', offset=10, shapes=[dict(PLATE, cx=20, w=6, h=50)])['id']
        self.run_command('extrude', sketch=side_cut, end='through', reverse=True, op='cut')
        self.assertNotIn(ref, [face.get('face_ref') for face in self.run_command('list_faces')['faces']])
        missing = self.run_command('sketch', face_ref=ref, shapes=[CIRCLE], ok=False)
        self.assertIn('找不到关联的拉伸侧面', missing['error'])
        self.assertEqual(self.session.document.find(plate)['type'], 'extrude')

    def test_historical_face_query_does_not_move_rollback_or_change_selection(self):
        plate = self.plate()
        child = self.linked(plate, PLATE)
        self.run_command('extrude', sketch=child, distance=2)
        document = self.session.document
        data, revision, current = document.to_data(), document.revision, self.session.model
        replies = []
        self.session.query('sketch_plane_faces', {'id': child}, lambda result, error: replies.append((result, error)))
        historical, error = replies.pop()
        self.assertIsNone(error)
        self.assertAlmostEqual(historical['props']['bbox_max'][2], 10)
        self.assertIn({'feature': plate, 'cap': 'end'}, [face.get('sketch_support', {}).get('ref') for face in historical['faces']])
        self.assertIs(self.session.model, current)
        self.assertEqual((document.to_data(), document.revision), (data, revision))
        boss = document.last('extrude')
        candidate = {'id': child, 'params': {'face_ref': {'feature': boss, 'cap': 'end'}}}
        self.session.preview('edit_feature', candidate, lambda result, error: replies.append((result, error)), validate_only=True)
        validation, error = replies.pop()
        self.assertIsNone(error)
        self.assertIn('找不到关联的拉伸端面', validation['errors'][0])
        self.assertIs(self.session.model, current)
        self.assertEqual((document.to_data(), document.revision), (data, revision))

        self.run_command('rollback', count=2)
        self.session.query('sketch_plane_faces', {'id': child}, lambda result, error: replies.append((result, error)))
        historical, error = replies.pop()
        self.assertIsNone(historical)
        self.assertIn('回退线之后', error)

    def test_hole_side_follows_offset_and_width_on_two_direction_prism(self):
        base = self.run_command('sketch', shapes=[PLATE, {'type': 'rect', 'w': 10, 'h': 8}])['id']
        plate = self.run_command('extrude', sketch=base, distance=10, distance2=4)['id']
        ref = self.support((-1, 0, 0), lambda face: 0 < face['center'][0] < 10)
        self.assertEqual(ref['feature'], plate)
        child = self.run_command('sketch', face_ref=ref, offset=1, shapes=[dict(CIRCLE, r=2)])['id']
        np.testing.assert_allclose(self.frame(child)[0], (4, 0, 0), atol=1e-8)
        outer, inner = self.session.document.find(base)['params']['shapes']
        self.run_command('edit_feature', id=base, params={'offset': 2, 'shapes': [outer, dict(inner, w=16)]})
        np.testing.assert_allclose(self.frame(child)[0], (7, 0, 2), atol=1e-8)
        np.testing.assert_allclose(self.frame(child)[3], (-1, 0, 0), atol=1e-8)

    def test_side_linked_through_cut_tracks_plate_width(self):
        plate = self.plate()
        ref = self.support((1, 0, 0))
        hole = self.run_command('sketch', face_ref=ref, shapes=[dict(CIRCLE, cy=5, r=2)])['id']
        self.run_command('extrude', sketch=hole, end='through', reverse=True, op='cut')
        source = self.session.document.find(plate)['params']['sketch']
        shape = self.session.document.find(source)['params']['shapes'][0]
        for width in (40, 60):
            self.run_command('edit_feature', id=source, params={'shapes': [dict(shape, w=width)]})
            self.assertAlmostEqual(self.frame(hole)[0][0], width / 2)
            self.assertAlmostEqual(self.session.model['props']['volume'], width * (300 - np.pi * 4), places=5)

    def test_merged_coplanar_sides_are_not_reoffered_as_either_source(self):
        first = self.plate(dict(PLATE, cy=-7.5, h=15))
        ref = self.support((1, 0, 0))
        self.assertEqual(ref['feature'], first)
        self.plate(dict(PLATE, cy=7.5, h=15))
        faces = [face for face in self.session.model['faces'] if face['normal'][0] > 0.99]
        self.assertEqual(len(faces), 1)
        self.assertNotIn('sketch_support', faces[0])
        reply = self.run_command('sketch', face_ref=ref, shapes=[CIRCLE], ok=False)
        self.assertIn('被分割或合并', reply['error'])

    def test_rollback_can_insert_another_face_sketch_at_the_visible_cap(self):
        plate = self.plate()
        child = self.linked(plate, PLATE)
        self.run_command('extrude', sketch=child, distance=2)
        fixed = self.run_command('sketch', offset=8, shapes=[CIRCLE])['id']
        self.run_command('rollback', count=2)
        self.assertNotIn(child, self.session.model['sketch_planes'])
        inserted = self.linked(plate, dict(CIRCLE, cx=5))
        self.assertEqual(self.session.document.features[2]['id'], inserted)
        self.run_command('rollback')
        self.run_command('edit_feature', id=plate, params={'distance': 20})
        self.assert_height(inserted, 20, 22)
        self.assert_height(child, 20, 22)
        self.assert_height(fixed, 8, 22)

    def test_disk_checkpoints_keep_linked_planes_and_extrusion_caps(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'GENFORM_CACHE': str(folder / 'cache')}))
        self.enterContext(patch.object(rebuild_steps, 'CHECKPOINT_EVERY', 0.0))

        def clear_memory():
            for cache in (build._STEPS, build._SPARE, build._SHOWN, build._FACE_MESHES, rebuild_steps._MESHED):
                cache.clear()

        self.addCleanup(clear_memory)
        plate = self.plate()
        child = self.linked(plate, PLATE)
        side_ref = self.support((1, 0, 0))
        side = self.run_command('sketch', face_ref=side_ref, shapes=[dict(CIRCLE, cy=5, r=2)])['id']
        boss = self.run_command('extrude', sketch=child, distance=2)['id']
        path = str(folder / 'linked.gform')
        self.run_command('save_document', path=path)
        build.keep()
        keys = build._step_keys(self.session.document.features)
        self.assertTrue(all(store.has(key) for key in keys[1:]))

        clear_memory()
        self.session = Session()
        with patch.object(rebuild_steps, 'combine', wraps=rebuild_steps.combine) as combine:
            self.run_command('open_document', path=path)
            combine.assert_not_called()
        self.assert_height(child, 10, 12)
        self.assertEqual(self.session.document.find(child)['params']['face_ref'], {'feature': plate, 'cap': 'end'})
        self.assertEqual(self.session.document.find(side)['params']['face_ref'], side_ref)
        np.testing.assert_allclose(self.frame(side)[0], (20, 0, 0), atol=1e-8)

        clear_memory()
        with patch.object(rebuild_steps, 'combine', wraps=rebuild_steps.combine) as combine:
            self.run_command('edit_feature', id=boss, params={'distance': 3})
            self.assertEqual(combine.call_count, 1)
        self.assert_height(child, 10, 13)

        clear_memory()
        self.run_command('rollback', count=2)
        ref = {'feature': plate, 'cap': 'end'}
        self.assertIn(ref, [face.get('face_ref') for face in self.run_command('list_faces')['faces']])
        self.assertEqual(self.support((1, 0, 0)), side_ref)
        inserted = self.linked(plate)
        self.assert_height(inserted, 10, 10)


if __name__ == '__main__':
    unittest.main()
