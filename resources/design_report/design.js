(() => {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const filters = ["search", "category", "rail", "case", "state"].map((key) =>
    byId("filter-" + key),
  );
  const categories = [...document.querySelectorAll(".category, .metric-group")];
  const metrics = [...document.querySelectorAll(".metric")].map((node) => ({
    node,
    name: node.querySelector(".metric-name").textContent.toLocaleLowerCase(),
    cases: [...node.querySelectorAll(".evidence-case")],
    chips: [...node.querySelectorAll("[data-case-label]")],
  }));
  const hasFilters = filters.every(Boolean);

  function filter() {
    const [search, category, rail, endpoint, state] = filters.map((el) => el.value);
    const searchKey = search.trim().toLocaleLowerCase();
    const overall = state.startsWith("metric-") ? state.slice(7) : "";
    let count = 0;
    for (const { node, name, cases, chips } of metrics) {
      for (const [index, row] of cases.entries()) {
        row.hidden = (endpoint && row.dataset.case !== endpoint)
          || (state && !overall && row.dataset.state !== state);
        chips[index].hidden = row.hidden;
      }
      node.hidden = !name.includes(searchKey)
        || (overall && node.dataset.verdict !== overall)
        || (category && node.dataset.category !== category)
        || (rail && node.dataset.rail !== rail)
        || cases.every((row) => row.hidden);
      if (!node.hidden) count += 1;
    }
    for (const section of categories) {
      section.hidden = !section.querySelector(".metric:not([hidden])");
    }
    byId("filter-count").textContent = `显示 ${count} / ${metrics.length} 项`;
    byId("empty-filter").hidden = count !== 0;
  }

  function clearFilters() {
    for (const el of filters) el.value = "";
    filter();
  }

  function reveal(id) {
    const target = byId(id);
    if (target?.tagName === "DETAILS") {
      if (hasFilters && target.matches(".metric")) clearFilters();
      target.open = true;
    }
    for (const anchor of document.querySelectorAll("nav a")) {
      if (anchor.hash === "#" + id) anchor.setAttribute("aria-current", "location");
      else anchor.removeAttribute("aria-current");
    }
    target?.scrollIntoView({ block: "start" });
  }

  if (hasFilters) {
    for (const el of filters) el.addEventListener("input", filter);
    byId("reset-filters").addEventListener("click", clearFilters);
    for (const link of document.querySelectorAll("[data-verdict-link]")) {
      link.addEventListener("click", () => {
        for (const el of filters) el.value = "";
        byId("filter-state").value = "metric-" + link.dataset.verdictLink;
        filter();
      });
    }
    for (const action of ["open", "close"]) {
      byId(action + "-visible").onclick = () => {
        for (const { node } of metrics) if (!node.hidden) node.open = action === "open";
      };
    }
    filter();
  }
  document.addEventListener("click", (event) => {
    const anchor = event.target.closest('a[href^="#"]');
    if (anchor && anchor.hash === location.hash) reveal(anchor.hash.slice(1));
  });
  window.addEventListener("hashchange", () => reveal(location.hash.slice(1)));
  document.documentElement.classList.add("enhanced");
  if (location.hash) reveal(location.hash.slice(1));
  else document.querySelector('nav a[href="#review"]').setAttribute("aria-current", "location");

  const viewer = byId("image-dialog");
  const enlarged = byId("enlarged"), size = byId("actual-size");
  function fit(full) {
    enlarged.classList.toggle("full-size", full);
    size.textContent = full ? "适应窗口" : "原图大小";
    enlarged.parentNode.scrollTo(0, 0);
  }
  for (const image of document.querySelectorAll(".module-body img")) {
    image.tabIndex = 0;
    image.setAttribute("role", "button");
    image.setAttribute("aria-haspopup", "dialog");
    image.title = "放大查看";
    image.onclick = () => {
      byId("figure-title").textContent = image.alt || "报告插图";
      enlarged.alt = image.alt;
      enlarged.src = image.src;
      fit(false);
      viewer.showModal();
    };
    image.onkeydown = e => {
      if (["Enter", " "].includes(e.key)) { e.preventDefault(); image.click(); }
    };
  }
  enlarged.onclick = size.onclick = () => fit(!enlarged.classList.contains("full-size"));
  byId("close-image").onclick = () => viewer.close();
  viewer.onclick = e => { if (e.target === viewer) viewer.close(); };
  viewer.onclose = () => enlarged.removeAttribute("src");

  // Browser print menus and Ctrl+P also need the full set of evidence.
  let saved;
  function expandForPrint() {
    if (saved) return;
    saved = {
      values: hasFilters ? filters.map(el => el.value) : [],
      closed: Array.from(document.querySelectorAll("main details:not([open])")),
      lazy: Array.from(document.querySelectorAll('main img[loading="lazy"]')),
      y: window.scrollY
    };
    if (hasFilters) clearFilters();
    saved.closed.forEach(node => { node.open = true; });
    saved.lazy.forEach(img => { img.loading = "eager"; });
  }
  window.addEventListener("beforeprint", expandForPrint);
  window.addEventListener("afterprint", () => {
    if (!saved) return;
    saved.closed.forEach(node => { node.open = false; });
    saved.lazy.forEach(img => { img.loading = "lazy"; });
    saved.values.forEach((v,i) => { filters[i].value = v; });
    if (hasFilters) filter();
    window.scrollTo(0, saved.y);
    saved = null;
  });
  byId("print-report").onclick = async () => {
    expandForPrint();
    await Promise.allSettled(saved.lazy.map(img => img.decode()));
    window.print();
  };
  const select = byId("chart-choice");
  if (!select) return;
  const { views, labels } = JSON.parse(byId("chart-data").textContent);
  const canvas = byId("curve-canvas");
  const ctx = canvas.getContext("2d");
  const endpoints = [...document.querySelectorAll("input[data-endpoint]")];
  const zoomButtons = ["zoom-in", "zoom-out", "zoom-reset"].map(byId);
  const strokeColors = { Vinmin: "#155da6", Vinmax: "#a95118" };
  const format = new Intl.NumberFormat("zh-CN", { maximumSignificantDigits: 5, useGrouping: false });
  const valueText = (value) => value === null ? "—" : format.format(value);

  let view, guideKey, traces, full, domain, bounds, cursor, drag;
  let scheduled = false;

  function lowerBound(xs, value) {
    let left = 0, right = xs.length;
    while (left < right) {
      const middle = left + Math.floor((right - left) / 2);
      if (xs[middle] < value) left = middle + 1;
      else right = middle;
    }
    return left;
  }

  function nearest(xs, value) {
    const hi = lowerBound(xs, value);
    if (hi === xs.length || (hi > 0 && value - xs[hi - 1] < xs[hi] - value)) return hi - 1;
    return hi;
  }

  function redraw() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => { scheduled = false; draw(); });
  }

  function selectTraces() {
    traces = endpoints.filter((box) => box.checked && !box.disabled).map((box) => view.traces[box.dataset.endpoint]);
    full = traces.length ? [
      Math.min(...traces.map((trace) => trace.axis[0])),
      Math.max(...traces.map((trace) => trace.axis.at(-1))),
    ] : null;
    domain = full && [...full];
    for (const control of zoomButtons) control.disabled = !full;
    const notes = [...new Set(traces.map((trace) => trace.condition).filter(Boolean))];
    byId("plot-conditions").textContent = [view.group, ...notes].join(" · ");
    cursor = drag = null;
    redraw();
  }

  function activate(key, focus, guide = "") {
    view = views[key];
    select.value = key;
    guideKey = guide;
    for (const box of endpoints) {
      const endpoint = box.dataset.endpoint;
      const trace = view.traces[endpoint];
      box.disabled = !trace;
      box.checked = Boolean(trace && (!focus || focus === endpoint));
      box.closest("label").hidden = !trace;
      if (trace) {
        trace.axis = view.log ? trace.x.map(Math.log10) : trace.x;
        trace.endpoint = endpoint;
      }
    }
    byId("plot-title").textContent = view.title;
    selectTraces();
  }

  function zoom(factor) {
    if (!domain) return;
    const [lo, hi] = domain;
    const width = hi - lo;
    const whole = full[1] - full[0];
    const span = Math.min(whole, Math.max(whole / 10000, width * factor));
    const middle = cursor === null ? (lo + hi) / 2 : cursor;
    const share = Math.max(0, Math.min(1, (middle - lo) / width));
    const start = Math.max(full[0], Math.min(middle - share * span, full[1] - span));
    domain = [start, start + span];
    redraw();
  }

  function ticks(lo, hi, maxTicks, logarithmic) {
    if (logarithmic && hi - lo >= 1.4) {
      const increment = Math.max(1, Math.ceil((hi - lo) / maxTicks));
      const values = [];
      for (let val = Math.ceil(lo); val <= hi; val += increment) values.push(val);
      return values;
    }
    const size = (hi - lo) / maxTicks;
    const power = 10 ** Math.floor(Math.log10(size));
    const ratio = size / power;
    const step = power * (ratio > 5 ? 10 : ratio > 2 ? 5 : ratio > 1 ? 2 : 1);
    const values = [];
    for (let index = Math.ceil(lo / step); index * step <= hi && values.length <= maxTicks; index += 1) {
      values.push(index * step);
    }
    return values;
  }

  function draw() {
    const measured = canvas.getBoundingClientRect();
    const width = measured.width, height = measured.height;
    if (width < 150 || height < 75) return;
    const ratio = Math.min(2, devicePixelRatio || 1);
    if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.font = '12px Inter, "Microsoft YaHei UI", sans-serif';
    const readout = byId("readout");
    if (!domain) {
      ctx.fillStyle = "#53677c";
      ctx.textAlign = "center";
      ctx.fillText("请选择一个输入工况", width / 2, height / 2);
      readout.textContent = "请选择一个输入工况";
      return;
    }
    const [a, b] = domain;
    const left = width < 440 ? 58 : 78, right = width - 22, top = 28, bottom = height - 48;
    bounds = { left, right, top, bottom };
    const x = (value) => left + (value - a) * (right - left) / (b - a);
    const choices = traces.map((trace) => ({
      trace,
      first: Math.max(0, lowerBound(trace.axis, a) - 1),
      end: Math.min(trace.x.length, lowerBound(trace.axis, b) + 2),
    }));
    let min = Infinity, max = -Infinity;
    const guides = new Map();
    for (const { trace, first, end } of choices) {
      for (let i = first; i < end; i += 1) {
        const value = trace.y[i];
        if (value === null) continue;
        min = Math.min(min, value);
        max = Math.max(max, value);
      }
      const guide = trace.limits?.[guideKey] || trace.guide;
      if (guide) {
        guides.set(guide[0], guide[1]);
        min = Math.min(min, guide[0]);
        max = Math.max(max, guide[0]);
      }
    }
    if (!Number.isFinite(min) || !Number.isFinite(max)) {
      readout.textContent = "所选时间或频率范围内缺少有效采样";
      return;
    }
    const pad = max > min ? .075 * (max - min) : Math.max(.03 * Math.abs(min), .00001);
    const low = min - pad, high = max + pad;
    const y = (value) => bottom - (value - low) * (bottom - top) / (high - low);
    function line(x1, y1, x2, y2, color) {
      ctx.strokeStyle = color;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }

    ctx.textBaseline = "middle";
    ctx.fillStyle = "#415972";
    ctx.lineWidth = 1;
    ctx.textAlign = "center";
    for (const val of ticks(a, b, width < 440 ? 4 : 7, view.log)) {
      line(x(val), top, x(val), bottom, "#e6edf5");
      ctx.fillText(valueText(view.log ? 10 ** val : val), x(val), bottom + 15);
    }
    ctx.textAlign = "right";
    for (const val of ticks(low, high, 5, false)) {
      line(left, y(val), right, y(val), "#e6edf5");
      ctx.fillText(valueText(val), left - 6, y(val));
    }
    ctx.fillText(view.axes[0], right, height - 11);
    ctx.textAlign = "left";
    ctx.fillText(view.axes[1], left, 12);
    ctx.strokeStyle = "#c2d1e0";
    ctx.strokeRect(left, top, right - left, bottom - top);

    ctx.save();
    ctx.beginPath();
    ctx.rect(left, top, right - left, bottom - top);
    ctx.clip();
    for (const [val, label] of guides) {
      ctx.setLineDash([4, 4]);
      line(left, y(val), right, y(val), "#ab5360");
      ctx.fillStyle = "#8d3a47";
      ctx.textAlign = "right";
      ctx.fillText(label, right - 6, y(val) - 9);
    }
    for (const { trace, first, end } of choices) {
      ctx.setLineDash(trace.endpoint === "Vinmax" ? [5, 3] : []);
      ctx.strokeStyle = strokeColors[trace.endpoint];
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      let move = true;
      for (let index = first; index < end; index += 1) {
        const value = trace.y[index];
        if (value === null) { move = true; continue; }
        const u = x(trace.axis[index]), v = y(value);
        if (move) ctx.moveTo(u, v);
        else ctx.lineTo(u, v);
        move = false;
      }
      ctx.stroke();
    }
    let readText = "移动指针读取采样点";
    if (cursor !== null && cursor >= a && cursor <= b) {
      ctx.setLineDash([2, 3]);
      ctx.lineWidth = 1;
      line(x(cursor), top, x(cursor), bottom, "#405872");
      const readings = [];
      for (const trace of traces) {
        if (cursor < trace.axis[0] || cursor > trace.axis.at(-1)) continue;
        const index = nearest(trace.axis, cursor);
        const value = trace.y[index];
        if (value !== null) {
          ctx.fillStyle = strokeColors[trace.endpoint];
          ctx.beginPath();
          ctx.arc(x(trace.axis[index]), y(value), 3.4, 0, 2 * Math.PI);
          ctx.fill();
        }
        readings.push(`${labels[trace.endpoint]} · ${valueText(trace.x[index])} ${view.axes[0].split(" / ").at(-1)} · ${valueText(value)} ${view.axes[1].split(" / ").at(-1)}`);
      }
      if (readings.length) readText = readings.join("　｜　");
    }
    if (drag) {
      ctx.fillStyle = "#155da626";
      ctx.fillRect(Math.min(drag.start, drag.end), top, Math.abs(drag.end - drag.start), bottom - top);
    }
    ctx.restore();
    readout.textContent = readText;
  }

  function pointerX(event) {
    const { left, right } = bounds;
    return Math.min(right, Math.max(left, event.clientX - canvas.getBoundingClientRect().left));
  }

  function coordinate(pixel) {
    return domain[0] + (pixel - bounds.left) * (domain[1] - domain[0]) / (bounds.right - bounds.left);
  }

  select.addEventListener("change", () => activate(select.value));
  for (const box of endpoints) box.addEventListener("change", selectTraces);
  zoomButtons[0].addEventListener("click", () => zoom(.55));
  zoomButtons[1].addEventListener("click", () => zoom(1.8));
  zoomButtons[2].addEventListener("click", selectTraces);
  document.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-chart]");
    if (!button) return;
    activate(button.dataset.chart, button.dataset.focusCase, button.dataset.guide);
    if (location.hash !== "#curves") location.hash = "curves";
    else reveal("curves");
    canvas.focus({ preventScroll: true });
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!domain || !bounds) return;
    const pixel = pointerX(event);
    cursor = coordinate(pixel);
    if (drag) drag.end = pixel;
    redraw();
  });
  canvas.addEventListener("pointerleave", () => {
    if (!drag) { cursor = null; redraw(); }
  });
  canvas.addEventListener("pointerdown", (event) => {
    if (!domain || !bounds || event.button !== 0) return;
    const start = pointerX(event);
    drag = { start, end: start };
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointerup", (event) => {
    if (!drag) return;
    const end = pointerX(event);
    if (Math.abs(end - drag.start) >= 8) {
      const coordinates = [coordinate(drag.start), coordinate(end)];
      domain = [Math.min(...coordinates), Math.max(...coordinates)];
      cursor = null;
    }
    drag = null;
    redraw();
  });
  canvas.addEventListener("pointercancel", () => { drag = null; redraw(); });
  canvas.addEventListener("keydown", (event) => {
    if (!domain || !["ArrowLeft", "ArrowRight", "+", "=", "-", "0"].includes(event.key)) return;
    event.preventDefault();
    if (event.key === "+" || event.key === "=") zoom(.55);
    else if (event.key === "-") zoom(1.8);
    else if (event.key === "0") selectTraces();
    else {
      const axis = traces[0].axis;
      const base = nearest(axis, cursor ?? (domain[0] + domain[1]) / 2);
      const step = event.key === "ArrowRight" ? 1 : -1;
      let index = base + step;
      while (axis[index] === axis[base]) index += step;
      index = Math.max(0, Math.min(axis.length - 1, index));
      cursor = Math.max(domain[0], Math.min(axis[index], domain[1]));
      redraw();
    }
  });
  new ResizeObserver(redraw).observe(canvas);
  activate(select.value);
})();
