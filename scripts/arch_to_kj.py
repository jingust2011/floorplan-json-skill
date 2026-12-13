#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
arch_to_kj.py —— 建筑制图方言（A-WALL / A-GLAZ / A-DOOR / A-ROOM）→ 3droom .kj.json

和 cad_to_kj.py（酷家乐方言：BS-* 双线墙 + DS-门窗 图块）互补：
  · 墙 = A-WALL / A-WALL-NEW 上的 SOLID 填充块（直接按多边形栅格化，不靠双线配对）
  · 门窗 = 墙带缺口（gap），再用 A-DOOR 弧线/门扇、A-GLAZ 窗线判断是门还是窗
  · 房间名 = A-ROOM 的 TEXT/MTEXT（R12 文件常是 GBK 字节，自动按 GBK 解）

用法：
  python arch_to_kj.py 图纸.dxf 输出.kj.json --title "青荷苑 A1"
  可选：--scale 1.0（图纸单位 mm，一般不用改）  --floor-height 2900  --no-flip-y
"""
import argparse
import json
import math
import os
import sys

import cv2
import ezdxf
import numpy as np

G = 10.0          # 栅格分辨率 mm/px
M = 2000.0        # 外扩边距，必须留足，否则外墙外圈填不满
MIN_ROOM_M2 = 1.0

WALL_LAYERS = ('A-WALL', 'A-WALL-NEW', 'A-WALL-EXIST', 'WALL')
GLAZ_LAYERS = ('A-GLAZ', 'A-WINDOW', 'WINDOW')
DOOR_LAYERS = ('A-DOOR', 'DOOR')
ROOM_LAYERS = ('A-ROOM', 'A-AREA', 'ROOM')


def dec(s):
    """R12 没有编码声明：ezdxf 按 cp1252 读，中文要么是 UTF-8 字节、要么是 GBK 字节，
    个别字节在 cp1252 里没有映射会被解成孤立代理字符（\\udc8d 这种），这里先还原成字节再判定。"""
    if not s:
        return ''
    buf = bytearray()
    for ch in str(s):
        o = ord(ch)
        if 0xDC80 <= o <= 0xDCFF:
            buf.append(o - 0xDC00)
        else:
            try:
                buf += ch.encode('cp1252')
            except Exception:
                buf += ch.encode('utf-8', 'ignore')
    raw = bytes(buf)
    for enc in ('utf-8', 'gbk', 'big5'):
        try:
            t = raw.decode(enc)
        except Exception:
            continue
        if any('\u4e00' <= c <= '\u9fff' for c in t):
            return t
    return s


def quad_of(e):
    """SOLID 的 4 个顶点按 0-1-3-2 才是真实多边形顺序（0-1-2-3 是 Z 字形）。"""
    v = [e.dxf.get(k) for k in ('vtx0', 'vtx1', 'vtx2', 'vtx3')]
    p = [(a.x, a.y) for a in v]
    if len(set(p)) < 3:
        return None
    return [p[0], p[1], p[3], p[2]]


def bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def collect(doc):
    msp = doc.modelspace()
    walls, glaz, doors, rooms = [], [], [], []
    for e in msp:
        lay = (e.dxf.layer or '').upper()
        t = e.dxftype()
        if lay in WALL_LAYERS or lay.startswith('A-WALL'):
            if t == 'SOLID':
                q = quad_of(e)
                if q:
                    walls.append(q)
            elif t in ('LWPOLYLINE', 'POLYLINE'):
                pts = [(p[0], p[1]) for p in e.points()] if t == 'POLYLINE' else [(p[0], p[1]) for p in e.get_points('xy')]
                if len(pts) >= 3:
                    walls.append(pts)
            elif t == 'TRACE':
                q = quad_of(e)
                if q:
                    walls.append(q)
        elif lay in GLAZ_LAYERS:
            if t == 'LINE':
                glaz.append(((e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)))
            elif t in ('LWPOLYLINE', 'POLYLINE'):
                pts = [(p[0], p[1]) for p in e.points()] if t == 'POLYLINE' else [(p[0], p[1]) for p in e.get_points('xy')]
                for i in range(len(pts) - 1):
                    glaz.append((pts[i], pts[i + 1]))
        elif lay in DOOR_LAYERS:
            if t == 'ARC':
                c = (e.dxf.center.x, e.dxf.center.y)
                r = float(e.dxf.radius)
                doors.append({'kind': 'arc', 'c': c, 'r': r,
                              'bb': (c[0] - r, c[1] - r, c[0] + r, c[1] + r)})
            elif t == 'LINE':
                a, b = (e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)
                doors.append({'kind': 'line', 'bb': (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])),
                              'pts': [a, b]})
            elif t in ('LWPOLYLINE', 'POLYLINE'):
                pts = [(p[0], p[1]) for p in e.points()] if t == 'POLYLINE' else [(p[0], p[1]) for p in e.get_points('xy')]
                doors.append({'kind': 'poly', 'bb': bbox(pts), 'pts': pts})
        elif lay in ROOM_LAYERS:
            if t in ('TEXT',):
                rooms.append(((e.dxf.insert.x, e.dxf.insert.y), dec(e.dxf.text), float(e.dxf.height)))
            elif t == 'MTEXT':
                rooms.append(((e.dxf.insert.x, e.dxf.insert.y), dec(e.text), float(e.dxf.char_height)))
    return walls, glaz, doors, rooms


def merge_rects(rects, tol=20, gap=60):
    rects = [list(r) for r in rects]
    changed = True
    while changed:
        changed = False
        out = []
        while rects:
            a = rects.pop()
            merged = False
            for b in out:
                same_x = abs(a[0] - b[0]) <= tol and abs(a[2] - b[2]) <= tol
                same_y = abs(a[1] - b[1]) <= tol and abs(a[3] - b[3]) <= tol
                if (same_x and a[1] <= b[3] + gap and a[3] >= b[1] - gap) or \
                   (same_y and a[0] <= b[2] + gap and a[2] >= b[0] - gap):
                    b[0], b[1] = min(a[0], b[0]), min(a[1], b[1])
                    b[2], b[3] = max(a[2], b[2]), max(a[3], b[3])
                    merged = True
                    changed = True
                    break
            if not merged:
                out.append(a)
        rects = out
    return [tuple(r) for r in rects]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dxf')
    ap.add_argument('out')
    ap.add_argument('--title', default='')
    ap.add_argument('--floor-height', type=float, default=2900)
    ap.add_argument('--close-r', type=int, default=40)
    ap.add_argument('--no-flip-y', action='store_true')
    args = ap.parse_args()

    doc = ezdxf.readfile(args.dxf)
    walls, glaz, doors, rtexts = collect(doc)
    if not walls:
        sys.exit('未找到墙体（A-WALL 的 SOLID 填充块）。这份图纸可能不是建筑制图方言。')

    allpts = [p for w in walls for p in w]
    minx, miny = min(p[0] for p in allpts), min(p[1] for p in allpts)
    maxx, maxy = max(p[0] for p in allpts), max(p[1] for p in allpts)

    X0, Y0 = minx - M, miny - M
    W = int((maxx - minx + 2 * M) / G) + 10
    H = int((maxy - miny + 2 * M) / G) + 10

    def to_px(x, y):
        return int(round((x - X0) / G)), int(round((y - Y0) / G))

    # 墙带 / 门窗缺口在下面算，栅格化要用它们先补封口线
    # 墙带坐标（用于把多边形边界吸到墙面上）
    xs_all, ys_all = [], []
    rects = []
    for poly in walls:
        x0, y0, x1, y1 = bbox(poly)
        if x1 - x0 < 20 or y1 - y0 < 20:
            continue
        rects.append((x0, y0, x1, y1))
        xs_all += [x0, x1]
        ys_all += [y0, y1]
    rects = merge_rects(rects)

    def cluster(vals, tol=40):
        vals = sorted(vals)
        out = []
        for v in vals:
            if not out or v - out[-1] > tol:
                out.append(v)
            else:
                out[-1] = (out[-1] + v) / 2
        return out

    XS, YS = cluster(xs_all), cluster(ys_all)

    def snap(v, arr, tol=60):
        best = None
        for a in arr:
            d = abs(a - v)
            if d <= tol and (best is None or d < best[0]):
                best = (d, a)
        return best[1] if best else v

    def ortho(pts):
        out = []
        for i, (x, y) in enumerate(pts):
            px = snap(x, XS)
            py = snap(y, YS)
            out.append((px, py))
        # 去重复点
        ded = []
        for p in out:
            if not ded or abs(p[0] - ded[-1][0]) > 1 or abs(p[1] - ded[-1][1]) > 1:
                ded.append(p)
        if len(ded) > 1 and abs(ded[0][0] - ded[-1][0]) < 1 and abs(ded[0][1] - ded[-1][1]) < 1:
            ded.pop()
        # 曼哈顿化：approxPolyDP 会把 100mm 的小台阶压成一条斜边，
        # 斜边到了 3D 端会被当成斜墙画成一块斜板，所以这里必须补回直角
        man = []
        n = len(ded)
        for i in range(n):
            a, b = ded[i], ded[(i + 1) % n]
            dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
            if dx > 40 and dy > 40:
                corner = (b[0], a[1]) if dx <= dy else (a[0], b[1])
                man.append(a)
                man.append(corner)
            else:
                man.append(a)
        # 曼哈顿化会插出与邻点重合的顶点，先清掉再合并，否则系统校验报「零长度边」
        cl = []
        for q in man:
            if not cl or abs(q[0] - cl[-1][0]) > 1 or abs(q[1] - cl[-1][1]) > 1:
                cl.append(q)
        if len(cl) > 1 and abs(cl[0][0] - cl[-1][0]) <= 1 and abs(cl[0][1] - cl[-1][1]) <= 1:
            cl.pop()
        ded = cl
        # 共线合并
        res = []
        n = len(ded)
        for i in range(n):
            a, b, c = ded[i - 1], ded[i], ded[(i + 1) % n]
            if (abs(a[0] - b[0]) < 1 and abs(b[0] - c[0]) < 1) or (abs(a[1] - b[1]) < 1 and abs(b[1] - c[1]) < 1):
                continue
            res.append(b)
        return res if len(res) >= 3 else ded

    # ---------- 3. 门窗：墙带缺口 + 图元判类 ----------
    def near_entity(bb, ents, pad=60):
        for e in ents:
            b = e['bb'] if isinstance(e, dict) else (min(e[0][0], e[1][0]), min(e[0][1], e[1][1]),
                                                     max(e[0][0], e[1][0]), max(e[0][1], e[1][1]))
            if b[0] - pad <= bb[2] and b[2] + pad >= bb[0] and b[1] - pad <= bb[3] and b[3] + pad >= bb[1]:
                return True
        return False

    bands = {}
    for (x0, y0, x1, y1) in rects:
        horiz = (x1 - x0) >= (y1 - y0)
        fx = (y0 + y1) / 2 if horiz else (x0 + x1) / 2
        th = (y1 - y0) if horiz else (x1 - x0)
        key = (0 if horiz else 1, round(fx / 60))
        bands.setdefault(key, []).append((horiz, fx, th, x0, y0, x1, y1))

    holes = []
    seals = []                     # 所有缺口都补封口线，不然外墙缺口会让洪水填充漏到室外
    for (ori, _), segs in bands.items():
        horiz = ori == 0
        segs.sort(key=lambda s: s[3] if horiz else s[4])
        for a, b in zip(segs, segs[1:]):
            if horiz:
                lo, hi, fx, th = a[5], b[3], a[1], max(a[2], b[2])
            else:
                lo, hi, fx, th = a[6], b[4], a[1], max(a[2], b[2])
            gap = hi - lo
            if gap < 250 or gap > 6500:
                continue
            if horiz:
                bb = (lo, fx - th / 2, hi, fx + th / 2)
            else:
                bb = (fx - th / 2, lo, fx + th / 2, hi)
            seals.append(bb)
            is_door = near_entity(bb, doors, pad=80)
            is_win = near_entity(bb, glaz, pad=40)
            if not is_door and not is_win:
                continue
            if is_door and is_win:          # 落地窗前面画了门弧的情况：宽的按窗算
                is_door = gap < 1500
            if is_door:
                z0, z1 = 0, 2100
            else:
                z0, z1 = (0 if gap >= 1500 else 900), 2400
            holes.append(dict(x0=bb[0], y0=bb[1], x1=bb[2], y1=bb[3], z0=z0, z1=z1, diag=0))

    # ---------- 2.5 墙栅格 + 缺口封口 + 房间面域 ----------
    img = np.zeros((H, W), np.uint8)
    for poly in walls:
        cv2.fillPoly(img, [np.array([to_px(x, y) for (x, y) in poly], dtype=np.int32)], 255)
    for a0, b0 in glaz:                   # 窗线本身就是玻璃：整面落地窗/阳台栏板只有线没有墙
        cv2.line(img, to_px(*a0), to_px(*b0), 255, 2)
    for (x0, y0, x1, y1) in seals:        # 缺口沿墙带中心补一条封口线
        if (x1 - x0) >= (y1 - y0):
            a, b = (x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)
        else:
            a, b = ((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1)
        cv2.line(img, to_px(*a), to_px(*b), 255, 3)

    r = args.close_r
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (2 * r + 1, 2 * r + 1))
    closed = cv2.morphologyEx(img, cv2.MORPH_CLOSE, k)
    flood = 255 - closed
    mask = np.zeros((H + 2, W + 2), np.uint8)
    cv2.floodFill(flood, mask, (0, 0), 0)
    num, lab, stats, cent = cv2.connectedComponentsWithStats(flood, 8)

    rooms2 = []
    for i2 in range(1, num):
        area2 = stats[i2, cv2.CC_STAT_AREA] * G * G / 1e6
        if area2 < MIN_ROOM_M2:
            continue
        m2 = (lab == i2).astype(np.uint8) * 255
        c2, _ = cv2.findContours(m2, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not c2:
            continue
        cnt = max(c2, key=cv2.contourArea)
        approx = cv2.approxPolyDP(cnt, 6.0, True)
        poly = ortho([(X0 + q[0][0] * G, Y0 + q[0][1] * G) for q in approx])
        if len(poly) < 3:
            continue
        name, best_h = None, -1
        ppx = np.array([[int((x - X0) / G), int((y - Y0) / G)] for x, y in poly], np.int32)
        for (tx, ty), txt, hh in rtexts:
            if any('\u4e00' <= ch <= '\u9fff' for ch in txt) and '㎡' not in txt and 'm²' not in txt:
                if cv2.pointPolygonTest(ppx, ((tx - X0) / G, (ty - Y0) / G), False) >= 0 and hh > best_h:
                    name, best_h = txt.strip(), hh
        rooms2.append({'name': name or ('空间%d' % (len(rooms2) + 1)), 'poly': poly, 'area': round(area2, 2)})
    rooms = rooms2

    # ---------- 4. 输出 ----------
    flip = not args.no_flip_y
    fy = (lambda v: -v) if flip else (lambda v: v)

    def fybox(x0, y0, x1, y1):
        y0, y1 = fy(y0), fy(y1)
        return (x0, min(y0, y1), x1, max(y0, y1))

    title = args.title or os.path.splitext(os.path.basename(args.dxf))[0]
    def _dedup(poly):
        out = []
        for q in poly:
            if not out or abs(q[0] - out[-1][0]) > 1 or abs(q[1] - out[-1][1]) > 1:
                out.append(q)
        if len(out) > 1 and abs(out[0][0] - out[-1][0]) <= 1 and abs(out[0][1] - out[-1][1]) <= 1:
            out.pop()
        return out

    for r in rooms:
        r['poly'] = _dedup(r['poly'])
        # 面积按去重后的多边形复算（与系统/validate 的鞋带公式一致，避免与标注对不上）
        pg = r['poly']
        ar = abs(sum(pg[i][0] * pg[(i + 1) % len(pg)][1] - pg[(i + 1) % len(pg)][0] * pg[i][1]
                     for i in range(len(pg)))) / 2 / 1e6
        r['area'] = round(ar, 2)

    room_list = [{
        'elementId': 'r%d' % (i + 1),
        'customName': r['name'],
        'roomTypeName': r['name'],
        'area': r['area'],
        'profile': {'contour': {'curves': [{'pts': [{'x': round(p[0], 1), 'y': round(fy(p[1]), 1)} for p in r['poly']]}]}},
    } for i, r in enumerate(rooms)]

    # 去掉图纸外的“墙体图例/小样”（青荷苑 A1 在平面下方 -12000 处放了两块 A-WALL 图例，
    # 不剔除的话 3D 里会飘出去一块孤墙）：以房间轮廓并集外扩 600mm 为界
    _px = [p[0] for r in rooms for p in r['poly']]
    _py = [p[1] for r in rooms for p in r['poly']]
    _bx0, _bx1 = min(_px) - 600, max(_px) + 600
    _by0, _by1 = min(_py) - 600, max(_py) + 600
    _kept = [rc for rc in rects if not (rc[2] < _bx0 or rc[0] > _bx1 or rc[3] < _by0 or rc[1] > _by1)]
    if len(_kept) < len(rects):
        print(f'剔除图纸外孤立墙体 {len(rects) - len(_kept)} 段（图例/小样）')
        rects = _kept

    mesh_list = [{'type': 'wall', 'meshes': [{'boundingBox': {
        'min': {'x': bb[0], 'y': bb[1], 'z': 0},
        'max': {'x': bb[2], 'y': bb[3], 'z': args.floor_height}}}]}
        for bb in (fybox(*rc) for rc in rects)]

    hole_list = []
    for i, h in enumerate(holes):
        b = fybox(h['x0'], h['y0'], h['x1'], h['y1'])
        hole_list.append({'elementId': 'h%d' % (i + 1), 'diag': 0,
                          'curve3d': {'curves': [{'p0': {'x': b[0], 'y': b[1], 'z': h['z0']},
                                                  'p1': {'x': b[2], 'y': b[3], 'z': h['z1']}}]}})

    kj = {
        'c': 'arch-to-kj',
        'd': {'roomInfoList': room_list, 'elementMeshInfoList': mesh_list, 'holeInfoList': hole_list},
        'furniture': [],
        'meta': {'title': title, 'rooms': len(room_list), 'walls': len(mesh_list),
                 'holes': len(hole_list), 'furniture': 0,
                 'yFlipped': 1 if flip else 0, 'coord': 'y-down', 'dialect': 'arch-A-WALL'},
    }
    json.dump(kj, open(args.out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(f'输出: {args.out}')
    print(f'房间 {len(room_list)} / 墙 {len(mesh_list)} / 门窗洞 {len(hole_list)}')
    for r in room_list:
        print(f"  {r['customName']:8s} 面积 {r['area']:>7} 顶点 {len(r['profile']['contour']['curves'][0]['pts'])}")


if __name__ == '__main__':
    main()
