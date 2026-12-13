"""生成模型边、草图和特征曲线的绘图线段。"""
import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.GeomAbs import GeomAbs_Line
from OCP.TopAbs import TopAbs_EDGE

from ..occ_compat import _as_edge
from .base import CURVE_SEGMENTS
from .solids import _indexed, edge_table


def _sample_edge(edge):
    curve = BRepAdaptor_Curve(edge)
    first, last = curve.FirstParameter(), curve.LastParameter()
    count = 1 if curve.GetType() == GeomAbs_Line else CURVE_SEGMENTS
    return np.asarray([curve.Value(first + (last - first) * step / count).Coord()
                       for step in range(count + 1)], dtype=np.float32)


def edge_lines(shape):
    segments, owners, infos = [], [], []
    for entry in edge_table(shape):
        if entry is None:
            continue
        points = _sample_edge(entry.pop('_edge'))
        segments.append(np.stack((points[:-1], points[1:]), axis=1))
        owners.append(np.full(len(points) - 1, entry['id'], dtype=np.uint32))
        infos.append(entry)
    if not segments:
        return np.zeros((0, 2, 3), dtype=np.float32), np.zeros(0, dtype=np.uint32), infos
    return np.concatenate(segments), np.concatenate(owners), infos


def _curve_segments(curves):
    mapping = _indexed(curves, TopAbs_EDGE)
    segments = []
    for index in range(1, mapping.Extent() + 1):
        points = _sample_edge(_as_edge(mapping.FindKey(index)))
        segments.append(np.stack((points[:-1], points[1:]), axis=1))
    return np.concatenate(segments) if segments else np.zeros((0, 2, 3), dtype=np.float32)


def sketch_lines(ctx):
    curves = {identifier: sketch.curves for identifier, sketch in ctx.sketches.items()}
    curves.update(ctx.display)
    return {identifier: _curve_segments(edges) for identifier, edges in curves.items()}
