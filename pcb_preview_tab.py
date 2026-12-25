"""Lazy, single-unit PCB page. No external viewer, no changes to electrical parameters."""
from copy import deepcopy
from pathlib import Path
import queue
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog

import pcb_project as pcb


def _stamp(link):
    if not link.get('board'):
        return ()
    board=Path(link['board'])
    root=board.parent.parent if board.parent.name.lower()=='kicad' else board.parent
    files=[board,board.parent/'BOM.csv',root/'BOM.csv',root/'核查'/'Elmer热核查.json',
           root/'核查'/'全器件与磁件热裕量.csv']
    if link.get('loop_file'):
        files.append(Path(link['loop_file']))
    else:
        files.extend((root/'图板复核'/'local-loops.json',board.parent/'local-loops.json',root/'local-loops.json'))
    def stat(path):
        try:
            s=path.stat()
            return s.st_size,s.st_mtime_ns
        except OSError:
            return None
    return (link.get('board_sha256'),link.get('loop_sha256'),tuple((str(p),stat(p)) for p in files))


def _export(out,stop,link,cli,snapshot,focus,cached):
    """Only serialized/copy-owned input and a queue cross the worker boundary."""
    def check():
        if stop.is_set():
            raise InterruptedError('预览已取消')
    temp=None
    try:
        from pcb_view_data import build
        result=build(link,cli or pcb.find_cli(),snapshot,focus,cached,check,
                     lambda text:out.put(('progress',text)))
        check()
        html,geometry,data=result
        temp=tempfile.TemporaryDirectory(prefix='pcb-tab-',ignore_cleanup_errors=True)
        path=Path(temp.name)/'board.html'
        path.write_text(html,encoding='utf8')
        check()
        out.put(('document',(temp,path,geometry,data)))
        temp=None
    except Exception as exc:
        out.put(('error',str(exc)))
    finally:
        if temp:
            temp.cleanup()


class PcbPreviewTab:
    def __init__(self,owner):
        self.owner=owner
        self.page=owner.tab_pcb
        self.view=self.cache=self.document=self.path=None
        self.job=self.timer=self.key=self.focus=self.requested=None
        self.messages=queue.SimpleQueue()
        self.closed=self.ready=False
        self.parts={}
        self.signature=()
        self.snapshot=None
        self.next_check=0.
        self.loading_at=0.
        self.status=tk.StringVar(self.page)
        bar=ttk.Frame(self.page)
        bar.pack(fill='x',pady=(2,4))
        ttk.Button(bar,text='PCB 工程…',command=self.configure,style='TopologyTool.TButton').pack(side='left',padx=3)
        self.refresh_button=ttk.Button(bar,text='刷新预览',command=self.reload,style='TopologyTool.TButton')
        self.refresh_button.pack(side='left')
        self.save=ttk.Button(bar,text='另存预览…',command=self.save_copy,style='TopologyTool.TButton',state='disabled')
        self.save.pack(side='right',padx=4)
        ttk.Label(bar,textvariable=self.status,style='TopologyMeta.TLabel',anchor='w').pack(side='left',padx=10,fill='x',expand=True)
        self.body=tk.Frame(self.page,bg='#10263f')
        self.body.pack(fill='both',expand=True)
        self.frame=tk.Frame(self.body,bg='#10263f')
        self.note=tk.Frame(self.body,bg='#10263f')
        self.title=tk.Label(self.note,bg='#10263f',fg='#f4fbff',font=('Microsoft YaHei UI',-23,'bold'))
        self.title.pack(pady=8)
        self.detail=tk.Label(self.note,bg='#10263f',fg='#bcd0e4',justify='center',wraplength=660,
                             font=('Microsoft YaHei UI',-15))
        self.detail.pack(pady=(4,15))
        self.connect=ttk.Button(self.note,text='关联 KiCad 工程…',style='TopologyTool.TButton',command=self.configure)
        self.body.bind('<Configure>',lambda e:self.detail.configure(wraplength=max(190,e.width-70)))
        self.page.bind('<Destroy>',lambda e:self.close() if e.widget is self.page else None,add='+')

    def configure(self):
        self.owner._open_simulation_center('pcb')

    def _notice(self,title,text,action=True):
        self.ready=False
        self.save.configure(state='disabled')
        self.frame.place_forget()
        self.title.configure(text=title)
        self.detail.configure(text=text)
        if action:
            self.connect.pack()
        else:
            self.connect.pack_forget()
        self.note.place(relx=.5,rely=.47,anchor='center')

    def _cancel(self):
        if self.job:
            self.job[0].set()
            self.job=None
        self.loading_at=0
        self.refresh_button.configure(text='刷新预览')

    def _release(self):
        if self.view:
            self.view.close()
            self.view=None
        self.messages=queue.SimpleQueue()
        if self.document:
            self.document.cleanup()
            self.document=self.path=None
        self.parts={}

    def close(self):
        if self.closed:
            return
        self.closed=True
        if self.timer:
            self.page.after_cancel(self.timer)
        if self.job:
            self.job[0].set()
            self.job=None
        self._release()
        self.cache=None

    def reload(self):
        if self.job:
            self._cancel()
            self._notice('已停止读取','点击「刷新预览」重新加载图板。',False)
            self.status.set('已取消')
        else:
            self.cache=None
            self.refresh(force=True)

    def _failure(self,text):
        self._cancel()
        self._release()
        self.status.set('预览未完成')
        self._notice('PCB 预览未完成',text[:440])

    def _tick(self):
        self.timer=None
        if self.closed:
            return
        try:
            visible=self.owner.nb.select()==str(self.page)
            if self.ready and self.snapshot is not None and not self.owner._snapshot_valid:
                self.view.send(dict(type='values',values={}))
                self.save.configure(state='disabled')
                self.snapshot=None
                self.status.set(self.board_label+'　·　等待有效计算结果')
            now=time.monotonic()
            if visible and now>self.next_check:
                self.next_check=now+1.2
                if self.signature!=_stamp(self.owner._pcb_link):
                    self.refresh(force=True)
            while self.job and not self.job[1].empty():
                kind,msg=self.job[1].get_nowait()
                if kind=='progress':
                    self.status.set(msg)
                    self.title.configure(text=msg)
                elif kind=='error':
                    self._failure(msg)
                else:
                    self._cancel()
                    self._display(*msg)
            while not self.messages.empty():
                msg=self.messages.get_nowait()
                if msg.get('type')=='ready':
                    self.ready=True
                    self.loading_at=0
                    self.save.configure(state='normal')
                    self.status.set(self.board_label+'　·　'+('2D 布局可用' if msg.get('mode')=='2d' else '已加载'))
                    self._focus()
                elif msg.get('type')=='error':
                    self._failure(msg.get('message','页面加载失败'))
                elif self.ready and visible:
                    self._handle(msg)
            if visible and self.loading_at and now-self.loading_at>60:
                self._failure('内嵌视图未响应。请检查 WebView2 运行时，点击刷新预览。')
        except Exception as exc:
            self._failure(str(exc))
        if not self.closed and (visible or self.job or self.loading_at):
            self.timer=self.page.after(55 if visible or self.job else 300,self._tick)

    def _display(self,temp,path,geometry,data):
        from pcb_webview import EmbeddedBoard
        self.cache=geometry
        self.document,self.path=temp,path
        self.parts={item['ref']:item['source'] for item in data['parts']}
        self.board_label=f"{data['revision']}  /  {Path(data['board']).stem}　·　{len(self.parts)} 个位号"
        if not data.get('loops'):
            self.board_label+='　·　无同版回路'
        self.status.set(self.board_label+'　·　正在装配')
        self.note.place_forget()
        self.frame.place(x=0,y=0,relwidth=1,relheight=1)
        self.loading_at=time.monotonic()
        self.view=EmbeddedBoard(self.frame,self.messages.put,self._failure)
        self.view.open(path)

    def refresh(self,force=False):
        if self.closed:
            return
        if self.timer is None:
            self.timer=self.page.after(40,self._tick)
        link=self.owner._pcb_link
        self.signature=_stamp(link)
        current=self.owner._last if self.owner._snapshot_valid else None
        key=(self.signature,getattr(self.owner,'_design_load_revision',0),getattr(self.owner,'_pcb_tool',''))
        if key==self.key and current is self.snapshot and not force:
            self._focus()
            return
        self.key,self.snapshot=key,current
        self._cancel()
        self._release()
        self.focus=None
        self.refresh_button.configure(state='normal' if self.signature else 'disabled')
        if not self.signature:
            self.cache=None
            self.status.set('当前单元尚未关联 PCB')
            self._notice('在这里查看实际电路板','选择 .kicad_pcb、.kicad_pro 或工程目录，点击「关联并预览」。\n可切换 3D 装配、2D 布局和分层查看。有同版提取记录时可分析回路。')
            return
        snapshot=None
        if current:
            p,res=self.owner._component_context()
            try:
                p.update(self.owner._winding_config())
            except ValueError:
                p.pop('winding_config',None)
            snapshot=deepcopy((p,res))
        self._notice('正在读取 KiCad 工程','首次打开需生成图板和三维模型，可切换到其他页面。',False)
        self.status.set('正在核验图板版本')
        self.refresh_button.configure(text='停止读取')
        stop,out=threading.Event(),queue.SimpleQueue()
        self.job=stop,out
        args=(out,stop,deepcopy(link),getattr(self.owner,'_pcb_tool',''),snapshot,
              self.requested or self.owner._topology_ref or '',self.cache)
        threading.Thread(target=_export,args=args,name='PCB-preview',daemon=True).start()

    def _focus(self):
        if not self.ready:
            return
        if self.requested or self.focus!=self.owner._topology_ref:
            explicit=bool(self.requested)
            ref=self.requested or self.owner._topology_ref
            self.requested=None
            self.focus=self.owner._topology_ref
            if ref:
                self.view.send(dict(type='focus',ref=ref,boardRef=explicit))

    def _handle(self,msg):
        if msg.get('type')=='jump':
            from result_jump import open_jump
            open_jump(self.owner)
            return
        ref=msg.get('ref')
        if not isinstance(ref,str) or ref not in self.parts:
            return
        source=self.parts[ref]
        a=self.owner
        if msg.get('type')=='pick':
            # Preserve the selection for a subsequent tab switch without opening editors.
            if a._snapshot_valid:
                a._ensure_topology_scene()
                a._show_topology_selection(source if source in a.topology_rows else None)
                self.focus=a._topology_ref
            return
        target=msg.get('target')
        if msg.get('type')!='go' or target not in ('topology','bom','params'):
            return
        if not a._snapshot_valid:
            self.status.set('请先完成本单元计算，再定位电路器件。')
            return
        a._ensure_topology_scene()
        if target=='bom':
            a._refresh_components(sync_topology=False)
            if source in a._bom_editor.rows and a._bom_editor.select_ref(source):
                a.nb.select(a.tab_bom)
                return
        elif source in a.topology_rows:
            a._view_bom_ref(source)
            if target=='params':
                a._pcb_restore_pane=True
            a.nb.after_idle(lambda:self._locate(source,target))
            return
        self.status.set(f'{ref} · {source} 在当前页面无对应位号')
        self.view.send(dict(type='hint',title=f'{ref} 未匹配到该页面',detail='请核对板卡 BOM 的设计位号 '+source))

    def _locate(self,ref,target):
        if not self.closed and self.owner._snapshot_valid:
            ok=self.owner._select_topology_ref(ref,source='pcb')
            if target=='params' and not ok:
                self.owner.status_var.set(f'{ref} 没有单独的参数输入项。')

    def save_copy(self):
        if not self.ready or not self.path:
            return
        file=filedialog.asksaveasfilename(parent=self.page.winfo_toplevel(),defaultextension='.html',
               filetypes=[('离线预览','*.html')],initialfile=Path(self.owner._pcb_link['board']).stem+'-PCB预览.html')
        if file:
            try:
                import shutil
                shutil.copyfile(self.path,file)
                self.status.set('已另存离线预览　'+str(file))
            except OSError as exc:
                self.status.set('另存失败　'+str(exc))
