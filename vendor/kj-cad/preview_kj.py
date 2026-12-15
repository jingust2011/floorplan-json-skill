#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kj 预览图 —— 把 .kj.json 画成 2D 平面核对图（Pillow，无大模型、无网络）。

为什么需要它：`.kj.json` 是一堆 JSON，人是看不出对错的。导入 3droom 之前先看一眼平面：
墙、门窗洞、家具、房间名是否落在图纸该在的位置。

图例：
  浅色面  房间面域（名称 + 标注面积）
  深灰    墙 mesh
  橙色    门洞（z 0~2100）
  青色    窗洞（z 900~2400）
  紫色    furniture
  红色虚边/红圈  未覆盖的房间边、没有嵌在任何墙带里的洞 → 导入前必须处理

用法：
  python3 scripts/preview_kj.py 户型.kj.json 预览.png
  python3 scripts/preview_kj.py 户型.kj.json 预览.png --title "170平现代四房"
"""
import json
import math
import os
import sys

from PIL import Image, ImageDraw, ImageFont

# 中文字体候选（macOS / Linux 常见路径），找不到就退回英文标签，绝不画豆腐块
FONT_CANDIDATES = [
    '/System/Library/Fonts/Hiragino Sans GB.ttc',
    '/System/Library/Fonts/PingFang.ttc',
    '/System/Library/Fonts/STHeiti Light.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
]


def _font(size):
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size, index=0)
            except Exception:
                continue
    return ImageFont.load_default()


def load_kj(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def rooms_of(kj):
    out = []
    for r in (kj.get('d', {}).get('roomInfoList') or []):
        curves = ((r.get('profile') or {}).get('contour') or {}).get('curves') or [{}]
        pts = [[p['x'], p['y']] for p in (curves[0].get('pts') or [])]
        if len(pts) >= 3:
            out.append({'name': r.get('customName') or '?', 'area': r.get('area'), 'pts': pts})
    return out


def walls_of(kj):
    out = []
    for w in (kj.get('d', {}).get('elementMeshInfoList') or []):
        for m in (w.get('meshes') or []):
            bb = m.get('boundingBox') or {}
            mn, mx = bb.get('min') or {}, bb.get('max') or {}
            x0, y0 = mn.get('x', 0), mn.get('y', 0)
            x1, y1 = mx.get('x', 0), mx.get('y', 0)
            if x1 > x0 and y1 > y0:
                out.append([x0, y0, x1, y1])
    return out


def holes_of(kj):
    out = []
    for i, h in enumerate(kj.get('d', {}).get('holeInfoList') or []):
        cs = ((h.get('curve3d') or {}).get('curves') or [])
        if not cs:
            continue
        p0, p1 = cs[0].get('p0') or {}, cs[0].get('p1') or {}
        z0, z1 = p0.get('z', 0), p1.get('z', 0)
        diag = bool(h.get('diag'))
        item = {'i': i, 'diag': diag, 'z0': z0, 'z1': z1,
                'p0': [p0.get('x', 0), p0.get('y', 0)],
                'p1': [p1.get('x', 0), p1.get('y', 0)]}
        item['kind'] = 'door' if z1 <= 2300 and z0 <= 100 else 'window'
        out.append(item)
    return out


def _pt_rect_dist(x, y, r):
    dx = max(r[0] - x, 0, x - r[2])
    dy = max(r[1] - y, 0, y - r[3])
    return math.hypot(dx, dy)


def _rects_overlap(a, b):
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _rect_rect_dist(a, b):
    dx = max(b[0] - a[2], 0, a[0] - b[2])
    dy = max(b[1] - a[3], 0, a[1] - b[3])
    return math.hypot(dx, dy)


def _ortho_hole_fits(box, walls, tol=150):
    """正交洞必须紧贴墙带。

    注意：cad_to_kj 输出的墙 mesh 在洞口处是**断开**的（洞口两侧各一段墙），
    所以不能要求洞口与墙"重叠"，只能要求洞口矩形到墙矩形的距离足够小。
    行的窗面被吸附到墙内边会带来 60~120mm 的法向偏差（仍在 tol 内）；
    真正悬空/偏出墙面的窗（偏移 200~400mm）会被 tol 抓住。"""
    for w in walls:
        if _rect_rect_dist(box, w) <= tol:
            return True
    return False


def _seg_fits_wall(a, b, walls, tol=200):
    """斜洞：线段到最近墙矩形的距离。斜墙窗本来就骑在斜墙上，只能按距离算。"""
    best = 1e9
    for k in range(21):
        x = a[0] + (b[0] - a[0]) * k / 20
        y = a[1] + (b[1] - a[1]) * k / 20
        for w in walls:
            d = _pt_rect_dist(x, y, w)
            if d < best:
                best = d
                if best <= tol:
                    return True, best
    return False, best


def _pt_poly_dist(x, y, pts):
    """点到多边形边界的最短距离（mm）。用来衡量家具伸出房间有多远。"""
    best = 1e9
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        L2 = dx * dx + dy * dy
        if L2 < 1e-9:
            d = math.hypot(x - x1, y - y1)
        else:
            t = max(0, min(1, ((x - x1) * dx + (y - y1) * dy) / L2))
            d = math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))
        if d < best:
            best = d
    return best


def _point_in_poly(x, y, pts):
    ins = False
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi:
            ins = not ins
        j = i
    return ins


def diagnostics(kj, rooms=None, walls=None, holes=None):
    """可复现的一致性指标：房间边被墙覆盖的比例、门窗洞是否真的嵌在墙带里、家具是否落在房间里。"""
    rooms = rooms if rooms is not None else rooms_of(kj)
    walls = walls if walls is not None else walls_of(kj)
    holes = holes if holes is not None else holes_of(kj)

    uncovered = []
    covered_len = total_len = 0.0
    for r in rooms:
        pts = r['pts']
        for i in range(len(pts)):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            seg = math.hypot(b[0] - a[0], b[1] - a[1])
            if seg < 1 or seg > 30000:
                continue
            total_len += seg
            n = max(2, int(seg / 150))
            hit = 0
            for k in range(n + 1):
                x = a[0] + (b[0] - a[0]) * k / n
                y = a[1] + (b[1] - a[1]) * k / n
                if any(_pt_rect_dist(x, y, w) <= 60 for w in walls):
                    hit += 1
            frac = hit / (n + 1)
            covered_len += seg * frac
            if frac < 0.5 and seg > 300:
                uncovered.append({'room': r['name'], 'a': a, 'b': b, 'frac': frac, 'len': seg})

    floating = []
    for h in holes:
        if h['diag']:
            ok, d = _seg_fits_wall(h['p0'], h['p1'], walls)
            if not ok:
                floating.append({'hole': h['i'], 'kind': h['kind'], 'dist': round(d)})
        else:
            box = [min(h['p0'][0], h['p1'][0]), min(h['p0'][1], h['p1'][1]),
                   max(h['p0'][0], h['p1'][0]), max(h['p0'][1], h['p1'][1])]
            if not _ortho_hole_fits(box, walls):
                floating.append({'hole': h['i'], 'kind': h['kind'], 'dist': None})

    furn_out, furn_mismatch, furn_overflow = [], [], []
    for i, f in enumerate(kj.get('furniture') or []):
        try:
            cx, cy = float(f['x']), float(f['y'])
            ww, hh = float(f.get('w') or 0), float(f.get('h') or 0)
        except Exception:
            continue
        room = None
        room_pts = None
        for r in rooms:
            if _point_in_poly(cx, cy, r['pts']):
                room, room_pts = r['name'], r['pts']
                break
        if room is None:
            furn_out.append({'i': i, 'kind': f.get('kind'), 'room': f.get('room'), 'x': cx, 'y': cy})
            continue
        if f.get('room') != room:
            furn_mismatch.append({'i': i, 'kind': f.get('kind'), 'said': f.get('room'), 'actual': room})
        # 尺寸/位置是否撑出房间：只看中心点会漏掉「三米长的书桌横穿墙」，
        # 所以沿 bbox 采样，再看伸出房间最远多少毫米（靠墙衣柜超出墙线几十毫米不算错）
        if ww > 0 and hh > 0 and room_pts:
            out_n = tot = 0
            max_out = 0.0
            for a in range(7):
                for b in range(7):
                    x = cx - ww / 2 + ww * a / 6
                    y = cy - hh / 2 + hh * b / 6
                    tot += 1
                    if not _point_in_poly(x, y, room_pts):
                        out_n += 1
                        max_out = max(max_out, _pt_poly_dist(x, y, room_pts))
            ratio = out_n / tot if tot else 0
            if max_out > 250:
                furn_overflow.append({'i': i, 'kind': f.get('kind'), 'room': room,
                                      'ratio': round(ratio, 2), 'out': round(max_out),
                                      'w': round(ww), 'h': round(hh)})

    return {
        'rooms': len(rooms), 'walls': len(walls), 'holes': len(holes),
        'furniture': len(kj.get('furniture') or []),
        'edgeCoverage': (covered_len / total_len) if total_len else 0.0,
        'uncoveredEdges': uncovered,
        'floatingHoles': floating,
        'furnitureOutside': furn_out,
        'furnitureRoomMismatch': furn_mismatch,
        'furnitureOverflow': furn_overflow,
    }


def render(kj, out_png, title=None, width=1800, max_height=1800):
    rooms, walls, holes = rooms_of(kj), walls_of(kj), holes_of(kj)
    furn = kj.get('furniture') or []
    diag = diagnostics(kj, rooms, walls, holes)

    xs, ys = [], []
    for r in rooms:
        xs += [p[0] for p in r['pts']]
        ys += [p[1] for p in r['pts']]
    for w in walls:
        xs += [w[0], w[2]]
        ys += [w[1], w[3]]
    for h in holes:
        xs += [h['p0'][0], h['p1'][0]]
        ys += [h['p0'][1], h['p1'][1]]
    for f in furn:
        xs += [f['x'] - f['w'] / 2, f['x'] + f['w'] / 2]
        ys += [f['y'] - f['h'] / 2, f['y'] + f['h'] / 2]
    if not xs:
        raise SystemExit('kj 里没有任何几何，无法出预览图')

    pad = 60
    bx0, bx1, by0, by1 = min(xs), max(xs), min(ys), max(ys)
    bw, bh = max(bx1 - bx0, 1), max(by1 - by0, 1)
    s = (width - 2 * pad) / bw
    if bh * s + 2 * pad > max_height:
        s = (max_height - 2 * pad) / bh
    W = int(bw * s + 2 * pad)
    H = int(bh * s + 2 * pad) + 44

    img = Image.new('RGB', (W, H), (246, 245, 242))
    dr = ImageDraw.Draw(img, 'RGBA')

    def T(x, y):
        return (pad + (x - bx0) * s, pad + (y - by0) * s + 30)

    def poly(pts, fill=None, outline=None, w=1):
        p = [T(*q) for q in pts]
        if fill:
            dr.polygon(p, fill=fill)
        if outline:
            dr.line(p + [p[0]], fill=outline, width=w)

    # 房间面域
    fills = [(255, 255, 255, 255), (238, 243, 247, 255)]
    for i, r in enumerate(rooms):
        poly(r['pts'], fill=fills[i % 2], outline=(190, 195, 200, 255), w=1)

    # 墙
    for w in walls:
        a, b = T(w[0], w[1]), T(w[2], w[3])
        dr.rectangle([min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])], fill=(84, 90, 100, 255))

    # 门窗洞
    for h in holes:
        col = (226, 132, 46, 255) if h['kind'] == 'door' else (0, 158, 194, 255)
        if h['diag']:
            a, b = T(*h['p0']), T(*h['p1'])
            dr.line([a, b], fill=col, width=max(3, int(160 * s)))
        else:
            a, b = T(*h['p0']), T(*h['p1'])
            x0, y0, x1, y1 = min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])
            dr.rectangle([x0, y0, x1, y1], fill=col)

    # 家具（中心落在房间外的、或尺寸明显撑出房间的描红：这些件导入后会穿墙）
    bad_furn = {o['i'] for o in diag['furnitureOutside']} | {o['i'] for o in diag['furnitureOverflow']}
    for i, f in enumerate(furn):
        cx, cy = f['x'], f['y']
        ww, hh = f.get('w', 0), f.get('h', 0)
        ang = math.radians(-f.get('rot', 0) or 0)
        ca, sa = math.cos(ang), math.sin(ang)
        corners = []
        for dx, dy in ((-ww / 2, -hh / 2), (ww / 2, -hh / 2), (ww / 2, hh / 2), (-ww / 2, hh / 2)):
            corners.append([cx + dx * ca - dy * sa, cy + dx * sa + dy * ca])
        if i in bad_furn:
            poly(corners, fill=(236, 120, 120, 90), outline=(200, 40, 40, 255), w=2)
        else:
            poly(corners, fill=(203, 178, 212, 130), outline=(150, 110, 170, 255), w=1)

    # 未覆盖的房间边（红虚线）
    for u in diag['uncoveredEdges'][:40]:
        a, b = T(*u['a']), T(*u['b'])
        dr.line([a, b], fill=(220, 60, 60, 220), width=2)

    # 不在墙带上的洞（红圈）
    for fh in diag['floatingHoles'][:40]:
        h = holes[fh['hole']]
        cx, cy = T((h['p0'][0] + h['p1'][0]) / 2, (h['p0'][1] + h['p1'][1]) / 2)
        r = 26
        dr.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(220, 60, 60, 255), width=3)

    # 房间名 + 面积
    fnt_room = _font(13)
    for r in rooms:
        cx = sum(p[0] for p in r['pts']) / len(r['pts'])
        cy = sum(p[1] for p in r['pts']) / len(r['pts'])
        txt = r['name']
        area = r.get('area')
        if isinstance(area, (int, float)) and area:
            txt += '  %.2f㎡' % area
        px, py = T(cx, cy)
        tw = dr.textlength(txt, font=fnt_room)
        dr.rectangle([px - tw / 2 - 5, py - 10, px + tw / 2 + 5, py + 9], fill=(255, 255, 255, 205))
        dr.text((px - tw / 2, py - 8), txt, font=fnt_room, fill=(40, 44, 50, 255))

    # 标题栏与图例
    head = title or (kj.get('meta') or {}).get('title') or '户型'
    fnt_h, fnt_meta = _font(20), _font(12)
    dr.text((pad, 8), head, font=fnt_h, fill=(30, 33, 38, 255))
    meta = '房间 %d · 墙 %d · 门窗洞 %d · 家具 %d · 边墙体覆盖 %.0f%% · 洞未贴墙 %d · 家具越界 %d' % (
        diag['rooms'], diag['walls'], diag['holes'], diag['furniture'],
        diag['edgeCoverage'] * 100, len(diag['floatingHoles']),
        len(diag['furnitureOutside']) + len(diag['furnitureOverflow']))
    dr.text((pad + dr.textlength(head, font=fnt_h) + 14, 14), meta, font=fnt_meta, fill=(110, 116, 124, 255))

    leg = [((226, 132, 46), '门'), ((0, 158, 194), '窗'), ((203, 178, 212), '家具'), ((84, 90, 100), '墙')]
    lx = W - pad - 170
    for i, (c, name) in enumerate(leg):
        yy = 10 + i * 16
        dr.rectangle([lx, yy, lx + 12, yy + 9], fill=c + (255,))
        dr.text((lx + 17, yy - 2), name, font=fnt_meta, fill=(90, 96, 104, 255))

    img.save(out_png)
    return {'out': out_png, 'size': [W, H], **diag}


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if len(args) < 2:
        print('用法: python3 preview_kj.py 户型.kj.json 预览.png [--title 名称]')
        sys.exit(2)
    title = None
    if '--title' in sys.argv:
        title = sys.argv[sys.argv.index('--title') + 1]
    info = render(load_kj(args[0]), args[1], title=title)
    print('预览: %s (%dx%d)' % (info['out'], info['size'][0], info['size'][1]))
    print('房间边墙体覆盖 %.1f%% / 未覆盖边 %d / 洞未贴墙 %d' % (
        info['edgeCoverage'] * 100, len(info['uncoveredEdges']), len(info['floatingHoles'])))


if __name__ == '__main__':
    main()
