#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
white_to_kj.py —— 将米制户型识别中间结果转换为 3D Room 可导入的结构 JSON。

输入：
  --white data/white.json   房间内边界、门窗、玻璃、门、家具、标签（米，+X 东，+Z 南）
  --cad   debug/cad_1F.json 可选；A-WALL 填充用于还原真实墙厚/小墙垛。没有时仅能依赖房间边补墙。

输出符合 3droom console.html 的 KJ 契约：
  d.roomInfoList / d.elementMeshInfoList / d.holeInfoList / furniture / meta
单位：毫米；坐标方向与 white.json 相同（y=z，向下为正），不做 Y 翻转。

示例：
  python3 white_to_kj.py \
    --white data/white.json --cad debug/cad_1F.json \
    --title "140平奶油风" --out "140平奶油风.3droom.json"
"""
import argparse
import json
import math
import os
import re
import sys

from shapely.geometry import Polygon, LineString, Point, box
from shapely.ops import unary_union

VALID_KINDS = {
    'bed', 'night', 'ward', 'sofa', 'table', 'tvcab', 'rug', 'chair', 'dining',
    'counter', 'fridge', 'toilet', 'vanity', 'shower', 'tub', 'washer', 'plant',
    'desk', 'shelf', 'shoe'
}
KIND_MAP = {
    'bed': 'bed',
    'night': 'night',
    'ward': 'ward',
    'tall': 'ward',
    'cabinet': 'ward',
    'shoe': 'shoe',
    'sofa': 'sofa',
    'table': 'table',
    'dining': 'dining',
    'chair': 'chair',
    'rug': 'rug',
    'low': 'tvcab',
    'tv': 'tvcab',
    'tvcab': 'tvcab',
    'counter': 'counter',
    'fridge': 'fridge',
    'toilet': 'toilet',
    'vanity': 'vanity',
    'shower': 'shower',
    'tub': 'tub',
    'washer': 'washer',
    'plant': 'plant',
    'desk': 'desk',
    'shelf': 'shelf',
}


def load_json(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def parse_area(text):
    if isinstance(text, (int, float)):
        return float(text)
    if not text:
        return 0.0
    m = re.search(r'(-?\d+(?:\.\d+)?)', str(text).replace(',', ''))
    return float(m.group(1)) if m else 0.0


def ring_polygons(loops):
    """white.json 的 inner/walls 都是坐标环；当前通常一个外轮廓对应一个 Polygon。"""
    polys = []
    for ring in loops or []:
        if len(ring) >= 3:
            try:
                p = Polygon(ring).buffer(0)
                if not p.is_empty and p.area > 0:
                    polys.append(p)
            except Exception:
                pass
    return polys


def split_rooms(inner_loops, doors, glass, min_area=1.0):
    """在门洞/落地玻璃处加细分割带，把门洞连通的室内自由空间切成房间。

    分割带只取 16mm 宽并沿洞口方向外伸 360mm，确保越过墙厚与内墙皮；不使用大半径 buffer，
    避免把门洞两侧的小墙垛、门垛或飘窗转角柱吃掉。
    """
    polys = ring_polygons(inner_loops)
    if not polys:
        return []
    geom = unary_union(polys).buffer(0)

    cutters = []

    def add_cut(a, b, extend=0.045, width=0.0035):
        # extend 只能覆盖门/玻璃端点的毫米级误差；不能沿洞口方向长距离外伸，
        # 否则会穿过垂直墙，在另一侧房间面域里切出本不存在的辅助缝。
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length < 1e-6:
            return
        ux, uy = dx / length, dy / length
        line = LineString([
            (a[0] - ux * extend, a[1] - uy * extend),
            (b[0] + ux * extend, b[1] + uy * extend),
        ])
        cutters.append(line.buffer(width, cap_style=2))

    for d in doors or []:
        h, j = d.get('hinge'), d.get('jamb')
        if h and j:
            add_cut(h, j)
    for g in glass or []:
        if len(g) >= 4:
            add_cut((g[0], g[1]), (g[2], g[3]), extend=0.035, width=0.003)

    if cutters:
        try:
            geom = geom.difference(unary_union(cutters)).buffer(0)
        except Exception:
            # 极端自交时退回不切分，至少保证结构 JSON 可生成。
            pass

    geoms = [geom] if geom.geom_type == 'Polygon' else list(getattr(geom, 'geoms', []))
    rooms = []
    for g in geoms:
        if g.is_empty or g.area < min_area:
            continue
        if g.geom_type == 'MultiPolygon':
            rooms.extend([x for x in g.geoms if x.area >= min_area])
        else:
            rooms.append(g)
    return rooms


def assign_labels(room_geoms, labels):
    """先按标签点落房间，未命中的标签按全局最近质心配对（兼容 PDF 文字基线/手工点偏移）。"""
    labels = labels or []
    result = [None] * len(room_geoms)
    used_labels = set()

    # 1) point-in-polygon
    for li, lab in enumerate(labels):
        p = lab.get('p')
        if not p:
            continue
        pt = Point(p[0], p[1])
        hits = [ri for ri, g in enumerate(room_geoms) if g.covers(pt)]
        if hits:
            # 多个重叠环时取面积最小、最具体的房间。
            ri = min(hits, key=lambda i: room_geoms[i].area)
            if result[ri] is None and li not in used_labels:
                result[ri] = li
                used_labels.add(li)

    # 2) greedy nearest for leftovers
    pairs = []
    for ri, g in enumerate(room_geoms):
        if result[ri] is not None:
            continue
        c = g.centroid
        for li, lab in enumerate(labels):
            if li in used_labels or not lab.get('p'):
                continue
            dist = math.hypot(c.x - lab['p'][0], c.y - lab['p'][1])
            # 标签点在多边形外时用几何距离兜底。
            if not g.covers(Point(lab['p'][0], lab['p'][1])):
                dist = max(dist, g.distance(Point(lab['p'][0], lab['p'][1])))
            pairs.append((dist, ri, li))
    for _d, ri, li in sorted(pairs):
        if result[ri] is None and li not in used_labels:
            result[ri] = li
            used_labels.add(li)

    # 3) unnamed rooms
    used_names = set()
    out = []
    for ri, g in enumerate(room_geoms):
        li = result[ri]
        lab = labels[li] if li is not None else {}
        name = str(lab.get('n') or f'空间{ri + 1}').strip() or f'空间{ri + 1}'
        base = name[:12]
        name = base
        k = 2
        while name in used_names:
            name = f'{base}{k}'
            k += 1
        used_names.add(name)
        label_area = parse_area(lab.get('e') or lab.get('area'))
        out.append({
            'name': name,
            'labelArea': round(label_area, 2),
            'labelPoint': lab.get('p'),
            'geom': g,
        })
    return out


def _remove_closing_point(coords):
    coords = list(coords)
    if len(coords) > 1 and math.hypot(coords[0][0] - coords[-1][0], coords[0][1] - coords[-1][1]) < 1e-6:
        coords = coords[:-1]
    return coords


def _remove_collinear_points(coords, eps=1e-5):
    pts = [list(p) for p in coords]
    changed = True
    while changed and len(pts) > 3:
        changed = False
        n = len(pts)
        for i in range(n):
            a, b, c = pts[(i - 1) % n], pts[i], pts[(i + 1) % n]
            abx, aby = b[0] - a[0], b[1] - a[1]
            bcx, bcy = c[0] - b[0], c[1] - b[1]
            cross = abx * bcy - aby * bcx
            dot = abx * bcx + aby * bcy
            if abs(cross) <= eps and dot >= -1e-7:
                del pts[i]
                changed = True
                break
    return pts


def snap_orthogonal_ring(coords, max_minor=0.03):
    """把毫米级抖动的横/竖房间边吸附成严格正交。

    CAD/PDF 房间面域经过切分后，长墙边可能带 4~6mm 的斜向误差；3D Room 会把
    dx、dy 同时大于 2mm 的边当成斜墙并套 200mm 旋转盒，最终在门洞附近生成黑块。
    只吸附“短方向偏差 <=30mm 且占边长 <=8%”的边，真正的斜墙/异形转角保持原样。
    """
    pts = [list(p) for p in _remove_closing_point(coords)]
    if len(pts) < 3:
        return pts

    sums = [{'x': [], 'y': []} for _ in pts]
    n = len(pts)
    for i, a in enumerate(pts):
        j = (i + 1) % n
        b = pts[j]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length < 0.15:
            continue
        if abs(dy) <= max_minor and abs(dy) <= 0.08 * length:
            cy = (a[1] + b[1]) / 2.0
            sums[i]['y'].append(cy)
            sums[j]['y'].append(cy)
        elif abs(dx) <= max_minor and abs(dx) <= 0.08 * length:
            cx = (a[0] + b[0]) / 2.0
            sums[i]['x'].append(cx)
            sums[j]['x'].append(cx)

    for i, axes in enumerate(sums):
        if axes['x']:
            pts[i][0] = sum(axes['x']) / len(axes['x'])
        if axes['y']:
            pts[i][1] = sum(axes['y']) / len(axes['y'])

    pts = _remove_collinear_points(pts)
    if len(pts) < 3:
        return _remove_closing_point(coords)

    try:
        old_area = abs(Polygon(coords).area)
        new_poly = Polygon(pts).buffer(0)
        if new_poly.is_empty or new_poly.geom_type != 'Polygon':
            return _remove_closing_point(coords)
        new_area = abs(new_poly.area)
        if abs(new_area - old_area) > max(0.02, old_area * 0.02):
            return _remove_closing_point(coords)
    except Exception:
        return _remove_closing_point(coords)
    return pts


def simplify_ring(g, tolerance=0.012):
    g = g.buffer(0).simplify(tolerance, preserve_topology=True)
    if g.geom_type != 'Polygon':
        geoms = [x for x in getattr(g, 'geoms', []) if x.geom_type == 'Polygon' and x.area > 0.5]
        if not geoms:
            return []
        g = max(geoms, key=lambda x: x.area)
    coords = snap_orthogonal_ring(list(g.exterior.coords))
    return [[round(x * 1000, 1), round(y * 1000, 1)] for x, y in coords]


def wall_meshes(cad):
    """直接使用 A-WALL 填充多边形 bbox。

    PDF 中墙可能被三角剖分/重复填充，bbox 会重复但不会跨越门窗洞；前端按洞曲线切墙。
    不能使用切洞后的 white.walls 外轮廓 bbox——那会把整个窗洞/门洞重新包成大矩形。
    """
    if not cad:
        return []
    fills = (cad.get('fills') or {}).get('A-WALL') or []
    seen = set()
    meshes = []
    for poly in fills:
        if len(poly) < 3:
            continue
        try:
            g = Polygon(poly).buffer(0)
        except Exception:
            continue
        if g.is_empty or g.area < 0.003:
            continue
        minx, miny, maxx, maxy = g.bounds
        if maxx - minx < 0.03 or maxy - miny < 0.03:
            continue
        key = tuple(round(v * 1000) for v in (minx, miny, maxx, maxy))
        if key in seen:
            continue
        seen.add(key)
        meshes.append({
            'boundingBox': {
                'min': {'x': round(minx * 1000, 1), 'y': round(miny * 1000, 1), 'z': 0},
                'max': {'x': round(maxx * 1000, 1), 'y': round(maxy * 1000, 1), 'z': 2800},
            }
        })
    return meshes


def hole_bbox_mm(h):
    xs, ys, zs = [], [], []
    for c in ((h or {}).get('curve3d') or {}).get('curves') or []:
        for key in ('p0', 'p1'):
            p = c.get(key) or {}
            if p.get('x') is not None:
                xs.append(float(p['x']))
                ys.append(float(p['y']))
                zs.append(float(p.get('z') or 0))
    if len(xs) < 2:
        return None
    return min(xs), min(ys), max(xs), max(ys), (min(zs) if zs else 0.0), (max(zs) if zs else 2800.0)


def add_opening_carriers(wall_meshes, holes, coverage_threshold=0.72):
    """为缺少连续墙填充的门/窗/落地玻璃补“可切洞墙载体”。

    3D Room 的玻璃、窗台和过梁都依附墙盒生成；阳台推拉门这类大开口在 CAD 墙填充里
    只有两侧墙垛，若只给 holeInfoList，玻璃无法横跨整个洞口。这里按洞 bbox 补一段
    到顶墙盒，前端 cutWall 会立刻把门/窗/玻璃部分切掉，只留下窗台、过梁和玻璃。
    已有真实墙覆盖大部分洞长时不重复添加，避免 z-fighting 和重复墙段。
    """
    existing = []
    for m in wall_meshes:
        bb = m.get('boundingBox') or {}
        mn, mx = bb.get('min') or {}, bb.get('max') or {}
        if mn.get('x') is None:
            continue
        existing.append((
            float(mn['x']), float(mn['y']), float(mx['x']), float(mx['y'])
        ))

    carriers = []
    for h in holes:
        if int(h.get('diag') or 0):
            continue
        bb = hole_bbox_mm(h)
        if not bb:
            continue
        x0, y0, x1, y1, _z0, _z1 = bb
        w, dep = x1 - x0, y1 - y0
        if min(w, dep) < 50 or max(w, dep) < 220:
            continue

        horizontal = w >= dep
        ha0, ha1 = (x0, x1) if horizontal else (y0, y1)
        hc0, hc1 = (y0, y1) if horizontal else (x0, x1)
        hc = (hc0 + hc1) / 2.0
        ht = max(40.0, hc1 - hc0)

        covered = []
        for wx0, wy0, wx1, wy1 in existing:
            if horizontal:
                wa0, wa1, wc0, wc1 = wx0, wx1, wy0, wy1
            else:
                wa0, wa1, wc0, wc1 = wy0, wy1, wx0, wx1
            wc = (wc0 + wc1) / 2.0
            wt = max(40.0, wc1 - wc0)
            # 与前端 cutWall 的厚度容差对齐，并允许墙厚略有差异。
            if abs(wc - hc) > max(45.0, (wt + ht) / 2.0 + 25.0):
                continue
            a, b = max(ha0, wa0), min(ha1, wa1)
            if b - a > 20:
                covered.append((a, b))

        covered.sort()
        union_len = 0.0
        cur_a = cur_b = None
        for a, b in covered:
            if cur_a is None:
                cur_a, cur_b = a, b
            elif a <= cur_b + 20:
                cur_b = max(cur_b, b)
            else:
                union_len += max(0.0, cur_b - cur_a)
                cur_a, cur_b = a, b
        if cur_a is not None:
            union_len += max(0.0, cur_b - cur_a)

        if union_len >= (ha1 - ha0) * coverage_threshold:
            continue

        carriers.append({
            'role': 'opening-carrier',
            'forHole': h.get('elementId'),
            'holeKind': h.get('kind') or 'opening',
            'boundingBox': {
                'min': {'x': round(x0, 1), 'y': round(y0, 1), 'z': 0},
                'max': {'x': round(x1, 1), 'y': round(y1, 1), 'z': 2800},
            },
        })
    return wall_meshes + carriers, len(carriers)


def close_wall_junctions(meshes, end_gap_mm=200.0, side_gap_mm=180.0, overlap_mm=12.0):
    """闭合墙盒之间的毫米级端部施工缝。

    轻微斜墙/飘窗折线被轴对齐 bbox 简化后，转角和墙垛可能相差几厘米到十几厘米。
    门窗洞口通常远大于该阈值，因此只搭接小间距端部；真正的门洞、窗洞仍由 holeInfoList 切割。
    """
    rects = []
    for idx, m in enumerate(meshes):
        bb = m.get('boundingBox') or {}
        mn, mx = bb.get('min') or {}, bb.get('max') or {}
        try:
            x0, y0 = float(mn['x']), float(mn['y'])
            x1, y1 = float(mx['x']), float(mx['y'])
        except (KeyError, TypeError, ValueError):
            continue
        if x1 <= x0 or y1 <= y0:
            continue
        horiz = (x1 - x0) >= (y1 - y0)
        rects.append({
            'idx': idx, 'h': horiz,
            'a0': x0 if horiz else y0, 'a1': x1 if horiz else y1,
            'c0': y0 if horiz else x0, 'c1': y1 if horiz else x1,
        })

    def gap(a0, a1, b0, b1):
        if a1 < b0:
            return b0 - a1
        if b1 < a0:
            return a0 - b1
        return 0.0

    repaired = 0
    for _pass in range(2):
        for w in rects:
            for at_end in (0, 1):
                edge = w['a0'] if at_end == 0 else w['a1']
                target = None
                for q in rects:
                    if q['idx'] == w['idx']:
                        continue
                    q_c0 = q['c0'] if q['h'] == w['h'] else q['a0']
                    q_c1 = q['c1'] if q['h'] == w['h'] else q['a1']
                    if gap(w['c0'], w['c1'], q_c0, q_c1) > side_gap_mm:
                        continue
                    q_a0 = q['a0'] if q['h'] == w['h'] else q['c0']
                    q_a1 = q['a1'] if q['h'] == w['h'] else q['c1']
                    if at_end == 0:
                        if q_a1 >= edge - overlap_mm or edge - q_a1 > end_gap_mm:
                            continue
                        value = q_a1 - overlap_mm
                        target = value if target is None else min(target, value)
                    else:
                        if q_a0 <= edge + overlap_mm or q_a0 - edge > end_gap_mm:
                            continue
                        value = q_a0 + overlap_mm
                        target = value if target is None else max(target, value)
                if target is None or abs(target - edge) < 1.0:
                    continue
                if at_end == 0:
                    w['a0'] = target
                else:
                    w['a1'] = target
                repaired += 1

    for w in rects:
        bb = meshes[w['idx']].setdefault('boundingBox', {})
        mn, mx = bb.setdefault('min', {}), bb.setdefault('max', {})
        if w['h']:
            x0, y0, x1, y1 = w['a0'], w['c0'], w['a1'], w['c1']
        else:
            x0, y0, x1, y1 = w['c0'], w['a0'], w['c1'], w['a1']
        mn['x'], mn['y'] = round(x0, 1), round(y0, 1)
        mx['x'], mx['y'] = round(x1, 1), round(y1, 1)
        mn.setdefault('z', 0)
        mx.setdefault('z', 2800)
    return meshes, repaired


def add_hole(out, hid, a, b, z0, z1, thickness=0.16, diag=0, kind='opening'):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length < 0.06:
        return
    z0 = max(0.0, float(z0)) * 1000
    z1 = max(z0 + 100, float(z1) * 1000)

    is_diag = bool(diag) or (
        abs(dx) > 1e-6 and abs(dy) > 1e-6 and min(abs(dx), abs(dy)) > 0.08 * length
    )
    if is_diag:
        # 真斜窗/斜门保留真实轴向端点；系统 diag=1 时按线段方向绘制。
        p0 = {'x': round(a[0] * 1000, 1), 'y': round(a[1] * 1000, 1), 'z': round(z0, 1)}
        p1 = {'x': round(b[0] * 1000, 1), 'y': round(b[1] * 1000, 1), 'z': round(z1, 1)}
    else:
        ux, uy = dx / length, dy / length
        nx, ny = -uy, ux
        h = thickness * 1000 / 2
        # 取洞口轴向两端、法向两侧的对角点，使 KJ bbox 同时具有墙厚和洞长。
        p0 = {
            'x': round((a[0] + nx * h / 1000) * 1000, 1),
            'y': round((a[1] + ny * h / 1000) * 1000, 1),
            'z': round(z0, 1),
        }
        p1 = {
            'x': round((b[0] - nx * h / 1000) * 1000, 1),
            'y': round((b[1] - ny * h / 1000) * 1000, 1),
            'z': round(z1, 1),
        }
    out.append({
        'elementId': hid,
        'kind': kind,
        'diag': 1 if is_diag else 0,
        'curve3d': {'curves': [{'p0': p0, 'p1': p1}]},
    })


def build_holes(floor):
    holes = []
    i = 1
    for w in floor.get('windows') or []:
        a, b = w.get('a'), w.get('b')
        if not a or not b:
            continue
        t = float(w.get('t') or w.get('thickness') or 0.18)
        add_hole(
            holes, f'h-win-{i}', a, b,
            w.get('sill', 0.90), w.get('top', 2.30),
            thickness=max(0.10, min(0.36, t)), kind='window'
        )
        i += 1

    gi = 1
    for g in floor.get('glass') or []:
        # white.json glass: [x1,z1,x2,z2]；阳台推拉门/玻璃隔断按落地玻璃洞处理。
        if len(g) >= 4:
            add_hole(holes, f'h-glass-{gi}', (g[0], g[1]), (g[2], g[3]),
                     g[4] if len(g) > 4 else 0.0,
                     g[5] if len(g) > 5 else 2.40,
                     thickness=0.12, kind='glass')
            gi += 1

    di = 1
    for d in floor.get('doors') or []:
        h, j = d.get('hinge'), d.get('jamb')
        if not h or not j:
            continue
        height = float(d.get('h') or d.get('height') or 2.10)
        add_hole(holes, f'h-door-{di}', h, j, 0.0, height, thickness=0.16, kind='door')
        di += 1
    return holes


def furniture_wall_union(floor):
    """Union of solid wall loops, used only for furniture back/head orientation."""
    polys = []
    for loop in floor.get('walls') or []:
        if not isinstance(loop, (list, tuple)) or len(loop) < 3:
            continue
        try:
            poly = Polygon([(float(p[0]), float(p[1])) for p in loop]).buffer(0)
            if not poly.is_empty and poly.area > 0.01:
                polys.append(poly)
        except Exception:
            pass
    return unary_union(polys) if polys else None


def _norm_deg(rad):
    return int(round(math.degrees(rad))) % 360


def furniture_view_rotation(f, kind, length, width, angle, walls):
    """Return 3D Room yaw and exported X/Y dimensions.

    3D Room's furniture kit uses local X = width/run and local Z = depth. Cabinet
    doors/drawers/controls face +Z and their backs are -Z; beds are modelled with
    width X, length Z and headboard on -Z. The CAD/white tuple uses X = long axis
    for every piece and its renderer rotates by -angle. Beds and back-to-wall
    cabinets therefore need an explicit final yaw instead of reusing the raw CAD
    angle. The GLB-specific models/index.json rot is a separate source-axis fix;
    do not add a model 180 here to compensate for this world yaw.
    """
    ux, uz = math.cos(angle), math.sin(angle)
    vx, vz = -uz, ux
    cx, cz = float(f[1]), float(f[2])

    if kind == 'bed':
        # build_data.py stores the solved GLB yaw in f[8].  The original pivot is
        # rotation.y = -angle + yawExtra; simplify to the final world yaw.
        yaw_extra = None
        if len(f) >= 9:
            try:
                yaw_extra = float(f[8])
            except (TypeError, ValueError):
                yaw_extra = None
        if yaw_extra is not None and math.isfinite(yaw_extra):
            return -angle + yaw_extra, width, length, 'bed-yaw'

        if walls is not None:
            d_plus = walls.distance(Point(cx + ux * length / 2, cz + uz * length / 2))
            d_minus = walls.distance(Point(cx - ux * length / 2, cz - uz * length / 2))
            hx, hz = (ux, uz) if d_plus <= d_minus else (-ux, -uz)
            return math.atan2(-hx, -hz), width, length, 'bed-wall'
        return -angle - math.pi / 2, width, length, 'bed-axis-quarter-turn'

    # Cabinet fronts and sofa backs point into the room; their back (-Z in the
    # viewer) goes to the nearer depth-side wall.  Only snap orientation when the
    # CAD rectangle is actually adjacent to a wall; island pieces keep CAD rotation.
    back_wall_kinds = {
        # 柜类/有明确操作正面的电器：短轴背面贴墙，门和控制面板朝房间。
        'ward', 'shoe', 'shelf', 'tvcab', 'counter', 'vanity',
        'fridge', 'washer',
        # 沙发靠背贴墙，座面朝客厅；与柜类共用“背面法向 -> 局部 -Z”换算。
        'sofa', 'sectional', 'armchair',
    }
    if kind in back_wall_kinds and walls is not None:
        p_plus = Point(cx + vx * width / 2, cz + vz * width / 2)
        p_minus = Point(cx - vx * width / 2, cz - vz * width / 2)
        d_plus = walls.distance(p_plus)
        d_minus = walls.distance(p_minus)
        if min(d_plus, d_minus) <= 0.22:
            nx, nz = (vx, vz) if d_plus <= d_minus else (-vx, -vz)
            source = 'sofa-back-wall' if kind in {'sofa', 'sectional', 'armchair'} else 'cabinet-back-wall'
            return math.atan2(-nx, -nz), length, width, source

    return -angle, length, width, 'cad-axis'


def build_furniture(floor, room_out):
    items = floor.get('furniture') or []
    if not items:
        return []
    geoms = [r['geom'] for r in room_out]
    names = [r['name'] for r in room_out]
    walls = furniture_wall_union(floor)
    out = []
    for idx, f in enumerate(items):
        if not isinstance(f, (list, tuple)) or len(f) < 6:
            continue
        raw_kind = str(f[0] or '').strip()
        kind = KIND_MAP.get(raw_kind)
        if kind not in VALID_KINDS:
            continue
        try:
            x, z = float(f[1]), float(f[2])
            length, width = float(f[3]), float(f[4])
            angle = float(f[5] or 0)
        except Exception:
            continue
        if length <= 0 or width <= 0:
            continue

        pt = Point(x, z)
        room_name = None
        for ri, g in enumerate(geoms):
            if g.covers(pt):
                room_name = names[ri]
                break
        if room_name is None and geoms:
            ri = min(range(len(geoms)), key=lambda i: geoms[i].distance(pt))
            room_name = names[ri]

        export_kind = kind
        # white.json 的 low 同时表示电视柜和厨房地柜；按所在空间选择更准确的模型。
        if raw_kind == 'low' and room_name and ('厨' in room_name or 'kitchen' in room_name.lower()):
            export_kind = 'counter'

        yaw, out_w, out_h, orient_src = furniture_view_rotation(
            f, export_kind, length, width, angle, walls
        )
        out.append({
            'kind': export_kind,
            'room': room_name,
            'x': round(x * 1000),
            'y': round(z * 1000),
            'w': round(out_w * 1000),
            'h': round(out_h * 1000),
            'rot': _norm_deg(yaw),
            'orient': orient_src,
            'sourceIndex': idx,
            'sourceKind': raw_kind,
        })
    return out


def convert(white, cad=None, title='户型结构数据', area_mode='computed',
            with_furniture=True, labels_override=None):
    floor_id = next(iter((white.get('floors') or {}).keys()), '1F')
    floor = (white.get('floors') or {}).get(floor_id) or {}
    labels = labels_override if labels_override is not None else (white.get('labels') or [])

    room_geoms = split_rooms(floor.get('inner'), floor.get('doors'), floor.get('glass'))
    if not room_geoms:
        raise RuntimeError('未能从 white.json 的 inner 环生成房间面域。')
    room_out = assign_labels(room_geoms, labels)

    room_list = []
    for i, r in enumerate(room_out):
        pts = simplify_ring(r['geom'])
        if len(pts) < 3:
            continue
        calc_area = abs(sum(
            pts[j][0] * pts[(j + 1) % len(pts)][1] -
            pts[(j + 1) % len(pts)][0] * pts[j][1]
            for j in range(len(pts))
        )) / 2 / 1e6
        area = r['labelArea'] if area_mode == 'label' and r['labelArea'] > 0 else round(calc_area, 2)
        lp = r.get('labelPoint')
        if lp and r['geom'].covers(Point(lp[0], lp[1])):
            display_point = lp
        else:
            c = r['geom'].centroid
            display_point = [c.x, c.y]
        room_list.append({
            'elementId': f'r{i + 1}',
            'customName': r['name'],
            'roomTypeName': r['name'],
            'area': round(area, 2),
            'profile': {'contour': {'curves': [{'pts': [{'x': x, 'y': y} for x, y in pts]}]}},
            'meta': {
                'computedArea': round(calc_area, 2),
                'labelArea': r['labelArea'] or None,
                'labelPoint': [round(v, 3) for v in r['labelPoint']] if r.get('labelPoint') else None,
                'displayPoint': [round(v * 1000, 1) for v in display_point],
            },
        })

    raw_wall_meshes = wall_meshes(cad)
    holes = build_holes(floor)
    meshes, opening_carriers = add_opening_carriers(raw_wall_meshes, holes)
    meshes, closed_junctions = close_wall_junctions(meshes)
    furniture = build_furniture(floor, room_out) if with_furniture else []

    kj = {
        'c': 'floorplan-structure-json',
        'd': {
            'roomInfoList': room_list,
            'elementMeshInfoList': [{'type': 'wall', 'meshes': meshes}] if meshes else [],
            'holeInfoList': holes,
        },
        'furniture': furniture,
        'meta': {
            'title': title,
            'generator': 'floorplan-structure-json/white_to_kj.py',
            'version': '1.1.0',
            'floor': floor_id,
            'units': 'mm',
            'areaUnit': 'm2',
            'coord': 'y-down',
            'yFlipped': 0,
            'areaMode': area_mode,
            'rooms': len(room_list),
            'walls': len(meshes),
            'rawWallMeshes': len(raw_wall_meshes),
            'openingCarriers': opening_carriers,
            'closedJunctions': closed_junctions,
            'holes': len(holes),
            'furniture': len(furniture),
            'source': {
                'white': None,
                'cad': None,
            },
        },
    }
    return kj


def main():
    ap = argparse.ArgumentParser(description='米制 white.json + CAD 填充 -> 3D Room KJ 结构 JSON')
    ap.add_argument('--white', required=True, help='识别中间结果 white.json')
    ap.add_argument('--cad', help='CAD 提取结果 cad_1F.json（提供真实墙厚/墙垛）')
    ap.add_argument('--out', required=True, help='输出 .kj.json/.3droom.json 路径')
    ap.add_argument('--title', default='户型结构数据', help='meta.title，导入后自动作为交付名称')
    ap.add_argument('--area-mode', choices=('computed', 'label'), default='computed',
                    help='房间面积：computed=面域复算（默认，校验无面积偏差）；label=优先使用图标注面积')
    ap.add_argument('--no-furniture', action='store_true', help='不导出家具，3D Room 将按房间类型自动布置')
    ap.add_argument('--labels', help='可选房间标签 JSON：[{"n":"主卧","e":"12.0㎡","p":[x,z]}]，覆盖 white.labels')
    args = ap.parse_args()

    white = load_json(args.white)
    cad = load_json(args.cad) if args.cad else None
    labels_override = load_json(args.labels) if args.labels else None
    kj = convert(white, cad, title=args.title, area_mode=args.area_mode,
                 with_furniture=not args.no_furniture, labels_override=labels_override)
    kj['meta']['source']['white'] = os.path.abspath(args.white)
    if args.cad:
        kj['meta']['source']['cad'] = os.path.abspath(args.cad)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(kj, f, ensure_ascii=False, indent=1)

    m = kj['meta']
    print(f"wrote {args.out}")
    print(
        f"房间 {m['rooms']} / 墙 {m['walls']}"
        f"（原始 {m.get('rawWallMeshes', m['walls'])} + 洞口载体 {m.get('openingCarriers', 0)}）"
        f" / 门窗洞 {m['holes']} / 家具 {m['furniture']}"
    )
    for r in kj['d']['roomInfoList']:
        extra = r.get('meta', {})
        print(f"  {r['customName']:8s} {r['area']:6.2f}㎡ "
              f"(复算 {extra.get('computedArea')}, 标注 {extra.get('labelArea')})")


if __name__ == '__main__':
    main()
