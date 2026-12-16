# 云翼 288 R5｜宽脚距版

[GenForm 装配](cloudwing_288_r5.gasm) · [俯视](preview_top.png) · [底视](preview_bottom.png) · [斜视](preview.png)

- 四个起落脚的脚掌各向外移 **9.625 mm**。左右脚距 **89.25 mm**，前后脚距 **29.625 mm**。前脚最靠近主翼轮廓的地方还收在里面 **2.26 mm**。四只脚和机翼、机身、电机座仍是一件，脚高不变。
- 按示例装机重心，重心在四脚围出的区域内，离最近边 **17.02 mm**。尾桨平放离地 **13.20 mm**，在俯仰和横滚各取 −4°、0°、+4° 的组合里，最小几何净空 **4.63 mm**。
- 主翼和平尾的空腔壁沿上下方向抽测，薄处约 **1.64 mm**；电池仓顶抽测薄处 **1.92 mm**。副翼槽旁缩窄了空腔，保留 **17 个清粉孔**。这些数值见 [设计检查](control_check.json)，翼缘和孔口不计入这组壁厚。
- 四条电机臂沿用 R3 拓扑优化所得的槽形，在 R5 实体上用两档局部网格复核了刚度。[拓扑报告](topology_report.json) · [槽形图](topology_density.png)

## 打印

[PA12 排版 STL](sls_bed_pa12.stl) 为 **243.64 × 288.00 × 73.20 mm**。按毫米、100% 比例导入：一件固定机架和五件活动舵面，PA12 排版估重约 **120.27 g**，示例装机约 **196.87 g**。先打样、清粉和试装，核对实际电机、桨、舵机和电池。

## 仿真复算

- [左前单脚 3g 静载](simulation/landing/left_front_static_comparison.json)：接头用 **0.688 / 0.458 mm** 两档网格。细网格最大位移 **18.12 mm**，在右翼尖；左前脚接头 P95 应力 **2.52 MPa**。两档分别差 **0.19% / 2.14%**。同一静载工况的 R4 约为 **9.18 mm / 1.69 MPa**。外移后脚的中段和翼下接头更容易弯，下一版优先补这个位置。
- [20 mm 左前脚先着地](simulation/landing/left_front_impact_comparison.json)：首次触地后 **6 ms** 内，左前脚峰值接触力 **34.72 N**，接头 P95 应力峰值 **5.59 MPa**。调整时间步、地面罚刚度和振动子空间后，各峰值最大变化 **2.52%**。在 GenForm 的「落地冲击」里点「播放三维动画」可看这段回放。
- [20 m/s 巡航 CFD](simulation/aero_recheck/paired/cruise_farfield/cruise_comparison.json)：3 mm 单档、迎角 **6.89°**、升降舵上抬 **4.52°**。平均升力 **0.631 N**，阻力 **1.134 N**，示例机重约 **1.931 N**；俯仰力矩前后半段差 **12.9%**。
- [四桨带架悬停 CFD](simulation/aero_recheck/paired/hover_powered/hover_comparison.json)：4.8 / 4.0 mm 两档的机架下压力约 **0.513 / 0.418 N**，相差 **22.5%**，俯仰力矩也没通过初筛。先做台架测力，别把这组结果用于 [固定翼切换](simulation/aero_recheck/paired/trim/trim_and_transfer.json)。
