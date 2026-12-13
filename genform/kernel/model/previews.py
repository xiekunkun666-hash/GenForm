"""计算实体修改预览并汇报上游错误。"""

from .base import FeatureError
from .mesh_display import tessellate
from .rebuild import rebuild
from .solids import _is_empty, bounds


def preview(features, upto, *, validate_only=False):
    body, _, status = rebuild(features, upto)
    names = {feature['id']: feature.get('name', feature['id']) for feature in features}
    errors = [f'{names.get(identifier, identifier)}：{text[7:]}' for identifier, text in status.items()
              if text.startswith('error: ')]
    if validate_only:
        return {'errors': errors}
    if _is_empty(body):
        return {'verts': None, 'errors': errors}
    verts, normals, triangles, _, _ = tessellate(body)
    low, high = bounds(body)
    return {'verts': verts, 'normals': normals, 'tris': triangles, 'low': list(low),
            'high': list(high), 'errors': errors}
