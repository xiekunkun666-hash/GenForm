"""按选择的实体边构建真实圆角或倒角。"""
import math
from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet

from .base import FeatureError
from .solid_edges import resolve_edges
from .solid_topology import is_empty


def apply_blend(body, params, rounded, *, history=None):
    what = '圆角' if rounded else '倒角'
    if is_empty(body):
        raise FeatureError(f'还没有实体，无法{what}')
    key = 'radius' if rounded else 'distance'
    try:
        size = float(params.get(key))
    except (TypeError, ValueError):
        raise FeatureError(f'{what}尺寸不是数字') from None
    if not math.isfinite(size) or size <= 0:
        raise FeatureError(f'{what}尺寸必须是正数')
    edges = resolve_edges(body, params.get('edges'))
    maker = BRepFilletAPI_MakeFillet(body) if rounded else BRepFilletAPI_MakeChamfer(body)
    for edge in edges:
        maker.Add(size, edge)
    try:
        maker.Build()
        result = maker.Shape() if maker.IsDone() else None
    except Exception:
        result = None
    if is_empty(result):
        raise FeatureError(f'{what}失败：{size:g} mm 对选中的边来说太大，或这些边不能做{what}')
    if history is not None:
        history.append(maker.Modified)
    return result
