"""汇总几何体的质量、表面积、尺寸和实体数量。"""

from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps

from .solids import bounds


def properties(shape, faces=None):
    from ..ops.solid_validation import mass
    volume, centre = mass(shape)
    if faces:
        low = tuple(min(face['box'][0][axis] for face in faces) for axis in range(3))
        high = tuple(max(face['box'][1][axis] for face in faces) for axis in range(3))
        surface = float(sum(face['area'] for face in faces))
    else:
        area = GProp_GProps()
        BRepGProp.SurfaceProperties_s(shape, area)
        (low, high), surface = bounds(shape), float(area.Mass())
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    explorer, bodies = TopExp_Explorer(shape, TopAbs_SOLID), 0
    while explorer.More():
        bodies += 1
        explorer.Next()
    return {'volume': float(volume), 'area': surface, 'bodies': bodies,
            'bbox_min': low, 'bbox_max': high,
            'size': tuple(high_value - low_value for low_value, high_value in zip(low, high)),
            'center_of_mass': tuple(float(value) for value in centre)}
