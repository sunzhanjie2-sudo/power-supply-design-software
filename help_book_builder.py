"""Build the offline help library from the manuals shipped with this checkout."""
from hashlib import sha256
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import re
import shutil

from docx import Document
from docx.oxml.ns import qn
from lxml import etree, html

from app_resources import resource_path
from app_release import CHANGELOG, numbered_releases
from help_lab_html import LESSONS, TOPICS, insert_lessons, prepare as prepare_lessons
from help_lab_models import CROSS_EXAMPLE
from help_library import CONTROLLER_MANUAL, LIBRARY, MANUALS, OPERATIONS, READER, WORD_MANUALS
from help_controller_book import ASSETS as CONTROLLER_ASSETS, controller_book, standalone_page
from help_reading_paths import guide
from word_math_html import mathml


def href(url):
    return escape(url, quote=True)


def word_text(node):
    return ''.join(t.text or '' for t in node.iter(qn('w:t')))


def style_id(node):
    style = node.find('w:pPr/w:pStyle', node.nsmap)
    return style.get(qn('w:val'), '') if style is not None else ''


_WEB_ADDRESS = re.compile(r"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+")


def linked_text(value):
    pieces, start = [], 0
    for match in _WEB_ADDRESS.finditer(value):
        url = match.group().rstrip('.,;')
        if url.endswith(')') and url.count(')') > url.count('('):
            url = url[:-1]
        pieces.extend((escape(value[start:match.start()]), f'<a href="{href(url)}">{escape(url)}</a>'))
        start = match.start() + len(url)
    return ''.join(pieces) + escape(value[start:])


def media_url(blob, suffix, directory):
    name = sha256(blob).hexdigest() + '.' + suffix
    path = directory / 'media' / name
    if not path.is_file():
        path.write_bytes(blob)
    return 'media/' + name


def inline(node, doc, directory, caption=''):
    tag = etree.QName(node).localname

    def children():
        return ''.join(inline(child, doc, directory, caption) for child in node)

    if tag == 't':
        text = node.text or ''
        if 'http' in text and not any(p.tag == qn('w:hyperlink') for p in node.iterancestors()):
            return linked_text(text)
        return escape(text)
    if tag == 'oMath':
        return '<math>' + mathml(node) + '</math>'
    if tag == 'drawing':
        images = []
        for blip in node.xpath('.//a:blip'):
            part = doc.part.related_parts[blip.get(qn('r:embed'))]
            url = media_url(part.blob, part.partname.ext, directory)
            extent = node.find('.//' + qn('wp:extent'))
            size = ''
            if extent is not None:
                w, h = (round(int(extent.get(key)) / 9525) for key in ('cx', 'cy'))
                size = f' width="{w}" height="{h}"'
            images.append(f'<a class="figure-link" href="{url}"><img loading="lazy"{size} src="{url}" alt="{href(caption or "技术插图，点击查看原图")}"></a>')
        return ''.join(images)
    if tag == 'hyperlink':
        link_id = node.get(qn('r:id'))
        target = doc.part.rels[link_id].target_ref if link_id else '#' + node.get(qn('w:anchor'), '')
        if target.startswith(('#', 'https://', 'http://', 'mailto:')):
            return f'<a href="{href(target)}">{children()}</a>'
        return children()
    if tag == 'bookmarkStart':
        name = node.get(qn('w:name'), '')
        return f'<span id="{href(name)}"></span>' if name and name != '_GoBack' else ''
    if tag == 'r':
        value = children()
        props = node.find(qn('w:rPr'))
        if props is not None:
            for key, element in [('b', 'strong'), ('i', 'em')]:
                prop = props.find(qn('w:' + key))
                if prop is not None and prop.get(qn('w:val')) not in ('0', 'false', 'off'):
                    value = f'<{element}>{value}</{element}>'
            vert = props.find(qn('w:vertAlign'))
            if vert is not None and vert.get(qn('w:val')) in ('superscript', 'subscript'):
                element = vert.get(qn('w:val'))[:3]
                value = f'<{element}>{value}</{element}>'
        return value
    if tag == 'tab':
        return '　'
    if tag == 'br':
        return '' if node.get(qn('w:type')) == 'page' else '<br>'
    if tag in ('p', 'oMathPara', 'fldSimple', 'ins', 'smartTag', 'sdt', 'sdtContent'):
        return children()
    return ''


def table(node, doc, directory):
    rows = []
    for i, row in enumerate(node.findall(qn('w:tr'))):
        header = i == 0 or row.find('w:trPr/w:tblHeader', row.nsmap) is not None
        cells = []
        for cell in row.findall(qn('w:tc')):
            span = cell.find('w:tcPr/w:gridSpan', cell.nsmap)
            attrs = f' colspan="{int(span.get(qn("w:val")))}"' if span is not None else ''
            tag = 'th' if header else 'td'
            if header:
                attrs += ' scope="col"'
            contents = ''.join('<p>' + inline(p, doc, directory) + '</p>' for p in cell.findall(qn('w:p')))
            cells.append(f'<{tag}{attrs}>{contents}</{tag}>')
        rows.append('<tr>' + ''.join(cells) + '</tr>')
    return '<div class="table-wrap" tabindex="0"><table>' + ''.join(rows) + '</table></div>'


def word_book(book, directory):
    doc = Document(resource_path(book.title + '.docx'))
    nodes = list(doc.element.body)
    outline, blocks = [], []
    section_count = 0
    printed_toc = False
    classes = {'FormulaDisplay': 'equation', 'FormulaSymbols': 'symbols', 'ReferenceNote': 'note',
               'Caption': 'caption', 'Subtitle': 'subtitle', 'ContentsGroup': 'reading-note'}
    for i, node in enumerate(nodes):
        if node.tag == qn('w:tbl'):
            blocks.append(table(node, doc, directory))
            continue
        if node.tag != qn('w:p'):
            continue
        style, title = style_id(node), word_text(node).strip()
        if style == 'Title':
            continue
        if style == 'ContentsTitle':
            printed_toc = title == '目录'
            if printed_toc:
                continue
        if style == 'ContentsEntry' or (printed_toc and style == 'ContentsGroup'):
            continue
        if style.startswith('Heading') or style == 'ContentsTitle':
            printed_toc = False
            level = int(style[-1]) if style.startswith('Heading') else 2
            # Keep existing section links stable when expanding the PSR derivation.
            psr = re.match(r'^15\.([5-9]|1\d)\s', title) if book.slug == 'reference' else None
            if psr:
                anchor = f'psr-15-{psr.group(1)}'
            else:
                section_count += 1
                anchor = f'section-{section_count}'
            outline.append((level, anchor, title))
            tag = f'h{min(level + 1, 6)}'
            blocks.append(f'<{tag} id="{anchor}">' + inline(node, doc, directory) + f'</{tag}>')
            continue
        caption = ''
        if node.xpath('.//a:blip') and i+1 < len(nodes) and style_id(nodes[i+1]) == 'Caption':
            caption = word_text(nodes[i+1])
        value = inline(node, doc, directory, caption)
        if value.strip():
            cls = f' class="{classes[style]}"' if style in classes else ''
            blocks.append(f'<p{cls}>{value}</p>')
    body = ''.join(blocks)
    # Historical Word editions retain the worked examples as published.
    # Bring their evaluation labels up to date in the live, searchable manual.
    if book.slug == 'reference':
        body = body.replace('效率页的 target_eta 用于优化及评审。','效率页的 target_eta 用于优化与设计参考，效率不参与验收。')
    elif book.slug == 'flyback':
        body = body.replace('预设 93%  评审目标 92%','预设 93%  优化参考 92%').replace('>评审目标</p>', '>效率参考</p>')
        body = body.replace('均低于 92% 目标','低于优化参考值，不参与验收')
        body = body.replace('案例文件是 40W CCM 多路反激.json。','本章使用历史案例 40W CCM 多路反激.json。当前菜单示例已更新磁件与滤波，效率仅供参考。')
    return outline, body


def operations_book(directory):
    from PIL import Image
    index = html.parse(str(OPERATIONS / 'index.html'), html.HTMLParser(encoding='utf-8'))
    outline = []
    blocks = [html.tostring(p, encoding='unicode') for p in index.xpath('//main/p')]
    for link in index.xpath('//ul[@class="toc"]/li/a'):
        path = OPERATIONS / link.get('href')
        topic = path.stem
        main = html.parse(str(path), html.HTMLParser(encoding='utf-8')).xpath('//main')[0]
        for paging in main.xpath('.//div[@class="paging"]'):
            paging.drop_tree()
        for image in main.xpath('.//img'):
            source = OPERATIONS / image.get('src')
            with Image.open(source) as screen:
                image.set('width', str(screen.width))
                image.set('height', str(screen.height))
            url = media_url(source.read_bytes(), source.suffix.lstrip('.'), directory)
            image.set('src', url)
            image.set('loading', 'lazy')
            parent = image.getparent()
            if parent.tag == 'a':
                parent.set('href', url)
                parent.set('class', 'figure-link')
                parent.attrib.pop('target', None)
        for i, heading in enumerate(main.xpath('./h1|./h2|./h3')):
            level = int(heading.tag[1])
            anchor = topic if i == 0 else f'{topic}-{i}'
            outline.append((level, anchor, heading.text_content().strip()))
            heading.tag = 'h' + str(level + 1)
            heading.set('id', anchor)
        blocks.extend(html.tostring(child, encoding='unicode') for child in main)
    return outline, ''.join(blocks)


def section_nav(outline):
    groups = []
    for level, key, title in [(1, 'reading-start', '开篇'), *outline]:
        link = f'<a class="depth-{level}" href="#{key}">{escape(title)}</a>'
        if level == 1:
            groups.append([link, []])
        else:
            groups[-1][1].append(link)
    result = []
    for link, sub in groups:
        if sub:
            result.append('<div class="nav-group"><div class="nav-heading">' + link
                          + '<button class="disclosure" aria-label="展开子目录" aria-expanded="true">⌄</button></div>'
                          + '<div class="subnav">' + ''.join(sub) + '</div></div>')
        else:
            result.append('<div class="nav-heading">' + link + '</div>')
    return ''.join(result)


def shell(template, name, title, sidebar, body, lesson_keys=()):
    scripts = '<script defer src="lessons.js"></script>' if lesson_keys else ''
    return (template.replace('@@TITLE@@', escape(title)).replace('@@NAME@@', name)
            .replace('@@NAV_TITLE@@', '手册目录' if name == 'index' else escape(title))
            .replace('@@LESSON_SCRIPTS@@', scripts)
            .replace('@@SIDEBAR@@', sidebar).replace('@@BODY@@', body))


def lesson_directory(book_slug=None):
    books = {book.slug: book.title for book in MANUALS}
    groups = []
    for topic, anchor in zip(TOPICS, ('teaching-magnetics', 'teaching-loop', 'teaching-power'), strict=True):
        links = []
        for lesson in LESSONS:
            if lesson.topic != topic or (book_slug and book_slug not in lesson.placements):
                continue
            canonical = next(iter(lesson.placements))
            url = '' if book_slug else canonical + '.html'
            source = '' if book_slug else f'<small>{escape(books[canonical])}</small>'
            links.append(f'<li><a href="{url}#lab-{lesson.key}">{escape(lesson.title)}</a>{source}</li>')
        if links:
            heading = f'<strong>{topic}</strong>' if book_slug else f'<h3 id="{anchor}">{topic}</h3>'
            groups.append(f'<div class="lab-topic">{heading}<ul>{"".join(links)}</ul></div>')
    return ''.join(groups)


def indexed_body(content, slug, title, index):
    """Give prose stable link targets without reserializing SVG or MathML."""
    passage = 0
    def target(m):
        nonlocal passage
        if re.search(r'\sid\s*=', m[0]):
            return m[0]
        passage += 1
        return m[0][:-1] + f' id="text-{passage}">'

    content = re.sub(r'<(?:p|li|tr|figcaption|dt|dd|div class="parameter")(?=[\s>])[^>]*>', target, content)
    tree = html.fragment_fromstring(content, create_parent='div')
    chapter = ''
    for node in tree.iterdescendants():
        if node.tag == 'h2':
            chapter = node.text_content().strip()
        anchor = node.get('id', '')
        if not anchor.startswith(('text-', 'field-')):
            continue
        if any(p.tag in ('tr','li') or p.get('class') == 'parameter' for p in node.iterancestors()):
            continue
        value = ' '.join(' '.join(node.itertext()).split())
        if value:
            index.append((slug+'.html#'+anchor, title, chapter, value))
    return content


def generate(directory):
    (directory / 'media').mkdir()
    template = (READER / 'page.html').read_text(encoding='utf-8')
    shutil.copyfile(resource_path('icon.png'), directory / 'icon.png')
    for name in ('reader.css', 'reader.js', 'lessons.css', 'lessons.js'):
        shutil.copyfile(READER / name, directory / name)
    material = prepare_lessons(directory)
    catalog, cards, index_links = [], [], []
    routes, passages = [], []
    for book in MANUALS:
        url = book.slug + '.html'
        if book == CONTROLLER_MANUAL:
            outline, content = controller_book()
            keys = ()
        else:
            outline, content = operations_book(directory) if book.slug == 'operations' else word_book(book, directory)
            outline, content, keys = insert_lessons(book, outline, content, material)
        front, content, route = guide(book, outline, content)
        routes.append(route)
        content = indexed_body(content, book.slug, book.title, passages)
        title = escape(book.title)
        headings = [text for level,anchor,text in outline if level == 1 and anchor != 'sources']
        appendices = sum(title.startswith('附录') for title in headings)
        chapter_count = f'{len(headings)-appendices} 章' + (f' · {appendices} 篇附录' if appendices else '')
        cards.append(f'<a class="book-card" href="{url}"><span class="card-title">{title}</span>'
                     f'<span>{escape(book.purpose)}</span><small>{chapter_count} <b aria-hidden="true">→</b></small></a>')
        index_links.append(f'<a class="depth-1" href="{url}">{title}</a>')
        for _, anchor, text in outline:
            catalog.append(f'<a href="{url}#{anchor}" data-book="{title}">{escape(text)}</a>')
        subtitle = f'<div class="book-meta">{chapter_count}</div>'
        local_index = (f'<details class="lab-book-index"><summary>本书教学交互图（{len(keys)}）</summary>'
                       f'{lesson_directory(book.slug)}</details>') if keys else ''
        body = f'<article id="reading-start">{subtitle}<h1>{title}</h1>{front}{local_index}{content}</article>'
        page = shell(template, book.slug, book.title, section_nav(outline), body, keys)
        if book == CONTROLLER_MANUAL:
            page, script_hash = standalone_page(page, READER)
        (directory / url).write_text(page, encoding='utf-8', newline='\n')
    index_links[:0] = ['<a class="depth-1" href="#teaching">教学交互图</a>',
                      '<a class="depth-2" href="#teaching-magnetics">变压器</a>',
                      '<a class="depth-2" href="#teaching-loop">环路与反馈</a>']
    version = write_release_notes(directory, template)
    index_links[:0] = ['<a class="depth-1" href="#tasks">按任务查找</a>',
                       '<a class="depth-1" href="#manuals">全部手册</a>',
                       '<a class="depth-1" href="changes.html">版本与更新记录</a>']
    body = ('<article id="reading-start"><h1>帮助中心</h1>'
            '<p class="intro">按 <kbd>/</kbd> 搜索六本手册的正文、字段和图注，或从下方选择你要解决的问题。</p>'
            + f'<p class="book-meta"><a href="changes.html">{version} · 版本与更新记录</a></p>'
            + '<h2 id="tasks">按任务查找</h2><div class="tasks">' + ''.join(routes) + '</div>'
            + '<h2 id="manuals">全部手册</h2><div class="books">' + ''.join(cards) + '</div><section class="lab-directory"><h2 id="teaching">教学交互图</h2>'
            + lesson_directory() + '</section></article><template id="catalog">'
            + ''.join(catalog) + '</template><template id="passages">'
            + escape(json.dumps(passages, ensure_ascii=False, separators=(',', ':')), quote=False) + '</template>')
    (directory / 'index.html').write_text(shell(template, 'index', '帮助中心', ''.join(index_links), body), encoding='utf-8')
    return script_hash


def write_release_notes(directory, template):
    notes = CHANGELOG.read_bytes()
    releases = numbered_releases(notes.decode('utf-8-sig'))
    (directory / 'CHANGELOG.md').write_bytes(notes)
    outline, sections = [], []
    for version, title, changes in releases:
        anchor = f'version-{version.replace(".", "-")}'
        heading = f'{version} · {title}'
        outline.append((1, anchor, heading))
        items = ''.join(f'<li>{escape(change)}</li>' for change in changes)
        sections.append(f'<h2 id="{anchor}">{escape(heading)}</h2><ul>{items}</ul>')
    version = releases[0][0]
    title = '版本与更新记录'
    body = (f'<article id="reading-start"><div class="book-meta">当前版本 {version}</div><h1>{title}</h1>'
            '<p><a href="CHANGELOG.md" download>下载完整更新日志（含早期版本）</a></p>'
            + ''.join(sections) + '</article>')
    (directory / 'changes.html').write_text(shell(template, 'changes', title, section_nav(outline), body), encoding='utf-8')
    return version


def build(directory=LIBRARY):
    """Publish complete pages atomically, with content-addressed images and the stamp last."""
    directory = Path(directory)
    inputs = [Path(__file__), CHANGELOG, resource_path('app_release.py'),
              resource_path('word_math_html.py'), resource_path('help_library.py'), resource_path('icon.png'),
              resource_path('help_reading_paths.py'),
              *(resource_path(name) for name in ('help_lab_html.py', 'help_lab_models.py', 'help_lab_magnetics.py',
                'help_lab_control.py', CROSS_EXAMPLE, 'docs/examples/coupling_cross_lesson.json',
                'docs/examples/coupling_cross_data.py', 'docs/derivations/teaching_loop.py', 'power_stage.py',
                'docs/psr_small_signal_lesson.py', 'examples/MP6005_PSR_FLYBACK.json','psr_loop.py','output_capacitors.py',
                'capacitor_impedance.py', 'loop_tuning.py', 'loop_acceptance.py', 'transformer_gap.py', 'magnetics.py',
                'winding_layout.py', 'winding_positions.py', 'parallel_wires.py', 'winding_coupling.py',
                'comp_design.py', 'plants.py', 'loop_load_step.py')),
              *(resource_path(book.title + '.docx') for book in WORD_MANUALS), *READER.glob('*'),
              *CONTROLLER_ASSETS.glob('*'), *(resource_path(name) for name in
                  ('help_controller_book.py', 'help_modulation_figures.py', 'controller_logic.py', 'spice_export.py', 'qr_spice_settings.py',
                   'nonisolated.py', 'cot_settings.py', 'cot_ui_schema.py', 'cot_acceptance.py', 'llc_settings.py', 'mp6005.py')),
              *OPERATIONS.glob('*.html'), *(OPERATIONS / 'screens').glob('*.jpg')]
    signature = sha256(repr(sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in inputs)).encode()).hexdigest()
    marker = directory / 'manifest.json'
    if marker.is_file():
        try:
            info = json.loads(marker.read_bytes())
            if info['source'] == signature and all((directory / n).is_file() for n in info['files']):
                return directory
        except (KeyError, ValueError, OSError):
            pass
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.help-build-', dir=directory.parent) as temp:
        stage = Path(temp)
        script_hash = generate(stage)
        (directory / 'media').mkdir(exist_ok=True)
        files = sorted((p.relative_to(stage) for p in stage.rglob('*') if p.is_file()), key=lambda p: (len(p.parts) == 1, p.name == 'index.html', p.name))
        for relative in files:
            os.replace(stage / relative, directory / relative)
        stamp = stage / marker.name
        stamp.write_text(json.dumps({'source': signature, 'files': [p.as_posix() for p in files],
                                     'controller_script_hash': script_hash}), encoding='utf-8')
        os.replace(stamp, marker)
    return directory


if __name__ == '__main__':
    print(build())
