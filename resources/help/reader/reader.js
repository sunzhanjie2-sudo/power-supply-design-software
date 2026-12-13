(() => {
  'use strict';
  const one = selector => document.querySelector(selector);
  const body = document.body;
  body.classList.add('interactive');
  const article = one('article'), nav = one('#outline'), query = one('#query');
  const results = one('#results'), matches = one('#matches');
  const catalog = one('#catalog'), menu = one('#menu');
  const chapters = [...article.querySelectorAll('h2[id]')];
  if (!catalog && chapters.length > 1) {
    const pager = document.createElement('div');
    pager.className = 'pager';
    pager.innerHTML = '<a>上一章</a><span></span><a>下一章</a>';
    nav.after(pager);
    const numbered = chapters.filter(h => !h.textContent.startsWith('附录') && h.id !== 'sources');
    function pageAt(index) {
      for (const [j, offset] of [[0,-1],[2,1]]) {
        const link = pager.children[j], target = chapters[index + offset];
        link.hidden = !target;
        if (target) {
          link.href = '#' + target.id;
          link.title = target.textContent;
        }
      }
      const here = chapters[index];
      pager.children[1].textContent = !here ? '开篇' : here.id === 'sources' ? '资料' :
        here.textContent.match(/^附录\s*\S+/)?.[0] || (index+1) + ' / ' + numbered.length;
    }
    pager.onclick = () => setMenu(false);
    pager.refresh = pageAt;
    pageAt(-1);
  }
  const setMenu = open => {
    body.classList.toggle('nav-open', open);
    menu.setAttribute('aria-expanded', String(open));
  };
  menu.onclick = () => setMenu(!body.classList.contains('nav-open'));
  document.addEventListener('pointerdown', event => {
    if (!event.target.closest('#sidebar,#menu')) setMenu(false);
  });
  one('#print').onclick = () => window.print();
  function revealAnswer() {
    const target = document.getElementById(location.hash.slice(1));
    const answer = target?.closest('.practice details');
    if (answer && !answer.open) {
      answer.open = true;
      target.scrollIntoView({block:'center'});
    }
  }
  window.addEventListener('hashchange', revealAnswer);
  revealAnswer();
  let closedAnswers = [];
  window.addEventListener('beforeprint', () => {
    if (closedAnswers.length) return;
    closedAnswers = [...document.querySelectorAll('.practice details:not([open])')];
    for (const answer of closedAnswers) answer.open = true;
  });
  window.addEventListener('afterprint', () => {
    for (const answer of closedAnswers) answer.open = false;
    closedAnswers = [];
  });
  let size = 17;
  try { size = Number(localStorage.getItem('power-help-font')) || 17; } catch {}
  function setSize(value) {
    size = Math.min(24, Math.max(14, value));
    document.documentElement.style.setProperty('--body-size', size + 'px');
    one('#smaller').disabled = size === 14;
    one('#larger').disabled = size === 24;
    try { localStorage.setItem('power-help-font', String(size)); } catch {}
  }
  setSize(size);
  one('#smaller').onclick = () => setSize(size - 1);
  one('#larger').onclick = () => setSize(size + 1);

  const headings = [...article.querySelectorAll('h2[id],h3[id],h4[id],h5[id],h6[id]')];
  let chapter = -1;
  const chapterIndex = new Map(headings.map(h => [h.id, h.tagName === 'H2' ? ++chapter : chapter]));
  const links = new Map([...nav.querySelectorAll('a[href^="#"]')].map(a => [a.hash.slice(1), a]));
  function expand(button, open) {
    if (!button) return;
    button.setAttribute('aria-expanded', String(open));
    button.setAttribute('aria-label', open ? '收起子目录' : '展开子目录');
    button.closest('.nav-group').querySelector('.subnav').hidden = !open;
  }
  nav.querySelectorAll('.disclosure').forEach(button => {
    expand(button, false);
    button.onclick = () => expand(button, button.getAttribute('aria-expanded') === 'false');
  });
  let current;
  function activate(key) {
    const link = links.get(key);
    if (!link || current === link) return;
    if (current) current.removeAttribute('aria-current');
    link.setAttribute('aria-current', 'location');
    expand(link.closest('.nav-group')?.querySelector('.disclosure'), true);
    current = link;
    one('.pager')?.refresh(chapterIndex.get(key) ?? -1);
    if (nav.clientHeight) {
      const row = link.getBoundingClientRect(), area = nav.getBoundingClientRect();
      if (row.top < area.top) nav.scrollTop += row.top - area.top;
      else if (row.bottom > area.bottom) nav.scrollTop += row.bottom - area.bottom;
    }
  }
  let queued = false;
  function track() {
    queued = false;
    let low = 0, high = headings.length;
    const edge = one('.bar').getBoundingClientRect().bottom + Math.min(170, innerHeight * .2);
    while (low < high) {
      const mid = (low + high) >>> 1;
      if (headings[mid].getBoundingClientRect().top <= edge) low = mid + 1;
      else high = mid;
    }
    activate(low ? headings[low - 1].id : 'reading-start');
  }
  function schedule() {
    if (!queued) { queued = true; requestAnimationFrame(track); }
  }
  window.addEventListener('scroll', schedule, {passive:true});
  window.addEventListener('resize', schedule);
  window.addEventListener('load', schedule);
  nav.addEventListener('click', event => { if (event.target.closest('a')) setMenu(false); });
  activate(location.hash.slice(1) || 'reading-start');
  schedule();

  let entries;
  function searchEntries() {
    if (entries) return entries;
    if (catalog) {
      entries = [...nav.querySelectorAll('a'), ...catalog.content.querySelectorAll('a')].map(a => ({
        text: a.textContent.trim(), context: a.dataset.book || '手册', target: a.getAttribute('href')
      }));
      for (const [target, book, chapter, text] of JSON.parse(one('#passages').content.textContent)) {
        entries.push({target, text, context: chapter ? book + ' / ' + chapter : book});
      }
    } else {
      let section = article.querySelector('h1').textContent;
      entries = [];
      for (const node of article.querySelectorAll('h2,h3,h4,h5,h6,p,li,tr,figcaption,dt,dd,.parameter')) {
        if (node.closest('.lab-book-index')) continue;
        if (node.matches('h2,h3,h4')) section = node.textContent.trim();
        if (node.matches('p') && node.closest('tr,li,.parameter')) continue;
        const text = node.textContent.replace(/\s+/g, ' ').trim();
        if (!text) continue;
        if (!node.id) node.id = 'passage-' + entries.length;
        entries.push({text, context:section, target:'#' + node.id});
      }
    }
    return entries;
  }
  if (catalog) {
    query.placeholder = '搜索全部手册正文';
    query.setAttribute('aria-label', query.placeholder);
  } else if (location.hash.startsWith('#passage-')) {
    searchEntries();
    document.getElementById(location.hash.slice(1))?.scrollIntoView();
  }
  const limit = 40;
  let hits = [];
  function showHits(from) {
    matches.querySelector('button')?.remove();
    for (const hit of hits.slice(from, from + limit)) {
      const pos = hit.pos, length = hit.length;
      const start = Math.max(0, pos - 16), end = Math.min(hit.text.length, pos + length + 30);
      const a = document.createElement('a'), context = document.createElement('small'), mark = document.createElement('mark');
      a.href = hit.target;
      context.textContent = hit.context; mark.textContent = hit.text.slice(pos, pos + length);
      a.append(context, (start ? '…' : '') + hit.text.slice(start, pos), mark, hit.text.slice(pos + length, end) + (end < hit.text.length ? '…' : ''));
      matches.append(a);
    }
    if (hits.length > from + limit) {
      const more = document.createElement('button');
      more.textContent = '显示更多结果';
      more.onclick = () => showHits(from + limit);
      matches.append(more);
    }
  }
  function search() {
    const term = query.value.trim().toLowerCase();
    matches.replaceChildren();
    nav.hidden = !!term;
    results.hidden = !term;
    if (!term) return;
    const terms = term.split(/\s+/);
    results.scrollTop = 0;
    hits = [];
    for (const entry of searchEntries()) {
      const text = entry.text.toLowerCase();
      const word = terms.find(w => text.includes(w));
      if (!word || !terms.every(w => text.includes(w) || entry.context.toLowerCase().includes(w))) continue;
      hits.push({...entry, pos:text.indexOf(word), length:word.length});
    }
    one('#count').textContent = hits.length ? '找到 ' + hits.length + ' 处' : '没有匹配项。试试用空格分开关键词，如「反激 漏感」。';
    showHits(0);
  }
  query.addEventListener('input', search);
  query.addEventListener('keydown', event => { if (event.key === 'Enter' && !event.isComposing) matches.querySelector('a')?.click(); });
  matches.addEventListener('click', event => {
    const link = event.target.closest('a');
    if (!link) return;
    setMenu(false);
    document.querySelector('.search-hit')?.classList.remove('search-hit');
    if (!catalog) document.getElementById(link.hash.slice(1))?.classList.add('search-hit');
  });
  document.addEventListener('keydown', event => {
    if (event.key === '/' && event.target !== query && !event.ctrlKey && !event.metaKey && !one('#viewer').open) {
      event.preventDefault();
      if (getComputedStyle(menu).display !== 'none') setMenu(true);
      query.focus();
    }
    if (event.key === 'Escape' && !one('#viewer').open) {
      if (query.value) { query.value = ''; search(); } else setMenu(false);
    }
  });

  const viewer = one('#viewer'), original = one('#original');
  article.addEventListener('click', event => {
    const link = event.target.closest('a.figure-link');
    if (!link || !viewer.showModal || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    original.src = link.href;
    original.alt = link.querySelector('img').alt;
    one('#image-label').textContent = original.alt;
    viewer.showModal();
  });
  one('#close-viewer').onclick = () => viewer.close();
  viewer.addEventListener('click', event => { if (event.target === viewer) viewer.close(); });
})();
