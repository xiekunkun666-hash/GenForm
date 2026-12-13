"""动作表、命令工具箱、快捷键设置、界面语言。"""
from __future__ import annotations

import json
import os
import sys
from PySide6.QtCore import Property, Slot

from .. import actions, command_search, features, i18n
from ..i18n import localized
from .common import DRAW_TOOLS, RESERVED_KEYS
from .signals import languageChanged, settingsChanged


class ShortcutMixin:
    """动作表 (快捷键和手势轮都从这里走) (控制器的一部分)。"""

    def _action_allowed(self, identifier):
        if identifier not in actions.BY_ID:
            return False
        if identifier.startswith(('file.', 'app.')):
            return True
        if identifier.startswith('assembly.'):
            return self._kind == 'assembly' and self._sketch is None
        if identifier.startswith('drawing.'):
            if identifier == 'drawing.return':
                return self._has_drawing_return() and self._sketch is None and not self.session.busy
            if identifier == 'drawing.edit_part':
                return self._kind == 'drawing' and not self.session.busy and not self.drawing._assembly_source()
            if identifier == 'drawing.reselect':
                return self._kind == 'drawing' and self.drawing._can_reselect()
            if identifier == 'drawing.project':
                return self._kind == 'drawing' and self.drawing._can_project()
            if identifier == 'drawing.dimension':
                return self._kind == 'drawing' and self.drawing._is_model_page()
            if identifier == 'drawing.add_sheet':
                return self._kind == 'drawing' and self.drawing._can_add_sheet()
            if identifier == 'drawing.rename_sheet':
                return self._kind == 'drawing' and self.drawing._can_rename_sheet()
            if identifier == 'drawing.delete_sheet':
                return self._kind == 'drawing' and self.drawing._can_delete_sheet()
            if identifier == 'drawing.model_page':
                return self._kind == 'drawing' and not self.drawing._running and self.drawing._page > 0
            if identifier == 'drawing.next_page':
                return self._kind == 'drawing' and not self.drawing._running and self.drawing._page + 1 < self.drawing._page_count()
            if identifier == 'drawing.prev_page':
                return self._kind == 'drawing' and not self.drawing._running and self.drawing._page > 0
            if identifier in ('drawing.section', 'drawing.offset_section', 'drawing.detail'):
                return self._kind == 'drawing' and self.drawing._can_derive()
            if identifier == 'drawing.bom':
                return self._kind == 'drawing' and (self.drawing._bom_on or self.drawing._can_bill())
            if identifier in ('drawing.balloon', 'drawing.auto_balloon'):
                return self._kind == 'drawing' and (self.drawing._tool == identifier[8:] or self.drawing._can_balloon())
            if identifier == 'drawing.balloon_relink':
                return self._kind == 'drawing' and self.drawing._can_relink_balloon()
            return self._kind == 'drawing'
        if self._kind == 'part':
            return True
        if self._kind == 'drawing':
            if identifier == 'edit.undo':
                return self.canUndo
            if identifier == 'edit.redo':
                return self.canRedo
            return identifier == 'edit.delete'
        if identifier.startswith(('tool:', 'sketch.')):
            return True
        if identifier.startswith('edit.') or identifier == 'view:normal':
            return self._sketch is not None
        return identifier.startswith(('view:', 'view.', 'style:')) or identifier in ('eval.measure', 'eval.check')

    # ---- 动作表: 快捷键和手势轮都从这里走 ----
    @Slot(str)
    @Slot(str, bool)
    def runAction(self, identifier, keyboard=False):
        """执行动作表 (actions.py) 里的一个动作。"""
        if not self._action_allowed(identifier):
            return
        if identifier.startswith('file.') and self._block_path_draft():
            return
        head, _, name = identifier.partition(':')
        if head == 'cmd':
            self.startCommand(name)
        elif head == 'tool':
            if keyboard and name == 'arc' and self._sketch is not None and self._sketch.toggle_line_arc():
                self._sketch_changed()
            else:
                self.useSketchTool(name)
        elif head == 'view':
            self.viewAction(name)
        elif head == 'style':
            self.setDisplayStyle(name)
        elif identifier == 'sketch.start':
            if self._sketch is None:            # 已经在草图里: 不做事 (免得一个字母键把草图退出去)
                self.startSketch()
        elif identifier == 'file.new':
            self.dialogRequested.emit('new')
        elif identifier == 'file.save':
            saved = {'part': self.session.document.path, 'assembly': self.sim.path, 'drawing': self.drawing.path}[self._kind]
            self.saveDocument('') if saved else self.dialogRequested.emit('save')
        elif identifier in ('file.open', 'file.export', 'app.settings', 'app.commands'):
            self.dialogRequested.emit(identifier.partition('.')[2])
        elif identifier == 'view.orient':
            self.dialogRequested.emit('orient')
        elif identifier.startswith('sketch.') and identifier[7:] in ('pattern', 'cpattern', 'relation', 'repair', 'copy_edges', 'silhouette', 'section'):
            self.sketchPick(identifier[7:])
        elif identifier == 'edit.delete' and self._kind == 'drawing':
            self.drawing.deleteSelected()
        else:
            {'sim.static': lambda: self.sim.open('static'), 'sim.drag': lambda: self.sim.open('drag'),
             'sim.assembly': lambda: self.sim.open('assembly'),
             'eval.measure': self.toggleMeasure, 'eval.process': self.bindProcesses, 'eval.check': self.runCheck,
             'edit.undo': self.undo, 'edit.redo': self.redo, 'edit.delete': self.deleteSelected,
             'sketch.finish': self.finishSketch, 'sketch.cancel': self.cancelSketch, 'sketch.rapid': self.toggleRapidSketch,
             'assembly.insert': lambda: self.dialogRequested.emit('part'), 'assembly.interference': self.sim.runInterference,
             'assembly.mate': self.sim.startFaceMate,
             'assembly.drawing': lambda: self.newOf('drawing'),
             'assembly.bom': lambda: self.dialogRequested.emit('bom'), 'drawing.part': lambda: self.dialogRequested.emit('part'),
             'drawing.bom': self.drawing.toggleBill, 'drawing.balloon': lambda: self.drawing.useTool('balloon'),
             'drawing.auto_balloon': lambda: self.drawing.useTool('auto_balloon'),
             'drawing.balloon_relink': self.drawing.relinkBalloon,
             'drawing.dimension': lambda: self.drawing.useTool('dimension'), 'drawing.fit': self.drawing.fit,
             'drawing.add_sheet': self.drawing.addSheet,
             'drawing.rename_sheet': lambda: self.dialogRequested.emit('renameDrawingSheet'),
             'drawing.delete_sheet': lambda: self.dialogRequested.emit('deleteDrawingSheet'),
             'drawing.model_page': lambda: self.drawing.setPage(0),
             'drawing.next_page': lambda: self.drawing.setPage(self.drawing._page + 1),
             'drawing.prev_page': lambda: self.drawing.setPage(self.drawing._page - 1),
             'drawing.section': lambda: self.drawing.useTool('section'), 'drawing.detail': lambda: self.drawing.useTool('detail'),
             'drawing.offset_section': lambda: self.drawing.useTool('offset_section'),
             'drawing.reselect': self.drawing.reselectSelected, 'drawing.project': self.drawing.project,
             'drawing.edit_part': self.backToPart, 'drawing.return': self.backToDrawing,
             'view.section': lambda: self.toggleViewSetting('section'),
             'view.perspective': lambda: self.toggleViewSetting('perspective'),
             'view.planes': lambda: self.toggleShow('main_planes')}[identifier]()

    def _command_available(self, identifier):
        if identifier == 'app.commands' or not self._action_allowed(identifier):
            return False
        if self._start:
            return identifier in command_search.QUICK['start']
        head, _, name = identifier.partition(':')
        if self._spatial is not None:
            return head in ('view', 'style') or identifier.startswith(('view.', 'app.', 'edit.'))
        if self._sketch is not None:
            if head == 'cmd':
                return features.takes_sketch(name)
            return not identifier.startswith(('sim.', 'eval.')) and identifier != 'sketch.start'
        if identifier.startswith('sketch.'):
            return identifier in ('sketch.start', 'sketch.rapid')
        return head != 'tool' or name in DRAW_TOOLS

    def _command_workspace(self):
        return 'start' if self._start else ('sketch' if self._sketch is not None else self._kind)

    @Slot(str, result='QVariantList')
    def commandResults(self, query):
        favorites = self.settings.favorite_commands(self._command_workspace())
        rows = []
        for action in actions.ACTIONS:
            identifier = action['id']
            if self._command_available(identifier):
                title = '导出' if identifier == 'file.export' and self._kind != 'part' else action['title']
                if identifier == 'drawing.return' and self._save_part_on_drawing_return():
                    title = '保存零件并返回工程图'
                rows.append(dict(action, title=i18n.tr(title), group=i18n.tr(action['group']),
                                 key=self.settings.key(identifier), pinned=identifier in favorites))
        return command_search.search(query, rows, favorites)

    @Slot(result=bool)
    def hasCustomCommandFavorites(self):
        return self._command_workspace() in self.settings.command_favorites

    @Slot(str)
    def toggleCommandFavorite(self, identifier):
        workspace = self._command_workspace()
        if workspace not in command_search.CUSTOM_WORKSPACES or not self._command_available(identifier):
            return
        favorites = self.settings.favorite_commands(workspace)
        if identifier in favorites:
            favorites.remove(identifier)
        else:
            favorites.insert(0, identifier)
        if self.settings.set_favorite_commands(workspace, favorites):
            self.commandFavoritesChanged.emit()

    @Slot(str, int)
    def moveCommandFavorite(self, identifier, step):
        workspace = self._command_workspace()
        if workspace not in command_search.CUSTOM_WORKSPACES or step not in (-1, 1):
            return
        favorites = self.settings.favorite_commands(workspace)
        visible = [item for item in favorites if self._command_available(item)]
        if identifier not in visible:
            return
        target = visible.index(identifier) + step
        if not 0 <= target < len(visible):
            return
        start, end = favorites.index(identifier), favorites.index(visible[target])
        favorites[start], favorites[end] = favorites[end], favorites[start]
        if self.settings.set_favorite_commands(workspace, favorites):
            self.commandFavoritesChanged.emit()

    @Slot()
    def resetCommandFavorites(self):
        if self.settings.reset_favorite_commands(self._command_workspace()):
            self.commandFavoritesChanged.emit()

    @Slot(str)
    def runPaletteCommand(self, identifier):
        if self._command_available(identifier):
            self.runAction(identifier)

    @Property('QVariantList', notify=settingsChanged)
    def shortcuts(self):
        """现在生效的快捷键: [{'id', 'key'}...] (没有键的不在里面)。"""
        return [{'id': row['id'], 'key': self.settings.key(row['id'])} for row in actions.ACTIONS if self.settings.key(row['id'])]

    @Property('QVariantMap', notify=settingsChanged)
    def keyMap(self):
        """动作 id → 快捷键 (按钮的悬停说明里显示)。"""
        return {row['id']: self.settings.key(row['id']) for row in actions.ACTIONS}

    @Property('QVariantList', notify=settingsChanged)
    @localized
    def actionTable(self):
        """设置页里的那张表: 每个功能一行。"""
        return [dict(row, key=self.settings.key(row['id']), changed=self.settings.key(row['id']) != row['default'])
                for row in actions.ACTIONS]

    @Property('QVariantList', notify=settingsChanged)
    @localized
    def actionGroups(self):
        return list(actions.GROUPS)

    @Slot(int, int, result=str)
    def keyText(self, key, modifiers):
        """按下的键 → 快捷键的写法 ("Ctrl+Shift+Z")。只按了 Ctrl / Shift 这类修饰键时是空的。"""
        from PySide6.QtCore import QKeyCombination, Qt
        from PySide6.QtGui import QKeySequence
        if key in (Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta, Qt.Key_AltGr, Qt.Key_CapsLock, Qt.Key_NumLock, Qt.Key_unknown, 0):
            return ''
        try:
            held = Qt.KeyboardModifier(modifiers) & (Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier | Qt.MetaModifier)
            return QKeySequence(QKeyCombination(held, Qt.Key(key))).toString()
        except (ValueError, TypeError):
            return ''

    @Slot(str, str)
    def setShortcut(self, identifier, key):
        """给一个功能定快捷键 (key 为空 = 不要快捷键)。这个键原来给了别的功能的, 那边自动让出来。"""
        if identifier not in actions.BY_ID:
            return
        if key.lower() in RESERVED_KEYS:
            self.notice.emit('Esc 和回车固定用来取消和确认，不能改派给别的功能')
            return
        taken = self.settings.set_key(identifier, key)
        if taken:
            names = '、'.join(f'“{actions.BY_ID[other]["title"]}”' for other in taken)
            self.notice.emit(f'{key} 原来是{names}的快捷键，现在改给“{actions.BY_ID[identifier]["title"]}”了')
        self.settingsChanged.emit()

    @Slot(str)
    def resetShortcut(self, identifier):
        if identifier in actions.BY_ID:
            self.setShortcut(identifier, actions.BY_ID[identifier]['default'])

    @Slot()
    def resetShortcuts(self):
        self.settings.reset_keys()
        self.settingsChanged.emit()

    @Property('QVariantMap', notify=settingsChanged)
    @localized
    def gestureWheels(self):
        """两套手势轮现在的 8 格: {'model': [...], 'sketch': [...]}。"""
        return {which: self._wheel_rows(which) for which in actions.GESTURES}

    @Slot(str, int, str)
    def setGesture(self, which, index, identifier):
        if which in actions.GESTURES and 0 <= index < 8 and identifier in actions.BY_ID:
            self.settings.set_wheel(which, index, identifier)
            self.settingsChanged.emit()
            self.sketchChanged.emit()

    @Slot()
    def resetGestures(self):
        self.settings.reset_wheels()
        self.settingsChanged.emit()
        self.sketchChanged.emit()

    @Property(str, constant=True)
    def settingsPath(self):
        return self.settings.file

    @Property(str, notify=settingsChanged)
    def navigationPreset(self):
        return self.settings.navigation

    @Slot(str)
    def setNavigationPreset(self, preset):
        if self.settings.set_navigation(preset):
            if self.viewport is not None:
                self.viewport.navigation_preset = self.settings.navigation
            self.settingsChanged.emit()

    # ---- 界面语言 ----
    @Property(str, notify=languageChanged)
    def language(self):
        return i18n.language()

    @Property('QVariantList', constant=True)
    def languages(self):
        return [{'id': code, 'title': title} for code, title in i18n.LANGUAGES]

    @Slot(str)
    def setLanguage(self, code):
        """换界面语言 (zh / en): 立刻生效, 记进用户设置。"""
        if code == i18n.language() or code not in dict(i18n.LANGUAGES):
            return
        i18n.set_language(code)
        self.settings.set_language(code)
        self.languageChanged.emit()         # QML 里 qsTr 的文字: 启动代码接着这个信号让引擎重新翻译
        for signal in (self.changed, self.formChanged, self.sketchChanged, self.viewChanged, self.settingsChanged,
                       self.measureChanged, self.hoverTextChanged):
            signal.emit()

    @Slot(str, result=str)
    def tr(self, text):
        """一句中文 → 现在的界面语言 (提示条、视图里的文字用)。"""
        return i18n.tr(text)

    @Property('QVariantMap', constant=True)
    def aiGuide(self):
        """设置页 "AI 接口" 里给人照着抄的几段: 接 Claude Code 的命令、MCP 配置、自己写程序连的例子、说明文档在哪。"""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        python = sys.executable.replace('pythonw.exe', 'python.exe')       # 桌面快捷方式用的是不带控制台的那个, MCP 要带的
        launcher = os.path.join(root, 'genform_mcp.py')
        port = self.api_port or 9631
        return {
            'port': self.api_port,
            'claude': f'claude mcp add genform -- "{python}" "{launcher}"',
            'mcp': json.dumps({'mcpServers': {'genform': {'command': python, 'args': [launcher]}}}, ensure_ascii=False, indent=2),
            'raw': 'import json, socket\n'
                   f'link = socket.create_connection(("127.0.0.1", {port}))\n'
                   'reader = link.makefile(encoding="utf-8")\n'
                   'def ask(cmd, **args):\n'
                   '    link.sendall((json.dumps({"cmd": cmd, "args": args}) + "\\n").encode("utf-8"))\n'
                   '    return json.loads(reader.readline())\n'
                   'print([tool["name"] for tool in ask("tools")["tools"]])',
            'doc': os.path.join(root, 'README.md'),
        }
