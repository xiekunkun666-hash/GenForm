"""Sketch interactions for associative offsets and mirrored entities."""
from __future__ import annotations

import math
from uuid import uuid4

from .. import sketchgeom as geom
from ..sketchgeo.chain_offset import chain_distance, chain_offset, find_chain, reverse_chain
from ..sketchgeo.derived import (BAD_DISTANCE, CHAIN_OFFSET, chain_group, DerivationError, group_order, link_key, LOST_AXIS,
                                 LOST_INPUT, LOST_SOURCE, prepare, remake)
from .common import HIT_PIXELS, _line_distance, grid_step


DERIVED_LOCKED = '这个图形由等距或镜向生成。要单独编辑，请先解除关联'
DERIVED_TITLES = {'offset': '关联等距', CHAIN_OFFSET: '关联整串等距', 'mirror': '关联镜向'}
CHAIN_MATCH = '请选择段数和曲线类型相同的轮廓；如果换整串，请点与所选结果对应的那一段'


class DerivedMixin:
    def _refresh_derivations(self):
        shapes = list(self.shapes)
        _, issues = prepare(shapes, self.broken_projections)
        self._broken_derivations = {link_key(shapes, index): error for index, error in issues.items()}
        self.shapes = shapes

    def derivation_issue(self, shape):
        if 'derived' not in shape or not self._broken_derivations:
            return ''
        key = shape.get('entity_id')
        if not isinstance(key, str) or not key:
            key = self.shapes.index(shape)
        return self._broken_derivations.get(key, '')

    @staticmethod
    def _entity_id(shapes, index):
        identifier = shapes[index].get('entity_id')
        if not isinstance(identifier, str) or not identifier:
            identifier = uuid4().hex
            shapes[index] = dict(shapes[index], entity_id=identifier)
        return identifier

    def _begin_offset(self, index, cursor=None):
        if self.shapes[index]['type'] in ('point', 'text'):
            return
        try:
            chain = find_chain(self.shapes, index) if self.offset_chain else None
        except ValueError as error:
            self.draft, self.selected, self.hover, self.message = None, None, index, str(error)
            return
        self.draft = {'source': index, 'points': [], 'cursor': cursor, 'distance': None, 'chain': chain}
        self.selection = [member for member, _ in chain.members] if chain else [index]

    def toggle_offset_chain(self):
        if self.tool != 'offset' or self.derivation_pick is not None:
            return
        self.offset_chain = not self.offset_chain
        if self.draft is not None:
            draft = self.draft
            self._begin_offset(draft['source'], draft['cursor'])
            if self.draft is not None:
                self.draft['distance'] = draft['distance']

    def _offset_highlight(self):
        if self.tool != 'offset' or self.draft is not None or self.hover is None:
            return ()
        skip = ()
        if self.derivation_pick is not None:
            target, _ = self.derivation_pick
            if not chain_group(self.shapes[target]):
                return ()
            skip = tuple(self._chain_scope((target,)))
        elif not self.offset_chain:
            return ()
        key = (self.hover, skip)
        if self._chain_hover is None or self._chain_hover[0] is not self.shapes or self._chain_hover[1] != key:
            try:
                chain = find_chain(self.shapes, self.hover, skip)
            except ValueError:
                chain = None
            self._chain_hover = self.shapes, key, tuple(index for index, _ in chain.members) if chain else ()
        return self._chain_hover[2]

    def _offset_distance(self):
        draft = self.draft
        if draft['distance'] is not None:
            return draft['distance']
        if draft['cursor'] is None:
            return 0.0
        gap = (chain_distance(self.shapes, draft['chain'], draft['cursor']) if draft['chain'] else
               geom.signed_distance(self.shapes[draft['source']], draft['cursor']))
        step = grid_step(self._pixel)
        return round(gap / step) * step

    @staticmethod
    def _chain_copies(shapes, chain, distance):
        indices, directions = zip(*chain.members)
        source = [shapes[index] for index in indices]
        copies = chain_offset(source, directions, chain.closed, distance)
        return [dict(made, construction=True) if shape.get('construction') else made for shape, made in zip(source, copies)]

    def _axis_at(self, point, pixel, skip=()):
        gap, index = min(((_line_distance(point, *geom.ends(shape)) if shape.get('infinite') else geom.nearest(shape, point)[0],
                           -number) for number, shape in enumerate(self.shapes)
                          if shape['type'] == 'line' and number not in skip), default=(math.inf, 0))
        return -index if gap <= HIT_PIXELS * pixel else None

    def _offset_source_at(self, point, pixel, skip=()):
        gap, index = min(((geom.nearest(shape, point)[0], -number) for number, shape in enumerate(self.shapes)
                          if number not in skip and shape['type'] not in ('point', 'text')), default=(math.inf, 0))
        return -index if gap <= HIT_PIXELS * pixel else None

    def _press_copy(self, point, pixel, additive):
        if self.derivation_pick is not None:
            self._take_derived_reference(point, pixel)
        elif self.tool == 'offset':
            if self.draft is None:
                index = self._offset_source_at(point, pixel)
                if index is not None:
                    self._begin_offset(index, point)
            else:
                self.draft['cursor'] = point
                self._commit_offset(repeat=True)
        else:
            axis = self._axis_at(point, pixel, self.selection) if self.draft is None and not additive else None
            if axis is not None:
                self._commit_copies(self.selection, axis_index=axis)
                return
            target = self.snap(point, pixel)
            self.cursor, self.snap_only = target, None
            if self.draft is None:
                self.draft = {'points': [target], 'cursor': target}
            elif geom.dist(self.draft['points'][0], target) > 1e-9:
                self._commit_copies(self.selection, axis_points=(self.draft['points'][0], target))

    def _move_copy(self, point, pixel):
        self.hover = self.cursor = None
        self.snapped, self.snap_kind = False, ''
        if self.derivation_pick is not None:
            self.hover = self._derived_pick_at(point, pixel)
        elif self.tool == 'offset':
            if self.draft is None:
                self.hover = self._offset_source_at(point, pixel)
            else:
                self.draft['cursor'] = point
        elif self.draft is None:
            self.hover = self._axis_at(point, pixel, self.selection)
        else:
            self.cursor = self.draft['cursor'] = self.snap(point, pixel)

    def _copy_preview(self):
        if self.derivation_pick is not None:
            return []
        if self.tool == 'offset' and self.draft is not None:
            try:
                chain = self.draft['chain']
                if chain:
                    return self._chain_copies(self.shapes, chain, self._offset_distance())
                source = self.shapes[self.draft['source']]
                return [remake(source, 'offset', distance=self._offset_distance())]
            except ValueError:
                return []
        if self.tool != 'mirror':
            return []
        axis_line = self.hover is not None and self.draft is None
        axis = geom.ends(self.shapes[self.hover]) if axis_line else (self.draft['points'][0], self.draft['cursor']) if self.draft else None
        if axis is None or geom.dist(*axis) <= 1e-9:
            return []
        try:
            copies = [remake(shape, 'mirror', axis=axis, linked=axis_line and self.link_copies) for shape in self._chosen()]
        except DerivationError:
            return []
        return copies + [self._line(*axis)]

    def _commit_offset(self, *, repeat=False):
        if self.draft is None:
            return
        chain = self.draft['chain']
        distance = self._offset_distance()
        if chain is None:
            self._commit_copies((self.draft['source'],), distance=distance, repeat=repeat)
            return
        candidate = list(self.shapes)
        try:
            copies = self._chain_copies(candidate, chain, distance)
        except ValueError as error:
            self.message = str(error)
            return
        if self.link_copies:
            spec = {'kind': CHAIN_OFFSET, 'group': uuid4().hex, 'distance': distance, 'closed': chain.closed, 'count': len(copies)}
            for segment, ((index, backwards), made) in enumerate(zip(chain.members, copies)):
                made.update(entity_id=uuid4().hex, derived=dict(spec, source=self._entity_id(candidate, index),
                                                               backwards=backwards, segment=segment))
        self._finish_copies(candidate + copies, len(candidate), repeat)

    def _commit_copies(self, indices, *, distance=None, axis_index=None, axis_points=None, repeat=False):
        kind = self.tool
        linked = self.link_copies and (kind == 'offset' or axis_index is not None)
        candidate = list(self.shapes)
        start = len(candidate)
        axis = geom.ends(candidate[axis_index]) if axis_index is not None else axis_points
        try:
            for index in indices:
                source = candidate[index]
                made = remake(source, kind, distance=distance, axis=axis, linked=linked)
                made.update((key, True) for key in ('construction', 'infinite') if source.get(key))
                if linked:
                    spec = {'kind': kind, 'source': self._entity_id(candidate, index)}
                    if kind == 'offset':
                        spec['distance'] = distance
                    else:
                        spec['axis'] = self._entity_id(candidate, axis_index)
                    made.update(derived=spec, entity_id=uuid4().hex)
                candidate.append(made)
        except DerivationError as error:
            self.message = str(error)
            return
        self._finish_copies(candidate, start, repeat)

    def _finish_copies(self, candidate, start, repeat):
        if self._constrain_edit(candidate, changed=range(start, len(candidate))):
            if repeat:
                self.draft, self.hover, self.cursor = None, None, None
            else:
                self.set_tool('select')
            self.selection = list(range(start, len(candidate)))

    def _chain_scope(self, indices):
        selected = set(indices)
        groups = {group for index in selected if (group := chain_group(self.shapes[index]))}
        if groups:
            selected.update(index for index, shape in enumerate(self.shapes) if chain_group(shape) in groups)
        return selected

    def _offset_target(self):
        if not self.selection:
            return None
        index = self.selection[0]
        spec = self.shapes[index].get('derived')
        if len(self.selection) == 1 and isinstance(spec, dict) and spec.get('kind') == 'offset':
            return index
        group = chain_group(self.shapes[index])
        if group and all(chain_group(self.shapes[other]) == group for other in self.selection):
            return index
        return None

    def offset_params(self):
        index = self._offset_target()
        if index is None:
            return []
        try:
            distance = float(self.shapes[index]['derived'].get('distance'))
        except (TypeError, ValueError, OverflowError):
            distance = 0.0
        return [self.offset_field(distance if math.isfinite(distance) else 0.0)]

    def change_offset(self, value):
        try:
            distance = float(value)
        except (TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(distance):
            self.message = BAD_DISTANCE
            return
        if self.tool == 'offset' and self.derivation_pick is None and self.draft is not None:
            self.draft['distance'] = distance
        elif self.tool == 'select' and (index := self._offset_target()) is not None:
            if abs(distance) <= 1e-9:
                self.message = BAD_DISTANCE
                return
            candidate = list(self.shapes)
            targets = sorted(self._chain_scope((index,)))
            for target in targets:
                candidate[target] = dict(candidate[target], derived=dict(candidate[target]['derived'], distance=distance))
            graph, issues = prepare(list(candidate), self.broken_projections)
            if index in issues and issues[index] not in (LOST_SOURCE, LOST_INPUT):
                self.message = issues[index]
                return
            self._constrain_edit(candidate, changed=targets, keep=graph.dependencies(targets, issues), strict=True)

    def start_derived_pick(self, field):
        target = self.selected if self.selected is not None else self._offset_target()
        if target is None:
            return
        spec = self.shapes[target].get('derived')
        if not isinstance(spec, dict) or spec.get('kind') not in DERIVED_TITLES or (field == 'axis' and spec['kind'] != 'mirror'):
            return
        tool = 'offset' if spec['kind'] == CHAIN_OFFSET else spec['kind']
        if tool == 'offset':
            self.selected = None
        self.set_tool(tool)
        self.draft, self.selected = None, target
        self.derivation_pick = (target, field)

    def _derived_pick_at(self, point, pixel):
        target, field = self.derivation_pick
        if field == 'axis':
            return self._axis_at(point, pixel, (target,))
        index = self._offset_source_at(point, pixel, self._chain_scope((target,))) if self.tool == 'offset' else self._shape_at(point, pixel)
        return index if index != target else None

    def _take_derived_reference(self, point, pixel):
        index = self._derived_pick_at(point, pixel)
        if index is None:
            return
        if self.projection_broken(self.shapes[index]) or self.derivation_issue(self.shapes[index]):
            self.message = '请选一个关联正常的图形'
            return
        target, field = self.derivation_pick
        candidate = list(self.shapes)
        targets = (target,)
        if chain_group(candidate[target]):
            try:
                targets = self._reselect_chain(candidate, target, index)
            except ValueError as error:
                self.message = str(error)
                return
        else:
            spec = dict(candidate[target]['derived'], **{field: self._entity_id(candidate, index)})
            candidate[target] = dict(candidate[target], derived=spec)
        graph, problems = prepare(list(candidate), self.broken_projections)
        other_missing = LOST_AXIS if field == 'source' else LOST_SOURCE
        if target in problems and problems[target] != other_missing:
            self.message = problems[target]
            return
        if self._constrain_edit(candidate, changed=targets, keep=graph.dependencies(targets, problems), strict=True):
            self.set_tool('select')
            self.selected = target

    def _reselect_chain(self, candidate, target, seed):
        targets = group_order(candidate, sorted(self._chain_scope((target,))))
        chain = find_chain(candidate, seed, targets)
        specs = [candidate[index]['derived'] for index in targets]
        if chain is None or len(chain.members) != len(targets) or chain.closed != specs[0]['closed']:
            raise DerivationError(CHAIN_MATCH)
        segment = targets.index(target)
        identifiers = {identifier: index for index, _ in chain.members if isinstance(identifier := candidate[index].get('entity_id'), str)}
        retained = {position: identifiers[source] for position, spec in enumerate(specs)
                    if isinstance(source := spec.get('source'), str) and source in identifiers}
        choices = []
        for members in (chain.members, reverse_chain(chain.members)):
            if chain.closed:
                position, index = next(iter(retained.items()), (segment, seed))
                match = next(number for number, member in enumerate(members) if member[0] == index)
                shift = (match - position) % len(members)
                members = members[shift:] + members[:shift]
            if (all(members[position][0] == index for position, index in retained.items())
                    and all(candidate[index]['type'] == candidate[output]['type'] for (index, _), output in zip(members, targets))):
                choices.append(members)
        if not choices:
            raise DerivationError(CHAIN_MATCH)
        members = min(choices, key=lambda path: (path[segment][0] != seed, path[segment][1] != specs[segment]['backwards']))
        for output, (index, backwards) in zip(targets, members):
            if self.projection_broken(candidate[index]) or self.derivation_issue(candidate[index]):
                raise DerivationError('请选一个关联正常的图形')
            spec = dict(candidate[output]['derived'], source=self._entity_id(candidate, index), backwards=backwards)
            candidate[output] = dict(candidate[output], derived=spec)
        return targets

    def unlink_derived(self):
        candidate = list(self.shapes)
        targets = sorted(self._chain_scope(self.selection))
        for index in targets:
            candidate[index] = {key: value for key, value in candidate[index].items() if key != 'derived'}
        self._constrain_edit(candidate, changed=targets)

    def derived_actions(self):
        chosen = self._chosen()
        if not any('derived' in shape for shape in chosen):
            return []
        rows = [{'id': 'derived_unlink', 'icon': 'convert', 'title': '解除等距或镜向关联', 'tip': '保留当前图形，之后可以单独编辑'}]
        spec = chosen[0].get('derived') if len(chosen) == 1 or self._offset_target() is not None else None
        if isinstance(spec, dict) and spec.get('kind') in DERIVED_TITLES:
            chain = spec['kind'] == CHAIN_OFFSET
            rows.insert(0, {'id': 'derived_source', 'icon': 'select_other', 'title': '重选来源链' if chain else '重选原图形',
                            'tip': '点新轮廓里对应的一段' if chain else '选择新的来源图形'})
            if spec['kind'] == 'mirror':
                rows.insert(1, {'id': 'derived_axis', 'icon': 'centerline', 'title': '重选镜向轴', 'tip': '选择另一条草图直线'})
        return rows

    def copy_hint(self):
        if self.derivation_pick:
            if chain_group(self.shapes[self.derivation_pick[0]]):
                return '点新轮廓里对应的一段'
            return '点一条新的镜向轴' if self.derivation_pick[1] == 'axis' else '点一个新的原图形'
        if self.tool == 'offset':
            if self.draft and self.draft['chain'] and self.draft['chain'].closed:
                return '点一下选方向和距离，或输入等距值后点 ✓。正值向外，负值向内。'
            if self.draft:
                return '点一下选方向和距离，或输入带正负号的等距值后点 ✓'
            return '点一段线或圆弧选整串，也可以点圆、矩形等单个图形' if self.offset_chain else '先选一个要等距的图形'
        return '点第二个点，做静态镜向' if self.draft else '选一条直线作镜向轴，或在空白处点两点做静态镜向'

    def copy_tool_fields(self):
        if self.derivation_pick is not None:
            return [], []
        options = [{'id': 'derived_link_mode', 'label': '保持关联', 'value': self.link_copies}] if self.tool == 'offset' or self.draft is None else []
        if self.tool == 'offset':
            options.insert(0, {'id': 'offset_chain_mode', 'label': '选择链', 'value': self.offset_chain})
        params = [self.offset_field(self._offset_distance())] if self.tool == 'offset' and self.draft is not None else []
        return options, params

    @staticmethod
    def offset_field(distance):
        return {'key': 'offset_distance', 'label': '等距值（带方向）', 'type': 'number', 'value': float(distance), 'unit': 'mm'}
