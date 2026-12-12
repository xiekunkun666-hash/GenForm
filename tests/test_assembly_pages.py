"""装配体的 草图 / 评估 两页: 布局草图跟着 .gasm 存取、设计树上列出来; 评估 → 测量点零部件; 状态栏的日志按钮。"""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from genform.session import Session
from tests.test_assembly_parts import Files


class Pages(unittest.TestCase):
    def setUp(self):
        self.files = Files(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.dict(os.environ, {'GENFORM_SETTINGS': os.path.join(folder.name, 'settings.json')})
        patcher.start()
        self.addCleanup(patcher.stop)
        from PySide6.QtGui import QGuiApplication
        self.qt = QGuiApplication.instance() or QGuiApplication([])
        from genform.app import AppController
        self.controller = AppController(Session())
        self.controller._set_kind('assembly')
        self.sim = self.controller.sim
        self.sim.pin()
        self.sim.addPart(self.files.block('底板', bind=True))
        self.sim.addPart(self.files.block('块', z=30, w=10, h=10, bind=True))      # 隔 20 mm

    def run_command(self, command, **args):
        replies = []
        self.controller.session.execute(command, args, replies.append)
        self.assertTrue(replies[0]['ok'], replies[0].get('error'))
        return replies[0]

    def test_assembly_has_sketch_and_evaluate_pages(self):
        for page in ('sketch', 'evaluate', 'assembly'):
            self.controller.setTab(page)
            self.assertEqual(self.controller.tab, page)
        self.controller.setTab('feature')                              # 装配体里没有特征页
        self.assertEqual(self.controller.tab, 'assembly')

    def test_layout_sketch_is_saved_with_the_assembly(self):
        self.assertTrue(self.sim.layout_mode())
        self.run_command('sketch', shapes=[{'type': 'line', 'x1': 0, 'y1': 0, 'x2': 100, 'y2': 0}], plane='XY', offset=0.0)
        sketches = self.controller.layoutSketches
        self.assertEqual(len(sketches), 1)
        self.assertTrue(self.controller.title.endswith(' *'))         # 画了布局草图: 装配体算改过
        where = os.path.join(self.files.folder.name, 'layout.gasm')
        self.sim.saveAssembly(where)
        with open(where, encoding='utf-8') as handle:
            saved = json.load(handle)
        self.assertEqual([feature['type'] for feature in saved['layout']['features']], ['sketch'])
        self.assertFalse(self.controller.title.endswith(' *'))
        self.controller.backToPart()
        self.controller.newOf('part')                                   # 换掉底下的文档
        self.controller.openDocument(where)
        self.assertEqual(self.controller.docKind, 'assembly')
        self.assertEqual([row['name'] for row in self.controller.layoutSketches], [sketches[0]['name']])
        self.assertEqual(len(self.sim._parts), 2)

    def test_component_sketch_saves_to_part_and_keeps_layout(self):
        shape = {'type': 'line', 'x1': 0, 'y1': 0, 'x2': 8, 'y2': 0}
        self.run_command('sketch', name='布局参考', shapes=[shape], plane='XY', offset=0.0)
        where = os.path.join(self.files.folder.name, 'with-part-sketch.gasm')
        self.sim.saveAssembly(where)
        path = self.sim._parts[1]['path']
        self.controller.session.selection['plane'] = 'XZ'
        self.controller.contextAction('part:1', 'sketch')
        self.assertEqual(self.controller.docKind, 'part')
        self.assertEqual(self.controller.session.document.path, path)
        self.assertEqual(self.controller.returnAssembly, 'with-part-sketch')
        self.assertTrue(self.controller._picking_plane)
        self.assertFalse(self.controller.sketchActive)
        top = next(face for face in self.controller.session.model['faces'] if (face.get('normal') or [0, 0, 0])[2] > 0.99)
        self.controller._on_picked('face', top['id'], False)
        self.assertTrue(self.controller.sketchActive)
        from genform import planes
        origin, _, _, _ = planes.frame(self.controller._sketch.plane, self.controller._sketch.offset)
        self.assertAlmostEqual(origin[2], top['center'][2])
        self.assertEqual(self.controller._sketch.face_ref, {'feature': top['feature'], 'cap': 'end'})
        self.controller._sketch.shapes = [shape]
        self.controller.finishSketch()
        self.controller.backToAssembly()
        self.assertEqual(self.controller.docKind, 'assembly')
        self.assertEqual(self.sim._parts[1]['path'], path)
        self.assertEqual([row['name'] for row in self.controller.layoutSketches], ['布局参考'])
        with open(path, encoding='utf-8') as handle:
            features = json.load(handle)['features']
        self.assertEqual(features[-1]['type'], 'sketch')
        self.assertEqual(features[-1]['params']['face_ref'], {'feature': top['feature'], 'cap': 'end'})
        part = Session()
        replies = []
        part.execute('open_document', {'path': path}, replies.append)
        self.assertTrue(replies[0]['ok'], replies[0].get('error'))
        part.execute('edit_feature', {'id': top['feature'], 'params': {'distance': 20}}, replies.append)
        self.assertTrue(replies[-1]['ok'], replies[-1].get('error'))
        self.assertAlmostEqual(part.model['sketch_planes'][features[-1]['id']]['origin'][2], top['center'][2] + 10)

    def test_component_sketch_prompts_to_save_assembly(self):
        notices = []
        self.controller.notice.connect(notices.append)
        self.controller.contextAction('part:1', 'sketch')
        self.assertEqual(self.controller.docKind, 'assembly')
        self.assertFalse(self.controller._picking_plane)
        self.assertTrue(any('先保存装配体' in notice for notice in notices))

    def test_measure_two_parts(self):
        self.controller.setTab('evaluate')
        self.controller.toggleMeasure()
        self.assertTrue(self.controller.measuring)
        self.controller._on_picked('component', 0, False)
        rows = {row['label']: row['value'] for row in self.controller.measure['rows']}
        self.assertEqual(rows['长 (X)'], '40 mm')
        self.assertIn('体积', rows)
        self.controller._on_picked('component', 1, False)
        rows = {row['label']: row['value'] for row in self.controller.measure['rows']}
        self.assertEqual(rows['最短距离'], '20 mm')
        self.assertEqual(rows['ΔZ'], '20 mm')
        self.assertEqual(self.sim._measured, {0, 1})
        self.controller.toggleMeasure()
        self.assertFalse(self.controller.measuring)
        self.assertEqual(self.sim._measured, set())

    def test_measure_part_edges(self):
        import numpy as np
        from genform.kernel import assembly
        meshes = assembly.meshes([], None, {'parts': [dict(part) for part in self.sim._posed_parts()]})
        extras = [dict(mesh, pick=number) for number, mesh in enumerate(meshes)]

        class View:
            _data, _hover, pick_vertices, click_at = {'extras': extras}, None, False, (0.0, 0.0)

            def plane_shown(self, plane):
                return False

            def set_overlay(self, *args, **kwargs):
                self.overlay = args

            def set_extras(self, parts):
                pass

            def fit(self):
                pass
        view = View()
        self.controller.viewport = view
        self.controller.setTab('evaluate')
        self.controller.toggleMeasure()
        lines = [int(edge) for edge in np.flatnonzero(extras[0]['edge_kind'] == 0)]
        longest = max(lines, key=lambda edge: extras[0]['edge_length'][edge])
        view._hover = ('part_edge', (0, longest))
        self.controller._on_picked('component', 0, False)
        rows = {row['label']: row['value'] for row in self.controller.measure['rows']}
        self.assertEqual(rows['长度'], '40 mm')                       # 底板 40 宽
        top = next(edge for edge in np.flatnonzero(extras[1]['edge_kind'] == 0) if extras[1]['edge_length'][edge] > 9.9)
        view._hover = ('part_edge', (1, int(top)))
        self.controller._on_picked('component', 1, False)
        rows = {row['label']: row['value'] for row in self.controller.measure['rows']}
        self.assertIn('最短距离', rows)
        self.assertIn('夹角', rows)
        self.assertTrue(view.overlay[0])                               # 两条边描出来了

    def test_log_button_only_toggles_until_explicit_check(self):
        self.assertFalse(self.controller.checkOpen)
        self.controller.toggleCheckLog()
        self.assertTrue(self.controller.checkOpen)
        self.assertEqual(self.controller.checkIssues, [])
        self.controller.runCheck()
        self.assertTrue(self.controller.checkIssues)
        self.controller.toggleCheckLog()
        self.assertFalse(self.controller.checkOpen)
        self.controller.toggleCheckLog()                                # 有结果: 直接拉出来
        self.assertTrue(self.controller.checkOpen)
        self.controller._set_kind('part')                               # 换了文档种类: 旧结果清掉
        self.assertEqual(self.controller.checkIssues, [])


if __name__ == '__main__':
    unittest.main()
