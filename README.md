# floorplan-json-skill · 户型图/CAD → 3D Room 结构 JSON

当前主技能为 **`floorplan-structure-json`**：把矢量 PDF / CAD 中间数据或已识别的 `white.json`
转换成 [开物有间 3D Room](https://www.workerx.cn/3Droom/) 可导入的户型结构数据 JSON，同时输出明确标注
「原图」「识别输出图」的对比 PNG 和校验结果。

## V5 输出与用法

```bash
python3 scripts/recognize.py \
  --project "/path/to/户型工程目录" \
  --title "项目名称" \
  --out-dir "./output"
```

也可以从已有中间数据单独导出：

```bash
python3 scripts/white_to_kj.py \
  --white data/white.json \
  --cad debug/cad_1F.json \
  --title "项目名称" \
  --out "output/项目.3droom.json"

python3 scripts/make_compare.py \
  --original plan.pdf \
  --kj "output/项目.3droom.json" \
  --cad debug/cad_1F.json \
  --out "output/项目.原图-识别对比.png"

python3 scripts/validate_kj.py "output/项目.3droom.json"
```

V5 已固化：房间/墙/门窗洞/玻璃/家具导出契约，床与柜的贴墙朝向，柜体进深缩放，电视柜、餐桌、地毯和
`A-FLAT` 压平层沙发恢复规则。DXF/DWG 直读脚本保留在 `vendor/kj-cad/` 与下方历史流程中。

---

## 历史 CAD 直读流程

把一个装进 Agent 就能用的技能：给它一张 CAD/DXF 户型图，它输出一份 `.kj.json`，直接拖进
[开物有间 3droom](https://www.workerx.cn/3Droom/) 第 1 步就能生成户型。

**全程程序，不靠大模型看图**：房间面域是栅格化 + 闭运算，墙是双线配对，门窗是图块 + 墙带缺口，
家具是图块几何分类。大模型只负责判断图层语义（哪层是墙、哪层是门窗），坐标一律来自脚本。

## 用法

```bash
pip install ezdxf opencv-python-headless numpy
python scripts/cad_to_kj.py 图纸.dxf 输出.kj.json --title "170平现代四房"
python scripts/merge_furniture.py 输出.kj.json --furniture 家具.json
python scripts/validate_kj.py 输出.kj.json
```

DWG 先转 DXF（`--no-flip-y` 用于已经被其他工具翻转过 Y 轴的图纸）。阳台这类没有门图块的开放口，
用 `--balcony-sep "x1,y1,x2,y2"` 补一条虚拟分隔线（坐标用图纸原值）。

## 输出内容

`d.roomInfoList` 房间面域（多边形 + 面积）、`d.elementMeshInfoList` 墙段矩形、
`d.holeInfoList` 门窗洞、`furniture` 家具、`meta.title` 交付名称（导入系统时自动填标题）。

## 这一版修了什么（V1.4）

上一版在 144㎡ 三居上暴露出「厨房柜子飞到墙外、阳台整面不完整、玻璃窗缺失、墙角破碎」，查到底全是**识别端的洞
数据不对**，前端只是把错数据照实画了出来：

1. **洞宽必须取墙带缺口的真实宽度**（最大根因）。原先用图块自身宽度：墙带缺口 1600、图块 2006 时，窗比缺口宽
   200 墙 → 平面「窗压在墙上」、3D 玻璃与墙互相穿插；缺口 1110、图块 910 时留下 200 缝 → 3D 就是「阳台整面不完整」。
   现在墙带按 `round(fx/40)` 聚簇并保留分段，洞心所在缺口就是洞宽，13 个洞全部严丝合缝。
2. **回退档：画在连续墙上的门窗不能丢**。墙带没有缺口的图纸（门窗图块盖在整面墙上），按图块宽度在墙段中间挖洞，
   不能因为「找不到缺口」直接丢弃——丢了就是整扇门窗消失。170㎡ 因此从 15 洞恢复为 18 洞。
3. **`seal_holes` 补洞两侧短墙**：洞端到最近同向墙段 ≤800mm 的空隙补成墙。3D 玻璃是嵌在墙中间画的，两侧没墙
   就悬空/不显示，看起来就是「玻璃窗缺失」。
4. **自动封口生成的洞必须在终校之前并入**：否则绕过吸附/裁切/去重，直接产出「同一处两扇窗」「洞比墙段还长」
   （v5 那版墙被打穿就是这么来的）。144㎡ 洞数 22 → 14。

回归：170㎡ 10 空间 / 95 墙 / 18 洞，主卧 24.19㎡ 不变；青荷苑 A1 7 空间 / 27 墙 / 12 洞，逐间面积不变；
144㎡ 8 空间 / 76 墙 / 14 洞，13 个正交洞两端全部贴墙。

## 上一版修了什么（V1.1）

识别端的问题会让平面出现「窗凸到墙外」「门口两层」「墙角断点」，根因和修法：

1. **洞口终校**：CAD 门窗图块位置不可靠（本套 22 个洞里 19 个洞心不在任何墙带上）。
   现在正交洞吸到最近墙带中心并按墙带长度裁切，斜洞投影到「房间斜边 + 外移半墙厚」的斜墙带，
   离墙带 >600mm 的洞丢弃，同向且重合的洞去重（重复画的门窗就是「两层门」）。
2. **单面墙按 240 补、朝房间外侧**：外墙只画一条面线时配不成墙段，用 ±200mm 探房间定方向，
   朝没有房间的一侧长 240 厚，不能长进房间（长进房间窗就露在墙外）。
3. **墙段收尾**：互相垂直、端头差 ≤140mm 的两段接齐；长度 <500mm 且整段落在洞里的短墙墩删掉。
4. **斜墙**：墙厚按像素/比例换算（不是带边距的坐标），盒体整体外移半墙厚，端头才接得上正交墙。
5. **补墙不盖窗**：前端沿房间边补外墙时跳过「已有洞」的区间，并且只朝没有房间的一侧长。

170㎡ 四房实测：10 个空间、75 段墙、18 个门窗洞，主卧 24.19㎡ 与图纸标注一致，
八角飘窗三条斜边 135.4°/46.2°/43.2° 与图纸吻合。

## 支持范围

- ✅ 酷家乐 / 施工图方言：`BS-*` 墙线（双线）、`DS-门窗` 图块、`SH-` 文字标注、`DS-` 家具图块 → `scripts/cad_to_kj.py`
- ✅ 建筑制图方言：`A-WALL` / `A-WALL-NEW` 的 SOLID 填充墙、`A-GLAZ` 窗线、`A-DOOR` 门弧、`A-ROOM` 文字 → `scripts/arch_to_kj.py`
  （`cad_to_kj.py` 探测到没有 `BS-*墙` 但存在 A-WALL 填充块时会自动转交，命令不用改）

## 第二套方言（V1.2 · 青荷苑 A1）

`arch_to_kj.py` 的关键差异与坑：

- **墙 = SOLID 顶点取 bbox**，墙厚天然准确（100/200/240 各不相同），不用双线配对。
- **门窗 = 墙带缺口**，不是图块：同向墙段聚簇后取间隙，用 `near_entity` 判 A-DOOR（门）/ A-GLAZ（窗）。
- **必须先补封口线再洪水填充**，并把 A-GLAZ 窗线画进栅格，否则房间从入户门/阳台玻璃漏到室外
  （症状：先出 0 房间，再出「6 房间缺阳台」）。
- **房间边界必须曼哈顿化**：`approxPolyDP` 会把 100mm 台阶压成斜边，3D 端就画成一块斜板。
- **剔除图纸外的墙体图例**：有图纸在平面外 3m 处放 A-WALL 小样，不裁掉 3D 里会飘一块孤墙。
- **R12 编码**：A-ROOM 文字带孤立代理字符，要还原字节再试 utf-8/gbk/big5。

青荷苑 A1 实测：7 个空间（阳台 2.90 / 儿童房 13.60 / 主卧 13.13 / 客卫 2.93 / 玄关走道 3.96 /
客餐厅 9.34 / 厨房 5.06，与图纸标注 2.9/13.1/13.1/3.0/4.0/9.3/5.1 逐间对齐）、27 段墙、12 个门窗洞，
`validate_kj.py` 结果「通过」。

## 目录

```
SKILL.md                 技能说明（Agent 读这份）
scripts/cad_to_kj.py     主脚本（酷家乐/施工图方言）：DXF → kj.json
scripts/arch_to_kj.py    主脚本（建筑制图 A-WALL 方言）：DXF → kj.json
scripts/merge_furniture.py  家具合并（含 Y 翻转同步）
scripts/validate_kj.py   自洽校验：面积核对、墙/洞/家具合法性
references/cad-semantics.md  图层与几何规则、异形空间处理
references/kj-format.md      输出 JSON 字段说明
```
