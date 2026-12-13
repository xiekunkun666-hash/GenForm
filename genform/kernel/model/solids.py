"""实体布尔运算、合并同面和修改历史。"""
import math

from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopAbs import TopAbs_COMPOUND, TopAbs_SOLID
from OCP.TopoDS import TopoDS_Compound

from ..occ_compat import _ShapeList
from ..ops.solid_validation import (
    _compound, checked_tool_solid, check_boolean_shape, check_boolean_volume, check_unify_volume, signed_volume)
from .base import FeatureError
from .solid_blends import apply_blend
from .solid_edges import edge_table, resolve_edges
from .solid_topology import (bounds, indexed as _indexed, is_empty as _is_empty, model_size as _model_size,
                             rough_bounds as _rough_bounds, solid_parts)


def _boolean(operation, base, tool, what, *, history=None):
    result = operation()
    first, second = _ShapeList(), _ShapeList()
    first.Append(base)
    # 工具是好几块拼成的 (阵列 / 镜像的一堆复制体、一串字): 一块一块分开给。它们之间可以重叠 (座椅的坐垫和靠背、挨得紧的字),
    # 塞在一个复合体里当一个参数, 这个参数就 "自己和自己相交", 布尔会算错 (911 镜像后排座椅: 结果只剩座椅, 车身没了)
    pieces = _indexed(tool, TopAbs_SOLID) if not tool.IsNull() and tool.ShapeType() == TopAbs_COMPOUND else None
    if pieces is not None and pieces.Extent() > 1:
        for index in range(1, pieces.Extent() + 1):
            second.Append(pieces.FindKey(index))
    else:
        second.Append(tool)
    result.SetArguments(first)
    result.SetTools(second)
    result.SetNonDestructive(True)
    result.SetRunParallel(True)         # 面和面的求交分到几个核上算
    result.SetUseOBB(True)              # 先用贴身的包围盒筛掉碰不到的面: 实体的面多了以后省得多
    result.Build()
    if not result.IsDone() or result.Shape().IsNull():
        raise FeatureError(f'{what}失败')
    if getattr(result, 'HasErrors', lambda: False)():
        raise FeatureError(f'{what}失败：布尔算法报告错误')
    if getattr(result, 'HasWarnings', lambda: False)():
        from OCP.BRepCheck import BRepCheck_Analyzer
        if not BRepCheck_Analyzer(result.Shape()).IsValid():
            raise FeatureError(f'{what}失败：布尔算法报告警告且结果无效')
    if history is not None:
        history.append(result.History().Modified)
    return result.Shape()


def _unify(shape, *, history=None):
    """合并布尔运算留下的共面碎面、共线碎边: 不然一个平面会被分成好几块, 选面选边都别扭。"""
    unify = ShapeUpgrade_UnifySameDomain(shape, True, True, False)
    unify.Build()
    if history is not None:
        history.append(unify.History().Modified)
    return unify.Shape()


def _follow_edits(shapes, history):
    """把输入形状沿操作的修改记录传到最后一步，调用者再检查它是否在结果中。"""
    for modified in history or ():
        shapes = [child for shape in shapes for child in (list(modified(shape)) or [shape])]
    return shapes


def combine(body, solid, operation, what='特征', *, history=None, track_tool=False, scope=None, solid_history=None,
            independent=False):
    """加料、独立加料、切除或求交。scope 是这一步输入形体中的实体序号，仅在内核内部使用。"""
    operation = str(operation)
    if scope is not None and operation != 'cut':
        raise FeatureError('只有切除可以指定要切的实体')
    from ..ops import hollow
    kind, wall = hollow.parse(operation)
    if kind in ('void', 'fill', 'pocket'):            # 空心件的三种方式, 见 ops/hollow.py
        if _is_empty(body):
            raise FeatureError('还没有实体，无法做空腔')
        solid = checked_tool_solid(solid, what)
        if kind == 'void':
            return hollow.void(body, solid, what)
        if kind == 'fill':
            return hollow.fill(body, solid, what)
        return hollow.pocket(body, solid, wall, what)
    if operation not in ('add', 'new', 'cut', 'common'):
        raise FeatureError(f'不认识的方式 {operation!r}，可用 add / new / cut / common / void / fill / pocket')
    if operation not in ('add', 'new') and _is_empty(body):
        raise FeatureError(f'还没有实体，无法{"切除" if operation == "cut" else "求交"}')
    solid = checked_tool_solid(solid, what, history=history if track_tool else None)
    if _is_empty(body):
        return solid
    if operation == 'new':
        return _compound([*solid_parts(body), *solid_parts(solid)])
    if operation == 'add' and independent:
        parts = solid_parts(body)
        if len(parts) > 1:
            return _join_independent(parts, solid, what, history, solid_history)
    if operation == 'cut':
        parts = solid_parts(body)
        if scope is not None or len(parts) > 1:
            return _each_solid(parts, solid, operation, what, history=history, scope=scope, solid_history=solid_history)
    edits = [] if history is not None else None
    try:
        result = _combine_checked(body, solid, operation, what, history=edits)
    except FeatureError:
        if edits is not None:
            edits.clear()
        result = None
        if operation == 'add':
            result = _separated_add(body, solid, what, history=edits)
        else:
            parts = solid_parts(body)
            if len(parts) > 1:
                return _each_solid(parts, solid, operation, what, history=history, solid_history=solid_history)
        if result is None:
            raise
    _check_changed(body, solid, result, operation, what)
    if history is not None:
        history.extend(edits)
    if solid_history is not None and operation in ('cut', 'common') and len(solid_parts(body)) == 1:
        solid_history[0] = solid_parts(result)
    return result


def _check_changed(body, solid, result, operation, what):
    """切除做完体积一点没变: 不是工具没碰到实体, 就是布尔运算静默失败了 (螺旋槽、扫描体穿过实体的端面时
    OCC 会什么都不切、也不报错)。悄悄留着一个没用的特征比报错更糟: 当成失败报出来, 保留运算前的实体。"""
    if operation != 'cut':              # 加料加在实体里面没坏处 (改了别的尺寸以后常有), 只管切除
        return
    from ..ops.solid_validation import volume_error
    before, after = signed_volume(body), signed_volume(result)
    tolerance = max(1e-6, abs(before) * 1e-9) + 2 * (volume_error(body) + volume_error(result))
    if abs(after - before) > tolerance:
        return
    low, high = _rough_bounds(body)
    tool_low, tool_high = _rough_bounds(solid)
    apart = any(tool_high[axis] < low[axis] or high[axis] < tool_low[axis] for axis in range(3))
    if apart:
        reason = '工具体和实体隔开了, 没碰到'
    else:
        reason = ('碰到了却什么都没切掉 — 常见原因: 工具只贴着面、没切进去; 或者是螺旋 / 扫描工具体穿过了实体的端面, '
                  '布尔运算静默失败 (把工具做长一点穿出去, 或先做长再修短)')
    raise FeatureError(f'{what}没有改变实体：{reason}')


def _raw_boolean(body, solid, operation, *, history=None):
    if operation == 'add':
        return _boolean(BRepAlgoAPI_Fuse, body, solid, '合并实体', history=history)
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    return _boolean(BRepAlgoAPI_Cut if operation == 'cut' else BRepAlgoAPI_Common, body, solid,
                    '切除' if operation == 'cut' else '求交', history=history)


def _combine_checked(body, solid, operation, what, *, history=None):
    raw = _raw_boolean(body, solid, operation, history=history)
    if _is_empty(raw):
        raise FeatureError('切除后实体被完全切掉了' if operation == 'cut' else
                           '和现有实体没有重叠的部分' if operation == 'common' else '加料后实体丢失')
    return _checked_result(body, solid, raw, operation, what, history=history)


def _checked_result(body, solid, raw, operation, what, *, history=None):
    check_boolean_volume(body, solid, raw, operation, what)
    result = _unify(raw, history=history)
    check_boolean_shape(result, body, what)
    check_boolean_volume(body, solid, result, operation, what)
    check_unify_volume(raw, result, what)
    return result


def _join_independent(parts, tool, what, history, solid_history):
    """先找新料直接能并入的实体，再逐块合并。不把重叠的旧实体作为一个布尔输入或把它们的体积相加校验。"""
    members = [(part, {index}, _rough_bounds(part)) for index, part in enumerate(parts)]
    applied = [] if history is not None else None
    for addition in solid_parts(tool):
        low, high = _rough_bounds(addition)
        joins = []
        for index, (part, _, (part_low, part_high)) in enumerate(members):
            if any(part_high[axis] < low[axis] or high[axis] < part_low[axis] for axis in range(3)):
                continue
            edits = [] if applied is not None and not joins else None
            merged = solid_parts(combine(part, addition, 'add', what, history=edits, track_tool=edits is not None))
            if len(merged) == 1:
                joins.append((index, merged[0], edits))
        if not joins:
            members.append((addition, set(), (low, high)))
            continue
        first, joined, edits = joins[0]
        parents = set(members[first][1])
        if applied is not None:
            applied.extend(edits)
        for index, _, _ in joins[1:]:
            part, ancestry, _ = members[index]
            merged = solid_parts(combine(part, joined, 'add', what, history=applied, track_tool=applied is not None))
            if len(merged) != 1:
                raise FeatureError(f'{what}失败：接触的实体未能合并')
            joined = merged[0]
            parents.update(ancestry)
        used = {index for index, _, _ in joins}
        members = [member for index, member in enumerate(members) if index not in used]
        members.append((joined, parents, _rough_bounds(joined)))
    if history is not None:
        history.extend(applied)
    if solid_history is not None:
        solid_history.update({index: [part] for part, parents, _ in members for index in parents})
    return _pack_solids([part for part, _, _ in members])


def _each_solid(parts, solid, operation, what, *, history=None, scope=None, solid_history=None):
    """分别切实体。贴着或重叠的实体不会互相干扰，范围之外的实体原样保留。"""
    low, high = _rough_bounds(solid)
    kept, picked, remaining, lineage = [], [], [], {}
    edits = [] if history is not None else None
    for index, part in enumerate(parts):
        if scope is not None and index not in scope:
            lineage[index] = [part]
            kept.append(part)
            continue
        picked.append(part)
        part_low, part_high = _rough_bounds(part)
        if any(part_high[axis] < low[axis] or high[axis] < part_low[axis] for axis in range(3)):
            pieces = [part] if operation == 'cut' else []
        else:
            raw = _raw_boolean(part, solid, operation, history=edits)
            pieces = solid_parts(raw)
            if not pieces and not _is_empty(raw):
                raise FeatureError(f'{what}失败：布尔结果只有面，没有形成实体')
            if pieces and not (len(pieces) == 1 and pieces[0].IsEqual(part) and operation == 'cut'):
                pieces = solid_parts(_checked_result(part, solid, raw, operation, what, history=edits))
        lineage[index] = pieces
        kept.extend(pieces)
        remaining.extend(pieces)
    if not kept:
        raise FeatureError('切除后实体被完全切掉了' if operation == 'cut' else '和现有实体没有重叠的部分')
    if remaining and operation == 'cut':
        _check_changed(_pack_solids(picked), solid, _pack_solids(remaining), operation, what)
    if history is not None:
        history.extend(edits)
    if solid_history is not None:
        solid_history.update(lineage)
    return _pack_solids(kept)


def _pack_solids(parts):
    return parts[0] if len(parts) == 1 else _compound(parts)


def _separated_add(body, solid, what, *, history=None):
    mapping = _indexed(body, TopAbs_SOLID)
    parts = [mapping.FindKey(index) for index in range(1, mapping.Extent() + 1)]
    mapping = _indexed(solid, TopAbs_SOLID)
    parts += [mapping.FindKey(index) for index in range(1, mapping.Extent() + 1)]
    if not parts or len(parts) * (len(parts) - 1) // 2 > 64:
        return None
    boxes = [bounds(part) for part in parts]
    if not all(math.isfinite(value) for low, high in boxes for value in (*low, *high)):
        return None
    for index, (low, high) in enumerate(boxes):
        for other_low, other_high in boxes[:index]:
            if not any(high[axis] <= other_low[axis] or other_high[axis] <= low[axis] for axis in range(3)):
                return None
    validated_base = checked_tool_solid(body, what, history=history)
    builder, result = BRep_Builder(), TopoDS_Compound()
    builder.MakeCompound(result)
    builder.Add(result, validated_base)
    builder.Add(result, solid)
    check_boolean_shape(result, validated_base, what)
    check_boolean_volume(validated_base, solid, result, 'add', what)
    expected_volume = math.fsum((signed_volume(validated_base), signed_volume(solid)))
    if abs(signed_volume(result) - expected_volume) > max(1e-6, abs(expected_volume) * 1e-8):
        raise FeatureError(f'{what}失败：分离实体的体积总和异常')
    expected_low = tuple(min(low[axis] for low, _ in boxes) for axis in range(3))
    expected_high = tuple(max(high[axis] for _, high in boxes) for axis in range(3))
    actual_low, actual_high = bounds(result)
    if any(abs(actual - expected) > 1e-7 for actual, expected in
           zip((*actual_low, *actual_high), (*expected_low, *expected_high))):
        raise FeatureError(f'{what}失败：分离实体的包围盒异常')
    return result
