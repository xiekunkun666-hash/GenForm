"""OpenCL backend for the GenForm cruise LBM comparison; NumPy + Windows OpenCL ICD."""

from __future__ import annotations

import argparse
import ctypes as ct
import hashlib
import math
import time
from pathlib import Path

import numpy as np

from cruise_lbm import AREA_M2, BOUNDS_MM, CG_MM, MAC_M, SPAN_M, aero_axes, grid_spec, rasterize, save_json, units

SOURCE = Path(__file__).with_suffix('.cl')
INT = ct.c_int32
UINT = ct.c_uint32
ULONG = ct.c_uint64
SIZE = ct.c_size_t
PTR = ct.c_void_p
FLOAT = ct.c_float
SAMPLE_PAIR_STEPS = 2
DIRECTIONS = np.array([(0,0,0),(1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1),
                       (1,1,0),(-1,-1,0),(1,-1,0),(-1,1,0),(1,0,1),(-1,0,-1),(1,0,-1),(-1,0,1),
                       (0,1,1),(0,-1,-1),(0,1,-1),(0,-1,1)], dtype=np.int32)


class OpenCL:
    def __init__(self, extra_source=b''):
        library = ct.WinDLL('OpenCL.dll')
        signatures = {
            'GetPlatformIDs': (INT, UINT, PTR, PTR), 'GetDeviceIDs': (INT, PTR, ULONG, UINT, PTR, PTR),
            'GetDeviceInfo': (INT, PTR, UINT, SIZE, PTR, PTR), 'CreateContext': (PTR, PTR, UINT, PTR, PTR, PTR, PTR),
            'CreateCommandQueue': (PTR, PTR, PTR, ULONG, PTR), 'CreateProgramWithSource': (PTR, PTR, UINT, PTR, PTR, PTR),
            'BuildProgram': (INT, PTR, UINT, PTR, ct.c_char_p, PTR, PTR), 'GetProgramBuildInfo': (INT, PTR, PTR, UINT, SIZE, PTR, PTR),
            'CreateKernel': (PTR, PTR, ct.c_char_p, PTR), 'CreateBuffer': (PTR, PTR, ULONG, SIZE, PTR, PTR),
            'SetKernelArg': (INT, PTR, UINT, SIZE, PTR), 'EnqueueNDRangeKernel': (INT, PTR, PTR, UINT, PTR, PTR, PTR, UINT, PTR, PTR),
            'EnqueueReadBuffer': (INT, PTR, PTR, UINT, SIZE, SIZE, PTR, UINT, PTR, PTR), 'Finish': (INT, PTR),
            'ReleaseMemObject': (INT, PTR), 'ReleaseKernel': (INT, PTR), 'ReleaseProgram': (INT, PTR),
            'ReleaseCommandQueue': (INT, PTR), 'ReleaseContext': (INT, PTR),
        }
        self.api, self.handles = {}, []
        for name, (result, *parameters) in signatures.items():
            fn = getattr(library, 'cl' + name)
            fn.restype, fn.argtypes = result, parameters
            self.api[name] = fn
        platform = PTR()
        self.check('GetPlatformIDs', 1, ct.byref(platform), None)
        device = PTR()
        self.check('GetDeviceIDs', platform, 4, 1, ct.byref(device), None)
        text = ct.create_string_buffer(256)
        self.check('GetDeviceInfo', device, 0x102B, len(text), text, None)
        self.name = text.value.decode('utf-8', 'replace')
        self.context = self.create('Context', None, 1, ct.byref(device), None, None)
        self.queue = self.create('CommandQueue', self.context, device, 0)
        source = (ct.c_char_p * 1)(SOURCE.read_bytes() + b'\n' + extra_source)
        self.program = self.create('ProgramWithSource', self.context, 1, source, None, release='Program')
        error = self.api['BuildProgram'](self.program, 1, ct.byref(device), b'-cl-std=CL1.2 -cl-mad-enable', None, None)
        if error:
            log = ct.create_string_buffer(32_768)
            self.api['GetProgramBuildInfo'](self.program, device, 0x1183, len(log), log, None)
            raise RuntimeError(f'OpenCL compiler error {error}: {log.value.decode(errors="replace")}')

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.api['Finish'](self.queue)
        for resource, handle in reversed(self.handles):
            self.api['Release' + resource](handle)

    def check(self, name, *args):
        code = self.api[name](*args)
        if code:
            raise RuntimeError(f'OpenCL {name}: {code}')

    def create(self, name, *args, release=None):
        status = INT()
        handle = self.api['Create' + name](*args, ct.byref(status))
        if status.value or not handle:
            raise RuntimeError(f'OpenCL Create{name}: {status.value}')
        pointer = PTR(handle)
        self.handles.append((release or name, pointer))
        return pointer

    def buffer(self, original):
        if isinstance(original, int):
            return self.create('Buffer', self.context, 1, original, None, release='MemObject')
        array = np.ascontiguousarray(original)
        return self.create('Buffer', self.context, 1 | 32, array.nbytes, array.ctypes.data, release='MemObject')

    def kernel(self, name):
        return self.create('Kernel', self.program, name.encode())

    def launch(self, kernel, count, *arguments):
        for index, argument in enumerate(arguments):
            self.check('SetKernelArg', kernel, index, ct.sizeof(argument), ct.byref(argument))
        size = SIZE(((count + 127)//128)*128)
        self.check('EnqueueNDRangeKernel', self.queue, kernel, 1, None, ct.byref(size), None, 0, None, None)

    def read(self, buffer, array):
        self.check('EnqueueReadBuffer', self.queue, buffer, 1, 0, array.nbytes, array.ctypes.data, 0, None, None)
        return array


def prepare_walls(solid, subcell_links=None):
    nx, ny, nz = solid.shape
    mask = np.zeros(solid.shape, dtype=np.uint32)
    neighbors = []
    for index, direction in enumerate(DIRECTIONS[1:], 1):
        wall = np.roll(solid, tuple(direction), axis=(0,1,2)) & ~solid
        mask[wall] |= np.uint32(1 << index)
        fluid = np.flatnonzero(wall.ravel())
        reflected = index + (1 if index % 2 else -1)
        neighbors.append(np.column_stack((fluid, np.full(len(fluid), reflected))).astype(np.int32))
    deltas = DIRECTIONS @ np.array([ny*nz,nz,1], dtype=np.int32)
    if subcell_links is not None and len(subcell_links):
        cells, outgoing = subcell_links.T
        incoming = outgoing + (2 * (outgoing & 1) - 1)
        far_cells = cells + deltas[outgoing]
        tags = mask.ravel()
        np.bitwise_or.at(tags, cells, np.uint32(1) << incoming.astype(np.uint32))
        np.bitwise_or.at(tags, far_cells, np.uint32(1) << outgoing.astype(np.uint32))
        neighbors.extend((subcell_links, np.column_stack((far_cells, incoming))))
    mask[solid] = 0xffffffff
    mask[:, [0,-1], :] = 0x40000000
    mask[:, :, [0,-1]] = 0x40000000
    mask[0] = 0x40000000
    mask[-1] = 0x80000000
    return mask, np.concatenate(neighbors), deltas


def pair_is_due(window_step, stride):
    offset = window_step - SAMPLE_PAIR_STEPS
    return offset >= 0 and offset % stride == 0


class MeanFlowVolume:
    max_points = 500_000
    filename = 'velocity_volume.npz'

    def __init__(self, gpu, solid, axes):
        stride = 1
        while math.prod((size + stride - 1) // stride for size in solid.shape) > self.max_points:
            stride += 1
        indices = tuple(np.arange(0, size, stride) for size in solid.shape)
        selection = np.ix_(*indices)
        cells = np.ravel_multi_index(selection, solid.shape).ravel().astype(np.int32)
        self.solid = solid
        self.obstacles = solid[selection]
        self.centers = tuple(axis[values] for axis, values in zip(axes, indices, strict=True))
        self.origin = np.array([axis[0] for axis in axes])
        self.spacing = float(axes[0][1] - axes[0][0])
        self.sums = np.zeros((len(cells), 4), dtype=np.float32)
        self.sums_buffer, self.points = gpu.buffer(self.sums), gpu.buffer(cells)
        self.samples = 0

    def collect(self, gpu, kernel, front, back, mask, *extra):
        gpu.launch(kernel, len(self.sums), front, back, self.points, mask, *extra, self.sums_buffer,
                   INT(self.solid.size), INT(len(self.sums)))
        self.samples += 1

    def save(self, gpu, output, units_mps):
        gpu.read(self.sums_buffer, self.sums)
        velocity = self.sums[:, :3].reshape((*self.obstacles.shape, 3)) * np.float32(units_mps / self.samples)
        if not np.isfinite(velocity).all():
            raise RuntimeError('Nonfinite mean velocity in the flow volume.')
        velocity[self.obstacles] = np.nan
        coordinates = dict(zip(('x_mm', 'y_mm', 'z_mm'), self.centers, strict=True))
        np.savez_compressed(output / self.filename, **coordinates, velocity_mean_mps=velocity, solid=self.solid,
                            solid_center_origin_mm=self.origin, solid_spacing_mm=self.spacing)
        return self.filename


def march(gpu, solid, origin, dx_mm, alpha, speed, warmup_s, average_s, output, sound_speed=.10,
          sample_stride=8, report_every=256, mu=1.81e-5, rho=1.225, smag=.16, *,
          moment_reference_xyz_mm=None, slice_xyz_mm=(186, 30, 4.5), subcell_links=None, record_volume=False):
    """With a custom moment reference, report dimensional loads instead of legacy coefficients."""
    reference = np.asarray(CG_MM if moment_reference_xyz_mm is None else moment_reference_xyz_mm, dtype=float)
    cuts = np.asarray(slice_xyz_mm, dtype=float)
    if any(point.shape != (3,) or not np.isfinite(point).all() for point in (reference, cuts)):
        raise ValueError('Moment reference and slice positions must be finite XYZ triples in mm.')
    count = solid.size
    shape = solid.shape
    dx = dx_mm/1000
    stream, up = aero_axes(math.radians(alpha))
    dt, force_scale, moment_scale = units(dx, speed, sound_speed, rho)
    tau = .5 + 3*(mu/rho)*dt/dx**2
    warmup, average = math.ceil(warmup_s/dt), math.ceil(average_s/dt)
    total = warmup+average
    nx, ny, nz = shape
    centers = [origin[axis]+(np.arange(size)+.5)*dx_mm for axis,size in enumerate(shape)]
    cut = [int(np.argmin(abs(coords-where))) for coords,where in zip(centers,cuts)]
    positions = np.arange(count, dtype=np.int32).reshape(shape)
    planes = [positions[:,:,cut[2]], positions[:,cut[1],:], positions[cut[0],:,:]]
    point_indices = np.concatenate([plane.ravel() for plane in planes])
    mask, links, delta = prepare_walls(solid, subcell_links)
    nodes = np.array(np.unravel_index(links[:,0], shape)).T
    levers = nodes + .5 + .5*DIRECTIONS[links[:,1]] - (reference-origin)/dx_mm
    front, back = gpu.buffer(count*19*4), gpu.buffer(count*19*4)
    mask_buffer, delta_buffer = gpu.buffer(mask), gpu.buffer(delta)
    links_buffer = gpu.buffer(links if len(links) else np.zeros((1,2),dtype=np.int32))
    force = np.zeros((max(1,len(links)),4),dtype=np.float32)
    force_buffer = gpu.buffer(force.nbytes)
    errors = np.zeros(1, dtype=np.int32)
    guard_buffer = gpu.buffer(errors)
    average_velocity = np.zeros((len(point_indices),4),dtype=np.float32)
    velocity_buffer, positions_buffer = gpu.buffer(average_velocity), gpu.buffer(point_indices)
    volume = MeanFlowVolume(gpu, solid, centers) if record_volume and output is not None and subcell_links is None else None
    checks = np.zeros(((count+255)//256,4),dtype=np.float32)
    checks_buffer = gpu.buffer(checks.nbytes)
    initialize, advance, link_forces, sample, diagnostics = [gpu.kernel(name) for name in
        ('initialize','advance','link_forces','sample','diagnostics')]
    ux, uz = (FLOAT(part*sound_speed) for part in stream[[0,2]])
    controls = INT(nx),INT(ny),INT(nz),ux,uz,FLOAT(tau),FLOAT(18*smag*smag),guard_buffer
    gpu.launch(initialize,count,front,INT(count),ux,uz)
    rows, checkpoints, sampled = [], [], 0
    start = time.perf_counter()
    for step in range(1,total+1):
        gpu.launch(advance,count,front,back,mask_buffer,delta_buffer,*controls)
        front, back = back, front
        if pair_is_due(step - warmup, sample_stride):
            if len(links):
                gpu.launch(link_forces,len(links),front,back,links_buffer,force_buffer,INT(count),INT(len(links)))
                impulses = gpu.read(force_buffer,force)[:len(links),:3]
                net = impulses.sum(axis=0,dtype=np.float64)*force_scale
                moment = np.cross(levers,impulses).sum(axis=0)*moment_scale
            else:
                net, moment = np.zeros(3), np.zeros(3)
            gpu.launch(sample,len(point_indices),front,back,positions_buffer,mask_buffer,velocity_buffer,INT(count),INT(len(point_indices)))
            if volume is not None:
                volume.collect(gpu, sample, front, back, mask_buffer)
            rows.append([step,(step-.5)*dt,*net,*moment,net@stream,net@up,moment[1]])
            sampled += 1
        if step in (1,warmup,total) or step%report_every == 0:
            gpu.launch(diagnostics,len(checks),front,mask_buffer,checks_buffer,INT(count))
            gpu.read(checks_buffer,checks)
            elapsed = time.perf_counter()-start
            low, high, mach = checks[:,0].min(), checks[:,1].max(), math.sqrt(3*checks[:,2].max())
            checkpoints.append([step,low,high,mach,elapsed])
            print(f'{step}/{total} rho {low:.5f}..{high:.5f} max Ma {mach:.3f} {step*count/elapsed/1e6:.1f} MLUPS',flush=True)
            if gpu.read(guard_buffer,errors)[0] or not (.65 < low <= high < 1.35 and mach < .35*math.sqrt(3)):
                raise RuntimeError(f'LBM stability guard at step {step}')
    if sampled < 4:
        raise RuntimeError('Need at least four history samples')
    rows = np.asarray(rows)
    gpu.read(velocity_buffer,average_velocity)
    average_velocity /= sampled
    results = {}
    for name,column in zip(('drag_N','lift_N','nose_up_Nm'),(8,9,10)):
        values = rows[:,column]
        first, last = np.array_split(values,2)
        results[name] = {'mean':float(values.mean()),'rms_about_mean':float(values.std()),
                         'first_half_mean':float(first.mean()),'second_half_mean':float(last.mean())}
    stats = {'status':'completed','method':'D3Q19 regularized lattice Boltzmann, Smagorinsky subgrid viscosity; volumetric Cartesian flow',
             'device':gpu.name,'shape_xyz':shape,'dx_mm':dx_mm,'origin_xyz_mm':origin.tolist(),'solid_cells':int(solid.sum()),
             'solid_sha256':hashlib.sha256(solid).hexdigest(),
             'mu_Pa_s':mu,'rho_kg_m3':rho,'speed_m_s':speed,'alpha_deg':alpha,'Cs':smag,'tau0':tau,'lattice_speed':sound_speed,
             'warmup_s':warmup*dt,'average_s':average*dt,
             'dt_s':dt,'warmup_steps':warmup,'average_steps':average,'sample_stride':sample_stride,'samples':sampled,
             'sample_width_steps':SAMPLE_PAIR_STEPS,
             'maximum_diagnostic_mach':float(max(row[3] for row in checkpoints)), 'loads':results,
             'sampled_slice_xyz_mm':[float(coord[index]) for coord,index in zip(centers,cut)],'wall_seconds':time.perf_counter()-start,
             'boundary':'equilibrium farfield sides and inlet, previous-step zero-gradient outlet, stationary halfway bounce-back solids',
             'constraints':'Under-resolved Cartesian body and boundary layers, fixed geometry only; no rotating propellers, transition or full-aircraft trim claim.'}
    if moment_reference_xyz_mm is None:
        q_area = .5*rho*speed**2*AREA_M2
        for name,source,scale in [('CD','drag_N',q_area),('CL','lift_N',q_area),('Cm_cg','nose_up_Nm',q_area*MAC_M)]:
            results[name] = {key:value/scale for key,value in results[source].items()}
        stats.update(reference_cg_xyz_mm=CG_MM, span_m=SPAN_M, MAC_m=MAC_M, area_m2=AREA_M2,
                     molecular_Re_MAC=rho*speed*MAC_M/mu)
    else:
        stats['moment_reference_xyz_mm'] = reference.tolist()
    if output is not None:
        data = {'x_mm':centers[0], 'y_mm':centers[1], 'z_mm':centers[2]}
        cursor = 0
        for name, plane in zip(('xy','xz','yz'), planes):
            local = average_velocity[cursor:cursor+plane.size].reshape((*plane.shape,4))
            cursor += plane.size
            obstacle = solid.ravel()[plane]
            mean = (local[...,:3]*dx/dt).astype(np.float32)
            rms = np.sqrt(np.maximum(0,local[...,3]-(local[...,:3]**2).sum(axis=-1)))*dx/dt
            mean[obstacle],rms[obstacle] = np.nan,np.nan
            data.update({name+'_velocity_mean_mps':mean,name+'_solid':obstacle,name+'_velocity_rms_mps':rms})
        output.mkdir(parents=True)
        np.savez_compressed(output/'slices.npz',**data)
        if volume is not None:
            stats['velocity_volume'] = volume.save(gpu, output, dx / dt)
        np.savetxt(output/'history.csv',rows,delimiter=',',fmt='%.9g',comments='',
                   header='step,time_s,Fx_N,Fy_N,Fz_N,Mx_Nm,My_Nm,Mz_Nm,drag_N,lift_N,nose_up_Nm')
        np.savetxt(output/'diagnostics.csv',checkpoints,delimiter=',',fmt='%.9g',comments='',
                   header='step,rho_min_lb,rho_max_lb,max_mach,wall_s')
    return stats, average_velocity


def self_test():
    from cfd_walls import surface_walls
    from cruise_lbm import box_mesh

    with OpenCL() as gpu:
        previous = np.zeros(19, dtype=np.float32)
        previous[[1, 2]] = [.06, -.04]
        current = previous.copy()
        current[[1, 2]] = previous[[2, 1]]
        before, after = gpu.buffer(previous), gpu.buffer(current)
        links = gpu.buffer(np.array([[0, 1]], dtype=np.int32))
        points = gpu.buffer(np.zeros(1, dtype=np.int32))
        mask = gpu.buffer(np.zeros(1, dtype=np.uint32))
        result = np.zeros(4, dtype=np.float32)
        force, sums = gpu.buffer(result.nbytes), gpu.buffer(result)
        gpu.launch(gpu.kernel('link_forces'), 1, after, before, links, force, INT(1), INT(1))
        np.testing.assert_allclose(gpu.read(force, result), [.02, 0., 0., 0.], atol=1e-7)
        gpu.launch(gpu.kernel('sample'), 1, after, before, points, mask, sums, INT(1), INT(1))
        np.testing.assert_allclose(gpu.read(sums, result), [0., 0., 0., (.10 / 1.02) ** 2], atol=1e-7)
        print('PASS adjacent-step force, mean velocity and mean square', flush=True)

    origin = np.array([0.,0.,0.])
    obstacle = np.zeros((60,24,24),dtype=bool)
    for has_wall in (False,True):
        if has_wall:
            axes = np.indices(obstacle.shape)
            obstacle = ((axes[0]-20)**2+(axes[1]-11.5)**2+(axes[2]-11.5)**2) <= 16
        with OpenCL() as gpu:
            stats, samples = march(gpu,obstacle,origin,3,0,14,.006,.004,None)
        if has_wall:
            assert stats['loads']['drag_N']['mean'] > 0 and abs(stats['loads']['lift_N']['mean']) < 1e-5, stats
        else:
            assert np.max(abs(samples[:,:3]-[.10,0,0])) < 2e-6, samples
        print(gpu.name,has_wall,stats['loads']['drag_N'],flush=True)

    origin, spacing, shape = np.array([-72., -33., -30.]), 3., (48, 22, 20)
    vertices, faces = box_mesh((-18., -15., -.15), (18., 15., .15))
    solid, subcell, _ = surface_walls(vertices, faces, np.zeros(len(faces), dtype=int), origin, spacing, shape)
    assert not solid.any() and len(subcell), 'Test plate must be thinner than and between cell centers'
    loads = []
    for angle in (9., -9.):
        with OpenCL() as gpu:
            empty, samples = march(gpu, solid, origin, spacing, angle, 14., .007, .004, None)
        expected = .10 * aero_axes(math.radians(angle))[0]
        assert np.max(abs(samples[:, :3] - expected)) < 5e-6, empty
        with OpenCL() as gpu:
            plate, _ = march(gpu, solid, origin, spacing, angle, 14., .007, .004, None,
                             moment_reference_xyz_mm=(-12., 0., 0.), subcell_links=subcell)
        loads.append([plate['loads'][name]['mean'] for name in ('drag_N', 'lift_N', 'nose_up_Nm')])
    positive, negative = np.asarray(loads)
    assert positive[0] > 0 and positive[1] > 0 and negative[1] < 0, loads
    np.testing.assert_allclose(positive, negative * [1, -1, -1], rtol=.02, atol=5e-5)
    print(f'PASS uniform flow and mirrored thin plate at ±9°: lift {positive[1]:+.6f}/{negative[1]:+.6f} N', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--geometry',type=Path)
    source.add_argument('--self-test',action='store_true')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--dx-mm',type=float,default=3.)
    parser.add_argument('--bounds-mm',type=float,nargs=6,default=BOUNDS_MM)
    parser.add_argument('--alpha',type=float,default=5.36)
    parser.add_argument('--warmup-s',type=float,default=.055)
    parser.add_argument('--average-s',type=float,default=.040)
    parser.add_argument('--lattice-speed',type=float,default=.10)
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    if not args.output or args.output.exists():
        parser.error('--output must be a new directory')
    if not 0.025 <= args.lattice_speed <= .12 or not .0 < args.warmup_s <= .2 or not .0 < args.average_s <= .2:
        parser.error('Use lattice speed 0.025–0.12 and warmup / average durations 0–0.2 seconds')
    origin, shape = grid_spec(args.bounds_mm,args.dx_mm)
    with np.load(args.geometry,allow_pickle=False) as geometry:
        solid, parts = rasterize(geometry['vertices_mm'],geometry['faces'],geometry['face_part'],geometry['labels'],
                                origin,args.dx_mm,shape,'retain')
    print(f'{shape}, {solid.sum()} occupied cells, alpha={args.alpha:g} deg',flush=True)
    with OpenCL() as gpu:
        stats,_ = march(gpu,solid,origin,args.dx_mm,args.alpha,14.,args.warmup_s,args.average_s,args.output,
                        sound_speed=args.lattice_speed)
    stats.update(parts=parts,geometry_sha256=hashlib.sha256(args.geometry.read_bytes()).hexdigest(),
                 engine_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest())
    save_json(args.output/'summary.json',stats)
    print({name:row['mean'] for name,row in stats['loads'].items()},flush=True)


if __name__ == '__main__':
    main()
