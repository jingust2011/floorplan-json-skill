# 导出 3droom / 酷家乐同构 JSON（kj.json）

`from_plan.py` 除了 `户型结构.json`，还会写一份 `<名字>.kj.json`。
这份文件的 `d` 节点和**酷家乐结构导出**同构，所以：

- 客户从酷家乐导出的 JSON 能导入 3droom；
- 本技能产出的 JSON 也能导入 3droom，**而且多带家具**。

## 一、整体结构

```json
{
  "c": "floorplan-recognizer/vision",
  "d": {
    "roomInfoList":       [ … ],   // 房间：名字、面积、多边形
    "elementMeshInfoList":[ … ],   // 墙：一堆 boundingBox
    "holeInfoList":       [ … ]    // 门窗洞口
  },
  "furniture": [ … ],              // 家具（我们系统专用扩展，酷家乐原始导出没有）
  "meta": { "size": {"w": 11230, "h": 13240}, "rooms": 11, "walls": 27, "holes": 18, "furniture": 28 }
}
```

## 二、三个节点

### 1. roomInfoList（房间）

```json
{
  "elementId": "r1",
  "customName": "主卧",            // 显示名
  "roomTypeName": "主卧",
  "area": 13.6,                    // ㎡，2 位小数；系统会用鞋带公式复算并核对
  "profile": {"contour": {"curves": [{"pts": [{"x": 0, "y": 0}, …]}]}}
}
```

- 坐标**毫米**，同一份文件里所有节点共用一个原点（外轮廓左上角）；
- 多边形必须闭合（首尾点相同也可）、按顺序给，凸凹都行；
- `area` 与复算值差 >2% 时，后台会提示"面积核对不符"，让用户确认——不是错误，是提醒。

### 2. elementMeshInfoList（墙）

```json
{"type": "wall",
 "meshes": [{"boundingBox": {"min": {"x": 0, "y": 0, "z": 0},
                             "max": {"x": 240, "y": 13240, "z": 2900}}}]}
```

- `z` 是**毫米高度**：0 到层高。**`z.max` 小于 2600 的网格会被当成楼板边梁剔除**
  （这是酷家乐导出的坑，本技能不会产生这种网格）；
- 每段墙一个 mesh、一个 boundingBox，不要合并成复杂形状；
- 厚度方向就是 bbox 的短边。

### 3. holeInfoList（门窗洞口）

```json
{"elementId": "h1",
 "curve3d": {"curves": [{"p0": {"x": 300, "y": 0, "z": 0},
                         "p1": {"x": 1200, "y": 240, "z": 2100}}]}}
```

- 只需要**两个对角点**：系统取所有点的 x/y/z 极值做 bbox，所以对角点足够；
- `z` 区间决定洞口类型（系统按下面规则判）：

| z0 ~ z1 | 类型 | 用途 |
|---------|------|------|
| 0 ~ 2.1 | 门 | 内门、入户门 |
| 0 ~ 2.4 | 落地门/落地窗 | 客厅↔阳台推拉门 |
| 0.9 ~ 2.4 | 窗 | 普通外窗 |
| 1.5 ~ 2.4 | 高窗 | 卫生间 |
| 0 ~ 层高 | 全高洞口 | 开敞过厅 |

## 三、furniture[]（家具，我们系统专用）

```json
{"kind": "bed", "type": "bed", "name": "双人床", "room": "主卧",
 "x": 4020, "y": 5100, "w": 1800, "h": 2000, "rot": 0, "model3d": "bed"}
```

| 字段 | 含义 |
|------|------|
| `kind` | 3droom 白模键（见下表），**系统只认这个** |
| `room` | 房间名，必须和 `roomInfoList[].customName` 完全一致（按名字挂到房间上） |
| `x` / `y` | 中心点，毫米，与墙/房间同一原点 |
| `w` / `h` | 占地宽 / 进深，毫米 |
| `rot` | 0/90/180/270，绕中心旋转 |

系统行为：**有 `furniture[]` 就按它摆；没有就退回"按房型规则猜"**（老流程不受影响）。

3droom 支持的 `kind`（29 个参数化白模）：

```
bed  night  ward  sofa  table  tvcab  rug  chair  dining  counter  fridge
toilet  vanity  shower  tub  washer  plant  desk  shelf  shoe  lamp
sofaArc  rugRound  tableRound  tableOval  booth  tubOval
```

`from_plan.py` 会按模型库自动映射（双人床→bed、衣柜→ward、灶台/橱柜/中岛→counter、
餐桌/圆桌→dining、电视柜/边柜/钢琴→tvcab、书柜/储物柜→shelf、鞋柜/玄关柜→shoe ……）。

想换模型：改 `models/furniture-catalog.json` 里的 `type` 或加 `VIEWER_KIND` 映射即可，
识别层不写死任何尺寸。

## 四、验收（导入后台后会自动跑）

1. 房间数、面积合计是否和图纸一致（差太多说明多边形读歪了）；
2. 墙体段数、门/窗数量（后台 toast 会报："墙体 27 段 · 门 9 · 窗 9 · 家具 28 件"）；
3. 平面预览里墙是否闭合、门窗是否在图上的位置；
4. 进第 4 步看 3D：墙有没有破口、家具是否在房间里。

## 五、注意

- **单位**：整份文件统一毫米，别混用米；
- **原点**：外轮廓左上角（脚本已归零），别让坐标出现负值；
- **层高**：`z.max` 用 plan.json 的 `height`（默认 2.9m）；
- **不要**给家具写 `z`——系统按地面自动落地。
