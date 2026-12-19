"""Optional LTspice pin-level behavior. Retain standalone legacy circuit bytes."""
import re
import hashlib
import json

MP_SETTINGS={
    'mp_ssr_behavior':(0.,0.,1.,'MP6005 副边反馈行为',''),
    'mp_skip_mv':(50.,0.,500.,'跳脉冲门限高于 COMP 偏置（估计）','mV'),
    'mp_dither_pct':(0.,0.,9.,'时钟抖动幅度','%'),
    'mp_fb_ovp':(0.,0.,1.,'FB 过压检测接法',''),
    'mp_ovp_blank_ns':(250.,0.,5000.,'FB 过压消隐（估计）','ns'),
    'mp_die_c':(27.,-55.,200.,'外加结温试验值','°C'),
}


def annotate(files, library, suffix, notes, probes, exclude=()):
    meta=json.loads(files['manifest.json'])
    meta['model_version']+='-'+suffix
    meta['library_sha256']=hashlib.sha256(files[library]).hexdigest()
    old=meta['approximation_notes']
    removed=[line for line in old if any(item in line for item in exclude)]
    meta['approximation_notes']=[line for line in old if line not in removed]+notes
    if 'acf' in meta:
        meta['acf']['library_sha256']=hashlib.sha256(files['GenericACF_MP6005.lib']).hexdigest()
    files['manifest.json']=json.dumps(meta,ensure_ascii=False,indent=2,allow_nan=False).encode()
    readme=files['README.md'].decode()
    for line in removed:
        readme=readme.replace('- '+line+'\n','').replace(line+'\n','')
    files['README.md']=(readme+'\n'+'\n'.join('- '+n for n in notes)+'\n').encode()
    files['analysis.inc']+=('\n.save '+' '.join('V(xu_ctrl:'+node+')' for node in probes)+'\n').encode()


def mp6005_libraries(base,acf,s):
    """MP6005 SSR. A common instantaneous phase clocks both gates and protection."""
    lib=base.decode('ascii')
    prefix, core=lib.split('.subckt GPWM_CORE2 ',1)
    dither=s['mp_dither_pct']/100.
    if dither:
        # Integral of f0*(1+d*sin(2*pi*fm*t)), expressed in nominal seconds.
        phase=f'(time+{dither:.12g}*(1-cos(2*pi*1500*time))/(2*pi*1500))'
        def modulate(text):
            return text.replace('time*{FSW}',phase+'*{FSW}')
        core=modulate(core)
        core,n=re.subn(r'(?m)^Vclock clock COM PULSE.*$', 'Bclock clock COM V=if(V(age,COM)<{.025/FSW},1,0)',core)
        if n!=1:raise ValueError('MP6005 时钟模板不匹配')
        if acf:acf=modulate(acf.decode('ascii')).encode('ascii')
    margin=s['mp_skip_mv']/1000.
    core=replace_once(core,'(V(COMP,COM)>{COFF})',f'(V(COMP,COM)>{{COFF+{margin:.12g}}})')
    # OVP uses the sampled auxiliary voltage referred to the selected feedback
    # rail. Fault hold is independent of the optional SCP latch policy.
    core=replace_once(core,'Xsuper cs_filtered GATE EN VCC active SS ilim FAULT olpt COM GPROTECT',
        f'''Vdie die COM {s['mp_die_c']:.12g}
Athermal die COM COM COM COM COM hot COM SCHMITT Vt=140 Vh=10 Vhigh=1 Vlow=0 Td=10n
Bofftime off_time COM V=idt(1,0,(V(GATE,COM)>{{VG/2}})|(V(EN,COM)<.5))
Bov ov COM V=if(({int(s['mp_fb_ovp'])}>0)&(V(FB,COM)>{{1.25*VSET}})&(V(off_time,COM)>{s['mp_ovp_blank_ns']*1e-9:.12g})&(V(VCC,COM)>{{UVLO}})&(V(EN,COM)>.5),1,0)
Bholdov holdov COM V=limit(idt(1/0.34,0,(V(ov_latch,COM)<.5)|(V(ov,COM)>.5)),0,1.01)
Bclr clearov COM V=if((V(EN,COM)<.5)|(V(VCC,COM)<{{UVLO}})|((V(holdov,COM)>=1)&(V(ov,COM)<.5)),1,0)
Aov ov clearov COM COM COM COM ov_latch COM SRFLOP Vhigh=1 Vlow=0 Td=10n
Bfault FAULT COM V=max(V(fault_i,COM),max(V(hot,COM),V(ov_latch,COM)))
Bpermit permit COM V=if((V(hot,COM)>.5)|(V(ov_latch,COM)>.5),0,V(run_i,COM))
Bsuperen superen COM V=if((V(hot,COM)>.5)|(V(ov_latch,COM)>.5),0,V(EN,COM))
Xsuper cs_filtered GATE superen VCC run_i SS ilim fault_i olpt COM GPROTECT''')
    core=replace_once(core,'Xcomp error active command','Xcomp error permit command')
    core=replace_once(core,'Xcore COMP cs_filtered active','Xcore COMP cs_filtered permit')
    core=replace_once(core,'Berror error COM','Bactive active COM V=V(permit,COM)\nBerror error COM')
    if acf:
        # In a skipped period the clamp gate must not receive a free pulse.
        a=acf.decode('ascii')
        a=replace_once(a,'Bauxon auxon COM V=if(','''Bfired fired COM V=idt(if(V(GATE,COM)>{VG/2},1,0),0,V(age,COM)<{.025/FSW})
Bauxon auxon COM V=if((V(fired,COM)>1n)&''')
        a=replace_once(a,'Bsync SYNC COM V={VG}*(1-V(auxon,COM))',
                      'Bsync SYNC COM V=if((V(FAULT,COM)>.5)|(V(EN,COM)<.5)|(V(VCC,COM)<{UVLO}),0,{VG}*(1-V(auxon,COM)))')
        acf=a.encode('ascii')
    return (prefix+'.subckt GPWM_CORE2 '+core).encode('ascii'),acf


def mp6005_export(files,s):
    base='GenericFlybackPWM.lib'
    aux='GenericACF_MP6005.lib'
    files[base],driver=mp6005_libraries(files[base],files.get(aux),s)
    if driver:files[aux]=driver
    prefix='xmain:' if driver else ''
    notes=[f"MP6005 SSR 行为。跳脉冲门限取 COMP 偏置加 {s['mp_skip_mv']:g} mV，为工程假设。时钟按 1.5 kHz 正弦调制，幅度 ±{s['mp_dither_pct']:g}%。",
           '结温由试验电压源 Vdie 指定，模型取 150 °C 停机、130 °C 恢复。未求解内部 LDO 和结温热网络。',
           ('FB 按反馈路电压比例折算。关断消隐后超过 125% 停机，过压解除后等待 340 ms。未求解独立辅助绕组取样误差。' if s['mp_fb_ovp'] else 'FB 过压检测按接地停用。')]
    annotate(files,base,'MP-SSR-1',notes,[prefix+k for k in ('hot','ov_latch','permit')],('未实现真实 MP6005',))


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError('控制器模板缺少唯一连接点 '+old[:48])
    return text.replace(old,new)


def attach_bus(files, stem, pin_order, y_offset=192, symbol=None):
    """Add the same last subcircuit terminal in the ASC symbol and CIR call."""
    stage=files['power_stage.inc'].decode('ascii')
    stage,n=re.subn(r'(?m)^(XU_CTRL .+?) '+stem+r' ',r'\1 vin_bus '+stem+' ',stage)
    if n!=1: raise ValueError('母线取样缺少唯一控制器实例')
    stem=symbol or stem
    sheet=files['Flyback.asc'].decode('utf8')
    m=re.search(r'(?m)^SYMBOL '+stem+r' (-?\d+) (-?\d+) R0\s*$',sheet)
    if not m: raise ValueError('母线取样未找到控制器原理图坐标')
    x,y=int(m[1])-112,int(m[2])+y_offset
    if re.search(rf'(?m)^FLAG {x} {y} ',sheet): raise ValueError('母线取样端与既有节点重合')
    files[stem+'.asy']+=f'\nPIN -112 {y_offset} LEFT 8\nPINATTR PinName BUS\nPINATTR SpiceOrder {pin_order}\n'.encode()
    files['Flyback.asc']=(sheet+f'\nFLAG {x} {y} vin_bus\n').encode()
    files['power_stage.inc']=stage.encode('ascii')


def l6565_library(source,s):
    """ST L6565, electrical characteristics pp.3–4, figures 13 and 17."""
    if not s['qr_pin_mode']: return source
    lib=source.decode('ascii')
    divider=s['qr_pin_mode']==2
    if divider:
        lib=replace_once(lib,'COM ZCD params:', 'COM ZCD BUS params:')
        sense=(f"Rtop BUS ff {s['qr_vff_top_k']*1000:.12g}\n"
               f"Rbottom ff COM {s['qr_vff_bottom_k']*1000:.12g}")
    else:
        sense='Vffpin ff COM {VFF}'
    # Keep feedback COMP in the amplified-CS domain. Limit physical COMP first,
    # then apply the independent, live line clamp at the PWM comparator.
    lib=replace_once(lib,'Xcomp err active COMP COM GCOMP',sense+'\nXcomp err active command COM GCOMP')
    lib=replace_once(lib,'CMAX={A_CS*CS0*(1-VFF/3)}','''CMAX={A_CS*CS0}
Bcsmax csmax COM V={CS0}*limit(1-V(ff,COM)/3,0,1)
Bcmd COMP COM V=min(V(command,COM),{A_CS}*V(csmax,COM))''')
    lib=replace_once(lib,'2.5+3*V(COMP,COM)/{A_CS*CS0}','limit(2.5+3*V(command,COM)/{A_CS*CS0},2.5,5.5)')
    lib=replace_once(lib,'Rdriver drive GATE {RDRV}', '''Vdrvmon drive drv 0
Dsource drv GATE GDRV
Dsink GATE drv GDRV
.model GDRV D(Ron={RDRV} Roff=1e12 Vfwd=0 Ilimit=.4)
Bimon gate_current COM V=I(Vdrvmon)''')
    lib=replace_once(lib,'max(V(drive,GATE)/{RDRV},0)','max(V(gate_current,COM),0)')
    # The active lower clamp must be overridden before the weak restart source
    # takes over. A direct pull-down still has priority over the starter.
    lib=replace_once(lib,'Dlo low ZCD DLOW',
                    'Blo low ZCD I=limit(V(low,ZCD)/.1,0,if(V(ZCD,COM)<.2,150u,10m))')
    return replace_once(lib,'.model DLOW D(Ron=.1 Roff=1e12 Vfwd=0 Ilimit=10m)','').encode('ascii')


def lm5022_uvlo(s):
    """Bus voltage at the rising and falling UVLO edges, in volts."""
    top = float(s['niso_uvlo_top_k']) * 1e3
    bottom = float(s['niso_uvlo_bottom_k']) * 1e3
    if not (top > 0 and bottom > 0):
        raise ValueError('LM5022 UVLO 分压电阻必须大于零。')
    rising = 1.25 * (1 + top / bottom)
    falling = rising - 20e-6 * top
    if falling <= 0:
        raise ValueError('LM5022 UVLO 迟滞过大，请降低分压电阻。')
    return rising, falling


def noniso_library(source,profile,s):
    """Extend both fast and protected wrappers, preserving their common PWM core."""
    lib=source.decode('ascii')
    def both(target, replacement):
        nonlocal lib
        if lib.count(target)!=2: raise ValueError('Buck/Boost 双控制器模板不匹配 '+target)
        lib=lib.replace(target,replacement)
    if profile in (1,3):
        both('FAULT COM params:', 'FAULT COM BUS params:')
    if profile==3:
        top=s['niso_uvlo_top_k']*1e3
        bottom=s['niso_uvlo_bottom_k']*1e3
        rising, falling = lm5022_uvlo(s)
        both('Rcs CS cs_filtered 1',f'''Rtop BUS uv {top:.12g}
Rbottom uv COM {bottom:.12g}
Bpull COM uv I=20u*V(ok,COM)
Auv uv COM COM COM COM COM ok COM SCHMITT Vt=1.25 Vh=0 Vhigh=1 Vlow=0 Td=5n
Ben pin_en COM V=V(ok,COM)*V(EN,COM)
Rcs CS cs_filtered 1''')
        lib=replace_once(lib,'Xsuper cs_filtered GATE EN VCC','Xsuper cs_filtered GATE pin_en VCC')
        lib=replace_once(lib,'Benabled enabled COM V=if((V(EN,COM)', 'Benabled enabled COM V=if((V(pin_en,COM)')
        note=f'LM5022 母线 UVLO 上升 {rising:.3f} V、下降 {falling:.3f} V，取 20 µA 迟滞源。EN 与 VCC 另行判定。'
    elif profile==1:
        both('ilim COM GNISO_CORE','ilim COM BUS GNISO_CORE')
        lib=replace_once(lib,'ILIM COM params:', 'ILIM COM BUS params:')
        lib=replace_once(lib,'{VM}*{FSW}*V(age,COM)',f"max(0,V(BUS,COM))*{s['niso_ramp_ratio']:.12g}*{{FSW}}*V(age,COM)")
        note='TPS40200 从输入防反后母线实时生成前馈斜坡。'
    elif profile==2:
        both('ilim COM GNISO_CORE','ilim COM FB GNISO_CORE')
        lib=replace_once(lib,'ILIM COM params:', 'ILIM COM FB params:')
        start=lib.index('Vclock clock COM')
        end=lib.index('Bramp RAMP COM',start)
        lib=lib[:start]+'''Aov FB COM COM COM COM COM ov COM SCHMITT Vt=.87 Vh=.01 Vhigh=1 Vlow=0 Td=5n
Bratio ratio COM V=limit(.18+.82*V(FB,COM)/.4,.18,1)
Bphase phase COM V=idtmod({FSW}*V(ratio,COM),0,1)
Bclock clock COM V=if(V(phase,COM)<.01,1,0)
Bage age COM V=V(phase,COM)/{FSW}
Bon active COM V=if((V(EN,COM)>.5)&(V(VCC,COM)>{UVLO})&(V(ov,COM)<.5),1,0)
'''+lib[end:]
        # Blanking and minimum on-time use seconds, not oscillator angle.
        lib=replace_once(lib,'V(age,COM)>={TBLANK}','V(age,COM)>={TBLANK}*V(ratio,COM)')
        lib=replace_once(lib,'V(age,COM)>={max(TBLANK,TONMIN)}','V(age,COM)>={max(TBLANK,TONMIN)}*V(ratio,COM)')
        note='LTC3864 的 FB 达 0.88 V 关断，降至 0.86 V 恢复。低于 0.4 V 线性近似折频至 18%，按归一化周期比较占空比和斜坡。'
    else:
        raise ValueError('未识别的 Buck/Boost 原型')
    return lib.encode('ascii'),note


def mp6005_psr_front_end():
    """Isolated PSR test cell. Sample command and valid demagnetization are inputs.

    CMD represents the equivalent peak CS at 250 kHz, before the 36 mV floor.
    The square-law PFM relation is only the DCM per-cycle energy estimate.
    No PWM plant, proprietary sample scheduler or missing-sample policy implied.
    """
    from psr_loop import APERTURE_FRACTION
    return f"""* MP6005 PSR sampling and DCM energy bench only
.subckt PSR_FRONT CMD FB DEMAG SAMPLE HOLD VALID CSREF FREQ BELOW COM
.param APERTURE={APERTURE_FRACTION/250e3:.12g}
Bpeak CSREF COM V=limit(V(CMD,COM),.036,.16)
Brequest request COM V=250k*limit(V(CMD,COM)/.036,0,1)**2
Bfreq FREQ COM V=max(30k,V(request,COM))
Bbelow BELOW COM V=if(V(request,COM)<30k,1,0)
Bage age COM V=idt(1,0,V(DEMAG,COM)<.5)
Btrack track COM V=if((V(age,COM)>300n)&(V(SAMPLE,COM)>.5)&(V(DEMAG,COM)>.5),1,0)
Bwidth width COM V=idt(1,0,V(track,COM)<.5)
Bvalid VALID COM V=if((V(width,COM)>={{APERTURE}})&(V(track,COM)>.5),1,0)
Bbuffer buffered COM V=V(FB,COM)
Ssample buffered HOLD VALID COM SAMP
.model SAMP SW(Ron=1 Roff=1e12 Vt=.5 Vh=-.01)
Chold HOLD COM 100p
.ends PSR_FRONT
""".encode('ascii')
