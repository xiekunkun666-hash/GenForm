# 云翼 288｜长翼一体机架

打开 [`cloudwing_288.gasm`](cloudwing_288.gasm)。[斜视](preview.png) · [俯视](preview_top.png) · [底视](preview_bottom.png)。

主参考是 [Flightory Stork VTOL 的实飞照片](https://flightory.com/wp-content/uploads/2026/04/4.jpg)（[原厂图集](https://flightory.com/product/stork-vtol/)）。借用它的细长主翼、翼内侧电机支架和圆机头；这版保留独立方向舵的常规平尾与四个起落脚，电池从机腹装入，机头直接由承力机身成形。

## SLS 样件

- 主翼、机身、固定平尾和垂尾、五个电机座、四只起落脚融合成一个闭合件。两片副翼、两片升降舵和方向舵分开打印，用销轴装配。
- [`sls_bed_pa12.stl`](sls_bed_pa12.stl) 装下全部六件。包络 **245.74 × 288.00 × 73.20 mm**，单位毫米、比例 100%。按 PA12 1.01 g/cm³ 估计六件共 **121.34 g**；含示例设备的总质量约 **197.94 g**，重心距机头约 **89.0 mm**。
- 按四个 Ø48 mm 升力桨盘检查，主翼和桨盘的最小俯视间隔约 **6.58 mm**；尾翼和桨盘的最小俯视间隔约 **5.87 mm**。Ø50.8 mm 尾推桨平放时离地 **13.2 mm**。五舵面在 ±20° 范围内每 5° 检查一次；15 个清粉孔和 **50 × 24 × 14 mm** 电池槽的检查见 [`control_check.json`](control_check.json)。打样后逐个清粉，用实际电机、桨和舵机试装。

## 配平与流场

[两档涡格配平](simulation/trim/trim_and_transfer.json)使用新版翼面与示例重心。20 m/s 时，细档得到约 **7.20°** 迎角、**5.85°** 升降舵上抬；两档俯仰静稳定裕量为 **11.7–12.3%**。固定翼巡航用副翼控制滚转、升降舵控制俯仰，方向舵控制偏航。

- [巡航 CFD](simulation/cruise/cruise_comparison.json)：3.6 mm 和 3.0 mm 网格的平均升力分别为 **0.057 N** 和 **1.815 N**，俯仰力矩还换了方向。细档单独的结果不足以支持切换到固定翼飞行，见[交叉检查](simulation/trim/trim_with_cfd.json)。
- [四桨悬停 CFD](simulation/hover_powered/hover_comparison.json)：用致动盘代替桨叶。4.8 mm 和 4.0 mm 网格上，机架受到约 **0.43 N** 和 **0.42 N** 的平均向下气动力；整组结果超出初筛阈值，以趋势为参考。

先按外形和装配样件打样，暂不试飞。起落脚静载、带接触落地冲击和拓扑优化要按新版几何重算。

生成脚本：[`cloudwing_288.py`](../../../../examples/vtol_fixed_wing/cloudwing_288.py)。
