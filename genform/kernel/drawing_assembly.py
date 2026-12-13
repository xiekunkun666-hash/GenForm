"""用装配体的真实摆放生成工程图，并保留投影线所属的零件。"""
from __future__ import annotations

from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX

from .. import assembly_document, assembly_mates as mating, bom
from . import assembly, drawing_refs
from .model.base import FeatureError
from .model.sketches import _compound
from .model.solids import _indexed


def prepare(path, features, upto):
    try:
        data = assembly_document.read(path)
        parts = assembly_document.components(data, path)
        params, mates = assembly_document.configuration(data, len(parts))
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
        raise FeatureError(f'读不了源装配体：{error}') from error
    if not parts:
        raise FeatureError('装配体里还没有零件')
    known, problems = assembly_document.param_values(params)
    _, bad_placement = assembly_document.place(parts, mates, known)
    if problems or bad_placement:
        raise FeatureError('装配体的摆放表达式有误：' + '；'.join(problems + bad_placement))
    records = []
    for part in parts:
        if part['path'].lower().endswith('.stl'):
            raise FeatureError(f'零件“{part["name"]}”是 STL 网格，装配体工程图需要实体零件')
        record = assembly._record(part, features, upto)
        if record.get('build_error'):
            raise FeatureError(f'{part["name"]}：{record["build_error"]}')
        records.append(record)
    indices = {row[key] for row in mates if row['kind'] in mating.FACE_KINDS for key in ('part', 'to')}
    if indices:
        tables = {index: assembly._mesh(records[index])['mate_faces'] for index in sorted(indices)}
        poses, errors = mating.solve(parts, mates, tables, known, motion_parts=assembly_document.joint_members(data))
        if errors:
            raise FeatureError('装配体有失效的配合：' + '；'.join(dict.fromkeys(errors.values())))
        for index, pose in poses.items():
            parts[index].update(pose)
    components, copies = {}, []
    for part, record in zip(parts, records):
        maker = BRepBuilderAPI_Transform(record['shape'], assembly._transform(*assembly._where(part)), True)
        identifier = part['id']
        components[identifier] = maker.Shape()
        copies.append((identifier, record, maker))
    return _compound(components.values()), components, copies, bom.bill(parts), [part['id'] for part in parts]


def topology(shape, copies):
    edges, vertices = _indexed(shape, TopAbs_EDGE), _indexed(shape, TopAbs_VERTEX)
    edge_refs, vertex_refs, cached = {}, {}, {}
    for identifier, record, copy in copies:
        key = id(record)
        if key not in cached:
            cached[key] = drawing_refs.topology(record['shape'], record)
        local = cached[key]
        if local is None:
            continue
        for mapping, names, total, refs in ((local[0], local[3], edges, edge_refs), (local[1], local[2], vertices, vertex_refs)):
            for number, ref in names.items():
                transformed = copy.ModifiedShape(mapping.FindKey(number))
                if not transformed.IsNull() and (index := total.FindIndex(transformed)):
                    refs[index] = f'model:{identifier}:{ref.removeprefix("model:")}'
    return (edges, vertices, vertex_refs, edge_refs) if edge_refs or vertex_refs else None


def projected_components(output, shapes, polylines):
    visible = {}
    for identifier, shape in shapes.items():
        lines = polylines(output.VCompound(shape)) + polylines(output.OutLineVCompound(shape))
        if lines:
            visible[identifier] = lines
    return visible
