"""Check whether a new filter convolution is a linear combo of archived ones.

For each batch in a handover table (JSON), we know the original wavelength
axis, the sampling nodes of every archived ("old") filter and of the new
filter, and the original convolution recipe (trapezoid, optional photon
weighting, interpolation allowed).  Every convolution is a linear functional
of the spectrum values on the axis, so the new result can be rebuilt from the
old results for *every* allowed spectrum iff the new functional vector lies in
the span of the old functional vectors.

The functionals are extracted analytically from the quadrature grid that
``speclite.filters.FilterConvolution`` builds (no spectrum is ever evaluated
to get them, which matters for long axes).  Only a few short verification
spectra are passed through the original convolution entry point
(``FilterConvolution.__call__``) to confirm the algebra.

Verdicts per batch:
  * feasible   -> report the coefficient (and its unit) of each old output;
  * infeasible -> report a pair of spectra that the old outputs cannot tell
                  apart but the new convolution can.

Usage:
    python filter_recipe.py handover.json
"""

import argparse
import json
import sys

import numpy as np

from speclite.filters import FilterResponse, FilterConvolution

try:
    import astropy.units as u
except ImportError:  # pragma: no cover
    u = None


def build_convolution(filter_spec, axis, conv_spec, spectrum_unit):
    """Build the original convolution operator for one filter."""
    nodes = np.asarray(filter_spec['nodes'], dtype=float)
    band = ''.join(ch if ch.isalnum() or ch == '_' else '_'
                   for ch in filter_spec['name'])
    response = FilterResponse(
        wavelength=nodes[:, 0], response=nodes[:, 1],
        meta=dict(group_name='archive', band_name=band))
    if conv_spec.get('method', 'trapz') != 'trapz':
        raise ValueError(
            'Only trapezoid integration is supported by this checker.')
    return FilterConvolution(
        response, axis,
        photon_weighted=bool(conv_spec.get('photon_weighted', False)),
        interpolate=bool(conv_spec.get('interpolate', True)),
        units=spectrum_unit)


def trapz_functional(conv, num_axis):
    """Row vector a such that a @ spectrum == conv(spectrum, method='trapz').

    Reconstructed from the quadrature grid stored inside the convolution
    object; no spectrum is evaluated here.
    """
    quad = conv.quad_wavelength
    m = len(quad)
    weight = np.empty(m)
    weight[0] = 0.5 * (quad[1] - quad[0])
    weight[-1] = 0.5 * (quad[-1] - quad[-2])
    if m > 2:
        weight[1:-1] = 0.5 * (quad[2:] - quad[:-2])

    response_grid = conv._response_grid
    if conv.interpolate_wavelength is not None:
        response_cat = np.concatenate(
            [response_grid, conv.interpolate_response])
        response_quad = response_cat[conv.interpolate_sort_order]
    else:
        response_quad = response_grid

    coeff = weight * response_quad
    if conv.quad_weight is not None:
        coeff = coeff * conv.quad_weight

    # Undo the sort so coefficients align with
    # [trimmed axis nodes ..., interpolated nodes ...].
    if conv.interpolate_wavelength is not None:
        coeff_cat = np.empty(m)
        coeff_cat[conv.interpolate_sort_order] = coeff
        coeff_grid = coeff_cat[:len(response_grid)]
        coeff_interp = coeff_cat[len(response_grid):]
    else:
        coeff_grid = coeff
        coeff_interp = None

    functional = np.zeros(num_axis)
    sl = conv._response_slice
    grid_index = sl.start + np.arange(len(response_grid))
    functional[grid_index] += coeff_grid

    if coeff_interp is not None:
        trimmed = conv._wavelength
        lam = conv.interpolate_wavelength
        hi = np.searchsorted(trimmed, lam)
        lo = hi - 1
        frac = (lam - trimmed[lo]) / (trimmed[hi] - trimmed[lo])
        functional[sl.start + lo] += coeff_interp * (1.0 - frac)
        functional[sl.start + hi] += coeff_interp * frac
    return functional


def counterexample_pair(old_matrix, new_vector):
    """Spectra (s_a, s_b): old outputs identical, new output differs.

    The residual of projecting the new functional onto the old row space is
    orthogonal to every old functional, so it is invisible to all old
    outputs while the new functional sees it with strength |residual|^2.
    Both spectra are shifted to be non-negative (physically allowed).
    """
    coef, *_ = np.linalg.lstsq(old_matrix.T, new_vector, rcond=None)
    residual = new_vector - coef @ old_matrix
    direction = residual / np.max(np.abs(residual))
    offset = max(0.0, -direction.min())
    return offset + np.zeros_like(direction), offset + direction


def analyze_batch(batch):
    axis = np.asarray(batch['wavelength_axis'], dtype=float)
    conv_spec = batch.get('convolution', {})
    method = conv_spec.get('method', 'trapz')
    tol = batch.get('tolerance', {})
    rtol = float(tol.get('rtol', 1e-9))
    atol = float(tol.get('atol', 1e-12))
    spectrum_unit = batch.get('spectrum_unit')
    if spectrum_unit is not None and u is not None:
        spectrum_unit = u.Unit(spectrum_unit)

    names, convs, rows = [], [], []
    for spec in batch['old_filters'] + [batch['new_filter']]:
        conv = build_convolution(spec, axis, conv_spec, spectrum_unit)
        convs.append(conv)
        names.append(spec['name'])
        rows.append(trapz_functional(conv, len(axis)))

    old_matrix = np.vstack(rows[:-1])
    new_vector = rows[-1]
    coef, *_ = np.linalg.lstsq(old_matrix.T, new_vector, rcond=None)
    residual = new_vector - coef @ old_matrix
    feasible = (np.linalg.norm(residual)
                <= atol + rtol * np.linalg.norm(new_vector))

    # Coefficient units: new output unit / old output unit.
    coef_units = []
    if spectrum_unit is not None:
        for conv in convs[:-1]:
            coef_units.append(
                (convs[-1].output_units / conv.output_units).decompose())

    # Verify with a few short spectra through the original entry point.
    rng = np.random.RandomState(batch.get('seed', 20261202))
    n_test = int(batch.get('verify_spectra', 3))
    tests = rng.uniform(0.2, 2.0, size=(n_test, len(axis)))
    old_out = np.array([
        [conv(s, method=method) for s in tests] for conv in convs[:-1]])
    new_out = np.array([convs[-1](s, method=method) for s in tests])
    combo_out = coef @ old_out
    verify_err = float(np.max(np.abs(combo_out - new_out)))

    result = dict(
        name=batch['name'], axis=axis, names=names, coef=coef,
        coef_units=coef_units, feasible=feasible,
        residual_norm=float(np.linalg.norm(residual)),
        verify_err=verify_err, method=method,
        conv_spec=conv_spec, spectrum_unit=spectrum_unit)

    if not feasible:
        s_a, s_b = counterexample_pair(old_matrix, new_vector)
        old_a = np.array([conv(s_a, method=method) for conv in convs[:-1]])
        old_b = np.array([conv(s_b, method=method) for conv in convs[:-1]])
        result.update(
            s_a=s_a, s_b=s_b, old_a=old_a, old_b=old_b,
            new_a=float(convs[-1](s_a, method=method)),
            new_b=float(convs[-1](s_b, method=method)))
    return result


def print_report(result):
    print('=' * 72)
    print('批次: {0}'.format(result['name']))
    axis = result['axis']
    spec = result['conv_spec']
    print('  波长轴: {0} 个节点, {1:g} .. {2:g} Angstrom'.format(
        len(axis), axis[0], axis[-1]))
    print('  卷积: 梯形积分, 光子加权={0}, 允许插值={1}'.format(
        spec.get('photon_weighted', False), spec.get('interpolate', True)))
    if result['spectrum_unit'] is not None:
        print('  光谱单位: {0}'.format(result['spectrum_unit']))

    if result['feasible']:
        print('  结论: 可交 —— 新卷积可由旧输出线性拼出 (残差 {0:.3e})'.format(
            result['residual_norm']))
        print('  换算式 (有量纲卷积积分, 无星等归一化):')
        terms = []
        for name, c in zip(result['names'][:-1], result['coef']):
            terms.append('({0:+.10g}) * {1}'.format(c, name))
        print('    F[{0}] = {1}'.format(result['names'][-1],
                                        ' '.join(terms)))
        print('  各旧输出系数:')
        for i, (name, c) in enumerate(
                zip(result['names'][:-1], result['coef'])):
            if result['coef_units']:
                unit = result['coef_units'][i]
                unit_text = '1 (无量纲)' if unit == u.dimensionless_unscaled \
                    else str(unit)
            else:
                unit_text = '无量纲 (输入未带单位)'
            print('    {0:<16s} 系数 {1:+.10g}   单位: {2}'.format(
                name, c, unit_text))
        print('  核验: {0} 张短谱走原卷积入口, |组合-新卷积| 最大 {1:.3e}'.format(
            3, result['verify_err']))
    else:
        print('  结论: 不可交 —— 新卷积超出旧输出张成空间 (残差 {0:.3e})'.format(
            result['residual_norm']))
        print('  反例样张 (旧值不可分, 新值可分):')
        s_a, s_b = result['s_a'], result['s_b']
        differ = np.where(np.abs(s_b - s_a) > 0)[0]
        print('    {0:>10s} {1:>14s} {2:>14s}'.format(
            'lambda(A)', 'spectrum_A', 'spectrum_B'))
        shown = set(differ) | {0, len(result['axis']) - 1}
        for j in sorted(shown):
            print('    {0:10.1f} {1:14.6g} {2:14.6g}'.format(
                result['axis'][j], s_a[j], s_b[j]))
        if len(shown) < len(result['axis']):
            print('    (其余 {0} 个节点两条光谱取值相同)'.format(
                len(result['axis']) - len(shown)))
        print('  原卷积入口核验:')
        for name, va, vb in zip(
                result['names'][:-1], result['old_a'], result['old_b']):
            print('    旧输出 {0:<16s} A={1:.6g}  B={2:.6g}  (差 {3:.2e})'
                  .format(name, va, vb, abs(va - vb)))
        print('    新输出 {0:<16s} A={1:.6g}  B={2:.6g}  (差 {3:.2e})'
              .format(result['names'][-1], result['new_a'], result['new_b'],
                      abs(result['new_a'] - result['new_b'])))
    print()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('handover', help='交接表 JSON 文件路径')
    args = parser.parse_args(argv)
    with open(args.handover) as fp:
        table = json.load(fp)
    for batch in table['batches']:
        print_report(analyze_batch(batch))
    return 0


if __name__ == '__main__':
    sys.exit(main())
