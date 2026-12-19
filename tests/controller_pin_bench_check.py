"""Short pin-level stimuli, independent of the converter power stage."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from controller_pins import l6565_library
from qr_spice_settings import cs_ceiling
from spice_export import normalize_settings
from spice_runtime import find_ltspice, _run, read_log


def lib(name):
    return (ROOT/'resources/spice'/name).read_bytes()


def measure(body, **libraries):
    exe=find_ltspice()
    if not exe: raise unittest.SkipTest('LTspice not installed')
    with tempfile.TemporaryDirectory(prefix='pins-') as tmp:
        folder=Path(tmp)
        cards=['Controller pin tests','.options method=gear threads=1']
        for name,blob in libraries.items():
            (folder/(name+'.lib')).write_bytes(blob)
            cards.append('.include '+name+'.lib')
        (folder/'Flyback.cir').write_text('\n'.join(cards+[body,'.end','']),'ascii')
        try:
            _run(exe,folder,120,lambda:False)
            result,_,errors,_=read_log(folder/'Flyback.log')
            if errors: raise ValueError(errors)
            return result
        except Exception:
            print((folder/'Flyback.log').read_text('utf8',errors='replace')[-1100:])
            raise


class PinTests(unittest.TestCase):
    def test_export_and_tree(self):
        from design_engine.specification import load_spec
        from design_engine.service import calculate_parameters
        from system_sequence_units import compile_unit
        from spice_export import project_files
        for i,name in enumerate(('24W_BUCK_VM_TPS40200','24W_BUCK_PCM_LTC3864','24W_BOOST_PCM_LM5022',
                                 '90W_QR_L6565_300V_TUNED','40W_CCM_FLYBACK','33W_3OUT_ACF_MP6005')):
            with self.subTest(name=name):
                p=load_spec(json.loads((ROOT/'examples'/(name+'.json')).read_text('utf8')))
                cfg=p.setdefault('spice_config',{})
                if i<3:cfg.update(niso_pin_behavior=1)
                elif i==3:cfg.update(qr_pin_mode=2)
                else:cfg.update(mp_ssr_behavior=1,mp_dither_pct=6,mp_fb_ovp=1)
                b=calculate_parameters(p,analysis='endpoints',include_loop=False,include_cross_regulation=False).runtime_bundle()
                files=project_files(p,bundle=b)
                unit=compile_unit(p,'SEQ_TEST',bundle=b)
                probes=unit['probes']['controller']
                if i in (0,2,3):
                    self.assertIn(b' vin_bus G',files['power_stage.inc'])
                    self.assertIn(b'vin_bus',files['Flyback.asc'].splitlines()[-1])
                if i==1:self.assertIn('clock_ratio',probes)
                if i==2:self.assertIn('uvlo_pin',probes)
                if i==3:self.assertEqual(probes['cycle_limit'],'xu_ctrl:csmax')
                if i>=4:
                    self.assertIn('hot',probes)
                    self.assertIn(b'ov_latch',files['GenericFlybackPWM.lib'])

    def test_cot_phase_shedding(self):
        from cot_buck_spice import project_files
        from design_engine.service import calculate
        from cot_settings import configuration
        from cot_advanced_spice import _replace_params
        d=json.loads((ROOT/'examples/96W_BUCK_COT_4PH.json').read_text(encoding='utf8'))
        d['cot_config'].update(light_load='diode_emulation',source_rise_s=5e-6,shed_below_A=4.,restore_above_A=9.)
        with self.assertRaises(ValueError):
            configuration(dict(d,cot_config=dict(d['cot_config'],restore_above_A=2.)))
        b=calculate(d,analysis='endpoints',include_loop=False,include_cross_regulation=False).runtime_bundle()
        f=project_files(b['base_spec'],bundle=b,case=b['cases'][0])
        params=_replace_params(f['design_params.inc'],dict(TSTART=5e-6,TSS=.0005,SHUTDOWN=0))
        power=f['power_stage.inc'].decode().split('B_LOAD out1')[0]
        m=measure(params.decode()+power+f['control.inc'].decode()+"""
Vload test 0 PWL(0 0 500u 40 700u 40 820u 1 1.6m 1 1.62m 40)
Bload out1 0 I=V(test)*limit(V(out1)/(.01*VSET),0,1)
.tran 0 2m 0 {MAXSTEP} uic
.meas tran initial MIN V(nactive) FROM 550u TO 690u
.meas tran light AVG V(nactive) FROM 1.25m TO 1.59m
.meas tran idle MAX V(gate2) FROM 1.25m TO 1.59m
.meas tran ready MIN V(nactive) FROM 1.75m TO 1.95m
.meas tran driven MAX V(gate2) FROM 1.75m TO 1.95m
.meas tran faulted MAX V(fault)
.meas tran vlight AVG V(out1) FROM 1.25m TO 1.59m
""")
        for key in ('initial','ready'):self.assertAlmostEqual(m[key],4,delta=.01,msg=m)
        for key in ('idle','faulted'):self.assertLess(m[key],.1,m)
        self.assertAlmostEqual(m['light'],1.,delta=.01,msg=m)
        self.assertGreater(m['driven'],.9,m)

    def test_llc_bias_and_restart(self):
        from llc_spice import _controller
        for mode in ('Voltage Mode','Hybrid Hysteretic'):
            with self.subTest(mode=mode):
                cards='\n'.join(_controller(mode)).replace('Vctrlbias bias 0 12',
                    'Vctrlbias bias 0 PWL(0 12 250u 12 251u 7 280u 7 281u 12)')
                m=measure(cards+"""
.param VSET=48 TSS=50u TEN=1u UVLO=100 OCP=10 OVP=60
.param FMAX=180k FMIN=60k FBIAS=100k KP=0 KI=0 TDEAD=200n
.param HHCSEED=1 HHCUPPER=2 HHCLOWER=.2 HHCS=.01 HHCRAMP=1e5 CR_CENTER=0 THMAX=8u THMIN=3u
Vbus bus 0 PWL(0 10 60u 10 61u 300 180u 300 181u 20 200u 20 201u 300)
Vo out 0 PWL(0 48 150u 48 151u 65 155u 65 156u 48)
Vg sgnd 0 0
Vc cap 0 48
Vj inj 0 0
Vr vcr 0 0
LR z 0 1m
Rz z 0 1
Bsw sw 0 V=V(cmdp)+V(cmdn)
.tran 0 380u 0 10n
.meas tran delay MAX V(ss) FROM 10u TO 55u
.meas tran startup FIND V(ss) AT=86u
.meas tran hold MIN V(fault) FROM 160u TO 245u
.meas tran blocked MAX V(sw) FROM 160u TO 274u
.meas tran restart FIND V(ss) AT=306u
.meas tran switches MAX V(sw) FROM 320u TO 375u
""")
                for key in ('delay','blocked'):self.assertLess(m[key],.01,m)
                for key in ('startup','restart'):self.assertAlmostEqual(m[key],.5,delta=.02)
                for key in ('hold','switches'):self.assertAlmostEqual(m[key],1.,delta=.01)

    def test_buck_boost(self):
        from controller_pins import noniso_library
        src=lib('GenericBuckBoostPWM.lib')
        for i in (1,2,3):
            with self.subTest(profile=i):
                model,_=noniso_library(src,i,normalize_settings())
                term='bus ' if i!=2 else ''
                m=measure(f"""
Vcc vcc 0 10
Ven en 0 1
Vbus bus 0 PWL(0 5.35 80u 5.35 81u 10.7 160u 10.7 161u 5.35 240u 5.35 241u 4.9)
Vfb fb 0 PWL(0 0 80u 0 81u .5 160u .5 161u .89 200u .89 201u .87 240u .87 241u .84)
Xu fb 0 en vcc gate comp ramp ss fault 0 {term}GNISO_CTRL_FAST KP=2000 VSET=1 TSS=10u MODE=0 CS_TAU=1n
Cg gate 0 1n
.tran 0 300u 0 5n
.meas tran first MAX V(gate) FROM 30u TO 70u
.meas tran ongate MAX V(gate) FROM 115u TO 148u
.meas tran holding MAX V(gate) FROM 211u TO 238u
.meas tran final MAX V(gate) FROM 265u TO 290u
.meas tran lo MAX V(ramp) FROM 30u TO 70u
.meas tran hi MAX V(ramp) FROM 115u TO 148u
.meas tran period TRIG V(gate) VAL=5 RISE=2 TARG V(gate) VAL=5 RISE=3
""",base=lib('GenericFlybackPWM.lib'),chip=model)
                self.assertGreater(m['ongate'],9,m)
                if i==1:
                    self.assertAlmostEqual(m['hi']/m['lo'],2,delta=.02)
                elif i==2:
                    self.assertAlmostEqual(m['period']*1e6,4/.18,delta=.05)
                    self.assertLess(m['holding'],.1,m)
                    self.assertGreater(m['final'],9,m)
                else:
                    self.assertLess(m['first'],.1,m)
                    self.assertGreater(m['holding'],9,m)
                    self.assertLess(m['final'],.1,m)

    def test_psr_sample_and_light_load(self):
        from controller_pins import mp6005_psr_front_end
        m=measure("""
Vcs cs 0 PWL(0 .09 3.9u .09 4u .018 7.9u .018 8u .009 11.9u .009 12u .08)
Vfb fb 0 PWL(0 2 3.9u 2 4u 3 11.9u 3 12u 1.9)
Vdemag demag 0 PULSE(0 1 1u 1n 1n 2u 4u)
Vsample sample 0 PWL(0 0 1.6u 0 1.601u 1 1.8u 1 1.801u 0 5u 0 5.001u 1 5.2u 1 5.201u 0 10.9u 0 10.901u 1 11.1u 1 11.101u 0 13.6u 0 13.601u 1 13.8u 1 13.801u 0)
Xu cs fb demag sample hold valid peak freq below 0 PSR_FRONT
.tran 0 16u 0 1n
.meas tran pwm FIND V(freq) AT=2u
.meas tran pfm FIND V(freq) AT=6u
.meas tran floor FIND V(freq) AT=10u
.meas tran limited FIND V(below) AT=10u
.meas tran peak FIND V(peak) AT=6u
.meas tran invalid MAX V(valid) FROM 4u TO 12u
.meas tran kept FIND V(hold) AT=12u
.meas tran newvalue FIND V(hold) AT=15u
.meas tran resumed FIND V(freq) AT=15u
""",psr=mp6005_psr_front_end())
        for key,value in dict(pwm=250000,pfm=62500,floor=30000,limited=1,peak=.036,
                              invalid=0,kept=2,newvalue=1.9,resumed=250000).items():
            self.assertAlmostEqual(m[key],value,delta=.001,msg=m)

    def test_mp6005_ovp_recovery(self):
        # Slow fixture clock isolates the unscaled 340 ms supervisor timer.
        from controller_pins import mp6005_libraries
        s=normalize_settings(dict(mp_ssr_behavior=1,mp_fb_ovp=1))
        base,_=mp6005_libraries(lib('GenericFlybackPWM.lib'),None,s)
        m=measure("""
Vcc vcc 0 12
Ven en 0 1
Vfb fb 0 PWL(0 0 2m 0 2.001m 1.3 8m 1.3 8.001m 0)
Xu fb 0 en vcc gate comp ramp ss fault 0 GFLY_CTRL2 KP=200 VSET=1 TSS=1m TEN=0 FSW=1k
Cg gate 0 1n
.tran 0 354m 0 10u
.meas tran hold TRIG V(fb) VAL=1.25 FALL=1 TARG V(fault) VAL=.5 FALL=1
.meas tran soft MAX V(ss) FROM 20m TO 330m
.meas tran restored MAX V(gate) FROM 349m TO 353m
""",base=base)
        self.assertAlmostEqual(m['hold'],.340,delta=.0001,msg=m)
        self.assertLess(m['soft'],.01,m)
        self.assertGreater(m['restored'],9,m)

    def test_mp6005_dither_skip_and_protection(self):
        from controller_pins import mp6005_libraries
        from spice_export import mp6005_preset
        s=mp6005_preset(dict(mp_fb_ovp=1,mp_dither_pct=6))
        base,acf=mp6005_libraries(lib('GenericFlybackPWM.lib'),lib('GenericACF_MP6005.lib'),s)
        base=base.replace(b'Vdie die COM 27',b'Vdie die COM PWL(0 27 200u 27 210u 155 230u 140 250u 140 260u 120)')
        m=measure("""
Vcc vcc 0 12
Ven en 0 1
Vfb fb 0 PWL(0 0 100u 0 101u 1.1 170u 1.1 171u 0 380u 0 381u 1.3 420u 1.3 421u 0)
Xu fb 0 en vcc gate comp ramp ss fault 0 sync aux GACF_CTRL KP=10000 VSET=1 TSS=20u TDEAD=100n TEN=0 TYPE=2 DMAX=.5 FSW=250k
Cg gate 0 1n
Ca aux 0 1n
Boverlap overlap 0 V=if((V(gate)>5)&(V(aux)<-5),1,0)
.tran 0 500u 0 10n
.meas tran active MAX V(gate) FROM 40u TO 95u
.meas tran paired MIN V(aux) FROM 40u TO 95u
.meas tran overlap MAX V(overlap)
.meas tran skip MAX V(gate) FROM 146u TO 169u
.meas tran skip_aux MIN V(aux) FROM 146u TO 169u
.meas tran thermal MIN V(fault) FROM 215u TO 247u
.meas tran restored MAX V(gate) FROM 310u TO 370u
.meas tran ovp MIN V(fault) FROM 400u TO 490u
.meas tran ovp_gate MAX V(gate) FROM 400u TO 490u
""",base=base,acf=acf)
        self.assertGreater(m['active'],9,m)
        self.assertLess(m['paired'],-9,m)
        self.assertLess(m['overlap'],.1,m)
        self.assertLess(m['skip'],.1,m)
        self.assertGreater(m['skip_aux'],-.1,m)
        self.assertGreater(m['thermal'],.9,m)
        self.assertGreater(m['restored'],9,m)
        self.assertGreater(m['ovp'],.9,m)
        self.assertLess(m['ovp_gate'],.1,m)

    def test_l6565_bus_drive_and_release(self):
        settings=normalize_settings(dict(qr_pin_mode=2))
        m=measure("""
Vbus bus 0 PWL(0 252 300u 252 310u 442)
Vcc vcc 0 15
Venable en 0 1
Vpin zcd 0 PWL(0 .65 500u .65 501u .1 600u .1 601u .65)
Xz 0 0 zcd 0 GQR_ZCD
Xu 0 0 en vcc gate comp ramp ss fault 0 zcd bus GQR_CTRL KP=2000 VSET=60 TSS=10u TSTART=20u TONMAX=8u
Cgate gate 0 2n
.tran 0 780u 0 10n
.meas tran low AVG V(comp) FROM 200u TO 290u
.meas tran high AVG V(comp) FROM 350u TO 460u
.meas tran charge MAX I(Cgate)
.meas tran discharge MIN I(Cgate)
.meas tran release_ma AVG (1000*I(Vpin)) FROM 520u TO 580u
.meas tran blocked MAX V(gate) FROM 520u TO 580u
.meas tran restarted MAX V(gate) FROM 640u TO 760u
""",base=lib('GenericFlybackPWM.lib'),qr=l6565_library(lib('GenericQR_L6565.lib'),settings))
        for key,voltage in [('low',252),('high',442)]:
            self.assertAlmostEqual(m[key]/11,cs_ceiling(settings,voltage),places=4)
        self.assertAlmostEqual(m['charge'],.4,delta=.01)
        self.assertAlmostEqual(m['discharge'],-.4,delta=.01)
        self.assertAlmostEqual(m['release_ma'],.15-.1/22,delta=.003)
        self.assertLess(m['blocked'],.1)
        self.assertGreater(m['restarted'],9.)


if __name__=='__main__': unittest.main(verbosity=2)
