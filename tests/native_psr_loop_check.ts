import assert from "node:assert/strict";
import example from "../examples/MP6005_PSR_FLYBACK.json";
import { calculate, design } from "../web_app/frontend/src/native_engine/engine";
import { loopResponse, plant, tune } from "../web_app/frontend/src/native_engine/loop";
import { reference } from "../web_app/frontend/src/native_engine/spec";
import { cabs } from "../web_app/frontend/src/native_engine/math";

const base = design(structuredClone(example));
assert.equal(base.loop_error, null);
assert.equal(base.loop!.model.kind, "mp6005-sampled-winding");
assert.equal(base.loop!.model.capacitor_states, 6);
assert.equal(base.loop!.model.state_count, 9);
assert.ok(Math.abs(base.loop!.fc - 1079.5225) < .5);
assert.ok(Math.abs(base.loop!.min_pm - 83.3857) < .05);
const output = loopResponse(base.p,base.op);
assert.ok(output.outputs.every((row: any) => row.load_db === null));
assert.notDeepEqual(output.outputs[0].reference_db, output.outputs[1].reference_db);
const tuned = tune(base.p,base.op,1000,60,"type2");
assert.ok(tuned.feasible);
assert.ok(Math.abs(tuned.achieved.fc-1000) < 1);
assert.ok(Math.abs(tuned.achieved.min_pm-60) < .2);
const mag = (factor: number) => {
  const p = {...structuredClone(base.p), psr_sample_fraction:.835};
  p.outputs[1].output_capacitors.forEach((cap: {C:number})=> {cap.C *= factor;});
  const res = design(p,false);
  return cabs(plant(res.p,res.op).gain(1000));
};
const delta = 20*Math.log10(mag(2)/mag(1));
assert.ok(Math.abs(delta - (-.962)) < .25);
assert.match(design({...base.p,psr_sample_fraction:.15}).loop_error!, /采样/);
const aperture=base.loop!.model.sampling_window;
assert.ok(aperture.start_s >= aperture.valid_from_s && aperture.hold_s < aperture.valid_until_s);
assert.ok(Math.abs((aperture.hold_s-aperture.start_s)/aperture.period_s-.035) < 1e-12);
assert.match(design({...base.p,psr_sample_fraction:.45}).loop_error!, /整个辅助采样窗/);
const lightSpec = {...structuredClone(example), V_in:40, V_in_min:40, V_in_max:40};
for (const rail of lightSpec.outputs) { rail.P_out *= .25; Object.assign(rail,{P_out_min:rail.P_out}); }
const light = design(lightSpec);
assert.equal(light.loop_error,null);
assert.ok(light.loop!.min_pm!>45);
assert.match(light.loop!.model.margin_review_reason,/断续导通/);
const {snapshot} = calculate(lightSpec);
for (const operating of snapshot.cases) {
  const pm = operating.checks.find((row: {id: string}) => row.id === "phase_margin");
  assert.equal(pm.state, "reference");
  assert.equal(pm.margin, null);
  assert.equal(operating.summary.loop.model.sampling_window.mode, "auto");
}
const single = design({...base.p,outputs:[],feedback_output:1});
assert.equal(single.loop_error,null);
assert.equal(single.loop!.model.outputs.length,1);
assert.equal(reference.bootstrap.parameters.find((r: any) => r.name === "psr_sample_fraction").display_factor, 100);
console.log("MP6005 PSR", base.loop!.fc, base.loop!.min_pm, "OUT2 change (dB)",delta);
