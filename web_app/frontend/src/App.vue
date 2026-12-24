<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch, provide } from "vue";
import Icon from "./Icon.vue";
import FieldInput from "./FieldInput.vue";
import OutputEditor from "./OutputEditor.vue";
import CurveImporter from "./CurveImporter.vue";
import ChartPanel from "./ChartPanel.vue";
import CoreEditor from "./CoreEditor.vue";
import MagneticReport from "./MagneticReport.vue";
import ResultTable from "./ResultTable.vue";
import CapacitorTable from "./CapacitorTable.vue";
import CapacitorBank from "./CapacitorBank.vue";
import CapacitorModels from "./CapacitorModels.vue";
import type { CapacitorModelEdit } from "./capacitor_inputs";
import DeviceCurveData from "./DeviceCurveData.vue";
import AdvancedTools from "./AdvancedTools.vue";
import WindingEditor from "./WindingEditor.vue";
import TransformerGeometry from "./TransformerGeometry.vue";
import CurvePlot from "./CurvePlot.vue";
import ComponentManager from "./ComponentManager.vue";
import ControllerLogic from "./ControllerLogic.vue";
import ParasiticEditor from "./ParasiticEditor.vue";
import InitialDesign from "./InitialDesign.vue";
import CotEngineering from "./CotEngineering.vue";
import { request, post, getBlob, download, setToken } from "./api";
import { FONT_SIZES, normalizeFontSize } from "./ui-font";
import type {
  Bootstrap,
  Spec,
  Preview,
  CurveTarget,
  Snapshot,
  Job,
  Parameter,
  Check,
  LoadStep,
} from "./types";
import { fmt, topologyNames } from "./types";

const integration = defineProps<{
  embedded?: boolean;
  initialSpec?: Spec;
  unitName?: string;
  portal?: HTMLElement;
  documentUrls?: Record<string, string>;
  onState?: (state: Spec) => void;
}>();
provide('power-modal-target', integration.portal || 'body');
provide('power-native', computed(() => !!meta.value?.native));
function notifyHost() {
  if (!meta.value || !integration.onState) return;
  integration.onState({spec: clone(spec.value), preview: preview.value && previewFingerprint === JSON.stringify(spec.value) ? clone(preview.value) : null,
    dirty: dirty.value, busy: busy.value, result: result.value ? clone(result.value) : null});
}
defineExpose({calculate, saveConfig, getSpec: () => clone(spec.value)});

const meta = ref<Bootstrap | null>(null),
  spec = ref<Spec>({}),
  preview = ref<Preview | null>(null);
const spiceFocus = ref('frequency_hz');
let geometrySource:{name:string;text:string}|null=null;
const spiceOptions = computed(()=>(meta.value?.spice_options || []).filter(item=>item.topologies.includes(spec.value.topology) &&
  !(Object.keys(spec.value.parasitic_config || {}).length && ['diode_cj_pf','qr_cds_pf'].includes(item.key))));
const spiceValues = computed(() => ({
  ...Object.fromEntries(spiceOptions.value.map(option => [option.key, option.default])),
  ...(spec.value.spice_config || {}),
}));
const result = ref<Snapshot | null>(null),
  job = ref<Job | null>(null),
  busy = ref(false),
  exporting = ref(""),
  dirty = ref(false);
const message = ref("正在连接本地服务…"),
  error = ref(""),
  previewError = ref(""),
  search = ref(""),
  page = ref("overview"),
  activeCase = ref("Vinmin");
const showSidebar = ref(false),
  curveTarget = ref<CurveTarget | null>(null),
  showJson = ref(false),
  jsonDraft = ref(""),
  jsonError = ref("");
const example = ref(""),
  projectTitle = ref("40W CCM 反激设计"),
  crossRegulation = ref(false);
const sizingOpen = ref(false);
const mosRealTime = ref(false),
  fontSize = ref(16),
  curveViewer = ref<CurveTarget | null>(null);
const reuseCurveTarget = ref("");
let importRevision = -1;
const windingPreview = ref<Spec | null>(null),
  windingBusy = ref(false),
  windingError = ref(""),
  windingImage = ref("");
const fileInput = ref<HTMLInputElement>(),
  helpDocuments = ref<HTMLDetailsElement>(),
  fileMenu = ref<HTMLDetailsElement>(),exampleMenu = ref<HTMLDetailsElement>(),automaticMenu = ref<HTMLDetailsElement>(),
  isolationDraft = ref<Spec | null>(null),
  revision = ref(0);
let timer: ReturnType<typeof setTimeout> | undefined,
  previewTimer: ReturnType<typeof setTimeout> | undefined,
  previewRevision = 0,
  previewFingerprint = '',
  disposed = false;
let pendingWindingConfig:Spec|null=null;
function closeProjectMenus(){for(const menu of [fileMenu.value,exampleMenu.value,automaticMenu.value])if(menu)menu.open=false;}
async function chooseExample(key:string){example.value=key;closeProjectMenus();await selectExample();}
watch([spec, preview, result, dirty, busy], notifyHost, {deep: true});
const allNav = [
  { id: "overview", name: "设计总览", icon: "grid" },
  { id: "topology", name: "拓扑", icon: "layers" },
  { id: "bom", name: "关键器件与降额", icon: "chip" },
  { id: "power", name: "功率级", icon: "wave" },
  { id: "devices", name: "器件", icon: "chip" },
  { id: "capacitors", name: "电容纹波", icon: "chart" },
  { id: "magnetics", name: "磁件", icon: "layers" },
  { id: "loop", name: "环路", icon: "wave" },
  { id: "efficiency", name: "效率与优化", icon: "chart" },
  { id: "clamp", name: "钳位与吸收", icon: "bolt" },
  { id: "compensation", name: "补偿参考电路", icon: "chip" },
  { id: "psr", name: "MP6005 核算", icon: "chip" },
  { id: "review", name: "工程评审与对比", icon: "shield" },
  { id: "reports", name: "报告与检查", icon: "file" },
];
const nav = computed(() =>
  allNav.filter((item) =>
    item.id === "clamp"
      ? ["FLYBACK", "QR-FLYBACK", "ACF-FORWARD"].includes(spec.value.topology)
      : item.id === "psr"
        ? spec.value.feedback_mode === "PSR-MP6005"
        : item.id === "compensation"
          ? spec.value.feedback_mode !== "PSR-MP6005" && !cotBuck.value
          : true,
  ),
);
const pageName = computed(
  () => nav.value.find((n) => n.id === page.value)?.name || "设计总览",
);
const selected = computed(
  () => result.value?.cases.find((c) => c.id === activeCase.value) || null,
);
const display = computed(
  () => result.value?.display.find((c) => c.id === activeCase.value) || null,
);
const modelUsage = computed<{heading: string; lines: [string, string][]} | null>(() =>
  dirty.value || busy.value || changingModel.value ? null : display.value?.model_usage ?? null,
);
const loadStep = computed<LoadStep | undefined>(() => display.value?.load_step);
const loadStepRows = computed(() => {
  const step = loadStep.value;
  return step?.available
    ? [{ direction: "10% → 90%", ...step.rise }, { direction: "90% → 10%", ...step.fall }]
    : [];
});
const summary = computed(() =>
  selected.value?.summary?.ok ? selected.value.summary : null,
);
const op = computed(() => summary.value?.operating_point || {});
const checks = computed<Check[]>(() => selected.value?.checks || []);
const phaseMarginCheck = computed(() => checks.value.find((row) => row.id === "phase_margin"));
const needsReview = computed(() =>
  checks.value.filter((c) => c.state === "review" || c.state === "undefined"),
);
const isolated = computed(() =>
  ["FLYBACK", "QR-FLYBACK", "ACF-FORWARD"].includes(spec.value.topology),
);
const resultIsolated = computed(() =>
  ["FLYBACK", "QR-FLYBACK", "ACF-FORWARD"].includes(
    result.value?.spec.topology,
  ),
);
const multi = computed(() => Boolean(spec.value.outputs?.length));
const cotBuck = computed(() => spec.value.topology === "BUCK" &&
  (spec.value.control_mode === "Constant On-Time" || Number(spec.value.buck_phases || 1) > 1));
const cotFraDefaults = computed(() => meta.value?.spice_presets.cot || {});
const cotFraOptions = computed(() => spiceOptions.value.filter(item => item.key in cotFraDefaults.value && item.key !== 'fra_enabled'));
const cotFraEnabled = computed(() => (spec.value.spice_config?.fra_enabled ?? cotFraDefaults.value.fra_enabled) === 1);
const inductorChoice = computed(() => !meta.value?.native && ['BUCK','BOOST','BUCK-BOOST'].includes(spec.value.topology));
const purchasedInductor = computed(() => inductorChoice.value && spec.value.inductor_design_enabled === false);
const magneticDesignFields = new Set(['Bmax','Bsat','J','Ku','rho','k_core','a_core','b_core','h_conv']);
const purchasedInductorFields = new Set(['inductor_dcr','inductor_rated_current','inductor_saturation_current','inductor_extra_loss','inductor_thermal_resistance']);
const feedback = computed(() => Number(spec.value.feedback_output) || 1);
const groups = computed(() => {
  const rows = meta.value?.parameters || [],
    order = [
      "spec",
      "stage",
      "device",
      "capacitors",
      "drive",
      "sense",
      "mag",
      "psr",
      "ctrl",
      "options",
    ];
  const excluded = new Set([
    'inductor_design_enabled',
    'buck_phases','cot_ton_s','cot_min_off_s','cot_kp_hz','cot_ki_hz_per_s',
    'input_capacitors','output_capacitors','Cin1','Rcin1','ESLin1','Cin2','Rcin2','ESLin2','cin2_enable',
    'C_out','Rc','ESL','C_out2','Rc2','ESL2','cout2_enable',
    "component_management",
    "spice_config",
    "parasitic_config",
    "V_in",
    "P_out_min",
    "Vgp_on",
    "Vgp_off",
    "Qgs",
    "gfs",
    "mos_curve_vds",
    "load_frac",
    "sweep_n",
    "sweep_min",
    "sweep_max",
    "target_eta",
    "fc_target",
    "pm_target",
    "feedback_output",
    "MLT",
  ]);
  if (multi.value)
    [
      "V_out",
      "P_out",
      "Ns",
      "d_wire_s",
      "n_strand_s",
      "parallel_wires_s",
      "C_out",
      "Rc",
      "ESL",
      "C_out2",
      "Rc2",
      "ESL2",
      "cout2_enable",
      "d_out_enable",
      "Vf_diode",
      "Qrr",
      "Vf_dout",
      "ripple_target",
    ].forEach((k) => excluded.add(k));
  return order
    .map((category) => ({
      category,
      title: meta.value?.sections[category] || "其它计算与评审参数",
      rows: rows.filter((row) => {
        if (cotBuck.value && ['Vm','Vf_diode','Qrr','Rds_aux','Qg_aux','Coss_aux',
          'KP','fz1','fz2','fp1','fp2'].includes(row.name)) return false;
        if (purchasedInductor.value && magneticDesignFields.has(row.name)) return false;
        if (!purchasedInductor.value && purchasedInductorFields.has(row.name)) return false;
        if (
          row.category !== category ||
          !["number", "boolean"].includes(row.type) ||
          row.deprecated ||
          excluded.has(row.name)
        )
          return false;
        if (
          row.topologies.length &&
          !row.topologies.includes(spec.value.topology)
        )
          return false;
        if (
          row.name.startsWith("psr_") &&
          spec.value.feedback_mode !== "PSR-MP6005"
        )
          return false;
        if (
          spec.value.feedback_mode === "PSR-MP6005" &&
          ["KP", "fz1", "fz2", "fp1", "fp2"].includes(row.name)
        )
          return false;
        if (
          ["A_sense", "ma_slope"].includes(row.name) &&
          spec.value.control_mode !== "Peak Current Mode"
        )
          return false;
        if (
          ["K", "Kc", "dC"].includes(row.name) &&
          !["FLYBACK", "QR-FLYBACK"].includes(spec.value.topology)
        )
          return false;
        if (
          row.name === "L" &&
          multi.value &&
          spec.value.topology === "ACF-FORWARD"
        )
          return false;
        if (row.enabled_by && !spec.value[row.enabled_by]) return false;
        if (row.name === "K" && spec.value.coupling_config?.enabled)
          return false;
        return (
          !search.value ||
          `${row.label} ${row.name} ${row.symbol}`
            .toLowerCase()
            .includes(search.value.toLowerCase())
        );
      }),
    }))
    .filter((group) => group.rows.length || group.category==='capacitors' || (group.category==='mag' && inductorChoice.value));
});
const metadataFields = computed(() =>
  Object.fromEntries((meta.value?.parameters || []).map((p) => [p.name, p])),
);
const chartJob = computed(() => job.value?.id || "");
const comparisonKeys = [
  ["占空比", "D", ""],
  ["原边/电感峰值", "I_L_pk", "A"],
  ["MOS 电压应力", "V_sw_max", "V"],
  ["整流反压（不含尖峰）", "V_d_max", "V"],
];
const statusLabel = computed(() =>
  busy.value
    ? "正在计算"
    : dirty.value
      ? "参数已更改"
      : result.value
        ? "快照已就绪"
        : "等待计算",
);
function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value));
}
function touch() {
  pendingWindingConfig=null;
  if (exportOperation.value) void post(`/operations/${exportOperation.value}/cancel`, {}).catch(() => {});
  if (windingImage.value) URL.revokeObjectURL(windingImage.value);
  windingImage.value = "";
  windingPreview.value = null;
  revision.value++;
  dirty.value = true;
  error.value = "";
  if (busy.value && job.value) {
    void post(`/jobs/${job.value.id}/cancel`, {}).catch(() => {});
    busy.value = false;
    clearTimeout(timer);
    message.value = "参数已更改，旧计算已取消；请重新计算。";
  } else message.value = "参数已更改，右侧结果需重新计算。";
  queuePreview();
}
function setValue(key: string, value: any) {
  spec.value[key] = value;
  touch();
}
function editCapacitorModel({ side, railIndex, rows }: CapacitorModelEdit) {
  if (railIndex === undefined) {
    setValue(`${side}_capacitors`, rows);
    return;
  }
  setValue("outputs", spec.value.outputs.map((rail: Spec, index: number) =>
    index === railIndex ? { ...rail, output_capacitors: rows } : rail));
}
function replaceSpec(value: Spec) {
  spec.value = value;
  touch();
}
function changeWindingSpec(value:Spec){
  if(exportOperation.value)void post(`/operations/${exportOperation.value}/cancel`,{}).catch(()=>{});
  replaceSpec(value);
  message.value=meta.value?.native ? '绕制配置已应用。此浏览器内核使用磁芯匝长估算。'
    : '绕制配置已应用。重新计算可更新平均匝长、铜阻和温升。';
}
function applyUpdates(updates: Spec) {
  replaceSpec({ ...clone(spec.value), ...clone(updates) });
  message.value = "参数已应用；请重新计算核对双输入端点及报告。";
}
function changeFont(value: number) {
  value=normalizeFontSize(value);
  fontSize.value = value;
  if (!integration.embedded) document.documentElement.style.setProperty("--ui-font", value + "px");
  try {
    localStorage.setItem("power-web-font-size", String(value));
  } catch {}
}
async function openManual() {
  if (helpDocuments.value) helpDocuments.value.open = false;
  if (meta.value?.native && integration.documentUrls?.manual) {
    const link = document.createElement('a'); link.href = integration.documentUrls.manual; link.download = '计算方法与公式说明.docx'; link.click(); return;
  }
  try {
    download(await getBlob("/manual"), "计算方法与公式说明.docx");
  } catch (e: any) {
    error.value = e.message;
  }
}
async function openPrinciples() {
  if (helpDocuments.value) helpDocuments.value.open = false;
  try { download(await getBlob('/principles'), '开关电源介绍与计算方法.docx'); }
  catch (e: any) { error.value = e.message; }
}
async function openTutorial() {
  if (helpDocuments.value) helpDocuments.value.open = false;
  if (meta.value?.native && integration.documentUrls?.tutorial) {
    const link = document.createElement('a'); link.href = integration.documentUrls.tutorial; link.download = '多路反激电源设计入门教程.docx'; link.click(); return;
  }
  try {
    download(await getBlob("/tutorial"), "多路反激电源设计入门教程.docx");
  } catch (e: any) {
    error.value = e.message;
  }
}
async function openSizingBasis() {
  if (helpDocuments.value) helpDocuments.value.open = false;
  const name = '自动计算参数依据.docx';
  try {
    if (meta.value?.native && integration.documentUrls?.sizingBasis) {
      const link = document.createElement('a');
      link.href = integration.documentUrls.sizingBasis; link.download = name; link.click();
    } else {
      download(await getBlob('/auto-design-basis'), name);
    }
  } catch (e: any) { error.value = e.message; }
}
async function adoptDraft(config: Spec) {
  await loadConfig(config, (config.topology==='FLYBACK' ? '反激' : config.topology==='BOOST' ? 'Boost' : 'Buck')+' 自动设计初版');
  example.value = '';
  dirty.value = true;
  sizingOpen.value = false;
  await calculate();
}
function densityHint(key: string) {
  const tr = display.value?.magnetics?.find(
    (d: Spec) => d.kind === "transformer",
  );
  let j: number | undefined;
  if (["d_wire_p", "n_strand_p", "parallel_wires_p"].includes(key)) j = tr?.J_actual_p;
  if (["d_wire_s", "n_strand_s", "parallel_wires_s"].includes(key)) j = tr?.J_actual_s;
  return j === undefined
    ? ""
    : (dirty.value ? "上次计算 " : "") + "J = " + fmt(j / 1e6, "A/mm²");
}
function storedCurve(target: CurveTarget | null) {
  if (!target) return {};
  return target.target === "Q1:transfer"
    ? spec.value.mos_miller_curve
    : target.target === "Q1:charge"
      ? spec.value.mos_charge_curve
      : spec.value.diode_curves?.[target.target] || {};
}
function sourceForTarget(target: string) {
  const p = spec.value;
  const vf = p.device_luts?.[target + ':vf'];
  if (!meta.value?.native && vf?.enabled) return vf.preset === 'curve' ? 'slice' : 'lut';
  const settings = p.device_curve_settings;
  if (settings?.mode) return settings.overrides?.[target] || settings.mode;
  if (target === 'Q1:transfer') {
    if (p.mos_miller_mode === 'curve') return 'curve';
    return p.mos_miller_mode === 'gfs' || ((!p.mos_miller_mode || p.mos_miller_mode === 'auto') && p.gfs > 0) ? 'legacy' : 'fixed';
  }
  if (target === 'Q1:charge') return p.mos_charge_mode === 'curve' ? 'curve' : 'fixed';
  return p.diode_curves?.[target] && Object.keys(p.diode_curves[target]).length ? 'curve' : 'fixed';
}
const curveTargets = computed(() => (preview.value?.targets ?? []).map((row) => {
  const curve = storedCurve(row);
  return { ...row, source: sourceForTarget(row.target),
    loaded: !!curve && Object.keys(curve).length > 0,
    filename: curve?.import_file?.filename || curve?.source?.filename || '' };
}));
const MOSCurveTargets = computed(() => curveTargets.value.filter(row => row.target.startsWith('Q1:')));
const mainRectifierCurves = computed(() => (multi.value && isolated.value ? [] :
  curveTargets.value.filter(row => ['D1', 'D2', 'D_O1', 'D_F1'].includes(row.target))));
const inputBlockingCurves = computed(() => curveTargets.value.filter(row => row.target === 'D_IN'));
const outputBlockingCurves = computed(() => (multi.value && isolated.value ? [] :
  curveTargets.value.filter(row => ['D_OUT', 'D_B1'].includes(row.target))));
function railCurves(index: number, blocking: boolean) {
  const refs = blocking ? ['D_B' + (index + 1)] : ['D_O' + (index + 1), 'D_F' + (index + 1)];
  return curveTargets.value.filter(row => refs.includes(row.target));
}
function explicitSources() {
  const settings = spec.value.device_curve_settings;
  if (settings?.mode) return clone(settings);
  // Freeze historical inferred models before binding an inactive curve.
  const targets = ['Q1:transfer', 'Q1:charge', 'D1', 'D2', 'D_IN', 'D_OUT',
    ...Array.from({length: 6}, (_, index) => ['O', 'F', 'B'].map(kind => `D_${kind}${index + 1}`)).flat()];
  const sources = targets.map(target => [target, sourceForTarget(target)] as const);
  const mode = sources.some(([, source]) => source === 'curve') ? 'curve' : 'fixed';
  return {mode, overrides: Object.fromEntries(sources.filter(([, source]) => source !== mode))};
}
function storeCurveData(target: string, data: Spec) {
  spec.value.device_curve_settings = explicitSources();
  if (target === 'Q1:transfer') spec.value.mos_miller_curve = data;
  else if (target === 'Q1:charge') spec.value.mos_charge_curve = data;
  else (spec.value.diode_curves ||= {})[target] = data;
  touch();
}
function openCurveImporter(target: CurveTarget) {
  importRevision = revision.value;
  curveTarget.value = target;
}
function closeCurveImporter() {
  importRevision = -1;
  curveTarget.value = null;
}
function applyCurveData(data: Spec) {
  const target = curveTarget.value?.target;
  if (target && importRevision === revision.value) storeCurveData(target, data);
  closeCurveImporter();
}
function previewCurve(target: CurveTarget) {
  curveViewer.value = target;
  reuseCurveTarget.value = '';
}
const viewingCurve = computed(() => {
  const data = storedCurve(curveViewer.value);
  return (
    data?.curves || [
      {
        name: data?.name || curveViewer.value?.ref,
        points: data?.points || [],
      },
    ]
  );
});
function reuseCurve() {
  if (!curveViewer.value || !reuseCurveTarget.value) return;
  storeCurveData(reuseCurveTarget.value, clone(storedCurve(curveViewer.value)));
  curveViewer.value = null;
  reuseCurveTarget.value = "";
}
async function evaluateWinding(config: Spec) {
  if (!job.value || !result.value || busy.value) return;
  if(windingBusy.value){pendingWindingConfig=clone(config);return;}
  const jobId = job.value.id;
  const generation = revision.value;
  const caseId = activeCase.value;
  const current = () =>
    !disposed &&
    job.value?.id === jobId &&
    revision.value === generation &&
    activeCase.value === caseId;
  windingBusy.value = true;
  windingError.value = "";
  try {
    const command = await post(`/jobs/${jobId}/action`, {
      action: "winding_preview",
      options: { case: caseId, config, ...(meta.value?.native?{}:{render_chart:false}) },
    });
    for (let i = 0; i < 200; i++) {
      const op = await request<any>(`/operations/${command.id}`);
      if (!current()) return;
      if (op.state === "succeeded") {
        windingPreview.value = op.result;
        if (op.result?.has_chart) {
          const blob = await getBlob(`/files/${command.id}`);
          if (!current()) return;
          if (windingImage.value) URL.revokeObjectURL(windingImage.value);
          windingImage.value = URL.createObjectURL(blob);
        }
        return;
      }
      if (["failed", "cancelled"].includes(op.state))
        throw Error(op.error?.message || "几何预览未完成");
      await new Promise((r) => setTimeout(r, 150));
    }
    throw Error("几何预览等待超时");
  } catch (e: any) {
    if (current()) windingError.value = e.message;
  } finally {
    windingBusy.value = false;
    const pending=pendingWindingConfig;pendingWindingConfig=null;
    if(pending&&!disposed)void evaluateWinding(pending);
  }
}
watch(nav, (items) => {
  if (!items.some((n) => n.id === page.value)) page.value = "overview";
});
watch(
  () => [chartJob.value, activeCase.value],
  () => {
    windingPreview.value = null;
    windingError.value = "";
    if (windingImage.value) URL.revokeObjectURL(windingImage.value);
    windingImage.value = "";
  },
);
function changeTopology(value: string) {
  if (isolated.value)
    isolationDraft.value = {
      outputs: clone(spec.value.outputs || []),
      feedback_output: spec.value.feedback_output,
      feedback_mode: spec.value.feedback_mode,
      coupling_config: clone(spec.value.coupling_config),
    };
  spec.value.topology = value;
  if (value !== "BUCK" && (spec.value.control_mode === "Constant On-Time" || Number(spec.value.buck_phases || 1) > 1)) {
    spec.value.buck_phases = 1;
    spec.value.control_mode = "Voltage Mode";
  }
  if (!["FLYBACK", "QR-FLYBACK", "ACF-FORWARD"].includes(value)) {
    spec.value.outputs = [];
    spec.value.feedback_mode = "SSR";
    spec.value.feedback_output = 1;
    spec.value.coupling_config = { enabled: false, k: [], dcr: [] };
  } else if (isolationDraft.value) {
    Object.assign(spec.value, clone(isolationDraft.value));
  }
  if (!["FLYBACK", "ACF-FORWARD"].includes(value) && !(value === 'QR-FLYBACK' && !meta.value?.native)) {
    spec.value.feedback_mode = "SSR";
    if (spec.value.coupling_config) spec.value.coupling_config.enabled = false;
  }
  touch();
}
function setBuckPhases(phases: number) {
  spec.value.buck_phases = phases;
  if (phases > 1) spec.value.control_mode = "Constant On-Time";
  touch();
}
function enableMulti(enabled: boolean) {
  if (!meta.value) return;
  if (enabled) {
    spec.value.outputs = [
      {
        ...clone(meta.value.output_template),
        output_capacitors: clone(spec.value.output_capacitors ?? null),
        name: "OUT1",
        P_out: spec.value.P_out,
        P_out_min: spec.value.P_out,
        V_out: spec.value.V_out,
        Ns: spec.value.Ns || 12,
      },
    ];
  } else {
    const rail = spec.value.outputs?.[feedback.value - 1];
    if (rail) {
      spec.value.V_out = rail.V_out;
      spec.value.P_out = spec.value.outputs.reduce(
        (sum: number, r: Spec) => sum + Number(r.P_out || 0),
        0,
      );
    }
    spec.value.outputs = [];
    spec.value.feedback_output = 1;
    if (spec.value.coupling_config) spec.value.coupling_config.enabled = false;
  }
  touch();
}
function setFeedbackMode(value: string) {
  spec.value.feedback_mode = value;
  if (value === "PSR-MP6005") {
    spec.value.control_mode = "Peak Current Mode";
    spec.value.A_sense = 11;
    spec.value.controller_type = "type2";
  }
  if (value === "PSR-MP6005" && spec.value.coupling_config)
    spec.value.coupling_config.enabled = false;
  touch();
}
const changingModel = ref(false);
async function selectModelPreset(mode: string) {
  if (changingModel.value || meta.value?.native) return;
  const start = revision.value;
  changingModel.value = true;
  try {
    const next = await post<Spec>('/config/models/' + mode, { spec: spec.value });
    if (start !== revision.value) return;
    spec.value = next;
    touch();
    await refreshPreview();
  } catch (e: any) {
    if (start === revision.value) error.value = e.message;
  } finally {
    changingModel.value = false;
  }
}
function setGlobalMode(value: string) {
  for (const [key, entry] of Object.entries<Spec>(spec.value.device_luts ?? {}))
    if (/^[QD]/.test(key)) entry.enabled = false;
  spec.value.device_curve_settings = {
    mode: value,
    overrides: clone(spec.value.device_curve_settings?.overrides || {}),
  };
  touch();
}
function setSource(target: string, value: string) {
  const settings = explicitSources();
  const vf = spec.value.device_luts?.[target + ':vf'];
  if (vf) vf.enabled = value === 'table';
  settings.overrides ||= {};
  if (value === "global" || value === "table") delete settings.overrides[target];
  else settings.overrides[target] = value;
  spec.value.device_curve_settings = settings;
  touch();
}
function removeCurveData(row: CurveTarget) {
  const target = row.target;
  if (sourceForTarget(target) === 'curve') return;
  if (target === "Q1:transfer") spec.value.mos_miller_curve = {};
  else if (target === "Q1:charge") spec.value.mos_charge_curve = {};
  else delete spec.value.diode_curves?.[target];
  touch();
}
function manualEvent(
  caseId: string,
  event: string,
  key: string,
  value: string,
) {
  const events = clone(spec.value.mos_manual_events || {});
  for (const c of ["min", "max"]) {
    events[c] ||= {};
    for (const e of ["on", "off"])
      events[c][e] ||= {
        Vgp: spec.value[e === "on" ? "Vgp_on" : "Vgp_off"],
        Qgs: spec.value.Qgs,
      };
  }
  events[caseId][event][key] =
    value === "" ? null : Number(value) * (key === "Qgs" ? 1e-9 : 1);
  spec.value.mos_manual_events = events;
  touch();
}
function eventValue(c: string, e: string, k: string) {
  return (
    spec.value.mos_manual_events?.[c]?.[e]?.[k] ??
    spec.value[k === "Qgs" ? "Qgs" : e === "on" ? "Vgp_on" : "Vgp_off"]
  );
}
function toggleCoupling(enabled: boolean) {
  const count = spec.value.outputs?.length || 1;
  const old = spec.value.coupling_config;
  spec.value.coupling_config =
    old?.k?.length === count + 1
      ? clone(old)
      : clone(meta.value?.coupling[String(count)] || {});
  spec.value.coupling_config.enabled = enabled;
  touch();
}
function changeK(i: number, j: number, value: string) {
  const k = spec.value.coupling_config.k;
  k[i][j] = k[j][i] = Number(value);
  touch();
}
function materialChanged(value: string) {
  spec.value.core_material = value;
  const preset = meta.value?.materials[value];
  if (preset && value !== "Custom") {
    spec.value.k_core = preset.k;
    spec.value.a_core = preset.a;
    spec.value.b_core = preset.b;
  }
  touch();
}
function windowValue(key: string) {
  return Number(spec.value.winding_config?.[key] || 0) * 1e3;
}
function windowChanged(key: string, value: string) {
  spec.value.winding_config ||= {};
  spec.value.winding_config[key] = Number(value) / 1e3;
  touch();
}
async function queuePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(refreshPreview, 300);
}
async function refreshPreview() {
  if (!meta.value) return;
  const current = ++previewRevision;
  const fingerprint = JSON.stringify(spec.value);
  try {
    const value = await post<Preview>("/preview", { spec: spec.value });
    if (current === previewRevision) {
      previewFingerprint = fingerprint;
      preview.value = value;
      previewError.value = "";
    }
  } catch (e: any) {
    if (current === previewRevision) previewError.value = e.message;
  }
}
async function loadConfig(raw: Spec, title?: string, source:typeof geometrySource=null) {
  const value = await post<Spec>("/config", { spec: raw });
  geometrySource=source;
  spec.value = value;
  result.value = null;
  touch();
  dirty.value = false;
  projectTitle.value = value.__web_project_title || title || "电源设计";
  message.value = "配置已载入，请检查参数后计算。";
  await refreshPreview();
}
async function selectExample() {
  if (!example.value) return;
  error.value = "";
  try {
    const name=example.value,title=meta.value?.examples[name] || '电源设计';
    if(meta.value?.native) await loadConfig(await request<Spec>('/examples/'+name),title);
    else {
      const [data, prepared] = await Promise.all([
        getBlob('/examples/'+encodeURIComponent(name)+'/source'),
        request<Spec>('/examples/'+encodeURIComponent(name)),
      ]);
      const text=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(await data.arrayBuffer());
      await loadConfig(prepared,title,{name,text});
    }
  } catch (e: any) {
    error.value = e.message;
  }
}
async function importConfig(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0];
  if (!file) return;
  try {
    if (file.size > 16 * 1024 * 1024) throw new Error("配置不可超过16 MiB");
    const sourceText=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(await file.arrayBuffer());
    const raw = JSON.parse(sourceText.replace(/^\uFEFF/,''));
    await loadConfig(
      raw.schema === "power-design.snapshot.v1" ? raw.spec : raw,
      file.name.replace(/\.json$/i, ""),
      raw.schema?null:{name:file.name,text:sourceText},
    );
    showSidebar.value = true;
  } catch (e: any) {
    error.value = "配置导入失败：" + e.message;
  } finally {
    (event.target as HTMLInputElement).value = "";
  }
}
function saveConfig() {
  download(
    new Blob(
      [
        JSON.stringify(
          {
            ...spec.value,
            input_voltage_case: activeCase.value === "Vinmax" ? "max" : "min",
            __web_project_title: projectTitle.value,
          },
          null,
          2,
        ),
      ],
      { type: "application/json" },
    ),
    projectTitle.value + ".json",
  );
}
async function calculate() {
  if (!meta.value || busy.value) return;
  error.value = "";
  const generation = ++revision.value;
  result.value = null;
  busy.value = true;
  dirty.value = false;
  page.value = page.value === "reports" ? "overview" : page.value;
  message.value = meta.value.native ? "已提交到浏览器后台线程…" : "已提交到独立计算进程…";
  try {
    const submitted = await post<Job>("/jobs", {
      spec: clone(spec.value),
      cross_regulation: crossRegulation.value,
    });
    if (generation !== revision.value) {
      void post(`/jobs/${submitted.id}/cancel`, {}).catch(() => {});
      return;
    }
    job.value = submitted;
    poll(generation);
  } catch (e: any) {
    if (generation === revision.value) {
      busy.value = false;
      error.value = e.message;
    }
  }
}
async function poll(generation: number) {
  if (disposed || !job.value || generation !== revision.value) return;
  try {
    const status = await request<Job>(`/jobs/${job.value.id}`);
    if (generation !== revision.value) return;
    job.value = status;
    message.value = status.message || status.error?.message || "计算中…";
    if (status.state === "succeeded") {
      const view = !meta.value?.native && spec.value.outputs?.length ? '?dashboard=true' : '';
      const snapshot = await request<Snapshot>(`/jobs/${status.id}/result${view}`);
      if (generation !== revision.value) return;
      result.value = snapshot;
      busy.value = false;
      dirty.value = false;
      message.value = snapshot.ok
        ? "双工况快照已就绪 · 工程检查结果请复核"
        : "部分工况未完成，请查看错误说明";
      return;
    }
    if (status.state === "failed" || status.state === "cancelled") {
      busy.value = false;
      error.value = status.error?.message || "计算已取消";
      return;
    }
    timer = setTimeout(() => poll(generation), 350);
  } catch (e: any) {
    if (generation === revision.value) {
      busy.value = false;
      error.value = e.message;
    }
  }
}
async function cancel() {
  if (!job.value) return;
  revision.value++;
  clearTimeout(timer);
  busy.value = false;
  try {
    await post(`/jobs/${job.value.id}/cancel`, {});
    message.value = "已请求取消；底层数值调用完成后生效。";
  } catch (e: any) {
    error.value = e.message;
  }
}
const exportOperation = ref("");
const exportProgress = ref("");
const exportElapsed = ref(0);
function spicePreset(name: "generic" | "mp6005" | "mp6005_acf" | "l6565" | "tps40200" | "ltc3864" | "lm5022", reset = false) {
  // Presets are flat numeric maps; spreading unwraps Vue's reactive proxy.
  const reference = meta.value?.spice_presets[name] || {};
  if (["tps40200", "ltc3864", "lm5022"].includes(name) && !reset) {
    const current = { ...meta.value?.spice_presets.generic, ...(spec.value.spice_config || {}) };
    for (const key of meta.value?.spice_niso_reference_keys || []) current[key] = reference[key];
    setValue("spice_config", current);
    message.value = "已填入控制器参考值；保留 DCR、软启动、补偿与测试设置，请重新计算。";
  } else setValue("spice_config", { ...reference });
}
async function cancelExport() {
  if (exportOperation.value) await post(`/operations/${exportOperation.value}/cancel`, {});
}
async function exportReport(format: string) {
  if (!job.value || dirty.value || busy.value) return;
  error.value = "";
  exporting.value = format;
  exportProgress.value = "正在排队…";
  const started = Date.now();
  exportElapsed.value = 0;
  const generation = revision.value;
  try {
    const operation = await post(`/jobs/${job.value.id}/export`, {
      format,
      mos_real_time: mosRealTime.value,
      ...(['docx', 'xlsx', 'html'].includes(format) ? { power_supply_name: String(projectTitle.value).slice(0, 150) } : {}),
      ...(format==='geometry' && geometrySource?{original_name:geometrySource.name,original_text:geometrySource.text}:{}),
    });
    exportOperation.value = operation.id;
    const cfg = spec.value.spice_config || {};
    let timeoutSeconds = 180;
    if (format === 'comparison') {
      const transient = cfg.simulation_timeout_s || 180;
      const fra = cfg.fra_timeout_s || 600;
      timeoutSeconds = cotBuck.value
        ? 120 + 2 * (transient + (cotFraEnabled.value ? fra : 0))
        : 120 + 2 * ((cfg.short_test ? 2 : 1) * transient + (cfg.fra_enabled === 0 ? 0 : 2 * fra) + (cfg.cross_enabled === 0 ? 0 : cfg.cross_timeout_s || 1200));
    }
    const deadline = Date.now() + timeoutSeconds * 1000;
    while (Date.now() < deadline) {
      const state = await request<any>(`/operations/${operation.id}`);
      exportProgress.value = state.message || "正在后台生成…";
      exportElapsed.value = Math.floor((Date.now() - started) / 1000);
      if (state.state === "succeeded") {
        if (generation !== revision.value)
          throw new Error("报告已生成，但参数已变化；请重新计算后导出当前设计");
        const name = state.result?.download_name || projectTitle.value + (format === 'geometry' ? '_变压器三维建模' : format === 'comparison' ? '_仿真与设计计算对比报告' : format === 'zip' ? '_LTspice闭环' : "_Vinmin-Vinmax");
        download(
          await getBlob(
            `/files/${operation.id}?filename=${encodeURIComponent(name)}`,
          ),
          name + "." + (format === 'comparison' || format === 'geometry' ? 'zip' : format),
        );
        message.value =
          format === 'comparison' ? '已生成实际仿真对比报告 ZIP，内含 Word、工程与日志；请先查看报告中的完成状态。' : format === 'zip' ? 'LTspice 工程已导出；解压后打开 Flyback.asc 查看功率级与控制器连接。' : "已导出 " + format.toUpperCase() + " · 来自当前双工况快照";
        if (format === 'comparison' && state.result?.comparison) {
          const summary = state.result.comparison;
          message.value = `瞬态完成 ${summary.successful}/${summary.total}；有效 FRA ${summary.fra_successful}/${summary.fra_total}。`;
          if (!summary.successful) error.value = "所有工况均未完成；下载的是诊断报告，尚无有效对比数据。请查看日志和失败原因。";
          else if (summary.incomplete) message.value += " 存在未完成项目，请查看报告状态。";
        }
        if(format==='geometry'){
          const g=state.result.geometry;
          message.value=`已导出 ${g.sections} 段、${g.bundles} 个线束截面。`+(g.ready.geometry_3d?'名义三维路径已就绪。':'待补尺寸或接线见包内 missing_fields。');
        }
        return;
      }
      if (state.state === "failed" || state.state === "cancelled")
        throw new Error(state.error?.message || "导出已取消");
      await new Promise((resolve) => setTimeout(resolve, 300));
    }
    await cancelExport();
    throw new Error("导出等待超时，已请求取消；请检查仿真设置后重试");
  } catch (e: any) {
    error.value = e.message;
  } finally {
    exporting.value = "";
    exportOperation.value = "";
    exportProgress.value = "";
  }
}
function editJson() {
  jsonDraft.value = JSON.stringify(spec.value, null, 2);
  jsonError.value = "";
  showJson.value = true;
}
async function applyJson() {
  try {
    const raw = JSON.parse(jsonDraft.value);
    spec.value = await post<Spec>("/config", { spec: raw });
    touch();
    showJson.value = false;
  } catch (e: any) {
    jsonError.value = e.message;
  }
}
function stateName(state: string) {
  return (
    (
      {
        pass: "通过",
        review: "需复核",
        undefined: "未计算",
        reference: "初选参考",
        na: "不适用",
        not_applicable: "不适用",
        info: "说明",
      } as Record<string, string>
    )[state] || state
  );
}
onMounted(async () => {
  try {
    const saved = Number(localStorage.getItem("power-web-font-size"));
    changeFont(normalizeFontSize(saved));
  } catch {}
  try {
    meta.value = await request<Bootstrap>("/bootstrap");
    setToken(meta.value!.token);
    if (integration.initialSpec) {
      await loadConfig(integration.initialSpec, integration.unitName);
    } else {
      spec.value = clone(meta.value!.spec);
      preview.value = meta.value!.preview;
    }
    if (integration.unitName) {
      projectTitle.value = integration.unitName;
      spec.value.__web_project_title = integration.unitName;
    }
    message.value = meta.value.native ? "浏览器本机计算已就绪 · 无需后台服务" : "本地服务已连接";
    await calculate();
  } catch (e: any) {
    error.value = e.message;
    message.value = "连接失败，请检查本地服务";
  }
});
onBeforeUnmount(() => {
  disposed = true;
  clearTimeout(timer);
  clearTimeout(previewTimer);
  if (windingImage.value) URL.revokeObjectURL(windingImage.value);
  if (busy.value && job.value) void post(`/jobs/${job.value.id}/cancel`, {}).catch(() => {});
  if (exportOperation.value) void post(`/operations/${exportOperation.value}/cancel`, {}).catch(() => {});
});
</script>

<template>
  <div class="application" :class="{ 'pcs-embedded': integration.embedded, 'large-ui':fontSize>20 }" :style="{ '--ui-font': fontSize + 'px', '--sidebar-width':Math.min(920,420+Math.max(0,fontSize-20)*22)+'px' }">
    <header class="topbar">
      <div class="brand">
        <span class="brand-mark"><Icon name="bolt" :size="24" /></span>
        <div>
          <strong>电源设计工作台</strong
          ><small>POWER DESIGN <span>/</span> LOCAL EDITION</small>
        </div>
      </div>
      <div class="topbar-center">
        <span class="local-dot" />本地运行 · 设计数据不上传
      </div>
      <div class="header-actions">
        <label class="font-control"
          >字号<select
            :value="fontSize"
            aria-label="界面字号"
            @change="
              changeFont(Number(($event.target as HTMLSelectElement).value))
            "
          >
            <option v-for="n in FONT_SIZES" :key="n" :value="n">{{n}}</option>
          </select></label
        >
        <details ref="helpDocuments" class="help-documents" @keydown.esc="helpDocuments && (helpDocuments.open = false)">
          <summary class="button" aria-label="计算说明与教程">
            <Icon name="book" /><span>Word 手册</span><Icon name="chevron" :size="14" />
          </summary>
          <div class="help-document-menu">
            <button type="button" aria-label="计算方法与公式说明" @click="openManual">
              <Icon name="file" /><span>计算方法与公式说明<small>公式定义与模型说明 · Word</small></span>
            </button>
            <button v-if="meta && !meta.native" type="button" @click="openPrinciples">
              <Icon name="book" /><span>开关电源介绍与计算方法<small>拓扑、时序和计算推导 · Word</small></span>
            </button>
            <button type="button" aria-label="多路反激电源设计入门教程" @click="openTutorial">
              <Icon name="book" /><span>多路反激电源设计入门教程<small>从原理到数值算例 · Word</small></span>
            </button>
            <button v-if="!meta?.native || integration.documentUrls?.sizingBasis" type="button" @click="openSizingBasis">
              <Icon name="file" /><span>自动计算参数依据<small>原厂资料、选值规则与角点算例 · Word</small></span>
            </button>
          </div>
        </details>
        <a v-if="integration.documentUrls?.help || (meta && !meta.native)"
           class="button help-center-link" :href="integration.documentUrls?.help || '/help/index.html'"
           target="_blank" rel="noopener">帮助中心</a>
        <button
          class="button mobile-parameters"
          @click="showSidebar = !showSidebar"
        >
          <Icon name="settings" />参数</button
        >
        <details ref="fileMenu" class="help-documents" @keydown.esc="closeProjectMenus">
          <summary class="button" aria-label="文件"><Icon name="folder" /><span>文件</span><Icon name="chevron" :size="14" /></summary>
          <div class="help-document-menu">
            <button type="button" aria-label="导入配置" @click="closeProjectMenus();fileInput?.click()"><Icon name="upload" /><span>导入配置</span></button>
            <button type="button" aria-label="保存工程" :disabled="!meta" @click="closeProjectMenus();saveConfig()"><Icon name="download" /><span>保存工程</span></button>
          </div>
        </details>
        <details ref="exampleMenu" class="help-documents" @keydown.esc="closeProjectMenus">
          <summary class="button" aria-label="示例"><Icon name="grid" /><span>示例</span><Icon name="chevron" :size="14" /></summary>
          <div class="help-document-menu"><button v-for="(label,key) in meta?.examples" type="button" :disabled="busy" @click="chooseExample(String(key))"><Icon name="file" /><span>{{ label }}</span></button></div>
        </details>
        <details v-if="meta && !meta.native" ref="automaticMenu" class="help-documents" @keydown.esc="closeProjectMenus">
          <summary class="button" aria-label="自动设计"><Icon name="chip" /><span>自动设计</span><Icon name="chevron" :size="14" /></summary>
          <div class="help-document-menu">
            <button type="button" :disabled="busy" @click="closeProjectMenus();sizingOpen=true"><Icon name="play" /><span>按规格生成初版<small>Buck / Boost / 反激</small></span></button>
            <button type="button" @click="closeProjectMenus();openSizingBasis()"><Icon name="book" /><span>自动计算参数依据</span></button>
          </div>
        </details>
        <button
          class="button primary"
          :aria-label="busy ? '计算中' : '重新计算'"
          :disabled="busy || !meta"
          @click="calculate"
        >
          <span v-if="busy" class="spinner" /><Icon
            v-else
            name="play"
            :size="16"
          /><span>{{ busy ? "计算中" : "重新计算" }}</span>
        </button>
      </div>
      <input
        ref="fileInput"
        type="file"
        accept=".json"
        class="visually-hidden"
        @change="importConfig"
      />
    </header>
    <div class="workspace">
      <aside class="sidebar" :class="{ visible: showSidebar }">
        <div class="sidebar-heading">
          <div>
            <Icon name="settings" :size="17" />
            <h2>设计输入</h2>
          </div>
          <button
            class="icon-button"
            title="查看全部 JSON 参数"
            @click="editJson"
          >
            <Icon name="code" :size="17" />
          </button>
          <button
            class="icon-button sidebar-close"
            aria-label="关闭参数面板"
            @click="showSidebar = false"
          >
            <Icon name="close" :size="20" />
          </button>
        </div>
        <template v-if="meta"
          ><div class="sidebar-intro">
            <p class="hint">文件、示例与自动设计已分列在顶部菜单。</p>
            <div class="search-field">
              <Icon name="search" :size="16" /><input
                v-model="search"
                placeholder="搜索参数 / 符号…"
                aria-label="搜索参数"
              />
            </div>
            <label class="font-control sidebar-font"
              >界面字号<select
                :value="fontSize"
                aria-label="参数区字号"
                @change="
                  changeFont(Number(($event.target as HTMLSelectElement).value))
                "
              >
                <option v-for="n in FONT_SIZES" :key="n" :value="n">{{n}}</option>
              </select></label
            >
          </div>
          <div class="parameter-scroll">
            <section class="setup-section">
              <span class="section-kicker">01 / DESIGN REQUIREMENTS</span
              ><label class="stacked-label"
                >电源拓扑<select
                  :value="spec.topology"
                  @change="
                    changeTopology(($event.target as HTMLSelectElement).value)
                  "
                >
                  <option v-for="topology in meta.topologies" :value="topology">
                    {{ topologyNames[topology] }} · {{ topology }}
                  </option>
                </select></label
              ><label class="stacked-label"
                >控制方式<select
                  v-model="spec.control_mode"
                  :disabled="spec.feedback_mode === 'PSR-MP6005' || (cotBuck && Number(spec.buck_phases) > 1)"
                  @change="touch"
                >
                  <option>Peak Current Mode</option>
                  <option>Voltage Mode</option>
                  <option v-if="spec.topology === 'BUCK' && !meta.native" value="Constant On-Time">恒定导通时间 · COT</option>
                </select></label
              >
              <div v-if="spec.topology === 'BUCK' && !meta.native" class="isolation-controls">
                <label class="field-row">Buck 相数<select :value="spec.buck_phases ?? 1"
                  @change="setBuckPhases(Number(($event.target as HTMLSelectElement).value))">
                  <option v-for="phase in 16" :key="phase" :value="phase">{{ phase }} 相</option>
                </select></label>
                <template v-if="cotBuck">
                  <label class="field-row">固定导通时间 / ns<input type="number" min="0" step="any"
                    :value="(spec.cot_ton_s ?? 0) * 1e9"
                    @change="setValue('cot_ton_s', Number(($event.target as HTMLInputElement).value) * 1e-9)" /></label>
                  <label class="field-row">最小关断时间 / ns<input type="number" min="0" step="any"
                    :value="(spec.cot_min_off_s ?? 0) * 1e9"
                    @change="setValue('cot_min_off_s', Number(($event.target as HTMLInputElement).value) * 1e-9)" /></label>
                  <label class="field-row">每相低侧 MOS 导通电阻 / mΩ<input type="number" min="0" step="any"
                    :value="spec.Rds_aux * 1e3"
                    @change="setValue('Rds_aux', Number(($event.target as HTMLInputElement).value) * 1e-3)" /></label>
                  <label class="field-row">每相低侧 MOS 栅电荷 / nC<input type="number" min="0" step="any"
                    :value="spec.Qg_aux * 1e9"
                    @change="setValue('Qg_aux', Number(($event.target as HTMLInputElement).value) * 1e-9)" /></label>
                  <label class="field-row">每相低侧 MOS Coss / pF<input type="number" min="0" step="any"
                    :value="spec.Coss_aux * 1e12"
                    @change="setValue('Coss_aux', Number(($event.target as HTMLInputElement).value) * 1e-12)" /></label>
                  <p class="hint">导通时间填 0 时按输入前馈与目标每相频率计算。每相参数相同，各相共用一个输出。</p>
                </template>
              </div>
              <div v-if="isolated" class="isolation-controls">
                <label class="checkbox-label"
                  ><input
                    type="checkbox"
                    :checked="multi"
                    @change="
                      enableMulti(($event.target as HTMLInputElement).checked)
                    "
                  />多绕组输出 <span class="muted">最多 6 路</span></label
                ><label class="field-row"
                  >反馈方式<select
                    :value="spec.feedback_mode"
                    @change="
                      setFeedbackMode(
                        ($event.target as HTMLSelectElement).value,
                      )
                    "
                  >
                    <option value="SSR">SSR 副边反馈</option>
                    <option
                      v-if="spec.topology === 'FLYBACK'"
                      value="PSR-MP6005"
                    >
                      MP6005 原边反馈
                    </option>
                  </select></label
                ><label v-if="multi" class="field-row"
                  >主反馈 / PSR 基准路<select
                    :value="feedback"
                    @change="
                      setValue(
                        'feedback_output',
                        Number(($event.target as HTMLSelectElement).value),
                      )
                    "
                  >
                    <option
                      v-for="(_, index) in spec.outputs"
                      :value="index + 1"
                    >
                      OUT{{ index + 1 }}
                    </option>
                  </select></label
                >
                <p class="hint">输出与负载功率在防反管后；反馈取样在防反管前，参考电压包含该路固定防反压降。非反馈路参考电压按匝比及整流／防反压降估算。</p>
              </div>
            </section>
            <details class="parameter-section curve-section" open>
              <summary>
                <Icon name="chart" :size="16" /><strong
                  >器件模型精度选择</strong
                ><Icon name="chevron" :size="14" />
              </summary>
              <div class="section-content">
                <template v-if="!meta?.native && preview?.example_models">
                  <div class="mode-switch preset-switch" role="group" aria-label="示例计算档位">
                    <button v-for="(label, key) in preview.example_models.choices" :key="key"
                            type="button" :disabled="changingModel"
                            :class="{active: preview.example_models.mode === key}"
                            :aria-pressed="preview.example_models.mode === key"
                            @click="selectModelPreset(String(key))">{{ label }}</button>
                  </div>
                </template>
                <div v-if="!meta?.native" class="model-usage" aria-live="polite">
                  <template v-if="modelUsage">
                    <strong>{{ modelUsage.heading }}</strong>
                    <dl>
                      <template v-for="[label, text] in modelUsage.lines" :key="label">
                        <dt>{{ label }}</dt><dd>{{ text }}</dd>
                      </template>
                    </dl>
                  </template>
                  <template v-else>
                    <strong>{{ changingModel ? '正在切换档位' : busy ? '正在计算' : display?.error && !dirty ? '当前工况未完成' : '待重新计算' }}</strong>
                    <p v-if="preview?.example_models && !changingModel" class="hint">已选{{ preview.example_models.choices[preview.example_models.mode] || '逐项配置' }}。{{ preview.example_models.note }}</p>
                  </template>
                </div>
                <CapacitorModels :spec="spec" :multi="multi && isolated" @change="editCapacitorModel" />
                <h5 class="subsection-heading">MOS 与二极管</h5>
                <div v-if="!preview?.example_models" class="mode-switch">
                  <button
                    :class="{
                      active:
                        (spec.device_curve_settings?.mode || 'fixed') ===
                        'fixed',
                    }"
                    @click="setGlobalMode('fixed')"
                  >
                    固定参数模型</button
                  ><button
                    :class="{
                      active: spec.device_curve_settings?.mode === 'curve',
                    }"
                    @click="setGlobalMode('curve')"
                  >
                    曲线模型
                  </button>
                </div>
                <p class="hint">{{ preview?.example_models ? '以下各项可单独调整。重新选档可恢复统一设置。' : '默认模型用于 MOS 和二极管，各项可单独选择。' }}</p>
                <div
                  v-for="target in curveTargets"
                  :key="target.target"
                  class="curve-row"
                >
                  <div class="curve-title">
                    <strong>{{ target.ref }}</strong
                    ><span>{{ target.role }}</span
                    ><span
                      class="curve-status"
                      :class="
                        target.source === 'curve'
                          ? target.loaded
                            ? 'enabled'
                            : 'missing'
                          : ''
                      "
                      >{{
                        target.source === "lut" ? "多维特性" : target.source === "slice" ? "单工况曲线" :
                        target.source === "curve"
                          ? target.loaded
                            ? "已启用"
                            : "待导入"
                          : target.source === "legacy"
                            ? "兼容跨导"
                            : "固定参数"
                      }}</span
                    >
                  </div>
                  <div class="curve-actions">
                    <select
                      :value="
                        ['lut','slice'].includes(target.source) ? 'table' : spec.device_curve_settings?.overrides?.[
                          target.target
                        ] || 'global'
                      "
                      :aria-label="
                        target.ref + ' ' + target.target + '模型'
                      "
                      @change="
                        setSource(
                          target.target,
                          ($event.target as HTMLSelectElement).value,
                        )
                      "
                    >
                      <option v-if="!meta?.native && spec.device_luts?.[target.target + ':vf']" value="table">已存导通特性</option>
                      <option value="global">跟随默认模型</option>
                      <option value="fixed">固定参数模型</option>
                      <option value="curve">曲线模型</option>
                      <option v-if="target.target === 'Q1:transfer' && target.source === 'legacy'" value="legacy">旧跨导模型</option>
                    </select>
                  </div>
                  <small v-if="target.source === 'curve' && !target.loaded">在对应器件参数中导入曲线。</small>
                </div>
              </div>
            </details>
            <details v-if="multi && isolated" class="parameter-section" open>
              <summary>
                <Icon name="layers" :size="16" /><strong>各路输出与绕组</strong
                ><Icon name="chevron" :size="14" />
              </summary>
              <div class="section-content">
                <OutputEditor
                  :spec="spec"
                  :meta="meta"
                  :preview="preview"
                  @change="replaceSpec"
                >
                  <template #rectifier-model-data="{ index }">
                    <DeviceCurveData v-for="target in railCurves(index, false)" :key="target.target" :target="target"
                      @import-curve="openCurveImporter" @preview="previewCurve" @remove="removeCurveData" />
                  </template>
                  <template #blocking-model-data="{ index }">
                    <DeviceCurveData v-for="target in railCurves(index, true)" :key="target.target" :target="target"
                      @import-curve="openCurveImporter" @preview="previewCurve" @remove="removeCurveData" />
                  </template>
                </OutputEditor>
              </div>
            </details>
            <details
              v-for="group in groups"
              :key="group.category"
              class="parameter-section"
              open
            >
              <summary>
                <span class="parameter-bullet" /><strong>{{
                  group.title.replace(/^[①②③④⑤⑥⑦⑧]\s*/, "")
                }}</strong
                ><span class="count">{{ group.category==='capacitors'?'可配置':group.rows.length }}</span
                ><Icon name="chevron" :size="14" />
              </summary>
              <div class="section-content">
                <template v-if="group.category==='mag' && inductorChoice">
                  <label class="field-row"><span>启用电感磁芯与绕组设计</span>
                    <input type="checkbox" :checked="spec.inductor_design_enabled !== false"
                      @change="setValue('inductor_design_enabled',($event.target as HTMLInputElement).checked)" /></label>
                  <p class="card-note">取消＝外购成品电感。L 仍在功率级填写；按 DCR 计算直流铜损，0 表示未提供。磁芯/交流附加损耗未填时不计，磁密、绕制与温升未评估。</p>
                </template>
                <template v-if="group.category==='capacitors'">
                  <CapacitorBank :spec="spec" side="input" @change="setValue('input_capacitors',$event)" />
                  <CapacitorBank v-if="!(multi && isolated)" :spec="spec" @change="setValue('output_capacitors',$event)" />
                </template>
                <template
                  v-for="(field, index) in group.rows"
                  :key="field.name"
                >
                  <div
                    v-if="
                      index === 0 ||
                      field.group !== group.rows[index - 1]?.group
                    "
                    class="subsection-heading"
                  >
                    {{ field.group }}
                  </div>
                  <FieldInput
                    :field="field"
                    :value="spec[field.name]"
                    :hint="densityHint(field.name)"
                    :disabled="
                      field.name === 'A_sense' &&
                      spec.feedback_mode === 'PSR-MP6005'
                    "
                    @change="setValue(field.name, $event)"
                  />
                </template>
                <template v-if="group.category === 'device'">
                  <details class="manual-events">
                    <summary>Q1 · 主开关曲线</summary>
                    <DeviceCurveData v-for="target in MOSCurveTargets" :key="target.target" :target="target"
                      @import-curve="openCurveImporter" @preview="previewCurve" @remove="removeCurveData" />
                    <FieldInput v-if="spec.mos_miller_curve?.kind === 'output_family'" :field="metadataFields.mos_curve_vds"
                      :value="spec.mos_curve_vds" @change="setValue('mos_curve_vds', $event)" />
                  </details>
                  <details v-if="mainRectifierCurves.length" class="manual-events">
                    <summary>整流与续流二极管曲线</summary>
                    <DeviceCurveData v-for="target in mainRectifierCurves" :key="target.target" :target="target"
                      @import-curve="openCurveImporter" @preview="previewCurve" @remove="removeCurveData" />
                  </details>
                  <details class="manual-events">
                    <summary>Q1 · 手动四事件平台与 Qgs</summary>
                    <p class="hint">
                      固定值模式下各事件分别输入。Qgs 为 0 V 至米勒平台的电荷。
                    </p>
                    <div class="event-header">
                      <span>工况 / 事件</span><span>Vgp / V</span
                      ><span>Qgs / nC</span>
                    </div>
                    <template v-for="c in ['min', 'max']"
                      ><div v-for="e in ['on', 'off']" class="event-input">
                        <label
                          >Vin{{ c }} · {{ e === "on" ? "开通" : "关断" }}</label
                        ><input
                          type="number"
                          step="any"
                          :aria-label="'Vin' + c + e + '米勒电压'"
                          :value="eventValue(c, e, 'Vgp')"
                          @input="
                            manualEvent(
                              c,
                              e,
                              'Vgp',
                              ($event.target as HTMLInputElement).value,
                            )
                          "
                        /><input
                          type="number"
                          step="any"
                          :aria-label="'Vin' + c + e + '平台电荷'"
                          :value="Number(eventValue(c, e, 'Qgs')) * 1e9"
                          @input="
                            manualEvent(
                              c,
                              e,
                              'Qgs',
                              ($event.target as HTMLInputElement).value,
                            )
                          "
                        /></div
                    ></template>
                  </details>
                </template>
                <template v-if="group.category === 'capacitors'">
                  <details v-if="inputBlockingCurves.length" class="manual-events">
                    <summary>输入防反二极管曲线</summary>
                    <DeviceCurveData v-for="target in inputBlockingCurves" :key="target.target" :target="target"
                      @import-curve="openCurveImporter" @preview="previewCurve" @remove="removeCurveData" />
                  </details>
                  <details v-if="outputBlockingCurves.length" class="manual-events">
                    <summary>输出防反二极管曲线</summary>
                    <DeviceCurveData v-for="target in outputBlockingCurves" :key="target.target" :target="target"
                      @import-curve="openCurveImporter" @preview="previewCurve" @remove="removeCurveData" />
                  </details>
                </template>
                <details v-if="group.category==='stage' && isolated" class="parameter-section">
                  <summary>寄生参数与吸收 · 快速 / 寄生瞬态</summary>
                  <ParasiticEditor :spec="spec" :schema="meta!.parasitics" @change="setValue('parasitic_config',$event)" />
                </details>
                <template v-if="group.category === 'mag'">
                  <CoreEditor v-if="!purchasedInductor" :spec="spec" :meta="meta" @change="replaceSpec" />
                  <CoreEditor
                    v-if="spec.topology === 'ACF-FORWARD' && !multi"
                    :spec="spec"
                    :meta="meta"
                    inductor
                    :material="false"
                    @change="replaceSpec"
                  />
                  <template v-if="isolated"
                    ><div class="subsection-heading">可绕制窗口</div>
                    <label class="field-row"
                      >净窗口宽度<span class="quantity"
                        ><input
                          type="number"
                          step="any"
                          :value="windowValue('window_width')"
                          @input="
                            windowChanged(
                              'window_width',
                              ($event.target as HTMLInputElement).value,
                            )
                          "
                        /><span class="unit">mm</span></span
                      ></label
                    ><label class="field-row"
                      >净窗口高度<span class="quantity"
                        ><input
                          type="number"
                          step="any"
                          :value="windowValue('window_height')"
                          @input="
                            windowChanged(
                              'window_height',
                              ($event.target as HTMLInputElement).value,
                            )
                          "
                        /><span class="unit">mm</span></span
                      ></label
                    >
                    <p class="hint">
                      完整疏/密绕、利兹线和交错层序请进入“磁件”页配置。DCR
                      由几何自动计算。
                    </p></template
                  ></template
                >
                <template v-if="group.category === 'ctrl' && !cotBuck"
                  ><label class="field-row"
                    >补偿器类型<select
                      v-model="spec.controller_type"
                      @change="touch"
                    >
                      <option value="auto">自动选择</option>
                      <option value="type2">Type II</option>
                      <option value="type3">Type III</option>
                    </select></label
                  >
                  <p class="hint">
                    自动整定在“环路”页，阻容计算与反推在“补偿参考电路”页；应用新参数后需重新计算。
                  </p>
                </template>
              </div>
            </details>
            <details
              v-if="(['FLYBACK','ACF-FORWARD'].includes(spec.topology) || (spec.topology === 'QR-FLYBACK' && !meta?.native)) && spec.feedback_mode === 'SSR'"
              class="parameter-section"
            >
              <summary>
                <Icon name="layers" :size="16" /><strong>绕组耦合矩阵</strong
                ><span class="tag amber">实验</span
                ><Icon name="chevron" :size="14" />
              </summary>
              <div class="section-content">
                <label class="checkbox-label"
                  ><input
                    type="checkbox"
                    :checked="spec.coupling_config?.enabled"
                    @change="
                      toggleCoupling(
                        ($event.target as HTMLInputElement).checked,
                      )
                    "
                  />启用两两 kij 物理周期计算</label
                >
                <p class="hint">
                  输入对称耦合系数，不是 RCD 的
                  K。QR 按退磁与离散谷底决定周期；正激另求钳位与各路电感。独立计算各路电荷平衡。改变路数会重置矩阵，请重新复核。
                </p>
                <div v-if="spec.coupling_config?.enabled" class="matrix-scroll">
                  <table class="matrix">
                    <thead>
                      <tr>
                        <th>kij</th>
                        <th v-for="(_, i) in spec.coupling_config.k">
                          {{ i === 0 ? "P" : "S" + i }}
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="(row, i) in spec.coupling_config.k">
                        <th>{{ i === 0 ? "P" : "S" + i }}</th>
                        <td v-for="(v, j) in row">
                          <span v-if="Number(j) <= Number(i)">{{
                            Number(i) === Number(j) ? "1" : Number(v).toFixed(3)
                          }}</span
                          ><input
                            v-else
                            type="number"
                            step=".001"
                            min="0"
                            max="1"
                            :value="v"
                            :aria-label="'耦合' + i + j"
                            @input="
                              changeK(
                                Number(i),
                                Number(j),
                                ($event.target as HTMLInputElement).value,
                              )
                            "
                          />
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>
            </details>
            <details class="parameter-section">
              <summary>
                <Icon name="shield" :size="16" /><strong
                  >评审、环路整定与计算选项</strong
                ><Icon name="chevron" :size="14" />
              </summary>
              <div class="section-content">
                <FieldInput
                  v-for="key in ['target_eta', 'fc_target', 'pm_target']"
                  :key="key"
                  :field="metadataFields[key]"
                  :value="spec[key]"
                  @change="setValue(key, $event)"
                /><label class="checkbox-label"
                  ><input
                    v-model="crossRegulation"
                    type="checkbox"
                    @change="touch"
                  />计算交叉调整率 <span class="tag amber">较慢</span></label
                >
                <p class="hint">
                  启用后按同一硬件扫描各路实际最小/最大功耗，并纳入报告。QR 矩阵角点支持本地 Python 计算；纯浏览器内核暂未接入。
                </p>
              </div>
            </details>
            <p v-if="previewError" class="sidebar-error">
              配置提示：{{ previewError }}
            </p>
            <button class="button full-width json-button" @click="editJson">
              <Icon name="code" :size="16" />查看 / 编辑完整参数 JSON
            </button>
          </div>
          <div class="sidebar-footer">
            <Icon name="shield" :size="14" />{{ meta?.native ? 'TypeScript 内核 · 浏览器本机计算' : 'Python 内核 · 与桌面版共用计算公式' }}
          </div></template
        >
      </aside>
      <main class="main-panel">
        <div class="project-heading">
          <div>
            <div class="breadcrumbs">
              WORKSPACE <span>/</span> 电源设计 <span>/</span>
              {{ spec.topology || "…" }}
            </div>
            <div class="project-title">
              <input v-model="projectTitle" aria-label="工程名称" /><span
                class="tag local"
                >本地工程</span
              >
            </div>
            <p>从电路需求到工程评审，让每一个设计结果都有据可查。</p>
          </div>
          <div class="case-selector">
            <button
              v-for="id in ['Vinmin', 'Vinmax']"
              :class="{ active: activeCase === id }"
              @click="activeCase = id"
            >
              <span>{{ id }}</span
              ><strong>{{
                fmt(
                  result?.cases.find((c) => c.id === id)?.V_in ??
                    spec[id === "Vinmin" ? "V_in_min" : "V_in_max"],
                  "V",
                )
              }}</strong>
            </button>
          </div>
        </div>
        <details v-if="meta?.native" class="notice" style="margin:12px 0">
          <summary>浏览器离线内核 · 已迁移功能与当前边界</summary>
          <p>已支持工作点、损耗、任意并联电容组、磁件、绕制评估、环路、自动整定与 Word / Excel 报告。固定频率反激支持多绕组耦合矩阵和轻重载角点。</p>
          <p>已接入正激耦合周期、MP6005 PSR、局部寄生、补偿电路、优化、固定硬件角点与闭环极点检查；模型边界与原计算器一致。浏览器不调用本机 LTspice。</p>
        </details>
        <nav class="module-tabs" aria-label="设计模块">
          <button
            v-for="(item, index) in nav"
            :key="item.id"
            :class="{ active: page === item.id }"
            @click="page = item.id"
          >
            <span class="tab-number">{{
              String(index + 1).padStart(2, "0")
            }}</span
            >{{ item.name }}
          </button>
        </nav>
        <div class="result-scroll">
          <div v-if="error" class="error-box global-error">
            <Icon name="alert" /><span>{{ error }}</span
            ><button
              class="icon-button"
              aria-label="关闭提示"
              @click="error = ''"
            >
              <Icon name="close" :size="16" />
            </button>
          </div>
          <div v-if="dirty && result" class="notice stale-notice">
            <Icon
              name="info"
            />当前显示上次快照。参数已更改，请重新计算；旧结果不能用于导出当前设计。
          </div>
          <div v-if="busy" class="calculation-banner">
            <span class="spinner" />
            <div>
              <strong>{{ message }}</strong>
              <p>
                {{ meta?.native ? '使用浏览器 Web Worker 求解，保持页面可操作；请勿把计算完成视为全部检查通过。' : '独立进程计算，不会在浏览器主线程执行求解；请勿把计算完成视为全部检查通过。' }}
              </p>
            </div>
            <button class="button" @click="cancel">取消计算</button>
          </div>
          <ComponentManager v-if="page === 'bom'" :value="spec.component_management"
            :rows="preview?.component_rows" :rules="preview?.component_rules" :types="preview?.capacitor_types"
            :note="preview?.component_note" :evaluation="dirty ? undefined : display?.component_management"
            @change="value => setValue('component_management', value)" />
          <template v-if="result && page !== 'bom'"
            ><div v-if="!result.ok" class="notice">
              <Icon
                name="alert"
              />部分输入端点计算不完整。失败工况不会用另一个工况替代。
            </div>
            <div v-if="selected?.error" class="error-box">
              {{ activeCase }}：{{ selected.error }}
            </div>
            <template v-if="summary"
              ><section class="metric-grid">
                <article class="metric-card">
                  <span>额定输出功率<Icon name="bolt" :size="17" /></span
                  ><strong
                    >{{
                      fmt(
                        result.spec.outputs?.length
                          ? result.spec.outputs.reduce(
                              (sum: number, r: Spec) => sum + Number(r.P_out),
                              0,
                            )
                          : result.spec.P_out,
                      )
                    }}<small>W</small></strong
                  >
                  <p>
                    {{ display?.outputs?.length || 1 }} 路输出 ·
                    {{ summary.operating_point.mode }}
                  </p>
                </article>
                <article class="metric-card">
                  <span>模型计算效率<Icon name="chart" :size="17" /></span
                  ><strong
                    >{{ fmt(summary.losses.eta * 100) }}<small>%</small></strong
                  >
                  <p>
                    预设 {{ fmt(summary.losses.eta_guess * 100, "%") }} ·
                    非实测结果
                  </p>
                </article>
                <article class="metric-card">
                  <span>主 MOS 电压应力<Icon name="chip" :size="17" /></span
                  ><strong>{{ fmt(op.V_sw_max) }}<small>V</small></strong>
                  <p>Q1 · 按当前钳位 / 应力模型估算</p>
                </article>
                <article class="metric-card">
                  <span>环路最小相位裕度<Icon name="wave" :size="17" /></span>
                  <strong>{{ fmt(summary.loop?.min_pm, "", 6) }}<small>°</small></strong>
                  <p>
                    {{
                      phaseMarginCheck
                        ? `验收 ${phaseMarginCheck.comparison} ${fmt(phaseMarginCheck.limit, "°")} · ${stateName(phaseMarginCheck.state)}`
                        : "当前工况无有效相位裕度"
                    }}
                  </p>
                </article>
              </section>
              <section v-if="page === 'overview'" class="overview-grid">
                <div class="overview-main">
                  <ChartPanel
                    :job="chartJob"
                    :case-id="activeCase"
                    kind="topology"
                    title="电路拓扑与器件位号"
                    note="工程参考示意，非可直接布板的 CAD 原理图。"
                  />
                  <section class="card">
                    <div class="card-heading">
                      <h3>输入端点对照</h3>
                      <span class="tag">同一套硬件</span>
                    </div>
                    <div class="table-wrap">
                      <table class="data-table">
                        <thead>
                          <tr>
                            <th>核心指标</th>
                            <th>Vinmin</th>
                            <th>Vinmax</th>
                          </tr>
                        </thead>
                        <tbody>
                          <tr>
                            <td>输入电压</td>
                            <td v-for="c in result.cases">
                              {{ fmt(c.V_in, "V") }}
                            </td>
                          </tr>
                          <tr v-for="row in comparisonKeys">
                            <td>{{ row[0] }}</td>
                            <td v-for="c in result.cases">
                              {{
                                fmt(c.summary.operating_point?.[row[1]], row[2])
                              }}
                            </td>
                          </tr>
                          <tr>
                            <td>模型效率</td>
                            <td v-for="c in result.cases">
                              {{ fmt(c.summary.losses?.eta * 100, "%") }}
                            </td>
                          </tr>
                          <tr>
                            <td>低频输出纹波</td>
                            <td v-for="c in result.cases">
                              {{
                                fmt(
                                  c.summary.operating_point?.ripple_pp * 1000,
                                  "mV",
                                )
                              }}
                            </td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                  </section>
                </div>
                <div class="overview-aside">
                  <section class="card review-card">
                    <div class="card-heading">
                      <h3>设计检查</h3>
                      <span class="tag amber" v-if="needsReview.length"
                        >{{ needsReview.length }} 项需复核</span
                      ><span v-else class="tag green">已通过</span>
                    </div>
                    <div class="review-score">
                      <span class="review-circle"
                        ><Icon
                          :name="needsReview.length ? 'shield' : 'check'"
                          :size="32"
                      /></span>
                      <div>
                        <strong
                          >{{ checks.filter((c) => c.state === "pass").length
                          }}<small> / {{ checks.filter((c) => ['pass', 'review', 'undefined'].includes(c.state)).length }}</small></strong
                        >
                        <p>检查项通过</p>
                      </div>
                    </div>
                    <div class="check-list">
                      <div v-for="c in checks.slice(0, 7)" :key="c.id">
                        <span class="check-state" :class="c.state"
                          ><Icon
                            :name="c.state === 'pass' ? 'check' : 'info'"
                            :size="13" /></span
                        ><span>{{ c.name }}</span
                        ><small :class="c.state">{{
                          stateName(c.state)
                        }}</small>
                      </div>
                    </div>
                    <button
                      class="text-button review-more"
                      @click="page = 'reports'"
                    >
                      查看全部检查与模型限制 →
                    </button>
                  </section>
                  <section class="card output-summary">
                    <div class="card-heading">
                      <h3>端口输出概况（防反后）</h3>
                      <span>{{ summary.feedback.mode }}</span>
                    </div>
                    <div
                      v-for="rail in display?.outputs?.length
                        ? display.outputs
                        : [
                            {
                              id: 1,
                              name: '主输出',
                              V_out: result.spec.V_out,
                              P_out: result.spec.P_out,
                              mode: op.mode,
                            },
                          ]"
                      class="output-summary-row"
                    >
                      <span
                        ><strong>OUT{{ rail.id }}</strong
                        ><small>{{ rail.name }}</small></span
                      ><span
                        ><strong>{{ fmt(rail.V_out, "V") }}</strong
                        ><small
                          >{{ fmt(rail.P_out, "W") }} · {{ rail.mode }} · 电容端 {{ fmt(rail.V_out_cap ?? op.V_out_cap, "V") }}</small
                        ></span
                      ><span
                        v-if="rail.id === feedback"
                        class="feedback-dot"
                        title="主反馈路"
                      />
                    </div>
                  </section>
                  <section class="card export-shortcut">
                    <div class="export-symbol">
                      <Icon name="file" :size="25" />
                    </div>
                    <h3>把设计变成工程报告</h3>
                    <p>
                      Vinmin 与 Vinmax 左右对照，每个模块独立
                      Sheet，参数、图表和检查一起交付。
                    </p>
                    <button
                      class="button primary full-width"
                      :disabled="dirty || !!exporting"
                      @click="exportReport('xlsx')"
                    >
                      <Icon name="download" :size="16" />{{
                        exporting === "xlsx"
                          ? "正在生成 Excel…"
                          : "导出 Excel 报告"
                      }}</button
                    ><button class="text-button" @click="page = 'reports'">
                      Word 与数据快照 →
                    </button>
                  </section>
                </div>
              </section>
              <template v-if="page === 'topology'"
                ><ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="topology"
                  title="当前拓扑示意与位号"
                />
                <section class="card">
                  <div class="card-heading"><h3>器件位号与参数映射</h3><button class="button" @click="page = 'bom'">关键器件 BOM 与降额管理</button></div>
                  <div class="table-wrap">
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>位号</th>
                          <th>用途</th>
                          <th>当前参数</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="row in display?.components">
                          <td>
                            <strong>{{ row.ref }}</strong>
                          </td>
                          <td>{{ row.role }}</td>
                          <td class="mono small-text">{{ row.values }}</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </section></template
              >
              <template v-if="page === 'power'"
                ><section v-if="summary?.cot" class="card">
                  <h3>同步 COT · {{ summary.cot.phases }} 相</h3>
                  <p>每相 {{ fmt(op.f_sw, 'Hz') }} · 导通 {{ fmt(summary.cot.ton_s, 's') }} · 关断
                    {{ fmt(summary.cot.toff_s, 's') }} · 合成电流峰峰值 {{ fmt(summary.cot.total_output_current_ripple_A, 'A') }}</p>
                  <p class="hint">{{ summary.cot.scope }}</p>
                </section><section class="card page-toolbar">
                  <label class="checkbox-label"
                    ><input v-model="mosRealTime" type="checkbox" />MOS
                    开通/关断使用真实时间轴（同时用于报告）</label
                  >
                  <p class="hint">
                    取消勾选按 t1–t8
                    分段展开，便于查看纳秒级过程；不会改变损耗计算。
                  </p>
                </section>
                <ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="power"
                  title="功率级关键波形" /><ChartPanel
                  v-if="display?.parasitics?.edges?.length"
                  :job="chartJob" :case-id="activeCase" kind="parasitics"
                  title="寄生换流 · 独立局部 RLC 估算" :note="display?.parasitics?.scope" /><ChartPanel
                  v-for="rail in display?.outputs"
                  :key="rail.id"
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="outputs"
                  :output="rail.id"
                  :title="
                    'OUT' + rail.id + ' · ' + rail.name + ' 支路波形'
                  " /><ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  :kind="mosRealTime ? 'switching_real' : 'switching'"
                  title="MOS 开通 / 关断过程 · t1—t8"
                  note="分段重建示意，与损耗模型使用同一组平台和电荷，不是寄生瞬态仿真。" /><ResultTable
                  :data="display?.operating_point"
                  :keys="[
                    'mode',
                    'V_in',
                    'V_out',
                    'P_out',
                    'I_out',
                    'I_in_est',
                    'eta_guess',
                    'D',
                    'Dp',
                    'f_sw',
                    'f_sw_max',
                    'Ts',
                    'V_r',
                    'V_sw_max',
                    'V_d_max',
                  ]"
                  title="功率级工作点与设计依据"
              /></template>
              <template v-if="page === 'devices'"
                ><div class="two-column">
                  <ResultTable
                    :data="display?.stress?.switch"
                    title="Q1 · MOS 电压 / 电流应力"
                  /><ResultTable
                    :data="summary?.cot ? display?.stress?.auxiliary : display?.stress?.diode"
                    :title="summary?.cot ? 'Q2 · 每相低侧 MOS 应力' : 'D1 · 整流器件应力（未计尖峰）'"
                  />
                </div>
                <div v-if="display?.stress?.auxiliary" class="two-column">
                  <ResultTable
                    :data="display.stress.auxiliary"
                    title="Q2 · 辅助 MOS 应力"
                  /><ResultTable
                    :data="display.stress.freewheel"
                    title="续流二极管应力"
                  />
                </div>
                <ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="device_losses"
                  title="MOS / 整流器件损耗分解"
                />
                <div class="two-column">
                  <ResultTable
                    :data="display?.semiconductors?.diode"
                    title="整流损耗与曲线来源"
                  /><ResultTable
                    :data="display?.switch_loss?.gate"
                    title="当前输入工况 · 米勒平台与电荷依据"
                  />
                </div>
                <ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="losses"
                  title="当前工况损耗分配"
                />
                <div class="two-column">
                  <section class="card">
                    <div class="card-heading"><h3>Q1 · 开关损耗与时间</h3></div>
                    <table class="data-table">
                      <tbody>
                        <tr
                          v-for="(label, key) in {
                            P_cond: '导通损耗',
                            P_sw_on: '开通损耗',
                            P_sw_off: '关断损耗',
                            P_coss: 'Coss 损耗',
                            P_gate: '驱动损耗',
                            P_total: 'MOS 总损耗',
                          }"
                        >
                          <td>{{ label }}</td>
                          <td>{{ fmt(display?.switch_loss?.[key], "W") }}</td>
                        </tr>
                        <tr v-for="t in ['t1', 't2', 't3', 't6', 't7', 't8']">
                          <td>{{ t }}</td>
                          <td>
                            {{ fmt(display?.switch_loss?.[t] * 1e9, "ns") }}
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </section>
                  <section class="card">
                    <div class="card-heading">
                      <h3>平台与电荷 · 当前输入工况</h3>
                    </div>
                    <table class="data-table">
                      <tbody>
                        <tr
                          v-for="(label, key) in {
                            Vgp_on: '开通米勒平台 / V',
                            Vgp_off: '关断米勒平台 / V',
                            Qgs_on: '开通 Qgs / C',
                            Qgs_off: '关断 Qgs / C',
                            Qgd_on: '开通 Qgd / C',
                            Qgd_off: '关断 Qgd / C',
                          }"
                        >
                          <td>{{ label }}</td>
                          <td class="mono">
                            {{
                              key.startsWith("Q")
                                ? fmt(
                                    display?.switch_loss?.gate?.[key] * 1e9,
                                    "nC",
                                  )
                                : fmt(display?.switch_loss?.gate?.[key], "V")
                            }}
                          </td>
                        </tr>
                      </tbody>
                    </table>
                    <p class="card-note">
                      转移特性是动态米勒平台的近似；实际开关过程需结合器件及样机验证。
                    </p>
                  </section>
                </div>
                <ChartPanel
                  v-for="rail in display?.outputs"
                  :key="rail.id"
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="output_losses"
                  :output="rail.id"
                  :title="'OUT' + rail.id + ' · 器件损耗'"
                />
                <section v-for="rail in display?.outputs" class="card">
                  <div class="card-heading">
                    <h3>OUT{{ rail.id }} · {{ rail.name }} · 整流与防反明细</h3>
                  </div>
                  <div class="two-column">
                    <ResultTable
                      :data="rail.stress?.diode"
                      title="整流管应力"
                    /><ResultTable
                      :data="rail.semiconductors?.diode"
                      title="整流管损耗"
                    /><ResultTable
                      v-if="rail.semiconductors?.freewheel"
                      :data="rail.semiconductors.freewheel"
                      title="续流损耗"
                    /><ResultTable
                      v-if="rail.semiconductors?.blocking"
                      :data="rail.semiconductors.blocking"
                      title="输出防反损耗"
                    />
                  </div>
                </section>
                <div class="notice">
                  <Icon
                    name="alert"
                  />整流二极管反压未考虑尖峰；具体应力需实测，选型应预留余量。
                </div></template
              >
              <template v-if="page === 'capacitors'"
                ><CapacitorTable
                  :bank="display?.capacitors?.input"
                  title="共享输入电容 · 参数与交流 RMS"
                  prefix="C_IN"
                />
                <CapacitorTable
                  v-if="!display?.outputs?.length"
                  :bank="display?.capacitors?.output"
                  :voltage-ripple="display?.capacitor_voltage_ripple"
                  title="输出电容 · 参数与交流 RMS"
                  prefix="C_O"
                />
                <ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  :kind="display?.outputs?.length ? 'input_caps' : 'capacitors'"
                  :title="
                    display?.outputs?.length
                      ? '共享输入电容 RMS 与频带（仅计一次）'
                      : '输入 / 输出电容 RMS'
                  "
                /><ChartPanel
                  v-for="rail in display?.outputs"
                  :key="rail.id"
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="output_caps"
                  :output="rail.id"
                  :title="'OUT' + rail.id + ' · 纹波、RMS 与频带分量'"
                />
                <CapacitorTable
                  v-for="rail in display?.outputs"
                  :key="'cap-table-' + rail.id"
                  :bank="rail.capacitors?.output"
                  :voltage-ripple="rail.capacitor_voltage_ripple"
                  :title="'OUT' + rail.id + ' · 输出电容参数与交流 RMS'"
                  :prefix="'C_O' + rail.id + '-'"
                />
                <p class="page-note">
                  每路电容的电流与损耗取自对应输出波形。主输入电容只计一次。
                </p></template
              >
              <template v-if="page === 'magnetics'"
                ><ChartPanel
                  v-if="!display?.magnetics?.some((d: Spec)=>d.design_enabled === false)"
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="magnetic_flux"
                  title="磁通密度与饱和界限" /><ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="magnetics"
                  title="磁件损耗与估算温升" />
                <MagneticReport v-if="display?.magnetic_report" :report="display.magnetic_report" />
                <template v-else>
                <section v-for="device in display?.magnetics" class="card">
                  <div class="card-heading">
                    <h3>
                      {{
                        device.kind === "transformer"
                          ? "T1 · 变压器"
                          : "L1 · 电感"
                      }}
                      <span class="muted">{{
                        device.core_label || device.core
                      }}</span>
                    </h3>
                  </div>
                  <div class="magnetic-facts">
                    <div
                      v-for="(label, key) in device.design_enabled === false ? {
                        L: '电感量 / H', R_dc: '成品 DCR / Ω', I_rms: '实际 RMS 电流 / A', I_pk: '实际峰值电流 / A',
                        inductor_rated_current: '厂家 RMS 额定值 / A（0=未提供）', inductor_saturation_current: '厂家 Isat / A（0=未提供）',
                        P_cu: '直流铜损 / W', P_extra: '用户附加损耗 / W'
                      } : {
                        B_pk: '峰值磁密 / T',
                        dB: '磁通摆幅 / T',
                        Np: '原边匝数',
                        Ns: '副边匝数',
                        dT: '温升 / K',
                        P_core: '磁芯损耗 / W',
                        P_cu: '铜损 / W',
                      }"
                    >
                      <span>{{ label }}</span
                      ><strong>{{ fmt(device[key]) }}</strong>
                    </div>
                  </div>
                  <p v-if="device.MLT != null" class="card-note">
                    平均匝长 {{ fmt(device.MLT * 1e3, 'mm') }} · {{ device.MLT_source || '磁芯目录估算' }}。
                  </p>
                    <div v-if="device.kind === 'transformer' && device.gap_design" class="magnetic-facts">
                      <div><span>磁材相对磁导率 μr</span><strong>{{ fmt(device.gap_design.mu_r) }}</strong></div>
                      <div><span>有效磁路长度 le / mm</span><strong>{{ fmt(device.gap_design.le_m * 1000) }}</strong></div>
                      <div><span>目标 AL / nH/匝²</span><strong>{{ fmt(device.gap_design.AL_target_H * 1e9) }}</strong></div>
                      <div><span>无气隙励磁电感 / µH</span><strong>{{ device.gap_design.L_ungapped_H === null ? '待提供 μr' : fmt(device.gap_design.L_ungapped_H * 1e6) }}</strong></div>
                      <div><span>估算等效总气隙 lg / mm</span><strong>{{ device.gap_design.gap_m === null ? '待核对' : fmt(device.gap_design.gap_m * 1000) }}</strong></div>
                      <div><span>目标电感对应的等效磁导率 μe</span><strong>{{ fmt(device.gap_design.mu_effective) }}</strong></div>
                    </div>
                    <p v-if="device.gap_design" class="card-note">
                      {{ device.gap_design.mu_r_source }} · {{ device.gap_design.le_source }}。
                      {{ device.gap_design.mu_r_conditions || '' }} {{ device.gap_design.note }}
                    </p>
                  <div v-if="device.windings?.length" class="table-wrap">
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>绕组</th>
                          <th>匝数</th>
                          <th>单股线径</th>
                          <th>股数</th>
                          <th>电流密度</th>
                          <th>几何 DCR</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="w in device.windings">
                          <td>OUT{{ w.id }}</td>
                          <td>{{ w.Ns }}</td>
                          <td>{{ fmt(w.d_wire_s * 1000, "mm") }}</td>
                          <td>{{ w.n_strand_s }}</td>
                          <td>{{ fmt(w.J_actual / 1e6, "A/mm²") }}</td>
                          <td>{{ fmt(w.R_dc * 1000, "mΩ") }}</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                  <p class="card-note">
                    {{ device.design_enabled === false ? device.note : '变压器温升使用用户输入的 Ri-a。磁损 k、α、β 保留原模型和单位约定。' }}
                  </p>
                </section>
                <ResultTable
                  v-for="(device, index) in display?.magnetics"
                  :key="index"
                  :data="device"
                  :title="
                    (device.kind === 'transformer' ? '变压器' : '输出电感') +
                    ' · 完整磁件设计依据'
                  " />
                </template>
                <WindingEditor
                  v-if="resultIsolated"
                  :spec="spec"
                  :windings="display?.winding_rows"
                  :assessment="
                    windingPreview?.assessment || display?.winding_assessment
                  "
                  :automatic-plan="windingPreview?.automatic_plan"
                  :preview-busy="windingBusy"
                  :preview-error="windingError || windingPreview?.preview_error"
                  @change="changeWindingSpec"
                  @preview="evaluateWinding" />
                <TransformerGeometry v-if="resultIsolated && meta && !meta.native" :config="spec.winding_config||{}"
                  :assessment="windingPreview?.assessment || display?.winding_assessment"
                  :can-export="!!job && !dirty && !busy" :exporting="!!exporting"
                  @apply="(value)=>setValue('winding_config',{...spec.winding_config,model_3d:value})"
                  @download="exportReport('geometry')" />
                <section v-if="windingImage && !(windingPreview?.assessment || display?.winding_assessment)?.editable" class="card">
                  <div class="card-heading">
                    <h3>局部几何预览 · 基于当前已算绕组</h3>
                  </div>
                  <img
                    :src="windingImage"
                    class="chart-image"
                    alt="当前窗口与层序的绕制预览"
                  />
                  <p class="card-note">
                    窗口/层序可局部预览。改变电气匝数或线径后，请先重新计算；正式报告仍以重算后的快照为准。
                  </p>
                </section>
                <ChartPanel
                  v-if="resultIsolated && !(windingPreview?.assessment || display?.winding_assessment)?.editable"
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="winding"
                  title="骨架净窗口与绕制横截面"
                  note="疏/密绕、利兹线及交错绕组沿用既有配置；几何评估不等同于安规或量产认证。"
              /></template>
              <template v-if="page === 'loop'"
                ><section v-if="cotBuck" class="card spice-card">
                  <div class="card-heading"><h3>COT 电压外环与工程配置</h3></div>
                  <CotEngineering v-if="meta?.cot_engineering" :schema="meta.cot_engineering" :config="spec.cot_config" :phases="Number(spec.buck_phases||1)" @update="setValue('cot_config',$event)" />
                  <p>按归一化电压误差调整每相发脉冲频率。两项均填 0 时自动选值，手动设置时 Ki 须大于 0。</p>
                  <div class="spice-settings">
                    <label><span>比例增益 Kp / Hz</span><input type="number" min="0" step="any"
                      :value="spec.cot_kp_hz ?? 0"
                      @change="setValue('cot_kp_hz', Number(($event.target as HTMLInputElement).value))" /></label>
                    <label><span>积分增益 Ki / (Hz/s)</span><input type="number" min="0" step="any"
                      :value="spec.cot_ki_hz_per_s ?? 0"
                      @change="setValue('cot_ki_hz_per_s', Number(($event.target as HTMLInputElement).value))" /></label>
                    <label><span>输出电容 ESL</span><select :value="spec.spice_config?.include_cap_esl ?? 0"
                      @change="setValue('spice_config', {...(spec.spice_config || {}), include_cap_esl: Number(($event.target as HTMLSelectElement).value)})">
                      <option :value="0">忽略</option><option :value="1">使用每颗电容的 ESL</option>
                    </select></label>
                  </div>
                </section>
                <AdvancedTools
                  mode="loop"
                  :job="chartJob"
                  :case-id="activeCase"
                  :spec="spec"
                  :dirty="dirty"
                  :busy="busy"
                  @applied="applyUpdates"
                />
                <div v-if="summary.loop" class="loop-metrics">
                  <span
                    >穿越频率
                    <strong>{{ cotBuck && summary.loop.fc == null ? '带内未检出' : fmt(summary.loop.fc, "Hz") }}</strong></span
                  ><span
                    >{{ summary.loop.model?.margin_review_reason ? '最小相位裕度估算' : '全部穿越的最小相位裕度' }}
                    <strong>{{ fmt(summary.loop.min_pm, "°", 6) }}</strong></span
                  ><span
                    >增益裕度
                    <strong>{{ cotBuck && summary.loop.gm_db == null ? '带内未检出' : fmt(summary.loop.gm_db, "dB") }}</strong></span
                  ><span v-if="phaseMarginCheck" class="tag" :class="phaseMarginCheck.state === 'pass' ? 'green' : 'amber'">相位裕度验收 {{ phaseMarginCheck.comparison }} {{ fmt(phaseMarginCheck.limit, "°") }} · {{ stateName(phaseMarginCheck.state) }}</span>
                  <span class="tag">{{ cotBuck ? '公共电压外环' : summary.feedback?.mode === 'PSR-MP6005' ? '辅助绕组反馈' : '只闭合主反馈路' }}</span>
                  <template v-if="cotBuck && summary.loop.model">
                    <span>有效 Kp <strong>{{ fmt(summary.loop.model.cot_kp_hz, 'Hz') }}</strong></span>
                    <span>有效 Ki <strong>{{ fmt(summary.loop.model.cot_ki_hz_per_s, 'Hz/s') }}</strong></span>
                    <span>建议穿越上限 <strong>{{ fmt(summary.loop.model.recommended_fc_max, 'Hz') }}</strong></span>
                    <span>模型频带上限 <strong>{{ fmt(summary.loop.model.frequency_limit, 'Hz') }}</strong></span>
                  </template>
                </div>
                <p v-if="summary.feedback?.mode === 'PSR-MP6005' && summary.loop?.model" class="chart-note">
                  {{ summary.loop.model.assumptions }}
                  <template v-if="summary.loop.model.kind === 'mp6005-ideal-ratio'">{{ summary.loop.model.margin_review_reason }}</template>
                </p>
                <ChartPanel
                  v-if="display?.loop_available"
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="loop"
                  :title="cotBuck ? 'COT 频率到电压、PI 与开环 Bode 图' : '对象、补偿器与开环 Bode 图'"
                />
                <ChartPanel
                  v-if="loadStep?.available"
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="load_step"
                  :title="`OUT${loadStep.feedback_output} · 反馈路负载阶跃响应`"
                  :note="loadStep.notes || undefined"
                >
                  <p class="chart-note">
                    端口基准 {{ fmt(loadStep.output_voltage_V, "V", 5) }} ·
                    10% 负载 {{ fmt(loadStep.current_low_A, "A") }} ·
                    90% 负载 {{ fmt(loadStep.current_high_A, "A") }}
                  </p>
                  <div class="table-wrap">
                    <table class="data-table" aria-label="反馈路双向负载阶跃指标">
                      <thead><tr>
                        <th scope="col">负载阶跃</th>
                        <th scope="col">端口电压最小 / 最大</th>
                        <th scope="col">最大下冲</th>
                        <th scope="col">最大上冲</th>
                        <th scope="col">恢复时间 / 容差带</th>
                      </tr></thead>
                      <tbody>
                        <tr v-for="row in loadStepRows" :key="row.direction">
                          <td><strong>{{ row.direction }}</strong></td>
                          <td>{{ fmt(row.min_V, "V", 6) }} / {{ fmt(row.max_V, "V", 6) }}</td>
                          <td>{{ fmt(row.droop_V * 1000, "mV") }}</td>
                          <td>{{ fmt(row.overshoot_V * 1000, "mV") }}</td>
                          <td>
                            {{ row.settling_s == null ? "窗内未恢复" : fmt(row.settling_s * 1000, "ms") }}
                            / ±{{ fmt(row.settling_band_V * 1000, "mV") }}
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                  <p v-if="loadStep.warning" class="chart-note">{{ loadStep.warning }}</p>
                </ChartPanel>
                <section v-else class="card chart-card">
                  <div class="card-heading"><h3>反馈路负载阶跃响应</h3></div>
                  <p class="chart-note">
                    {{ meta?.native
                      ? "双向负载阶跃曲线可在桌面版或本地 Python 网页版的环路页查看。"
                      : loadStep?.reason || "当前快照未提供反馈路负载阶跃。"
                    }}
                  </p>
                </section>
                <div v-if="cotBuck" class="notice">
                  <Icon name="info" />固定活动相数下的低频电压外环，按各相器件、采样误差和均流带宽计算。各颗电容的 ESR 分别建模；输入滤波互动、轻载跳脉冲和关断保护通过开关仿真核对。
                </div>
                <div v-else-if="summary.feedback?.mode === 'PSR-MP6005'" class="notice">
                  <Icon name="info" />基准输出用于配置反馈分压。反馈信号来自辅助绕组，各路负载和输出电容共同影响环路响应。
                </div>
                <div v-else class="notice">
                  <Icon
                    name="info"
                  />环路是当前工作点的小信号近似，多路输出仅闭合主反馈路。耦合模型为低频实验模型，高频外推不能代替
                  SPICE、FRA 或样机稳定性验证。
                </div>
                <p v-if="selected?.loop_error" class="error-box">
                  {{ selected.loop_error }}
                </p></template
              >
              <template v-if="page === 'efficiency'"
                ><ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="efficiency"
                  title="固定硬件下的效率-负载曲线" /><ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="losses"
                  title="完整损耗分配" /><AdvancedTools
                  mode="efficiency"
                  :job="chartJob"
                  :case-id="activeCase"
                  :spec="spec"
                  :dirty="dirty"
                  :busy="busy"
                  @applied="applyUpdates" /><ResultTable
                  :data="summary.losses"
                  title="效率与功率平衡"
              /></template>
              <template v-if="page === 'clamp'"
                ><ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="clamp"
                  title="钳位 / 复位波形" /><ResultTable
                  v-if="display?.rcd"
                  :data="display.rcd"
                  title="RCD 吸收参数与功耗" /><ResultTable
                  v-if="display?.clamp"
                  :data="display.clamp"
                  title="Vds 平台、包络峰值与钳位上限" /><ResultTable
                  v-if="result.spec.topology === 'ACF-FORWARD'"
                  :data="display?.operating_point"
                  :keys="[
                    'D',
                    'V_reset',
                    'V_clamp',
                    'V_clamp_hump',
                    'C_clamp_min',
                    'I_mag_pk',
                    'I_clamp_rms',
                    'f_clamp',
                    'f_clamp_effective',
                    'fc_recommended_max',
                  ]"
                  title="有源钳位正激核算"
              /></template>
              <template v-if="page === 'compensation'"
                ><AdvancedTools
                  mode="compensation"
                  :job="chartJob"
                  :case-id="activeCase"
                  :spec="spec"
                  :dirty="dirty"
                  :busy="busy"
                  @applied="applyUpdates"
              /></template>
              <template v-if="page === 'psr'"
                ><ResultTable
                  :data="display?.psr"
                  title="MP6005 · 辅助绕组、采样、反馈与物理 COMP 核算"
                />
                <p class="notice">
                  仅 PWM 区提供现有平均环路近似，PFM 不伪造 Bode
                  裕度。专有采样/动态补偿尚非完整 IC 仿真。
                </p></template
              >
              <template v-if="page === 'review'"
                ><AdvancedTools
                  mode="review"
                  :job="chartJob"
                  :case-id="activeCase"
                  :spec="spec"
                  :dirty="dirty"
                  :busy="busy"
                  @applied="applyUpdates"
                />
                <section v-if="result.cross_regulation" class="card">
                  <div class="card-heading">
                    <h3>独立负载组合 · 交叉调整率</h3>
                  </div>
                  <p class="card-note">
                    {{
                      result.cross_regulation.reason ||
                      result.cross_regulation.note ||
                      "只报告已完成的稳态角点包络，不是严格全区间极值或阶跃过冲。"
                    }}
                  </p>
                  <div
                    v-if="result.cross_regulation.summary?.length"
                    class="table-wrap"
                  >
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>输出</th>
                          <th>观察最小值</th>
                          <th>观察最大值</th>
                          <th>跨度</th>
                          <th>完整性</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="row in result.cross_regulation.summary">
                          <td>OUT{{ row.id }} {{ row.name }}</td>
                          <td>{{ fmt(row.V_min, "V") }}</td>
                          <td>{{ fmt(row.V_max, "V") }}</td>
                          <td>{{ fmt(row.span_pct, "%") }}</td>
                          <td>
                            {{
                              row.complete
                                ? "扫描完成"
                                : "部分角点失败，不构成完整边界"
                            }}
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </section></template
              >
              <section v-if="page === 'review' && result.cross_regulation?.cases?.length" class="card">
                <h3>负载角点明细</h3>
                <div class="table-wrap"><table class="data-table">
                  <thead><tr><th>角点 / Vin</th><th>各路负载 / W</th><th>各路直流电压 / V</th><th>实际频率</th><th>状态</th></tr></thead>
                  <tbody><tr v-for="corner in result.cross_regulation.cases" :key="corner.id">
                    <td>{{ corner.id }} / {{ fmt(corner.V_in, 'V') }}</td>
                    <td>{{ corner.powers?.join(' / ') }}</td>
                    <td>{{ corner.voltages?.map((v:number) => fmt(v, 'V')).join(' / ') || '未求解' }}</td>
                    <td>{{ fmt(corner.f_sw, 'Hz') }}</td>
                    <td>{{ corner.error || (corner.qr_timing?.design_frequency_limit_exceeded ? '已求解；频率超设计上限' : corner.status === 'ok' ? '已求解' : '未计算 / 失败') }}</td>
                  </tr></tbody>
                </table></div>
              </section>
              <template v-if="page === 'reports'"
                ><section class="report-hero card">
                  <div>
                    <span class="eyebrow">ENGINEERING DELIVERABLES</span>
                    <h2>一次计算，两种输入工况，完整工程交付。</h2>
                    <p>
                      同一套器件与补偿参数。报告包含需求、器件、波形、电容纹波、磁件、环路及工程检查。
                    </p>
                    <small
                      >快照 {{ result.snapshot_id.slice(0, 16) }} ·
                      {{ result.provenance.model_version }}</small
                    >
                  </div>
                  <Icon name="file" :size="70" />
                </section>
                <section v-if="cotBuck && meta?.spice_presets.cot" class="card spice-card">
                  <div class="card-heading"><h3>COT 电路仿真</h3></div>
                  <div :class="{ 'spice-layout': meta.spice_cot_logic }">
                    <div>
                      <label class="checkbox-label" @focusin="spiceFocus='fra_enabled'"><input type="checkbox" :checked="cotFraEnabled"
                        @change="setValue('spice_config', {...(spec.spice_config || {}), fra_enabled: ($event.target as HTMLInputElement).checked ? 1 : 0})" />对比报告加入实际开关模型 FRA</label>
                      <p>启用后在电压反馈节点注入扰动。起止频率应覆盖预期穿越频率两侧，最高测量频率限于每相开关频率的 1/10。修改后重新计算，再运行对比报告。</p>
                      <div v-if="cotFraEnabled" class="spice-settings">
                        <label v-for="option in cotFraOptions" :key="option.key" @focusin="spiceFocus=option.key">
                          <span>{{ option.label }} {{ option.unit }}</span>
                          <input type="number" step="any" :min="option.minimum" :max="option.maximum"
                            :value="spec.spice_config?.[option.key] ?? cotFraDefaults[option.key]"
                            @change="setValue('spice_config', {...(spec.spice_config || {}), [option.key]: Number(($event.target as HTMLInputElement).value)})" />
                        </label>
                      </div>
                    </div>
                    <ControllerLogic v-if="meta.spice_cot_logic" :definition="meta.spice_cot_logic"
                      :values="{ ...spec, ...cotFraDefaults, ...(spec.spice_config || {}) }" :design="spec"
                      :selected="spiceFocus" @selected="spiceFocus=$event" />
                  </div>
                </section>
                <section class="card spice-card" v-else-if="!cotBuck && ['FLYBACK','QR-FLYBACK','ACF-FORWARD','BUCK','BOOST'].includes(spec.topology) && spec.feedback_mode === 'SSR'">
                  <div class="card-heading"><h3>LTspice 通用电源闭环设置</h3><span class="tag">{{ ['BUCK','BOOST'].includes(spec.topology)?(spec.control_mode==='Voltage Mode'?'TPS40200 · 电压模式':spec.topology==='BUCK'?'LTC3864 · 峰值电流':'LM5022 · 峰值电流'):spec.topology==='QR-FLYBACK'?'L6565 QR · SSR':spec.topology==='ACF-FORWARD'?'MP6005 · 有源钳位正激':'固定频率 · SSR' }}</span></div>
                  <p>{{ spec.topology==='QR-FLYBACK'?'ZCD 事件触发决定实际周期，主界面 f_sw 为设计频率上限。外部参考缓升与理想 VCC 是模型假设；异常 CS 锁存至 VCC 欠压。':'用户可独立配置频率、软启动和保护。参考配置不是完整芯片模型。' }} 修改后重新计算再导出。</p>
                  <div class="report-actions">
                    <button class="button" :disabled="!!exporting" @click="spicePreset(spec.topology==='BOOST'?'lm5022':spec.topology==='BUCK'?(spec.control_mode==='Voltage Mode'?'tps40200':'ltc3864'):spec.topology==='QR-FLYBACK'?'l6565':spec.topology==='ACF-FORWARD'?'mp6005_acf':'mp6005')">{{ spec.topology==='BOOST'?'填入 LM5022 参考配置':spec.topology==='BUCK'?(spec.control_mode==='Voltage Mode'?'填入 TPS40200 参考配置':'填入 LTC3864 参考配置'):spec.topology==='QR-FLYBACK'?'填入 L6565 QR 参考配置':'填入 MP6005 SSR 参考配置' }}</button>
                    <button class="button" :disabled="!!exporting" @click="spicePreset(spec.topology==='BOOST'?'lm5022':spec.topology==='BUCK'?(spec.control_mode==='Voltage Mode'?'tps40200':'ltc3864'):spec.topology==='QR-FLYBACK'?'l6565':'generic', true)">{{ ['BUCK','BOOST'].includes(spec.topology)?'恢复全部默认':spec.topology==='QR-FLYBACK'?'恢复 QR 参考默认':'恢复通用默认' }}</button>
                  </div>
                  <p v-if="['BUCK','BOOST'].includes(spec.topology)" class="hint">已加载示例时无需再填参考值。参考按钮保留测试设置；仅导出工程不运行仿真，对比报告会运行 Vinmin/Vinmax 与 FRA。FRA 频段应覆盖目标穿越频率上下两侧。</p>
                  <div class="spice-layout"><div>
                  <p v-if="Object.keys(spec.parasitic_config || {}).length" class="hint">Coss / Cj 已集中到左侧“寄生参数与吸收”，避免两处参数冲突。</p>
                  <section v-for="group in [...new Set(spiceOptions.map(item => item.group))]" :key="group">
                    <h4>{{ group }}</h4>
                    <div class="spice-settings">
                    <label v-for="option in spiceOptions.filter(item => item.group === group)" :key="option.key" @focusin="spiceFocus=option.key">
                      <span>{{ option.label }} {{ option.unit }}</span>
                      <select v-if="option.choices" :value="spec.spice_config?.[option.key] ?? option.default"
                        @change="setValue('spice_config', {...(spec.spice_config || {}), [option.key]: Number(($event.target as HTMLSelectElement).value)})">
                        <option v-for="(label,value) in option.choices" :key="value" :value="Number(value)">{{ label }}</option>
                      </select>
                      <input v-else type="number" step="any" :min="option.minimum" :max="option.maximum"
                        :value="spec.spice_config?.[option.key] ?? option.default"
                        @change="setValue('spice_config', {...(spec.spice_config || {}), [option.key]: Number(($event.target as HTMLInputElement).value)})" />
                    </label>
                    </div>
                  </section>
                  </div><ControllerLogic v-if="meta?.spice_logic" :definition="['BUCK','BOOST'].includes(spec.topology)?meta.spice_niso_logic:spec.topology==='QR-FLYBACK'?meta.spice_qr_logic:spec.topology==='ACF-FORWARD'?meta.spice_acf_logic:meta.spice_logic" :values="spiceValues" :design="spec" :selected="spiceFocus" @selected="spiceFocus=$event" /></div>
                  <p>模型边界：Ron / 常数 Coss / 等效门电容，固定二极管压降，线性磁芯及理想隔离反馈。{{ ['BUCK','BOOST'].includes(spec.topology)?'默认快速闭环关闭结电容尖峰；单路无交叉调整率。Boost 关断 MOS 不会切断输入至输出的短路通路。':spec.topology==='QR-FLYBACK'?'Python 本地计算支持 QR 多路 SSR 矩阵跨调；小信号环路仍为低频约化，应与实际 FRA 分开判读。纯浏览器内核尚未支持 QR 矩阵跨调。':'不是 MP6005 精确模型；FRA 和交叉负载角点由试验设置决定。' }}</p>
                </section>
                <p v-if="exporting"><span class="spinner" /> {{ exportProgress }} · 已用时 {{ exportElapsed }} s。仿真可能需要较长时间。<button class="button" @click="cancelExport">取消本次导出与仿真</button></p>
                <div class="report-actions">
                  <button
                    v-for="format in ['xlsx', 'docx', ...(!meta?.native ? ['html'] : []), 'json', ...(['FLYBACK','QR-FLYBACK','ACF-FORWARD','BUCK','BOOST'].includes(spec.topology) && spec.feedback_mode === 'SSR' ? (meta?.native?['zip']:['zip','comparison']) : [])]"
                    class="card report-option"
                    :disabled="dirty || !!exporting || (format === 'zip' && (!['FLYBACK','QR-FLYBACK','ACF-FORWARD','BUCK','BOOST'].includes(spec.topology) || spec.feedback_mode !== 'SSR'))"
                    @click="exportReport(format)"
                  >
                    <span class="file-type" :class="format">{{
                      format.toUpperCase()
                    }}</span
                    ><strong>{{
                      format === "xlsx"
                        ? "Excel 模块对照报告"
                        : format === "docx"
                          ? "Word 完整工程报告"
                          : format === 'html' ? 'HTML 交互设计报告' : format === 'comparison' ? '仿真与设计计算对比报告' : format === 'zip' ? '离线 SPICE 工程（ASC / CIR）' : "JSON 审计快照"
                    }}</strong>
                    <p>
                      {{
                        format === "xlsx"
                          ? "每个模块一个 Sheet，左右对照 Vinmin / Vinmax"
                          : format === "docx"
                            ? "总览对照 + 两端完整核算，保留原生数学公式"
                            : format === 'html' ? '双击离线查看，支持筛选验收指标和放大波形读点'
                            : format === 'comparison' ? '实际运行 LTspice：逐周期检查、原副边电流、逐路纹波、原生 FRA、交叉负载角点。后台耗时较长，可取消；下载 Word 与工程日志 ZIP。' : format === 'zip' ? '原生可读 ASC / 可配置控制器 / 多绕组 / 双工况 / 保护测试' : "包含版本、曲线来源与计算结果，不是运行时对象"
                      }}
                    </p>
                    <span class="text-button"
                      ><span v-if="exporting === format" class="spinner" /><Icon
                        v-else
                        name="download"
                        :size="15"
                      />{{
                        exporting === format ? "后台生成中…" : "生成并下载"
                      }}</span
                    >
                  </button>
                </div>
                <section class="card">
                  <div class="card-heading">
                    <h3>全部工程检查 · {{ activeCase }}</h3>
                    <span class="tag amber"
                      >{{ needsReview.length }} 项需复核 / 未计算</span
                    >
                  </div>
                  <div class="table-wrap">
                    <table class="data-table">
                      <thead>
                        <tr>
                          <th>检查项</th>
                          <th>当前值</th>
                          <th>约束 / 说明</th>
                          <th>状态</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="c in checks" :key="c.id">
                          <td>{{ c.name }}</td>
                          <td>{{ c.id === 'phase_margin' ? fmt(c.value, '°', 6) : fmt(c.value, c.unit) }}</td>
                          <td>
                            {{
                              c.limit === null
                                ? c.note
                                : c.comparison + " " + fmt(c.limit, c.id === 'phase_margin' ? '°' : c.unit)
                            }}
                          </td>
                          <td>
                            <span
                              class="tag"
                              :class="c.state === 'pass' ? 'green' : 'amber'"
                              >{{ stateName(c.state) }}</span
                            >
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </section>
                <section class="card limitations">
                  <div class="card-heading">
                    <h3>模型假设与限制</h3>
                    <Icon name="shield" :size="18" />
                  </div>
                  <p v-for="warning in summary.warnings">{{ warning }}</p>
                  <div v-if="result.cross_regulation" class="notice">
                    交叉调整率：{{
                      result.cross_regulation.supported
                        ? "已按所选最小/最大负载扫描；失败角点不构成完整边界"
                        : result.cross_regulation.reason || "当前模型不支持"
                    }}
                  </div>
                </section>
                <ChartPanel
                  :job="chartJob"
                  :case-id="activeCase"
                  kind="efficiency"
                  title="同一固定硬件下的模型效率曲线"
              /></template>
            </template>
          </template>
          <div v-else-if="!busy && page !== 'bom'" class="empty-state">
            <span class="empty-icon"><Icon name="wave" :size="40" /></span>
            <h2>
              {{ meta ? "从一个可验证的设计开始" : "正在连接本地计算服务" }}
            </h2>
            <p>
              {{
                meta
                  ? "选择拓扑、填写电路需求，或导入已有 JSON 配置。"
                  : "界面与计算分离，所有设计数据保留在此设备。"
              }}
            </p>
            <button v-if="meta" class="button primary" @click="calculate">
              <Icon name="play" />计算当前方案
            </button>
          </div>
        </div>
        <footer class="statusbar">
          <div>
            <span
              class="status-dot"
              :class="{ busy, stale: dirty }"
            /><strong>{{ statusLabel }}</strong
            ><span class="status-text">{{ message }}</span>
          </div>
          <span v-if="result" class="snapshot-label"
            >{{ activeCase }} · {{ result.snapshot_id.slice(0, 10) }}</span
          ><span v-else>LOCAL ENGINE / V0.2</span>
        </footer>
      </main>
    </div>
    <Teleport :to="integration.portal || 'body'"
      ><InitialDesign v-if="sizingOpen" :current="spec" :apply="adoptDraft"
          @close="sizingOpen = false" @basis="openSizingBasis" />
      <CurveImporter
        v-if="curveTarget"
        :target="curveTarget"
        :spec="spec"
        @close="closeCurveImporter"
        @applied="applyCurveData"
      />
      <div
        v-if="curveViewer"
        class="modal-backdrop"
        @click.self="curveViewer = null"
      >
        <section
          class="modal curve-viewer"
          role="dialog"
          aria-modal="true"
          aria-label="已导入曲线预览"
        >
          <header>
            <h2>{{ curveViewer.ref }} · 已导入曲线</h2>
            <button
              class="icon-button"
              aria-label="关闭曲线预览"
              @click="curveViewer = null"
            >
              <Icon name="close" />
            </button>
          </header>
          <div class="modal-body">
            <p class="card-note">
              {{ curveViewer.role }} ·
              {{
                curveViewer.axes
              }}。当前保存值按SI显示；请核对曲线与器件测试条件。
            </p>
            <CurvePlot
              :lines="viewingCurve"
              :x-label="curveViewer.axes.split('；')[0]"
              y-label="Y / SI"
            />
            <p
              v-if="
                storedCurve(curveViewer)?.source?.filename ||
                curveViewer.filename
              "
              class="hint"
            >
              来源：{{
                curveViewer.filename ||
                storedCurve(curveViewer)?.source?.filename
              }}
            </p>
            <template v-if="curveViewer.target.startsWith('D')"
              ><p class="notice">
                仅在器件型号与测试条件一致时，将该曲线显式复用到另一个二极管位号。不会自动套用到全部器件。
              </p>
              <label class="stacked-label"
                >复用目标<select v-model="reuseCurveTarget">
                  <option value="">请选择位号</option>
                  <option
                    v-for="row in curveTargets.filter(
                      (t) =>
                        t.target.startsWith('D') &&
                        t.target !== curveViewer?.target,
                    )"
                    :value="row.target"
                  >
                    {{ row.ref }} · {{ row.role }}
                  </option>
                </select></label
              ><button
                class="button primary"
                :disabled="!reuseCurveTarget"
                @click="reuseCurve"
              >
                确认复制到所选位号
              </button></template
            >
          </div>
        </section>
      </div>
      <div
        v-if="showJson"
        class="modal-backdrop"
        @click.self="showJson = false"
      >
        <section class="modal json-modal">
          <header>
            <div>
              <span class="eyebrow">ADVANCED INPUT</span>
              <h2>完整参数 JSON</h2>
            </div>
            <button
              class="icon-button"
              aria-label="关闭"
              @click="showJson = false"
            >
              <Icon name="close" />
            </button>
          </header>
          <div class="modal-body">
            <p class="hint">
              用于现有高级配置：绕制分层、MP6005
              专用参数、非标准磁芯和兼容字段。未知字段仍由内核拒绝，修改不会执行脚本。
            </p>
            <textarea
              v-model="jsonDraft"
              spellcheck="false"
              aria-label="完整参数 JSON"
            />
            <p v-if="jsonError" class="error-box">{{ jsonError }}</p>
          </div>
          <footer>
            <button class="button" @click="showJson = false">取消</button
            ><button class="button primary" @click="applyJson">
              应用并重新校核
            </button>
          </footer>
        </section>
      </div></Teleport
    >
  </div>
</template>
