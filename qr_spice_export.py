"""QR export adapter. Reuses the frozen power stage, never the PWM clock."""
import copy
import hashlib
import json
import math
import re

MODEL_VERSION='GenericQR-L6565-1.4'
CONTROL_KEYS=('A_CS','CS0','VFF','VSET','TSS','TYPE','KP','FZ1','FP1','FZ2','FP2','RDRV','VG',
    'UVON','UVOFF','TLEB','TONMIN','TPROP','CS_TAU','ZARM','ZTRIG','ZDELAY','TOFFMIN','TOFFLIGHT','TSTART','OCP','TONMAX')
BIAS_CONTROL_KEYS=('AUXVCC','VCC_I_START','VCC_I_RUN','VCC_ZENER','VCC_RZ','VCC_GD_DROP')


def _multi_schematic(content,count,zcd_winding=0,auxiliary=False):
    """Adapt the checked N-output native sheet, retaining every power branch.

    GQR_CTRL retains the first ten GFLY_CTRL2 pins in the same positions. Its
    extra ZCD pin uses a labelled net; no secondary or feedback wire is moved.
    """
    text=content.decode('utf-8')
    keys=CONTROL_KEYS+BIAS_CONTROL_KEYS if auxiliary else CONTROL_KEYS
    pattern=r'(?ms)^SYMBOL GFLY_CTRL2 ([^\n]+)\n(.*?)(?=^SYMBOL |^TEXT |\Z)'
    def controller(match):
        block=match.group(2)
        if 'SYMATTR InstName U_CTRL\n' not in block:raise ValueError('QR原生图控制器位号不符')
        block=re.sub(r'(?m)^SYMATTR Value .*$', 'SYMATTR Value GQR_CTRL',block)
        block=re.sub(r'(?m)^SYMATTR SpiceLine .*$',
            'SYMATTR SpiceLine '+' '.join(k+'={'+k+'}' for k in keys),block)
        return 'SYMBOL GQR_CTRL '+match.group(1)+'\n'+block
    text,n=re.subn(pattern,controller,text)
    if n!=1:raise ValueError('QR原生图需要唯一的通用控制器')
    pattern=r'(?ms)(^SYMBOL PowerVoltage [^\n]+\nSYMATTR InstName VCC_SOURCE\n)SYMATTR Value [^\n]+'
    text,n=re.subn(pattern,r'\1SYMATTR Value {QR_VCC}',text)
    if n!=1:raise ValueError('QR原生图缺少唯一VCC供电')
    y=200+(count-1)*320+300
    # Flagged terminals are real LTspice electrical nets, not annotation only.
    positive,negative=(f'rect{zcd_winding}','0' if auxiliary and zcd_winding==2 else 'sgnd') if zcd_winding else ('drain','vin_bus')
    flags=(f'FLAG 208 800 zcd\nFLAG 1232 {y-48} {positive}\n'
           f'FLAG 1232 {y+32} {negative}\nFLAG 1488 {y-48} zcd\nFLAG 1360 {y+80} 0\n')
    text=text.replace('SYMBOL PowerVoltage 64 184 R0',flags+'SYMBOL PowerVoltage 64 184 R0',1)
    text+=(f'SYMBOL QR_ZCD 1360 {y} R0\nSYMATTR InstName ZCD\nSYMATTR Value GQR_ZCD\n'
           'SYMATTR SpiceLine RATIO={Z_SENSE_RATIO} RZ={Z_R} CZ={Z_C}\n'
           f'TEXT 1064 {y+112} Left 2 ;ZCD: isolated voltage replica of {positive}-{negative}; not a VCC supply.\n')
    text=text.replace('CONFIGURABLE FLYBACK SSR -- native power circuit and controller',
        'MULTI-OUTPUT QR SSR -- event-driven ZCD / CS controller')
    text=text.replace('Controller settings: frequency / soft start / CS / SCP / OLP / hiccup',
        'ZCD starts each pulse; CS ends it. FSW is a measurement reference, NOT a clock.')
    if auxiliary:
        text=text.replace('FLAG 288 960 vcc\nFLAG 288 1040 0','FLAG 288 960 cap2\nFLAG 288 1040 vcc')
        text=text.replace('SYMATTR InstName VCC_SOURCE\nSYMATTR Value {QR_VCC}',
                          'SYMATTR InstName V_VCC_FEED\nSYMATTR Value 0')
        text=text.replace('WIRE 1312 520 1392 520\n','FLAG 1312 520 vcc_rect\nFLAG 1392 520 cap2\n')
        text=text.replace('FLAG 1120 648 sgnd','FLAG 1120 648 0').replace('FLAG 2000 648 sgnd','FLAG 2000 648 0')
        text,n=re.subn(r'(?m)^SYMBOL PowerLoad 1984 520 R0\nSYMATTR InstName LOAD2\nSYMATTR Value [^\n]*\n','',text)
        if n != 1:
            raise ValueError('QR 原生图缺少可转换的第二绕组负载')
        text=text.replace('T1 secondary OUT2','T1 auxiliary OUT2 - PRIMARY RETURN')
        text+=('FLAG 1040 960 vcc_feed\nFLAG 1040 1040 cap2\nSYMBOL PowerVoltage 1040 944 R0\n'
               'SYMATTR InstName V_VCC_RECT\nSYMATTR Value 0\n'
               'TEXT 232 1096 Left 2 ;OUT2 feeds VCC. Bias resistors and starting diode are in support.inc.\n')
    return text.encode('utf-8')


def _multi_plot(count, auxiliary=False):
    """LTspice plot setup retains independent output and winding traces."""
    groups=[['V(zcd)','V(vcc)'] if auxiliary else ['V(zcd)'],['I(LP)']+[f'I(LS{i})' for i in range(1,count+1)],
            ['V(drain,sense)','V(gate,sense)'],[f'V(out{i},sgnd)' for i in range(1,count+1)]]
    lines=['[Transient Analysis]','{','   Npanes: 4']
    for i,names in enumerate(groups):
        lines+=['   {','      traces: '+str(len(names))+' '+' '.join(
            '{'+str(j)+',0,"'+name+'"}' for j,name in enumerate(names)),
            '      Log: 0 0 0','   }'+(',' if i<3 else '')]
    lines+=['}']
    return ('\n'.join(lines)+'\n').encode('utf-16le')


def project_files(parameters,*,bundle=None):
    from app_resources import resource_path
    from spice_export import project_files as fixed_project,normalize_settings,_json
    from design_engine.service import calculate_parameters
    p=copy.deepcopy(parameters)
    observation_voltage=p.pop('_qr_vcc_observation_V',None)
    settings=normalize_settings(p.get('spice_config'))
    from qr_spice_settings import cs_ceiling, feedforward
    from voltage_nodes import input_drop
    from controller_pins import attach_bus, l6565_library
    if p.get('feedback_mode','SSR')!='SSR' or p.get('control_mode')!='Peak Current Mode':
        raise ValueError('QR 仿真支持峰值电流模式、SSR；PSR 不可套用 SSR 模型')
    if bundle is None:bundle=calculate_parameters(p,analysis='endpoints',include_loop=False,include_cross_regulation=False).runtime_bundle()
    if not bundle.get('cases') or any(c.get('error') for c in bundle['cases']):
        raise ValueError('QR 端点计算失败：'+'; '.join(str(c.get('error')) for c in bundle.get('cases',[]) if c.get('error')))
    if any(c.get('p',{}).get('topology')!='QR-FLYBACK' for c in bundle['cases']):
        raise ValueError('QR 导出必须使用同一 QR 拓扑的计算快照')
    first=bundle['cases'][0];q=first['p'];op=first['result']['op']
    limits=[]
    for case in bundle['cases']:
        bus=case['voltage']-input_drop(case['p'])
        limits.append(dict(bus_v=bus, vff_v=feedforward(settings,bus), cs_v=cs_ceiling(settings,bus)))
    if any(r['cs_v']<=0 for r in limits):
        raise ValueError('母线分压使 VFF 达到 3 V，逐周期限流上限已降为零。请增大上臂或减小下臂。')
    if (len(p.get('outputs') or [])!=len(q.get('outputs') or []) or
            int(p.get('feedback_output',1))!=int(q.get('feedback_output',1))):
        raise ValueError('QR导出快照的输出路数或反馈选择与当前输入不同，请重新计算')
    from isolated_outputs import output_specs
    from qr_bias import uses_auxiliary, charge_time, parameters as bias_parameters, startup_cards, with_startup_window
    rails=output_specs(q)
    count=len(rails) or 1
    selected=int(q.get('feedback_output',1))
    auxiliary=uses_auxiliary(p)
    if auxiliary:
        settings=with_startup_window(p,settings,voltage=observation_voltage)
    if not 1<=selected<=count:raise ValueError('QR主反馈输出编号超出当前输出路数')
    from parasitics import resolved
    parasitic=resolved(dict(q,spice_config=settings),count)
    raw_parasitics=p.get('parasitic_config') or {}
    legacy_parasitics={k:v for k,v in raw_parasitics.items() if k not in ('vendor_models','switching_stress')}
    from vendor_spice_models import prepare_models,replace_circuit,replace_schematic
    items=(p.get('component_management') or {}).get('items') or {}
    vendor_models,libraries=prepare_models(raw_parasitics.get('vendor_models'),count,component_items=items)
    cds=parasitic['coss']
    c_res=cds+parasitic['cw_primary']
    if cds<=0:raise ValueError('QR 需要正的有效漏极谐振电容；请填写 qr_cds_pf 或设计 Coss')
    if not auxiliary and settings['qr_vcc_v']<=settings['qr_uvlo_on_v']:raise ValueError('QR 理想 VCC 必须高于启动阈值')
    if settings['qr_ocp_v']<=settings['qr_cs_clamp_v']:raise ValueError('QR 异常 CS 阈值必须高于逐周期钳位')
    # The existing exporter supplies only the hardware, fixture and measurements.
    # Every controller card and the fixed-clock library interface is replaced below.
    ref_frequency=float(op['f_sw'])
    base=copy.deepcopy(p);base['topology']='FLYBACK'
    if legacy_parasitics:base['parasitic_config']=legacy_parasitics
    else:base.pop('parasitic_config',None)
    base['spice_config']=dict(settings,frequency_hz=ref_frequency,short_mode=0,soft_start_mode=0,
        cs_limit=settings['qr_cs_clamp_v'],slope_mode=2,slope=0,comp_offset_v=0.,comp_voltage_max=0.)
    files=fixed_project(base,bundle=bundle);meta=json.loads(files['manifest.json']);v=meta['resolved_controller']
    requested=int(settings['qr_zcd_winding'])
    if requested>count:
        raise ValueError(f'ZCD 取样选择 OUT{requested}，但工程只有 {count} 路输出')
    geometry=meta['hardware']
    if requested==-1:
        candidates=[i for i in range(1,count+1) if i!=selected] or [selected]
        zcd_winding=min(candidates,key=lambda i:(geometry['windings'][i-1]['Ns'],i))
    else:zcd_winding=requested
    zcd_positive,zcd_negative=(f'rect{zcd_winding}','0' if auxiliary and zcd_winding==2 else 'sgnd') if zcd_winding else ('drain','vin_bus')
    zcd_ratio=settings['qr_aux_ratio']*(geometry['Np']/geometry['windings'][zcd_winding-1]['Ns'] if zcd_winding else 1.)
    v.update(FSW=ref_frequency,CS0=settings['qr_cs_clamp_v'],VFF=settings['qr_vff_v'],
        UVON=settings['qr_uvlo_on_v'],UVOFF=settings['qr_uvlo_off_v'],
        TLEB=settings['blanking_ns']*1e-9,ZARM=settings['qr_zcd_arm_v'],ZTRIG=settings['qr_zcd_trigger_v'],
        ZDELAY=(max(0.,math.pi/2*math.sqrt(float(q['L'])*c_res)-settings['delay_ns']*1e-9) if settings['qr_zcd_delay_ns']==-1 else settings['qr_zcd_delay_ns']*1e-9),TOFFMIN=settings['qr_off_min_us']*1e-6,
        TOFFLIGHT=settings['qr_off_light_us']*1e-6,TSTART=settings['qr_starter_us']*1e-6,
        OCP=settings['qr_ocp_v'],TONMAX=settings['qr_max_on_us']*1e-6,
        QR_VCC=settings['qr_vcc_v'],Z_RATIO=settings['qr_aux_ratio'],Z_R=settings['qr_zcd_r'],
        Z_SENSE_RATIO=zcd_ratio,Z_SENSE_WINDING=zcd_winding,
        Z_C=settings['qr_zcd_c_pf']*1e-12,Q_COSS=cds,CS_LIM=settings['qr_cs_clamp_v']*(1-settings['qr_vff_v']/3),
        SLOPE=0.,COFF=0.,FSW_LIMIT=float(q['f_sw']))
    if settings['qr_pin_mode']==2:
        v.update(CS_LIM=limits[0]['cs_v'],VFF=limits[0]['vff_v'])
    keys=CONTROL_KEYS
    if auxiliary:
        keys+=BIAS_CONTROL_KEYS
        v.update(bias_parameters(settings))
    inc=files['design_params.inc'].decode('ascii')
    # Preserve the actual frozen RCD cards in the public export metadata. The
    # corner calculator consumes these values; recomputing R/C from a corner's
    # Kc would silently change the physical clamp between load conditions.
    for key in ('R_SN1','C_SN1','D_SN1_EN'):
        card=re.search(r'(?m)^\.param '+key+r'=([^\s]+)',inc)
        if card is None:raise ValueError('QR导出缺少实际RCD硬件参数 '+key)
        value=float(card[1])
        if not math.isfinite(value) or value<0:raise ValueError('QR导出RCD参数无效 '+key)
        v[key]=value
    for key,value in v.items():
        pattern=r'(?m)^\.param '+key+r'=[^\r\n]*'
        card=f'.param {key}={value:.12g}'
        inc=re.sub(pattern,card,inc) if re.search(pattern,inc) else inc+'\n'+card
    files['design_params.inc']=(inc+'\n').encode('ascii')
    stage=files['power_stage.inc'].decode('ascii')
    if auxiliary:
        stage=stage.replace('VCC_SOURCE vcc 0 {VG}','V_VCC_FEED cap2 vcc 0\nV_VCC_RECT vcc_feed cap2 0')
        stage=stage.replace('XD_O2 rect2 cap2 ', 'XD_O2 rect2 vcc_rect ')
        # The fixed-clock template connects OUT2 directly to cap2 and SGND.
        # Follow the relocated diode and winding terminals in both ASC and CIR.
        if 'parasitics.inc' in files:
            files['parasitics.inc'] = (files['parasitics.inc']
                .replace(b'C_PAR_D2 par_D2 cap2 ', b'C_PAR_D2 par_D2 vcc_rect ')
                .replace(b'C_PAR_S2 rect2 sgnd ', b'C_PAR_S2 rect2 0 '))
        stage=re.sub(r'(?m)^BLOAD2 .*\n','',stage)
        stage=re.sub(r'(?m)^(LS2|XC_O2(?:_\d+)?) ([^\n]+)$',
                     lambda m:m[0].replace(' sgnd ',' 0 '),stage)
        support=files['support.inc'].decode('ascii')
        support=re.sub(r'(?m)^(XC_O2_\d+|SSHORT2) .+$',lambda m:m[0].replace(' sgnd ',' 0 '),support)
        files['support.inc']=(support+'\n'+'\n'.join(startup_cards())+'\n').encode('ascii')
        files['analysis.inc']=re.sub(rb'(?mi)^(\.tran .+)$',rb'\1 uic',files['analysis.inc'])
        files['analysis.inc']+=b'\n.save V(en) V(vcc_rect) V(xu_ctrl:uv) I(V_VCC_RECT) I(V_VCC_FEED) I(R_VCC_START) I(xu_ctrl:bvccclamp)\n'
        files['analysis.inc']=files['analysis.inc'].replace(b'V(cap2,rect2)',b'V(vcc_rect,rect2)')
    else:
        stage=stage.replace('VCC_SOURCE vcc 0 {VG}','VCC_SOURCE vcc 0 {QR_VCC}')
    stage=re.sub(r'(?m)^XU_CTRL .*$',
        'XU_CTRL fb sense en vcc gate comp ramp ss fault 0 zcd GQR_CTRL '+' '.join(k+'={'+k+'}' for k in keys),stage)
    stage+=f'\nXZCD {zcd_positive} {zcd_negative} zcd 0 GQR_ZCD RATIO={{Z_SENSE_RATIO}} RZ={{Z_R}} CZ={{Z_C}}\n'
    if vendor_models:stage=replace_circuit(stage,vendor_models)
    files['power_stage.inc']=stage.encode('ascii')
    files['Flyback.cir']=files['Flyback.cir'].replace(b'Generic configurable closed-loop flyback',b'Event-driven QR flyback - L6565 inspired').replace(b'.include power_stage.inc',b'.include GenericQR_L6565.lib\n.include power_stage.inc')
    files['analysis.inc']+=b'\n.save V(zcd) V(vcc) V(xu_ctrl:filtered) V(xu_ctrl:trip) V(xu_ctrl:drive)\n'
    # A winding current includes rectifier displacement current. Preserve the
    # independent branches so reports can compare the physical quantities
    # without smoothing away real commutation peaks.
    current_probes = dict(primary='i(lp)', mos_channel='i(xq1:smain)',
        mos_coss='i(xq1:coss)', mos_gate_capacitance='i(xq1:cgate)',
        mos_body_diode='i(xq1:xbody:dmain)', sense_resistor='i(rs1)',
        clamp_conduction='i(xd_sn1:dmain)', clamp_capacitance='i(xd_sn1:cj)',
        outputs={f'OUT{i}': dict(winding=f'i(ls{i})',
            rectifier_conduction=f'i(xd_o{i}:dmain)',
            rectifier_capacitance=f'i(xd_o{i}:cj)') for i in range(1,count+1)})
    if 'Q1' in vendor_models:
        for key in ('mos_channel','mos_coss','mos_gate_capacitance','mos_body_diode'):
            current_probes.pop(key)
        current_probes['mos_terminal']='i(xq1:vprobe)'
    for ref in vendor_models:
        if ref.startswith('D_O'):
            rail=current_probes['outputs']['OUT'+ref[3:]]
            for key in ('rectifier_conduction','rectifier_capacitance'):
                rail.pop(key)
            rail['rectifier_terminal']=f'i(x{ref.lower()}:vprobe)'
    if vendor_models:
        files.update(libraries)
        files['Flyback.cir']=files['Flyback.cir'].replace(
            b'.include power_stage.inc',b'.include VendorSwitchDevices.lib\n.include power_stage.inc')
        analysis = files['analysis.inc'].decode('ascii')
        analysis = re.sub(r'(?m)^\* Bounded waveform compression:.*$',
                          '* Vendor-model transient: retain raw peak samples.', analysis)
        analysis, count_options = re.subn(r'(?m)^\.options[^\r\n]*$',
            f'.options threads={int(settings["simulation_threads"])} method=gear reltol=.003 '
            'abstol=2e-9 vntol=30u plotwinsize=0', analysis)
        if count_options != 1:
            raise ValueError('QR 原厂模型工程未找到唯一的瞬态求解选项')
        files['analysis.inc']=(analysis+'.temp 27\n').encode('ascii')
    probe_names = [v for v in current_probes.values() if isinstance(v,str)]
    probe_names += [v for rail in current_probes['outputs'].values() for v in rail.values()]
    if parasitic['cw_primary']:probe_names.append('i(c_par_p)')
    for i,rail in enumerate(parasitic['rails'],1):
        if rail['cw']:probe_names.append(f'i(c_par_s{i})')
        if rail['snub_c']:probe_names.append(f'i(r_par_d{i})')
    files['analysis.inc'] += ('.save V(vin_bus) V(clamp) '+' '.join(probe_names)+'\n').encode('ascii')
    snubber_c=parasitic['snub_c_primary']
    snubber_r=parasitic['snub_r_primary']
    if snubber_c:
        files['analysis.inc']+=(
            f'.save I(R_PAR_Q1)\n.meas TRAN qr_rc_loss AVG (I(R_PAR_Q1)*I(R_PAR_Q1)*{snubber_r:.12g}) '
            'FROM {TLOAD-200/FSW} TO {TLOAD-10/FSW}\n').encode('ascii')
    library=l6565_library(resource_path('resources/spice/GenericQR_L6565.lib').read_bytes(),settings)
    files['GenericQR_L6565.lib']=library
    # LTspice reports voltage-controlled-switch I(S) from the second power
    # terminal to the first. A passive one-switch circuit verifies the sign;
    # retain the raw trace and explicitly report channel current D -> S.
    if 'Q1' not in vendor_models:
        current_probes.update(mos_channel_direction_scale=-1.,
            mos_channel_direction_note='LTspice I(Smain) 原始方向 S→D；乘 −1 后为 D→S，包含导通及 Coss 放电电流。')
    else:
        current_probes['mos_terminal_direction_note']='D→S 为正；原厂模型漏极端总电流，含内部各动态支路。'
    meta.update(model_version=MODEL_VERSION,library_sha256=hashlib.sha256(library).hexdigest(),
        current_observation=current_probes,
        topology='QR-FLYBACK',settings=settings,qr=dict(cds_f=cds,design_coss_f=q['Coss'],frequency_limit_hz=q['f_sw'],
            primary_snubber_c_f=snubber_c,primary_snubber_r_ohm=snubber_r,
            extra_body_cj_f=0. if legacy_parasitics or 'Q1' in vendor_models else settings['diode_cj_pf']*1e-12,
            design_frequency_hz=ref_frequency,source='https://www.st.com/resource/en/datasheet/l6565.pdf',
            event_driven=True,output_count=count,feedback_output=selected,
            auxiliary='out2-vcc' if auxiliary else 'unloaded-voltage-replica',
            gate_supply='vcc-limited' if auxiliary else 'ideal-configured-Vgs',
            zcd_sense=dict(requested_winding=requested,selected_winding=zcd_winding,
                positive_node=zcd_positive,negative_node=zcd_negative,ratio=zcd_ratio,
                source='output-winding-terminal-voltage' if zcd_winding else 'legacy-primary-terminal-voltage',
                isolation='ideal-unloaded-voltage-replica',supplies_vcc=False),
            note='FSW 只用于测量窗口与步长；不驱动时钟。VG 采用设计驱动电压，不模拟真实 VCC−压降。'))
    meta['approximation_notes']=[
        '控制器采用按 L6565 逻辑建立的通用 QR 行为模型。',
        'ZCD 低于 0.20 V 时禁止驱动及定时补发，释放后重新等待触发。下钳位按 10 mA 上限近似，辅助供电时关断静态电流取 1.4 mA。ZCD 释放不能清除异常 CS 锁存。',
        'ZCD 上升预备、下降触发，经 RC 与附加延时置位；按 COMP 调节关断消隐，轻载可跳谷。400µs 定时器仅在无触发时补发启动脉冲，不是固定频率时钟。',
        'CS 逐周期限流随设定的 VFF 线性折减。高阻输入滤波保留给定时间常数。异常 CS 超阈值后锁存至 VCC 欠压。'
        + ('OUT2 供电时，是否重启取决于 VCC 实际放电和再充电过程。' if auxiliary else '外部理想 VCC 不会自行跌落。'),
        'SSR 采用计算器等效补偿传递函数与外部参考缓升；不模拟芯片 OTA、光耦/TL431 及真实启动供电。COMP 是放大后 CS 命令，芯片等效 COMP=2.5+3×COMP/(A_CS×CS0)。',
        (f'Q1 使用已绑定原厂子电路的内部器件电容。有效漏极电容估计 {cds*1e12:g} pF 用于控制器自动 ZCD 延时。'
         if 'Q1' in vendor_models else
         f'有效漏极谐振电容 {cds*1e12:g} pF；设计原 Coss={q["Coss"]*1e12:g} pF。包含此处常数电容与器件结电容，不能当作实测 Coss(Vds)。'),
        '驱动采用设计 VG，VCC 仅用于 UVLO 状态；最长导通看门狗属于模型安全约束。',
        ('全部输出绕组、整流管、独立C/ESR/ESL及负载保留在电路中，ZCD只是一组不加载磁芯的理想电压副本；'
         '它不代替任何已配置的辅助输出绕组，也不替代真实VCC供电。'),
        (f'ZCD 从 OUT{zcd_winding} 绕组端电压取样，按 Naux/Np 与实际 Np/Ns 换算，保留该绕组的漏感及整流换流。'
         '这是隔离的理想电压观察，不表示次级直接连到原边控制器。' if zcd_winding else
         'ZCD 使用历史原边 drain−Vin 电压副本，含原边漏感尖峰；用于历史复现，需检查退磁前误触发。'),
        ('多路QR启用非理想kij时，交叉负载计算需取得退磁事件、变频周期及各路电荷平衡的独立解；'
         '固定同一组实际导出RCD阻容，按各角点钳位能量与电阻耗散平衡更新平均钳位电压，不在轻载重新设计阻容；不求解RCD电容的瞬时纹波。'
         '未启用或不收敛时保留缺失，不把名义匝比冒充交叉调整率。低频环路仍按所选反馈路折算负载与电容；'
         '实际电路保留各路独立整流导通、完整矩阵、电容变化与开关寄生。'
         if count>1 else '单路解析计算与实际事件驱动电路对比。'),
    ]+[n for n in meta['approximation_notes'] if '固定频率' not in n and '斜坡来源' not in n]
    if vendor_models:
        meta['vendor_models']=vendor_models
        meta['approximation_notes']+=[
            '使用原厂模型的位号：'+', '.join(f'{ref} {model["part_number"]}' for ref,model in sorted(vendor_models.items()))+'。仿真全局温度为 27 °C。',
            '按位号使用原厂模型，外部绕组、PCB 寄生及吸收支路沿用配置。端口电流包括模型内部动态分量。模型自带的封装寄生应从外部布线配置中扣除。',
            '库文件来源、声明引脚、实际使用文件及 SHA-256 见 manifest.json。原厂器件典型模型与控制器行为模型共同构成该工况。',
            '原厂模型瞬态采用 Gear、reltol 0.003、电压绝对容差 30 µV、电流绝对容差 2 nA，保留峰值原始样点。',
        ]
    if settings['qr_pin_mode']:
        meta['model_version']='GenericQR-L6565-1.5'
        meta['qr']['pin_limits']=limits
        meta['approximation_notes'].append('引脚行为按 COMP 2.5～5.5 V、源灌电流 ±0.4 A、ZCD 释放电流 150 µA 近似。')
        if settings['qr_pin_mode']==2:
            meta['approximation_notes'].append('VFF 随防反后母线分压。参数卡 VFF 和 CS_LIM 标注首端，仿真看 ff 和 csmax。')
        files['analysis.inc']+=b'\n.save V(xu_ctrl:ff) V(xu_ctrl:csmax) V(xu_ctrl:gate_current) V(xu_ctrl:chip_comp)\n'
    files['manifest.json']=_json(meta).encode('utf-8')
    files['design.json']=_json(p).encode('utf-8')
    files['README.md']=('# QR 反激 / L6565 逻辑参考\n\n打开 Flyback.asc 或 Flyback.cir 运行。参数在 design_params.inc。\n'
        '主界面的 f_sw 是 QR 设计频率上限，不是本模型的开关时钟。观察 V(zcd)、V(gate,sense)、V(drain,sense)、I(LP)和全部I(LSn)、V(outn)。\n\n'
        +'\n'.join('- '+n for n in meta['approximation_notes'])+'\n').encode('utf-8')
    template=resource_path('resources/spice/QR_Flyback_1.asc')
    if auxiliary:
        meta['qr']['vcc_supply']=dict(mode='auxiliary', winding=2, return_node='0', vcc_node='vcc',
            capacitor_node='cap2', rectifier_current='i(v_vcc_rect)', startup_current='i(r_vcc_start)',
            clamp_current='i(xu_ctrl:bvccclamp)', uvlo_state='v(xu_ctrl:uv)',
            estimated_charge_s=charge_time(p,settings,rails[1],voltage=observation_voltage),
            charge_reference_input_V=float(observation_voltage or p.get('V_in_min',p['V_in'])))
        meta['qr']['note']='FSW 只用于测量窗口与步长。驱动高电平受设计 VG 和 VCC 扣除驱动压降后的电压共同限制。'
        meta['approximation_notes']=[note for note in meta['approximation_notes']
            if not any(fragment in note for fragment in ('外部理想 VCC','真实启动供电','VCC 仅用于','它不代替'))]
        meta['approximation_notes'] += [
            'OUT2 回到原边地。启动电阻经阻断二极管给原边 VCC 储能电容充电，启动后由 OUT2 整流接管。',
            'VCC 模型含 UVLO 迟滞、启动/运行静态电流、栅极驱动取流和分段线性钳位。外部 SSR 仍使用等效补偿与参考缓升。',
            'OUT2 专用于芯片偏置，移除外部恒阻与额外防反级。ZCD 路继续使用理想高阻绕组副本。']
    if count>1:
        files['Flyback.asc']=_multi_schematic(files['Flyback.asc'],count,zcd_winding,auxiliary)
        files['Flyback.plt']=_multi_plot(count,auxiliary)
    elif template.is_file():
        text=template.read_text(encoding='utf-8')
        text=text.replace('FLAG 1312 576 drain',f'FLAG 1312 576 {zcd_positive}')
        text=text.replace('FLAG 1312 656 vin_bus',f'FLAG 1312 656 {zcd_negative}')
        text=text.replace('RATIO={Z_RATIO}', 'RATIO={Z_SENSE_RATIO}')
        files['Flyback.asc']=text.encode('utf-8')
        if legacy_parasitics:
            from parasitic_spice import schematic
            files['Flyback.asc']=schematic(files['Flyback.asc'],count)
    plot=resource_path('resources/spice/QR_Flyback_1.plt')
    if count==1 and plot.is_file():files['Flyback.plt']=plot.read_bytes()
    if vendor_models:files['Flyback.asc']=replace_schematic(files['Flyback.asc'],vendor_models,files)
    if settings['qr_pin_mode']==2:
        attach_bus(files,'GQR_CTRL',12)
    if raw_parasitics.get('pcb_network'):
        from pcb_spice import insert_network
        insert_network(files,meta,parasitic['pcb_network'])
    files['manifest.json']=_json(meta).encode('utf-8')
    guide=resource_path('docs/QR_L6565_SPICE.md')
    if guide.is_file():files['QR_MODEL_GUIDE.md']=guide.read_bytes()
    current_guide=resource_path('docs/QR_CURRENTS_AND_RINGING.md')
    if current_guide.is_file():files['QR_CURRENTS_AND_RINGING.md']=current_guide.read_bytes()
    return files
