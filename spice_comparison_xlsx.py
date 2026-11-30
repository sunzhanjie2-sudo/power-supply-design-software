"""Excel projection of the recorded circuit simulation comparison."""

import math
from pathlib import Path

import numpy as np

from engineering_workbook import band, index, note, page, picture, table, verdict
from report_docx import TOPOLOGY, _chart
from spice_analysis import minimum_phase_margin
from spice_black_box import PHASE_MARGIN_RULE, fra_phase_margin, phase_margin_conclusion
from spice_box_figures import (draw_excitation_ramps, draw_line_load, draw_load_step, draw_startup_currents,
                               input_source_comparison, overlay_startup, startup_current_channels,
                               white_sections, white_startup_sections)
from spice_comparison_report import (_case_label, _component_subject,
                                     _full_band_q1_current, simulation_summary)
from xlsx_report_writer import save_workbook


def _value(value, scale=1):
    return float(value)*scale if isinstance(value, (int, float)) and math.isfinite(value) else '—'


def _plot(sheet, row, draw, caption, height=3.6):
    return picture(sheet,row,_chart((9.2,height),draw),caption)


def _finish(axes, xlabel):
    for axis in np.atleast_1d(axes).ravel():
        axis.grid(alpha=.2)
        if axis.get_legend_handles_labels()[0]:
            axis.legend(fontsize=8)
    np.atleast_1d(axes).ravel()[-1].set_xlabel(xlabel)


def _startup_plot(fig, data, pair=None):
    t = np.asarray(data['time'])*1000
    axes = fig.subplots(2,1,sharex=True)
    for signal, values in data.items():
        if signal.startswith('v(out') and len(values)==len(t):
            axes[0].plot(t,values,label=signal[2:-1].upper(),lw=1.25)
    overlay_startup(axes[0],pair)
    for signal, label in (('v(ss)','软启动 SS'),('v(fault)','保护 FAULT'),('v(en)','使能 EN'),('v(ref)','参考电压')):
        if signal in data and len(data[signal])==len(t):
            axes[1].plot(t,data[signal],label=label)
    axes[0].set_ylabel('端口输出 / V')
    axes[1].set_ylabel('控制电平 / V')
    _finish(axes,'时间 / ms')


def _ripple_plot(fig, data):
    time = np.asarray(data['time'])
    a = fig.subplots()
    for name, values in data.items():
        if name.startswith('v(out') and len(values)==len(time):
            y = np.asarray(values)
            average = np.trapezoid(y,time)/(time[-1]-time[0])
            a.plot((time-time[0])*1e6,(y-average)*1000,label=name[2:-1].upper())
    a.set_ylabel('去直流纹波 / mV')
    _finish(a,'相对时间 / µs')


def _loop_plot(fig, sources):
    axes = fig.subplots(2,1,sharex=True)
    for label, data in sources:
        loop = data.get('loop') or {}
        if all(loop.get(k) for k in ('f','db','phase')):
            for axis, field in zip(axes,('db','phase')):
                axis.semilogx(loop['f'],loop[field],label=label,lw=1.2)
    axes[0].set_ylabel('幅值 / dB')
    axes[1].set_ylabel('相位 / °')
    axes[0].axhline(0,color='.55',ls=':',lw=.7)
    axes[1].axhline(-180,color='.55',ls=':',lw=.7)
    _finish(axes,'频率 / Hz')


def _step_plot(fig, design):
    axes = fig.subplots(2,1,sharex=True)
    for axis, direction, side in zip(axes,('10%→90%','90%→10%'),('rise','fall')):
        result = design[side]
        axis.plot(np.asarray(design['time_s'])*1000,design[side+'_voltage_V'],label=direction,lw=1.2)
        target, radius = result['final_voltage_V'],result['settling_band_V']
        axis.axhspan(target-radius,target+radius,alpha=.1,color='tab:green',label='计算恢复观察带')
        axis.set_ylabel('反馈输出 / V')
    _finish(axes,'相对跳变时刻 / ms')


def _cross_plot(fig, cross):
    a = fig.subplots()
    data = cross['waveform']
    time = np.asarray(data['time'])*1000
    for key, values in data.items():
        if key!='time' and len(values)==len(time):
            a.plot(time,values,label=key,lw=1.1)
    for row in cross.get('records',()):
        if row.get('end_s') is not None:
            a.axvline(row['end_s']*1000,c='.72',lw=.65)
    a.set_ylabel('端口电压 / V')
    _finish(a,'时间 / ms')


def _case_state(case):
    if not case.get('complete'):
        return '未完成'
    if case.get('fault_test'):
        return '保护试验'
    stable = (case.get('periodicity') or {}).get('stable',case.get('nominal_comparable'))
    if stable is True and case.get('nominal_comparable') is not False:
        return '通过'
    return '待复核' if stable is not None else '证据不足'


def _summary(evidence):
    summary = simulation_summary(evidence)
    cot = evidence.get('cot')
    findings = [] if cot else summary['findings']
    pending = [] if cot else summary['pending']
    settings = evidence.get('settings') or {}
    parameters = evidence.get('parameters') or {}
    failed = False
    for case in evidence.get('cases',()):
        label = _case_label(case,summary['single_label_voltage'])
        if cot:
            from cot_acceptance import assess_case
            assessment = assess_case(case,parameters,fra_requested=bool(settings.get('fra_enabled')))
            failed |= assessment['status']=='fail'
            for row in assessment['rows']:
                if row['status']=='pass':
                    continue
                destination = findings if row['status']=='fail' else pending
                destination.append((label+' · '+row['label'],row.get('note') or row.get('status','')))
            findings.extend((label+' · '+row['metric'],str(row['status'])) for row in case.get('rows',())
                            if row.get('status') in ('偏差待复核','偏差需复核'))
        if case.get('fault_test') or not case.get('complete'):
            continue
        for key,field,name in (('black_box','ports','开机与端口指标'),('white_box','rows','稳态器件应力')):
            sample = case.get(key) or {}
            if not sample.get(field):
                pending.append((label+' · '+name,sample.get('reason') or '缺少记录。'))
        startup = case.get('white_box_startup') or {}
        if not startup.get('complete_window'):
            pending.append((label+' · 启动器件应力',startup.get('reason') or '缺少完整起机窗口。'))
    line = evidence.get('line_load_stability') or {}
    if cot and settings.get('line_load_enabled') and not line.get('complete'):
        pending.append(('线载联合试验',line.get('error') or '未完成。'))
    if cot and not evidence.get('cases'):
        pending.extend(summary['pending'])
    state = 'fail' if failed else 'review' if findings else 'missing' if pending else 'pass'
    summary.update(findings=findings,pending=pending,
        state=state,
        conclusion=('各输入端点已执行的 COT 验收项通过。' if cot else summary['conclusion'])
        if state=='pass' else f'重点复核 {len(findings)} 项，待补数据 {len(pending)} 项。')
    return summary


def _flag(enabled, result, key='complete', *, applicable=True):
    if not applicable:
        return '不适用'
    if not enabled:
        return '未启用'
    if result and result.get(key):
        return '完成'
    return '待复核' if result else '未取得'


def _overview(sheet, evidence, summary, destinations):
    cases = evidence.get('cases') or ()
    settings = evidence.get('settings') or {}
    voltage_statuses = {row.get('status') for case in cases if not case.get('fault_test')
                        for row in (case.get('white_box_startup') or {}).get('rows',())}
    exceed_rating = '超过器件额定电压' in voltage_statuses
    exceed_derating = '超过配置降额限值' in voltage_statuses
    state = 'fail' if exceed_rating or exceed_derating else summary['state']
    exceed_label = ('器件启动应力超额定电压' if exceed_rating else '器件启动应力超降额限值'
                    if exceed_derating else '发现验收超限')
    label = {'fail':exceed_label,'pass':'已取得标称稳态结果',
             'review':'需要工程复核','missing':'证据待补齐'}[state]
    r = verdict(sheet,5,label,summary['conclusion'],state=state)
    case_name = lambda case:_case_label(case,summary['single_label_voltage'])
    nominal = [case for case in cases if not case.get('fault_test')]
    def readings(case):
        m = case.get('measurements') or {}
        ref = case.get('feedback_output',1)
        return (f'OUT{ref}',_value(m.get(f'out{ref}_before')),_value(m.get('frequency_actual'),.001),
                _value(m.get('vds_peak')),_case_state(case))
    r = band(sheet,r,'主要稳态读数')
    metrics = ('主反馈端口','端口电压 / V','开关频率 / kHz','Vds 峰值 / V','稳态判定')
    if len(nominal) in (1,2):
        r = table(sheet,r,('指标',*map(case_name,nominal)),zip(metrics,*map(readings,nominal)),
                  spans=(4,2,2) if len(nominal)==2 else (4,4))
    elif nominal:
        r = table(sheet,r,('工况',*metrics),[(case_name(case),*readings(case)) for case in nominal],
                  spans=(2,1,1,1,1,2),state_col=5)
    else:
        r = note(sheet,r,'未取得标称负载工况。')
    if summary['findings']:
        r = band(sheet,r,'优先复核')
        r = table(sheet,r,('项目','观测与判定'),summary['findings'],
                  spans=(3,5))
    if summary['pending']:
        r = band(sheet,r,'仍待补的证据')
        r = table(sheet,r,('项目','说明'),summary['pending'],spans=(3,5))
    r = band(sheet,r,'试验覆盖')
    coverage = []
    plan = evidence.get('plan') or {}
    for case in nominal:
        startup = case.get('white_box_startup') or {}
        cross = case.get('cross') or {}
        coverage.append((case_name(case),_flag(True,startup,'complete_window'),_case_state(case),
            _flag(True,case.get('load_transient')),
            _flag(settings.get('fra_enabled'),case.get('loop'),'available'),
            _flag(settings.get('cross_enabled'),cross,applicable=(
                not plan.get('cross_skip_reason') and cross.get('supported',True)
                and evidence.get('topology') not in ('BUCK','BOOST')))))
    r = table(sheet,r,('工况','开机波形','满载稳态','双向阶跃','开关 FRA','交叉调整率'),
              coverage,spans=(2,1,1,1,1,2))
    r = note(sheet,r,'线载联合试验 '+_flag(settings.get('line_load_enabled'),evidence.get('line_load_stability'))
             +'。保护试验记录另见「工况与依据」。')
    if summary['comparison_tolerance_pct'] is not None:
        r = note(sheet,r,f"计算与仿真相对偏差复核线为 {summary['comparison_tolerance_pct']:g}%。稳态读数、器件额定及瞬态要求分别判定。")
    index(sheet,r,destinations)


def _black_ports(sheet, cases, case_name):
    from acceptance_ports import REPORT_COLUMNS, report_cells
    r = 5
    for case in cases:
        r = band(sheet,r,case_name(case))
        if case.get('output_acceptance'):
            r = band(sheet, r, '输出规格验收')
            r = table(sheet, r, REPORT_COLUMNS, list(report_cells(case)), spans=(2,1,1,1,1,2))
        if not case.get('complete'):
            r = note(sheet,r,case.get('error') or '运行未完成。')
        ports = (case.get('black_box') or {})
        records = ports.get('ports') or ()
        r = band(sheet,r,'额定负载开机性能')
        if records:
            r = table(sheet,r,('端口','参考 / V','首次 90% / ms','10%→90% / ms','峰值 / V',
                              '过冲 / %','持续入带 / ms'),
                [(f"OUT{x['rail']}",_value(x.get('reference_v')),_value(x.get('t90_s'),1000),
                  _value(x.get('rise_s'),1000),_value(x.get('peak_v')),
                  _value(x.get('peak_above_reference_pct')),_value(x.get('in_band_s'),1000))
                 for x in records],spans=(2,1,1,1,1,1,1))
            r = note(sheet,r,f"从仿真零时刻计时。持续入带指回到参考电压 ±{ports.get('band_pct',2):g}% 后保持到启动窗末。")
        else:
            r = note(sheet,r,'本次未取得原始开机指标。')
        startup = case.get('startup_window') or case.get('startup') or {}
        pairing = case.get('startup_accuracy') or {}
        if pairing.get('available') and pairing.get('scope'):
            r = note(sheet,r,pairing['scope'])
        if startup.get('time'):
            r = _plot(sheet,r,lambda fig:_startup_plot(fig,startup,case.get('startup_accuracy')),
                      '端口启动与软启动／保护状态')
        bias=case.get('qr_bias_supply') or {}
        if bias.get('available'):
            from qr_bias import observation_rows,draw_observation
            r=band(sheet,r,'OUT2 辅助绕组接管 VCC')
            r=note(sheet,r,'接管并维持' if bias['maintained'] and bias['complete'] else '待复核')
            r=table(sheet,r,('偏置供电指标','单位','LTspice'),observation_rows(bias),spans=(4,1,3))
            r=_plot(sheet,r,lambda fig:draw_observation(fig,bias),'VCC 与辅助整流电流',3.8)
        channels = startup_current_channels(case.get('startup_accuracy'))
        if channels:
            r = _plot(sheet,r,lambda fig:draw_startup_currents(fig,channels),'启动电流峰值包络',3.0)
        sense = pairing.get('current_sense') or {}
        if sense.get('available'):
            from spice_box_figures import draw_startup_limit
            r = band(sheet,r,'启动采样与逐周期限流')
            r = table(sheet,r,('指标','单位','设计计算','LTspice'),[
                (entry['metric'],entry['unit'],_value(entry['design']),_value(entry['simulation']))
                for entry in pairing['devices'] if entry['ref']=='CS'],spans=(3,1,2,2))
            r = note(sheet,r,sense['scope'])
            if sense.get('waveform'):
                r = _plot(sheet,r,lambda fig:draw_startup_limit(fig,sense),'启动限流输入峰值附近的三个周期',2.6)
        if not case.get('complete'):
            continue
        m = case.get('measurements') or {}
        r = band(sheet,r,'满载稳压精度与端口纹波')
        out = []
        for port in records:
            rail, reference = port['rail'],port['reference_v']
            expected = next((x.get('design') for x in case.get('rows',())
                             if x['metric'] in (f'OUT{rail} 输出平均电压',f'OUT{rail} 端口平均电压')),None)
            actual = m.get(f'out{rail}_before')
            branch = next((x for x in case.get('branches',()) if x['id']==rail),{})
            pp = (branch.get('simulation_ripple') or {}).get('pp')
            if rail==1 and case.get('phase_table'):
                pp = m.get('out1_pre_ripple')
            ok = bool(ports.get('steady_qualified'))
            deviation = (actual/reference-1)*100 if ok and isinstance(actual,(int,float)) and reference else None
            out.append((f'OUT{rail}',_value(reference),_value(expected),_value(actual),_value(deviation),_value(pp,1000),
                        '通过' if ok else '待复核'))
        if out:
            r = table(sheet,r,('端口','参考 / V','计算 / V','仿真 / V','相对参考 / %','纹波 / mVpp','状态'),
                      out,spans=(2,1,1,1,1,1,1),state_col=6)
        else:
            r = note(sheet,r,'未取得合格的满载端口测量。')
        r = note(sheet,r,'稳压偏差以输出端口参考值为分母。开关模型纹波沿用原测量带宽。')
        if energy:=case.get('qr_turn_on_energy'):
            from qr_spice_analysis import turn_on_energy_note,turn_on_energy_rows
            r=band(sheet,r,'QR 谷底开通能量')
            r=table(sheet,r,('指标','设计计算','用 LTspice 波形估算'),
                    list(turn_on_energy_rows(energy)),spans=(4,2,2))
            r=note(sheet,r,turn_on_energy_note(energy))
        storage = [(row['id'],row['storage_charge']) for row in (case.get('qr_charge_balance') or {}).get('rows', ())
                   if row.get('storage_charge')]
        if storage:
            r = band(sheet,r,'输出电容电荷复核')
            r = table(sheet,r,('输出','起止变化 / nC','电流积分 / nC','积分减起止 / nC','变化／负载 / %'),[
                ('OUT'+str(rail),_value(values['endpoint_C'],1e9),_value(values['integrated_C'],1e9),
                 _value(values['sampling_residual_C'],1e9),_value(values['endpoint_percent'])) for rail,values in storage],
                spans=(1,2,2,2,1))
        w = case.get('switching') or {}
        if len(w.get('time',()))>1 and w['time'][-1]>w['time'][0] and any(s.startswith('v(out') for s in w):
            r = _plot(sheet,r,lambda fig:_ripple_plot(fig,w),'满载稳态局部纹波',2.6)
    if not cases:
        note(sheet,r,'未取得额定负载的开机和稳态记录。')


def _dynamic(sheet, cases, case_name, evidence):
    r = 5
    for case in cases:
        r = band(sheet,r,case_name(case))
        transient = case.get('load_transient') or {}
        response = transient.get('response_by_port') or {}
        events = [x for port in sorted(response,key=int) for x in response[port]] if response else transient.get('events',())
        feedback = transient.get('feedback_output') or case.get('feedback_output',1)
        bias_supply=(case.get('qr') or {}).get('vcc_supply') or {}
        load_note=(transient.get('other_outputs') or '其余路保持记录规定的负载').rstrip('。')
        def rail_label(rail):
            return 'OUT2 VCC · 观测' if bias_supply.get('mode')=='auxiliary' and rail==2 else f'OUT{rail}'
        if events:
            r = table(sheet,r,('端口 · 负载跳变','阶跃前 / V','最低 / V','最高 / V','压降 / mV','过冲 / mV','入带时间 / ms'),
                [(f"{rail_label(x['rail'])} · {x['before']:.0%}→{x['after']:.0%}",_value(x.get('before_v')),
                  _value(x.get('min_v')),_value(x.get('max_v')),_value(x.get('droop_v'),1000),
                  _value(x.get('overshoot_v'),1000),_value(x.get('recovery_s'),1000)) for x in events],
                spans=(2,1,1,1,1,1,1))
            r = note(sheet,r,f'OUT{feedback} 为激励端口。{load_note}。'
                "相对阶跃前均值读压降与过冲。"
                f"恢复观察带为参考电压 ±{transient.get('band_pct',2):g}%。「—」表示没有合格的入带时间读数。")
        else:
            r = note(sheet,r,transient.get('error') or transient.get('reason') or '未取得独立阶跃记录。')
        wave = transient.get('waveform') or {}
        if wave.get('time') and wave.get('voltage'):
            r = _plot(sheet,r,lambda fig:draw_load_step(fig,transient),'实际双向阶跃与各路响应',4.15)
        design = transient.get('design_step') or {}
        if design.get('available'):
            r = band(sheet,r,'反馈路平均模型响应')
            r = table(sheet,r,('方向','压降 / mV','过冲 / mV','±入带 / mV','入带时间 / ms'),
                [(label,_value(d.get('droop_V'),1000),_value(d.get('overshoot_V'),1000),
                  _value(d.get('settling_band_V'),1000),_value(d.get('settling_s'),1000))
                 for label,d in (('10%→90%',design['rise']),('90%→10%',design['fall']))],spans=(2,1,1,2,2))
            r = note(sheet,r,'平均模型使用末级反馈端口的恒流阶跃。开关仿真使用网表中的负载与动作时序。')
            if design.get('time_s'):
                r = _plot(sheet,r,lambda fig:_step_plot(fig,design),'平均模型双向阶跃')
    r = band(sheet,r,'线载联合动态稳定度')
    line = evidence.get('line_load_stability') or {}
    if line.get('complete'):
        voltages = line.get('line_plateaux_V') or line.get('voltages') or ()
        state = ('观察窗内触发保护' if line.get('protection') else '观察窗内未触发保护'
                 if line.get('protection') is False else '未保存保护信号')
        r = note(sheet,r,'输入平台 '+' → '.join(f'{value:g} V' for value in voltages)+'。'+state+'。')
        schedule = {s['rail']:s for s in line.get('schedule',())}
        r = table(sheet,r,('输出','负载范围','每档停留 / ms','最低 / V','最高 / V'),
            [(f"OUT{x['rail']}",f"{schedule[x['rail']]['low_fraction']:.0%} ↔ {schedule[x['rail']]['high_fraction']:.0%}"
              if x['rail'] in schedule else '—',_value(schedule.get(x['rail'],{}).get('dwell_ms')),
              _value(x.get('min_V')),_value(x.get('max_V'))) for x in line.get('rows',())],
            spans=(2,2,2,1,1))
    else:
        r = note(sheet,r,line.get('error') or ('配置已启用，未取得合格试验结果。'
                 if (evidence.get('settings') or {}).get('line_load_enabled') else '本次未启用。'))
    line_wave = line.get('waveform') or {}
    if line_wave.get('time') and line_wave.get('input_V'):
        _plot(sheet,r,lambda fig:draw_line_load(fig,line_wave),'实际线载联合试验')


def _loop_cross(sheet, cases, case_name, settings):
    r = 5
    for case in cases:
        r = band(sheet,r,case_name(case))
        loop = case.get('loop') or {}
        r = band(sheet,r,'额定负载开关环路 FRA')
        sources = [(label,loop.get(key) or {}) for label,key in (
            ('设计计算','design'),('仿真点重建','measured_reconstruction'),('LTspice FRA','simulation'))]
        data = [source.get('loop') or {} for _,source in sources]
        metrics = [(label,[item.get(key) for item in data]) for label,key in (
            ('穿越频率 / Hz','fc'),('所选穿越相位裕度 / °','pm'),('增益裕度 / dB','gm_db'))]
        metrics.insert(2, ('最小相位裕度 / °', list(map(minimum_phase_margin,data))))
        if any(value is not None for _,values in metrics for value in values):
            rows = [(name,*map(_value,vals)) for name,vals in metrics]
            rows.append(('FRA 相位裕度验收','—','—',phase_margin_conclusion(fra_phase_margin(loop))))
            r = table(sheet,r,('指标',*(s[0] for s in sources)),
                rows,spans=(2,2,2,2))
        status = _flag(settings.get('fra_enabled'),loop,'available')
        if status=='完成':
            msg = 'FRA 注入通过本次复核。'
        elif status=='未启用':
            msg = '本次未启用开关 FRA。'
        else:
            msg = loop.get('error') or '未取得合格的开关 FRA 结果。'
        r = note(sheet,r,msg+' '+PHASE_MARGIN_RULE+' 未覆盖相位交越时，增益裕度留空位。')
        if any((d.get('loop') or {}).get('f') for _,d in sources):
            r = _plot(sheet,r,lambda fig:_loop_plot(fig,sources),'设计计算、工作点重建与实际注入的开环响应')
        check = loop.get('amplitude_check') or {}
        if check.get('f'):
            r = table(sheet,r,('半幅复核频率 / Hz','Δ幅值 / dB','Δ相位 / °'),
                list(zip(check['f'],check['db_error'],check['phase_error'])),spans=(4,2,2))
        r = band(sheet,r,'负载角点及交叉调整率')
        cross = case.get('cross') or {}
        envelopes = cross.get('summary') or {}
        records = cross.get('records') or ()
        designs = {d['id']:d for d in envelopes.get('design',())}
        if envelopes.get('simulation'):
            rows = []
            for actual in envelopes['simulation']:
                rail = actual['id']
                estimate = designs.get(rail,{})
                fixed_load = {}
                for record in records:
                    loads = tuple(record.get('powers') or ())
                    if record.get('settled') and record.get('simulation') is not None and len(loads)>=rail:
                        fixed_load.setdefault((record.get('V_in'),loads[rail-1]),set()).add(loads)
                comparable = any(len(v)>1 for v in fixed_load.values())
                rows.append((f'OUT{rail}',_value(estimate.get('V_min')),_value(estimate.get('V_max')),
                    _value(actual.get('V_min')),_value(actual.get('V_max')),
                    _value(estimate.get('cross_only_pct')) if comparable and estimate.get('complete') else '—',
                    _value(actual.get('cross_only_pct')) if comparable else '无同载配对',
                    '完整' if estimate.get('complete') and actual.get('complete') else '部分'))
            r = table(sheet,r,('输出','计低 / V','计高 / V','仿低 / V','仿高 / V','计交叉 / %','仿交叉 / %','覆盖'),rows,state_col=7)
        if records:
            counts = (cross.get('total_cases',len(records)),len(records),sum(bool(x.get('settled')) for x in records))
            r = note(sheet,r,'计划角点 %d，已记录 %d，末段收敛 %d。交叉变化固定本路负载及输入电压。'%counts)
            powers = lambda vals:' / '.join(f'{x:.5g}' if isinstance(x,(int,float)) and math.isfinite(x) else '—'
                                           for x in vals) if vals is not None else '未取得'
            r = table(sheet,r,('角点','负载 / W','计算端口 / V','仿真端口 / V','角点状态'),
                [(x['id'],powers(x.get('powers')),powers(x.get('design')),powers(x.get('simulation')),
                  '收敛' if x.get('settled') else (x.get('error') or '未收敛')) for x in records],
                spans=(1,2,2,2,1),state_col=4)
        status = _flag(settings.get('cross_enabled'),cross,applicable=cross.get('supported',True))
        r = note(sheet,r,'覆盖 '+status+'。'+str(cross.get('error') or cross.get('note') or ''))
        if (cross.get('waveform') or {}).get('time'):
            r = _plot(sheet,r,lambda fig:_cross_plot(fig,cross),'原始角点扫描中的端口电压',3.0)
    if not cases:
        note(sheet,r,'未取得额定运行对应的环路或负载角点记录。')


def _white_status(text):
    if text in ('超过器件额定电压','超过配置降额限值'):
        return text,'fail'
    if text.startswith('超过') or '待复核' in text or '待稳态' in text:
        return text,'review'
    if text.startswith('未超过') or text.startswith('满足'):
        return text,'pass'
    if '缺' in text or '未取得' in text or '未配置' in text:
        return text,'missing'
    return text,'na'


def _white(sheet, cases, case_name, flyback, *, startup):
    from qr_spice_analysis import excitation_ramps

    r = 5
    renderer = white_startup_sections if startup else white_sections
    for case in cases:
        r = band(sheet,r,case_name(case))
        raw = case.get('white_box_startup' if startup else 'white_box') or {}
        for title,headers,rows,description,draw in renderer(case,flyback_ramp=flyback):
            r = band(sheet,r,title)
            if rows and startup:
                source = raw.get('qr_peak_detail',{}) if title.startswith('Q1 漏源峰值') else raw
                raw_by_name = {x['ref']+' '+x['metric']:x for x in source.get('rows',())}
                typed = []
                for label,*_ in rows:
                    x = raw_by_name[label]
                    status,state = _white_status(x.get('status',''))
                    typed.append((label,x['unit'],_value(x.get('simulation')),
                                  _value(x.get('time_s'),1000),_value(x.get('rating')),
                                  _value(x.get('limit')),status,state))
                r = table(sheet,r,(*headers,'级别'),typed,state_col=7)
            elif rows:
                raw_by_name = {x['metric']:x for x in raw.get('rows',())}
                typed = []
                for label,*_ in rows:
                    x = raw_by_name[label]
                    status,state = _white_status(x.get('status',''))
                    typed.append((label,x['unit'],_value(x.get('design')),_value(x.get('simulation')),
                                  _value(x.get('delta_percent')),status,state,x.get('scope','')))
                r = table(sheet,r,('器件与指标','单位','设计计算','LTspice 仿真','偏差 / %','判定说明','级别','测量说明'),
                          typed,state_col=6)
            if description:
                r = note(sheet,r,description)
            if draw:
                r = _plot(sheet,r,draw,title,4.05 if startup else 3.55)
        if flyback:
            if startup:
                ramp = case.get('startup_excitation') or {}
            else:
                ramp = excitation_ramps(case.get('switching') or {},case.get('controller') or {})
            r = band(sheet,r,'Q1 导通励磁电流爬升')
            if ramp.get('available'):
                r = table(sheet,r,('峰值 / A','前沿排除 / ns','观察段数'),[(
                    _value(ramp.get('peak_A')),_value(ramp.get('blank_s'),1e9),len(ramp.get('segments',())))],spans=(3,3,2))
                r = note(sheet,r,'原边绕组 I(LP) 按门极有效导通分段，排除前沿振铃，保留正常励磁斜率。')
                r = _plot(sheet,r,lambda fig:draw_excitation_ramps(fig,ramp),'从门极开通计时的原边电流',2.7)
            else:
                r = note(sheet,r,ramp.get('reason') or '未取得对应绕组电流短窗。')
        if not startup:
            input_scope, input_rows = input_source_comparison(case)
            if input_rows:
                r = band(sheet,r,'输入源电流与分流边界')
                r = note(sheet,r,input_scope)
                r = table(sheet,r,('指标','单位','独立计算','LTspice'),[
                    (row['metric'],row['unit'],_value(row['design']),_value(row['simulation'])) for row in input_rows],
                    spans=(3,1,2,2))
            other = [x for x in case.get('rows',()) if _component_subject(x['metric']) is None
                     and (not flyback or not _full_band_q1_current(x))]
            if other:
                r = band(sheet,r,'计算与开关仿真对照')
                r = table(sheet,r,('量','单位','计算','仿真','偏差 / %','结论'),
                    [(x['metric'],x.get('unit',''),_value(x.get('design')),_value(x.get('simulation')),
                      _value(x.get('delta_percent')),x.get('status','—')) for x in other],
                    spans=(2,1,1,1,1,2),state_col=5)
    if not cases:
        note(sheet,r,'本次没有可用的标称负载器件探针证据。')


def _draw_stress_timing(fig, ref, scheduled, aligned):
    axes = fig.subplots()
    for trace, label in ((scheduled, '按计算周期开通'), (aligned, '按自然谷底开通')):
        axes.plot(np.asarray(trace['time_s']) * 1e9, trace['voltage_V'], label=label)
    axes.set(title=f'{ref} 整流管反向电压', ylabel='V')
    _finish(axes, '相对各自门极命令 / ns')


def _switching_stress(sheet, cases, case_name):
    from qr_stress_evidence import (dense_observation_rows, draw as draw_stress, draw_dense_observation,
                                   peak_for_comparison, peak_for_derating, prediction_source_label,
                                   rating_observation_source, reverse_components, stress_rows, trace_for_comparison,
                                   voltage_limit_status, draw_whole_rectifier)
    from spice_accuracy import LIMIT_PERCENT

    r = 5
    for case in cases:
        stress = case.get('switching_stress') or {}
        rows = stress_rows(case)
        r = band(sheet,r,case_name(case))
        if not rows:
            r = note(sheet,r,case.get('error') or '未取得此工况的换流尖峰证据。')
            continue
        r = note(sheet,r,stress['status']+'。')
        r = note(sheet,r,stress['scope'])
        setup = case.get('setup') or {}
        measured = case.get('measurements') or {}
        if setup.get('kind') in ('forced_gate_two_pulse','valley_aligned_two_pulse'):
            r = table(sheet,r,('台架温度 / °C','设计关断电流 / A','仿真关断前电流 / A','第二脉冲前 Vds / V'),[
                (_value(setup.get('temperature_C')),_value(setup.get('expected_mos_turnoff_A')),
                 _value(measured.get('q1_pre_turnoff_primary_current_A')),
                 _value(measured.get('q1_pre_second_gate_Vds_V')))])
        entries, limits = [], []
        for row in rows:
            peak_label, simulation, comparison = peak_for_comparison(row)
            state = ('missing' if comparison.get('delta_V') is None else
                     'review' if comparison['status']=='偏差待复核' else 'pass')
            entries.append((row['ref']+'\n'+peak_label,_value(row['prediction'].get('peak_V')),
                _value(simulation),_value(comparison.get('delta_percent')),comparison['status'],state))
            if 'blocking_plateau' in row:
                for part in reverse_components(row):
                    delta = part['delta_percent']
                    state = 'missing' if delta is None else 'review' if abs(delta)>LIMIT_PERCENT else 'pass'
                    verdict = part['reason'] if state=='missing' else '超出 5%' if state=='review' else '符合 5%'
                    entries.append((row['ref']+'\n'+part['label'],_value(part['design']),_value(part['simulation']),
                                    _value(delta),verdict,state))
                entries.append((row['ref']+'\n额定稳态观测最大',None,
                                _value(peak_for_derating(row,include_startup=False)),None,'稳态应力记录','na'))
                if row.get('startup_peak_V') is not None:
                    entries.append((row['ref']+'\n启动观察窗峰值',None,_value(row['startup_peak_V']),
                                    None,'启动应力记录，待同工况计算','na'))
            limit = voltage_limit_status(row)
            state = 'fail' if '超过' in limit else 'missing' if '待补' in limit else 'pass'
            limits.append((row['ref'],_value(peak_for_derating(row)),rating_observation_source(row),
                           _value(row.get('rating_V')),_value(row.get('limit_V')),limit,state))
        r = table(sheet,r,('位号与口径','计算 / V','同口径仿真 / V','偏差 / %','对照判定','级别'),
                  entries,spans=(2,1,1,1,2,1),state_col=5)
        r = table(sheet,r,('位号','观测最大 / V','峰值来源','额定耐压 / V','降额限值 / V','降额判定','级别'),
                  limits,spans=(1,1,1,1,1,2,1),state_col=6)
        r = note(sheet,r,'降额取完整启动观察窗、额定稳态原始窗及已核验加密窗中的最大端子电压。'
                 '整流管阻断平台取导通段 75% 至 90%，首峰超出平台量使用加密复跑的同一周期。')
        if any(row.get('dense_first_crests') for row in rows):
            r = note(sheet,r,'加密同命令首峰取所列周期内偏差最大的一次。首峰时间和波形趋势也逐周期复核。')
        if replay := case.get('qr_dense_replay'):
            r = band(sheet,r,'原厂整流管局部加密')
            r = note(sheet,r,replay['status']+'。'+replay.get('scope',''))
            observations = dense_observation_rows(case)
            if observations:
                r = table(sheet,r,('位号','换流','原采样 / V','加密 / V','最大间隔 / ns','降额校核'),[
                    (row['ref'],row['event_label'],_value(row['original_V']),_value(row['peak_V']),
                     _value(row['sample_gap_ns']),row['verdict']) for row in observations],spans=(1,1,1,1,2,2))
                for row in observations:
                    if row['trace'] and row['event']=='turn_off':
                        r = _plot(sheet,r,lambda fig,row=row:draw_dense_observation(fig,row),row['ref']+' 关断反压峰值',2.65)
            else:
                r = note(sheet,r,replay.get('reason','缺少通过核验的局部窗口。'))
            if whole := replay.get('whole_cycle'):
                r = band(sheet,r,whole['status'])
                r = note(sheet,r,whole.get('scope',''))
                if whole.get('dense_verified'):
                    dense,original = whole['replay'],whole['baseline']
                    r = table(sheet,r,('绕组','原采样 RMS / A','加密 RMS / A','最大点间隔 / ns'),[
                        (ref,_value(original['winding_rms_A'][ref]),_value(value),_value(dense['max_sample_gap_s'],1e9))
                        for ref,value in dense['winding_rms_A'].items()],spans=(1,2,2,3))
                    if rectifiers := whole.get('rectifiers'):
                        r = band(sheet,r,'整周期整流管反压')
                        r = table(sheet,r,('位号','原采样最大 / V','加密最大 / V','后段均值 / V',
                            '原采样后段 / Vpp','加密后段 / Vpp'),[
                            (row['ref'],_value(row['baseline']['peak_V']),_value(row['replay']['peak_V']),
                             _value(row['replay']['late_mean_V']),_value(row['baseline']['late_ringing_Vpp']),
                             _value(row['replay']['late_ringing_Vpp'])) for row in rectifiers],spans=(1,1,1,1,2,2))
                        r = note(sheet,r,'后段取实际导通时间的 75% 至 90%。幅度按原始样点计算，后段均值可用于观察振铃中心。')
                        row=max(rectifiers,key=lambda item:item['replay']['late_ringing_Vpp'])
                        r = _plot(sheet,r,lambda fig:draw_whole_rectifier(fig,row,whole),row['ref']+' 整周期原采样与加密波形',2.9)
                    if reason := whole.get('independent_reason'):
                        r = note(sheet,r,reason)
                else:
                    r = note(sheet,r,whole.get('reason','整周期加密暂未取得。'))
        whole = ((case.get('qr_dense_replay') or {}).get('whole_cycle') or {})
        if paired := case.get('qr_rectifier_cycle_accuracy') or whole.get('independent_rectifier'):
            from qr_rectifier_pairing import draw as draw_rectifier_pair, SCOPE
            from spice_accuracy import qr_rectifier_cycle_audit

            r = band(sheet,r,'独立整周期整流管反压')
            r = note(sheet,r,SCOPE)
            if source := paired.get('source_note'):
                r = note(sheet,r,source)
            amounts, trends = qr_rectifier_cycle_audit(paired)
            r = table(sheet,r,('指标','单位','独立计算','LTspice','偏差 / %','结论'),[
                (row['metric'],row['unit'],_value(row['design']),_value(row['simulation']),
                 _value(row['delta_percent']),row['status']) for row in amounts],spans=(2,1,1,1,1,2))
            r = table(sheet,r,('波形','相关系数','共同窗口 / µs','结论'),[
                (row['metric'],_value(row['minimum_correlation']),_value(row['window_s'],1e6),
                 row['status']) for row in trends],spans=(2,1,2,3))
            r = _plot(sheet,r,lambda fig:draw_rectifier_pair(fig,paired),paired['ref']+' 独立整周期反压',3.2)
        alignment = case.get('valley_alignment') or {}
        if alignment:
            aligned_delay = alignment.get('delay_s') if case.get('complete') else None
            scheduled = {row['ref']: row for row in
                         (case.get('scheduled_switching_stress') or {}).get('rows', ())}
            r = band(sheet,r,'副边开通时序对照')
            r = note(sheet,r,alignment.get('status') or '谷底待确认')
            if aligned_delay is not None:
                r = note(sheet,r,f'与按计算周期强制开通相比，门极时刻调整 {aligned_delay*1e6:+.3f} µs。')
            if scheduled:
                r = table(sheet,r,('整流管','原定时起点反压 / V','原定时峰值 / V','谷底起点反压 / V','谷底峰值 / V'),[
                    (row['ref'],_value(scheduled.get(row['ref'],{}).get('observed',{}).get('initial_voltage_V')),
                     _value(scheduled.get(row['ref'],{}).get('observed',{}).get('peak_V')),
                     _value(row['observed'].get('initial_voltage_V') if aligned_delay is not None else None),
                     _value(row['observed'].get('peak_V') if aligned_delay is not None else None))
                    for row in rows if row['event']=='diode_reverse'],spans=(1,2,2,2,1))
                diagnostic = []
                for row in rows:
                    original = scheduled.get(row['ref'],{}).get('initial_boundary_replay') or {}
                    aligned = (row.get('initial_boundary_replay') or {}) if aligned_delay is not None else {}
                    if original or aligned:
                        diagnostic.append((row['ref'],_value(row['prediction'].get('plateau_V')),
                            _value(original.get('peak_V')),_value(original.get('delta_V')),
                            _value(aligned.get('peak_V')),_value(aligned.get('delta_V'))))
                if diagnostic:
                    r = note(sheet,r,'复算沿用设计阻断平台、Cj、漏感及吸收网络，只代入各组的仿真换流前反压。')
                    r = table(sheet,r,('整流管','设计平台 / V','原定时复算 / V','仿真 − 复算 / V',
                        '谷底复算 / V','仿真 − 复算 / V'),diagnostic,spans=(1,1,2,1,2,1))
                if aligned_delay is not None:
                    traces = [(row, scheduled.get(row['ref'],{}).get('observed',{})) for row in rows
                              if row['event']=='diode_reverse' and row['observed'].get('trace')]
                    traces = [(row, old) for row, old in traces if old.get('trace')]
                    if traces:
                        row, old = max(traces,key=lambda pair: abs(pair[0]['observed']['peak_V'] - pair[1]['peak_V']))
                        r = _plot(sheet,r,lambda fig: _draw_stress_timing(fig,row['ref'],old['trace'],row['observed']['trace']),
                                  row['ref']+' 原定时与谷底波形',2.65)
        r = band(sheet,r,'平台、振铃与下一步复核')
        r = table(sheet,r,('位号','计算平台 / V','仿真平台 / V','仿真过冲 / V','仿真振铃 / MHz',
            '仿真衰减 / µs','有效换流次数','下一步复核'),[
            (row['ref'],_value(row['prediction'].get('plateau_V')),_value(row['observed'].get('plateau_V')),
             _value(row['observed'].get('spike_V')),_value(row['observed'].get('frequency_Hz'),1e-6),
             _value(row['observed'].get('decay_tau_s'),1e6),row['event_count'],row['next_check']) for row in rows])
        r = note(sheet,r,'计算频率是平台附近线性化结果，仿真振铃按原始波峰间距提取。')
        replays = [(row,replay) for row in rows if (replay := row.get('boundary_replay'))]
        if replays:
            r = band(sheet,r,'整流管同边界复算')
            r = note(sheet,r,'使用仿真的换流起点反压、阻断平台和观察窗，沿用相同结电容模型与寄生。')
            r = table(sheet,r,('位号','起点反压 / V','阻断平台 / V','复算峰值 / V','仿真 − 复算 / V','口径'),[
                (row['ref'],_value(replay.get('initial_voltage_V')),_value(replay.get('plateau_V')),
                 _value(replay.get('peak_V')),_value(replay.get('delta_V')),replay.get('note') or replay.get('status','—'))
                 for row,replay in replays],spans=(1,1,1,1,1,3))
        for row in rows:
            model = row.get('vendor_model') or {}
            if model:
                r = note(sheet,r,' '.join(filter(None,(row['ref'],model.get('part_number'),model.get('subcircuit'),
                    'SHA-256 '+model.get('library_sha256',''),model.get('source_url')))))
            if source := prediction_source_label(row):
                r = note(sheet,r,source)
            if trace_for_comparison(row):
                r = _plot(sheet,r,lambda fig,row=row:draw_stress(fig,row),row['ref']+' '+row['event_label'],2.65)


def build_switching_stress_sheet(cases, *, name='换流尖峰对照', title='MOS 与整流管换流尖峰', context=''):
    """Project the same stress evidence for a standalone controlled-edge test."""
    fixed = cases[0]['voltage'] if len(cases)==1 else None
    if fixed is not None:
        context = ' · '.join(filter(None,(context,f'固定输入 {fixed:g} V')))
    sheet = page(name,title,context)
    _switching_stress(sheet,cases,lambda case:_case_label(case,fixed))
    return sheet


def _basis(sheet, evidence, case_name):
    from spice_export import SETTINGS

    r = band(sheet,5,'源记录及运行边界')
    context = tuple((label,evidence[key]) for label,key in (
        ('证据格式','schema'),('电路模型','model'),('计算说明','calculation_revision_note'),
        ('来源说明','evidence_note'),('归档来源','review_origin')) if evidence.get(key))
    r = table(sheet,r,('条目','记录'),context,spans=(2,6))
    cases = evidence.get('cases') or ()
    r = table(sheet,r,('输入与工况','有效终点 / ms','实际运行 / s','状态','来源或失败原因'),[
        (case_name(c),_value(c.get('actual_end_s'),1000),_value(c.get('elapsed_s')),_case_state(c),
         c.get('error') or c.get('evidence_origin') or c.get('source_relative_folder') or
         ('复用校验通过的既有波形' if (c.get('cache') or {}).get('hit') else 'LTspice 证据记录'))
        for c in cases],spans=(2,1,1,1,3),state_col=3)
    if evidence.get('cot'):
        from cot_acceptance import assess_case
        settings = evidence.get('settings') or {}
        for case in cases:
            checks = assess_case(case,evidence.get('parameters') or {},
                                 fra_requested=bool(settings.get('fra_enabled')))
            r = band(sheet,r,case_name(case)+' · COT 验收限值')
            r = table(sheet,r,('量','数值','限值','单位','关系','判定','依据'),[
                (x['label'],_value(x.get('value')),_value(x.get('limit')),x.get('unit',''),
                 x.get('comparison',''),{'not_covered':'na'}.get(x['status'],x['status']),x.get('note',''))
                for x in checks['rows']],spans=(2,1,1,1,1,1,1),state_col=5)
    settings = evidence.get('settings') or {}
    keys = ('soft_start_ms','enable_delay_ms','stop_ms','step_ms','cycle_tolerance_pct',
            'comparison_tolerance_pct','fra_enabled','fra_start_hz','fra_stop_hz','fra_amplitude_pct',
            'cross_enabled','cross_hold_ms','line_load_enabled','simulation_threads')
    r = band(sheet,r,'关键运行设置')
    r = table(sheet,r,('设置','数值','单位','字段'),[(SETTINGS[key][3],settings[key],SETTINGS[key][4],key)
              for key in keys if key in settings and key in SETTINGS],spans=(3,1,1,3))
    if evidence.get('topology')=='QR-FLYBACK':
        r = note(sheet,r,'准谐振模型按 ZCD 过零和 CS 比较决定开关时序。设计频率参数用于计算边界及测量设置。')
    notes = dict.fromkeys(n for case in cases for n in case.get('approximation_notes',()) if n)
    if notes:
        r = band(sheet,r,'模型和工程判据的使用边界')
        for entry in notes:
            r = note(sheet,r,entry)


def build_accuracy_sheet(audit, *, name='非环路一致性', context=''):
    from spice_accuracy import summary_text

    sheet = page(name,'非环路计算与仿真一致性',context)
    state = 'fail' if audit['failed'] else 'review' if audit['pending'] or not audit['cases'] else 'pass'
    r = verdict(sheet,4,summary_text(audit),'稳态波形按门极上升沿对齐，局部换流按各自驱动事件计时。',state)
    r = note(sheet,r,f"数值偏差上限 ±{audit['limit_percent']:g}%。每个所选稳态周期或局部换流公共窗口的趋势相关系数需达到 {audit['min_trend_correlation']:.2f}。")
    states = {'符合 5%':'pass','两侧均为零':'pass','超出 5%':'fail',
              '趋势一致':'pass','趋势不一致':'fail','状态不一致':'fail','待补证据':'review'}
    for case in audit['cases']:
        r = band(sheet,r,case['id']+f"　{case['voltage']:g} V")
        rows = [(row['group']+' · '+row['metric'],row['unit'],_value(row['design']),_value(row['simulation']),
                 _value(row['delta_absolute']),_value(row['delta_percent']),
                 row['status']+(' · '+row['reason'] if row['reason'] else ''))
                for row in case['quantities']]
        if rows:
            r = table(sheet,r,('指标','单位','计算','仿真','绝对差值','偏差 / %','状态'),rows,spans=(2,1,1,1,1,1,1))
        r = table(sheet,r,('波形','最低相关系数','周期数','公共窗 / ns','趋势','判定'),
                  [(row['metric'],_value(row['minimum_correlation']),_value(row['cycles']),_value(row.get('window_s'),1e9),
                    row['status'],states[row['status']]) for row in case['trends']],spans=(2,1,1,1,2,1),state_col=5)
    return sheet


def build_sheets(evidence, *, prefix='', include_summary=True):
    """Build reusable component sheets for standalone and joint Excel reports."""
    settings = evidence.get('settings') or {}
    topo = evidence.get('topology','')
    context = '　·　'.join(filter(None,(TOPOLOGY.get(topo,topo),evidence.get('model','LTspice'))))
    summary = _summary(evidence)
    nominal = [case for case in evidence.get('cases',()) if not case.get('fault_test')]
    def case_name(case):
        return _case_label(case,summary['single_label_voltage'])
    pages = (
        ('启动与稳态','黑盒 · 启动与满载稳态','启动时间、输出过冲、稳压精度与端口纹波'),
        ('阶跃与动态','黑盒 · 双向阶跃与线载动态','负载跳变、恢复时间、线载联合测试'),
        ('环路与角点','黑盒 · 环路 FRA 与负载角点','频率响应、角点分布与交叉调整率'),
        ('启动器件应力','白盒 · 启动器件应力','启动峰值、发生时刻、额定与降额上限'),
        ('稳态器件应力','白盒 · 稳态器件应力','半导体、逐颗电容和开关波形'),
        ('工况与依据','工况与判定依据','源记录、运行配置与模型边界'),
    )
    sheets = [page(prefix+short,title,context) for short,title,_ in pages]
    _black_ports(sheets[0],nominal,case_name)
    _dynamic(sheets[1],nominal,case_name,evidence)
    _loop_cross(sheets[2],nominal,case_name,settings)
    flyback = topo in ('FLYBACK','QR-FLYBACK')
    _white(sheets[3],nominal,case_name,flyback,startup=True)
    _white(sheets[4],nominal,case_name,flyback,startup=False)
    _basis(sheets[5],evidence,case_name)
    if any(case.get('switching_stress') for case in nominal):
        info = ('换流尖峰对照','白盒 · MOS 与整流管换流尖峰','原始样点、独立计算、降额和后续复核')
        sheet = page(prefix+info[0],info[1],context)
        _switching_stress(sheet,nominal,case_name)
        sheets.insert(5,sheet)
        pages = (*pages[:5],info,pages[5])
    if evidence.get('accuracy'):
        info = ('非环路一致性','非环路一致性','逐项 5% 偏差、波形趋势及缺少的对照证据')
        sheets.insert(0,build_accuracy_sheet(evidence['accuracy'],name=prefix+info[0],context=context))
        pages = (info,*pages)
    if include_summary:
        overview = page(prefix+'评审结论','仿真与设计计算对比',context)
        _overview(overview,evidence,summary,[(prefix+short,title,desc) for short,title,desc in pages])
        sheets.insert(0,overview)
    return sheets


def write_spice_xlsx(path, evidence):
    """Export a standalone comparison workbook while preserving numeric evidence."""
    path = Path(path)
    save_workbook(path,build_sheets(evidence))
    return path


def write_switching_stress_bench(path, result):
    """Export the forced-pulse evidence and preserve incomplete endpoint runs."""
    from qr_stress_evidence import peak_for_comparison, voltage_limit_status
    from spice_accuracy import build_accuracy

    path = Path(path)
    cases = result.get('cases') or []
    context = 'QR 反激 · 同一硬件的局部强制双脉冲'
    front = page('评审结论','开关应力与原厂 SPICE 对照',context)
    r = note(front,5,result.get('scope') or '按指定电路状态强制开关，读取局部换流应力。')
    if result.get('input_fingerprint'):
        r = note(front,r,'工程输入指纹 '+str(result['input_fingerprint']))
    for case in cases:
        stress = case.get('switching_stress') or {}
        rows = stress.get('rows') or []
        label = _case_label(case,None)
        failures = [row['ref'] for row in rows if '超过' in voltage_limit_status(row)]
        comparisons = [(row['ref'], peak_for_comparison(row)[2]) for row in rows]
        compared = sum(comparison.get('delta_V') is not None for _,comparison in comparisons)
        deviations = [ref for ref,comparison in comparisons if comparison.get('status')=='偏差待复核']
        if case.get('error') or case.get('complete') is False:
            r = verdict(front,r,label,case.get('error') or '未取得完整换流证据','review')
        elif failures:
            r = verdict(front,r,label,'观察峰值超限 '+ '、'.join(failures),'fail')
        elif deviations:
            r = verdict(front,r,label,'计算与仿真偏差待复核 '+ '、'.join(deviations),'review')
        else:
            detail = f'同口径峰值对照 {compared}/{len(rows)} 项。'+(stress.get('status') or '待补仿真结果')
            # The limited event scope is independent of complete hardware approval.
            r = verdict(front,r,label,detail,'review' if not rows or compared<len(rows) else 'na')
        scheduled = (case.get('scheduled_switching_stress') or {}).get('rows', ())
        scheduled_over = [row['ref'] for row in scheduled if row['event']=='diode_reverse' and '超过' in voltage_limit_status(row)]
        if scheduled_over:
            r = verdict(front,r,label,'原定时强制开通时的观察峰值超限 '+ '、'.join(scheduled_over),'fail')
    if not cases:
        note(front,r,result.get('error') or '本次没有可用的工况记录。')
    save_workbook(path,[front,build_switching_stress_sheet(cases,context=context),
                        build_accuracy_sheet(build_accuracy(result),context=context)])
    return path
