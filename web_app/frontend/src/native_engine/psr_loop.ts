/** MP6005 PWM: periodic winding currents, output charge and the held auxiliary EMF. */
import { Circuit, integrals } from "./coupled";
import { windingHardware } from "./power";
import { type Spec, blockDrop, inputDrop } from "./spec";
import {
  type Matrix,
  add,
  scale,
  mm,
  mv,
  dot,
  transpose,
  inverse,
  outer,
  eye,
  zeros,
  maxabs,
  leastSquares,
  cabs,
} from "./math";
import {
  type System,
  systemGain,
  polynomialSystem,
  series,
  outputFilters,
  eigenvalues,
} from "./state_space";

const hstack = (a: Matrix, b: Matrix) => a.map((row, i) => row.concat(b[i]));
const col = (x: number[]) => x.map((v) => [v]);

const apertureFraction = 0.035; // Acquisition width used by the switching verification deck.

function samplingWindow(segments: ReturnType<Circuit["cycle"]>["segments"], duty: number,
                        period: number, blank: number, fraction: number) {
  const width = apertureFraction * period;
  const windows: {start: number; end: number}[] = [];
  for (const seg of segments) {
    if (seg.on || !seg.active.length || seg.active.includes(0)) continue;
    const start = Math.max(duty * period + blank, seg.t);
    const end = seg.t + seg.dt;
    if (end <= start) continue;
    const previous = windows.at(-1);
    if (previous && start <= previous.end + period * 1e-12) previous.end = end;
    else windows.push({start, end});
  }
  for (const {start, end} of windows.reverse()) {
    if (end - start <= width) continue;
    let sample = fraction ? fraction * period : start + 0.9 * (end - start);
    if (!fraction && sample - width < start) sample = (start + width + end) / 2;
    if (sample - width >= start && sample < end) return {sample, start, end};
  }
  throw Error("PSR 整个辅助采样窗须位于关断消隐后、副边仍导通且钳位换流已结束的区间；请核对实际保持时刻。");
}

export function sampledPsrPlant(p: Spec, op: Spec, psr: Spec) {
  const rails: Spec[] = op.outputs?.length ? op.outputs : [{ ...p, id: 1 }];
  const count = rails.length,
    period = op.Ts,
    fb = op.outputs?.length ? (p.feedback_output || 1) - 1 : 0;
  const hw = op.psr_windings || windingHardware(p, op);
  const turns: number[] = hw.windings.map((w: Spec) => w.Ns / hw.Np);
  const target = rails.map((r) => r.V_out),
    blocks = rails.map(blockDrop);
  const vbase = target.map((v, i) => v + blocks[i]);
  const loads = rails.map((r) => r.V_out ** 2 / r.P_out);
  const filter = outputFilters(rails, loads, vbase);
  const rd = filter.D.map((row, i) => row[i]);
  const copper = [
    hw.R_dc_p,
    ...hw.windings.map((w: Spec, i: number) => w.R_dc + rd[i]),
  ];
  const weights = [1, ...turns],
    k = Math.sqrt(p.K);
  const matrix = weights.map((a, i) =>
    weights.map((b, j) => p.L * a * b * (i === j ? 1 : k)),
  );
  const mutual = weights.map((a) => ((p.L * psr.Na) / hw.Np) * k * a);
  const clamp = (p.Kc * (vbase[fb] + rails[fb].Vf_diode)) / turns[fb];
  const circuit = new Circuit(
    matrix,
    copper,
    p.V_in - inputDrop(p),
    rails.map((r) => r.Vf_diode),
    p.Rds_on,
    p.Rs,
    clamp,
    period,
  );
  const fraction = p.psr_sample_fraction ?? 0;
  const children: Spec[] = op.output_ops || [op];
  const initial = children.map((r, i) => Math.max(r.I_L_min, 0) / turns[i]);
  const amps = target.map((v, i) => v / loads[i]);
  const scaleI = initial.map((v, i) => Math.max(v, 2 * amps[i], 0.01));
  const auxTarget = 2 / psr.beta + psr.Ireg * psr.RfbH;

  function cycle(start: number[], volts: number[], duty: number) {
    const { end, segments } = circuit.cycle(start, volts, duty);
    const on = segments.filter((s) => s.on && s.active.includes(0)).at(-1);
    const demag = segments.filter((s) => !s.on && s.active.some((j) => j > 0));
    const last = demag.at(-1);
    if (!on || !last) throw Error("PSR 周期没有有效的峰值电流或副边导通段");
    const window = samplingWindow(segments, duty, period, psr.sample_blank, fraction);
    const ts = window.sample;
    const seg = demag.find((s) => s.t <= ts && ts < s.t + s.dt);
    if (!seg || seg.active.includes(0))
      throw Error("PSR 采样落在钳位换流或副边截止区");
    const current: number[] = Array(count + 1).fill(0);
    const sample = seg.flow!.values(
      seg.initial,
      seg.voltage,
      ts - seg.t,
    ).current;
    seg.active.forEach((j, i) => {
      current[j] = sample[i];
    });
    const { resistance, applied } = circuit.parameters(
      seg.active,
      false,
      volts,
    );
    const aux = -dot(
      mutual,
      circuit.slope(seg.active, current, resistance, applied),
    );
    const peak = on.flow!.values(on.initial, on.voltage, on.dt).current[
      on.active.indexOf(0)
    ];
    const avg = integrals(segments, count + 1, false)
      .charge.slice(1)
      .map((v) => v / period);
    return { end, avg, peak, aux, ts, active: seg.active.join(","), window, demagEnd: last.t + last.dt };
  }
  function operating(z: number[]) {
    const start = scaleI.map((v, i) => v * z[i]);
    const terminal = vbase.map((v, i) => v * z[count + i]);
    const load = terminal.map((v, i) => (v - blocks[i]) / loads[i]);
    const volts = terminal.map((v, i) => v - rd[i] * load[i]);
    const duty = z[2 * count];
    return {
      start,
      terminal,
      load,
      volts,
      duty,
      work: cycle(start, volts, duty),
    };
  }
  function residual(z: number[]) {
    const { work, start, load } = operating(z);
    return [
      ...start.map((v, i) => (work.end[i + 1] - v) / scaleI[i]),
      ...work.avg.map((v, i) => (v - load[i]) / Math.max(amps[i], 0.001)),
      work.aux / auxTarget - 1,
    ];
  }
  const lower = [
    ...Array(count).fill(0),
    ...blocks.map((v, i) => Math.max(0.02, v / vbase[i])),
    0.005,
  ];
  const upper = [...Array(count).fill(40), ...Array(count).fill(6), 0.7];
  let point: ReturnType<typeof operating> | undefined;
  let failure = "PSR 绕组周期、电荷或辅助采样直流平衡未收敛";
  for (const factor of [1, 0.97, 0.85]) {
    const seed = [
      ...initial.map((v, i) => v / scaleI[i]),
      ...Array(count).fill(factor),
      op.D,
    ];
    try {
      const fit = leastSquares(residual, seed, lower, upper);
      if (maxabs(fit.residual) < 2e-5) {
        point = operating(fit.x);
        break;
      }
    } catch (e) {
      if (e instanceof Error) failure = e.message;
    }
  }
  if (!point) throw Error(failure);
  const { start, volts, duty, work, terminal } = point;
  if (Math.abs(work.end[0]) > 1e-5 * Math.max(work.peak, 0.01))
    throw Error("PSR 钳位电流未复位");
  if (duty >= 0.7 - 1e-6 || p.Rs * work.peak >= 0.16)
    throw Error("PSR 已触及占空比或典型峰值限流");
  if (p.Rs * work.peak < 0.036)
    throw Error("PSR 实际采样峰值低于典型 36 mV，需按轻载调制复核");
  const state = [...start, ...volts, duty],
    scales = [...scaleI, ...vbase, 1];
  function signals(x: number[]) {
    const d = x[2 * count],
      c = cycle(x.slice(0, count), x.slice(count, 2 * count), d);
    if (c.active !== work.active) throw Error("PSR 采样接近二极管换流边界");
    return [
      ...c.end.slice(1),
      ...c.avg,
      11 * p.Rs * (c.peak + (p.ma_slope || 0) * d * period),
      c.aux,
    ];
  }
  const base = signals(state);
  function derivatives(step: number) {
    return transpose(
      scales.map((v, i) => {
        const dx = step * v,
          plus = state.slice(),
          minus = state.slice();
        plus[i] += dx;
        minus[i] -= dx;
        const forward = i < count && state[i] < dx,
          hi = signals(plus),
          lo = forward ? base : signals(minus);
        return hi.map((v, j) => (v - lo[j]) / ((forward ? 1 : 2) * dx));
      }),
    );
  }
  const jac = derivatives(1e-5),
    coarse = derivatives(2e-5);
  const drift = Math.max(
    ...jac.map(
      (row, i) =>
        Math.hypot(...row.map((v, j) => (v - coarse[i][j]) * scales[j])) /
        Math.max(Math.hypot(...row.map((v, j) => v * scales[j])), 1e-7),
    ),
  );
  if (!Number.isFinite(drift) || drift > 0.03)
    throw Error("PSR 两档周期微扰导数不一致");
  const a = jac.slice(0, count).map((r) => r.slice(0, count)),
    b = jac.slice(0, count).map((r) => r.slice(count));
  const peak = jac[2 * count],
    pkSlope = peak.at(-1)!;
  if (!(pkSlope > 0)) throw Error("PSR 峰值比较器斜率非正");
  const inner = add(
    a,
    outer(
      b.map((r) => r.at(-1)!),
      peak.slice(0, count),
    ),
    -1 / pkSlope,
  );
  const radius = Math.max(...eigenvalues(inner).map(cabs));
  if (!(radius < 1)) throw Error("PSR 峰值电流内环不稳定，请复核斜坡补偿");
  const unit = eye(count),
    inv = inverse(add(unit, a));
  const ax = scale(mm(add(a, unit, -1), inv), 2 / period),
    bx = scale(mm(inv, b), 2 / period);
  const outputRows = jac.slice(count);
  const weighted = mm(
    outputRows.map((r) => r.slice(0, count)),
    inv,
  );
  const rows = scale(weighted, 2),
    direct = add(
      outputRows.map((r) => r.slice(count)),
      mm(weighted, b),
      -1,
    );
  const peakD = direct[count][count];
  if (!(peakD > 0)) throw Error("PSR 低频峰值比较器斜率非正");
  const du = 1 / peakD,
    withCaps = (a: Matrix) =>
      mm(
        a.map((r) => r.slice(0, count)),
        filter.C,
      );
  const dx = [...rows[count], ...withCaps([direct[count]])[0]].map(
    (v) => -v * du,
  );
  const coil = add(
    hstack(ax, withCaps(bx)),
    outer(
      bx.map((r) => r[count]),
      dx,
    ),
  );
  const injection = add(
    hstack(rows.slice(0, count), withCaps(direct.slice(0, count))),
    outer(
      direct.slice(0, count).map((r) => r[count]),
      dx,
    ),
  );
  const cap = add(
    hstack(zeros(filter.A.length, count), filter.A),
    mm(filter.B, injection),
  );
  const feed = direct.slice(0, count).map((r) => r[count] * du);
  const A = [...coil, ...cap],
    B = col([...bx.map((r) => r[count] * du), ...mv(filter.B, feed)]);
  const auxRow = direct.at(-1)!,
    auxX = [...rows.at(-1)!, ...withCaps([auxRow])[0]];
  const aux: System = {
    A,
    B,
    C: [auxX.map((v, i) => psr.beta * (v + auxRow[count] * dx[i]))],
    D: [[psr.beta * auxRow[count] * du]],
  };
  const gain = systemGain(
    series(aux, polynomialSystem([1, -period / 4], [1, period / 4])),
  );
  gain.ports = {
    A,
    B,
    C: add(hstack(zeros(count), filter.C), mm(filter.D, injection)),
    D: col(mv(filter.D, feed)),
  };
  const fractionHeld = work.ts / period;
  const pct = (v: number) => (v * 100).toFixed(1) + "%";
  const reviewReason = op.mode === "DCM" || work.demagEnd < period * (1 - 1e-8)
    ? "断续导通的裕度用于补偿初选。请从同工况稳态波形确认逐周期有效采样，并用 FRA 复核。" : "";
  return {
    gain,
    metadata: {
      kind: "mp6005-sampled-winding",
      experimental: true,
      feedback_output: fb + 1,
      outputs: rails.map((r, i) => ({
        id: i + 1,
        name: r.name || "OUT" + (i + 1),
        voltage: terminal[i] - blocks[i],
      })),
      reference_voltage: 2,
      duty,
      sample_fraction: work.ts / period,
      sampling_window: {mode: fraction ? "manual" : "auto", start_s: (fractionHeld - apertureFraction) * period,
        hold_s: work.ts, valid_from_s: work.window.start, valid_until_s: work.window.end,
        demag_end_s: work.demagEnd, period_s: period},
      margin_review_reason: reviewReason,
      derivative_error: drift,
      inner_spectral_radius: radius,
      esr_included: true,
      capacitor_banks: filter.banks,
      capacitor_states: filter.A.length,
      state_count: A.length,
      assumptions:
        `FB 取自辅助绕组，功率输出共用一个反馈环。有效退磁区间 ${pct(work.window.start/period)}～${pct(work.window.end/period)}，采样窗 ${pct(fractionHeld-apertureFraction)}～${pct(fractionHeld)}（占整个周期）。` +
        "固定 PWM，逐绕组换流、各路独立 C/ESR、物理 COMP。钳位、整流压降和 Rreg 补偿电流冻结在工作点，取样时刻为工程假设。" + reviewReason,
    },
  };
}
