# floorplan-json-skill · CAD 户型 → 3droom 可导入 JSON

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

## 这一版修了什么（V1.1）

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

- ✅ 酷家乐 / 施工图方言：`BS-*` 墙线（双线）、`DS-门窗` 图块、`SH-` 文字标注、`DS-` 家具图块。
- ⛔ 建筑制图方言（`A-WALL` 为 SOLID 填充、`A-GLAZ` 窗线、`A-DOOR` 门弧）尚未支持，
  遇到会直接报「未找到墙体图层」。SOLID 墙可直接栅格化，接入待做。

## 目录

```
SKILL.md                 技能说明（Agent 读这份）
scripts/cad_to_kj.py     主脚本：DXF → kj.json
scripts/merge_furniture.py  家具合并（含 Y 翻转同步）
scripts/validate_kj.py   自洽校验：面积核对、墙/洞/家具合法性
references/cad-semantics.md  图层与几何规则、异形空间处理
references/kj-format.md      输出 JSON 字段说明
```
