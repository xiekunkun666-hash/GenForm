"""把特征重建结果整理为界面和会话使用的模型数据。"""

from ... import planes
from ...features import plane_frame as reference_frame
from .bodies import body_table
from .curve_display import edge_lines, sketch_lines
from .mate_display import mate_face_table
from .mesh_display import _drop_stale_meshes, tessellate
from .properties import properties
from .faces import linked_face_supports
from .rebuild import _rebuild
from . import rebuild as rebuild_steps
from .solids import _is_empty


_SHOWN = []


def build_model(features, upto=None):
    return _model_data(*_rebuild(features, upto))


def _model_data(body, ctx, status):
    model = {'status': status, 'sketches': sketch_lines(ctx), 'info': ctx.info,
             'has_body': not _is_empty(body), 'linked_sketch_shapes': ctx.linked_sketch_shapes,
             'broken_projections': ctx.broken_projections}
    frames = dict(ctx.linked_planes)
    frames.update((identifier, sketch.frame) for identifier, sketch in ctx.sketches.items())
    model['sketch_planes'] = {identifier: planes.frame_data(frame) for identifier, frame in frames.items()}
    model['work_planes'] = {feature['id']: reference_frame(feature['id'], ctx.features)
                            for feature in ctx.features
                            if feature['type'] == 'plane' and status.get(feature['id']) == 'ok'}
    if not model['has_body']:
        return model
    labels = ctx.owners, ctx.origins, ctx.body_refs
    if _SHOWN and _SHOWN[0] is body and _SHOWN[2] == labels:
        model.update(_SHOWN[1])
        return model
    if not rebuild_steps.meshed(body):
        _drop_stale_meshes(body)
    verts, normals, tris, tri_face, faces = tessellate(body, ctx.owners, ctx.origins)
    props = properties(body, faces)
    supports = linked_face_supports(body, ctx)
    for index, support in supports.items():
        faces[index]['sketch_support'] = support
    mate_faces = mate_face_table(faces, supports)
    for face in faces:
        del face['signature'], face['box']
    segments, segment_edge, edges = edge_lines(body)
    from .. import measure
    shown = dict(verts=verts, normals=normals, tris=tris, tri_face=tri_face, faces=faces, mate_faces=mate_faces,
                 bodies=body_table(body, ctx.body_refs, props), segments=segments, segment_edge=segment_edge,
                 edges=edges, props=props, vertices=measure.vertices(body))
    _SHOWN[:] = [body, shown, labels]
    model.update(shown)
    return model
