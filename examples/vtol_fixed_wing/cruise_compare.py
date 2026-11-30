"""Summarize paired cruise CFD runs and plot the downstream velocity slices."""

import hashlib
import json
import os
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'models' / 'vtol_fixed_wing' / 'cruise_cfd'
METRICS = ('drag_N', 'lift_N', 'nose_up_Nm')


def load_case(tag, case):
    directory = OUT / f'grid_{tag}_{case}'
    data = json.loads((directory / 'summary.json').read_text(encoding='utf-8'))
    geometry = OUT / 'geometry' / f'{case}.npz'
    if data['status'] != 'completed' or data['geometry_sha256'] != hashlib.sha256(geometry.read_bytes()).hexdigest():
        raise ValueError(f'{directory.name}: incomplete simulation or changed input')
    with np.load(directory / 'slices.npz', allow_pickle=False) as results:
        wake = {key: results[key] for key in ('y_mm', 'z_mm', 'yz_solid', 'yz_velocity_mean_mps')}
    return data, wake


def compare(tag):
    baseline, baseline_wake = load_case(tag, 'baseline')
    candidate, candidate_wake = load_case(tag, 'faired')
    paired = ('dx_mm', 'shape_xyz', 'origin_xyz_mm', 'alpha_deg', 'speed_m_s', 'rho_kg_m3', 'mu_Pa_s',
              'reference_cg_xyz_mm', 'lattice_speed', 'Cs', 'warmup_steps', 'average_steps', 'sample_stride',
              'geometry_sha256', 'engine_sha256', 'sampled_slice_xyz_mm')
    for key in paired:
        if (baseline[key] != candidate[key]) != (key == 'geometry_sha256'):
            raise ValueError(f'{tag}: unexpected matched or differing setting: {key}')
    differences = {}
    for metric in METRICS:
        first, second = baseline['loads'][metric], candidate['loads'][metric]
        differences[metric] = {'baseline': first, 'candidate': second, 'delta': second['mean'] - first['mean'],
                               'baseline_half_window_change': first['second_half_mean'] - first['first_half_mean'],
                               'candidate_half_window_change': second['second_half_mean'] - second['first_half_mean'],
                               'delta_first_half': second['first_half_mean'] - first['first_half_mean'],
                               'delta_second_half': second['second_half_mean'] - first['second_half_mean']}
    drag = differences['drag_N']
    result = {'dx_mm': baseline['dx_mm'], 'shape_xyz': baseline['shape_xyz'], 'wake_x_mm': baseline['sampled_slice_xyz_mm'][0],
              'speed_m_s': baseline['speed_m_s'], 'alpha_deg': baseline['alpha_deg'],
              'drag_reduction_fraction': -drag['delta'] / drag['baseline']['mean'], 'loads': differences,
              'sources': {case: f'grid_{tag}_{case}/summary.json' for case in ('baseline', 'faired')}}
    return result, (baseline_wake, candidate_wake)


def font(size):
    path = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts' / 'segoeui.ttf'
    return ImageFont.truetype(str(path), size) if path.is_file() else ImageFont.load_default(size=size)


def flow_colors(values):
    anchors = np.array([(26, 40, 91), (33, 104, 172), (110, 199, 215), (247, 250, 246),
                        (252, 190, 114), (204, 82, 51), (124, 38, 52)])
    positions = np.array([0.25, 0.50, 0.72, 1.0, 1.12, 1.25, 1.40])
    return np.uint8(np.stack([np.interp(values, positions, anchors[:, channel]) for channel in range(3)], axis=-1))


def draw_wake(rows):
    sheet = Image.new('RGB', (1180, 985), '#f2f6fa')
    draw = ImageDraw.Draw(sheet)
    ink, mild = '#17324d', '#4d6479'
    draw.text((42, 26), '290 mm micro VTOL  |  Cruise wake comparison', fill=ink, font=font(37))
    draw.text((43, 80), '14 m/s  •  5.36°  •  Stationary airframe  •  Same velocity scale throughout', fill=mild, font=font(21))
    draw.text((92, 125), 'Original exposed frame', fill=ink, font=font(24))
    draw.text((674, 125), 'Rounded and narrowed bridges', fill=ink, font=font(24))
    for row_index, (data, planes) in enumerate(rows):
        for column, plane in enumerate(planes):
            left, top = 82 + column * 579, 193 + row_index * 328
            width, height = 459, 229
            lateral, vertical = plane['y_mm'], plane['z_mm']
            trimmed_y = np.abs(lateral) <= 171
            trimmed_z = (vertical >= -65) & (vertical <= 70)
            alpha = np.deg2rad(data['alpha_deg'])
            velocity = plane['yz_velocity_mean_mps'][..., 0] * np.cos(alpha) + plane['yz_velocity_mean_mps'][..., 2] * np.sin(alpha)
            field = velocity[np.ix_(trimmed_y, trimmed_z)].T[::-1] / data['speed_m_s']
            palette = flow_colors(np.nan_to_num(field, nan=0))
            palette[~np.isfinite(field)] = (30, 35, 40)
            tile = Image.fromarray(palette).resize((width, height), Image.Resampling.NEAREST)
            sheet.paste(tile, (left, top))
            draw.rectangle((left, top, left+width, top+height), outline='#536979')
            side = 'baseline' if column == 0 else 'candidate'
            drag = data['loads']['drag_N'][side]['mean']
            draw.text((left, top-31), f'{data["dx_mm"]:g} mm grid  |  x = {data["wake_x_mm"]:g} mm  |  Drag mean {drag:.3f} N',
                      fill=mild, font=font(17))
            for value in (-150, -75, 0, 75, 150):
                mark = left+round((value-lateral[trimmed_y][0])/(lateral[trimmed_y][-1]-lateral[trimmed_y][0])*width)
                draw.line((mark,top+height,mark,top+height+6), fill=mild)
                draw.text((mark,top+height+9),str(value),anchor='mt',fill=mild,font=font(14))
            for value in (-50, 0, 50):
                mark = top+round((vertical[trimmed_z][-1]-value)/(vertical[trimmed_z][-1]-vertical[trimmed_z][0])*height)
                draw.text((left-8,mark),str(value),anchor='rm',fill=mild,font=font(14))
            draw.text((left+width//2,top+height+35),'Spanwise Y (mm)',anchor='mt',fill=mild,font=font(15))
            draw.text((left-15, top-3), 'Z', anchor='rm', fill=mild, font=font(14))
    legend_start, legend_top, legend_width = 385, 844, 435
    values = np.linspace(.25, 1.4, legend_width, dtype=float)
    sheet.paste(Image.fromarray(np.tile(flow_colors(values)[None, :, :], (22, 1, 1))), (legend_start, legend_top))
    draw.text((360, legend_top+10), 'u / U∞', anchor='rm', fill=ink, font=font(22))
    for value in (.25,.5,.75,1,1.25,1.4):
        mark = legend_start+round((value-.25)/1.15*legend_width)
        draw.text((mark,legend_top+28),f'{value:g}',anchor='mt',fill=mild,font=font(16))
    draw.text((43, 920), 'Blue = slower than incoming air. Visible patterns are grid-sensitive; compare the two rows.', fill=ink, font=font(20))
    sheet.save(OUT / 'wake_comparison.png', optimize=True)


def main():
    rows = [compare(tag) for tag in ('3mm', '24mm')]
    data = [result for result, _ in rows]
    draw_wake(rows)
    report = {'runs': data, 'drag_delta_same_sign': bool(all(row['loads']['drag_N']['delta'] < 0 for row in data)),
              'lift_delta_same_sign': len({np.sign(row['loads']['lift_N']['delta']) for row in data}) == 1,
              'maximum_discretization_test_scope': 'two run grids only, same domain, no validated grid-independent force prediction',
              'decision': 'Candidate for refinement only. Do not infer a final drag reduction, level-flight lift or trim.'}
    (OUT / 'comparison.json').write_text(json.dumps(report, indent=2, allow_nan=False)+'\n', encoding='utf-8')


if __name__ == '__main__':
    main()
