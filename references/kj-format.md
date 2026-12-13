# .kj.json 格式规范（开物有间 3droom 导入格式）

本文档是 `cad_to_kj.py` / `merge_furniture.py` 输出的 JSON 与系统解析器（`3droom/app/console.html` 的 `kjRooms` / `kjStruct` / `kjFurn`）之间的契约。

## 顶层结构

```json
{
  "c": "kj-cad-recognizer",
  "d": {
    "roomInfoList": [],
    "elementMeshInfoList": [],
    "holeInfoList": []
  },
  "furniture": [],
  "meta": { "title": "170平现代四房", "rooms": 10, "walls": 70, "holes": 22, "furniture": 50 }
}
```

- `meta.title`：交付名称。导入时 `pickJson()` 读取它自动填入标题，否则显示「未命名户型」。
- 单位：坐标一律毫米（mm），面积一律平方米（㎡）。

## roomInfoList[]（房间，核心）

```json
{
  "elementId": "r1",
  "customName": "主卧",
  "roomTypeName": "主卧",
  "area": 24.19,
  "profile": { "contour": { "curves": [{ "pts": [{ "x": 5988.0, "y": -21916.0 }, ...] }] } }
}
```

- 系统用鞋带公式复算面积，与 `area` 差 >2% 会在导入报告里列「面积核对不符」。
- `pts` 是多边形顶点（闭合，首尾可重复）。**斜边（飘窗、异形转角）直接写成斜顶点**，系统 `kjStruct` 会自动为「dx/dy 都 >2mm 的边」生成斜墙，无需额外标记。
- 面积填 CAD 标注值（从 SH-文字标注 提取），不是复算值。

## elementMeshInfoList[]（墙）

```json
{ "type": "wall", "meshes": [{ "boundingBox": { "min": { "x": 0, "y": 0, "z": 0 }, "max": { "x": 120, "y": 3000, "z": 2900 } } }] }
```

- 墙是 2D 矩形（min/max 的 x、y），系统只取 x/y。
- **z 顶只作「真墙」标记**：`max.z < 2600` 会被当成楼板边梁剔除。填 2900 即可；实际墙高由系统各层填写的层高决定，JSON 不写死层高。
- 房间边未被墙覆盖时，系统会沿边自动补 200mm 外墙，所以墙矩形不必 100% 连续，但覆盖越全 3D 越准。

## holeInfoList[]（门窗洞）

```json
{ "elementId": "h1", "diag": 0, "curve3d": { "curves": [{ "p0": { "x": 0, "y": 0, "z": 0 }, "p1": { "x": 800, "y": 160, "z": 2100 } }] } }
```

- `diag`：0=正交洞，1=斜洞（飘窗上的斜窗）。
- z 范围约定：门 `0~2100`；窗 `900~2400`；推拉门/落地门 `0~2400`。
- 正交洞用「宽 × 160mm」的 bbox（墙厚 120 + 余量 40），系统按墙厚切。

## furniture[]（家具）

```json
{ "kind": "bed", "room": "主卧", "x": 8458, "y": -21932, "w": 1800, "h": 2000, "rot": 0 }
```

- `kind` 必须是系统通用模型列表之一（`viewer.js place(kind)`）：
  `bed night ward sofa table tvcab rug chair dining counter fridge toilet vanity shower tub washer plant desk shelf shoe`
- `room` 必须等于某个 `customName`。
- `x/y` 是家具 bbox 中心（mm），`w/h` 是宽高（mm），`rot` 是旋转角（度）。
