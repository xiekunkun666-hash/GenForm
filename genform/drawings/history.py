"""Undo committed drawing edits without copying or undoing the source model."""
from __future__ import annotations

from copy import deepcopy

from ..document import UNDO_LIMIT


EDIT_FIELDS = ('_source', '_part_generation', '_sheets', '_title', '_bom_on', '_bom_at', '_bom_separate', '_bom_limit')
GEOMETRY_FIELDS = ('kind', 'parent', 'a', 'b', 'flip', 'path', 'crop', 'radius')


class HistoryMixin:
    def _reset_history(self):
        self._undo, self._redo = [], []
        self._edit_serial = self._edit_revision = self._saved_revision = 0

    def _edit_snapshot(self):
        return self._edit_revision, self._page, {field: deepcopy(getattr(self, field)) for field in EDIT_FIELDS}

    def _checkpoint(self):
        self._undo.append(self._edit_snapshot())
        del self._undo[:-UNDO_LIMIT]
        self._redo.clear()
        self._edit_serial += 1
        self._edit_revision = self._edit_serial

    def _has_preview(self):
        return (self._drag is not None or self._draft is not None or self._view_draft is not None
                or self._balloon_draft is not None or self._auto_balloon_draft is not None
                or self._edit_dim >= 0 or self._edit_balloon >= 0)

    def can_undo(self):
        return self._has_preview() or (not self._running and bool(self._undo))

    def can_redo(self):
        return not self._running and not self._has_preview() and bool(self._redo)

    def undo(self):
        if self._offset_undoable():
            self.undoOffsetPoint()
        elif self._has_preview():
            self.cancel()
        elif self.can_undo():
            self._restore_edit(self._undo, self._redo)

    def redo(self):
        if self.can_redo():
            self._restore_edit(self._redo, self._undo)

    def _restore_edit(self, source, destination):
        destination.append(self._edit_snapshot())
        before = self._source, self._part_generation
        derived = self._derived_specs()
        primary, limit = self._sheets[0].size, self._bom_limit
        old_page, old_size = self._page, self._page_size(self._page)
        self._edit_revision, page, snapshot = source.pop()
        for field, value in snapshot.items():
            setattr(self, field, value)
        if self._sheets[0].size != primary or self._bom_limit != limit:
            self._bom_pages = None
        if before != (self._source, self._part_generation):
            self._drop_projection()
        else:
            updated = self._derived_specs()
            for identifier in derived.keys() | updated.keys():
                previous, current = derived.get(identifier, {}), updated.get(identifier, {})
                if any(previous.get(field) != current.get(field) for field in GEOMETRY_FIELDS):
                    self._forget_view_geometry(identifier)
        page = min(page, self._page_count() - 1)
        self._activate_page(page, refit=(page, self._page_size(page)) != (old_page, old_size))
        self.dirty = self._edit_revision != self._saved_revision
        self._refresh_annotations()
        if not (self._can_project() and self._project(extend=True)):
            self._refresh()
