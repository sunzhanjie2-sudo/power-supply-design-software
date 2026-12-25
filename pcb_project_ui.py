"""KiCad link for a single design. Tk reads only snapshots made on its own thread."""
from copy import deepcopy
import os
from pathlib import Path
from queue import Empty, Queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from calculation_scheduler import CalculationCancelled
import pcb_project as pcb
from scrollable_results import ScrollableResults


def _values(key,L,R):
    if L is None:
        return '—'
    if key in pcb.CAPS:
        return f'{L*1e12:.2f} pF'
    return f'{L*1e9:.2f} / {R*1e3:.2f}' if R is not None else f'{L*1e9:.2f} / —'


class PcbPanel:
    def __init__(self,parent,owner):
        self.owner=owner
        self.frame=ttk.Frame(parent,padding=8)
        self.frame.pack(fill='both',expand=True)
        self.window=self.frame.winfo_toplevel()
        self.revision=getattr(owner,'_design_load_revision',0)
        self.job=self.data=self.proposal=None
        self._initial=True
        self._dead=False
        self._timers=set()
        self._watch_key=None
        self._link=deepcopy(getattr(owner,'_pcb_link',{}))
        self._dirty=False
        self.buttons={}
        style=ttk.Style(parent)
        self.font=('Microsoft YaHei UI',-15)
        style.configure('PCB.Treeview',font=self.font,rowheight=31)
        style.configure('PCB.Treeview.Heading',font=(*self.font,'bold'))
        style.configure('PCB.TButton',font=self.font,padding=(8,6))
        style.configure('PCB.TEntry',font=self.font,padding=5)
        self.frame.bind('<Destroy>',self._destroy,add='+')
        self.path=tk.StringVar(parent,self._link.get('board',''))
        self.tool=tk.StringVar(parent,getattr(owner,'_pcb_tool','') or pcb.find_cli())
        self.folder=tk.StringVar(parent,str(Path.home()/'开关电源设计'/'PCB'))
        self.query=tk.StringVar(parent,'')
        self.header=self._label(self.frame,'未关联 · 选择 KiCad 工程文件或板卡目录',True)
        bar=ttk.Frame(self.frame)
        bar.pack(fill='x',pady=(6,3))
        e=ttk.Entry(bar,textvariable=self.path,font=self.font,style='PCB.TEntry')
        e.pack(side='left',fill='x',expand=True)
        e.bind('<Return>',lambda _e:self.open())
        self._button(bar,'选择工程',self.browse)
        self._button(bar,'选目录',lambda:self.browse(True))
        self._button(bar,'读取 / 刷新',self.open)
        self._button(bar,'解除关联',self.unlink)
        controls=ttk.Frame(self.frame)
        controls.pack(fill='x',pady=(2,5))
        self._button(controls,'关联到单元',self.bind)
        self._button(controls,'重新提取',self.extract)
        self._button(controls,'回填并复算',self.apply)
        self._button(controls,'关联并预览',self.preview)
        self._button(controls,'撤销回填',self.restore)
        self._button(controls,'停止',self.cancel)
        self._button(controls,'打开输出目录',self.output_dir,right=True)
        self.status=self._label(self.frame,'先读取板卡，核对图板和回路，再按需回填。关联操作不会改动原始 KiCad 工程。')
        scroller=ScrollableResults(self.frame)
        scroller.pack(fill='both',expand=True,pady=(4,0))
        body=scroller.content
        row=ttk.Frame(body)
        row.pack(fill='x')
        row.columnconfigure(0,weight=60,uniform='pc')
        row.columnconfigure(1,weight=40,uniform='pc')
        left=ttk.Frame(row,padding=(0,0,9,0))
        left.grid(row=0,column=0,sticky='nsew')
        right=ttk.Frame(row)
        right.grid(row=0,column=1,sticky='nsew')
        self._label(left,'回路参数　·　电感 nH / 电阻 mΩ（80 °C）',True)
        self.loops=self._tree(left,[('回路',120),('当前设计',120),('图板提取',120),('回填去向',143)],10)
        self.detail=self._label(left,'回填将替换相应的板级参数，保留绕组、封装和吸收参数。')
        self.loss=self._label(left,'')
        search=ttk.Frame(right)
        search.pack(fill='x',pady=(0,4))
        ttk.Label(search,text='器件定位',font=(*self.font,'bold')).pack(side='left',padx=4)
        ttk.Entry(search,textvariable=self.query,font=self.font,width=12).pack(side='left',fill='x',expand=True)
        self.query.trace_add('write',lambda *_:self._parts())
        self._button(search,'转到拓扑',self.locate)
        self.parts=self._tree(right,[('板端',62),('设计',76),('型号 / 标称',132),('面',55)],10)
        self.parts.bind('<Double-1>',lambda _:self.locate())
        self.parts.bind('<<TreeviewSelect>>',lambda _:self._info())
        self.info=self._label(right,'输入位号或型号筛选。双击可跳转至对应的拓扑器件。')
        options=ttk.Frame(body)
        options.pack(fill='x',pady=5)
        self._button(options,'导入寄生 JSON',self.import_loops)
        self._button(options,'选择端口 JSON',self.choose_ports)
        self._button(options,'查看板卡目录',self.board_dir)
        self._button(options,'另存同版设计副本',self.save_copy)
        self.source=self._label(body,'')
        for label,var,callback in [('KiCad CLI',self.tool,self.select_tool),('寄生提取目录',self.folder,self.select_folder)]:
            line=ttk.Frame(body)
            line.pack(fill='x',pady=2)
            ttk.Label(line,text=label,width=15,font=self.font).pack(side='left')
            ttk.Entry(line,textvariable=var,font=self.font).pack(side='left',expand=True,fill='x')
            self._button(line,'选择…',callback,managed=False)
        self._label(body,'关联并预览会在工作台打开「⑬ PCB 预览」。三维装配使用 KiCad，二维铜层使用随附的 pcbnew。重新提取需要端口 JSON。')
        self.path.trace_add('write',self._edited)
        self._actions()
        self._after(1200,self._watch)

    def _label(self,frame,text,title=False):
        label=ttk.Label(frame,text=text,justify='left',anchor='w',wraplength=360,padding=(5,4),
                        foreground='#104c68' if title else '#254961',
                        font=(*self.font,'bold') if title else self.font)
        label.pack(fill='x')
        label.bind('<Configure>',lambda e:label.configure(wraplength=max(180,e.width-16))
                   if abs(int(label.cget('wraplength'))-e.width+16)>2 else None)
        return label

    def _button(self,frame,label,command,right=False,managed=True):
        def safe():
            try:
                command()
            except (OSError,ValueError,KeyError,TypeError,tk.TclError) as exc:
                self._message('待复核 · '+str(exc),True)
        button=ttk.Button(frame,text=label,style='PCB.TButton',width=-5,command=safe)
        button.pack(side='right' if right else 'left',padx=(0,6) if right else (0,4))
        if managed:
            self.buttons[label]=button

    @staticmethod
    def _tree(parent,cols,height):
        frame=ttk.Frame(parent)
        frame.pack(fill='x',pady=4)
        tree=ttk.Treeview(frame,show='headings',columns=list(range(len(cols))),style='PCB.Treeview',
                          height=height,selectmode='browse')
        for i,(name,w) in enumerate(cols):
            tree.heading(i,text=name)
            tree.column(i,width=w,minwidth=min(w,52),anchor='center')
        scroll=ttk.Scrollbar(frame,orient='vertical',command=tree.yview)
        scroll.pack(side='right',fill='y')
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side='left',fill='x',expand=True)
        tree.tag_configure('alt',background='#eff6fc')
        tree.tag_configure('change',foreground='#995507',background='#fff5e5')
        return tree

    def _after(self,delay,fn):
        def run():
            self._timers.discard(token)
            if not self._dead:
                fn()
        token=self.frame.after(delay,run)
        self._timers.add(token)

    def _destroy(self,e):
        if e.widget is self.frame:
            self._dead=True
            self.cancel()
            for t in self._timers:
                self.frame.after_cancel(t)
            self._timers.clear()

    def _message(self,msg,error=False):
        self.status.configure(text=str(msg),foreground='#a04015' if error else '#116963')

    def _actions(self):
        ready=bool(self.data) and not self._dirty
        conditions={'关联到单元':ready,'回填并复算':ready and self.proposal is not None,
                    '重新提取':ready,'关联并预览':ready,'查看板卡目录':bool(self.data),
                    '导入寄生 JSON':ready,'选择端口 JSON':ready,'解除关联':bool(self._link),
                    '另存同版设计副本':ready and self.data.get('input') and self.data.get('loops'),
                    '撤销回填':'before' in self._link,'转到拓扑':ready}
        for key,b in self.buttons.items():
            enabled=self.job is not None if key=='停止' else self.job is None and conditions.get(key,True)
            b.configure(state='normal' if enabled else 'disabled')

    def _edited(self,*_):
        if self.data and self.path.get()!=self.data['board']:
            self._dirty=True
            self._message('路径已编辑，请读取后核对。表格仍为上次快照。',True)
            self._actions()

    def _stamp(self):
        def stamp(path):
            stat=Path(path).stat()
            return stat.st_mtime_ns,stat.st_size
        return tuple(stamp(self.data[k]) for k in ('board','loop_file','ports','input') if self.data.get(k))

    def _watch(self):
        try:
            if self.data and not self._dirty and self.job is None and self.window.winfo_viewable():
                try:
                    changed=self._stamp()!=self._watch_key
                except OSError:
                    changed=True
                if changed:
                    self._dirty=True
                    self.header.configure(text='待复核 · 图板或关联文件有变化，当前计算保留上次参数快照')
                    self._message('请读取最新图板，再选择同版记录或重新提取。',True)
                    self._actions()
                elif self._applied():
                    self._loss()
        finally:
            self._after(1200,self._watch)

    def _alive(self):
        return self.revision==getattr(self.owner,'_design_load_revision',0) and not getattr(self.owner,'_closing',False)

    def cancel(self):
        if self.job:
            self.job.set()

    def _start(self,title,work,done):
        if self.job or not self._alive():
            return
        event=self.job=threading.Event()
        queue=Queue()
        path=self.path.get()
        self._actions()
        self._message('运行中 · '+title)
        def check():
            if event.is_set():
                raise CalculationCancelled()
        def worker():
            try:
                result=work(check,lambda m:queue.put(('progress',m)))
                check()
                queue.put(('result',result))
            except CalculationCancelled:
                queue.put(('cancel',None))
            except Exception as exc:
                queue.put(('error',str(exc)))
        def poll():
            while True:
                try:
                    kind,value=queue.get_nowait()
                except Empty:
                    self._after(75,poll)
                    return
                if kind=='progress':
                    self._message('运行中 · '+value)
                    continue
                self.job=None
                self._actions()
                if event.is_set() or kind=='cancel' or not self._alive() or path!=self.path.get():
                    self._message('已取消或工程已切换，本次结果未应用。')
                elif kind=='error':
                    self._message('待复核 · '+value,True)
                else:
                    try:
                        done(value)
                    except Exception as exc:
                        self._message('待复核 · '+str(exc),True)
                return
        threading.Thread(target=worker,daemon=True,name='pcb-kiCad').start()
        self._after(75,poll)

    def refresh(self):
        if self._initial:
            self._initial=False
            if self.path.get():
                self.open(self._link.get('loop_file'),self._link.get('ports'))
        elif self.data and not self.job and not self._dirty:
            self._render()

    def browse(self,directory=False):
        path=filedialog.askdirectory(parent=self.window) if directory else filedialog.askopenfilename(
            parent=self.window,filetypes=[('KiCad 工程或图板','*.kicad_pro *.kicad_pcb *.kicad_sch')])
        if path:
            self.path.set(path)
            self.open()

    def open(self,loops=None,ports=None):
        path=self.path.get().strip().strip('"')
        if not path:
            self.browse()
            return
        self._dirty=True
        def read(check,progress):
            d=pcb.scan(path,loops)
            if loops and not d.get('loop_file') and not d['warnings']:
                d['warnings'].append('已关联的寄生文件缺失。请重新提取或指定同版文件。')
            if ports and Path(ports).is_file():
                d['ports']=ports
            return d
        self._start('读取图板、位号和版本记录',read,self._loaded)

    def _loaded(self,d):
        self.data=d
        self.path.set(d['board'])
        self._watch_key=self._stamp()
        self._dirty=False
        self._parts()
        self._render()

    def _applied(self):
        return bool(self._link.get('applied')) and self._link['applied']==self.owner._parasitic_config

    def _inputs(self):
        cfg=self.owner._current_spec(check_curve_sources=False)
        cfg[pcb.LINK]=deepcopy(self._link)
        return cfg

    def _render(self):
        d=self.data
        self.proposal=None
        linked=self._link.get('board')==d['board'] and self._link.get('board_sha256')==d['sha']
        same=linked and self._link.get('loop_sha256')==d.get('loop_sha','')
        applied=self._applied() and same
        state='已回填' if applied else '保留原参数' if self.owner._parasitic_config else '未回填'
        self.header.configure(text=f'{"已关联" if linked else "待关联"}　·　{d["revision"]}　·　{len(d["parts"])} 个位号　·　{state}　·　图板 {d["sha"][:12]}')
        loops=d.get('loops') or {}
        eq=loops.get('equivalents',{})
        errors=list(d['warnings'])
        if self._link and not same:
            errors.append('当前图板或提取记录与原关联不同，回填前请核对。')
        if not loops and not errors:
            errors.append('没有同版寄生记录，可继续查看三维结构，或选择端口后重新提取。')
        if loops:
            try:
                self.proposal=pcb.propose(d,self._inputs())
            except (OSError,ValueError,KeyError,TypeError,tk.TclError) as exc:
                errors.append('暂不可回填 · '+str(exc))
        raw=self.owner._parasitic_config
        current={'parasitic_config':raw}
        next_cfg=self.proposal or {}
        self.loops.delete(*self.loops.get_children())
        for i,(key,row) in enumerate([*eq.items(),*loops.get('foil_overlap',{}).items()]):
            name={**pcb.LOOPS,**pcb.CAPS}.get(key,key)
            cap='capacitance_F' in row
            old=pcb.circuit_values(current,key)
            new=(row['capacitance_F'],None) if cap else (row['inductance_H'],row['resistance_80_ohm'])
            dest='仅查看'
            if pcb.circuit_values(next_cfg,key)[0] is not None:
                dest='原边绕组' if key=='P' else pcb.RAILS.get(key,key) if key in pcb.RAILS or key.startswith('OUT') else 'QR 仿真支路'
            tag='change' if old!=new and dest!='仅查看' else 'alt' if i%2 else ''
            self.loops.insert('','end',values=(name,_values(key,*old),_values(key,*new),dest),tags=(tag,))
        mode=(next_cfg.get('parasitic_config') or {}).get('mode')
        guidance=('多路 QR 保留快速工作点。铜阻用于下方独立估算，完整板级支路进入 LTspice。'
                  if mode=='fast' else '原副边铜路进入瞬态计算与仿真。' if mode else '请选择与板卡匹配的计算输入。')
        if self.proposal and self.proposal['topology']=='QR-FLYBACK':
            from qr_bias import uses_auxiliary
            if uses_auxiliary(self.proposal):
                guidance+=' OUT2 为芯片提供 VCC。'
            else:
                guidance+=' 芯片使用独立 VCC，OUT2 电压与 VCC 分开统计。'
        self.detail.configure(text=('已采用 · ' if applied and self.proposal else '回填后 · ' if self.proposal else '')+guidance)
        self._loss()
        self.source.configure(text='端口　'+(d['ports'] or '未指定')+'\n寄生　'+(d['loop_file'] or '未读取')+
                              '\n设计　'+(d['input'] or '未发现唯一计算输入'))
        self._message('　'.join(errors) if errors else ('图板和寄生记录一致。保存电源工程可保留关联。' if applied else
                      '图板和寄生记录一致。橙色行将替换现有值。回填并复算时自动关联。'),bool(errors))
        self._actions()

    def _loss(self):
        text=''
        if self._applied() and self._link.get('board_sha256')==self.data['sha']:
            if getattr(self.owner,'_snapshot_valid',False) and self.owner._last:
                last=self.owner._last
                estimates=pcb.copper_estimates(last['res'],{'parasitic_config':self.owner._parasitic_config})
                if estimates:
                    text=f'按 {last["p"]["V_in"]:g} V 绕组有效值估算铜损 {sum(estimates.values())*1e3:.2f} mW。仅含原副边及已拆出的源极，不重复计入效率。'
            else:
                text='等待有效计算快照后显示铜损估算。'
        self.loss.configure(text=text)

    def _parts(self):
        if not self.data:
            return
        old=self.parts.selection()
        focus=old[0] if old else getattr(self.owner,'_topology_ref',None)
        q=self.query.get().strip().upper()
        self.parts.delete(*self.parts.get_children())
        for i,r in enumerate(self.data['parts']):
            if q not in (' '.join([r['ref'],r['source'],r['value']])).upper():
                continue
            self.parts.insert('','end',iid=r['ref'],values=(r['ref'],r['source'],r['value'],
                              '底' if r['layer']=='B.Cu' else '顶'),tags=('alt' if i%2 else '',))
            if focus in (r['ref'],r['source']):
                self.parts.selection_set(r['ref'])
                self.parts.see(r['ref'])
        self._info()

    def _selected(self):
        keys=self.parts.selection()
        if keys and self.data:
            return next((p for p in self.data['parts'] if p['ref']==keys[0]),None)

    def _info(self):
        p=self._selected()
        text='可按板端位号、设计位号或型号搜索。'
        if p:
            text=f'{p["ref"]}　→　{p["source"]}　·　{p["value"]}'
            if p['at']:
                text+=f'\n封装锚点 {p["at"][0]:g}, {p["at"][1]:g} mm　·　{p["angle"]:g}°'
        self.info.configure(text=text)

    def locate(self):
        p=self._selected()
        if not p or self._dirty:
            return
        if not self.owner._snapshot_valid:
            raise ValueError('请等待电路计算完成')
        self.owner._ensure_topology_scene()
        if p['source'] not in self.owner.topology_rows:
            raise ValueError('该位号未映射到当前设计拓扑')
        self.owner._view_bom_ref(p['source'])
        self.owner._select_topology_ref(p['source'],source='bom')
        self.window.withdraw()

    def bind(self):
        self._verify()
        link=pcb.binding(self.data)
        if all(self._link.get(k)==link.get(k) for k in ('board_sha256','loop_sha256')):
            link={**self._link,**link}
        elif self._link.get('applied') and not messagebox.askyesno('关联新图板',
                '只更换关联，保留原计算参数并移除旧回填的撤销记录。继续吗？',parent=self.window):
            return
        self._link=self.owner._pcb_link=link
        self.owner._pcb_tool=self.tool.get().strip().strip('"')
        self._render()
        self._message('已关联到本单元。请保存电源工程。寄生参数保持原值。')
        return True

    def _verify(self):
        if not self._alive() or self._dirty or self._stamp()!=self._watch_key:
            raise ValueError('板卡或设计输入已变化，请刷新后操作')
        if pcb.digest(self.data['board'])!=self.data['sha']:
            raise ValueError('图板内容已变化，请重新读取')

    def apply(self):
        self._verify()
        cfg=pcb.propose(self.data,self._inputs())
        if self.proposal is None or cfg[pcb.LINK]!=self.proposal[pcb.LINK] or cfg['topology']!=self.proposal['topology']:
            self._render()
            self._message('参数有变化，已刷新差异。请核对后再次点击回填。',True)
            return
        self._link=self.owner._pcb_link=cfg[pcb.LINK]
        self.owner._pcb_tool=self.tool.get().strip().strip('"')
        self.owner._parasitic_config=cfg['parasitic_config']
        self.owner.schedule_update()
        self._render()

    def restore(self):
        if not self._alive() or 'before' not in self._link:
            return
        if not self._applied():
            raise ValueError('回填后寄生参数已被编辑，已保留手动修改。')
        self.owner._parasitic_config=deepcopy(self._link['before'])
        self._link=self.owner._pcb_link={k:v for k,v in self._link.items() if k not in ('applied','before')}
        self.owner.schedule_update()
        if self.data and not self._dirty:
            self._render()
        self._actions()
        self._message('已恢复回填前的参数，保留图板关联。')

    def unlink(self):
        if not messagebox.askyesno('解除关联','保留当前计算参数，移除文件关联和回填撤销记录。继续吗？',parent=self.window):
            return
        self.owner._pcb_link=self._link={}
        self._actions()
        if self.data and not self._dirty:
            self._render()
        else:
            self.header.configure(text='未关联')
        self._message('已解除关联，当前计算参数保持不变。')

    def import_loops(self):
        file=filedialog.askopenfilename(parent=self.window,filetypes=[('回路提取 JSON','*.json')])
        if file:
            self.open(file,self.data['ports'])

    def choose_ports(self):
        file=filedialog.askopenfilename(parent=self.window,filetypes=[('端口 JSON','*.json')])
        if file:
            self.data['ports']=file
            self._watch_key=self._stamp()
            self._render()
            self._message('已选择提取端口。点击重新提取后核对差异。')

    def select_tool(self):
        file=filedialog.askopenfilename(parent=self.window,filetypes=[('KiCad 命令行','kicad-cli.exe')])
        if file:
            self.tool.set(file)

    def select_folder(self):
        folder=filedialog.askdirectory(parent=self.window)
        if folder:
            self.folder.set(folder)

    def _run_args(self):
        self._verify()
        path=Path(self.tool.get().strip().strip('"'))
        if path.name.lower()!='kicad-cli.exe' or not path.is_file():
            raise ValueError('请选择已安装的 kicad-cli.exe')
        base=self.folder.get().strip()
        if not base:
            raise ValueError('请选择预览与提取目录')
        return deepcopy(self.data),path,pcb.task_folder(base)

    def extract(self):
        if not self.data.get('ports'):
            self.choose_ports()
            if not self.data.get('ports'):
                return
        args=self._run_args()
        self._start('从当前 PCB 重提取',lambda check,progress:pcb.reextract(*args,check,progress),self._loaded)

    def preview(self):
        focus=(self._selected() or {}).get('ref','')
        if self.bind():
            self.window.withdraw()
            self.owner._open_pcb_preview(focus)

    def save_copy(self):
        self._verify()
        file=filedialog.asksaveasfilename(parent=self.window,defaultextension='.json',
             initialfile=self.data['revision']+'-已关联.json',filetypes=[('电源单元','*.json')])
        if not file:
            return
        if Path(file).exists():
            raise ValueError('为保护原始工程，请使用新的文件名')
        cfg=pcb.propose(self.data,pcb.load(self.data['input']))
        pcb.write(file,cfg)
        self._message('已另存同版计算参数及图板关联。本单元保持原样。')

    def board_dir(self):
        os.startfile(str(Path(self.data['board']).parent))

    def output_dir(self):
        folder=Path(self.folder.get()).expanduser().resolve()
        folder.mkdir(parents=True,exist_ok=True)
        os.startfile(str(folder))
