"""Keyboard navigation for the active converter's available result pages."""
import tkinter as tk
from tkinter import ttk


ALIASES = {
    'topology': '电路图 原理图 反馈', 'bom': '清单 选型 额定 降额',
    'power': '波形 开关 电流', 'stress': '应力 mos 二极管 尖峰',
    'mag': '变压器 电感 绕组 3d 温升', 'loop': 'bode pm gm 相位 波特图 瞬态 阶跃',
    'cross': '多路 稳压', 'eff': '损耗 发热', 'cap': 'esr 分流',
    'rcd': '吸收 漏感', 'comp': 'tl431 零极点', 'tolerance': '偏差 蒙特卡洛 sigma',
    'review': '评审 判定 超限', 'pcb': 'KiCad 板卡 2D 3D 分层 铜层 回路 布局 测距',
}


def open_jump(app):
    popup = tk.Toplevel(app.root, background='#FFFFFF')
    popup.withdraw()
    popup.title('快速跳转 · 输入页面名或关键词')
    popup.transient(app.root)
    size = min(22, round(14 * app._font_k))
    font = ('Microsoft YaHei UI', -size)
    width = min(app.root.winfo_width() - 32, max(460, size * 26))
    height = min(app.root.winfo_height() - 40, 120 + size * 19)
    left = app.root.winfo_rootx() + (app.root.winfo_width() - width) // 2
    top = app.root.winfo_rooty() + (app.root.winfo_height() - height) // 3
    popup.geometry(f'{width}x{height}+{left}+{top}')
    query = tk.StringVar(master=popup)
    search = ttk.Entry(popup, textvariable=query, font=font)
    search.pack(fill='x', padx=14, pady=(14, 6))
    hint = tk.Label(popup, bg='white', fg='#475569', anchor='w', font=font)
    hint.pack(side='bottom', fill='x', padx=14, pady=8)
    results = ttk.Treeview(popup, show='tree', selectmode='browse')
    results.pack(fill='both', expand=True, padx=14)
    results.column('#0', width=100)

    def select(key):
        results.selection_set(key)
        results.focus(key)
        results.see(key)

    def refresh(*args):
        results.delete(*results.get_children())
        words = query.get().lower().split()
        for key, page in app._result_pages.items():
            if app.nb.tab(page, 'state') != 'normal':
                continue
            title = app.nb.tab(page, 'text').strip()
            index = f'{title} {key} {ALIASES.get(key, "")}'.lower()
            if all(word in index for word in words):
                results.insert('', 'end', iid=key, text='  ' + title)
        keys = results.get_children()
        if keys:
            current = app.selected_result_page()
            select(current if not words and current in keys else keys[0])
        hint.configure(text='↑ ↓ 选择    Enter 打开    Esc 返回' if keys else '没有匹配页面，试试「波形」或「磁件」')

    def move(event):
        keys = results.get_children()
        if keys:
            offset = 1 if event.keysym == 'Down' else -1
            select(keys[(keys.index(results.focus()) + offset) % len(keys)])
        return 'break'

    def finish(event):
        key = results.identify_row(event.y) if event.widget is results and event.num == 1 else results.focus()
        if event.keysym != 'Escape' and not key:
            return 'break'
        popup.destroy()
        app._jump_button.focus_set()
        if event.keysym != 'Escape':
            app.restore_result_page(key)
        return 'break'

    query.trace_add('write', refresh)
    search.bind('<Down>', move)
    search.bind('<Up>', move)
    results.bind('<ButtonRelease-1>', finish)
    popup.bind('<Return>', finish)
    popup.bind('<Escape>', finish)
    refresh()
    popup.deiconify()
    popup.grab_set()
    search.focus_set()
    return popup
