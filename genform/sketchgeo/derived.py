"""Local sketch links, evaluated from stable entity IDs rather than list positions."""
from __future__ import annotations

from collections import Counter
from graphlib import CycleError, TopologicalSorter
import math

from .base import JOIN, dist, ends, prims, vertices
from .chain_offset import BAD_DISTANCE, BAD_OFFSET, ChainOffsetError, chain_offset, offset_gap
from .editing import offset
from .projection import detached_copy
from .transform import mirrored


FLAGS = ('construction', 'infinite', 'norel', 'fixed')
BAD_AXIS = '镜向轴必须是一条有长度的直线'
BAD_LINK = '草图关联数据不完整'
CYCLE = '草图图形不能循环引用'
LOST_INPUT = '原图形或镜向轴已断开'
LOST_SOURCE = '找不到原图形'
LOST_AXIS = '找不到镜向轴'
CHAIN_OFFSET = 'chain_offset'


class DerivationError(ValueError):
    pass


def link_key(shapes, index):
    identifier = shapes[index].get('entity_id')
    return identifier if isinstance(identifier, str) and identifier else index


def chain_group(shape):
    spec = shape.get('derived')
    group = spec.get('group') if isinstance(spec, dict) and spec.get('kind') == CHAIN_OFFSET else None
    return group if isinstance(group, str) and group else None


def group_order(shapes, members):
    count = len(members)
    spec = shapes[members[0]]['derived']
    if count < 2 or type(spec.get('closed')) is not bool:
        raise DerivationError(BAD_LINK)
    try:
        distance = offset_gap(spec.get('distance'))
        ordered = {}
        for index in members:
            part = shapes[index]['derived']
            position = part.get('segment')
            if (type(part.get('count')) is not int or part['count'] != count or part.get('closed') is not spec['closed']
                    or type(part.get('backwards')) is not bool or type(position) is not int or not 0 <= position < count
                    or position in ordered or offset_gap(part.get('distance')) != distance):
                raise DerivationError(BAD_LINK)
            ordered[position] = index
        return tuple(ordered[position] for position in range(count))
    except ChainOffsetError as error:
        raise DerivationError(str(error)) from error


def remake(source, kind, *, distance=None, axis=None, linked=True):
    """Generate geometry only. Copy flags and the result's own identity at the call site."""
    seed = {key: value for key, value in detached_copy(source).items() if key not in FLAGS}
    if kind == 'mirror' and (axis is None or not math.isfinite(dist(*axis)) or dist(*axis) <= JOIN):
        raise DerivationError(BAD_AXIS)
    try:
        if kind == 'offset':
            gap = offset_gap(distance)
            if seed['type'] == 'line' and dist(*ends(seed)) <= JOIN:
                raise DerivationError(BAD_OFFSET)
            made = offset(seed, gap)
            if made is None:
                raise DerivationError(BAD_OFFSET)
        else:
            if linked and seed['type'] == 'text':
                raise DerivationError('文本只支持静态镜向')
            if linked and seed['type'] == 'rect':
                seed = {'type': 'polygon', 'points': [list(point) for point in vertices(seed)]}
            made = mirrored(seed, *axis)
        prims(made)
    except DerivationError:
        raise
    except ChainOffsetError as error:
        raise DerivationError(str(error)) from error
    except (KeyError, ValueError, TypeError, IndexError, ArithmeticError) as error:
        raise DerivationError(BAD_OFFSET if kind == 'offset' else '原图形无法镜向') from error
    return made


def _topology(shape):
    return (shape['type'], int(shape.get('sides', 6)) if shape['type'] == 'ngon' else len(shape.get('points', ())),
            bool(shape.get('closed')), bool(shape.get('style')))


class Derivations:
    def __init__(self, shapes, broken_projections=()):
        specs = {index: shape['derived'] for index, shape in enumerate(shapes) if 'derived' in shape}
        self.specs = specs
        self.fallback = {index: shapes[index] for index in specs}
        counts = Counter(shape['entity_id'] for shape in shapes if isinstance(shape.get('entity_id'), str) and shape['entity_id'])
        ids = {shape['entity_id']: index for index, shape in enumerate(shapes)
               if isinstance(shape.get('entity_id'), str) and counts[shape['entity_id']] == 1}
        self.errors, self.inputs = {}, {}
        self.invalid_projections = missing_projections(shapes, broken_projections)
        self.nodes, self.outputs = {}, {}
        leaders = {}
        for index in specs:
            group = chain_group(shapes[index])
            node = leaders.setdefault(group, index) if group else index
            self.nodes[index] = node
            self.outputs.setdefault(node, []).append(index)
        sorter = TopologicalSorter()
        for node in self.outputs:
            sorter.add(node)
            try:
                inputs = self._inputs(shapes, ids, node)
            except DerivationError as error:
                self.errors.update(dict.fromkeys(self.outputs[node], str(error)))
            else:
                self.inputs[node] = inputs
                sorter.add(node, *(self.nodes[parent] for parent in inputs if parent in self.nodes))
        try:
            sorter.prepare()
        except CycleError:
            pass
        self.order = []
        while sorter.is_active():
            ready = sorter.get_ready()
            self.order.extend(ready)
            sorter.done(*ready)
        self.order_index = {index: rank for rank, index in enumerate(self.order)}
        self.errors.update((index, CYCLE) for index, node in self.nodes.items() if node not in self.order_index)
        self.topology = {index: _topology(shapes[index]) for index in specs}

    def _inputs(self, shapes, ids, node):
        parts = self.outputs[node]
        spec = self.specs[node]
        if (not isinstance(spec, dict) or spec.get('kind') not in ('offset', 'mirror', CHAIN_OFFSET)
                or any(shapes[index].get('projection_ref') for index in parts)):
            raise DerivationError(BAD_LINK)
        if spec['kind'] == CHAIN_OFFSET:
            if chain_group(shapes[node]) is None:
                raise DerivationError(BAD_LINK)
            parts = self.outputs[node] = group_order(shapes, parts)

        def resolve(identifier, problem):
            index = ids.get(identifier) if isinstance(identifier, str) else None
            if index is None:
                raise DerivationError(problem)
            return index

        sources = tuple(resolve(self.specs[index].get('source'), LOST_SOURCE) for index in parts)
        if len(set(sources)) != len(sources):
            raise DerivationError(BAD_LINK)
        if spec['kind'] == 'mirror':
            axis = resolve(spec.get('axis'), LOST_AXIS)
            if shapes[axis]['type'] != 'line' or axis == sources[0]:
                raise DerivationError(BAD_AXIS)
            return sources + (axis,)
        return sources

    def _update(self, work, node, *, validate=True):
        spec, inputs = self.specs[node], self.inputs[node]
        parts = self.outputs[node]
        if spec['kind'] == CHAIN_OFFSET:
            try:
                directions = [self.specs[index]['backwards'] for index in parts]
                made = chain_offset([work[parent] for parent in inputs], directions, spec['closed'], spec['distance'], validate=validate)
            except ChainOffsetError as error:
                raise DerivationError(str(error)) from error
            except (KeyError, ValueError, TypeError, IndexError, ArithmeticError) as error:
                raise DerivationError(BAD_OFFSET) from error
        else:
            made = [self._remake_single(work, spec, inputs)]
        if any(_topology(shape) != self.topology[index] for shape, index in zip(made, parts)):
            raise DerivationError('原图形的类型或点数已改变')
        for shape, index in zip(made, parts):
            work[index] = dict(shape, derived=self.specs[index], **{key: work[index][key] for key in (*FLAGS, 'entity_id') if key in work[index]})

    @staticmethod
    def _remake_single(work, spec, inputs):
        try:
            axis = ends(work[inputs[1]]) if len(inputs) == 2 else None
        except (ValueError, TypeError, KeyError) as error:
            raise DerivationError(BAD_AXIS) from error
        return remake(work[inputs[0]], spec['kind'], distance=spec.get('distance'), axis=axis)

    def refresh(self, work):
        issues = dict(self.errors)
        for node in self.order:
            if node in issues:
                continue
            if any(parent in issues or parent in self.invalid_projections for parent in self.inputs[node]):
                issues.update(dict.fromkeys(self.outputs[node], LOST_INPUT))
                continue
            try:
                self._update(work, node)
            except DerivationError as error:
                issues.update(dict.fromkeys(self.outputs[node], str(error)))
        for index in issues:
            work[index] = self.fallback[index]
        return issues

    def equations(self, equations, issues):
        for refs, equation in equations:
            indices = self.dependencies(refs, issues)
            plan = sorted({self.nodes[index] for index in indices if index in self.nodes and index not in issues},
                          key=self.order_index.__getitem__)
            if not plan:
                yield refs, equation
                continue

            def evaluated(work, equation=equation, plan=plan):
                for node in plan:
                    self._update(work, node, validate=False)
                return equation(work)

            yield indices, evaluated

    def dependencies(self, refs, issues):
        indices, seen = list(refs), set(refs)
        for index in indices:
            if index in issues:
                continue
            for parent in self.inputs.get(self.nodes.get(index), ()):
                if parent not in seen:
                    seen.add(parent)
                    indices.append(parent)
        return tuple(indices)


def prepare(shapes, broken_projections=()):
    graph = Derivations(shapes, broken_projections) if any('derived' in shape for shape in shapes) else None
    return graph, graph.refresh(shapes) if graph is not None else {}


def missing_projections(shapes, broken_projections):
    return {index for index, shape in enumerate(shapes) if shape.get('projection_ref') and shape['projection_ref'] in broken_projections} \
        if broken_projections else set()
