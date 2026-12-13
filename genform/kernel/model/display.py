"""稳定显示接口，具体网格、数据、查询、属性和导出由专属模块实现。"""
from .curve_display import _curve_segments, _sample_edge, edge_lines, sketch_lines
from .exports import export
from .mate_display import mate_face_table
from .mesh_display import _FACE_MESHES, _drop_stale_meshes, _face_mesh, tessellate
from .model_data import _SHOWN, _model_data, build_model
from .outlines import outline, outline_body
from .previews import preview
from .properties import properties
from .faces import linked_face_supports


def query(features, upto, mode, data):
    from .queries import query as execute_query
    return execute_query(features, upto, mode, data)
