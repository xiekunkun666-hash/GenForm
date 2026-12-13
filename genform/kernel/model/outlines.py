"""在指定平面生成实体剖面和投影视图轮廓。"""
import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRep import BRep_Tool
from OCP.GeomAbs import GeomAbs_Line
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp_Explorer
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

from .base import CURVE_SEGMENTS, FeatureError
from .rebuild import rebuild
from .solids import _indexed, _is_empty
from ..occ_compat import _as_edge


def outline(features, upto, mode, frame):
    if mode not in ('silhouette', 'section'):
        from .queries import query
        return query(features, upto, mode, frame)
    body, _, _ = rebuild(features, upto)
    return outline_body(body, mode, frame)


def outline_body(body, mode, frame):
    if _is_empty(body):
        raise FeatureError('还没有实体')
    origin, x_dir, y_dir = (np.asarray(vector, dtype=float) for vector in frame)
    normal = np.cross(x_dir, y_dir)
    ax2 = gp_Ax2(gp_Pnt(*origin.tolist()), gp_Dir(*normal.tolist()), gp_Dir(*x_dir.tolist()))
    if mode == 'section':
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
        from OCP.gp import gp_Ax3, gp_Pln
        maker = BRepAlgoAPI_Section(body, gp_Pln(gp_Ax3(ax2)))
        maker.Build()
        if not maker.IsDone():
            raise FeatureError('求不出交线')
        shape = maker.Shape()

        def flat(point):
            local = np.array([point.X(), point.Y(), point.Z()]) - origin
            return float(local @ x_dir), float(local @ y_dir)
    else:
        from OCP.BRepLib import BRepLib
        from OCP.HLRAlgo import HLRAlgo_Projector
        from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape
        algo = HLRBRep_Algo()
        algo.Add(body)
        algo.Projector(HLRAlgo_Projector(ax2))
        algo.Update()
        algo.Hide()
        shape = HLRBRep_HLRToShape(algo).OutLineVCompound()
        if shape is not None and not shape.IsNull():
            BRepLib.BuildCurves3d_s(shape)

        def flat(point):
            return float(point.X()), float(point.Y())
    lines = []
    if shape is None or shape.IsNull():
        return lines
    mapping = _indexed(shape, TopAbs_EDGE)
    for index in range(1, mapping.Extent() + 1):
        edge = _as_edge(mapping.FindKey(index))
        if BRep_Tool.Degenerated_s(edge):
            continue
        curve = BRepAdaptor_Curve(edge)
        first, last = curve.FirstParameter(), curve.LastParameter()
        count = 1 if curve.GetType() == GeomAbs_Line else CURVE_SEGMENTS
        lines.append([flat(curve.Value(first + (last - first) * step / count))
                      for step in range(count + 1)])
    return lines
