#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""from_plan — 把「看图填出来的 plan.json」变成能直接建模的户型数据。

这是本技能的主路线（vision）：Agent 用眼睛读平面图（房间名、墙位、门窗、家具），
把结果写成 plan.json（坐标全部落在 gridscan 量出来的轴线上），由本脚本做**确定性的几何构建**：

    plan.json  ──►  墙（外墙/隔墙、厚度、转角闭合）
                ──►  门窗洞口（按墙上位置切洞）
                ──►  房间（多边形 + 面积，鞋带公式复算）
                ──►  家具（标准件 + 位置 + 朝向，全部落在房间内）
                ──►  三份产物：
                     户型结构.json       housespec/1，通用契约
                     <名字>.kj.json      酷家乐同构，可直接导入 3droom 后台
                     核对图.png          墙/房间/门窗/家具的可视化

用法
    python3 from_plan.py plan.json -o ./fp_out
    python3 from_plan.py plan.json -o ./fp_out --image 原图.png      # 核对图叠在原图上
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# ------------------------------------------------------------------ 家具型号
CAT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'models', 'furniture-catalog.json')

# 模型库 type → 3droom/floorplan-viewer 的参数化模型键
VIEWER_KIND = {
    'bed': 'bed', 'single_bed': 'bed', 'kids_bed': 'bed', 'lounger': 'bed',
    'nightstand': 'night', 'dresser': 'night',
    'wardrobe': 'ward', 'closet': 'ward',
    'sofa': 'sofa', 'sofa_l': 'sofa', 'armchair': 'sofa',
    'coffee_table': 'table',
    'tv': 'tvcab', 'sideboard': 'tvcab', 'piano': 'tvcab',
    'rug': 'rug',
    'chair': 'chair', 'office_chair': 'chair', 'dining_chair': 'chair', 'outdoor_chair': 'chair',
    'dining_table': 'dining', 'round_table': 'dining', 'outdoor_table': 'dining',
    'kitchen_counter': 'counter', 'stove': 'counter', 'sink_kitchen': 'counter',
    'kitchen_island': 'counter', 'bar_counter': 'counter',
    'fridge': 'fridge',
    'toilet': 'toilet', 'vanity': 'vanity', 'mirror': 'vanity',
    'shower': 'shower', 'bathtub': 'tub',
    'washer': 'washer', 'dryer_rack': 'washer',
    'plant': 'plant', 'umbrella': 'plant',
    'desk': 'desk', 'desk_l': 'desk',
    'bookshelf': 'shelf', 'cabinet': 'shelf',
    'shoe_cabinet': 'shoe', 'console': 'shoe',
    'floor_lamp': 'lamp', 'art': 'shelf', 'ac': 'shelf',
}

# 中文别名 → 模型库 type（Agent 看图时可能直接写中文）
TYPE_CN = {
    '床': 'bed', '双人床': 'bed', '单人床': 'single_bed', '儿童床': 'kids_bed', '榻榻米': 'bed',
    '床头柜': 'nightstand', '斗柜': 'dresser', '梳妆台': 'dresser',
    '衣柜': 'wardrobe', '衣帽间柜': 'closet', '储物柜': 'cabinet',
    '沙发': 'sofa', '三人沙发': 'sofa', 'L形沙发': 'sofa_l', '单人沙发': 'armchair',
    '茶几': 'coffee_table', '电视柜': 'tv', '边柜': 'sideboard', '钢琴': 'piano',
    '地毯': 'rug', '圆地毯': 'rug',
    '椅子': 'chair', '餐椅': 'dining_chair', '办公椅': 'office_chair', '凳子': 'chair',
    '餐桌': 'dining_table', '圆桌': 'round_table', '吧台': 'bar_counter',
    '橱柜': 'kitchen_counter', '灶台': 'stove', '水槽': 'sink_kitchen', '中岛': 'kitchen_island',
    '冰箱': 'fridge',
    '马桶': 'toilet', '坐便器': 'toilet', '洗手台': 'vanity', '浴室柜': 'vanity', '台盆': 'vanity',
    '淋浴': 'shower', '淋浴房': 'shower', '浴缸': 'bathtub',
    '洗衣机': 'washer', '晾衣架': 'dryer_rack',
    '绿植': 'plant', '植物': 'plant', '花艺': 'plant',
    '书桌': 'desk', '写字台': 'desk', '书柜': 'bookshelf', '书架': 'bookshelf',
    '鞋柜': 'shoe_cabinet', '玄关柜': 'console',
    '落地灯': 'floor_lamp', '挂画': 'art', '空调': 'ac',
    '楼梯': 'stairs',
    '岛台': 'kitchen_island', '中岛台': 'kitchen_island', '操作台': 'kitchen_counter',
    '圆餐桌': 'round_table', '长餐桌': 'dining_table', '餐边柜': 'sideboard',
    '组合沙发': 'sofa_l', '转角沙发': 'sofa_l', '弧形沙发': 'sofa_l', '双人沙发': 'sofa',
    '单人椅': 'armchair', '休闲椅': 'armchair', '躺椅': 'lounger', '贵妃榻': 'lounger',
    '电视': 'tv', '壁炉': 'sideboard', '端景台': 'console',
    '镜子': 'mirror', '装饰画': 'art', '晾衣杆': 'dryer_rack',
    '洗衣机烘干机': 'washer', '烘干机': 'washer',
    '户外桌': 'outdoor_table', '户外椅': 'outdoor_chair', '遮阳伞': 'umbrella',
    '踏步': 'stairs', '台阶': 'stairs', '飘窗': 'unknown',
}

# 模糊兜底：客户/Agent 写了个表里没有的词，按关键字猜一类，别直接掉成 unknown
TYPE_FUZZY = [
    ('床', 'bed'), ('柜', 'cabinet'), ('沙发', 'sofa'), ('椅', 'chair'),
    ('桌', 'dining_table'), ('几', 'coffee_table'), ('灯', 'floor_lamp'),
    ('马桶', 'toilet'), ('盆', 'vanity'), ('浴', 'bathtub'), ('淋浴', 'shower'),
    ('灶', 'stove'), ('冰', 'fridge'), ('洗', 'washer'), ('植', 'plant'), ('画', 'art'),
]


def norm_type(t):
    """中文/别名/近义词 → 模型库 type；兜底按关键字归类。"""
    t = (t or '').strip()
    t = TYPE_CN.get(t, t)
    if t in VIEWER_KIND or t in ('unknown',):
        return t
    for kw, tt in TYPE_FUZZY:
        if kw in t:
            return tt
    if any(k in t for k in ('柜', 'cabinet')):
        return 'cabinet'
    return t



CJK_FONTS = [
    '/System/Library/Fonts/STHeiti Medium.ttc',
    '/System/Library/Fonts/Supplemental/Songti.ttc',
    '/System/Library/Fonts/PingFang.ttc',
    '/Library/Fonts/Arial Unicode.ttf',
    'C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/simhei.ttf',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
]


def load_cjk_font(size):
    for p in CJK_FONTS:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return None


def load_catalog():
    d = json.load(open(CAT_PATH, encoding='utf-8'))
    items = d['items'] if isinstance(d, dict) else d
    return {it['type']: it for it in items}


# ------------------------------------------------------------------ 几何工具
def pip(px, py, poly):
    """射线法：点是否在多边形内"""
    c = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > py) != (yj > py):
            if px < (xj - xi) * (py - yi) / (yj - yi + 1e-12) + xi:
                c = not c
        j = i
    return c


def shoelace(poly):
    s = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0 / 1e6          # mm² → ㎡


def bbox(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def dedup(poly, tol=1.0):
    out = []
    for p in poly:
        if not out or abs(p[0] - out[-1][0]) > tol or abs(p[1] - out[-1][1]) > tol:
            out.append(p)
    while len(out) > 2 and abs(out[0][0] - out[-1][0]) <= tol and abs(out[0][1] - out[-1][1]) <= tol:
        out.pop()
    return out


def snap_poly(poly, grid_x, grid_y):
    """把多边形顶点吸到最近的轴线坐标上（容差 60mm），保证房间边和墙严格共线"""
    out = []
    for x, y in poly:
        nx = min(grid_x, key=lambda g: abs(g - x)) if grid_x else x
        ny = min(grid_y, key=lambda g: abs(g - y)) if grid_y else y
        if abs(nx - x) <= 60:
            x = nx
        if abs(ny - y) <= 60:
            y = ny
        out.append([round(x), round(y)])
    return dedup(out)


# ------------------------------------------------------------------ 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('plan', help='plan.json（看图填的房间/门窗/家具表）')
    ap.add_argument('-o', '--out', required=True, help='产物目录')
    ap.add_argument('--image', default='', help='原图，用于把核对图叠在原图上')
    ap.add_argument('--height', type=float, default=0, help='层高（米），默认取 plan.height 或 2.9')
    a = ap.parse_args()

    plan = json.load(open(a.plan, encoding='utf-8'))
    cat = load_catalog()
    os.makedirs(a.out, exist_ok=True)

    unit = plan.get('unit', 'px')
    H = float(a.height or plan.get('height') or 2.9)
    t_out = float(plan.get('thickness', {}).get('outer') or 240)
    t_in = float(plan.get('thickness', {}).get('inner') or 120)
    size = plan.get('size') or {}
    grid = plan.get('grid') or {}
    warn = []

    # ---- 坐标 → 毫米
    if unit == 'px':
        gx, gy = list(grid.get('x') or []), list(grid.get('y') or [])
        if len(gx) < 2 or len(gy) < 2:
            sys.exit('unit=px 时必须给 grid.x / grid.y（gridscan.py 输出的轴线像素）')
        if not size.get('w') or not size.get('h'):
            sys.exit('unit=px 时必须给 size.w / size.h（外墙总宽/总深，mm）')
        gx0, gx1, gy0, gy1 = gx[0], gx[-1], gy[0], gy[-1]
        sx = size['w'] / float(gx1 - gx0)
        sy = size['h'] / float(gy1 - gy0)
        if abs(sx / sy - 1) > 0.06:
            warn.append('横纵比例差 %.0f%%（%.4f vs %.4f mm/px），检查总尺寸是否填反'
                        % (abs(sx / sy - 1) * 100, sx, sy))

        def g2mm_x(i):
            """像素 → 毫米。给的是像素就直接换算；给的是轴线序号就按序号插值。"""
            i = float(i)
            if abs(i) <= len(gx) - 1 and plan.get('coords') == 'index':
                lo = int(np.floor(i))
                hi = min(len(gx) - 1, lo + 1)
                v = gx[lo] + (gx[hi] - gx[lo]) * (i - lo)
            else:
                v = i
            return (v - gx0) * sx

        def g2mm_y(j):
            j = float(j)
            if abs(j) <= len(gy) - 1 and plan.get('coords') == 'index':
                lo = int(np.floor(j))
                hi = min(len(gy) - 1, lo + 1)
                v = gy[lo] + (gy[hi] - gy[lo]) * (j - lo)
            else:
                v = j
            return (v - gy0) * sy

        px2mm = lambda x, y: [g2mm_x(x), g2mm_y(y)]
    else:
        sx = sy = 1.0
        gx0 = gy0 = 0.0
        px2mm = lambda x, y: [float(x) * sx, float(y) * sy]

    # ---- 房间
    rooms = []
    for r in plan.get('rooms') or []:
        if not r.get('poly'):
            continue
        poly = [px2mm(*p) for p in r['poly']]
        poly = [[round(p[0], 1), round(p[1], 1)] for p in poly]
        name = str(r.get('name') or '房间')
        rooms.append({'name': name, 'poly': poly, 'area_label': r.get('area')})
    if not rooms:
        sys.exit('plan.rooms 里没有多边形')

    # 轴线集合：把所有房间顶点坐标聚成「线」，再把每个顶点吸到线上
    # —— 两个房间的公共边只要读图偏差在 60mm 内，就会被吸成同一条线，墙才不会重影
    def cluster(vals, tol=60):
        vals = sorted(set(vals))
        out = []
        for v in vals:
            if out and v - out[-1][-1] <= tol:
                out[-1].append(v)
            else:
                out.append([v])
        return [round(sum(g) / len(g), 1) for g in out]

    gx_mm = cluster([p[0] for r in rooms for p in r['poly']])
    gy_mm = cluster([p[1] for r in rooms for p in r['poly']])
    for r in rooms:
        r['poly'] = snap_poly(r['poly'], gx_mm, gy_mm)
        r['area'] = round(shoelace(r['poly']), 2)
        r['bbox'] = [round(v, 1) for v in bbox(r['poly'])]

    # 房间互相压盖检查（压盖说明有一间读偏了，先报出来再决定改哪间）
    for i in range(len(rooms)):
        for j in range(i + 1, len(rooms)):
            ax0, ay0, ax1, ay1 = rooms[i]['bbox']
            bx0, by0, bx1, by1 = rooms[j]['bbox']
            if min(ax1, bx1) - max(ax0, bx0) > 120 and min(ay1, by1) - max(ay0, by0) > 120:
                cx, cy = (max(ax0, bx0) + min(ax1, bx1)) / 2, (max(ay0, by0) + min(ay1, by1)) / 2
                if pip(cx, cy, rooms[i]['poly']) and pip(cx, cy, rooms[j]['poly']):
                    warn.append('%s 与 %s 互相压盖，面积会偏大' % (rooms[i]['name'], rooms[j]['name']))

    # ---- 墙：按房间边的「谁在这一侧」判定内外墙，再合并成整段
    XS = sorted({round(p[0]) for r in rooms for p in r['poly']})
    YS = sorted({round(p[1]) for r in rooms for p in r['poly']})

    def side_room(x, y):
        for r in rooms:
            if pip(x, y, r['poly']):
                return r
        return None

    walls = []
    for Y in YS:
        segs = []
        for i in range(len(XS) - 1):
            x0, x1 = XS[i], XS[i + 1]
            if x1 - x0 < 60:
                continue
            mx = (x0 + x1) / 2.0
            up = side_room(mx, Y - 2)
            dn = side_room(mx, Y + 2)
            if up is dn:            # 两侧是同一间房：这条线只是房间内部的折线，不是墙
                continue
            up = up is not None
            dn = dn is not None
            if up and dn:
                segs.append([x0, x1, t_in, 0])          # 隔墙，骑线
            elif dn:
                segs.append([x0, x1, t_out, 1])         # 外墙，往下（房间外侧）
            else:
                segs.append([x0, x1, t_out, -1])        # 外墙，往上
        # 合并同类相邻段
        cur = None
        for s in segs:
            if cur and s[2] == cur[2] and s[3] == cur[3] and abs(s[0] - cur[1]) < 1:
                cur[1] = s[1]
            else:
                if cur:
                    walls.append(('h', Y, cur[0], cur[1], cur[2], cur[3]))
                cur = list(s)
        if cur:
            walls.append(('h', Y, cur[0], cur[1], cur[2], cur[3]))

    for X in XS:
        segs = []
        for i in range(len(YS) - 1):
            y0, y1 = YS[i], YS[i + 1]
            if y1 - y0 < 60:
                continue
            my = (y0 + y1) / 2.0
            lf = side_room(X - 2, my)
            rt = side_room(X + 2, my)
            if lf is rt:
                continue
            lf = lf is not None
            rt = rt is not None
            if lf and rt:
                segs.append([y0, y1, t_in, 0])
            elif rt:
                segs.append([y0, y1, t_out, -1])        # 房间在右，外墙往左
            else:
                segs.append([y0, y1, t_out, 1])         # 房间在左，外墙往右
        cur = None
        for s in segs:
            if cur and s[2] == cur[2] and s[3] == cur[3] and abs(s[0] - cur[1]) < 1:
                cur[1] = s[1]
            else:
                if cur:
                    walls.append(('v', X, cur[0], cur[1], cur[2], cur[3]))
                cur = list(s)
        if cur:
            walls.append(('v', X, cur[0], cur[1], cur[2], cur[3]))

    # 墙体矩形（沿墙两端各外延半个墙厚，转角才闭合）
    wrects = []
    for ori, fix, s0, s1, t, sd in walls:
        ext = t / 2.0
        if ori == 'h':
            if sd == 0:
                y0, y1 = fix - t / 2, fix + t / 2
            elif sd > 0:
                y0, y1 = fix, fix + t
            else:
                y0, y1 = fix - t, fix
            wrects.append({'ori': 'h', 'line': fix, 'a': s0 - ext, 'b': s1 + ext,
                           'x0': s0 - ext, 'x1': s1 + ext, 'y0': y0, 'y1': y1, 't': t,
                           'kind': 'outer' if t == t_out else 'inner'})
        else:
            if sd == 0:
                x0, x1 = fix - t / 2, fix + t / 2
            elif sd > 0:
                x0, x1 = fix, fix + t
            else:
                x0, x1 = fix - t, fix
            wrects.append({'ori': 'v', 'line': fix, 'a': s0 - ext, 'b': s1 + ext,
                           'x0': x0, 'x1': x1, 'y0': s0 - ext, 'y1': s1 + ext, 't': t,
                           'kind': 'outer' if t == t_out else 'inner'})

    # ---- 门窗：落在哪堵墙上，就在那堵墙上切洞
    holes = []
    for op in plan.get('openings') or []:
        seg = op.get('seg')
        if not seg or len(seg) != 2:
            continue
        p1 = px2mm(*seg[0])
        p2 = px2mm(*seg[1])
        typ = str(op.get('type') or 'door')
        dx, dy = abs(p2[0] - p1[0]), abs(p2[1] - p1[1])
        ori = 'h' if dx >= dy else 'v'
        if typ == 'door':
            z0, z1 = 0.0, float(op.get('height') or 2.1)
        elif typ == 'window':
            z0 = float(op.get('sill') or 0.9)
            z1 = float(op.get('head') or 2.4)
        elif typ in ('sliding', 'slidedoor'):
            typ, z0, z1 = 'sliding', 0.0, float(op.get('head') or 2.4)
        elif typ in ('opening', 'none'):
            typ, z0, z1 = 'opening', 0.0, H
        else:
            z0, z1 = 0.0, 2.1
        a0 = min(p1[0], p2[0]) if ori == 'h' else min(p1[1], p2[1])
        b0 = max(p1[0], p2[0]) if ori == 'h' else max(p1[1], p2[1])
        # 先按「同一根轴线 + 跨度对得上」找，避免洞被贴到别的墙上
        line = (p1[1] + p2[1]) / 2 if ori == 'h' else (p1[0] + p2[0]) / 2
        near = [w for w in wrects if w['ori'] == ori and abs(w['line'] - line) <= max(w['t'], 240) + 90]
        cand = [w for w in near if w['a'] - 90 <= a0 and w['b'] + 90 >= b0]
        if not cand:
            warn.append('洞口 %.0f~%.0f 没找到对应墙，已跳过（%s）' % (a0, b0, typ))
            continue
        w = min(cand, key=lambda w: (abs((w['a'] + w['b']) / 2 - (a0 + b0) / 2)))
        a1, b1 = max(a0, w['a']), min(b0, w['b'])
        if b1 - a1 < 60:
            warn.append('洞口 %.0f~%.0f 与墙段重叠太短，已跳过' % (a0, b0))
            continue
        if ori == 'h':
            h = {'x0': a1, 'x1': b1, 'y0': w['y0'] - 20, 'y1': w['y1'] + 20}
        else:
            h = {'x0': w['x0'] - 20, 'x1': w['x1'] + 20, 'y0': a1, 'y1': b1}
        h.update({'z0': round(z0, 2), 'z1': round(z1, 2), 'type': typ})
        holes.append(h)

    # ---- 家具：型号从模型库取，位置落在房间内
    furn = []
    for f in plan.get('furniture') or []:
        t = str(f.get('type') or '').strip()
        t = norm_type(t)
        it = cat.get(t)
        if not it:
            warn.append('家具类型 %r 不在模型库，按 unknown 处理' % t)
            it = cat['unknown']
            t = 'unknown'
        cx, cy = px2mm(*f['at']) if f.get('at') else (0, 0)
        w = float(f.get('w') or it['w'])
        d = float(f.get('d') or it['d'])
        rot = float(f.get('rot') or 0) % 360
        # 贴墙件沿墙放：尺寸以模型库标准件为准（识别的框常被线宽撑大）
        rk = None
        for r in rooms:
            if pip(cx, cy, r['poly']):
                rk = r
                break
        if rk is None:
            warn.append('家具 %s 落点不在任何房间内（%.0f,%.0f），已丢弃' % (it['name'], cx, cy))
            continue
        # 夹进房间：沿房间 bbox 收边
        x0, y0, x1, y1 = bbox(rk['poly'])
        hw, hd = (d / 2, w / 2) if rot in (90, 270) else (w / 2, d / 2)
        cx = min(max(cx, x0 + hw + 20), x1 - hw - 20)
        cy = min(max(cy, y0 + hd + 20), y1 - hd - 20)
        furn.append({
            'type': t, 'name': it['name'], 'room': rk['name'],
            'x': round(cx), 'y': round(cy), 'w': round(w), 'h': round(d),
            'rot': rot, 'height': it.get('h'), 'model3d': it.get('model3d'),
            'kind': VIEWER_KIND.get(t, 'ward'),
            'source': 'detected' if f.get('at') else 'manual',
        })

    # ---- 归一化到原点（bbox 左上角 = 0,0），housespec 契约要求
    allx = [w['x0'] for w in wrects] + [h['x0'] for h in holes] + [p[0] for r in rooms for p in r['poly']]
    ally = [w['y0'] for w in wrects] + [h['y0'] for h in holes] + [p[1] for r in rooms for p in r['poly']]
    ox, oy = min(allx), min(ally)
    for w in wrects:
        if w['ori'] == 'h':
            w['a'] -= ox; w['b'] -= ox
        else:
            w['a'] -= oy; w['b'] -= oy
        w['x0'] -= ox; w['x1'] -= ox; w['y0'] -= oy; w['y1'] -= oy
    for h in holes:
        h['x0'] -= ox; h['x1'] -= ox; h['y0'] -= oy; h['y1'] -= oy
    for r in rooms:
        r['poly'] = [[p[0] - ox, p[1] - oy] for p in r['poly']]
        r['bbox'] = [round(v, 1) for v in bbox(r['poly'])]
    for f in furn:
        f['x'] -= ox; f['y'] -= oy
    W = max(w['x1'] for w in wrects)
    D = max(w['y1'] for w in wrects)

    # ---- 产物 1：housespec/1
    spec = {
        'schema': 'housespec/1',
        'route': 'vision',
        'units': 'mm',
        'height': int(H * 1000),
        'bbox': {'x0': 0, 'y0': 0, 'x1': round(W), 'y1': round(D)},
        'walls': [],
        'rooms': [],
        'openings': [],
        'furniture': [],
        'warnings': warn,
        'meta': {'title': plan.get('title', ''), 'source': os.path.basename(a.plan)},
    }
    for w in wrects:
        if w['ori'] == 'h':
            spec['walls'].append({'a': [round(w['x0']), round(w['line'] - oy)],
                                  'b': [round(w['x1']), round(w['line'] - oy)],
                                  't': int(w['t']), 'kind': w['kind']})
        else:
            spec['walls'].append({'a': [round(w['line'] - ox), round(w['y0'])],
                                  'b': [round(w['line'] - ox), round(w['y1'])],
                                  't': int(w['t']), 'kind': w['kind']})
    for r in rooms:
        x0, y0, x1, y1 = r['bbox']
        spec['rooms'].append({'name': r['name'], 'x0': round(x0), 'x1': round(x1),
                              'y0': round(y0), 'y1': round(y1),
                              'area': r['area'], 'poly': [[round(p[0]), round(p[1])] for p in r['poly']]})
    for h in holes:
        spec['openings'].append({'type': h['type'],
                                 'x0': round(h['x0']), 'x1': round(h['x1']),
                                 'y0': round(h['y0']), 'y1': round(h['y1']),
                                 'sill': h['z0'], 'head': h['z1']})
    spec['furniture'] = furn
    spec['area'] = round(sum(r['area'] for r in rooms), 2)
    json.dump(spec, open(os.path.join(a.out, '户型结构.json'), 'w', encoding='utf-8'),
              ensure_ascii=False, indent=1)

    # ---- 产物 2：酷家乐同构（3droom 后台可直接导入）
    kj = {'c': 'floorplan-recognizer/vision',
          'd': {
              'roomInfoList': [{
                  'elementId': 'r%d' % (i + 1),
                  'customName': r['name'],
                  'roomTypeName': r['name'],
                  'area': round(r['area'], 2),
                  'profile': {'contour': {'curves': [{'pts': [{'x': round(p[0], 1), 'y': round(p[1], 1)}
                                                              for p in r['poly']]}]}},
              } for i, r in enumerate(rooms)],
              'elementMeshInfoList': [{
                  'type': 'wall',
                  'meshes': [{'boundingBox': {
                      'min': {'x': round(w['x0'], 1), 'y': round(w['y0'], 1), 'z': 0},
                      'max': {'x': round(w['x1'], 1), 'y': round(w['y1'], 1), 'z': int(H * 1000)}}}],
              } for w in wrects],
              'holeInfoList': [{
                  'elementId': 'h%d' % (i + 1),
                  'curve3d': {'curves': [{
                      'p0': {'x': round(h['x0'], 1), 'y': round(h['y0'], 1), 'z': int(h['z0'] * 1000)},
                      'p1': {'x': round(h['x1'], 1), 'y': round(h['y1'], 1), 'z': int(h['z1'] * 1000)}}]},
              } for i, h in enumerate(holes)],
          },
          # 家具：我们的系统读这一层（酷家乐原始导出里没有，读到就用，读不到按房型规则摆）
          'furniture': [{'kind': f['kind'], 'type': f['type'], 'name': f['name'], 'room': f['room'],
                         'x': f['x'], 'y': f['y'], 'w': f['w'], 'h': f['h'], 'rot': f['rot'],
                         'model3d': f['model3d']} for f in furn],
          'meta': {'title': plan.get('title', ''),
                   'size': {'w': round(W), 'h': round(D)},
                   'rooms': len(rooms), 'walls': len(wrects), 'holes': len(holes),
                   'furniture': len(furn)}}
    kjname = (plan.get('title') or '户型') + '.kj.json'
    kjname = kjname.replace('/', '-').replace(' ', '')
    json.dump(kj, open(os.path.join(a.out, kjname), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    # ---- 产物 3：核对图（中文字用系统字体，不依赖 cv2 的 ASCII 字库）
    sc = 0.055 if max(W, D) > 12000 else 0.078
    CW, CH = int(W * sc) + 40, int(D * sc) + 40
    img = Image.new('RGB', (CW, CH), (255, 255, 255))
    dr = ImageDraw.Draw(img)
    T = lambda x, y: (x * sc + 20, y * sc + 20)

    def rect(bb, fill=None, outline=None, wpx=1):
        dr.rectangle([T(bb[0], bb[1]), T(bb[2], bb[3])], fill=fill, outline=outline, width=wpx)

    for r in rooms:
        dr.polygon([T(*p) for p in r['poly']], fill=(247, 244, 238), outline=(206, 198, 186))
    for w in wrects:
        rect([w['x0'], w['y0'], w['x1'], w['y1']], fill=(44, 42, 32))
    for h in holes:
        col = {'door': (196, 96, 74), 'sliding': (198, 160, 92), 'window': (110, 142, 168),
               'opening': (222, 222, 222)}.get(h['type'], (150, 150, 150))
        rect([h['x0'], h['y0'], h['x1'], h['y1']], fill=col)
    for f in furn:
        hw, hd = (f['h'] / 2, f['w'] / 2) if f['rot'] in (90, 270) else (f['w'] / 2, f['h'] / 2)
        rect([f['x'] - hw, f['y'] - hd, f['x'] + hw, f['y'] + hd], outline=(150, 132, 96), wpx=1)
    font = load_cjk_font(13)
    font_s = load_cjk_font(11)
    def widest(r):
        x0, y0, x1, y1 = r['bbox']
        best, bp = -1, ((x0 + x1) / 2, (y0 + y1) / 2)
        for i in range(1, 12):
            for j in range(1, 12):
                x = x0 + (x1 - x0) * i / 12.0
                y = y0 + (y1 - y0) * j / 12.0
                if not pip(x, y, r['poly']):
                    continue
                d = min(x - x0, x1 - x, y - y0, y1 - y)
                if d > best:
                    best, bp = d, (x, y)
        return bp

    for r in rooms:
        if r['area'] < 1.0:
            continue
        px_, py_ = widest(r)
        tx, ty = T(px_, py_)
        if font:
            dr.text((tx, ty - 4), r['name'], font=font, fill=(40, 40, 40), anchor='mm')
            dr.text((tx, ty + 9), '%.1f㎡' % r['area'], font=font_s, fill=(140, 134, 124), anchor='mm')
    img.save(os.path.join(a.out, '核对图.png'))

    # ---- 汇报
    tot = spec['area']
    outer = W * D / 1e6
    print('识别完成：%d 房间 / %d 段墙 / %d 个门窗 / %d 件家具' % (len(rooms), len(wrects), len(holes), len(furn)))
    print('外轮廓 %.2f × %.2f m = %.1f㎡   房间净面积合计 %.1f㎡   得房率 %.0f%%' % (W / 1000, D / 1000, outer, tot, tot / outer * 100))
    for r in rooms:
        print('   %-10s %6.1f㎡   %s' % (r['name'], r['area'], ' / '.join('%s %.0f' % (
            ('W' if j % 2 == 0 else 'D'), (r['bbox'][2] - r['bbox'][0]) if j % 2 == 0 else (r['bbox'][3] - r['bbox'][1]))
            for j in range(2))))
    if warn:
        print('\n需要注意 %d 条：' % len(warn))
        for w in warn[:12]:
            print('  · ' + w)
    print('\n产物：%s' % a.out)
    print('  户型结构.json（通用契约） / %s（3droom 可直接导入） / 核对图.png' % kjname)


if __name__ == '__main__':
    main()
