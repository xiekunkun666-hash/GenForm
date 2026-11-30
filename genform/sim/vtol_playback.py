"""Build viewport frames from the saved structural and mean velocity fields."""

from contextlib import contextmanager
import math
from zipfile import BadZipFile, ZipFile

import numpy as np


IMPACT_PLAYBACK = 'left_front_impact_fine_dt_playback.npz'
FIELD_LIMIT = 128 * 1024 * 1024
PALETTE = np.array(((.19, .43, .72), (.24, .79, .89), (1., .82, .34), (1., .37, .19)), dtype=np.float32)
FLOW_STOPS = ((0., '#375aaa'), (.25, '#3287d5'), (.52, '#42bbef'), (.76, '#77e0eb'), (.9, '#fce1a8'), (1., '#fa8e58'))
FLOW_RGB = np.array([[int(colour[channel:channel + 2], 16) / 255 for channel in (1, 3, 5)]
                     for _, colour in FLOW_STOPS], dtype=np.float32)


@contextmanager
def fields(path):
    if path.stat().st_size > FIELD_LIMIT:
        raise ValueError('三维数据文件过大')
    try:
        with ZipFile(path) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > FIELD_LIMIT:
                raise ValueError('三维数据解压后过大')
        with np.load(path, allow_pickle=False) as arrays:
            yield arrays
    except BadZipFile as error:
        raise ValueError('三维数据文件损坏') from error


def checked_points(values, max_count=250_000):
    points = np.asarray(values, dtype=np.float32)
    if (points.ndim != 2 or points.shape[1] != 3 or not 3 <= len(points) <= max_count
            or not np.isfinite(points).all() or np.max(np.abs(points)) > 1e5):
        raise ValueError('三维数据的节点坐标错误')
    return points


def checked_indices(indices, size, width):
    if (indices.ndim != 2 or indices.shape[1] != width or not 0 < len(indices) <= 500_000
            or indices.dtype.kind not in 'iu' or indices.min() < 0 or indices.max() >= size):
        raise ValueError('三维数据的网格索引错误')
    return indices.astype(np.int32, copy=False)


def colours(normalized):
    position = np.clip(normalized, 0., 1.) * (len(PALETTE) - 1)
    lower = np.minimum(position.astype(int), len(PALETTE) - 2)
    weight = (position - lower)[..., None].astype(np.float32)
    return (1 - weight) * PALETTE[lower] + weight * PALETTE[lower + 1]


def ground_grid(points, normal, height):
    normal = np.asarray(normal, dtype=float)
    if (normal.shape != (3,) or not np.isfinite(normal).all() or abs(np.linalg.norm(normal) - 1.) > 1e-5
            or normal[2] < .5 or not np.isfinite(height)):
        raise ValueError('接触地面的位置错误')
    low, high = points[:, :2].min(axis=0) - 10., points[:, :2].max(axis=0) + 10.
    x_low, y_low = low
    x_high, y_high = high
    ends = [(x, y) for x in np.linspace(x_low, x_high, 10) for y in (y_low, y_high)]
    ends += [(x, y) for y in np.linspace(y_low, y_high, 12) for x in (x_low, x_high)]
    xy = np.asarray(ends)
    z = (height - xy @ normal[:2]) / normal[2]
    rgba = np.broadcast_to((.40, .55, .69, .34), (len(z), 4))
    return np.column_stack((xy, z, rgba)).astype(np.float32)


class DeformationPlayback:
    def __init__(self, points, triangles, elastic, *, quantum=1., times=None, force=None, translations=None,
                 rotations=None, center=None, ground=None):
        self.points = points
        self.triangles = triangles
        self.indices = triangles.ravel()
        self.elastic = elastic
        self.quantum = quantum
        self.times = times
        self.force = force
        self.translations = translations
        self.rotations = rotations
        self.relative = (points - center).astype(np.float32) if center is not None else None
        self.ground = ground
        self.kind = 'impact' if times is not None else 'structure'
        self.title = '落地冲击 · 三维回放' if times is not None else '单脚静载 · 变形演示'
        self.detail = ('首次触地起算 · 机架有限元表面 · 仅放大弹性变形' if times is not None else '固定左前脚 · 线性加载比例演示 · 非时间历程')
        self.unit = 'mm'
        self.range = max(max(float(np.linalg.norm(frame.astype(np.float32), axis=1).max()) for frame in elastic) * quantum, 1e-6)
        self.bounds = points.min(axis=0), points.max(axis=0)
        self.default_scale = 4. if times is not None else 1.
        self.peak = float(times[force.argmax()] / times[-1]) if times is not None else 1.

    def frame(self, progress, scale):
        if self.times is None:
            deflection = self.elastic[0] * progress
            positions = self.points + deflection * scale
            caption = f'载荷 {100 * progress:.0f}%'
        else:
            now = progress * self.times[-1]
            upper = min(int(np.searchsorted(self.times, now, side='right')), len(self.times) - 1)
            lower = upper - 1
            fraction = float((now - self.times[lower]) / (self.times[upper] - self.times[lower]))
            def between(array):
                return array[lower].astype(np.float32) * (1 - fraction) + array[upper].astype(np.float32) * fraction
            deflection = between(self.elastic) * self.quantum
            rigid = np.cross(between(self.rotations), self.relative) + between(self.translations)
            positions = self.points + rigid + deflection * scale
            caption = f'{now:.2f} / {self.times[-1]:g} ms · 左前脚 {float(between(self.force)):.1f} N'
        surface = positions[self.triangles]
        face_normals = np.cross(surface[:, 1] - surface[:, 0], surface[:, 2] - surface[:, 0])
        normals = np.column_stack([np.bincount(self.indices, weights=np.repeat(values, 3), minlength=len(positions))
                                   for values in face_normals.T]).astype(np.float32)
        normals /= np.maximum(np.linalg.norm(normals, axis=1)[:, None], 1e-12)
        tint = colours(np.linalg.norm(deflection, axis=1) / self.range)
        return {'mesh': (positions, normals, self.triangles, tint), 'grid': self.ground}, caption


def load_impact(path, report):
    with fields(path) as data:
        fine = report['runs']['fine_dt']
        if (int(data['schema']) != 1 or str(data['source_stl_sha256']) != report['source_stl_sha256']
                or int(data['steps']) != fine['steps'] or not np.allclose(
                    [float(data[key]) for key in ('step_us', 'mass_g', 'drop_mm')],
                    [fine['step_us'], report['mass_g'], report['drop_height_mm']], rtol=1e-8, atol=1e-8)):
            raise ValueError('三维帧和冲击报告不匹配')
        points = checked_points(data['points_mm'])
        triangles = checked_indices(data['triangles'], len(points), 3)
        times, forces = data['time_ms'], data['front_left_N']
        elastic, quantum = data['elastic_quanta'], float(data['quantum_mm'])
        translation, rotation, center = (data[key] for key in ('translations_mm', 'rotations_rad', 'rigid_center_mm'))
        if (times.ndim != 1 or not 2 <= len(times) <= 83 or not np.isfinite(times).all() or times[0] != 0
                or np.any(np.diff(times) <= 0) or not np.isclose(times[-1], report['duration_after_first_touch_ms'])
                or forces.shape != times.shape or not np.isfinite(forces).all() or min(forces) < 0
                or elastic.shape != (len(times), len(points), 3) or elastic.dtype != np.int16 or not 0 < quantum < .1
                or translation.shape != (len(times), 3) or rotation.shape != translation.shape or center.shape != (3,)
                or not all(np.isfinite(array).all() for array in (translation, rotation, center))):
            raise ValueError('冲击时序、接触力或位移数据错误')
        peak = forces.argmax()
        reference = fine['peaks']['peak_left_front_contact_N']
        if not np.allclose([times[peak], forces[peak]], [reference['time_ms'], reference['value']], rtol=1e-5, atol=1e-7):
            raise ValueError('三维帧中的峰值接触力和报告不一致')
        ground = ground_grid(points, data['floor_normal'], float(data['floor_height_mm']))
    return DeformationPlayback(points, triangles, elastic, quantum=quantum, times=times, force=forces,
                               translations=translation, rotations=rotation, center=center, ground=ground)


def load_static(path):
    from examples.vtol_fixed_wing.one_piece_fea import Mesh, compact_surface

    with fields(path) as data:
        points = checked_points(data['points_mm'])
        tets = checked_indices(data['tets'], len(points), 4)
        displacement = np.asarray(data['displacement_mm'], dtype=np.float32)
        if displacement.shape != points.shape or not np.isfinite(displacement).all():
            raise ValueError('静载位移数据错误')
    nodes, triangles = compact_surface(Mesh(points, tets))
    return DeformationPlayback(points[nodes], triangles, displacement[nodes][None])


class FlowField:
    def walk(self, seeds, step):
        positions = seeds.copy()
        active = np.flatnonzero(np.isfinite(self.velocity_at(positions)).all(axis=1))
        paths = [positions.copy()]
        steps = min(640, math.ceil(1.35 * np.linalg.norm(self.high - self.low) / abs(step)))
        threshold = max(.015, self.range * .009)
        for _ in range(steps):
            if not active.size:
                break
            points = positions[active]
            velocity = self.velocity_at(points)
            speed = np.linalg.norm(velocity, axis=1)
            midpoint = points + (.5 * step) * velocity / np.maximum(speed[:, None], threshold)
            middle = self.velocity_at(midpoint)
            middle_speed = np.linalg.norm(middle, axis=1)
            target = points + step * middle / np.maximum(middle_speed[:, None], threshold)
            valid = (speed >= threshold) & (middle_speed >= threshold) & np.isfinite(self.velocity_at(target)).all(axis=1)
            positions.fill(np.nan)
            active = active[valid]
            positions[active] = target[valid]
            paths.append(positions.copy())
        return np.stack(paths, axis=1)

    def sample_speed(self, points, projected):
        return projected

    def streamlines(self, seeds, span, pulse_ms, *, follow_back=True):
        step = .58 * self.cell
        downstream = self.walk(seeds, step)
        upstream = self.walk(seeds, -step) if follow_back else seeds[:, None, :]
        segments = []
        for index, (before, after) in enumerate(zip(upstream, downstream, strict=True)):
            before = before[np.isfinite(before).all(axis=1)]
            after = after[np.isfinite(after).all(axis=1)]
            path = np.concatenate((before[:0:-1], after))
            if len(path) < 7:
                continue
            projected = np.linalg.norm(self.velocity_at(path), axis=1)
            length = np.linalg.norm(np.diff(path, axis=0), axis=1)
            elapsed = np.r_[0., np.cumsum(2 * length / (projected[:-1] + projected[1:]))]
            distance = np.r_[0., np.cumsum(length)]
            fade = np.minimum(distance, distance[-1] - distance) / (3.5 * self.cell)
            phase = ((index + 1) * .618033988749895) % 1.
            speed = self.sample_speed(path, projected)
            vertices = np.column_stack((self.world(path), flow_colours(speed / span),
                                         elapsed / pulse_ms + phase, np.clip(fade, 0., 1.)))
            segments.append(np.stack((vertices[:-1], vertices[1:]), axis=1).reshape(-1, 8))
        return np.concatenate(segments).astype(np.float32) if segments else np.empty((0, 8), dtype=np.float32)


class FlowSection(FlowField):
    def __init__(self, data, plane, height):
        self.plane = plane
        self.axes = tuple('xyz'.index(name) for name in plane)
        self.cross_axis, = set(range(3)) - set(self.axes)
        self.height = float(height)
        coordinates = [data[f'{axis}_mm'] for axis in plane]
        if (not np.isfinite(self.height) or not all(axis.ndim == 1 and 2 <= len(axis) <= 1024 and np.isfinite(axis).all()
                                                  and np.diff(axis).min() > 0 for axis in coordinates)
                or math.prod(map(len, coordinates)) > 131_072):
            raise ValueError('流场切片坐标错误')
        self.coordinates = coordinates
        self.low = np.array([axis[0] for axis in coordinates])
        self.high = np.array([axis[-1] for axis in coordinates])
        self.cell = min(np.diff(axis).min() for axis in coordinates)
        shape = tuple(map(len, coordinates))
        velocity, obstacles = data[f'{plane}_velocity_mean_mps'], data[f'{plane}_solid']
        if velocity.shape != (*shape, 3) or obstacles.shape != shape:
            raise ValueError('流场切片的速度与障碍网格不匹配')
        bad = obstacles.astype(bool) | ~np.isfinite(velocity).all(axis=2)
        self.velocity = np.where(bad[..., None], np.nan, velocity[..., self.axes])
        self.speed = np.where(bad, np.nan, np.linalg.norm(velocity, axis=2))
        valid = self.speed[~bad]
        if not len(valid) or not .01 <= valid.max() < 5000.:
            raise ValueError('流场切片没有可播放的流速')
        self.range = max(.01, float(np.percentile(valid, 98)))

    def velocity_at(self, positions):
        return self.sample(positions, self.velocity)

    def sample(self, positions, values):
        cell = np.stack([np.searchsorted(axis, positions[:, index], side='right') - 1
                         for index, axis in enumerate(self.coordinates)], axis=1)
        bounds = ((positions >= self.low) & (positions < self.high)).all(axis=1)
        cell = np.clip(cell, 0, np.array(values.shape[:2]) - 2)
        first, second = cell.T
        along, across = self.coordinates
        right = (positions[:, 0] - along[first]) / (along[first + 1] - along[first])
        up = (positions[:, 1] - across[second]) / (across[second + 1] - across[second])
        if values.ndim == 3:
            right, up = right[:, None], up[:, None]
        field = ((1 - right) * ((1 - up) * values[first, second] + up * values[first, second + 1])
                 + right * ((1 - up) * values[first + 1, second] + up * values[first + 1, second + 1]))
        field[~bounds] = np.nan
        return field

    def world(self, positions):
        result = np.empty((len(positions), 3), dtype=np.float32)
        result[:, self.axes] = positions
        result[:, self.cross_axis] = self.height
        return result

    def seed_points(self, hover, rotors, diameter):
        if hover:
            if self.plane != 'xz':
                return np.empty((0, 2))
            centers = rotors[np.abs(rotors[:, 1] - self.height) <= self.cell]
            offsets = np.linspace(-.44, .44, 13) * diameter
            return np.array([(station + offset, height + .22 * diameter)
                             for station, _, height in centers for offset in offsets]).reshape(-1, 2)
        if self.plane == 'yz':
            return np.empty((0, 2))
        extent = self.high - self.low
        inlet = self.low + extent * np.column_stack((np.full(21 if self.plane == 'xy' else 13, .025),
                                                     np.linspace(.10, .90, 21 if self.plane == 'xy' else 13)))
        wake = self.low + extent * np.column_stack((np.full(7, .73), np.linspace(.36, .64, 7)))
        return np.concatenate((inlet, wake))

    def sample_speed(self, points, projected):
        return self.sample(points, self.speed)

    def contours(self, span):
        nodes = np.stack(np.meshgrid(*self.coordinates, indexing='ij'), axis=-1).reshape(-1, 2)
        indices = np.arange(len(nodes)).reshape(self.speed.shape)
        quads = np.stack((indices[:-1, :-1], indices[1:, :-1], indices[1:, 1:], indices[:-1, 1:]), axis=-1)
        flat = self.speed.ravel()
        clear = np.isfinite(flat[quads]).all(axis=-1)
        ids = quads[clear][:, [0, 1, 2, 0, 2, 3]].ravel()
        edge = np.minimum(nodes[ids] - self.low, self.high - nodes[ids]).min(axis=1)
        rgba = np.column_stack((flow_colours(flat[ids] / span), .58 * np.clip(edge / (5 * self.cell), 0., 1.)))
        return np.column_stack((self.world(nodes[ids]), rgba)).astype(np.float32)


class FlowVolume(FlowField):
    def __init__(self, path):
        with fields(path) as data:
            self.coordinates = tuple(np.asarray(data[f'{axis}_mm'], dtype=float) for axis in 'xyz')
            self.origin = np.asarray(data['solid_center_origin_mm'], dtype=float)
            self.cell = float(data['solid_spacing_mm'].item())
            self.solid = data['solid']
            self.velocity = np.asarray(data['velocity_mean_mps'], dtype=np.float32)
        if (self.origin.shape != (3,) or not np.isfinite(self.origin).all() or not 0. < self.cell <= 100.
                or self.solid.ndim != 3 or self.solid.dtype != np.bool_ or self.solid.size > 4_000_000
                or not all(axis.ndim == 1 and 2 <= len(axis) <= 1024 and np.isfinite(axis).all()
                           and (np.diff(axis) > 0.).all() for axis in self.coordinates)):
            raise ValueError('三维速度网格坐标错误')
        shape = tuple(map(len, self.coordinates))
        if math.prod(shape) > 500_000 or self.velocity.shape != (*shape, 3):
            raise ValueError('三维速度与网格不匹配')
        native = [(axis - start) / self.cell for axis, start in zip(self.coordinates, self.origin, strict=True)]
        if not all(np.allclose(values, np.rint(values), rtol=0., atol=1e-5)
                   and values[0] >= -1e-5 and values[-1] <= size - 1 + 1e-5
                   for values, size in zip(native, self.solid.shape, strict=True)):
            raise ValueError('三维速度的位置与实体网格不匹配')
        sampled_solid = self.solid[np.ix_(*(np.rint(values).astype(np.intp) for values in native))]
        self.velocity[sampled_solid] = np.nan
        speed = np.linalg.norm(self.velocity[~sampled_solid], axis=1)
        if not speed.size or not np.isfinite(speed).all() or not .01 <= speed.max() < 5000.:
            raise ValueError('三维速度数据无效')
        self.range = max(.01, float(np.percentile(speed, 98)))
        self.low = np.array([axis[0] for axis in self.coordinates])
        self.high = np.array([axis[-1] for axis in self.coordinates])

    def velocity_at(self, positions):
        clear = np.isfinite(positions).all(axis=1) & ((positions >= self.low) & (positions < self.high)).all(axis=1)
        result = np.full((len(positions), 3), np.nan)
        active = np.flatnonzero(clear)
        points = positions[active]
        native = np.floor((points - self.origin) / self.cell + .5).astype(np.intp)
        fluid = ~self.solid[tuple(native.T)]
        active, points = active[fluid], points[fluid]
        if not active.size:
            return result
        indexes = tuple(np.searchsorted(axis, points[:, dim], side='right') - 1 for dim, axis in enumerate(self.coordinates))
        first, second, third = indexes
        along, across, up = ((points[:, dim:dim + 1] - axis[index, None]) / (axis[index + 1, None] - axis[index, None])
                             for dim, (axis, index) in enumerate(zip(self.coordinates, indexes, strict=True)))

        def at_span(span, level):
            return (1. - along) * self.velocity[first, span, level] + along * self.velocity[first + 1, span, level]

        lower = (1. - across) * at_span(second, third) + across * at_span(second + 1, third)
        upper = (1. - across) * at_span(second, third + 1) + across * at_span(second + 1, third + 1)
        result[active] = (1. - up) * lower + up * upper
        return result

    def world(self, positions):
        return positions

    def seed_points(self, hover, rotors, diameter):
        if hover:
            sequence = np.arange(14) + .5
            radius = .45 * diameter * np.sqrt(sequence / len(sequence))
            angle = (2. * np.pi * .381966011250105) * sequence
            offsets = np.column_stack((radius * np.cos(angle), radius * np.sin(angle),
                                       np.full(len(sequence), .23 * diameter)))
            return (rotors[:, None] + offsets).reshape(-1, 3)
        occupied = np.nonzero(self.solid)
        if occupied[0].size:
            body_low = self.origin + self.cell * np.array([axis.min() for axis in occupied])
            body_high = self.origin + self.cell * np.array([axis.max() for axis in occupied])
        else:
            body_low = self.low + .2 * (self.high - self.low)
            body_high = self.high - .2 * (self.high - self.low)
        low = np.maximum(self.low + self.cell, body_low - [0., 15., 15.])
        high = np.minimum(self.high - self.cell, body_high + [0., 15., 18.])
        across, up = np.meshgrid(np.arange(13), np.arange(6), indexing='ij')
        patch = np.column_stack((across.ravel(), up.ravel()))
        spread = np.random.default_rng(288).uniform(.14, .86, (len(patch), 3))
        cross = low[1:] + ((patch + spread[:, 1:]) / [13, 6]) * (high[1:] - low[1:])
        inlet = np.maximum(self.low[0] + self.cell, body_low[0] - (33. + 18. * spread[:, 0]))
        return np.column_stack((inlet, cross))


def flow_colours(values):
    stops = [stop for stop, _ in FLOW_STOPS]
    return np.column_stack([np.interp(values, stops, channel) for channel in FLOW_RGB.T])


class FlowPlayback:
    def __init__(self, path, planes, *, volume_path=None, hover=False, rotor_centers=(), diameter_mm=48.):
        with fields(path) as data:
            sections = {plane: FlowSection(data, plane, height) for plane, height in planes
                        if f'{plane}_velocity_mean_mps' in data and f'{plane}_solid' in data}
        if not sections:
            raise ValueError('报告里找不到可显示的速度切片')
        self.kind, self.unit = 'flow', 'm/s'
        self.title = '四桨悬停 · 下洗流场' if hover else '巡航 CFD · 外部流场'
        self.rotors = np.asarray(rotor_centers, dtype=float).reshape(-1, 3)
        volume = FlowVolume(volume_path) if volume_path is not None else None
        ranges = [section.range for section in sections.values()]
        if volume is not None:
            ranges.append(volume.range)
        typical = 1.12 * max(ranges)
        increment = 5. if typical >= 10. else 1. if typical >= 1. else .1
        self.range = math.ceil(typical / increment) * increment
        self.ticks = [f'{value:g}' for value in np.linspace(0., self.range, 5)]
        self.palette = [colour for _, colour in FLOW_STOPS]
        self.default_scale, self.peak = 1., 0.
        self.overlay = False
        labels = {'xz': '左侧桨盘', 'xy': '桨下水平面'} if hover else {'xy': '水平切片', 'xz': '纵向切片', 'yz': '尾流截面'}
        self.layers = {}
        for name, label in labels.items():
            if (section := sections.get(name)) is not None:
                seeds = section.seed_points(hover, self.rotors, diameter_mm)
                lines = section.streamlines(seeds, self.range, 155. / self.range)
                self.layers[name] = (label, lines, section.contours(self.range))
        if volume is not None:
            seeds = volume.seed_points(hover, self.rotors, diameter_mm)
            lines = volume.streamlines(seeds, self.range, (112. if hover else 155.) / self.range, follow_back=False)
            if lines.size:
                self.layers = {'volume': ('三维气流', lines, None), **self.layers}
        if not self.layers:
            raise ValueError('报告里没有当前工况的速度切片')
        self.selection = next(iter(self.layers))
        self.views = [{'key': name, 'label': layer[0]} for name, layer in self.layers.items()]
        self.angles = {'volume': 'iso', 'xz': 'front', 'xy': 'bottom' if hover else 'top', 'yz': 'right'}

    @property
    def has_streamlines(self):
        return self.layers[self.selection][1].size > 0

    @property
    def can_overlay(self):
        return self.has_streamlines and self.layers[self.selection][2] is not None

    @property
    def detail(self):
        if self.selection == 'volume':
            return '三维平均流场 · 非瞬态'
        return '切片平均流场 · 非瞬态' if self.has_streamlines else '平均速度截面'

    def frame(self, progress, scale):
        label, lines, contour = self.layers[self.selection]
        active_contour = contour if self.overlay or not self.has_streamlines else None
        return {'streamlines': lines, 'flow_phase': 4. * progress, 'contour': active_contour}, label
