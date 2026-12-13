#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
家具提取与分类：从 CAD 图块(INSERT)按图层+几何+房间归属，输出 .kj.json 的 furniture[]。

关键：INSERT 必须用仿射矩阵 T·R·S 递归展开（scale/rotation 不能丢，否则洁具/床位置尺寸错）。
分类是纯几何规则（CAD 块名常为无语义哈希），判断不准的 kind 在 SKILL 工作流里列给用户确认。

用法:
  python3 merge_furniture.py 户型.kj.json 户型.dxf
"""
import sys, math, json, argparse, collections
import numpy as np, ezdxf


def insert_matrix(e):
    sx = e.dxf.xscale if e.dxf.hasattr('xscale') else 1.0
    sy = e.dxf.yscale if e.dxf.hasattr('yscale') else 1.0
    rot = math.radians(e.dxf.rotation or 0.0)
    tx, ty = e.dxf.insert.x, e.dxf.insert.y
    S = np.array([[sx, 0, 0], [0, sy, 0], [0, 0, 1]], float)
    R = np.array([[math.cos(rot), -math.sin(rot), 0], [math.sin(rot), math.cos(rot), 0], [0, 0, 1]], float)
    T = np.array([[1, 0, tx], [0, 1, ty], [0, 0, 1]], float)
    return T @ R @ S


def walk(blk, M, pts, blocks, depth=0):
    if depth > 7:
        return
    for b in blk:
        t = b.dxftype()
        if t == 'LINE':
            for (x, y) in [(b.dxf.start.x, b.dxf.start.y), (b.dxf.end.x, b.dxf.end.y)]:
                v = M @ np.array([x, y, 1.0]); pts.append((v[0], v[1]))
        elif t in ('CIRCLE', 'ARC'):
            c = b.dxf.center; r = b.dxf.radius
            for (x, y) in [(c.x - r, c.y), (c.x + r, c.y), (c.x, c.y - r), (c.x, c.y + r)]:
                v = M @ np.array([x, y, 1.0]); pts.append((v[0], v[1]))
        elif t == 'INSERT':
            sub = blocks.get(b.dxf.name)
            if sub is not None:
                walk(sub, M @ insert_matrix(b), pts, blocks, depth + 1)


def classify(lay, w, h, room, rot):
    W, H = w, h
    if rot in (90, 270):
        W, H = h, w
    mx, mn = max(W, H), min(W, H)
    if lay == 'DS-洁具':
        if mx > 1300: return 'tub'
        if mn > 700: return 'shower'
        if mx >= 500: return 'vanity'
        return 'toilet'
    if lay == 'DS-电器':
        return 'fridge' if mn > 500 else 'washer'
    if lay == 'DS-固定家具':
        return 'ward' if mx > 1500 else 'shelf'
    if lay == 'DS-绿化陈设':
        return 'rug' if mn > 800 else 'plant'
    if lay == 'DS-定制五金':
        return 'counter' if mx >= 400 else None
    if lay == 'DS-活动家具':
        if mn > 1100: return 'bed'
        if 1500 <= mx and 500 <= mn <= 1000: return 'sofa'
        if 1000 <= mx <= 2200 and 600 <= mn <= 1000:
            return 'dining' if ('客' in room or '餐' in room) else 'desk'
        if 800 <= mx <= 1500 and 350 <= mn <= 600: return 'table'
        if mx < 650:
            return 'night' if '卧' in room else 'chair'
        if 1000 <= mx <= 2000 and mn < 450: return 'tvcab'
        return 'table'
    return 'plant'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('kj')
    ap.add_argument('dxf')
    args = ap.parse_args()

    doc = ezdxf.readfile(args.dxf)
    msp = doc.modelspace()
    blocks = {b.name: b for b in doc.blocks}
    kj = json.load(open(args.kj))
    # 房间多边形已是系统坐标系（y 向下）。若 cad_to_kj 做了 Y 翻转，家具中心/朝向也要镜像到同一坐标系
    FLIP = bool((kj.get('meta') or {}).get('yFlipped'))

    room_polys, room_centers = [], {}
    for r in kj['d']['roomInfoList']:
        pts = [[p['x'], p['y']] for p in r['profile']['contour']['curves'][0]['pts']]
        room_polys.append((r['customName'], pts))
        room_centers[r['customName']] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))

    def pin(cx, cy):
        for name, pts in room_polys:
            ins = False; j = len(pts) - 1
            for i in range(len(pts)):
                xi, yi = pts[i]; xj, yj = pts[j]
                if (yi > cy) != (yj > cy) and cx < (xj - xi) * (cy - yi) / (yj - yi) + xi:
                    ins = not ins
                j = i
            if ins:
                return name
        return ''

    def nearest(cx, cy):
        b, bd = '', 1e9
        for n, (rx, ry) in room_centers.items():
            d = math.hypot(cx - rx, cy - ry)
            if d < bd:
                bd = d; b = n
        return b

    # 图纸范围 = 房间多边形 bbox 外扩
    xs = [p[0] for _, pts in room_polys for p in pts]
    ys = [p[1] for _, pts in room_polys for p in pts]
    minx, maxx = min(xs) - 500, max(xs) + 500
    miny, maxy = min(ys) - 500, max(ys) + 500

    furns = []
    for e in msp:
        if e.dxftype() != 'INSERT':
            continue
        lay = e.dxf.layer
        if not any(f in lay for f in ['家具', '洁具', '电器', '台面', '陈设', '五金', '柜体']):
            continue
        blk = blocks.get(e.dxf.name)
        if blk is None:
            continue
        pts = []
        walk(blk, insert_matrix(e), pts, blocks, 0)
        if not pts:
            continue
        xs2 = [p[0] for p in pts]; ys2 = [p[1] for p in pts]
        w = max(xs2) - min(xs2); h = max(ys2) - min(ys2)
        cx = (min(xs2) + max(xs2)) / 2; cy = (min(ys2) + max(ys2)) / 2
        if FLIP:                       # CAD y 向上 → 系统 y 向下：镜像 y 与朝向
            cy = -cy
        if not (minx < cx < maxx and miny < cy < maxy):
            continue
        if w < 110 or h < 110:
            continue
        room = pin(cx, cy) or nearest(cx, cy)
        rot = int(round(e.dxf.rotation or 0)) % 360
        kind = classify(lay, w, h, room, rot)
        if not kind:
            continue
        out_rot = (-rot) % 360 if FLIP else rot
        furns.append(dict(kind=kind, room=room, x=round(cx), y=round(cy), w=round(w), h=round(h), rot=out_rot))

    kj['furniture'] = furns
    kj['meta']['furniture'] = len(furns)
    json.dump(kj, open(args.kj, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    print(f"家具 {len(furns)} 件")
    print("分类:", dict(collections.Counter(f['kind'] for f in furns)))
    print("房间:", dict(collections.Counter(f['room'] for f in furns)))


if __name__ == '__main__':
    main()
