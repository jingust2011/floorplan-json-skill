# 户型识别技能 · floorplan-recognizer

丢一张户型平面图进来，产出可直接建 3D 的户型 JSON：**墙、房间、门窗、家具**，坐标是真实毫米。

适配位图（营销效果图、售楼处户型图、CAD 截图、扫描件）与矢量图（DXF / DWG / 矢量 PDF）。
产出的结构文件可直接导入 [开物有间 3droom](https://www.workerx.cn) 后台，家具按原图位置摆放。

## 它解决什么问题

市面上大多数"户型识别"卡在两件事上：

1. **效果图/渲染图识别不了**——纯 CV 管线假设"白底黑线+厚墙+轴线"，营销图一进来就崩；
2. **只出墙和房间，没有家具**——3D 里只能靠规则猜家具位置，一看就假。

这个技能把路线倒过来：**读图（多模态）负责理解，脚本负责几何**。
读图结果写进一份 `plan.json`（房间多边形 + 门窗线段 + 家具中心点），
`from_plan.py` 把它编译成严格几何：坐标吸附共边、按两侧房间判内外墙、转角闭合、
门窗按墙切洞、家具夹进房间、面积鞋带公式复算、外轮廓归零。

## 安装

```bash
# 1) 下载本仓库，整个文件夹放到 skills 目录
git clone https://github.com/jingust2011/floorplan-json-skill.git
cp -R floorplan-json-skill ~/Doubao/skills/floorplan-recognizer

# 2) 装依赖（位图路线只需 numpy/opencv/pillow；DXF 路线另需 ezdxf）
pip3 install -r floorplan-json-skill/requirements.txt

# 3) 自检
cd ~/Doubao/skills/floorplan-recognizer && python3 scripts/selftest.py
```

装好后在对话里丢一张户型图 + 一句「识别这个户型」即可。

### 国内网络

GitHub 网页在国内偶发打不开（git 协议走 HTTPS 常超时），但**文件直链是通的**（5MB 约 5 秒）。
装不上就用直链下载压缩包，解压后放进 Agent 的 skills 目录，效果与 clone 完全一样：

```
https://github.com/jingust2011/floorplan-json-skill/archive/refs/heads/main.zip
```

### 装到别的 Agent

任何支持 `SKILL.md` 目录的 Agent 都能用：把整个 `floorplan-recognizer/` 文件夹放进它的 skills 目录即可
（豆包：`~/Doubao/skills/`；Claude Code：`~/.claude/skills/`）。Agent 只要读到 `SKILL.md` 就知道怎么干活，
不需要额外注册。

## 用法

```bash
S=<技能目录>/scripts

# ① 量轴线：把图上长墙的像素坐标列出来，并出一张带编号的标注图
python3 $S/gridscan.py 平面图.png -o grid.png

# ② 读图写成 plan.json（分格草表 → 房间多边形 / 门窗线段 / 家具中心点）

# ③ 编译成三份产物
python3 $S/from_plan.py plan.json -o ./fp_out
```

产物：

| 文件 | 用途 |
|---|---|
| `户型结构.json` | housespec/1 通用契约：walls / rooms / openings / furniture |
| `<名字>.kj.json` | 与酷家乐导出同构，**直接拖进 3droom 后台第 1 步**，含家具 |
| `核对图.png` | 墙/房间/门窗/家具画在同一张图上，给客户确认 |

矢量输入（毫米级，优先）：

```bash
python3 $S/recognize.py 图纸.dxf -o ./fp_out     # DXF / 矢量 PDF
python3 $S/recognize.py 图纸.dwg -o ./fp_out     # DWG 自动转 DXF（内置 macOS arm64 LibreDWG）
python3 $S/pipeline.py 平面图.png --size 14000 12000 -o ./fp_out   # 全自动位图管线
```

## 实测（4 张真实户型图）

| 图 | 图种 | 房间 | 墙 | 门窗 | 家具 | 净面积 | 得房率 |
|---|---|---|---|---|---|---|---|
| A 95㎡ | 米色营销渲染图 | 11 | 27 | 18 | 28 | 118.9㎡ | 75% |
| B 10.94×9.60m | 黑白 CAD | 6 | 11 | 15 | 13 | 91.9㎡ | 93% |
| C 118㎡ | 灰阶高修渲染稿 | 15 | 25 | 16 | 31 | 215.5㎡ | 93% |
| D 6400×8500 | 详细 CAD 复式二层 | 8 | 11 | 18 | 20 | 54.4㎡ | 90% |

四张图的读图样例在 `assets/examples/plan_{A,B,C,D}.json`，对应核对图 `example-*-check.png`。

## 准确率边界

- **比例**：有尺寸链的按尺寸链算（±1~2%）；只标总面积的按面积反推（±3~5%）；什么都没有的是估算，必须声明；
- **墙厚**：外墙 240 / 内墙 120 默认，图上标了以图为准；承重墙按厚度启发式，不作结构依据；
- **家具**：类别与位置来自图，尺寸取标准件（49 件模型库，±100mm）；虚线、被文字压住的会漏，宁可漏不编；
- **房间名**：图上没写名时按家具与面积推断。

## 目录

```
scripts/
  from_plan.py      主路线：plan.json → 户型结构 + kj.json + 核对图
  gridscan.py       量轴线、出带编号标注图
  pipeline.py       全自动位图管线（算法路线）
  recognize.py      统一入口（自动路由、DWG 转 DXF、依赖自动装）
  survey_walls.py   像素实测：墙轴线/厚度/洞口
  furniture_lib.py  家具符号识别（算法路线）
  dwg2dxf.py        DWG 转换
  fp_recognize/     识别引擎本体
models/furniture-catalog.json   49 件通用家具模型库
references/         读图手册、3droom/酷家乐契约、家具、建筑规则、精度实测
assets/examples/    四张真实图的读图样例 + 核对图 + 测试 DXF
```

## 第三方

`scripts/bin/` 内的 LibreDWG（GPLv3+）二进制用于 DWG → DXF 转换，经子进程调用，不修改、不静态链接。

## 许可

脚本与文档：MIT。`scripts/bin/lib/libredwg.0.dylib`：GPLv3+（LibreDWG）。
