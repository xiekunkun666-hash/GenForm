"""描述实体边并按选择器解析稳定的几何引用。"""
import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
from OCP.TopAbs import TopAbs_EDGE

from .base import AXES, FeatureError, SELECT_TOLERANCE
from .solid_topology import indexed, model_size
from ..occ_compat import _as_edge


def edge_table(shape):
    """每条边的稳定选择信息；特征引用中点坐标，不依赖重算后的序号。"""
    table = []
    mapping = indexed(shape, TopAbs_EDGE)
    for index in range(1, mapping.Extent() + 1):
        edge = _as_edge(mapping.FindKey(index))
        if BRep_Tool.Degenerated_s(edge):
            table.append(None)
            continue
        curve = BRepAdaptor_Curve(edge)
        first, last = curve.FirstParameter(), curve.LastParameter()
        middle = curve.Value((first + last) / 2)
        kind = curve.GetType()
        entry = {'id': index - 1, 'mid': (middle.X(), middle.Y(), middle.Z()),
                 'length': float(GCPnts_AbscissaPoint.Length_s(curve)),
                 'type': 'line' if kind == GeomAbs_Line else 'circle' if kind == GeomAbs_Circle else 'curve',
                 'dir': None}
        if kind == GeomAbs_Line:
            start, stop = curve.Value(first), curve.Value(last)
            vector = np.asarray([stop.X() - start.X(), stop.Y() - start.Y(), stop.Z() - start.Z()])
            length = np.linalg.norm(vector)
            entry['dir'] = tuple(vector / length) if length > 0 else None
        elif kind == GeomAbs_Circle:
            circle = curve.Circle()
            centre, axis = circle.Location(), circle.Axis().Direction()
            entry.update(radius=float(circle.Radius()), center=(centre.X(), centre.Y(), centre.Z()),
                         axis=(axis.X(), axis.Y(), axis.Z()))
        entry['_edge'] = edge
        table.append(entry)
    return table


def resolve_edges(shape, selection):
    """按 all、轴向极值或边中点坐标恢复一个或多个实体边。"""
    table = [entry for entry in edge_table(shape) if entry]
    if not table:
        raise FeatureError('实体上没有边')
    size = model_size(shape)
    if isinstance(selection, str):
        text = selection.strip()
        if text.lower() == 'all':
            return [entry['_edge'] for entry in table]
        if len(text) == 2 and text[0] in '|<>' and text[1].upper() in AXES:
            axis = np.asarray(AXES[text[1].upper()])
            if text[0] == '|':
                chosen = [entry for entry in table
                          if entry['dir'] is not None and abs(abs(np.dot(entry['dir'], axis)) - 1) < 1e-6]
            else:
                heights = [float(np.dot(entry['mid'], axis)) for entry in table]
                extreme = max(heights) if text[0] == '>' else min(heights)
                chosen = [entry for entry, height in zip(table, heights)
                          if abs(height - extreme) <= SELECT_TOLERANCE * size]
            if not chosen:
                raise FeatureError(f'选择器 {text!r} 没有选中任何边')
            return [entry['_edge'] for entry in chosen]
        raise FeatureError(f'看不懂的边选择器 {selection!r}')
    chosen, used = [], set()
    mids = np.asarray([entry['mid'] for entry in table])
    for reference in selection or ():
        point = reference.get('point') if isinstance(reference, dict) else None
        if point is None or len(point) != 3:
            raise FeatureError('边的引用要写成 {"point": [x, y, z]}（边中点坐标）')
        distance = np.linalg.norm(mids - np.asarray(point, dtype=float), axis=1)
        nearest = int(distance.argmin())
        if distance[nearest] > 0.25 * size:
            raise FeatureError('引用的边找不到了（前面的特征改动后这条边可能已经消失），请重新选择边')
        if nearest not in used:
            used.add(nearest)
            chosen.append(table[nearest]['_edge'])
    if not chosen:
        raise FeatureError('没有选择任何边')
    return chosen
