---
name: floorplan-structure-json
description: 把户型图/CAD/已识别的 white.json 结构数据转换为可上传到自研 3D Room（开物有间）系统的「户型结构数据 JSON 文件」，同时生成明确标注原图与识别输出图的前后对比 PNG。输出房间多边形、真实墙段、门窗洞、玻璃/推拉门、可选家具与 meta.title，并执行 KJ schema 校验。适用于用户要求抽离户型识别能力、输出 .kj.json/.3droom.json、生成识别前后对比图、或把识别结果导入 3D Room/console.html 生成前端展示页。
---

# 户型结构 JSON 识别与 3D Room 导出

本技能只负责**户型结构识别结果的标准化导出与核对**，不做自动室内设计。最终交付：

1. `*.3droom.json`（也兼容 `.kj.json`）：上传到 3D Room 后台第 1 步；
2. `*.原图-识别对比.png`：左右明确标注「原图」「识别输出图」；
3. 校验结果：房间、墙、洞、家具 kind、面积与 z 高度。

## 输入路线

| 输入 | 推荐路线 |
| --- | --- |
| 已生成的 `white.json` + `cad_1F.json` | 最稳，直接走 `white_to_kj.py`，保留最新窗带居中、小墙垛、门和家具修正 |
| 同管线的矢量 PDF 工程目录（含 `plan.pdf`） | `recognize.py --project`，必要时重跑 `vendor/pdf-pipeline/` |
| DXF/DWG/ZIP | 使用 `vendor/kj-cad/kj_tool.py`，输出原生 KJ JSON 后再用 `make_compare.py` 出图 |
| 扫描图片/照片/PDF 位图 | 不能声称纯程序 1:1；先用视觉/OCR/人工确认生成房间、墙、门窗坐标，再按 `references/kj-format.md` 输出 |

坐标约定：`white.json` 是**米制、+X 东、+Z 南（y 向下）**；导出时乘 1000，`meta.yFlipped=0`。DXF/CAD 原生坐标通常 y 向上，走 `vendor/kj-cad` 时保留其 Y 翻转逻辑，不要混用两条坐标链。

## 一条命令（已有 140 项目中间数据时）

```bash
python3 scripts/recognize.py \
  --project "/path/to/户型目录" \
  --title "140平奶油风" \
  --out-dir "/path/to/输出目录"
```

如果只想从现有 JSON 导出，不重跑 PDF 识别：

```bash
python3 scripts/white_to_kj.py \
  --white data/white.json \
  --cad debug/cad_1F.json \
  --title "140平奶油风" \
  --out "输出/140平奶油风.3droom.json"

python3 scripts/make_compare.py \
  --original plan.pdf \
  --kj "输出/140平奶油风.3droom.json" \
  --cad debug/cad_1F.json \
  --out "输出/140平奶油风.原图-识别对比.png" \
  --title "140平奶油风 · 户型结构识别前后对比"

python3 scripts/validate_kj.py "输出/140平奶油风.3droom.json"
```

常用参数：

- `--area-mode computed`（默认）：面积取房间面域复算值，校验干净；`label` 优先使用图面标注面积，但内墙皮/墙厚口径不同可能出现 >2% 提示。
- `--labels labels.json`：覆盖 `white.labels`，格式 `[{"n":"主卧","e":"12.0㎡","p":[x,z]}]`。
- `--no-furniture`：只导出结构；3D Room 在无家具时会按房间类型自动布置程序化家具。
- `--fresh-pdf`：强制重跑 `PDF → cad_1F.json → white.json`。

## 导出规则（必须保留）

- 房间面域来自 `white.floors.*.inner`，在门和落地玻璃洞口加细分割带，避免门洞把所有房间连成一个多边形；分割带只能覆盖洞口端点的毫米级误差（约 35–45mm），不能沿洞口方向长距离外伸穿过垂直墙，也不能用大 buffer 吃掉门垛/转角柱。
- 门洞分割带会在房间多边形上留下窄共边；3D Room 平面图必须按 `sholes` 裁掉洞口内的房间描边，避免把门洞分界显示成两根灰线。
- 房间多边形导出前必须做毫米级正交吸附：长边上 4–6mm 的 x/y 抖动不能被 3D Room 误判为斜墙；真实斜墙/异形转角（短方向偏差占边长 >8%）保持原方向。
- 墙矩形来自 `cad_1F.json.fills.A-WALL` 的真实填充 bbox，并去重；**不能**用切洞后的 `white.walls` 外轮廓 bbox，否则会把窗洞/门洞重新包成整面墙。
- 门、落地玻璃和缺少连续墙填充的大开口要补 `role="opening-carrier"` 的到顶墙盒；3D Room 的窗台、过梁和玻璃依附墙盒生成，只有两侧墙垛时玻璃无法横跨整个阳台开口。已有真实墙覆盖约 72% 以上洞长时不重复补载体。
- 墙盒和洞口载体生成后必须执行全屋墙端闭合自查：小间距转角缝、飘窗侧帮缝和墙垛缝（默认端部 ≤200mm、侧向 ≤180mm）延长搭接 12mm；大门洞、窗洞和阳台开口远超该阈值，不能被当成施工缝补实。无法用小容差解释的大缺口保留并提示核对 CAD/房间轮廓/洞口。
- 窗洞使用 `white.windows` 的 `sill/top/t`，玻璃推拉门/隔断使用 `white.glass`，平开门使用 `doors.hinge/jamb/h`。接近正交的门/窗端点不能因几毫米斜率被写成 4mm 厚薄包围盒；只有真实斜洞才输出 `diag=1`。
- `holeInfoList[].kind` 显式保留为 `window/glass/door`；目标系统 `slimKj()` 与 `kjStruct()` 必须透传该字段，第 1 步平面图才能把落地玻璃/低窗台窗画成玻璃而不是按门洞省略。
- 飘窗侧帮、卫生间短窗等 3–4 条等距平行线必须按窗/玻璃输出；小面积密实转角柱、门垛、窗端墙垛不能当碎片删除。
- 家具 `kind` 必须在 `validate_kj.py` 白名单内；`tall→ward`，普通 `low→tvcab`，但厨房内的 `low` 地柜按 `counter` 导出；房间归属按中心点/最近房间。
- 家具旋转必须按 3D Room 模型坐标换算，不能把 CAD 长轴角直接透传：3D Room 柜体为局部 X=长度、Z=进深，柜门/抽屉/操作面朝 `+Z`、背板朝 `-Z`；床为局部 X=床宽、Z=床长、床头朝 `-Z`。床优先使用 `white.json` 第 9 项已解算的 yaw（最终角 = `-angle + yawExtra`），并把导出的 `w/h` 换成 `床宽/床长`；衣柜、鞋柜、电视柜、橱柜、浴室柜、书架及冰箱/洗衣机等按进深两侧最近墙确定背面法向，输出使局部 `-Z` 贴墙、`+Z` 柜门朝房间的 yaw。无可靠靠墙侧的岛台/双面柜保留 CAD 方向并提示人工确认，不能随机翻 180°。
- `models/index.json` 的模型 `rot` 只修正 GLB 原始轴，不承担靠墙业务朝向；当前柜类 GLB 原始正面均为 `+Z`，`ward.rot` 必须为 `0`。若新模型原始正面为 `-Z` 才设置模型 `rot:180`，避免与导出 yaw 双重翻转。
- 3D Room `viewer.js` 的 GLB 模数缩放除按模数宽度计算外，还必须用家具进深 `rec.d` 限制 `sxz`，避免模型原始宽深比把柜体放大到突出墙面；床头、柜背、柜门朝向和门窗净空规则不能只停留在源项目渲染器中。
- 客餐厅识别必须区分三类长条符号：进深约 `0.30–0.46m`、长度可超过 `2.6m` 且贴墙的细线盒按电视柜/背景矮柜 `low`，不能因超长落入沙发；独立餐桌（常见椭圆/矩形、长边不贴墙且周边有餐椅）输出 `dining`，不能按长条沙发分类；被酷家乐压到 `A-FLAT` 层的沙发主体要用高复杂度整盒（约 `2.1–3.3m × 0.75–1.18m`、`n>=700`）恢复，并允许与已识别地毯重叠。
- 输出格式字段以 `references/kj-format.md` 和目标系统 `console.html` 的 `slimKj/kjRooms/kjStruct/kjFurn` 为准。

更完整的家装几何常识见 `references/modeling-rules.md`。

## 对比图要求

`make_compare.py` 必须在左右标题中明确写：

- 左：`原图（CAD / PDF 施工图）`
- 右：`识别输出图（结构 JSON）`

若原图是 PDF 且提供 `--cad`，按 `sx/sy/origin_pt` 与右侧同一米制范围裁剪；若是图片则完整展示原图。房间名优先放在房间内部，标签点错误或落在墙外时使用多边形质心。

## 本地 3D Room 导入测试

本地服务通常为 `http://127.0.0.1:8777/console.html`，服务目录是 `~/Desktop/装修全流程管理系统/3droom`。

1. 打开控制台并进入第 1 步；
2. 将 `*.3droom.json` 拖入「选择 JSON」或通过隐藏的 `#jsonFile` 设置文件；
3. 等待 `kjRooms/kjStruct/kjFurn` 解析，检查房间数、墙段数、门窗洞数和截图；
4. 不点击无绑定的 `#btnNew`；未明确要求保存/部署时，只做本地导入验证，不写线上数据。

## 已知边界

- 矢量 PDF 管线的图层映射和标定参数来自当前酷家乐导出方言；换图纸时优先复用 `cad_1F.json` 内的 `sx/sy/origin_pt`，全新导出格式需要重新标定/补图层规则。
- 扫描件、照片、文字转曲严重的 PDF 无法稳定提取房间名和面积；应引入 OCR/视觉识别或人工确认标签，不能伪造为纯确定性结果。
- 房间面积默认是内墙皮几何面积，与含墙公摊的产权/图标面积可能不同；需要图标面积时用 `--area-mode label` 或 `--labels` 显式提供。
- 家具是结构 JSON 的可选增强；若朝向/模型映射未验收，使用 `--no-furniture` 先保证墙、窗、门、房间正确。
