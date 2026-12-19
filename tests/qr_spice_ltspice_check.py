"""Optional real-LTspice check of event startup, fault latch and UVLO reset."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from spice_runtime import find_ltspice,_run,read_log


class QRControllerBench(unittest.TestCase):
    def simulate(self, fixture):
        with tempfile.TemporaryDirectory(prefix='qr-controller-test-') as d:
            d=Path(d)
            shutil.copy2(ROOT/'tests/fixtures'/fixture,d/'Flyback.cir')
            for name in ('GenericFlybackPWM.lib','GenericQR_L6565.lib'):
                shutil.copy2(ROOT/'resources/spice'/name,d/name)
            _run(find_ltspice(),d,60,lambda:False)
            m,_,errors,_=read_log(d/'Flyback.log');self.assertFalse(errors)
            return m

    @unittest.skipUnless(find_ltspice(),'LTspice is not installed')
    def test_fault_stays_latched_until_uvlo_and_restarts(self):
        m=self.simulate('qr_controller_bench.cir')
        self.assertGreater(m['active_gate'],9)
        self.assertGreater(m['fault_latched'],.9)
        self.assertLess(m['gate_locked'],.1)
        self.assertLess(m['fault_reset'],.1)
        self.assertGreater(m['gate_restart'],9)

    @unittest.skipUnless(find_ltspice(),'LTspice is not installed')
    def test_zcd_suppresses_starter_and_cannot_clear_cs_latch(self):
        m=self.simulate('qr_disable_bench.cir')
        self.assertGreater(m['normal'],9)
        self.assertLess(m['pin_low'],.15)
        self.assertLess(m['gate_low'],.1)
        self.assertAlmostEqual(m['disabled_ma'],1.4,places=2)
        self.assertGreater(m['restart'],9)
        self.assertGreater(m['still_latched'],.9)
        self.assertLess(m['locked_gate'],.1)


if __name__=='__main__':unittest.main()
