"""包围盒、实体分解和 OpenCascade 拓扑索引。"""
import numpy as np
from OCP.BRepBndLib import BRepBndLib
from OCP.Bnd import Bnd_Box
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp

from ..occ_compat import TopTools_IndexedMapOfShape


def indexed(shape, kind):
    mapping = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, mapping)
    return mapping


def bounds(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    low, high = box.CornerMin(), box.CornerMax()
    gap = box.GetGap()
    return ((low.X() + gap, low.Y() + gap, low.Z() + gap),
            (high.X() - gap, high.Y() - gap, high.Z() - gap))


def model_size(shape):
    low, high = bounds(shape)
    return float(np.linalg.norm(np.asarray(high) - np.asarray(low))) or 1.0


def is_empty(shape):
    return shape is None or shape.IsNull() or indexed(shape, TopAbs_FACE).Extent() == 0


def solid_parts(shape):
    if shape is None or shape.IsNull():
        return []
    mapping = indexed(shape, TopAbs_SOLID)
    return [mapping.FindKey(index) for index in range(1, mapping.Extent() + 1)]


def rough_bounds(shape):
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box, True)
    low, high = box.CornerMin(), box.CornerMax()
    return (low.X(), low.Y(), low.Z()), (high.X(), high.Y(), high.Z())
