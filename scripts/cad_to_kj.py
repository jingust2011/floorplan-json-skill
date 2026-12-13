#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CAD(DXF) → 开物有间 3droom 系统可导入的 .kj.json 户型识别。

确定性算法（无大模型参与）：
  1. 图层自动探测（BS-*=墙 / DS-门窗=门窗洞 / DS-*=家具 / SH-文字标注=房间名+面积）
  2. 双线墙栅格化 + 矩形结构元闭运算（补门窗洞口）→ 连通域 = 房间面域
  3. 房间轮廓按墙线网格正交化，飘窗/异形斜边顶点保留
  4. 双线配对成墙矩形；门窗块读封口线判洞口宽高
  5. 输出 console.html 的 kjRooms/kjStruct 解析格式

用法:
  python3 cad_to_kj.py 户型.dxf 输出.kj.json --title "170平现代四房" [--floor-height 2900]
"""
import sys, os, re, math, json, argparse
import numpy as np, cv2, ezdxf


def decode_mtext(s):
    """MTEXT 里的 \\U+XXXX 转义 → Unicode，^J → 换行"""
    s = re.sub(r'\\U\+([0-9A-Fa-f]{4})', lambda m: chr(int(m.group(1), 16)), s or '')
    return s.replace('^J', '\n').replace('\\P', '\n')


def parse_label(text):
    """从 SH-文字标注 的 MTEXT 解析「房间名 + 面积」。酷家乐格式：\n
    卫生间\n面积3.73m²\n周长7.92m"""
    lines = [l.strip() for l in decode_mtext(text).split('\n') if l.strip()]
    if not lines:
        return None, None
    name = lines[0]
    area = None
    for ln in lines:
        m = re.search(r'面积\s*([\d.]+)', ln)
        if m:
            area = float(m.group(1))
            break
    return name, area


ARGROOT = ('', '', '')


def detect_layers(msp):
    """按图层名前缀探测角色。返回 (wall_layers, doorwin_layer, furn_substr, label_layer)。"""
    names = set()
    for e in msp:
        names.add(e.dxf.layer)
    wall = [n for n in names if n.startswith('BS-') and '墙' in n]
    doorwin = [n for n in names if n == 'DS-门窗'] or [n for n in names if '门窗' in n]
    label = [n for n in names if '文字标注' in n or n == 'SH-文字标注']
    furn_substr = ['家具', '洁具', '电器', '台面', '陈设', '五金', '柜体']
    if not wall:
        # 建筑制图方言（A-WALL 为 SOLID 填充）自动转交给 arch_to_kj.py，用户只记一条命令
        try:
            import collections
            cnt = collections.Counter((e.dxftype(), (e.dxf.layer or '').upper()) for e in msp)
            if any(k[1].startswith('A-WALL') and k[0] in ('SOLID', 'TRACE', 'LWPOLYLINE', 'POLYLINE') for k in cnt):
                print('检测到建筑制图方言（A-WALL 填充墙），转交 arch_to_kj.py 处理')
                import subprocess
                here = os.path.dirname(os.path.abspath(__file__))
                sys.exit(subprocess.call([sys.executable, os.path.join(here, 'arch_to_kj.py'),
                                          ARGROOT[0], ARGROOT[1]] +
                                         (['--title', ARGROOT[2]] if ARGROOT[2] else [])))
        except SystemExit:
            raise
        except Exception:
            pass
        raise SystemExit('未找到墙体图层（BS-*墙），请确认 DXF 是否为标准酷家乐/施工图导出')
    return wall, (doorwin[0] if doorwin else None), furn_substr, (label[0] if label else None)


def collect_lines(msp, wall_layers):
    """收集墙体 LINE。斜墙线（切角/飘窗）保留到 40mm，正交墙线过滤 <150mm 装饰线。
    返回 (lines, xs_all, ys_all, diag)。"""
    lines, xs_all, ys_all, diag = [], [], [], []
    for e in msp:
        if e.dxftype() != 'LINE' or e.dxf.layer not in wall_layers:
            continue
        x1, y1, x2, y2 = e.dxf.start.x, e.dxf.start.y, e.dxf.end.x, e.dxf.end.y
        L = math.hypot(x2 - x1, y2 - y1)
        ang = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180
        is_diag = 20 <= ang <= 70 or 110 <= ang <= 160
        if is_diag:
            if L < 40:          # 斜切角常只有 54~120mm，必须保留
                continue
            diag.append((x1, y1, x2, y2))
        else:
            if L < 150:
                continue
        lines.append((x1, y1, x2, y2))
        if ang < 1 or ang > 179:
            ys_all.append((y1 + y2) / 2)
        elif 88 < ang < 92:
            xs_all.append((x1 + x2) / 2)
    return lines, xs_all, ys_all, diag


def complete_diag_walls(lines, diag):
    """补全 CAD 缺失的斜墙中间段（酷家乐导出常丢斜切角/飘窗斜边的中段，如主卧右下 43° 斜切）。

    规则：斜墙线悬空端点（附近 8mm 无其它墙线端点），两两配对，
    连线为斜角、长度 250~2500mm 且方向与两端所在斜线一致时补一条斜墙。
    250mm 下限排除墙厚方向(约 120mm)的误配，方向一致(±8°)排除不相干斜线。
    """
    def line_ang(l):
        return math.degrees(math.atan2(l[3] - l[1], l[2] - l[0])) % 180

    def near_endpoint(ex, ey, skip, tol=8):
        for l in lines:
            if l == skip:
                continue
            for (px, py) in [(l[0], l[1]), (l[2], l[3])]:
                if math.hypot(ex - px, ey - py) < tol:
                    return True
        return False

    dangling = []
    for l in diag:
        a = line_ang(l)
        for (ex, ey) in [(l[0], l[1]), (l[2], l[3])]:
            if not near_endpoint(ex, ey, l, 8):
                dangling.append((ex, ey, a))
    added = []
    for i, (x1, y1, a1) in enumerate(dangling):
        for (x2, y2, a2) in dangling[i + 1:]:
            dx, dy = x2 - x1, y2 - y1
            L = math.hypot(dx, dy)
            if not (250 < L < 2500):
                continue
            a = math.degrees(math.atan2(dy, dx)) % 180
            if (abs(a - a1) < 8 or abs(a - a1) > 172) and (abs(a - a2) < 8 or abs(a - a2) > 172):
                added.append((x1, y1, x2, y2))
    return added


def cluster(vals, tol=12):
    vals = sorted(vals)
    groups = []
    for v in vals:
        if groups and abs(v - groups[-1][-1]) <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [sum(g) / len(g) for g in groups]


def collect_labels(msp, label_layer):
    """提取房间标注点 [(name, x, y, area)]，自动从 MTEXT/TEXT 解析。"""
    labels = []
    if not label_layer:
        return labels
    for e in msp:
        if e.dxftype() not in ('MTEXT', 'TEXT') or e.dxf.layer != label_layer:
            continue
        try:
            txt = e.dxf.text if e.dxftype() == 'TEXT' else e.text
            x, y = e.dxf.insert.x, e.dxf.insert.y
        except Exception:
            continue
        name, area = parse_label(txt)
        if name and ('面积' in decode_mtext(txt) or area is not None):
            labels.append((name, x, y, area))
    return labels


def collect_openings(msp, doc, doorwin_layer, bbox):
    """门窗洞：块内封口线判宽，平开门宽修正，推拉门不修正。返回洞信息列表。"""
    blocks = {b.name: b for b in doc.blocks}
    minx, miny, maxx, maxy = bbox
    out = []
    for e in msp:
        if e.dxftype() != 'INSERT' or e.dxf.layer != doorwin_layer:
            continue
        if 'LEGEND' in (e.dxf.name or ''):
            continue
        blk = blocks.get(e.dxf.name)
        if blk is None:
            continue
        ix, iy = e.dxf.insert.x, e.dxf.insert.y
        lines = []
        for b in blk:
            if b.dxftype() != 'LINE':
                continue
            s, t = b.dxf.start, b.dxf.end
            x1, y1, x2, y2 = s.x + ix, s.y + iy, t.x + ix, t.y + iy
            L = math.hypot(x2 - x1, y2 - y1)
            lines.append((x1, y1, x2, y2, L, math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180))
        if not lines:
            continue
        seals = [l for l in lines if 60 <= l[4] <= 200]
        if seals:
            op = (seals[0][5] + 90) % 180
            ux, uy = math.cos(math.radians(op)), math.sin(math.radians(op))
            ps = [((l[0] + l[2]) / 2) * ux + ((l[1] + l[3]) / 2) * uy for l in seals]
            width = max(ps) - min(ps) if len(seals) >= 2 else max(l[4] for l in lines)
        else:
            L0 = max(l[4] for l in lines)
            op = lines[[l[4] for l in lines].index(L0)][5]
            width = L0
        xs = [l[0] for l in lines] + [l[2] for l in lines]
        ys = [l[1] for l in lines] + [l[3] for l in lines]
        bw, bh = max(xs) - min(xs), max(ys) - min(ys)
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        # 方向一致性校正：洞口必须沿图块长边。飘窗块里沿窗长的 120mm 框线常被当成封口线，
        # 导致 op 被算成垂直于窗（窗被画成一根竖条插进房间）。
        if max(bw, bh) / max(min(bw, bh), 1) >= 1.5:
            long_ang = 0.0 if bw >= bh else 90.0
            if 60 < abs((op - long_ang) % 180) < 120:
                op = long_ang
                width = max(bw, bh)
        if width < 100:
            width = bw if bw > bh else bh
        # 平开门 bbox 是正方形(1600x1600)，真实门洞 800；推拉门是长条(长宽比≈14)，不修正
        if 'DOOR' in (e.dxf.name or '') and width > 1400 and max(bw, bh) / max(min(bw, bh), 1) < 2.0:
            width = 800
        if not (minx < cx < maxx and miny < cy < maxy):
            continue
        out.append(dict(name=e.dxf.name, cx=cx, cy=cy, ang=op, width=width, bw=bw, bh=bh))
    return out


def orthonormalize(poly, XS, YS, dist_to_diag):
    n = len(poly)
    is_diag = [False] * n
    for i in range(n):
        p, q = poly[i], poly[(i + 1) % n]
        if dist_to_diag((p[0] + q[0]) / 2, (p[1] + q[1]) / 2) < 150:
            is_diag[i] = True
    edge = []
    for i in range(n):
        p, q = poly[i], poly[(i + 1) % n]
        dx, dy = q[0] - p[0], q[1] - p[1]
        if is_diag[i]:
            edge.append(('d', None))
        elif abs(dx) >= abs(dy):
            ny = min(YS, key=lambda y: abs(y - (p[1] + q[1]) / 2))
            edge.append(('h', ny))
        else:
            nx = min(XS, key=lambda x: abs(x - (p[0] + q[0]) / 2))
            edge.append(('v', nx))
    out = []
    for i in range(n):
        p = poly[i]
        prev, cur = edge[(i - 1) % n], edge[i]
        x, y = p[0], p[1]
        if prev[0] == 'v':
            x = prev[1]
        if cur[0] == 'v':
            x = cur[1]
        if prev[0] == 'h':
            y = prev[1]
        if cur[0] == 'h':
            y = cur[1]
        out.append([round(x), round(y)])
    out2 = []
    for p in out:
        if not out2 or math.hypot(p[0] - out2[-1][0], p[1] - out2[-1][1]) > 3:
            out2.append(p)
    if len(out2) > 2 and math.hypot(out2[0][0] - out2[-1][0], out2[0][1] - out2[-1][1]) < 3:
        out2.pop()
    return out2


def merge_collinear(poly, tol=15):
    if len(poly) <= 3:
        return poly
    changed = True
    while changed:
        changed = False
        newp = []
        for i in range(len(poly)):
            ax, ay = poly[(i - 1) % len(poly)]
            bx, by = poly[(i + 1) % len(poly)]
            cx, cy = poly[i]
            dx, dy = bx - ax, by - ay
            L = math.hypot(dx, dy)
            if L < 1:
                newp.append(poly[i])
                continue
            if abs((cx - ax) * dy - (cy - ay) * dx) / L < tol:
                changed = True
            else:
                newp.append(poly[i])
        poly = newp
    return poly


def build_snap_axes(hsegs, vsegs, room_at, tol=12, gap_min=80, gap_max=160, probe=250, min_overlap=300):
    """把正交墙面对齐到「墙中线」或「房间侧内表面」。

    - 内墙（两侧都是房间）：取两条墙面线的中线 —— 相邻房间共用同一条边界，
      彻底消除 120mm 墙厚造成的锯齿台阶与双墙。
    - 外墙（只有一侧是房间）：取靠房间那一面的线，外墙厚度留在房间外。
    返回 (XS, YS)：XS 为竖墙应吸附的 x 值，YS 为横墙应吸附的 y 值。
    """
    def build(segs, axis):
        if not segs:
            return []
        key = (lambda s: (s[1] + s[3]) / 2) if axis == 0 else (lambda s: (s[0] + s[2]) / 2)
        lo = (lambda s: s[0]) if axis == 0 else (lambda s: s[1])
        hi = (lambda s: s[2]) if axis == 0 else (lambda s: s[3])
        groups = []
        for s in sorted(segs, key=key):
            k = key(s)
            if groups and abs(k - groups[-1][0]) <= tol:
                groups[-1][1].append(s)
                groups[-1][0] = sum(key(x) for x in groups[-1][1]) / len(groups[-1][1])
            else:
                groups.append([k, [s]])
        for g in groups:
            g.append(min(lo(s) for s in g[1]))
            g.append(max(hi(s) for s in g[1]))
        used, out = set(), []
        for i, g in enumerate(groups):
            if i in used:
                continue
            best = None
            for j, h in enumerate(groups):
                if j == i or j in used:
                    continue
                d = h[0] - g[0]
                if gap_min <= d <= gap_max:
                    o0, o1 = max(g[2], h[2]), min(g[3], h[3])
                    if o1 - o0 > min_overlap and (best is None or d < best[0]):
                        best = (d, j, (o0 + o1) / 2)
            if best is None:
                out.append(g[0])
                continue
            j, along = best[1], best[2]
            h = groups[j]
            v1, v2 = g[0], h[0]
            used.add(i)
            used.add(j)
            if axis == 0:
                side_a, side_b = room_at(along, v1 - probe), room_at(along, v2 + probe)
            else:
                side_a, side_b = room_at(v1 - probe, along), room_at(v2 + probe, along)
            if side_a and side_b:
                out.append((v1 + v2) / 2)      # 内墙 → 中线
            elif side_a:
                out.append(v1)                 # 外墙 → 房间侧内表面
            elif side_b:
                out.append(v2)
            else:
                out.append((v1 + v2) / 2)
        return cluster(out)

    return build(vsegs, 1), build(hsegs, 0)


def merge_rects(rects, tol=20, gap=90):
    """把同一墙带上首尾相接的墙矩形合并成一条。CAD 的门窗封口会把一段墙切成多段，
    不合并平面图里墙会画成一串断断续续的虚线。"""
    H, V = [], []
    for (x0, y0, x1, y1) in rects:
        (H if (x1 - x0) >= (y1 - y0) else V).append((x0, y0, x1, y1))
    out = []
    for grp, axis in ((H, 0), (V, 1)):
        grp = sorted(grp, key=lambda r: (round(r[1], -1) if axis == 0 else round(r[0], -1), r[0] if axis == 0 else r[1]))
        used = [False] * len(grp)
        for i, a in enumerate(grp):
            if used[i]:
                continue
            cur = list(a)
            used[i] = True
            changed = True
            while changed:
                changed = False
                for j, b in enumerate(grp):
                    if used[j]:
                        continue
                    if axis == 0:
                        if abs(b[1] - cur[1]) > tol or abs(b[3] - cur[3]) > tol:
                            continue
                        if b[0] <= cur[2] + gap and b[2] >= cur[0] - gap:
                            cur = [min(cur[0], b[0]), cur[1], max(cur[2], b[2]), cur[3]]
                            used[j] = changed = True
                    else:
                        if abs(b[0] - cur[0]) > tol or abs(b[2] - cur[2]) > tol:
                            continue
                        if b[1] <= cur[3] + gap and b[3] >= cur[1] - gap:
                            cur = [cur[0], min(cur[1], b[1]), cur[2], max(cur[3], b[3])]
                            used[j] = changed = True
            out.append(tuple(cur))
    return out


def pair_walls(segs, axis):
    used, rects = set(), []
    for i, s1 in enumerate(segs):
        if i in used:
            continue
        fix1 = s1[1] if axis == 0 else s1[0]
        best = None
        for j, s2 in enumerate(segs):
            if j == i or j in used:
                continue
            fix2 = s2[1] if axis == 0 else s2[0]
            dist = abs(fix2 - fix1)
            if 80 <= dist <= 280:
                lo = max(s1[0], s2[0]) if axis == 0 else max(s1[1], s2[1])
                hi = min(s1[2], s2[2]) if axis == 0 else min(s1[3], s2[3])
                if hi - lo > 150 and (best is None or dist < best[0]):
                    best = (dist, j)
        if best:
            j = best[1]
            s2 = segs[j]
            used.add(i)
            used.add(j)
            if axis == 0:
                rects.append((max(s1[0], s2[0]), min(s1[1], s2[1]), min(s1[2], s2[2]), max(s1[3], s2[3])))
            else:
                rects.append((min(s1[0], s2[0]), max(s1[1], s2[1]), max(s1[2], s2[2]), min(s1[3], s2[3])))
    return rects


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dxf')
    ap.add_argument('out')
    ap.add_argument('--title', default=None, help='交付名称，写 meta.title（导入系统自动填标题）')
    ap.add_argument('--no-auto-seal', action='store_true',
                    help='关闭自动封口（墙带上没有门窗图块的洞口默认会自动封口，否则洪水填充串房）')
    ap.add_argument('--floor-height', type=float, default=2900, help='墙 z 顶标记值(默认2900，仅作真墙标记，实际层高由系统填写)')
    ap.add_argument('--margin', type=float, default=2000)
    ap.add_argument('--grid', type=float, default=10, help='栅格 mm/px')
    ap.add_argument('--close-r', type=int, default=40, help='闭运算半径 px(=400mm)')
    ap.add_argument('--balcony-sep', default=None, help='阳台-客厅虚拟分隔线 x1,y1,x2,y2')
    ap.add_argument('--snap-axis', choices=['face', 'center'], default='face',
                    help='房间边吸附：face=房间侧墙面线(默认,面积准) / center=内墙中线(房间更齐但面积略大)')
    ap.add_argument('--no-flip-y', action='store_true',
                    help='不翻转 Y。CAD 图纸 Y 向上、3droom 系统 Y 向下，默认必须翻转，否则户型上下颠倒')
    args = ap.parse_args()

    # 坐标系：CAD = Y 向上；3droom 系统 = Y 向下（console 直接按 y 向下渲染）。
    # 输出前统一取反，否则整个户型上下颠倒。
    flip = not args.no_flip_y

    def fy(y):
        return round(-y, 1) if flip else round(y, 1)

    def fybox(x0, y0, x1, y1):
        a, b = fy(y0), fy(y1)
        return (round(x0, 1), min(a, b), round(x1, 1), max(a, b))

    global ARGROOT
    ARGROOT = (args.dxf, args.out, args.title or '')
    doc = ezdxf.readfile(args.dxf)
    msp = doc.modelspace()
    wall_layers, doorwin_layer, furn_substr, label_layer = detect_layers(msp)
    lines, xs_all, ys_all, diag = collect_lines(msp, wall_layers)
    if not lines:
        raise SystemExit('未提取到墙体线')
    # 补全 CAD 缺失的斜墙中段（异形斜切角/飘窗），并纳入栅格化与斜边检测
    for a in complete_diag_walls(lines, diag):
        lines.append(a)
        diag.append(a)

    M, G = args.margin, args.grid
    minx = min(min(l[0], l[2]) for l in lines) - M
    maxx = max(max(l[0], l[2]) for l in lines) + M
    miny = min(min(l[1], l[3]) for l in lines) - M
    maxy = max(max(l[1], l[3]) for l in lines) + M
    X0, Y0, X1, Y1 = minx, miny, maxx, maxy
    W = int((X1 - X0) / G) + 10
    H = int((Y1 - Y0) / G) + 10

    def to_px(x, y):
        return int(round((x - X0) / G)), int(round((y - Y0) / G))

    # 正交墙的墙面线（用于吸附轴线与配对成墙矩形）
    horiz, vert = [], []
    for (x1, y1, x2, y2) in lines:
        ang = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180
        if ang < 1 or ang > 179:
            horiz.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))
        elif 88 < ang < 92:
            vert.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))
    wall_pairs = merge_rects(pair_walls(horiz, 0) + pair_walls(vert, 1))
    wall_rects = wall_pairs        # 窗洞吸附用；未配对单面墙等 lab 出来后再补

    def dist_to_diag(px, py):
        d = 1e9
        for (x1, y1, x2, y2) in diag:
            dx, dy = x2 - x1, y2 - y1
            L = math.hypot(dx, dy)
            if L < 1:
                continue
            t = ((px - x1) * dx + (py - y1) * dy) / (L * L)
            t = max(0, min(1, t))
            qx, qy = x1 + t * dx, y1 + t * dy
            d = min(d, math.hypot(px - qx, py - qy))
        return d

    labels = collect_labels(msp, label_layer)

    # 栅格化墙线 + 门窗洞口（两遍：先不补封口，若房间明显少于标注再补）
    openings = collect_openings(msp, doc, doorwin_layer, (minx + M, miny + M, maxx - M, maxy - M))

    def snap_to_wall(cx, cy, ang):
        """窗洞沿墙厚方向吸附到最近的平行墙带中心：内飘窗的窗块常画在房间内 200~500mm，
        不吸附会把玻璃画在房间中间，还会让洪水填充绕过封口线漏进飘窗内腔。"""
        horiz = abs(math.sin(math.radians(ang))) < 0.4
        best = None
        for (x0, y0, x1, y1) in wall_rects:
            if horiz and (x1 - x0) > (y1 - y0):
                if x1 < cx - 200 or x0 > cx + 200:
                    continue
                band, d = (y0 + y1) / 2, abs((y0 + y1) / 2 - cy)
            elif (not horiz) and (y1 - y0) > (x1 - x0):
                if y1 < cy - 200 or y0 > cy + 200:
                    continue
                band, d = (x0 + x1) / 2, abs((x0 + x1) / 2 - cx)
            else:
                continue
            if d < 500 and (best is None or d < best[0]):
                best = (d, band)
        if best is None:
            return cx, cy
        return (cx, best[1]) if horiz else (best[1], cy)

    for info in openings:
        # 门窗洞口都要落在墙带上：洞口跑偏会让洪水填充钻进墙厚缺口，房间边缘出现 120mm 台阶
        info['cx'], info['cy'] = snap_to_wall(info['cx'], info['cy'], info['ang'])

    def build_mask(use_seal):
        im = np.zeros((H, W), np.uint8)
        def dr(p1, p2):
            cv2.line(im, to_px(*p1), to_px(*p2), 255, 1)
        for (x1, y1, x2, y2) in lines:
            dr((x1, y1), (x2, y2))
        for info in openings:
            ux, uy = math.cos(math.radians(info['ang'])), math.sin(math.radians(info['ang']))
            half = info['width'] / 2 + 100
            dr((info['cx'] - ux * half, info['cy'] - uy * half),
               (info['cx'] + ux * half, info['cy'] + uy * half))
        if args.balcony_sep:
            bx1, by1, bx2, by2 = [float(v) for v in args.balcony_sep.split(',')]
            dr((bx1, by1), (bx2, by2))

        # ---- 自动封口 ----
        # 有的图纸只给墙体双线，门洞、推拉门、开放口没有任何图块（144㎡ 三居只有 3 个 DOOR），
        # 洪水填充会顺着这些洞串成一个大房间。墙带上 120~2800 的空档补一条封口线，
        # 宽度 >2.8m 的只在外轮廓上封（店面橱窗），随后按「两侧是否都有房间」判成门或窗。
        gaps = []
        if use_seal:
            band = {}
            for (x0, y0, x1, y1) in wall_pairs:
                if (x1 - x0) >= (y1 - y0):
                    fx, lo, hi, th, ori = (y0 + y1) / 2, x0, x1, y1 - y0, 0
                else:
                    fx, lo, hi, th, ori = (x0 + x1) / 2, y0, y1, x1 - x0, 1
                band.setdefault((ori, round(fx / 40)), []).append((lo, hi, fx, th))
            obs = []
            for info in openings:
                ux, uy = math.cos(math.radians(info['ang'])), math.sin(math.radians(info['ang']))
                hw = info['width'] / 2
                p1 = (info['cx'] - ux * hw, info['cy'] - uy * hw)
                p2 = (info['cx'] + ux * hw, info['cy'] + uy * hw)
                obs.append((min(p1[0], p2[0]) - 80, min(p1[1], p2[1]) - 80,
                            max(p1[0], p2[0]) + 80, max(p1[1], p2[1]) + 80))
            for (ori, _k), segs in band.items():
                segs.sort()
                for a, b in zip(segs, segs[1:]):
                    lo, hi = a[1], b[0]
                    gap = hi - lo
                    if gap < 120:
                        continue
                    fx, th = a[2], max(a[3], b[3], 100)
                    if gap > 2800:
                        if ori == 0:
                            on_edge = abs(fx - miny) < 500 or abs(fx - maxy) < 500
                        else:
                            on_edge = abs(fx - minx) < 500 or abs(fx - maxx) < 500
                        if not on_edge:
                            continue
                    if ori == 0:
                        rx = (lo, fx - th / 2, hi, fx + th / 2)
                    else:
                        rx = (fx - th / 2, lo, fx + th / 2, hi)
                    if any(rx[0] < o[2] and o[0] < rx[2] and rx[1] < o[3] and o[1] < rx[3] for o in obs):
                        continue                     # 这个缺口已经有门窗图块
                    gaps.append(dict(cx=(lo + hi) / 2 if ori == 0 else fx,
                                     cy=fx if ori == 0 else (lo + hi) / 2,
                                     ang=0 if ori == 0 else 90, width=gap, th=th,
                                     full=gap > 2800))
                    if ori == 0:
                        dr((lo, fx), (hi, fx))
                    else:
                        dr((fx, lo), (fx, hi))

        r = args.close_r
        k = cv2.getStructuringElement(cv2.MORPH_RECT, (2 * r + 1, 2 * r + 1))
        closed = cv2.morphologyEx(im, cv2.MORPH_CLOSE, k)
        flood = (255 - closed).copy()
        mask = np.zeros((H + 2, W + 2), np.uint8)
        cv2.floodFill(flood, mask, (0, 0), 0)
        n_, l_, st_, _c = cv2.connectedComponentsWithStats(flood, 8)
        return n_, l_, st_, gaps

    def label_room(lab_, stats_, x, y):
        px_, py_ = to_px(x, y)
        if not (0 <= py_ < H and 0 <= px_ < W):
            return 0
        v = lab_[py_, px_]
        return v if (v > 0 and stats_[v, cv2.CC_STAT_AREA] * G * G / 1e6 >= 1.0) else 0

    num, lab, stats, auto_gaps = build_mask(False)
    if labels and not args.no_auto_seal:
        # 判据不是「标注能否落到房间上」（串成一个大房间时全都能落到），而是「落到几个不同的房间」
        distinct = {label_room(lab, stats, l[1], l[2]) for l in labels} - {0}
        if len(distinct) < 0.75 * len(labels):
            num, lab, stats, auto_gaps = build_mask(True)
            print(f'房间被串联（{len(labels)} 个标注只落在 {len(distinct)} 个房间上），启用自动封口重算')

    def room_at(x, y):
        px_, py_ = to_px(x, y)
        if 0 <= py_ < H and 0 <= px_ < W:
            v = lab[py_, px_]
            return v > 0 and stats[v, cv2.CC_STAT_AREA] * G * G / 1e6 >= 1.0
        return False

    # 单面墙补全：外墙 240/飘窗 620 这类厚墙只有一条面线配不上对，
    # 不补的话房间边没有墙可依，前端只能沿房间边补假墙（3D 里墙会变成一堆错位碎块）。
    walls_by_face = []
    for (wx0, wy0, wx1, wy1) in wall_pairs:
        walls_by_face.append((wx0, wy0, wx1, wy1))
    extra = []
    for axis, segs in ((0, horiz), (1, vert)):
        for sgm in segs:
            if axis == 0:
                x0, y0, x1, y1 = sgm
                face_y = y0
                cov = any(abs(face_y - w[1]) <= 25 or abs(face_y - w[3]) <= 25 for w in walls_by_face
                          if min(x1, w[2]) - max(x0, w[0]) > 0.5 * (x1 - x0))
            else:
                x0, y0, x1, y1 = sgm
                face_x = x0
                cov = any(abs(face_x - w[0]) <= 25 or abs(face_x - w[2]) <= 25 for w in walls_by_face
                          if min(y1, w[3]) - max(y0, w[1]) > 0.5 * (y1 - y0))
            if cov:
                continue
            TH = 240.0     # 外墙厚度：本套图纸外墙 240 / 飘窗 620，只画了一条面线，按 240 补才和窗带对得上
            if axis == 0:
                mx, my = (x0 + x1) / 2, face_y
                a, b = room_at(mx, my - 200), room_at(mx, my + 200)
                if a == b:
                    continue                      # 两侧都是房间或都不是，无法定向，交给前端补
                # 房间在 +y 侧(b) → 墙往 -y 侧长（房间外侧）；房间在 -y 侧(a) → 墙往 +y 侧长
                my0 = my - TH if b else my
                my1 = my if b else my + TH
                extra.append((x0, min(my0, my1), x1, max(my0, my1)))
            else:
                mx, my = face_x, (y0 + y1) / 2
                a, b = room_at(mx - 200, my), room_at(mx + 200, my)
                if a == b:
                    continue
                mx0 = mx - TH if b else mx
                mx1 = mx if b else mx + TH
                extra.append((min(mx0, mx1), y0, max(mx0, mx1), y1))
    wall_rects = merge_rects(wall_pairs + extra)

    # 吸附轴线：默认吸到「房间侧墙面线」，房间多边形=真实内墙皮（面积与 CAD 标注对得上）。
    # --snap-axis center 改为内墙取中线，相邻房间共用边界，但房间会外扩半墙厚（面积 +3~5%）。
    if args.snap_axis == 'center':
        XS, YS = build_snap_axes(horiz, vert, room_at)
        XS = XS or cluster(xs_all)
        YS = YS or cluster(ys_all)
    else:
        XS, YS = cluster(xs_all), cluster(ys_all)

    # 房间：名字/面积按标注点坐标匹配到连通域（不能按名字做 key，CAD 常多个「卫生间」重名）
    rooms = []
    seen_names = {}
    for i in range(1, num):
        if stats[i, cv2.CC_STAT_AREA] * G * G / 1e6 < 1.0:
            continue
        matched = [l for l in labels if lab[to_px(l[1], l[2])[1], to_px(l[1], l[2])[0]] == i]
        name = matched[0][0] if matched else '未命名'
        area = matched[0][3] if matched and matched[0][3] is not None else None
        # 重名去重（卫生间/卫生间2），语义名（主卫/次卫）由读图判断或用户在系统改名
        if name in seen_names:
            seen_names[name] += 1
            name = f"{name}{seen_names[name]}"
        else:
            seen_names[name] = 0
        m = (lab == i).astype(np.uint8) * 255
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            continue
        cnt = max(cnts, key=cv2.contourArea)
        approx = cv2.approxPolyDP(cnt, 6.0, True)
        poly = [[X0 + p[0][0] * G, Y0 + p[0][1] * G] for p in approx]
        if len(poly) > 1 and abs(poly[0][0] - poly[-1][0]) < 1 and abs(poly[0][1] - poly[-1][1]) < 1:
            poly = poly[:-1]
        poly = orthonormalize(poly, XS, YS, dist_to_diag)
        poly = merge_collinear(poly, 10)
        rooms.append(dict(name=name, poly=poly, area=area))

    # 墙矩形（已在栅格化前算好，供窗洞吸附使用）

    # ---- 洞口终校：必须在「最终墙带」算完之后做 ----
    # ① 正交洞吸附到所在墙带中心、长度裁进墙带 —— 窗洞跑偏就会凸到墙外；
    # ② 斜洞投影到「房间斜边 + 外移半墙厚」的斜墙带上 —— 保证玻璃正好在斜墙里；
    # ③ 离所有墙带 >600 的洞丢弃；④ 同一处被 CAD 画两遍的门/窗去重（平面上就是“两层门”）。
    TH_STD = 200.0

    def diag_bands(rms):
        out = []
        for r in rms:
            pl = r['poly']; n = len(pl)
            ccx = sum(q[0] for q in pl) / n
            ccy = sum(q[1] for q in pl) / n
            for i in range(n):
                a, b = pl[i], pl[(i + 1) % n]
                ex, ey = b[0] - a[0], b[1] - a[1]
                L = math.hypot(ex, ey)
                if L < 200 or abs(ex) < 2 or abs(ey) < 2:
                    continue
                # 只收真正的斜边（11°~79°）：轮廓吸附会留下 4~10° 的“伪斜边”，
                # 窗一旦被吸到这种边上，输出就是一条几乎水平却带 5° 倾角的斜窗
                if not (0.18 < abs(ey) / L < 0.98):
                    continue
                ux, uy = ex / L, ey / L
                nx, ny = -uy, ux
                if ((a[0] + b[0]) / 2 - ccx) * nx + ((a[1] + b[1]) / 2 - ccy) * ny < 0:
                    nx, ny = -nx, -ny
                out.append((a[0], a[1], b[0], b[1], nx, ny, TH_STD / 2))
        return out

    # 自动封口的空档并入 openings —— 必须放在「洞口终校」之前，
    # 否则它们绕过了吸附/裁切/去重：144㎡ 就是这样出现「同一处两个窗」和「洞比墙段还长」，
    # 3D 里表现为玻璃缺失、墙被打穿。
    for g in auto_gaps:
        ux, uy = math.cos(math.radians(g['ang'])), math.sin(math.radians(g['ang']))
        vx, vy = -uy, ux
        off = g['th'] / 2 + 60
        pa = room_at(g['cx'] + vx * off, g['cy'] + vy * off)
        pb = room_at(g['cx'] - vx * off, g['cy'] - vy * off)
        if not pa and not pb:
            continue                     # 两侧都没有房间：这是墙体本身的错位，不是洞口
        nm = 'GAP'
        if pa != pb:
            nm = 'WINDOW_FULL' if g.get('full') else 'WINDOW_GAP'
        openings.append(dict(cx=g['cx'], cy=g['cy'], ang=g['ang'], width=g['width'],
                             name=nm, bw=g['width'], bh=g['th']))

    DB = diag_bands(rooms)
    kept = []
    for info in openings:
        ang = info['ang']; cx, cy, w = info['cx'], info['cy'], info['width']
        diagf = 30 <= ang <= 60 or 120 <= ang <= 150
        if diagf:
            best = None
            for (ax, ay, bx, by, nx, ny, off) in DB:
                ex, ey = bx - ax, by - ay; L = math.hypot(ex, ey)
                ux, uy = ex / L, ey / L
                t = max(0.0, min(L, (cx - ax) * ux + (cy - ay) * uy))
                proj = (ax + ux * t, ay + uy * t)
                d = math.hypot(cx - proj[0], cy - proj[1])
                if d <= 350 and (best is None or d < best[0]):
                    best = (d, ax, ay, nx, ny, off, t, L, ux, uy)
            if not best:
                best = None                      # 不是斜墙，落回正交墙带处理
            if best:
                d, ax, ay, nx, ny, off, t, L, ux, uy = best
                half = min(w, 2 * min(t, L - t)) / 2   # 不能越过斜边端点
                if half < 150:
                    continue
                info['ang'] = math.degrees(math.atan2(uy, ux))
                info['cx'] = ax + ux * t + nx * off
                info['cy'] = ay + uy * t + ny * off
                info['width'] = half * 2
                kept.append(info)
                continue
        # 墙带按「固定坐标聚类」统计，且保留「分段」——
        # 洞口宽度必须取墙带上那个缺口（两段墙之间的空档）的真实宽度。
        # 只按图块宽度画，窗会比缺口更宽、吃掉两侧各 200 墙（144㎡ 顶部两扇窗就是这样），
        # 平面上看着是「窗压在墙上」，3D 里玻璃与墙互相穿插。
        bh, bv = {}, {}
        for (x0, y0, x1, y1) in wall_rects:
            if (x1 - x0) > (y1 - y0):
                fx, lo, hi, bag = (y0 + y1) / 2, x0, x1, bh
            else:
                fx, lo, hi, bag = (x0 + x1) / 2, y0, y1, bv
            bag.setdefault(round(fx / 40), [fx, []])[1].append((lo, hi))

        def pick_gap(segs, c):
            segs = sorted(segs)
            m = []
            for lo_, hi_ in segs:
                if m and lo_ <= m[-1][1] + 30:
                    m[-1] = (m[-1][0], max(m[-1][1], hi_))
                else:
                    m.append((lo_, hi_))
            for A, B in zip(m, m[1:]):
                if A[1] - 30 <= c <= B[0] + 30:
                    return (A[1], B[0])
            if m and (abs(c - m[0][0]) < 40 or abs(c - m[-1][1]) < 40):
                return None                     # 落在墙段端头，不是缺口
            return None

        # 一档：洞口正好落在墙带缺口里 → 按缺口实际宽度铺满，窗严丝合缝嵌在墙中间
        best = None            # (距离, 朝向, 墙带坐标, 缺口起, 缺口止)
        # 二档（回退）：有些图纸门/窗是「画在一面连续墙上」的图块，墙带没有缺口，
        # 这种不能丢（丢了就是整扇门消失），按图块自己的宽度在墙上挖洞
        fallback = None        # (距离, 朝向, 墙带坐标, 所在段起, 所在段止)
        for ori, bag, c, f in (('h', bh, cx, cy), ('v', bv, cy, cx)):
            for (fx, segs) in bag.values():
                dd = abs(fx - f)
                if dd > 500:
                    continue
                g = pick_gap(segs, c)
                if g is not None and g[1] - g[0] >= 300:
                    if best is None or dd < best[0]:
                        best = (dd, ori, fx, g[0], g[1])
                    continue
                for (a, b) in segs:                      # 洞里画在连续墙段上：找容纳它的那段墙
                    if a - 30 <= c <= b + 30 and (b - a) >= w * 0.6:
                        if fallback is None or dd < fallback[0]:
                            fallback = (dd, ori, fx, a, b)
                        break
        if best:
            dd, ori, band, gap0, gap1 = best
        elif fallback:
            dd, ori, band, a, b = fallback
            gap0, gap1 = a, b
            best = (dd, ori, band, a, b)
        else:
            continue                                   # 不在任何墙带上：丢掉，别让窗凸出墙外
        dd, ori, band, gap0, gap1 = best
        # 关键：图块 bbox 近似正方形会被误算成 45°，找不到斜墙要落回正交时
        # 必须把 ang 归到 0/90，否则后面按 ang 算 p0/p1 会画成一条斜窗插在墙上
        info['ang'] = 0.0 if ori == 'h' else 90.0
        c0 = cx if ori == 'h' else cy
        w2 = gap1 - gap0            # 直接铺满墙带缺口：留缝就是 3D 里那截「墙破了」
        if fallback and best[1] == ori and (gap1 - gap0) > w * 1.05:
            w2 = w                  # 回退档：缺口明显比图块宽很多，说明是连续墙上的图块，按图块宽度挖
        if w2 < 300:
            continue
        half = w2 / 2
        a0 = min(max(c0 - half, gap0), gap1 - w2)
        b0 = a0 + w2
        if ori == 'h':
            info['cx'], info['cy'] = (a0 + b0) / 2, band
        else:
            info['cx'], info['cy'] = band, (a0 + b0) / 2
        info['width'] = w2
        kept.append(info)
    ded = []
    for info in kept:
        dup = False
        for k in ded:
            if abs(((info['ang'] - k['ang'] + 90) % 180) - 90) > 6:
                continue
            if math.hypot(info['cx'] - k['cx'], info['cy'] - k['cy']) < 200 and \
               min(info['width'], k['width']) / max(info['width'], k['width']) > 0.6:
                dup = True; break
        if not dup:
            ded.append(info)
    openings = ded

    # ---- 墙段收尾：接齐 + 去墙渣（平面上那些「断点」「卡在门里的黑块」都出在这）----
    def join_walls(rects, gap=140):
        rs = [list(r) for r in rects]
        for i, a in enumerate(rs):
            ah = (a[2] - a[0]) >= (a[3] - a[1])
            for j, b in enumerate(rs):
                if i == j:
                    continue
                bh_ = (b[2] - b[0]) >= (b[3] - b[1])
                if ah == bh_:
                    continue                       # 只接互相垂直的两段
                if ah:                             # a 横 b 竖
                    if b[0] >= a[0] - gap and b[2] <= a[2] + gap:      # b 落在 a 的长度范围内
                        if abs(a[1] - b[3]) <= gap: a[1] = b[3]
                        if abs(a[3] - b[1]) <= gap: a[3] = b[1]
                else:
                    if b[1] >= a[1] - gap and b[3] <= a[3] + gap:
                        if abs(a[0] - b[2]) <= gap: a[0] = b[2]
                        if abs(a[2] - b[0]) <= gap: a[2] = b[0]
        return [tuple(r) for r in rs]

    def drop_fragments(rects, holes_):
        out = []
        for (x0, y0, x1, y1) in rects:
            L, T = max(x1 - x0, y1 - y0), min(x1 - x0, y1 - y0)
            if L < 500:                            # 短墙墩：整段落在某个洞里就是墙渣
                cx_, cy_ = (x0 + x1) / 2, (y0 + y1) / 2
                if any((not h['diag']) and h['x0'] - 60 <= cx_ <= h['x1'] + 60 and
                       h['y0'] - 60 <= cy_ <= h['y1'] + 60 for h in holes_):
                    continue
            out.append((x0, y0, x1, y1))
        return out

    # 门窗洞
    holes = []
    for info in openings:
        cx, cy, ang, width = info['cx'], info['cy'], info['ang'], info['width']
        is_win = 'WINDOW' in (info['name'] or '')
        if 'FULL' in (info['name'] or ''):
            z0, z1 = 0, 2400          # 店面橱窗/整面落地玻璃
        elif is_win:
            z0, z1 = 900, 2400
        elif width > 1400 and info['bw'] / max(info['bh'], 1) > 3:
            z0, z1 = 0, 2400
        else:
            z0, z1 = 0, 2100
        diagf = 1 if (30 <= ang <= 60 or 120 <= ang <= 150) else 0
        ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
        if diagf:
            # 斜墙窗：按窗口沿斜墙的真实线段输出（p0→p1 即窗洞两端），
            # 系统平面据此画旋转窗、3D 端按斜墙投影切洞。用 bbox 会被画成方块并侵入房间。
            p0 = (cx - ux * width / 2, cy - uy * width / 2)
            p1 = (cx + ux * width / 2, cy + uy * width / 2)
            holes.append(dict(x0=p0[0], y0=p0[1], x1=p1[0], y1=p1[1], z0=z0, z1=z1, diag=1))
        else:
            vx, vy = -uy, ux
            half = width / 2
            p1 = (cx - ux * half - vx * 80, cy - uy * half - vy * 80)
            p2 = (cx + ux * half + vx * 80, cy + uy * half + vy * 80)
            holes.append(dict(x0=min(p1[0], p2[0]), y0=min(p1[1], p2[1]),
                              x1=max(p1[0], p2[0]), y1=max(p1[1], p2[1]), z0=z0, z1=z1, diag=0))

    def seal_holes(rects, holes_, gap=450):
        """洞口两端要是没有墙，3D 里的玻璃就悬空/不画（144㎡ 顶部两扇大窗就是这样）。
        这里把洞口到最近同向墙段之间的空隙补成墙，窗就嵌在墙中间了。"""
        out = [tuple(r) for r in rects]
        for h in holes_:
            if h['diag']:
                continue
            hx0, hy0, hx1, hy1 = h['x0'], h['y0'], h['x1'], h['y1']
            horiz = (hx1 - hx0) >= (hy1 - hy0)
            if horiz:
                cy = (hy0 + hy1) / 2
                for (wx0, wy0, wx1, wy1) in rects:
                    if (wx1 - wx0) < (wy1 - wy0):
                        continue
                    if abs((wy0 + wy1) / 2 - cy) > 220:
                        continue
                    th = max(100.0, wy1 - wy0)
                    if 0 <= hx0 - wx1 <= gap:
                        out.append((wx1, cy - th / 2, hx0, cy + th / 2))
                    if 0 <= wx0 - hx1 <= gap:
                        out.append((hx1, cy - th / 2, wx0, cy + th / 2))
            else:
                cx = (hx0 + hx1) / 2
                for (wx0, wy0, wx1, wy1) in rects:
                    if (wy1 - wy0) < (wx1 - wx0):
                        continue
                    if abs((wx0 + wx1) / 2 - cx) > 220:
                        continue
                    th = max(100.0, wx1 - wx0)
                    if 0 <= hy0 - wy1 <= gap:
                        out.append((cx - th / 2, wy1, cx + th / 2, hy0))
                    if 0 <= wy0 - hy1 <= gap:
                        out.append((cx - th / 2, hy1, cx + th / 2, wy0))
        return merge_rects(out, tol=20, gap=40)

    wall_rects = seal_holes(drop_fragments(join_walls(wall_rects), holes), holes, gap=800)

    def shoelace(pts):
        a = 0
        for i in range(len(pts)):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % len(pts)]
            a += x1 * y2 - x2 * y1
        return abs(a) / 2 / 1e6

    title = args.title or os.path.splitext(os.path.basename(args.dxf))[0]
    room_list = []
    for i, r in enumerate(rooms):
        area = r['area'] if r['area'] is not None else round(shoelace(r['poly']), 2)
        room_list.append({
            'elementId': 'r%d' % (i + 1),
            'customName': r['name'],
            'roomTypeName': r['name'],
            'area': area,
            'profile': {'contour': {'curves': [{'pts': [{'x': round(p[0], 1), 'y': fy(p[1])} for p in r['poly']]}]}},
        })

    # 兜底：个别单面墙补全后可能算出 0 宽的退化矩形，输出前撑到 240（否则系统校验 BLOCKER）

    fixed = []

    for rc in wall_rects:

        x0, y0, x1, y1 = rc[0], rc[1], rc[2], rc[3]

        if x1 - x0 < 20:

            cx = (x0 + x1) / 2; x0, x1 = cx - 120, cx + 120

        if y1 - y0 < 20:

            cy = (y0 + y1) / 2; y0, y1 = cy - 120, cy + 120

        fixed.append((x0, y0, x1, y1))

    wall_rects = fixed


    mesh_list = [{'type': 'wall', 'meshes': [{'boundingBox': {
        'min': {'x': b[0], 'y': b[1], 'z': 0},
        'max': {'x': b[2], 'y': b[3], 'z': args.floor_height}}}]}
        for b in (fybox(x0, y0, x1, y1) for (x0, y0, x1, y1) in wall_rects)]

    def hole_pts(h):
        if h['diag']:
            return {'p0': {'x': round(h['x0'], 1), 'y': fy(h['y0']), 'z': h['z0']},
                    'p1': {'x': round(h['x1'], 1), 'y': fy(h['y1']), 'z': h['z1']}}
        b = fybox(h['x0'], h['y0'], h['x1'], h['y1'])
        return {'p0': {'x': b[0], 'y': b[1], 'z': h['z0']}, 'p1': {'x': b[2], 'y': b[3], 'z': h['z1']}}

    hole_list = [{'elementId': 'h%d' % (i + 1), 'diag': h['diag'],
                  'curve3d': {'curves': [hole_pts(h)]}}
                 for i, h in enumerate(holes)]

    kj = {
        'c': 'kj-cad-recognizer',
        'd': {'roomInfoList': room_list, 'elementMeshInfoList': mesh_list, 'holeInfoList': hole_list},
        'furniture': [],
        'meta': {'title': title, 'rooms': len(room_list), 'walls': len(mesh_list),
                 'holes': len(hole_list), 'furniture': 0,
                 'yFlipped': 1 if flip else 0, 'coord': 'y-down'},
    }
    json.dump(kj, open(args.out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print(f"输出: {args.out}")
    print(f"房间 {len(room_list)} / 墙 {len(mesh_list)} / 门窗洞 {len(hole_list)}")
    for r in room_list:
        pts = r['profile']['contour']['curves'][0]['pts']
        n_diag = sum(1 for i in range(len(pts))
                     if abs(pts[(i + 1) % len(pts)]['x'] - pts[i]['x']) > 2 and abs(pts[(i + 1) % len(pts)]['y'] - pts[i]['y']) > 2)
        print(f"  {r['customName']:6s} 面积{r['area']:>7} 顶点{len(pts)} 斜边{n_diag}")


if __name__ == '__main__':
    main()
