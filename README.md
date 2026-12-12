# GenForm

[中文](README.md) | [English](README.en.md)

GenForm 由**泛化智能科技公司**设计。

GenForm 是面向人和 AI 协作的参数化三维建模软件。用户可以在图形界面中绘制草图、创建特征、修改尺寸；AI 或脚本可以通过 MCP 和本地接口执行建模命令、查询模型、保存文档和导出几何。

项目使用 **Python + PySide6 + QML + OpenGL** 构建桌面界面，使用 **OpenCascade（cadquery-ocp）** 进行几何计算。模型由有顺序的特征历史生成，修改上游参数后重新计算后续特征。

当前项目处于开发阶段，桌面窗口使用 Win32 原生窗口行为，建议在 **Windows** 上运行。模型长度单位为 **毫米（mm）**，世界坐标系 **Z 轴向上**。

## 目录

- [主要功能](#主要功能)
- [环境与安装](#环境与安装)
- [启动与配置](#启动与配置)
- [第一个零件](#第一个零件)
- [鼠标与快捷键](#鼠标与快捷键)
- [文档与导出](#文档与导出)
- [AI 与脚本接入](#ai-与脚本接入)
- [工程结构与开发](#工程结构与开发)
- [测试](#测试)
- [当前限制](#当前限制)
- [常见问题](#常见问题)

## 主要功能

| 类别 | 当前能力 |
| --- | --- |
| 二维草图 | 直线、中心线、矩形、多边形、圆、圆弧、椭圆、直槽口、圆弧槽口、样条、方程式曲线、点与文本 |
| 草图编辑 | 捕捉、框选、拖动、驱动尺寸、几何约束、剪裁、延伸、圆角、等距、镜向、移动、线性与圆周阵列、草图修复 |
| 实体建模 | 拉伸、旋转、扫描、放样、边界凸台，以及对应的加料和切除操作 |
| 特征修饰 | 圆角、倒角、孔、高级孔、螺柱、真实螺纹、筋、拔模、抽壳、包裹与分割线 |
| 阵列与镜像 | 线性、圆周、曲线驱动、草图驱动、表格驱动、填充、变量阵列与镜像 |
| 曲线与参考几何 | 螺旋线、坐标曲线、投影曲线、组合曲线、基准面、基准轴、坐标系、参考点、质心与边界框 |
| 特征历史 | 参数修改、重命名、删除、抑制与恢复、回滚、撤销与重做 |
| 三维视图 | 面与边拾取、标准视角、平移旋转缩放、显示样式、剖切、透视、外观和材质 |
| 文件与自动化 | `.gform` 文档、STEP/STL 导出、视图截图、本地 TCP 接口和 MCP 工具调用 |
| 仿真算例 | 结构静载、接触跌落、巡航 CFD、四桨悬停、过渡配平、拓扑优化和悬停估算；支持部分结果的三维回放 |

部分功能采用简化实现，例如边界凸台目前只处理一个方向的轮廓。使用前请阅读[当前限制](#当前限制)。

## 环境与安装

### 环境要求

- Windows 桌面环境；当前 GUI 包含 Win32 专用代码。
- Python：本地开发环境为 **3.13.0**，建议使用 Python 3.13。
- 支持 **OpenGL 3.3 Core Profile** 的显卡和驱动。应用使用 OpenGL 渲染 QML 场景和三维视图。
- Git：用于获取源码和同步修改。

项目目前没有安装包，也没有 `requirements.txt` 或 `pyproject.toml`。以下安装命令按源码直接使用的依赖编写；依赖表列出本地开发环境的实际版本，并不代表已验证所有版本组合。

| 依赖 | 用途 | 本地开发环境版本 |
| --- | --- | --- |
| PySide6 | Qt 窗口、QML 与界面控制 | 6.9.1 |
| numpy | 相机、拾取和几何数据计算 | 2.5.3 |
| PyOpenGL | OpenGL 渲染 | 3.1.10 |
| cadquery-ocp | OpenCascade Python 绑定，提供 `OCP` 模块 | 8.0.1.0.0 |

### 获取源码并安装依赖

在 PowerShell 中执行：

```powershell
git clone git@github.com:xiekunkun666-hash/GenForm.git
cd GenForm
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install PySide6 numpy PyOpenGL cadquery-ocp
```

SSH 克隆需要提前配置 GitHub SSH 认证，也可以使用 HTTPS：

```powershell
git clone https://github.com/xiekunkun666-hash/GenForm.git
```

下文统一直接调用虚拟环境中的 Python，无需激活虚拟环境。请在工程根目录运行命令。

### 仿真算例

打开零件或装配体后，在「仿真」页直接选工况。左侧「属性管理器」设置算例目录和参数，右侧显示报告和求解日志。算例默认取自当前文件所在目录。旧款尾推起落架使用配对的 `tail_pusher_frame.step` 和 `tail_pusher_frame.stl`；[Carrera 开架版](models/vtol_fixed_wing/integrated_wing/carrera_open_frame_topo/README.md) 核对同目录的 `carrera_open_frame_pa12.stl`、`carrera_open_frame.gasm` 和 `print_check.json` 后生成体网格。

[Carrera 短机头配平版](models/vtol_fixed_wing/integrated_wing/carrera_short_nose_trim/README.md) 的巡航 CFD 可指定升降舵上抬角；「过渡配平」给出九个速度点的定常估算。四桨悬停直接用装配体和示例设备的质量位置，不用旧版的电池位置。

[Carrera 宽翼一体版](models/vtol_fixed_wing/integrated_wing/carrera_smooth_wing/README.md) 收浅了主翼后缘，缩短了前电机臂，也能从同一面板运行这三种仿真。

[Carrera GT 翼尖双舱版](models/vtol_fixed_wing/integrated_wing/carrera_low_wing/README.md) 将升力电机座做进两侧翼尖舱，电池改为底部横装。

[云翼 288 R3](models/vtol_fixed_wing/integrated_wing/cloudwing_288_r3/README.md) 支持全机左前单脚静载、接触冲击、巡航 CFD、四桨悬停和过渡配平。打开 R2 可从「拓扑优化」生成 R3，不用手动跑脚本；结果有一体打印装配、支架密度图和复查报告。

云翼和 Carrera 的「巡航 CFD」「四桨悬停」默认用「快速预览」跑一档粗网格；悬停只算带机架的流场。要对比两档网格或有无机架的结果，在左侧切换到「双网格复核」。快速预览用来看流场，不参与过渡配平。已有结果可以直接在右侧选「算例报告」打开。

巡航和四桨悬停的右栏分开显示「计算检查」和「性能对比」。「计算检查」列出网格和采样前后半段变化最大的量、差值及报告中的上限。「性能对比」并列显示仿真值、目标值和差值；巡航用参考整机自重，悬停用报告设置的质量。尾推或整机质量缺数据时不计算对应差值。

求解可停止。「结构静载」和「落地冲击」各自运行。报告带有三维数据时，点「播放三维动画」：冲击显示从触地开始的位移时序，静载显示线性加载比例。中间视口支持旋转、暂停、拖时间轴、切换播放倍速和变形倍率。

巡航和悬停的「播放流场动画」让短尾迹沿求解后的三维平均速度场移动，颜色表示流速。选中某个切片才显示该处的速度云图，悬停还可从底部看桨下截面。云翼 288 R3 默认打开已保存的「三维快览」，无需重算；点右栏的「算例报告」可看定量复核。只保存切片的旧算例仍可播放切片流线。两种回放都支持暂停和倍速。巡航或悬停没通过网格和采样窗初筛时，右栏会显示警告。

求解器需在启动 GenForm 的 Python 环境中能导入 `numpy`、`scipy`、`trimesh`；结构和云翼三维拓扑还需要 `cvxopt`，巡航和四桨悬停需要支持 OpenCL 的 GPU，Carrera 和云翼拓扑需要 `shapely` 2.1、`manifold3d` 和 `Pillow`。`Pillow` 也用于导出悬停流场图。源码开发时也可从 `.venv/cad-deps` 加载。

「四桨悬停」用 Carrera 的打印 STL 和四个 Ø48 mm 轴向桨盘，尾推关闭。「双网格复核」在同一推力下对比有无机架的下洗、机架竖向力和俯仰力矩；报告列出两档网格和前后采样窗口的差异。推力按设定质量和估算重心分配，不预测实际桨叶转速、电机功耗或飞行配平。

「落地冲击」会先加密左前脚和机架的连接处，复算单脚 3g，再用三维有限元的振动子空间计算脚底与硬地的单向、无摩擦接触。落高默认 20 mm；计算从左前脚第一次触地开始。`left_front_static_comparison.json` 对比网格，`left_front_impact_comparison.json` 对比时间步、接触罚刚度和子空间大小；CSV 记录接触力历程。此算例用线弹性 PA12，不预测断裂和永久变形。

## 启动与配置

### 打开桌面窗口

```powershell
.\.venv\Scripts\python.exe main.py
```

启动时默认同时开启本地 AI 接口 `127.0.0.1:9631`。GUI 的几何内核运行在独立进程中，重算结果再交给界面显示。

可以在启动时打开已有文档：

```powershell
.\.venv\Scripts\python.exe main.py "C:\models\part.gform"
```

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `GENFORM_PORT` | `9631` | 桌面本地接口端口；设为 `0` 时关闭接口。连接窗口的 MCP 服务也读取此变量 |
| `GENFORM_SETTINGS` | `%APPDATA%\GenForm\settings.json` | 自定义设置文件位置，适合隔离测试配置 |

例如，更换本地接口端口：

```powershell
$env:GENFORM_PORT = "9632"
.\.venv\Scripts\python.exe main.py
```

关闭接口时使用 `$env:GENFORM_PORT = "0"`。这些 PowerShell 赋值只影响当前终端及其启动的进程；恢复默认端口可执行 `Remove-Item Env:GENFORM_PORT`。连接窗口的 MCP 进程需要使用与窗口一致的端口。

快捷键和右键手势轮可以在设置窗口中修改。用户设置独立于零件文档保存。

## 第一个零件

下面以“矩形底座 + 圆形通孔”为例：

1. 启动 GenForm，在左侧设计树或三维视图中选择**上视基准面（XY）**。
2. 点击“草图绘制”，或直接选择矩形工具进入草图编辑。
3. 绘制矩形，使用“智能尺寸”设置所需宽高，例如 `60 × 40 mm`。
4. 点击“完成草图”，再选择“拉伸凸台/基体”，输入 `12 mm` 并确认。也可以在草图编辑中直接选择拉伸，软件会先保存草图再打开参数面板。
5. 点击底座的顶面，再点“草图绘制”，绘制半径 `8 mm` 的圆，完成草图。
6. 选择“拉伸切除”并确认。在关联面上，切除默认朝实体内部“完全贯穿”。
7. 选择需要修饰的边，添加圆角或倒角。
8. 保存为 `.gform`，需要交给其他 CAD 或切片软件时导出 STEP 或 STL。

双击已有草图特征可以重新编辑草图。修改特征参数后，模型按历史顺序重新计算；出错的特征会在设计树中标红并显示原因，可以修改参数或撤销。

在草图中按 `D`，点直线、矩形边、圆或两个端点，再点空白处放下尺寸，即可输入数值。再次改数时双击标注。驱动尺寸在拖动时保持；括号里的参考尺寸只读，可以在属性管理器里切换。连续画线会保持相接的端点；打开水平／竖直捕捉后，画出的水平或竖直线也保持方向。`Ctrl` 点选多个图形或端点，再在属性管理器里添加几何关系。点关系图标后按 `Delete` 可以解除它。

在可关联的拉伸端面或侧面上画草图，标题会显示“关联端面”或“关联侧面”。改底座厚度，顶面上的草图会跟着移动；改底座宽度，侧面上的草图也会带着孔、凸台一起移动。

要换面，右键草图，选 **编辑草图平面 → 在模型上选面…**。视图会显示这个草图之前的实体，后加的凸台不会挡住原来的面。点一张平面后按回车或点 ✓ 确认，按 `Esc` 取消。找不到原面、面被分割或合并时也可用这个菜单重选；菜单里仍可直接选基准面。没有关联来源的平面可以作为固定平面使用。

草图中只有**封闭轮廓**参与拉伸。内层封闭轮廓作为孔处理；未闭合的线和构造线可以保留作参考，但不生成拉伸实体。“放弃草图”不会把本次编辑写入文档历史。

做多实体零件时，在**拉伸凸台 → 方式**选**新建实体**，即使新旧实体贴在一起或重叠，也会各自保留。选**合并结果**会把新料与它碰到的实体合并。左侧设计树的**实体**可逐块点选、隐藏或孤立。

**拉伸切除 → 切除范围 → 选定实体**可以只切指定的实体。点视图、实体树或面板中的名称即可选取；**所有碰到的实体**是原来的默认方式。编辑旧切除时看到的是该特征之前的模型。已关联的实体被上游合并、分割或移除后，请在面板里重新选取。接口可用 `list_bodies` 查询引用，再传给 `extrude.body_scope`。

已有实体可直接用 **特征 → 组合实体**（或按 `S` 搜“组合实体”）。先点目标实体，再点一个或多个工具体。**合并**把所选实体连成一块，**相减**从目标上去掉工具体占据的部分，**求交**只留下它们全都重叠的部分。勾选**保留工具体**可以继续用原来的工具体，没选的实体不参与任何运算。双击树上的组合特征可重新选体；需要看清原来的实体时，关掉**预览结果**。接口用 `list_bodies` 查引用，传给 `combine_bodies` 的 `target` 和 `tools`。

要把整个零件块连孔、圆角一起复制，在**线性阵列、圆周阵列、镜像**等命令里把**对象类型**切到**实体**，再从视图、实体树或面板里点要复制的块。复制出来的是独立实体；选**特征**则只复制选中的造型特征。先在树里选好实体再开命令，会自动带入选中的实体。要从模型上点阵列方向，先点面板上的方向标签；点**要复制的实体**切回选体。双击历史阵列或镜像可以改对象和参数，预览用的是当时的模型。接口使用 `list_bodies` 返回的 `ref` 列表作为 `bodies`。

导入的 STEP 实体也可以选来切除、组合和复制。把 STEP 加到已有零件时，选**新建实体**可保留独立的块；同一个 STEP 重开能认回原来的实体，换成新版本后请重选引用。

## 鼠标与快捷键

### 鼠标操作

| 操作 | 功能 |
| --- | --- |
| 左键 | 选择对象；草图编辑时绘制或选择图形 |
| Ctrl + 左键 | 加选对象 |
| 草图空白处拖动 | 框选图形 |
| 中键拖动 | 旋转视图 |
| Ctrl / Shift + 中键拖动 | 平移视图 |
| 滚轮 | 朝光标位置缩放 |
| 双击中键 | 适应全图 |
| 右键拖动 | 打开八方向手势轮，朝对应方向执行动作 |

建模与草图编辑各有一套手势轮，支持在设置中自定义。手势回到中心后松开可以取消。

表里是默认的 **GenForm / SOLIDWORKS** 操作。在 **设置 → 常规 → 三维鼠标操作** 可以改为 **Autodesk Fusion**：中键拖动平移，`Shift` + 中键拖动旋转。预设即时生效，下次启动仍会使用。

点三维视图右上角方块的面、棱或角，可以切到相应视角，保留当前缩放。点方块下方的重置按钮，恢复等轴测并适应全图。

### 常用默认快捷键

| 快捷键 | 功能 | 快捷键 | 功能 |
| --- | --- | --- | --- |
| Ctrl + N | 新建零件 | Ctrl + O | 打开文档 |
| Ctrl + S | 保存文档 | Ctrl + , | 打开设置 |
| Ctrl + Z | 撤销 | Ctrl + Y | 重做 |
| Delete | 删除选中对象 | S | 打开命令搜索 |
| Shift + S | 进入草图 | Space | 打开视图定向菜单 |
| L / R / C / A | 直线 / 矩形 / 圆 / 圆弧 | D | 智能尺寸 |
| T / O / M | 剪裁 / 等距 / 移动 | E / F | 拉伸 / 圆角 |
| Z | 适应全图 | Ctrl + 7 | 等轴测视图 |
| Ctrl + 1 / 2 | 前视 / 后视 | Ctrl + 3 / 4 | 左视 / 右视 |
| Ctrl + 5 / 6 | 上视 / 下视 | Ctrl + 8 | 正视于 |

草图内撤销、重做会一起恢复图形、尺寸和几何关系；退出草图后按特征历史撤销、重做。

按 `S` 或点标题栏的放大镜：不打字时列出当前工作区的常用命令，也可以输入“拉伸”、“Extrude”、“物料清单”等。用方向键选中、回车执行，`Esc` 关闭。之前自定义过的快捷键优先；可在设置里给命令搜索换键。

## 文档与导出

| 格式 | 用途 | 保留内容 |
| --- | --- | --- |
| `.gform` | GenForm 可编辑文档 | JSON 格式的特征历史、参数和零件属性；打开后重新计算几何 |
| `.step` / `.stp` | 与其他 CAD 交换模型 | 精确几何 |
| `.stl` | 交给切片等网格工作流 | 三角网格 |
| `.gasm` | GenForm 装配体（“新建 → 装配体”，或仿真页“装配检查”里保存） | JSON：零件文件的相对路径、各自的位置和转角、装配顺序；零件几何仍在各自的文件里 |
| `.gdrw` | GenForm 工程图（“新建 → 工程图”） | JSON：零件文件的相对路径、图纸、比例、视图位置、手标的尺寸、标题栏；可导出 PDF / DXF / SVG / PNG |
| `.png` | 记录或检查视图 | 通过截图命令保存三维视图画面 |

需要继续修改尺寸时应保存 `.gform`。STEP/STL 导出不会保留 GenForm 的参数化特征历史。

可把多个 `.step` / `.stp` / `.stl` / `.gform` 文件一起拖入窗口，也可在“打开”对话框中按 Ctrl / Shift 多选：多个文件自动组成装配体；已有装配体时批量追加。每个文件是独立零部件，可选中、移动、旋转、隐藏、孤立和删除，并保留源文件的坐标，不自动排开或融合。当前零件有实体时会保留为装配体的第一个零件。装配体的“插入零件”也支持多选。加载失败的文件会显示错误，其余文件继续显示。

单个 STEP 仍导入成可继续建模的新零件；单个 STL 以装配体网格组件打开。STL 支持 ASCII 和二进制格式，按毫米读取，用于显示和摆放，不支持精确实体测量、干涉检查、布尔建模或 STEP 导出。包含 STL 的装配体可保存成 `.gasm`，它引用源文件路径；移动工程时需一起带上源文件。

## AI 与脚本接入

GUI 和 AI 通过同一套命令修改文档。修改命令等待几何重算后再返回，结果包含特征状态和模型尺寸；查询命令可以读取特征、边、面和用户当前选择。

### MCP：连接正在运行的窗口

先启动 GenForm，再由支持 MCP stdio 的客户端启动：

```powershell
.\.venv\Scripts\python.exe -m genform.api.mcp_server
```

仓库中的 `.mcp.json` 已包含配置，但其中的 Python 路径和工程目录是开发机绝对路径。其他机器需要按实际位置修改，例如：

```json
{
  "mcpServers": {
    "genform": {
      "command": "C:\\projects\\GenForm\\.venv\\Scripts\\python.exe",
      "args": ["-B", "-m", "genform.api.mcp_server"],
      "cwd": "C:\\projects\\GenForm"
    }
  }
}
```

不想管工作目录的话，用根目录下的启动器 `genform_mcp.py`，配置里只写两个绝对路径即可（它和 `-m genform.api.mcp_server` 等价，同样接受 `--headless`）：

```json
{
  "mcpServers": {
    "genform": {
      "command": "C:\\projects\\GenForm\\.venv\\Scripts\\python.exe",
      "args": ["C:\\projects\\GenForm\\genform_mcp.py"]
    }
  }
}
```

Claude Code 里一条命令就能接上：

```powershell
claude mcp add genform -- "C:\projects\GenForm\.venv\Scripts\python.exe" "C:\projects\GenForm\genform_mcp.py"
```

软件里点标题栏右边的齿轮 → “AI 接口”，可以直接复制按本机路径填好的这几段。

这种模式操作当前窗口中的文档，用户可以看到模型变化。建议先让 AI 用 `get_model` 检查当前内容，再执行修改。

### MCP：无界面建模

```powershell
.\.venv\Scripts\python.exe -m genform.api.mcp_server --headless
```

无界面模式在 MCP 进程内持有独立文档，不需要启动桌面窗口，适合生成模型和导出文件。`screenshot`、`set_view` 等依赖窗口的命令不可用。无界面标志属于 MCP 模块，不是 `main.py` 的启动参数。

MCP 适配使用标准输入输出传输 JSON-RPC，声明的协议版本为 `2024-11-05`，提供初始化、工具枚举和工具调用。日志写到标准错误；直接在终端启动后等待输入是正常状态。

### 取消、超时与断连

- MCP 在执行工具时仍接收输入。客户端停止请求时，应发送 `notifications/cancelled`，参数为 `{"requestId": 原请求ID}`；关闭 MCP 标准输入也会取消未完成的请求。仅在 WebUI 上改变按钮状态，而不发送取消或关闭连接，GenForm 无法得知用户按了停止。
- 窗口模式会断开该请求的等待连接，并通知 GUI 停止**属于这个请求**的内核任务；必要时终止并重新创建独立内核进程，不关闭主窗口，不清空文档，不取消其他连接的任务。
- TCP 请求可附带唯一字符串 `request_id` 和 `timeout_s`（大于 0、不超过 300 秒）。另开连接发送 `{"cmd":"cancel_request","request_id":"原请求ID"}` 可取消；请求连接断开也会触发取消。未提供时，接口生成请求 ID 并使用 300 秒总时限。
- MCP 窗口模式向 TCP 传递 285 秒总时限，MCP 请求自身上限为 290 秒；内核另有单步 120 秒与整项任务 300 秒看门狗。进度消息只重置单步计时，不延长总时限。
- 取消或超时**不是事务回滚**。特征可能已经写入文档；使用 `get_model` 查看 `busy`、`model_stale`、`progress`、`query_progress`，再决定修改参数或撤销。断连后不会自动重发修改命令，避免重复添加特征。
- 无界面模式仍使用进程内同步内核：取消会结束协议层的等待并丢弃迟到回复，但不能保证中断正在执行的 OpenCascade 原生调用。需要可强制停止且保留窗口文档的自动化时，使用窗口模式；本修复也不替代宿主 WebUI 自己的停止请求转发。

### 本地 TCP 接口

桌面接口监听 `127.0.0.1:9631`，使用 UTF-8 编码，**每行一个 JSON 请求、每行一个 JSON 应答**。这是原始 TCP 协议，不能作为 HTTP 地址在浏览器中访问。

```json
{"cmd": "tools"}
{"cmd": "get_model", "args": {}}
{"cmd": "sketch", "args": {"plane": "XY", "shapes": [{"type": "rect", "cx": 0, "cy": 0, "w": 60, "h": 40}]}}
{"cmd": "extrude", "args": {"distance": 12}}
```

以下 Python 示例连接已启动的窗口，创建一个底座、给竖边倒圆角，并保存文档和 STEP。示例会向当前文档添加特征，建议在空白文档中执行。

```python
import json
import os
import socket
from pathlib import Path


def call(command, **args):
    port = int(os.environ.get("GENFORM_PORT", "9631"))
    with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
        connection.settimeout(320)
        with connection.makefile("rwb") as stream:
            request = {"cmd": command, "args": args}
            stream.write((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
            stream.flush()
            result = json.loads(stream.readline().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(result.get("error", "GenForm 命令失败"))
    return result


sketch = call("sketch", plane="XY", shapes=[
    {"type": "rect", "cx": 0, "cy": 0, "w": 60, "h": 40}
])
call("extrude", sketch=sketch["id"], distance=12)
call("fillet", edges="|Z", radius=3)
print(json.dumps(call("get_model"), ensure_ascii=False, indent=2))

output = Path("build/example").resolve()
output.mkdir(parents=True, exist_ok=True)
call("save_document", path=str(output / "base.gform"))
call("export", path=str(output / "base.step"))
```

### 设计检查与视图操作

- 设计检查由用户手动触发：完成建模后点击“评估 → 设计检查”。打开装配、插入或移动零件不会自动检查；状态栏“日志”只展开已有结果。
- 日志右上角“清除日志”会清空报错、警告、计数及场景红叉/标红；正在返回的旧结果不会重新出现。清除不修改几何，也不表示问题已修好，再次点击“设计检查”才重新检查。
- 模型修改后，已有检查结果标为过期，并移除旧的场景错误标记；不会后台重新计算。
- 零件和装配体进入孤立模式后，视图顶部均显示“退出孤立”按钮，退出后恢复原来的隐藏状态。
- 左键从左往右框选完整落在框内的对象，从右往左框选与矩形相交的对象；装配支持同时选择多个组件，按 Ctrl 累加。隐藏组件不参与框选，属性编辑仍针对主选组件。
- 鼠标旋转、平移或缩放时保持所选显示样式，带边线上色不会在移动时暂时变为纯上色。

### 常用命令

| 用途 | 命令 |
| --- | --- |
| 获取工具与参数格式 | TCP 请求 `tools`；MCP 请求 `tools/list` |
| 创建特征 | `sketch`、`extrude`、`fillet`、`chamfer` 及特征表登记的其他命令 |
| 编辑历史 | `edit_feature`、`delete_feature`、`rename_feature`、`suppress_feature`、`rollback`、`undo`、`redo` |
| 查询模型 | `get_model`、`list_edges`、`list_faces`、`get_selection` |
| 文档与导出 | `new_document`、`open_document`、`save_document`、`export` |
| 外观与视图 | `set_material`、`set_appearance`、`set_view`、`screenshot` |

参数以工具清单中的 JSON Schema 为准。长度使用毫米，草图角度使用度；草图坐标位于所选平面的二维坐标系中。XY 法向为 +Z，XZ 法向为 -Y，YZ 法向为 +X。

边可以使用 `"all"`、`"|Z"`、`">Z"`、`"<Z"` 等选择器，也可以先调用 `list_edges` 获取中点，再传入 `[{"point": [x, y, z]}]`。修改特征示例：

```json
{"cmd": "edit_feature", "args": {"id": "f2", "params": {"distance": 20}}}
```

返回 `ok: false` 时应检查 `error` 和模型状态。几何失败的特征通常仍留在历史中，需要修改参数或 `undo`；不能把失败应答理解为这一步从未写入文档。`new_document` 会清空文档，调用前应保存需要保留的内容。

## 工程结构与开发

```text
GenForm/
├── main.py                 # 轻量入口，处理多进程启动
├── ARCHITECTURE.md         # 分层、线程、特征引用与实现细节
├── .mcp.json               # MCP 客户端配置，路径需按本机调整
├── genform/
│   ├── bootstrap.py        # 装配窗口、会话、内核和本地接口
│   ├── app.py              # 界面控制器
│   ├── actions.py          # 动作、默认快捷键和手势轮
│   ├── forms.py            # 参数面板数据
│   ├── commands.py         # 命令注册与参数格式
│   ├── features.py         # 特征定义与参考几何计算
│   ├── document.py         # 特征历史、撤销重做与文档读写
│   ├── session.py          # 命令执行、重算与结果通知
│   ├── sketcher.py         # 草图编辑器
│   ├── sketchgeom.py       # 二维图形与算法
│   ├── api/                # TCP 服务、MCP 适配和 JSON 编码
│   ├── kernel/             # OpenCascade 几何计算与工作进程
│   └── view/               # 相机、拾取与 OpenGL 绘制
├── qml/                    # 窗口、工具栏、设计树、参数面板与主题
└── tests/                  # 单元测试与桌面冒烟测试
```

主要数据流：

```text
界面操作 / MCP / TCP
        ↓
commands → session → document
               ↓
        几何内核重算
               ↓
        模型状态 / 三维显示 / 命令应答
```

文档保存特征数据，实体由特征重新计算生成。GUI 使用独立内核进程；测试和无界面 MCP 使用同步内核。三维视图按需重绘，避免空闲时持续刷新。

新增特征通常需要在 `genform/features.py` 的 `SPECS` 中登记参数，在 `genform/kernel/features.py` 中实现并注册计算函数，再补充对应几何测试。更多实现规则见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 测试

### 单元测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -t .
```

测试覆盖几何内核、特征、命令会话、草图编辑与部分视图数学。单元测试不启动桌面主窗口，但内核测试需要安装 OpenCascade 依赖。

### 桌面冒烟测试

```powershell
.\.venv\Scripts\python.exe -m tests.smoke_cad_workflow
.\.venv\Scripts\python.exe tests\smoke_gui.py
.\.venv\Scripts\python.exe tests\smoke_ui.py
.\.venv\Scripts\python.exe tests\smoke_features.py
.\.venv\Scripts\python.exe tests\smoke_sketch.py
.\.venv\Scripts\python.exe tests\smoke_sketch2.py
.\.venv\Scripts\python.exe tests\smoke_quit.py
```

- `smoke_cad_workflow.py`：不弹桌面窗口，用 Qt 按键和点击验证命令搜索、面上草图、切除范围、组合实体、实体阵列、编辑历史特征、鼠标预设和视角方块。
- `smoke_gui.py`：通过本地接口验证建模、错误处理、撤销、尺寸修改、截图、导出和保存。
- `smoke_ui.py`：模拟鼠标操作并抓取实际窗口画面。
- `smoke_features.py`：特征页和参考几何的交互检查。
- `smoke_sketch.py` / `smoke_sketch2.py`：草图工具与编辑操作的交互检查。
- `smoke_quit.py`：检查建模后是否正常退出。

除了离屏运行的 `smoke_cad_workflow.py`，这些脚本会启动桌面窗口；涉及屏幕抓图的脚本运行时避免遮挡测试窗口。默认输出位于 `build/smoke/`，包含截图、日志和导出文件；`smoke_gui.py` 也接受自定义输出目录。`build/` 已在 Git 中忽略。

## 当前限制

- **草图约束目前只作用于同一草图。** 等距、镜向、阵列和转换引用生成的是当时的拷贝。智能尺寸暂不支持角度标注。
- **多实体建模**：指定范围切除、组合和复制都需要稳定的实体引用。几何完全相同且重叠的 STEP 实体，以及部分分割产生的实体可以单独显示，暂不能作为关联对象。指定范围的切除暂不能作为阵列或镜像的**特征**对象，可复制切过的整块实体。
- **面上草图。** 可关联单轮廓拉伸留下的唯一平端面。其他平面用固定基准面绘制，面移动时不会跟随。
- **仿真是估算。** 静力分析把零件切成小方块求解（应力约 ±20%，尖角处偏低）；风阻只按迎风面积和阻力系数算，不是流场计算；装配顺序只试 ±X ±Y ±Z 六个方向的直线装入。尚无模态、热、疲劳分析。
- **拓扑引用是简化实现。** 边、面坐标引用依靠附近几何匹配；上游尺寸大幅变化后可能需要重新选择引用。
- **部分特征有范围限制。** 边界凸台目前使用放样算法；包裹仅支持圆柱面；筋只支持平行于草图的延伸；拔模为中性面拔模。
- **阵列与镜像有对象限制。** 复制指定特征时需要该特征生成的工具体，如拉伸、旋转、扫描、放样、孔和螺柱；圆角、抽壳等修改特征不能按同样方式复制。
- **三维草图目前通过坐标输入。** `sketch3d` 和曲面曲线并非在三维视图里直接用鼠标绘制。
- **螺纹生成真实几何。** 计算可能较慢，尚无装饰螺纹线。
- STL 作为网格参考加载，不转换为可编辑的精确实体；还没有安装包。

## 常见问题

| 现象 | 检查与处理 |
| --- | --- |
| `ModuleNotFoundError` | 确认使用安装了依赖的同一个 Python；`OCP` 模块由 `cadquery-ocp` 提供 |
| 窗口启动失败或三维视图异常 | 查看终端中的 Qt/OpenGL 日志，检查显卡驱动和 OpenGL 3.3 支持；远程桌面或虚拟显卡环境需单独验证 |
| MCP 连不上 GenForm | 先启动窗口，确认窗口与 MCP 的 `GENFORM_PORT` 一致；独立建模可使用 `--headless` |
| 本地 AI 接口未开启 | 检查端口是否被占用、`GENFORM_PORT` 是否为 `0`；窗口可启动但接口绑定失败时不会提供 TCP 服务 |
| 拉伸没有生成实体 | 检查轮廓是否闭合、是否全部为构造线，以及特征错误信息 |
| 圆角或倒角失败 | 尝试较小尺寸并检查选中的边；用 `edit_feature` 修正参数或撤销失败特征 |
| 无界面模式不能截图 | 截图和视角命令依赖 GUI，应使用连接窗口的 MCP 模式 |
| 导出文件无法继续参数化编辑 | 同时保存 `.gform` 文档；STEP/STL 用于交换几何，不保留本项目的特征历史 |