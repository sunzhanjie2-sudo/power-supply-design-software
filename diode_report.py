"""Word-native formulas and explicit diode ownership, shared by XLSX export."""
from docx_layout import paragraph,table,equation,figure
from power_stage import fmt_eng
from diode_curves import cleanup_message


def add_diode_report(doc,p,res,*,charts=True):
    models=res.get('diode_models',[])
    if not models:return
    doc.add_heading('3.1 二极管导通损耗与曲线对应',2)
    paragraph(doc,'按拓扑图位号确定导通模型。普通曲线用正向电流 If（A）反查正向压降 Vf（V），多维表用结温和 If 查 Vf。输入防反使用脉冲输入电流，输出防反位于电容之后，使用直流负载电流。')
    equation(doc,'曲线积分：Pcond=1/Ts·∫_0^Ts Vf(If(t))·If(t) dt')
    equation(doc,'等步长周期采样：Pcond=Σ_(k=1)^Nsamples (If,k·Vf(If,k))/Nsamples')
    equation(doc,'未导入曲线：Pcond=Vf·Iavg')
    table(doc,['位号与用途','当前导通模型','导通损耗','恢复损耗','实际正向峰值'],[
        (m['ref']+' · '+m['role'],m['curve_name'] if m['model'] in ('vf_if_curve','lut_vf') else '固定 Vf',
         fmt_eng(m['P_cond'],'W'),fmt_eng(m.get('P_rr',0.),'W'),fmt_eng(m['I_max'],'A'))
        for m in models],[2.05,2.05,1.,1.,1.])
    paragraph(doc,'每个位号的导通损耗只计一次。反向恢复另计 Qrr·Vr·fs，恢复电荷 Qrr 由独立特性表或固定值给出。结温由用户指定。耦合换流与环路仍用固定 Vf 近似。',True)
    bank=p.get('diode_curves',{})
    used=[m for m in models if m['model']=='vf_if_curve']
    for m in used:
        c=bank[m['ref']];src=c.get('source',{})
        if cleanup_message(m):paragraph(doc,m['ref']+'：'+cleanup_message(m)+'。',True)
        paragraph(doc,m['ref']+' → '+c['name']+f"；{len(c['points'])} 点；If 范围 {m['curve_I_min']:.5g}–{m['curve_I_max']:.5g} A。"+
                  (('来源 '+src.get('filename','')+'；SHA256 '+src.get('sha256','')) if src else '来源未声明。'))
        if m['extrapolations']:paragraph(doc,m['ref']+'：'+'；'.join(m['extrapolations'])+'；仅按相邻端点线性趋势估算，外推负压降截为零，不代表数据手册覆盖。',True)
    if used and charts:
        from report_docx import _chart
        for start in range(0,len(used),4):
            group=used[start:start+4]
            def draw(fig,group=group):
                axes=fig.subplots((len(group)+1)//2,2,squeeze=False).ravel()
                for ax,m in zip(axes,group):
                    points=bank[m['ref']]['points']
                    ax.plot([pt[0] for pt in points],[pt[1] for pt in points],color='#2068A0')
                    ax.set(title=m['ref']+' · '+m['curve_name'][:28],xlabel='Vf / V',ylabel='If / A')
                    ax.grid(alpha=.2)
                for ax in axes[len(group):]:ax.set_visible(False)
            figure(doc,_chart((7.1,2.7*((len(group)+1)//2)),draw),
                   f'图 3-D{start//4+1} 二极管正向特性与位号绑定')
