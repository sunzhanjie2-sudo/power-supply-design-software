"""Key-component identity, ratings and traceable model-only derating checks.

This is a projection of completed calculations, never another converter solver.
Ratings are optional, SI-valued and distinct from electrical model parameters.
The supplied workbook is a partial transcription, not a certification standard.
"""
import copy
import math

SOURCE = '器件降额规范速查表.xlsx'
SOURCE_NOTE = 'I/II 区和表2注4～10请查原规范。热态、浪涌和寿命另行核查。'
STATUS = {'pass': '模型内满足', 'review': '超出限值', 'undefined': '待补充/复核', 'na': '不适用'}
CAP_TYPES = {'unknown': '未选类型', 'electrolytic': '非固体铝电解', 'mlcc': 'MLCC', 'film': '薄膜', 'other': '其他/自定义'}
# (label, I, II, workbook cell range). Merged D:E cells apply to both zones.
RULES = {
    'mos_voltage': ('MOS 稳态 Vds', .85, .90, '表1 半导体分立器件!D5:E5'),
    'mos_spike': ('MOS 窄尖峰 Vds', .95, 1., '表1 半导体分立器件!D6:E6；B58（宽度条件）'),
    'diode_voltage': ('功率二极管反压', .85, .90, '表1 半导体分立器件!D31:E31'),
    'electrolytic_voltage': ('铝电解正向电压', .90, .95, '表2 阻容类器件!D15:E15'),
    'electrolytic_ripple': ('铝电解纹波 RMS', .95, 1., '表2 阻容类器件!D18:E18'),
    'mlcc_voltage': ('MLCC 工作电压', .70, .75, '表2 阻容类器件!D22:E22'),
    'film_voltage': ('薄膜工作电压', .90, .95, '表2 阻容类器件!D25:E25'),
    'film_ripple': ('薄膜纹波 RMS', .90, .90, '表2 阻容类器件!D26:E26（合并单元格）'),
    'resistor_power': ('电阻平均功耗', .20, .20, '表2 阻容类器件!D8:E8（合并单元格）'),
    'mlcc_ripple': ('MLCC 纹波 RMS（规范未列）', None, None, '需自定义限值及依据'),
    'other_voltage': ('其他电容电压', None, None, '需自定义限值及依据'),
    'other_ripple': ('其他电容纹波 RMS', None, None, '需自定义限值及依据'),
}
TEXT_FIELDS = ('manufacturer', 'model', 'package', 'conditions', 'note')
RATING_FIELDS = ('voltage_V', 'ripple_A', 'power_W', 'current_rms_A', 'current_avg_A', 'current_peak_A')
RATINGS_BY_KIND = {
    'mos': ('voltage_V', 'current_rms_A', 'current_peak_A'),
    'diode': ('voltage_V', 'current_avg_A', 'current_peak_A'),
    'capacitor': ('voltage_V', 'ripple_A'),
    'resistor': ('power_W',),
}
# The current fields are application-adjusted allowable values entered per device.
CURRENT_RULES = {
    'mos_current_rms': 'MOS 电流 RMS',
    'diode_current_avg': '二极管正向平均电流',
    'mos_current_peak': 'MOS 重复峰值电流',
    'diode_current_peak': '二极管正向重复峰值电流',
}


def primary_mos_role(p):
    """Identity projection only: polarity does not change the amplitude model."""
    from cot_settings import active
    if p.get('topology') == 'LLC':
        return '左桥臂高侧 N-MOS'
    if active(p):
        return '各相高侧 N-MOS'
    item = ((p.get('component_management') or {}).get('items') or {}).get('Q1') or {}
    condition = str(item.get('conditions', '')).casefold()
    if any(token in condition for token in ('p-channel', 'p channel', 'p沟道', 'p 沟道')):
        return '主 P-MOS（幅值等效）'
    return '主 N-MOS'


def controller_reference(p):
    """A selected IC reference, never an invented pin-level circuit."""
    if p.get('topology') == 'LLC':
        from llc_symbols import llc_controller_reference
        return llc_controller_reference(p)
    from cot_settings import active
    if active(p):
        config=p.get('cot_config') or {}
        enhanced=config.get('model')=='current_feedback'
        item=((p.get('component_management') or {}).get('items') or {}).get('U_CTRL') or {}
        identity=' '.join(str(item.get(k) or '').strip() for k in ('manufacturer','model')).strip()
        structure='总电流反馈 · 逐相均流 · 导通定时' if enhanced else '输出反馈触发 · 导通定时 · 逐相调度'
        return dict(ref='U_CTRL', role='COT 控制结构参考',
                    values=(identity+'；' if identity else '')+structure, keys=())
    if p.get('feedback_mode') == 'PSR-MP6005':
        return None
    item = ((p.get('component_management') or {}).get('items') or {}).get('U_CTRL')
    if not isinstance(item, dict):
        return None
    identity = ' '.join(str(item.get(k) or '').strip() for k in ('manufacturer', 'model')).strip()
    return dict(ref='U_CTRL', role='控制器参考型号（未展开引脚/驱动/偏置）',
                values=(identity or '身份待补充')+'；通用控制行为参考，非原厂完整芯片模型', keys=())


def normalize_management(value=None):
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError('关键器件管理必须为对象')
    if set(value)-{'version','zone','items','overrides','override_reason'}:
        raise ValueError('关键器件管理包含未知配置字段')
    if value.get('version', 1) != 1:
        raise ValueError('不支持的关键器件管理版本')
    zone = value.get('zone', 'I')
    if zone not in ('I', 'II'):
        raise ValueError('降额分区必须为 I 或 II')
    items = value.get('items', {})
    overrides = value.get('overrides', {})
    if not isinstance(items, dict) or not isinstance(overrides, dict):
        raise ValueError('器件条目/自定义降额规则必须为对象')
    result = dict(version=1, zone=zone, items={}, overrides={}, override_reason=str(value.get('override_reason', ''))[:1000])
    for key, v in overrides.items():
        if key not in RULES or isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) or not 0 < v <= 1:
            raise ValueError('自定义降额因数无效：'+str(key)+'（应为 0～1 比例）')
        result['overrides'][key] = float(v)
    if overrides and not result['override_reason'].strip():
        raise ValueError('自定义降额规则请填写依据/原因')
    for ref, item in items.items():
        if not isinstance(ref, str) or not ref.strip() or len(ref) > 80 or not isinstance(item, dict):
            raise ValueError('关键器件位号/资料格式无效')
        if set(item)-set(TEXT_FIELDS)-set(RATING_FIELDS)-{'capacitor_type','reverse_test_V','model_evidence'}:
            raise ValueError(ref+' 包含未知器件资料字段')
        entry = {}
        for field in TEXT_FIELDS:
            text = item.get(field, '')
            if not isinstance(text, str):
                raise ValueError(ref+' '+field+' 应为文字')
            entry[field] = text[:1000]
        entry['capacitor_type'] = item.get('capacitor_type', 'unknown')
        if entry['capacitor_type'] not in CAP_TYPES:
            raise ValueError(ref+' 电容类型无效')
        for field in RATING_FIELDS:
            number = item.get(field)
            if number is None or number == '':
                entry[field] = None
            elif isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number) or number <= 0:
                raise ValueError(ref+' '+field+' 必须为正数；未知请留空')
            else:
                entry[field] = float(number)
        reverse = item.get('reverse_test_V')
        if reverse is not None:
            if (not blocking_ref(ref) or isinstance(reverse, bool) or not isinstance(reverse, (float,int))
                    or not math.isfinite(reverse) or reverse <= 0):
                raise ValueError(ref+' 外部回灌反压应为正数，仅适用于输入或输出防反管')
            entry['reverse_test_V'] = float(reverse)
        if 'model_evidence' in item:
            from model_credibility import normalize_evidence
            entry['model_evidence'] = normalize_evidence(item['model_evidence'])
        result['items'][ref] = entry
    return result


def blocking_ref(ref):
    return ref in ('D_IN', 'D_OUT') or ref.startswith('D_B') and ref[3:].isdigit()


def component_registry(p, res=None, *, _rails=None):
    """Active physical/reference designators only; no solve, no virtual loads.

    Retired topology/output drafts are kept in saved items but not displayed or
    checked. Multi-output capacitors/rectifiers have independent identities.
    """
    if p.get('topology') == 'LLC':
        from llc_symbols import llc_component_rows
        return [row for row in llc_component_rows(p) if row['kind'] != 'load']
    rows = []
    from cot_settings import active
    cot = active(p)
    phases = int(p.get('buck_phases', 1)) if cot else 1
    def add(ref, kind, role, value=''):
        rows.append(dict(ref=ref, kind=kind, role=role, values=value))
    add('J1', 'connector', '输入端口')
    add('Q1', 'mos', primary_mos_role(p))
    if not cot or p.get('Rs', 0) > 0:
        add('R_S1', 'resistor', '每相高侧采样电阻' if cot else '主开关采样电阻', f"Rs={p.get('Rs', 0):g} Ω")
    controller = controller_reference(p)
    if controller is not None:
        add(controller['ref'], 'controller', controller['role'], controller['values'])
    topo = p.get('topology')
    isolated = topo in ('FLYBACK', 'QR-FLYBACK', 'ACF-FORWARD')
    if isolated:
        add('T1', 'magnetic', '共享变压器')
    if not isolated or (topo == 'ACF-FORWARD' and not p.get('outputs')):
        add('L1', 'magnetic', '储能/输出电感')
    if cot:
        add('Q2', 'mos', '各相低侧同步 N-MOS')
    elif topo == 'ACF-FORWARD':
        add('Q2', 'mos', '有源钳位 MOS')
        add('C_CL1', 'capacitor', '有源钳位电容')
    from capacitor_banks import bank,output_ref
    for j,_ in enumerate(bank(p,'input'),1):add('C_IN'+str(j),'capacitor','输入电容 '+str(j))
    if p.get('d_in_enable'):
        add('D_IN', 'diode', '输入防反二极管')
    if topo in ('FLYBACK', 'QR-FLYBACK') and p.get('Kc', 0) > 1:
        add('D_SN1', 'diode', 'RCD 钳位二极管')
        add('R_SN1', 'resistor', 'RCD 钳位电阻')
        add('C_SN1', 'capacitor', 'RCD 钳位电容')
    multi_refs = bool(isolated and (p.get('outputs') or p.get('feedback_mode') == 'PSR-MP6005'))
    if multi_refs:
        from isolated_outputs import output_specs
        rails = _rails if _rails is not None else output_specs(p) or [dict(p, id=1)]
    else:
        rails = [dict(p, id=1)]
    for rail in rails:
        i = rail['id']
        label = f'OUT{i} · ' if multi_refs else ''
        add(f'J_O{i}' if multi_refs else 'J2', 'connector', label+'输出端口')
        if not cot:
            add(f'D_O{i}' if multi_refs else 'D1', 'diode', label+'整流/续流二极管')
        for j,_ in enumerate(bank(rail),1):add(output_ref(i,j,multi_refs),'capacitor',label+'输出电容 '+str(j))
        if rail.get('d_out_enable'):
            add(f'D_B{i}' if multi_refs else 'D_OUT', 'diode', label+'输出防反二极管')
        if topo == 'ACF-FORWARD':
            add(f'D_F{i}' if multi_refs else 'D2', 'diode', label+'续流二极管')
            if multi_refs:
                add(f'L_O{i}', 'magnetic', label+'输出电感')
    if isolated and p.get('feedback_mode') == 'PSR-MP6005':
        add('U_PSR', 'controller', 'MP6005 PSR 控制器')
        add('N_A', 'magnetic', '辅助采样绕组（T1 内部，不独立计件）')
        for ref in ('R_FBH', 'R_FBL', 'R_REG', 'R_COMP'):
            add(ref, 'resistor', 'MP6005 '+ref)
        for ref in ('C_COMP', 'C_POLE'):
            add(ref, 'capacitor', 'MP6005 '+ref)
    elif isolated and p.get('outputs'):
        add('U_FB', 'block', '主反馈通路（模块参考，非展开 BOM）')
    if cot:
        for row in rows:
            if row['ref'] in ('Q1', 'Q2', 'L1', 'R_S1'):
                row['quantity'] = phases
    if res:
        from topology_diagram import topology_components
        mapped = {x['ref']: x for x in topology_components(p, res['op'])}
        for row in rows:
            row['values'] = mapped.get(row['ref'], {}).get('values', row['values'])
    return rows


def rule_for(config, key):
    if key in CURRENT_RULES:
        return dict(key=key, label=CURRENT_RULES[key], factor=1.,
                    source='器件 BOM 填写的适用电流限值', custom=False)
    spec = RULES[key]
    custom = key in config['overrides']
    ratio = config['overrides'].get(key, spec[1 if config['zone'] == 'I' else 2])
    return dict(key=key, label=spec[0], factor=ratio,
                source=('自定义：'+config['override_reason']) if custom else SOURCE+' / '+spec[3], custom=custom)


def _finite(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _input_cap_voltage(p, res):
    """DC + spectral input-bank ripple; no start-up/surge or wiring spikes."""
    import numpy as np
    wf = res['wf']
    x = np.asarray(wf['i_cin'], float)
    f = np.fft.rfftfreq(len(x), float(wf['t'][1]-wf['t'][0]))[1:]
    w = 2*np.pi*f
    caps = res['capacitors']['input']['caps']
    admittance = sum(1/(c['ESR']+1j*(w*c['ESL']-1/(w*c['C']))) for c in caps)
    spectrum = np.zeros(len(f)+1, complex)
    spectrum[1:] = np.fft.rfft(x-x.mean())[1:]/admittance
    return abs(float(res['op'].get('V_in_bus',res['op']['V_in'])))+float(np.max(np.abs(np.fft.irfft(spectrum, n=len(x)))))


def _clamp_diode_current(op):
    """Cycle-average and peak current from the existing RCD diode models."""
    import numpy as np
    clamp = op.get('clamp') or {}
    coupled = op.get('coupled_solution')
    if coupled is not None and coupled.get('i_clamp') is not None:
        current = np.maximum(coupled['i_clamp'], 0.)
        return (float(np.trapezoid(current, coupled['t']) / op['Ts']), float(np.max(current)),
                '耦合绕组周期解的理想定压钳位二极管电流，未含恢复与寄生振铃。')
    if clamp.get('model') == 'nominal_leakage_envelope':
        if clamp['t_pulse'] >= (1. - op['D']) * op['Ts']:
            return None, None, '漏感复位超出关断区间，快速钳位模型不适用于该工况。'
        peak = clamp['I_clamp_start']
        return (.5 * peak * clamp['t_decay'] / op['Ts'], peak,
                '快速钳位模型的三角形二极管脉冲，未含恢复与寄生振铃。')
    return None, None, '该工况缺少钳位二极管电流模型。'


def stress_map(p, res):
    """(designator,metric) -> model value/note, no fabricated missing stress."""
    import numpy as np
    from semiconductor import device_stress
    from switching_stress import rectifier_prediction
    op = res['op']
    data = {}
    def put(ref, key, val, note=''):
        data[(ref, key)] = (_finite(val), note)

    def mos_current(ref, stress, note):
        put(ref, 'current_rms', stress.get('I_rms'), note)
        put(ref, 'current_peak', stress.get('I_pk'), note)

    def diode_current(ref, average, peak, note, peak_note=None):
        put(ref, 'current_avg', average, note)
        put(ref, 'current_peak', peak, peak_note or note)

    def blocking_output_current(ref, rail_op):
        diode_current(ref, rail_op.get('I_out'), None, '防反管后端口的稳态负载电流。',
                      '防反管的瞬态正向峰值未单独求解。')

    if p.get('d_in_enable'):
        input_current = op.get('I_in_avg')
        if input_current is None and 'i_in' in res['wf']:
            input_current = float(np.mean(res['wf']['i_in']))
        diode_current('D_IN', input_current, None, '稳态输入源平均电流，输入电容周期净电荷为零。',
                      '输入电源、布线与输入电容间的峰值分流、上电浪涌未单独求解。')
    if p.get('topology') == 'LLC':
        llc = op.get('llc') or {}
        s = device_stress(op)
        for index in range(1, 5 if p.get('llc_bridge') == 'full' else 3):
            put(f'Q{index}', 'voltage', llc.get('switch_peak_V', op.get('V_sw_max')),
                'LLC 稳态阻断电压；布局引起的寄生尖峰须在开关仿真或样机核对。')
            mos_current(f'Q{index}', s['switch'], 'LLC 半周对称周期解的单颗 MOS 沟道电流。')
        for index in range(1, 5):
            put(f'D{index}', 'voltage', llc.get('rectifier_reverse_peak_V', op.get('V_d_max')),
                'LLC 全桥整流的稳态反压峰值。')
            diode_current(f'D{index}', s['diode']['I_avg'], s['diode']['I_pk'],
                          'LLC 全桥整流的单颗二极管正向电流，按完整开关周期统计。')
        if p.get('d_out_enable'):
            blocking_output_current('D_OUT', op)
        put('C_R', 'voltage', llc.get('cr_peak_V'),
            '谐振电容绝对峰值，包含半桥直流偏置。')
        put('C_R', 'ripple', llc.get('ir_rms_A'),
            '串联谐振电流有效值；额定电流须按实际频率和温度核对。')
        for side, prefix in (('input', 'C_IN'), ('output', 'C_O')):
            wf = res['wf']
            voltage = (_input_cap_voltage(p, res) if side == 'input' else
                       float(np.max(np.abs(wf['vcap'] if 'vcap' in wf else wf['vout']))))
            for i, cap in enumerate(res.get('capacitors', {}).get(side, {}).get('caps', []), 1):
                put(f'{prefix}{i}', 'voltage', voltage, '稳态端电压包络。')
                put(f'{prefix}{i}', 'ripple', cap['total'], '本颗电容分流 RMS。')
        return data
    s = device_stress(op)
    edges = {edge['ref'].split('（', 1)[0]: edge
             for edge in (op.get('parasitics') or {}).get('edges', [])}
    c = op.get('clamp') or {}
    for ref, key in [('Q1', 'switch'), ('Q2', 'auxiliary')]:
        if key not in s:
            continue
        mos_current(ref, s[key],
                    'COT 各相单颗 MOS 中的最高模型电流。' if op.get('cot') else '功率级模型的单颗 MOS 稳态电流。')
        plateau = s[key].get('V_block', s[key]['V_max'])
        put(ref, 'voltage', plateau,
            s[key].get('blocking_voltage_note', '模型稳态阻断平台，不含未建模寄生振铃。'))
        edge = edges.get(ref)
        if edge and edge['peak'] > plateau:
            put(ref, 'peak_regular', max(edge['peak'], c.get('V_peak', plateau)),
                '采用局部换流与钳位模型中的较高峰值。按稳态因数检查。')
        elif ref == 'Q1' and c and c.get('V_peak', plateau) > plateau:
            width = c.get('t_pulse')
            narrow = width is not None and 0 < width < min(1e-6, op['Ts']/50)
            put(ref, 'spike' if narrow else 'peak_regular', c.get('V_peak'),
                ('模型尖峰宽度 <min(1µs,Ts/50)。' if narrow else '按稳态因数检查。')+'样机复测尖峰与脉宽。')
        elif op['topology'] == 'ACF-FORWARD' and s[key]['V_max'] > plateau:
            put(ref, 'peak_regular', s[key]['V_max'],
                '周期模型峰值，按稳态因数检查。' if op.get('acf_solution') else
                '按钳位隆起和设定裕量估算选型包络，按稳态因数检查。')
        else:
            put(ref, 'spike', None, '无可用于窄尖峰放宽因数的已验证包络/宽度。')
    sense = res.get('P_sense')
    if sense is not None and op.get('cot'):
        sense /= op['cot']['phases']
    put('R_S1', 'power', sense, '单个采样电阻平均耗散 I_rms²·Rs。脉冲功率及热态额定另行核对。')
    if p.get('topology') in ('FLYBACK', 'QR-FLYBACK') and p.get('Kc', 0) > 1:
        put('R_SN1', 'power', res.get('P_rcd'), '同一钳位模型的平均电阻耗散；脉冲功率仍须按厂家曲线复核。')
        if c and c.get('V_clamp') is not None:
            from flyback_clamp import rcd_components, capacitor_ripple_bound
            rc = rcd_components(op,p)
            ceiling = rc['V_clamp'] + rc['dV_clamp']
            put('C_SN1', 'voltage', ceiling, '直流钳位电压加整段 Q/C 纹波上界。')
            put('C_SN1', 'ripple', capacitor_ripple_bound(op) if rc['C_snub'] > 0 else None,
                '理想并联 RC，按钳位二极管脉冲交流分量的 RMS 上界初筛。')
            put('D_SN1', 'voltage', op.get('V_in_bus',op['V_in']) + ceiling,
                '主开关导通时漏极按 0 V，母线加钳位电容电压上界，寄生振铃另核。')
        diode_current('D_SN1', *_clamp_diode_current(op))
    if p.get('topology') == 'ACF-FORWARD':
        put('C_CL1', 'voltage', op['V_clamp'] + op['V_clamp_hump'], '钳位电容直流与纹波峰值之和。')
        put('C_CL1', 'ripple', op.get('I_clamp_rms'), '钳位电流 RMS，未含未建模振铃。')
    vi = _input_cap_voltage(p, res)
    for i, cap in enumerate(res.get('capacitors', {}).get('input', {}).get('caps', []), 1):
        put('C_IN'+str(i), 'voltage', vi, '输入直流+稳态频谱纹波包络，不含启动、浪涌/线缆尖峰。')
        put('C_IN'+str(i), 'ripple', cap['total'], '本颗电容复阻抗分流后的 RMS；额定能力须按频率/温度修正。')
    multi = bool(p.get('outputs') or p.get('feedback_mode') == 'PSR-MP6005')
    rails = res.get('outputs') or [dict(id=1, op=op, capacitors=res['capacitors'])]
    for rail in rails:
        i, rop = rail['id'], rail['op']
        rs = device_stress(rop)
        rect = f'D_O{i}' if multi else 'D1'
        reverse_basis = ('含局部换流峰值' if rect in edges else
                         '周期模型峰值' if op.get('acf_solution') else '未考虑寄生尖峰')
        if 'diode' in rs:
            estimate = rectifier_prediction(op,i)
            peak = _finite(estimate.get('peak_V')) if estimate.get('status') == 'estimated' else None
            if peak is not None:
                put(rect, 'voltage', max(rs['diode']['V_max'],peak),
                    '局部换流首峰与功率级包络取较高值。启动、负载阶跃及其余峰值按开关仿真核对。')
            else:
                put(rect, 'voltage', rs['diode']['V_max'], reverse_basis + '，样机复测。')
            diode_current(rect, rs['diode']['I_avg'], rs['diode']['I_pk'], '本路整流/续流二极管的稳态正向电流。')
        if 'freewheel' in rs:
            freewheel = f'D_F{i}' if multi else 'D2'
            put(freewheel, 'voltage', rs['freewheel']['V_max'],
                ('周期模型峰值' if op.get('acf_solution') else '未考虑寄生尖峰') + '，样机复测。')
            diode_current(freewheel, rs['freewheel']['I_avg'], rs['freewheel']['I_pk'],
                          '本路续流二极管的稳态正向电流。')
        # Blocking reverse voltage depends on external back-feed conditions.
        blocking = f'D_B{i}' if multi else 'D_OUT'
        put(blocking, 'voltage', None, '防反二极管需外部反接/回灌最大电压，不能用正向输出电压代替。')
        blocking_output_current(blocking, rop)
        wf = res['wf']['outputs'][i-1] if res.get('outputs') else res['wf']
        peak = float(np.max(np.abs(np.asarray(wf.get('vcap',wf['vout']))+np.asarray(wf.get('v_esl', 0.)))))
        for j, cap in enumerate(rail['capacitors']['output']['caps']):
            from capacitor_banks import output_ref
            ref = output_ref(i,j+1,multi)
            put(ref, 'voltage', peak, '防反管前电容端直流+已建模纹波/ESL；不含启动过冲和跨负载最坏值。')
            put(ref, 'ripple', cap['total'], '本颗电容分流 RMS；额定能力须按实际频率/温度修正。')
    put('D_IN', 'voltage', None, '输入防反器件的外部反接/回灌电压未定义，需另行核定。')
    return data


def evaluate_components(p, res=None, *, checks_only=False, _rails=None):
    """Resolve the same stress checks, optionally skipping display-only fields."""
    config = normalize_management(p.get('component_management'))
    data = stress_map(p, res) if res else {}
    rows, checks = [], []
    # res adds topology drawing labels only. Electrical data comes from
    # stress_map above in both paths, including per-designator ratings.
    for component in component_registry(p, None if checks_only else res, _rails=_rails):
        ref, kind = component['ref'], component['kind']
        item = config['items'].get(ref, {})
        row = {} if checks_only else dict(component, **{key:copy.deepcopy(item.get(key)) for key in (*TEXT_FIELDS, *RATING_FIELDS, 'capacitor_type')})
        if blocking_ref(ref):
            row['reverse_test_V'] = item.get('reverse_test_V')
            if res and row['reverse_test_V'] is not None:
                data[ref,'voltage'] = (row['reverse_test_V'], '指定外部反接或回灌工况的两端最大反压，独立于正常稳态。')
        row['quantity'] = component.get('quantity', 0 if kind == 'block' or ref == 'N_A' else 1)
        row_checks = []
        def check(metric, rule_key, rating_key, unit, actual_key=None, note=''):
            rule = rule_for(config, rule_key)
            actual, extra = data.get((ref, actual_key or metric), (None, '该项应力未建模/尚未计算。'))
            rating = item.get(rating_key)
            limit = rating*rule['factor'] if rating is not None and rule['factor'] is not None else None
            state = 'undefined' if actual is None or limit is None else 'pass' if actual <= limit+1e-12*max(1.,limit) else 'review'
            missing = []
            if rating is None: missing.append('缺少额定值')
            if rule['factor'] is None: missing.append('无适用规则，请选电容类型或设定有依据的自定义规则')
            entry = dict(id='bom_'+ref+'_'+metric, ref=ref, name=ref+' '+rule['label'], metric=metric,
                value=actual, rating=rating, factor=rule['factor'], limit=limit, unit=unit,
                utilization=actual/rating if actual is not None and rating else None,
                margin=limit-actual if actual is not None and limit is not None else None,
                state=state, pass_=state=='pass', comparison='<=', source=rule['source'],
                note='；'.join(x for x in [*missing, extra, note] if x))
            row_checks.append(entry)
        if kind == 'mos':
            check('voltage', 'mos_voltage', 'voltage_V', 'V')
            regular = (ref, 'peak_regular') in data
            check('peak', 'mos_voltage' if regular else 'mos_spike', 'voltage_V', 'V', 'peak_regular' if regular else 'spike')
            check('current_rms', 'mos_current_rms', 'current_rms_A', 'A',
                  note='填写实际散热与结温条件下允许的 RMS 电流。')
        elif kind == 'diode':
            check('voltage', 'diode_voltage', 'voltage_V', 'V')
            check('current_avg', 'diode_current_avg', 'current_avg_A', 'A',
                  note='填写实际散热、温度和波形条件下允许的正向平均电流。')
            # Explicit open item: a steady-state pass is not a spike sign-off.
            row_checks.append(dict(id='bom_'+ref+'_spike',ref=ref,name=ref+' 尖峰反压',metric='spike',
                value=None,rating=item.get('voltage_V'),factor=None,limit=None,unit='V',utilization=None,margin=None,
                state='undefined',pass_=False,comparison='<=',source=SOURCE+' / 表1!B58',
                note='寄生尖峰/宽度未建模，需样机实测，不可据稳态通过项判器件全部通过。'))
        elif kind == 'capacitor':
            ctype = item.get('capacitor_type', 'unknown')
            ctype = ctype if ctype in ('electrolytic','mlcc','film') else 'other'
            check('voltage', ctype+'_voltage', 'voltage_V', 'V')
            check('ripple', ctype+'_ripple', 'ripple_A', 'A')
        elif kind == 'resistor':
            check('power', 'resistor_power', 'power_W', 'W')
        if kind in ('mos', 'diode') and item.get('current_peak_A') is not None:
            check('current_peak', kind+'_current_peak', 'current_peak_A', 'A',
                  note='填写适用温度、脉宽、占空比和重复频率的峰值限值。单次浪涌额定不适用于此项。')
        checks.extend(row_checks)
        if checks_only:
            continue
        missing = [label for key,label in [('manufacturer','厂家'),('model','型号'),('package','封装')] if not item.get(key)]
        row['identity_missing'] = missing
        row['checks'] = row_checks
        row['state'] = ('review' if any(c['state']=='review' for c in row_checks) else
                        'undefined' if missing or any(c['state']=='undefined' for c in row_checks) else
                        'pass' if row_checks else 'na')
        row['status'] = STATUS[row['state']]
        rows.append(row)
    if checks_only:
        return dict(checks=checks)
    active = {r['ref'] for r in rows}
    from model_credibility import grades
    grades(p, rows, config['items'])
    return dict(version=1, zone=config['zone'], source=SOURCE, note=SOURCE_NOTE, rows=rows, checks=checks,
                counts={s:sum(c['state']==s for c in checks) for s in STATUS},
                inactive_refs=sorted(set(config['items'])-active),
                scope='核查范围为本工况的关键功率器件。')


def stress_groups(data):
    """Group the report projection while keeping full per-device API evidence."""
    groups = []
    for kind, title in (('mos', 'MOS 应力与降额'), ('diode', '二极管应力与降额'),
                        ('capacitor', '电容应力与降额'), ('resistor', '电阻功耗与降额')):
        checks = [check for row in data['rows'] if row['kind'] == kind
                  for check in row.get('checks', [])
                  if not ((kind == 'diode' and check['metric'] == 'spike') or
                          (kind == 'mos' and check['metric'] == 'peak' and check['value'] is None))]
        if checks:
            groups.append(dict(kind=kind, title=title, checks=checks))
    return groups


def rating_text(row):
    parts = []
    for key, label, unit in [('voltage_V', 'Vds' if row['kind']=='mos' else 'Vrrm' if row['kind']=='diode' else '耐压', 'V'),
                             ('current_rms_A','允许 RMS','A'),('current_avg_A','允许正向平均','A'),
                             ('current_peak_A','允许重复峰值','A'),
                             ('ripple_A','纹波能力','A'),('power_W','额定功率','W')]:
        if row.get(key) is not None:
            parts.append(f'{label}={row[key]:g}{unit}')
    return '；'.join(parts) or '额定值待补充'


def compact_projection(data, *, with_row_checks=False):
    """Wire format has one owner per detailed check, not three copies per row.

    Summaries already carry canonical checks; the browser detail projection
    owns rich per-row evidence. Avoid copying the flat/row check lists twice.
    """
    result = {key:value for key,value in data.items() if key != 'checks'}
    if not with_row_checks:
        result['rows'] = [{k:v for k,v in row.items() if k != 'checks'} for row in data['rows']]
    return result


def check_text(check):
    def v(x): return '—' if x is None else f'{x:.4g}{check["unit"]}'
    ratio = '—' if check['utilization'] is None else f'{check["utilization"]:.1%}'
    factor = '未定义' if check['factor'] is None else f'{check["factor"]:.0%}'
    return f'{check["name"]}：{v(check["value"])} / 额定 {v(check["rating"])}，使用率 {ratio}，限值 {factor}×额定={v(check["limit"])}，{STATUS[check["state"]]}'
