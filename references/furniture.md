# 家具识别与模型库

识别结果里除了墙/房间/门窗，还带一个 `furniture` 数组——**类型 + 位置 + 尺寸 + 对应 3D 模型**。
默认开启，不需要额外参数。要关掉用 `--no-furniture`。

```bash
python3 $S/pipeline.py 平面图.png --size 14000 12000 -o ./fp_out
# → ./fp_out/户型结构.json 里的 furniture[]，./fp_out/平面图.png 里已画出家具
```

## 一、JSON 字段

```json
{
  "id": "f12",
  "type": "bed",                 // 标准类型（见模型库 type）
  "name": "双人床",              // 中文名
  "room": "主卧",                // 所在房间（与 rooms[].name 一致）
  "x": 1063, "y": 1746,          // 中心点，mm，原点 = 外轮廓左上角，x 向右、y 向下
  "w": 1937, "h": 1841,          // 占地外接框宽/高，mm（分别沿 x / y 轴，不是长边短边）
  "rot": 0,                      // 0 = 长边沿 x 轴；90 = 长边沿 y 轴
  "against_wall": "N",           // 贴墙方位 N/S/E/W，不贴墙为 null
  "height": 500,                 // 标准高度 mm（来自模型库，注意与上面的 h 不同：h 是占地框高度）
  "catalog": "bed",              // 模型库里的 type
  "model3d": "bed",              // 3D 模型键（对应 floorplan-viewer/src/props.js）
  "model_fallback": null,        // model3d 缺失时的替代键
  "std_w": 1800, "std_d": 2000,  // 标准尺寸（识别尺寸偏差大时可换成标准件）
  "confidence": 0.85,            // 0~1，符号匹配的可信度
  "source": "detected"           // detected=图里识别出来的；manual=人工补的
}
```

**坐标注意**：`x/y` 与 `walls/rooms` 完全同一坐标系（外轮廓左上角原点，y 向下）。
接 3D 渲染器时要换成 `(x, y)` → `(x, z)`，y 轴通常要翻转（详见 `references/integration.md` 的坐标一节）。

## 二、通用模型库 `models/furniture-catalog.json`

49 个标准件，覆盖住宅常见家具。每条给：`type / name / en / cat / model3d / w / d / h / rotatable / wall`。

```
卧室：bed single_bed kids_bed nightstand wardrobe dresser
收纳：closet shoe_cabinet cabinet
书房：desk desk_l chair office_chair bookshelf
客厅：sofa sofa_l armchair coffee_table tv sideboard console rug piano
餐厅：dining_table round_table dining_chair bar_counter
厨房：kitchen_counter kitchen_island fridge stove sink_kitchen
卫浴：toilet vanity shower bathtub mirror
户外：umbrella outdoor_table outdoor_chair lounger
其它：washer dryer_rack ac plant floor_lamp art stairs unknown
```

`model3d` 指向参数化 3D 模型（`floorplan-viewer/src/props.js` 里的 29 个程序化构件）。
`model3d: null` 的（如 `stairs`）表示应由几何生成，不进模型库。**替换/新增模型**：改这个 JSON 即可，
识别层只输出 `type`，尺寸和模型键都从这里查。

### 接 3D 渲染（floorplan-viewer）

```js
const items = spec.furniture.map(f => ({
  t: f.model3d || f.model_fallback || 'cabinet',
  x: f.x / 1000,                          // mm → m
  z: f.y / 1000,
  rot: f.rot,
  w: f.w / 1000, d: f.h / 1000, h: f.height / 1000,
}));
viewer.setFurniture(items);               // mount() 返回的对象
```

## 三、识别方法（纯算法，零大模型）

1. **取墨迹**：`gray < 216`（浅灰细线也算——家具符号通常是浅灰），剔除墙体（墙掩膜膨胀 9px）；
2. **聚块**：形态学闭运算 120mm，把一件家具的多个笔画合成一个连通轮廓；
3. **量指纹**：外框长宽（mm）、填充率、圆度、贯通分格线条数、离最近墙距离、贴墙方位；
4. **判类型**：以「房间类型 + 指纹」的规则表打分（见 `scripts/furniture_lib.py :: classify`）：
   - 尺寸区间 + 填充率 ≥0.45 且 1.5~2.5m → 床
   - 贴墙长条（短边 ≤820、长边 ≥900）→ 衣柜 / 橱柜 / 电视柜 / 书柜 / 浴缸（按房间区分）
   - 圆度 ≥0.7 → 马桶 / 圆桌 / 伞 / 绿植
   - ≥6 条等距贯通线（间距 200~380mm）+ 房间长宽比 ≤3.2 → 楼梯
   - 其余按尺寸落 床头柜 / 椅子 / 茶几 等
5. **去噪**：文字标签（居中、方正、填充率 0.22~0.62）、虚线框、细长条（长宽比 >7）、
   占房间 45% 以上的地面图案都丢掉；嵌套轮廓按包含关系去重。

## 四、精度边界（交付时必须说明）

- 这是**符号级**识别：类型和位置可靠度较高，尺寸取自符号外框（误差 ±100mm 量级），
  床头朝向、柜背贴墙与柜门朝房间等朝向关系由墙线和家具短轴解算，柜门数量、把手样式等模型细节由标准件补齐；
- 家具符号互相压盖、用虚线画、或家具密度极高时**会漏**（漏比错好，宁可留给人工）；
- 房间名是命名线索，名字错了家具类型也会跟着偏（例如把大餐桌判成床）——
  先用 `--names` 把房间名定对，再重跑，准确率会明显提升；
- 需要 1:1 家具布置的施工级交付，建议「自动识别 + 人工核对」：
  在 JSON 里改 `type/x/y/w/h/rot`，`source` 改 `manual` 即可。

## 五、性能

`src.png`（658×707 三层平面图）实测：

| 阶段 | 耗时 |
|------|------|
| 读图 + 二值化 | 0.01s |
| 定外框 / 抽轴线 / 剖面 | 0.02s |
| 房间网格切分 | ~0s |
| 墙体+门窗+栏杆 | ~0s |
| 家具识别（两遍） | 0.01s |
| 出图 + 落 JSON | 0.06s |
| **合计** | **0.09~0.15s** |

对比：第一版靠人读像素坐标，一张图几十分钟。现在整条链路全部是 numpy/cv2 向量化计算，
与图幅、家具数量基本无关。图很大（>4000px）时可先缩放一半，结果一致、速度更快。
