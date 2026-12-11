#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""openings_lib —— 门窗缺口扫描、常识规则填充、与 spec 合并的公共实现。

坐标约定（与引擎一致）：
  - 墙 openings 的 from/to 是沿墙主轴的**绝对 mm 坐标**（横墙用 x，竖墙用 y）
  - spec 是 housespec/1：walls[].a/b mm，t mm；rooms[].x0/x1/y0/y1 mm
"""
import json
import os

import cv2
import numpy as np

# ------------------------------------------------------------ 常识规则缺省表

RULE_DEFAULTS = {
    'window':       {'sill': 900,  'height': 1400},
    'floor_window': {'sill': 300,  'height': 2300},
    'door':         {'sill': 0,    'height': 2100},
    'sliding_door': {'sill': 0,    'height': 2400},
    'opening':      {'sill': 0,    'height': 2200},
    'railing':      {'sill': 0,    'height': 1100},
}
WET_ROOMS = ('卫', '浴', '澡')            # 卫生间窗台抬高
KITCHEN = ('厨',)
OUTSIDE_ROOMS = ('露台', '阳台', '庭院', '花园')

MIN_OPEN, MAX_OPEN = 600, 4500            # 门窗合理宽度 mm（大玻璃幕墙可到 4500）


def wall_axis(w):
    """墙的主轴：'h'（沿 x）或 'v'（沿 y）。"""
    return 'h' if abs(w['a'][0] - w['b'][0]) >= abs(w['a'][1] - w['b'][1]) else 'v'


def wall_span(w):
    a, b = w['a'], w['b']
    if wall_axis(w) == 'h':
        return min(a[0], b[0]), max(a[0], b[0]), a[1]     # s0, s1, line
    return min(a[1], b[1]), max(a[1], b[1]), a[0]


def is_exterior_wall(w, rooms_bbox):
    x0, y0, x1, y1 = rooms_bbox
    s0, s1, line = wall_span(w)
    if wall_axis(w) == 'h':
        return abs(line - y0) < 400 or abs(line - y1) < 400
    return abs(line - x0) < 400 or abs(line - x1) < 400


def adjacent_rooms(w, rooms, g0=None, g1=None, span_mm=300):
    """墙（或墙上一段缺口）两侧邻接的房间名。给 g0/g1 时只看缺口范围。"""
    s0, s1, line = wall_span(w)
    axis = wall_axis(w)
    if g0 is not None:
        s0, s1 = g0, g1
    names = []
    for r in rooms:
        r0, r1 = (r['x0'], r['x1']) if axis == 'h' else (r['y0'], r['y1'])
        if axis == 'h':
            near = abs(line - r['y0']) <= span_mm or abs(line - r['y1']) <= span_mm
        else:
            near = abs(line - r['x0']) <= span_mm or abs(line - r['x1']) <= span_mm
        ov0, ov1 = max(s0, r0), min(s1, r1)
        if near and ov1 - ov0 > 200:
            names.append(r['name'])
    return names


def outer_skin_bbox(spec):
    """外墙皮包围盒：优先 kind=outer 墙，退化到房间包围盒外扩半墙厚。"""
    xs, ys = [], []
    for w in spec['walls']:
        if w.get('kind') == 'outer':
            s0, s1, line = wall_span(w)
            t = w.get('t', 200)
            if wall_axis(w) == 'h':
                ys += [line - t / 2, line + t / 2]
                xs += [s0, s1]
            else:
                xs += [line - t / 2, line + t / 2]
                ys += [s0, s1]
    if xs and ys:
        return [min(xs), min(ys), max(xs), max(ys)]
    rb = rooms_bbox(spec)
    t = max(w.get('t', 200) for w in spec['walls'])
    return [rb[0] - t / 2, rb[1] - t / 2, rb[2] + t / 2, rb[3] + t / 2]


def rooms_bbox(spec):
    return [min(r['x0'] for r in spec['rooms']), min(r['y0'] for r in spec['rooms']),
            max(r['x1'] for r in spec['rooms']), max(r['y1'] for r in spec['rooms'])]


# ------------------------------------------------------------ 缺口扫描

def scan_wall_gaps(gray, w, mm2px_x, mm2px_y, sx, sy,
                   min_open=MIN_OPEN, max_open=MAX_OPEN, dark_thr=150):
    """沿一条墙带扫描暗度剖面，找缺口（门窗候选）。

    返回 [{from,to,line,ext_ratio,mid_ratio}]，mm 坐标。
    """
    axis = wall_axis(w)
    s0, s1, line = wall_span(w)
    if s1 - s0 < min_open:
        return []
    t_px = max(2.0, w.get('t', 200) / sy if axis == 'h' else w['t'] / sx)
    if axis == 'h':
        cx = mm2px_y(line)
        r0, r1 = int(cx - t_px / 2), int(cx + t_px / 2) + 1
    else:
        cy = mm2px_x(line)
        c0, c1 = int(cy - t_px / 2), int(cy + t_px / 2) + 1
    step = 6                                   # 采样步长 px
    prof = []                                  # (mm, dark_ratio)
    for m in range(int(s0) + 30, int(s1) - 30, 60):
        if axis == 'h':
            c = int(mm2px_x(m))
            band = gray[r0:r1, c:c + step]
        else:
            c = int(mm2px_y(m))
            band = gray[c:c + step, c0:c1]
        if band.size == 0:
            continue
        prof.append((m, float((band < dark_thr).mean())))
    if len(prof) < 8:
        return []
    vals = np.array([p[1] for p in prof])
    base = float(np.quantile(vals, 0.75))
    # 内墙必须有图像证据（spec 的平行双墙副本在图里可能不存在）
    if w.get('kind') == 'inner' and base < 0.25:
        return []
    # 墙垛占比：暗样本比例。实墙/窗垛墙 >5%；栏杆、纯细线墙 ≈0 → 不是实墙
    solid_frac = float((vals > 0.6).mean())
    if solid_frac < 0.05:
        return []
    # 窗垛式外墙（垛少窗多）base 低，用自适应阈值
    thr = base * 0.5 if base >= 0.5 else max(0.12, base * 0.5)
    gaps, run = [], None
    for (m, v) in prof:
        if v < thr:
            run = [m, m] if run is None else [run[0], m]
        else:
            if run and run[1] - run[0] >= min_open:
                gaps.append(run)
            run = None
    if run and run[1] - run[0] >= min_open:
        gaps.append(run)

    out = []
    for g0, g1 in gaps:
        if g1 - g0 > max_open:
            continue
        # 缺口中部细线检测：窗有平行细线，门是纯白
        if axis == 'h':
            gx0, gx1 = int(mm2px_x(g0)), int(mm2px_x(g1))
            mid = gray[r0:r1, gx0:gx1]
        else:
            gy0, gy1 = int(mm2px_y(g0)), int(mm2px_y(g1))
            mid = gray[gy0:gy1, c0:c1]
        mid_ratio = float((mid < dark_thr).mean()) if mid.size else 0.0
        out.append(dict(_from=g0, _to=g1, _line=line, _axis=axis,
                        _base=base, _mid_ratio=round(mid_ratio, 3),
                        _t=w.get('t', 200)))
    return out


def wall_dark_base(gray, w, mm2px_x, mm2px_y, sx, sy, dark_thr=150,
                   s0=None, s1=None):
    """沿墙带采样暗度，返回 75 分位基线（判断实墙 vs 细线/栏杆）。
    给 s0/s1 时只采样墙的该子段。"""
    axis = wall_axis(w)
    ws0, ws1, line = wall_span(w)
    if s0 is None:
        s0, s1 = ws0, ws1
    if s1 - s0 < 50:
        return 0.0
    if axis == 'h':
        c = int(mm2px_y(line))
        tp = max(2.0, w.get('t', 200) / sy)
        x0 = int(mm2px_x(s0))
        x1 = int(mm2px_x(s1))
        band = gray[int(c - tp / 2):int(c + tp / 2) + 1, min(x0, x1):max(x0, x1)]
    else:
        c = int(mm2px_x(line))
        tp = max(2.0, w.get('t', 200) / sx)
        y0 = int(mm2px_y(s0))
        y1 = int(mm2px_y(s1))
        band = gray[min(y0, y1):max(y0, y1), int(c - tp / 2):int(c + tp / 2) + 1]
    if band.size == 0:
        return 0.0
    prof = (band < dark_thr).mean(axis=1 if axis == 'v' else 0)
    return float(np.quantile(prof, 0.75))


def wall_solid_rows(gray, w, mm2px_x, mm2px_y, sx, sy, dark_thr=150,
                    s0=None, s1=None):
    """墙带内「暗行占比」：实心墙 ≈1.0；窗/幕墙细线带 = 暗行数/带高。
    给 s0/s1 时只采样该子段。"""
    axis = wall_axis(w)
    ws0, ws1, line = wall_span(w)
    if s0 is None:
        s0, s1 = ws0, ws1
    if s1 - s0 < 50:
        return 0.0
    if axis == 'h':
        c = int(mm2px_y(line))
        tp = max(3.0, w.get('t', 200) / sy)
        x0, x1 = int(mm2px_x(s0)), int(mm2px_x(s1))
        band = gray[int(c - tp / 2):int(c + tp / 2) + 1, min(x0, x1):max(x0, x1)]
    else:
        c = int(mm2px_x(line))
        tp = max(3.0, w.get('t', 200) / sx)
        y0, y1 = int(mm2px_y(s0)), int(mm2px_y(s1))
        band = gray[min(y0, y1):max(y0, y1), int(c - tp / 2):int(c + tp / 2) + 1]
    if band.size == 0:
        return 0.0
    rowfrac = (band < dark_thr).mean(axis=1 if axis == 'h' else 0)
    return float((rowfrac > 0.4).mean())


def room_subspans(w, rooms, min_len=600):
    """按房间邻接把墙切成子段：[(s0, s1, [房间名])]（主轴 mm）。"""
    axis = wall_axis(w)
    s0, s1, line = wall_span(w)
    cuts = {s0, s1}
    for r in rooms:
        r0, r1 = (r['x0'], r['x1']) if axis == 'h' else (r['y0'], r['y1'])
        near = (abs(line - r['y0']) <= 300 or abs(line - r['y1']) <= 300) if axis == 'h' \
            else (abs(line - r['x0']) <= 300 or abs(line - r['x1']) <= 300)
        if near and min(s1, r1) - max(s0, r0) > 200:
            cuts.add(max(s0, r0))
            cuts.add(min(s1, r1))
    cuts = sorted(c for c in cuts if s0 <= c <= s1)
    subs = []
    for a, b in zip(cuts, cuts[1:]):
        if b - a < min_len:
            continue
        names = []
        for r in rooms:
            r0, r1 = (r['x0'], r['x1']) if axis == 'h' else (r['y0'], r['y1'])
            ov = min(b, r1) - max(a, r0)
            if ov > (b - a) * 0.3:
                near = (abs(line - r['y0']) <= 300 or abs(line - r['y1']) <= 300) \
                    if axis == 'h' else (abs(line - r['x0']) <= 300 or abs(line - r['x1']) <= 300)
                if near:
                    names.append(r['name'])
        subs.append((a, b, names))
    return subs


def classify(gap, wall, rooms, rooms_bbox, wall_h=2800):
    """按常识规则把缺口判成门窗类型并填缺省尺寸。"""
    adj = adjacent_rooms(wall, rooms, gap['_from'], gap['_to'])
    adj_str = ' '.join(adj)
    exterior = is_exterior_wall(wall, rooms_bbox)
    width = gap['_to'] - gap['_from']

    if any(k in adj_str for k in OUTSIDE_ROOMS):
        typ = 'sliding_door'                   # 通露台/阳台：推拉门，不是落地窗
    elif exterior:
        typ = 'window' if gap['_mid_ratio'] > 0.06 else 'window'
    elif any(k in adj_str for k in WET_ROOMS):
        typ = 'door'
    elif width > 2000:
        typ = 'opening'
    else:
        typ = 'door'

    o = dict(type=typ, **{'from': int(gap['_from']), 'to': int(gap['_to'])})
    o['exterior'] = exterior
    o['adjacent'] = adj
    # 缺省台高/门高（规则表）
    d = RULE_DEFAULTS[typ]
    sill, height = d['sill'], d['height']
    if typ == 'window':
        if any(k in adj_str for k in WET_ROOMS):
            sill, height = 1300, 1000          # 卫生间高窗
        elif any(k in adj_str for k in KITCHEN):
            sill, height = 1000, 1200
        else:
            height = min(1500, wall_h - sill - 500)
    o['sill'], o['height'] = sill, height
    return o


# ------------------------------------------------------------ 合并

def _overlap(a0, a1, b0, b1):
    return max(0, min(a1, b1) - max(a0, b0))


def dedupe_candidates(cands, line_tol=300):
    """去重：同轴同墙线（±line_tol，平行双墙）且范围重叠 >60% 的候选只留一个
    （优先厚墙上的）。不同墙线上的候选不算重复。"""
    out = []
    for c in sorted(cands, key=lambda c: -(c.get('_t') or 0)):
        dup = False
        for k in out:
            if k['_axis'] == c['_axis'] and abs(k['_line'] - c['_line']) <= line_tol \
                    and _overlap(k['from'], k['to'], c['from'], c['to']) \
                    > (c['to'] - c['from']) * 0.6:
                dup = True
                break
        if not dup:
            out.append(c)
    return out


def merge_openings(spec, openings, overwrite=False):
    """把 openings 挂到 spec 的墙上：按主轴坐标匹配墙，吸附越界，去重。

    openings: [{wall(W# 可缺省), from, to, type, sill?, height?, ...}]
    返回 (spec, stats)
    """
    stats = {'added': 0, 'snapped': 0, 'dropped': 0, 'by_wall': {}}
    for w in spec['walls']:
        if overwrite:
            w['openings'] = []
    for o in openings:
        axis = 'h' if o.get('_axis', 'h') == 'h' else 'v'
        f, t2 = o['from'], o['to']
        if t2 < f:
            f, t2 = t2, f
        target = None
        for w in spec['walls']:
            if wall_axis(w) != axis:
                continue
            s0, s1, line = wall_span(w)
            if o.get('wall') and w.get('id') == o['wall']:
                target = w
                break
            if o.get('_line') is not None and abs(line - o['_line']) > 300:
                continue
            # 缺口落在墙范围内
            if _overlap(s0, s1, f, t2) > (t2 - f) * 0.4:
                if target is None:
                    target = w
        if target is None:
            stats['dropped'] += 1
            continue
        s0, s1, _ = wall_span(target)
        f2, t3 = max(f, s0), min(t2, s1)
        if f2 != f or t3 != t2:
            stats['snapped'] += 1
        if t3 - f2 < 400:                      # 吸附后太窄，丢弃
            stats['dropped'] += 1
            continue
        # 与已有 opening 去重（重叠 >60% 视为同一洞）
        dup = False
        for e in target.get('openings', []):
            if _overlap(e['from'], e['to'], f2, t3) > (t3 - f2) * 0.6:
                dup = True
                break
        if dup:
            stats['dropped'] += 1
            continue
        entry = {k: v for k, v in o.items() if not k.startswith('_')}
        entry = dict(entry, **{'from': int(f2), 'to': int(t3)})
        target.setdefault('openings', []).append(entry)
        stats['added'] += 1
        stats['by_wall'][target.get('id', '?')] = stats['by_wall'].get(target.get('id', '?'), 0) + 1
    # 排序
    for w in spec['walls']:
        w.get('openings', []).sort(key=lambda e: e['from'])
    return spec, stats


def load_gray(path):
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError('读不了图：%s' % path)
    return img


def snap_dark_band(gray, lo, hi, fixed0, fixed1, axis, dark_thr=150, min_ratio=0.45):
    """在 [lo,hi) 像素范围内找最实的黑墙带，返回其中心像素坐标。

    axis='row'：沿行扫（横墙），fixed0/fixed1 是列范围；
    axis='col'：沿列扫（竖墙），fixed0/fixed1 是行范围。
    找不到实墙带返回 None。
    """
    best, best_ratio = None, min_ratio
    for c in range(int(lo), int(hi)):
        if axis == 'row':
            seg = gray[c, int(fixed0):int(fixed1)]
        else:
            seg = gray[int(fixed0):int(fixed1), c]
        if seg.size == 0:
            continue
        r = float((seg < dark_thr).mean())
        if r > best_ratio:
            best_ratio = r
    if best is None and best_ratio <= min_ratio:
        return None
    # 取达到 best_ratio 的连续带中心
    runs, run = [], None
    for c in range(int(lo), int(hi)):
        if axis == 'row':
            seg = gray[c, int(fixed0):int(fixed1)]
        else:
            seg = gray[int(fixed0):int(fixed1), c]
        r = float((seg < dark_thr).mean()) if seg.size else 0.0
        if r >= best_ratio * 0.85:
            run = [c, c] if run is None else [run[0], c]
        else:
            if run:
                runs.append(run)
            run = None
    if run:
        runs.append(run)
    if not runs:
        return None
    widest = max(runs, key=lambda rr: rr[1] - rr[0])
    return (widest[0] + widest[1]) / 2


def fit_mapping(gray, skin_mm, approx_px, t_outer=240, search=25, dark_thr=150):
    """把近似的外墙皮像素框吸附到图像实测黑墙带，返回 mm→px 映射。

    skin_mm: 外墙皮包围盒 [x0,y0,x1,y1]（mm）
    approx_px: 近似像素框 [x0,y0,x1,y1]（外皮，可从尺寸标注读出，允许 ±20px 误差）
    t_outer: 外墙厚 mm
    原理：实测四条外墙带中心（=墙中线 px），与墙中线 mm 线性对应。
    """
    x0, y0, x1, y1 = approx_px
    span_x, span_y = x1 - x0, y1 - y0
    inner_x0, inner_x1 = x0 + span_x * 0.08, x1 - span_x * 0.08
    inner_y0, inner_y1 = y0 + span_y * 0.08, y1 - span_y * 0.08
    left = snap_dark_band(gray, x0 - search, x0 + search + 6, inner_y0, inner_y1, 'col', dark_thr)
    right = snap_dark_band(gray, x1 - search - 6, x1 + search, inner_y0, inner_y1, 'col', dark_thr)
    top = snap_dark_band(gray, y0 - search, y0 + search + 6, inner_x0, inner_x1, 'row', dark_thr)
    bot = snap_dark_band(gray, y1 - search - 6, y1 + search, inner_x0, inner_x1, 'row', dark_thr)
    if None in (left, right, top, bot):
        return None
    mlx, mrx = skin_mm[0] + t_outer / 2, skin_mm[2] - t_outer / 2
    mty, mby = skin_mm[1] + t_outer / 2, skin_mm[3] - t_outer / 2
    if right <= left or bot <= top:
        return None
    sx = (mrx - mlx) / (right - left)
    sy = (mby - mty) / (bot - top)
    mm2px_x = lambda mm: left + (mm - mlx) / sx
    mm2px_y = lambda mm: top + (mm - mty) / sy
    return dict(left=left, right=right, top=top, bot=bot,
                sx=sx, sy=sy, mm2px_x=mm2px_x, mm2px_y=mm2px_y)


def refine_mapping(gray, spec, mm2px_x, mm2px_y, sx, sy,
                   search=35, dark_thr=150):
    """用 spec 的所有外墙段做映射精化（中位数拟合 + 残差剔除，优于只看四条边）。

    对每面外墙：在其 mm 线位置的 ±search px 内找最实的黑带中心，
    得到 (墙线 mm, 墙带中心 px) 样本对；两轴各 ≥2 对即拟合。
    吸附结果撞到搜索边界（off=±search）的样本视为不可信，丢弃。
    """
    xpairs, ypairs = [], []
    for w in spec['walls']:
        if w.get('kind') not in ('outer', 'railing'):
            continue
        axis = wall_axis(w)
        s0, s1, line = wall_span(w)
        if s1 - s0 < 800:
            continue
        t = w.get('t', 240)
        # 取墙段中段 60% 采样，避开端头交叉
        if axis == 'h':
            xa = int(mm2px_x(s0 + (s1 - s0) * 0.2))
            xb = int(mm2px_x(s1 - (s1 - s0) * 0.2))
            if xb - xa < 15:
                continue
            c0 = int(mm2px_y(line))
            tp = max(2, t / sy)
            ratios = []
            for off in range(-search, search + 1):
                band = gray[c0 + off - int(tp / 2):c0 + off + int(tp / 2) + 1, xa:xb]
                ratios.append((off, float((band < dark_thr).mean()) if band.size else 0.0))
        else:
            ya = int(mm2px_y(s0 + (s1 - s0) * 0.2))
            yb = int(mm2px_y(s1 - (s1 - s0) * 0.2))
            if yb - ya < 15:
                continue
            c0 = int(mm2px_x(line))
            tp = max(2, t / sx)
            ratios = []
            for off in range(-search, search + 1):
                band = gray[ya:yb, c0 + off - int(tp / 2):c0 + off + int(tp / 2) + 1]
                ratios.append((off, float((band < dark_thr).mean()) if band.size else 0.0))
        vals = np.array([r for _, r in ratios])
        mx, med = float(vals.max()), float(np.median(vals))
        if mx < 0.06 or mx < med * 2:
            continue
        thr = max(med * 1.5, mx * 0.5)
        runs, run = [], None
        for off, v in ratios:
            if v >= thr:
                run = [off, off] if run is None else [run[0], off]
            else:
                if run:
                    runs.append(run)
                run = None
        if run:
            runs.append(run)
        if not runs:
            continue
        widest = max(runs, key=lambda rr: rr[1] - rr[0])
        if widest[0] <= -search or widest[1] >= search:
            continue                          # 撞搜索边界，样本不可信
        px_line = c0 + (widest[0] + widest[1]) / 2
        (ypairs if axis == 'h' else xpairs).append((line, px_line))

    def _fit(pairs):
        if len(pairs) < 2:
            return None
        scales = []
        for i in range(len(pairs)):
            for j in range(i + 1, len(pairs)):
                (m1, p1), (m2, p2) = pairs[i], pairs[j]
                if abs(p2 - p1) >= 5 and abs(m2 - m1) >= 1000:
                    scales.append((m2 - m1) / (p2 - p1))
        if not scales:
            return None
        s = float(np.median(scales))
        a = float(np.median([p - m / s for m, p in pairs]))
        # 残差剔除后再拟合一轮
        res = [abs(p - (a + m / s)) for m, p in pairs]
        keep = [pr for pr, r in zip(pairs, res) if r <= max(8, float(np.percentile(res, 70)) * 1.5)]
        if len(keep) < 2:
            return None
        scales2 = []
        for i in range(len(keep)):
            for j in range(i + 1, len(keep)):
                (m1, p1), (m2, p2) = keep[i], keep[j]
                if abs(p2 - p1) >= 5 and abs(m2 - m1) >= 1000:
                    scales2.append((m2 - m1) / (p2 - p1))
        if scales2:
            s = float(np.median(scales2))
        a = float(np.median([p - m / s for m, p in keep]))
        return s, lambda mm: a + mm / s, len(keep)

    fx = _fit(xpairs)
    fy = _fit(ypairs)
    if not fx or not fy:
        return None
    return dict(sx=fx[0], sy=fy[0], mm2px_x=fx[1], mm2px_y=fy[1],
                n=fx[2] + fy[2])
