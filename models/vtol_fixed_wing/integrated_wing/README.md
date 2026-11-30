# 主翼与机架一体 SLS 打印版

## 云翼 288 · 长翼一体版

- 圆顺轻量版：[`cloudwing_288_r2/cloudwing_288_r2.gasm`](cloudwing_288_r2/cloudwing_288_r2.gasm) · [打印与校核](cloudwing_288_r2/README.md)。
- 在 GenForm 打开 [`cloudwing_288/cloudwing_288.gasm`](cloudwing_288/cloudwing_288.gasm)。[外形参考、预览和打印说明](cloudwing_288/README.md)。

## 尾推版 · 一体起落脚

- 打样用 `tail_pusher_landing/tail_pusher_frame.stl`，单位毫米、比例 100%。四个起落脚从前后横梁向外伸，与主翼和机架一体打印。打印件 **191.5 × 290 × 45.3 mm**，PA12 估重 **61.7 g**。
- GenForm 预览：`tail_pusher_landing/tail_pusher_preview.gasm`。四个平底在同一着地平面，前后脚中心距 **69 mm**、左右 **74 mm**。按 2 英寸尾桨计算，机架平放时，桨尖离地 **13.2 mm**。接合和净空检查见 `tail_pusher_landing/pusher_verification.json`。
- 实际装机后要核对整机重心、实际桨距地面的余量，以及机尾下沉时的净空。起落脚尚未做跌落或着陆冲击验证，先做地面载荷和低高度着陆测试。

## 尾推版

- 机架打样用 `tail_pusher/tail_pusher_frame.stl`，毫米、100%。主翼、机架和尾推电机座一体打印，轻质尾翼仍胶接。打印件约 **191.5 × 290 × 36.3 mm**，PA12 估重 **56.5 g**。
- `tail_pusher/tail_pusher_preview.gasm` 引用精确 STEP，可做装配检查；`tail_pusher/tail_pusher_sweep.gasm` 额外显示参考桨盘，桨盘是净空参考，不是零件。
- 电机安装面位于平尾后方，四孔方形孔距 **6.6 mm**、孔径 **1.7 mm**，中心轴孔 **4 mm**。按 **Ø50.8 mm** 桨和 **4 mm** 轴向扫掠厚度校核，桨盘距尾翼至少 **15.6 mm**、距机架至少 **10 mm**，详见 `tail_pusher/pusher_verification.json`。这是参考电机与桨的静态几何检查；实际装机前核对孔距、机身长度、桨轴伸出量和线束净空。尾推版尚未重做结构与气动仿真，飞前要重新称量整机重心并进行地面试验。

## 圆顺过渡版

- 打样用 `faired_rail/integrated_wing_frame.stl`，单位毫米、比例 100%。四个电机座改成直径 15 mm 的圆座，椭圆截面的曲面接头直接融进主翼前后缘。外形 **186 × 290 × 34.6 mm**，PA12 估重 **56.8 g**。
- 看整机请打开 `faired_rail/mounted_tail/mounted_tail_preview.gasm`。轻质尾翼另做，两片垂尾接入平尾，平尾通过底部平座胶接在尾梁平台上。CAD 验证名义贴合面积 **136.25 mm²**，装配无实体干涉，见 `faired_rail/mounted_tail/tail_fit_verification.json`。飞行前按实际材料验证胶接强度。
- 机架的可编辑文件、STEP 和 `cad_verification.json` 在 `faired_rail/`；STL 读回为一个闭合实体，升力电机安装高度、孔位及翼内清粉通道通过检查。巡航电机仍装在机头，四孔方形孔距 **6.6 mm**，孔径 **1.7 mm**，中心轴孔 **4 mm**。尾部没有巡航电机座。
- 这是外形优化版。下方旧版的拓扑分析、载荷和气动结果不适用于新的接头；新外形尚未重跑结构或 CFD，飞行前先做载荷检查和地面试验。

## 双边梁同高融合版

- 打样用 `flush_rail/integrated_wing_frame.stl`，单位毫米、比例 100%。去掉跨在主翼上方的边梁中段，保留四个电机座原高度，梁端在主翼前缘和后缘接成同一个实体。包络 **186 × 290 × 34.6 mm**，PA12 估重 **56.8 g**。
- GenForm 快速预览：`flush_rail/integrated_wing_preview.gasm`。同目录有可编辑文件和 STEP。`flush_rail/cad_verification.json` 记录四处接合、翼面轮廓、安装孔、清粉和导出检查。
- 两侧电机座之间的载荷现在经过翼体传递。正式飞行前，先校核这处结构并对打印件做地面载荷试验；此版尚未重跑结构或外流场仿真。

## 上跨式双边梁融合版

- 打印用 `side_fused/integrated_wing_frame.stl`，导入单位选毫米、比例 100%。主翼和左右电机座之间的边梁通过斜面直接连成一体，保留原翼座。STL 读回为一个闭合实体，外形 **186 × 290 × 34.6 mm**，按 PA12 估重 **59.6 g**，比原版增加约 **0.5 g**。
- GenForm 快速查看用 `side_fused/integrated_wing_preview.gasm`；可编辑零件和 STEP 在同一目录。`side_fused/cad_verification.json` 记录两侧接合体积、安装孔、清粉通道和导出检查。尾翼还是单独的参考件。
- 下方载荷、配平和气动记录针对原版；双边梁融合版尚未重算结构或外流场。

## 原翼座融合版文件

- `cad/integrated_wing_frame.stl` 是打印件：**主翼与机架已经在 CAD 中融合，导出后仍是一个贯通、闭合的实体**。外形 **186 × 290 × 34.6 mm**，用毫米、100% 比例导入。主翼根部与前后翼座连成一体，不需要再装一片主翼。
- `cad/integrated_wing_preview.gasm` 是 GenForm 快速预览，直接显示打印网格和尾翼参考，不需要重算主翼与机架的建模历史。可编辑装配打开后如果视图空白，先打开这份预览。截图见 `assembly_preview.png`。
- `cad/integrated_wing_frame.gform` 是可编辑的 GenForm 零件；`cad/integrated_wing_frame.gasm` 是整机装配参考。尾翼、垂尾、电机、电池不属于这件 STL；尾翼仍建议用轻质材料另做。`.step` 保留原装配坐标。
- 按 PA12 1.01 g/cm³ 估算，打印件约 **59.1 g**，比同外形实心主翼与机架融合的估重约轻 **13.7 g**。打印件本身不能当作整机重量。

## 清粉和孔位

主翼保持 290 mm 翼展与原平面形状，改成 15% 厚的对称翼型，保留跨度方向的 1.25 mm 隔梁。完好翼壳最薄约 1.12 mm，尾缘约 0.94 mm。翼内四条通道各有翼根下表面口、翼尖口和中段下表面清粉口；CAD 通规验证前腔通径至少 1.95 mm、后腔至少 1.70 mm，中段开口至少 3.59 mm。第一次打印先把两翼通道逐条清通并复称；细通道是这件最需要做实物验证的地方。四组升力电机和前部巡航电机安装孔仍贯通，孔距和螺钉长度按实际电机复核。

## 结构和巡航预估

- `wing_structure.json` 基于最终融合 STEP 的左右翼实际截面。按整机 **100 g**、3g 椭圆分布载荷、翼根理想固定计算：每侧翼根弯矩约 **77.3 N·mm**，翼尖向上挠度约 **0.63 mm**，扭转约 **0.053°**。这是梁弯曲加截面扭转校核，未求融合根部的三维应力集中，也未做实物载荷试验。
- `trim/trim.json` 和 `trim/trim_cases.csv` 是主翼和平尾三维涡格法的配平计算。按 **100 g、16 m/s、重心在根前缘后 12 mm**，数值平衡点是主翼迎角约 **7.03°**、平尾安装角约 **−4.54°**。这个安装角是计算需求，装配图仍展示中立平尾，未设计配平机构。以打印件重心约 25.9 mm 计，若整机要达到 100 g 且重心在 12 mm，其余约 41 g 零件的合成重心需在根前缘前约 **8 mm**。先按实物称重和布置验证，再决定重心和尾翼安装角。
- 旧机架的 CFD 对比不能代替这个翼架一体版本的 CFD。这次复算的是薄翼面配平，没算新外形的黏性阻力、分离或旋翼滑流，也没重做整架拓扑优化；机架部分沿用了此前的 SIMP 侧板。
