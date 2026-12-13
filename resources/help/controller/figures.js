(() => {
  for (const figure of document.querySelectorAll('.ctl-lab,.mod-lab')) {
    const states = JSON.parse(figure.dataset.states);
    const controls = [...figure.querySelectorAll('select')];
    const threshold = figure.querySelector('.threshold');
    const dot = figure.querySelector('.end-dot');
    function draw() {
      const point = states[controls.map(control => control.value).join(',')];
      if (point.paths) {
        figure.querySelectorAll('.wave-trace').forEach((trace, i) => trace.setAttribute('d', point.paths[i]));
      } else {
        figure.querySelector('.trace').setAttribute('d', point.path);
        threshold.setAttribute('y1', point.threshold);
        threshold.setAttribute('y2', point.threshold);
        dot.setAttribute('cx', point.endX);
        dot.setAttribute('cy', point.endY);
      }
      figure.querySelector('.lab-reading strong').textContent = point.result;
      figure.querySelector('.lab-reading p').textContent = point.note;
    }
    controls.forEach(control => control.addEventListener('change', draw));
    figure.querySelector('.reset-lab').addEventListener('click', () => {
      controls.forEach(control => { control.selectedIndex = 0; });
      draw();
    });
    draw();
  }
})();
