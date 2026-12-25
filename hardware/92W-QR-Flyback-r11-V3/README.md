# 92 W 准谐振反激 · KiCad 工程

本目录对应 r11-V3 版图板。主输出为 60 V，辅助绕组为控制器供电。看原理图和修改 PCB 时，先将整个目录解压，再用 KiCad 10 打开 [QR_Flyback.kicad_pro](KiCad/QR_Flyback.kicad_pro)。保留项目库及其相对路径。

| 文件 | 用途 |
| --- | --- |
| [QR_Flyback.kicad_sch](KiCad/QR_Flyback.kicad_sch) | 可编辑原理图。共 55 个器件位号 |
| [QR_Flyback.kicad_pcb](KiCad/QR_Flyback.kicad_pcb) | 四层 PCB。板框约 119 mm × 75 mm |
| [QR_Flyback.kicad_dru](KiCad/QR_Flyback.kicad_dru) | 项目附加布线规则 |
| [BOM.csv](KiCad/BOM.csv) 与 [circuit.json](KiCad/circuit.json) | 板端位号、设计位号、料号、引脚和绕组对应关系 |
| QR.kicad_sym、QR.pretty、sym-lib-table、fp-lib-table | 项目符号、封装和库表。安装 KiCad 官方库以使用所引用的标准封装和可用的 3D 模型 |
| [ports.json](KiCad/ports.json) | 标明各支路起止焊盘、叠层及介质假设，供桌面版按图板重新提取寄生参数 |

## 在开关电源设计工作台查看

1. 进入电源单元，打开 **⑬ PCB 预览 → PCB 工程**。选择本目录下的 KiCad 工程，点击 **关联并预览**。首次加载需用本机 KiCad 的命令行工具和随附 Python。
2. 在 **2D 布局** 查找 D2，核对它对应的设计位号 D_SN1。使用 **分层查看** 检查铜层，在 **3D 装配** 检查器件位置。缺少实体模型的器件可按封装锚点定位。
3. 如需查看七组寄生回路，在 **仿真配置中心 → PCB 工程** 选择可写的输出目录，点 **重新提取**，然后点 **关联并预览**。图板旁的 ports.json 会自动读取。回填之前应单独核对当前电源设计的位号、拓扑和元件参数。

## 版本核对

本次用 KiCad 10.0.7 重新导出原理图网表，并检查 ERC、DRC、未连接项和原理图与 PCB 一致性。按随附工程规则，各项报告均为 0。此检查仅覆盖设计文件和已配置规则。制板前应按实际磁件、器件封装和使用条件另行核对机械装配、绝缘及热设计。

图板文件的 SHA-256 为 `c581077da796b5f4a1fa16aef835e0f1e8d5b2bebbf9c1d61c47f2a042611d0a`。
