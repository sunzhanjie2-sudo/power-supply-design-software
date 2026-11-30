"""Expose one analysis command to LTspice's schematic editor and netlist."""
import re


_ANALYSIS = re.compile(rb'^[ \t]*\.(?:ac|dc|fra|noise|op|tf|tran)(?=[ \t;\r\n]|$)', re.I)


def expose_analysis(files, *, schematic='Flyback.asc', include='analysis.inc',
                    netlists=('Flyback.cir',)):
    """Finalize a runnable project without changing the study preparation maps."""
    if schematic not in files:
        return files
    include_name = include.encode('ascii')
    lines = files[include].splitlines(keepends=True)
    matches = [i for i, line in enumerate(lines) if _ANALYSIS.match(line)]
    if len(matches) != 1:
        raise ValueError(f'{include} 应包含一条仿真分析指令。')
    index = matches[0]
    if index+1 < len(lines) and lines[index+1].lstrip().startswith(b'+'):
        raise ValueError(f'{include} 的仿真分析指令须写在一行内。')
    command = lines[index].strip()

    drawing = files[schematic]
    for line in drawing.splitlines():
        if line.startswith(b'TEXT ') and _ANALYSIS.match(line.partition(b' !')[2]):
            raise ValueError(f'{schematic} 已有仿真分析指令。')
    anchor = re.search(rb'(?mi)^TEXT (-?\d+) (-?\d+) Left \d+ !\.include '
                       + re.escape(include_name) + rb'[ \t]*(?=\r?$)', drawing)
    if anchor is None:
        raise ValueError(f'{schematic} 缺少 {include} 引用。')
    x, y = map(int, anchor.groups())
    newline = b'\r\n' if b'\r\n' in drawing else b'\n'
    entry = f'TEXT {x+400} {y} Left 2 !'.encode('ascii') + command
    files = dict(files)
    files[schematic] = drawing[:anchor.end()] + newline + entry + drawing[anchor.end():]
    files[include] = b''.join(lines[:index] + lines[index+1:])
    for name in netlists:
        deck = files[name]
        if any(_ANALYSIS.match(line) for line in deck.splitlines()[1:]):
            raise ValueError(f'{name} 已有仿真分析指令。')
        anchor = re.search(rb'(?mi)^\.include ' + re.escape(include_name)
                           + rb'[ \t]*(?=\r?$)', deck)
        if anchor is None:
            raise ValueError(f'{name} 缺少 {include} 引用。')
        newline = b'\r\n' if b'\r\n' in deck else b'\n'
        files[name] = deck[:anchor.end()] + newline + command + deck[anchor.end():]
    return files
