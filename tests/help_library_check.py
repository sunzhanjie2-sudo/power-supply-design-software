"""Check that the HTML reading edition preserves the manuals and works offline."""
from hashlib import sha256
from base64 import b64decode, b64encode
from collections import Counter
import json
from pathlib import Path
from urllib.parse import unquote, urlsplit
import sys
import unittest

from docx import Document
from docx.oxml.ns import qn
from fastapi.testclient import TestClient
from lxml import html

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app_resources import resource_path
from app_release import CHANGELOG, project_version
from help_library import CONTROLLER_MANUAL, WORD_MANUALS, OPERATIONS, ensure_library
from web_app.server import create_app


class ReadingEdition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = ensure_library()
        cls.pages = {p.name: html.parse(str(p), html.HTMLParser(encoding='utf-8'))
                     for p in cls.directory.glob('*.html')}

    def test_chapter_guidance_and_full_text_targets(self):
        from help_library import MANUALS
        from help_reading_paths import CHECKS, PRACTICE
        home = self.pages['index.html']
        index = json.loads(home.xpath('string(//template[@id="passages"])'))
        self.assertTrue(any('达到参考电压' in row[-1] or '额定参考取' in row[-1] for row in index))
        self.assertTrue(any('#field-' in row[0] for row in index))
        targets = {file:set(page.xpath('//*[@id]/@id')) for file,page in self.pages.items()}
        for target, _, _, _ in index:
            file, anchor = target.split('#', 1)
            self.assertIn(anchor, targets[file], target)
        for book in MANUALS:
            page = self.pages[book.slug + '.html']
            key = book.slug if book.slug in CHECKS else 'controller'
            self.assertEqual(len(page.xpath('//p[@class="checkpoint"]')), len(CHECKS[key]))
            self.assertEqual(len(page.xpath('//div[@class="practice"]/details')), len(PRACTICE[key]))
            self.assertEqual(len(page.xpath('//figure[@class="route"]//a')), 3)

    def test_each_word_book_keeps_native_math_images_tables_and_chapters(self):
        for book in WORD_MANUALS:
            with self.subTest(book=book.slug):
                doc = Document(resource_path(book.title + '.docx'))
                article = self.pages[book.slug + '.html'].xpath('//article')[0]
                equations = doc.element.xpath('.//m:oMath')
                self.assertEqual(len(equations), len(article.xpath('.//math')))
                for source, rendered in zip(equations, article.xpath('.//math')):
                    tokens = Counter(t.text for t in source.iter(qn('m:t')) if t.text)
                    visible = Counter(rendered.xpath('.//mi/text()|.//mn/text()|.//mo/text()'))
                    self.assertFalse(tokens - visible, tokens - visible)
                self.assertEqual(len(doc.element.xpath('.//m:m')), len(article.xpath('.//mtable')))
                matrices = [len(m.findall(qn('m:mr') + '/' + qn('m:e'))) for m in doc.element.xpath('.//m:m')]
                self.assertEqual(matrices, [len(m.xpath('./mtr/mtd')) for m in article.xpath('.//mtable')])
                self.assertEqual(len(doc.tables), len(article.xpath('.//table')))
                headings = [p.text.strip() for p in doc.paragraphs if p.style.style_id == 'Heading1']
                self.assertEqual(headings, [h.text_content().strip() for h in article.xpath('./h2')])
                original = [doc.part.related_parts[b.get(qn('r:embed'))].blob for b in doc.element.xpath('.//a:blip')]
                rendered = [(self.directory / url).read_bytes() for url in article.xpath('.//img/@src')]
                self.assertEqual(list(map(sha256_bytes, original)), list(map(sha256_bytes, rendered)))

    def test_every_link_and_asset_resolves_offline(self):
        anchors = {name: set(page.xpath('//*[@id]/@id')) for name, page in self.pages.items()}
        for name, page in self.pages.items():
            ids = page.xpath('//*[@id]/@id')
            self.assertEqual(len(ids), len(set(ids)), name)
            for url in page.xpath('//*[@href]/@href | //*[@src]/@src | //*[@data-src]/@data-src'):
                if url.startswith('data:image/png;base64,'):
                    self.assertEqual(name, CONTROLLER_MANUAL.slug + '.html')
                    self.assertTrue(page.xpath('//head/link[@rel="icon" and @href=$url]', url=url))
                    self.assertEqual(b64decode(url.split(',',1)[1], validate=True), resource_path('icon.png').read_bytes())
                    continue
                target = urlsplit(url)
                if target.scheme in ('http', 'https', 'mailto'):
                    self.assertFalse(page.xpath('//script[@src=$url] | //link[@href=$url] | //img[@src=$url]', url=url))
                    continue
                self.assertFalse(target.netloc or target.scheme)
                if target.path:
                    self.assertTrue((self.directory / unquote(target.path)).is_file(), url)
                if target.fragment:
                    self.assertIn(unquote(target.fragment), anchors[target.path or name], url)
        topics = {p.stem for p in OPERATIONS.glob('*.html')} - {'index'}
        self.assertTrue(topics <= set(self.pages['operations.html'].xpath('//article/h2/@id')))

    def test_local_web_reader_serves_only_published_files(self):
        with TestClient(create_app(testing=True)) as client:
            for name in ['index.html', 'reader.js', 'reader.css', 'lessons.js', 'lessons.css', 'reference.html', 'operations.html',
                         *(p.name for p in self.directory.glob('lab-*.js'))]:
                response = client.get('/help/' + name)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, (self.directory/name).read_bytes())
            self.assertEqual(client.get('/help/manifest.json').status_code, 404)
            self.assertEqual(client.get('/help/PROJECT_STATUS.md').status_code, 404)

    def test_release_notes_are_linked_and_match_the_executable_version(self):
        version = project_version()
        self.assertEqual(self.pages['changes.html'].xpath('//article/div[@class="book-meta"]/text()'),
                         [f'当前版本 {version}'])
        self.assertTrue(self.pages['index.html'].xpath('//a[@href="changes.html"]'))
        with TestClient(create_app(testing=True)) as client:
            self.assertEqual(client.get('/api/health').json()['release_version'], version)
            self.assertEqual(client.get('/help/changes.html').content, (self.directory/'changes.html').read_bytes())
            self.assertEqual(client.get('/help/CHANGELOG.md').content, CHANGELOG.read_bytes())

    def test_controller_handbook_is_self_contained_and_used_by_the_reader(self):
        from spice_export import SETTINGS
        from cot_ui_schema import schema
        from llc_ui import llc_controller_reference
        from mp6005 import DEFAULTS as PSR
        name = CONTROLLER_MANUAL.slug + '.html'
        guide = self.pages[name]
        self.assertIn(name, self.pages['index.html'].xpath('//a[@class="book-card"]/@href'))
        self.assertFalse(guide.xpath('//script[@src] | //link[@href and @rel!="icon"] | //img[@src] | //iframe'))
        self.assertTrue(all(url.startswith(('#', 'https://')) for url in guide.xpath('//a/@href')))
        fields = guide.xpath('//div[@class="parameter"]//code/text()')
        cot = schema()
        expected = set(SETTINGS) | set(PSR) | set(llc_controller_reference({'control_mode':'Hybrid Hysteretic'})['keys'])
        expected.update('cot_config.' + f['key'] for g in cot['groups'] for f in g['fields'])
        expected.update('cot_config.phase_parameters[].' + f['key'] for f in cot['phase_fields'])
        self.assertTrue(expected <= set(fields), expected - set(fields))
        self.assertEqual(len(fields), len(set(fields)))
        script = guide.xpath('//script/text()')
        self.assertEqual(len(script), 1)
        digest = b64encode(sha256(script[0].encode('utf-8')).digest()).decode('ascii')
        with TestClient(create_app(testing=True)) as client:
            res = client.get('/help/' + name)
            self.assertEqual(res.content, (self.directory / name).read_bytes())
            self.assertIn("script-src 'sha256-" + digest + "'", res.headers['Content-Security-Policy'])
            self.assertNotIn(digest, client.get('/help/reference.html').headers['Content-Security-Policy'])

    def test_controller_lessons_cover_blanking_delay_and_both_startup_voltages(self):
        guide = self.pages[CONTROLLER_MANUAL.slug + '.html']
        def states(key):
            return json.loads(guide.xpath('//*[@id=$key]/@data-states',key='lab-'+key)[0])
        current, vcc = states('current'), states('vcc')
        self.assertIn('3.40 A', current['50,100,250']['result'])
        self.assertIn('3.60 A', current['80,100,1200']['result'])
        self.assertIn('2.00 A', current['80,0,250']['result'])
        self.assertIn('425.5 ms', vcc['252,22']['result'])
        self.assertIn('233.2 ms', vcc['442,22']['result'])
        for key, initial in [('current', current['50,100,250']), ('vcc',vcc['252,22'])]:
            figure, = guide.xpath('//figure[@id=$key]',key='lab-'+key)
            self.assertEqual(figure.xpath('.//path[@class="trace"]/@d'), [initial['path']])
            self.assertIn(initial['result'], figure.text_content())

    def test_teaching_figures_appear_in_their_sections_with_offline_defaults(self):
        new = {'gap','flux','winding','leakage','couplingcross','heating','type2','opto','slope','rhp','loadstep'}
        expected = {'reference': {'qr','capacitors','bode','cross','psrloop'} | new,
                    'principles': {'buck','qr','capacitors','bode'} | new,
                    'flyback': {'capacitors','cross','gap','flux','winding','leakage','couplingcross','heating','type2','slope'},
                    'sizing': {'buck','rhp'}, 'operations': {'bode','winding','leakage','loadstep'}}
        for book, keys in expected.items():
            page = self.pages[book+'.html']
            figures = page.xpath('//article//section[@data-lesson]')
            self.assertEqual({s.get('data-lesson') for s in figures}, keys)
            self.assertEqual(len(figures), len(keys))
            for section in figures:
                key = section.get('data-lesson')
                self.assertTrue(page.xpath('//nav//a[@href=$href]', href='#lab-'+key))
                self.assertEqual(section.get('data-src'), 'lab-'+key+'.js')
                self.assertTrue(page.xpath('//details[@class="lab-book-index"]//a[@href=$target]', target='#lab-'+key))
                self.assertFalse(page.xpath('//head/script[@src=$src]', src=section.get('data-src')))
                self.assertTrue(section.xpath('.//svg//*[@class="lab-marks"]/*'))
                self.assertTrue(all(d.text_content() for d in section.xpath('.//dd')))
            self.assertTrue(page.xpath('//script[@src="lessons.js"]'))
        links = self.pages['index.html'].xpath('//section[@class="lab-directory"]//a/@href')
        self.assertEqual({s.split('#lab-')[-1] for s in links}, set.union(*expected.values()))
        self.assertEqual(len(links), 17)
        self.assertEqual(self.pages['index.html'].xpath('//section[@class="lab-directory"]//h3/text()'),
                         ['变压器','环路与反馈','功率级与器件'])

    def test_modulation_chapters_and_default_traces(self):
        guide = self.pages[CONTROLLER_MANUAL.slug + '.html']
        for anchor in ('voltage-pwm', 'cot-trigger', 'pfm', 'psm', 'burst', 'llc-hhc', 'llc-window', 'light-choice'):
            self.assertTrue(guide.xpath('//nav//a[@href=$target]', target='#' + anchor))
        for kind, count, key in [('voltage', 4, '12,feedforward'), ('cot', 4, '12,fixed'), ('light', 9, 'pfm,64'),
                                 ('llc', 9, '1.1125,150')]:
            figure, = guide.xpath('//figure[@id=$name]', name='lab-' + kind)
            states = json.loads(figure.get('data-states'))
            self.assertEqual(len(states), count)
            self.assertIn(states[key]['result'], figure.text_content())
            self.assertEqual(figure.xpath('.//path[starts-with(@class,"wave-trace ")]/@d'), states[key]['paths'])
            for state in states.values():
                self.assertTrue(all(path.startswith('M') and 'nan' not in path for path in state['paths']))

    def test_llc_limits_and_sampled_psr_derivation(self):
        guide = self.pages[CONTROLLER_MANUAL.slug + '.html']
        timing = json.loads(guide.xpath('//figure[@id="lab-llc"]/@data-states')[0])
        for cmd, time in [('0.25','2.778'), ('1.1125','5.000'), ('2.4','8.333')]:
            self.assertIn(time+' µs', timing[cmd+',150']['result'])
        ref = self.pages['reference.html']
        self.assertIn('MP6005',ref.xpath('//h2[@id="section-71"]')[0].text_content())
        for i in range(5,11):
            self.assertTrue(ref.xpath('//h3[@id=$target]', target=f'psr-15-{i}'))
        self.assertEqual(len(ref.xpath('//article//img[starts-with(@alt,"图 15-") and contains(@alt,"三路")]')),2)

    def test_buck_timing_rulers_and_light_load_charge(self):
        from help_modulation_figures import voltage_state, cot_state, light_state
        voltage = voltage_state('18', 'feedforward')[0]
        self.assertAlmostEqual(voltage[-1][3][0], (1/400e3) / 6, delta=1e-15)
        self.assertIn('4.50 V', voltage_state('18', 'constant')[2])
        for timer, period in (('fixed', 3.75e-6), ('adaptive', 2.5e-6)):
            current = cot_state('18', timer)[0][1]
            self.assertAlmostEqual(current[2][0]-current[0][0], period, delta=1e-15)
            self.assertAlmostEqual(current[2][1], current[0][1])
        reference_mVpp = {'pfm': 8.15, 'skip': 10.19, 'burst': 30.62}
        for mode, default_mVpp in reference_mVpp.items():
            for load_mA in (32, 64, 96):
                gates_pfm, gates_skip, gates_burst, current, volts = light_state(mode, load_mA)[0]
                self.assertAlmostEqual(volts[-1][1], 0., delta=1e-12)
                charge = sum((t1-t0)*(i0+i1)/2 for (t0,i0),(t1,i1) in zip(current,current[1:]))
                self.assertAlmostEqual(charge, load_mA*1e-3*60e-6, delta=1e-15)
                for gate in (gates_pfm, gates_skip, gates_burst):
                    edges = [t for (_,old),(t,new) in zip(gate,gate[1:]) if new > old]
                    self.assertEqual(len(edges), load_mA//8)
                    if gate is gates_skip:
                        for t in edges:
                            self.assertAlmostEqual(t/2e-6, round(t/2e-6))
                    if gate is gates_burst:
                        for i in range(0,len(edges),4):
                            self.assertAlmostEqual(edges[i+3]-edges[i], 6e-6, delta=1e-15)
                if load_mA == 64:
                    values = [v for _,v in volts]
                    self.assertAlmostEqual((max(values)-min(values))*1000, default_mVpp, places=2)


def sha256_bytes(blob):
    return sha256(blob).hexdigest()


if __name__ == '__main__':
    unittest.main(verbosity=2)
