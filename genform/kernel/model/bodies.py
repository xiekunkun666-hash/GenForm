"""实体归属和跨重算的引用。渲染编号只在这一版模型里有效。"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict

from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID

from ..ops.solid_validation import checked_tool_solid, mass
from .base import FeatureError
from .solids import _check_changed, _checked_result, _follow_edits, _indexed, _pack_solids, _raw_boolean, solid_parts


def resolve_scope(operation, references, known):
    if references is None:
        return None
    if not isinstance(references, list) or any(not isinstance(ref, str) or not ref for ref in references):
        raise FeatureError('切除范围要传入 list_bodies 返回的实体引用列表')
    if not references:
        return None
    if operation != 'cut':
        raise FeatureError('只有切除可以指定要切的实体')
    if any(ref not in known for ref in references):
        raise FeatureError('找不到切除目标实体：它可能已被移除、合并或分割。请重选切除范围')
    return {known[ref] for ref in references}


def combine_selected(body, params, refs, *, history, solid_history, created):
    """在选中的实体上做布尔；只消耗参与运算的实体，按重算前的引用记下各块的去向。"""
    target, tools = params.get('target'), params.get('tools')
    operation, keep = params.get('op', 'add'), params.get('keep_tools', False)
    if not isinstance(target, str) or not target:
        raise FeatureError('请选择一个目标实体')
    if not isinstance(tools, list) or not tools or any(not isinstance(ref, str) or not ref for ref in tools):
        raise FeatureError('请选择至少一个工具体')
    if target in tools or len(set(tools)) != len(tools):
        raise FeatureError('目标实体和工具体不能重复选择')
    if operation not in ('add', 'cut', 'common') or not isinstance(keep, bool):
        raise FeatureError('组合方式应为 add / cut / common，keep_tools 应为布尔值')
    if target not in refs:
        raise FeatureError('找不到组合的目标实体：它可能已被移除、合并或分割。请重选目标实体')
    if any(ref not in refs for ref in tools):
        raise FeatureError('找不到组合的工具体：它可能已被移除、合并或分割。请重选工具体')

    what, edits = '组合实体', []
    parts, target_index = solid_parts(body), refs[target]
    tool_indices = [refs[ref] for ref in tools]
    original_tools = _pack_solids([parts[index] for index in tool_indices])
    tool = checked_tool_solid(original_tools, what, history=edits)
    base = parts[target_index]
    result = base
    for operand in solid_parts(tool) if operation == 'common' else [tool]:
        raw = _raw_boolean(result, operand, operation, history=edits)
        if not solid_parts(raw):
            raise FeatureError({'add': '合并后没有实体', 'cut': '相减后目标实体被完全切掉了',
                                'common': '所选实体没有共同的体积'}[operation])
        result = _checked_result(result, operand, raw, operation, what, history=edits)
    _check_changed(base, tool, result, operation, what)
    if operation == 'add' and len(solid_parts(result)) != 1:
        raise FeatureError('所选实体没能合成一个实体：请选择相交或共用一片面的实体')

    if keep:
        retained = _indexed(original_tools, TopAbs_FACE)
        result_faces = _indexed(result, TopAbs_FACE)
        copier = BRepBuilderAPI_Copy(result, False, False)
        result = copier.Shape()
        edits.append(lambda face: copier.Modified(face) if result_faces.Contains(face) else [])
        history.append(lambda face: [face] if retained.Contains(face) else _follow_edits([face], edits))
    else:
        history.extend(edits)

    pieces = solid_parts(result)
    consumed = set() if keep else set(tool_indices)
    if operation == 'add':
        created[('combine', *sorted([target, *tools]))] = pieces[0]
    remaining = []
    for index, part in enumerate(parts):
        if index == target_index:
            remaining.extend(pieces)
            solid_history[index] = [] if operation == 'add' else pieces
        elif index in consumed:
            solid_history[index] = []
        else:
            remaining.append(part)
            solid_history[index] = [part]
    return _pack_solids(remaining)


def _memberships(parts, faces):
    groups = []
    for part in parts:
        own = _indexed(part, TopAbs_FACE)
        groups.append(sorted(number - 1 for index in range(1, own.Extent() + 1) if (number := faces.FindIndex(own.FindKey(index)))))
    return groups


def body_reference(feature, source):
    digest = hashlib.sha256(json.dumps(source, ensure_ascii=False).encode('utf-8')).hexdigest()[:24]
    return f'{feature}:{digest}'


def tool_references(shape, feature, sources):
    """工具体中的来源 → 固体序号，只匹配同一个 OCC 形状。供后续阵列复制原始工具体用。"""
    if not sources:
        return {}
    solids = _indexed(shape, TopAbs_SOLID)
    found = defaultdict(list)
    for token, part in sources.items():
        if number := solids.FindIndex(part):
            found[number - 1].append(token)
    return {body_reference(feature, tokens[0]): index for index, tokens in found.items() if len(tokens) == 1}


def track_bodies(before, result, refs, feature, created, history, solid_history):
    """保留一对一的实体引用。新实体从特征记录的来源取引用，不按内核的遍历顺序认领。"""
    if not refs and not created:
        return {}
    previous, current = solid_parts(before), solid_parts(result)
    solids = _indexed(result, TopAbs_SOLID)
    faces, owners = None, None

    def direct(shapes):
        return {index - 1 for shape in shapes if (index := solids.FindIndex(shape))}

    def descendants(part):
        nonlocal faces, owners
        unchanged = direct([part])
        if unchanged:
            return unchanged
        if not history:
            return set()
        if owners is None:
            faces = _indexed(result, TopAbs_FACE)
            owners = defaultdict(set)
            for index, group in enumerate(_memberships(current, faces)):
                for face in group:
                    owners[face].add(index)
        original = _indexed(part, TopAbs_FACE)
        changed = _follow_edits([original.FindKey(index) for index in range(1, original.Extent() + 1)], history)
        return {index for face in changed if (number := faces.FindIndex(face)) for index in owners[number - 1]}

    existing = {index: direct(solid_history[index]) if index in solid_history else descendants(part)
                for index, part in enumerate(previous)}
    complete = all(indices or index in solid_history for index, indices in existing.items())
    inherited = defaultdict(list)
    for old_index, indices in existing.items():
        for index in indices:
            inherited[index].append(old_index)
    kept = {}
    for ref, old_index in refs.items():
        indices = existing.get(old_index, ())
        if len(indices) != 1:
            continue
        index = next(iter(indices))
        if len(inherited[index]) == 1 and (complete or direct([previous[old_index]]) == {index}):
            kept[ref] = index
    if complete:
        old_refs = {index: ref for ref, index in refs.items()}
        for index, parents in inherited.items():
            if len(parents) > 1 and all(parent in old_refs and len(existing[parent]) == 1 for parent in parents):
                kept[body_reference(feature, ['join', sorted(old_refs[parent] for parent in parents)])] = index
        born = defaultdict(list)
        for token, part in created.items():
            indices = descendants(part)
            for index in indices:
                born[index].append((token, len(indices)))
        for index, sources in born.items():
            if index not in inherited and len(sources) == 1 and sources[0][1] == 1:
                kept[body_reference(feature, sources[0][0])] = index
    return kept


def body_table(shape, references, props):
    """网格的面序号和真正的 OCC 实体对齐，孔壁、内壳也属于它所在的实体。"""
    parts = solid_parts(shape)
    refs = {index: ref for ref, index in references.items()}
    groups = _memberships(parts, _indexed(shape, TopAbs_FACE))
    rows = []
    for index, (part, faces) in enumerate(zip(parts, groups)):
        ref = refs.get(index)
        volume, center = (props['volume'], props['center_of_mass']) if len(parts) == 1 else mass(part)
        rows.append({'id': ref or f'@body:{index}', 'ref': ref, 'faces': faces, 'volume': volume, 'center': center})
    return rows
