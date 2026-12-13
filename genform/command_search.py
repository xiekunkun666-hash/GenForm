"""命令工具箱的常用动作和搜索排序。"""
from __future__ import annotations

import unicodedata

from .actions import BY_ID


QUICK = {
    'start': ('file.new', 'file.open', 'app.settings'),
    'part': ('sketch.start', 'cmd:extrude', 'cmd:cut', 'cmd:fillet', 'cmd:chamfer', 'cmd:combine_bodies', 'eval.measure', 'view:fit'),
    'sketch': ('tool:line', 'tool:rect', 'tool:circle', 'tool:dimension', 'tool:trim', 'tool:convert', 'sketch.finish', 'cmd:extrude'),
    'assembly': ('assembly.insert', 'assembly.mate', 'eval.measure', 'assembly.interference', 'assembly.bom', 'assembly.drawing',
                 'sketch.start', 'view:fit'),
    'drawing': ('drawing.part', 'drawing.add_sheet', 'drawing.dimension', 'drawing.section', 'drawing.offset_section', 'drawing.detail',
                'drawing.bom', 'drawing.balloon', 'drawing.auto_balloon', 'drawing.reselect', 'drawing.project',
                'drawing.model_page', 'drawing.next_page', 'drawing.prev_page', 'edit.undo', 'edit.redo',
                'drawing.fit', 'drawing.edit_part', 'file.export'),
}

CUSTOM_WORKSPACES = frozenset(QUICK) - {'start'}


ALIASES = {
    'sketch.start': ('sketch', 'create sketch', '开始草图', '新建草图'),
    'cmd:extrude': ('extrude', 'extrusion', 'extruded boss', '凸台', '基体'),
    'cmd:cut': ('extrude cut', 'extruded cut', 'cut extrude', '切除'),
    'cmd:combine_bodies': ('combine', 'boolean', 'join bodies', 'union', 'subtract', 'intersect', '布尔', '合并实体', '相减', '求交'),
    'cmd:pattern_linear': ('linear pattern', 'rectangular pattern', 'body pattern', '矩形阵列', '阵列实体'),
    'cmd:mirror': ('mirror', 'mirror bodies', '镜像实体'),
    'cmd:curve_surface': ('spline on surface', 'surface spline', '贴面样条', '面上样条'),
    'cmd:curve_surface_offset': ('offset on surface', 'surface offset', '贴面等距', '面上等距'),
    'tool:rect': ('rectangle', '矩形'),
    'tool:crect': ('center rectangle', 'centre rectangle'),
    'tool:arc3': ('3 point arc', 'three point arc', '三点弧'),
    'tool:tangent_arc': ('tangent arc', 'tangential arc', '相切圆弧'),
    'tool:fillet': ('sketch fillet', 'round corner', '草图圆角'),
    'tool:trim': ('trim entities', 'power trim', '拖动剪裁'),
    'tool:extend': ('extend entities', 'extend curve', '延长'),
    'tool:dimension': ('smart dimension', 'angle dimension', '标注', '角度标注'),
    'tool:convert': ('project', 'linked projection', 'convert entities', '投影', '关联投影'),
    'tool:offset': ('offset entities', 'linked offset', '偏移', '关联等距'),
    'tool:mirror': ('mirror entities', 'sketch mirror', 'linked mirror', '镜像', '关联镜向'),
    'sketch.copy_edges': ('copy edges', 'static projection', '静态投影'),
    'drawing.part': ('choose part', 'choose assembly', 'source model', '选择零件', '选择装配体'),
    'drawing.bom': ('bom', 'parts list', 'bill of materials', '物料表', '零件清单'),
    'drawing.balloon': ('balloon', 'item number', '零件编号'),
    'drawing.auto_balloon': ('auto balloon', 'auto item numbers', '自动编号', '自动气泡'),
    'drawing.balloon_relink': ('relink balloon', 'repair balloon', '修复气泡'),
    'drawing.dimension': ('smart dimension', '标注'),
    'drawing.section': ('section view', 'cross section', '剖切', '剖面'),
    'drawing.offset_section': ('offset section', 'stepped section', '折线剖切', '阶梯剖'),
    'drawing.detail': ('detail view', 'magnify', '局部图', '详图'),
    'drawing.reselect': ('relink dimension', 'repair dimension', '修复尺寸'),
    'drawing.project': ('refresh drawing', 'update model', '更新模型'),
    'drawing.add_sheet': ('add sheet', 'new sheet', 'insert sheet', '添加图纸页'),
    'drawing.rename_sheet': ('rename sheet', 'edit sheet name', '图纸改名'),
    'drawing.delete_sheet': ('delete sheet', 'remove sheet', '删除图纸页'),
    'drawing.model_page': ('main sheet', 'model sheet', '第一页'),
    'drawing.prev_page': ('previous page', 'previous sheet', '上一张图纸'),
    'drawing.next_page': ('next page', 'next sheet', '下一张图纸'),
    'drawing.edit_part': ('edit source part', '编辑源零件'),
    'drawing.return': ('return to drawing', '回工程图'),
    'assembly.insert': ('insert component', 'add part', '添加零件', '插入零部件'),
    'assembly.mate': ('mate', 'joint', 'concentric', 'coincident', 'flush', 'angle mate', 'limit distance', 'limit angle',
                      '平面配合', '同轴', '贴合', '角度配合', '距离限位', '角度限位', '装配约束'),
    'assembly.interference': ('interference detection', 'collision', '碰撞'),
    'assembly.bom': ('bom', 'bill of materials'),
    'assembly.drawing': ('assembly drawing', 'drawing from design', '装配图', '出图'),
    'view:fit': ('fit all', 'zoom to fit', '适应全图', '缩放至合适'),
    'view:normal': ('normal to', 'look at', '正视'),
    'view:iso': ('isometric', '等轴测视图'),
    'edit.delete': ('delete', 'remove', '移除'),
}


def _text(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def search(query, rows, quick):
    """按显示名、中文名、别名、分组和现用快捷键找当前可用的命令。"""
    text = _text(query)
    if not text:
        by_id = {row['id']: row for row in rows}
        return [by_id[identifier] for identifier in quick if identifier in by_id]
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
