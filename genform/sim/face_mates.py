"""装配配合面板：管理选面、临时摆放，以及正式保存的面引用。"""
from __future__ import annotations

import os

import numpy as np
from PySide6.QtCore import Property, Slot

from .. import assembly_mates as mating, i18n
from .common import placed_mesh
from .signals import changed


FACE_COLORS = ((0.21, 0.58, 1.0), (0.18, 0.74, 0.43))
MATE_FIELDS = {'plane': {'value': '0'}, 'angle': {'value': '90'},
               'limit_distance': {'min': '0', 'max': '10'}, 'limit_angle': {'min': '0', 'max': '180'}}


class FaceMateMixin:
    def _face_mates_init(self):
        self._mate_draft = None
        self._mate_errors = {}
        self._limit_feedback = (-1, '')
        self._mesh_sources = {}
        self._mesh_loading = False

    @staticmethod
    def _mesh_stamp(part):
        try:
            stat = os.stat(part['path'])
            return part['path'], stat.st_mtime_ns, stat.st_size
        except OSError:
            return part['path'], None, None

    def _mate_sources_changed(self, indices):
        return any(self._parts[index]['path'] and self._mesh_sources.get(index) != self._mesh_stamp(self._parts[index])
                   for index in indices if 0 <= index < len(self._parts))

    def _face_tables(self):
        tables = {number: mesh.get('mate_faces', {}) for number, mesh in self._shown}
        current = self._mate_current_part()
        if current is not None:
            tables[current] = self.app.session.model.get('mate_faces', {})
        return tables

    def _mate_current_part(self):
        return next((number for number, part in enumerate(self._parts) if not part['path']), None)

    def _is_fixed_for_mate(self, number):
        return not self._parts[number]['path'] or (number == 0 and not any(
            row['part'] == number and row['kind'] in mating.FACE_KINDS for row in self._mates))

    def _has_face_mates(self):
        return any(row['kind'] in mating.FACE_KINDS for row in self._mates)

    def _mate_layout_ready(self):
        if not self._has_face_mates():
            return True
        parts = {index for row in self._mates if row['kind'] in mating.FACE_KINDS for index in (row['part'], row['to'])}
        if not self._mesh_loading and self._mate_sources_changed(parts):
            self.cancelFaceMate()
            self._show_parts(fit=False)
        if self._mesh_loading:
            self.app.notice.emit('正在重新计算配合，请等零件加载完成')
            return False
        return True

    def _face_transforms(self, poses):
        transforms = {}
        for number, mesh in self._shown:
            if number not in poses or mesh.get('assembly_pose') is None:
                continue
            before, origin = mesh['assembly_pose']
            after, center = mating.pose(dict(self._parts[number], **poses[number]))
            turn = after @ before.T
            shift = center - turn @ origin
            if not np.allclose(turn, np.eye(3), atol=1e-9, rtol=0) or np.linalg.norm(shift) > 1e-9:
                transforms[number] = turn, shift
        return transforms

    def _face_poses_to_parts(self, poses):
        transforms = self._face_transforms(poses)
        for index, placement in poses.items():
            self._parts[index].update(placement)
        self._shown = [(number, dict(placed_mesh(mesh, *transforms[number]), assembly_pose=mating.pose(self._parts[number])))
                       if number in transforms else (number, mesh) for number, mesh in self._shown]

    def _apply_face_layout(self):
        self._mate_errors = {}
        self._limit_feedback = (-1, '')
        if not self._has_face_mates():
            return
        tables = {index: table for index, table in self._face_tables().items() if not self._mate_sources_changed((index,))}
        poses, self._mate_errors = mating.solve(self._parts, self._mates, tables, self._param_values(report=False),
                                               motion_parts=self._motion_parts())
        self._face_poses_to_parts(poses)

    def _mate_preview_mesh(self, number, mesh):
        placement = self._mate_draft['transforms'].get(number)
        if placement is not None:
            mesh = dict(placed_mesh(mesh, *placement), alpha=min(mesh.get('alpha', 1.0), 0.78))
        if number == self._mate_skip_part():
            mesh = dict(mesh, alpha=min(mesh.get('alpha', 1.0), 0.25))
        return mesh

    def _mate_skip_part(self):
        draft = self._mate_draft
        return draft['picks'][0][0] if draft and draft['through'] and len(draft['picks']) == 1 else None

    def _mate_tinted_mesh(self, number, mesh):
        draft = self._mate_draft
        for order, (part, face) in enumerate(draft['picks']):
            if part != number or mesh.get('tri_face') is None:
                continue
            key = (id(mesh['tris']), id(mesh['tints']), order, face)
            if key not in draft['tints']:
                colors = mesh['tints'].copy()
                indices = mesh['tris'][mesh['tri_face'] == face].reshape(-1)
                colors[indices] = FACE_COLORS[order]
                draft['tints'][key] = colors
            return dict(mesh, tints=draft['tints'][key])
        return mesh

    @Property('QVariantMap', notify=changed)
    def faceMate(self):
        draft = self._mate_draft
        state = {'active': draft is not None, 'available': len(self._parts) >= 2 and not self._mesh_loading,
                 'canApply': False, 'canSwap': False, 'kind': '', 'types': [], 'picks': [], 'error': '', 'value': '0',
                 'min': '', 'max': '', 'unit': '', 'limited': False, 'flip': False, 'editing': False,
                 'through': False, 'canThrough': False}
        if draft is None:
            return state
        tables, labels = self._face_tables(), self._labels()
        picks = [{'label': labels[part], 'type': i18n.tr(mating.FACE_NAMES[entry['kind']])}
                 for part, face in draft['picks'] if (entry := tables.get(part, {}).get(face)) is not None]
        kind = draft['kind']
        choices = mating.PLANE_KINDS if draft['surface'] == 'plane' else ('cylinder',) if picks else ()
        state.update(draft['fields'].get(kind, {}))
        return dict(state, picks=picks, kind=kind, flip=draft['flip'], unit=mating.mate_unit(kind),
                    types=[{'id': key, 'title': i18n.tr(mating.FACE_KINDS[key])} for key in choices],
                    limited=kind in mating.LIMIT_KINDS,
                    canApply=draft['candidate'] is not None, canSwap=len(picks) == 2 and not self._is_fixed_for_mate(draft['picks'][1][0]),
                    error=i18n.tr(draft['error']), editing=draft['edit'] is not None, through=draft['through'],
                    canThrough=len(picks) == 1 and draft['picks'][0][0] != self._mate_current_part())

    def _open_face_mate(self, number=None):
        if self._mode != 'assembly' or not self.pinned or not self.app._leave_modes():
            return
        if self._play['on'] or any(self._joint_move(joint) is not None for joint in self._joints):
            self.app.notice.emit('请先暂停动画并把运动副复位，再添加面配合')
            return
        if number is None and not self.faceMate['available']:
            self.app.notice.emit('需要两个已加载的实体零件才能添加面配合')
            return
        if self._mesh_loading or self._mate_sources_changed(range(len(self._parts))):
            if not self._mesh_loading:
                self._show_parts(fit=False)
            if self._mesh_loading:
                self.app.notice.emit('零件正在加载，完成后再点“配合”')
                return
        tables = self._face_tables()
        available = [part for part, table in tables.items() if table and part not in self._hidden_parts
                     and (self._alone_part is None or part == self._alone_part)]
        if number is None and (len(available) < 2 or all(self._is_fixed_for_mate(part) for part in available)):
            self.app.notice.emit('需要两个已加载的实体零件才能添加面配合')
            return
        self._joint_adding = -1
        self.app._drop_context()
        self.app.setTab('assembly')
        row = self._mates[number] if number is not None else {}
        fields = {kind: dict(defaults) for kind, defaults in MATE_FIELDS.items()}
        kind = row.get('kind', '')
        if kind in fields:
            fields[kind] = {key: mating.field_text(row.get(key)) for key in fields[kind]}
        self._mate_draft = {'picks': [], 'surface': '', 'kind': kind, 'fields': fields,
                            'planeKind': kind if kind in mating.PLANE_KINDS else 'plane',
                            'flip': row.get('flip', False), 'edit': number, 'error': '', 'candidate': None,
                            'poses': {}, 'transforms': {}, 'tints': {}, 'through': False}
        if row:
            surface = mating.mates_surface(kind)
            pairs = [(row['part'], mating.face_id(tables.get(row['part'], {}), row['face'])),
                     (row['to'], mating.face_id(tables.get(row['to'], {}), row['target']))]
            if all(face is not None and tables[part][face]['kind'] == surface for part, face in pairs):
                self._mate_draft.update(picks=pairs, surface=surface)
                self._preview_face_mate()
            else:
                self._mate_draft['error'] = '找不到原来选的面，请重选两个面'
        self._show_mate_pick()

    @Slot()
    def startFaceMate(self):
        if self._mate_draft is not None:
            self.cancelFaceMate()
        else:
            self._open_face_mate()

    @Slot(int)
    def editFaceMate(self, number):
        if 0 <= number < len(self._mates) and self._mates[number]['kind'] in mating.FACE_KINDS:
            self._open_face_mate(number)

    def _show_mate_pick(self):
        draft, viewport = self._mate_draft, self.app.viewport
        if viewport is not None:
            viewport.set_mate_pick(draft is not None, self._mate_current_part(), draft['picks'] if draft is not None else [], self._mate_skip_part())
        self._push_parts()
        self.changed.emit()

    def _clear_face_mate(self):
        if self._mate_draft is None:
            return False
        self._mate_draft = None
        if self.app.viewport is not None:
            self.app.viewport.set_mate_pick(False)
        return True

    @Slot()
    def cancelFaceMate(self):
        if self._clear_face_mate():
            self._push_parts()
            self.changed.emit()

    @Slot()
    def resetFaceMatePicks(self):
        if self._mate_draft is not None:
            self._mate_draft.update(picks=[], surface='', error='', candidate=None, poses={}, transforms={}, tints={}, through=False)
            self._show_mate_pick()

    @Slot()
    def toggleMateThrough(self):
        if self.faceMate['canThrough']:
            self._mate_draft['through'] = not self._mate_draft['through']
            self._show_mate_pick()

    def pick_mate_face(self, kind, hit):
        draft = self._mate_draft
        if draft is None or not kind or len(draft['picks']) >= 2:
            return
        tables = self._face_tables()
        if kind != 'part_face':
            draft['error'] = '请选择实体上的平面或圆柱面，STL 网格不能配合'
        else:
            part, face = hit
            entry = tables.get(part, {}).get(face)
            if part in self._hidden_parts or (self._alone_part is not None and part != self._alone_part):
                draft['error'] = '请选择可见零件的面'
            elif entry is None:
                draft['error'] = '请选择平面或圆柱面'
            elif mating.face_id(tables[part], entry['ref']) != face:
                draft['error'] = '这个面无法唯一识别，请换一个面'
            elif not draft['picks']:
                surface = entry['kind']
                draft.update(picks=[hit], surface=surface, kind=draft['planeKind'] if surface == 'plane' else surface, error='')
            else:
                first = draft['picks'][0]
                if first == hit:
                    self.resetFaceMatePicks()
                    return
                if first[0] == part:
                    draft['error'] = '第二个面要选在另一个零件上'
                elif draft['surface'] != entry['kind']:
                    draft['error'] = '两个面要同为平面，或同为圆柱面'
                elif self._is_fixed_for_mate(first[0]) and self._is_fixed_for_mate(part):
                    draft['error'] = '两个零件都固定了，请选一个能移动的零件'
                else:
                    draft['picks'] = [hit, first] if self._is_fixed_for_mate(first[0]) else [first, hit]
                    draft['through'] = False
                    self._preview_face_mate()
        self._show_mate_pick()

    def _preview_face_mate(self):
        draft = self._mate_draft
        draft.update(candidate=None, poses={}, transforms={}, error='')
        if len(draft['picks']) != 2:
            return
        (part, face), (base, target) = draft['picks']
        tables = self._face_tables()
        row = {'kind': draft['kind'], 'part': part, 'to': base, 'face': tables[part][face]['ref'],
               'target': tables[base][target]['ref'], 'value': 0.0, 'flip': draft['flip']}
        known = self._param_values(report=False)
        fields = draft['fields'].get(row['kind'], {})
        row.update({key: text.strip() for key, text in fields.items()})
        try:
            mating.bounds(row, known)
        except ValueError as error:
            draft['error'] = str(error)
            return
        for key in fields:
            if not row[key].startswith('='):
                row[key] = float(row[key])
        rows = self._mates[:]
        number = draft['edit'] if draft['edit'] is not None else len(rows)
        if number == len(rows) and row in rows:
            draft['error'] = '这两个面已经添加了相同的配合'
            return
        rows[number:number + 1] = [row]
        poses, problems = mating.solve(self._parts, rows, tables, known, motion_parts=self._motion_parts())
        if number in problems:
            draft['error'] = problems[number]
        else:
            draft.update(candidate=row, poses=poses, errors=problems, transforms=self._face_transforms(poses))

    @Slot(str, str)
    def setFaceMate(self, field, text):
        draft = self._mate_draft
        if draft is None:
            return
        fields = draft['fields'].get(draft['kind'], {})
        if field == 'kind' and draft['surface'] == 'plane' and text in mating.PLANE_KINDS:
            draft['kind'] = draft['planeKind'] = text
        elif field == 'flip' and draft['surface'] == 'plane':
            draft['flip'] = text == 'true'
        elif field in fields:
            fields[field] = text
        else:
            return
        self._preview_face_mate()
        self._push_parts()
        self.changed.emit()

    @Slot()
    def swapFaceMate(self):
        if self.faceMate['canSwap']:
            self._mate_draft['picks'].reverse()
            self._mate_draft['tints'].clear()
            self._preview_face_mate()
            self._show_mate_pick()

    @Slot()
    def acceptFaceMate(self):
        draft = self._mate_draft
        if draft is None or draft['candidate'] is None:
            return
        if self._mesh_loading or self._mate_sources_changed(range(len(self._parts))):
            self.cancelFaceMate()
            if not self._mesh_loading:
                self._show_parts(fit=False)
            self.app.notice.emit('零件文件有更新，加载完成后请重新选面')
            return
        number = draft['edit'] if draft['edit'] is not None else len(self._mates)
        self._mates[number:number + 1] = [draft['candidate']]
        self._face_poses_to_parts(draft['poses'])
        self._mate_errors = draft['errors']
        self._clear_face_mate()
        self.selectPart(draft['candidate']['part'])
        self._parts_changed(meshes=False, layout=False)
