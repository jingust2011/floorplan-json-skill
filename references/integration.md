# 集成契约 — 把户型识别接进你的产品

> 本文是给**要集成这套能力的开发者或 AI Agent** 看的接口说明书。
> 不是安装教程，不是算法论文。照第 5 节写代码就能跑通。

---

## 0. 先做三件事

```bash
python selftest.py          # 1. 确认环境（6 项全 PASS 再往下看）
python demo/preview_spec.py <spec.json> check.png   # 2. 确认几何（看图判断对不对）
```

3. 读第 1 节，确认这套能力的边界符合你的产品预期。**边界不匹配就别集成**，改需求比改算法便宜。

---

## 1. 它能给你什么，不能给你什么

### 能给

| 产物 | 精度 | 说明 |
|---|---|---|
| 墙体中心线 + 厚度 | **毫米级** | 每条墙 `a`/`b` 端点 + `t` 厚度，可直接拉成 3D 盒体 |
| 外墙 / 内墙区分 | — | `kind: "outer" \| "inner"` |
| 房间矩形 + 面积 | 毫米级 | `rooms[]`，12 个房间净面积合计 95.59㎡（实测案例） |
| 门窗开口 | 部分 | 仅 `cad` / `image` 路线有，`dim` 拿不到 |
| 每一步的可追溯性 | — | 哪条坐标是图给的、哪条是估的，见 `warnings[]` |

### 不能给

| 做不到 | 原因 | 你该怎么办 |
|---|---|---|
| **从一张图全自动出房间名** | 房间归属需要语义判断 | 让用户点选，或用多模态模型补标签，坐标仍用本库的 |
| **`dim` 路线的房间坐标** | 尺寸链只给轴线，不给「哪段属于哪个房间」 | 房间表由你提供（见 3.2），这是半自动 |
| **门的开启方向、窗台高度** | 图上要读图例 | 按常规默认：门 900×2100、窗台 900 |
| **非矩形房间（弧形墙、斜墙）** | 算法基于正交轴 | 曲线墙会退化，需人工建模 |
| **识别装饰层**（家具、地面材质） | 不在范围内 | 你自己放 |

### 一句话定位

> 它输出的是**可信的结构初稿**，不是成品模型。
> 墙体骨架和尺寸可信，语义（房间名、门窗类型、家具）要你补。

如果你的产品需要「一键出完整精装 3D」，这套不够；如果需要「用户传图纸→5 秒出可编辑的户型骨架」，正好。

---

## 2. 安装

### 方式 A：直接拷目录（最省事，推荐给 Agent）

```bash
cp -r floorplan-detect/ <你的项目>/vendor/
```
```python
import sys; sys.path.insert(0, '<你的项目>/vendor/floorplan-detect')
from fp_recognize import recognize
```

零安装、零构建。整个包 360KB。

### 方式 B：pip 装

```bash
pip install -r requirements.txt          # numpy + opencv-python 是必需
pip install floorplan_detect-1.0.0-py3-none-any.whl   # 或用本目录的 wheel
```

### 依赖矩阵

| 依赖 | 必需？ | 影响 |
|---|---|---|
| `numpy`、`opencv-python` | **必需** | 没有它就没法跑 |
| `pillow` | 可选 | 核对图上的中文房间名 |
| `scipy` | 可选 | 图片拉正 `rectify` |
| `pymupdf`、`ezdxf` | 可选 | 仅 `cad` 路线（PDF / DXF） |

---

## 3. 选路线

```
用户给的东西
├─ DXF / 矢量 PDF ──────────────→ route="cad"   毫米级，不用比例尺，最省事
├─ 带四边尺寸链的平面图 ─────────→ route="dim"   毫米级，可追溯，但要你给房间表
├─ 只有位图（JPG/PNG/扫描件）─────→ route="image" 像素级，必须要 total_width
└─ 黑底彩色线的 CAD 截图 ────────→ route="shot"  要轴网尺寸
```

### 3.1 决策依据

| | `cad` | `dim` | `image` |
|---|---|---|---|
| 输入 | DXF/矢量 PDF | 位图 + 尺寸链文本 | 位图 |
| 毫米精度 | 精确 | **精确（标注值）** | 取决于比例尺 |
| 要不要你出数据 | 不用 | **要房间表** | 要 `total_width` |
| 双细线隔墙 | 不受影响 | 不受影响 | **会失效** |
| 家具压墙 | 不受影响 | 不受影响 | 会漏墙 |
| 适用率 | 低（用户极少有 DXF） | 高（房产图/施工图都有标注） | 中 |

**实测结论**：一张 120㎡ 三室两厅的施工图，`image` 路线墙数从 30 暴涨到 655 面（双细线隔墙 + 室内尺寸标注线干扰），完全不可用；同一张图换 `dim` 路线，四条尺寸链零误差闭合，34 面墙、12 个房间全部落位。

**所以：图上有尺寸标注就走 `dim`，没有才退 `image`。**

### 3.2 `dim` 路线的房间表从哪来

这是整套流程里**唯一需要你出力**的地方，必须说清楚：

```python
rooms = [
    {"name": "主卧", "x0": 1460, "x1": 5780, "y0": 280,  "y1": 3900},
    {"name": "客厅", "x0": 1140, "x1": 5970, "y0": 7210, "y1": 11120},
    # ... 12 个
]
```

单位毫米，`x0<x1`、`y0<y1`，坐标是**房间净尺寸边界**（不含墙厚）。

坐标怎么来：调用一次 `detect_axes()` 拿到轴线序列，`grid.png` 上每条轴线有编号，
房间边界就是某两条轴线的位置。人工读图填表，或用多模态模型读「房间名 + 落在第几号轴线」。

工具会逐条校验房间边是否落在轴线上：

- **落在轴线上** → 这个数字是图上标注的，可信
- **落不上** → `ROOM_EDGE_OFF_AXIS` 警告，这个坐标是估的

实测案例 44 条房间边里 40 条精确落位，4 条是估的（主卫.y1 / 储藏间.x0 / 客卫.x0 / 餐厅.y0）。
**这 4 条警告不是 bug，是本库最有用的输出之一** —— 它告诉你哪几处需要人工复核。

---

## 4. 三个入口

```python
from fp_recognize import recognize, detect_axes, rooms_to_spec, validate
```

| 函数 | 用途 | 要不要图 | 要 opencv |
|---|---|---|---|
| `recognize(...)` | 一步到位出完整 spec | 要 | `image`/`dim` 要 |
| `detect_axes(image, chains)` | 只要轴线 + 核对图 | 要 | 要 |
| `rooms_to_spec(rooms)` | 已有房间表，只要墙 | **不要** | **不要** |
| `validate(spec)` | 检查 spec 能不能用 | — | — |

### 4.1 `recognize()` 完整签名

```python
def recognize(
    path,                    # 图纸路径；route="rooms" 时可传 None
    route='auto',            # 'dim' | 'cad' | 'image' | 'shot' | 'rooms' | 'auto'
    chains=None,             # dim: {'top':[...], 'bottom':[...], 'left':[...], 'right':[...]}
    rooms=None,              # 路径 或 [{'name','x0','x1','y0','y1'}]，单位毫米
    wall_height=2800,        # 层高毫米
    out_dir=None,            # 产物目录，None 用临时目录
    strict=False,            # 尺寸链不闭合时是否抛异常
    scale=None,              # mm/像素（image/shot）；mm/图纸单位（cad）
    total_width=None,        # 外墙外皮总宽毫米（image/shot 用来定比例）
    total_height=None,       # 外墙外皮总深毫米
    outer_t=240,             # 房间表模式下的外墙假定厚度
    **kw,                    # gray_max / outlined / page / wall_color / x_dims / y_dims
) -> dict                    # HouseSpec，纯 Python 类型，可 json.dumps
```

尺寸链参数接受三种写法，等价：

```python
chains={'top': '1180 280 4320 150'}      # 字符串
chains={'top': [1180, 280, 4320, 150]}   # 列表
chains={'top': '1180,280,4320,150'}      # 逗号分隔
```

**只给一条链也能跑**（`top` 或 `left`），但上下成对才能交叉校验闭合性；
左右成对才能校验竖向标定。能全给就全给。

---

## 5. 最小可运行

### 5.1 有尺寸链（推荐）

```python
from fp_recognize import recognize, validate

spec = recognize(
    'plan.jpg',
    route='dim',
    chains={
        'top':    '1180 280 4320 150 1820 150 4070 240 1300',
        'bottom': '1000 140 4830 280 1680 280 2300 280 2440 280',
        'left':   '280 3620 160 2970 180 3910 280 520',
        'right':  '280 890 2730 270 1500 170 1640 280 2030 290 1320',
    },
    rooms='rooms.json',
    out_dir='out',
)

assert validate(spec)['ok'], validate(spec)['errors']
print(spec['area'], '㎡', len(spec['walls']), '面墙')
```

实测输出：

```
95.59 ㎡  34 面墙
bbox {'x0': 0, 'y0': 0, 'x1': 13710, 'y1': 11320}
```

### 5.2 只有位图

```python
spec = recognize('plan.jpg', route='image', total_width=12340)
```

`total_width` 是图上最外圈那个总尺寸标注。**给错了不会报错，只会整体缩放错**——
这是最常见的坑，务必让用户确认这个数字。

### 5.3 只有房间表（比如用户手填、或别的模型已经识别出房间）

```python
spec = rooms_to_spec([
    {"name": "主卧", "x0": 1460, "x1": 5780, "y0": 280, "y1": 3900},
    {"name": "客厅", "x0": 1140, "x1": 5970, "y0": 7210, "y1": 11120},
])
```

不需要图，不需要 opencv，只要 numpy。墙厚由房间之间的间隙自动反推。

---

## 6. HouseSpec 数据契约

```jsonc
{
  "schema": "housespec/1",     // 版本号，变了就是不兼容
  "route": "dim",              // 实际走的路线，便于排查
  "units": "mm",               // 永远是 mm，不用换算
  "height": 2800,              // 层高 mm

  "bbox": {"x0": 0, "y0": 0, "x1": 13710, "y1": 11320},  // 外墙外皮，已归零

  "walls": [
    {
      "a": [1580, 240],        // 中心线起点 [x, y]
      "b": [1580, 3860],       // 中心线终点
      "t": 240,                // 厚度
      "kind": "outer",         // "outer" | "inner"
      "openings": [],          // [{type:"window"|"door", from:900, to:2700}]
      "from": "主卧",          // 这条墙来源房间（可追溯）
      "bearing": true          // 仅 cad/image：是否承重
    }
  ],

  "rooms": [
    {"name": "主卧", "x0": 1700, "x1": 6020, "y0": 240, "y1": 3860, "area": 15.64}
  ],

  "area": 95.59,               // 净面积合计 ㎡

  "warnings": [
    {"code": "ROOM_EDGE_OFF_AXIS", "level": "warn", "room": "主卫",
     "side": "y1", "value": 2780, "nearest_axis": 3900, "delta": 1120,
     "msg": "主卫.y1=2780 距最近轴线 3900 差 1120，是估的，需复核"}
  ],

  "diagnostics": {
    "calibration": {"mm_per_px": 14.765, "x0": 125.0, "y0": 144.0, "ok": false},
    "axes": {"x": [0, 1180, 3975, 8320], "y": [0, 280, 3900]},
    "chains": {...},           // 原样回传，便于复算
    "closure": [{"pair": "top/bottom", "a": 13510, "b": 13510, "diff": 0, "ok": true}],
    "checks": [...]            // 每条房间边的轴线校验明细
  },

  "artifacts": {"grid_png": "out/grid.png", "axes_json": "out/axes.json"}
}
```

### 6.1 三条硬约定

**① 坐标系：y 轴朝下。**

`y` 越小越靠图纸上方，跟图像坐标一致，不是数学坐标。
转 3D 时如果地面用 XZ 平面：

```js
mesh.position.set(x / 1000, h / 1000, y / 1000);   // z 直接用 y
```

**② 坐标永远从 (0,0) 起。**

不管原图/原图纸原点在哪，`bbox.x0 == 0 && bbox.y0 == 0`。
下游可以用 `bbox.x1/y1` 直接铺底板，不用做任何偏移。

**③ 墙的 `a`/`b` 是中心线，不是墙边。**

画墙时要向两侧各拉 `t/2`：

```
n = 法向单位向量 × (t/2)
四个角 = (a+n, b+n, b-n, a-n)
```

不能拿 `a`/`b` 当墙边直接连线，否则墙会薄一半、房间会挤在一起。

### 6.2 `validate()` 返回什么

```python
{"ok": True, "errors": [], "warnings": ["没有房间标签：墙体可用，但无法生成地面分区与房间名"]}
```

- `errors` 非空 → **别渲染**，先修数据
- `warnings` 非空 → 能渲染，但结果缺东西

分级的原因：`image` 路线天生不出房间名，那不是错误。如果你把「没有房间」当错误处理，会把整条路线判死。

### 6.3 `quality` 与 `generated_at`（pipeline 路线）

`pipeline.py` 出的 spec 额外带两个字段：

```json
"generated_at": "2026-12-11T14:49:14",
"quality": {"ok": false, "tinted": true,
            "issues": ["11/16 个房间被判成过道（空间被切碎，多半是隔墙误判）", "..."]}
```

- `generated_at` — 生成本文件的时间，判断"这份 JSON 是不是刚跑的"直接看它，别靠文件 mtime（拷贝会刷新）
- `quality.ok` — **结构是否可信**。`false` 时对应告警也进了 `warnings[]`（`code=LOW_CONFIDENCE`）
- `quality.tinted` — 输入是否是彩色/米色底风格稿（触发了灰度归一化）
- `status` — `ok` / `unrecognized`。**`unrecognized` 时根本不写 `户型结构.json`**，
  只写 `无法识别.json` + `诊断.png`，CLI 退出码 `3`。调用方按 `status` 分支，别按文件是否存在判断

`无法识别.json`（`schema: housespec/reject/1`）字段与最低标准话术见
`references/input-requirements.md`；管线默认自己判定、不要求调用方选路线。

---

## 7. 异常与降级

所有失败都抛 `HousePlanError` 的子类，带三个稳定字段：

```python
try:
    spec = recognize(...)
except HousePlanError as e:
    e.code        # 稳定标识，按它做分支，不要解析 message
    e.hint        # 可以直接弹到 UI 上的一句话
    e.retryable   # True = 换参数/换路线还有救；False = 这张图就是不行
    e.to_dict()   # 便于落日志 / 返回给前端
```

### 错误码表

| code | 触发 | retryable | 降级动作 |
|---|---|---|---|
| `INPUT_ERROR` | 文件不存在 / 读不出来 / 房间表格式错 | ✅ | 让用户重传 |
| `SCALE_MISSING` | `image` 路线没给 `total_width`/`scale`；(shot) 没定出比例 | ✅ | 问用户总宽，或改 `dim` |
| `CHAIN_REQUIRED` | `dim` 路线没给尺寸链 | ✅ | 改 `image` 路线 |
| `CHAIN_NOT_CLOSED` | 上下尺寸链合计不等（仅 `strict=True` 抛） | ✅ | 让用户核对漏段 |
| `CALIBRATION_FAILED` | 图上找不到足够长的尺寸线 | ✅ | 手动给 `scale` |
| `NO_AXIS` | 尺寸链解析不出轴线 | ✅ | 检查数值格式 |
| `ROOMS_REQUIRED` | `dim` 但没给房间表 | ✅ | 只拿轴线，或改 `image` |
| `ROUTE_UNAVAILABLE` | 缺 opencv/ezdxf 等依赖 | ✅ | 装依赖或换路线 |

### 降级链（照抄即可）

```python
def build_spec(path, total_width=None, chains=None, rooms=None):
    for attempt in ('dim', 'cad', 'image'):
        try:
            if attempt == 'dim' and not (chains and rooms):
                continue
            if attempt == 'cad' and not path.lower().endswith(('.dxf', '.pdf')):
                continue
            if attempt == 'image' and not total_width:
                continue
            return recognize(path, route=attempt, chains=chains,
                             rooms=rooms, total_width=total_width)
        except HousePlanError as e:
            log.warning('route %s failed: %s', attempt, e.code)
            continue
    raise RuntimeError('三条路线都不可用，请让用户提供尺寸链或总宽')
```

`retryable=False` 的错误不要重试，直接走下一级。

---

## 8. 警告码表

`warnings[]` 不是错误，但**决定了你要不要人工复核**。

| code | level | 含义 | 你该怎么处理 |
|---|---|---|---|
| `ROOM_EDGE_OFF_AXIS` | warn | 房间边没落在轴线上，这个坐标是估的 | **必须复核**，这是精度最脆的地方 |
| `ROOMS_PARTIALLY_ESTIMATED` | warn | 上面那条的汇总 | 在 UI 上标出这几个房间 |
| `WALL_GAP_LARGE` | warn | 房间与邻居间距 >320mm，不像普通隔墙 | 那几处墙厚建议人工确认 |
| `CHAIN_NOT_CLOSED` | warn | 上下尺寸链合计不等 | 数据有错，让用户核对 |
| `CHAIN_RANGE_DIFFERS` | info | 左右链覆盖区段不同（正常） | 忽略 |
| `VERTICAL_CALIBRATION_WEAK` | info | 竖直找不到可信尺寸线（被图框拉长） | 忽略，不影响毫米坐标 |
| `OUTER_WALL_ASSUMED` | info | 若干外墙按 240 假定 | 想更准就传 `outer_t` |
| `OPENINGS_EMPTY` / `OPENINGS_PARTIAL` | info | `dim` 不给门窗 / 部分墙有门 | 门窗自己补 |
| `ROOMS_EMPTY` | warn | 这条路不产出房间标签 | 让用户补房间名 |
| `GRID_RENDER_FAILED` | info | 核对图没画出来 | 忽略，计算结果是好的 |

**推荐的产品行为**：`level == "warn"` 的条目直接展示给用户（「这 4 个房间边界是估算的，请确认」），`info` 收进日志。

---

## 9. 拿到 spec 怎么建 3D

### 9.1 几何映射（必读）

```
墙： 中心线 a→b
     长度 L = |b - a|
     方向单位向量 u = (b - a) / L
     法向 n = (-u.y, u.x) × (t / 2)
     四个角点 = a+n, b+n, b-n, a-n
     → 拉伸成一个长 L、宽 t、高 height 的盒体
```

`demo/preview_spec.py` 里的 `wall_polygon()` 就是这段，可以直接抄。

### 9.2 Three.js（最常见）

```js
// spec 来自后端，单位 mm
const S = spec;
const mm = v => v / 1000;                 // 毫米 → 米

for (const w of S.walls) {
  const [ax, ay] = w.a, [bx, by] = w.b;
  const dx = bx - ax, dy = by - ay;
  const L = Math.hypot(dx, dy);
  if (L < 1) continue;                    // 退化墙，跳过

  const geo = new THREE.BoxGeometry(mm(L), mm(S.height), mm(w.t));
  const mesh = new THREE.Mesh(geo, w.kind === 'outer' ? outerMat : innerMat);

  mesh.position.set(
    mm((ax + bx) / 2),
    mm(S.height) / 2,
    mm((ay + by) / 2)                     // y 直接当 z 用（坐标系 y 朝下）
  );
  mesh.rotation.y = -Math.atan2(dy, dx);  // 绕 Y 轴转，注意负号
  scene.add(mesh);
}
```

**三个必踩的坑，先说在这**：

1. `rotation.y` 要用 `-atan2(dy, dx)`。y 朝下的坐标系里，正角度旋转方向是反的。
2. 墙要在 Y 方向抬 `height/2`，否则一半埋在地底。
3. 单位统一转米。Three.js 相机 near/far 默认适合 0.1~1000，直接用毫米会被裁掉。

### 9.3 其他引擎

- **Unity/UE**：坐标轴左手右手不同，`z = -y` 或 `z = y` 视引擎而定，先画一条已知墙验证方向
- **Babylon.js**：与 Three 一致，`rotation.y = -atan2(dy, dx)`
- **SVG/Canvas 2D**：直接用 `a`/`b` 画 `lineWidth = t` 的粗线，最简单

### 9.4 门窗

```python
for w in spec['walls']:
    for op in w['openings']:
        # op['from'] / op['to'] 是沿墙方向、从墙起点算的**绝对距离**（毫米）
        start_t = op['from']
        end_t = op['to']
        # 在这段墙上去掉土建，换成窗玻璃/门扇
```

**没有 `openings` 时**（`dim` 路线）：按常规开门——每个房间在通往过道的那面墙开 900 宽门洞，居中。

### 9.5 先出 2D 再出 3D

强烈建议：拿到 spec 先跑

```bash
python demo/preview_spec.py out/spec.json check.png
```

墙飞了、缺口了、厚度错了，二维图一眼看出来；直接上 3D 排错要慢十倍。

---

## 10. 验收清单

改完代码，逐条过：

- [ ] `python selftest.py` 全 PASS
- [ ] `spec['schema'] == 'housespec/1'`
- [ ] `spec['bbox']['x0'] == 0 and spec['bbox']['y0'] == 0`
- [ ] `spec['bbox']['x1']` 与图上总宽（或 `rooms` 的 x 跨度）相差 < 500mm
- [ ] `validate(spec)['ok'] is True`
- [ ] `json.dumps(spec)` 不抛异常（没有 numpy 标量漏出去）
- [ ] 渲染出来的户型，总宽与真实尺寸同一量级（12 米级，不是 215 米或 0.012 米）
- [ ] 墙高在 Y 方向抬了 `height/2`
- [ ] 2D 核对图上外墙闭合、无悬空墙段

---

## 11. 已知边界

这些是**算法真实的局限**，不是配置问题，遇到要接受或换输入：

1. **`dim` 需要人给房间表**。尺寸链只给轴线，不给房间归属。这是半自动，不是全自动。
2. **`dim` 不给门窗**。图上有门洞符号，但没有文字标注，算法不读图例。
3. **外墙厚度是假定的**（默认 240）。房间表只有净尺寸，外墙多厚得猜。传 `outer_t` 可改。
4. **房间间距 >320mm 时按内墙 120 处理**。独立小房间四周是走道时会发生，打 `WALL_GAP_LARGE`。
5. **`image` 对双细线隔墙失效**。两条 1px 线中间留白，会被当成两条墙或全丢。实测墙数会暴涨。
6. **只支持正交墙**。弧形墙、斜墙会退化成轴对齐矩形。
7. **矩形房间假设**。L 形房间要拆成两个矩形录入。
8. **尺寸链必须闭合**。抄错数字、漏一段，整体坐标就废了——但会有 `CHAIN_NOT_CLOSED` 提示。

---

## 12. 文件地图

```
floorplan-detect/
├── HANDOFF.md              ← 给接手的 Agent：开工顺序、硬约束、常见坑
├── INTEGRATION.md          ← 本文，集成必读
├── README.md               人类向说明：算法原理、命令行用法
├── selftest.py             环境自检，集成前先跑
├── recognize.py            命令行入口（调试用，API 以外的东西不保证稳定）
├── pyproject.toml          可 pip install
├── fp_recognize/
│   ├── __init__.py         公开 API 导出
│   ├── api.py              ★ 门面：recognize / detect_axes / rooms_to_spec / validate
│   ├── errors.py           ★ 异常码体系
│   ├── dimroute.py         dim 路线核心：尺寸链解析、标定、核对图
│   ├── analyze.py          image 路线：位图找墙
│   ├── cadvec.py           cad 路线：DXF / 矢量 PDF
│   ├── cadshot.py          shot 路线：黑底截图
│   └── ...                 辅助：wallfit / coverage / doorcheck / dimocr / axismap / rectify
├── demo/
│   ├── quickstart.py       最小可运行示例（本文第 5 节的代码）
│   └── preview_spec.py     spec → 2D 平面图，肉眼核对
├── cases/120p/             dim 路线实测案例（plan.jpg + rooms.json + 四条尺寸链）
├── examples/               各路线的小样例
└── dist/                   预构建的 wheel
```

标 ★ 的两个文件是**稳定接口**，其余是实现细节，可能重构。

---

MIT License · 原始算法来自 [ZWD11/house-plan-designer](https://github.com/ZWD11/house-plan-designer)
