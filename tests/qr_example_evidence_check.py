"""A stored QR bias trace never substitutes for other measurements or other hardware."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.qualify_qr_startup import menu_spec, deck, digest
from design_engine.service import prepare_endpoint_bundle
from engineering_acceptance import report_snapshot, input_fingerprint
from example_catalog import PUBLIC_QR
from qr_example_evidence import _load, PUBLIC, matching


class QRReferenceChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = menu_spec(PUBLIC_QR)
        cls.bundle = prepare_endpoint_bundle(cls.p,include_loop=True,include_cross_regulation=True,
                                             include_efficiency=False)

    def test_netlist_and_only_bias(self):
        p = self.p
        s = report_snapshot(p,self.bundle)
        self.assertTrue(s['startup_reference_matched'])
        self.assertFalse(s['simulation_matched'])
        self.assertEqual(s['summary']['state'],'pass')
        for case in self.bundle['cases']:
            exported,meta,end = deck(p,self.bundle,case['voltage'])
            self.assertEqual(meta['qr']['gate_supply'],'vcc-limited')
            self.assertEqual(meta['qr']['auxiliary'],'out2-vcc')
            self.assertFalse(meta['qr']['zcd_sense']['supplies_vcc'])
            self.assertIn('ZCD 低于 0.20 V',' '.join(meta['approximation_notes']))
            record = _load(PUBLIC)['cases'][case['id']]
            self.assertEqual(record['netlist_sha256'],digest(exported))
            self.assertAlmostEqual(record['bias']['end_s'],end,places=7)
        for r in s['rows']:
            for c in r['cases'].values():
                self.assertEqual(c['simulation'] is not None,r['id'].startswith('qr_vcc_'))
                self.assertNotIn('simulation',c['wave_sources'])

    def test_modified_spec_and_fresh_evidence_take_precedence(self):
        p = copy.deepcopy(self.p)
        self.assertIsNotNone(matching(p))
        p['spice_config']['qr_vcc_start_r'] += 1.
        self.assertIsNone(matching(p))
        self.assertFalse(report_snapshot(p,self.bundle)['startup_reference_matched'])
        evidence=dict(electrical_fingerprint=input_fingerprint(self.p,electrical_only=True),
                      evidence=dict(cases=[]))
        s = report_snapshot(self.p,self.bundle,spice_evidence=evidence)
        self.assertFalse(s['startup_reference_matched'])
        self.assertEqual(s['summary']['startup']['state'],'undefined')
        self.assertFalse(report_snapshot(self.p)['startup_reference_matched'])


if __name__=='__main__':
    unittest.main()
