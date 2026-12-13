"""Render native Office equations as accessible, offline browser MathML."""
from html import escape
import re

from docx.oxml.ns import qn


def mathml(node):
    tag = node.tag.rsplit('}', 1)[-1]

    def parts(name):
        return [mathml(child) for child in node.findall(qn('m:' + name))]

    def body(name):
        return ''.join(parts(name)) or '<mrow></mrow>'

    def prop(group, key, default):
        entry = node.find(f'{qn("m:" + group)}/{qn("m:" + key)}')
        return entry.get(qn('m:val'), default) if entry is not None else default

    if tag == 'r':
        value = ''.join(node.itertext(qn('m:t')))
        token = ('mn' if re.fullmatch(r'[0-9.]+', value) else
                 'mo' if value and value in '()[]=+-−·×±/:,;；≥≤≈<>' else 'mi')
        variant = {'script': 'script', 'double-struck': 'double-struck',
                   'fraktur': 'fraktur', 'sans-serif': 'sans-serif'}.get(prop('rPr', 'scr', ''))
        if not variant and prop('rPr', 'sty', 'i') == 'p':
            variant = 'normal'
        style = f' mathvariant="{variant}"' if token == 'mi' and variant else ''
        return f'<{token}{style}>{escape(value)}</{token}>'
    scripts = {'sSub': ('msub', 'e', 'sub'), 'sSup': ('msup', 'e', 'sup'),
               'sSubSup': ('msubsup', 'e', 'sub', 'sup'), 'f': ('mfrac', 'num', 'den'),
               'limLow': ('munder', 'e', 'lim'), 'limUpp': ('mover', 'e', 'lim')}
    if tag in scripts:
        name, *fields = scripts[tag]
        if tag == 'f' and prop('fPr', 'type', 'bar') == 'lin':
            return f'<mrow>{body("num")}<mo>/</mo>{body("den")}</mrow>'
        return f'<{name}>' + ''.join(map(body, fields)) + f'</{name}>'
    if tag == 'rad':
        if prop('radPr', 'degHide', '0') in ('1', 'true') or node.find(qn('m:deg') + '//' + qn('m:t')) is None:
            return f'<msqrt>{body("e")}</msqrt>'
        return f'<mroot>{body("e")}{body("deg")}</mroot>'
    if tag == 'd':
        separator = '<mo>' + escape(prop('dPr', 'sepChr', '|')) + '</mo>'
        return ('<mrow><mo>' + escape(prop('dPr', 'begChr', '(')) + '</mo>'
                + separator.join(parts('e')) + '<mo>' + escape(prop('dPr', 'endChr', ')')) + '</mo></mrow>')
    if tag == 'nary':
        op = '<mo>' + escape(prop('naryPr', 'chr', '∫')) + '</mo>'
        fields = [key for key in ('sub', 'sup') if prop('naryPr', key + 'Hide', '0') not in ('1', 'true')
                  and node.find('.//' + qn('m:' + key) + '//' + qn('m:t')) is not None]
        if fields:
            names = ('munder', 'mover', 'munderover') if prop('naryPr', 'limLoc', 'subSup') == 'undOvr' else ('msub', 'msup', 'msubsup')
            name = names[2 if len(fields) == 2 else int(fields[0] == 'sup')]
            op = f'<{name}>' + op + ''.join(map(body, fields)) + f'</{name}>'
        return '<mrow>' + op + body('e') + '</mrow>'
    if tag in ('acc', 'bar'):
        under = tag == 'bar' and prop('barPr', 'pos', 'top') == 'bot'
        name, attribute = ('munder', 'accentunder') if under else ('mover', 'accent')
        mark = prop('accPr', 'chr', '\u0302') if tag == 'acc' else '¯'
        return f'<{name} {attribute}="true">{body("e")}<mo>{escape(mark)}</mo></{name}>'
    if tag == 'm':
        return '<mtable>' + ''.join(parts('mr')) + '</mtable>'
    if tag == 'mr':
        return '<mtr>' + ''.join('<mtd>' + cell + '</mtd>' for cell in parts('e')) + '</mtr>'
    return '<mrow>' + ''.join(mathml(child) for child in node if not child.tag.endswith('Pr')) + '</mrow>'
