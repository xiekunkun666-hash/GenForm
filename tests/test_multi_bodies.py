"""多实体零件：保留接触或重叠的实体、稳定引用和重算历史。"""
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.gp import gp_Pnt

from genform import forms
from genform.kernel import build, store
from genform.kernel.model import rebuild as steps
from genform.kernel.ops import importing
from genform.session import Session


PLATE = {'type': 'rect', 'w': 20, 'h': 10}
CIRCLE = {'type': 'circle', 'r': 2}


class MultiBodyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'GENFORM_CACHE': 'off'}))
        self.session = Session()

    def command(self, command, ok=True, **params):
        replies = []
        self.session.execute(command, params, replies.append)
        self.assertEqual(len(replies), 1)
        reply = replies[0]
        self.assertEqual(reply['ok'], ok, reply)
        return reply

    def plate(self, center, operation='add', **params):
        sketch = self.command('sketch', shapes=[dict(PLATE, cx=center)])['id']
        extrusion = self.command('extrude', sketch=sketch, distance=10, op=operation, **params)['id']
        return sketch, extrusion

    def tool(self, shape=CIRCLE, **params):
        return self.command('sketch', shapes=[shape], **params)['id']

    def cut(self, sketch, refs=None, ok=True, **params):
        if refs is not None:
            params['body_scope'] = refs
        return self.command('extrude', ok=ok, sketch=sketch, end='through', op='cut', **params)

    def bodies(self):
        return self.command('list_bodies')['bodies']

    def table(self):
        return {body['ref']: body for body in self.session.model.get('bodies', ())}

    def assert_volume(self, reference, expected):
        self.assertAlmostEqual(self.table()[reference]['volume'], expected, places=5)

    def combine(self, target, tools, **params):
        return self.command('combine_bodies', target=target, tools=tools, **params)

    def write_step(self, path, boxes):
        parts = [BRepPrimAPI_MakeBox(gp_Pnt(center - width / 2, -5, 0), width, 10, 10).Shape() for center, width in boxes]
        writer = STEPControl_Writer()
        writer.Transfer(parts[0] if len(parts) == 1 else build._compound(parts), STEPControl_AsIs)
        self.assertEqual(writer.Write(str(path)), IFSelect_RetDone)

    def reset_kernel(self):
        for items in (build._STEPS, build._SPARE, build._SHOWN, steps._MESHED, importing._FILES):
            items.clear()

    def test_step_bodies_keep_references_on_cold_reopen_but_not_after_replacement(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        step, document = folder / 'pair.step', str(folder / 'pair.gform')
        self.write_step(step, [(-15, 20), (15, 20)])
        source = self.command('import_step', path=str(step))['id']
        left, right = [body['ref'] for body in sorted(self.bodies(), key=lambda body: body['center'][0])]
        self.assertTrue(left.startswith(source + ':') and right.startswith(source + ':'))
        self.assertNotEqual(left, right)
        cut = self.cut(self.tool(dict(PLATE, cy=5, w=60, h=4)), [right])['id']
        self.assert_volume(left, 2000)
        self.assert_volume(right, 1600)
        self.command('save_document', path=document)

        stamp = step.stat()
        os.utime(step, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000))
        self.reset_kernel()
        self.session = Session()
        self.command('open_document', path=document)
        self.assert_volume(left, 2000)
        self.assert_volume(right, 1600)

        self.write_step(step, [(15, 18), (-15, 20)])
        reply = self.command('open_document', path=document, ok=False)
        self.assertIn('找不到切除目标实体', reply['error'])
        self.assertEqual(self.session.model['status'][source], 'ok')
        self.assertTrue(self.session.model['status'][cut].startswith('error:'))
        self.assertTrue({left, right}.isdisjoint(self.table()))
        self.assertEqual(sorted(body['volume'] for body in self.bodies()), [1800, 2000])

    def test_import_same_step_as_new_body_twice_and_only_cut_one(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        step = str(folder / 'block.step')
        self.write_step(step, [(0, 20)])
        self.command('import_step', path=step)
        original = self.bodies()[0]['ref']
        second = self.command('import_step', path=step, op='new')['id']
        copy = next(ref for ref in self.table() if ref.startswith(second + ':'))
        self.assertEqual(original.split(':')[1], copy.split(':')[1])
        self.assertEqual(set(self.table()), {original, copy})
        self.assertFalse(set(self.table()[original]['faces']) & set(self.table()[copy]['faces']))
        self.cut(self.tool(), [copy])
        self.assert_volume(original, 2000)
        self.assert_volume(copy, 2000 - 40 * math.pi)

    def test_same_step_shape_reused_in_display_has_current_feature_ref(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        step = str(folder / 'cached.step')
        self.write_step(step, [(0, 20)])
        first = self.command('import_step', path=step)['id']
        self.assertTrue(self.bodies()[0]['ref'].startswith(first + ':'))
        self.session = Session()
        self.tool()
        second = self.command('import_step', path=step)['id']
        self.assertTrue(self.bodies()[0]['ref'].startswith(second + ':'))
        self.assertEqual({face['feature'] for face in self.session.model['faces']}, {second})

    def test_identical_solids_in_one_step_are_not_referenced_by_order(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        step = str(folder / 'duplicates.step')
        self.write_step(step, [(0, 20), (0, 20)])
        self.command('import_step', path=step)
        self.assertEqual(len(self.bodies()), 2)
        self.assertTrue(all(body['ref'] is None for body in self.bodies()))

    def test_two_dimensional_body_pattern_preserves_the_copy_when_counts_change(self):
        source, _ = self.plate(0)
        self.plate(70, 'new')
        seed, untouched = [body['ref'] for body in self.bodies()]
        pattern = self.command('pattern_linear', bodies=[seed], count1=2, count2=2, spacing1=30, spacing2=25)['id']
        copies = {tuple(body['center'][:2]): body['ref'] for body in self.bodies() if body['ref'].startswith(pattern + ':')}
        self.assertEqual(set(copies), {(30, 0), (0, 25), (30, 25)})
        chosen = copies[30, 25]
        cut = self.cut(self.tool(dict(PLATE, cx=30, cy=30, w=160, h=4)), [chosen])['id']
        self.assert_volume(chosen, 1600)
        self.command('edit_feature', id=pattern, params={'count1': 3, 'spacing1': 45})
        self.assertAlmostEqual(self.table()[chosen]['center'][0], 45)
        shapes = self.session.document.find(source)['params']['shapes']
        self.command('edit_feature', id=source, params={'shapes': [dict(shapes[0], w=24)]})
        self.assert_volume(chosen, 1920)
        self.assert_volume(untouched, 2000)
        self.assert_volume(copies[0, 25], 2400)

        reply = self.command('edit_feature', id=pattern, ok=False, params={'count2': 1})
        self.assertIn('找不到切除目标实体', reply['error'])
        self.assertTrue(self.session.model['status'][cut].startswith('error:'))
        self.assertNotIn(chosen, self.table())
        self.command('undo')
        self.assert_volume(chosen, 1920)

    def test_mirror_of_pattern_keeps_source_refs_across_disk_checkpoints(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'GENFORM_CACHE': str(folder / 'cache')}))
        self.enterContext(patch.object(steps, 'CHECKPOINT_EVERY', 0))
        self.addCleanup(self.reset_kernel)
        sketch = self.command('sketch', shapes=[dict(PLATE, cx=8, w=10), dict(PLATE, cx=28, w=10)])['id']
        seed = self.command('extrude', sketch=sketch, distance=10, op='new')['id']
        row = self.command('pattern_linear', features=[seed], count1=2, spacing1=40)['id']
        mirrored = self.command('mirror', features=[row])['id']
        copies = {body['center'][0]: body['ref'] for body in self.bodies() if body['ref'].startswith(mirrored + ':')}
        self.assertEqual(set(copies), {-48, -68})
        self.cut(self.tool(dict(PLATE, cx=-60, cy=5, w=60, h=4)), [copies[-68]])
        self.assert_volume(copies[-68], 800)
        path = str(folder / 'nested.gform')
        self.command('save_document', path=path)
        build.keep()
        keys = build._step_keys(self.session.document.features)
        self.assertTrue(store.has(keys[2]))

        self.reset_kernel()
        self.session = Session()
        self.command('open_document', path=path)
        self.assert_volume(copies[-68], 800)
        historical = []
        self.session.query('pattern_input', {'id': mirrored}, lambda model, error: historical.append((model, error)))
        model, error = historical[0]
        self.assertIsNone(error)
        self.assertEqual({body['ref'].split(':')[0] for body in model['bodies']}, {seed, row})

        self.reset_kernel()
        self.command('edit_feature', id=mirrored, params={'offset': 5})
        self.assertAlmostEqual(self.table()[copies[-68]]['center'][0], -58)
        shapes = self.session.document.find(sketch)['params']['shapes']
        self.command('edit_feature', id=sketch, params={'shapes': [dict(shapes[1], w=12), shapes[0]]})
        self.assert_volume(copies[-68], 960)
        self.assert_volume(copies[-48], 1000)

    def test_circular_and_mirror_body_mode_copy_a_cut_body_as_it_looks_now(self):
        self.plate(20)
        seed = self.bodies()[0]['ref']
        self.cut(self.tool(dict(CIRCLE, cx=20)), [seed])
        circular = self.command('pattern_circular', bodies=[seed], count=4)['id']
        copies = {tuple(body['center'][:2]): body['ref'] for body in self.bodies() if body['ref'].startswith(circular + ':')}
        self.assertEqual(set(copies), {(0, 20), (-20, 0), (0, -20)})
        mirrored = self.command('mirror', bodies=[copies[0, 20]])['id']
        other, = [ref for ref in self.table() if ref.startswith(mirrored + ':')]
        self.assertEqual(len(self.bodies()), 5)
        self.assertFalse(set(self.table()[other]['faces']) & set(self.table()[copies[0, 20]]['faces']))
        for reference in self.table():
            self.assert_volume(reference, 2000 - 40 * math.pi)

        before = self.bodies()
        for params, message in [({'bodies': ['@body:0']}, '找不到要复制的实体'),
                                ({'bodies': [seed, seed]}, '重复'),
                                ({'bodies': [seed], 'features': [circular]}, '一种'),
                                ({'bodies': [seed], 'count1': 50, 'count2': 50}, '一次最多复制')]:
            failure = self.command('pattern_linear', ok=False, **params)
            self.assertIn(message, failure['error'])
            self.assertEqual(self.bodies(), before)
            if 'id' in failure:
                self.command('undo')

    def test_sketch_points_and_table_rows_do_not_inherit_another_instances_ref(self):
        self.plate(0)
        seed = self.bodies()[0]['ref']
        points = [{'type': 'point', 'x': 30, 'y': 10}, {'type': 'point', 'x': 60, 'y': 10}]
        positions = self.command('sketch', shapes=points)['id']
        pattern = self.command('pattern_sketch', bodies=[seed], sketch=positions)['id']
        copies = {body['center'][0]: body['ref'] for body in self.bodies() if body['ref'].startswith(pattern + ':')}
        self.assertEqual(set(copies), {30, 60})
        points = self.session.document.find(positions)['params']['shapes']
        self.command('edit_feature', id=positions, params={'shapes': [dict(points[1], x=75), points[0]]})
        self.assertAlmostEqual(self.table()[copies[60]]['center'][0], 75)
        table = self.command('pattern_table', bodies=[seed], points=[[30, -20], [45, -20]])['id']
        rows = {body['center'][0]: body['ref'] for body in self.bodies() if body['ref'].startswith(table + ':')}
        self.assertEqual(set(rows), {30, 45})
        self.command('edit_feature', id=table, params={'points': [[60, -20], [30, -20]]})
        self.assertIn(rows[30], self.table())
        self.assertNotIn(rows[45], self.table())
        self.assertAlmostEqual(self.table()[rows[30]]['center'][0], 30)

    def test_curve_and_fill_patterns_make_referenceable_copies(self):
        self.plate(0)
        seed = self.bodies()[0]['ref']
        path = self.tool({'type': 'line', 'x1': 0, 'y1': 0, 'x2': 120, 'y2': 0})
        curve = self.command('pattern_curve', bodies=[seed], path=path, count=4, spacing=25)['id']
        copies = {body['center'][0]: body['ref'] for body in self.bodies() if body['ref'].startswith(curve + ':')}
        self.assertEqual(set(copies), {25, 50, 75})
        self.command('edit_feature', id=curve, params={'count': 3, 'spacing': 30})
        self.assertAlmostEqual(self.table()[copies[50]]['center'][0], 60)
        self.assertNotIn(copies[75], self.table())
        boundary = self.tool(dict(PLATE, cx=-30, w=20, h=20))
        fill = self.command('pattern_fill', bodies=[seed], sketch=boundary, spacing=10, margin=2)['id']
        copy, = [body for body in self.bodies() if body['ref'].startswith(fill + ':')]
        self.assertEqual(copy['center'][:2], [-30, 0])
        self.assert_volume(copy['ref'], 2000)

    def test_combine_join_leaves_unselected_overlapping_body_and_tracks_result(self):
        self.plate(0)
        self.plate(10, 'new')
        sketch, _ = self.plate(20, 'new')
        self.plate(15, 'new')
        target, first, second, other = [body['ref'] for body in self.bodies()]
        join = self.combine(target, [first, second])['id']
        merged = next(reference for reference in self.table() if reference.startswith(join + ':'))
        self.assertEqual(set(self.table()), {merged, other})
        self.assert_volume(merged, 4000)
        self.assert_volume(other, 2000)

        self.command('edit_feature', id=join, params={'tools': [second, first]})
        shapes = self.session.document.find(sketch)['params']['shapes']
        self.command('edit_feature', id=sketch, params={'shapes': [dict(shapes[0], cx=22)]})
        self.assert_volume(merged, 4200)
        self.cut(self.tool(dict(CIRCLE, cx=15)), [merged])
        self.assert_volume(merged, 4200 - 40 * math.pi)
        self.assert_volume(other, 2000)

    def test_combine_can_keep_independent_tools_for_each_operation(self):
        self.plate(0)
        self.plate(-5, 'new')
        self.plate(6, 'new')
        self.plate(2, 'new')
        target, left, right, other = [body['ref'] for body in self.bodies()]
        cases = [('add', [left, right], 3100), ('cut', [right, other], 200), ('common', [left, right], 900)]
        for operation, tools, volume in cases:
            with self.subTest(operation=operation):
                identifier = self.combine(target, tools, op=operation, keep_tools=True)['id']
                result = next(ref for ref in self.table() if ref.startswith(identifier + ':')) if operation == 'add' else target
                unaffected = {left, right, other}
                self.assertEqual(set(self.table()), {result, *unaffected})
                self.assert_volume(result, volume)
                for tool in unaffected:
                    self.assert_volume(tool, 2000)
                    self.assertFalse(set(self.table()[result]['faces']) & set(self.table()[tool]['faces']))
                self.command('edit_feature', id=identifier, params={'keep_tools': False})
                self.assertEqual(set(self.table()), {result, *(unaffected - set(tools))})
                self.assert_volume(result, volume)
                self.command('undo')
                self.assertEqual(set(self.table()), {result, *unaffected})
                self.command('undo')

    def test_combine_never_replaces_a_missing_operand_or_accepts_empty_geometry(self):
        self.plate(0)
        self.plate(20, 'new')
        self.plate(50, 'new')
        self.plate(0, 'new')
        target, touching, apart, coincident = [body['ref'] for body in self.bodies()]
        original = self.bodies()
        bad = [(target, [target], 'add', '重复'), (target, [touching, touching], 'add', '重复'),
               ('@body:0', [touching], 'add', '找不到组合的目标实体'), (target, ['lost'], 'cut', '找不到组合的工具体'),
               (target, [apart], 'add', '没能合成一个实体'), (target, [touching], 'common', '没有共同的体积'),
               (target, [apart], 'cut', '没有改变实体'), (target, [coincident], 'cut', '被完全切掉')]
        for base, tools, operation, message in bad:
            with self.subTest(operation=operation, message=message):
                reply = self.combine(base, tools, op=operation, ok=False)
                self.assertIn(message, reply['error'])
                self.assertEqual(self.bodies(), original)
                self.command('undo')

    def test_combine_preview_and_historical_input_after_reopen(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'GENFORM_CACHE': str(folder / 'cache')}))
        self.enterContext(patch.object(steps, 'CHECKPOINT_EVERY', 0))

        def clear_memory():
            for items in (build._STEPS, build._SPARE, build._SHOWN, steps._MESHED):
                items.clear()

        self.addCleanup(clear_memory)
        self.plate(0)
        self.plate(10, 'new')
        target, tool = [body['ref'] for body in self.bodies()]
        combine = self.combine(target, [tool], op='cut')['id']
        self.plate(50, 'new')
        path = str(folder / 'combined.gform')
        self.command('save_document', path=path)
        build.keep()
        keys = build._step_keys(self.session.document.features)
        self.assertTrue(store.has(keys[self.session.document.index(combine) - 1]))
        clear_memory()
        self.session = Session()
        self.command('open_document', path=path)
        self.assert_volume(target, 1000)
        revision = self.session.document.revision
        replies = []
        self.session.query('combine_input', {'id': combine}, lambda model, error: replies.append((model, error)))
        model, error = replies.pop()
        self.assertIsNone(error)
        self.assertEqual([body['ref'] for body in model['bodies']], [target, tool])
        form = forms.arrange(forms.feature_form(self.session.document.find(combine)), self.session, model=model)
        self.assertEqual(forms.values_of(form)['tools'], [tool])
        args = {'id': combine, 'params': {'op': 'add'}}
        self.session.preview('edit_feature', args, lambda result, error: replies.append((result, error)), at_feature=True)
        preview, error = replies.pop()
        self.assertIsNone(error)
        self.assertEqual(preview['errors'], [])
        self.assertAlmostEqual(preview['high'][0], 20)
        self.assertEqual(self.session.document.revision, revision)
        self.command('edit_feature', **args)
        merged = next(ref for ref in self.table() if ref.startswith(combine + ':'))
        self.assert_volume(merged, 3000)
        self.command('undo')
        self.assert_volume(target, 1000)
        self.command('redo')
        self.assert_volume(merged, 3000)

    def test_combine_form_preserves_missing_refs_until_explicit_reselection(self):
        self.plate(0)
        self.plate(8, 'new')
        target, tool = [body['ref'] for body in self.bodies()]
        form = forms.new_form('combine_bodies', self.session)
        fields = {field['key']: field for field in form['fields']}
        self.assertEqual(form['active'], 'target')
        with self.assertRaisesRegex(ValueError, '选择目标'):
            forms.to_command(form, self.session)
        fields['target']['value'], fields['tools']['value'] = 'old-target', [tool]
        forms.arrange(form, self.session)
        self.assertEqual(fields['target']['value'], 'old-target')
        self.assertIn({'value': 'old-target', 'label': '已失效实体'}, fields['target']['options'])
        with self.assertRaisesRegex(ValueError, '目标实体已失效'):
            forms.to_command(form, self.session)
        fields['target']['value'], fields['tools']['value'] = target, ['old-tool']
        forms.arrange(form, self.session)
        self.assertIn({'value': 'old-tool', 'label': '已失效实体'}, fields['tools']['options'])
        with self.assertRaisesRegex(ValueError, '工具体中有已失效'):
            forms.to_command(form, self.session)

    def test_worker_previews_and_rebuilds_combine(self):
        from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
        from genform.kernel.client import ProcessBuilder

        app = QCoreApplication.instance() or QCoreApplication([])
        self.assertIsNotNone(app)
        self.plate(0)
        self.plate(8, 'new')
        target, tool = [body['ref'] for body in self.bodies()]

        def wait(submit):
            results = []
            loop, timer = QEventLoop(), QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)

            def done(*result):
                results.append(result)
                loop.quit()

            submit(done)
            if not results:
                timer.start(15000)
                loop.exec()
            self.assertTrue(results, 'Kernel did not reply')
            return results[0]

        builder = ProcessBuilder()
        self.addCleanup(builder.close)
        self.session.builder = builder
        params = {'target': target, 'tools': [tool], 'op': 'common', 'keep_tools': True}
        revision = self.session.document.revision
        preview, error = wait(lambda done: self.session.preview('combine_bodies', params, done))
        self.assertIsNone(error)
        self.assertEqual(preview['errors'], [])
        self.assertGreater(len(preview['tris']), 0)
        self.assertEqual(self.session.document.revision, revision)

        (reply,) = wait(lambda done: self.session.execute('combine_bodies', params, done))
        self.assertTrue(reply['ok'], reply)
        self.assert_volume(target, 1200)
        self.assert_volume(tool, 2000)
        before, error = wait(lambda done: self.session.query('combine_input', {'id': reply['id']}, done))
        self.assertIsNone(error)
        self.assertAlmostEqual(before['bodies'][0]['volume'], 2000)

    def test_touching_and_coincident_bodies_have_separate_faces(self):
        self.plate(0)
        for position in (20, 5, 0):
            with self.subTest(position=position):
                _, second = self.plate(position, 'new')
                left, right = self.session.model['bodies']
                self.assertNotEqual(left['ref'], right['ref'])
                self.assertEqual(self.session.model['props']['bodies'], 2)
                self.assertAlmostEqual(self.session.model['props']['volume'], 4000)
                self.assertEqual(len(left['faces']), 6)
                self.assertEqual(len(right['faces']), 6)
                self.assertFalse(set(left['faces']) & set(right['faces']))
                for index in right['faces']:
                    self.assertEqual(self.session.model['faces'][index]['feature'], second)
                self.command('undo')

    def test_scoped_cut_and_automatic_cut_keep_bodies_distinct(self):
        self.plate(-5)
        self.plate(5, 'new')
        left, right = [body['ref'] for body in self.bodies()]
        tool = self.tool()
        cut = self.cut(tool, [right])['id']
        self.assert_volume(left, 2000)
        self.assert_volume(right, 2000 - 40 * math.pi)
        faces = self.session.model['faces']
        self.assertEqual([faces[index]['type'] for index in self.table()[right]['faces']].count('cylinder'), 1)
        self.assertEqual([faces[index]['type'] for index in self.table()[left]['faces']].count('cylinder'), 0)
        self.command('edit_feature', id=cut, params={'body_scope': []})
        self.assert_volume(left, 2000 - 40 * math.pi)
        self.assert_volume(right, 2000 - 40 * math.pi)

    def test_removing_selected_body_keeps_other_and_missing_ref_never_falls_back(self):
        self.plate(0)
        self.plate(0, 'new')
        first, second = [body['ref'] for body in self.bodies()]
        tool = self.tool(dict(PLATE, w=30, h=20), offset=-1)
        self.cut(tool, [second])
        self.assertEqual([body['ref'] for body in self.bodies()], [first])
        blocked = self.cut(tool, [second], ok=False)
        self.assertIn('找不到切除目标实体', blocked['error'])
        self.assert_volume(first, 2000)

    def test_scope_after_split_and_merge_does_not_switch_bodies(self):
        self.plate(0)
        _, independent = self.plate(20, 'new')
        first, second = [body['ref'] for body in self.bodies()]
        split = self.tool(dict(PLATE, w=2, h=20))
        self.cut(split, [first])
        self.assertEqual(len(self.bodies()), 3)
        self.assertNotIn(first, self.table())
        blocked = self.cut(split, [first], ok=False)
        self.assertIn('找不到切除目标实体', blocked['error'])
        self.assert_volume(second, 2000)
        self.command('undo')
        self.command('undo')
        self.command('edit_feature', id=independent, params={'op': 'add'})
        self.assertEqual(len(self.bodies()), 1)
        self.assertNotIn(second, self.table())
        blocked = self.cut(split, [second], ok=False)
        self.assertIn('找不到切除目标实体', blocked['error'])

    def test_add_that_joins_two_previous_bodies_gives_a_new_reference(self):
        self.plate(0)
        self.plate(20, 'new')
        previous = {body['ref'] for body in self.bodies()}
        _, join = self.plate(10)
        merged, = self.bodies()
        self.assertTrue(merged['ref'].startswith(join + ':'))
        self.assertNotIn(merged['ref'], previous)
        self.assertEqual(merged['volume'], 4000)
        self.cut(self.tool(), [merged['ref']])
        self.assert_volume(merged['ref'], 4000 - 40 * math.pi)

    def test_merge_result_joins_only_bodies_touched_by_the_new_material(self):
        _, first = self.plate(0)
        _, second = self.plate(10, 'new')
        _, unrelated = self.plate(40, 'new')
        original = {body['ref'].split(':')[0]: body['ref'] for body in self.bodies()}
        small = self.tool(dict(PLATE, cx=-8, w=4), offset=10)
        self.command('extrude', sketch=small, distance=10)
        self.assert_volume(original[first], 2400)
        self.assert_volume(original[second], 2000)
        self.assert_volume(original[unrelated], 2000)
        extension = self.tool(dict(PLATE, cx=5, w=10), offset=10)
        joined = self.command('extrude', sketch=extension, distance=10)['id']
        merged = next(body for body in self.bodies() if body['ref'].startswith(joined + ':'))
        self.assertEqual(merged['volume'], 4400)
        self.assertEqual(set(self.table()), {merged['ref'], original[unrelated]})

    def test_merge_result_uses_union_volume_for_overlapping_bases(self):
        self.plate(0)
        self.plate(10, 'new')
        self.command('extrude', sketch=self.tool(dict(PLATE, cx=5)), distance=10)
        body, = self.bodies()
        self.assertEqual(body['volume'], 3000)
        self.assertIsNotNone(body['ref'])

    def test_reordered_profiles_and_disk_checkpoints_keep_cut_scope(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'GENFORM_CACHE': str(folder / 'cache')}))
        self.enterContext(patch.object(steps, 'CHECKPOINT_EVERY', 0))

        def clear_memory():
            for items in (build._STEPS, build._SPARE, build._SHOWN, steps._MESHED):
                items.clear()

        self.addCleanup(clear_memory)
        sketch = self.command('sketch', shapes=[dict(PLATE, cx=-15), dict(PLATE, cx=15)])['id']
        self.command('extrude', sketch=sketch, distance=10, op='new')
        left, right = sorted(self.bodies(), key=lambda body: body['center'][0])
        tool = self.tool(dict(PLATE, w=40, h=2))
        cut = self.cut(tool, [right['ref']])['id']
        self.assert_volume(left['ref'], 2000)
        self.assert_volume(right['ref'], 1700)

        shapes = self.session.document.find(sketch)['params']['shapes']
        self.command('edit_feature', id=sketch, params={'shapes': [dict(shapes[1], w=24), shapes[0]]})
        self.assert_volume(right['ref'], 2060)
        self.assert_volume(left['ref'], 2000)
        self.command('undo')
        self.assert_volume(right['ref'], 1700)
        self.command('redo')
        self.assert_volume(right['ref'], 2060)

        path = str(folder / 'bodies.gform')
        self.command('save_document', path=path)
        build.keep()
        keys = build._step_keys(self.session.document.features)
        self.assertTrue(store.has(keys[-2]))
        clear_memory()
        self.session = Session()
        with patch.object(steps, 'combine', wraps=steps.combine) as combine:
            self.command('open_document', path=path)
            combine.assert_not_called()
        self.assertEqual(self.session.document.find(cut)['params']['body_scope'], [right['ref']])
        clear_memory()
        with patch.object(steps, 'combine', wraps=steps.combine) as combine:
            self.command('edit_feature', id=cut, params={'end': 'blind', 'distance': 5.0})
            self.assertEqual(combine.call_count, 1)
        self.assert_volume(right['ref'], 2230)
        self.assert_volume(left['ref'], 2000)

    def test_sketch_replacement_does_not_reuse_another_sketchs_entity_id(self):
        source, base = self.plate(0)
        original = self.bodies()[0]['ref']
        shapes = self.session.document.find(source)['params']['shapes']
        self.command('rollback', count=1)
        replacement = self.command('sketch', shapes=shapes)['id']
        self.command('rollback')
        self.command('edit_feature', id=base, params={'sketch': replacement})
        self.assertNotEqual(self.bodies()[0]['ref'], original)

    def test_panel_distinguishes_terminal_face_and_selected_bodies(self):
        self.plate(-5)
        self.plate(5, 'new')
        target = self.bodies()[1]['ref']
        self.tool()
        form = forms.new_form('cut', self.session)
        fields = {field['key']: field for field in form['fields']}
        fields['cut_scope']['value'] = 'selected'
        fields['end']['value'] = 'surface'
        fields['body_scope']['value'] = [target]
        forms.arrange(form, self.session)
        face = next(face for face in self.session.model['faces'] if face.get('normal') == (0., 0., 1.))
        name, params = forms.to_command(form, self.session, selection={'faces': [face['id']]})
        self.assertEqual(name, 'extrude')
        self.assertEqual(params['target'], [{'point': [round(coordinate, 6) for coordinate in face['center']]}])
        self.assertEqual(params['body_scope'], [target])


if __name__ == '__main__':
    unittest.main()
