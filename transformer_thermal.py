"""One-way winding and core heat flow on the verified Elmer magnetic mesh (SI)."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
from scipy import sparse
from calculation_scheduler import CalculationCancelled

# Editable engineering assumptions, independent of the electrical Rth estimate.
DEFAULTS = dict(ambient_C=25., h_W_m2K=12., core_W_mK=5., axial_W_mK=200.,
                cross_W_mK=1., insulation_W_mK=.12, air_W_mK=.026)


def parameters(options=None):
    values = DEFAULTS.copy()
    if options is not None and options is not True:
        if not isinstance(options, dict) or set(options) - values.keys():
            raise ValueError('变压器热参数字段无效')
        for key, value in options.items():
            if isinstance(value, bool):
                raise ValueError('热参数需要数值')
            values[key] = float(value)
    if any(not math.isfinite(v) or v <= (-273.15 if k == 'ambient_C' else 0)
           for k, v in values.items()):
        raise ValueError('环境温度须高于绝对零度，表面换热系数和各导热系数须为正数')
    return values


def _check(cancelled):
    if cancelled and cancelled():
        raise CalculationCancelled()


def _mesh(folder, sections, cancelled):
    """ElmerGrid numbering: body 1 air, 2 ferrite, 3+i physical section i."""
    files = json.loads((folder/'artifact-manifest.json').read_bytes())['files']
    hashes = {r['path']: r['sha256'] for r in files}
    stamps = {}
    for rel in ('mesh/mesh.nodes', 'mesh/mesh.elements', 'inputs/resolved-geometry.json'):
        _check(cancelled)
        path = (folder/rel).resolve(strict=True)
        if not path.is_relative_to(folder) or rel not in hashes:
            raise ValueError('场解归档缺少已核验的三维网格，请重新运行变压器仿真')
        with path.open('rb') as f:
            stamps[rel] = hashlib.file_digest(f, 'sha256').hexdigest()
        if stamps[rel] != hashes[rel]:
            raise ValueError('热场网格与电磁仿真记录不一致，请重新求解')
    nodes = np.loadtxt(folder/'mesh/mesh.nodes', ndmin=2)
    cells = np.loadtxt(folder/'mesh/mesh.elements', dtype=np.int32, ndmin=2)
    if (nodes.shape[1] != 5 or cells.shape[1] != 7 or not np.all(cells[:, 2] == 504)
            or not np.array_equal(nodes[:, 0], np.arange(1, len(nodes)+1))
            or not np.isfinite(nodes).all() or cells[:, 3:].min() < 1 or cells[:, 3:].max() > len(nodes)
            or set(np.unique(cells[:, 1])) != set(range(1, len(sections)+3))):
        raise ValueError('热求解需要连续编号的四面体、磁芯和逐层绕组材料区')
    return nodes[:, 2:].copy(), cells[:, 3:].copy()-1, cells[:, 1].copy(), stamps


def _heat_sources(case, sections):
    """Split the shared loss ledger. Parallel bundles of a turn share its loss."""
    tr = case['result']['mag']['transformer']
    watts = {'P': float(tr['Fr_p']*tr['R_dc_p']*tr['I_rms_p']**2)}
    if tr.get('windings'):
        watts.update({f"OUT{w['id']}": float(w['P_cu']) for w in tr['windings']})
    else:
        watts['OUT1'] = float(tr['Fr_s']*tr['R_dc_s']*tr['I_rms_s']**2)
    if tr.get('auxiliary'):
        watts['AUX'] = float(tr['auxiliary']['P_cu'])
    if set(watts) != {s['winding_id'] for s in sections}:
        raise ValueError('电气绕组与场解端口不一致，无法分配铜损')
    length, total = [], dict.fromkeys(watts, 0.)
    for section in sections:
        turns = {}
        for bundle in section['bundles']:
            turns.setdefault(bundle['turn_id'], []).append(2*math.pi*float(bundle['center_rz_m'][0]))
        if len(turns) != section['turns']:
            raise ValueError('层内匝数与物理段不一致')
        distance = sum(sum(t)/len(t) for t in turns.values())
        if not math.isfinite(distance) or distance <= 0:
            raise ValueError('绕组层等效铜长无效')
        length.append(distance)
        total[section['winding_id']] += distance
    power = np.array([0., 0., float(tr['P_core'])] + [
        watts[s['winding_id']]*d/total[s['winding_id']] for s, d in zip(sections, length)])
    if (not np.isfinite(power).all() or np.any(power < 0) or
            not math.isclose(power[3:].sum(), tr['P_cu'], rel_tol=1e-7, abs_tol=1e-10) or
            not math.isclose(power.sum(), tr['P_total'], rel_tol=1e-7, abs_tol=1e-10)):
        raise ValueError('热源与本次变压器损耗明细不平衡，请核对绕组与损耗模型')
    return power


def _surface(cells, count):
    """Remove the two copies of every interior face of the solid union."""
    faces = cells[:, ((0,1,2),(0,1,3),(0,2,3),(1,2,3))].reshape(-1, 3)
    faces.sort(axis=1)
    keys = (faces[:, 0].astype(np.int64)*count+faces[:, 1])*count+faces[:, 2]
    _, indices, freq = np.unique(keys, return_index=True, return_counts=True)
    if freq.max() > 2:
        raise ValueError('热场网格有重复体或非流形面')
    return faces[indices[freq == 1]]


def _exposure(xyz, faces, cancelled=None, resolution=256):
    """Six orthographic visibility integrals with a lumped Robin boundary.

    With no occlusion, summing dA_projected * |n_i| over the three axes
    recovers dA, since sum(n_i**2) = 1. Shadowed faces only exchange heat
    through the conductive mesh along the blocked directions.
    """
    points = xyz[faces]
    normal = np.cross(points[:, 1]-points[:, 0], points[:, 2]-points[:, 0])
    normal /= np.linalg.norm(normal, axis=1)[:, None]
    lower = points.min(axis=(0, 1))
    pitch = float(np.max(points.max(axis=(0, 1))-lower))/resolution
    grid = (points-lower)/pitch
    area = np.zeros(len(xyz))
    for axis in range(3):
        _check(cancelled)
        u, v = (axis+1) % 3, (axis+2) % 3
        lo = np.ceil(grid.min(axis=1)-.5).astype(int)
        hi = np.floor(grid.max(axis=1)-.5).astype(int)
        span = hi-lo+1
        size = span[:, u]*span[:, v]
        use = np.flatnonzero((size > 0) & (np.abs(normal[:, axis]) > 1e-9))
        ends = np.cumsum(size[use])
        pixels = resolution**2
        depths = np.full((2, pixels), -np.inf)
        winners = np.full((2, pixels), -1, dtype=np.int32)
        weights = np.zeros((2, pixels, 3))
        start = 0
        while start < len(use):
            _check(cancelled)
            stop = int(np.searchsorted(ends, ends[start]+160000, side='right'))
            batch = use[start:stop]
            start = stop
            idx = np.repeat(batch, size[batch])
            off = np.arange(len(idx))-np.repeat(np.cumsum(size[batch])-size[batch], size[batch])
            x = lo[idx, u]+off % span[idx, u]
            y = lo[idx, v]+off // span[idx, u]
            a, b, c = grid[idx, 0], grid[idx, 1], grid[idx, 2]
            b, c = b-a, c-a
            dx, dy = x+.5-a[:, u], y+.5-a[:, v]
            det = b[:, u]*c[:, v]-b[:, v]*c[:, u]
            s = (dx*c[:, v]-dy*c[:, u])/det
            t = (dy*b[:, u]-dx*b[:, v])/det
            inside = (s >= -1e-10) & (t >= -1e-10) & (s+t <= 1+1e-10)
            px = (x[inside]+resolution*y[inside])
            z = (a[:, axis]+s*b[:, axis]+t*c[:, axis])[inside]
            bary = np.column_stack((1-s-t, s, t))[inside]
            for side, depth in enumerate((z, -z)):
                np.maximum.at(depths[side], px, depth)
                keep = depths[side, px] == depth
                winners[side, px[keep]] = idx[inside][keep]
                weights[side, px[keep]] = bary[keep]
        for side in (0, 1):
            valid = winners[side] >= 0
            win = winners[side, valid]
            value = np.abs(normal[win, axis])*pitch**2
            np.add.at(area, faces[win], weights[side, valid]*value[:, None])
    if not np.isfinite(area).all() or area.sum() <= 0:
        raise ValueError('无法识别变压器外露换热面')
    return area


def _assembly(xyz, cells, bodies, cfg, cancelled):
    """Linear tetrahedra. Wire conductivity is tensorial along the local tangent."""
    winding_nodes = xyz[np.unique(cells[bodies >= 3])]
    radius = np.hypot(winding_nodes[:, 0], winding_nodes[:, 1])
    r0, r1 = radius.min(), radius.max()
    z0, z1 = winding_nodes[:, 2].min(), winding_nodes[:, 2].max()
    volume = np.empty(len(cells))
    K = sparse.csr_matrix((len(xyz), len(xyz)))
    for start in range(0, len(cells), 60000):
        _check(cancelled)
        sl = slice(start, start+60000)
        conn, body = cells[sl], bodies[sl]
        pts = xyz[conn]
        edges = pts[:, 1:]-pts[:, :1]
        vol = np.abs(np.linalg.det(edges))/6
        if not np.isfinite(vol).all() or np.any(vol <= 0):
            raise ValueError('热场存在退化四面体')
        volume[sl] = vol
        basis = np.linalg.inv(edges).transpose(0, 2, 1)
        grad = np.concatenate((-basis.sum(axis=1, keepdims=True), basis), axis=1)
        x, y, z = pts.mean(axis=1).T
        r = np.hypot(x, y)
        gap = (body == 1) & (r >= r0) & (r <= r1) & (z >= z0) & (z <= z1)
        k = np.where(body == 1, cfg['air_W_mK'], np.where(body == 2, cfg['core_W_mK'], cfg['cross_W_mK']))
        k[gap] = cfg['insulation_W_mK']
        block = (grad @ grad.transpose(0, 2, 1))*k[:, None, None]
        w = body >= 3
        if w.any():
            along = (x[w,None]*grad[w,:,1]-y[w,None]*grad[w,:,0])/r[w,None]
            block[w] += (cfg['axial_W_mK']-cfg['cross_W_mK'])*along[:, :, None]*along[:, None, :]
        block *= vol[:, None, None]
        K += sparse.coo_matrix((block.ravel(), (np.repeat(conn,4), np.tile(conn,(1,4)).ravel())), shape=K.shape).tocsr()
    return K, volume


def _summarize(theta, xyz, cells, bodies, volume, power, sections, conductance, case, cfg, residual):
    ambient = cfg['ambient_C']
    parts = []
    for tag in range(2, len(power)):
        mask = bodies == tag
        local = cells[mask]
        values = theta[local]
        node = local.ravel()[values.argmax()]
        section = sections[tag-3] if tag > 2 else {}
        name = '磁芯' if tag == 2 else f"{section['winding_id']} · 第 {section['layer_index_one_based']} 层"
        parts.append(dict(label=name, body=tag, section=section.get('section_id'),
                          winding=section.get('winding_id'), layer=section.get('layer_index_one_based'),
                          turns=section.get('turns'), power_W=float(power[tag]),
                          mean_C=float(ambient+np.average(values.mean(axis=1), weights=volume[mask])),
                          peak_C=float(ambient+theta[node]), rise_K=float(theta[node]),
                          node=int(node), xyz_mm=(xyz[node]*1000).tolist()))
    peak = max(parts, key=lambda p: p['peak_C'])
    heat = float(power.sum())
    removed = float(conductance @ theta)
    if (not np.isfinite(theta).all() or not math.isfinite(residual) or residual > 1e-6 or
            abs(removed-heat) > max(1e-9, 1e-6*heat) or theta.min() < -1e-5):
        raise ValueError('热场残差、散热平衡或温升检查未通过')
    limit = float(case['p']['temp_rise_limit'])
    if not math.isfinite(limit) or limit <= 0:
        raise ValueError('温升限值无效')
    tr = case['result']['mag']['transformer']
    op = case['result'].get('op') or {}
    outputs = [dict(name=str(w.get('name') or f'OUT{i}'), voltage_V=float(w['V_out']),
                    power_W=float(w['P_out'])) for i,w in enumerate(op.get('output_ops') or [], 1)
               if w.get('V_out') is not None and w.get('P_out') is not None]
    if not outputs and op.get('V_out') is not None and op.get('P_out') is not None:
        outputs = [dict(name='OUT1', voltage_V=float(op['V_out']), power_W=float(op['P_out']))]
    return dict(case=case['id'], vin_V=float(case['voltage']), total_W=heat,
                frequency_Hz=float(op.get('f_sw') or 0), outputs=outputs,
                copper_W=float(power[3:].sum()), core_W=float(power[2]),
                removed_W=removed, balance_W=abs(removed-heat), residual=residual,
                parts=parts, hotspot=peak, limit_K=limit, margin_K=limit-peak['rise_K'],
                lumped_rise_K=float(tr['dT']), resistance_K_W=float(tr['Rth_transformer']))


def _linear_solution(K, load):
    from scipy.sparse.linalg import splu
    # Elmer's mesh has fine slivers at gaps. Reuse one pivot-free SPD factor
    # for all loads, with an explicit residual and heat-balance check per RHS.
    try:
        from threadpoolctl import threadpool_limits
        limit = threadpool_limits(limits=1, user_api='blas')
    except ImportError:
        from contextlib import nullcontext
        limit = nullcontext()
    with limit:
        factor = splu(K, permc_spec='MMD_AT_PLUS_A', diag_pivot_thresh=0.,
                      options={'SymmetricMode': True})
        return factor.solve(load)


def _linear_worker(send, K, load):
    with send:
        try:
            send.send((True, _linear_solution(K, load)))
        except Exception as exc:
            send.send((False, str(exc) or type(exc).__name__))


def _linear(K, load, cancelled):
    # SuperLU cannot be interrupted from Python. Desktop jobs own a single
    # solver process so cancellation also works during the factorization.
    if cancelled is None:
        return _linear_solution(K, load)
    import multiprocessing
    context = multiprocessing.get_context('spawn')
    recv, send = context.Pipe(duplex=False)
    worker = context.Process(target=_linear_worker, args=(send,K,load))
    with recv, send:
        worker.start()
        send.close()
        try:
            while not recv.poll(.15):
                _check(cancelled)
            ok, solution = recv.recv()
            if not ok:
                raise RuntimeError(solution)
            return solution
        except EOFError as error:
            raise RuntimeError('热求解进程提前退出，请检查可用内存或降低网格密度') from error
        finally:
            if worker.is_alive() and cancelled():
                worker.terminate()
            worker.join()
            worker.close()


def _solve(xyz, cells, bodies, sections, cases, cfg, cancelled, progress):
    progress('识别变压器外露换热面，组装绕组、磁芯和间隙导热矩阵')
    area = _exposure(xyz, _surface(cells[bodies >= 2], len(xyz)), cancelled)
    conductance = cfg['h_W_m2K']*area
    K, volume = _assembly(xyz, cells, bodies, cfg, cancelled)
    K = (K+sparse.diags(conductance)).tocsc()
    volumes = np.bincount(bodies, weights=volume)
    loads = []
    for case in cases:
        power = _heat_sources(case, sections)
        density = power[bodies]/volumes[bodies]
        loads.append(np.bincount(cells.ravel(), weights=np.repeat(density*volume/4, 4), minlength=len(xyz)))
    _check(cancelled)
    progress('求解三维稳态温度场，同一硬件共用一组热导矩阵')
    solution = _linear(K, np.column_stack(loads), cancelled)
    rows, temperatures, densities = [], {}, {}
    for case, rhs, theta in zip(cases, loads, solution.T):
        _check(cancelled)
        power = _heat_sources(case, sections)
        density = power[bodies]/volumes[bodies]
        residual = float(np.linalg.norm(K@theta-rhs)/max(np.linalg.norm(rhs), 1e-14))
        row = _summarize(theta, xyz, cells, bodies, volume, power, sections, conductance, case, cfg, residual)
        rows.append(row)
        temperatures[case['id']] = theta+cfg['ambient_C']
        densities[case['id']] = density
    return rows, temperatures, densities, float(area.sum())


def _run(directory, record, cases, cfg, cancelled, progress, basis):
    from transformer_thermal_report import render_maps
    from transformer_simulation import _sha
    if not cases or any(c.get('error') or not c.get('result') for c in cases):
        raise ValueError('缺少完整的输入端点损耗')
    folder = Path(record['report_path']).resolve(strict=True).parent
    if _sha(folder/'results.json') != record['field_result_sha256']:
        raise ValueError('磁场结果已更改，请重新验证')
    resolved = json.loads((folder/'inputs/resolved-geometry.json').read_bytes())
    reuse = record.get('reused_field_provenance') or {}
    if (resolved['source_geometry_sha256'] != reuse.get('original_geometry_sha256', record['geometry_sha256'])
            or reuse.get('new_geometry_sha256', record['geometry_sha256']) != record['geometry_sha256']):
        raise ValueError('热场与当前电磁几何不一致')
    sections = resolved['effective_geometry']['physical_sections']
    if [[s['winding_id'], s['turns']] for s in sections] != record['model_conditions']['layers']:
        raise ValueError('热场绕组层序与本次场解不符')
    sources = [_heat_sources(c, sections) for c in cases]
    if (len(cases) == 2 and cases[0]['voltage'] == cases[1]['voltage']
            and cases[0]['p']['temp_rise_limit'] == cases[1]['p']['temp_rise_limit']
            and np.array_equal(sources[0],sources[1])):
        cases = cases[:1]
    if (len({c['id'] for c in cases}) != len(cases)
            or any(not str(c['id']).replace('_','').isalnum() for c in cases)):
        raise ValueError('热场工况标识缺失、重复或包含特殊字符')
    xyz, cells, bodies, stamps = _mesh(folder, sections, cancelled)
    rows, temperatures, densities, area = _solve(xyz, cells, bodies, sections, cases, cfg, cancelled, progress)
    _check(cancelled)
    progress('标记磁芯与各层绕组热点，生成同一温标剖面和热报告')
    report = dict(status='complete', options=cfg, basis=basis, cases=rows,
                  topology=cases[0]['p'].get('topology'), material=cases[0]['p'].get('core_material'),
                  geometry_sha256=record['geometry_sha256'], mesh_hashes=stamps,
                  field_result_sha256=record['field_result_sha256'], nodes=len(xyz),
                  elements=len(cells), area_m2=area, core=cases[0]['result']['mag']['transformer']['core'],
                  exceeded=any(row['margin_K'] < 0 for row in rows))
    render_maps(directory, report, xyz, cells, bodies, temperatures)
    _check(cancelled)
    import meshio
    path = directory/'T1-temperature.vtu'
    data = {f'T_{k}_C': v for k, v in temperatures.items()}
    fields = {f'loss_{k}_W_m3': [v] for k, v in densities.items()}
    fields['body'] = [bodies]
    meshio.write_points_cells(path, xyz, [('tetra', cells)], point_data=data, cell_data=fields)
    report.update(vtu=path.name, vtu_sha256=_sha(path))
    return report


def run_thermal(output, field_record, cases, options=None, *, cancelled=None, progress=None, basis='场解参数回填后'):
    """Keep the verified magnetic archive immutable, even on failure or cancellation."""
    from transformer_thermal_report import write_html, export_documents
    from transformer_geometry import json_bytes
    directory = Path(output)/'变压器热仿真'
    _check(cancelled)
    try:
        directory.mkdir(parents=True, exist_ok=False)
        report = _run(directory, field_record, cases, parameters(options), cancelled,
                      progress or (lambda message: None), basis)
        _check(cancelled)
        report.update(schema='power-design.transformer-thermal.v1',
                      report_path=str(directory/'变压器热仿真报告.html'))
        export_documents(directory, report)
        _check(cancelled)
        write_html(directory, report)
        (directory/'thermal.json').write_bytes(json_bytes(report))
        return report
    except CalculationCancelled:
        raise
    except Exception as error:
        return dict(status='failed', error=str(error) or type(error).__name__, basis=basis)
