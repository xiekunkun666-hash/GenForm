"""求草图投影、曲面样条预览和模型临时查询。"""
from ... import planes
from ...features import BODY_PATTERNS
from .base import FeatureError
from . import display, outlines, projections
from .rebuild import _rebuild
from .solids import _is_empty


def _input_limit(features, upto, identifier, kinds, name):
    index = next((index for index, feature in enumerate(features)
                  if feature['id'] == identifier and feature['type'] in kinds), None)
    if index is None:
        raise FeatureError(f'找不到要编辑的{name}')
    if upto is not None and index >= upto:
        raise FeatureError(f'这个{name}在回退线之后。请先把回退线移到它后面')
    return index


def _check_input(features, limit, status):
    for feature in features[:limit]:
        state = status.get(feature['id'], '')
        if state.startswith('error: '):
            raise FeatureError(f'{feature["name"]}：{state[7:]}')


def _sketch_projection(features, upto, data):
    from ...sketchgeo.fitting import fit_lines
    from ...sketchgeo.projection import geometry_key
    identifier, mode = data.get('id'), data.get('mode')
    if mode not in ('link', 'copy', 'reselect', 'section', 'silhouette'):
        raise FeatureError('不认识的草图投影方式')
    limit = _input_limit(features, upto, identifier, ('sketch',), '草图') if identifier else upto
    body, ctx, status = _rebuild(features, limit)
    _check_input(features, limit, status)
    if _is_empty(body):
        raise FeatureError('这个草图之前没有实体边可选')
    frame = planes.frame(data['plane'])
    if mode in ('section', 'silhouette'):
        found = fit_lines(outlines.outline_body(body, mode, frame[:3]))
        if mode == 'silhouette':
            seen = {geometry_key(shape) for shape in found}
            for shape in projections.candidates(body, ctx, frame, linked=False, exact_curves=False):
                key = geometry_key(shape)
                if key not in seen:
                    found.append({name: value for name, value in shape.items() if name != 'source_edge'})
                    seen.add(key)
    else:
        found = projections.candidates(body, ctx, frame, linked=mode != 'copy')
    model = display._model_data(body, ctx, status) if identifier and found else None
    loops = projections.face_loops(body, frame) if mode in ('link', 'copy') and found else {}
    return {'references': found, 'model': model, 'face_loops': loops}


def _surface_curve_query(features, upto, mode, data):
    from ..ops.surface_curves import FacePatch, selected_face, surface_spline
    identifier = data.get('id')
    limit = _input_limit(features, upto, identifier, ('curve_surface',), '贴面曲线') if identifier else upto
    if mode == 'surface_curve_input':
        model = display.build_model(features, limit)
        _check_input(features, limit, model['status'])
        return model
    body, ctx, status = _rebuild(features, limit)
    _check_input(features, limit, status)
    params = data['params']
    face, number = selected_face(body, params.get('faces'), ctx)
    patch = FacePatch(face)
    if mode == 'surface_curve_point':
        return patch.ray_point(*data['ray'])
    spots = patch.spots(params.get('points') or [], params.get('wrap'))
    result = {'face': number, 'points': patch.world(spots), 'lines': None, 'error': ''}
    if len(spots) >= 2:
        try:
            result['lines'] = display._curve_segments(surface_spline(patch, spots))
        except FeatureError as error:
            result['error'] = str(error)
    return result


def _surface_curve_offset_query(features, upto, data):
    from ..ops.surface_curve_offsets import curve_surface_offset
    params = data['params']
    source = params.get('path')
    limit = _input_limit(features, upto, source, ('curve_surface',), '曲面样条')
    body, ctx, status = _rebuild(features, limit + 1)
    _check_input(features, limit + 1, status)
    curve = curve_surface_offset(body, params, ctx, 'surface_offset_preview')
    return {'lines': display._curve_segments(curve)}


def query(features, upto, mode, data):
    if mode == 'measure':
        from .. import measure
        return measure.measure(features, upto, data)
    if mode == 'preview':
        return display.preview(features, upto)
    if mode == 'validate_preview':
        return display.preview(features, upto, validate_only=True)
    if mode == 'sketch_projection':
        return _sketch_projection(features, upto, data)
    if mode == 'sketch3d_preview':
        from ..ops.curves import sketch3d
        return display._curve_segments(sketch3d(None, data, None, None))
    if mode in ('surface_curve_input', 'surface_curve_point', 'surface_curve_preview'):
        return _surface_curve_query(features, upto, mode, data)
    if mode == 'surface_curve_offset_preview':
        return _surface_curve_offset_query(features, upto, data)
    if mode in ('sketch_plane_faces', 'extrusion_input', 'combine_input', 'pattern_input'):
        kinds, name = {'sketch_plane_faces': (('sketch',), '草图'), 'extrusion_input': (('extrude',), '拉伸'),
                       'combine_input': (('combine_bodies',), '组合实体'),
                       'pattern_input': (BODY_PATTERNS, '阵列或镜像')}[mode]
        index = _input_limit(features, upto, data.get('id'), kinds, name)
        model = display.build_model(features, index)
        _check_input(features, index, model['status'])
        return model
    if mode in ('static', 'drag'):
        from .. import simulate
        return getattr(simulate, mode)(features, upto, data)
    if mode in ('interference', 'sequence', 'meshes', 'contacts', 'measure_parts', 'mass_props', 'sweep'):
        from .. import assembly
        return getattr(assembly, mode)(features, upto, data)
    if mode == 'fasteners':
        from .. import fasteners
        return fasteners.fasteners(features, upto, data)
    if mode == 'stack':
        from .. import stack
        return stack.stack(features, upto, data)
    if mode == 'assembly_step':
        from .. import assembly
        return assembly.export(features, upto, data)
    if mode == 'drawing':
        from .. import drawing
        return drawing.views(features, upto, data)
    if mode == 'inspect':
        from .. import inspect
        return inspect.inspect(features, upto, data)
    raise FeatureError(f'不认识的计算 {mode!r}')
