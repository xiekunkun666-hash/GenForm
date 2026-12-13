"""执行命令、撤销重做、新建打开保存导出、特征列表上的操作、键盘 (Esc / 回车 / Delete)。"""
from __future__ import annotations

import os
from PySide6.QtCore import Property, Slot

from ..document import DocumentError
from ..features import BODY_PATTERNS
from .common import _local
from .signals import startChanged

RECENT_KINDS = {'.gform': 'part', '.gasm': 'assembly', '.gdrw': 'drawing', '.step': 'step', '.stp': 'step', '.stl': 'stl'}


class DocumentMixin:
    """执行命令 (控制器的一部分)。"""

    # ---- 开始页 (刚打开软件: 选新建零件 / 装配体 / 工程图, 或者打开最近的文件) ----
    @Property(bool, notify=startChanged)
    def startPage(self):
        return self._start

    @Property('QVariantList', notify=startChanged)
    def recentFiles(self):
        """最近的文件 (还在的): [{path, name, folder, kind, time}...]。"""
        import time
        rows = []
        for file in self.settings.recent:
            kind = RECENT_KINDS.get(os.path.splitext(file)[1].lower())
            if kind is None or not os.path.isfile(file):
                continue
            rows.append({'path': file, 'name': os.path.splitext(os.path.basename(file))[0], 'folder': os.path.dirname(file),
                         'kind': kind, 'time': time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(file)))})
        return rows

    def _set_start(self, shown):
        if shown != self._start:
            self._start = shown
            self.startChanged.emit()

    @Slot()
    def closeStart(self):
        self._set_start(False)

    @Slot()
    def showStart(self):
        """点标题栏左上角的标志: 回到开始页 (开着的文档不动, 选了别的才换)。"""
        if self._sketch is None and not self._block_path_draft():
            self._stop_plane_reselect()
            self.sim.cancelFaceMate()
            self._set_start(True)

    @Slot(str)
    def forgetRecent(self, path):
        self.settings.forget(_local(path))
        self.startChanged.emit()

    def _remember(self, path):
        if path and os.path.isfile(path):
            self.settings.remember(path)
            self.startChanged.emit()

    # ---- 执行命令 ----
    def _run(self, name, args=None, done=None):
        if self._block_path_draft():
            return
        def reply(result):
            if not result.get('ok'):
                self.notice.emit(result.get('error', '操作失败'))
            if done:
                done(result)
            self.changed.emit()
        self.session.execute(name, args or {}, reply)

    def _leave_modes(self):
        """做别的事之前: 关掉参数面板, 不再等着选基准面。正在编辑草图时不许切走 (返回 False)。"""
        if self._block_path_draft():
            return False
        if self._sketch is not None:
            self.notice.emit('正在编辑草图：先点“完成草图”或“放弃”')
            return False
        self._stop_measure()
        self.sim.cancelFaceMate()
        self.sim.close()
        self._close_form()
        self._stop_picking_plane()
        return True

    @Slot()
    def undo(self):
        if self._kind == 'drawing':
            self.drawing.undo()
            return
        if self._sketch is not None:
            self._restore_sketch_step(self._sketch_history, self._sketch_redo)
            return
        if self._spatial is not None:
            self._step_spatial(False)
            return
        if self._surface_sketch is not None:
            self._step_surface_sketch(False)
            return
        self._close_form()
        self._run('undo')

    @Slot()
    def redo(self):
        if self._kind == 'drawing':
            self.drawing.redo()
            return
        if self._sketch is not None:
            self._restore_sketch_step(self._sketch_redo, self._sketch_history)
            return
        if self._spatial is not None:
            self._step_spatial(True)
            return
        if self._surface_sketch is not None:
            self._step_surface_sketch(True)
            return
        self._close_form()
        self._run('redo')

    @Slot()
    def newDocument(self):
        if self._leave_modes():
            self._run('new_document')

    @Slot(str)
    def openDocument(self, path, part_opened=None):
        """按扩展名打开: .gform 零件 / .gasm 装配体 / .gdrw 工程图 / .step .stp 导入成新零件。"""
        if not self._leave_modes():
            return
        self._set_return('')                    # 打开了别的文档: 不再是 "从装配体过来的" (打开零件那里会再记上)
        self._set_start(False)
        target = _local(path)
        kind = os.path.splitext(target)[1].lower()
        if kind == '.gasm':
            self._set_kind('part')
            self._set_kind('assembly')
            self.sim.pin()
            if self.sim.openAssembly(target):
                self._remember(target)
            else:
                self._set_kind('part')
        elif kind == '.gdrw':
            self._set_kind('drawing')
            if self.drawing.open(target):
                self._remember(target)
            else:
                self._set_kind('part')
        elif kind in ('.step', '.stp'):
            self._set_kind('part')
            self._open_step(target)
        elif kind == '.stl':
            self._open_components([target])
        else:
            self._set_kind('part')

            def opened(result):
                if result.get('ok'):
                    self._remember(target)
                    if part_opened and self._kind == 'part' and self.session.document.path == target:
                        part_opened()

            self._run('open_document', {'path': target}, opened)

    def _open_step(self, target):
        """别的 CAD 的 STEP: 开一个新零件, 第一个特征是 "导入实体" (文档里只记路径, 可以接着切除、打孔)。"""
        name = os.path.splitext(os.path.basename(target))[0]
        self.notice.emit(f'正在导入 {os.path.basename(target)}，大文件要等几十秒')
        self._run('new_document', {}, lambda result: result.get('ok') and self._run(
            'import_step', {'path': target, 'name': name}, lambda done: done.get('ok') and self._remember(target)))

    @Slot('QVariantList')
    def dropFiles(self, paths):
        self.openFiles(paths)

    @Slot('QVariantList')
    def openFiles(self, paths):
        if not self._leave_modes():
            return
        files = [_local(path.toString() if hasattr(path, 'toString') else path) for path in paths]
        files = [os.path.normpath(path) for path in files if os.path.isfile(path)]
        kinds = [os.path.splitext(path)[1].lower() for path in files]
        documents = [path for path, kind in zip(files, kinds) if kind in ('.gasm', '.gdrw')]
        parts = [path for path, kind in zip(files, kinds) if kind in ('.gform', '.step', '.stp', '.stl')]
        if documents:
            if len(documents) > 1:
                self.notice.emit('装配体和工程图请一次打开一个；多个零件、STEP、STL 可以一起加载')
                return
            self.openDocument(documents[0])
            if parts:
                self.notice.emit('已打开所选文档；同批零件文件请另行拖入或选择')
        elif self._kind == 'assembly' and parts:
            self._set_start(False)
            self.sim.addParts(parts)
        elif len(parts) > 1 or (parts and parts[0].lower().endswith('.stl')):
            self._open_components(parts)
        elif parts:
            self.openDocument(parts[0])
        else:
            self.notice.emit('请选择 GenForm 文件 (.gform / .gasm / .gdrw)、STEP (.step / .stp) 或 STL (.stl)')
        ignored = len(paths) - len(documents) - len(parts)
        if ignored and (documents or parts):
            self.notice.emit(f'已跳过 {ignored} 个不支持或不存在的文件')

    def _open_components(self, paths):
        self._set_return('')
        self._set_start(False)
        self._set_kind('part')
        self._set_kind('assembly')
        self.sim.pin()
        self.sim.addParts(paths)
        message = f'已加入 {len(paths)} 个文件，保留原始坐标'
        if any(path.lower().endswith('.stl') for path in paths):
            message += '；STL 为网格参考，不能进行精确实体运算'
        self.notice.emit(message)
        for path in paths:
            self._remember(path)

    @Slot(str)
    def saveDocument(self, path):
        if self._kind == 'assembly':
            self.sim.saveAssembly(_local(path))
            self._remember(self.sim.path)
        elif self._kind == 'drawing':
            self.drawing.save(_local(path))
            self._remember(self.drawing.path)
        else:
            self._run('save_document', {'path': _local(path)} if path else {},
                      lambda result: result.get('ok') and self._remember(result.get('path') or _local(path)))

    @Slot(str)
    def exportModel(self, path):
        target = _local(path)
        if self._kind == 'assembly':
            self.sim.exportAssembly(target)
            return
        if self._kind == 'drawing':
            self.drawing.export(target)
            return
        self._run('export', {'path': target},
                  lambda result: result.get('ok') and self.notice.emit(f'已导出到 {target}'))

    @Slot(str)
    def setView(self, name):
        if self.viewport is not None:
            self.viewport.setView(name)

    @Slot()
    def toggleMaximize(self):
        from ..win32_frame import native_max_toggle
        native_max_toggle(self.window)

    # ---- 特征列表上的操作 ----
    @Slot(str)
    def selectFeature(self, identifier):
        if (self._form is not None and self._form['kind'] in BODY_PATTERNS and self._form.get('active') == 'features'
                and not self._form.get('input_wait') and not self._form.get('input_error') and self._form_take(('features',), identifier)):
            return
        if self.session.selection.pop('body', None):
            self.session.selection['faces'] = []
        self.session.selection['feature'] = identifier or None
        self._push_selection()

    @Slot(str)
    def deleteFeature(self, identifier):
        if self._leave_modes():
            self._run('delete_feature', {'id': identifier})

    @Slot(str)
    def toggleSuppress(self, identifier):
        try:
            suppressed = bool(self.session.document.find(identifier).get('suppressed'))
        except DocumentError as error:
            self.notice.emit(str(error))
            return
        self._run('suppress_feature', {'id': identifier, 'suppressed': not suppressed})

    @Slot(int)
    def rollbackTo(self, count):
        self._run('rollback', {'count': count} if count >= 0 else {})

    # ---- 键盘 (QML 的快捷键转过来) ----
    @Slot()
    def escape(self):
        if self._kind == 'drawing':
            self.drawing.cancel()
            return
        if self.viewport is not None and self.viewport.cancel_zoom():
            return
        if self._plane_pick is not None:
            self._stop_plane_reselect()
            return
        if self._measure is not None:
            self._stop_measure()
            return
        if self.sim.faceMate['active']:
            self.sim.cancelFaceMate()
            return
        if self.sim.mode:
            self.sim.close()
            return
        if self._sketch is not None:
            if self._sketch.key('escape'):
                self._sync_sketch()
            return                          # 草图里按到头也不退出: 退出草图要点 "完成" 或 "放弃", 免得误触丢东西
        if self._picking_plane:
            self._pending_tool = 'select'       # 快速草图连着画的那一串到此为止
            self._stop_picking_plane()
            return
        if self._spatial is not None and self._spatial.picking_plane:
            self._set_spatial_plane_picking(False)
            return
        if self._surface_sketch is not None and self._surface_sketch.picking_face and self._surface_sketch.face is not None:
            self._pick_surface_face(False)
            return
        if self._form is not None:
            self._close_form()
            return
        self.session.selection.update(faces=[], edges=[], plane=None, body=None)
        self._push_selection()

    @Slot()
    def enterKey(self):
        if self._kind == 'drawing':
            if self.drawing._auto_balloon_ready():
                self.drawing.placeAutoBalloons()
            else:
                self.drawing.previewOffsetSection()
        elif self.sim.faceMate['active']:
            self.sim.acceptFaceMate()
        elif self._plane_pick is not None:
            self.acceptSketchPlane()
        elif self._spatial is not None:
            self._accept_spatial()
        elif self._surface_sketch is not None:
            self._accept_surface_sketch()
        elif self._sketch is not None and self._sketch.key('enter'):
            self._sketch_changed()

    @Slot()
    def deleteSelected(self):
        if self._spatial is not None:
            if self._spatial.delete_selected():
                self._sync_spatial(geometry=True)
            return
        if self._surface_sketch is not None:
            if self._surface_sketch.delete_selected():
                self._sync_surface_sketch(preview=True)
            return
        if self._sketch is not None:
            if self._sketch.key('delete'):
                self._sketch_changed()
            return
        identifier = self.session.selection.get('feature')
        if identifier:
            self.deleteFeature(identifier)
