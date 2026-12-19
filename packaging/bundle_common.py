"""Shared PyInstaller data map; only runtime resources, never private projects."""
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_release import project_version
from help_book_builder import build as build_help_library
import power_kernel

KERNEL_BINARIES = ([(str(ROOT/'artifacts/power-kernel/power_kernel.dll'), '.')]
                   if power_kernel.ENABLED else [])

help_dir = build_help_library()
help_manifest = help_dir / 'manifest.json'
help_files = json.loads(help_manifest.read_bytes())['files'] + [help_manifest.name]
DATA = [(str(ROOT/'resources/comp_images'),'comp_images'),
        (str(ROOT/'resources/components'),'resources/components'),
        (str(ROOT/'resources/design_report'),'resources/design_report'),
        (str(ROOT/'resources/spice'),'resources/spice'),
        (str(ROOT/'resources/icons/icon.png'),'.'),
        (str(ROOT/'docs/MANUAL_ZH.md'),'.'),
        (str(ROOT/'docs/reference/计算方法与公式说明.docx'),'.'),
        (str(ROOT/'docs/reference/开关电源介绍与计算方法.docx'),'.'),
        (str(ROOT/'docs/reference/自动计算参数依据.docx'),'.'),
        (str(ROOT/'docs/tutorials/多路反激电源设计入门教程.docx'),'.')]
DATA += [(str(help_dir/name), str(Path('resources/help/library') / Path(name).parent)) for name in help_files]
# Personal QR is an optional sidecar. PyInstaller must never collect the
# ignored source file into a public bundle just because it exists locally.
DATA += [(str(path), 'examples/'+path.name if path.is_dir() else 'examples')
         for path in (ROOT/'examples').iterdir() if path.name != '90W_QR_L6565_252_442V.json']
DATA += [(str(path),'docs') for path in (ROOT/'docs').glob('*.md')]


def windows_version(description, executable):
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )

    version = project_version()
    numbers = tuple(int(number) for number in version.split('.'))
    names = {'ProductName': '开关电源设计', 'FileDescription': description,
             'FileVersion': version, 'ProductVersion': version, 'OriginalFilename': executable + '.exe'}
    strings = StringFileInfo([StringTable('080404B0', [StringStruct(name, value) for name, value in names.items()])])
    translation = VarFileInfo([VarStruct('Translation', [0x0804, 1200])])
    return VSVersionInfo(FixedFileInfo(filevers=numbers, prodvers=numbers), [strings, translation])


EXCLUDES = ['torch','PyQt5','PyQt6','PySide2','PySide6','IPython','jedi','parso',
    'zmq','notebook','nbformat','lark','plotly','pandas','pytest','cv2',
    'sklearn','dask','jupyter','prompt_toolkit','pygments']
