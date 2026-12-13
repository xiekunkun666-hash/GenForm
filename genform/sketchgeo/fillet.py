"""Pick sketch edge branches and construct an analytic tangent fillet."""
from __future__ import annotations

import copy
from functools import lru_cache
import math
from typing import NamedTuple

from .base import _angle, _unit, dist, JOIN, prim_ends, prims, TAU
from .editing import _at, _cross, _delta, _dot, _supports, _tangent
from .intersections import crossing_parameters
from .parameters import nearest_parameter, point_at, window
from .transform import explode, nearest_on_prim


FILLET_PICK = '请点直线或圆弧的拐角，或在要保留的两段上各点一下'
FILLET_PAIR = '请选择在同一个端点相接或互相相交的两条边'
FILLET_SIDE = '请点在交点旁要保留的一侧。如果第一下点在交点上，按 Esc 重选'
FILLET_BRANCH = '这个角接着多条边，请依次点要圆角的两条边'
FILLET_CONSTRUCTION = '两条边要同为构造线或同为轮廓线'
FILLET_SMOOTH = '这两条边没有可圆整的转折'
FILLET_RADIUS = '圆角半径太大，或在这两条边上找不到切点；请试试更小的半径'


class FilletEnd(NamedTuple):
    index: int
    part: int
    endpoint: int
    fraction: float


def fillet_edges(shapes):
    return {(index, part): prim for index, shape in enumerate(shapes)
            if shape['type'] in ('line', 'arc', 'rect', 'polygon', 'ngon') and not shape.get('infinite')
            for part, prim in enumerate(prims(shape)) if dist(*prim_ends(prim)) > JOIN}


def edge_near(edges, point, tolerance):
    found = min(((dist(point, nearest_on_prim(prim, point)), -index, part)
                 for (index, part), prim in edges.items()), default=None)
    return (-found[1], found[2]) if found and found[0] <= tolerance else None


def fillet_corner(shapes, edges, point, tolerance):
    """Find an existing endpoint corner without choosing an interior branch for the user."""
    nearby = [(spot, FilletEnd(*edge, endpoint, float(endpoint)))
              for edge, prim in edges.items() for endpoint, spot in enumerate(prim_ends(prim))
              if dist(point, spot) <= tolerance + JOIN]
    nearest = min(nearby, key=lambda item: dist(point, item[0]), default=None)
    if nearest is None or dist(point, nearest[0]) > tolerance:
        return None, ()
    corner = nearest[0]
    meeting = tuple(tip for spot, tip in nearby if dist(spot, corner) <= JOIN)
    profile = tuple(tip for tip in meeting if not shapes[tip.index].get('construction'))
    return corner, profile if len(profile) >= 2 else meeting


def _edge_length(prim):
    return dist(prim[1], prim[2]) if prim[0] == 'line' else (prim[4] - prim[3]) * prim[2]


def _meeting_fraction(prim, fraction):
    length = _edge_length(prim)
    if length * fraction <= JOIN:
        return 0.0
    if length * (1.0 - fraction) <= JOIN:
        return 1.0
    return fraction


@lru_cache(maxsize=32)
def _edge_meetings(first, last):
    endpoints = {(float(before), float(after)) for before, start in enumerate(prim_ends(first))
                 for after, end in enumerate(prim_ends(last)) if dist(start, end) <= JOIN}
    crossings = {(_meeting_fraction(first, before), _meeting_fraction(last, after))
                 for before, after in crossing_parameters(first, last)}
    return tuple(sorted(endpoints | crossings))


def fillet_pair(edges, pair, points, tolerance):
    """Find the nearest joint on the second pick and keep the branches under both picks."""
    first, last = (edges[edge] for edge in pair)
    meetings = _edge_meetings(first, last)
    if not meetings:
        return None, (), FILLET_PAIR
    before, after = (nearest_parameter(prim, point) for prim, point in zip((first, last), points))
    fractions = min(meetings, key=lambda values: (abs(values[1] - after), abs(values[0] - before)))
    chosen = []
    for edge, prim, fraction, pick in zip(pair, (first, last), fractions, (before, after)):
        if fraction in (0.0, 1.0):
            endpoint = int(fraction)
        elif abs(pick - fraction) * _edge_length(prim) <= max(JOIN, tolerance):
            return None, (), FILLET_SIDE
        else:
            endpoint = int(pick < fraction)
        chosen.append(FilletEnd(*edge, endpoint, fraction))
    return point_at(last, fractions[1]), tuple(chosen), ''


def corner_near(shapes, point, tolerance):
    return fillet_corner(shapes, fillet_edges(shapes), point, tolerance)[0]


def _loci(prim, radius):
    if prim[0] == 'line':
        dx, dy = _tangent(prim, prim[1])
        return [(('line', _at(prim[1], (-dy, dx), side), _at(prim[2], (-dy, dx), side)), 1)
                for side in (-radius, radius)]
    centre, source_radius = prim[1:3]
    gap = source_radius - radius
    loci = [(('circle', centre, source_radius + radius), 1)]
    if abs(gap) > JOIN:
        loci.append((('circle', centre, abs(gap)), math.copysign(1, gap)))
    return loci


def _contact(prim, which, centre, side):
    near, far = prim_ends(prim)[::(-1 if which else 1)]
    if prim[0] == 'line':
        heading = _tangent(prim, near, backwards=bool(which))
        reach, total = _dot(_delta(near, centre), heading), dist(near, far)
        spot = _at(near, heading, reach)
    else:
        spot = _at(prim[1], _unit(*_delta(prim[1], centre)), prim[2] * side)
        angle = _angle(prim[1], spot)
        turn = (prim[4] - angle if which else angle - prim[3]) % TAU
        reach, total = turn * prim[2], (prim[4] - prim[3]) * prim[2]
    return (spot, reach) if JOIN < reach < total - JOIN else None


def _blend(sources, ends, radius):
    away = [_tangent(prim, prim_ends(prim)[which], backwards=bool(which)) for prim, which in zip(sources, ends)]
    if abs(_cross(*away)) <= 1e-10 and (_dot(*away) < 0 or all(prim[0] == 'line' for prim in sources)):
        raise ValueError(FILLET_SMOOTH)
    choices = []
    for first_locus, first_side in _loci(sources[0], radius):
        for last_locus, last_side in _loci(sources[1], radius):
            for centre in _supports(first_locus, last_locus):
                if not all(map(math.isfinite, centre)):
                    continue
                contacts = [_contact(prim, which, centre, side) for prim, which, side in
                            zip(sources, ends, (first_side, last_side))]
                if any(contact is None for contact in contacts):
                    continue
                spots, reaches = zip(*contacts)
                if dist(*spots) <= JOIN:
                    continue
                angles = [_angle(centre, spot) for spot in spots]
                directions = [_dot(_tangent(prim, spot, backwards=bool(which)), (-math.sin(angle), math.cos(angle)))
                              for prim, which, spot, angle in zip(sources, ends, spots, angles)]
                if directions[0] < -1 + 1e-8 and directions[1] > 1 - 1e-8:
                    order = (0, 1)
                elif directions[0] > 1 - 1e-8 and directions[1] < -1 + 1e-8:
                    order = (1, 0)
                else:
                    continue
                start, stop = (angles[index] for index in order)
                arc = {'type': 'arc', 'cx': centre[0], 'cy': centre[1], 'r': radius,
                       'a0': math.degrees(start), 'a1': math.degrees(stop)}
                if any(dist(tip, spots[index]) > 1e-8 for tip, index in zip(prim_ends(prims(arc)[0]), order)):
                    continue
                choices.append((sum(reaches), arc, contacts, order))
    if not choices:
        raise ValueError(FILLET_RADIUS)
    return min(choices, key=lambda choice: choice[0])[1:]


def round_corner(shapes, edges, meeting, radius, *, lineage=None, joins=None):
    """Shorten two edges and append their fillet; optionally return remapped endpoint joins."""
    if not math.isfinite(radius) or radius <= 0:
        raise ValueError('圆角半径必须是正数')
    if radius <= JOIN:
        raise ValueError('圆角半径太小')
    if len(meeting) != 2 or meeting[0][:2] == meeting[1][:2]:
        raise ValueError(FILLET_BRANCH if len(meeting) > 2 else FILLET_PAIR)
    construction = {bool(shapes[tip.index].get('construction')) for tip in meeting}
    if len(construction) > 1:
        raise ValueError(FILLET_CONSTRUCTION)
    sources = [window(edges[tip[:2]], 0.0, tip.fraction) if tip.endpoint else window(edges[tip[:2]], tip.fraction, 1.0)
               for tip in meeting]
    ends = [tip.endpoint for tip in meeting]
    arc, contacts, order = _blend(sources, ends, radius)
    if True in construction:
        arc['construction'] = True
    result, origins, mapped = [], [], {}
    affected = {tip.index for tip in meeting}
    for index, shape in enumerate(copy.deepcopy(list(shapes))):
        parts = explode(shape) if index in affected else [shape]
        for part, piece in enumerate(parts):
            mapped[index, part] = len(result)
            result.append(piece)
            origins.append(index if len(parts) == 1 else None)
    for tip, prim, (spot, reach) in zip(meeting, sources, contacts):
        piece = result[mapped[tip[:2]]]
        which = tip.endpoint
        if prim[0] == 'line':
            piece[f'x{which + 1}'], piece[f'y{which + 1}'] = spot
        else:
            key = f'a{which}'
            start = float(piece[key]) if tip.fraction == which else math.degrees(prim[3 + which])
            piece[key] = start + (-1 if which else 1) * math.degrees(reach / prim[2])
    if lineage is not None:
        lineage[:] = origins + [None]
    if joins is not None:
        joins[:] = [(mapped[tip[:2]], tip.endpoint, order.index(number)) for number, tip in enumerate(meeting)]
    return result + [arc]


def fillet(shapes, point, radius, tolerance, *, lineage=None):
    """Round the corner nearest point (line-line, line-arc or arc-arc)."""
    edges = fillet_edges(shapes)
    _, meeting = fillet_corner(shapes, edges, point, tolerance)
    return round_corner(shapes, edges, meeting, radius, lineage=lineage)
