"""System-network reports: topology, loads, diode OR-ing and endpoint units."""
import copy
import json
from pathlib import Path
import re
from zipfile import ZipFile, ZIP_DEFLATED


def architecture(project):
    from io import BytesIO
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.patches import FancyBboxPatch, FancyArrowPatch, Polygon
    from matplotlib import rc_context
    from system_workspace import auto_layout, all_nodes
    from network_layout import DIODE_HALF_HEIGHT, DIODE_HALF_WIDTH, NetworkGeometry, WIDTH, node_height, output_anchor
    p = copy.deepcopy(project)
    saved=copy.deepcopy(p.get('layout',{}));auto_layout(p)
    p['layout']['nodes'].update(saved.get('nodes',{}));p['layout']['diodes']=saved.get('diodes',{})
    positions=p['layout']['nodes']
    entries=list(all_nodes(p))
    geometry = NetworkGeometry(p)
    boxes = geometry.boxes()
    paths = {edge['id']: geometry.routes(edge, boxes) for edge in p['connections']}
    left, top, right, bottom = geometry.bounds(path for group in paths.values() for path in group)
    xmin, xmax = (left-25)/100, (right+25)/100
    ymin, ymax = (-bottom-27)/100, (-top+24)/100
    ratio = (ymax-ymin)/(xmax-xmin)
    with rc_context({'font.sans-serif':['Microsoft YaHei','DejaVu Sans'],'axes.unicode_minus':False,'svg.fonttype':'none','svg.hashsalt':'power-network-layout'}):
        fig=Figure(figsize=(11,max(3,min(9,11*ratio))),layout='constrained');FigureCanvasAgg(fig)
        ax=fig.subplots();ax.set_axis_off()
        for e in p['connections']:
            color='#2376e5' if e['enabled'] else '#a3acba'
            linestyle = '-' if e['enabled'] else '--'
            for route in paths[e['id']]:
                plot = [(x/100, -y/100) for x, y in route]
                ax.plot(*zip(*plot), color=color, lw=1.2, linestyle=linestyle)
                aa, bb = plot[-2:]
                ax.add_patch(FancyArrowPatch(aa, bb, arrowstyle='-|>', mutation_scale=7, color=color,
                                             lw=1.1, shrinkA=0, shrinkB=0, linestyle=linestyle, zorder=4))
            if e['mode']=='diode':
                dp = geometry.diode_point(e)
                mx, my = dp['x']/100, -dp['y']/100
                dw, dh = DIODE_HALF_WIDTH/100, DIODE_HALF_HEIGHT/100
                ax.add_patch(FancyBboxPatch((mx-dw,my-dh),2*dw,2*dh,boxstyle='round,pad=.01,rounding_size=.07',fc='white',ec='#9bb2cd',lw=1,zorder=5))
                ax.add_patch(Polygon([(mx-.21,my+.05),(mx-.11,my),(mx-.21,my-.05)],fc='#edf3ff',ec=color,lw=1,zorder=6))
                ax.plot([mx-.11,mx-.11],[my-.06,my+.06],color=color,lw=1,zorder=6)
                ax.text(mx+.075,my,f"{e['vf']:g} V",fontsize=6,va='center',ha='center',color='#294560',zorder=6)
                ax.text(mx,my+dh+.035,e['id'],fontsize=5.5,va='bottom',ha='center',color='#677e9b',zorder=6)
        for kind,n in entries:
            point = positions[kind+':'+n['id']]
            x,y,height = point['x']/100, -point['y']/100, node_height(n)/100
            dark=kind=='bus';fc={'bus':'#10243b','unit':'#f4f7ff','junction':'#f4efff','load':'#eaf7f1'}[kind]
            ax.add_patch(FancyBboxPatch((x,y-height),WIDTH/100,height,boxstyle='round,pad=.01,rounding_size=.08',fc=fc,ec='#94adc9',lw=1,zorder=3))
            ax.text(x+.14,y-.24,n['id']+' · '+{'bus':'输入源','unit':'电源模块','junction':'二极管 OR','load':'负载'}[kind],fontsize=8,color='#78daeb' if dark else '#2376e5',weight='bold',zorder=4)
            ax.text(x+.14,y-.52,n['name'][:17],fontsize=10,color='white' if dark else '#172c46',weight='bold',zorder=4)
            text=(f"{n['min']:g}–{n['max']:g}V / {n['capacity']:g}W" if dark else
                  f"{n['power']:g}W 负载" if kind=='load' else f"OR 母线容量 {n['capacity']:g}W" if kind=='junction' else n['spec']['topology'])
            ax.text(x+.14,y-.80,text,fontsize=8,color='#b8cbdc' if dark else '#6b7e94',zorder=4)
            if kind=='unit':
                for i,r in enumerate(n['rails'],1):
                    px, py = output_anchor(point, i)
                    ax.text(px/100-.13,-py/100,f"OUT{i} {r['V_out']:.4g}V",fontsize=7,ha='right',va='center',color='#15846d',zorder=4)
            if not n['enabled']:ax.text(x+2.52,y-.23,'停用',fontsize=8,color='#b67726',zorder=4)
        ax.set_xlim(xmin,xmax);ax.set_ylim(ymin,ymax)
        if not entries:ax.text(.5,.5,'供电网络为空',transform=ax.transAxes,ha='center')
        png,svg=BytesIO(),BytesIO();fig.savefig(png,format='png',dpi=150);fig.savefig(svg,format='svg')
        return png.getvalue(),svg.getvalue()


def export_network(project,destination,*,cancelled=lambda:False,progress=lambda *args:None,report_progress=None):
    from ldo_report import fmt
    from system_workspace import normalize_project, checks, all_nodes
    from design_engine.service import calculate,export_report
    from calculation_scheduler import CalculationCancelled
    from docx_layout import new_document,paragraph,table,figure,finalize_book_report
    from design_theme import select,report_name
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill,Alignment
    p=normalize_project(project);review=checks(p)
    capacity_issues=[row['port'] for row in review['capacity'] if not row['ok']]
    interface_issues=[row['unit'] for row in review['interfaces'] if not row['ok']]
    select('default')
    target=Path(destination);work=target.parent/('network-units-'+target.stem);work.mkdir(exist_ok=True)
    doc=new_document('辅源供电网络与设计总览',p['title']+' 修订 '+p['revision'],'系统架构与各模块计算报告')
    doc.add_heading('关键结论',1)
    from report_architecture import conclusion_line
    actions = []
    for item in review['capacity']:
        if not item['ok']:
            actions.append((item['port'], '容量', item['worst_case'],
                            f"核对 {item['allocated']:.5g} W 负担与 {item['capacity']:.5g} W 容量"))
    for item in review['interfaces']:
        if not item['ok']:
            actions.append((item['unit'], '输入接口', item['note'],
                            '先查供电连接' if item['source_min'] is None else '核对上游电压范围和支路压降'))
    for item in review.get('ldo', ()):
        for key,label,action in (('dropout_ok','压差','检查最低输入和压差要求'),
                                 ('current_ok','输出电流','核对满载电流与限流值'),
                                 ('thermal_ok','发热','核对最大功耗和实际散热条件')):
            if item.get(key) is False:
                actions.append((item['unit'], 'LDO', label, action))
    incomplete = not review['coverage_complete']
    conclusion_line(doc,f"已检查 {len(review['cases'])} 个供电工况，{len(actions)} 项需复核。"
                    + ('部分竞争供电组合待检查。' if incomplete else ''),
                    'review' if actions else 'undefined' if incomplete else 'pass')
    todo_header = ['节点或端口','检查项','观察或工况','建议动作']
    if actions:
        table(doc,todo_header,actions,[1.2,1.0,2.1,2.7])
    paragraph(doc,'先看供电架构和最坏分配，再按节点编号打开单元报告核对器件与外特性。',True)
    png,svg=architecture(p);figure(doc,png,'辅源供电网络  二极管符号表示隔离竞争支路，箭头为供电方向')
    doc.add_heading('节点与负载',1)
    nrows=[]
    for kind,n in all_nodes(p):
        detail=(f"{n['min']:g}–{n['max']:g} V / {n['capacity']:g} W" if kind=='bus' else
                f"{n['power']:g} W；允许 {n['min']:g}–{n['max']:g} V，0为不限" if kind=='load' else
                f"{n['capacity']:g} W OR 母线" if kind=='junction' else n['spec']['topology'])
        kind_name = {'bus':'输入源','junction':'OR 汇流','load':'负载','unit':'电源单元'}.get(kind,kind)
        nrows.append((n['id'],n['name'],kind_name,detail,'启用' if n['enabled'] else '停用'))
    table(doc,['节点','名称','类型','配置','状态'],nrows,[.8,1.5,.9,3.1,.6])
    doc.add_heading('供电连接与二极管参数',1)
    erows=[(e['id'],e['source']['id']+('/OUT'+str(e['source']['output']) if e['source']['kind']=='unit' else ''),e['target'],
            '二极管 OR' if e['mode']=='diode' else '直连',f"{e['vf']:g}" if e['mode']=='diode' else '—','启用' if e['enabled'] else '停用') for e in p['connections']]
    table(doc,['连接','上游','下游','方式','Vf / V','状态'],erows,[.8,1.5,1.4,1.1,.7,.7])
    doc.add_heading('正常与备用供电功率预算',1)
    brows=[(r['port'],f"{r['normal']:.5g}",f"{r['allocated']:.5g}",f"{r['capacity']:.5g}",'未超容量' if r['ok'] else '待检查',r['worst_case']) for r in review['capacity']]
    table(doc,['端口','正常 / W','最坏 / W','容量 / W','检查','最坏工况'],brows,[1.2,.85,.85,.85,.85,2])
    paragraph(doc,'开关电源按额定输出功率除以预设效率预算。LDO 按工况输入电压、满载、分压和静态电流预算。每个竞争工况选取对应供电支路。',True)
    paragraph(doc,review['method'],True)
    doc.add_heading('输入电压与失电检查',1)
    irows=[(r['unit'],r['name'],'无供电' if r['source_min'] is None else f"{r['source_min']:.5g}–{r['source_max']:.5g}",
            f"{r['design_min']:.5g}–{r['design_max']:.5g}",r['note'],'电压覆盖' if r['ok'] else '待检查') for r in review['interfaces']]
    table(doc,['节点','名称','可用 / V','设计 / V','供电状态','电压检查'],irows,[.8,1.3,1.1,1.1,1.6,.7])
    doc.add_heading('竞争二极管导通损耗估算',1)
    drows=[(r['connection'],r['source'],r['target'],f"{r['vf']:.5g}",f"{r['loss']:.5g}") for r in review['diode_losses'] if r['vf']]
    if drows:
        table(doc,['连接','上游','下游','Vf / V','最大损耗 / W'],drows,[1,1.7,1.7,1,1.4])
        paragraph(doc,'导通损耗按支路电流乘固定 Vf 估算。同压支路分别按独占供电计算。',True)
    else:
        paragraph(doc,'本次没有配置非零正向压降的竞争支路。')
    linear_rows=[(r['unit'],fmt(r['max_loss']),fmt(r['max_Tj']),'满足' if r['dropout_ok'] else '压差不足','满足' if r['thermal_ok'] else '热设计需核对') for r in review.get('ldo',[])]
    if linear_rows:
        doc.add_heading('LDO 静态损耗与热设计',1)
        table(doc,['单元','最大芯片损耗 / W','最高估算结温 / °C','压差','温升检查'],linear_rows,[1.3,1.4,1.5,1.1,1.8])
    files=[];outcomes=[]
    for i,u in enumerate(p['units']):
        if cancelled():raise CalculationCancelled()
        progress(i,len(p['units']),u['id']+' 正在计算 Vinmin / Vinmax')
        try:
            report_name(u['id']+' '+u['name']);spec=dict(u['spec'],__web_project_title=u['id']+' '+u['name'])
            from ldo import is_ldo
            if is_ldo(spec):
                from system_workspace import prepare_unit
                from power_units import export_ldo
                spec=dict(prepare_unit(p,u['id'])['spec'],__web_project_title=u['id']+' '+u['name'])
                safe=re.sub(r'[^\w\u4e00-\u9fff-]','_',u['id']+'_'+u['name'])[:90]
                for suffix in ('docx','xlsx','json'):
                    path=work/(safe+'.'+suffix);export_ldo(spec,path);files.append(path)
                outcomes.append(dict(id=u['id'],name=u['name'],status='完成',design_type='ldo',successful_cases=4,total_cases=4))
                progress(i+1,len(p['units']),u['id']+' 完成');continue
            run=calculate(spec,analysis='endpoints',include_efficiency=True,include_cross_regulation=p['includeCrossRegulation'],cancelled=cancelled)
            safe=re.sub(r'[^\w\u4e00-\u9fff-]','_',u['id']+'_'+u['name'])[:90]
            for suffix in ('docx','xlsx'):
                path=work/(safe+'.'+suffix);export_report(run,path);files.append(path)
            valid=sum(not c.get('error') and c.get('result') is not None for c in run.runtime_bundle()['cases'])
            outcomes.append(dict(id=u['id'],name=u['name'],successful_cases=valid,total_cases=2,status='完成' if valid==2 else '部分工况未完成'))
            config=work/(safe+'.json');config.write_text(json.dumps(spec,ensure_ascii=False,indent=2),encoding='utf-8');files.append(config)
        except CalculationCancelled:raise
        except Exception as exc:outcomes.append(dict(id=u['id'],name=u['name'],status='计算或报告失败',error=str(exc)))
        progress(i+1,len(p['units']),u['id']+' '+outcomes[-1]['status'])
    if report_progress:
        report_progress('汇总供电预算、输入接口和逐单元结果。')
    doc.add_heading('独立单元交付状态',1)
    table(doc,['模块','名称','状态','说明'],[(r['id'],r['name'],r['status'],r.get('error','详见单元报告')) for r in outcomes],[.8,1.8,1.1,3.3])
    finalize_book_report(doc)
    overview=work/'00_辅源供电网络与设计总览.docx';doc.save(overview);files.insert(0,overview)
    workbook=Workbook();workbook.remove(workbook.active)
    sheets=[('关键结论',['检查','结果','涉及节点'],[
                ('容量',len(capacity_issues),'、'.join(capacity_issues)),
                ('输入接口',len(interface_issues),'、'.join(interface_issues)),
                ('LDO 待复核',sum(a[1]=='LDO' for a in actions),'、'.join(dict.fromkeys(a[0] for a in actions if a[1]=='LDO'))),
                ('工况覆盖','完整' if review['coverage_complete'] else '部分组合待检查','')]),
            ('节点与负载',['节点','名称','类型','配置','状态'],nrows),('供电连接',['连接','上游','下游','方式','Vf/V','状态'],erows),
            ('功率预算',['端口','正常W','最坏W','容量W','检查','最坏工况'],brows),('输入与失电',['节点','名称','可用V','设计V','供电状态','检查'],irows),
            ('二极管估算',['连接','上游','下游','Vf/V','最大损耗W'],drows),
            ('竞争供电工况',['工况','供电情形','分配端口数','选中支路数','失电节点'],
             [(c['name'],'正常' if c['normal'] else '替代工况',len(c['allocated']),len(c['routes']),'、'.join(c['unavailable']) or '无') for c in review['cases']]),
            ('端口分配',['工况','端口','分配功率 / W'],
             [(c['name'],port,power) for c in review['cases'] for port,power in c['allocated'].items()]),
            ('供电支路',['工况','受电节点','选中连接'],
             [(c['name'],node,link) for c in review['cases'] for node,link in c['routes'].items()])]
    if actions:
        sheets.insert(1, ('优先复核',todo_header,actions))
    if linear_rows:sheets.append(('LDO损耗与温升',['单元','最大芯片W','估算结温°C','压差','温升'],linear_rows))
    for name,header,rows in sheets:
        sheet=workbook.create_sheet(name);sheet.append(header)
        sheet.sheet_view.showGridLines=False
        sheet.print_title_rows='1:1'
        sheet.sheet_properties.pageSetUpPr.fitToPage=True
        sheet.page_setup.fitToWidth=1
        sheet.page_setup.fitToHeight=0
        sheet.row_dimensions[1].height=24
        for row in rows:sheet.append(row)
        sheet.freeze_panes='A2';sheet.auto_filter.ref=sheet.dimensions
        for cell in sheet[1]:cell.fill=PatternFill('solid',fgColor='173B64');cell.font=Font(color='FFFFFF',bold=True)
        for col in sheet.columns:
            letter=col[0].column_letter
            length=max(sum(2 if ord(ch)>127 else 1 for ch in str(c.value or '')) for c in col[:50])
            sheet.column_dimensions[letter].width=min(64,max(16,length+4))
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.alignment=Alignment(vertical='top',wrap_text=True)
                if cell.row%2==0:
                    cell.fill=PatternFill('solid',fgColor='F2F7FC')
                if cell.value in ('待检查','压差不足','热设计需核对','部分组合待检查'):
                    cell.font=Font(color='9D2E28',bold=True)
                    cell.fill=PatternFill('solid',fgColor='FEECEB')
                if isinstance(cell.value,str):cell.data_type='s'
    excel=work/'00_供电网络预算.xlsx';workbook.save(excel);files.append(excel)
    manifest=dict(schema_version='power.system-delivery/2',title=p['title'],revision=p['revision'],units=outcomes,
                  budget=review['capacity'],interfaces=review['interfaces'],method=review['method'],coverage_complete=review['coverage_complete'],
                  supply_cases=[{k:c[k] for k in ('name','normal','allocated','routes','unavailable')} for c in review['cases']])
    if cancelled():raise CalculationCancelled()
    if report_progress:
        report_progress('正在打包计算工况、单元报告和系统工程。')
    with ZipFile(target,'w',compression=ZIP_DEFLATED) as z:
        for f in files:z.write(f,f.name)
        z.writestr('系统工程.json',json.dumps(p,ensure_ascii=False,indent=2))
        z.writestr('供电网络.svg',svg);z.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False,indent=2))
    return dict(path=str(target),media_type='application/zip',units=outcomes,successful=sum(r['status']=='完成' for r in outcomes),total=len(outcomes))
