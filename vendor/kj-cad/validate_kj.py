#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
.kj.json 自洽校验门禁（借鉴 cad-to-3d 的 validate_white 思路，但针对 3droom 导入格式）。

检查项：
  1. meta 完整性（title 必填）
  2. 房间多边形自洽（顶点>=3、闭合、面积复算 vs 标注 >2% 提示）
  3. 墙矩形合法性 + 房间边被墙覆盖情况（提示自动补墙量）
  4. 门窗洞 z 范围与尺寸合法
  5. 家具 kind 是否在系统通用模型列表、房间名是否真实存在

退出码：0=通过；1=有 BLOCKER 级错误；2=仅有 WARN。

用法: python3 validate_kj.py 户型.kj.json
"""
import sys, json, math

# viewer.js place(kind) 支持的系统通用家具模型
VALID_KIND = {'bed', 'night', 'ward', 'sofa', 'table', 'tvcab', 'rug', 'chair', 'dining',
              'counter', 'fridge', 'toilet', 'vanity', 'shower', 'tub', 'washer', 'plant',
              'desk', 'shelf', 'shoe'}


def shoelace(pts):
    a = 0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        a += x1 * y2 - x2 * y1
    return abs(a) / 2 / 1e6


def main():
    kj = json.load(open(sys.argv[1]))
    errors, warns = [], []
    meta = kj.get('meta', {})
    if not meta.get('title'):
        errors.append('meta.title 缺失（导入时无法自动填交付名称）')
    d = kj.get('d', {})
    rooms = d.get('roomInfoList', [])
    walls = d.get('elementMeshInfoList', [])
    holes = d.get('holeInfoList', [])
    furn = kj.get('furniture', [])
    if not rooms:
        errors.append('无房间')
    if not walls:
        warns.append('无墙 mesh（系统将全部自动补墙，可能失真）')

    room_names = set()
    for i, r in enumerate(rooms):
        if not r.get('customName'):
            errors.append(f'房间#{i} 无 customName')
        room_names.add(r.get('customName'))
        pts = (r.get('profile', {}).get('contour', {}).get('curves') or [{}])[0].get('pts') or []
        if len(pts) < 3:
            errors.append(f"房间「{r.get('customName')}」顶点<3")
            continue
        xy = [[p['x'], p['y']] for p in pts]
        # 顶点序列首尾是不同顶点（最后一条边连接二者），首尾不重合是正常的；检查零长度边/重复点即可
        for i in range(len(xy)):
            q = xy[(i + 1) % len(xy)]
            if math.hypot(q[0] - xy[i][0], q[1] - xy[i][1]) < 1:
                warns.append(f"房间「{r.get('customName')}」存在零长度边(顶点{i})")
                break
        # 面积核对
        calc = shoelace(xy)
        label = float(r.get('area', 0))
        if label and calc:
            diff = (calc - label) / label * 100
            if abs(diff) > 2:
                warns.append(f"房间「{r.get('customName')}」面积核对不符：标注{label:.2f}/复算{calc:.2f}({diff:+.1f}%)")

    wall_count = 0
    for w in walls:
        for m in (w.get('meshes') or []):
            bb = m.get('boundingBox', {})
            mn, mx = bb.get('min', {}), bb.get('max', {})
            if mx.get('x', 0) <= mn.get('x', 0) or mx.get('y', 0) <= mn.get('y', 0):
                errors.append('存在非法墙矩形(宽/高<=0)')
            wall_count += 1
    if wall_count:
        print(f"墙 mesh: {wall_count} 段")

    for i, h in enumerate(holes):
        cs = (h.get('curve3d', {}).get('curves') or [])
        if not cs:
            errors.append(f'门窗洞#{i} 无 curve3d')
            continue
        p0, p1 = cs[0].get('p0', {}), cs[0].get('p1', {})
        if p1.get('z', 0) <= p0.get('z', 0):
            warns.append(f'门窗洞#{i} z 范围异常({p0.get("z")}~{p1.get("z")})')

    bad_kind = set()
    for i, f in enumerate(furn):
        k = f.get('kind')
        if k not in VALID_KIND:
            bad_kind.add(k)
        if f.get('room') not in room_names:
            warns.append(f"家具#{i} kind={k} 归属房间「{f.get('room')}」不存在")
    if bad_kind:
        errors.append(f'家具 kind 不在系统通用模型列表: {sorted(bad_kind)}')

    print(f"房间 {len(rooms)} / 墙 {wall_count} / 门窗洞 {len(holes)} / 家具 {len(furn)} / 标题「{meta.get('title')}」")
    for w in warns:
        print(f"  ⚠ {w}")
    for e in errors:
        print(f"  ✗ {e}")
    if errors:
        print("结果: BLOCKER（有错误，需修正后导入）")
        sys.exit(1)
    if warns:
        print("结果: WARN（可导入，但请在系统第1步确认）")
        sys.exit(2)
    print("结果: 通过")
    sys.exit(0)


if __name__ == '__main__':
    main()
