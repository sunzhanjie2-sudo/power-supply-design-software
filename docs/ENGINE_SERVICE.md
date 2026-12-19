# 统一计算内核与 AI 接口

初版 2026-10-22，修订于 2026-12-19。读者可从第 5 节选择试算、补偿和器件选型接口，或先查阅[数值验证与服务选型](ENGINE_VALIDATION.md)。

## 1. 当前边界

`design_engine/` 是桌面、本地 Python 网页和 AI 接口共用的应用服务层。Python 负责组织工况、管理工程与判定，C++ 加速选定的数值计算，并保留 Python 后备实现。纯浏览器版有独立的验证范围。

| 模块 | 职责 |
| --- | --- |
| `specification.py` | 从旧 API 原样提取的配置解析，兼容 SI 数值、`v/u`、历史别名及内嵌器件曲线 |
| `catalog.py` | 从 `power_stage.DEFAULT_PARAMS` 和既有参数元数据生成目录、单位说明和 JSON Schema |
| `calculation.py` | 单次工作点、波形、损耗、环路和检查的统一运行时快照构造器 |
| `retuning.py` | 判断能否复用同工况功率级，隔离快照并更新补偿参数，按原被控对象重新构建开环传递函数 |
| `service.py` | 参数校验、选定工况/双端点计算、报告准备、快照归档和报告导出 |
| `reporting.py` | 已算结果到兼容 JSON 设计报告的投影，不重新设计硬件 |
| `contracts.py` | 严格 JSON 转换、非有限数说明及内容哈希 |

`design_api.py` 保留旧函数名称与既有结果字段。`analysis_workflows.evaluate()`、输入端点计算共用一个快照构造器。桌面报告的后台准备也调用服务层；GUI 不需要运行 HTTP 服务。

参数默认值没有另抄一套。数值/模型规则仍由已有校验函数执行；JSON Schema 主要约束传输类型和字段结构，不等同于全部电路可行性规则。每路输出字段复用 `isolated_outputs.RAIL_KEYS`。当前参数目录中的可见性元数据尚不是完整的网页表单生成器。

## 2. 文件夹边界

```text
本项目/
  main.py、*_ui.py、*_panel.py     现有桌面界面
  design_engine/                  新的统一服务和数据约定
  power_stage.py、loss_model.py…   既有计算公式模块，暂不搬家避免破坏导入
  report_docx.py、report_xlsx.py…  既有报告排版器
  cli.py、mcp_server.py            命令行与 AI 调用入口
  examples/                       正式配置与格式示例
  tests/fixtures/                 受版本管理的回归基准、曲线样例
  tools/                          清理及串行回归工具
  artifacts/                      自动生成的检查日志，Git 忽略
  docs/、resources/               当前文档、正式参考图与图标
  packaging/、releases/           构建定义与完整可复制发布包
  archive/                        历史文档生成工具和旧发布等
  related_projects/、user_data/   独立项目与不打包的用户库
```

2026-10-23 已将独立提取项目与视频制作工程归入 `related_projects/`，未合并进计算内核；原用户库另在 `user_data/`，旧产物可恢复归档。外部截图描点项目 `<本机路径，不随源码分发>` 不在改动范围。当前完整位置与重建入口见 [项目结构](PROJECT_STRUCTURE.md)。

## 3. Python 使用

```python
import json
from pathlib import Path
from design_engine.service import calculate, validate_spec, export_report, read_snapshot

spec = json.loads(Path('examples/40W_CCM_FLYBACK.json').read_text(encoding='utf-8'))
spec.update(V_in_min=24., V_in_max=40., input_voltage_case='max')

validation = validate_spec(spec)
if not validation['ok']:
    raise ValueError(validation['issues'])

run = calculate(spec, analysis='endpoints', include_efficiency=True)
payload = run.to_dict()  # 完整的、可 json.dumps(..., allow_nan=False) 的数据
run.save('artifacts/design_snapshot.json')
saved = read_snapshot('artifacts/design_snapshot.json')  # 校验版本及内容哈希
export_report(run, 'artifacts/design.xlsx')
export_report(run, 'artifacts/design.docx')
```

`analysis='selected'` 按当前显示端点计算；旧标量输入保留原来的单工作点语义。`analysis='endpoints'` 计算 Vinmin/Vinmax，同一套磁件在 Vinmin 解析并固定，补偿参数不随端点自动整定。相同电压仍保留两个具名工况，已有四事件手动平台差异继续生效。

`include_efficiency=True` 在计算准备阶段完成报告效率扫描。只有准备好的双端点快照能经服务导出报告；缺少扫描时会明确拒绝，不在导出过程中偷偷补算。报告从快照复用环路结果和检查项。直接调用老报告排版器的历史补算兼容路径暂时保留，后续新功能统一走服务层。

`include_cross_regulation=True` 沿用现有模型适用性判断；不表示所有拓扑都支持交叉调整率。精简查看可用 `run.to_dict(include_waveforms=False, include_details=False)`，保留摘要、检查和来源，不返回庞大的详细结果。专用 `wf` 是对外时域波形，内部 `coupled_solution` 不在 JSON 中重复导出。

## 4. 快照约定

- `schema = power-design.snapshot.v1`：传输结构版本，和电气模型版本分别管理。
- `spec`：解析后的用户输入，顶层电气量转为现有 SI 约定；经验磁损系数 `k/α/β` 的单位约定不改变。界面百分数仍以比例保存。嵌套的自定义磁芯输入/未激活草稿保留既有格式，解析后的实际几何应读取 `hardware/result`，不能盲目把其中每个原输入数值当作 SI。
- `cases`：工况名称、输入电压、参数、结果、摘要、检查、环路错误、效率扫描。传函对象只留在运行时，不序列化为字符串或 pickle。
- `hardware`、`hardware_reference`：固定硬件及参考工况，不让两个输入端点各自重新选型。
- `provenance`：模型版本、可用源码 SHA-256、代码指纹、Python/依赖版本、内嵌器件曲线哈希。源码不可用的冻结包不能假称已记录完整源码版本。
- `numeric_diagnostics`：NaN/±Infinity 转为 JSON `null`，同时给出字段路径和原数值类别；不能把 `null` 当零。复数以 `real/imag` 表达。
- `snapshot_id`：对规范内容计算 SHA-256，时间戳不参与。`read_snapshot` 能发现内容损坏/修改，但哈希不是数字签名或防伪证明。
- `ok`：计算流程完成，不代表所有工程检查通过。检查项与模型限制必须同时查看。

已归档的完整双端点快照可交给 `restore_report_bundle(read_snapshot(path))` 恢复报告数据。联合报告从记录的波形、复频响、效率扫描和检查项排版，保留失败工况及固定输入去重。精简快照及缺少效率扫描的快照只用于查看摘要。Python 传函对象和私有求解轨迹仍只存在于当次运行。跨机器重新求解可能存在浮点或库版本差异。

## 5. CLI 与 AI 接口

```powershell
python cli.py validate --spec examples/40W_CCM_FLYBACK.json
python cli.py parameters --schema --out artifacts/input.schema.json
python cli.py snapshot --spec examples/3_OUTPUT_COUPLED_FLYBACK.json --analysis endpoints --out artifacts/design_snapshot.json
python cli.py report --spec examples/40W_CCM_FLYBACK.json --out artifacts/design.xlsx
```

旧 `design/corners/transient/autotune` 命令保留。`snapshot` 成功只表示结果可生成，工程检查仍需查看；输入或求解失败退出码为 2，协作取消为 130。旧 `design` 命令原有“检查未通过返回 1”的行为不变。

现有 MCP 服务新增 `validate_spec`、`parameter_schema`、`design_snapshot`，旧工具继续可用。新快照工具返回精简结果，避免把多兆字节轨迹塞给 AI。实际使用 MCP 需要单独安装可选依赖；并未新增任何云端 AI 调用或自动上传设计资料。

<a id="variants"></a>

### 5.1 从一个原工程比较多套方案

**先查询可以改什么，再比较独立改动。** 以 40 W 三路 CCM 反激为例，输入为 20～30 V。每个方案在 20 V 选定自身硬件，保持这套硬件计算 30 V。改动之间相互独立。计算保留工作点、损耗、器件检查、环路与输出端口的原有计算精度，返回给调用者的是摘要。

| 步骤 | 输入 | 读取结果 |
|---|---|---|
| 查询 | 原工程和空数组 `[]` | `parameters` 列出路径、名称、原值、单位和值域，无需求解 |
| 试算 | 原工程和 1～32 个候选项 | `results[0]` 是基准，后面按输入顺序排列，保留编号和改动 |
| 复核 | 选中项的 `changes` 与同一原工程 | `variant_spec` 生成单独的工程对象，由 `review` 做正式验收 |

在项目根目录运行以下命令。第二条命令使用[候选文件](AI_POWER_DESIGN/variants.example.json)，可直接替换其中的路径和数值。省略 `--out` 时，结果以 JSON 输出到标准输出。指定的文件须为新文件。

```powershell
.\.venv-web\Scripts\python.exe cli.py variants --spec examples/40W_CCM_3OUT_FLYBACK.json
.\.venv-web\Scripts\python.exe cli.py variants --spec examples/40W_CCM_3OUT_FLYBACK.json --variants docs/AI_POWER_DESIGN/variants.example.json --out output/compare-01.json
```

MCP 工具名为 `evaluate_variants`。参数 `spec_json` 是原工程的 JSON 文本，`variants_json` 是数组的 JSON 文本，省略时查询可调参数。工具不读用户指定路径、不写工程、不调用外部仿真。命令行、MCP 与 Python 调用同一函数。

| 候选名 | 单独改变的物理量 | 对应输入 |
|---|---|---|
| lower-rds | 主开关导通电阻由 50 mΩ 降为 40 mΩ | `Rds_on = 0.040` |
| gate-resistor | 开通栅极外接电阻由 6.8 Ω 降为 4.7 Ω | `Rs_on = 4.7` |
| compensator | 改变补偿器增益，保留零极点 | `KP = 3600` |
| out2-cap | OUT2 第一颗输出电容由 220 µF 增至 330 µF | `outputs.1.output_capacitors.0.C = 0.00033` |

路径中的下标从 0 起算。输入为 SI 绝对值，禁止用百分比增量或带单位的字符串替代。名称 `id` 应唯一，`base` 保留给基准方案。一个候选中的多个字段同时改变。可改范围以本次返回的清单为准，`positive` 为真表示须大于零，其余值允许为零，`upper` 给出可选上限。阻抗曲线生效时不开放该电容的固定 RLC 值。单改导通电阻反映该参数的敏感性，实际换管还需同步栅电荷、寄生电容及额定值等资料。

### 5.2 怎样读取试算结果

**先读执行状态，再读工程数据。** `ok` 表示本批调用成功。初筛没有执行交叉调整率扫描、效率曲线扫描、容差分析、外部仿真和工程验收。效率只作比较。脚本收到退出码 2 时仍须检查 JSON 中有效的候选，取消时退出码为 130。

| 字段 | 用法 |
|---|---|
| `status` | `completed` 可读双端结果。遇到 `invalid` 查 `issues`，`incomplete` 查端点错误、环路错误和数值诊断，`error` 查异常说明 |
| `input_id`、`reused_from` | 完整规范化输入的摘要，以及本批内可复用的同输入方案名称。取消和求解失败不复用 |
| `power_stage_from` | 值为 `base` 时，复用基准的功率级和被控对象。补偿器、环路和阶跃按当前候选重新计算。若还含 `reused_from`，整行结果取自该同输入方案 |
| `endpoint_extremes` | 两端中较大的损耗、开关电压、峰值电流，以及较小的效率、相位裕度。每项注明所处端点，不代表所有中间电压与负载的极值 |
| `cases` | 分别读取 Vinmin 和 Vinmax，频率为 Hz，损耗为 W，效率为 0～1 的比值，电压为 V，电流为 A。开关和二极管的电压按工作点模型读取，另查未覆盖的寄生尖峰 |
| `min_pm_deg`、`pm_state`、`pm_note` | 检查全部 0 dB 穿越的最小有效相位裕度，须严格大于 45°。任一端缺有效裕度时，双端汇总返回空值 |
| `outputs` | 按端口给出电压、功率、纹波、双向阶跃峰峰值与电压包络。`internal` 表示内部供电。`incomplete` 说明缺测原因，空值不能当作零 |
| `review`、`review_notes`、`undefined` | 依次记录带数值界限的复核项、定性复核项和缺数据项。结合 `warnings` 判断模型范围。正式结论查看验收表 |

例如，20 V 时基准损耗约 6.951 W，单改导通电阻后约 6.854 W。把 OUT2 第一颗电容改为 330 µF 时，OUT2 纹波由约 32.89 mV 降到 32.87 mV。对该工况而言，仅增加这颗电容的容量收益很小。下一轮可分别改变并联支路的 ESR，复查分流与纹波。

```python
from pathlib import Path
import json
from design_api import evaluate_variants, variant_spec

base = json.loads(Path('examples/40W_CCM_3OUT_FLYBACK.json').read_text('utf-8-sig'))
changes = json.loads(Path('docs/AI_POWER_DESIGN/variants.example.json').read_text('utf-8-sig'))
batch = evaluate_variants(base, changes)
for row in batch.get('results', []):
    print(row['id'], row['status'], row.get('endpoint_extremes'), row.get('issues'))

# 用同一原工程和选定改动生成单独的候选文件，保留原工程。
selected = next(r for r in batch['results'] if r['id'] == 'lower-rds' and r['status'] == 'completed')
candidate = variant_spec(base, selected['changes'])
Path('output').mkdir(exist_ok=True)
with Path('output/candidate-01.json').open('x', encoding='utf-8') as f:
    json.dump(candidate, f, ensure_ascii=False, allow_nan=False, indent=2)
```

```powershell
.\.venv-web\Scripts\python.exe cli.py review --spec output/candidate-01.json --output-dir output/review-01
```

### 5.3 让 AI 试调补偿增益

**先检查两端的闭环稳定性和有效相位裕度，再比较反馈路的瞬态电压。** 仍用 40 W 三路反激，保持器件、负载、开关频率及补偿零极点不变。以工程中的 `KP` 为基准，在其 90%、95%、98%、102%、105%、110% 处试算。[六组补偿输入](AI_POWER_DESIGN/compensation.example.json)已经换算成绝对值。换工程后，先查本工程的可调参数及原值，再按比例生成输入。

```powershell
.\.venv-web\Scripts\python.exe cli.py variants --spec examples/40W_CCM_3OUT_FLYBACK.json --variants docs/AI_POWER_DESIGN/compensation.example.json
```

| 增益相对原值 | 两端最小相位裕度 | 20 V 时 OUT1 阶跃峰峰值 | 30 V 时 OUT1 阶跃峰峰值 |
|---|---:|---:|---:|
| 90% | 86.57° | 229.87 mV | 192.27 mV |
| 100% | 87.31° | 209.52 mV | 174.99 mV |
| 110% | 87.96° | 192.55 mV | 160.62 mV |

表中为计算值，取 `cases[].outputs[0].transient_V` 乘以 1000。该工程反馈路为 OUT1。每种增益取两个输入端点中较大的阶跃峰峰值，再选该值最小的方案。增益提高 10% 的 `gain-110` 在这七组中最小。将此项单独生成候选工程，按 5.2 节执行 `review`，两端各 60 项计算验收通过。落到实际补偿元件后还需核对带宽和元件容差。

换用其他工程时，先确认实际反馈路。任一端的闭环状态或裕度待核，或阶跃数据缺失时，单列该项并说明缺口。

二型补偿器可调整 `KP`、`fz1`、`fp1`，三型另有 `fz2`、`fp2`，频率单位为 Hz。只改变本工程启用的这些参数时，计算器可以复用同批基准。修改硬件或混合修改时重新求解。每个候选都从原工程出发，前一个候选换过器件也不会带入下一项。PSR、COT 和 LLC 沿用各自的控制模型。

<a id="compensate"></a>

### 5.4 从穿越频率选到实物阻容

**40 W 三路 CCM 反激的 OUT1 双向阶跃峰峰值可从 209.52 mV 降到 111.13 mV。** 这是 20 V 输入端的标称计算值。使用同一套快车道 TL431 二型网络，30 V 端也满足目标。下面的 150 mV 是这次选配设定的上限，保留原工程的验收规格。

在桌面「环路 → 标准阻容选配」中，目标穿越频率填 3200 Hz，相位裕度填 82°，频率允许偏差填 25%，阶跃上限填 150 mV。电阻、电容容差分别填 1%、10%，光耦电流传输比 CTR 暂取固定值。点「开始选配」查看对比，确认后点「应用到当前设计」。在「补偿参数」页可查反算用的实际阻容。保存工程前仍可重新选配。

| 标称工况 | 20 V 输入 | 30 V 输入 |
|---|---:|---:|
| 原穿越频率 → 候选 / Hz | 1521 → 2784 | 1863 → 3411 |
| 原最小相位裕度 → 候选 / ° | 87.31 → 84.40 | 89.37 → 87.19 |
| 原阶跃峰峰值 → 候选 / mV | 209.52 → 111.13 | 174.99 → 92.81 |

这里的穿越频率取最接近目标的下降穿越，相位裕度取全部有效 0 dB 穿越中的最小值。阶跃量在反馈路输出端口读取，取 10% → 90% 与 90% → 10% 两段响应合在一起的最高值减最低值。

**选值与复核。** 先按当前网络和两端的 K 因子整定结果生成候选，在各计算值两侧取相邻 E24 电阻和 E12 电容。按实际阻容反推补偿增益、零点与极点。目标频率处的增益和相位只用于预选。本例预选 188 组，前 16 组进行双端复算，最多对其中 3 组逐一复核容差。它是有限范围的搜索，结果仅代表所查组合。

本例选出 LED 串联电阻 1.2 kΩ、C1 为 8.2 nF、C2 为 330 pF。三项分别取上下偏差，共 8 组，每组都算 20 V 和 30 V。最低相位裕度为 83.14°，出现在 20 V、电阻上偏、C1 下偏、C2 上偏时。最大阶跃峰峰值为 113.62 mV，出现在 20 V、三项均上偏时。两项最坏结果来自不同组合。光耦 CTR、寄生电容、分压电阻和功率级参数在本例中固定。快车道正向设计会重新选取 LED 串联电阻，须另查 LED 偏置与光耦工作区。反算方式保留已填入的 LED 电阻。

**让 AI 复现。** [目标与容差文件](AI_POWER_DESIGN/compensation-targets.example.json)使用 V 表示阶跃上限，150 mV 写为 0.15。选配输出使用新的文件名。检查第一条命令返回成功，且本轮结果的 `status` 为 `selected`，再用新工程做独立验收。

```powershell
.\.venv-web\Scripts\python.exe cli.py compensate --spec examples/40W_CCM_3OUT_FLYBACK.json --targets docs/AI_POWER_DESIGN/compensation-targets.example.json --out output/rc-result.json --candidate output/rc-candidate.json
if ($LASTEXITCODE -eq 0) {
    .\.venv-web\Scripts\python.exe cli.py review --spec output/rc-candidate.json --output-dir output/rc-review
}
```

Python 使用 `design_api.design_compensation(spec, targets)`，成功后以 `design_api.compensation_project(spec, result)` 生成独立副本。MCP 的同名选配工具接收 `spec_json` 与 `targets_json` 字符串，只返回 JSON。输出契约为 `power-design.compensation.v1`。

| 字段 | 读写规则 |
|---|---|
| `fc_Hz`、`pm_deg`、`band_pct` | 标称两端都需满足目标裕度及频率范围。省略前两项时读取工程目标，频率默认允许上下 25% |
| `transient_V` | 与反馈路工程限值取较严者。两者都缺失时只列阶跃结果，未判定阶跃达标 |
| `r_pct`、`c_pct`、`gain_pct` | 按百分数输入，0 表示固定。第三项为光耦 CTR 或运放跨导 gm 的独立偏差，默认固定 |
| `baseline`、`selection.cases` | 比较原方案和候选标称工况。`issues` 为硬性检查异常，`target_misses` 为偏离标称整定目标 |
| `selection.corners` | `varied_pct` 列出实际变化量，`trials` 给出每一组双端结果，`extremes` 标明极值位置与偏差方向 |
| `updates` | 仅 `selected` 提供。复算前核对工程与候选标识。出现 `review` 时保留最接近方案供诊断，禁止写回 |

在所有已查角点，闭环须稳定，全部有效穿越的裕度均须严格大于 45°，穿越频率不得超过开关频率的六分之一及模型给出的更低上限，双向阶跃需完整并满足已设限值。偏离标称频率或整定裕度的角点另记入 `off_target_endpoints`。选配限于常规电压模式、峰值电流模式的二型和三型补偿。PSR、COT、LLC 保留专用整定流程。偏置、整机容差、仿真和实测分别核验。

<a id="opto"></a>

### 5.5 光耦的直流工作点与小信号增益

**直流偏置决定 LED 需要多少电流，工作点处的斜率决定环路增益。** 将 5.4 节的同一台 40 W 反激改用 VO617A 曲线，取参考 CTR 为 100%，上拉电源 10 V、集电极电压 5 V、上拉电阻 10 kΩ。三种温度下都需要 0.500 mA 集电极电流。室温时，LED 需要 0.963 mA，直流 CTR 为 51.91%，环路应使用 80.98% 的增量 CTR。

**在软件里复现。** 在「补偿参数」选择 TL431 快车道或独立偏置网络，打开「光耦模型」。也可从「环路 → 标准阻容选配」进入。原参考 CTR 按倍率填写，100% 填 1。确认实际控制器的上拉电源、集电极工作电压和 LED 支路偏置，核对低温、标称和高温三行。保存设置后，有现成阻容就执行「反推并写入环路页」，新设计可执行「开始选配」再应用。修改模型设置时保留原环路参数，反推或应用后环路才按新参数计算。固定 CTR 的旧工程可直接使用。

**从电流到增益。** 设发射极接地，控制器输入电流可忽略，光耦处于放大区。上拉电源为 Vpu，集电极与发射极之间的工作电压为 VCE，两者单位均为 V。上拉电阻 Rpu 以 Ω 表示。集电极电流 IC 和发光二极管正向电流 IF 均以 A 表示。环境温度 T 的单位为 ℃。在给定 VCE 下，读入相对于参考值 Cref 的曲线 k(IF,T)，按以下顺序求解。

1. IC = (Vpu − VCE) / Rpu。由 IC = IF × Cref × k(IF,T) 反求 IF。采用单调分段三次插值，在对数电流坐标中重建各温度的 IC 曲线。相邻温度间按相同 IF 线性插值，求根限制在两条曲线共同覆盖的区间。
2. 直流 CTR = IC / IF。对前式在固定温度和 VCE 下求导，增量 CTR = dIC/dIF = Cref × (k + IF × ∂k/∂IF)。例如室温下 IF 增加 10 µA，局部近似给出 IC 增加 8.10 µA。补偿公式中的 CTR 取这个斜率，原参考值随工程保留。
3. 在同一 IF、T 处读出 LED 正向压降 VF。与 LED 并联的电阻 Rbias 分担电流，TL431 阴极电流 IKA = IF + VF / Rbias。不装此电阻时填 0，旁路电流按 0 计。忽略其他直流支路，阴极电压 VKA = Vs − VF − IKA × R_LED。快车道的 Vs 取所选反馈路防反管前的电容端电压。独立偏置网络的 Vs 取设置的偏置电源。分别核对 LED 电流上限、阴极电流及电压上下限。设计时对照 [TI 光耦偏置说明 SSZTCW5](https://www.ti.com/document-viewer/lit/html/SSZTCW5) 与[所用 TL431 型号的工作条件](https://www.ti.com/lit/ds/symlink/tl431.pdf)。

**对照算例。** 按 5.4 节目标重新选配，得 R_LED = 910 Ω、C1 = 10 nF、C2 = 560 pF，Rbias = 1 kΩ。保持这套阻容，改变光耦温度。下表为计算结果，穿越频率取最接近目标的下降穿越。

| 温度 / ℃ | IF / mA | 直流 CTR | 增量 CTR | IKA / mA | 20 V 穿越 / Hz | 30 V 穿越 / Hz |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 0.866 | 57.71% | 86.75% | 1.986 | 3160 | 3871 |
| 25 | 0.963 | 51.91% | 80.98% | 2.046 | 2951 | 3614 |
| 75 | 1.253 | 39.89% | 64.91% | 2.264 | 2371 | 2900 |

高温下 20 V 端的 2371 Hz 已低于 2400 Hz 整定下限。三个温度分别检查标称值及 R_LED、Rpu、Rbias、C1、C2 的上下偏组合。电阻 ±1%，电容 ±10%，参考 CTR 固定。共 99 组、198 个端点，最低相位裕度 81.16°，最大双向阶跃峰峰值 135.31 mV。27 个端点偏离标称目标，硬性检查异常为 0。若产品要求全温都满足标称带宽，还需按该要求筛选。

**模型来源和边界。** 内置表从 [Vishay VO617A 数据手册 83430 图 5 和图 12](https://www.vishay.com/docs/83430/vo617a.pdf) 的典型曲线近似取点。CTR 以 25 ℃、5 mA、VCE = 5 V 归一，IF 范围 0.1 至 20 mA，温度 −55 至 100 ℃。100 ℃ 的 VF 由 75 ℃ 与 110 ℃ 两条曲线插值得到。算例参考 CTR 和偏置限值均为工程输入，批次离散性要按实购物料分档或实测数据另设。控制器给定的 VCE 是输入条件。模型保留原有 Rpu 与 C_opto 的极点，LED 正向压降和旁路电阻只参与直流检查。尚未求解控制器内部直流偏置、饱和恢复、LED 动态电阻和随偏置变化的光耦带宽。温度只作用于光耦曲线。

**导入自己的数据。** [CSV 模板](AI_POWER_DESIGN/optocoupler-template.csv)使用合成数据演示格式。每行依次为温度、IF（mA）、该点 CTR 与参考 CTR 之比、VF（V）。例如参考 CTR 为 120%，测得 72%，第三列填 0.6。每个温度至少三个电流点，按 IF 排序后 IC 须严格递增，VF 不下降。全表保持同一个 VCE，在界面中填入该电压。导入后工程保存曲线点与文件名，换电脑无需原路径。超出覆盖范围时停止该点计算。

**自动调用。** 使用[温度与选配目标文件](AI_POWER_DESIGN/optocoupler-targets.example.json)复现上表。运行后按 5.4 节检查状态，再独立评审新工程。

```powershell
.\.venv-web\Scripts\python.exe cli.py compensate --spec examples/40W_CCM_3OUT_FLYBACK.json --targets docs/AI_POWER_DESIGN/optocoupler-targets.example.json --out output/opto-result.json --candidate output/opto-project.json
```

Python 可直接调用 `design_api.optocoupler_point({"model":"VO617A"}, 1.0, 10000.0)`。自定义表使用 `design_api.read_optocoupler_curve(stream)`，其返回值按 A 存储。将返回值放入 `opto.rows`，设置 `model` 为 `table`，同时给出 `source`、`vce_V` 和三个温度。`targets.opto` 优先于工程的 `__comp.opto`。`gain_pct` 改变参考 CTR，求解器随之重算 IF 和斜率。读取 `selection.corners.trials[].temp_C` 及 `cases[].opto` 可追溯各端点的偏置。独立的整机容差和外部仿真不在这项选配检查内。

<a id="selection"></a>

### 5.6 按位号筛选电容和栅极电阻

**先读当前工程的器件清单，再给出候选。** 以 40 W 三路 CCM 反激为例，输入 20 V 至 30 V，OUT1 反馈。保持其他参数不变，给 C_O1A 指定四个备选料号，开通栅极电阻取 4.7 Ω 和 6.8 Ω，按两端较大的反馈路纹波峰峰值从小到大排列。

```powershell
$python = '.\.venv-web\Scripts\python.exe'
$spec = 'examples/40W_CCM_3OUT_FLYBACK.json'
& $python cli.py select --spec $spec --out output/parts.json
& $python cli.py select --spec $spec --plan docs/AI_POWER_DESIGN/selection.example.json --out output/ranking.json --candidate output/candidate.json
# 查阅 ranking.json，仅在 status 为 selected 时执行下一行
& $python cli.py review --spec output/candidate.json --output-dir output/independent-review
```

输出文件使用新名称，结果与候选工程分开保存。Python 先调用 `design_api.select_components(spec)` 读取清单，再传入[选型计划](AI_POWER_DESIGN/selection.example.json)作为第二个参数。用 `design_api.selected_project(spec, result)` 生成可编辑副本。MCP 工具同名，传入 `spec_json` 和可选的 `plan_json` 字符串，返回评审数据。保留同一进程可以节省反复启动的时间。

**表 5-1　计划输入与排序方式**

| 字段 | 输入 | 处理规则 |
| --- | --- | --- |
| `capacitors` | 位号对应料号列表 | 只允许清单内的可替换电容。阻抗曲线和专用热阻会锁定位号。更换时同步容量、ESR、ESL、额定值和 BOM 来源 |
| `parameters` | `Rs_on` 和 `Rs_off` 的备选值，单位 Ω | 使用当前工程支持的正数。电阻仅作为参数试调，未指定采购料号 |
| `objective` | 默认 `ripple_V`，另可选 `transient_V`、`loss_W` 或 `min_pm_deg` | 纹波、阶跃峰峰值取反馈路，单位 V。总损耗单位 W。前三项取两端最大值并求小，最小相位裕度取两端小值并求大，单位 ° |

组合数是各列表长度之积，最多 32 组，另算一次原设计。每组固定同一套硬件复算两端。先看 `results[].pending` 中的位号、工况、测量值和限值，再看 `ranking`。计算验收通过、闭环稳定、相位裕度严格大于 45°、适用的交叉调整率扫描完整且目标值有效，才参与排序。目标值相同优先少改器件，原方案参与比较。

**表 5-2　40 W 算例中的三种选择，开通电阻均为 6.8 Ω**

| C_O1A | 20 V 纹波 / mV | 30 V 纹波 / mV | 最大阶跃峰峰值 / mV | 最低相位裕度 |
| --- | ---: | ---: | ---: | ---: |
| 原件 EEUFR1H331L | 28.76 | 26.84 | 209.52 | 87.31° |
| P06　EEUFR1H471 | 28.61 | 26.70 | **204.91** | 86.38° |
| P08　HHXF500ARA221MJH0G | **22.13** | **20.66** | 213.70 | **87.68°** |

若首先压低纹波，P08 可降低约 23.0%，代价是阶跃峰峰值增加约 4.18 mV。重视阶跃时可把目标改为 `transient_V`。P01 与 P02 采用的 25 V 电容在低线承受 30.90 V，超过 22.5 V 降额限值，均被排除。P08 为贴片，原件为径向引线，换板前需核对焊盘与尺寸。额定纹波的温频条件和 ESL 取值依据见[器件库](../resources/components/example_passive_parts.json)。

`selected` 表示选出新候选，`keep` 表示保留原设计，`review` 表示无合格候选，`invalid` 表示输入需修正。更改工程或器件库后重新筛选。电气筛选不代替封装、容差、仿真和实测复核。MOS 和二极管原有的型号与曲线绑定保持不变。

## 6. 回归与开发约束

```powershell
python -m pip install -r requirements-dev.txt
# 如需运行 MCP 工具：python -m pip install -r requirements-mcp.txt
python tools/check_engine.py
python tools/check_engine.py --gui --reports
```

运行器串行启动白名单测试，每个脚本有超时，日志存入 `artifacts/checks/时间戳/`。不会运行 `update_*` 等文档修改脚本。GUI 测试只操作测试自己创建的窗口；真实报告测试在临时目录中创建并清理文件。

2026-10-22 基准留作历史对照。2026-12-19 基准在本轮加速前独立采集，覆盖全部七种拓扑。输入摘要、分后端误差及复测命令见[数值验证与服务选型](ENGINE_VALIDATION.md)。禁止自动覆盖基准。

`requirements*.txt` 固定的是本次 Windows/Python 3.13 实测依赖，不保证其他系统版本未经测试即可复现。

## 7. 服务边界与历史记录

AI 通过结构化输入试算并保留原工程。报告读取已算出的结果。若扩展为多人服务，需隔离用户文件、限制并发、管理取消和超时，并限定外部工具可调用的操作。现有本地接口不供公网直接使用。

服务初版的测试范围见 [2026-10-22 验收记录](ENGINE_SERVICE_QA_20261022.md)。
