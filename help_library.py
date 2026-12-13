"""Catalog and entry points shared by the desktop and local web workspaces."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
import os
import sys
import webbrowser

from app_resources import ROOT, resource_path


@dataclass(frozen=True)
class Manual:
    slug: str
    title: str
    purpose: str


WORD_MANUALS = (
    Manual('reference', '计算方法与公式说明', '查工作点、器件应力、损耗和补偿环路的公式、符号与适用工况。'),
    Manual('principles', '开关电源介绍与计算方法', '从拓扑、电流路径和开关时序入手，逐步推导设计方程。'),
    Manual('flyback', '多路反激电源设计入门教程', '跟随三路反激算例，从设计需求算到磁件、交叉调整率和报告。'),
    Manual('sizing', '自动计算参数依据', '核对自动初选的器件值、取值依据、原厂资料和边界工况。'),
)
CONTROLLER_MANUAL = Manual('电源芯片控制器内部参数详解', '电源芯片控制器内部参数详解',
                           '从门极脉冲读懂供电、反馈与保护。对照电压模式、COT、LLC 调频与混合滞环，比较三种轻载调制。')
MANUALS = (*WORD_MANUALS,
    Manual('operations', '开关电源设计软件操作教程', '从电源树、单元配置到仿真和报告，按操作步骤查找输入字段。'),
    CONTROLLER_MANUAL,
)
OPERATIONS = resource_path('resources/help/operations')
READER = resource_path('resources/help/reader')
LIBRARY = resource_path('resources/help/library') if getattr(sys, 'frozen', False) else ROOT / 'output/help-library'
_build_lock = Lock()
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='help-library')


def ensure_library():
    if getattr(sys, 'frozen', False):
        if not (LIBRARY / 'index.html').is_file():
            raise FileNotFoundError('内置帮助文件缺失，请复制完整的程序目录和 _internal 文件夹。')
        return LIBRARY
    from help_book_builder import build
    with _build_lock:
        build(LIBRARY)
    return LIBRARY


def open_reader(parent, slug='index', chapter=None):
    from tkinter import messagebox

    def launch(directory):
        path = directory / (slug + '.html')
        if not path.is_file():
            raise FileNotFoundError(path)
        if chapter:
            if not webbrowser.open(path.as_uri() + '#' + chapter):
                raise OSError('系统未能打开默认浏览器。')
        elif hasattr(os, 'startfile'):
            os.startfile(str(path))
        elif not webbrowser.open(path.as_uri()):
            raise OSError('系统未能打开默认浏览器。')

    task = _worker.submit(ensure_library)

    def finish():
        if parent is not None and not task.done():
            parent.after(60, finish)
            return
        try:
            launch(task.result())
        except Exception as error:
            messagebox.showerror('打开帮助中心', str(error), parent=parent)

    finish()


def open_word(name, title, parent=None):
    from tkinter import messagebox

    candidates = [Path(sys.executable).parent / name, resource_path(name), ROOT / name]
    path = next((p for p in candidates if os.path.isfile(p)), None)
    if path is None:
        messagebox.showerror(title, f'未找到{name}，请保留完整程序目录。', parent=parent)
        return
    try:
        if hasattr(os, 'startfile'):
            os.startfile(str(path))
        elif not webbrowser.open(path.as_uri()):
            raise OSError('系统未能打开文档。')
    except OSError as error:
        messagebox.showerror(title, f'无法打开文档，请确认已安装 Word 或 WPS。\n{error}', parent=parent)


def add_help_menu(menubar, parent, about=None):
    import tkinter as tk
    from project_identity import add_github_menu_item

    menu = tk.Menu(menubar, tearoff=False)
    for book in MANUALS:
        menu.add_command(label=book.title, command=lambda key=book.slug: open_reader(parent, key))
    menu.add_separator()
    menu.add_command(label='打开 HTML 帮助中心', accelerator='F1', command=lambda: open_reader(parent))
    menu.add_command(label='版本与更新记录', command=lambda: open_reader(parent, 'changes'))
    originals = tk.Menu(menu, tearoff=False)
    for book in WORD_MANUALS:
        originals.add_command(label=book.title, command=lambda item=book: open_word(item.title + '.docx', item.title, parent))
    menu.add_cascade(label='Word 原稿', menu=originals)
    menu.add_separator()
    add_github_menu_item(menu, parent)
    if about:
        menu.add_command(label='关于', command=about)
    menubar.add_cascade(label='帮助', menu=menu)
    return menu
