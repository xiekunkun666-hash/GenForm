import os
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtGui import QGuiApplication

from genform import i18n
from genform.app import AppController
from genform.session import Session


class CommandPaletteTests(unittest.TestCase):
    def setUp(self):
        self.qt = QGuiApplication.instance() or QGuiApplication([])
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {'GENFORM_SETTINGS': os.path.join(folder, 'settings.json')}))
        self.addCleanup(i18n.set_language, i18n.language())
        self.app = AppController(Session())
        self.addCleanup(self.app.session.close)

    def ids(self, query=''):
        return [row['id'] for row in self.app.commandResults(query)]

    def test_start_page_and_part_have_different_commands(self):
        self.assertEqual(self.ids(), ['file.new', 'file.open', 'app.settings'])
        self.assertEqual(self.ids('extrude'), [])
        self.app.closeStart()
        self.assertEqual(self.ids()[0], 'sketch.start')
        self.assertNotIn('tool:trim', self.ids('剪裁'))
        self.assertNotIn('app.commands', self.ids('命令搜索'))

    def test_normalized_search_prefers_titles_and_aliases(self):
        self.app.closeStart()
        self.assertEqual(self.ids(' ＥＸＴＲＵＤＥ 　ＣＵＴ ')[0], 'cmd:cut')
        self.assertEqual(self.ids('拉伸')[0], 'cmd:extrude')
        self.assertEqual(self.ids('zoom to fit')[0], 'view:fit')
        self.assertEqual(self.ids('boolean')[0], 'cmd:combine_bodies')
        self.app.setShortcut('cmd:extrude', 'Ctrl+Shift+E')
        self.assertEqual(self.ids('ctrl+shift+e'), ['cmd:extrude'])
        self.app.setLanguage('en')
        row = self.app.commandResults('拉伸切除')[0]
        self.assertEqual((row['id'], row['title']), ('cmd:cut', 'Extrude Cut'))
        row = self.app.commandResults('Combine Bodies')[0]
        self.assertEqual((row['id'], row['title']), ('cmd:combine_bodies', 'Combine Bodies'))

    def test_switching_tools_uses_the_same_action_dispatch(self):
        self.app.closeStart()
        self.app.session.selection['plane'] = 'XY'
        self.app.runPaletteCommand('sketch.start')
        self.assertTrue(self.app.sketchActive)
        self.assertIn('tool:trim', self.ids('剪裁'))
        self.assertIn('sketch.finish', self.ids())
        self.assertNotIn('sketch.start', self.ids('草图绘制'))
        self.assertNotIn('cmd:fillet', self.ids('圆角'))
        self.app.runPaletteCommand('tool:rect')
        self.assertEqual(self.app._sketch.tool, 'rect')
        self.app.runPaletteCommand('sketch.cancel')
        self.assertFalse(self.app.sketchActive)

    def test_assembly_and_drawing_commands_are_isolated(self):
        dialogs = []
        self.app.dialogRequested.connect(dialogs.append)
        self.app.closeStart()
        self.app._set_kind('assembly')
        self.assertEqual(self.ids('bom'), ['assembly.bom'])
        self.assertEqual(self.ids('extrude'), [])
        self.app.runPaletteCommand('assembly.insert')
        self.assertEqual(dialogs, ['part'])
        self.app._set_kind('drawing')
        self.assertNotIn('assembly.insert', self.ids('insert'))
        self.assertEqual(self.ids('智能尺寸'), ['drawing.dimension'])
        self.app.runPaletteCommand('assembly.bom')
        self.assertEqual(dialogs, ['part'])
        self.app.runPaletteCommand('drawing.dimension')
        self.assertEqual(self.app.drawing.state['tool'], 'dimension')
