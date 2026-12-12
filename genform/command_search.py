"""命令工具箱的常用动作和搜索排序。"""
from __future__ import annotations

import unicodedata

from .actions import BY_ID


QUICK = {
    'start': ('file.new', 'file.open', 'app.settings'),
    'part': ('sketch.start', 'cmd:extrude', 'cmd:cut', 'cmd:fillet', 'cmd:chamfer', 'cmd:combine_bodies', 'eval.measure', 'view:fit'),
    'sketch': ('tool:line', 'tool:rect', 'tool:circle', 'tool:dimension', 'tool:trim', 'sketch.finish', 'cmd:extrude'),
    'assembly': ('assembly.insert', 'eval.measure', 'assembly.interference', 'assembly.bom', 'sketch.start', 'view:fit'),
    'drawing': ('drawing.part', 'drawing.dimension', 'drawing.fit', 'file.export'),
}

ALIASES = {
    'sketch.start': ('sketch', 'create sketch', '开始草图', '新建草图'),
    'cmd:extrude': ('extrude', 'extrusion', 'extruded boss', '凸台', '基体'),
    'cmd:cut': ('extrude cut', 'extruded cut', 'cut extrude', '切除'),
    'cmd:combine_bodies': ('combine', 'boolean', 'join bodies', 'union', 'subtract', 'intersect', '布尔', '合并实体', '相减', '求交'),
    'cmd:pattern_linear': ('linear pattern', 'rectangular pattern', 'body pattern', '矩形阵列', '阵列实体'),
    'cmd:mirror': ('mirror', 'mirror bodies', '镜像实体'),
    'tool:rect': ('rectangle', '矩形'),
    'tool:crect': ('center rectangle', 'centre rectangle'),
    'tool:dimension': ('smart dimension', '标注'),
    'drawing.dimension': ('smart dimension', '标注'),
    'assembly.insert': ('insert component', 'add part', '添加零件', '插入零部件'),
    'assembly.interference': ('interference detection', 'collision', '碰撞'),
    'assembly.bom': ('bom', 'bill of materials'),
    'view:fit': ('fit all', 'zoom to fit', '适应全图', '缩放至合适'),
    'view:normal': ('normal to', 'look at', '正视'),
    'view:iso': ('isometric', '等轴测视图'),
    'edit.delete': ('delete', 'remove', '移除'),
}


def _text(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def search(query, workspace, rows):
    """按显示名、中文名、别名、分组和现用快捷键找当前可用的命令。"""
    text = _text(query)
    if not text:
        by_id = {row['id']: row for row in rows}
        return [by_id[identifier] for identifier in QUICK[workspace] if identifier in by_id]
    tokens = text.split()
    ranked = []
    for order, row in enumerate(rows):
        identifier = row['id']
        original = BY_ID[identifier]
        titles = (_text(row['title']), _text(original['title']))
        names = (*titles, *ALIASES.get(identifier, ()), identifier.split(':')[-1].replace('_', ' '))
        haystack = ' '.join((*names, _text(row['group']), _text(original['group']), _text(row['key'])))
        if not all(token in haystack for token in tokens):
            continue
        if text in titles:
            rank = 0
        elif any(title.startswith(text) for title in titles):
            rank = 1
        elif text in names:
            rank = 2
        elif any(text in name for name in names):
            rank = 3
        else:
            rank = 4
        ranked.append((rank, order, row))
    return [row for _, _, row in sorted(ranked)]
