"""Interactive corner and two-edge picks, with the same validation for preview and commit."""
from __future__ import annotations

from typing import NamedTuple

from .. import sketchgeom as geom
from ..sketchgeo.chain_offset import ChainOffsetError, find_chain
from ..sketchgeo.fillet import edge_near, FILLET_PAIR, FILLET_PICK, fillet_corner, fillet_edges, fillet_pair, round_corner
from .common import HIT_PIXELS, SNAP_PIXELS
from .constraints import TOLERANCE
from .relations import endpoint_relation


class FilletPreview(NamedTuple):
    edit: tuple
    hidden: set[int]
    strokes: tuple[dict, ...]


class FilletMixin:
    def _reset_fillet(self):
        self._fillet_first = self._fillet_hover = self._fillet_trial = self._fillet_edges = None
        self._fillet_pick = None
        self._fillet_pair_error = ''
        self._fillet_hit = ()

    def _move_fillet(self, point, pixel):
        if self._fillet_edges is None:
            self._fillet_edges = fillet_edges(self.shapes)
        edges = self._fillet_edges
        first = self._fillet_first
        self._fillet_hover = edge_near(edges, point, HIT_PIXELS * pixel)
        self._fillet_pair_error = ''
        if first is not None:
            last = self._fillet_hover
            if last is None or last == first:
                corner, meeting = None, ()
            else:
                corner, meeting, self._fillet_pair_error = fillet_pair(edges, (first, last), (self._fillet_pick, point), pixel)
        else:
            corner, meeting = fillet_corner(self.shapes, edges, point, SNAP_PIXELS * pixel)
        self._fillet_hit = meeting if len(meeting) >= 2 else ()
        self.cursor = corner if self._fillet_hit else None
        self.snapped, self.snap_kind = self.cursor is not None, ''

    def _fillet_relations(self, candidate, lineage, joins):
        arc = len(candidate) - 1
        relations = [endpoint_relation(candidate, arc, arc_tip, index, ('end', source_tip), kind)
                     for index, source_tip, arc_tip in joins for kind in ('coincident', 'tangent')]
        for index, (shape, old) in enumerate(zip(candidate, lineage)):
            if old is None and shape['type'] == 'line':
                kind = 'horizontal' if shape['y1'] == shape['y2'] else 'vertical' if shape['x1'] == shape['x2'] else None
                if kind:
                    relations.append({'kind': kind, 'shapes': [index], 'types': ['line'], 'auto': True})
        try:
            chain = find_chain(candidate, arc)
        except ChainOffsetError:
            return relations
        if chain is None or not chain.closed:
            return relations
        existing = {frozenset((index, tuple(ref)) for index, ref in zip(relation['shapes'], relation['points']))
                    for relation in self.constraints if relation['kind'] == 'coincident'}
        members = chain.members
        for (first, reverse_first), (last, reverse_last) in zip(members, members[1:] + members[:1]):
            if arc in (first, last):
                continue
            first_tip, last_tip = int(not reverse_first), int(reverse_last)
            first_ref, last_ref = ('end', first_tip), ('end', last_tip)
            previous = frozenset(((lineage[first], first_ref), (lineage[last], last_ref)))
            if previous not in existing and geom.dist(geom.ends(candidate[first])[first_tip],
                                                      geom.ends(candidate[last])[last_tip]) <= TOLERANCE:
                relations.append(endpoint_relation(candidate, last, last_tip, first, first_ref))
        return relations

    def _fillet_preview(self):
        if not self._fillet_hit:
            return None, ''
        key = self._fillet_hit, self.options['radius']
        if self._fillet_trial is None or self._fillet_trial[0] != key:
            meeting, radius = key
            lineage, joins = [], []
            try:
                candidate = round_corner(self.shapes, self._fillet_edges, meeting, radius, lineage=lineage, joins=joins)
                edit = self._topology_edit(candidate, lineage, self._fillet_relations(candidate, lineage, joins))
                solved = edit[0]
                hidden = {tip.index for tip in meeting}
                hidden.update(old for old, shape in zip(lineage, solved) if old is not None and self.shapes[old] != shape)
                strokes = tuple(shape for old, shape in zip(lineage, solved) if old is None or old in hidden)
                self._fillet_trial = key, FilletPreview(edit, hidden, strokes), ''
            except ValueError as error:
                self._fillet_trial = key, None, str(error)
        return self._fillet_trial[1:]

    def _fillet_highlights(self):
        for edge, state in ((self._fillet_hover, 1), (self._fillet_first, 2)):
            if edge is not None and (state == 2 or edge != self._fillet_first):
                index, part = edge
                yield geom.explode(self.shapes[index])[part], state

    def _press_fillet(self, point, pixel):
        self._move_fillet(point, pixel)
        if self._fillet_hit:
            preview, error = self._fillet_preview()
            if preview is None:
                self.message = error
                return
            self._apply_topology_edit(preview.edit)
            self._cancel_fillet_pick()
            return
        if self._fillet_first is None:
            if self._fillet_hover is None:
                self.message = FILLET_PICK
            else:
                self._fillet_first = self._fillet_hover
                self._fillet_pick = point
        elif self._fillet_first == self._fillet_hover:
            self._cancel_fillet_pick()
        else:
            self.message = self._fillet_pair_error or FILLET_PAIR

    def _cancel_fillet_pick(self):
        self._reset_fillet()
        self.cursor, self.snapped = None, False
