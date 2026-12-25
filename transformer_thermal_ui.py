"""One settings snapshot for the field and joint tabs of the desktop workbench."""
import tkinter as tk
from tkinter import ttk


class ThermalControls:
    def __init__(self, parent, owner, controls, open_report):
        from transformer_thermal import DEFAULTS
        state = getattr(owner, '_transformer_heat_settings', None)
        if state is None:
            state = (tk.BooleanVar(parent, True), dict(DEFAULTS), tk.StringVar(parent))
            if owner is not None and hasattr(owner, '__dict__'):
                owner._transformer_heat_settings = state
        self.enabled, self.options, self.label = state
        self.frame = bar = ttk.Frame(parent)
        bar.columnconfigure(1,weight=1)
        check = ttk.Checkbutton(bar, text='同时仿真变压器温升', variable=self.enabled)
        check.grid(row=0,column=0,sticky='w',padx=(0,6))
        edit = ttk.Button(bar,textvariable=self.label,command=self.edit)
        edit.grid(row=0,column=1,sticky='w')
        self.report = ttk.Button(bar,text='热报告',command=open_report)
        self.report.grid(row=0,column=2,sticky='e',padx=(6,0))
        controls.extend((check,edit))
        self.describe()

    def describe(self):
        self.label.set(f"热设置 · {self.options['ambient_C']:g} °C · h = {self.options['h_W_m2K']:g}")

    def snapshot(self):
        return dict(self.options) if self.enabled.get() else False

    def refresh(self, busy, path):
        self.report.state(['!disabled'] if path and not busy else ['disabled'])

    def edit(self):
        from transformer_thermal import DEFAULTS,parameters
        from scrollable_results import ScrollableResults
        parent = self.frame.winfo_toplevel()
        win = tk.Toplevel(parent)
        win.title('变压器本体 · 稳态热仿真')
        win.transient(parent)
        from tkinter.font import nametofont
        text = nametofont('TkDefaultFont',root=parent)
        width = max(620, text.measure('层间绝缘与空隙等效导热系数  0000000000  W/(m·K)') + 140)
        win.geometry(f'{min(width,win.winfo_screenwidth()-60)}x{min(570,win.winfo_screenheight()-110)}')
        previous = win.grab_current()
        win.grab_set()
        def close():
            win.destroy()
            if previous is not None and previous.winfo_exists():
                previous.grab_set()
        win.protocol('WM_DELETE_WINDOW',close)
        actions = ttk.Frame(win,padding=10)
        actions.pack(side='bottom',fill='x')
        scroll = ScrollableResults(win)
        scroll.pack(fill='both',expand=True)
        grid = ttk.Frame(scroll.content,padding=12)
        grid.pack(fill='x')
        grid.columnconfigure(0,weight=1)
        desc = ttk.Label(grid,justify='left',wraplength=520,text=(
            '只计算磁芯和绕组。温升限值沿用设计参数。以下是本次仿真的工程假设，按实际冷却条件和材料修改。'
            '综合换热系数 h 合并外表面对流与辐射。'))
        desc.grid(row=0,columnspan=3,sticky='ew',pady=(0,10))
        fields = []
        def layout(event):
            desc.configure(wraplength=max(230,event.width-30))
            for field in fields:
                field.configure(wraplength=max(100,event.width-grid.grid_bbox(1,1,2,1)[2]-36))
        grid.bind('<Configure>',layout,add='+')
        values = {}
        lines = [('ambient_C','环境温度','°C'),('h_W_m2K','表面综合换热系数 h','W/(m²·K)'),
                 ('core_W_mK','磁芯导热系数',''),('axial_W_mK','线束沿线导热系数',''),
                 ('cross_W_mK','线束横向导热系数',''),('insulation_W_mK','层间绝缘与空隙等效导热系数',''),
                 ('air_W_mK','静止空气导热系数','')]
        for i,(key,label,unit) in enumerate(lines,1):
            values[key] = tk.StringVar(win,str(self.options[key]))
            field = ttk.Label(grid,text=label,justify='left')
            field.grid(row=i,column=0,sticky='w',pady=4)
            fields.append(field)
            ttk.Entry(grid,textvariable=values[key],width=10).grid(row=i,column=1,padx=8)
            ttk.Label(grid,text=unit or 'W/(m·K)').grid(row=i,column=2,sticky='w')
        msg = ttk.Label(grid,wraplength=440,foreground='#a42a18')
        msg.grid(row=8,columnspan=3,sticky='w')
        def apply():
            try:
                parsed = parameters({k:float(v.get()) for k,v in values.items()})
            except (ValueError,OverflowError):
                msg.configure(text='请输入有效数字。环境温度须高于绝对零度，其余数值须大于零。')
                return
            self.options.update(parsed)
            self.enabled.set(True)
            self.describe()
            close()
        def reset():
            for k,v in values.items():
                v.set(str(DEFAULTS[k]))
        ttk.Button(actions,text='恢复参考值',command=reset).pack(side='left')
        ttk.Button(actions,text='应用',command=apply).pack(side='right')
        ttk.Button(actions,text='取消',command=close).pack(side='right',padx=6)
