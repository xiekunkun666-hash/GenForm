"""从重建后的实体导出精确 STEP 或三角网格 STL。"""

from .base import ANGULAR_DEFLECTION, FeatureError, LINEAR_DEFLECTION
from .rebuild import rebuild
from .solids import _is_empty


def export(features, path, upto=None):
    body, _, status = rebuild(features, upto)
    if _is_empty(body):
        raise FeatureError('没有可导出的实体')
    lower = str(path).lower()
    if lower.endswith(('.step', '.stp')):
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
        writer = STEPControl_Writer()
        writer.Transfer(body, STEPControl_AsIs)
        if writer.Write(str(path)) != IFSelect_RetDone:
            raise FeatureError('写 STEP 文件失败')
    elif lower.endswith('.stl'):
        from OCP.BRepMesh import BRepMesh_IncrementalMesh
        from OCP.StlAPI import StlAPI_Writer
        BRepMesh_IncrementalMesh(body, LINEAR_DEFLECTION, False, ANGULAR_DEFLECTION, True)
        writer = StlAPI_Writer()
        writer.ASCIIMode = False
        if not writer.Write(body, str(path)):
            raise FeatureError('写 STL 文件失败')
    else:
        raise FeatureError('只能导出 .step / .stp / .stl')
    return status
