# Carrera｜短机头配平样机

打开 [`carrera_short_nose_trim.gasm`](carrera_short_nose_trim.gasm)。[GenForm 斜视图](preview.png) · [俯视图](preview_top.png)。机头还是主翼的圆弧前缘，电池横放在翼根，电控从下方装。按示例配件，整机 **193.33 g**，重心距机头 **90.98 mm**，比上一版前移 **8.14 mm**。

## 打样

- 主翼、固定尾翼、尾梁、四只起落脚和各电机座是一件。两副翼、两升降舵和方向舵另打，用销轴装上。固定骨架 **213 × 288 × 69 mm**。
- [`sls_bed_pa12.stl`](sls_bed_pa12.stl) 包含全部六件，排版 **236.34 × 288 × 69 mm**，PA12 估重 **116.73 g**，比上一版的印件轻 **12.33 g**。切片按毫米、100% 比例导入。
- 电池槽按长 **50 mm**、宽 **24 mm**、厚 **14 mm** 的电池检查，示例质量 **40 g**。电池厚于翼根，会露出上表面，用绑带固定。按实际配件重称并量重心。
- 四个升力桨和尾推桨都有几何净空。五个舵面在 −20° 至 +20°、每 5° 采样检查时未干涉。打印孔按 1.50 mm、销轴按 1.2 mm 设计；先用样件核对 SLS 孔径和转动间隙。见 [`control_check.json`](control_check.json)。

## 这版算到哪了

| 算例 | 结果 |
| --- | --- |
| [固定翼与舵面](simulation/trim/trim_and_transfer.json) | 两档涡格都在 19 m/s 算到约 7.2° 迎角、约 6.4° 升降舵上抬的配平点，静稳定裕量约 10%。同一模型中，右副翼上抬、左副翼下压产生右滚趋势；方向舵后缘往右产生右偏趋势。 |
| [巡航 CFD](simulation/cruise/cruise_comparison.json) · [细网格](simulation/cruise_refined/cruise_comparison.json) | 用打印网格和实际偏转的升降舵，在同一迎角跑了 3.6、3.0、2.4 mm 三档网格。升力改变符号，细网格甚至给出负阻力；这组 CFD 未收敛，不能用来定巡航速度或关升力桨时机。没有加入电池外形、舵机或尾推吹流。 |
| [四桨悬停](simulation/hover_powered/hover_comparison.json) · [下洗图](simulation/hover_powered/hover_flow.png) | 四个 Ø48 mm 桨盘以整机重量为总推力时，4 mm 网格算出机架被下洗往下压约 0.57 N，净升力约 1.32 N，低于 1.90 N 自重。两网格竖向力差约 5.7%，俯仰力矩没通过比较。 |
| [定常过渡](simulation/trim/trim_and_transfer.json) | 九个速度点做了力平衡估算。按悬停下洗外推，平衡悬停需要前桨约 0.94 N/个、后桨约 0.42 N/个。这是所需推力，不是电机推力实测；过渡末端也没通过巡航流场核对。 |

**暂不试飞。** 下一步先用实际电机和桨做推力台架试验，再复核巡航流场。新版落地冲击和拓扑优化要另设载荷和模型，旧款的报告不能代用。GenForm 的「评估 → 垂起仿真」可重跑本装配的巡航 CFD、四桨悬停和过渡配平。

生成脚本：[`carrera_streamline.py`](../../../../examples/vtol_fixed_wing/carrera_streamline.py) 的 `--trim` 模式。
