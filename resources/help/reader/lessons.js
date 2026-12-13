(() => {
  'use strict';
  function bind(section, data) {
    const controls = [...section.querySelectorAll('.lab-control input, .lab-control select')];
    const outputs = section.querySelectorAll('.lab-control output');
    const marks = section.querySelectorAll('.lab-marks');
    const metrics = section.querySelectorAll('.lab-metrics dd');
    const calculation = section.querySelector('.lab-calculation');
    const reset = section.querySelector('.lab-reset');
    let rendered = -1;

    function render() {
      let index = 0;
      controls.forEach((control, i) => {
        const value = Number(control.value);
        index = index * data.choices[i].length + value;
        const label = data.choices[i][value];
        outputs[i].textContent = label;
        if (control.type === 'range') control.setAttribute('aria-valuetext', label);
      });
      if (index === rendered) return;
      const frame = data.frames[index];
      frame.ticks?.forEach((ticks, i) => {
        const chart = marks[i].closest('.lab-chart');
        ticks.forEach((labels, axis) => {
          chart.querySelectorAll(axis ? '.lab-y-ticks span' : '.lab-x-ticks span')
            .forEach((tick, j) => { tick.textContent = labels[j]; });
        });
      });
      marks.forEach((group, i) => { group.innerHTML = frame.marks[i]; });
      metrics.forEach((field, i) => { field.textContent = frame.values[i]; });
      calculation.textContent = frame.calculation;
      rendered = index;
    }

    controls.forEach((control, i) => {
      control.disabled = false;
      control.value = data.initial[i];
      control.addEventListener(control.type === 'range' ? 'input' : 'change', render);
    });
    reset.disabled = false;
    reset.addEventListener('click', () => {
      controls.forEach((control, i) => { control.value = data.initial[i]; });
      render();
    });
    render();

    section.classList.add('lab-ready');
    for (const graph of section.querySelectorAll('.lab-graph[data-scrub]')) {
      const slider = controls[Number(graph.dataset.scrub)];
      const positions = graph.dataset.stops.split(',').map(Number);
      function readCursor(event) {
        const rect = graph.getBoundingClientRect();
        const position = 100 * (event.clientX - rect.left) / rect.width;
        const nearest = positions.reduce((best, stop, i) =>
          Math.abs(position - stop) < Math.abs(position - positions[best]) ? i : best, 0);
        slider.value = nearest;
        render();
      }
      graph.addEventListener('pointerdown', event => {
        if (!event.isPrimary || event.button !== 0) return;
        graph.setPointerCapture(event.pointerId);
        readCursor(event);
      });
      graph.addEventListener('pointermove', event => {
        if (graph.hasPointerCapture(event.pointerId)) readCursor(event);
      });
    }
  }

  function load(section) {
    if (section.dataset.loading || section.classList.contains('lab-ready')) return;
    section.dataset.loading = '1';
    const reset = section.querySelector('.lab-reset');
    const label = reset.textContent;
    const script = document.createElement('script');
    script.src = section.dataset.src;
    function retry() {
      script.remove();
      reset.disabled = false;
      reset.textContent = '重新加载交互图';
      reset.addEventListener('click', () => {
        delete section.dataset.loading;
        reset.textContent = label;
        reset.disabled = true;
        load(section);
      }, {once: true});
    }
    script.onload = () => {
      const data = globalThis.powerHelpLabs?.[section.dataset.lesson];
      if (data) bind(section, data);
      else retry();
    };
    script.onerror = retry;
    document.head.append(script);
  }

  const observer = 'IntersectionObserver' in window && new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      observer.unobserve(entry.target);
      load(entry.target);
    }
  }, {rootMargin: '450px 0px'});
  for (const section of document.querySelectorAll('.lab[data-src]')) {
    if (observer) observer.observe(section);
    else load(section);
  }
})();
