"""Real Tk request, cancellation and stale-result checks for COT and LLC."""
import json
from pathlib import Path
import sys
from threading import Event, get_ident
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import responsive_calculation_check as harness
from design_engine.pi_tuning import tune_pi


class PITests(harness.DesktopFixture):
    def test_background_pi(self):
        app = self.app
        for name in ('96W_BUCK_COT_4PH', '300W_LLC_HALF_HHC', '300W_LLC_FULL_VCO'):
            with self.subTest(name=name):
                app._apply_config(json.loads((ROOT/'examples'/(name+'.json')).read_bytes()))
                app.cancel_calculation()
                p = app.get_params()
                p.update(app._rcd_parameters())
                expected = tune_pi(p)
                called = []
                def measure(spec, cancelled):
                    called.append(get_ident())
                    return tune_pi(spec, cancelled)
                with patch('design_engine.pi_tuning.tune_pi', measure):
                    app.run_auto_tune()
                    self.assertIsNotNone(app._pi_poll)
                    self.pump_until(lambda: app._pi_poll is None, 45)
                self.assertEqual(len(called), 1)
                self.assertNotEqual(called[0], get_ident())
                self.assertIn('fc=', app.tune_result.get(), app.tune_result.get())
                for key, value in expected['updates'].items():
                    self.assertAlmostEqual(app.get_param(key), value, delta=max(1e-10, abs(value)*1e-7))
                self.assertFalse(self.errors, self.errors)

    def test_cancel_stale_and_close(self):
        app = self.app
        config = json.loads((ROOT/'examples/300W_LLC_HALF_HHC.json').read_bytes())
        app._apply_config(config)
        app.cancel_calculation()
        original = app.get_param('llc_kp')
        for action in ('cancel', 'edit', 'reload'):
            started, finish = Event(), Event()
            def slow(spec, cancelled):
                started.set()
                finish.wait(3)
                return dict(updates={'llc_kp':original+11}, kind='LLC', fc=1100., pm=65.)
            with patch('design_engine.pi_tuning.tune_pi', slow):
                app.run_auto_tune()
                self.pump_until(started.is_set)
                if action == 'reload':
                    app._apply_config(config)
                elif action == 'edit':
                    app.schedule_update()
                else:
                    app.cancel_calculation()
                finish.set()
                self.pump_until(lambda: not app._pi_worker.busy)
                self.assertIsNone(app._pi_poll)
                self.assertAlmostEqual(app.get_param('llc_kp'), original)
                self.assertFalse(self.errors, self.errors)
        app._cancel_pi(close=True)
        self.assertIsNone(app._pi_worker)


if __name__ == '__main__':
    unittest.main()
