"""LLC symbols and the physical reference-designator registry."""

from capacitor_banks import bank
from power_stage import fmt_eng


def llc_controller_reference(p):
    hhc = p.get('control_mode') == 'Hybrid Hysteretic'
    item = ((p.get('component_management') or {}).get('items') or {}).get('U_CTRL') or {}
    identity = ' '.join(str(item.get(key) or '').strip() for key in ('manufacturer', 'model')).strip()
    fields = ['llc_fmin', 'llc_fmax', 'llc_dead_time', 'llc_kp', 'llc_ki', 'llc_ocp',
              'llc_soft_start', 'llc_uvlo', 'llc_ovp']
    if hhc:
        fields.extend(('llc_hhc_sense', 'llc_hhc_ramp'))
    mode = '混合滞环 · Cr 采样与斜坡' if hhc else '电压调频 · VCO'
    return dict(ref='U_CTRL', kind='controller', role='LLC 控制器行为参考',
                values=' · '.join(x for x in (identity, mode) if x), keys=tuple(fields))


def llc_component_rows(p):
    rows = []

    def add(ref, kind, role, fields=(), values=None):
        if values is None:
            values = ' / '.join(f'{key}={fmt_eng(p[key], unit)}' for key, unit in fields if key in p)
        rows.append(dict(ref=ref, kind=kind, role=role, values=values, keys=tuple(key for key, _ in fields)))

    add('J1', 'connector', '直流母线输入端口', [('V_in', 'V')])
    if p.get('d_in_enable'):
        add('D_IN', 'diode', '输入防反二极管', [('Vf_din', 'V')])
    for index, c in enumerate(bank(p, 'input'), 1):
        add(f'C_IN{index}', 'capacitor', f'输入并联电容 {index}',
            values=' / '.join(fmt_eng(c[k], u) for k, u in (('C', 'F'), ('ESR', 'Ω'), ('ESL', 'H'))))
    switch_roles = ('左桥臂高侧', '左桥臂低侧', '右桥臂高侧', '右桥臂低侧')
    for index, role in enumerate(switch_roles[:4 if p.get('llc_bridge') == 'full' else 2], 1):
        add(f'Q{index}', 'mos', role+' N-MOS，桥臂共用模型参数',
            [('Rds_on', 'Ω'), ('Qg', 'C'), ('Coss', 'F'), ('llc_qoss', 'C')])
    from llc_magnetic_model import integrated
    if not integrated(p):
        add('L_R', 'magnetic', '原边外置谐振电感，电路 Lr 含计入的漏感',
            [('llc_lr', 'H'), ('llc_tank_r', 'Ω')])
    add('C_R', 'capacitor', '串联谐振电容', [('llc_cr', 'F')])
    if integrated(p):
        from llc_magnetic_model import magnetic_model
        m = magnetic_model(p)
        add('T1', 'magnetic', '集成变压器 · 漏感承担全部 Lr', [('Np', ''), ('Ns', '')],
            values=f"Lr={fmt_eng(m['lr'],'H')} / Lm={fmt_eng(m['lm'],'H')} / k={m['k']:.5g}")
    else:
        add('T1', 'magnetic', '隔离变压器与励磁支路', [('N', ''), ('llc_lm', 'H')])
    for index in range(1, 5):
        add(f'D{index}', 'diode', '副边桥式整流二极管，共用模型参数',
            [('Vf_diode', 'V'), ('llc_rect_r', 'Ω'), ('llc_diode_cj', 'F')])
    for index, c in enumerate(bank(p), 1):
        add(f'C_O{index}', 'capacitor', f'输出并联电容 {index}',
            values=' / '.join(fmt_eng(c[k], u) for k, u in (('C', 'F'), ('ESR', 'Ω'), ('ESL', 'H'))))
    if p.get('d_out_enable'):
        add('D_OUT', 'diode', '输出防反二极管', [('Vf_dout', 'V')])
    add('J2', 'connector', '输出端口', [('V_out', 'V'), ('P_out', 'W')])
    add('R_LOAD', 'load', '端口等效负载', [('P_out', 'W')])
    rows.append(llc_controller_reference(p))
    if ((p.get('component_management') or {}).get('items') or {}).get('U_FB'):
        add('U_FB', 'feedback', '副边取样与隔离反馈参考',
            [('V_out', 'V'), ('llc_kp', ''), ('llc_ki', '')], values='副边电容端 → 隔离反馈 → 控制器')
    return rows


def draw_llc(ax, p, solved, show_values, interactive, hits, *, control_ports=False, control_anchors=None):
    from topology_diagram import _Schematic, _expand_banks

    full = p.get('llc_bridge') == 'full'
    incoming, outgoing = bank(p, 'input'), bank(p)
    input_slot, output_slot = (2.6, 4.55), (32.05, 34.3)
    expansion = _expand_banks((input_slot, len(incoming)), (output_slot, len(outgoing))) if interactive else ()
    s = _Schematic(ax, interactive=interactive, hits=hits, expansion=expansion, control_anchors=control_anchors)
    ax.clear()
    ax.set_aspect('equal')
    ax.set_xlim(-.35, s.x(41.4))
    ax.set_ylim(-.58 if control_ports else -2.15, 12.45)
    ax.set_axis_off()
    refs = {row['ref'] for row in llc_component_rows(p)}

    vin, pgnd = 10.7, 1.
    sw_a, sw_b = 6.15, 4.13
    with s.mark('J1'):
        s.terminal(.25, vin)
        s.terminal(.25, pgnd)
        s.text(.55, 11.90, 'J1 · Vin +')
        s.text(.3, .35, '−')
    xlast = 10.05 if full else 6.3
    s.wire((.25, pgnd), (10.05 if full else 18.6, pgnd))
    if 'D_IN' in refs:
        a, b = s.diode(1.35, vin, 'D_IN')
        s.wire((.25, vin), a)
        s.wire(b, (xlast, vin))
    else:
        s.wire((.25, vin), (xlast, vin))
    s.capacitor_bank(incoming, [f'C_IN{i}' for i in range(1, len(incoming)+1)],
                     input_slot, vin, pgnd)
    d, source = s.mos(6.3, 8.45, 'Q1')
    lower_d, lower_source = s.mos(6.3, 2.8, 'Q2')
    s.wire((6.3, vin), d)
    s.wire(source, lower_d)
    s.wire(lower_source, (6.3, pgnd))
    s.node(6.3, sw_a)
    s.text(6.88, sw_a+.33, 'SW_A', fontsize=7)
    if control_ports:
        s.port('PGND', (1.7, pgnd), (1.7, pgnd-.24), side='bottom')
        s.drive_ports(6.3, 8.45, 'Q1', source, controller_ref='U_CTRL',
                      gate_escape=((4.8, -.68),))
        s.drive_ports(6.3, 2.8, 'Q2', lower_source, controller_ref='U_CTRL',
                      gate_dx=-1.26, gate_escape=((5.04, -.68),))
    else:
        s.text(5.8, .3, 'PGND', fontsize=8)
    if full:
        d, source = s.mos(10.05, 8.45, 'Q3')
        lower_d, lower_source = s.mos(10.05, 2.8, 'Q4')
        s.wire((10.05, vin), d)
        # In the desktop drawing the hump is SW_A and the underpassing wire is SW_B.
        if control_ports:
            s.wire(source, (10.05, sw_a+.39))
            s.wire((10.05, sw_a+.21), lower_d)
            s.drive_ports(10.05, 8.45, 'Q3', source, controller_ref='U_CTRL', gate_lift=.67,
                          gate_escape=((8.55, -.68),))
            s.drive_ports(10.05, 2.8, 'Q4', lower_source, controller_ref='U_CTRL', gate_lift=.67,
                          gate_dx=-1.26, gate_escape=((8.79, -.68),))
        else:
            s.wire(source, (10.05, sw_a+.26))
            s.wire((10.05, sw_a-.26), lower_d)
        s.wire(lower_source, (10.05, pgnd))
        s.node(10.05, sw_b)
        s.text(10.8, sw_b-.43, 'SW_B', fontsize=7)
        s.node(6.3, vin)
        s.node(6.3, pgnd)

    def resonant_winding(x):
        if 'L_R' in refs:
            return s.inductor(x, sw_a, 'L_R')
        with s.mark('T1'):
            ends = s.inductor(x, sw_a, None)
            s.text(x, sw_a-.65, 'T1 · Lσ', fontsize=8)
            return ends

    if control_ports:
        # Match the controller's differential Cr probe in the LLC deck.
        ca, cb = s._part((12.4, sw_a), (1, 0), 'C_R', 'capacitor')
        la, lb = resonant_winding(14.55)
        if full:
            import math
            hump = [(10.05+.30*math.cos(angle), sw_a+.30*math.sin(angle))
                    for angle in (math.pi*(1-i/12) for i in range(13))]
            s.wire((6.3, sw_a), *hump, ca)
        else:
            s.wire((6.3, sw_a), ca)
        s.wire(cb, la)
        s.wire(lb, (18.6, sw_a))
        if p.get('control_mode') == 'Hybrid Hysteretic':
            s.port('V_CR+', ca, (ca[0]-.25, sw_a-.41), side='bottom')
            s.port('V_CR−', cb, (cb[0]+.18, sw_a-.41), side='bottom')
        if p.get('llc_ocp', 0.) > 0:
            s.current_probe(14.55, sw_a+1.16, 'I_LR')
    else:
        la, lb = resonant_winding(12.4)
        ca, cb = s._part((14.55, sw_a), (1, 0), 'C_R', 'capacitor')
        s.wire((6.3, sw_a), la)
        s.wire(lb, ca)
        s.wire(cb, (18.6, sw_a))
    lower_primary = 4.65
    with s.mark('T1'):
        s.inductor(18.6, 5.40, None, direction=(0, 1))
        s.inductor(22.15, 5.40, None, direction=(0, 1))
        s.wire((20.12, 4.57), (20.12, 6.25))
        s.wire((20.39, 4.57), (20.39, 6.25))
        s.node(18.96, 6.37)
        s.node(21.88, 6.37)
        s.text(20.38, 7.20, 'T1 · n = M/Lss' if 'L_R' not in refs else 'T1 · Np/Ns')
    # Lm belongs to T1; it has no independent BOM entry.
    with s.mark('T1'):
        s.inductor(16.82, 5.40, None, direction=(0, 1))
        s.text(16.48, 5.33, 'Lm', ha='right')
    s.node(16.82, sw_a)
    s.wire((16.82, lower_primary), (18.6, lower_primary))
    s.node(16.82, lower_primary)
    if full:
        s.wire((10.05, sw_b), (16.82, sw_b), (16.82, lower_primary))
    else:
        s.wire((18.6, lower_primary), (18.6, pgnd))
    s.wire((20.25, .3), (20.25, 4), color='#b7c6d7', lw=.9, ls='--')
    s.wire((20.25, 7.62), (20.25, 10.8), color='#b7c6d7', lw=.9, ls='--')
    s.text(20.25, -.13, '原副边隔离', fontsize=8, color='#7890a6')

    rect_pos, rect_neg = 9.37, 1.55
    ac_left, ac_right = 25.0, 29.5
    s.wire((22.15, sw_a), (ac_left, sw_a))
    s.wire((22.15, lower_primary), (ac_right, lower_primary))
    for index, x in enumerate((ac_left, ac_right)):
        mid = sw_a if index == 0 else lower_primary
        a, b = s.diode(x, 7.7, f'D{index*2+1}', direction=(0, 1), label_side=-1)
        c, h = s.diode(x, 3.03, f'D{index*2+2}', direction=(0, 1), label_side=-1)
        s.wire(b, (x, rect_pos))
        s.wire(a, (x, mid))
        if index == 0:
            s.wire((x, mid), (x, lower_primary+.23))
            s.wire((x, lower_primary-.23), h)
        else:
            s.wire((x, mid), h)
        s.wire(c, (x, rect_neg))
        s.node(x, mid)
    s.wire((ac_left, rect_pos), (36.35, rect_pos))
    s.wire((ac_left, rect_neg), (40.2, rect_neg))
    s.node(ac_right, rect_pos)
    s.node(ac_right, rect_neg)
    s.capacitor_bank(outgoing, [f'C_O{i}' for i in range(1, len(outgoing)+1)],
                     output_slot, rect_pos, rect_neg)
    if 'D_OUT' in refs:
        a, b = s.diode(37.2, rect_pos, 'D_OUT')
        s.wire((36.35, rect_pos), a)
        s.wire(b, (40.2, rect_pos))
    else:
        s.wire((36.35, rect_pos), (40.2, rect_pos))
    a, b = s.resistor(38.9, 5.3, 'R_LOAD')
    s.wire((38.9, rect_pos), b)
    s.wire(a, (38.9, rect_neg))
    s.node(38.9, rect_pos)
    s.node(38.9, rect_neg)
    with s.mark('J2'):
        s.terminal(40.2, rect_pos)
        s.terminal(40.2, rect_neg)
        s.text(39.35, 10.51, 'J2 · Vout +')
        if not control_ports:
            s.text(40.2, .9, 'SGND', fontsize=8)
    if control_ports:
        feedback_ref = 'U_FB' if 'U_FB' in refs else None
        lift = .48 if control_anchors is not None else .35
        s.port('V_SENSE', (36.35, rect_pos), (36.35, rect_pos+lift), ref=feedback_ref,
               escape=((41.85, rect_pos+lift),))
        s.port('SGND', (36.35, rect_neg), (36.35, rect_neg-.28), side='bottom', ref=feedback_ref)
    else:
        with s.mark('U_CTRL'):
            s.wire((5, -1.63), (18.1, -1.63), (18.1, -.18), (5, -.18), (5, -1.63),
                   color='#7395b5', lw=1.)
            controller = ((p.get('component_management') or {}).get('items') or {}).get('U_CTRL') or {}
            mode = 'HHC' if p.get('control_mode') == 'Hybrid Hysteretic' else '电压变频'
            label = ' · '.join(val for val in ('U_CTRL',controller.get('model','')[:21],mode) if val)
            s.text(11.55, -.91, label, fontsize=8)
        if 'U_FB' in refs:
            with s.mark('U_FB'):
                s.wire((22.25, -1.63), (34.1, -1.63), (34.1, -.18), (22.25, -.18), (22.25, -1.63),
                       color='#7395b5', lw=1.)
                s.text(28.15, -.91, 'U_FB · 输出电容端隔离取样', fontsize=8, color='#567894')
        else:
            s.text(28.15, -1.02, 'SSR 采样：输出防反管前电容端', fontsize=8, color='#567894')
    if show_values and solved and solved.get('f_sw'):
        s.text(15.27, 11.61, '实际开关频率 '+fmt_eng(solved['f_sw'], 'Hz'), fontsize=8)
    assert s.refs == refs, (s.refs-refs, refs-s.refs)
