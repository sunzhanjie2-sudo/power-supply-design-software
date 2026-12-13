"""Verify the opt-in presentation, real data projection and window lifecycle."""
from pathlib import Path
import sys
import threading
import tkinter as tk
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from report_demo_data import sample_trace, spice_readout
from report_demo_ui import add_demo_option, begin_demo, demo_enabled


class PresentationChecks(unittest.TestCase):
    def test_live_solver_waits_for_its_own_waveform_and_all_measurements(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from solver_presentation import prepare_spice_view, SpiceGuiCompletion
        from unittest.mock import patch
        with TemporaryDirectory() as temp:
            folder = Path(temp).resolve()
            (folder/'Flyback.cir').write_text('LLC\n.include llc_stage.inc\n.end\n')
            (folder/'llc_stage.inc').write_text('.save V(out) I(Lr)\n.meas tran peak MAX V(out)\n')
            (folder/'analysis.inc').write_text('.meas tran unused MAX V(dummy)\n')
            required = prepare_spice_view(folder)
            self.assertEqual(required, {'peak'})
            self.assertIn('"V(out)"', (folder/'Flyback.plt').read_text())
            log = folder/'Flyback.log'
            log.write_text('Total elapsed time: 1 s\npeak: MAX(V(out))=4\n')
            (folder/'Flyback.raw').write_bytes(b'previous raw')
            watcher = SpiceGuiCompletion(folder, required)
            with patch('solver_presentation.time.monotonic', side_effect=range(5)):
                self.assertFalse(watcher.complete())  # Previous run has the same filenames.
                log.write_text('Total elapsed time: 2 s\n')
                self.assertFalse(watcher.complete())
                self.assertFalse(watcher.complete())  # .meas is appended after elapsed time.
                with log.open('a') as stream:
                    stream.write('peak: MAX(V(out))=5\n')
                self.assertFalse(watcher.complete())
                self.assertTrue(watcher.complete())

    def test_numeric_checkpoints_are_displayed_before_fast_report_completion(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        menu = tk.Menu(root, tearoff=False)
        add_demo_option(menu, root)
        menu.invoke(0)
        run = begin_demo(root, 'design', '计算展示')
        panel = root._report_demo_window
        metrics = (('输入电压','18 V'), ('电流','1.2 A'), ('相位裕度','55 °'))
        run.post('calculation','已求解',state='complete',metrics=metrics)
        run.post('report','已写入',state='complete')
        run.finish('complete','已保存')
        panel.window.after_cancel(panel.tick_job)
        panel.tick()
        self.assertEqual(panel.animation[0], metrics)
        self.assertIsNone(panel.frozen_seconds)
        panel.animation = (metrics, panel.animation[1]-1)
        panel.window.after_cancel(panel.tick_job)
        panel.tick()
        self.assertIsNotNone(panel.frozen_seconds)
        self.assertEqual(panel.state['report'], 'complete')

    def test_curve_uses_actual_samples_and_keeps_narrow_peak(self):
        values = [0.] * 5000
        values[777], values[4322] = 17.0, -3.0
        times = [i * 1e-9 for i in range(len(values))]
        trace = sample_trace('测试', times, values, x_unit='µs', y_unit='A', time_scale=1e6)
        self.assertLessEqual(len(trace['points']), 402)
        self.assertIn((times[777]*1e6, 17.), trace['points'])
        self.assertIn((times[4322]*1e6, -3.), trace['points'])
        evidence = dict(cases=[dict(fault_test=True, startup=dict(time=[0, .001], **{'v(out1)':[0., 80.]})),
                               dict(id='Vinmax', startup=dict(time=[0, .005], **{'v(out1)':[0., 12.]}))])
        self.assertEqual(spice_readout(evidence)['points'], ((0., 0.), (5., 12.)))

    def test_mode_is_optional_and_closing_restores_configuration_window(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.minsize(600, 440)
        root.geometry('800x500+40+30')
        origin = tk.Toplevel(root)
        origin.geometry('400x300+100+90')
        root.update()
        before = root.geometry()
        menu = tk.Menu(root, tearoff=False)
        add_demo_option(menu, root)
        self.assertFalse(demo_enabled(root))
        self.assertIsNone(begin_demo(root, 'joint', '三路隔离电源', origin=origin))
        menu.invoke(0)
        cancelled = threading.Event()
        run = begin_demo(root, 'joint', '三路隔离电源', origin=origin, cancel=cancelled.set)
        panel = root._report_demo_window
        self.assertFalse(origin.winfo_viewable())
        root.update()
        thread = threading.Thread(target=lambda: (
            run.post('prepare', '输入已核对。', state='complete'),
            run.post('field', '电磁场解失败。', state='failed'),
            run.post('report', '正在整理诊断报告。')))
        thread.start()
        thread.join()
        panel.cancel()
        self.assertTrue(cancelled.is_set())
        run.post('report', '诊断报告已保存。', state='complete')
        run.finish('failed', '校验失败，保留报告。')
        for event in run.drain():
            panel.apply(event)
        self.assertEqual(panel.state, dict(prepare='complete', field='failed', calculation='skipped',
                                           spice='skipped', report='complete'))
        self.assertEqual(panel.open_button['state'], 'disabled')
        panel.close()
        root.update()
        self.assertTrue(origin.winfo_viewable())
        self.assertEqual(root.minsize(), (600, 440))
        self.assertEqual(root.geometry(), before)

    def test_closing_the_view_does_not_cancel_the_job(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        menu = tk.Menu(root, tearoff=False)
        add_demo_option(menu, root)
        menu.invoke(0)
        cancelled = threading.Event()
        run = begin_demo(root, 'design', '报告演示', cancel=cancelled.set)
        menu.invoke(0)
        self.assertIsNone(root._report_demo_window.window)
        self.assertFalse(cancelled.is_set())
        run.finish('complete', '后台任务完成。')
        self.assertTrue(run.finished)


if __name__ == '__main__':
    unittest.main(verbosity=2)
