"""Exercise the same LLC result and topology paths as the portable web worker."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class HeadlessLLC(unittest.TestCase):
    def test_no_desktop_import_for_web_result_or_figure(self):
        # Exercise a fresh interpreter. Existing desktop imports can otherwise
        # conceal an accidental UI dependency during unified test discovery.
        import subprocess
        subprocess.run([sys.executable, __file__, '--worker'], cwd=ROOT, check=True,
                       env=dict(os.environ, MPLBACKEND='Agg'))


def worker():
    from runtime_resources import configure_numeric_threads
    configure_numeric_threads()
    from design_engine.service import calculate
    from web_app.presentation import present
    from web_app.charts import render

    spec = json.loads((ROOT/'examples/300W_LLC_HALF_HHC.json').read_bytes())
    run = calculate(spec, analysis='endpoints', include_loop=True, include_efficiency=False,
                    include_cross_regulation=False)
    assert present(run)['ok']
    from calculation_scheduler import CalculationCancelled
    try:
        run.with_efficiency(cancelled=lambda: True)
    except CalculationCancelled:
        pass
    else:
        raise AssertionError('cancelled scan completed')
    with patch('calculation_scheduler.calculate_report_efficiency_curve',
               return_value={'fracs': [.1, 1.], 'etas': [.8, .9]}) as scan:
        partial = run.with_efficiency(case_id='Vinmin')
        assert scan.call_count == 1
        assert not any(c.get('efficiency_curve') for c in run.runtime_bundle()['cases'])
        assert not partial.runtime_bundle()['cases'][1].get('efficiency_curve')
        ready = partial.with_efficiency()
        assert scan.call_count == 2
        assert all(c.get('efficiency_curve') for c in ready.runtime_bundle()['cases'])
        assert ready.with_efficiency() is ready
    with tempfile.TemporaryDirectory() as folder:
        png = Path(folder)/'topology.png'
        render(run, png, run.runtime_bundle()['cases'][0]['id'], 'topology')
        assert png.read_bytes().startswith(b'\x89PNG')


if __name__ == '__main__':
    if '--worker' in sys.argv:
        with patch.dict(sys.modules, {'tkinter': None}):
            worker()
    else:
        unittest.main()
