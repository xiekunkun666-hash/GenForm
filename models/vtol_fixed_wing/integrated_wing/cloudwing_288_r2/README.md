# 云翼 288｜圆顺轻量版

GenForm 装配：[`cloudwing_288_r2.gasm`](cloudwing_288_r2.gasm)。[斜视](preview.png) · [俯视](preview_top.png) · [底视](preview_bottom.png)。外形沿用 [Stork VTOL 的实飞参考](https://flightory.com/wp-content/uploads/2026/04/4.jpg)，翼根过渡改为跟机身和翼面接顺的曲面，四个电机支架末端和起落脚根更宽。减重腔藏在机腹电池槽上方，从底部清粉。

## SLS 样件

- 主翼、机身、固定平尾和垂尾、五个电机座、四个起落脚仍是一件。两副翼、两升降舵和方向舵单独打。
- [`sls_bed_pa12.stl`](sls_bed_pa12.stl) 含六件，包络 **245.74 × 288.00 × 73.20 mm**，按毫米、100% 比例导入。按 PA12 1.01 g/cm³ 估计，整盘从 **121.34 g** 降到 **115.35 g**，示例起飞质量约 **191.95 g**。
- [几何报告](control_check.json) 记录了四个 Ø48 mm 升力桨盘、Ø50.8 mm 尾桨、五舵面每 5° 检查一次的 ±20° 行程、17 个清粉孔和 **50 × 24 × 14 mm** 电池槽。尾桨平放时离地 **13.2 mm**。样件出粉后逐个清通，再用实际电机、桨、电池和舵机试装。

## 仿真

[两档涡格配平](simulation/trim/trim_and_transfer.json) 使用新版几何和示例重心，20 m/s 细档配平为迎角 **6.91°**、升降舵上抬 **4.82°**，两档俯仰静稳定裕量 **9.5–10.1%**。

- [左前脚局部静载](simulation/structure/left_front_local.json)：固定翼内侧截面，在脚底施加同样的约 **5.82 N** 竖直力。0.65 和 0.48 mm 两档网格都得到约 **19%** 的根部应力 P95 降幅；细档脚底位移从 **0.081 mm** 降到 **0.070 mm**。这是局部对比，不是全机落地试验。
- [巡航 CFD](simulation/cruise/cruise_comparison.json)：3.0 和 2.5 mm 网格在同一配平工况得到了 **+2.10 N** 和 **−1.95 N** 平均升力，网格检查未通过。与涡格的[交叉检查](simulation/trim/trim_with_cfd.json)不支持切换到固定翼飞行。
- [四桨悬停 CFD](simulation/hover_powered/hover_comparison.json)：4.8 和 4.0 mm 网格的机架下压力约为 **0.413 N** 和 **0.407 N**，但俯仰力矩没通过两档网格与采样时段的检查。

这一版先打样和试装。全机单脚静载、带接触的落地冲击和拓扑优化需要按这份几何重新设置工况；暂不试飞。

生成脚本：[`cloudwing_288.py`](../../../../examples/vtol_fixed_wing/cloudwing_288.py)，用 `--refine` 生成这版。
